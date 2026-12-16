"""Onboarding gate — what an account must complete before the marketplace opens.

Product rule: a freshly verified account is confined to its **profile**, its
**verification documents** and the **subscription/payment** screens. Openness
then depends on the ROLE:

  * EVERY account needs a verified email and an admin APPROVED verification
    (``profiles.verification_status == verified``).
  * A CLIENT additionally needs a PAID platform fee — an active subscription,
    which only exists once an admin verifies the bank transfer. This mirrors the
    admin rule in ``admin_verification._approval_blockers``: a client is
    approved only when paperwork AND payment are both in, because that single
    approval issues the passes the payment bought.

Clients walk the flow in this order: register -> fill in the profile and upload
documents -> pay the platform fee -> admin verifies payment and profile ->
account opens.

VENDORS (suppliers and service providers) hold NO passes and have NO session
time limit, so they are not payment-gated here. What they pay for is how long
their LISTING is showcased on the marketplace — ₹1,000 for a month, ₹10,000 for
a year — and that placement is verified in the listing-fee queue (see
``ListingFeeService``), not through a subscription.

``subscription_active`` is reported for every account so the billing screens
can render it.

Enforcement is twofold (see the frontend guard too):

  * :func:`require_marketplace_access` — a FastAPI dependency that refuses the
    marketplace APIs with **403** for a locked account, so a direct API call is
    blocked just like the UI;
  * the frontend mirrors the same rule and redirects locked accounts back to
    ``/profile``.

Admins are exempt: they operate the review/approval surfaces and do not need a
subscription of their own.
"""
from datetime import datetime
from typing import Optional

from fastapi import Depends, HTTPException, status as http_status
from sqlalchemy.orm import Session

from app.database import get_db
from app.middleware.auth_guard import get_current_user
from app.models.document import Document
from app.models.listing_fee import ListingFee, ListingFeeStatus
from app.models.payment import Payment, PaymentStatus
from app.models.profile import Profile, VerificationStatus
from app.models.service import Service, ServiceListingStatus
from app.models.subscription import Subscription, SubscriptionStatus
from app.models.supply_listing import SupplyListing, SupplyListingStatus
from app.models.user import User, UserRole


