"""Add prompt-cache columns to request_log: prefix_hash and cache_write_input_tokens.

Rows written before this migration keep their values: cache_write_input_tokens 0, no prefix
hash, and cached_input_tokens as Ollama reported them (not the projected Claude cache).

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-18
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "request_log"


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("prefix_hash", sa.String(64), nullable=True))
    op.add_column(
        TABLE,
        sa.Column(
            "cache_write_input_tokens",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.drop_constraint("tokens_not_negative", TABLE, type_="check")
    op.create_check_constraint(
        "tokens_not_negative",
        TABLE,
        "input_tokens >= 0 AND cached_input_tokens >= 0 "
        "AND cache_write_input_tokens >= 0 AND output_tokens >= 0",
    )
    op.drop_constraint("cached_within_input", TABLE, type_="check")
    op.create_check_constraint(
        "cache_within_input",
        TABLE,
        "cached_input_tokens + cache_write_input_tokens <= input_tokens",
    )


def downgrade() -> None:
    op.drop_constraint("cache_within_input", TABLE, type_="check")
    op.create_check_constraint(
        "cached_within_input", TABLE, "cached_input_tokens <= input_tokens"
    )
    op.drop_constraint("tokens_not_negative", TABLE, type_="check")
    op.create_check_constraint(
        "tokens_not_negative",
        TABLE,
        "input_tokens >= 0 AND cached_input_tokens >= 0 AND output_tokens >= 0",
    )
    op.drop_column(TABLE, "cache_write_input_tokens")
    op.drop_column(TABLE, "prefix_hash")
