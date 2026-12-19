"""The data pipeline (add-datasets-and-splits) on synthetic data: no network, no model, no mps, no Ollama."""

import hashlib
import json
import re
import shutil
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace

import datasets
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from pydantic import ValidationError

from scripts import download_bitext, download_datasets, prepare_datasets
from tokensaver.data import (
    card,
    cluster,
    embed,
    fingerprints,
    leakage,
    memory,
    pipeline,
    revisions,
    sources,
    split_step,
    splits,
)
from tokensaver.data.memory import DEFAULT_LIMIT_BYTES, run_step_cli
from tokensaver.data.settings import DataSettings

# --- Settings --------------------------------------------------------------------------------------------


def test_a_batch_size_above_32_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EMBEDDING_MODEL", "some/model")
    monkeypatch.setenv("EMBEDDING_BATCH_SIZE", "64")
    with pytest.raises(ValidationError) as excinfo:
        DataSettings(_env_file=None)  # type: ignore[call-arg]
    message = str(excinfo.value)
    assert "EMBEDDING_BATCH_SIZE" in message
    assert "32" in message

    monkeypatch.setenv("EMBEDDING_BATCH_SIZE", "32")
    assert DataSettings(_env_file=None).embedding_batch_size == 32  # type: ignore[call-arg]


