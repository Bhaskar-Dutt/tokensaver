"""The trust gate for judges (add-router-labels): which judge, if any, may make the router's labels.

Two stages. On the 120-row trial a judge must agree with 30 reference verdicts, which were made by Claude, and be stable.
Then the winner alone must agree with 50 verdicts by the reviewer. `make router-judge-trial-score` records the counts, and
the import applies the limits to those counts again, for the exact judge settings that made the labels.
"""

import hashlib
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

TRIAL_ROWS = 120  # the first rows of the pool, all splits
SHEET_ROWS = 30  # of them, with a reference verdict by Claude
HUMAN_ROWS = 50  # other rows of the trial, judged by the reviewer
MAX_INCONSISTENT_PERCENT = 25  # method `verdict`
# Method `rubric`: rows graded the same twice. Only a sanity check: greedy grading should repeat itself, so passing it
# says nothing about being right.
MIN_IDENTICAL_PERCENT = 90
MIN_AGREEMENT_PERCENT = 70  # with either set of verdicts


class GateError(ValueError):
    """The judge may not make labels, or the gate's record cannot be used."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PromptResult(_Strict):
    """One judge's trial, over train and validation rows only."""

    version: str
    method: str
    judge_sha256: str
    rows: int = Field(gt=0)
    # Rows whose two orders name different winners, or that hold an invalid reply. None for `rubric`.
    inconsistent: int | None = Field(ge=0)
    # `rubric` only: rows graded twice, and those whose two answers got the same grades both times.
    repeated: int = Field(default=0, ge=0)
    identical: int = Field(default=0, ge=0)
    judged: int = Field(gt=0)
    # Judged rows whose label equals the reference. A row without a label does not agree.
    agreed: int = Field(ge=0)

    @property
    def stable(self) -> bool:
        # Whole numbers, so that a figure exactly at a limit passes.
        if self.method == "verdict":
            return (
                self.inconsistent is not None
                and self.inconsistent * 100 <= MAX_INCONSISTENT_PERCENT * self.rows
            )
        if self.method == "rubric":
            return (
                self.repeated == SHEET_ROWS
                and self.identical * 100 >= MIN_IDENTICAL_PERCENT * self.repeated
            )
        # `probabilities` averages both orders into one label, so an order effect is reported but sets no limit.
        return self.method == "probabilities"

    @property
    def usable(self) -> bool:
        return self.stable and _agrees(self.agreed, self.judged, SHEET_ROWS)


def _agrees(agreed: int, judged: int, needed: int) -> bool:
    return judged == needed and agreed * 100 >= MIN_AGREEMENT_PERCENT * judged


class HumanResult(_Strict):
    """The chosen judge against the reviewer's own verdicts."""

    judged: int = Field(gt=0)
    agreed: int = Field(ge=0)

    @property
    def passed(self) -> bool:
        return _agrees(self.agreed, self.judged, HUMAN_ROWS)


class Baseline(_Strict):
    """The best judge that gives every pair the same answer. A judge below it knows nothing useful."""

    judged: int = Field(gt=0)
    small_as_good: int = Field(ge=0)  # verdicts that the small answer is as good

    @property
    def agreed(self) -> int:
        return max(self.small_as_good, self.judged - self.small_as_good)

    @property
    def answer(self) -> str:
        yes = 2 * self.small_as_good >= self.judged
        return "small is as good" if yes else "small is not as good"


class GateRecord(_Strict):
    # The constant answer on the 30 reference verdicts. Reported next to every judge; it sets no limit.
    reference_baseline: Baseline | None = None
    prompts: list[PromptResult]
    chosen: str | None
    human: HumanResult | None = None


def judge_fingerprint(judge: Mapping[str, Any]) -> str:
    """Names the model, commit, prompt texts, parameters and margin, so an edited judge has not passed."""
    return hashlib.sha256(json.dumps(judge, sort_keys=True).encode()).hexdigest()


