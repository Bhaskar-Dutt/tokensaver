"""Add tenants.key_rotated_at: when the tenant's current API key was issued.

Every existing key was issued when its tenant was created (there was no rotation before this
migration), so existing rows get their created_at.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-18
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "tenants"


def upgrade() -> None:
    op.add_column(
        TABLE, sa.Column("key_rotated_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.execute(f"UPDATE {TABLE} SET key_rotated_at = created_at")
    op.alter_column(
        TABLE,
        "key_rotated_at",
        nullable=False,
        server_default=sa.func.now(),
    )


def downgrade() -> None:
    op.drop_column(TABLE, "key_rotated_at")
