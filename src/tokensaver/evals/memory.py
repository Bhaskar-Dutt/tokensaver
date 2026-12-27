"""In-memory tenant, usage and prompt-cache stores, for running the gateway in-process (evals and tests).

They keep the semantics of the PostgreSQL and Redis stores; tests/fakes.py re-exports them."""

from collections.abc import Callable
from datetime import date, datetime

from tokensaver.accounting.store import DailyUsage, UsageRow
from tokensaver.gateway.services import utc_now
from tokensaver.tenants import (
    Seal,
    SigningSecretExistsError,
    SigningSecretMissingError,
    Tenant,
    TenantExistsError,
    TenantNotFoundError,
    TenantRevokedError,
    generate_key,
    hash_key,
)

__all__ = ["InMemoryPromptCacheStore", "InMemoryTenantStore", "InMemoryUsageStore"]


class InMemoryTenantStore:
    """TenantStore kept in a dict: name -> (id, key_hash, revoked)."""

    def __init__(self) -> None:
        self._rows: dict[str, tuple[int, str, bool]] = {}
        # tenant id -> (stored ciphertext, fingerprint)
        self.signing_secrets: dict[int, tuple[bytes, str]] = {}

    async def get_active(self, key_hash: str) -> Tenant | None:
        for name, (tid, digest, revoked) in self._rows.items():
            if digest == key_hash and not revoked:
                return Tenant(id=tid, name=name)
        return None

    async def create(self, name: str) -> tuple[Tenant, str]:
        if name in self._rows:
            raise TenantExistsError(f"tenant already exists: {name}")
        key = generate_key()
        tid = len(self._rows) + 1
        self._rows[name] = (tid, hash_key(key), False)
        return Tenant(id=tid, name=name), key

    async def revoke(self, name: str) -> None:
        if name not in self._rows:
            raise TenantNotFoundError(f"no such tenant: {name}")
        tid, digest, _ = self._rows[name]
        self._rows[name] = (tid, digest, True)

    async def rotate(
        self, name: str, *, reactivate: bool = False
    ) -> tuple[Tenant, str, bool]:
        if name not in self._rows:
            raise TenantNotFoundError(f"no such tenant: {name}")
        tid, _, revoked = self._rows[name]
        if revoked and not reactivate:
            raise TenantRevokedError(
                f"tenant {name} is revoked; pass --reactivate to rotate its key and "
                "make it active again"
            )
        key = generate_key()
        self._rows[name] = (tid, hash_key(key), False)
        return Tenant(id=tid, name=name), key, revoked

    async def create_signing_secret(
        self, name: str, seal: Seal, fingerprint: str
    ) -> Tenant:
        return self._set_signing_secret(name, seal, fingerprint, replace=False)

    async def rotate_signing_secret(
        self, name: str, seal: Seal, fingerprint: str
    ) -> Tenant:
        return self._set_signing_secret(name, seal, fingerprint, replace=True)

    def _set_signing_secret(
        self, name: str, seal: Seal, fingerprint: str, *, replace: bool
    ) -> Tenant:
        if name not in self._rows:
            raise TenantNotFoundError(f"no such tenant: {name}")
        tid = self._rows[name][0]
        if tid in self.signing_secrets and not replace:
            raise SigningSecretExistsError(
                f"tenant {name} already has a signing secret; use "
                "`tokensaver tenants rotate-signing-secret` to replace it"
            )
        if tid not in self.signing_secrets and replace:
            raise SigningSecretMissingError(
                f"tenant {name} has no signing secret; use "
                "`tokensaver tenants create-signing-secret` first"
            )
        self.signing_secrets[tid] = (seal(tid), fingerprint)
        return Tenant(id=tid, name=name)

    async def signing_secret_ciphertext(self, tenant_id: int) -> bytes | None:
        stored = self.signing_secrets.get(tenant_id)
        return stored[0] if stored is not None else None


class InMemoryUsageStore:
    """UsageStore in a list. Keeps the first row per request id, like the database."""

    def __init__(self) -> None:
        self.rows: list[UsageRow] = []
        self.insert_calls = 0

    async def insert(self, row: UsageRow) -> bool:
        self.insert_calls += 1
        if any(r.request_id == row.request_id for r in self.rows):
            return False
        self.rows.append(row)
        return True

    async def daily(self, tenant_id: int, start: date, end: date) -> list[DailyUsage]:
        raise NotImplementedError("usage reports are tested against PostgreSQL")


class InMemoryPromptCacheStore:
    """PromptCacheStore in dicts, with the Redis store's semantics, on an injectable clock."""

    def __init__(self, clock: Callable[[], datetime] = utc_now) -> None:
        self._clock = clock
        self.entries: dict[str, int] = {}  # key -> expiry, epoch milliseconds
        self.counts: dict[str, int] = {}

    def _now_ms(self) -> int:
        return int(self._clock().timestamp() * 1000)

    def _live(self, key: str) -> bool:
        expires = self.entries.get(key)
        return expires is not None and expires > self._now_ms()

    async def lookup(self, key: str, ttl_ms: int) -> bool:
        if self._live(key):
            self.entries[key] = self._now_ms() + ttl_ms
            return True
        self.entries.pop(key, None)
        return False

    async def mark(self, key: str, ttl_ms: int) -> None:
        if not self._live(key):
            self.entries[key] = self._now_ms() + ttl_ms

    async def get_count(self, key: str) -> int | None:
        return self.counts.get(key)

    async def set_count(self, key: str, tokens: int) -> None:
        self.counts[key] = tokens
