"""Load an OKF 0.3 bundle into typed, immutable concepts.

A concept is a Markdown file whose YAML frontmatter has a non-empty `type`; its id is its path
from the bundle root without `.md` (for example `procedures/cancel-order`). `index.md` and
`log.md` are reserved at every level, and dot-paths are not part of the bundle. Each concept gets
a content hash of its normalized body, and the hash the reviewer locked in `verified.lock`.
"""

import hashlib
import posixpath
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import yaml

from tokensaver.okf.lock import LOCK_NAME, LockError, read_lock

RESERVED = frozenset({"index.md", "log.md"})
_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_BOM = "\ufeff"


class BundleError(ValueError):
    """A bundle file that cannot be loaded; the message names the file."""

    def __init__(self, path: Path, reason: str) -> None:
        super().__init__(f"{path}: {reason}")
        self.path = path
        self.reason = reason


@dataclass(frozen=True)
class Source:
    id: str | None
    resource: str | None
    title: str | None


@dataclass(frozen=True)
class Event:
    """A `generated` or `verified` event: an actor and its time (`None` if it does not parse)."""

    by: str
    at: datetime | None


@dataclass(frozen=True)
class Concept:
    id: str
    path: Path
    type: str
    description: str | None
    tags: tuple[str, ...]
    sources: tuple[Source, ...]
    generated: Event | None
    verified: tuple[Event, ...]
    status: str
    superseded_by: str | None
    stale_after: datetime | None
    stale_after_invalid: bool
    body: str
    content_hash: str
    locked_hash: str | None


class Bundle(Mapping[str, Concept]):
    """The concepts of a bundle by id."""

    def __init__(self, root: Path, concepts: Mapping[str, Concept]) -> None:
        self.root = root
        self._concepts = dict(concepts)

    def __getitem__(self, concept_id: str) -> Concept:
        return self._concepts[concept_id]

    def __iter__(self) -> Iterator[str]:
        return iter(self._concepts)

    def __len__(self) -> int:
        return len(self._concepts)


def normalize_body(body: str) -> str:
    """LF line endings, no trailing whitespace on a line, no blank lines at either end."""
    lines = body.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(line.rstrip() for line in lines).strip("\n")


def content_hash(body: str) -> str:
    """SHA-256 hex of the normalized body. Frontmatter never affects it."""
    return hashlib.sha256(normalize_body(body).encode("utf-8")).hexdigest()


def parse_time(value: object) -> datetime | None:
    """An aware datetime from RFC 3339 text, a date (00:00 UTC), or YAML's own values.

    A naive time, or anything else, gives `None`.
    """
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else None
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    if not isinstance(value, str):
        return None
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if _DATE_ONLY_RE.match(text):
        return parsed.replace(tzinfo=UTC)
    return parsed if parsed.tzinfo is not None else None


def split_frontmatter(path: Path, text: str) -> tuple[dict[str, Any] | None, str]:
    """The parsed frontmatter (or `None` when the file has none) and the body after it."""
    text = text.removeprefix(_BOM)
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip("\r\n") != "---":
        return None, text
    for index, line in enumerate(lines[1:], start=1):
        if line.rstrip("\r\n") == "---":
            raw = "".join(lines[1:index])
            body = "".join(lines[index + 1 :])
            break
    else:
        raise BundleError(path, "the frontmatter has no closing ---")
    try:
        meta = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise BundleError(
            path, f"the frontmatter does not parse as YAML: {exc}"
        ) from exc
    if meta is None:
        return {}, body
    if not isinstance(meta, dict):
        raise BundleError(path, "the frontmatter is not a YAML mapping")
    return meta, body


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _event(value: object) -> Event | None:
    if not isinstance(value, dict) or not isinstance(value.get("by"), str):
        return None
    return Event(by=value["by"], at=parse_time(value.get("at")))


def _concept_id(relative: str) -> str:
    return relative.removesuffix(".md")


def _superseded_id(concept_path: str, value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    target = value.strip()
    if target.startswith("/"):
        joined = target.lstrip("/")
    else:
        joined = posixpath.join(posixpath.dirname(concept_path), target)
    return _concept_id(posixpath.normpath(joined))


def _load_concept(root: Path, path: Path) -> Concept | None:
    relative = path.relative_to(root).as_posix()
    meta, body = split_frontmatter(path, path.read_text(encoding="utf-8"))
    if meta is None:
        return None
    concept_type = meta.get("type")
    if not isinstance(concept_type, str) or not concept_type.strip():
        return None
    tags = meta.get("tags")
    sources = meta.get("sources")
    verified = meta.get("verified")
    stale_raw = meta.get("stale_after")
    stale_after = parse_time(stale_raw) if stale_raw is not None else None
    status = meta.get("status", "stable")
    return Concept(
        id=_concept_id(relative),
        path=path,
        type=concept_type.strip(),
        description=_text(meta.get("description")),
        tags=tuple(str(tag) for tag in tags) if isinstance(tags, list) else (),
        sources=tuple(
            Source(
                id=_text(item.get("id")),
                resource=_text(item.get("resource")),
                title=_text(item.get("title")),
            )
            for item in (sources if isinstance(sources, list) else [])
            if isinstance(item, dict)
        ),
        generated=_event(meta.get("generated")),
        verified=tuple(
            event
            for event in (
                _event(item)
                for item in (verified if isinstance(verified, list) else [])
            )
            if event
        ),
        status=status if isinstance(status, str) else repr(status),
        superseded_by=_superseded_id(relative, meta.get("superseded_by")),
        stale_after=stale_after,
        stale_after_invalid=stale_raw is not None and stale_after is None,
        body=normalize_body(body),
        content_hash=content_hash(body),
        locked_hash=None,
    )


def _concept_files(root: Path) -> Iterator[Path]:
    resolved_root = root.resolve()
    for path in sorted(root.rglob("*.md")):
        parts = path.relative_to(root).parts
        if any(part.startswith(".") for part in parts) or path.name in RESERVED:
            continue
        if not path.resolve().is_relative_to(resolved_root):
            continue  # do not follow links out of the bundle
        yield path


def load_bundle(root: Path) -> Bundle:
    """Load every concept under `root`, with its locked hash from `verified.lock`."""
    concepts: dict[str, Concept] = {}
    for path in _concept_files(root):
        concept = _load_concept(root, path)
        if concept is not None:
            concepts[concept.id] = concept

    lock_path = root / LOCK_NAME
    try:
        lock = read_lock(lock_path)
    except LockError as exc:
        raise BundleError(lock_path, str(exc)) from exc
    for concept_id, entry in lock.items():
        if concept_id not in concepts:
            raise BundleError(
                lock_path,
                f"verified.lock has an entry for {concept_id}, which is not in the bundle. If the concept "
                f"was renamed or deleted, run: tokensaver okf unverify {concept_id}",
            )
        concepts[concept_id] = replace(concepts[concept_id], locked_hash=entry.hash)
    return Bundle(root, concepts)
