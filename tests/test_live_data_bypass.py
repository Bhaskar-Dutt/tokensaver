"""add-live-data-bypass: intent labels, training, the per-request decision, the cache gate, the mock
account service and the customer-data slot. Everything uses fakes: no model, GPU or network."""

import io
import json
import logging
import math
import re
import threading
import time
from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from openai.types.chat import ChatCompletion
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from scripts import eval_live_data, train_live_data
from tests.fakes import (
    HASH_SALT,
    SIGNING_KEY_TEXT,
    FakeProvider,
    Gateway,
    InMemoryPromptCacheStore,
    Reply,
    completion_dict,
    customer_headers,
    give_signing_secret,
    make_settings,
    running_gateway,
    signing_clock,
)
from tokensaver.accounting.store import PostgresUsageStore
from tokensaver.accounts import (
    Invoice,
    MockAccountService,
    Refund,
    render_customer_block,
)
from tokensaver.accounts.context import SIGN_IN
from tokensaver.accounts.mock import FIRST_NAMES, LAST_NAMES
from tokensaver.cache import CacheGate, ResponseCache
from tokensaver.classifier.hard_cases import (
    DEV_PATH,
    TEST_PATH,
    HardCaseError,
    load_hard_cases,
)
from tokensaver.classifier.intents import IntentLabelError, load_intent_labels
from tokensaver.classifier.live_data import (
    WARM_UP_REQUEST,
    LiveDecision,
    user_texts,
)
from tokensaver.classifier.model import LiveDataModel, ModelFileError, choose_threshold
from tokensaver.classifier.rules import (
    fired_rule,
    identifier_kind,
    is_non_english,
    langdetect_says_non_english,
)
from tokensaver.classifier.training import (
    GridCandidate,
    TrainingDataError,
    build_vocabulary,
    read_synthetic,
    select_setting,
    synthetic_path,
    train,
)
from tokensaver.classifier.vocabulary import EnglishVocabulary, VocabularyFileError
from tokensaver.data import split_step
from tokensaver.data.embed import EmbeddingCache, model_slug
from tokensaver.data.pipeline import Paths
from tokensaver.data.revisions import sha256_file
from tokensaver.embeddings import SharedEncoder
from tokensaver.gateway.app import create_app
from tokensaver.providers import ChatCompletionRequest
from tokensaver.settings import Settings
from tokensaver.tenants import PostgresTenantStore

ROOT = Path(__file__).resolve().parents[1]
INTENTS_FILE = ROOT / "config" / "live_data_intents.yaml"
BITEXT_INTENTS = [
    "cancel_order",
    "change_order",
    "change_shipping_address",
    "check_cancellation_fee",
    "check_invoice",
    "check_payment_methods",
    "check_refund_policy",
    "complaint",
    "contact_customer_service",
    "contact_human_agent",
    "create_account",
    "delete_account",
    "delivery_options",
    "delivery_period",
    "edit_account",
    "get_invoice",
    "get_refund",
    "newsletter_subscription",
    "payment_issue",
    "place_order",
    "recover_password",
    "registration_problems",
    "review",
    "set_up_shipping_address",
    "switch_account",
    "track_order",
    "track_refund",
]


# --- 1.1 Intent labels -----------------------------------------------------------------------------


def test_the_committed_intent_labels_cover_every_bitext_intent_once() -> None:
    labels = load_intent_labels(INTENTS_FILE, BITEXT_INTENTS)
    assert len(BITEXT_INTENTS) == 27
    live = sorted(i for i, label in labels.items() if label == "live")
    assert live == sorted(
        [
            "cancel_order",
            "change_order",
            "track_order",
            "track_refund",
            "delivery_period",
            "get_refund",
            "check_invoice",
            "get_invoice",
            "payment_issue",
        ]
    )
    assert sum(label == "static" for label in labels.values()) == 18


@pytest.mark.parametrize(
    ("document", "named"),
    [
        ("live:\n  - intent: a\nstatic:\n  - intent: b\n", "unlabelled: c"),
        (
            "live:\n  - intent: a\n  - intent: c\nstatic:\n  - intent: b\n  - intent: a\n",
            "more than once: a",
        ),
        (
            "live:\n  - intent: a\n  - intent: c\nstatic:\n  - intent: b\n  - intent: zz\n",
            "not a Bitext intent: zz",
        ),
    ],
)
def test_the_intent_loader_names_the_faulty_intent(
    tmp_path: Path, document: str, named: str
) -> None:
    path = tmp_path / "labels.yaml"
    path.write_text(document)
    with pytest.raises(IntentLabelError, match=named):
        load_intent_labels(path, ["a", "b", "c"])


# --- 2.1 Model file and threshold ------------------------------------------------------------------


def test_the_threshold_keeps_99_live_recall_on_validation(tmp_path: Path) -> None:
    live = np.array([0.10, 0.20] + [0.90] * 98)
    static = np.full(100, 0.05)

    choice = choose_threshold(live, static)

    assert choice.threshold == 0.20
    assert (choice.recall, choice.precision) == (0.99, 1.0)

    model = LiveDataModel(
        embedding_model="planted/model",
        weights=np.array([1.0, -2.0]),
        bias=0.5,
        threshold=choice.threshold,
        c=1.0,
        metrics={
            "validation": {
                "bitext": {"recall": choice.recall, "precision": choice.precision}
            }
        },
    )
    path = tmp_path / "classifier.json"
    model.write(path)
    read = LiveDataModel.read(path)
    assert read.threshold == 0.20
    assert read.metrics["validation"]["bitext"] == {"recall": 0.99, "precision": 1.0}
    assert np.allclose(
        read.scores(np.array([[0.0, 0.0], [2.0, 0.0]])),
        [1 / (1 + np.exp(-0.5)), 1 / (1 + np.exp(-2.5))],
    )


def test_a_threshold_cannot_be_chosen_without_live_queries() -> None:
    with pytest.raises(ValueError, match="no live queries"):
        choose_threshold(np.array([]), np.full(5, 0.1))


@pytest.mark.parametrize(
    ("document", "reason"),
    [
        ("not json", "cannot read"),
        ('{"format": 2}', "format 2"),
        (
            '{"format": 1, "embedding_model": "m", "weights": [1, 2], "dim": 3, "bias": 0, "threshold": 0.5}',
            "dim 3",
        ),
        (
            '{"format": 1, "embedding_model": "m", "weights": [1], "dim": 1, "bias": 0, "threshold": 1.5}',
            "threshold",
        ),
    ],
)
def test_a_malformed_model_file_is_refused(
    tmp_path: Path, document: str, reason: str
) -> None:
    path = tmp_path / "classifier.json"
    path.write_text(document)
    with pytest.raises(ModelFileError, match=reason):
        LiveDataModel.read(path)


# --- 2.2 Training ----------------------------------------------------------------------------------

MODEL = "planted/model"
DIM = 16
LIVE_INTENTS = ("track_order", "get_refund")
STATIC_INTENTS = ("review", "place_order")
SPLIT_SIZES = {"train": 60, "validation": 20, "test": 20}
SYNTHETIC_CATEGORIES = {"my_points": "live", "points_general": "static"}
SYNTHETIC_SIZES = {"train": 16, "validation": 10}
HARD_SYNTHETIC_LIVE = "a personal question that looks general"


class PlantedEncoder:
    """Returns each text's planted vector."""

    def __init__(self, vectors: dict[str, np.ndarray]) -> None:
        self.vectors = vectors
        self.dim = DIM

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        return np.asarray([self.vectors[t] for t in texts], dtype=np.float32)


def _unit(v: np.ndarray) -> np.ndarray:
    return v / np.linalg.norm(v)


def categories_file(paths: Paths) -> Path:
    return paths.root / "synthetic_categories.yaml"


