"""Add request_log.live_data and request_log.live_score (add-live-data-bypass).

The live-data decision and its score. Both are nullable: rows written before this migration
keep them empty, and the score is empty when the decision failed safe. No text is stored.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "request_log"


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("live_data", sa.Boolean(), nullable=True))
    op.add_column(TABLE, sa.Column("live_score", sa.Double(), nullable=True))


def downgrade() -> None:
    op.drop_column(TABLE, "live_score")
    op.drop_column(TABLE, "live_data")