def test_the_embed_step_refuses_a_batch_size_above_32_and_embeds_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The step-level half of "A batch size above 32 is refused"."""
    monkeypatch.chdir(tmp_path)  # no .env here
    monkeypatch.setenv("EMBEDDING_MODEL", "some/model")
    monkeypatch.setenv("EMBEDDING_BATCH_SIZE", "64")

    def must_not_run(*args: object, **kwargs: object) -> dict[str, object]:
        raise AssertionError("the embed step ran")

    monkeypatch.setattr(pipeline, "embed", must_not_run)

    assert prepare_datasets.main(["--data-dir", str(tmp_path / "data"), "embed"]) != 0
    err = capsys.readouterr().err
    assert "EMBEDDING_BATCH_SIZE" in err
    assert "32" in err
    assert not (tmp_path / "data" / "processed" / ".steps" / "embed.json").exists()


# --- Memory limit ----------------------------------------------------------------------------------------


def test_a_run_over_the_memory_limit_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    steps = tmp_path / ".steps"
    one_mib = 1024**2

    code = run_step_cli("prepare", lambda: {"rows": 1}, steps_dir=steps, limit=one_mib)

    assert code != 0
    err = capsys.readouterr().err
    assert "'prepare'" in err
    assert "1.0 MiB" in err  # the limit
    assert re.search(r"peaked at [\d,.]+ MiB", err)  # the measured peak
    assert not (steps / "prepare.json").exists()

    # Under a generous limit the same step is recorded as complete.
    assert (
        run_step_cli(
            "prepare", lambda: {"rows": 1}, steps_dir=steps, limit=DEFAULT_LIMIT_BYTES
        )
        == 0
    )
    record = json.loads((steps / "prepare.json").read_text())
    assert record["rows"] == 1
    assert 0 < record["peak_bytes"] <= DEFAULT_LIMIT_BYTES

    # The same through the command line, with `--max-memory-mb 1`.
    monkeypatch.setattr(pipeline, "prepare", lambda paths, seed: {"rows": 2})
    data_dir = tmp_path / "data"
    assert (
        prepare_datasets.main(
            ["--data-dir", str(data_dir), "--max-memory-mb", "1", "prepare"]
        )
        != 0
    )
    assert "over the memory limit of 1.0 MiB" in capsys.readouterr().err
    assert not (data_dir / "processed" / ".steps" / "prepare.json").exists()


# --- Pinned downloads (the Hub is faked: no network) -----------------------------------------------------


class FakeHub:
    """A dataset hub whose newest commit is `newest`; it serves any commit asked for by name."""

    def __init__(self, newest: str, license_id: object) -> None:
        self.newest, self.license_id = newest, license_id
        self.downloads: list[tuple[str, str]] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        hub = self

        class FakeApi:
            def dataset_info(
                self, dataset_id: str, revision: str | None = None
            ) -> SimpleNamespace:
                return SimpleNamespace(
                    sha=revision or hub.newest, card_data={"license": hub.license_id}
                )

        def fake_download(
            repo_id: str,
            filename: str,
            *,
            repo_type: str,
            revision: str,
            local_dir: Path,
        ) -> str:
            hub.downloads.append((filename, revision))
            path = Path(local_dir) / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                'id,prompt\n1,"[""hi""]"\n2,"[""multi\nline""]"\n', encoding="utf-8"
            )
            return str(path)

        monkeypatch.setattr(revisions, "HfApi", FakeApi)
        monkeypatch.setattr(revisions, "hf_hub_download", fake_download)


def test_each_download_records_its_pinned_revision_and_licence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_network: None
) -> None:
    hub = FakeHub(newest="c1", license_id="apache-2.0")
    hub.install(monkeypatch)

    download_datasets.download("arena", tmp_path, revision=None)

    assert hub.downloads == [("train.csv", "c1")]
    record = json.loads((tmp_path / "REVISION").read_text())
    assert record["dataset"] == "lmarena-ai/arena-human-preference-55k"
    assert record["revision"] == "c1"
    assert record["license"] == "apache-2.0"
    assert record["rows"] == 2  # the quoted newline does not count as a row
    assert record["files"]["train.csv"]["sha256"] == revisions.sha256_file(
        tmp_path / "train.csv"
    )


def test_a_rerun_keeps_the_pinned_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_network: None
) -> None:
    hub = FakeHub(newest="c1", license_id="apache-2.0")
    hub.install(monkeypatch)
    download_datasets.download("arena", tmp_path, revision=None)

    hub.newest = "c2"
    download_datasets.download("arena", tmp_path, revision=None)

    assert hub.downloads[-1] == ("train.csv", "c1")
    assert json.loads((tmp_path / "REVISION").read_text())["revision"] == "c1"

    # Asking for a commit by name is the only way to move.
    download_datasets.download("arena", tmp_path, revision="c2")
    assert json.loads((tmp_path / "REVISION").read_text())["revision"] == "c2"

    # Bitext follows the same rule.
    bitext_dir = tmp_path / "bitext"
    bitext_dir.mkdir()
    (bitext_dir / "REVISION").write_text(json.dumps({"revision": "c1"}))
    loaded: list[str] = []

    class FakeSplit:
        def to_parquet(self, path: str) -> None:
            Path(path).write_bytes(b"")

        def select_columns(self, columns: list[str]) -> "FakeSplit":
            return self

        def to_list(self) -> list[dict[str, str]]:
            return [{"intent": "get_refund", "category": "REFUND"}]

    def fake_load_dataset(dataset_id: str, *, revision: str, split: str) -> FakeSplit:
        loaded.append(revision)
        return FakeSplit()

    monkeypatch.setattr(datasets, "load_dataset", fake_load_dataset)
    download_bitext.download(download_bitext.DATASET_ID, bitext_dir, revision=None)
    assert loaded == ["c1"]
    record = json.loads((bitext_dir / "REVISION").read_text())
    assert record["revision"] == "c1"
    assert record["parquet"] == "bitext-c1.parquet"


# --- Prepared datasets -----------------------------------------------------------------------------------


def _arena_row(
    arena_id: int, prompt: object, responses: object = None
) -> dict[str, object]:
    as_json = json.dumps(prompt) if isinstance(prompt, list) else prompt
    resp = json.dumps(
        responses
        if responses is not None
        else ["ok"] * (len(prompt) if isinstance(prompt, list) else 1)
    )
    return {"id": arena_id, "prompt": as_json, "response_a": resp}


ENGLISH = "How do I reset the password on my account after I forgot it?"


def test_bitext_keeps_every_row() -> None:
    rows = pd.DataFrame(
        {
            "flags": ["B", "BL", "B"],
            "instruction": [
                "cancel order {{Order Number}}",
                "i want a refund",
                "track my order",
            ],
            "category": ["ORDER", "REFUND", "ORDER"],
            "intent": ["cancel_order", "get_refund", "track_order"],
            "response": ["a", "b", "c"],
        }
    )

    queries = sources.bitext_queries(rows)

    assert list(queries["query_id"]) == ["bitext-0", "bitext-1", "bitext-2"]
    assert list(queries["text"]) == list(rows["instruction"])
    assert list(queries["intent"]) == list(rows["intent"])
    assert list(queries["category"]) == list(rows["category"])
    assert list(queries["stratum"]) == list(rows["intent"])


def test_arena_keeps_only_english_first_turn_prompts() -> None:
    chunk = pd.DataFrame(
        [
            _arena_row(
                1,
                [ENGLISH, "And what if I no longer have access to that email address?"],
            ),
            _arena_row(
                2,
                [
                    "Comment puis-je réinitialiser le mot de passe de mon compte bancaire ?"
                ],
            ),
            _arena_row(3, "[not json"),
            _arena_row(4, ["   ", "second turn"]),
            _arena_row(
                5, ["Please summarise this long English document for me. " * 50]
            ),
        ]
    )
    assert len(chunk["prompt"][4]) > 2_000

    prepared = sources.prepare_arena([chunk])

    assert [q["query_id"] for q in prepared.queries] == ["arena-1"]
    assert prepared.queries[0]["text"] == ENGLISH
    assert prepared.dropped == {
        "not_english": 1,
        "unparseable": 1,
        "empty": 1,
        "too_long": 1,
    }
    assert prepared.rows == 5


def test_multi_turn_chats_keep_every_turn() -> None:
    users = [
        ENGLISH,
        "And if the reset email never arrives?",
        "Thanks, can I also change my username?",
    ]
    assistants = ["Use the reset link.", "Check the spam folder.", "Yes, in settings."]
    chunk = pd.DataFrame(
        [
            _arena_row(7, users, assistants),
            _arena_row(8, ["Where can I see my last invoice please?"]),
        ]
    )

    prepared = sources.prepare_arena([chunk])

    assert len(prepared.chats) == 1
    chat = prepared.chats[0]
    assert chat["chat_id"] == "arena-7"
    assert chat["n_turns"] == 3
    assert chat["turns"] == [
        {"user": u, "assistant": a} for u, a in zip(users, assistants, strict=True)
    ]


def test_the_qqp_sample_is_reproducible() -> None:
    n = 50_000
    frames = {
        "train": pd.DataFrame(
            {
                "idx": range(n),
                "question1": [f"q{i}" for i in range(n)],
                "question2": [f"p{i}" for i in range(n)],
                "label": [i % 2 for i in range(n)],
            }
        ),
        "validation": pd.DataFrame(
            {
                "idx": range(100),
                "question1": ["v"] * 100,
                "question2": ["w"] * 100,
                "label": [0] * 100,
            }
        ),
    }
    pairs = sources.qqp_pairs(frames)
    shuffled = pairs.sample(frac=1.0, random_state=3)  # input order must not matter

    first = sources.sample_qqp(pairs, seed=42)
    second = sources.sample_qqp(shuffled, seed=42)
    other = sources.sample_qqp(pairs, seed=43)

    assert len(first) == 40_000
    assert first["qqp_id"].is_unique
    assert list(first["qqp_id"]) == list(second["qqp_id"])
    assert set(first["qqp_id"]) != set(other["qqp_id"])


# --- Embeddings (a fake encoder: no model, no torch) ------------------------------------------------------


class FakeEncoder:
    """Deterministic unit vectors from the text's hash; counts every text it is asked to embed."""

    dim = 8

    def __init__(self) -> None:
        self.encoded: list[str] = []

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        self.encoded.extend(texts)
        rows = []
        for text in texts:
            seed = int(hashlib.sha256(text.encode()).hexdigest()[:8], 16)
            v = np.random.default_rng(seed).normal(size=self.dim)
            rows.append(v / np.linalg.norm(v))
        return np.asarray(rows, dtype=np.float32)


