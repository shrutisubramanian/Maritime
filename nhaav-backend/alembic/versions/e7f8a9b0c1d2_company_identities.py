"""company identities (dual-identity foundation)

One USER account -> one PROFILE (company) -> up to two COMPANY IDENTITIES, so a
company can trade as a supplier, a service provider, or both under one account.

Additive and non-destructive:

* ``company_identities`` is a NEW table. No existing table, column, constraint or
  row is altered, and ``users.role`` / ``profiles.user_id`` keep their current
  meaning and constraints.
* A backfill gives every EXISTING vendor company the identity its account
  already declares, inferred ONLY from ``users.role``:

      role 'supplier' -> supplier identity
      role 'provider' -> provider identity
      role 'client' / 'admin' / unknown -> NOTHING (left unresolved)

  Only the account's home identity is created. A company that also trades in the
  other marketplace is deliberately NOT inferred from its listings: a second
  identity is activated explicitly later, never guessed here. Guessing would put
  a company into a marketplace it never joined.
* Backfilled rows are labelled ``origin='backfill_user_role'`` and
  ``status='active'`` (the company is already operating that identity today).
* The backfill is idempotent: it skips (profile, type) pairs that already exist,
  and the unique constraint ``ux_company_identities_profile_type`` is the
  database-level backstop.

Reversal is exact for the SCHEMA: ``downgrade`` drops the table and its indexes and
nothing else was altered, so users, profiles and every other table are untouched.

Reversal is DESTRUCTIVE for DATA: dropping the table discards every identity row,
including identities a company activated itself (``origin='self_service'``) and any
status set afterwards (``suspended`` / ``inactive``). Downgrading and upgrading
again restores only what the role-based backfill can re-derive, so a self-service
second identity, and any suspension, is gone for good. Back up a populated
environment before downgrading.

Revision ID: e7f8a9b0c1d2
Revises: f2b3c4d5e6a7
Create Date: 2026-12-05
"""
import uuid
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'e7f8a9b0c1d2'
down_revision: Union[str, Sequence[str], None] = 'f2b3c4d5e6a7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


#: The ONLY deterministic mapping from an existing account to an identity.
#: Everything absent from this map is left unresolved rather than guessed.
_ROLE_TO_IDENTITY = {
    "supplier": "supplier",
    "provider": "provider",
}


def _id_key(value) -> str:
    """One canonical text form for a UUID, across SQLite (str) and PG (uuid)."""
    if isinstance(value, uuid.UUID):
        return value.hex
    return str(value).replace("-", "").lower()


def backfill_deterministic_identities(bind) -> dict[str, int]:
    """Give existing vendor companies the identity their account declares.

    Returns counts so a caller (or a test) can prove the run is idempotent and
    that unresolved companies were skipped rather than guessed at.
    """
    rows = bind.execute(
        sa.text(
            "SELECT p.id AS profile_id, u.role AS role "
            "FROM profiles p LEFT JOIN users u ON u.id = p.user_id"
        )
    ).fetchall()

    existing = {
        (_id_key(row[0]), str(row[1]))
        for row in bind.execute(
            sa.text("SELECT profile_id, identity_type FROM company_identities")
        ).fetchall()
    }

    created = 0
    skipped_existing = 0
    unresolved = 0

    for profile_id, role in rows:
        # A native PG enum may hand back the member instead of its value.
        role_value = getattr(role, "value", role)
        identity_type = _ROLE_TO_IDENTITY.get(role_value)
        if identity_type is None:
            # client / admin / missing user / anything unrecognised: no row is
            # invented. This company stays as it is.
            unresolved += 1
            continue

        key = (_id_key(profile_id), identity_type)
        if key in existing:
            skipped_existing += 1
            continue

        bind.execute(
            sa.text(
                "INSERT INTO company_identities "
                "(id, profile_id, identity_type, status, origin) "
                "VALUES (:id, :profile_id, :identity_type, :status, :origin)"
            ),
            {
                # Plain hex is accepted by a PG uuid column and matches the form
                # SQLAlchemy stores on SQLite, so rows read back identically.
                "id": uuid.uuid4().hex,
                "profile_id": _id_key(profile_id),
                "identity_type": identity_type,
                "status": "active",
                "origin": "backfill_user_role",
            },
        )
        existing.add(key)
        created += 1

    return {
        "created": created,
        "skipped_existing": skipped_existing,
        "unresolved": unresolved,
    }


def upgrade() -> None:
    op.create_table(
        'company_identities',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('profile_id', sa.Uuid(), nullable=False),
        sa.Column('identity_type', sa.String(length=20), nullable=False),
        sa.Column('status', sa.String(length=20), nullable=False,
                  server_default='pending'),
        sa.Column('origin', sa.String(length=32), nullable=False,
                  server_default='self_service'),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        # Database-level rejection of values outside the declared members, in
        # exact parity with the CheckConstraints on app.models.CompanyIdentity.
        # `native_enum=False` stores VARCHAR and emits no CHECK of its own, and a
        # raw SQL write bypasses the Python enums, so these are load-bearing.
        # Short names: Alembic applies Base's naming convention here too, so
        # these become ck_company_identities_identity_type/_status/_origin —
        # identical to the model. Passing the long form would double the prefix.
        sa.CheckConstraint(
            "identity_type IN ('supplier', 'provider')",
            name='identity_type',
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'active', 'suspended', 'inactive')",
            name='status',
        ),
        sa.CheckConstraint(
            "origin IN ('self_service', 'admin', 'backfill_user_role')",
            name='origin',
        ),
        sa.ForeignKeyConstraint(['profile_id'], ['profiles.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('profile_id', 'identity_type',
                            name='ux_company_identities_profile_type'),
    )
    op.create_index('ix_company_identities_id', 'company_identities', ['id'])
    op.create_index('ix_company_identities_profile_id', 'company_identities',
                    ['profile_id'])
    op.create_index('ix_company_identities_identity_type', 'company_identities',
                    ['identity_type'])
    op.create_index('ix_company_identities_status', 'company_identities', ['status'])
    op.create_index('ix_company_identities_type_status', 'company_identities',
                    ['identity_type', 'status'])

    backfill_deterministic_identities(op.get_bind())


def downgrade() -> None:
    op.drop_index('ix_company_identities_type_status', table_name='company_identities')
    op.drop_index('ix_company_identities_status', table_name='company_identities')
    op.drop_index('ix_company_identities_identity_type', table_name='company_identities')
    op.drop_index('ix_company_identities_profile_id', table_name='company_identities')
    op.drop_index('ix_company_identities_id', table_name='company_identities')
    op.drop_table('company_identities')