def prompt_result(
    judge: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
    reference: Mapping[str, int],
) -> PromptResult:
    """`rows` hold `query_id`, `label`, the winners `w1` and `w2`, and `identical` (None if not graded twice)."""
    method = judge.get("method", "verdict")
    twice = [r["identical"] for r in rows if r.get("identical") is not None]
    return PromptResult(
        version=judge["version"],
        method=method,
        judge_sha256=judge_fingerprint(judge),
        rows=len(rows),
        inconsistent=None
        if method == "rubric"
        else sum(r["w1"] != r["w2"] or None in (r["w1"], r["w2"]) for r in rows),
        repeated=len(twice),
        identical=sum(twice),
        judged=len(reference),
        agreed=count_agreed(rows, reference),
    )


def count_agreed(rows: Sequence[Mapping[str, Any]], verdicts: Mapping[str, int]) -> int:
    labels = {r["query_id"]: r["label"] for r in rows}
    return sum(labels[q] == label for q, label in verdicts.items())


def choose(results: Sequence[PromptResult]) -> str | None:
    """The usable judge that agrees most with the reference; between equals, the one listed first."""
    usable = [r for r in results if r.usable]
    if not usable:
        return None
    return max(usable, key=lambda r: r.agreed / r.judged).version


def write_record(
    results: Sequence[PromptResult],
    path: Path,
    human: HumanResult | None = None,
    reference_baseline: Baseline | None = None,
) -> GateRecord:
    record = GateRecord(
        reference_baseline=reference_baseline,
        prompts=list(results),
        chosen=choose(results),
        human=human,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(record.model_dump_json(indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return record


def check_gate(judge: Mapping[str, Any], path: Path) -> None:
    """Raises unless the record at `path` shows that exactly this judge won the trial and passed both stages."""
    name = f"trust gate: judge {judge['version']}"
    if not path.exists():
        raise GateError(f"{name} has not passed; there is no trial record at {path}")
    try:
        record = GateRecord.model_validate_json(path.read_text(encoding="utf-8"))
    except ValidationError as exc:
        raise GateError(f"{name}: {path} is not a valid trial record") from exc
    fingerprint = judge_fingerprint(judge)
    result = next((r for r in record.prompts if r.judge_sha256 == fingerprint), None)
    if result is None:
        raise GateError(
            f"{name}, as it made these labels, is not in the trial record {path}"
        )
    if not result.usable:
        raise GateError(f"{name} did not pass: {describe(result)}")
    if choose(record.prompts) != result.version:
        raise GateError(f"{name} did not win the trial")
    if record.human is None:
        raise GateError(f"{name}: the reviewer's {HUMAN_ROWS} verdicts are pending")
    if not record.human.passed:
        raise GateError(f"{name} did not pass: {describe_human(record.human)}")


def _share(part: int, whole: int) -> str:
    return f"{part / whole:.1%} ({part} of {whole}" if whole else "none (0 of 0"


def describe(result: PromptResult) -> str:
    agreement = (
        f"agreement with a Claude reference {_share(result.agreed, result.judged)}, "
        f"at least {MIN_AGREEMENT_PERCENT}%)"
    )
    if result.method == "rubric":
        stability = (
            f"sanity check, graded the same twice {_share(result.identical, result.repeated)}, "
            f"at least {MIN_IDENTICAL_PERCENT}%)"
        )
    else:
        limit = (
            f"limit {MAX_INCONSISTENT_PERCENT}%"
            if result.method == "verdict"
            else "no limit: both orders are averaged"
        )
        stability = (
            f"inconsistent {_share(result.inconsistent or 0, result.rows)}, {limit})"
        )
    return f"{stability}, {agreement}"


def describe_baseline(baseline: Baseline) -> str:
    return f'always "{baseline.answer}": {_share(baseline.agreed, baseline.judged)})'


def describe_human(result: HumanResult) -> str:
    return (
        f"agreement with the reviewer {_share(result.agreed, result.judged)}, "
        f"at least {MIN_AGREEMENT_PERCENT}%)"
    )
