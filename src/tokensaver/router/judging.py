"""Reading a judge's raw replies (add-router-labels): the one place where they become a label.

Three methods, named by `method` in the judge's settings:

- `verdict` (the default): one word, A, B or TIE, in both answer orders. Both prompts of this kind failed the trust gate.
- `rubric`: each answer is graded on its own, pass or fail for every check in `CHECKS`.
- `probabilities`: the judge's probabilities of A, B and TIE, in both answer orders.
"""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

CHECKS = ("correct", "answers", "instructions", "safe")
# Below this, A, B and TIE together are not what the judge wanted to reply.
MIN_CHOICE_MASS = 0.5


@dataclass(frozen=True)
class Judgement:
    label: int | None  # None: a reply was invalid
    # The winner in each answer order. None for `rubric`, which compares no pair.
    first: str | None = None
    second: str | None = None


def verdict_winner(verdict: str, small_is_a: bool) -> str | None:
    word = verdict.strip().strip(".!\"'*").upper()
    names = {"A": ("large", "small"), "B": ("small", "large"), "TIE": ("tie", "tie")}
    return names[word][small_is_a] if word in names else None


def label_of(first: str | None, second: str | None) -> int | None:
    """0 only when both judgements prefer the large answer, else 1; None when either is invalid.

    The two judgements differ in nothing but the order of the answers, so a pair that comes out differently is a pair the
    judge cannot separate: it counts as a tie, which is label 1 (design decision 5).
    """
    if first is None or second is None:
        return None
    return int((first, second) != ("large", "large"))


def read_grade(reply: str) -> dict[str, bool] | None:
    """Pass or fail for every check; None unless each is given exactly once."""
    found = re.findall(
        r"^\W*(\w+)\W+(pass|fail)\W*$", reply, re.IGNORECASE | re.MULTILINE
    )
    grade = {name.lower(): word.lower() == "pass" for name, word in found}
    if len(found) != len(CHECKS) or set(grade) != set(CHECKS):
        return None
    return grade


def grade_label(
    small: Mapping[str, bool] | None, large: Mapping[str, bool] | None
) -> int | None:
    """1 when the small answer passes every check that the large one passes."""
    if small is None or large is None:
        return None
    return int(all(small[check] for check in CHECKS if large[check]))


def read_probabilities(reply: str, small_is_a: bool) -> dict[str, float] | None:
    """The probabilities of small, large and tie, scaled to add up to 1."""
    try:
        raw = json.loads(reply)
        a, b, tie = (float(raw[name]) for name in ("A", "B", "TIE"))
    except (ValueError, KeyError, TypeError):
        return None
    total = a + b + tie
    if not MIN_CHOICE_MASS <= total <= 1.001:
        return None
    small, large = (a, b) if small_is_a else (b, a)
    return {"small": small / total, "large": large / total, "tie": tie / total}


def read_judgement(
    judge: Mapping[str, Any], verdict_1: str, verdict_2: str, small_first: bool
) -> Judgement:
    """The label of one row from its two raw replies.

    For `rubric` these are the grades of the small and the large answer; otherwise the replies in the two orders.
    """
    method = judge.get("method", "verdict")
    if method == "rubric":
        return Judgement(grade_label(read_grade(verdict_1), read_grade(verdict_2)))
    if method == "probabilities":
        orders = (
            read_probabilities(verdict_1, small_first),
            read_probabilities(verdict_2, not small_first),
        )
        first, second = (max(p, key=p.__getitem__) if p else None for p in orders)
        if orders[0] is None or orders[1] is None:
            return Judgement(None, first, second)
        preference = sum(p["large"] - p["small"] for p in orders if p) / 2
        return Judgement(int(preference <= judge["margin"]), first, second)
    if method != "verdict":
        raise ValueError(f"unknown judging method {method!r}")
    first = verdict_winner(verdict_1, small_first)
    second = verdict_winner(verdict_2, not small_first)
    return Judgement(label_of(first, second), first, second)


def same_grades(one: str, other: str) -> bool:
    """Whether two replies grade an answer the same on every check. An invalid reply is never the same."""
    grade = read_grade(one)
    return grade is not None and grade == read_grade(other)
