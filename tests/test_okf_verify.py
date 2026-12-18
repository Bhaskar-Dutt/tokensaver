"""`tokensaver okf verify` and `okf unverify` on fixture bundles; never on knowledge/."""

import argparse
import io
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from tests.okf_fixtures import body_hash, write_concept, write_lock
from tokensaver.cli import build_parser, run_okf
from tokensaver.okf import load_bundle, read_lock
from tokensaver.okf.trust import is_usable
from tokensaver.okf.verify import IST, unverify_concept, verify_concept

pytestmark = pytest.mark.usefixtures("no_network")

NOW = datetime(2026, 12, 20, 11, 2, 13, tzinfo=IST)
LATER = datetime(2026, 12, 22, 9, 0, 0, tzinfo=IST)
USE_AT = datetime(2027, 1, 15, 12, 0, 0, tzinfo=IST)


def yes(concept_id: str, details: str) -> bool:
    return True


class Terminal(io.StringIO):
    """Standard input that claims to be a terminal, with the reviewer's typed answer."""

    def isatty(self) -> bool:
        return True


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _args(*argv: str) -> argparse.Namespace:
    return build_parser().parse_args(["okf", *argv])


def test_verify_records_the_reviewer_and_the_content_hash(tmp_path: Path) -> None:
    path = write_concept(tmp_path, "procedures/cancel-order")
    before = load_bundle(tmp_path)["procedures/cancel-order"]

    entry = verify_concept(tmp_path, "procedures/cancel-order", "asha", NOW, yes)

    after = load_bundle(tmp_path)["procedures/cancel-order"]
    assert after.verified[-1].by == "human:asha"
    assert after.verified[-1].at == NOW
    assert '  at: "2026-12-20T11:02:13+05:30"' in path.read_text()
    assert (entry.by, entry.at, entry.hash) == (
        "human:asha",
        "2026-12-20T11:02:13+05:30",
        before.content_hash,
    )
    assert read_lock(tmp_path / "verified.lock")["procedures/cancel-order"] == entry
    assert after.body == before.body
    assert after.content_hash == before.content_hash == after.locked_hash


def test_verify_or_unverify_refuses_without_an_interactive_confirmation(
    tmp_path: Path,
) -> None:
    write_concept(tmp_path, "procedures/cancel-order")
    write_concept(
        tmp_path,
        "procedures/track-order",
        {"verified": [{"by": "human:asha", "at": "2026-12-20T09:00:00+05:30"}]},
    )
    write_lock(tmp_path, {"procedures/track-order": body_hash()})
    unchanged = _snapshot(tmp_path)
    bundle = str(tmp_path)
    entry_point = "import sys; from tokensaver.cli import main; sys.argv = ['tokensaver', *sys.argv[1:]]; main()"

    # Standard input that is not a terminal: the real command, as a script or Claude Code would run it.
    for argv in (
        [
            "okf",
            "verify",
            "procedures/cancel-order",
            "--by",
            "asha",
            "--bundle",
            bundle,
        ],
        ["okf", "unverify", "procedures/track-order", "--bundle", bundle],
    ):
        done = subprocess.run(
            [sys.executable, "-c", entry_point, *argv],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode == 1, done.stderr
        assert "needs an interactive terminal" in done.stderr
        assert _snapshot(tmp_path) == unchanged

    # At a terminal, but the reviewer does not confirm, or names something that is not there.
    cases = [
        (
            ["verify", "procedures/cancel-order", "--by", "asha"],
            "no\n",
            "not confirmed",
        ),
        (["unverify", "procedures/track-order"], "\n", "not confirmed"),
        (
            ["verify", "procedures/gone", "--by", "asha"],
            "procedures/gone\n",
            "no concept procedures/gone",
        ),
        (
            ["unverify", "procedures/cancel-order"],
            "procedures/cancel-order\n",
            "no entry for procedures/cancel-order",
        ),
    ]
    for argv, typed, reason in cases:
        out, err = io.StringIO(), io.StringIO()
        code = run_okf(
            _args(*argv, "--bundle", bundle), Terminal(typed), out, err, now=NOW
        )
        assert code == 1, argv
        assert reason in err.getvalue(), err.getvalue()
        assert _snapshot(tmp_path) == unchanged, argv


def test_editing_a_verified_concepts_body_by_hand_makes_it_unusable_until_re_verified(
    tmp_path: Path,
) -> None:
    path = write_concept(tmp_path, "procedures/cancel-order")
    verify_concept(tmp_path, "procedures/cancel-order", "asha", NOW, yes)
    assert is_usable(load_bundle(tmp_path)["procedures/cancel-order"], USE_AT)

    path.write_text(path.read_text().replace("Choose the order", "Pick the order"))

    edited = load_bundle(tmp_path)["procedures/cancel-order"]
    assert edited.locked_hash != edited.content_hash
    assert not is_usable(edited, USE_AT)

    out, err = io.StringIO(), io.StringIO()
    code = run_okf(
        _args(
            "verify",
            "procedures/cancel-order",
            "--by",
            "asha",
            "--bundle",
            str(tmp_path),
        ),
        Terminal("procedures/cancel-order\n"),
        out,
        err,
        now=LATER,
    )
    assert code == 0, err.getvalue()

    reverified = load_bundle(tmp_path)["procedures/cancel-order"]
    assert is_usable(reverified, USE_AT)
    assert (
        read_lock(tmp_path / "verified.lock")["procedures/cancel-order"].hash
        == reverified.content_hash
    )
    assert [event.by for event in reverified.verified] == [
        "human:asha",
        "human:asha",
    ]  # history kept


def test_unverify_removes_the_lock_entry_of_a_deleted_concept_so_the_bundle_loads_again(
    tmp_path: Path,
) -> None:
    write_concept(
        tmp_path,
        "procedures/cancel-order",
        {"verified": [{"by": "human:asha", "at": "2026-12-20T09:00:00+05:30"}]},
    )
    write_lock(
        tmp_path, {"procedures/cancel-order": body_hash(), "procedures/gone": "0" * 64}
    )
    concept_files = {
        name: data for name, data in _snapshot(tmp_path).items() if name.endswith(".md")
    }
    kept = read_lock(tmp_path / "verified.lock")["procedures/cancel-order"]
    with pytest.raises(ValueError):
        load_bundle(tmp_path)

    removed = unverify_concept(tmp_path, "procedures/gone", yes)

    lock = json.loads((tmp_path / "verified.lock").read_text())
    assert removed.hash == "0" * 64
    assert "procedures/gone" not in lock["concepts"]
    assert read_lock(tmp_path / "verified.lock")["procedures/cancel-order"] == kept
    assert load_bundle(tmp_path)["procedures/cancel-order"].locked_hash == body_hash()
    assert {
        name: data for name, data in _snapshot(tmp_path).items() if name.endswith(".md")
    } == concept_files
