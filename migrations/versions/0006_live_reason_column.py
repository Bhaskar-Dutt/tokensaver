"""Add request_log.live_reason (add-live-data-bypass).

Why the live-data decision came out as it did: `classified`, the rule that fired (`identifier`,
`non_english`) or the fail-safe cause. Nullable: rows written before this migration keep it empty.
It never holds message text or a matched identifier.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-20
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "request_log"


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("live_reason", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column(TABLE, "live_reason")
