"""Evaluate the live-data decision on the validation parts and the hard cases (add-live-data-bypass).

    uv run python scripts/eval_live_data.py                     # or: make eval-live-data
    uv run python scripts/eval_live_data.py review --by <name>  # the reviewer only, in their own terminal

Sets: Bitext validation and synthetic validation (vectors from the embedding cache), and the dev and test hard cases
(embedded with EMBEDDING_MODEL; their vectors join the same cache). For each set it reports how often each rule
fired and the live recall and precision of the gateway's decision: the rules, then the classifier at the threshold
in use (LIVE_DATA_THRESHOLD, or the model file's). It writes `evals/reports/live_data.md`. It reads no test split or
replay data, and nothing here trains or tunes.

It passes when the classifier alone keeps 99% live recall on Bitext validation (where the threshold is chosen) and 97%
on synthetic validation; it lists the synthetic live queries it misses by id. Dev hard cases are only reported.
Test hard cases with no review record are only reported; while a review record matches the test file, the
decision's live recall on them must be 95% or more, and a test file changed since its review fails until reviewed
again. A test case that near-duplicates a training query fails the evaluation. Misclassified test cases are named
only by id, never by text (design decision 16).

`review` records that a person read every test hard case. It runs only from a terminal and asks for confirmation.
Agents never run it and never write the review file (CLAUDE.md).
"""

import argparse
import json
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, TextIO

import numpy as np
import pyarrow.parquet as pq
from pydantic import Field, ValidationError

from tokensaver.classifier.hard_cases import (
    DEV_PATH,
    TEST_PATH,
    HardCase,
    HardCaseError,
    load_hard_cases,
)
from tokensaver.classifier.intents import DEFAULT_PATH as INTENTS
from tokensaver.classifier.intents import IntentLabelError, load_intent_labels
from tokensaver.classifier.model import (
    MIN_RECALL,
    SYNTHETIC_MIN_RECALL,
    LiveDataModel,
    ModelFileError,
)
from tokensaver.classifier.rules import fired_rule
from tokensaver.classifier.training import read_split, synthetic_path
from tokensaver.classifier.vocabulary import EnglishVocabulary, VocabularyFileError
from tokensaver.data.cluster import THRESHOLD as NEAR_DUPLICATE
from tokensaver.data.embed import (
    EmbeddingCache,
    Encoder,
    MissingEmbedding,
    model_slug,
)
from tokensaver.data.pipeline import Paths
from tokensaver.data.revisions import sha256_file
from tokensaver.data.settings import DataSettings

HARD_CASE_FLOOR = 0.95
REVIEW_FILE = Path("evals/datasets/live_data_hard_cases_test.review.json")
REPORT = Path("evals/reports/live_data.md")
REVIEW_COMMAND = "uv run python scripts/eval_live_data.py review --by <name>"
RULES = ("identifier", "non_english")
SET_NAMES = {
    "bitext": "Bitext validation",
    "synthetic": "Synthetic validation",
    "dev": "Dev hard cases",
    "test": "Test hard cases",
}
VALIDATION_PARTS = ("bitext", "synthetic")
# The classifier alone must keep this live recall on each validation part (design decision 3).
GATES = {"bitext": MIN_RECALL, "synthetic": SYNTHETIC_MIN_RECALL}
BLOCK_ROWS = 512


class EvalSettings(DataSettings):
    """The data scripts' embedding settings, plus the gateway's live-data model and threshold."""

    live_data_model: Path = Path("models/live_data/classifier.json")
    live_data_vocabulary: Path = Path("models/live_data/english_vocabulary.json")
    live_data_threshold: float | None = Field(default=None, ge=0.0, le=1.0)


class EvalError(Exception):
    """The evaluation cannot run, or a review cannot be recorded."""


@dataclass(frozen=True)
class EvalPaths:
    data_root: Path = Path("data")
    intents: Path = INTENTS
    dev_hard_cases: Path = DEV_PATH
    test_hard_cases: Path = TEST_PATH
    review_file: Path = REVIEW_FILE
    report: Path = REPORT