class OnboardingService:
    #: The single frontend route a locked account is confined to.
    LOCKED_HOME = "/profile"

    # ------------------------------------------------------------- primitives
    @staticmethod
    def documents_count(db: Session, user: User) -> int:
        return db.query(Document).filter(Document.user_id == user.id).count()

    @staticmethod
    def verification_status(db: Session, user: User) -> Optional[VerificationStatus]:
        profile = db.query(Profile).filter(Profile.user_id == user.id).first()
        return profile.verification_status if profile is not None else None

    @staticmethod
    def requires_payment(user: User) -> bool:
        """Clients buy a platform subscription; vendors pay per listing instead.

        Suppliers and service providers have no usage passes and no session
        time limit: their money buys marketplace showcase time for a listing
        (1 month or 1 year), verified in the listing-fee queue. Admins are
        exempt from everything.
        """
        return user.role == UserRole.client

    @staticmethod
    def requires_listing_payment(user: User) -> bool:
        """Vendors pay per listing: their money buys showcase time, not passes."""
        return user.role in (UserRole.provider, UserRole.supplier)

    #: The fields a profile must carry before the account is reviewable. The
    #: keys are the API field names, so the UI can map them to its own labels.
    PROFILE_FIELDS = ("company_name", "contact_name", "contact_phone", "bio")

    @staticmethod
    def profile_state(db: Session, user: User) -> tuple[bool, list[str]]:
        """Is the profile filled in, and what is still missing?

        "Complete" means the account has told us who it is doing business as and
        how to reach that person: a company name, a description of the business,
        and one contact carrying a name and a phone number. Uploaded documents
        are a separate step and the fee is a separate gate, so neither counts
        here.
        """
        profile = db.query(Profile).filter(Profile.user_id == user.id).first()
        if profile is None:
            return False, list(OnboardingService.PROFILE_FIELDS)

        missing: list[str] = []
        if not (profile.company_name or "").strip():
            missing.append("company_name")
        contact = next(
            (c for c in (profile.contacts or []) if isinstance(c, dict)), {}
        )
        if not str(contact.get("name") or "").strip():
            missing.append("contact_name")
        if not str(contact.get("phone") or "").strip():
            missing.append("contact_phone")
        if not (profile.bio or "").strip():
            missing.append("bio")
        return not missing, missing

    @staticmethod
    def has_pending_payment(db: Session, user: User) -> bool:
        """A bank transfer is submitted and waiting for an admin to verify it."""
        return (
            db.query(Payment.id)
            .filter(
                Payment.owner_user_id == user.id,
                Payment.status == PaymentStatus.SUBMITTED,
            )
            .first()
            is not None
        )

    @staticmethod
    def has_pending_listing_payment(db: Session, user: User) -> bool:
        """A listing transfer is submitted and waiting for an admin decision."""
        return (
            db.query(ListingFee.id)
            .filter(
                ListingFee.owner_user_id == user.id,
                ListingFee.status == ListingFeeStatus.SUBMITTED,
            )
            .first()
            is not None
        )

    @staticmethod
    def has_live_listing(db: Session, user: User, now: Optional[datetime] = None) -> bool:
        """True while a listing of this vendor has a PAID showcase window running.

        Either representation counts, because both mean the same thing: money
        was verified for a placement. A VERIFIED fee whose window is running, or
        the approved listing carrying that window (see
        ``ListingFeeService.publish_if_ready``).
        """
        now = now or datetime.utcnow()
        fee_live = (
            db.query(ListingFee.id)
            .filter(
                ListingFee.owner_user_id == user.id,
                ListingFee.status == ListingFeeStatus.VERIFIED,
                ListingFee.expires_at.isnot(None),
                ListingFee.expires_at > now,
            )
            .first()
            is not None
        )
        if fee_live:
            return True

        service_live = (
            db.query(Service.id)
            .filter(
                Service.provider_id == user.id,
                Service.status == ServiceListingStatus.approved,
                Service.expires_at.isnot(None),
                Service.expires_at > now,
            )
            .first()
            is not None
        )
        if service_live:
            return True

        return (
            db.query(SupplyListing.id)
            .filter(
                SupplyListing.supplier_id == user.id,
                SupplyListing.status == SupplyListingStatus.approved,
                SupplyListing.expires_at.isnot(None),
                SupplyListing.expires_at > now,
            )
            .first()
            is not None
        )

    @staticmethod
    def has_active_subscription(db: Session, user: User, now: Optional[datetime] = None) -> bool:
        now = now or datetime.utcnow()
        return (
            db.query(Subscription.id)
            .filter(
                Subscription.owner_user_id == user.id,
                Subscription.status == SubscriptionStatus.ACTIVE,
                Subscription.expires_at.isnot(None),
                Subscription.expires_at > now,
            )
            .first()
            is not None
        )

    # ------------------------------------------------------------- composite
    @staticmethod
    def status(db: Session, user: User) -> dict:
        """The account's onboarding state (single source of truth for the UI)."""
        is_admin = user.role == UserRole.admin
        verification = OnboardingService.verification_status(db, user)
        verification_approved = verification == VerificationStatus.verified
        subscription_active = OnboardingService.has_active_subscription(db, user)
        listing_required = OnboardingService.requires_listing_payment(user)
        listing_active = listing_required and OnboardingService.has_live_listing(db, user)
        listing_submitted = (
            listing_required
            and not listing_active
            and OnboardingService.has_pending_listing_payment(db, user)
        )
        documents = OnboardingService.documents_count(db, user)
        email_verified = bool(user.is_verified)
        payment_required = OnboardingService.requires_payment(user)
        payment_submitted = payment_required and OnboardingService.has_pending_payment(db, user)
        profile_completed, profile_missing = OnboardingService.profile_state(db, user)

        # Two gates: admin-approved ACCOUNT DETAILS (everyone) and a verified
        # payment — the platform fee for a client, a paid listing window for a
        # vendor. Neither alone opens the marketplace.
        payment_gate_open = (
            (subscription_active or not payment_required)
            and (listing_active or not listing_required)
        )
        marketplace_unlocked = is_admin or (
            email_verified and verification_approved and payment_gate_open
        )

        # Payment half of the gate, whichever surface this role pays on.
        payment_approved = subscription_active if payment_required else listing_active
        if not (payment_required or listing_required):
            payment_approved = True

        # The newest transfer this role actually submits, so the UI can say
        # "pending", "approved" or "rejected — and why" without another call.
        payment_row = None
        if payment_required:
            payment_row = (
                db.query(Payment)
                .filter(Payment.owner_user_id == user.id)
                .order_by(Payment.created_at.desc())
                .first()
            )
        elif listing_required:
            payment_row = (
                db.query(ListingFee)
                .filter(ListingFee.owner_user_id == user.id)
                .order_by(ListingFee.created_at.desc())
                .first()
            )
        if payment_approved:
            payment_status = "approved"
        elif payment_row is not None:
            raw = payment_row.status.value.lower()
            payment_status = {
                "submitted": "pending",
                "pending": "pending",
                "verified": "approved",
                "rejected": "rejected",
                "cancelled": "none",
            }.get(raw, "none")
        else:
            payment_status = "none"

        reasons: list[str] = []
        if not email_verified:
            reasons.append("email_unverified")
        if not verification_approved:
            reasons.append("account_details_pending")
        if payment_required and not subscription_active:
            reasons.append("payment_pending" if payment_submitted else "payment_required")
        if listing_required and not listing_active:
            reasons.append(
                "listing_payment_pending" if listing_submitted else "listing_payment_required"
            )

        if marketplace_unlocked:
            next_step = "done"
        elif not email_verified:
            next_step = "verify_email"
        elif not verification_approved:
            if not profile_completed:
                # The account's own details come first: the admin has to see who
                # is being reviewed, and the fee is only asked for once that is
                # in. This is the box the account sees on its profile page.
                next_step = "complete_profile"
            elif documents == 0:
                # Profile is in, but there is still nothing for the reviewer to
                # look at — the verification upload comes next.
                next_step = "complete_profile"
            elif payment_required and not subscription_active and not payment_submitted:
                # Paperwork is in but the fee is unpaid: the admin cannot approve
                # a client without the transfer, so paying IS the next action.
                next_step = "pay_subscription"
            elif listing_required and not listing_active and not listing_submitted:
                # A vendor's account details are in; what it buys next is the
                # showcase window for one of its listings.
                next_step = "pay_listing"
            else:
                # Either the payment is submitted (review) or the account is a
                # vendor, whose approval is document-only.
                next_step = "awaiting_review"
        else:
            # Approved but nothing paid/active: a lapsed or rejected fee.
            next_step = "pay_subscription" if payment_required else "pay_listing"

        return {
            "email_verified": email_verified,
            "verification_status": verification.value if verification is not None else "not_started",
            "verification_approved": verification_approved,
            "account_verified": verification_approved,
            "documents_count": documents,
            "profile_completed": profile_completed,
            "profile_missing": profile_missing,
            "subscription_active": subscription_active,
            "payment_required": payment_required,
            "payment_submitted": payment_submitted,
            # Vendors: the paid showcase window is their half of the gate.
            "listing_payment_required": listing_required,
            "listing_payment_active": listing_active,
            "listing_payment_submitted": listing_submitted,
            # Whichever payment surface this role uses, is that half approved?
            "payment_approved": payment_approved,
            "payment_status": payment_status,
            "payment_rejection_reason": (
                payment_row.rejection_reason
                if payment_row is not None and payment_status == "rejected"
                else None
            ),
            "account_rejection_reason": (
                (db.query(Profile).filter(Profile.user_id == user.id).first().profile_metadata or {})
                .get("verification_reason")
                if verification == VerificationStatus.rejected
                else None
            ),
            "marketplace_unlocked": marketplace_unlocked,
            "next_step": next_step,
            # Why the account is still restricted, in a fixed order.
            "restriction_reasons": reasons,
            "is_admin": is_admin,
            "locked_home": OnboardingService.LOCKED_HOME,
        }

    # ------------------------------------------------------------- enforcement
    @staticmethod
    def ensure_marketplace_access(db: Session, user: User) -> None:
        if user.role == UserRole.admin:
            return
        state = OnboardingService.status(db, user)
        if state["marketplace_unlocked"]:
            return
        message = (
            "Your account must be verified and approved by an admin, and your "
            "platform fee paid, before you can use the marketplace, requests "
            "or jobs."
            if state["payment_required"]
            else (
                "Your account must be verified and approved by an admin, and a "
                "listing payment verified, before you can use the marketplace, "
                "requests or jobs."
                if state["listing_payment_required"]
                else (
                    "Your account must be verified and approved by an admin "
                    "before you can use the marketplace, requests or jobs."
                )
            )
        )
        raise HTTPException(
            status_code=http_status.HTTP_403_FORBIDDEN,
            detail={
                "code": "onboarding_incomplete",
                "message": message,
                "next_step": state["next_step"],
                "reasons": state["restriction_reasons"],
            },
        )


def require_marketplace_access(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> User:
    """Marketplace / requests / jobs: email verified and admin-approved."""
    OnboardingService.ensure_marketplace_access(db, current_user)
    return current_user
