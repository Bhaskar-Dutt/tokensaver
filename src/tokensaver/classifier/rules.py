"""Rules that make a request live before the classifier runs (add-live-data-bypass, design decision 14).

- `identifier`: the message names one customer's record (an order, account, invoice or tracking number, an email
  address, or an id such as C-0042 or #123).
- `non_english`: langdetect, seeded, reads the message as another language, so English-trained scores mean little,
  and fewer than half of its words are in the English vocabulary (`tokensaver.classifier.vocabulary`), because
  langdetect misreads many short English messages.

Both err towards live: a false fire costs a cache hit, never a wrong answer. Callers learn which rule and which
pattern fired, never the matched text: an identifier is customer data and must not reach a log.
"""

import re
from collections.abc import Sequence
from typing import Literal

from langdetect import DetectorFactory, LangDetectException, detect_langs

from tokensaver.classifier.vocabulary import PLACEHOLDER, EnglishVocabulary

type Rule = Literal["identifier", "non_english"]

# Same seed as the data pipeline (`tokensaver.data.sources.is_english`): one text, one answer.
DetectorFactory.seed = 0

_ID_WORDS = (
    "order|orders|invoice|invoices|account|refund|ticket|case|tracking|reference|ref|confirmation"
    "|receipt|parcel|package|shipment|transaction|customer|bill"
)
_AMOUNT_AFTER = r"(?!\s*(?:dollars?|usd|eur|euros?|gbp|pounds?|%|percent)\b)"

IDENTIFIER_PATTERNS: dict[str, re.Pattern[str]] = {
    "email": re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"),
    # C-0042, O-000123, INV-000231; or INV000231.
    "prefixed_id": re.compile(
        r"\b[a-z]{1,4}-\d{3,}\b|\b[a-z]{1,4}\d{5,}\b", re.IGNORECASE
    ),
    "hash_number": re.compile(r"#\s?\d{3,}\b"),
    # "order 88213", "invoice no. 4471", "order number: 55102". Only these connecting words may come in between,
    # so "orders over $100" does not match; an amount ("refund 150 dollars") does not either.
    "keyword_number": re.compile(
        rf"\b(?:{_ID_WORDS})\b[\s:]*(?:(?:no|number|num|nr|id)\b\.?[\s:]*)?#?\s*"
        rf"[a-z]{{0,4}}-?\d{{3,}}\b{_AMOUNT_AFTER}",
        re.IGNORECASE,
    ),
    # Phone, account and carrier tracking numbers.
    "long_number": re.compile(
        r"\b\d{6,}\b|\b\d{3}[-.\s]\d{3}[-.\s]\d{4}\b"
        r"|\b(?=(?:[a-z]*\d){4})[a-z0-9]{10,}\b",
        re.IGNORECASE,
    ),
}

# The non-English rule fires when the languages other than English together have at least this probability. A
# total, not the top language alone: "Pourquoi ma commande n'est pas arrivée ?" is fr 0.86, pt 0.14. Chosen on
# Bitext validation and the dev hard cases (design decision 14).
MIN_NON_ENGLISH_PROBABILITY = 0.9
# ...and fewer than this share of the message's words are in the English vocabulary. Langdetect alone fired on
# 3.3% of Bitext validation; with this gate, 0.11% (design decision 14).
MIN_ENGLISH_WORD_SHARE = 0.5


def identifier_kind(text: str) -> str | None:
    """The name of the first identifier pattern found in `text`, or None. Never the match itself."""
    cleaned = PLACEHOLDER.sub(" ", text)
    for kind, pattern in IDENTIFIER_PATTERNS.items():
        if pattern.search(cleaned):
            return kind
    return None


def langdetect_says_non_english(text: str) -> bool:
    """True when langdetect is confident `text` is not English, or finds no language at all (no letters)."""
    cleaned = PLACEHOLDER.sub(" ", text)
    try:
        languages = detect_langs(cleaned)
    except LangDetectException:
        return True
    non_english = sum(language.prob for language in languages if language.lang != "en")
    return non_english >= MIN_NON_ENGLISH_PROBABILITY


def is_non_english(text: str, vocabulary: EnglishVocabulary) -> bool:
    """The non-English rule: langdetect says so, and fewer than half the words are English. The cheap vocabulary
    check goes first. A message with no words has share 0, so it rests on langdetect alone."""
    if vocabulary.share(text) >= MIN_ENGLISH_WORD_SHARE:
        return False
    return langdetect_says_non_english(text)


def fired_rule(texts: Sequence[str], vocabulary: EnglishVocabulary) -> Rule | None:
    """The rule that makes these user messages live, or None. The identifier rule is checked first: it is cheaper."""
    if any(identifier_kind(text) for text in texts):
        return "identifier"
    if any(is_non_english(text, vocabulary) for text in texts):
        return "non_english"
    return None
