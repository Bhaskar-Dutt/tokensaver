"""`scripts/okf_stamp.py` on fixture concepts in `tmp_path`."""

from datetime import datetime
from pathlib import Path

import pytest

from scripts.okf_stamp import main
from tests.okf_fixtures import write_concept
from tokensaver.okf import load_bundle
from tokensaver.okf.bundle import split_frontmatter
from tokensaver.okf.verify import IST

pytestmark = pytest.mark.usefixtures("no_network")

NOW = datetime(2026, 12, 19, 10, 30, 0, 123456, tzinfo=IST)


def _new_concept(root: Path) -> Path:
    return write_concept(
        root, "procedures/cancel-order", {"generated": None, "stale_after": None}
    )


def test_provenance_names_the_model_of_the_writing_session(tmp_path: Path) -> None:
    path = _new_concept(tmp_path)
    meta_before, body_before = split_frontmatter(path, path.read_text())

    assert main(["--model", "model-b", str(path)], now=NOW) == 0

    concept = load_bundle(tmp_path)["procedures/cancel-order"]
    assert concept.generated is not None
    assert concept.generated.by == "claude-code/model-b"
    assert concept.generated.at == datetime(2026, 12, 19, 10, 30, 0, tzinfo=IST)
    assert '  at: "2026-12-19T10:30:00+05:30"' in path.read_text()
    assert 'stale_after: "2027-03-19T10:30:00+05:30"' in path.read_text()
    meta_after, body_after = split_frontmatter(path, path.read_text())
    assert body_after == body_before
    assert {
        key: value
        for key, value in (meta_after or {}).items()
        if key not in ("generated", "stale_after")
    } == meta_before


def test_stamping_without_a_session_model_changes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _new_concept(tmp_path)
    before = path.read_bytes()

    for model_args in ([], ["--model", ""], ["--model", "   "]):
        assert main([*model_args, str(path)], now=NOW) == 1, model_args
        assert (
            "--model must name the model that wrote the concept"
            in capsys.readouterr().err
        )
        assert path.read_bytes() == before

    for bad in (
        "claude code",
        "claude-code/model-b",
    ):  # would not form a valid <tool>/<model> actor
        assert main(["--model", bad, str(path)], now=NOW) == 1
        assert path.read_bytes() == before
