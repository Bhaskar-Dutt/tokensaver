"""add-router-labels, task group 1: the query pool. A fake Ollama, a fake encoder and made-up queries; no model."""

import functools
import json
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import pytest

from tests.fakes import RECORDS_FILE, REPO_ROOT, FixedClassifier, running_gateway
from tokensaver.classifier.live_data import LiveDecision
from tokensaver.classifier.model import LiveDataModel
from tokensaver.classifier.vocabulary import EnglishVocabulary
from tokensaver.data.embed import EmbeddingCache, model_slug
from tokensaver.data.pipeline import Paths
from tokensaver.router.pool import (
    OllamaModels,
    PoolError,
    export,
    read_ollama,
    read_settings,
)
from tokensaver.router.settings import (
    LabellingConfigError,
    LabelSettings,
    load_config,
)

EMBEDDING_MODEL = "fake/encoder"
CONFIG = REPO_ROOT / "config" / "router_labelling.yaml"
OLLAMA = OllamaModels("0.40.22", {"test:small": "aaaa", "test:large": "bbbb"})
INTENTS = ("cancel_order", "track_order", "review", "complaint", "place_order")


class FakeEncoder:
    """A text with the word "my" is live, any other static."""

    dim = 2

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        rows = [[1.0, 0.0] if " my " in f" {t} " else [0.0, 1.0] for t in texts]
        return np.asarray(rows, dtype=np.float32)


def label_settings(root: Path, **overrides: Any) -> LabelSettings:
    values: dict[str, Any] = {
        "ollama_base_url": "http://ollama.test/v1",
        "small_model": "test:small",
        "large_model": "test:large",
        "embedding_model": EMBEDDING_MODEL,
        "live_data_model": root / "classifier.json",
        "live_data_vocabulary": root / "vocabulary.json",
        "live_data_threshold": None,
        "live_account_records_file": RECORDS_FILE,
        **overrides,
    }
    return LabelSettings(_env_file=None, **values)


def query(
    query_id: str, text: str, source: str, intent: str | None, cluster: str
) -> dict[str, Any]:
    return {
        "query_id": query_id,
        "text": text,
        "intent": intent,
        "source": source,
        "cluster_id": cluster,
        "response": f"reference for {query_id}" if source == "bitext" else None,
    }


def make_rows(
    split: str, per_intent: dict[str, int], arena: int
) -> list[dict[str, Any]]:
    """Every cluster holds two rows; half the clusters are live."""
    rows = []
    for source, intent, n in [
        *(("bitext", name, n) for name, n in per_intent.items()),
        ("arena", None, arena),
    ]:
        for i in range(n):
            for twin in range(2):
                query_id = f"{source}-{split}-{intent}-{i}-{twin}"
                whose = "my" if i % 2 else "the"
                text = f"please explain {whose} question about {intent} {i} {twin}"
                rows.append(
                    query(
                        query_id, text, source, intent, f"{source}-{split}-{intent}-{i}"
                    )
                )
    return rows


def make_data(
    root: Path, splits: dict[str, list[dict[str, Any]]], replay: Sequence[str] = ()
) -> Path:
    """A data directory with split files, a manifest, cached vectors, the classifier and an unreadable replay file."""
    paths = Paths(root)
    paths.processed.mkdir(parents=True)
    paths.manifest.parent.mkdir(parents=True)
    listed = []
    texts = []
    for split, rows in splits.items():
        pd.DataFrame(rows).to_parquet(paths.prepared(f"queries_{split}"))
        texts += [r["text"] for r in rows]
        listed += [
            {
                "source": r["source"],
                "row_id": r["query_id"],
                "split": "replay" if r["query_id"] in replay else split,
            }
            for r in rows
        ]
    pd.DataFrame(listed).to_parquet(paths.manifest)
    paths.prepared("replay_test").write_bytes(b"not a parquet file")
    EmbeddingCache(paths.embeddings / model_slug(EMBEDDING_MODEL), EMBEDDING_MODEL).add(
        texts, FakeEncoder()
    )
    LiveDataModel(EMBEDDING_MODEL, np.array([10.0, -10.0]), 0.0, 0.5, 1.0).write(
        root / "classifier.json"
    )
    words = "please explain my the question about where is order " + " ".join(
        INTENTS
    ).replace("_", " ")
    EnglishVocabulary.build([words], "tests", "").write(root / "vocabulary.json")
    return root


