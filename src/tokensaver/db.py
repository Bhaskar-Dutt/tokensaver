"""Database plumbing: the declarative base and the async engine."""

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Base class for every table. Alembic reads `Base.metadata`."""


def make_engine(database_url: str) -> AsyncEngine:
    # pool_pre_ping: survive `make down && make up` without restarting the gateway.
    return create_async_engine(database_url, pool_pre_ping=True)


def make_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)
