"""A company's marketplace identities.

One USER account owns one PROFILE (the company). That company can trade as a
SUPPLIER, a SERVICE PROVIDER, or both — two independent business lines under one
account and one company profile:

    User (1) -> Profile (1) -> CompanyIdentity (1..2)

``users.role`` stays the account's HOME identity (which marketplace the account
was opened for) and keeps driving the existing role-based guards. It is NOT the
source of truth for which identities a company POSSESSES: this table is. A
provider account that also supplies gains a second ``CompanyIdentity`` row, and
nothing here reads ``users.role`` to decide what a company may do.

Each row carries its own lifecycle ``status``, so one identity can be pending,
suspended or inactive while the other keeps trading. Verification, documents,
visibility and paid entitlements are intended to hang off this row in later
steps; this module grants none of them and changes no existing behaviour.

Uniqueness is per company: at most one identity of each type per profile.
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
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.vendor_category import VendorType


class IdentityStatus(str, enum.Enum):
    """Lifecycle of ONE identity. Independent of the company's other identity.

    ``pending``  created, not yet enabled for marketplace activity
    ``active``   operating
    ``suspended`` stopped by an administrator (kept, not deleted)
    ``inactive`` switched off — by the company or by an admin

    Member names equal values so persisted state is unambiguous.
    """

    pending = "pending"
    active = "active"
    suspended = "suspended"
    inactive = "inactive"


class IdentityOrigin(str, enum.Enum):
    """How the row came to exist, so backfilled data is always identifiable.

    ``backfill_user_role`` is written only by the migration that gave existing
    vendor companies the home identity their account already declared.
    """

    self_service = "self_service"
    admin = "admin"
    backfill_user_role = "backfill_user_role"


class CompanyIdentity(Base):
    __tablename__ = "company_identities"
    __table_args__ = (
        # The Python enums are not enough: `native_enum=False` persists plain
        # VARCHAR and no longer emits a CHECK by itself, and a direct SQL write
        # bypasses Python entirely. These three constraints make the database
        # itself reject any value outside the declared members, so an invalid
        # identity_type/status/origin can never be stored by any writer.
        #
        # Names are the SHORT form: Base's naming convention expands them to
        # ck_company_identities_<name>, which is the name the migration emits.
        CheckConstraint(
            "identity_type IN ('supplier', 'provider')",
            name="identity_type",
        ),
        CheckConstraint(
            "status IN ('pending', 'active', 'suspended', 'inactive')",
            name="status",
        ),
        CheckConstraint(
            "origin IN ('self_service', 'admin', 'backfill_user_role')",
            name="origin",
        ),
        # One identity of each type per company: a company may hold BOTH types,
        # but never two rows of the same type.
        UniqueConstraint(
            "profile_id",
            "identity_type",
            name="ux_company_identities_profile_type",
        ),
        Index("ix_company_identities_profile_id", "profile_id"),
        # Marketplace queries ask "which companies are service providers?" and
        # later "which of those are active?".
        Index("ix_company_identities_type_status", "identity_type", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4, index=True)

    # The COMPANY this identity belongs to. Deleting the company profile removes
    # its identities; an identity can never outlive (or be shared across)
    # companies.
    profile_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("profiles.id", ondelete="CASCADE"), nullable=False
    )

    identity_type: Mapped[VendorType] = mapped_column(
        SQLEnum(VendorType, native_enum=False, length=20), nullable=False, index=True
    )

    status: Mapped[IdentityStatus] = mapped_column(
        SQLEnum(IdentityStatus, native_enum=False, length=20),
        nullable=False,
        default=IdentityStatus.pending,
        server_default=IdentityStatus.pending.value,
        index=True,
    )

    origin: Mapped[IdentityOrigin] = mapped_column(
        SQLEnum(IdentityOrigin, native_enum=False, length=32),
        nullable=False,
        default=IdentityOrigin.self_service,
        server_default=IdentityOrigin.self_service.value,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    profile: Mapped["Profile"] = relationship("Profile", foreign_keys=[profile_id])

    # One trail per identity, newest row = current request. Each identity has its
    # OWN rows: a decision on this identity can never be read as a decision on
    # the company's other identity.
    verifications: Mapped[list["IdentityVerification"]] = relationship(
        "IdentityVerification",
        back_populates="company_identity",
        cascade="all, delete-orphan",
        order_by="IdentityVerification.submitted_at",
    )

    def __repr__(self) -> str:
        return (
            f"<CompanyIdentity(profile={self.profile_id}, "
            f"type={self.identity_type.value}, status={self.status.value})>"
        )
