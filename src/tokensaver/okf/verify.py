"""Record and withdraw a reviewer's verification: `tokensaver okf verify` and `okf unverify`.

`verify` appends a `human:<name>` entry to the concept's `verified` list and locks the concept's
current body hash in `verified.lock`. `unverify` removes a concept's lock entry, also for a concept
that was renamed or deleted (which makes the bundle fail to load until it is removed).

Both run only after the reviewer confirms. The CLI adds the rule that standard input must be a
terminal, so neither scripts nor Claude Code can record a verification.
"""

import re
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tokensaver.okf.bundle import BundleError, Concept, load_bundle, split_frontmatter
from tokensaver.okf.lock import LOCK_NAME, LockEntry, LockError, read_lock, write_lock

IST = timezone(timedelta(hours=5, minutes=30))
_NAME_RE = re.compile(r"^\S+$")

Confirm = Callable[[str, str], bool]
"""Given the concept id and what is about to happen; returns whether the reviewer confirmed it."""


class VerifyError(ValueError):
    """The verification was refused; nothing was changed."""


def _concept_id(bundle_root: Path, concept: str) -> str:
    """A concept id from an id or a path to the concept file."""
    candidate = Path(concept)
    if candidate.suffix == ".md":
        try:
            relative = candidate.resolve().relative_to(bundle_root.resolve())
        except ValueError:
            relative = candidate
        return relative.as_posix().removesuffix(".md")
    return concept.strip().strip("/")


def _timestamp(now: datetime) -> str:
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    return now.astimezone(IST).isoformat(timespec="seconds")


def _with_verification(text: str, by: str, at: str) -> str:
    """The file text with one `verified` entry appended to its frontmatter; the body is untouched."""
    lines = text.splitlines(keepends=True)
    close = next(
        index
        for index, line in enumerate(lines[1:], start=1)
        if line.rstrip("\r\n") == "---"
    )
    newline = "\r\n" if lines[0].endswith("\r\n") else "\n"
    start = next(
        (
            index
            for index in range(1, close)
            if re.match(r"^verified:\s*$", lines[index])
        ),
        None,
    )
    if start is None and any(
        re.match(r"^verified\s*:", line) for line in lines[1:close]
    ):
        raise VerifyError(
            "the concept's verified list is not a block list; add the entry by hand"
        )
    if start is None:
        insert_at, indent, prefix = close, "  ", [f"verified:{newline}"]
    else:
        insert_at = start + 1
        while insert_at < close and (
            lines[insert_at].startswith((" ", "-")) or not lines[insert_at].strip()
        ):
            insert_at += 1
        item = next(
            (
                line
                for line in lines[start + 1 : insert_at]
                if line.lstrip().startswith("-")
            ),
            "  -",
        )
        indent, prefix = item[: len(item) - len(item.lstrip())], []
    entry = [f'{indent}- by: "{by}"{newline}', f'{indent}  at: "{at}"{newline}']
    return "".join(lines[:insert_at] + prefix + entry + lines[insert_at:])


def verify_concept(
    bundle_root: Path, concept: str, by: str, now: datetime, confirm: Confirm
) -> LockEntry:
    """Append a `human:<by>` verification to the concept and lock its current content hash."""
    name = by.strip()
    if not _NAME_RE.match(name) or name.startswith("human:"):
        raise VerifyError(
            "--by must be the reviewer's name as one word, such as asha (it is written as human:<name>)"
        )
    try:
        bundle = load_bundle(bundle_root)
    except BundleError as exc:
        raise VerifyError(str(exc)) from exc
    concept_id = _concept_id(bundle_root, concept)
    target: Concept | None = bundle.get(concept_id)
    if target is None:
        raise VerifyError(f"no concept {concept_id} in {bundle_root}")

    actor, at = f"human:{name}", _timestamp(now)
    if not confirm(
        concept_id,
        f"Verify {concept_id} as {actor}\n"
        f"  description:  {target.description}\n"
        f"  content hash: {target.content_hash}\n"
        "Confirm only if you have read this concept and its body is what you approve.",
    ):
        raise VerifyError("not confirmed; nothing was changed")

    original = target.path.read_bytes().decode("utf-8")
    original_meta, original_body = split_frontmatter(target.path, original)
    updated = _with_verification(original, actor, at)
    meta, body = split_frontmatter(target.path, updated)
    expected = [*((original_meta or {}).get("verified") or []), {"by": actor, "at": at}]
    if (meta or {}).get("verified") != expected or body != original_body:
        raise VerifyError(
            f"could not add the verification to {target.path} safely; nothing was changed"
        )

    lock_path = bundle_root / LOCK_NAME
    lock = read_lock(lock_path)
    target.path.write_bytes(
        updated.encode("utf-8")
    )  # the concept first: a failed lock write fails closed
    lock[concept_id] = LockEntry(hash=target.content_hash, by=actor, at=at)
    write_lock(lock_path, lock)
    return lock[concept_id]


def unverify_concept(bundle_root: Path, concept: str, confirm: Confirm) -> LockEntry:
    """Remove a concept's entry from `verified.lock`; no concept file changes."""
    lock_path = bundle_root / LOCK_NAME
    try:
        lock = read_lock(lock_path)
    except LockError as exc:
        raise VerifyError(f"{lock_path}: {exc}") from exc
    concept_id = _concept_id(bundle_root, concept)
    entry = lock.get(concept_id)
    if entry is None:
        raise VerifyError(f"verified.lock has no entry for {concept_id}")
    exists = (bundle_root / f"{concept_id}.md").is_file()
    if not confirm(
        concept_id,
        f"Remove the lock entry of {concept_id}\n"
        f"  hash: {entry.hash}\n  by:   {entry.by}\n  at:   {entry.at}\n"
        f"  concept file: {'exists; it will not be usable until verified again' if exists else 'does not exist'}",
    ):
        raise VerifyError("not confirmed; nothing was changed")
    del lock[concept_id]
    write_lock(lock_path, lock)
    return entry
