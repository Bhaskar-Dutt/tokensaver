"""Signing secrets per tenant, and the live-account columns of the request log (add-live-account-context).

tenants: the signing secret, only encrypted (AES-256-GCM under CUSTOMER_SIGNING_KEY_ENCRYPTION_KEY),
its SHA-256 fingerprint and when it was issued. All nullable: a tenant has no secret until the CLI
creates one.

request_log: route `fixed` (answered or refused by the gateway with no provider call; always zero
tokens and zero cost), `account_outcome`, `account_sections`, `account_selection` and
`customer_hash` (a keyed hash, never the customer id). Rows written before this migration keep the
new columns empty.

The downgrade refuses while any `fixed` row exists rather than relabel it as a route it was not.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANTS = "tenants"
LOG = "request_log"

ROUTES_BEFORE = "route IN ('large', 'small', 'cache')"
ROUTES_AFTER = "route IN ('large', 'small', 'cache', 'fixed')"
FIXED_COSTS_ZERO = (
    "route <> 'fixed' OR (projected_cost_usd = 0 AND input_tokens = 0 "
    "AND output_tokens = 0 AND cached_input_tokens = 0 AND cache_write_input_tokens = 0)"
)
OUTCOMES = (
    "account_outcome IS NULL OR account_outcome IN "
    "('answered', 'signed_out', 'sign_in', 'not_found', 'no_records', 'unavailable')"
)
SELECTIONS = (
    "account_selection IS NULL OR account_selection IN "
    "('named_ids', 'keywords', 'fallback')"
)


def upgrade() -> None:
    op.add_column(
        TENANTS, sa.Column("signing_secret_ciphertext", sa.LargeBinary(), nullable=True)
    )
    op.add_column(
        TENANTS, sa.Column("signing_secret_fingerprint", sa.CHAR(64), nullable=True)
    )
    op.add_column(
        TENANTS,
        sa.Column(
            "signing_secret_rotated_at", sa.DateTime(timezone=True), nullable=True
        ),
    )

    op.add_column(LOG, sa.Column("account_outcome", sa.Text(), nullable=True))
    op.add_column(LOG, sa.Column("account_sections", sa.Text(), nullable=True))
    op.add_column(LOG, sa.Column("account_selection", sa.Text(), nullable=True))
    op.add_column(LOG, sa.Column("customer_hash", sa.CHAR(64), nullable=True))
    op.drop_constraint("route_known", LOG, type_="check")
    op.create_check_constraint("route_known", LOG, ROUTES_AFTER)
    op.create_check_constraint("fixed_costs_zero", LOG, FIXED_COSTS_ZERO)
    op.create_check_constraint("account_outcome_known", LOG, OUTCOMES)
    op.create_check_constraint("account_selection_known", LOG, SELECTIONS)


def downgrade() -> None:
    fixed = (
        op.get_bind()
        .execute(sa.text(f"SELECT count(*) FROM {LOG} WHERE route = 'fixed'"))
        .scalar_one()
    )
    if fixed:
        raise RuntimeError(
            f"cannot downgrade below 0007: request_log holds {fixed} row(s) with route "
            "'fixed', which revision 0006 does not allow. Archive or delete them first."
        )
    op.drop_constraint("account_selection_known", LOG, type_="check")
    op.drop_constraint("account_outcome_known", LOG, type_="check")
    op.drop_constraint("fixed_costs_zero", LOG, type_="check")
    op.drop_constraint("route_known", LOG, type_="check")
    op.create_check_constraint("route_known", LOG, ROUTES_BEFORE)
    op.drop_column(LOG, "customer_hash")
    op.drop_column(LOG, "account_selection")
    op.drop_column(LOG, "account_sections")
    op.drop_column(LOG, "account_outcome")

    op.drop_column(TENANTS, "signing_secret_rotated_at")
    op.drop_column(TENANTS, "signing_secret_fingerprint")
    op.drop_column(TENANTS, "signing_secret_ciphertext")
