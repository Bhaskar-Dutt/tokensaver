"""add-router-labels, task group 2: answering, judging and checkpoints, with fake models. No torch, no Ollama."""

import json
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pyarrow.parquet as pq
import pytest

from scripts import judge_and_label as jl
from tests.router_fakes import (
    SETTINGS,
    FakeBackend,
    fails,
    leans,
    make_pool,
    pool_rows,
    prefer,
)
from tokensaver.router.gate import check_gate
from tokensaver.router.pool import judge_settings
from tokensaver.router.settings import load_config


def results(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = pq.read_table(path).to_pylist()
    return rows


def test_labelling_settings_travel_with_the_pool(tmp_path: Path) -> None:
    pool = make_pool(tmp_path / "pool.parquet", pool_rows(3))
    backend = FakeBackend()
    out = jl.label_pool(pool, tmp_path / "out", backend)
    assert set(backend.started) == {"test:small", "test:large", "test/judge"}
    recorded = json.loads(pq.read_schema(out).metadata[b"router_results"])["settings"]
    assert recorded["small"] == SETTINGS["small"]
    assert recorded["large"] == SETTINGS["large"]
    assert recorded["judge"]["model"] == "test/judge"


def test_the_judge_never_learns_which_model_answered(tmp_path: Path) -> None:
    messages = [
        {"role": "system", "content": "No account records are available."},
        {"role": "user", "content": "Where is my {answer_b} order?"},
    ]
    one = jl.judge_messages(SETTINGS["judge"], messages, "first text", "second text")
    two = jl.judge_messages(SETTINGS["judge"], messages, "second text", "first text")
    for prompt in (one, two):
        text = json.dumps(prompt)
        assert "No account records are available." in text
        assert "Where is my {answer_b} order?" in text
        assert "first text" in text and "second text" in text
        for hidden in ("test:small", "test:large", "small", "large", "route"):
            assert hidden not in text
    swapped = (
        one[1]["content"]
        .replace("first text", "x")
        .replace("second text", "first text")
    )
    assert swapped.replace("x</a>", "second text</a>") == two[1]["content"]


def test_the_answer_order_is_random_and_reproducible() -> None:
    ids = [row["query_id"] for row in pool_rows(2000)]
    draws = [[jl.small_goes_first(43, q) for q in ids] for _ in range(2)]
    assert draws[0] == draws[1]
    assert 0.45 <= sum(draws[0]) / len(ids) <= 0.55
    assert [jl.small_goes_first(44, q) for q in ids] != draws[0]


def test_both_raw_verdicts_are_saved_and_no_label(tmp_path: Path) -> None:
    pool = make_pool(tmp_path / "pool.parquet", pool_rows(1))
    replies = iter(["A", "both are fine"])
    out = jl.label_pool(
        pool, tmp_path / "out", FakeBackend(lambda prompt: next(replies))
    )
    (row,) = results(out)
    assert (row["verdict_1"], row["verdict_2"]) == ("A", "both are fine")
    assert isinstance(row["small_first"], bool)
    assert not {"label", "winner_1", "winner_2"} & set(row)


def test_an_interrupted_run_loses_at_most_200_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pool = make_pool(tmp_path / "pool.parquet", pool_rows(500))
    whole = jl.label_pool(pool, tmp_path / "whole", FakeBackend())

    out = tmp_path / "cut"
    with monkeypatch.context() as lost:
        # A lost Colab session runs no cleanup: only full part files reach Drive.
        save = jl.Store.save
        lost.setattr(
            jl.Store, "save", lambda s: save(s) if len(s._unsaved) >= 200 else None
        )
        with pytest.raises(KeyboardInterrupt):
            jl.label_pool(pool, out, FakeBackend(stop_after=450))

    resumed = FakeBackend()
    again = jl.label_pool(pool, out, resumed)
    small = [m[-1]["content"] for model, m in resumed.prompts if model == "test:small"]
    assert small == [f"question {i:04d}" for i in range(400, 500)]
    assert again.read_bytes() == whole.read_bytes()


def test_a_half_written_checkpoint_is_ignored(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pool = make_pool(tmp_path / "pool.parquet", pool_rows(300))
    out = tmp_path / "out"
    whole = jl.label_pool(pool, out, FakeBackend()).read_bytes()
    parts = sorted((out / "parts").glob("part-*.parquet"))
    parts[-1].write_bytes(parts[-1].read_bytes()[:100])

    resumed = FakeBackend()
    assert jl.label_pool(pool, out, resumed).read_bytes() == whole
    assert len(resumed.prompts) == 100  # the cut file held the last 100 judgements
    assert f"{parts[-1].name} is unreadable" in capsys.readouterr().out


def test_a_changed_prompt_is_generated_again(tmp_path: Path) -> None:
    rows = pool_rows(50)
    out = tmp_path / "out"
    jl.label_pool(make_pool(tmp_path / "one.parquet", rows), out, FakeBackend())
    for row in rows[:10]:
        row["messages"] = row["messages"].replace("question", "changed question")
    second = FakeBackend()
    jl.label_pool(make_pool(tmp_path / "two.parquet", rows), out, second)
    assert Counter(model for model, _ in second.prompts) == {
        "test:small": 10,
        "test:large": 10,
        "test/judge": 20,
    }


def test_the_results_hold_answers_raw_verdicts_seeds_and_digests(
    tmp_path: Path,
) -> None:
    pool = make_pool(tmp_path / "pool.parquet", pool_rows(5))
    out = jl.label_pool(pool, tmp_path / "out", FakeBackend(prefer("small")))
    rows = results(out)
    assert [r["query_id"] for r in rows] == [f"q-{i:04d}" for i in range(5)]
    first = rows[0]
    assert first["small_answer"] == "small answer to question 0000"
    assert first["large_answer"] == "large answer to question 0000"
    tokens = (
        "small_input_tokens",
        "small_output_tokens",
        "large_input_tokens",
        "large_output_tokens",
    )
    assert [first[k] for k in tokens] == [10, 20, 10, 30]
    assert {first["verdict_1"], first["verdict_2"]} == {"A", "B"}
    assert (first["order_seed"], first["generation_seed"]) == (43, 42)
    metadata = json.loads(pq.read_schema(out).metadata[b"router_results"])
    assert metadata["pool_sha256"] == jl.sha256_file(pool)
    settings = metadata["settings"]
    assert settings["small"]["digest"] == "a" * 64
    assert settings["large"]["digest"] == "b" * 64
    assert settings["judge"]["revision"] == "c" * 40


def test_a_different_model_digest_stops_labelling(tmp_path: Path) -> None:
    settings = {**SETTINGS, "large": {"model": "test:large", "digest": "a80c"}}
    asked = []

    def fetch(url: str, body: dict[str, Any] | None) -> dict[str, Any]:
        asked.append(url)
        return {
            "models": [
                {"name": "test:small", "digest": SETTINGS["small"]["digest"]},
                {"name": "test:large", "digest": "b91d"},
            ]
        }

    with pytest.raises(jl.LabellingError, match="test:large.*a80c.*b91d"):
        jl.check_digests(settings, "http://o", fetch)
    assert asked == ["http://o/api/tags"]  # nothing was generated


def test_ollama_is_asked_like_the_gateway_asks_it() -> None:
    bodies = []

    def fetch(url: str, body: dict[str, Any] | None) -> dict[str, Any]:
        assert url == "http://o/v1/chat/completions"
        bodies.append(body)
        return {
            "choices": [{"message": {"content": "hi"}}],
            "usage": {"prompt_tokens": 7, "completion_tokens": 3},
        }

    generator = jl.OllamaGenerator("test:small", "d", "http://o", 2, fetch)
    messages = [{"role": "user", "content": "hello"}]
    assert generator.generate([messages], SETTINGS["answer_params"]) == [
        jl.Reply("hi", 7, 3)
    ]
    assert bodies == [
        {
            "model": "test:small",
            "messages": messages,
            "temperature": 0,
            "seed": 42,
            "max_tokens": 256,
        }
    ]


def test_the_notebook_names_no_model() -> None:
    text = Path("notebooks/judge_and_label.ipynb").read_text(encoding="utf-8")
    assert json.loads(text)["nbformat"] == 4
    for name in ("llama3", "Qwen", "qwen", "a80c", "baf6"):
        assert name not in text


def test_the_judge_packages_are_checked_before_any_download() -> None:
    text = Path("notebooks/judge_and_label.ipynb").read_text(encoding="utf-8")
    cells = ["".join(c["source"]) for c in json.loads(text)["cells"]]
    [at] = [i for i, c in enumerate(cells) if "!pip install" in c]
    [install] = [line for line in cells[at].splitlines() if "!pip install" in line]
    for name in ("gptqmodel", "tokenicer", "defuser", "device-smi", "logbar", "numpy"):
        assert f'"{name}==' in install
    assert "from gptqmodel" in cells[at]
    assert "raise RuntimeError" in cells[at]
    downloads = [
        i for i, c in enumerate(cells) if "ollama pull" in c or "watched(" in c
    ]
    assert at < min(downloads)


def test_another_judge_prompt_reuses_the_saved_answers(tmp_path: Path) -> None:
    pool = make_pool(tmp_path / "pool.parquet", pool_rows(4))
    out = tmp_path / "out"
    first = results(jl.label_pool(pool, out, FakeBackend(prefer("small"))))
    (out / "results_v1.parquet").write_bytes((out / jl.RESULTS_FILE).read_bytes())

    backend = FakeBackend(prefer("large"))
    second = results(jl.label_pool(pool, out, backend, judge_prompt="v2"))
    assert [m for m, _ in backend.prompts] == ["test/judge"] * 8  # no answer again
    recorded = json.loads(
        pq.read_schema(out / jl.RESULTS_FILE).metadata[b"router_results"]
    )
    assert recorded["settings"]["judge"]["version"] == "v2"
    for before, after in zip(first, second, strict=True):
        assert before["small_answer"] == after["small_answer"]
        assert before["large_answer"] == after["large_answer"]
        assert before["verdict_1_key"] != after["verdict_1_key"]
    assert [r["verdict_1"] for r in first] != [r["verdict_1"] for r in second]


def test_the_rubric_judge_sees_one_answer_and_the_reference(tmp_path: Path) -> None:
    pool = make_pool(tmp_path / "pool.parquet", pool_rows(6))
    backend = FakeBackend(fails("small"))
    jl.label_pool(pool, tmp_path / "out", backend, judge_prompt="rubric")
    prompts = [
        m[-1]["content"] for model, m in backend.prompts if model == "test/judge"
    ]
    assert len(prompts) == 12
    for prompt in prompts:
        assert ("small answer" in prompt) != ("large answer" in prompt)
        assert "test:" not in prompt
        question = prompt.split("question ")[1][:4]
        # Every third row is from Arena, which has no reference answer.
        expected = f"<reference>reference {question}</reference>"
        assert (expected in prompt) == (int(question) % 3 != 0)
        assert "{reference}" not in prompt


def test_the_repeat_rows_are_graded_twice(tmp_path: Path) -> None:
    chosen = ["q-0001", "q-0004"]
    settings = {**SETTINGS, "repeat_rows": chosen}
    pool = make_pool(tmp_path / "pool.parquet", pool_rows(6), settings)
    backend = FakeBackend(fails("small", "correct"))
    out = tmp_path / "out"
    rows = results(jl.label_pool(pool, out, backend, judge_prompt="rubric"))
    judged = [m for model, m in backend.prompts if model == "test/judge"]
    assert len(judged) == 12 + 4
    assert judged[12:] == [judged[i] for i in (10, 4, 7, 1)]  # backwards
    for row in rows:
        twice = row["query_id"] in chosen
        assert (row["repeat_1"] == row["verdict_1"]) == twice
        assert (row["repeat_2_key"] is not None) == twice
        assert row["repeat_1_key"] != row["verdict_1_key"]
    # Nothing is graded a third time.
    again = FakeBackend(fails("small"))
    jl.label_pool(pool, out, again, judge_prompt="rubric")
    assert again.prompts == []


def test_probabilities_are_not_read_from_saved_words(tmp_path: Path) -> None:
    pool = make_pool(tmp_path / "pool.parquet", pool_rows(4))
    out = tmp_path / "out"
    jl.label_pool(pool, out, FakeBackend(prefer("small")))
    backend = FakeBackend(leans("large"))
    rows = results(jl.label_pool(pool, out, backend, judge_prompt="probabilities"))
    assert [m for m, _ in backend.prompts] == ["test/judge"] * 8
    assert all(json.loads(r["verdict_1"]).keys() == {"A", "B", "TIE"} for r in rows)


def test_a_batch_that_does_not_fit_is_split() -> None:
    sizes, freed = [], []

    def run(prompts: Any) -> list[jl.Reply]:
        sizes.append(len(prompts))
        if len(prompts) > 2:
            raise MemoryError
        return [jl.Reply(p[0]["content"], 1, 1) for p in prompts]

    prompts = [[{"role": "user", "content": str(i)}] for i in range(8)]
    replies = jl.in_halves(run, prompts, MemoryError, lambda: freed.append(1))
    assert [r.text for r in replies] == [str(i) for i in range(8)]
    assert sizes == [8, 4, 2, 2, 4, 2, 2]
    assert len(freed) == 3

    def never(prompts: Any) -> list[jl.Reply]:
        raise MemoryError

    with pytest.raises(jl.LabellingError, match="does not fit"):
        jl.in_halves(never, prompts, MemoryError, lambda: None)


def test_a_judge_published_in_4_bit_is_loaded_as_it_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: dict[str, Any] = {}

    def load(model: str, **options: Any) -> None:
        asked[model] = options

    def config(model: str, revision: str) -> SimpleNamespace:
        ready = {"quant_method": "awq", "bits": 4} if model == "test/awq" else None
        return SimpleNamespace(quantization_config=ready)

    torch = SimpleNamespace(
        float16="float16", cuda=SimpleNamespace(memory_allocated=lambda: 0)
    )
    transformers = SimpleNamespace(
        AutoTokenizer=SimpleNamespace(from_pretrained=lambda *a, **k: None),
        AutoConfig=SimpleNamespace(from_pretrained=config),
        AutoModelForCausalLM=SimpleNamespace(from_pretrained=load),
        BitsAndBytesConfig=lambda **options: options,
    )
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(sys.modules, "transformers", transformers)
    for model in ("test/awq", "test/full"):
        jl.TransformersJudge(model, "c" * 40)
    assert {o["revision"] for o in asked.values()} == {"c" * 40}
    assert asked["test/awq"]["dtype"] == "float16"
    assert "quantization_config" not in asked["test/awq"]
    assert asked["test/full"]["quantization_config"]["load_in_4bit"] is True


def test_an_unknown_judge_prompt_stops_the_run(tmp_path: Path) -> None:
    pool = make_pool(tmp_path / "pool.parquet", pool_rows(2))
    backend = FakeBackend()
    with pytest.raises(jl.LabellingError, match="v3.*probabilities, rubric, v1, v2"):
        jl.label_pool(pool, tmp_path / "out", backend, judge_prompt="v3")
    assert backend.started == []


def test_the_full_run_uses_the_judge_that_passed_the_gate() -> None:
    config = load_config(Path("config/router_labelling.yaml"))
    judge = judge_settings(config.judge_prompt, config.judge)
    check_gate(judge, Path("evals/reports/router_judge_gate.json"))
    text = Path("notebooks/judge_and_label.ipynb").read_text(encoding="utf-8")
    cells = ["".join(c["source"]) for c in json.loads(text)["cells"]]
    [at] = [i for i, c in enumerate(cells) if '/labels")' in c]
    full = cells[at]
    assert full.startswith(f'CHOSEN_PROMPT = "{config.judge_prompt}"')
    # An older pool, made with another judge, stops the cell. No other judge is asked for.
    assert full.index('== settings["judge"]["version"]') < full.index("watched(")
    assert "--judge-prompt" not in full and "--limit" not in full
    # It must run without the trial cells.
    [helper] = [i for i, c in enumerate(cells) if "def watched(" in c]
    [install] = [i for i, c in enumerate(cells) if "!pip install" in c]
    assert install < helper < at
    assert "judge_and_label.py" not in cells[helper]


def test_the_judge_is_loaded_once_for_both_passes(tmp_path: Path) -> None:
    pool = make_pool(tmp_path / "pool.parquet", pool_rows(5))
    backend = FakeBackend()
    jl.label_pool(pool, tmp_path / "out", backend)
    assert backend.started == ["test:small", "test:large", "test/judge"]


def test_ollama_is_unloaded_before_the_judge(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(jl.time, "sleep", lambda s: None)
    polls = iter([["test:large"], ["test:large"], []])  # unloading takes a moment
    asked = []

    def fetch(url: str, body: dict[str, Any] | None) -> dict[str, Any]:
        if url.endswith("/api/ps"):
            return {"models": [{"name": n} for n in next(polls)]}
        asked.append(body)
        return {}

    jl.unload_ollama("http://o", fetch)
    assert asked == [{"model": "test:large", "keep_alive": 0}] * 2


def test_a_model_that_stays_loaded_stops_the_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(jl.time, "sleep", lambda s: None)

    def fetch(url: str, body: dict[str, Any] | None) -> dict[str, Any]:
        return {"models": [{"name": "test:large"}]}

    with pytest.raises(jl.LabellingError, match="did not unload test:large"):
        jl.unload_ollama("http://o", fetch, wait_s=-1.0)
