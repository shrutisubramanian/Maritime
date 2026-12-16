"""one open listing payment per listing

A vendor may hold many historical listing-fee rows for one listing, but at most
ONE payment may be awaiting review at a time. The service already checked this
with a SELECT; two concurrent submissions could both pass that check and record
two open payments for the same placement.

This revision makes the database the authority: a partial unique index over
(listing_type, listing_id) for PENDING/SUBMITTED rows only. VERIFIED, REJECTED
and CANCELLED rows are outside the predicate, so a finished or rejected payment
never blocks the next placement and an expired listing can be renewed.

No existing row is modified. If a database already contains two open payments
for one listing (possible only through the race this closes), index creation
fails loudly rather than silently choosing one: an operator must resolve that
payment by hand. Nothing is deleted or rewritten here.

Revision ID: b7c1d2e3f4a5
Revises: a8b9c0d1e2f3
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b7c1d2e3f4a5"
down_revision: Union[str, Sequence[str], None] = "a8b9c0d1e2f3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

INDEX_NAME = "ux_listing_fees_open_listing"
_PREDICATE = sa.text("status IN ('PENDING', 'SUBMITTED')")


def upgrade() -> None:
    op.create_index(
        INDEX_NAME,
        "listing_fees",
        ["listing_type", "listing_id"],
        unique=True,
        sqlite_where=_PREDICATE,
        postgresql_where=_PREDICATE,
    )


def downgrade() -> None:
    op.drop_index(INDEX_NAME, table_name="listing_fees")