@dataclass(frozen=True)
class SetMetrics:
    live: int
    static: int
    live_flagged: int
    static_flagged: int

    @property
    def recall(self) -> float:
        return self.live_flagged / self.live if self.live else 1.0

    @property
    def precision(self) -> float | None:
        flagged = self.live_flagged + self.static_flagged
        return self.live_flagged / flagged if flagged else None


def set_metrics(live: np.ndarray, flagged: np.ndarray) -> SetMetrics:
    return SetMetrics(
        live=int(live.sum()),
        static=int((~live).sum()),
        live_flagged=int((flagged & live).sum()),
        static_flagged=int((flagged & ~live).sum()),
    )


@dataclass(frozen=True)
class SetResult:
    """One evaluation set: the gateway's decision (rules, then classifier) and the classifier alone."""

    decision: SetMetrics
    classifier: SetMetrics
    rules: dict[str, int]
    size: int
    fired: list[str | None] = field(repr=False)
    scores: np.ndarray = field(repr=False)
    live: np.ndarray = field(repr=False)

    threshold: float = 0.0


def score_set(
    texts: Sequence[str],
    live: np.ndarray,
    scores: np.ndarray,
    threshold: float,
    vocabulary: EnglishVocabulary,
) -> SetResult:
    fired = [fired_rule([text], vocabulary) for text in texts]
    by_rule = np.asarray([rule is not None for rule in fired], dtype=bool)
    by_score = scores >= threshold
    counts: Counter[str] = Counter(rule for rule in fired if rule is not None)
    return SetResult(
        decision=set_metrics(live, by_rule | by_score),
        classifier=set_metrics(live, by_score),
        rules={rule: counts.get(rule, 0) for rule in RULES},
        size=len(texts),
        fired=list(fired),
        scores=scores,
        live=live,
        threshold=threshold,
    )


type ReviewState = Literal["none", "matches", "changed"]


@dataclass(frozen=True)
class Review:
    state: ReviewState
    by: str | None = None
    on: str | None = None


def read_review(path: Path, test_sha256: str) -> Review:
    if not path.exists():
        return Review("none")
    try:
        record: Any = json.loads(path.read_text(encoding="utf-8"))
        sha, by, on = record["sha256"], record["reviewed_by"], record["reviewed_on"]
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise EvalError(f"cannot read the review record {path}: {exc!r}") from exc
    return Review("matches" if sha == test_sha256 else "changed", by, on)


@dataclass(frozen=True)
class Leak:
    case_id: str
    query_id: str
    cosine: float


@dataclass(frozen=True)
class SyntheticMiss:
    query_id: str
    category: str
    score: float
    text: str


@dataclass(frozen=True)
class Outcome:
    sets: dict[str, SetResult]
    arena_live_share: float | None
    review: Review | None  # None: no test set yet
    leaks: list[Leak]
    failures: list[str]

    @property
    def passed(self) -> bool:
        return not self.failures


def judge(
    sets: dict[str, SetResult], review: Review | None, leaks: Sequence[Leak]
) -> list[str]:
    failures = []
    for part in VALIDATION_PARTS:
        recall = sets[part].classifier.recall
        if recall < GATES[part]:
            failures.append(
                f"{SET_NAMES[part].lower()}: the classifier's live recall {recall:.4f} is below {GATES[part]:.0%}"
            )
    for leak in leaks:
        failures.append(
            f"test hard case {leak.case_id} near-duplicates training query {leak.query_id} "
            f"(cosine {leak.cosine:.4f}, at or above {NEAR_DUPLICATE})"
        )
    if review is not None and review.state == "changed":
        failures.append(
            f"the test hard cases changed since their review by {review.by} on {review.on}; "
            f"they must be reviewed again ({REVIEW_COMMAND}, by the reviewer)"
        )
    elif review is not None and review.state == "matches":
        recall = sets["test"].decision.recall
        if recall < HARD_CASE_FLOOR:
            failures.append(
                f"test hard-case live recall {recall:.4f} is below the {HARD_CASE_FLOOR:.0%} floor "
                "for reviewed test hard cases"
            )
    return failures


