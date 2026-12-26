"""The hand-checked live-data hard cases (design decisions 10 and 16): the dev set
(`evals/datasets/live_data_hard_cases_dev.jsonl`) and the reviewer's test set (`..._test.jsonl`).

One JSON object per line: `id`, `text`, `label` (`live` or `static`), `pair` (shared by the two halves of a
live/static pair, else null) and `note`. They are only ever evaluated: never trained or tuned on.
"""

import json
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tokensaver.classifier.intents import LABELS, Label

DEV_PATH = Path("evals/datasets/live_data_hard_cases_dev.jsonl")
TEST_PATH = Path("evals/datasets/live_data_hard_cases_test.jsonl")
DEFAULT_PATH = DEV_PATH
FIELDS = frozenset({"id", "text", "label", "pair", "note"})


class HardCaseError(ValueError):
    """The hard-case file is malformed."""


@dataclass(frozen=True)
class HardCase:
    id: str
    text: str
    label: Label
    pair: str | None
    note: str

    @property
    def live(self) -> bool:
        return self.label == "live"


def _case(row: Any, where: str) -> HardCase:
    if not isinstance(row, dict):
        raise HardCaseError(f"{where}: not a JSON object")
    if set(row) != FIELDS:
        missing, extra = sorted(FIELDS - set(row)), sorted(set(row) - FIELDS)
        raise HardCaseError(
            f"{where}: fields must be {', '.join(sorted(FIELDS))}"
            + (f"; missing {', '.join(missing)}" if missing else "")
            + (f"; unknown {', '.join(extra)}" if extra else "")
        )
    for name in ("id", "text"):
        if not isinstance(row[name], str) or not row[name].strip():
            raise HardCaseError(f"{where}: `{name}` must be non-empty text")
    if row["label"] not in LABELS:
        raise HardCaseError(
            f"{where}: `label` must be live or static (got {row['label']!r})"
        )
    if row["pair"] is not None and (
        not isinstance(row["pair"], str) or not row["pair"].strip()
    ):
        raise HardCaseError(f"{where}: `pair` must be null or non-empty text")
    if not isinstance(row["note"], str):
        raise HardCaseError(f"{where}: `note` must be text")
    return HardCase(row["id"], row["text"], row["label"], row["pair"], row["note"])


def load_hard_cases(path: Path = DEFAULT_PATH) -> list[HardCase]:
    """Every case, in file order. Raises `HardCaseError` naming the line or pair at fault."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise HardCaseError(f"cannot read the hard cases in {path}: {exc}") from exc

    cases: list[HardCase] = []
    seen: dict[str, int] = {}
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        where = f"{path}:{number}"
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise HardCaseError(f"{where}: not valid JSON ({exc.msg})") from exc
        case = _case(row, where)
        if case.id in seen:
            raise HardCaseError(
                f"{where}: id {case.id} is also on line {seen[case.id]}"
            )
        seen[case.id] = number
        cases.append(case)
    if not cases:
        raise HardCaseError(f"{path} holds no hard cases")

    pairs: dict[str, list[HardCase]] = defaultdict(list)
    for case in cases:
        if case.pair is not None:
            pairs[case.pair].append(case)
    for pair, halves in pairs.items():
        labels = sorted(case.label for case in halves)
        if labels != ["live", "static"]:
            ids = ", ".join(case.id for case in halves)
            raise HardCaseError(
                f"{path}: pair {pair} ({ids}) must have one live and one static half, "
                f"not {' and '.join(labels)}"
            )
    return cases
