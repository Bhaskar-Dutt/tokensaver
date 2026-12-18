"""Small OKF bundles written into `tmp_path` for the loader, trust, verify, facts and stamp tests."""

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

GENERATED_AT = "2026-12-19T10:30:00+05:30"
STALE_AFTER = "2027-03-19T10:30:00+05:30"
BODY = "How a customer cancels an order.\n\n1. Open {{Online Order Interaction}}.\n2. Choose the order.\n"


def concept_text(meta: dict[str, Any], body: str = BODY) -> str:
    return (
        "---\n"
        + yaml.safe_dump(meta, sort_keys=False, allow_unicode=True)
        + "---\n"
        + body
    )


def write_concept(
    root: Path, concept_id: str, meta: dict[str, Any] | None = None, body: str = BODY
) -> Path:
    """Write a concept; `meta` overrides a complete, unverified procedure's frontmatter."""
    full = {
        "type": "Procedure",
        "description": "How a customer cancels an order.",
        "tags": ["orders"],
        "sources": [
            {
                "id": "bitext-cancel-order",
                "title": "Bitext customer support dataset, intent cancel_order",
                "resource": "https://huggingface.co/datasets/bitext/example/tree/"
                + "a" * 40,
            }
        ],
        "generated": {"by": "claude-code/model-a", "at": GENERATED_AT},
        "stale_after": STALE_AFTER,
    }
    full.update(meta or {})
    full = {key: value for key, value in full.items() if value is not None}
    path = root / f"{concept_id}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(concept_text(full, body), encoding="utf-8")
    return path


def write_lock(
    root: Path,
    entries: dict[str, str],
    by: str = "human:reviewer",
    at: str = "2026-12-20T09:00:00+05:30",
) -> None:
    """Write `verified.lock` mapping each concept id to a hash."""
    data = {
        "concepts": {
            cid: {"at": at, "by": by, "hash": digest} for cid, digest in entries.items()
        },
        "version": 1,
    }
    (root / "verified.lock").write_text(
        json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def body_hash(body: str = BODY) -> str:
    lines = body.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return hashlib.sha256(
        "\n".join(line.rstrip() for line in lines).strip("\n").encode()
    ).hexdigest()


def human(
    at: str = "2026-12-20T09:00:00+05:30", by: str = "human:reviewer"
) -> list[dict[str, str]]:
    return [{"by": by, "at": at}]


def aware(text: str) -> datetime:
    return datetime.fromisoformat(text)