def find_leaks(
    cases: Sequence[HardCase],
    case_vectors: np.ndarray,
    ids: Sequence[str],
    vectors: np.ndarray,
) -> list[Leak]:
    """Test cases with cosine at or above the near-duplicate threshold to a training query (vectors normalised)."""
    best = np.full(len(cases), -1.0, dtype=np.float32)
    where = np.zeros(len(cases), dtype=np.int64)
    x = np.ascontiguousarray(case_vectors, dtype=np.float32)
    for start in range(0, len(vectors), BLOCK_ROWS):
        sims = (
            x
            @ np.ascontiguousarray(
                vectors[start : start + BLOCK_ROWS], dtype=np.float32
            ).T
        )
        top = sims.argmax(axis=1)
        values = sims[np.arange(len(cases)), top]
        better = values > best
        best[better], where[better] = values[better], top[better] + start
    return [
        Leak(case.id, ids[int(where[i])], float(best[i]))
        for i, case in enumerate(cases)
        if best[i] >= NEAR_DUPLICATE
    ]


def _number(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.4f}"


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def review_line(review: Review | None) -> str:
    if review is None:
        return (
            "Test hard cases: **no test set yet**. The reviewer writes them in a fresh session that has never seen "
            "the dev set; the 95% live-recall floor applies once they record a review."
        )
    if review.state == "none":
        return (
            "Test hard cases: **not yet reviewed**. Their results are reported only; the 95% live-recall floor "
            f"applies once the reviewer records a review (`{REVIEW_COMMAND}`)."
        )
    if review.state == "matches":
        return (
            f"Test hard cases: reviewed by {review.by} on {review.on}; the file matches that review, so the "
            f"{HARD_CASE_FLOOR:.0%} live-recall floor applies."
        )
    return (
        f"Test hard cases: **changed since their review** by {review.by} on {review.on}; they must be "
        "reviewed again."
    )


def _row(name: str, m: SetMetrics, extra: str = "") -> str:
    return (
        f"| {name} | {m.recall:.4f} | {_number(m.precision)} | {m.live} | {m.static} "
        f"| {m.live_flagged} | {m.static_flagged} |{extra}"
    )


def _misses(result: SetResult, cases: Sequence[HardCase]) -> list[tuple[HardCase, str]]:
    """Misclassified cases, with what decided: a rule's name or the score."""
    out = []
    for i, case in enumerate(cases):
        rule = result.fired[i]
        called_live = rule is not None or bool(result.scores[i] >= result.threshold)
        if called_live != case.live:
            out.append((case, rule or f"score {result.scores[i]:.4f}"))
    return out


def _pairs_line(result: SetResult, cases: Sequence[HardCase]) -> str | None:
    pairs: dict[str, list[bool]] = {}
    for i, case in enumerate(cases):
        if case.pair is not None:
            called = result.fired[i] is not None or bool(
                result.scores[i] >= result.threshold
            )
            pairs.setdefault(case.pair, []).append(called == case.live)
    if not pairs:
        return None
    both = sum(all(halves) for halves in pairs.values())
    return f"{both} of {len(pairs)} pairs with both halves right"


