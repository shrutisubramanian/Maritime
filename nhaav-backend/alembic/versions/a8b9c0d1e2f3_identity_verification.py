"""identity verification (independent supplier / service provider review)

One row set per COMPANY IDENTITY, so a decision on a company's supplier identity
can never be read as a decision on its provider identity.

Additive and non-destructive:

* ``identity_verifications`` — ONE verification request per row, pointing at
  exactly one ``company_identities`` row. Re-submitting adds a new row, so a
  rejected decision keeps its reason and reviewer forever. A partial unique index
  (``ux_identity_verifications_open``) allows at most one OPEN request
  (pending / under_review) per identity.
* ``identity_verification_documents`` — the explicit "this file is evidence for
  THIS request" link. The same file may be linked to both identities' requests,
  but only by an explicit act; nothing is shared or transferred automatically.

``profiles.verification_status`` is left exactly as it is: the legacy
single-company verdict keeps driving the existing onboarding gate and admin queue
until the later stages move those reads over.

LEGACY BACKFILL — deliberately narrow. A profile-level verdict is copied to an
identity ONLY when the identity is the one the account's ``users.role`` already
declares (the same deterministic rule Implementation 2A used), because that is
the only attribution the stored data supports:

    profile verified + role matches identity type -> approved request
    profile rejected + role matches identity type -> rejected request
                                                     (reason from profile_metadata)
    profile pending                                -> NOTHING (unresolved)
    role does not match the identity type          -> NOTHING (unresolved)

A verified profile never approves BOTH identities: the company's second identity
stays ``not_submitted`` and must be reviewed on its own. Ambiguous cases are left
unresolved rather than guessed, and the run reports its counts.

Reversal is exact for the SCHEMA (both tables and their indexes are dropped, and
nothing else is touched) and DESTRUCTIVE for DATA (every verification request,
decision, reason and document link is discarded; profiles, identities and
documents themselves survive). Back up a populated environment before
downgrading.

Revision ID: a8b9c0d1e2f3
Revises: e7f8a9b0c1d2
Create Date: 2026-12-05
"""
import json
import uuid
from datetime import datetime
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'a8b9c0d1e2f3'
down_revision: Union[str, Sequence[str], None] = 'e7f8a9b0c1d2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_OPEN_PREDICATE = sa.text("status IN ('pending', 'under_review')")


def _as_value(value):
    """A plain value, whether the driver returned an enum member or a string."""
    return getattr(value, "value", value)


def _timestamp(value):
    """A DB-portable timestamp: SQLite needs text, PostgreSQL accepts text too."""
    if value is None:
        return datetime.utcnow().isoformat(sep=" ")
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    return str(value)


def _metadata(value) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def backfill_legacy_profile_verification(bind) -> dict[str, int]:
    """Copy a legacy profile verdict onto its ONE reliably-known identity.

    Never invents a second identity's verification: anything the stored data
    cannot attribute unambiguously stays ``not_submitted``.
    """
    rows = bind.execute(
        sa.text(
            "SELECT ci.id AS identity_id, ci.identity_type AS identity_type, "
            "       p.verification_status AS verification_status, "
            "       u.role AS role, p.profile_metadata AS metadata, "
            "       p.updated_at AS updated_at "
            "FROM company_identities ci "
            "JOIN profiles p ON p.id = ci.profile_id "
            "LEFT JOIN users u ON u.id = p.user_id"
        )
    ).fetchall()

    already = {
        str(row[0]).replace("-", "").lower()
        for row in bind.execute(
            sa.text("SELECT company_identity_id FROM identity_verifications")
        ).fetchall()
    }

    created_approved = 0
    created_rejected = 0
    skipped_existing = 0
    unresolved = 0

    for identity_id, identity_type, verification_status, role, metadata, updated_at in rows:
        key = str(identity_id).replace("-", "").lower()
        if key in already:
            skipped_existing += 1
            continue

        identity_value = _as_value(identity_type)
        role_value = _as_value(role)
        status_value = _as_value(verification_status)

        # Only the identity the account's role already declares can be
        # attributed a profile-level verdict.
        if role_value != identity_value:
            unresolved += 1
            continue

        if status_value == "verified":
            new_status = "approved"
            reason = None
        elif status_value == "rejected":
            new_status = "rejected"
            reason = _metadata(metadata).get("verification_reason") or None
        else:
            # pending / anything else: the profile tells us nothing about what
            # this identity submitted, so no request is fabricated.
            unresolved += 1
            continue

        when = _timestamp(updated_at)
        notes = (
            "Backfilled from profiles.verification_status = "
            f"'{status_value}' (legacy single-company verification, "
            "attributed by users.role)."
        )
        bind.execute(
            sa.text(
                "INSERT INTO identity_verifications "
                "(id, company_identity_id, status, submitted_at, reviewed_at, "
                " reviewed_by, rejection_reason, review_notes) "
                "VALUES (:id, :identity_id, :status, :submitted_at, :reviewed_at, "
                " NULL, :reason, :notes)"
            ),
            {
                "id": uuid.uuid4().hex,
                "identity_id": key,
                "status": new_status,
                "submitted_at": when,
                "reviewed_at": when,
                "reason": reason,
                "notes": notes,
            },
        )
        already.add(key)
        if new_status == "approved":
            created_approved += 1
        else:
            created_rejected += 1

    return {
        "created_approved": created_approved,
        "created_rejected": created_rejected,
        "skipped_existing": skipped_existing,
        "unresolved": unresolved,
    }