@pytest.fixture(scope="module")
def full_data(tmp_path_factory: pytest.TempPathFactory) -> Path:
    even = dict.fromkeys(INTENTS, 200)
    return make_data(
        tmp_path_factory.mktemp("pool") / "data",
        {
            "train": make_rows("train", even, 480),
            "validation": make_rows("validation", {**even, "track_order": 2}, 110),
            "test": make_rows("test", even, 110),
        },
    )


def run(root: Path, out: Path, seed: int = 42, **kwargs: Any) -> pd.DataFrame:
    config = load_config(CONFIG).model_copy(update={"pool_seed": seed})
    export(root, label_settings(root), config, OLLAMA, out, **kwargs)
    return pq.read_table(out).to_pandas()


@pytest.fixture(scope="module")
def full_pool(
    full_data: Path, tmp_path_factory: pytest.TempPathFactory
) -> pd.DataFrame:
    return run(full_data, tmp_path_factory.mktemp("out") / "pool.parquet")


def test_the_pool_has_the_requested_mix(
    full_data: Path, full_pool: pd.DataFrame
) -> None:
    assert Counter(zip(full_pool["split"], full_pool["source"], strict=True)) == {
        ("train", "bitext"): 933,
        ("train", "arena"): 467,
        ("validation", "bitext"): 200,
        ("validation", "arena"): 100,
        ("test", "bitext"): 200,
        ("test", "arena"): 100,
    }
    manifest = pq.read_table(Paths(full_data).manifest).to_pandas()
    listed = manifest.set_index("row_id")["split"]
    assert (listed.loc[full_pool["query_id"]].to_numpy() == full_pool["split"]).all()
    assert full_pool["cluster_id"].is_unique


def test_a_trial_sees_the_pool_s_own_mix(full_pool: pd.DataFrame) -> None:
    whole = Counter(zip(full_pool["split"], full_pool["source"], strict=True))
    trial = full_pool.head(120)
    assert len(trial) == 120
    for key, count in Counter(
        zip(trial["split"], trial["source"], strict=True)
    ).items():
        assert abs(count / 120 - whole[key] / len(full_pool)) < 0.02, key


def test_an_intent_with_few_clusters_gives_what_it_has(full_pool: pd.DataFrame) -> None:
    rows = full_pool[
        (full_pool["split"] == "validation") & (full_pool["source"] == "bitext")
    ]
    counts = Counter(rows["intent"])
    assert counts.pop("track_order") == 2
    assert sum(counts.values()) == 198
    assert max(counts.values()) - min(counts.values()) <= 1


def test_the_pool_export_is_reproducible(
    full_data: Path, full_pool: pd.DataFrame, tmp_path: Path
) -> None:
    again = run(full_data, tmp_path / "again.parquet")
    other = run(full_data, tmp_path / "other.parquet", seed=7)
    pd.testing.assert_frame_equal(again, full_pool)
    assert list(other["query_id"]) != list(full_pool["query_id"])


SMALL_QUOTAS = {s: {"bitext": 2, "arena": 1} for s in ("train", "validation", "test")}


def small_splits() -> dict[str, list[dict[str, Any]]]:
    return {s: make_rows(s, {"review": 2}, 2) for s in SMALL_QUOTAS}


def test_bitext_rows_carry_the_dataset_s_reference_answer(
    full_pool: pd.DataFrame,
) -> None:
    for row in full_pool.to_dict("records"):
        if row["source"] == "bitext":
            assert row["reference"] == f"reference for {row['query_id']}"
            assert row["reference"] not in row["messages"]
        else:
            assert pd.isna(row["reference"])


def test_the_pool_never_holds_a_replay_query(tmp_path: Path) -> None:
    splits = small_splits()
    held_out = splits["test"][0]["query_id"]
    bad = make_data(tmp_path / "bad", splits, replay=[held_out])
    with pytest.raises(PoolError, match=held_out):
        run(bad, tmp_path / "bad.parquet", quotas=SMALL_QUOTAS)
    assert not (tmp_path / "bad.parquet").exists()
    # The replay file is unreadable, so this also shows that it is never opened.
    good = make_data(tmp_path / "good", splits)
    assert len(run(good, tmp_path / "good.parquet", quotas=SMALL_QUOTAS)) == 9


