"""Loading an OKF bundle, the verification lock and the content hash (fixture bundles only)."""

from pathlib import Path

import pytest

from tests.okf_fixtures import BODY, aware, body_hash, human, write_concept, write_lock
from tokensaver.okf import BundleError, Event, Source, load_bundle

pytestmark = pytest.mark.usefixtures("no_network")


def test_bundle_loads_into_typed_concepts(tmp_path: Path) -> None:
    write_concept(tmp_path, "procedures/cancel-order", {"verified": human()})
    write_concept(
        tmp_path,
        "policies/refunds-2025",
        {
            "type": "Policy",
            "status": "deprecated",
            "superseded_by": "refunds.md",
            "tags": ["refunds", "old"],
        },
        body="Old refund rules.\n",
    )
    (tmp_path / "index.md").write_text(
        '---\nokf_version: "0.3"\ntitle: T\n---\n* [x](procedures/cancel-order.md)\n'
    )
    (tmp_path / "log.md").write_text("## 2026-12-19\n\nCreated.\n")
    (tmp_path / "README.md").write_text("Notes for people, not a concept.\n")
    (tmp_path / "procedures" / "index.md").write_text("* [Cancel](cancel-order.md)\n")

    bundle = load_bundle(tmp_path)

    assert sorted(bundle) == ["policies/refunds-2025", "procedures/cancel-order"]
    cancel = bundle["procedures/cancel-order"]
    assert cancel.type == "Procedure"
    assert cancel.description == "How a customer cancels an order."
    assert cancel.tags == ("orders",)
    assert cancel.sources == (
        Source(
            id="bitext-cancel-order",
            resource="https://huggingface.co/datasets/bitext/example/tree/" + "a" * 40,
            title="Bitext customer support dataset, intent cancel_order",
        ),
    )
    assert cancel.generated == Event(
        by="claude-code/model-a", at=aware("2026-12-19T10:30:00+05:30")
    )
    assert cancel.verified == (
        Event(by="human:reviewer", at=aware("2026-12-20T09:00:00+05:30")),
    )
    assert cancel.status == "stable"
    assert cancel.superseded_by is None
    assert cancel.stale_after == aware("2027-03-19T10:30:00+05:30")
    assert not cancel.stale_after_invalid
    assert cancel.body == BODY.strip("\n")
    assert cancel.content_hash == body_hash()
    assert cancel.locked_hash is None

    old = bundle["policies/refunds-2025"]
    assert (old.type, old.status, old.superseded_by, old.tags) == (
        "Policy",
        "deprecated",
        "policies/refunds",
        ("refunds", "old"),
    )


def test_unparseable_frontmatter_names_the_file(tmp_path: Path) -> None:
    write_concept(tmp_path, "procedures/cancel-order")
    broken = tmp_path / "procedures" / "broken.md"
    broken.write_text("---\ntype: Procedure\ntags: [orders\n---\nBody.\n")

    with pytest.raises(BundleError) as caught:
        load_bundle(tmp_path)

    assert caught.value.path == broken
    assert str(broken) in str(caught.value)


def test_broken_verification_lock_fails_loading(tmp_path: Path) -> None:
    not_json = tmp_path / "not-json"
    write_concept(not_json, "procedures/cancel-order")
    (not_json / "verified.lock").write_text("{not json")
    with pytest.raises(BundleError) as caught:
        load_bundle(not_json)
    assert caught.value.path == not_json / "verified.lock"
    assert "verified.lock" in str(caught.value)

    stale = tmp_path / "stale"
    write_concept(stale, "procedures/cancel-order")
    write_lock(
        stale, {"procedures/cancel-order": body_hash(), "procedures/gone": "0" * 64}
    )
    with pytest.raises(BundleError) as caught:
        load_bundle(stale)
    message = str(caught.value)
    assert caught.value.path == stale / "verified.lock"
    assert "procedures/gone" in message
    assert "not in the bundle" in message
    assert "renamed or deleted" in message
    assert "tokensaver okf unverify procedures/gone" in message


def test_hash_changes_when_the_body_changes(tmp_path: Path) -> None:
    path = write_concept(tmp_path, "procedures/cancel-order")
    before = load_bundle(tmp_path)["procedures/cancel-order"].content_hash

    path.write_text(path.read_text().replace("Choose the order", "Pick the order"))

    assert load_bundle(tmp_path)["procedures/cancel-order"].content_hash != before


def test_hash_ignores_frontmatter_and_whitespace_only_edits(tmp_path: Path) -> None:
    path = write_concept(tmp_path, "procedures/cancel-order")
    before = load_bundle(tmp_path)["procedures/cancel-order"].content_hash

    text = path.read_text()
    text = text.replace(
        "stale_after: '2027-03-19T10:30:00+05:30'\n",
        "stale_after: '2027-06-01T10:30:00+05:30'\nverified:\n- by: human:reviewer\n  at: '2026-12-20T09:00:00+05:30'\n",
    )
    assert "verified:" in text and "2027-06-01" in text  # the edit applied
    path.write_bytes(text.replace("\n", "\r\n").encode())

    after = load_bundle(tmp_path)["procedures/cancel-order"]
    assert after.verified and after.stale_after == aware("2027-06-01T10:30:00+05:30")
    assert after.content_hash == before
