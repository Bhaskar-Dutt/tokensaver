"""The Bitext digest and evidence builders, on in-memory rows (no dataset, no network)."""

import pytest

from scripts.bitext_digest import build_digest, build_evidence

ROWS = [
    {
        "intent": "get_refund",
        "category": "REFUND",
        "response": "To request a refund for order {{Order Number}}, visit {{Website URL}}.",
    },
    {
        "intent": "get_refund",
        "category": "REFUND",
        "response": "Refunds usually take five to 7 business days; call {{Customer Support Phone Number}}.",
    },
    {
        "intent": "get_refund",
        "category": "REFUND",
        "response": "We are available 24/7 to help with your refund:\n\n1. Sign in.\n2. Open your orders.",
    },
    {
        "intent": "track_order",
        "category": "ORDER",
        "response": "Track order {{Order Number}} in the {{Order Tracking}} section.",
    },
]


@pytest.mark.usefixtures("no_network")
def test_digest_is_reproducible_and_lists_placeholders() -> None:
    first = build_digest(ROWS, "get_refund", seed=42)

    assert build_digest(ROWS, "get_refund", seed=42) == first
    assert "- Category: REFUND" in first
    assert "- Answers: 3" in first
    for placeholder, count in [
        ("{{Order Number}}", 1),
        ("{{Website URL}}", 1),
        ("{{Customer Support Phone Number}}", 1),
    ]:
        assert f"- `{placeholder}`: {count}" in first
    assert "{{Order Tracking}}" not in first  # another intent's placeholder
    numbers = first.split("## Numbers (answers stating each)")[1].split(
        "## Sample answers"
    )[0]
    for number, count in [("5", 1), ("7", 2), ("24", 1)]:  # "five to 7" and "24/7"
        assert f"- {number}: {count}" in numbers
    for answer in ROWS[:3]:
        assert str(answer["response"]) in first  # all three fit in the sample

    evidence = build_evidence(ROWS, "bitext/example", "a" * 40)
    assert evidence["revision"] == "a" * 40
    assert evidence["intents"]["get_refund"] == {
        "numbers": ["5", "7", "24"],
        "placeholders": [
            "{{Customer Support Phone Number}}",
            "{{Order Number}}",
            "{{Website URL}}",
        ],
    }
    assert evidence["intents"]["track_order"]["placeholders"] == [
        "{{Order Number}}",
        "{{Order Tracking}}",
    ]
