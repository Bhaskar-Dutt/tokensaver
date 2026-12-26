"""Training the live-data classifier (design decisions 2 and 3). Dev only: imports scikit-learn.

Reads exactly three data files: `queries_train.parquet`, `queries_validation.parquet` and the synthetic queries
(`<data dir>/synthetic/live_data_queries.parquet`, its train and validation rows), plus the committed manifest (to
check every Bitext row's split), the category list (to check every synthetic row's label) and the embedding cache.
It never opens the test split, the replay set or either hard-case file: the tuning set is validation, as for every
change. `build_vocabulary` reads only `queries_train` (and the manifest).
"""

import hashlib
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from tokensaver.classifier import synthetic
from tokensaver.classifier.intents import load_intent_labels
from tokensaver.classifier.model import (
    MIN_RECALL,
    SYNTHETIC_MIN_RECALL,
    LiveDataModel,
    ThresholdChoice,
    choose_threshold,
    metrics_at,
)
from tokensaver.classifier.vocabulary import EnglishVocabulary, words
from tokensaver.data import sources
from tokensaver.data.embed import EmbeddingCache, model_slug
from tokensaver.data.pipeline import Paths
from tokensaver.data.revisions import sha256_file

SPLIT_FILES = {"train": "queries_train", "validation": "queries_validation"}
COLUMNS = ["query_id", "text", "intent", "source"]
C_GRID = (0.1, 1.0, 10.0)
SYNTHETIC_WEIGHTS = (1.0, 5.0, 20.0)
# Design decision 3: passing settings whose Bitext validation precision is within this of the best count as tied.
PRECISION_TIE = 0.005
SYNTHETIC_COLUMNS = ["query_id", "text", "label", "category", "split"]
PARTS = ("bitext", "synthetic")
MAX_ITER = 2_000
# An Arena word joins the English vocabulary when this many English Arena train prompts hold it (design decision 14).
MIN_ARENA_ROWS = 20


class TrainingDataError(ValueError):
    """The split files disagree with the committed manifest, or the synthetic file with its category list."""


@dataclass(frozen=True)
class TrainingResult:
    model: LiveDataModel
    choices: dict[
        str, ThresholdChoice
    ]  # each validation part, at the model's threshold
    train_ids: tuple[str, ...]  # Bitext
    validation_ids: tuple[str, ...]  # Bitext
    synthetic_train_ids: tuple[str, ...]
    synthetic_validation_ids: tuple[str, ...]
    arena_live_share: float | None


def read_split(paths: Paths, split: str) -> pd.DataFrame:
    return pq.read_table(
        paths.prepared(SPLIT_FILES[split]), columns=COLUMNS
    ).to_pandas()


def check_against_manifest(
    frames: dict[str, pd.DataFrame], manifest_path: Path
) -> None:
    """Every row must be in the manifest, under the split whose file it came from."""
    manifest = pq.read_table(
        manifest_path, columns=["source", "row_id", "split"]
    ).to_pandas()
    listed = manifest.set_index(["source", "row_id"])["split"]
    problems = []
    for split, frame in frames.items():
        keys = pd.MultiIndex.from_frame(frame[["source", "query_id"]])
        found = listed.reindex(keys).to_numpy()
        wrong = found != split  # a row missing from the manifest compares unequal too
        if wrong.any():
            ids, where = frame["query_id"].to_numpy()[wrong], found[wrong]
            shown = ", ".join(
                f"{q} ({w if isinstance(w, str) else 'not listed'})"
                for q, w in zip(ids[:5], where[:5], strict=True)
            )
            problems.append(
                f"{int(wrong.sum())} rows of {SPLIT_FILES[split]} are not in that split "
                f"in the manifest: {shown}"
            )
    if problems:
        raise TrainingDataError("; ".join(problems))


