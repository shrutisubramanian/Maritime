"""Identity-specific verification: submission, decisions, and their guards.

Every operation here is scoped to ONE ``CompanyIdentity``:

* the company side resolves the identity from the AUTHENTICATED user's own
  profile (``CompanyIdentityService.require``), so an identity id or type the
  caller does not hold is refused — a caller can never submit for, or read,
  another company's verification;
* the admin side acts on a verification row by id, but the row belongs to exactly
  one identity, so one decision can only ever change that identity.

Approving or rejecting NEVER touches ``CompanyIdentity.status`` (lifecycle) and
never writes to the company's other identity. That separation is the whole point
of this stage: verification is per identity, eligibility is later.

Concurrency:

* a NEW submission is inserted with ``pending`` and the partial unique index
  ``ux_identity_verifications_open`` decides between two simultaneous inserts;
  the loser's IntegrityError is translated to ``409 verification_already_open``
  and the session is rolled back so it stays usable;
* a DECISION is a single conditional ``UPDATE ... WHERE status IN (...open...)``.
  Two reviewers racing on the same request both issue that UPDATE; the row lock
  serialises them and only the first sees ``rowcount == 1``. The loser gets
  ``409 verification_not_open`` and writes no audit row and no notification.

The conditional UPDATE is what makes this safe on SQLite and PostgreSQL alike —
it does not depend on ``SELECT ... FOR UPDATE``, which SQLite ignores.
"""

import uuid
from datetime import datetime
from typing import Iterable, Optional

from fastapi import HTTPException, status as http_status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.company_identity import CompanyIdentity
from app.models.document import Document
from app.models.identity_verification import (
    OPEN_STATES,
    IdentityVerification,
    IdentityVerificationDocument,
    IdentityVerificationState,
)
from app.models.notification import NotificationType
from app.models.user import User, UserRole
from app.services.admin_audit import (
    ACTION_APPROVED,
    ACTION_REJECTED,
    ACTION_RESUBMISSION_REQUIRED,
    ACTION_UNDER_REVIEW,
    ENTITY_IDENTITY_VERIFICATION,
    record_decision,
)
from app.services.company_identity_service import CompanyIdentityService
from app.services.notification_service import NotificationService

#: Admin actions, and the state each one lands in.
_ACTION_TO_STATE: dict[str, IdentityVerificationState] = {
    "approve": IdentityVerificationState.approved,
    "approved": IdentityVerificationState.approved,
    "verify": IdentityVerificationState.approved,
    "verified": IdentityVerificationState.approved,
    "reject": IdentityVerificationState.rejected,
    "rejected": IdentityVerificationState.rejected,
    "under_review": IdentityVerificationState.under_review,
    "review": IdentityVerificationState.under_review,
    "resubmission_required": IdentityVerificationState.resubmission_required,
    "request_resubmission": IdentityVerificationState.resubmission_required,
}

#: The audit action each resulting state records. ``resubmission_required`` is a
#: distinct action, not a flavour of "under review": a reviewer looking for
#: "who asked for more evidence" must be able to filter for it.
_STATE_TO_AUDIT_ACTION = {
    IdentityVerificationState.approved: ACTION_APPROVED,
    IdentityVerificationState.rejected: ACTION_REJECTED,
    IdentityVerificationState.under_review: ACTION_UNDER_REVIEW,
    IdentityVerificationState.resubmission_required: ACTION_RESUBMISSION_REQUIRED,
}

_IDENTITY_LABEL = {
    "supplier": "Supplier",
    "provider": "Service Provider",
}

#: Fragments that identify the "one open request per identity" index in a driver
#: error. PostgreSQL names the index; SQLite names the table and column.
_OPEN_REQUEST_CONFLICT_MARKERS = (
    "ux_identity_verifications_open",
    "identity_verifications.company_identity_id",
)


def _as_value(value):
    """A plain enum value, whether the driver returned the member or the string."""
    return getattr(value, "value", value)


def _identity_label(identity: CompanyIdentity) -> str:
    value = _as_value(identity.identity_type)
    return _IDENTITY_LABEL.get(value, value.replace("_", " ").title() if value else "Identity")


def _is_open_request_conflict(error: IntegrityError) -> bool:
    """Was this IntegrityError the one-open-request index, or something else?

    Anything else (a bad foreign key, a NOT NULL violation) must propagate: the
    caller is told the truth instead of a misleading 409.
    """
    message = str(getattr(error, "orig", error))
    return any(marker in message for marker in _OPEN_REQUEST_CONFLICT_MARKERS)


def _already_open(detail_message: str) -> HTTPException:
    return HTTPException(
        status_code=http_status.HTTP_409_CONFLICT,
        detail={"code": "verification_already_open", "message": detail_message},
    )


