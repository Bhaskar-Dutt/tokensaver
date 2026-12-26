"""The `request_log` table: one row per chat completion. It has no text column by design."""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Double,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Numeric,
    String,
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
            "input_tokens >= 0 AND cached_input_tokens >= 0 "
            "AND cache_write_input_tokens >= 0 AND output_tokens >= 0",
            name="tokens_not_negative",
        ),
        CheckConstraint(
            "cached_input_tokens + cache_write_input_tokens <= input_tokens",
            name="cache_within_input",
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
    # Projected Claude prompt cache (add-prompt-caching); before migration 0003 these held
    # Ollama's own cached-token counts and no write tokens.
    cached_input_tokens: Mapped[int] = mapped_column(Integer)
    cache_write_input_tokens: Mapped[int] = mapped_column(Integer, server_default="0")
    # SHA-256 of the stable prompt prefix; NULL when the request had none.
    prefix_hash: Mapped[str | None] = mapped_column(String(64))
    output_tokens: Mapped[int] = mapped_column(Integer)
    usage_estimated: Mapped[bool] = mapped_column(Boolean)
    projected_cost_usd: Mapped[Decimal] = mapped_column(COST_TYPE)
    latency_ms: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(Text)
    error_type: Mapped[str | None] = mapped_column(Text)
    # The live-data decision and its score (add-live-data-bypass, migration 0005). The score
    # is NULL when the decision failed safe; both are NULL in rows written before 0005.
    live_data: Mapped[bool | None] = mapped_column(Boolean)
    live_score: Mapped[float | None] = mapped_column(Double)
    # Why: `classified`, the rule that fired, or the fail-safe cause. Never the text or a matched identifier.
    live_reason: Mapped[str | None] = mapped_column(Text)