def build_vocabulary(
    data_root: Path,
    min_arena_rows: int = MIN_ARENA_ROWS,
    is_english: Callable[[str], bool] = sources.is_english,
) -> EnglishVocabulary:
    """The English vocabulary of the non-English rule (design decision 14), from `queries_train` only, after
    checking its rows against the manifest: every word of its Bitext rows, plus every word found in at least
    `min_arena_rows` of its Arena rows that langdetect calls English. English Arena prompts often quote other
    languages, so a word must recur to count. Reads no other split."""
    paths = Paths(data_root)
    frame = read_split(paths, "train")
    check_against_manifest({"train": frame}, paths.manifest)
    bitext = frame.loc[frame["source"] == "bitext", "text"].tolist()
    arena = [t for t in frame.loc[frame["source"] == "arena", "text"] if is_english(t)]
    rows_with: Counter[str] = Counter()
    for text in arena:
        rows_with.update(set(words(text)))
    recurring = {word for word, n in rows_with.items() if n >= min_arena_rows}
    built = EnglishVocabulary.build(bitext, "", sha256_file(paths.manifest))
    return replace(
        built,
        words=built.words | recurring,
        built_from=(
            f"queries_train: every word of {len(bitext)} Bitext rows, plus the words found in "
            f"{min_arena_rows} or more of {len(arena)} Arena rows that langdetect calls English"
        ),
        rows=len(bitext) + len(arena),
    )


def synthetic_path(data_root: Path) -> Path:
    return data_root / "synthetic" / synthetic.QUERIES_FILE


def read_synthetic(
    path: Path,
    categories_path: Path,
    review_path: Path = synthetic.DEFAULT_REVIEW,
) -> dict[str, pd.DataFrame]:
    """The synthetic train and validation rows. Each must be in a listed category and carry its label, unless the account
    boundary (`synthetic.boundary_label`) or the reviewer's review file relabels it."""
    if not path.exists():
        raise TrainingDataError(
            f"no synthetic queries at {path} (run `make data-live-synthetic`)"
        )
    frame = pq.read_table(path, columns=SYNTHETIC_COLUMNS).to_pandas()
    try:
        plan = synthetic.load_plan(categories_path)
        review = synthetic.load_review(review_path)
    except synthetic.SyntheticDataError as exc:
        raise TrainingDataError(str(exc)) from exc
    label_of = {c.name: c.label for c in plan.categories}
    relabelled = {(synthetic.normalised(r.text), r.label) for r in review.relabelled}
    listed = [
        (synthetic.normalised(t), lab)
        for t, lab in zip(frame["text"], frame["label"], strict=True)
    ]
    expected = [
        synthetic.boundary_label(c, label_of[c], text) if c in label_of else None
        for c, text in zip(frame["category"], frame["text"], strict=True)
    ]
    wrong = frame[
        (pd.Series(expected, index=frame.index) != frame["label"])
        & ~pd.Series([key in relabelled for key in listed], index=frame.index)
    ]
    if len(wrong):
        shown = ", ".join(
            f"{r.query_id} ({r.category}, {r.label})"
            for r in wrong.head(5).itertuples()
        )
        raise TrainingDataError(
            f"{len(wrong)} synthetic rows are not labelled as their category in {categories_path}: {shown}"
        )
    bad_split = frame[~frame["split"].isin(list(SPLIT_FILES))]
    if len(bad_split):
        raise TrainingDataError(
            f"{len(bad_split)} synthetic rows have a split other than train or validation: "
            + ", ".join(bad_split["query_id"].head(5))
        )
    return {
        split: frame[frame["split"] == split].reset_index(drop=True)
        for split in SPLIT_FILES
    }


def _round(value: float) -> float:
    return round(float(value), 6)


@dataclass(frozen=True)
class GridCandidate:
    """One grid setting, measured at its own operating point: the threshold for 99% live recall on Bitext validation."""

    c: float
    weight: float
    average_precision: dict[str, float]
    threshold: float
    bitext_recall: float
    bitext_precision: float
    synthetic_recall: float
    arena_live_share: float | None

    @property
    def name(self) -> str:
        return f"C={self.c:g} weight={self.weight:g}"

    @property
    def passes_gates(self) -> bool:
        """Every recall gate of the eval, on validation: 99% on Bitext, 97% on synthetic."""
        return (
            self.bitext_recall >= MIN_RECALL
            and self.synthetic_recall >= SYNTHETIC_MIN_RECALL
        )

    def row(self) -> dict[str, object]:
        return {
            "average_precision": {
                k: _round(v) for k, v in self.average_precision.items()
            },
            "threshold": _round(self.threshold),
            "bitext_recall": _round(self.bitext_recall),
            "bitext_precision": _round(self.bitext_precision),
            "synthetic_recall": _round(self.synthetic_recall),
            "arena_live_share": None
            if self.arena_live_share is None
            else _round(self.arena_live_share),
            "passes_gates": self.passes_gates,
        }