def make_training_dir(root: Path, hard_synthetic_live: bool = False) -> Paths:
    """Split files, a manifest and a filled embedding cache for four intents and some Arena prompts, plus synthetic
    queries in two categories and their category list.

    Live intents and categories point one way and static ones the other, with noise. The test and replay files exist
    but are not Parquet, so reading either fails. With `hard_synthetic_live`, one synthetic live validation query
    points the static way, so the synthetic part needs a lower threshold than Bitext.
    """
    rng = np.random.default_rng(3)
    live_dir, static_dir = _unit(rng.normal(size=DIM)), _unit(rng.normal(size=DIM))
    paths = Paths(root)
    planted: dict[str, np.ndarray] = {}
    manifest = []
    for split, n in SPLIT_SIZES.items():
        rows: list[dict[str, str | None]] = []
        for intent in LIVE_INTENTS + STATIC_INTENTS:
            centre = live_dir if intent in LIVE_INTENTS else static_dir
            for i in range(n):
                qid, text = (
                    f"bitext-{intent}-{split}-{i}",
                    f"{intent} {split} question {i}",
                )
                planted[text] = _unit(centre + rng.normal(scale=0.35, size=DIM))
                rows.append(
                    {
                        "query_id": qid,
                        "text": text,
                        "intent": intent,
                        "source": "bitext",
                    }
                )
        for i in range(n // 2):
            qid, text = f"arena-{split}-{i}", f"arena {split} prompt {i}"
            planted[text] = _unit(rng.normal(size=DIM))
            rows.append(
                {"query_id": qid, "text": text, "intent": None, "source": "arena"}
            )
        manifest += [
            {
                "source": r["source"],
                "row_id": r["query_id"],
                "cluster_id": r["query_id"],
                "split": split,
                "in_final_replay": False,
            }
            for r in rows
        ]
        if split == "test":
            paths.prepared("queries_test").write_bytes(
                b"not parquet: training must not read this"
            )
        else:
            pq.write_table(
                pa.Table.from_pylist(rows), paths.prepared(f"queries_{split}")
            )
    paths.prepared("replay_test").write_bytes(
        b"not parquet: training must not read this"
    )
    synthetic_rows: list[dict[str, str]] = []
    for split, n in SYNTHETIC_SIZES.items():
        for category, label in SYNTHETIC_CATEGORIES.items():
            centre = live_dir if label == "live" else static_dir
            for i in range(n):
                text = f"{category} {split} synthetic {i}"
                if (
                    hard_synthetic_live
                    and label == "live"
                    and split == "validation"
                    and i == 0
                ):
                    text, centre = HARD_SYNTHETIC_LIVE, static_dir
                planted[text] = _unit(centre + rng.normal(scale=0.35, size=DIM))
                synthetic_rows.append(
                    {
                        "query_id": f"syn-{len(synthetic_rows) + 1:05d}",
                        "text": text,
                        "label": label,
                        "category": category,
                        "style": "plain",
                        "split": split,
                        "generator": "fake",
                        "prompt_sha256": "0" * 64,
                    }
                )
    synthetic_path(root).parent.mkdir(parents=True)
    pq.write_table(pa.Table.from_pylist(synthetic_rows), synthetic_path(root))
    categories_file(paths).write_text(
        "styles: {plain: Plain.}\ncategories:\n"
        + "".join(
            f"  - {{name: {name}, label: {label}, description: about {name}}}\n"
            for name, label in SYNTHETIC_CATEGORIES.items()
        )
    )
    split_step.write_manifest(
        pa.Table.from_pylist(manifest, schema=split_step.MANIFEST_SCHEMA),
        paths.manifest,
    )
    EmbeddingCache(paths.embeddings / model_slug(MODEL), MODEL).add(
        list(planted), PlantedEncoder(planted)
    )
    return paths


@pytest.fixture
def training_dir(tmp_path: Path) -> Paths:
    root = tmp_path / "data"
    (root / "processed").mkdir(parents=True)
    return make_training_dir(root)


def _intents_file(tmp_path: Path, live: Sequence[str], static: Sequence[str]) -> Path:
    path = tmp_path / "intents.yaml"
    path.write_text(
        "live:\n"
        + "".join(f"  - intent: {i}\n" for i in live)
        + "static:\n"
        + "".join(f"  - intent: {i}\n" for i in static)
    )
    return path


def test_classifier_trained_only_on_train_validation(
    training_dir: Paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for hard_cases in (tmp_path / DEV_PATH, tmp_path / TEST_PATH):
        hard_cases.parent.mkdir(parents=True, exist_ok=True)
        hard_cases.write_bytes(b"\xff not readable as JSON lines")
    intents = _intents_file(tmp_path, LIVE_INTENTS, STATIC_INTENTS)
    monkeypatch.chdir(
        tmp_path
    )  # the hard-case paths are relative: here both are unreadable

    result = train(training_dir.root, intents, MODEL, categories_file(training_dir))

    manifest = (
        pq.read_table(training_dir.manifest).to_pandas().set_index("row_id")["split"]
    )
    assert set(manifest[list(result.train_ids)]) == {"train"}
    assert set(manifest[list(result.validation_ids)]) == {"validation"}
    assert len(result.train_ids) == 4 * SPLIT_SIZES["train"]
    assert len(result.validation_ids) == 4 * SPLIT_SIZES["validation"]
    synthetic_split = (
        pq.read_table(synthetic_path(training_dir.root))
        .to_pandas()
        .set_index("query_id")["split"]
    )
    assert set(synthetic_split[list(result.synthetic_train_ids)]) == {"train"}
    assert set(synthetic_split[list(result.synthetic_validation_ids)]) == {"validation"}
    assert len(result.synthetic_train_ids) == 2 * SYNTHETIC_SIZES["train"]
    trained_on = result.model.trained_on
    assert trained_on["manifest_sha256"] == sha256_file(training_dir.manifest)
    assert trained_on["synthetic_sha256"] == sha256_file(
        synthetic_path(training_dir.root)
    )
    assert trained_on["categories_sha256"] == sha256_file(categories_file(training_dir))
    assert trained_on["rows"]["bitext"]["train"] == 240
    assert trained_on["rows"]["bitext"]["validation"] == 80
    assert trained_on["rows"]["synthetic"]["train"] == 32
    assert trained_on["rows"]["synthetic"]["validation"] == 20
    metrics = result.model.metrics
    assert metrics["synthetic_weight"] in (1.0, 5.0, 20.0)
    assert len(metrics["grid"]) == 9
    assert all(part["recall"] >= 0.99 for part in metrics["validation"].values())
    assert result.arena_live_share is not None


def test_the_threshold_is_chosen_on_bitext_validation(tmp_path: Path) -> None:
    root = tmp_path / "data"
    (root / "processed").mkdir(parents=True)
    paths = make_training_dir(root, hard_synthetic_live=True)
    intents = _intents_file(tmp_path, LIVE_INTENTS, STATIC_INTENTS)

    result = train(paths.root, intents, MODEL, categories_file(paths))

    metrics = result.model.metrics
    parts = metrics["validation"]
    assert result.model.threshold == pytest.approx(
        parts["bitext"]["part_threshold"], abs=1e-6
    )
    # Synthetic validation alone would need a lower threshold; it no longer sets it.
    assert parts["synthetic"]["part_threshold"] < parts["bitext"]["part_threshold"]
    assert parts["bitext"]["recall"] >= 0.99
    synthetic_part = parts["synthetic"]
    assert (
        synthetic_part["recall"] < 0.97
    )  # the planted hard query, at least, is missed
    synthetic = pq.read_table(synthetic_path(paths.root)).to_pandas()
    (hard_id,) = synthetic.loc[synthetic["text"] == HARD_SYNTHETIC_LIVE, "query_id"]
    misses = metrics["synthetic_validation_misses"]
    assert hard_id in misses and misses == sorted(misses)
    assert len(misses) == synthetic_part["live"] - synthetic_part["live_flagged"]


def _grid_point(
    c: float,
    weight: float,
    precision: float,
    synthetic_recall: float,
    bitext_recall: float = 0.99,
) -> GridCandidate:
    return GridCandidate(
        c=c,
        weight=weight,
        average_precision={"bitext": 0.9, "synthetic": 0.9, "mean": 0.9},
        threshold=0.1,
        bitext_recall=bitext_recall,
        bitext_precision=precision,
        synthetic_recall=synthetic_recall,
        arena_live_share=None,
    )


def test_the_passing_setting_with_the_highest_bitext_precision_is_chosen() -> None:
    # As at run G: the most precise setting misses the synthetic gate, so it cannot be chosen.
    candidates = [
        _grid_point(10, 1, 0.910, 0.796),
        _grid_point(0.1, 20, 0.534, 0.990),
        _grid_point(1, 20, 0.620, 0.970),
        _grid_point(10, 5, 0.900, 0.999, bitext_recall=0.985),
    ]

    chosen = select_setting(candidates)

    assert (chosen.c, chosen.weight) == (1, 20)
    assert chosen.passes_gates


@pytest.mark.parametrize(
    ("candidates", "expected"),
    [
        # Within 0.005 of the best passing precision: the lower synthetic weight wins, whatever its synthetic recall.
        ([(10, 20, 0.800, 0.99), (1, 5, 0.797, 0.97)], (1, 5)),
        # Equal weight too: the lower C.
        ([(10, 5, 0.800, 0.98), (1, 5, 0.799, 0.98)], (1, 5)),
        # Outside 0.005: precision decides.
        ([(10, 20, 0.800, 0.98), (1, 5, 0.790, 0.98)], (10, 20)),
    ],
)
def test_a_precision_tie_among_passing_settings_is_broken_by_lower_synthetic_weight(
    candidates: list[tuple[float, float, float, float]],
    expected: tuple[float, float],
) -> None:
    chosen = select_setting([_grid_point(*c) for c in candidates])

    assert (chosen.c, chosen.weight) == expected


def test_if_no_setting_passes_the_highest_synthetic_recall_is_chosen(
    tmp_path: Path,
) -> None:
    candidates = [
        _grid_point(10, 1, 0.91, 0.80),
        _grid_point(1, 5, 0.70, 0.94),
        _grid_point(0.1, 20, 0.50, 0.94),
    ]
    chosen = select_setting(candidates)
    assert (chosen.c, chosen.weight) == (1, 5)
    assert not chosen.passes_gates

    root = tmp_path / "data"
    (root / "processed").mkdir(parents=True)
    paths = make_training_dir(root, hard_synthetic_live=True)
    metrics = train(
        paths.root,
        _intents_file(tmp_path, LIVE_INTENTS, STATIC_INTENTS),
        MODEL,
        categories_file(paths),
    ).model.metrics
    grid = metrics["grid"]
    assert not any(row["passes_gates"] for row in grid.values())
    assert metrics["chosen_passes_gates"] is False
    best = max(row["synthetic_recall"] for row in grid.values())
    assert grid[metrics["chosen"]]["synthetic_recall"] == best


def test_every_grid_setting_is_reported_at_its_operating_point(
    training_dir: Paths, tmp_path: Path
) -> None:
    result = train(
        training_dir.root,
        _intents_file(tmp_path, LIVE_INTENTS, STATIC_INTENTS),
        MODEL,
        categories_file(training_dir),
    )

    metrics = result.model.metrics
    grid = metrics["grid"]
    assert set(grid) == {
        f"C={c:g} weight={w:g}" for c in (0.1, 1, 10) for w in (1, 5, 20)
    }
    for row in grid.values():
        assert set(row) == {
            "average_precision",
            "threshold",
            "bitext_recall",
            "bitext_precision",
            "synthetic_recall",
            "arena_live_share",
            "passes_gates",
        }
    chosen = grid[metrics["chosen"]]
    assert chosen["threshold"] == pytest.approx(result.model.threshold, abs=1e-6)
    assert chosen["bitext_precision"] == metrics["validation"]["bitext"]["precision"]
    assert chosen["arena_live_share"] == result.arena_live_share
    passing = [row for row in grid.values() if row["passes_gates"]]
    assert chosen["passes_gates"] and metrics["chosen_passes_gates"]
    assert (
        chosen["bitext_precision"]
        >= max(r["bitext_precision"] for r in passing) - 0.005
    )


def test_a_synthetic_row_the_reviewer_relabelled_is_accepted(
    training_dir: Paths, tmp_path: Path
) -> None:
    path = synthetic_path(training_dir.root)
    frame = pq.read_table(path).to_pandas()
    text = frame.loc[frame["query_id"] == "syn-00001", "text"].item()
    frame.loc[frame["query_id"] == "syn-00001", "label"] = "static"
    pq.write_table(pa.Table.from_pandas(frame, preserve_index=False), path)
    review = tmp_path / "review.yaml"
    review.write_text(
        "reviewer: Tester\nrelabelled:\n  - id: syn-00001\n    label: static\n"
        f'    text: "{text}"\n    reason: "a general question"\n'
    )

    result = train(
        training_dir.root,
        _intents_file(tmp_path, LIVE_INTENTS, STATIC_INTENTS),
        MODEL,
        categories_file(training_dir),
        review_path=review,
    )

    assert "syn-00001" in result.synthetic_train_ids
    assert result.model.trained_on["review_sha256"] == sha256_file(review)


def test_a_synthetic_row_labelled_against_its_category_is_refused(
    training_dir: Paths, tmp_path: Path
) -> None:
    path = synthetic_path(training_dir.root)
    frame = pq.read_table(path).to_pandas()
    frame.loc[frame["query_id"] == "syn-00001", "label"] = "static"
    pq.write_table(pa.Table.from_pandas(frame, preserve_index=False), path)

    with pytest.raises(TrainingDataError, match=r"syn-00001 \(my_points, static\)"):
        train(
            training_dir.root,
            _intents_file(tmp_path, LIVE_INTENTS, STATIC_INTENTS),
            MODEL,
            categories_file(training_dir),
        )


def test_a_synthetic_row_the_account_boundary_relabelled_is_accepted(
    training_dir: Paths,
) -> None:
    path = synthetic_path(training_dir.root)
    frame = pq.read_table(path).to_pandas()
    row = frame["query_id"] == "syn-00001"
    assert frame.loc[row, "category"].item() == "my_points"
    frame.loc[row, ["text", "label"]] = ["I cant signin in", "static"]
    pq.write_table(pa.Table.from_pandas(frame, preserve_index=False), path)

    parts = read_synthetic(path, categories_file(training_dir))

    rows = pd.concat(parts.values())
    assert rows.loc[rows["query_id"] == "syn-00001", "label"].item() == "static"


def test_a_training_row_outside_its_manifest_split_is_refused(
    training_dir: Paths, tmp_path: Path
) -> None:
    manifest = pq.read_table(training_dir.manifest).to_pandas()
    manifest.loc[manifest["row_id"] == "bitext-review-train-3", "split"] = "test"
    split_step.write_manifest(
        pa.Table.from_pandas(
            manifest, schema=split_step.MANIFEST_SCHEMA, preserve_index=False
        ),
        training_dir.manifest,
    )
    with pytest.raises(TrainingDataError, match=r"bitext-review-train-3 \(test\)"):
        train(
            training_dir.root,
            _intents_file(tmp_path, LIVE_INTENTS, STATIC_INTENTS),
            MODEL,
            categories_file(training_dir),
        )


def test_an_unlabelled_intent_stops_training(
    training_dir: Paths,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    intents = _intents_file(
        tmp_path, LIVE_INTENTS, ("place_order",)
    )  # `review` left out
    out = tmp_path / "models" / "classifier.json"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("EMBEDDING_MODEL", MODEL)

    code = train_live_data.main(
        [
            "--data-dir",
            str(training_dir.root),
            "--intents",
            str(intents),
            "--categories",
            str(categories_file(training_dir)),
            "--out",
            str(out),
        ]
    )

    assert code == 1
    err = capsys.readouterr().err
    assert err.startswith("error: ")
    assert "unlabelled: review" in err
    assert not out.exists()


def test_training_twice_writes_the_same_model_file(
    training_dir: Paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    intents = _intents_file(tmp_path, LIVE_INTENTS, STATIC_INTENTS)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("EMBEDDING_MODEL", MODEL)
    outs = [tmp_path / "one.json", tmp_path / "two.json"]
    for out in outs:
        args = [
            "--data-dir",
            str(training_dir.root),
            "--intents",
            str(intents),
            "--categories",
            str(categories_file(training_dir)),
            "--out",
            str(out),
        ]
        assert train_live_data.main(args) == 0
    assert outs[0].read_bytes() == outs[1].read_bytes()
    document = json.loads(outs[0].read_text())
    assert document["embedding_model"] == MODEL and len(document["weights"]) == DIM


# --- 3.1 Mock account service ----------------------------------------------------------------------


def test_mock_service_returns_seeded_data_deterministically() -> None:
    a, b, other = (MockAccountService(seed, customers=50) for seed in (7, 7, 8))

    records_a, records_b = a.records("C-0001"), b.records("C-0001")
    assert records_a is not None and records_a == records_b
    assert records_a.orders  # every customer has at least one order
    assert render_customer_block(records_a) == render_customer_block(records_b)
    assert other.records("C-0001") != records_a


def test_seeded_data_holds_no_real_customer_data() -> None:
    for seed in (0, 7, 12345):
        for customer in MockAccountService(seed).customers():
            assert customer.email.endswith("@example.com")
            first, last = customer.name.split(" ")
            assert first in FIRST_NAMES and last in LAST_NAMES


def test_records_belong_to_their_customer() -> None:
    service = MockAccountService(7)
    for customer in service.customers():
        records = service.records(customer.id)
        assert records is not None
        own = {o.id for o in records.orders}
        assert all(o.customer_id == customer.id for o in records.orders)
        linked: list[Refund | Invoice] = [*records.refunds, *records.invoices]
        for record in linked:
            assert record.customer_id == customer.id
            assert record.order_id in own
        for order in records.orders:
            assert service.order(order.id) == order


def test_an_unknown_id_is_not_found() -> None:
    service = MockAccountService(7, customers=50)
    assert service.customer("C-0050") is not None
    assert service.customer("C-9999") is None
    assert service.records("C-9999") is None
    assert service.order("O-999999") is None


# --- 4.1 The per-request decision ------------------------------------------------------------------

URL = "/v1/chat/completions"
EMBEDDING_MODEL = "BAAI/bge-small-en-v1.5"
REFUND_STATUS = "where is my refund"
REFUND_POLICY = "what is your refund policy"


def _logit(p: float) -> float:
    return math.log(p / (1 - p))


class ScoreEncoder:
    """Encodes each text as [logit(p), 0]: with weights [1, 0] and bias 0 it scores exactly p.

    Unknown texts score 0.01. `delay_s` makes every encode slow (blocking, like the real one);
    `first_delay_s` makes only the first one slow, like a cold model. `fail_first` makes the
    first encode raise. `encoded` and `threads` record each batch and the thread it ran in.
    """

    dim = 2

    def __init__(
        self,
        scores: dict[str, float],
        delay_s: float = 0.0,
        first_delay_s: float = 0.0,
        fail_first: bool = False,
    ) -> None:
        self.scores = scores
        self.delay_s = delay_s
        self.first_delay_s = first_delay_s
        self.fail_first = fail_first
        self.encoded: list[list[str]] = []
        self.threads: list[threading.Thread] = []

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        first = not self.encoded
        self.encoded.append(list(texts))
        self.threads.append(threading.current_thread())
        if first and self.fail_first:
            raise RuntimeError("cold model fell over")
        time.sleep(self.first_delay_s if first else self.delay_s)
        return np.asarray(
            [[_logit(self.scores.get(t, 0.01)), 0.0] for t in texts], dtype=np.float32
        )


def write_model(
    path: Path, threshold: float = 0.40, embedding_model: str = EMBEDDING_MODEL
) -> Path:
    LiveDataModel(
        embedding_model=embedding_model,
        weights=np.array([1.0, 0.0]),
        bias=0.0,
        threshold=threshold,
        c=1.0,
        metrics={},
    ).write(path)
    return path


# A small English vocabulary for the non-English rule's gate; the real one is every word of Bitext's train queries.
TEST_VOCABULARY = EnglishVocabulary.build(
    [
        "how long does delivery take where is my order what is your refund policy",
        "do you ship orders over for free thanks can i get a the to and of it",
    ],
    "tests",
    "",
)


def write_vocabulary(
    path: Path, vocabulary: EnglishVocabulary = TEST_VOCABULARY
) -> Path:
    vocabulary.write(path)
    return path


def classifier_settings(model_file: Path, **overrides: Any) -> Settings:
    """Settings for the classifier, with the test vocabulary written next to the model file unless overridden."""
    if "live_data_vocabulary" not in overrides:
        overrides["live_data_vocabulary"] = write_vocabulary(
            model_file.parent / "english_vocabulary.json"
        )
    return make_settings(
        embedding_model=EMBEDDING_MODEL, live_data_model=model_file, **overrides
    )


def classifier_gateway(
    settings: Settings,
    scores: dict[str, float] | None = None,
    *,
    delay_s: float = 0.0,
    first_delay_s: float = 0.0,
    fail_first: bool = False,
    response_cache: ResponseCache | None = None,
    provider: FakeProvider | None = None,
    clock: Callable[[], datetime] | None = None,
) -> AbstractAsyncContextManager[Gateway]:
    """The gateway with the classifier its lifespan builds from `settings` and a fake encoder.

    The lifespan warms the classifier up, so the encoder's first batch is the warm-up request.
    """
    fake = ScoreEncoder(scores or {}, delay_s, first_delay_s, fail_first)
    encoder = SharedEncoder(fake, EMBEDDING_MODEL)
    return running_gateway(
        provider,
        settings=settings,
        encoder=encoder,
        response_cache=response_cache,
        build_classifier=True,
        clock=clock,
    )


def user(content: str) -> dict[str, str]:
    return {"role": "user", "content": content}


async def send(gw: Gateway, *messages: dict[str, str], **extra: Any) -> httpx.Response:
    response = await gw.client.post(
        URL, json={"messages": list(messages), **extra}, headers=gw.auth()
    )
    assert response.status_code == 200, response.text
    return response


def decisions(gw: Gateway) -> list[tuple[bool | None, float | None]]:
    return [
        (r.live_data, None if r.live_score is None else round(r.live_score, 6))
        for r in gw.usage.rows
    ]


async def test_a_question_about_one_customer_s_refund_is_live(tmp_path: Path) -> None:
    settings = classifier_settings(write_model(tmp_path / "classifier.json"))
    scores = {REFUND_STATUS: 0.93, REFUND_POLICY: 0.04}
    async with classifier_gateway(settings, scores) as gw:
        await send(gw, user(REFUND_STATUS))
        await send(gw, user(REFUND_POLICY))

    assert decisions(gw) == [(True, 0.93), (False, 0.04)]


async def test_any_live_user_message_makes_the_conversation_live(
    tmp_path: Path,
) -> None:
    settings = classifier_settings(write_model(tmp_path / "classifier.json"))
    first, last = (
        "where is my order? it never came",
        "thanks, and how do I write a review?",
    )
    async with classifier_gateway(settings, {first: 0.85, last: 0.10}) as gw:
        await send(
            gw,
            {"role": "system", "content": "You are a support assistant."},
            user(first),
            {"role": "assistant", "content": "It shipped yesterday."},
            user(last),
        )
        warm_up, encoded = gw.services.encoder._encoder.encoded  # type: ignore[union-attr, attr-defined]

    assert warm_up == user_texts(WARM_UP_REQUEST)
    assert encoded == [first, last]  # every user message, in one batch, nothing else
    assert decisions(gw) == [(True, 0.85)]


@pytest.mark.parametrize(("override", "live"), [(0.25, True), (None, False)])
async def test_threshold_read_from_config(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    override: float | None,
    live: bool,
) -> None:
    model_file = write_model(tmp_path / "classifier.json", threshold=0.40)
    settings = classifier_settings(model_file, live_data_threshold=override)
    caplog.set_level(logging.INFO, logger="tokensaver.live_data")
    async with classifier_gateway(settings, {REFUND_STATUS: 0.30}) as gw:
        await send(gw, user(REFUND_STATUS))

    assert decisions(gw) == [(live, 0.30)]
    (started,) = [
        r.getMessage() for r in caplog.records if "threshold" in r.getMessage()
    ]
    source = "LIVE_DATA_THRESHOLD" if override is not None else str(model_file)
    assert f"from {source}" in started
    assert str(model_file) in started


class RecordingResponseCache:
    """A response cache keyed by the last user message; records every lookup and store."""

    def __init__(self, answers: dict[str, str] | None = None) -> None:
        self.answers = {
            text: ChatCompletion.model_validate(completion_dict(answer))
            for text, answer in (answers or {}).items()
        }
        self.lookups: list[str] = []
        self.stores: list[str] = []

    @staticmethod
    def key(request: ChatCompletionRequest) -> str:
        content = [m for m in request.messages if m.role == "user"][-1].content
        assert isinstance(content, str)
        return content

    async def lookup(self, request: ChatCompletionRequest) -> ChatCompletion | None:
        self.lookups.append(self.key(request))
        return self.answers.get(self.key(request))

    async def store(
        self, request: ChatCompletionRequest, completion: ChatCompletion
    ) -> None:
        self.stores.append(self.key(request))
        self.answers[self.key(request)] = completion


def warnings_of(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


async def test_missing_model_fails_safe(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    missing = tmp_path / "no-such" / "classifier.json"
    cache = RecordingResponseCache({REFUND_POLICY: "Refunds take 5 days."})
    async with classifier_gateway(
        classifier_settings(missing), {REFUND_POLICY: 0.04}, response_cache=cache
    ) as gw:
        response = await send(gw, user(REFUND_POLICY))
        fail_safe_total = gw.services.live_data_metrics.live_data_fail_safe_total

    assert response.json()["choices"][0]["message"]["content"] == "Hello"
    assert len(gw.provider.calls) == 1
    assert decisions(gw) == [(True, None)]
    assert (cache.lookups, cache.stores) == ([], [])
    assert fail_safe_total == 1
    (warning,) = warnings_of(caplog)
    assert "model_missing" in warning and str(missing) in warning


async def test_a_missing_english_vocabulary_fails_safe(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    missing = tmp_path / "no-such" / "english_vocabulary.json"
    cache = RecordingResponseCache({REFUND_POLICY: "Refunds take 5 days."})
    settings = classifier_settings(
        write_model(tmp_path / "classifier.json"), live_data_vocabulary=missing
    )
    async with classifier_gateway(
        settings, {REFUND_POLICY: 0.04}, response_cache=cache
    ) as gw:
        response = await send(gw, user(REFUND_POLICY))

    assert response.status_code == 200
    assert decisions(gw) == [(True, None)]
    assert reasons(gw) == ["vocabulary_missing"]
    assert (cache.lookups, cache.stores) == ([], [])
    (warning,) = warnings_of(caplog)
    assert "vocabulary_missing" in warning and str(missing) in warning


async def test_a_malformed_english_vocabulary_fails_safe(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    broken = tmp_path / "english_vocabulary.json"
    broken.write_text("not json")
    settings = classifier_settings(
        write_model(tmp_path / "classifier.json"), live_data_vocabulary=broken
    )
    async with classifier_gateway(settings, {REFUND_POLICY: 0.04}) as gw:
        await send(gw, user(REFUND_POLICY))

    assert reasons(gw) == ["vocabulary_invalid"]
    (warning,) = warnings_of(caplog)
    assert "vocabulary_invalid" in warning


async def test_a_model_trained_on_another_embedding_model_fails_safe(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    model_file = write_model(
        tmp_path / "classifier.json", embedding_model="other/model"
    )
    async with classifier_gateway(
        classifier_settings(model_file), {REFUND_POLICY: 0.04}
    ) as gw:
        await send(gw, user(REFUND_POLICY))

    assert decisions(gw) == [(True, None)]
    (warning,) = warnings_of(caplog)
    assert "other/model" in warning and EMBEDDING_MODEL in warning


async def test_no_embedding_model_fails_safe(caplog: pytest.LogCaptureFixture) -> None:
    async with running_gateway(build_classifier=True) as gw:
        await send(gw, user(REFUND_POLICY))
        assert gw.services.encoder is None

    assert decisions(gw) == [(True, None)]
    (warning,) = warnings_of(caplog)
    assert "EMBEDDING_MODEL" in warning


async def test_a_slow_classifier_fails_safe(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings = classifier_settings(
        write_model(tmp_path / "classifier.json"), live_data_timeout_s=0.1
    )
    async with classifier_gateway(settings, {REFUND_POLICY: 0.04}, delay_s=1.0) as gw:
        started = time.monotonic()
        await send(gw, user(REFUND_POLICY))
        elapsed = time.monotonic() - started

    assert elapsed < 0.9  # answered without waiting for the classifier
    assert decisions(gw) == [(True, None)]
    (warning,) = warnings_of(caplog)
    assert "timeout" in warning and "LIVE_DATA_TIMEOUT_S" in warning


async def test_the_first_request_after_startup_gets_a_score(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # A cold model: its first encode takes 0.3 s, three times LIVE_DATA_TIMEOUT_S.
    settings = classifier_settings(
        write_model(tmp_path / "classifier.json"), live_data_timeout_s=0.1
    )
    caplog.set_level(logging.INFO, logger="tokensaver.live_data")
    async with classifier_gateway(
        settings, {REFUND_STATUS: 0.93}, first_delay_s=0.3
    ) as gw:
        await send(gw, user(REFUND_STATUS))
        assert gw.services.encoder is not None
        fake = gw.services.encoder._encoder
        assert isinstance(fake, ScoreEncoder)

    assert decisions(gw) == [(True, 0.93)]
    assert warnings_of(caplog) == []
    # The startup warm-up took the slow first encode, in a worker thread like a request's.
    assert fake.encoded[0] == user_texts(WARM_UP_REQUEST)
    assert fake.threads[0] is not threading.main_thread()
    assert any("warmed up" in r.getMessage() for r in caplog.records)


async def test_a_failed_warm_up_does_not_stop_the_gateway(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings = classifier_settings(write_model(tmp_path / "classifier.json"))
    async with classifier_gateway(
        settings, {REFUND_STATUS: 0.93}, fail_first=True
    ) as gw:
        await send(gw, user(REFUND_STATUS))
        fail_safe_total = gw.services.live_data_metrics.live_data_fail_safe_total

    assert decisions(gw) == [(True, 0.93)]  # the classifier was kept, and now scores
    assert fail_safe_total == 0  # the warm-up is not a decision
    (warning,) = warnings_of(caplog)
    assert "warm-up failed" in warning and "cold model fell over" in warning


async def test_the_gateway_encoder_uses_gateway_embedding_device(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loaded: list[tuple[str, str]] = []

    def fake_load(model: str, device: str) -> SharedEncoder:
        loaded.append((model, device))
        return SharedEncoder(ScoreEncoder({}), model)

    monkeypatch.setattr("tokensaver.gateway.app.load_encoder", fake_load)
    monkeypatch.setenv(
        "EMBEDDING_DEVICE", "mps"
    )  # the data scripts' device; not the gateway's
    for overrides, device in [
        ({}, "cpu"),
        ({"gateway_embedding_device": "mps"}, "mps"),
    ]:
        settings = make_settings(embedding_model=EMBEDDING_MODEL, **overrides)
        async with running_gateway(settings=settings):
            pass
        assert loaded.pop() == (EMBEDDING_MODEL, device)


# --- Rules before the classifier (task 6.1) ---------------------------------------------------


@pytest.mark.parametrize(
    ("message", "kind"),
    [
        ("what's the status of order 88213", "keyword_number"),
        ("invoice no. 4471 is wrong", "keyword_number"),
        ("order number: 55102", "keyword_number"),
        ("the mug in order #9012 broke", "hash_number"),
        ("#123", "hash_number"),
        ("Account C-0042: is it still active?", "prefixed_id"),
        ("O-000123", "prefixed_id"),
        ("Can you resend invoice INV-000231?", "prefixed_id"),
        ("INV000231", "prefixed_id"),
        ("send the receipt to jane.doe@example.com", "email"),
        ("tracking number 1Z999AA10123456784 says delivered", "long_number"),
        ("call me on 555-123-4567", "long_number"),
        ("my account is 12345678", "long_number"),
        # Not identifiers: amounts, small numbers, years without an identifier word, Bitext placeholders.
        ("do you ship orders over $100 for free?", None),
        ("I want a refund 150 dollars", None),
        ("my #1 priority is a fast refund", None),
        ("it's been 10 days since I ordered", None),
        ("is the iPhone 15 in stock?", None),
        ("what happened in 2024 with your prices?", None),
        ("where is {{Order Number}}", None),
        ("how do I contact customer service?", None),
    ],
)
def test_the_identifier_rule_patterns(message: str, kind: str | None) -> None:
    assert identifier_kind(message) == kind


def reasons(gw: Gateway) -> list[str | None]:
    return [r.live_reason for r in gw.usage.rows]


def encoded_after_warm_up(gw: Gateway) -> list[list[str]]:
    assert gw.services.encoder is not None
    fake = gw.services.encoder._encoder
    assert isinstance(fake, ScoreEncoder)
    assert fake.encoded[0] == user_texts(WARM_UP_REQUEST)
    return fake.encoded[1:]


async def test_an_order_number_makes_a_request_live(tmp_path: Path) -> None:
    message = "what's the status of order 88213"
    settings = classifier_settings(write_model(tmp_path / "classifier.json"))
    async with classifier_gateway(settings, {message: 0.05}) as gw:
        await send(gw, user(message))
        rule_total = dict(gw.services.live_data_metrics.live_data_rule_total)

    assert decisions(gw) == [(True, None)]
    assert reasons(gw) == ["identifier"]
    assert encoded_after_warm_up(gw) == []  # the encoder was not called
    assert rule_total == {"identifier": 1}


async def test_an_email_address_makes_a_request_live(tmp_path: Path) -> None:
    message = "send the receipt to jane.doe@example.com"
    settings = classifier_settings(write_model(tmp_path / "classifier.json"))
    async with classifier_gateway(settings, {message: 0.05}) as gw:
        await send(gw, user(message))

    assert decisions(gw) == [(True, None)]
    assert reasons(gw) == ["identifier"]
    assert encoded_after_warm_up(gw) == []


async def test_a_non_english_query_is_live(tmp_path: Path) -> None:
    message = "Pourquoi ma commande n'est pas arrivée ?"
    settings = classifier_settings(write_model(tmp_path / "classifier.json"))
    async with classifier_gateway(settings, {message: 0.05}) as gw:
        await send(gw, user(message))

    assert decisions(gw) == [(True, None)]
    assert reasons(gw) == ["non_english"]
    assert encoded_after_warm_up(gw) == []


async def test_a_number_that_is_not_an_identifier_fires_no_rule(tmp_path: Path) -> None:
    message = "do you ship orders over $100 for free?"
    settings = classifier_settings(write_model(tmp_path / "classifier.json"))
    async with classifier_gateway(settings, {message: 0.05}) as gw:
        await send(gw, user(message))

    assert decisions(gw) == [(False, 0.05)]
    assert reasons(gw) == ["classified"]
    assert encoded_after_warm_up(gw) == [[message]]


async def test_language_detection_is_repeatable(tmp_path: Path) -> None:
    from langdetect import detect_langs

    message = "merci beaucoup"  # langdetect splits it between Romanian and French
    assert len(detect_langs(message)) > 1
    settings = classifier_settings(write_model(tmp_path / "classifier.json"))
    async with classifier_gateway(settings, {message: 0.05}) as gw:
        for _ in range(20):
            await send(gw, user(message))

    assert len(set(decisions(gw))) == 1 and len(set(reasons(gw))) == 1
    assert len({is_non_english(message, TEST_VOCABULARY) for _ in range(20)}) == 1


async def test_an_english_query_langdetect_misreads_fires_no_rule(
    tmp_path: Path,
) -> None:
    message = "How long does delivery take?"  # langdetect: Afrikaans, 0.99999
    assert langdetect_says_non_english(message)
    assert TEST_VOCABULARY.share(message) == 1.0
    settings = classifier_settings(write_model(tmp_path / "classifier.json"))
    async with classifier_gateway(settings, {message: 0.05}) as gw:
        await send(gw, user(message))

    assert decisions(gw) == [(False, 0.05)]
    assert reasons(gw) == ["classified"]


@pytest.mark.parametrize(
    ("text", "share"),
    [
        ("How long does delivery take?", 1.0),
        ("Pourquoi ma commande n'est pas arrivée ?", 0.0),
        ("where is my {{Order Number}} order", 1.0),  # placeholders hold no words
        ("12345 !!", 0.0),  # no words at all
        ("where is my pedido", 0.75),
    ],
)
def test_english_word_share(text: str, share: float) -> None:
    assert TEST_VOCABULARY.share(text) == share


def test_a_message_with_no_words_rests_on_langdetect_alone() -> None:
    assert is_non_english("???", TEST_VOCABULARY)


def test_a_rule_on_any_user_message_fires() -> None:
    assert (
        fired_rule(["how do refunds work?", "and order 88213?"], TEST_VOCABULARY)
        == "identifier"
    )
    assert (
        fired_rule(
            ["how do refunds work?", "Wo ist meine Bestellung?"], TEST_VOCABULARY
        )
        == "non_english"
    )
    assert fired_rule(["how do refunds work?", "thanks!"], TEST_VOCABULARY) is None


def test_the_english_vocabulary_is_built_only_from_train_queries(
    training_dir: Paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for hard_cases in (tmp_path / DEV_PATH, tmp_path / TEST_PATH):
        hard_cases.parent.mkdir(parents=True, exist_ok=True)
        hard_cases.write_bytes(b"\xff not readable as JSON lines")
    monkeypatch.chdir(
        tmp_path
    )  # the hard-case paths are relative: here both are unreadable

    def even_rows_are_english(
        text: str,
    ) -> bool:  # Arena train rows are "arena train prompt <i>", i < 30
        return int(text.split()[-1]) % 2 == 0

    vocabulary = build_vocabulary(
        training_dir.root, min_arena_rows=15, is_english=even_rows_are_english
    )
    too_rare = build_vocabulary(
        training_dir.root, min_arena_rows=16, is_english=even_rows_are_english
    )
    no_english_arena = build_vocabulary(
        training_dir.root, min_arena_rows=1, is_english=lambda text: False
    )

    train_rows = pq.read_table(training_dir.prepared("queries_train")).to_pylist()
    bitext_words = {
        word
        for row in train_rows
        if row["source"] == "bitext"
        for word in re.findall(r"[a-z]+", row["text"])
    }
    # "arena" and "prompt" are in 15 English Arena train rows: enough at 15, too rare at 16.
    assert vocabulary.words == bitext_words | {"arena", "prompt"}
    assert too_rare.words == no_english_arena.words == bitext_words
    assert "validation" not in vocabulary.words  # only in validation rows
    assert vocabulary.rows == 4 * SPLIT_SIZES["train"] + 15
    assert vocabulary.manifest_sha256 == sha256_file(training_dir.manifest)
    written = write_vocabulary(tmp_path / "vocabulary.json", vocabulary)
    assert EnglishVocabulary.read(written) == vocabulary
    assert written.read_bytes() == vocabulary.to_json().encode()


@pytest.mark.parametrize(
    "content",
    ['{"format": 1, "words": []}', '{"format": 1, "words": ["Two Words"]}', "[]", "{"],
)
def test_a_malformed_english_vocabulary_is_refused(
    tmp_path: Path, content: str
) -> None:
    path = tmp_path / "vocabulary.json"
    path.write_text(content)
    with pytest.raises(VocabularyFileError):
        EnglishVocabulary.read(path)


async def test_a_request_without_user_text_fails_safe(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings = classifier_settings(write_model(tmp_path / "classifier.json"))
    async with classifier_gateway(settings) as gw:
        await send(gw, {"role": "system", "content": "Say hello."})

    assert decisions(gw) == [(True, None)]
    (warning,) = warnings_of(caplog)
    assert "no_user_text" in warning


async def test_a_classifier_that_raises_fails_safe(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class Broken:
        async def decide(self, request: ChatCompletionRequest) -> LiveDecision:
            raise RuntimeError("boom")

    async with running_gateway(live_data=Broken()) as gw:
        await send(gw, user(REFUND_POLICY))

    assert decisions(gw) == [(True, None)]
    assert any("error" in w for w in warnings_of(caplog))


def test_only_the_text_of_user_messages_is_scored() -> None:
    request = ChatCompletionRequest.model_validate(
        {
            "messages": [
                {"role": "system", "content": "sys"},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "where is"},
                        {"type": "image_url", "image_url": {"url": "data:,"}},
                        {"type": "text", "text": "my order"},
                    ],
                },
                {"role": "assistant", "content": "a"},
                {"role": "user", "content": "   "},
                {"role": "user", "content": None},
            ]
        }
    )
    assert user_texts(request) == ["where is\nmy order"]


# --- 4.2 The response-cache gate ------------------------------------------------------------------

WHERE_IS_MY_ORDER = "where is my order"


async def test_live_query_bypasses_cache(tmp_path: Path) -> None:
    cache = RecordingResponseCache({WHERE_IS_MY_ORDER: "Cached: it shipped."})
    settings = classifier_settings(
        write_model(tmp_path / "classifier.json"),
        customer_signing_enabled=True,
        customer_signing_key_encryption_key=SIGNING_KEY_TEXT,
        customer_id_hash_salt=HASH_SALT,
    )
    async with classifier_gateway(
        settings, {WHERE_IS_MY_ORDER: 0.97}, response_cache=cache, clock=signing_clock()
    ) as gw:
        secret = await give_signing_secret(gw)
        response = await gw.client.post(
            URL,
            json={"messages": [user(WHERE_IS_MY_ORDER)]},
            headers={**gw.auth(), **customer_headers(secret, "C-0001")},
        )

    assert (cache.lookups, cache.stores) == ([], [])
    assert response.json()["choices"][0]["message"]["content"] == "Hello"
    assert len(gw.provider.calls) == 1
    (row,) = gw.usage.rows
    assert (row.route, row.live_data) == ("large", True)


async def test_a_fixed_live_answer_bypasses_cache(tmp_path: Path) -> None:
    # A named id with no customer: the identifier rule decides live, and the answer is sign-in.
    question = "where is my order O-000012"
    cache = RecordingResponseCache({question: "Cached: it shipped."})
    settings = classifier_settings(write_model(tmp_path / "classifier.json"))
    async with classifier_gateway(settings, {}, response_cache=cache) as gw:
        response = await send(gw, user(question))

    assert (cache.lookups, cache.stores) == ([], [])
    assert response.json()["choices"][0]["message"]["content"] == SIGN_IN
    assert gw.provider.calls == []
    (row,) = gw.usage.rows
    assert (row.route, row.live_data, row.account_outcome) == ("fixed", True, "sign_in")
    assert row.live_reason == "identifier"


async def test_a_static_query_uses_the_response_cache(tmp_path: Path) -> None:
    cache = RecordingResponseCache()
    settings = classifier_settings(write_model(tmp_path / "classifier.json"))
    provider = FakeProvider(Reply("Refunds take 5 days."))
    async with classifier_gateway(
        settings, {REFUND_POLICY: 0.04}, response_cache=cache, provider=provider
    ) as gw:
        first = await send(gw, user(REFUND_POLICY))
        second = await send(gw, user(REFUND_POLICY))

    assert len(provider.calls) == 1
    assert cache.stores == [REFUND_POLICY]
    assert cache.lookups == [REFUND_POLICY, REFUND_POLICY]
    answer = "Refunds take 5 days."
    for response in (first, second):
        assert response.json()["choices"][0]["message"]["content"] == answer
    miss, hit = gw.usage.rows
    assert (miss.route, miss.cache_hit) == ("large", False)
    assert (hit.route, hit.cache_hit, hit.projected_cost_usd) == ("cache", True, 0)
    assert (hit.live_data, round(hit.live_score or 0, 6)) == (False, 0.04)


async def test_a_streaming_request_skips_the_response_cache(tmp_path: Path) -> None:
    cache = RecordingResponseCache({REFUND_POLICY: "Cached."})
    settings = classifier_settings(write_model(tmp_path / "classifier.json"))
    async with classifier_gateway(
        settings, {REFUND_POLICY: 0.04}, response_cache=cache
    ) as gw:
        await send(gw, user(REFUND_POLICY), stream=True)

    assert (cache.lookups, cache.stores) == ([], [])
    assert len(gw.provider.calls) == 1
    (row,) = gw.usage.rows
    assert (row.route, row.stream, row.live_data) == ("large", True, False)


async def test_a_failing_response_cache_is_a_miss(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class Failing(RecordingResponseCache):
        async def lookup(self, request: ChatCompletionRequest) -> ChatCompletion | None:
            raise ConnectionError("cache down")

        async def store(
            self, request: ChatCompletionRequest, completion: ChatCompletion
        ) -> None:
            raise ConnectionError("cache down")

    async with running_gateway(response_cache=Failing()) as gw:
        response = await send(gw, user(REFUND_POLICY))

    assert response.json()["choices"][0]["message"]["content"] == "Hello"
    assert len(gw.provider.calls) == 1
    assert len([w for w in warnings_of(caplog) if "response-cache" in w]) == 2


async def test_the_gate_never_calls_its_cache_for_a_live_decision() -> None:
    cache = RecordingResponseCache({REFUND_STATUS: "x"})
    gate = CacheGate(cache)
    request = ChatCompletionRequest.model_validate({"messages": [user(REFUND_STATUS)]})
    completion = ChatCompletion.model_validate(completion_dict("y"))
    for live in (
        LiveDecision(live=True, score=0.9, reason="classified"),
        LiveDecision(live=True, score=None, reason="timeout"),
    ):
        assert await gate.lookup(request, live) is None
        await gate.store(request, completion, live)

    assert (cache.lookups, cache.stores) == ([], [])


# --- 4.3 Logging the decision (needs `make up`) ---------------------------------------------------


@pytest.mark.db
async def test_decision_and_score_are_logged(
    tmp_path: Path,
    pg_store: PostgresTenantStore,
    pg_usage: PostgresUsageStore,
    pg_engine: AsyncEngine,
) -> None:
    tenant, key = await pg_store.create("acme")
    settings = classifier_settings(write_model(tmp_path / "classifier.json"))
    encoder = SharedEncoder(
        ScoreEncoder({REFUND_STATUS: 0.83, REFUND_POLICY: 0.12}), EMBEDDING_MODEL
    )
    app = create_app(
        settings,
        provider=FakeProvider(),
        tenant_store=pg_store,
        health_checks={},
        usage_store=pg_usage,
        prompt_cache_store=InMemoryPromptCacheStore(),
        encoder=encoder,
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://gw"
        ) as client,
    ):
        for message in (REFUND_STATUS, REFUND_POLICY):
            response = await client.post(
                URL,
                json={"messages": [user(message)]},
                headers={"Authorization": f"Bearer {key}"},
            )
            assert response.status_code == 200

    async with pg_engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT live_data, live_score, live_reason FROM request_log"
                    " WHERE tenant_id = :t ORDER BY id"
                ),
                {"t": tenant.id},
            )
        ).all()
    assert [(live, round(score, 6), reason) for live, score, reason in rows] == [
        (True, 0.83, "classified"),
        (False, 0.12, "classified"),
    ]


@pytest.mark.db
async def test_a_rule_decision_is_logged_without_the_identifier(
    tmp_path: Path,
    pg_store: PostgresTenantStore,
    pg_usage: PostgresUsageStore,
    pg_engine: AsyncEngine,
) -> None:
    tenant, key = await pg_store.create("acme")
    settings = classifier_settings(write_model(tmp_path / "classifier.json"))
    app = create_app(
        settings,
        provider=FakeProvider(),
        tenant_store=pg_store,
        health_checks={},
        usage_store=pg_usage,
        prompt_cache_store=InMemoryPromptCacheStore(),
        encoder=SharedEncoder(ScoreEncoder({}), EMBEDDING_MODEL),
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://gw"
        ) as client,
    ):
        response = await client.post(
            URL,
            json={"messages": [user("what's the status of order 88213")]},
            headers={"Authorization": f"Bearer {key}"},
        )
        assert response.status_code == 200

    async with pg_engine.connect() as conn:
        (row,) = (
            (
                await conn.execute(
                    text("SELECT * FROM request_log WHERE tenant_id = :t"),
                    {"t": tenant.id},
                )
            )
            .mappings()
            .all()
        )
    assert (row["live_data"], row["live_score"], row["live_reason"]) == (
        True,
        None,
        "identifier",
    )
    assert not [column for column, value in row.items() if "88213" in str(value)]


# --- Hard cases and the evaluation (tasks 5.1, 5.2) ----------------------------------------


def test_the_committed_hard_cases_are_accepted() -> None:
    cases = load_hard_cases(
        ROOT / "evals" / "datasets" / "live_data_hard_cases_dev.jsonl"
    )

    pairs = {case.pair for case in cases if case.pair is not None}
    singles = [case for case in cases if case.pair is None]
    assert 80 <= len(cases) <= 120  # about 100
    assert len(pairs) >= 30 and len(singles) >= 15
    assert {case.label for case in singles} == {"live", "static"}


@pytest.mark.parametrize(
    ("lines", "named"),
    [
        (['{"id": "a", "text": "t", "label": "live", "pair": null}'], "missing note"),
        (
            ['{"id": "a", "text": "t", "label": "maybe", "pair": null, "note": ""}'],
            "label",
        ),
        (
            ['{"id": "a", "text": " ", "label": "live", "pair": null, "note": ""}'],
            "text",
        ),
        (["not json"], ":1: not valid JSON"),
        (
            [
                '{"id": "a", "text": "t", "label": "live", "pair": null, "note": ""}',
                '{"id": "a", "text": "u", "label": "static", "pair": null, "note": ""}',
            ],
            "also on line 1",
        ),
        (
            [
                '{"id": "a", "text": "t", "label": "live", "pair": "p1", "note": ""}',
                '{"id": "b", "text": "u", "label": "live", "pair": "p1", "note": ""}',
            ],
            "pair p1 (a, b) must have one live and one static half",
        ),
        (
            ['{"id": "a", "text": "t", "label": "live", "pair": "p1", "note": ""}'],
            "pair p1 (a)",
        ),
    ],
)
def test_the_hard_case_loader_names_the_fault(
    tmp_path: Path, lines: list[str], named: str
) -> None:
    path = tmp_path / "hard.jsonl"
    path.write_text("\n".join(lines) + "\n")

    with pytest.raises(HardCaseError) as info:
        load_hard_cases(path)

    assert named in str(info.value)


class EvalSetup:
    """A trained model on the planted training data, and planted dev and test hard cases.

    Hard-case vectors point along the model's weights (scored live) or against them (scored static), so each test
    sets the hard-case live recall exactly. Hard-case texts are plain English with no identifier, so no rule fires
    on them unless a test adds such a case.
    """

    def __init__(self, tmp_path: Path, data: Paths) -> None:
        self.tmp_path = tmp_path
        self.data = data
        intents = _intents_file(tmp_path, LIVE_INTENTS, STATIC_INTENTS)
        self.model_file = tmp_path / "classifier.json"
        model = train(data.root, intents, MODEL, categories_file(data)).model
        model.write(self.model_file)
        direction = model.weights / np.linalg.norm(model.weights)
        self.live_vector, self.static_vector = direction, -direction
        assert model.scores(np.asarray([self.live_vector]))[0] >= model.threshold
        assert model.scores(np.asarray([self.static_vector]))[0] < model.threshold
        self.planted: dict[str, np.ndarray] = {}
        self.encoders = 0
        self.settings = eval_live_data.EvalSettings(
            _env_file=None,  # type: ignore[call-arg]
            embedding_model=MODEL,
            live_data_model=self.model_file,
            live_data_vocabulary=write_vocabulary(tmp_path / "english_vocabulary.json"),
        )
        self.paths = eval_live_data.EvalPaths(
            data_root=data.root,
            intents=intents,
            dev_hard_cases=tmp_path / "hard_dev.jsonl",
            test_hard_cases=tmp_path / "hard_test.jsonl",
            review_file=tmp_path / "hard_test.review.json",
            report=tmp_path / "reports" / "live_data.md",
        )
        self.write_hard_cases("dev", live_hits=4, live_misses=0, static=4)

    def path(self, which: str) -> Path:
        return (
            self.paths.dev_hard_cases if which == "dev" else self.paths.test_hard_cases
        )

    def write_hard_cases(
        self,
        which: str,
        live_hits: int,
        live_misses: int,
        static: int,
        extra: Sequence[tuple[str, str, str, np.ndarray]] = (),
    ) -> None:
        """Live cases scored live (hits) or static (misses), static cases scored static, then `extra` cases
        given as (id, text, label, vector)."""
        rows = []
        cases = [
            (
                f"{kind}-{i}",
                f"Could you please help me with the {which} {kind} question, case {i}?",
                label,
                vector,
            )
            for kind, n, label, vector in (
                ("hit", live_hits, "live", self.live_vector),
                ("miss", live_misses, "live", self.static_vector),
                ("static", static, "static", self.static_vector),
            )
            for i in range(n)
        ]
        for _, query, _, _ in cases:
            assert fired_rule([query], TEST_VOCABULARY) is None, query
        for case_id, query, label, vector in [*cases, *extra]:
            self.planted[query] = vector
            rows.append(
                {"id": case_id, "text": query, "label": label, "pair": None, "note": ""}
            )
        self.path(which).write_text("".join(json.dumps(row) + "\n" for row in rows))

    def record_review(self) -> None:
        """A temporary review record of the current test file (the reviewer writes the real one)."""
        self.paths.review_file.write_text(
            json.dumps(
                {
                    "sha256": sha256_file(self.paths.test_hard_cases),
                    "reviewed_by": "test reviewer",
                    "reviewed_on": "2026-12-19",
                }
            )
        )

    def encoder(self, settings: eval_live_data.EvalSettings) -> PlantedEncoder:
        self.encoders += 1
        return PlantedEncoder(self.planted)

    def run(self) -> tuple[eval_live_data.Outcome, str, str]:
        out = io.StringIO()
        outcome = eval_live_data.run(self.paths, self.settings, self.encoder, out)
        return outcome, self.paths.report.read_text(), out.getvalue()


@pytest.fixture
def evaluation(tmp_path: Path, training_dir: Paths) -> EvalSetup:
    return EvalSetup(tmp_path, training_dir)


def test_the_evaluation_reports_every_set(evaluation: EvalSetup) -> None:
    order = "Where is my order 55123? It has not arrived."
    evaluation.write_hard_cases(
        "dev",
        live_hits=8,
        live_misses=2,
        static=5,
        extra=[("rule-0", order, "live", evaluation.static_vector)],
    )
    evaluation.write_hard_cases("test", live_hits=9, live_misses=1, static=5)

    outcome, report, printed = evaluation.run()

    threshold = LiveDataModel.read(evaluation.model_file).threshold
    sets = outcome.sets
    assert list(sets) == ["bitext", "synthetic", "dev", "test"]
    b, syn = sets["bitext"].classifier, sets["synthetic"].classifier
    assert (b.live, b.static) == (
        2 * SPLIT_SIZES["validation"],
        2 * SPLIT_SIZES["validation"],
    )
    assert (syn.live, syn.static) == (
        SYNTHETIC_SIZES["validation"],
        SYNTHETIC_SIZES["validation"],
    )
    assert b.recall >= 0.99 and syn.recall >= 0.99
    dev, test = sets["dev"], sets["test"]
    assert (dev.decision.live, dev.decision.static, dev.decision.live_flagged) == (
        11,
        5,
        9,
    )  # the rule caught one
    assert dev.rules == {"identifier": 1, "non_english": 0}
    assert (test.decision.recall, test.decision.precision) == (0.9, 1.0)
    assert f"Threshold: {threshold:.4f}, from the model file" in report
    for name, gate, m in (
        ("Bitext validation", "99%", b),
        ("Synthetic validation", "97%", syn),
    ):
        assert (
            f"| {name} | {m.recall:.4f} | {gate} | {m.precision:.4f} | {m.live} "
            f"| {m.static} |" in report
        )
    assert (
        "| Dev hard cases | 0.8182 | 1.0000 | 11 | 5 | 9 | 0 | 1 (6.2%) | 0 (0.0%) |"
        in report
    )
    assert (
        "| Test hard cases | 0.9000 | 1.0000 | 10 | 5 | 9 | 0 | 0 (0.0%) | 0 (0.0%) |"
        in report
    )
    assert "## Misclassified dev hard cases (2)" in report
    assert "## Misclassified test hard cases (1)" in report
    assert "Arena validation prompts the classifier calls live" in report
    assert f"threshold {threshold:.4f}" in printed
    assert "Dev hard cases: decision live recall 0.8182" in printed
    assert evaluation.encoders == 1  # the hard cases were embedded once...
    evaluation.run()
    assert evaluation.encoders == 1  # ...and read from the cache afterwards


def _set_with_recall(hits: int, total: int) -> eval_live_data.SetResult:
    live = np.ones(total, dtype=bool)
    scores = np.where(np.arange(total) < hits, 0.9, 0.1)
    return eval_live_data.score_set(
        ["a question"] * total, live, scores, 0.5, TEST_VOCABULARY
    )


@pytest.mark.parametrize(
    ("bitext_hits", "synthetic_hits", "fails"),
    [
        (99, 98, []),  # synthetic at 98%: passes its 97% gate
        (99, 97, []),
        (99, 96, ["synthetic validation"]),
        (98, 100, ["bitext validation"]),  # Bitext stays at 99%
    ],
)
def test_synthetic_validation_is_gated_at_97_live_recall(
    bitext_hits: int, synthetic_hits: int, fails: list[str]
) -> None:
    sets = {
        "bitext": _set_with_recall(bitext_hits, 100),
        "synthetic": _set_with_recall(synthetic_hits, 100),
    }

    failures = eval_live_data.judge(sets, None, [])

    assert [f.split(":")[0] for f in failures] == fails


def test_synthetic_validation_below_97_live_recall_fails_the_evaluation(
    tmp_path: Path,
) -> None:
    root = tmp_path / "data"
    (root / "processed").mkdir(parents=True)
    evaluation = EvalSetup(tmp_path, make_training_dir(root, hard_synthetic_live=True))

    outcome, report, printed = evaluation.run()

    synthetic = pq.read_table(synthetic_path(root)).to_pandas()
    (hard_id,) = synthetic.loc[synthetic["text"] == HARD_SYNTHETIC_LIVE, "query_id"]
    recall = outcome.sets["synthetic"].classifier.recall
    assert outcome.sets["bitext"].classifier.recall >= 0.99
    assert not outcome.passed
    assert outcome.failures == [
        f"synthetic validation: the classifier's live recall {recall:.4f} is below 97%"
    ]
    section = report.split("Synthetic validation live queries the classifier misses (")[
        1
    ]
    assert f"| {hard_id} | my_points |" in section
    assert hard_id in printed.split("missed")[1]


def test_the_evaluation_runs_without_a_test_set(evaluation: EvalSetup) -> None:
    assert not evaluation.paths.test_hard_cases.exists()

    outcome, report, printed = evaluation.run()

    assert outcome.passed and outcome.review is None
    assert "test" not in outcome.sets
    assert "no test set yet" in report and "no test set yet" in printed
    assert "Misclassified test hard cases" not in report


def test_misclassified_test_cases_are_named_only_by_id(evaluation: EvalSetup) -> None:
    evaluation.write_hard_cases("test", live_hits=3, live_misses=2, static=2)
    miss_texts = [t for t in evaluation.planted if "test miss" in t]

    _, report, printed = evaluation.run()

    section = report.split("## Misclassified test hard cases (2)")[1]
    assert "| miss-0 | live |" in section and "| miss-1 | live |" in section
    assert not any(text in report or text in printed for text in miss_texts)
    assert "test hit" not in report and "test static" not in report


def test_dev_hard_cases_are_never_gated(evaluation: EvalSetup) -> None:
    evaluation.write_hard_cases("dev", live_hits=79, live_misses=21, static=5)
    evaluation.write_hard_cases("test", live_hits=96, live_misses=4, static=5)
    evaluation.record_review()

    outcome, report, _ = evaluation.run()

    assert outcome.passed
    assert outcome.sets["dev"].decision.recall == 0.79
    assert "| Dev hard cases | 0.7900 |" in report


def test_a_test_case_that_near_duplicates_training_data_fails_the_evaluation(
    evaluation: EvalSetup,
) -> None:
    synthetic = pq.read_table(synthetic_path(evaluation.data.root)).to_pandas()
    row = synthetic[synthetic["split"] == "train"].iloc[0]
    training_vector = EmbeddingCache(
        evaluation.data.embeddings / model_slug(MODEL), MODEL
    ).vectors([row["text"]])[0]
    rng = np.random.default_rng(11)
    twin = _unit(training_vector + 0.1 * _unit(rng.normal(size=DIM)))
    assert 0.98 <= float(twin @ training_vector) < 1.0
    text = "Could you please tell me how the reward points work here?"
    evaluation.write_hard_cases(
        "test",
        live_hits=10,
        live_misses=0,
        static=5,
        extra=[("leak-0", text, row["label"], twin)],
    )

    outcome, report, printed = evaluation.run()

    assert not outcome.passed
    (failure,) = outcome.failures
    assert "leak-0" in failure and row["query_id"] in failure
    assert text not in failure and text not in report and text not in printed
    assert row["text"] not in failure


def test_hard_cases_are_report_only_until_reviewed(evaluation: EvalSetup) -> None:
    evaluation.write_hard_cases("test", live_hits=90, live_misses=10, static=5)

    outcome, report, printed = evaluation.run()

    assert outcome.passed
    assert outcome.sets["test"].decision.recall == 0.90
    assert "| Test hard cases | 0.9000 |" in report
    assert "not yet reviewed" in report and "not yet reviewed" in printed


def test_reviewed_hard_cases_need_95_live_recall(evaluation: EvalSetup) -> None:
    evaluation.write_hard_cases("test", live_hits=93, live_misses=7, static=5)
    evaluation.record_review()

    outcome, report, _ = evaluation.run()

    assert not outcome.passed
    (failure,) = outcome.failures
    assert "0.93" in failure and "95%" in failure
    assert "Result: **fail**" in report

    evaluation.write_hard_cases("test", live_hits=96, live_misses=4, static=5)
    evaluation.record_review()

    outcome, report, _ = evaluation.run()

    assert outcome.passed
    assert outcome.sets["test"].decision.recall == 0.96
    assert "reviewed by test reviewer on 2026-12-19" in report


def test_hard_cases_changed_after_their_review_fail_the_evaluation(
    evaluation: EvalSetup,
) -> None:
    evaluation.write_hard_cases("test", live_hits=100, live_misses=0, static=5)
    evaluation.record_review()
    first_static = next(t for t in evaluation.planted if "test static" in t)
    with evaluation.paths.test_hard_cases.open("a") as f:
        f.write(
            json.dumps(
                {
                    "id": "new",
                    "text": first_static,
                    "label": "static",
                    "pair": None,
                    "note": "",
                }
            )
            + "\n"
        )

    outcome, report, _ = evaluation.run()

    assert not outcome.passed
    (failure,) = outcome.failures
    assert "changed since their review" in failure and "reviewed again" in failure
    assert "changed since their review" in report


def _review_args(evaluation: EvalSetup) -> list[str]:
    return [
        "--test-hard-cases",
        str(evaluation.paths.test_hard_cases),
        "--review-file",
        str(evaluation.paths.review_file),
        "review",
        "--by",
        "test reviewer",
    ]


def test_a_review_is_recorded_only_from_a_terminal(
    evaluation: EvalSetup,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    evaluation.write_hard_cases("test", live_hits=10, live_misses=0, static=5)
    monkeypatch.setattr("sys.stdin", io.StringIO("yes\n"))  # piped: not a terminal

    assert eval_live_data.main(_review_args(evaluation)) == 1

    assert not evaluation.paths.review_file.exists()
    assert "only interactively, from a terminal" in capsys.readouterr().err


class FakeTerminal(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.mark.parametrize(("answer", "recorded"), [("yes\n", True), ("no\n", False)])
def test_a_confirmed_review_at_a_terminal_records_the_file_hash(
    evaluation: EvalSetup,
    monkeypatch: pytest.MonkeyPatch,
    answer: str,
    recorded: bool,
) -> None:
    # Only ever against a temporary file: the real review is the reviewer's, in their own terminal.
    evaluation.write_hard_cases("test", live_hits=10, live_misses=0, static=5)
    monkeypatch.setattr("sys.stdin", FakeTerminal(answer))

    code = eval_live_data.main(_review_args(evaluation))

    assert (code == 0) is recorded
    assert evaluation.paths.review_file.exists() is recorded
    if recorded:
        record = json.loads(evaluation.paths.review_file.read_text())
        assert record["sha256"] == sha256_file(evaluation.paths.test_hard_cases)
        assert (record["reviewed_by"], record["cases"]) == ("test reviewer", 15)
        outcome, _, _ = evaluation.run()
        assert outcome.review is not None and outcome.review.state == "matches"
