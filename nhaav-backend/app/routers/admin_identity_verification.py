"""Admin review of identity-specific verification requests.

Every endpoint is admin-only, and every action targets ONE verification row —
which belongs to exactly ONE company identity. Approving a supplier request
therefore cannot touch the same company's provider request.

This is a NEW surface alongside the legacy ``/admin/verification`` queue, which
keeps working unchanged for profile-level (single-identity) approvals.
"""
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import func, or_
from sqlalchemy.orm import Session, joinedload

from app.database import get_db
from app.middleware.auth_guard import get_current_user
from app.models.company_identity import CompanyIdentity
from app.models.document import Document
from app.models.identity_verification import (
    OPEN_STATES,
    IdentityVerification,
    IdentityVerificationState,
)
from app.models.profile import Profile
from app.models.user import User, UserRole
from app.services.company_identity_service import CompanyIdentityService
from app.services.identity_verification_service import IdentityVerificationService

router = APIRouter(
    prefix="/admin/identity-verifications", tags=["Admin Identity Verification"]
)


def _require_admin(current_user: User = Depends(get_current_user)) -> User:
    if current_user.role != UserRole.admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Admin access required"
        )
    return current_user


class VerificationActionRequest(BaseModel):
    action: str
    reason: Optional[str] = None
    notes: Optional[str] = None


def _document_item(document: Document) -> dict:
    return {
        "id": str(document.id),
        "document_type": document.document_type.value,
        "name": document.name,
        "verification_status": document.verification_status.value,
        "uploaded_at": document.created_at.isoformat() if document.created_at else None,
        "ocr_status": document.source,
        "verification_score": document.verification_score,
        # Existing admin-only download route; no new byte-serving surface.
        "file_url": f"/admin/verification/documents/{document.id}/file",
    }


def _identity_of(verification: IdentityVerification) -> Optional[CompanyIdentity]:
    return verification.company_identity


def _queue_item(verification: IdentityVerification) -> dict:
    identity = _identity_of(verification)
    profile = identity.profile if identity is not None else None
    user = profile.user if profile is not None else None
    return {
        "id": str(verification.id),
        "company_identity_id": str(verification.company_identity_id),
        "company_name": (profile.company_name if profile else None) or "",
        "full_name": (user.full_name if user else None) or "",
        "email": user.email if user else "",
        "profile_id": str(profile.id) if profile else None,
        "identity_type": identity.identity_type.value if identity else None,
        # Lifecycle and verification side by side: they are different things.
        "lifecycle_status": identity.status.value if identity else None,
        "verification_status": verification.status.value,
        "submitted_at": (
            verification.submitted_at.isoformat() if verification.submitted_at else None
        ),
        "reviewed_at": (
            verification.reviewed_at.isoformat() if verification.reviewed_at else None
        ),
        "rejection_reason": verification.rejection_reason,
        "documents_count": len(verification.documents),
        "documents": [_document_item(d) for d in verification.documents],
    }


def _history_for(db: Session, verification: IdentityVerification) -> list[dict]:
    """This identity's earlier requests, newest first."""
    rows = (
        db.query(IdentityVerification)
        .filter(IdentityVerification.company_identity_id == verification.company_identity_id)
        .order_by(
            IdentityVerification.submitted_at.desc(),
            IdentityVerification.created_at.desc(),
        )
        .all()
    )
    return [
        {
            "id": str(row.id),
            "status": row.status.value,
            "submitted_at": row.submitted_at.isoformat() if row.submitted_at else None,
            "reviewed_at": row.reviewed_at.isoformat() if row.reviewed_at else None,
            "rejection_reason": row.rejection_reason,
            "review_notes": row.review_notes,
            "reviewed_by": str(row.reviewed_by) if row.reviewed_by else None,
        }
        for row in rows
    ]


@router.get("", summary="Identity verification queue")
def list_verifications(
    status_filter: Optional[str] = Query(None, alias="status"),
    identity_type: Optional[str] = Query(None),
    search: Optional[str] = Query(None, alias="q"),
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=200),
    db: Session = Depends(get_db),
    _admin: User = Depends(_require_admin),
):
    query = (
        db.query(IdentityVerification)
        .options(
            joinedload(IdentityVerification.company_identity)
            .joinedload(CompanyIdentity.profile)
            .joinedload(Profile.user),
            joinedload(IdentityVerification.document_links),
        )
    )

    if status_filter:
        wanted = status_filter.strip().lower()
        if wanted in ("open", "awaiting_review"):
            query = query.filter(IdentityVerification.status.in_(OPEN_STATES))
        else:
            try:
                query = query.filter(
                    IdentityVerification.status == IdentityVerificationState(wanted)
                )
            except ValueError:
                # An unknown status matches nothing — it never widens the queue.
                return {"data": [], "total": 0, "page": page, "limit": limit}

    if identity_type:
        wanted_type = identity_type.strip().lower()
        query = (
            query.join(
                CompanyIdentity,
                IdentityVerification.company_identity_id == CompanyIdentity.id,
            )
            .filter(func.lower(CompanyIdentity.identity_type) == wanted_type)
        )

    if search:
        needle = f"%{search.strip().lower()}%"
        query = (
            query.join(
                CompanyIdentity,
                IdentityVerification.company_identity_id == CompanyIdentity.id,
            )
            .join(Profile, CompanyIdentity.profile_id == Profile.id)
            .outerjoin(User, Profile.user_id == User.id)
            .filter(
                or_(
                    func.lower(func.coalesce(Profile.company_name, "")).like(needle),
                    func.lower(func.coalesce(User.full_name, "")).like(needle),
                    func.lower(func.coalesce(User.email, "")).like(needle),
                )
            )
        )

    total = query.enable_eagerloads(False).order_by(None).count()
    rows = (
        query.order_by(IdentityVerification.submitted_at.desc())
        .offset((page - 1) * limit)
        .limit(limit)
        .all()
    )
    return {
        "data": [_queue_item(row) for row in rows],
        "total": total,
        "page": page,
        "limit": limit,
    }


@router.get("/{verification_id}", summary="One verification request with its history")
def verification_detail(
    verification_id: uuid.UUID,
    db: Session = Depends(get_db),
    _admin: User = Depends(_require_admin),
):
    verification = (
        db.query(IdentityVerification)
        .filter(IdentityVerification.id == verification_id)
        .first()
    )
    if verification is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Verification request not found"
        )

    item = _queue_item(verification)
    identity = _identity_of(verification)
    item.update(
        {
            "review_notes": verification.review_notes,
            "reviewed_by": str(verification.reviewed_by) if verification.reviewed_by else None,
            # Complete trail for THIS identity only.
            "history": _history_for(db, verification),
            "other_identities": [
                {
                    "identity_type": other.identity_type.value,
                    "lifecycle_status": other.status.value,
                    "verification_state": IdentityVerificationService.state(db, other).value,
                }
                for other in (
                    CompanyIdentityService.identities(db, identity.profile_id)
                    if identity is not None
                    else []
                )
                if identity is None or other.id != identity.id
            ],
        }
    )
    return item


@router.post("/{verification_id}/action", summary="Decide ONE identity's verification")
def verification_action(
    verification_id: uuid.UUID,
    data: VerificationActionRequest,
    db: Session = Depends(get_db),
    admin: User = Depends(_require_admin),
):
    verification = IdentityVerificationService.decide(
        db,
        verification_id,
        admin,
        data.action,
        reason=data.reason,
        notes=data.notes,
    )
    return {
        "message": f"Verification {verification.status.value}.",
        "verification": _queue_item(verification),
    }
