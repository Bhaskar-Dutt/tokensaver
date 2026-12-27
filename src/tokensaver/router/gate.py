"""The trust gate for judge prompts (add-router-labels): which prompt, if any, may make the router's labels.

The limits were fixed before the 120-row trial. `make router-judge-trial-score` records each prompt's counts, and the
import checks those counts against the limits again, for the exact judge settings that made the labels.
"""

import hashlib
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

TRIAL_ROWS = 120  # the first rows of the pool, all splits
SHEET_ROWS = 30  # of them, judged by the reviewer
MAX_INCONSISTENT_PERCENT = 25
MIN_AGREEMENT_PERCENT = 70


class GateError(ValueError):
    """The judge prompt may not make labels, or the gate's record cannot be used."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PromptResult(_Strict):
    """One prompt's trial, over train and validation rows only."""

    version: str
    judge_sha256: str
    rows: int = Field(gt=0)
    # Rows whose two verdicts name different winners, or that hold an invalid verdict.
    inconsistent: int = Field(ge=0)
    judged: int = Field(gt=0)
    # Judged rows whose label equals the reviewer's. A row without a label does not agree.
    agreed: int = Field(ge=0)

    @property
    def usable(self) -> bool:
        # Whole numbers, so that exactly 25% and exactly 70% pass.
        return (
            self.judged == SHEET_ROWS
            and self.inconsistent * 100 <= MAX_INCONSISTENT_PERCENT * self.rows
            and self.agreed * 100 >= MIN_AGREEMENT_PERCENT * self.judged
        )


class GateRecord(_Strict):
    prompts: list[PromptResult]
    chosen: str | None


def judge_fingerprint(judge: Mapping[str, Any]) -> str:
    """Names the model, commit, prompt texts and parameters, so an edited prompt has not passed."""
    return hashlib.sha256(json.dumps(judge, sort_keys=True).encode()).hexdigest()


def prompt_result(
    judge: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
    human: Mapping[str, int],
) -> PromptResult:
    """`rows` hold `query_id`, both winners `w1` and `w2`, and `label`; `human` the reviewer's labels by query id."""
    labels = {r["query_id"]: r["label"] for r in rows}
    return PromptResult(
        version=judge["version"],
        judge_sha256=judge_fingerprint(judge),
        rows=len(rows),
        inconsistent=sum(
            r["w1"] != r["w2"] or None in (r["w1"], r["w2"]) for r in rows
        ),
        judged=len(human),
        agreed=sum(labels[q] == label for q, label in human.items()),
    )


def choose(results: Sequence[PromptResult]) -> str | None:
    """The usable prompt that agrees most with the reviewer; between equals, the more consistent one."""
    usable = [r for r in results if r.usable]
    if not usable:
        return None
    best = min(usable, key=lambda r: (-r.agreed / r.judged, r.inconsistent / r.rows))
    return best.version


def write_record(results: Sequence[PromptResult], path: Path) -> GateRecord:
    record = GateRecord(prompts=list(results), chosen=choose(results))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(record.model_dump_json(indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return record


def check_gate(judge: Mapping[str, Any], path: Path) -> None:
    """Raises unless the trial recorded at `path` found exactly this judge usable."""
    version = judge["version"]
    if not path.exists():
        raise GateError(
            f"trust gate: judge prompt {version} has not passed; there is no trial record at {path}"
        )
    try:
        record = GateRecord.model_validate_json(path.read_text(encoding="utf-8"))
    except ValidationError as exc:
        raise GateError(f"trust gate: {path} is not a valid trial record") from exc
    fingerprint = judge_fingerprint(judge)
    for result in record.prompts:
        if result.judge_sha256 == fingerprint:
            if result.usable:
                return
            raise GateError(
                f"trust gate: judge prompt {version} did not pass: {describe(result)}"
            )
    raise GateError(
        f"trust gate: judge prompt {version}, as it made these labels, is not in the trial record {path}"
    )


def describe(result: PromptResult) -> str:
    return (
        f"inconsistent {result.inconsistent / result.rows:.1%} ({result.inconsistent} of {result.rows}, "
        f"limit {MAX_INCONSISTENT_PERCENT}%), agreement {result.agreed / result.judged:.1%} "
        f"({result.agreed} of {result.judged}, at least {MIN_AGREEMENT_PERCENT}%)"
    )