def _write_prepared_texts(
    paths: pipeline.Paths,
    bitext: list[str],
    arena: list[str],
    qqp: list[tuple[str, str]],
) -> None:
    paths.processed.mkdir(parents=True, exist_ok=True)
    pq.write_table(
        pa.table(
            {"query_id": [f"bitext-{i}" for i in range(len(bitext))], "text": bitext}
        ),
        paths.prepared("bitext_queries"),
    )
    pq.write_table(
        pa.table(
            {"query_id": [f"arena-{i}" for i in range(len(arena))], "text": arena}
        ),
        paths.prepared("arena_queries"),
    )
    pq.write_table(
        pa.table(
            {
                "qqp_id": [f"qqp-train-{i}" for i in range(len(qqp))],
                "question1": [a for a, _ in qqp],
                "question2": [b for _, b in qqp],
            }
        ),
        paths.prepared("qqp_pairs"),
    )


def test_embeddings_are_reused_not_recomputed(tmp_path: Path, no_network: None) -> None:
    paths = pipeline.Paths(tmp_path / "data")
    _write_prepared_texts(
        paths,
        bitext=[
            "cancel my order",
            "i want a refund",
            "cancel my order",
        ],  # an exact duplicate
        arena=["what is the capital of France?"],
        qqp=[("How do I learn Python?", "What is the best way to learn Python?")],
    )
    settings = DataSettings(_env_file=None, embedding_model="fake/model")  # type: ignore[call-arg]

    first_encoder = FakeEncoder()
    first = pipeline.embed(paths, settings, encoder=first_encoder)
    assert first["embedded"] == 5  # distinct texts
    assert len(first_encoder.encoded) == 5

    cache_dir = paths.embeddings / embed.model_slug("fake/model")
    texts = pipeline.embedding_texts(paths)
    before = embed.EmbeddingCache(cache_dir, "fake/model").vectors(texts)

    second_encoder = FakeEncoder()
    second = pipeline.embed(paths, settings, encoder=second_encoder)
    assert second["embedded"] == 0
    assert second_encoder.encoded == []

    after = embed.EmbeddingCache(cache_dir, "fake/model").vectors(texts)
    assert np.array_equal(before, after)
    assert np.allclose(np.linalg.norm(after, axis=1), 1.0)


# --- Near-duplicate clusters -----------------------------------------------------------------------------


def _vectors_with_gram(gram: np.ndarray) -> np.ndarray:
    """Unit vectors whose pairwise cosines are exactly `gram`."""
    return np.linalg.cholesky(gram).astype(np.float32)


def test_near_duplicates_share_a_cluster() -> None:
    # a-b and b-c at 0.99, a-c at 0.97 (linked only through b); d below 0.98 with each (0.975 with b).
    gram = np.array(
        [
            [1.000, 0.990, 0.970, 0.950],
            [0.990, 1.000, 0.990, 0.975],
            [0.970, 0.990, 1.000, 0.960],
            [0.950, 0.975, 0.960, 1.000],
        ]
    )
    vectors = _vectors_with_gram(gram)
    assert cluster.THRESHOLD == 0.98

    ids = cluster.cluster_ids(["a", "b", "c", "d"], vectors, block_rows=2)

    assert ids[:3] == ["a", "a", "a"]
    assert ids[3] == "d"


def test_cluster_ids_do_not_depend_on_row_order() -> None:
    rng = np.random.default_rng(0)
    centres = rng.normal(size=(30, 16))
    rows, ids = [], []
    for c, centre in enumerate(centres):
        for k in range(int(rng.integers(1, 6))):
            v = centre + rng.normal(scale=0.05, size=16)
            rows.append(v / np.linalg.norm(v))
            ids.append(f"bitext-{c * 10 + k}")
    vectors = np.asarray(rows, dtype=np.float32)

    first = dict(zip(ids, cluster.cluster_ids(ids, vectors, block_rows=7), strict=True))
    order = rng.permutation(len(ids))
    shuffled_ids = [ids[i] for i in order]
    second = dict(
        zip(
            shuffled_ids,
            cluster.cluster_ids(shuffled_ids, vectors[order], block_rows=5),
            strict=True,
        )
    )

    assert first == second
    members: dict[str, list[str]] = {}
    for query_id, cluster_id in first.items():
        members.setdefault(cluster_id, []).append(query_id)
    assert all(cluster_id == min(group) for cluster_id, group in members.items())
    assert (
        len(members) == 30
    )  # one cluster per planted centre: "bitext-10" sorts before "bitext-2"


# --- Synthetic queries with planted clusters --------------------------------------------------------------

INTENT_ROWS = {
    "cancel_order": 2_600,
    "change_order": 1_500,
    "get_refund": 2_300,
    "track_order": 1_900,
}
ARENA_ROWS = 4_000


