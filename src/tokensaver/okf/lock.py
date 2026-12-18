"""`verified.lock`: which body hash each verified concept had when the reviewer verified it.

The lock is JSON with sorted keys and a two-space indent, so each verification is a small diff:

    {"concepts": {"procedures/cancel-order": {"at": "...", "by": "human:asha", "hash": "<sha256>"}},
     "version": 1}

Only `tokensaver okf verify` and `tokensaver okf unverify`, run by the reviewer, write it.
"""

import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

LOCK_NAME = "verified.lock"
LOCK_VERSION = 1
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")


class LockError(ValueError):
    """`verified.lock` does not parse or does not have the expected shape."""


@dataclass(frozen=True)
class LockEntry:
    hash: str
    by: str
    at: str


def read_lock(path: Path) -> dict[str, LockEntry]:
    """The lock's entries by concept id; no file means no entries."""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LockError(f"does not parse as JSON: {exc}") from exc
    if not isinstance(data, dict) or data.get("version") != LOCK_VERSION:
        raise LockError(f'expected a JSON object with "version": {LOCK_VERSION}')
    concepts = data.get("concepts")
    if not isinstance(concepts, dict):
        raise LockError('expected "concepts" to be an object')
    entries: dict[str, LockEntry] = {}
    for concept_id, entry in concepts.items():
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("hash"), str)
            or not _HASH_RE.match(entry["hash"])
            or not isinstance(entry.get("by"), str)
            or not isinstance(entry.get("at"), str)
        ):
            raise LockError(
                f"the entry for {concept_id} needs a sha256 hex hash, by and at"
            )
        entries[str(concept_id)] = LockEntry(
            hash=entry["hash"], by=entry["by"], at=entry["at"]
        )
    return entries


def write_lock(path: Path, entries: dict[str, LockEntry]) -> None:
    """Write the lock through a temporary file in the same folder and an atomic rename."""
    data = {
        "concepts": {
            concept_id: {"at": entry.at, "by": entry.by, "hash": entry.hash}
            for concept_id, entry in sorted(entries.items())
        },
        "version": LOCK_VERSION,
    }
    text = json.dumps(data, indent=2, sort_keys=True) + "\n"
    handle, temporary = tempfile.mkstemp(prefix=".verified.lock.", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
