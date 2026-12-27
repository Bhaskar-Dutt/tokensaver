"""add-router-labels, task group 3: import, the sealed test labels, the reviewer's sheet and the report."""

import csv
import json
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from scripts import compare_judge_prompts as compare_script
from scripts import import_labels as import_script
from scripts import judge_and_label as jl
from scripts import report_router_labels as report_script
from tests.fakes import REPO_ROOT
from tests.router_fakes import (
    SETTINGS,
    FakeBackend,
    Judge,
    make_pool,
    pool_rows,
    prefer,
)
from tokensaver.router import labels
from tokensaver.router.settings import LabelSettings

CONFIG = REPO_ROOT / "config" / "router_labelling.yaml"
SMALL_WINS = prefer("small")


def split_of(i: int) -> str:
    """As in the real pool: 70% train, 15% validation, 15% test."""
    return "train" if i % 20 < 14 else "validation" if i % 20 < 17 else "test"


def label_settings() -> LabelSettings:
    return LabelSettings(
        _env_file=None,
        ollama_base_url="http://o/v1",
        small_model="test:small",
        large_model="test:large",
        judge_model="test/judge",
        embedding_model="fake/encoder",
    )


class Project:
    """A data directory labelled by a fake judge, and the two scripts run on it."""

    def __init__(self, root: Path, n: int = 200, judge: Judge = SMALL_WINS) -> None:
        self.data = root / "data"
        self.raw = self.data / "raw" / "router"
        self.processed = self.data / "processed"
        self.sheet = root / "sheet.csv"
        self.report = root / "report.md"
        self.pool = self.processed / "router_pool.parquet"
        self.processed.mkdir(parents=True)
        make_pool(self.pool, pool_rows(n, split_of))
        self.results = jl.label_pool(self.pool, self.raw, FakeBackend(judge))

    def do_import(
        self, more: list[str] | None = None, shown: Sequence[str] = ()
    ) -> int:
        config = CONFIG
        if shown:
            config = self.data.parent / "config.yaml"
            text = CONFIG.read_text(encoding="utf-8")
            config.write_text(
                text.replace(
                    "shown_pairs:",
                    "shown_pairs:\n" + "".join(f"  - {q}\n" for q in shown),
                ),
                encoding="utf-8",
            )
        return import_script.main(
            [
                *("--data-dir", str(self.data), "--config", str(config)),
                *("--sheet", str(self.sheet)),
                *(more or []),
            ]
        )

    def do_report(self) -> int:
        return report_script.main(
            [
                *("--data-dir", str(self.data), "--config", str(CONFIG)),
                *("--sheet", str(self.sheet), "--out", str(self.report)),
            ]
        )

    def labels(self, name: str = labels.LABELS_FILE) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = pq.read_table(self.processed / name).to_pylist()
        return rows

    def fill_sheet(self, verdict: Callable[[int, bool], str]) -> None:
        """`verdict(row number, small is A)` for every row of the sheet."""
        rows = labels.read_sheet(self.sheet)
        for i, row in enumerate(rows):
            row["your_verdict"] = verdict(i, row["answer_a"].startswith("small"))
        with self.sheet.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, labels.SHEET_COLUMNS)
            writer.writeheader()
            writer.writerows(rows)


@pytest.fixture(autouse=True)
def fake_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(import_script, "LabelSettings", label_settings)


def test_small_is_not_as_good_only_when_both_verdicts_prefer_large() -> None:
    assert labels.label_of("large", "large") == 0
    others = [
        (a, b)
        for a in ("small", "large", "tie")
        for b in ("small", "large", "tie")
        if (a, b) != ("large", "large")
    ]
    assert {labels.label_of(a, b) for a, b in others} == {1}


def test_agreeing_verdicts_for_small_or_tie_mean_small_is_as_good() -> None:
    for pair in (("small", "small"), ("tie", "tie"), ("small", "tie")):
        assert labels.label_of(*pair) == 1
        assert labels.label_of(*reversed(pair)) == 1


def test_verdicts_that_differ_count_as_a_tie() -> None:
    # The two judgements differ in nothing but the order, so the judge cannot separate the pair.
    for pair in (("small", "large"), ("large", "small"), ("large", "tie")):
        assert labels.label_of(*pair) == 1


