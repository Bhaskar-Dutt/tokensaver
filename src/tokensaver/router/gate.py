"""The trust gate for judges (add-router-labels): which judge, if any, may make the router's labels.

Two stages. On the 120-row trial, 30 reference verdicts made by Claude choose between the candidates, and nothing more.
Then the reviewer's 50 verdicts (model-assisted), used once and for the chosen judge only, decide whether it may label.
`make router-judge-trial-score` and `make router-judge-final-gate` record the counts, and the import applies the limits
to them again, for the exact judge settings that made the labels.
"""

import hashlib
import json
from collections.abc import Mapping, Sequence
from fractions import Fraction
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
# What to call agreement with the reviewer's 50 verdicts. They are not blind human labels: see design decision 13.
REVIEWER_AGREEMENT = "agreement with the reviewer (model-assisted)"
# The reviewer's 50 verdicts. The judge must also agree more often than the best constant answer.
MIN_AGREEMENT_PERCENT = 70
MIN_KAPPA = Fraction(2, 5)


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


def cohen_kappa(
    judged: int, agreed: int, human_yes: int, judge_yes: int
) -> Fraction | None:
    """Agreement beyond chance, exact; None when both sides give one and the same answer throughout."""
    chance = human_yes * judge_yes + (judged - human_yes) * (judged - judge_yes)
    if chance == judged**2:
        return None
    return Fraction(judged * agreed - chance, judged**2 - chance)


class HumanResult(_Strict):
    """The chosen judge against the reviewer's verdicts."""

    judged: int = Field(gt=0)
    agreed: int = Field(ge=0)
    # How often each side says that the small answer is as good.
    human_yes: int = Field(ge=0)
    judge_yes: int = Field(ge=0)

    @property
    def baseline(self) -> Baseline:
        return Baseline(judged=self.judged, small_as_good=self.human_yes)

    @property
    def kappa(self) -> Fraction | None:
        return cohen_kappa(self.judged, self.agreed, self.human_yes, self.judge_yes)

    @property
    def passed(self) -> bool:
        return (
            self.judged == HUMAN_ROWS
            and self.agreed * 100 >= MIN_AGREEMENT_PERCENT * self.judged
            and self.agreed > self.baseline.agreed
            and self.kappa is not None
            and self.kappa >= MIN_KAPPA
        )


class GateRecord(_Strict):
    # The constant answer on the 30 reference verdicts, reported next to every judge.
    reference_baseline: Baseline
    # The judges that may be chosen. The others have failed and are kept as a record.
    candidates: list[str] = Field(default_factory=list)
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


def human_result(
    rows: Sequence[Mapping[str, Any]], verdicts: Mapping[str, int]
) -> HumanResult:
    labels = {r["query_id"]: r["label"] for r in rows}
    # A row without a label counts as a disagreement.
    pairs = [
        (human, 1 - human if labels[q] is None else labels[q])
        for q, human in verdicts.items()
    ]
    return HumanResult(
        judged=len(pairs),
        agreed=sum(human == judge for human, judge in pairs),
        human_yes=sum(human for human, _ in pairs),
        judge_yes=sum(judge for _, judge in pairs),
    )


def choose(results: Sequence[PromptResult], candidates: Sequence[str]) -> str | None:
    """The stable candidate that agrees most with the reference; between equals, the one named first.

    None until every candidate has a result. There is no minimum agreement: the reference only chooses.
    """
    found = {r.version: r for r in results}
    if any(c not in found for c in candidates):
        return None
    stable = [found[c] for c in candidates if found[c].stable]
    if not stable:
        return None
    return max(stable, key=lambda r: r.agreed / r.judged).version


def write_record(record: GateRecord, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(record.model_dump_json(indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def read_record(path: Path) -> GateRecord:
    if not path.exists():
        raise GateError(f"there is no trial record at {path}")
    try:
        return GateRecord.model_validate_json(path.read_text(encoding="utf-8"))
    except ValidationError as exc:
        raise GateError(f"{path} is not a valid trial record") from exc


def check_chosen(judge: Mapping[str, Any], record: GateRecord) -> None:
    """Raises unless exactly this judge was chosen by the trial."""
    name = f"trust gate: judge {judge['version']}"
    fingerprint = judge_fingerprint(judge)
    result = next((r for r in record.prompts if r.judge_sha256 == fingerprint), None)
    if result is None:
        raise GateError(f"{name}, as it made these labels, is not in the trial record")
    if result.version not in record.candidates:
        raise GateError(f"{name} is not a candidate")
    if not result.stable:
        raise GateError(f"{name} is not stable: {describe(result)}")
    if choose(record.prompts, record.candidates) != result.version:
        raise GateError(f"{name} was not chosen by the trial")


def check_gate(judge: Mapping[str, Any], path: Path) -> None:
    """Raises unless the record at `path` shows that exactly this judge was chosen and passed the final gate."""
    name = f"trust gate: judge {judge['version']}"
    try:
        record = read_record(path)
    except GateError as exc:
        raise GateError(f"{name} has not passed; {exc}") from exc
    check_chosen(judge, record)
    if record.human is None:
        raise GateError(f"{name}: the reviewer's {HUMAN_ROWS} verdicts are pending")
    if not record.human.passed:
        raise GateError(f"{name} did not pass: {describe_human(record.human)}")


def _share(part: int, whole: int) -> str:
    return f"{part / whole:.1%} ({part} of {whole}" if whole else "none (0 of 0"


def describe(result: PromptResult) -> str:
    agreement = (
        f"agreement with a Claude reference {_share(result.agreed, result.judged)})"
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
    kappa = "undefined" if result.kappa is None else f"{float(result.kappa):.2f}"
    return (
        f"{REVIEWER_AGREEMENT} {_share(result.agreed, result.judged)}, at least {MIN_AGREEMENT_PERCENT}%); "
        f"best constant answer, {describe_baseline(result.baseline)}, must be beaten; "
        f"Cohen's kappa {kappa} (at least {float(MIN_KAPPA)})"
    )
