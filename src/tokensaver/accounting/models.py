"""The `request_log` table: one row per chat completion. It has no text column by design."""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Numeric,
    Text,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from tokensaver.db import Base

COST_TYPE = Numeric(20, 12)


class RequestLogRow(Base):
    __tablename__ = "request_log"
    __table_args__ = (
        CheckConstraint("route IN ('large', 'small', 'cache')", name="route_known"),
        CheckConstraint(
            "status IN ('ok', 'error', 'cancelled', 'refused')", name="status_known"
        ),
        CheckConstraint("(route = 'cache') = cache_hit", name="cache_route_iff_hit"),
        CheckConstraint(
            "NOT cache_hit OR projected_cost_usd = 0", name="cache_hit_costs_zero"
        ),
        CheckConstraint(
            "input_tokens >= 0 AND cached_input_tokens >= 0 AND output_tokens >= 0",
            name="tokens_not_negative",
        ),
        CheckConstraint(
            "cached_input_tokens <= input_tokens", name="cached_within_input"
        ),
        Index("ix_request_log_tenant_created", "tenant_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    request_id: Mapped[uuid.UUID] = mapped_column(Uuid, unique=True)
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    # When the request arrived (not the insert time, which is later for a stream).
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    route: Mapped[str] = mapped_column(Text)
    cache_hit: Mapped[bool] = mapped_column(Boolean)
    stream: Mapped[bool] = mapped_column(Boolean)
    model: Mapped[str] = mapped_column(Text)
    stand_in_model: Mapped[str] = mapped_column(Text)
    price_profile: Mapped[str] = mapped_column(Text)
    input_tokens: Mapped[int] = mapped_column(Integer)
    cached_input_tokens: Mapped[int] = mapped_column(Integer)
    output_tokens: Mapped[int] = mapped_column(Integer)
    usage_estimated: Mapped[bool] = mapped_column(Boolean)
    projected_cost_usd: Mapped[Decimal] = mapped_column(COST_TYPE)
    latency_ms: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(Text)
    error_type: Mapped[str | None] = mapped_column(Text)
