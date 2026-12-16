"""Identity-specific verification: a separate trail for each COMPANY IDENTITY.

Implementation 2A gave a company two independent identities (supplier, provider)
under ONE account and ONE profile. Verification has to follow that split: an
approved supplier identity must not verify the provider identity, and rejecting
one must leave the other exactly as it was.

This module is that per-identity trail. It is NOT a second identity table: it
carries only review state, and points at a ``CompanyIdentity`` for everything
about the company itself.

    CompanyIdentity (1) -> IdentityVerification (many)

Each row is ONE verification request. Submitting again after a rejection adds a
NEW row rather than rewriting the old one, so a rejected decision keeps its
reason, its reviewer and its timestamps forever — history is the row set, and the
current state is the newest row. A partial unique index allows at most one OPEN
request (``pending`` / ``under_review``) per identity, so two simultaneous
submissions cannot both be reviewed.

Verification state and identity lifecycle are deliberately separate:
``CompanyIdentity.status`` (pending/active/suspended/inactive) says whether the
identity is running; ``IdentityVerificationState`` says whether it has passed
review. Approval here NEVER sets ``CompanyIdentity.status`` and never touches the
other identity — marketplace eligibility is a later stage.
"""

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum as SQLEnum,
    ForeignKey,
    Index,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class IdentityVerificationState(str, enum.Enum):
    """Where one identity's verification stands.

    ``not_submitted``        no request exists (the default for a new identity;
                             also what an identity with no rows reports)
    ``pending``              submitted, waiting for a reviewer
    ``under_review``         a reviewer has picked it up
    ``approved``             this identity passed
    ``rejected``             this identity failed; the reason is kept
    ``resubmission_required`` the reviewer wants more evidence (not a rejection)
    """

    not_submitted = "not_submitted"
    pending = "pending"
    under_review = "under_review"
    approved = "approved"
    rejected = "rejected"
    resubmission_required = "resubmission_required"


#: States that still expect an admin decision. One at most per identity.
OPEN_STATES = (
    IdentityVerificationState.pending,
    IdentityVerificationState.under_review,
)

#: The SQL form of :data:`OPEN_STATES`, used by the partial unique index.
_OPEN_PREDICATE = "status IN ('pending', 'under_review')"


class IdentityVerification(Base):
    __tablename__ = "identity_verifications"
    __table_args__ = (
        # A status outside the lifecycle can never be stored, by any writer.
        CheckConstraint(
            "status IN ('not_submitted', 'pending', 'under_review', "
            "'approved', 'rejected', 'resubmission_required')",
            name="status",
        ),
        # ONE open request per identity. Decided rows (approved / rejected /
        # resubmission_required / not_submitted) are outside the index, so the
        # history keeps growing while the queue stays unambiguous.
        Index(
            "ux_identity_verifications_open",
            "company_identity_id",
            unique=True,
            sqlite_where=text(_OPEN_PREDICATE),
            postgresql_where=text(_OPEN_PREDICATE),
        ),
        # The admin queue and the account's history both read newest-first per
        # identity.
        Index(
            "ix_identity_verifications_identity_submitted",
            "company_identity_id",
            "submitted_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4, index=True)

    # The ONE identity this request is about. Deleting the identity removes its
    # verification trail; a request can never move to another identity.
    company_identity_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("company_identities.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    status: Mapped[IdentityVerificationState] = mapped_column(
        SQLEnum(IdentityVerificationState, native_enum=False, length=30),
        nullable=False,
        default=IdentityVerificationState.pending,
        server_default=IdentityVerificationState.pending.value,
        index=True,
    )

    submitted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )

    # The account-facing reason. Kept on the row (not overwritten by a later
    # resubmission, which is a NEW row) so history stays truthful.
    rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Internal notes for the next reviewer. Never shown to the account.
    review_notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    company_identity: Mapped["CompanyIdentity"] = relationship(
        "CompanyIdentity", back_populates="verifications", foreign_keys=[company_identity_id]
    )
    document_links: Mapped[list["IdentityVerificationDocument"]] = relationship(
        "IdentityVerificationDocument",
        back_populates="verification",
        cascade="all, delete-orphan",
        order_by="IdentityVerificationDocument.created_at",
    )

    @property
    def documents(self) -> list["Document"]:
        """The evidence explicitly attached to THIS request, in link order."""
        return [link.document for link in self.document_links if link.document]

    @property
    def is_open(self) -> bool:
        return self.status in OPEN_STATES

    def __repr__(self) -> str:
        return (
            f"<IdentityVerification(identity={self.company_identity_id}, "
            f"status={self.status.value})>"
        )


class IdentityVerificationDocument(Base):
    """Explicit link: "this uploaded file is evidence for THIS request".

    A link is created only when the account asks for it during a submission for a
    specific identity. The same file may be attached to both identities' requests
    (two links) but that is always a deliberate act, never automatic — and each
    request's evidence set, decision and reason stay its own.
    """

    __tablename__ = "identity_verification_documents"
    __table_args__ = (
        UniqueConstraint(
            "verification_id",
            "document_id",
            name="ux_identity_verification_documents_link",
        ),
        Index("ix_identity_verification_documents_verification_id", "verification_id"),
        Index("ix_identity_verification_documents_document_id", "document_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4, index=True)
    verification_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("identity_verifications.id", ondelete="CASCADE"), nullable=False
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    verification: Mapped["IdentityVerification"] = relationship(
        "IdentityVerification", back_populates="document_links"
    )
    document: Mapped["Document"] = relationship("Document", foreign_keys=[document_id])

    def __repr__(self) -> str:
        return f"<IdentityVerificationDocument(v={self.verification_id}, d={self.document_id})>"
