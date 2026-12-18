"""Concept usability and replacement resolution (fixture bundles, fixed clocks)."""

from pathlib import Path
from typing import Any

import pytest

from tests.okf_fixtures import aware, body_hash, human, write_concept, write_lock
from tokensaver.okf import Concept, load_bundle
from tokensaver.okf.trust import is_usable, resolve

pytestmark = pytest.mark.usefixtures("no_network")

BEFORE_STALE = aware("2027-01-15T12:00:00+05:30")
AFTER_STALE = aware("2027-03-19T10:30:00+05:30")  # stale at exactly stale_after


def _concept(
    tmp_path: Path, meta: dict[str, Any] | None = None, locked: bool = True
) -> Concept:
    write_concept(tmp_path, "procedures/cancel-order", meta)
    if locked:
        write_lock(tmp_path, {"procedures/cancel-order": body_hash()})
    return load_bundle(tmp_path)["procedures/cancel-order"]


def test_unverified_concept_not_usable(tmp_path: Path) -> None:
    concept = _concept(tmp_path / "plain", locked=False)
    unlocked = _concept(
        tmp_path / "unlocked", {"verified": human()}, locked=False
    )  # an entry, but no lock

    assert concept.verified == () and concept.locked_hash is None
    assert not is_usable(concept, BEFORE_STALE)
    assert unlocked.verified and unlocked.locked_hash is None
    assert not is_usable(unlocked, BEFORE_STALE)


def test_stale_concept_not_usable(tmp_path: Path) -> None:
    concept = _concept(tmp_path, {"verified": human()})

    assert is_usable(concept, BEFORE_STALE)  # control: only the time differs
    assert not is_usable(concept, AFTER_STALE)


def test_verified_current_concept_is_usable(tmp_path: Path) -> None:
    concept = _concept(tmp_path, {"verified": human()})

    assert concept.locked_hash == concept.content_hash
    assert is_usable(concept, BEFORE_STALE)


def test_a_verified_draft_is_not_usable(tmp_path: Path) -> None:
    concept = _concept(tmp_path, {"verified": human(), "status": "draft"})

    assert not is_usable(concept, BEFORE_STALE)


def test_outdated_or_machine_verification_does_not_count(tmp_path: Path) -> None:
    outdated = _concept(
        tmp_path / "outdated", {"verified": human(at="2026-12-18T09:00:00+05:30")}
    )
    machine = _concept(tmp_path / "machine", {"verified": human(by="process:checker")})

    assert not is_usable(outdated, BEFORE_STALE)
    assert not is_usable(machine, BEFORE_STALE)


def test_deprecated_concept_resolves_to_its_replacement(tmp_path: Path) -> None:
    write_concept(
        tmp_path,
        "policies/refunds-2025",
        {
            "type": "Policy",
            "status": "deprecated",
            "superseded_by": "/policies/refunds.md",
        },
    )
    write_concept(tmp_path, "policies/refunds", {"type": "Policy"})
    bundle = load_bundle(tmp_path)

    replacement = resolve(bundle, "policies/refunds-2025")

    assert replacement is not None and replacement.id == "policies/refunds"
    assert resolve(bundle, "policies/refunds") is bundle["policies/refunds"]


def test_broken_replacement_chain_resolves_to_nothing(tmp_path: Path) -> None:
    write_concept(
        tmp_path,
        "policies/orphan",
        {
            "type": "Policy",
            "status": "deprecated",
            "superseded_by": "/policies/missing.md",
        },
    )
    write_concept(
        tmp_path,
        "policies/a",
        {"type": "Policy", "status": "deprecated", "superseded_by": "b.md"},
    )
    write_concept(
        tmp_path,
        "policies/b",
        {"type": "Policy", "status": "deprecated", "superseded_by": "a.md"},
    )
    write_concept(
        tmp_path, "policies/dead-end", {"type": "Policy", "status": "deprecated"}
    )
    bundle = load_bundle(tmp_path)

    for concept_id in (
        "policies/orphan",
        "policies/a",
        "policies/b",
        "policies/dead-end",
    ):
        assert resolve(bundle, concept_id) is None, concept_id
