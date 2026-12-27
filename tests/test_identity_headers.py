"""Unit tests of the customer-header checks (add-live-account-context, design decision 1)."""

from datetime import UTC, datetime

import pytest

from tokensaver.identity.headers import (
    CustomerHeaders,
    SignatureRejected,
    customer_hash,
    read_headers,
    sign,
    verify,
)

SECRET = b"s" * 32
NOW = datetime.fromtimestamp(1_798_000_000, tz=UTC)


def headers_for(
    customer_id: str, timestamp: int, secret: bytes = SECRET
) -> dict[str, str]:
    return {
        "x-customer-id": customer_id,
        "x-customer-timestamp": str(timestamp),
        "x-customer-signature": sign(secret, customer_id, timestamp),
    }


def test_no_customer_headers_read_as_none() -> None:
    assert read_headers({"authorization": "Bearer x"}) is None


@pytest.mark.parametrize("offset", [-300, -299, 0, 299, 300])
def test_timestamps_within_300_seconds_are_accepted(offset: int) -> None:
    parsed = read_headers(headers_for("C-0001", 1_798_000_000 + offset))
    assert parsed is not None
    verify(SECRET, parsed, NOW)


@pytest.mark.parametrize("offset", [-301, 301, -10_000])
def test_timestamps_beyond_300_seconds_are_refused(offset: int) -> None:
    parsed = read_headers(headers_for("C-0001", 1_798_000_000 + offset))
    assert parsed is not None
    with pytest.raises(SignatureRejected, match="300 seconds"):
        verify(SECRET, parsed, NOW)


def test_uppercase_hex_is_accepted() -> None:
    raw = headers_for("C-0001", 1_798_000_000)
    raw["x-customer-signature"] = raw["x-customer-signature"].upper()
    parsed = read_headers(raw)
    assert parsed is not None
    verify(SECRET, parsed, NOW)


@pytest.mark.parametrize(
    ("header", "value"),
    [
        ("x-customer-timestamp", "-5"),
        ("x-customer-timestamp", "1.5"),
        ("x-customer-signature", "zz"),
    ],
)
def test_malformed_values_are_refused(header: str, value: str) -> None:
    raw = headers_for("C-0001", 1_798_000_000)
    raw[header] = value
    with pytest.raises(SignatureRejected) as info:
        read_headers(raw)
    assert value not in str(info.value)


def test_the_separator_keeps_signed_texts_apart() -> None:
    assert sign(SECRET, "C-00011", 700_000_000) != sign(SECRET, "C-0001", 1_700_000_000)


def test_the_identity_repr_hides_the_customer_id() -> None:
    parsed = CustomerHeaders("C-0001", 1, "a" * 64)
    assert "C-0001" not in repr(parsed)


def test_the_customer_hash_is_keyed_and_tenant_scoped() -> None:
    a = customer_hash(b"salt-one" * 4, 1, "C-0001")
    assert len(a) == 64 and "C-0001" not in a
    assert a != customer_hash(b"salt-one" * 4, 2, "C-0001")
    assert a != customer_hash(b"salt-two" * 4, 1, "C-0001")
    assert a != customer_hash(b"salt-one" * 4, 1, "C-0002")