def synthetic_queries(seed: int = 0, dim: int = 64) -> tuple[pd.DataFrame, np.ndarray]:
    """Bitext (4 intents) and Arena queries in planted clusters of 1 to 4 near-copies, plus their vectors.

    Clusters are single-source and single-intent except a few planted mixed ones (Bitext+Arena, and two
    intents), which the replay holdout must skip. Random 64-dimensional centres are far below 0.98 apart.
    """
    rng = np.random.default_rng(seed)
    rows: list[dict[str, str]] = []
    vectors: list[np.ndarray] = []

    def plant(members: list[tuple[str, str, str]]) -> None:
        centre = rng.normal(size=dim)
        centre /= np.linalg.norm(centre)
        for source, query_id, stratum in members:
            v = centre + rng.normal(
                scale=0.005, size=dim
            )  # near-copies: cosine about 0.998
            vectors.append(v / np.linalg.norm(v))
            rows.append(
                {
                    "query_id": query_id,
                    "source": source,
                    "stratum": stratum,
                    "text": f"text of {query_id}",
                }
            )

    counter = {"bitext": 0, "arena": 0}

    def next_id(source: str) -> str:
        counter[source] += 1
        return f"{source}-{counter[source] - 1}"

    for intent, n in INTENT_ROWS.items():
        left = n
        while left:
            size = min(left, int(rng.integers(1, 5)))
            plant([("bitext", next_id("bitext"), intent) for _ in range(size)])
            left -= size
    left = ARENA_ROWS
    while left:
        size = min(left, int(rng.integers(1, 5)))
        plant([("arena", next_id("arena"), "arena") for _ in range(size)])
        left -= size
    for _ in range(5):  # mixed clusters
        plant(
            [
                ("bitext", next_id("bitext"), "get_refund"),
                ("arena", next_id("arena"), "arena"),
            ]
        )
        plant(
            [
                ("bitext", next_id("bitext"), "cancel_order"),
                ("bitext", next_id("bitext"), "track_order"),
            ]
        )

    frame = pd.DataFrame(rows)
    x = np.asarray(vectors, dtype=np.float32)
    frame["cluster"] = cluster.cluster_ids(frame["query_id"].tolist(), x)
    return frame, x


@pytest.fixture(scope="module")
def planted() -> tuple[pd.DataFrame, np.ndarray]:
    return synthetic_queries()


def _assign_all(queries: pd.DataFrame, seed: int) -> pd.Series:
    replay = splits.draw_replay(queries, seed)
    rest = queries[~queries["query_id"].isin(replay)]
    assigned = splits.grouped_split(rest, seed)
    return pd.concat([assigned, pd.Series(splits.REPLAY, index=sorted(replay))])


# --- Replay holdout and splits ----------------------------------------------------------------------------


def test_replay_set_has_the_requested_size_and_final_subset(
    planted: tuple[pd.DataFrame, np.ndarray],
) -> None:
    queries, _ = planted
    replay_ids = splits.draw_replay(queries, seed=42)
    replay = queries[queries["query_id"].isin(replay_ids)]

    assert (replay["source"] == "bitext").sum() == 2_000
    assert (replay["source"] == "arena").sum() == 1_000
    bitext = queries[queries["source"] == "bitext"]
    for intent, n in bitext["stratum"].value_counts().items():
        share = 2_000 * n / len(bitext)
        assert abs((replay["stratum"] == intent).sum() - share) <= 1, intent
    # Whole clusters only, and never a mixed-source cluster.
    touched = queries[queries["cluster"].isin(replay["cluster"])]
    assert set(touched["query_id"]) == replay_ids
    assert replay.groupby("cluster")["source"].nunique().max() == 1

    final = splits.final_subset(replay, seed=42)
    in_final = replay[replay["query_id"].isin(final)]
    assert (in_final["source"] == "bitext").sum() == 667
    assert (in_final["source"] == "arena").sum() == 333
    assert splits.final_subset(replay, seed=42) == final
    assert (
        splits.draw_replay(queries.sample(frac=1.0, random_state=1), seed=42)
        == replay_ids
    )


def test_no_cluster_appears_in_two_splits(
    planted: tuple[pd.DataFrame, np.ndarray],
) -> None:
    queries, _ = planted
    assigned = _assign_all(queries, seed=42)
    split_of = queries["query_id"].map(assigned)

    assert split_of.notna().all()
    assert (
        queries.assign(split=split_of).groupby("cluster")["split"].nunique().max() == 1
    )
    assert set(split_of) == {"train", "validation", "test", "replay"}


def test_each_stratum_is_split_close_to_70_15_15(
    planted: tuple[pd.DataFrame, np.ndarray],
) -> None:
    queries, _ = planted
    assigned = _assign_all(queries, seed=42)
    rest = queries[queries["query_id"].map(assigned) != splits.REPLAY]

    table = splits.check_balance(rest, assigned)

    assert (table["largest"] <= 0.15).all()
    for split_name, target in zip(splits.SPLITS, splits.TARGETS, strict=True):
        assert (table[split_name] - target).abs().max() <= 0.02, split_name


def _stratum_with_big_cluster(share: float, n: int = 200) -> pd.DataFrame:
    """One intent of `n` queries whose first `share` share one cluster (the rest singletons), plus another intent."""
    big = int(share * n)
    rows = [
        {
            "query_id": f"bitext-{i:04d}",
            "stratum": "get_refund",
            "cluster": "bitext-0000" if i < big else f"bitext-{i:04d}",
        }
        for i in range(n)
    ] + [
        {
            "query_id": f"bitext-{i:04d}",
            "stratum": "track_order",
            "cluster": f"bitext-{i:04d}",
        }
        for i in range(n, 2 * n)
    ]
    return pd.DataFrame(rows)


def test_a_cluster_larger_than_the_validation_or_test_share_goes_to_train() -> None:
    queries = _stratum_with_big_cluster(0.40)

    assigned = splits.grouped_split(queries, seed=3)

    assert assigned["bitext-0000"] == "train"
    assert set(assigned[[f"bitext-{i:04d}" for i in range(80)]]) == {"train"}
    table = splits.check_balance(queries, assigned)
    assert table.loc["get_refund", "validation"] >= 0.10
    assert table.loc["get_refund", "test"] >= 0.10


