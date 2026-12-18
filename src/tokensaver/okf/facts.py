"""Facts check: concepts state no number or placeholder that their cited Bitext answers lack.

Bitext answers rarely state concrete rules; they give values through placeholders such as
`{{Order Number}}`. A concept may keep those placeholders, spelled exactly as in the answers, but
may not state a number (as digits or as a number word) that none of the answers of the intents it
cites contains. The same `numbers_in` builds the evidence file from the answers and reads the
concepts, so both sides count numbers the same way.

The check is a guard, not proof: ordinals and durations such as "a week" are not caught.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from tokensaver.okf.bundle import Concept

PLACEHOLDER_RE = re.compile(r"\{\{[^{}]*\}\}")
_LIST_MARKER_RE = re.compile(r"^[ \t]*\d+[.)][ \t]", re.MULTILINE)
_DIGITS_RE = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?")
_NUMBER_WORDS = {
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
    "hundred": 100,
    "thousand": 1000,
    "million": 1000000,
}
_WORD_RE = re.compile(r"\b(" + "|".join(_NUMBER_WORDS) + r")\b", re.IGNORECASE)
_UNITS = r"(?:minute|hour|day|week|month|year|business|working|dollar|percent)"
_ONE_RE = re.compile(r"\bone[\s-]+" + _UNITS, re.IGNORECASE)


def placeholders_in(text: str) -> set[str]:
    """Every `{{...}}` placeholder in the text, exactly as written."""
    return set(PLACEHOLDER_RE.findall(text))


def numbers_in(text: str) -> set[str]:
    """The canonical value of every number the text states.

    Digit runs lose their thousands separators and leading zeros and keep a decimal part
    (`$1,000.50` gives `1000.50`, `24/7` gives `24` and `7`). Number words from `two` up are
    mapped to digits (`fourteen` gives `14`); `one` counts only before a unit such as "day" or
    "business", so "one of the options" states no number. Text inside placeholders and
    ordered-list markers at the start of a line ("1. ") are ignored: they number steps, they
    do not state a fact.
    """
    text = _LIST_MARKER_RE.sub(" ", PLACEHOLDER_RE.sub(" ", text))
    found: set[str] = set()
    for whole, decimal in _DIGITS_RE.findall(text):
        found.add(str(int(whole.replace(",", ""))) + decimal)
    for word in _WORD_RE.findall(text):
        found.add(str(_NUMBER_WORDS[word.lower()]))
    if _ONE_RE.search(text):
        found.add("1")
    return found


_FOOTNOTE_DEFINITION_RE = re.compile(r"^[ \t]*\[\^[^\]]+\]:.*$", re.MULTILINE)
_FOOTNOTE_REFERENCE_RE = re.compile(r"\[\^[^\]]+\]")
_LINK_TARGET_RE = re.compile(r"\]\([^)]*\)")
BITEXT_SOURCE_PREFIX = "bitext-"


@dataclass(frozen=True)
class Findings:
    """What a concept states beyond the answers of the intents it cites."""

    concept_id: str
    numbers: tuple[str, ...]
    placeholders: tuple[str, ...]
    unknown_intents: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not (self.numbers or self.placeholders or self.unknown_intents)


def claim_text(body: str) -> str:
    """The body without footnote definitions and references and without link targets.

    Those hold citations and paths, not claims. List markers and placeholder contents are
    ignored by `numbers_in` itself.
    """
    text = _FOOTNOTE_DEFINITION_RE.sub("", body)
    text = _FOOTNOTE_REFERENCE_RE.sub("", text)
    return _LINK_TARGET_RE.sub("]", text)


def cited_intents(concept: Concept) -> tuple[str, ...]:
    """The Bitext intents a concept cites, from source ids of the form `bitext-<intent-with-dashes>`."""
    return tuple(
        source.id.removeprefix(BITEXT_SOURCE_PREFIX).replace("-", "_")
        for source in concept.sources
        if source.id and source.id.startswith(BITEXT_SOURCE_PREFIX)
    )


def unsupported_facts(concept: Concept, evidence: Mapping[str, Any]) -> Findings:
    """Numbers and placeholders the concept states that no answer of its cited intents contains.

    `evidence` is the parsed `tests/fixtures/bitext_evidence.json`. A cited intent missing from
    the evidence, or a concept citing no Bitext intent at all, is reported too.
    """
    per_intent: Mapping[str, Any] = evidence.get("intents", {})
    intents = cited_intents(concept)
    if intents:
        unknown = tuple(intent for intent in intents if intent not in per_intent)
    else:
        unknown = ("<no Bitext intent cited>",)
    allowed_numbers: set[str] = set()
    allowed_placeholders: set[str] = set()
    for intent in intents:
        if intent in per_intent:
            allowed_numbers.update(per_intent[intent]["numbers"])
            allowed_placeholders.update(per_intent[intent]["placeholders"])
    text = claim_text(concept.body)
    return Findings(
        concept_id=concept.id,
        numbers=tuple(
            sorted(
                numbers_in(text) - allowed_numbers,
                key=lambda value: (float(value), value),
            )
        ),
        placeholders=tuple(sorted(placeholders_in(text) - allowed_placeholders)),
        unknown_intents=unknown,
    )
