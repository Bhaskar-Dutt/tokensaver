"""The facts check on a fixture concept and evidence (no dataset needed)."""

from pathlib import Path

import pytest

from tests.okf_fixtures import write_concept
from tokensaver.okf import load_bundle, unsupported_facts

pytestmark = pytest.mark.usefixtures("no_network")

EVIDENCE = {
    "dataset": "bitext/example",
    "revision": "a" * 40,
    "intents": {
        "get_refund": {
            "numbers": ["7", "24"],
            "placeholders": ["{{Order Number}}", "{{Website URL}}"],
        },
        "check_refund_policy": {
            "numbers": ["30"],
            "placeholders": ["{{Refund Policy Page}}"],
        },
    },
}
SOURCE = {
    "id": "bitext-get-refund",
    "title": "Bitext, intent get_refund",
    "resource": "https://example.org/bitext",
}


def test_an_invented_number_or_placeholder_is_reported(tmp_path: Path) -> None:
    write_concept(
        tmp_path,
        "procedures/get-refund",
        {"sources": [SOURCE]},
        body=(
            "Refunds arrive within fourteen days, and the request window is within 14 days.[^bitext-get-refund]\n"
            "The window is {{Refund Window}}.\n\n"
            "1. Open {{Website URL}} and find order {{Order Number}}.\n"
            "2. Support is open 24/7. See [refunds](../policies/refunds-2.md).\n\n"
            "[^bitext-get-refund]: Bitext customer support dataset 2024, intent get_refund.\n"
        ),
    )
    write_concept(
        tmp_path,
        "procedures/allowed",
        {"sources": [SOURCE, {**SOURCE, "id": "bitext-check-refund-policy"}]},
        body="Within 30 days, at {{Refund Policy Page}}, around the clock (24/7).[^bitext-get-refund]\n",
    )
    write_concept(
        tmp_path,
        "procedures/words",
        {"sources": [SOURCE]},
        body="Refunds arrive within fourteen days.\n",
    )
    bundle = load_bundle(tmp_path)

    invented = unsupported_facts(bundle["procedures/get-refund"], EVIDENCE)
    assert unsupported_facts(bundle["procedures/words"], EVIDENCE).numbers == (
        "14",
    )  # the word alone
    allowed = unsupported_facts(bundle["procedures/allowed"], EVIDENCE)

    assert invented.numbers == (
        "14",
    )  # "fourteen" and "14"; not the list markers, the link or the footnote's 2024
    assert invented.placeholders == ("{{Refund Window}}",)
    assert not invented.ok
    assert allowed.ok, allowed  # 30 comes from the second cited intent
