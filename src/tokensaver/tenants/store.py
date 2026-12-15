"""Tenant API keys: generation, hashing and lookup."""

import hashlib
import secrets
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import func, select, update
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