async def test_a_live_question_is_labelled_with_the_gateway_s_instruction(
    full_pool: pd.DataFrame,
) -> None:
    system = load_config(CONFIG).bitext_system_prompt
    for live in (True, False):
        rows = full_pool[
            (full_pool["live"] == live) & (full_pool["source"] == "bitext")
        ]
        messages = json.loads(rows.iloc[0]["messages"])
        decision = LiveDecision(live=live, score=0.5, reason="classified")
        async with running_gateway(live_data=FixedClassifier(decision)) as gw:
            response = await gw.client.post(
                "/v1/chat/completions",
                headers=gw.auth(),
                json={
                    "messages": [{"role": "system", "content": system}, messages[-1]]
                },
            )
            assert response.status_code == 200
            sent = gw.provider.calls[-1].message_dicts()
        assert messages == sent
        assert len(messages) == (3 if live else 2)


def test_questions_the_gateway_answers_itself_are_left_out(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import export_router_pool

    splits = small_splits()
    for i in range(3):
        named = query(
            f"named-{i}",
            "where is order #88213?" + "?" * i,
            "bitext",
            "track_order",
            f"c-{i}",
        )
        splits["train"].append(named)
    root = make_data(tmp_path / "data", splits)
    monkeypatch.setattr(
        export_router_pool, "LabelSettings", lambda: label_settings(root)
    )
    monkeypatch.setattr(export_router_pool, "read_ollama", lambda url: OLLAMA)
    monkeypatch.setattr(
        export_router_pool, "export", functools.partial(export, quotas=SMALL_QUOTAS)
    )
    assert (
        export_router_pool.main(["--data-dir", str(root), "--config", str(CONFIG)]) == 0
    )
    pool = pq.read_table(root / "processed" / "router_pool.parquet").to_pandas()
    assert not pool["query_id"].str.startswith("named").any()
    assert (
        "answered by the gateway itself: train 3, validation 0, test 0"
        in capsys.readouterr().out
    )


def test_a_model_that_is_not_pulled_stops_the_export(tmp_path: Path) -> None:
    root = make_data(tmp_path / "data", small_splits())
    out = tmp_path / "pool.parquet"
    ollama = OllamaModels("0.40.22", {"test:large": "bbbb"})
    with pytest.raises(PoolError, match="test:small is not pulled"):
        export(
            root, label_settings(root), load_config(CONFIG), ollama, out, SMALL_QUOTAS
        )
    assert not out.exists()


def test_the_pool_records_models_and_digests(tmp_path: Path) -> None:
    root = make_data(tmp_path / "data", small_splits())
    run(root, tmp_path / "pool.parquet", quotas=SMALL_QUOTAS)
    settings = read_settings(tmp_path / "pool.parquet")
    assert settings["small"] == {"model": "test:small", "digest": "aaaa"}
    assert settings["large"] == {"model": "test:large", "digest": "bbbb"}
    judge = load_config(CONFIG).judge
    assert settings["judge"]["model"] == judge.model
    assert settings["judge"]["revision"] == judge.revision


def test_ollama_digests_are_read_without_loading_a_model() -> None:
    asked = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        if request.url.path == "/api/version":
            return httpx.Response(200, json={"version": "1.2.3"})
        return httpx.Response(200, json={"models": [{"name": "m:1b", "digest": "d1"}]})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    assert read_ollama("http://o.test/v1", client) == OllamaModels(
        "1.2.3", {"m:1b": "d1"}
    )
    assert asked == ["/api/version", "/api/tags"]


def test_a_candidate_must_be_a_known_judge(tmp_path: Path) -> None:
    text = CONFIG.read_text(encoding="utf-8")
    path = tmp_path / "config.yaml"
    path.write_text(text.replace("[rubric-14b,", "[rubric-32b,"), encoding="utf-8")
    with pytest.raises(LabellingConfigError, match="candidates names rubric-32b"):
        load_config(path)


def test_a_missing_config_key_is_named(tmp_path: Path) -> None:
    text = CONFIG.read_text(encoding="utf-8").replace("order_seed: 43\n", "")
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(LabellingConfigError, match="order_seed"):
        load_config(path)