def test_a_stratum_whose_largest_cluster_does_not_fit_in_train_fails_the_run() -> None:
    queries = _stratum_with_big_cluster(0.80)
    assigned = splits.grouped_split(queries, seed=3)

    with pytest.raises(splits.SplitToleranceError) as excinfo:
        splits.check_balance(queries, assigned)

    message = str(excinfo.value)
    assert "get_refund" in message
    assert "largest cluster 80.0%" in message
    assert "track_order" not in message


def test_split_shares_are_checked_before_writing() -> None:
    queries = pd.DataFrame(
        {
            "query_id": [f"arena-{i:03d}" for i in range(100)],
            "stratum": "arena",
            "cluster": [f"arena-{i:03d}" for i in range(100)],
        }
    )
    assigned = pd.Series(
        ["train"] * 77 + ["validation"] * 15 + ["test"] * 8,
        index=queries["query_id"].to_numpy(),
    )

    with pytest.raises(splits.SplitToleranceError) as excinfo:
        splits.check_balance(queries, assigned)

    assert "arena (train/validation/test 77.0%/15.0%/8.0%)" in str(excinfo.value)


def test_a_multi_turn_chat_follows_the_split_of_its_first_turn() -> None:
    query_split = {"arena-1": "train", "arena-2": "test", "arena-3": splits.REPLAY}

    assigned, left_out = splits.assign_chats(
        ["arena-1", "arena-2", "arena-3", "arena-4"], query_split
    )

    assert assigned == {"arena-1": "train", "arena-2": "test"}
    assert left_out == {"first_turn_in_replay": 1, "first_turn_not_a_query": 1}


def test_no_question_cluster_spans_two_qqp_splits() -> None:
    rng = np.random.default_rng(5)
    # 6,000 questions in 4,000 clusters; 3,000 pairs drawn among them, so many pairs share clusters.
    question_cluster = [f"q{int(c):05d}" for c in rng.integers(0, 4_000, size=6_000)]
    first = rng.integers(0, 6_000, size=3_000)
    second = rng.integers(0, 6_000, size=3_000)
    pairs = pd.DataFrame(
        {
            "qqp_id": [f"qqp-train-{i}" for i in range(3_000)],
            "label": (rng.random(3_000) < 0.37).astype(int),
            "cluster1": [question_cluster[i] for i in first],
            "cluster2": [question_cluster[i] for i in second],
        }
    )
    # Keep the question graph sparse enough to split: only pairs within a band of nearby clusters.
    pairs = pairs[
        (
            pairs["cluster1"].str[1:].astype(int)
            - pairs["cluster2"].str[1:].astype(int)
        ).abs()
        < 3
    ].reset_index(drop=True)
    pairs = pd.concat(
        [
            pairs,
            pd.DataFrame(
                {
                    "qqp_id": [f"qqp-validation-{i}" for i in range(2_000)],
                    "label": (rng.random(2_000) < 0.37).astype(int),
                    "cluster1": [f"s{i:05d}" for i in range(2_000)],
                    "cluster2": [
                        f"t{i // 2:05d}" for i in range(2_000)
                    ],  # pairs of pairs share a cluster
                }
            ),
        ],
        ignore_index=True,
    )

    assigned = pairs["qqp_id"].map(splits.qqp_split(pairs, seed=42)["split"])

    per_cluster = pd.concat(
        [
            pd.DataFrame({"cluster": pairs["cluster1"], "split": assigned}),
            pd.DataFrame({"cluster": pairs["cluster2"], "split": assigned}),
        ]
    )
    assert per_cluster.groupby("cluster")["split"].nunique().max() == 1
    overall = pairs["label"].mean()
    for split_name, labels in pairs["label"].groupby(assigned):
        assert abs(labels.mean() - overall) <= 0.02, split_name


# --- The split step end to end, on a synthetic data directory ---------------------------------------------

MODEL = "planted/model"


class PlantedEncoder:
    """Returns the planted vector of each text."""

    def __init__(self, vectors: dict[str, np.ndarray]) -> None:
        self.vectors = vectors
        self.dim = len(next(iter(vectors.values())))

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        return np.asarray([self.vectors[t] for t in texts], dtype=np.float32)


def _unit(rng: np.random.Generator, dim: int = 64) -> np.ndarray:
    v = rng.normal(size=dim)
    return v / np.linalg.norm(v)


def _near(rng: np.random.Generator, centre: np.ndarray) -> np.ndarray:
    v = centre + rng.normal(scale=0.005, size=len(centre))
    return v / np.linalg.norm(v)


