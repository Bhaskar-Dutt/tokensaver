"""Create the request_log table.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "request_log",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("request_id", sa.Uuid(), nullable=False, unique=True),
        sa.Column(
            "tenant_id", sa.BigInteger(), sa.ForeignKey("tenants.id"), nullable=False
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("route", sa.Text(), nullable=False),
        sa.Column("cache_hit", sa.Boolean(), nullable=False),
        sa.Column("stream", sa.Boolean(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("stand_in_model", sa.Text(), nullable=False),
        sa.Column("price_profile", sa.Text(), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("cached_input_tokens", sa.Integer(), nullable=False),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column("usage_estimated", sa.Boolean(), nullable=False),
        sa.Column("projected_cost_usd", sa.Numeric(20, 12), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("error_type", sa.Text(), nullable=True),
        sa.CheckConstraint("route IN ('large', 'small', 'cache')", name="route_known"),
        sa.CheckConstraint(
            "status IN ('ok', 'error', 'cancelled', 'refused')", name="status_known"
        ),
        sa.CheckConstraint("(route = 'cache') = cache_hit", name="cache_route_iff_hit"),
        sa.CheckConstraint(
            "NOT cache_hit OR projected_cost_usd = 0", name="cache_hit_costs_zero"
        ),
        sa.CheckConstraint(
            "input_tokens >= 0 AND cached_input_tokens >= 0 AND output_tokens >= 0",
            name="tokens_not_negative",
        ),
        sa.CheckConstraint(
            "cached_input_tokens <= input_tokens", name="cached_within_input"
        ),
    )
    op.create_index(
        "ix_request_log_tenant_created", "request_log", ["tenant_id", "created_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_request_log_tenant_created", table_name="request_log")
    op.drop_table("request_log")
