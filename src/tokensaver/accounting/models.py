"""The `request_log` table: one row per chat completion. It has no text column by design."""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CHAR,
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
        CheckConstraint(
            "route IN ('large', 'small', 'cache', 'fixed')", name="route_known"
        ),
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
        # A fixed answer or refusal never called a provider: no tokens, no cost (migration 0007).
        CheckConstraint(
            "route <> 'fixed' OR (projected_cost_usd = 0 AND input_tokens = 0 "
            "AND output_tokens = 0 AND cached_input_tokens = 0 "
            "AND cache_write_input_tokens = 0)",
            name="fixed_costs_zero",
        ),
        CheckConstraint(
            "account_outcome IS NULL OR account_outcome IN "
            "('answered', 'signed_out', 'sign_in', 'not_found', 'no_records', 'unavailable')",
            name="account_outcome_known",
        ),
        CheckConstraint(
            "account_selection IS NULL OR account_selection IN "
            "('named_ids', 'keywords', 'fallback')",
            name="account_selection_known",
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
    # Live account context (add-live-account-context, migration 0007); all empty for static
    # requests and for rows written before 0007. Never a customer id or any account data.
    account_outcome: Mapped[str | None] = mapped_column(Text)
    # The record kinds sent, in the order orders,refunds,invoices, and the rule that chose them.
    account_sections: Mapped[str | None] = mapped_column(Text)
    account_selection: Mapped[str | None] = mapped_column(Text)
    # HMAC-SHA256 of "<tenant id>:<customer id>" under CUSTOMER_ID_HASH_SALT.
    customer_hash: Mapped[str | None] = mapped_column(CHAR(64))
