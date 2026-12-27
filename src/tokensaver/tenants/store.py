"""Tenant API keys: generation, hashing and lookup."""

import hashlib
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol, cast

from sqlalchemy import Table, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tokensaver.tenants.models import TenantRow

KEY_PREFIX = "ts_"


@dataclass(frozen=True)
class Tenant:
    id: int
    name: str


class TenantExistsError(Exception):
    """A tenant with that name already exists."""


class TenantNotFoundError(Exception):
    """No tenant has that name."""


class TenantRevokedError(Exception):
    """The tenant is revoked, and rotating its key was not asked to reactivate it."""


class SigningSecretExistsError(Exception):
    """The tenant already has a signing secret; rotate it instead."""


class SigningSecretMissingError(Exception):
    """The tenant has no signing secret to rotate; create one first."""


# Seals a new signing secret for a tenant id: returns what is stored (nonce || AES-GCM ciphertext).
# The store passes the id because the ciphertext is bound to it (add-live-account-context).
type Seal = Callable[[int], bytes]


def generate_key() -> str:
    """A new API key: `ts_` plus 32 bytes of URL-safe randomness (256 bits)."""
    return KEY_PREFIX + secrets.token_urlsafe(32)


def hash_key(key: str) -> str:
    """SHA-256 hex digest. A 256-bit random key needs no slow hash (see design.md, 8)."""
    return hashlib.sha256(key.encode()).hexdigest()


class TenantStore(Protocol):
    async def get_active(self, key_hash: str) -> Tenant | None:
        """The tenant whose unrevoked key has this digest, if any."""
        ...

    async def create(self, name: str) -> tuple[Tenant, str]:
        """Create a tenant and return it with its plain key (shown once, never stored)."""
        ...

    async def revoke(self, name: str) -> None:
        """Revoke the tenant's key."""
        ...

    async def rotate(
        self, name: str, *, reactivate: bool = False
    ) -> tuple[Tenant, str, bool]:
        """Give the tenant a new key and return it (shown once, never stored), with whether
        the tenant had been revoked. Every previous key stops working. A revoked tenant is
        rotated, and made active again, only with `reactivate`."""
        ...

    async def create_signing_secret(
        self, name: str, seal: Seal, fingerprint: str
    ) -> Tenant:
        """Store `seal(tenant id)` as the tenant's first signing secret. Refuses if it has one."""
        ...

    async def rotate_signing_secret(
        self, name: str, seal: Seal, fingerprint: str
    ) -> Tenant:
        """Replace the tenant's signing secret. Refuses if it has none."""
        ...

    async def signing_secret_ciphertext(self, tenant_id: int) -> bytes | None:
        """The tenant's stored (encrypted) signing secret, or None."""
        ...


class PostgresTenantStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def get_active(self, key_hash: str) -> Tenant | None:
        query = select(TenantRow.id, TenantRow.name).where(
            TenantRow.key_hash == key_hash, TenantRow.revoked_at.is_(None)
        )
        async with self._sessions() as session:
            row = (await session.execute(query)).first()
        return Tenant(id=row.id, name=row.name) if row else None

    async def create(self, name: str) -> tuple[Tenant, str]:
        key = generate_key()
        row = TenantRow(name=name, key_hash=hash_key(key))
        async with self._sessions() as session:
            session.add(row)
            try:
                await session.commit()
            except IntegrityError as exc:
                raise TenantExistsError(f"tenant already exists: {name}") from exc
        return Tenant(id=row.id, name=row.name), key

    async def revoke(self, name: str) -> None:
        statement = (
            update(TenantRow)
            .where(TenantRow.name == name)
            .values(revoked_at=func.coalesce(TenantRow.revoked_at, func.now()))
        )
        async with self._sessions() as session:
            result = await session.execute(statement)
            await session.commit()
        if result.rowcount == 0:  # type: ignore[attr-defined]
            raise TenantNotFoundError(f"no such tenant: {name}")

    async def rotate(
        self, name: str, *, reactivate: bool = False
    ) -> tuple[Tenant, str, bool]:
        key = generate_key()
        tenants = cast(Table, TenantRow.__table__)
        # The row as it was before the update: RETURNING sees the row after the SET, and
        # PostgreSQL 16 has no RETURNING OLD. FOR UPDATE holds the row from read to write.
        old = (
            select(tenants.c.id, tenants.c.revoked_at)
            .where(tenants.c.name == name)
            .with_for_update()
            .cte("old")
        )
        conditions = [tenants.c.id == old.c.id]
        if not reactivate:
            conditions.append(old.c.revoked_at.is_(None))
        statement = (
            update(tenants)
            .where(*conditions)
            .values(key_hash=hash_key(key), key_rotated_at=func.now(), revoked_at=None)
            .returning(
                tenants.c.id,
                tenants.c.name,
                old.c.revoked_at.is_not(None).label("was_revoked"),
            )
        )
        async with self._sessions() as session:
            row = (await session.execute(statement)).first()
            if row is None:
                # Nothing changed; this read only words the error.
                revoked = (
                    await session.execute(
                        select(tenants.c.revoked_at).where(tenants.c.name == name)
                    )
                ).first()
                if revoked is None:
                    raise TenantNotFoundError(f"no such tenant: {name}")
                raise TenantRevokedError(
                    f"tenant {name} is revoked; pass --reactivate to rotate its key and "
                    "make it active again"
                )
            await session.commit()
        return Tenant(id=row.id, name=row.name), key, row.was_revoked

    async def create_signing_secret(
        self, name: str, seal: Seal, fingerprint: str
    ) -> Tenant:
        return await self._set_signing_secret(name, seal, fingerprint, replace=False)

    async def rotate_signing_secret(
        self, name: str, seal: Seal, fingerprint: str
    ) -> Tenant:
        return await self._set_signing_secret(name, seal, fingerprint, replace=True)

    async def _set_signing_secret(
        self, name: str, seal: Seal, fingerprint: str, *, replace: bool
    ) -> Tenant:
        """Read the row FOR UPDATE, check it, then write the sealed secret, in one transaction."""
        async with self._sessions() as session:
            row = (
                await session.execute(
                    select(TenantRow.id, TenantRow.signing_secret_ciphertext)
                    .where(TenantRow.name == name)
                    .with_for_update()
                )
            ).first()
            if row is None:
                raise TenantNotFoundError(f"no such tenant: {name}")
            has_secret = row.signing_secret_ciphertext is not None
            if has_secret and not replace:
                raise SigningSecretExistsError(
                    f"tenant {name} already has a signing secret; use "
                    "`tokensaver tenants rotate-signing-secret` to replace it"
                )
            if not has_secret and replace:
                raise SigningSecretMissingError(
                    f"tenant {name} has no signing secret; use "
                    "`tokensaver tenants create-signing-secret` first"
                )
            await session.execute(
                update(TenantRow)
                .where(TenantRow.id == row.id)
                .values(
                    signing_secret_ciphertext=seal(row.id),
                    signing_secret_fingerprint=fingerprint,
                    signing_secret_rotated_at=func.now(),
                )
            )
            await session.commit()
        return Tenant(id=row.id, name=name)

    async def signing_secret_ciphertext(self, tenant_id: int) -> bytes | None:
        query = select(TenantRow.signing_secret_ciphertext).where(
            TenantRow.id == tenant_id
        )
        async with self._sessions() as session:
            value = (await session.execute(query)).scalar_one_or_none()
        return bytes(value) if value is not None else None