def test_an_invalid_verdict_gives_no_label() -> None:
    for small_is_a in (True, False):
        first = labels.verdict_winner("A", small_is_a)
        assert labels.verdict_winner("both are fine", not small_is_a) is None
        assert labels.label_of(first, None) is None


@pytest.mark.parametrize(
    ("verdict", "small_is_a", "expected"),
    [
        ("A", True, "small"),
        ("A", False, "large"),
        ("B", True, "large"),
        (" b.\n", False, "small"),
        ("Tie", True, "tie"),
    ],
)
def test_a_verdict_names_the_winner_through_the_order(
    verdict: str, small_is_a: bool, expected: str
) -> None:
    assert labels.verdict_winner(verdict, small_is_a) == expected


def test_labels_are_derived_at_import_from_the_raw_verdicts(tmp_path: Path) -> None:
    # Odd questions: large wins both times, so label 0. Even ones: small wins once and ties once, so label 1.
    def judge(prompt: str) -> str:
        question = int(prompt.split("question ")[1][:4])
        if question % 2:
            return prefer("large")(prompt)
        return "A" if "<a>small answer" in prompt else "TIE"

    project = Project(tmp_path, judge=judge)
    # Results of the first version of the Colab script also held a label; it is ignored.
    table = pq.read_table(project.results)
    stale = pa.array([0] * table.num_rows, pa.int64())
    pq.write_table(table.append_column("label", stale), project.results)

    assert project.do_import() == 0
    rows = project.labels()
    assert {(int(r["query_id"][2:]) % 2, r["label"]) for r in rows} == {(0, 1), (1, 0)}
    assert project.do_report() == 0
    text = project.report.read_text(encoding="utf-8")
    assert "The two judgements differ: 52.9% (90 of 170)." in text
    assert "Small once and tie once: 52.9% (90 of 170)" in text
    assert "both large 47.1% (80 of 170), which is every label 0" in text


def test_valid_results_are_imported(tmp_path: Path) -> None:
    unclear = {f"question {i:04d}" for i in range(280) if split_of(i) == "train"}
    unclear = set(sorted(unclear)[:14])

    def judge(prompt: str) -> str:
        if any(prompt.startswith(f"[user]\n{q}") for q in unclear):
            return "both are fine"
        return prefer("small")(prompt)

    project = Project(tmp_path, 2000, judge)
    assert project.do_import() == 0
    tuning, test = project.labels(), project.labels(labels.TEST_LABELS_FILE)
    assert (len(tuning), len(test)) == (1686, 300)
    assert {r["split"] for r in tuning} == {"train", "validation"}
    assert {r["split"] for r in test} == {"test"}
    assert all(
        r["label"] == 1 and r["source"] and r["live"] is not None for r in tuning
    )
    assert {(r["small_output_tokens"], r["large_output_tokens"]) for r in tuning} == {
        (20, 30)
    }
    for name in (labels.LABELS_FILE, labels.TEST_LABELS_FILE):
        raw = pq.read_schema(project.processed / name).metadata[labels.LABELS_METADATA]
        settings = json.loads(raw)["settings"]
        assert settings["small"]["digest"] == SETTINGS["small"]["digest"]
        assert settings["large"]["digest"] == SETTINGS["large"]["digest"]


def edit(path: Path, change: Callable[[list[dict[str, Any]]], None]) -> None:
    table = pq.read_table(path)
    rows = table.to_pylist()
    change(rows)
    pq.write_table(pa.Table.from_pylist(rows, schema=table.schema), path)


def edit_metadata(path: Path, change: Callable[[dict[str, Any]], None]) -> None:
    table = pq.read_table(path)
    recorded = json.loads(table.schema.metadata[labels.RESULTS_METADATA])
    change(recorded)
    metadata = {labels.RESULTS_METADATA: json.dumps(recorded).encode()}
    pq.write_table(table.replace_schema_metadata(metadata), path)


def drop_column(path: Path) -> None:
    pq.write_table(pq.read_table(path).drop_columns(["verdict_2"]), path)