def upgrade() -> None:
    op.create_table(
        'identity_verifications',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('company_identity_id', sa.Uuid(), nullable=False),
        sa.Column('status', sa.String(length=30), nullable=False,
                  server_default='pending'),
        sa.Column('submitted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('reviewed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('reviewed_by', sa.Uuid(), nullable=True),
        sa.Column('rejection_reason', sa.Text(), nullable=True),
        sa.Column('review_notes', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        # Database-level rejection of an unknown verification state, in parity
        # with the CheckConstraint on app.models.IdentityVerification.
        sa.CheckConstraint(
            "status IN ('not_submitted', 'pending', 'under_review', "
            "'approved', 'rejected', 'resubmission_required')",
            name='status',
        ),
        sa.ForeignKeyConstraint(['company_identity_id'], ['company_identities.id'],
                                ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['reviewed_by'], ['users.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_identity_verifications_id', 'identity_verifications', ['id'])
    op.create_index('ix_identity_verifications_company_identity_id',
                    'identity_verifications', ['company_identity_id'])
    op.create_index('ix_identity_verifications_status',
                    'identity_verifications', ['status'])
    op.create_index('ix_identity_verifications_reviewed_by',
                    'identity_verifications', ['reviewed_by'])
    op.create_index('ix_identity_verifications_identity_submitted',
                    'identity_verifications', ['company_identity_id', 'submitted_at'])
    # At most ONE open request per identity; decided rows stay out of the index
    # so the history can keep growing.
    op.create_index(
        'ux_identity_verifications_open',
        'identity_verifications',
        ['company_identity_id'],
        unique=True,
        sqlite_where=_OPEN_PREDICATE,
        postgresql_where=_OPEN_PREDICATE,
    )

    op.create_table(
        'identity_verification_documents',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('verification_id', sa.Uuid(), nullable=False),
        sa.Column('document_id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.ForeignKeyConstraint(['verification_id'], ['identity_verifications.id'],
                                ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['document_id'], ['documents.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('verification_id', 'document_id',
                            name='ux_identity_verification_documents_link'),
    )
    op.create_index('ix_identity_verification_documents_id',
                    'identity_verification_documents', ['id'])
    op.create_index('ix_identity_verification_documents_verification_id',
                    'identity_verification_documents', ['verification_id'])
    op.create_index('ix_identity_verification_documents_document_id',
                    'identity_verification_documents', ['document_id'])

    backfill_legacy_profile_verification(op.get_bind())


def downgrade() -> None:
    op.drop_index('ix_identity_verification_documents_document_id',
                  table_name='identity_verification_documents')
    op.drop_index('ix_identity_verification_documents_verification_id',
                  table_name='identity_verification_documents')
    op.drop_index('ix_identity_verification_documents_id',
                  table_name='identity_verification_documents')
    op.drop_table('identity_verification_documents')

    op.drop_index('ux_identity_verifications_open', table_name='identity_verifications')
    op.drop_index('ix_identity_verifications_identity_submitted',
                  table_name='identity_verifications')
    op.drop_index('ix_identity_verifications_reviewed_by',
                  table_name='identity_verifications')
    op.drop_index('ix_identity_verifications_status',
                  table_name='identity_verifications')
    op.drop_index('ix_identity_verifications_company_identity_id',
                  table_name='identity_verifications')
    op.drop_index('ix_identity_verifications_id', table_name='identity_verifications')
    op.drop_table('identity_verifications')