def make_data_dir(root: Path) -> pipeline.Paths:
    """Raw files, prepared datasets, step records and a filled embedding cache, as `prepare` and `embed` leave them."""
    paths = pipeline.Paths(root)
    rng = np.random.default_rng(11)
    queries, x = synthetic_queries()
    planted = dict(zip(queries["text"], x, strict=True))

    # Raw files and REVISION records.
    for source, files in {
        "bitext": ["bitext-abc.parquet"],
        "arena": ["train.csv"],
        "qqp": ["qqp/train-00000-of-00001.parquet"],
    }.items():
        for name in files:
            path = paths.raw / source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(f"raw {source} {name}".encode())
        record = {
            "dataset": f"test/{source}",
            "revision": f"sha-{source}",
            "license": "test-licence",
            "rows": 1,
        }
        if source == "bitext":
            record["parquet"] = files[0]
        else:
            record["files"] = {name: {"rows": 1} for name in files}
        (paths.raw / source / "REVISION").write_text(json.dumps(record))

    # Prepared datasets.
    b = queries[queries["source"] == "bitext"]
    a = queries[queries["source"] == "arena"]
    tables = {
        "bitext_queries": pa.table(
            {
                "query_id": b["query_id"].tolist(),
                "text": b["text"].tolist(),
                "intent": b["stratum"].tolist(),
                "category": ["X"] * len(b),
                "response": ["r"] * len(b),
                "stratum": b["stratum"].tolist(),
            }
        ),
        "arena_queries": pa.table(
            {
                "query_id": a["query_id"].tolist(),
                "text": a["text"].tolist(),
                "arena_id": [int(i.split("-")[1]) for i in a["query_id"]],
                "stratum": a["stratum"].tolist(),
            }
        ),
    }
    chat_ids = list(a["query_id"][:300]) + [
        f"arena-{900_000 + i}" for i in range(20)
    ]  # 20 first turns not queries
    tables["arena_chats"] = pa.Table.from_pylist(
        [
            {
                "chat_id": c,
                "arena_id": int(c.split("-")[1]),
                "n_turns": 2,
                "turns": [
                    {"user": "u1", "assistant": "a1"},
                    {"user": "u2", "assistant": None},
                ],
            }
            for c in chat_ids
        ]
    )
    questions, pairs = [], []
    for c in range(2_000):
        centre = _unit(rng)
        qa, qb = f"question {c} a", f"question {c} b"
        planted[qa], planted[qb] = _near(rng, centre), _near(rng, centre)
        questions += [qa, qb]
        pairs.append((qa, qb))
    pairs += [
        (f"question {2 * k} a", f"question {2 * k + 1} b") for k in range(500)
    ]  # groups of 3 pairs
    tables["qqp_pairs"] = pa.table(
        {
            "qqp_id": [f"qqp-train-{i}" for i in range(len(pairs))],
            "question1": [p for p, _ in pairs],
            "question2": [q for _, q in pairs],
            "label": (rng.random(len(pairs)) < 0.37).astype(int).tolist(),
        }
    )
    for stem, table in tables.items():
        pipeline.write_parquet_atomic(table, paths.prepared(stem))

    cache = embed.EmbeddingCache(paths.embeddings / embed.model_slug(MODEL), MODEL)
    cache.add(list(planted), PlantedEncoder(planted))

    memory.write_json_atomic(
        paths.steps / "prepare.json",
        {
            "seed": 42,
            "rows": {stem: t.num_rows for stem, t in tables.items()},
            "arena_rows": len(a) + 7,
            "arena_dropped": {
                "unparseable": 1,
                "empty": 1,
                "not_english": 3,
                "too_long": 2,
            },
            "prepared_fingerprints": {
                s: fingerprints.content_fingerprint(t, pipeline.PREPARED[s])
                for s, t in tables.items()
            },
            "sources": pipeline.sources_info(paths),
            "peak_bytes": 100 * 1024**2,
            "seconds": 3.0,
            "step": "prepare",
        },
    )
    memory.write_json_atomic(
        paths.steps / "embed.json",
        {
            "model": MODEL,
            "device": "cpu",
            "batch_size": 32,
            "embedded": len(planted),
            "seconds": 2.0,
            "peak_bytes": 200 * 1024**2,
            "versions": {"torch": "test"},
            "step": "embed",
        },
    )
    return paths


SETTINGS = DataSettings(_env_file=None, embedding_model=MODEL)  # type: ignore[call-arg]