def wrong_type(path: Path) -> None:
    table = pq.read_table(path)
    name = "small_output_tokens"
    at = table.column_names.index(name)
    pq.write_table(table.set_column(at, name, table[name].cast(pa.string())), path)


def drop_row(rows: list[dict[str, Any]]) -> None:
    rows.pop()


def spoil_verdicts(rows: list[dict[str, Any]]) -> None:
    for row in rows[: len(rows) * 6 // 100]:
        row["verdict_1"] = "unsure"


def test_results_that_fail_validation_are_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = Project(tmp_path)
    assert project.do_import() == 0
    outputs = [
        project.processed / labels.LABELS_FILE,
        project.processed / labels.TEST_LABELS_FILE,
        project.data / "llm_cache" / "router" / labels.CACHE_FILE,
        project.sheet,
    ]
    before = [p.read_bytes() for p in outputs]
    good = project.results.read_bytes()
    breaks: list[tuple[str, Callable[[Path], None]]] = [
        ("columns: ", drop_column),
        ("types: ", wrong_type),
        ("missing queries: ", lambda p: edit(p, drop_row)),
        (
            "unknown queries: ",
            lambda p: edit(p, lambda rows: rows.append({**rows[0], "query_id": "zz"})),
        ),
        ("repeated queries: ", lambda p: edit(p, lambda rows: rows.append(rows[0]))),
        (
            "pool fingerprint: ",
            lambda p: edit_metadata(p, lambda m: m.update(pool_sha256="other")),
        ),
        (
            "models: ",
            lambda p: edit_metadata(
                p, lambda m: m["settings"]["judge"].update(model="x")
            ),
        ),
        (
            "models: ",
            lambda p: edit_metadata(
                p, lambda m: m["settings"]["large"].update(digest="x")
            ),
        ),
        ("invalid verdicts: ", lambda p: edit(p, spoil_verdicts)),
        (
            "responses: ",
            lambda p: edit(p, lambda rows: rows[0].update(small_answer="made up")),
        ),
    ]
    for check, damage in breaks:
        project.results.write_bytes(good)
        damage(project.results)
        capsys.readouterr()
        assert project.do_import() == 1, check
        assert f"error: {check}" in capsys.readouterr().err
        assert [p.read_bytes() for p in outputs] == before, check


def test_labels_of_other_models_than_env_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project = Project(tmp_path)
    other = label_settings().model_copy(update={"small_model": "other:1b"})
    monkeypatch.setattr(import_script, "LabelSettings", lambda: other)
    assert project.do_import() == 1
    assert "error: models: " in capsys.readouterr().err


def test_imported_responses_are_in_the_response_cache(tmp_path: Path) -> None:
    project = Project(tmp_path)
    assert project.do_import() == 0
    assert project.do_import() == 0
    path = project.data / "llm_cache" / "router" / labels.CACHE_FILE
    cached = pq.read_table(path).to_pylist()
    assert len(cached) == len({r["key"] for r in cached}) == 4 * 200
    by_key = {r["key"]: r["response"] for r in cached}
    pool = {
        r["query_id"]: json.loads(r["messages"])
        for r in pq.read_table(project.pool).to_pylist()
    }
    for row in pq.read_table(project.results).to_pylist():
        small = SETTINGS["small"]
        key = jl.response_key(
            small["model"],
            small["digest"],
            pool[row["query_id"]],
            SETTINGS["answer_params"],
        )
        assert by_key[key] == row["small_answer"]
        assert by_key[row["verdict_1_key"]] == row["verdict_1"]
        assert by_key[row["verdict_2_key"]] == row["verdict_2"]


def test_the_sheet_holds_no_test_row(tmp_path: Path) -> None:
    project = Project(tmp_path)
    assert project.do_import() == 0
    rows = labels.read_sheet(project.sheet)
    split = {r["query_id"]: r["split"] for r in pq.read_table(project.pool).to_pylist()}
    assert len(rows) == 50
    assert {split[r["query_id"]] for r in rows} == {"train", "validation"}
    assert all(r["your_verdict"] == "" for r in rows)
    assert list(rows[0]) == labels.SHEET_COLUMNS
    assert "test:" not in project.sheet.read_text(encoding="utf-8")
    assert {r["answer_a"].startswith("small") for r in rows} == {True, False}


def test_rows_the_reviewer_has_already_seen_are_left_out(tmp_path: Path) -> None:
    project = Project(tmp_path)
    assert project.do_import() == 0
    seen = [r["query_id"] for r in labels.read_sheet(project.sheet)][:4]
    trial = tmp_path / "trial.csv"
    labels.write_rows(
        [{**r, "your_verdict": "TIE"} for r in labels.read_sheet(project.sheet)[4:9]],
        trial,
    )
    judged = [r["query_id"] for r in labels.read_sheet(trial)]
    project.sheet.unlink()
    assert project.do_import(["--trial-sheet", str(trial)], shown=seen) == 0
    rows = labels.read_sheet(project.sheet)
    assert len(rows) == 50
    assert not {r["query_id"] for r in rows} & set(seen + judged)


def test_the_trial_sheet_holds_no_seen_or_test_row(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = Project(tmp_path)
    trial = project.raw / "trial"
    trial.mkdir(parents=True, exist_ok=True)
    (trial / "results_v1.parquet").write_bytes(project.results.read_bytes())
    jl.label_pool(
        project.pool, project.raw, FakeBackend(prefer("large")), judge_prompt="v2"
    )
    (trial / "results_v2.parquet").write_bytes(project.results.read_bytes())
    # The import takes only the pool's own prompt, so v1's results stay in place.
    project.results.write_bytes((trial / "results_v1.parquet").read_bytes())

    sheet = tmp_path / "trial.csv"
    assert (
        compare_script.main(
            [
                *("export", "--trial", str(trial), "--pool", str(project.pool)),
                *("--config", str(CONFIG), "--sheet", str(sheet)),
            ]
        )
        == 0
    )
    rows = labels.read_sheet(sheet)
    split = {r["query_id"]: r["split"] for r in pq.read_table(project.pool).to_pylist()}
    assert len(rows) == compare_script.TRIAL_ROWS
    assert {split[r["query_id"]] for r in rows} == {"train", "validation"}
    assert all(r["your_verdict"] == "" for r in rows)
    assert "test:" not in sheet.read_text(encoding="utf-8")

    # Scoring reports both prompts against the reviewer's verdicts.
    judged = [{**r, "your_verdict": "TIE"} for r in rows]
    labels.write_rows(judged, sheet)
    argv = [
        *("score", "--trial", str(trial), "--pool", str(project.pool)),
        *("--config", str(CONFIG), "--sheet", str(sheet)),
    ]
    assert compare_script.main(argv) == 0
    out = capsys.readouterr().out
    assert (
        f"{compare_script.TRIAL_ROWS} of {compare_script.TRIAL_ROWS} rows judged" in out
    )
    # v1's judge prefers small, so it agrees with every tie; v2's prefers large twice, so it agrees with none.
    assert f"100% ({compare_script.TRIAL_ROWS} of {compare_script.TRIAL_ROWS})" in out
    assert f"0% (0 of {compare_script.TRIAL_ROWS})" in out

    # The label report's own 50 rows are other rows.
    assert project.do_import(["--trial-sheet", str(sheet)]) == 0
    assert not {r["query_id"] for r in labels.read_sheet(project.sheet)} & {
        r["query_id"] for r in rows
    }


def test_a_sheet_with_human_verdicts_is_never_overwritten(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = Project(tmp_path)
    assert project.do_import() == 0
    project.fill_sheet(lambda i, small_is_a: "TIE" if i == 7 else "")
    before = project.sheet.read_bytes()
    assert project.do_import() == 0
    assert project.sheet.read_bytes() == before
    assert "already holds a verdict" in capsys.readouterr().out


def test_the_report_describes_the_labels(tmp_path: Path) -> None:
    project = Project(tmp_path)
    assert project.do_import() == 0
    assert project.do_report() == 0
    text = project.report.read_text(encoding="utf-8")
    assert "| all | 100.0% (170 of 170) |" in text
    assert "| train | 100.0% (140 of 140) |" in text
    for source in ("bitext", "arena"):
        for kind in ("live", "static"):
            assert f"| validation, {source}, classified {kind} | 100.0% (" in text
    assert "The two judgements differ: 0.0% (0 of 170)" in text
    assert "train 0, validation 0 (limit 5%)" in text
    assert "`test/judge`" in text
    for size in ("small", "large"):
        assert (
            f"`{SETTINGS[size]['model']}` (Ollama digest `{SETTINGS[size]['digest']}`)"
            in text
        )


def test_a_judge_that_always_picks_a_is_reported_as_fully_biased(
    tmp_path: Path,
) -> None:
    project = Project(tmp_path, judge=lambda prompt: "A")
    assert project.do_import() == 0
    assert project.do_report() == 0
    text = project.report.read_text(encoding="utf-8")
    assert "The two judgements differ: 100.0% (170 of 170)" in text
    assert "the first answer 170 times, the second 0" in text
    # Every pair comes out differently, so the judge separates none of them: all ties, all label 1.
    assert {r["label"] for r in project.labels()} == {1}


def test_agreement_with_the_reviewer_is_reported(tmp_path: Path) -> None:
    # The judge prefers small on even questions and large on odd ones.
    def judge(prompt: str) -> str:
        question = int(prompt.split("question ")[1][:4])
        return prefer("large" if question % 2 else "small")(prompt)

    project = Project(tmp_path, judge=judge)
    assert project.do_import() == 0
    label = {r["query_id"]: r["label"] for r in project.labels()}
    ids = [r["query_id"] for r in labels.read_sheet(project.sheet)]

    def reviewer(i: int, small_is_a: bool) -> str:
        small_wins = bool(label[ids[i]]) if i >= 10 else not label[ids[i]]
        return "A" if small_wins == small_is_a else "B"

    project.fill_sheet(reviewer)
    assert project.do_report() == 0
    judge_yes = sum(label[q] for q in ids) / 50
    human_yes = (
        sum(label[q] if i >= 10 else 1 - label[q] for i, q in enumerate(ids)) / 50
    )
    chance = judge_yes * human_yes + (1 - judge_yes) * (1 - human_yes)
    text = project.report.read_text(encoding="utf-8")
    assert (
        f"80.0% (40 of 50); Cohen's kappa {(0.8 - chance) / (1 - chance):.2f}." in text
    )


def test_missing_human_verdicts_are_reported_as_pending(tmp_path: Path) -> None:
    project = Project(tmp_path)
    assert project.do_import() == 0
    project.fill_sheet(lambda i, small_is_a: "TIE" if i < 10 else "")
    assert project.do_report() == 0
    text = project.report.read_text(encoding="utf-8")
    assert "Pending: 10 of 50 rows judged by the reviewer." in text
    assert "kappa" not in text


def test_a_sheet_of_other_answers_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = Project(tmp_path)
    assert project.do_import() == 0
    project.fill_sheet(lambda i, small_is_a: "TIE")
    text = project.sheet.read_text(encoding="utf-8")
    project.sheet.write_text(
        text.replace("small answer to", "older answer to"), encoding="utf-8"
    )
    assert project.do_report() == 1
    assert "judged on other answers" in capsys.readouterr().err


def test_no_output_reveals_a_test_label(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    shown = []
    for size in ("small", "large"):

        def judge(prompt: str, test_winner: str = size) -> str:
            question = int(prompt.split("question ")[1][:4])
            return prefer(test_winner if split_of(question) == "test" else "small")(
                prompt
            )

        root = tmp_path / size
        capsys.readouterr()
        project = Project(root, judge=judge)
        assert project.do_import() == 0
        assert project.do_report() == 0
        printed = capsys.readouterr()
        shown.append(
            (
                (printed.out + printed.err).replace(str(root), "ROOT"),
                project.report.read_bytes(),
                project.sheet.read_bytes(),
            )
        )
        test = {r["label"] for r in project.labels(labels.TEST_LABELS_FILE)}
        assert test == {1 if size == "small" else 0}
        assert "test" not in {r["split"] for r in project.labels()}
    assert shown[0] == shown[1]


def test_the_report_never_opens_the_test_labels(tmp_path: Path) -> None:
    project = Project(tmp_path)
    assert project.do_import() == 0
    (project.processed / labels.TEST_LABELS_FILE).unlink()
    assert project.do_report() == 0
