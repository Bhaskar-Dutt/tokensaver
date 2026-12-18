"""Stamp new knowledge-bundle concepts with their provenance and review date.

    uv run python scripts/okf_stamp.py --model <model ID> knowledge/procedures/cancel-order.md ...

Adds to each concept's frontmatter:

    generated:
      by: "claude-code/<model>"
      at: "<now, +05:30, to the second>"
    stale_after: "<generated.at + 90 days>"

`--model` is required: Claude Code passes the exact model ID its own session states for the model
that wrote the concept. No model name is fixed in code or config. A missing or empty value, or one
with whitespace or `/` (which would not form a valid `<tool>/<model>` actor), is refused.

A file without frontmatter, or that already has `generated`, `stale_after` or `verified`, is
refused. The model and every file are checked before any file is written; a refusal exits 1 and
changes nothing. The script never writes `verified`.
"""

import argparse
import re
import sys
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path

from tokensaver.okf.bundle import BundleError, split_frontmatter
from tokensaver.okf.verify import IST

TOOL = "claude-code"
REVIEW_CYCLE = timedelta(days=90)
_MODEL_RE = re.compile(r"^[^\s/]+$")
_PROTECTED = ("generated", "stale_after", "verified")


class StampError(ValueError):
    """The stamp was refused; nothing was written."""


def check_model(model: str | None) -> str:
    value = (model or "").strip()
    if not _MODEL_RE.match(value):
        raise StampError(
            "--model must name the model that wrote the concept, as one word without '/', "
            "such as the exact model ID your session states"
        )
    return value


def stamp(path: Path, model: str, now: datetime) -> str:
    """The concept's text with `generated` and `stale_after` added; the rest is unchanged."""
    text = path.read_bytes().decode("utf-8")
    try:
        meta, body = split_frontmatter(path, text)
    except BundleError as exc:
        raise StampError(str(exc)) from exc
    if meta is None:
        raise StampError(f"{path}: no frontmatter to stamp")
    present = [key for key in _PROTECTED if key in meta]
    if present:
        raise StampError(
            f"{path}: already has {', '.join(present)}; stamp only new concepts"
        )

    at = now.astimezone(IST).replace(microsecond=0)
    stale_after = at + REVIEW_CYCLE
    lines = text.splitlines(keepends=True)
    close = next(
        index
        for index, line in enumerate(lines[1:], start=1)
        if line.rstrip("\r\n") == "---"
    )
    newline = "\r\n" if lines[0].endswith("\r\n") else "\n"
    added = [
        "generated:",
        f'  by: "{TOOL}/{model}"',
        f'  at: "{at.isoformat()}"',
        f'stale_after: "{stale_after.isoformat()}"',
    ]
    stamped = (
        "".join(lines[:close])
        + "".join(line + newline for line in added)
        + "".join(lines[close:])
    )

    new_meta, new_body = split_frontmatter(path, stamped)
    expected = {
        **meta,
        "generated": {"by": f"{TOOL}/{model}", "at": at.isoformat()},
        "stale_after": stale_after.isoformat(),
    }
    if new_meta != expected or new_body != body:
        raise StampError(f"{path}: could not add the stamp safely")
    return stamped


def main(argv: Sequence[str] | None = None, now: datetime | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Add generated and stale_after to new concepts."
    )
    parser.add_argument(
        "--model",
        default=None,
        help="the exact model ID that wrote the concepts (required)",
    )
    parser.add_argument("concepts", nargs="+", type=Path)
    args = parser.parse_args(argv)
    try:
        model = check_model(args.model)
        moment = now or datetime.now(IST)
        stamped = {path: stamp(path, model, moment) for path in args.concepts}
    except (StampError, OSError) as exc:
        print(f"error: {exc}. Nothing was changed.", file=sys.stderr)
        return 1
    for path, text in stamped.items():
        path.write_bytes(text.encode("utf-8"))
        print(f"stamped {path}: generated.by {TOOL}/{model}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
