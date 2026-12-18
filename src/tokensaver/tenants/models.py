from datetime import datetime

from sqlalchemy import CHAR, BigInteger, DateTime, Identity, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from tokensaver.db import Base


class TenantRow(Base):
    """A tenant and the SHA-256 digest of its API key. The key itself is never stored."""

    __tablename__ = "tenants"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(Text, unique=True)
    key_hash: Mapped[str] = mapped_column(CHAR(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # When the current key was issued: set by create (the default) and by rotate.
    key_rotated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
