"""The signed customer headers a tenant's backend sends, and how they are checked.

    X-Customer-Id:        [A-Za-z0-9_-]{1,64}
    X-Customer-Timestamp: whole Unix seconds
    X-Customer-Signature: lowercase hex HMAC-SHA256(secret, "<customer id>.<timestamp>")

The `.` separator keeps the signed text unambiguous: the id cannot hold one. A timestamp more than
300 seconds from the gateway clock, either way, is refused. Signatures are compared only with
`hmac.compare_digest`. The customer id is never read from anything but these headers.

Rejection messages say which check failed (the caller is the tenant's own server), and never
echo a header value, the signature or the secret.
"""

import hashlib
import hmac
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime

CUSTOMER_ID = "x-customer-id"
CUSTOMER_TIMESTAMP = "x-customer-timestamp"
CUSTOMER_SIGNATURE = "x-customer-signature"
HEADERS = (CUSTOMER_ID, CUSTOMER_TIMESTAMP, CUSTOMER_SIGNATURE)
MAX_SKEW_S = 300

ID_FORMAT = re.compile(r"[A-Za-z0-9_-]{1,64}")
TIMESTAMP_FORMAT = re.compile(r"[0-9]{1,12}")
SIGNATURE_FORMAT = re.compile(r"[0-9a-fA-F]{64}")


class SignatureRejected(Exception):
    """The customer headers fail verification. The message names the check, never a value."""


@dataclass(frozen=True)
class CustomerHeaders:
    customer_id: str = field(repr=False)
    timestamp: int
    signature: str = field(repr=False)


@dataclass(frozen=True)
class CustomerIdentity:
    """A verified customer. Its id is never logged or shown in a repr; log `customer_hash`."""

    customer_id: str = field(repr=False)
    customer_hash: str


def present(headers: Mapping[str, str]) -> bool:
    """Does the request carry any customer header?"""
    return any(name in headers for name in HEADERS)


def read_headers(headers: Mapping[str, str]) -> CustomerHeaders | None:
    """The three customer headers, format-checked; None when none is present."""
    values = [headers.get(name) for name in HEADERS]
    if all(v is None for v in values):
        return None
    if any(v is None for v in values):
        raise SignatureRejected(
            "Send all three customer headers (X-Customer-Id, X-Customer-Timestamp, "
            "X-Customer-Signature) or none."
        )
    customer_id, timestamp, signature = (str(v) for v in values)
    if not ID_FORMAT.fullmatch(customer_id):
        raise SignatureRejected(
            "X-Customer-Id must be 1 to 64 characters from A-Z, a-z, 0-9, '_' and '-'."
        )
    if not TIMESTAMP_FORMAT.fullmatch(timestamp):
        raise SignatureRejected("X-Customer-Timestamp must be whole Unix seconds.")
    if not SIGNATURE_FORMAT.fullmatch(signature):
        raise SignatureRejected(
            "X-Customer-Signature must be the 64-character hex HMAC-SHA256."
        )
    return CustomerHeaders(customer_id, int(timestamp), signature)


def signed_text(customer_id: str, timestamp: int) -> bytes:
    return f"{customer_id}.{timestamp}".encode()


def sign(secret: bytes, customer_id: str, timestamp: int) -> str:
    """The signature a tenant's backend sends (also used by the eval and the tests)."""
    return hmac.new(
        secret, signed_text(customer_id, timestamp), hashlib.sha256
    ).hexdigest()


def verify(secret: bytes, headers: CustomerHeaders, now: datetime) -> None:
    """Raise SignatureRejected unless the timestamp is fresh and the signature matches."""
    if abs(now.timestamp() - headers.timestamp) > MAX_SKEW_S:
        raise SignatureRejected(
            f"X-Customer-Timestamp is more than {MAX_SKEW_S} seconds from the gateway's "
            "clock."
        )
    expected = sign(secret, headers.customer_id, headers.timestamp)
    if not hmac.compare_digest(expected, headers.signature.lower()):
        raise SignatureRejected("X-Customer-Signature does not match.")


def customer_hash(salt: bytes, tenant_id: int, customer_id: str) -> str:
    """What logs and the request log hold instead of a customer id: keyed and tenant-scoped."""
    return hmac.new(
        salt, f"{tenant_id}:{customer_id}".encode(), hashlib.sha256
    ).hexdigest()
