"""Company identities — read, and AUTHORIZE, without trusting a client id.

``users.role`` answers "which marketplace was this account opened for?". It does
not answer "which identities does this company hold?", and after the dual-identity
foundation it must not be used for that: a provider account may also be a
supplier.

Everything here derives the company from the AUTHENTICATED user's own profile and
never from a body/query parameter, so one company can never reach another's
identity, and a caller can never claim an identity the database does not record.

Wiring note: no endpoint uses these yet. Later stages call ``require`` (or
``get_owned``) at the top of identity-specific routes; this module deliberately
adds no global "active identity" switch, which would silently change what every
existing role-based endpoint authorizes.
"""
import uuid
from typing import Optional

from fastapi import HTTPException, status as http_status
from sqlalchemy.orm import Session

from app.models.company_identity import CompanyIdentity
from app.models.profile import Profile
from app.models.user import User
from app.models.vendor_category import VendorType


class CompanyIdentityService:
    # ------------------------------------------------------------- lookups
    @staticmethod
    def profile_for_user(db: Session, user: User) -> Optional[Profile]:
        """The company profile of this account (one per user, by constraint)."""
        return db.query(Profile).filter(Profile.user_id == user.id).first()

    @staticmethod
    def identities(db: Session, profile_id: uuid.UUID) -> list[CompanyIdentity]:
        """Every identity the company holds, oldest first (deterministic)."""
        return (
            db.query(CompanyIdentity)
            .filter(CompanyIdentity.profile_id == profile_id)
            .order_by(CompanyIdentity.created_at, CompanyIdentity.id)
            .all()
        )

    @staticmethod
    def get(
        db: Session, profile_id: uuid.UUID, identity_type: VendorType
    ) -> Optional[CompanyIdentity]:
        return (
            db.query(CompanyIdentity)
            .filter(
                CompanyIdentity.profile_id == profile_id,
                CompanyIdentity.identity_type == identity_type,
            )
            .first()
        )

    @staticmethod
    def has(db: Session, profile_id: uuid.UUID, identity_type: VendorType) -> bool:
        return (
            db.query(CompanyIdentity.id)
            .filter(
                CompanyIdentity.profile_id == profile_id,
                CompanyIdentity.identity_type == identity_type,
            )
            .first()
            is not None
        )

    @staticmethod
    def identities_for_user(db: Session, user: User) -> list[CompanyIdentity]:
        profile = CompanyIdentityService.profile_for_user(db, user)
        if profile is None:
            return []
        return CompanyIdentityService.identities(db, profile.id)

    # ------------------------------------------------------- authorization
    @staticmethod
    def require(
        db: Session, user: User, identity_type: VendorType
    ) -> CompanyIdentity:
        """The caller's own identity of this type, or 403.

        A company that does not hold the identity gets ``403`` — never a 404, so
        the response cannot be used to probe which identities other companies
        hold.
        """
        profile = CompanyIdentityService.profile_for_user(db, user)
        identity = (
            None
            if profile is None
            else CompanyIdentityService.get(db, profile.id, identity_type)
        )
        if identity is None:
            raise HTTPException(
                status_code=http_status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "identity_not_held",
                    "message": (
                        f"This company does not have a {identity_type.value} identity."
                    ),
                },
            )
        return identity

    @staticmethod
    def get_owned(
        db: Session, user: User, identity_id: uuid.UUID
    ) -> CompanyIdentity:
        """Fetch an identity BY ID, scoped to the caller's own company.

        The lookup is constrained on the caller's profile, so an unrelated
        company's identity id resolves to nothing. ``404`` (not ``403``) keeps
        the existence of another company's identity unobservable.
        """
        profile = CompanyIdentityService.profile_for_user(db, user)
        identity = (
            None
            if profile is None
            else db.query(CompanyIdentity)
            .filter(
                CompanyIdentity.id == identity_id,
                CompanyIdentity.profile_id == profile.id,
            )
            .first()
        )
        if identity is None:
            raise HTTPException(
                status_code=http_status.HTTP_404_NOT_FOUND,
                detail="Identity not found",
            )
        return identity