class IdentityVerificationService:
    # ------------------------------------------------------------- read side
    @staticmethod
    def history(db: Session, identity: CompanyIdentity) -> list[IdentityVerification]:
        """Every request for this identity, newest first. Append-only history."""
        return (
            db.query(IdentityVerification)
            .filter(IdentityVerification.company_identity_id == identity.id)
            .order_by(
                IdentityVerification.submitted_at.desc(),
                IdentityVerification.created_at.desc(),
            )
            .all()
        )

    @staticmethod
    def current(
        db: Session, identity: CompanyIdentity
    ) -> Optional[IdentityVerification]:
        """The newest request, or ``None`` when nothing was ever submitted."""
        history = IdentityVerificationService.history(db, identity)
        return history[0] if history else None

    @staticmethod
    def state(db: Session, identity: CompanyIdentity) -> IdentityVerificationState:
        """This identity's verification state — never the company's other one."""
        current = IdentityVerificationService.current(db, identity)
        return (
            IdentityVerificationState.not_submitted
            if current is None
            else current.status
        )

    @staticmethod
    def states_for(
        db: Session, identity: CompanyIdentity
    ) -> tuple[IdentityVerificationState, Optional[IdentityVerification]]:
        current = IdentityVerificationService.current(db, identity)
        return (
            IdentityVerificationState.not_submitted
            if current is None
            else current.status,
            current,
        )

    # ----------------------------------------------------------- write side
    @staticmethod
    def submit(
        db: Session,
        user: User,
        identity_type,
        document_ids: Optional[Iterable[uuid.UUID]] = None,
    ) -> IdentityVerification:
        """Submit (or re-submit) verification for ONE identity the caller owns.

        At least one of the caller's OWN documents is required: approval needs
        evidence, and an empty request could never be approved, so it is refused
        here rather than left stuck in the queue. (There is deliberately no
        separate "attach later" endpoint — the account re-selects its files and
        resubmits, which appends a new request to the history.)

        A new row is created every time, so a previous rejection keeps its reason
        and reviewer.
        """
        identity = CompanyIdentityService.require(db, user, identity_type)
        current = IdentityVerificationService.current(db, identity)

        if current is not None and current.status in OPEN_STATES:
            raise _already_open(
                f"Your {_identity_label(identity)} verification is already being reviewed."
            )
        if current is not None and current.status == IdentityVerificationState.approved:
            raise HTTPException(
                status_code=http_status.HTTP_409_CONFLICT,
                detail={
                    "code": "already_approved",
                    "message": (
                        f"Your {_identity_label(identity)} identity is already verified."
                    ),
                },
            )

        # Only the caller's OWN files, deduplicated in request order. A document
        # owned by someone else is reported as not found: the caller may not
        # learn that another company's document id exists.
        documents: list[Document] = []
        seen: set[uuid.UUID] = set()
        for document_id in document_ids or []:
            key = (
                document_id
                if isinstance(document_id, uuid.UUID)
                else uuid.UUID(str(document_id))
            )
            if key in seen:
                continue
            seen.add(key)
            document = (
                db.query(Document)
                .filter(Document.id == key, Document.user_id == user.id)
                .first()
            )
            if document is None:
                raise HTTPException(
                    status_code=http_status.HTTP_404_NOT_FOUND,
                    detail={
                        "code": "document_not_found",
                        "message": "One of the selected documents was not found.",
                    },
                )
            documents.append(document)

        if not documents:
            raise HTTPException(
                status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "code": "documents_required",
                    "message": (
                        "Upload and select at least one document before submitting "
                        "verification."
                    ),
                },
            )

        # A server-generated id means the whole submission is ONE commit: no
        # intermediate flush that could trip the open-request index before the
        # conflict handler below is in place.
        verification = IdentityVerification(
            id=uuid.uuid4(),
            company_identity_id=identity.id,
            status=IdentityVerificationState.pending,
            submitted_at=datetime.utcnow(),
        )
        db.add(verification)
        for document in documents:
            db.add(
                IdentityVerificationDocument(
                    verification_id=verification.id, document_id=document.id
                )
            )

        try:
            db.commit()
        except IntegrityError as error:
            # A concurrent submission won the race. Roll back first so the
            # session is usable, then translate ONLY the open-request conflict.
            db.rollback()
            if _is_open_request_conflict(error):
                raise _already_open(
                    "Your verification was already submitted. Refresh to see its status."
                )
            raise

        db.refresh(verification)
        return verification

    @staticmethod
    def decide(
        db: Session,
        verification_id: uuid.UUID,
        admin: User,
        action: str,
        reason: Optional[str] = None,
        notes: Optional[str] = None,
    ) -> IdentityVerification:
        """Approve / reject / mark under review / ask for resubmission.

        Applies to exactly one verification row, hence exactly one identity. The
        role check is repeated here (not only in the router) so a future caller
        cannot reach the decision path without being an admin.

        The transition itself is a single conditional UPDATE, so two reviewers
        racing on the same request cannot both succeed.
        """
        if admin is None or admin.role != UserRole.admin:
            raise HTTPException(
                status_code=http_status.HTTP_403_FORBIDDEN,
                detail="Admin access required",
            )

        verification = (
            db.query(IdentityVerification)
            .filter(IdentityVerification.id == verification_id)
            .first()
        )
        if verification is None:
            raise HTTPException(
                status_code=http_status.HTTP_404_NOT_FOUND,
                detail="Verification request not found",
            )

        wanted = _ACTION_TO_STATE.get((action or "").strip().lower())
        if wanted is None:
            raise HTTPException(
                status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Unsupported action",
            )

        # Rejecting a decided row is history rewriting; it is refused with the
        # same answer as losing a race (see the UPDATE below).
        if verification.status not in OPEN_STATES:
            raise HTTPException(
                status_code=http_status.HTTP_409_CONFLICT,
                detail={
                    "code": "verification_not_open",
                    "message": (
                        "This verification request has already been decided. "
                        "A new submission is required to review it again."
                    ),
                },
            )

        clean_reason = (reason or "").strip() or None
        clean_notes = (notes or "").strip() or None

        if wanted == IdentityVerificationState.rejected and (
            clean_reason is None or len(clean_reason) < 3
        ):
            raise HTTPException(
                status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "code": "reason_required",
                    "message": "A rejection reason of at least 3 characters is required.",
                },
            )

        if wanted == IdentityVerificationState.approved and not verification.documents:
            raise HTTPException(
                status_code=http_status.HTTP_409_CONFLICT,
                detail={
                    "code": "documents_required",
                    "message": (
                        "No documents are attached to this verification request, "
                        "so there is nothing to approve."
                    ),
                },
            )

        values = {
            "status": wanted,
            "reviewed_by": admin.id,
            "reviewed_at": datetime.utcnow(),
        }
        if clean_notes:
            values["review_notes"] = clean_notes
        if wanted == IdentityVerificationState.rejected:
            # The reason is the account's explanation; it stays on this row so a
            # later resubmission cannot erase it.
            values["rejection_reason"] = clean_reason

        # THE claim. The WHERE clause is the concurrency control: only a row that
        # is still open can be moved, and the database serialises the writers.
        claimed = (
            db.query(IdentityVerification)
            .filter(
                IdentityVerification.id == verification_id,
                IdentityVerification.status.in_(OPEN_STATES),
            )
            .update(values, synchronize_session=False)
        )

        if claimed != 1:
            # Another reviewer decided it between our read and this UPDATE. No
            # audit row, no notification, no state change.
            db.rollback()
            raise HTTPException(
                status_code=http_status.HTTP_409_CONFLICT,
                detail={
                    "code": "verification_not_open",
                    "message": (
                        "Another reviewer already decided this request. "
                        "Refresh to see the decision."
                    ),
                },
            )

        db.refresh(verification)

        record_decision(
            db,
            entity_type=ENTITY_IDENTITY_VERIFICATION,
            entity_id=verification.id,
            admin=admin,
            action=_STATE_TO_AUDIT_ACTION[wanted],
            reason=clean_reason or clean_notes,
        )

        identity = verification.company_identity
        if identity is not None:
            label = _identity_label(identity)
            title, message = {
                IdentityVerificationState.approved: (
                    f"{label} Verification Approved",
                    f"Your {label} identity has been verified.",
                ),
                IdentityVerificationState.rejected: (
                    f"{label} Verification Rejected",
                    clean_reason
                    or f"Your {label} verification was rejected. Please review your documents.",
                ),
                IdentityVerificationState.under_review: (
                    f"{label} Verification Under Review",
                    clean_reason
                    or f"Your {label} verification is being reviewed.",
                ),
                IdentityVerificationState.resubmission_required: (
                    f"{label} Verification: Resubmission Required",
                    clean_reason
                    or f"Please resubmit documents for your {label} identity.",
                ),
            }[wanted]
            NotificationService.create_notification(
                db,
                user_id=identity.profile.user_id,
                title=title,
                message=message,
                notification_type=NotificationType.verification,
                related_entity="identity_verification",
                related_entity_id=verification.id,
            )

        # One commit for the state change, the audit row and the notification: a
        # failure here leaves none of them behind.
        db.commit()
        db.refresh(verification)
        return verification
