"""The English vocabulary that gates the non-English rule (add-live-data-bypass, design decision 14).

langdetect misreads many short English messages ("How long does delivery take?" comes out as Afrikaans), and a
fired rule makes the request live, so it loses its cache hit. The rule therefore also needs most of the message's
words to be unknown: fewer than half of them in this vocabulary, built from `queries_train` only: every word of its
Bitext rows, plus the words that recur in its English Arena rows (`tokensaver.classifier.training.build_vocabulary`).

The file is JSON, written by `scripts/build_english_vocabulary.py` (`make data-live-vocabulary`) and committed next
to the classifier, which reads it at startup (`LIVE_DATA_VOCABULARY`).
"""

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_PATH = Path("models/live_data/english_vocabulary.json")
FORMAT = 1

# Bitext's template slots ("{{Order Number}}"); removed before counting words, as before language detection.
PLACEHOLDER = re.compile(r"\{\{[^{}]*\}\}")
# A word: letters (any script), with inner apostrophes ("haven't"). Digits and underscores split words.
WORD = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)*")


class VocabularyFileError(ValueError):
    """The vocabulary file is missing, unreadable or malformed."""


def words(text: str) -> list[str]:
    """The words of `text`: placeholders removed, case folded, curly apostrophes made straight."""
    cleaned = PLACEHOLDER.sub(" ", text).casefold().replace("\u2019", "'")
    return WORD.findall(cleaned)


@dataclass(frozen=True)
class EnglishVocabulary:
    words: frozenset[str]
    built_from: str = ""
    manifest_sha256: str = ""
    rows: int = 0

    @classmethod
    def build(
        cls, texts: Iterable[str], built_from: str, manifest_sha256: str
    ) -> "EnglishVocabulary":
        found: set[str] = set()
        rows = 0
        for text in texts:
            found.update(words(text))
            rows += 1
        if not found:
            raise VocabularyFileError(f"{built_from} holds no words")
        return cls(frozenset(found), built_from, manifest_sha256, rows)

    def share(self, text: str) -> float:
        """The share of `text`'s words found in the vocabulary; 0.0 when it has no words."""
        found = words(text)
        if not found:
            return 0.0
        return sum(word in self.words for word in found) / len(found)

    def to_json(self) -> str:
        document = {
            "format": FORMAT,
            "built_from": self.built_from,
            "manifest_sha256": self.manifest_sha256,
            "rows": self.rows,
            "words": sorted(self.words),
        }
        return json.dumps(document, indent=1, ensure_ascii=False) + "\n"

    def write(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.to_json(), encoding="utf-8")

    @classmethod
    def read(cls, path: Path = DEFAULT_PATH) -> "EnglishVocabulary":
        """Raises `VocabularyFileError`; for a missing file its `__cause__` is the `FileNotFoundError`."""
        try:
            document: Any = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise VocabularyFileError(f"cannot read {path}: {exc}") from exc
        if not isinstance(document, dict) or document.get("format") != FORMAT:
            raise VocabularyFileError(
                f"{path} is not a format-{FORMAT} vocabulary file"
            )
        listed = document.get("words")
        if (
            not isinstance(listed, list)
            or not listed
            or not all(isinstance(w, str) and words(w) == [w] for w in listed)
        ):
            raise VocabularyFileError(
                f"{path}: `words` must be a non-empty list of single lower-case words"
            )
        rows = document.get("rows")
        return cls(
            frozenset(listed),
            str(document.get("built_from", "")),
            str(document.get("manifest_sha256", "")),
            rows if isinstance(rows, int) else 0,
        )