def select_setting(
    candidates: Sequence[GridCandidate], tie: float = PRECISION_TIE
) -> GridCandidate:
    """Design decision 3: among the settings that pass every recall gate on validation, the highest Bitext validation
    precision at the 99%-recall threshold; settings within `tie` of it are tied, won by the lower synthetic weight,
    then the lower C. If none passes, the highest synthetic validation recall, then the lower weight and C; the
    model file records that the gates failed."""
    if not candidates:
        raise ValueError("empty grid")
    passing = [c for c in candidates if c.passes_gates]
    if not passing:
        return min(candidates, key=lambda c: (-c.synthetic_recall, c.weight, c.c))
    best = max(c.bitext_precision for c in passing)
    tied = [c for c in passing if c.bitext_precision >= best - tie]
    return min(tied, key=lambda c: (c.weight, c.c))


def _metrics(
    choice: ThresholdChoice, ap: float, part_threshold: float
) -> dict[str, float | int]:
    return {
        "average_precision": _round(ap),
        # The highest threshold that keeps 99% live recall on this part alone; the model uses Bitext's.
        "part_threshold": _round(part_threshold),
        "recall": _round(choice.recall),
        "precision": _round(choice.precision),
        "live": choice.live,
        "static": choice.static,
        "live_flagged": choice.live_flagged,
        "static_flagged": choice.static_flagged,
    }


