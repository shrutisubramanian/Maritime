"""Repair the "one ACTIVE pass" partial unique indexes

Revision ID: f1a2b3c4d5e6
Revises: b1c9d2e3f4a5
Create Date: 2026-12-01

The two partial unique indexes that enforce "at most one ACTIVE access pass per
account" were created with the predicate ``status = 'ACTIVE'``. The column is a
``SQLEnum(native_enum=False)`` and therefore stores the enum NAME, which is
lowercase ('active'), so the predicate matched no row and the indexes enforced
nothing. Under concurrent logins an account could hold two ACTIVE passes at
once — two passes burned for one session.

This migration:

1. resolves any duplicate ACTIVE rows that already exist (keeping the session
   with the latest expiry and consuming the rest) so the index can be built;
2. drops and recreates both indexes with the predicate that matches the stored
   value, ``status = 'active'``.

The service layer also refuses to claim a pass while an ACTIVE row exists, so a
database that has not run this migration yet still cannot double-allocate on
SQLite (writers serialise); this migration restores enforcement on PostgreSQL.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f1a2b3c4d5e6"
down_revision: Union[str, Sequence[str], None] = "b1c9d2e3f4a5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


#: Matches the value SQLAlchemy actually stores for AccessTokenStatus.active.
_ACTIVE_STORED = "status = 'active'"
#: The predicate the indexes were originally (incorrectly) created with.
_ACTIVE_LEGACY = "status = 'ACTIVE'"


def _drop(name: str) -> None:
    op.execute(sa.text(f"DROP INDEX IF EXISTS {name}"))


def _create(name: str, column: str, predicate: str) -> None:
    op.create_index(
        name,
        "access_tokens",
        [column],
        unique=True,
        sqlite_where=sa.text(predicate),
        postgresql_where=sa.text(predicate),
    )


def upgrade() -> None:
    # 1. One ACTIVE row per account before the constraint exists.
    op.execute(
        sa.text(
            """
            UPDATE access_tokens
               SET status = 'consumed',
                   consumed_at = CURRENT_TIMESTAMP
             WHERE id IN (
                   SELECT id FROM (
                       SELECT id,
                              ROW_NUMBER() OVER (
                                  PARTITION BY owner_user_id
                                  ORDER BY expires_at DESC, activated_at DESC
                              ) AS rank
                         FROM access_tokens
                        WHERE status = 'active'
                          AND owner_user_id IS NOT NULL
                   ) ranked
                    WHERE ranked.rank > 1
             )
            """
        )
    )

    # 2. Rebuild both indexes against the stored representation.
    _drop("uq_access_tokens_active_per_owner")
    _drop("uq_access_tokens_active_per_user")
    _create("uq_access_tokens_active_per_owner", "owner_user_id", _ACTIVE_STORED)
    _create("uq_access_tokens_active_per_user", "current_user_id", _ACTIVE_STORED)


def downgrade() -> None:
    _drop("uq_access_tokens_active_per_owner")
    _drop("uq_access_tokens_active_per_user")
    _create("uq_access_tokens_active_per_owner", "owner_user_id", _ACTIVE_LEGACY)
    _create("uq_access_tokens_active_per_user", "current_user_id", _ACTIVE_LEGACY)