@pytest.fixture(scope="module")
def pristine(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A prepared and embedded data directory with no splits yet."""
    root = tmp_path_factory.mktemp("pristine") / "data"
    make_data_dir(root)
    return root


@pytest.fixture(scope="module")
def built(pristine: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The pristine directory after one build-mode split (seed 42)."""
    root = tmp_path_factory.mktemp("built") / "data"
    shutil.copytree(pristine, root)
    split_step.split(pipeline.Paths(root), 42, SETTINGS)
    return root


def _copy(src: Path, tmp_path: Path) -> pipeline.Paths:
    root = tmp_path / "data"
    shutil.copytree(src, root)
    return pipeline.Paths(root)


def _snapshot(paths: pipeline.Paths) -> dict[str, bytes]:
    files = [paths.manifest, paths.card, *sorted(paths.processed.glob("*.parquet"))]
    return {str(p.relative_to(paths.root)): p.read_bytes() for p in files if p.exists()}


def _split_files(paths: pipeline.Paths) -> dict[str, pd.DataFrame]:
    names = [f"queries_{s}" for s in splits.SPLITS] + ["replay_test"]
    names += [f"chats_{s}" for s in splits.SPLITS] + [f"qqp_{s}" for s in splits.SPLITS]
    return {n: pq.read_table(paths.prepared(n)).to_pandas() for n in names}


def test_manifest_matches_the_prepared_splits(built: Path) -> None:
    paths = pipeline.Paths(built)
    manifest = pq.read_table(paths.manifest).to_pandas()
    assert manifest.columns.tolist() == [
        "source",
        "row_id",
        "cluster_id",
        "split",
        "in_final_replay",
    ]
    assert not manifest.duplicated(["source", "row_id"]).any()

    seen = []
    for name, frame in _split_files(paths).items():
        split_name = "replay" if name == "replay_test" else name.split("_", 1)[1]
        if name.startswith("qqp"):
            rows = pd.DataFrame(
                {
                    "source": "qqp",
                    "row_id": frame["qqp_id"],
                    "cluster_id": frame["group_id"],
                }
            )
        elif name.startswith("chats"):
            rows = pd.DataFrame(
                {
                    "source": "arena_chat",
                    "row_id": frame["chat_id"],
                    "cluster_id": frame["cluster_id"],
                }
            )
        else:
            rows = pd.DataFrame(
                {
                    "source": frame["source"],
                    "row_id": frame["query_id"],
                    "cluster_id": frame["cluster_id"],
                }
            )
        seen.append(rows.assign(split=split_name))
    from_files = (
        pd.concat(seen).sort_values(["source", "row_id"]).reset_index(drop=True)
    )
    listed = (
        manifest[["source", "row_id", "cluster_id", "split"]]
        .sort_values(["source", "row_id"])
        .reset_index(drop=True)
    )
    pd.testing.assert_frame_equal(from_files, listed)

    replay = _split_files(paths)["replay_test"]
    final_ids = set(manifest.loc[manifest["in_final_replay"], "row_id"])
    assert set(replay.loc[replay["in_final_replay"], "query_id"]) == final_ids


def test_replay_set_has_zero_overlap_with_train_val(built: Path) -> None:
    paths = pipeline.Paths(built)
    files = _split_files(paths)
    replay = files["replay_test"]
    for name in ("queries_train", "queries_validation", "queries_test"):
        other = files[name]
        assert not set(replay["query_id"]) & set(other["query_id"]), name
        assert not set(replay["cluster_id"]) & set(other["cluster_id"]), name
        assert not set(replay["text"].map(leakage.normalise)) & set(
            other["text"].map(leakage.normalise)
        ), name

    cache = embed.EmbeddingCache(paths.embeddings / embed.model_slug(MODEL), MODEL)
    xr = cache.vectors(replay["text"].tolist())
    for names in (("queries_train", "queries_validation"), ("queries_test",)):
        other = pd.concat([files[n] for n in names])
        best, _, _ = cluster.max_cross_similarity(
            xr, cache.vectors(other["text"].tolist())
        )
        assert best < cluster.THRESHOLD, names


def test_data_card_reports_counts_per_split_and_the_leakage_check(built: Path) -> None:
    paths = pipeline.Paths(built)
    text = paths.card.read_text()
    manifest = pq.read_table(paths.manifest).to_pandas()

    for source in ("bitext", "arena", "qqp"):
        assert f"| `test/{source}` | `sha-{source}` | test-licence |" in text
    counts = manifest.groupby(["source", "split"]).size()
    for source in ("bitext", "arena"):
        row = (
            f"| {source} | {counts[source, 'train']:,} | {counts[source, 'validation']:,} | "
            f"{counts[source, 'test']:,} | {counts[source, 'replay']:,} |"
        )
        assert row in text
    assert "| bitext |" in text and "| 2,000 | 667 |" in text
    assert "| 1,000 | 333 |" in text
    assert "Seed: **42**" in text
    assert (
        "| prepare | 100 MiB |" in text
        and "| embed | 200 MiB |" in text
        and "| split |" in text
    )
    assert "Clusters in more than one split: **0**" in text
    assert "**0** by id, **0** by normalised text" in text
    assert re.search(
        r"Highest replay cosine: \*\*0\.\d{6}\*\* with train/validation", text
    )
    # Arena drops, each equal to the prepare step's count.
    assert "3 not English, 2 too long, 1 empty, 1 unparseable" in text
    # Fingerprints for every raw file, prepared dataset, the embeddings and the manifest.
    fps = card.parse_fingerprints(text)
    assert {
        "raw/bitext/bitext-abc.parquet",
        "raw/arena/train.csv",
        "raw/qqp/qqp/train-00000-of-00001.parquet",
        "prepared/bitext_queries",
        "prepared/arena_queries",
        "prepared/arena_chats",
        "prepared/qqp_pairs",
        f"embeddings/{MODEL}",
        "manifest",
    } == set(fps)
    assert fps["manifest"] == revisions.sha256_file(paths.manifest)
    # The threshold, its evidence, and what the scores mean.
    assert "## Near-duplicate threshold: cosine 0.98 or more" in text
    assert "| [0.98, 0.99) |" in text and "| [0.97, 0.98) |" in text
    assert "Some typo variants fall in [0.97, 0.98) and may cross splits." in text
    assert "Bitext scores are optimistic" in text
    assert (
        "Arena (largest cluster" in text and "is the harder, more honest test" in text
    )


def test_rerun_with_the_same_seed_gives_identical_splits(
    pristine: Path, tmp_path: Path
) -> None:
    first = _copy(pristine, tmp_path / "one")
    second = _copy(pristine, tmp_path / "two")
    other = _copy(pristine, tmp_path / "three")

    split_step.split(first, 42, SETTINGS)
    split_step.split(second, 42, SETTINGS)

    assert first.manifest.read_bytes() == second.manifest.read_bytes()
    # A different seed (with its own prepare record) gives a different assignment.
    record = json.loads((other.steps / "prepare.json").read_text())
    memory.write_json_atomic(other.steps / "prepare.json", {**record, "seed": 43})
    split_step.split(other, 43, SETTINGS)
    a = (
        pq.read_table(first.manifest)
        .to_pandas()
        .set_index(["source", "row_id"])["split"]
    )
    b = (
        pq.read_table(other.manifest)
        .to_pandas()
        .set_index(["source", "row_id"])["split"]
    )
    assert (a != b.reindex(a.index)).any()


def test_a_leak_fails_the_run(
    pristine: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths = _copy(pristine, tmp_path)
    real = splits.grouped_split

    def leaky(queries: pd.DataFrame, seed: int, **kwargs: object) -> pd.Series:
        assigned = real(queries, seed)
        sizes = queries.groupby("cluster")["query_id"].agg(list)
        members = next(
            ids
            for ids in sizes
            if len(ids) >= 2
            and len({assigned[i] for i in ids}) == 1
            and assigned[ids[0]] == "train"
        )
        assigned[members[1]] = "test"  # one cluster now in train and test
        return assigned

    monkeypatch.setattr(splits, "grouped_split", leaky)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("EMBEDDING_MODEL", MODEL)

    code = prepare_datasets.main(["--data-dir", str(paths.root), "split"])

    assert code != 0
    err = capsys.readouterr().err
    assert re.search(r"cluster \S+ in test and train", err)
    assert not paths.manifest.exists()
    assert not paths.card.exists()
    assert not list(paths.processed.glob("queries_*.parquet"))
    assert not list(paths.processed.glob(".*.tmp"))
    assert not (paths.steps / "split.json").exists()


def test_an_existing_manifest_is_used_not_recomputed(
    built: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _copy(built, tmp_path)
    manifest, card_text = paths.manifest.read_bytes(), paths.card.read_bytes()
    for f in paths.processed.glob("queries_*.parquet"):
        f.unlink()

    def must_not_build(*args: object, **kwargs: object) -> None:
        raise AssertionError("the splits were recomputed")

    monkeypatch.setattr(split_step, "build_assignment", must_not_build)
    record = split_step.split(paths, 42, SETTINGS)

    assert record["mode"] == "manifest"
    assert paths.manifest.read_bytes() == manifest
    assert paths.card.read_bytes() == card_text
    listed = pq.read_table(paths.manifest).to_pandas()
    listed = listed[listed["source"].isin(["bitext", "arena"])].set_index("row_id")[
        "split"
    ]
    for name in splits.SPLITS:
        ids = pq.read_table(paths.prepared(f"queries_{name}"), columns=["query_id"])[
            "query_id"
        ].to_pylist()
        assert set(ids) == set(listed.index[listed == name])


def test_a_rebuild_that_disagrees_with_the_manifest_fails(
    built: Path, tmp_path: Path
) -> None:
    paths = _copy(built, tmp_path)
    manifest = pq.read_table(paths.manifest).to_pandas()
    queries = manifest[manifest["source"] == "bitext"]
    sizes = queries.groupby("cluster_id").size()
    lone = queries[queries["cluster_id"].map(sizes) == 1].iloc[0]["row_id"]
    target = queries[
        (queries["cluster_id"].map(sizes) >= 2) & (queries["split"] == "train")
    ].iloc[0]["row_id"]
    # Re-plant the lone query's cached vector next to another cluster's member.
    cache = embed.EmbeddingCache(paths.embeddings / embed.model_slug(MODEL), MODEL)
    vectors = np.memmap(
        cache._vectors, dtype=np.float32, mode="r+", shape=(len(cache), cache.dim or 0)
    )
    row_of = {
        t: cache.index[embed.text_hash(t)]
        for t in (f"text of {lone}", f"text of {target}")
    }
    vectors[row_of[f"text of {lone}"]] = vectors[row_of[f"text of {target}"]]
    vectors.flush()
    del vectors
    before = _snapshot(paths)

    with pytest.raises(split_step.ManifestMismatch) as excinfo:
        split_step.split(paths, 42, SETTINGS, verify_rebuild=True)

    message = str(excinfo.value)
    assert re.search(r"disagrees with the manifest on \d+ rows", message)
    assert "different embeddings" in message
    assert re.search(
        r"\n(bitext|arena|arena_chat|qqp) \S+: manifest \S+/\S+, rebuild \S+/\S+",
        message,
    )
    assert len(message.split("First rows:\n", 1)[1].splitlines()) == 10
    assert _snapshot(paths) == before


def test_changed_source_data_is_refused(built: Path, tmp_path: Path) -> None:
    # A changed prepared dataset (prepare was rerun on different data).
    paths = _copy(built, tmp_path / "data_changed")
    arena = pq.read_table(paths.prepared("arena_queries")).to_pandas()
    arena.loc[0, "text"] = "a different first turn"
    table = pa.Table.from_pandas(arena, preserve_index=False)
    pipeline.write_parquet_atomic(table, paths.prepared("arena_queries"))
    record = json.loads((paths.steps / "prepare.json").read_text())
    record["prepared_fingerprints"]["arena_queries"] = fingerprints.content_fingerprint(
        table, "query_id"
    )
    memory.write_json_atomic(paths.steps / "prepare.json", record)
    recorded = card.parse_fingerprints(paths.card.read_text())["prepared/arena_queries"]
    before = _snapshot(paths)

    with pytest.raises(split_step.ManifestMismatch) as excinfo:
        split_step.split(paths, 42, SETTINGS)

    message = str(excinfo.value)
    assert "prepared/arena_queries" in message
    assert (
        recorded in message
        and record["prepared_fingerprints"]["arena_queries"] in message
    )
    assert _snapshot(paths) == before

    # A manifest edited after its card was written.
    paths = _copy(built, tmp_path / "manifest_edited")
    manifest = pq.read_table(paths.manifest)
    edited = manifest.to_pandas()
    edited.loc[edited["split"] == "train", "split"] = "validation"
    split_step.write_manifest(
        pa.Table.from_pandas(edited, schema=manifest.schema, preserve_index=False),
        paths.manifest,
    )
    before = _snapshot(paths)

    with pytest.raises(
        split_step.ManifestMismatch,
        match="manifest fingerprint differs from the data card",
    ):
        split_step.split(paths, 42, SETTINGS)
    assert _snapshot(paths) == before


def test_split_without_cached_embeddings_exits_with_an_error(
    pristine: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths = _copy(pristine, tmp_path)
    shutil.rmtree(paths.embeddings)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("EMBEDDING_MODEL", MODEL)

    code = prepare_datasets.main(["--data-dir", str(paths.root), "split"])

    assert code == 1
    err = capsys.readouterr().err
    assert err.startswith("error: ")
    assert "run the embed step first" in err
    assert "Traceback" not in err
    assert not paths.manifest.exists()
    assert not paths.card.exists()
    assert not (paths.steps / "split.json").exists()