def train(
    data_root: Path,
    intents_path: Path,
    embedding_model: str,
    categories_path: Path = synthetic.DEFAULT_CATEGORIES,
    c_grid: Sequence[float] = C_GRID,
    weight_grid: Sequence[float] = SYNTHETIC_WEIGHTS,
    review_path: Path = synthetic.DEFAULT_REVIEW,
) -> TrainingResult:
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import average_precision_score

    paths = Paths(data_root)
    frames = {split: read_split(paths, split) for split in SPLIT_FILES}
    check_against_manifest(frames, paths.manifest)
    queries_path = synthetic_path(paths.root)
    synthetic_rows = read_synthetic(queries_path, categories_path, review_path)

    bitext = {
        split: f[f["source"] == "bitext"].reset_index(drop=True)
        for split, f in frames.items()
    }
    known = set(bitext["train"]["intent"]) | set(bitext["validation"]["intent"])
    labels = load_intent_labels(intents_path, known)

    cache = EmbeddingCache(
        paths.embeddings / model_slug(embedding_model), embedding_model
    )
    x = {
        (part, split): cache.vectors(f["text"].tolist())
        for part, frames_of in (("bitext", bitext), ("synthetic", synthetic_rows))
        for split, f in frames_of.items()
    }
    y = {
        **{
            ("bitext", split): (f["intent"].map(labels) == "live").to_numpy()
            for split, f in bitext.items()
        },
        **{
            ("synthetic", split): (f["label"] == "live").to_numpy()
            for split, f in synthetic_rows.items()
        },
    }
    for part in PARTS:
        if not y[(part, "validation")].any():
            raise TrainingDataError(f"the {part} validation part has no live query")
    x_train = np.concatenate([x[("bitext", "train")], x[("synthetic", "train")]])
    y_train = np.concatenate([y[("bitext", "train")], y[("synthetic", "train")]])
    is_synthetic = np.arange(len(y_train)) >= len(y[("bitext", "train")])

    arena = frames["validation"][frames["validation"]["source"] == "arena"]
    x_arena = cache.vectors(arena["text"].tolist()) if len(arena) else None
    candidates: list[GridCandidate] = []
    fitted_of: dict[str, LiveDataModel] = {}
    for c in c_grid:
        for weight in weight_grid:
            # scikit-learn 1.10 names the regularisation `alpha = 1 / C`; the model file keeps C.
            clf = LogisticRegression(
                alpha=1.0 / c,
                class_weight="balanced",
                max_iter=MAX_ITER,
                solver="lbfgs",
            )
            clf.fit(x_train, y_train, sample_weight=np.where(is_synthetic, weight, 1.0))
            candidate = LiveDataModel(
                embedding_model=embedding_model,
                weights=np.asarray(clf.coef_[0], dtype=np.float64),
                bias=float(clf.intercept_[0]),
                threshold=0.0,
                c=float(c),
            )
            # Scored with the runtime's own formula, so the threshold fits what the gateway computes.
            aps = {
                part: float(
                    average_precision_score(
                        y[(part, "validation")],
                        candidate.scores(x[(part, "validation")]),
                    )
                )
                for part in PARTS
            }
            aps["mean"] = sum(aps[part] for part in PARTS) / len(PARTS)
            live_scores = {
                part: candidate.scores(x[(part, "validation")]) for part in PARTS
            }
            at = choose_threshold(
                live_scores["bitext"][y[("bitext", "validation")]],
                live_scores["bitext"][~y[("bitext", "validation")]],
            ).threshold
            synthetic_live = live_scores["synthetic"][y[("synthetic", "validation")]]
            bitext_at = metrics_at(
                at,
                live_scores["bitext"][y[("bitext", "validation")]],
                live_scores["bitext"][~y[("bitext", "validation")]],
            )
            grid_point = GridCandidate(
                c=float(c),
                weight=float(weight),
                average_precision=aps,
                threshold=at,
                bitext_recall=bitext_at.recall,
                bitext_precision=bitext_at.precision,
                synthetic_recall=float((synthetic_live >= at).mean()),
                arena_live_share=None
                if x_arena is None
                else float((candidate.scores(x_arena) >= at).mean()),
            )
            candidates.append(grid_point)
            fitted_of[grid_point.name] = candidate
    chosen = select_setting(candidates)
    c, weight, fitted = chosen.c, chosen.weight, fitted_of[chosen.name]
    aps = chosen.average_precision

    part_thresholds: dict[str, float] = {}
    scores: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    for part in PARTS:
        part_scores = fitted.scores(x[(part, "validation")])
        live = y[(part, "validation")]
        scores[part] = (part_scores[live], part_scores[~live])
        part_thresholds[part] = choose_threshold(*scores[part]).threshold
    # Design decision 3: the threshold keeps 99% live recall on Bitext validation; the eval gates synthetic
    # validation at 97% at that threshold.
    threshold = part_thresholds["bitext"]
    choices = {part: metrics_at(threshold, *scores[part]) for part in PARTS}
    synthetic_validation = synthetic_rows["validation"]
    synthetic_scores = fitted.scores(x[("synthetic", "validation")])
    missed = (synthetic_validation["label"] == "live").to_numpy() & (
        synthetic_scores < threshold
    )

    arena_share = None
    if x_arena is not None:
        arena_share = _round((fitted.scores(x_arena) >= threshold).mean())

    def rows(part: str) -> dict[str, int]:
        return {
            "train": len(y[(part, "train")]),
            "train_live": int(y[(part, "train")].sum()),
            "validation": len(y[(part, "validation")]),
            "validation_live": int(y[(part, "validation")].sum()),
        }

    model = LiveDataModel(
        embedding_model=embedding_model,
        weights=fitted.weights,
        bias=fitted.bias,
        threshold=threshold,
        c=float(c),
        metrics={
            "validation": {
                part: _metrics(choices[part], aps[part], part_thresholds[part])
                for part in PARTS
            },
            "synthetic_weight": float(weight),
            "synthetic_validation_misses": sorted(
                synthetic_validation.loc[missed, "query_id"].tolist()
            ),
            # Every grid setting at its own operating point; `chosen` is decision 3's pick.
            "grid": {cand.name: cand.row() for cand in candidates},
            "chosen": chosen.name,
            # False when no setting passes every recall gate on validation (decision 3's fallback).
            "chosen_passes_gates": chosen.passes_gates,
            "arena_validation_live_share": arena_share,
        },
        trained_on={
            "manifest_sha256": sha256_file(paths.manifest),
            "intents_sha256": hashlib.sha256(intents_path.read_bytes()).hexdigest(),
            "synthetic_sha256": sha256_file(queries_path),
            "categories_sha256": hashlib.sha256(
                categories_path.read_bytes()
            ).hexdigest(),
            "review_sha256": synthetic.load_review(review_path).sha256,
            "rows": {part: rows(part) for part in PARTS},
        },
    )
    return TrainingResult(
        model=model,
        choices=choices,
        train_ids=tuple(bitext["train"]["query_id"]),
        validation_ids=tuple(bitext["validation"]["query_id"]),
        synthetic_train_ids=tuple(synthetic_rows["train"]["query_id"]),
        synthetic_validation_ids=tuple(synthetic_rows["validation"]["query_id"]),
        arena_live_share=arena_share,
    )