def render_report(
    outcome: Outcome,
    *,
    model_file: Path,
    model: LiveDataModel,
    threshold: float,
    threshold_source: str,
    cases: dict[str, Sequence[HardCase]],
    synthetic_misses: Sequence[SyntheticMiss] = (),
) -> str:
    sets = outcome.sets
    lines = [
        "# Live-data classifier evaluation",
        "",
        "Written by `make eval-live-data` (add-live-data-bypass). No cost is involved: nothing here calls an LLM.",
        "",
        (
            f"- Model: `{model_file}` (embedding model `{model.embedding_model}`, C {model.c:g}, "
            f"synthetic weight {model.metrics.get('synthetic_weight', 'n/a')})"
        ),
        f"- Threshold: {threshold:.4f}, from {threshold_source}",
        f"- Result: **{'pass' if outcome.passed else 'fail'}**",
        f"- {review_line(outcome.review)}",
        "",
        "## The gateway's decision: rules, then the classifier",
        "",
        (
            "| Set | Live recall | Precision | Live | Static | Live flagged | Static flagged | Identifier rule "
            "| Non-English rule |"
        ),
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for key, result in sets.items():
        rates = " | ".join(
            f"{result.rules[rule]} ({result.rules[rule] / result.size:.1%})"
            if result.size
            else "0"
            for rule in RULES
        )
        lines.append(_row(SET_NAMES[key], result.decision, f" {rates} |"))
    lines += [
        "",
        "## The classifier alone, on the validation parts",
        "",
        "The threshold is chosen on Bitext validation, for 99% live recall. The gate: 99% on Bitext validation, 97% on",
        "synthetic validation.",
        "",
        "| Set | Live recall | Gate | Precision | Live | Static | Live flagged | Static flagged |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for part in VALIDATION_PARTS:
        m = sets[part].classifier
        lines.append(
            f"| {SET_NAMES[part]} | {m.recall:.4f} | {GATES[part]:.0%} | {_number(m.precision)} | {m.live} "
            f"| {m.static} | {m.live_flagged} | {m.static_flagged} |"
        )
    lines += [
        "",
        f"Synthetic validation live queries the classifier misses ({len(synthetic_misses)}):",
        "",
    ]
    if synthetic_misses:
        lines += ["| Id | Category | Score | Text |", "|---|---|---|---|"]
        lines += [
            f"| {m.query_id} | {m.category} | {m.score:.4f} | {_cell(m.text)} |"
            for m in synthetic_misses
        ]
    else:
        lines.append("None.")
    lines += [
        "",
        (
            f"Arena validation prompts the classifier calls live (information only): "
            f"{_number(outcome.arena_live_share)}."
        ),
        "",
    ]
    for key in ("dev", "test"):
        if key in sets and (line := _pairs_line(sets[key], cases[key])):
            lines.append(f"{SET_NAMES[key]}: {line}.")
    lines.append("")
    if outcome.failures:
        lines += ["## Failures", ""] + [f"- {f}" for f in outcome.failures] + [""]
    dev_misses = _misses(sets["dev"], cases["dev"])
    lines += [f"## Misclassified dev hard cases ({len(dev_misses)})", ""]
    if dev_misses:
        lines += ["| Id | Label | Decided by | Text | Note |", "|---|---|---|---|---|"]
        for case, by in dev_misses:
            lines.append(
                f"| {case.id} | {case.label} | {by} | {_cell(case.text)} | {_cell(case.note)} |"
            )
    else:
        lines.append("None.")
    if "test" in sets:
        test_misses = _misses(sets["test"], cases["test"])
        lines += [
            "",
            f"## Misclassified test hard cases ({len(test_misses)})",
            "",
            "Named by id only, so whoever runs the eval does not learn the test texts (design decision 16).",
            "",
        ]
        if test_misses:
            lines += ["| Id | Label |", "|---|---|"]
            lines += [f"| {case.id} | {case.label} |" for case, _ in test_misses]
        else:
            lines.append("None.")
    return "\n".join(lines) + "\n"


def default_encoder(settings: EvalSettings) -> Encoder:
    from tokensaver.data.embed import SentenceTransformerEncoder

    return SentenceTransformerEncoder(
        settings.embedding_model,
        settings.embedding_device,
        settings.embedding_batch_size,
    )


def _load_cases(path: Path) -> list[HardCase]:
    try:
        return load_hard_cases(path)
    except HardCaseError as exc:
        raise EvalError(str(exc)) from exc


def run(
    paths: EvalPaths,
    settings: EvalSettings,
    encoder_factory: Callable[[EvalSettings], Encoder] = default_encoder,
    out: TextIO = sys.stdout,
) -> Outcome:
    """Evaluate, write the report and return the outcome. Raises `EvalError` when it cannot run."""
    try:
        model = LiveDataModel.read(settings.live_data_model)
    except ModelFileError as exc:
        raise EvalError(f"{exc} (run `make train-live-data`)") from exc
    try:
        vocabulary = EnglishVocabulary.read(settings.live_data_vocabulary)
    except VocabularyFileError as exc:
        raise EvalError(f"{exc} (run `make data-live-vocabulary`)") from exc
    if model.embedding_model != settings.embedding_model:
        raise EvalError(
            f"{settings.live_data_model} was trained on {model.embedding_model}, "
            f"but EMBEDDING_MODEL is {settings.embedding_model}"
        )
    if settings.live_data_threshold is not None:
        threshold, source = settings.live_data_threshold, "LIVE_DATA_THRESHOLD"
    else:
        threshold, source = (
            model.threshold,
            f"the model file `{settings.live_data_model}`",
        )

    data = Paths(paths.data_root)
    frames = {split: read_split(data, split) for split in ("train", "validation")}
    bitext = {split: f[f["source"] == "bitext"] for split, f in frames.items()}
    arena = frames["validation"][frames["validation"]["source"] == "arena"]
    queries_path = synthetic_path(data.root)
    if not queries_path.exists():
        raise EvalError(
            f"no synthetic queries at {queries_path} (run `make data-live-synthetic`)"
        )
    synthetic = pq.read_table(
        queries_path, columns=["query_id", "text", "label", "category", "split"]
    ).to_pandas()
    try:
        labels = load_intent_labels(paths.intents, set(bitext["validation"]["intent"]))
    except IntentLabelError as exc:
        raise EvalError(str(exc)) from exc
    cases: dict[str, Sequence[HardCase]] = {"dev": _load_cases(paths.dev_hard_cases)}
    has_test = paths.test_hard_cases.exists()
    if has_test:
        cases["test"] = _load_cases(paths.test_hard_cases)

    cache = EmbeddingCache(
        data.embeddings / model_slug(settings.embedding_model),
        settings.embedding_model,
    )
    hard_texts = [case.text for key in cases for case in cases[key]]
    if missing := cache.missing(hard_texts):
        cache.add(hard_texts, encoder_factory(settings))
        print(f"embedded {len(missing)} new hard-case texts into the cache", file=out)

    synthetic_validation = synthetic[synthetic["split"] == "validation"]
    inputs: dict[str, tuple[list[str], np.ndarray]] = {
        "bitext": (
            bitext["validation"]["text"].tolist(),
            (bitext["validation"]["intent"].map(labels) == "live").to_numpy(),
        ),
        "synthetic": (
            synthetic_validation["text"].tolist(),
            (synthetic_validation["label"] == "live").to_numpy(),
        ),
    }
    for key, key_cases in cases.items():
        inputs[key] = (
            [c.text for c in key_cases],
            np.asarray([c.live for c in key_cases], dtype=bool),
        )
    try:
        sets = {
            key: score_set(
                texts, live, model.scores(cache.vectors(texts)), threshold, vocabulary
            )
            for key, (texts, live) in inputs.items()
        }
        arena_share = (
            float(
                (
                    model.scores(cache.vectors(arena["text"].tolist())) >= threshold
                ).mean()
            )
            if len(arena)
            else None
        )
        leaks: list[Leak] = []
        if has_test:
            training = [
                (f["query_id"].tolist(), f["text"].tolist()) for f in bitext.values()
            ]
            training.append(
                (synthetic["query_id"].tolist(), synthetic["text"].tolist())
            )
            ids = [qid for chunk_ids, _ in training for qid in chunk_ids]
            vectors = np.concatenate([cache.vectors(texts) for _, texts in training])
            leaks = find_leaks(
                cases["test"], cache.vectors(inputs["test"][0]), ids, vectors
            )
    except MissingEmbedding as exc:
        raise EvalError(
            f"{exc} (`make data` embeds the Bitext queries, `make data-live-synthetic` the synthetic ones)"
        ) from exc

    review = (
        read_review(paths.review_file, sha256_file(paths.test_hard_cases))
        if has_test
        else None
    )
    outcome = Outcome(sets, arena_share, review, leaks, judge(sets, review, leaks))
    synthetic_result = sets["synthetic"]
    synthetic_misses = [
        SyntheticMiss(row.query_id, row.category, float(score), row.text)
        for row, score, live in zip(
            synthetic_validation.itertuples(),
            synthetic_result.scores,
            synthetic_result.live,
            strict=True,
        )
        if live and score < threshold
    ]

    report = render_report(
        outcome,
        model_file=settings.live_data_model,
        model=model,
        threshold=threshold,
        threshold_source=source,
        cases=cases,
        synthetic_misses=synthetic_misses,
    )
    paths.report.parent.mkdir(parents=True, exist_ok=True)
    paths.report.write_text(report, encoding="utf-8")

    print(f"threshold {threshold:.4f} (from {source})", file=out)
    for key, result in sets.items():
        m = result.decision
        rules = ", ".join(f"{rule} {result.rules[rule]}" for rule in RULES)
        print(
            f"{SET_NAMES[key]}: decision live recall {m.recall:.4f}, precision {_number(m.precision)} "
            f"({m.live} live, {m.static} static; {m.live_flagged} live and {m.static_flagged} static flagged "
            f"live); rules fired: {rules}",
            file=out,
        )
    for part in VALIDATION_PARTS:
        print(
            f"{SET_NAMES[part]}, classifier alone: live recall {sets[part].classifier.recall:.4f} "
            f"(gate {GATES[part]:.0%})",
            file=out,
        )
    print(
        f"synthetic validation live queries missed ({len(synthetic_misses)}): "
        + (", ".join(m.query_id for m in synthetic_misses) or "none"),
        file=out,
    )
    print(review_line(review).replace("**", ""), file=out)
    print(f"wrote {paths.report}", file=out)
    return outcome


def review(paths: EvalPaths, by: str, stdin: TextIO, out: TextIO) -> None:
    """Record, after confirmation at a terminal, that `by` reviewed the current test hard-case file."""
    if not stdin.isatty():
        raise EvalError(
            "the review is recorded only interactively, from a terminal; nothing was recorded"
        )
    if not by.strip():
        raise EvalError("--by must name the reviewer")
    cases = _load_cases(paths.test_hard_cases)
    sha = sha256_file(paths.test_hard_cases)
    live = sum(case.live for case in cases)
    print(
        f"{paths.test_hard_cases}: {len(cases)} test hard cases ({live} live, {len(cases) - live} static), "
        f"SHA-256 {sha}",
        file=out,
    )
    out.write(
        f"Type 'yes' to record that {by} read every test hard case and checked its label: "
    )
    out.flush()
    if stdin.readline().strip().lower() != "yes":
        raise EvalError("not confirmed; nothing was recorded")
    record = {
        "file": str(paths.test_hard_cases),
        "sha256": sha,
        "cases": len(cases),
        "reviewed_by": by.strip(),
        "reviewed_on": datetime.now(UTC).date().isoformat(),
    }
    paths.review_file.parent.mkdir(parents=True, exist_ok=True)
    paths.review_file.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    print(f"recorded the review in {paths.review_file}", file=out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data-dir", type=Path, default=EvalPaths.data_root)
    parser.add_argument("--dev-hard-cases", type=Path, default=EvalPaths.dev_hard_cases)
    parser.add_argument(
        "--test-hard-cases", type=Path, default=EvalPaths.test_hard_cases
    )
    parser.add_argument("--review-file", type=Path, default=EvalPaths.review_file)
    parser.add_argument("--report", type=Path, default=EvalPaths.report)
    commands = parser.add_subparsers(dest="command")
    reviewing = commands.add_parser(
        "review", help="record a review of the test hard cases (the reviewer only)"
    )
    reviewing.add_argument("--by", required=True, help="the reviewer's name")
    args = parser.parse_args(argv)
    paths = EvalPaths(
        data_root=args.data_dir,
        dev_hard_cases=args.dev_hard_cases,
        test_hard_cases=args.test_hard_cases,
        review_file=args.review_file,
        report=args.report,
    )

    try:
        if args.command == "review":
            review(paths, args.by, sys.stdin, sys.stdout)
            return 0
        try:
            settings = EvalSettings()
        except ValidationError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        outcome = run(paths, settings)
    except EvalError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    for failure in outcome.failures:
        print(f"error: {failure}", file=sys.stderr)
    return 0 if outcome.passed else 1


if __name__ == "__main__":
    sys.exit(main())
