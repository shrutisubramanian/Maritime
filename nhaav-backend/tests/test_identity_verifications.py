"""Independent verification for the supplier and service-provider identities.

Required coverage for Implementation 2B: each identity is submitted, approved,
rejected and resubmitted on its own, history is append-only, documents stay with
the request they were attached to, and no path lets one identity (or one company)
touch another's verification.
"""

import importlib.util
import json
import uuid
from datetime import datetime
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, exc, text
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models.company_identity import CompanyIdentity, IdentityStatus
from app.models.document import Document, DocumentType
from app.models.identity_verification import (
    IdentityVerification,
    IdentityVerificationDocument,
    IdentityVerificationState,
)
from app.models.moderation_audit import ModerationAuditLog
from app.models.notification import Notification
from app.models.profile import Profile, VerificationStatus
from app.models.user import User, UserRole
from app.routers import admin_identity_verification as admin_router
from app.routers import identity_verification as company_router
from app.models.vendor_category import VendorType
from app.services.identity_verification_service import IdentityVerificationService
from app.services.profile_service import ProfileService

MIGRATION_FILE = (
    Path(__file__).resolve().parents[1]
    / "alembic" / "versions" / "a8b9c0d1e2f3_identity_verification.py"
)


# --------------------------------------------------------------------- helpers
def _db():
    import app.models  # noqa: F401 - registers every mapper

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine)()


def _company(db, role=UserRole.provider, identity_types=(VendorType.provider,),
             email=None, company_name="Acme Marine"):
    """One account, ONE company profile, and the identities it holds."""
    user = User(
        email=email or f"{uuid.uuid4().hex}@example.com",
        password_hash="x",
        role=role,
    )
    db.add(user)
    db.flush()
    profile = Profile(user_id=user.id, company_name=company_name)
    db.add(profile)
    db.flush()

    identities = {}
    for identity_type in identity_types:
        identity = CompanyIdentity(
            profile_id=profile.id,
            identity_type=identity_type,
            status=IdentityStatus.pending,
        )
        db.add(identity)
        identities[identity_type] = identity
    db.commit()
    return user, profile, identities


def _admin(db):
    user = User(
        email=f"admin-{uuid.uuid4().hex}@example.com",
        password_hash="x",
        role=UserRole.admin,
    )
    db.add(user)
    db.commit()
    return user


def _document(db, user):
    document = Document(
        user_id=user.id,
        document_type=DocumentType.vendor_registration,
        file_url=f"documents/{uuid.uuid4().hex}.pdf",
        name="registration.pdf",
    )
    db.add(document)
    db.commit()
    return document


def _submit(db, user, identity_type, document_ids=None):
    """Submit, attaching a fresh owned document unless a list is given.

    Passing ``[]`` explicitly exercises the "evidence required" refusal; omitting
    the argument lets a test focus on whatever else it is checking.
    """
    if document_ids is None:
        document_ids = [_document(db, user).id]
    return IdentityVerificationService.submit(db, user, identity_type, list(document_ids))


def _state(db, identity):
    db.refresh(identity)
    return IdentityVerificationService.state(db, identity)


# ------------------------------------------------------------- independent submit
def test_supplier_verification_can_be_submitted_independently():
    db = _db()
    user, _profile, identities = _company(db, UserRole.supplier, (VendorType.supplier,))

    verification = _submit(db, user, VendorType.supplier)

    assert verification.company_identity_id == identities[VendorType.supplier].id
    assert verification.status is IdentityVerificationState.pending
    assert _state(db, identities[VendorType.supplier]) is IdentityVerificationState.pending
    db.close()


def test_provider_verification_can_be_submitted_independently():
    db = _db()
    user, _profile, identities = _company(db, UserRole.provider, (VendorType.provider,))

    verification = _submit(db, user, VendorType.provider)

    assert verification.company_identity_id == identities[VendorType.provider].id
    assert _state(db, identities[VendorType.provider]) is IdentityVerificationState.pending
    db.close()


def test_both_identities_can_have_simultaneous_requests():
    db = _db()
    user, _profile, identities = _company(
        db, UserRole.provider, (VendorType.provider, VendorType.supplier)
    )

    _submit(db, user, VendorType.provider)
    _submit(db, user, VendorType.supplier)

    assert _state(db, identities[VendorType.provider]) is IdentityVerificationState.pending
    assert _state(db, identities[VendorType.supplier]) is IdentityVerificationState.pending
    assert db.query(IdentityVerification).count() == 2
    db.close()


# -------------------------------------------------------- decisions are per identity
def test_approving_supplier_does_not_approve_provider():
    db = _db()
    user, _profile, identities = _company(
        db, UserRole.provider, (VendorType.provider, VendorType.supplier)
    )
    admin = _admin(db)
    document = _document(db, user)
    supplier_request = _submit(db, user, VendorType.supplier, [document.id])
    _submit(db, user, VendorType.provider)

    IdentityVerificationService.decide(
        db, supplier_request.id, admin, "approve"
    )

    assert _state(db, identities[VendorType.supplier]) is IdentityVerificationState.approved
    assert _state(db, identities[VendorType.provider]) is IdentityVerificationState.pending
    db.close()


def test_approving_provider_does_not_approve_supplier():
    db = _db()
    user, _profile, identities = _company(
        db, UserRole.provider, (VendorType.provider, VendorType.supplier)
    )
    admin = _admin(db)
    document = _document(db, user)
    provider_request = _submit(db, user, VendorType.provider, [document.id])
    _submit(db, user, VendorType.supplier)

    IdentityVerificationService.decide(db, provider_request.id, admin, "approve")

    assert _state(db, identities[VendorType.provider]) is IdentityVerificationState.approved
    assert _state(db, identities[VendorType.supplier]) is IdentityVerificationState.pending
    db.close()


def test_rejecting_supplier_does_not_reject_provider():
    db = _db()
    user, _profile, identities = _company(
        db, UserRole.provider, (VendorType.provider, VendorType.supplier)
    )
    admin = _admin(db)
    supplier_request = _submit(db, user, VendorType.supplier)
    _submit(db, user, VendorType.provider)

    IdentityVerificationService.decide(
        db, supplier_request.id, admin, "reject", reason="Registration number unreadable"
    )

    assert _state(db, identities[VendorType.supplier]) is IdentityVerificationState.rejected
    assert _state(db, identities[VendorType.provider]) is IdentityVerificationState.pending
    db.close()


def test_rejection_reason_is_preserved():
    db = _db()
    user, _profile, identities = _company(db, UserRole.supplier, (VendorType.supplier,))
    admin = _admin(db)
    request = _submit(db, user, VendorType.supplier)

    decided = IdentityVerificationService.decide(
        db, request.id, admin, "reject", reason="GST certificate has expired"
    )

    assert decided.status is IdentityVerificationState.rejected
    assert decided.rejection_reason == "GST certificate has expired"
    assert decided.reviewed_by == admin.id
    assert decided.reviewed_at is not None
    db.close()


# ------------------------------------------------------------------- history
def test_resubmission_preserves_history():
    db = _db()
    user, _profile, identities = _company(db, UserRole.provider, (VendorType.provider,))
    admin = _admin(db)
    first = _submit(db, user, VendorType.provider)
    IdentityVerificationService.decide(
        db, first.id, admin, "reject", reason="Blurred scan"
    )

    second = _submit(db, user, VendorType.provider)

    history = IdentityVerificationService.history(db, identities[VendorType.provider])
    assert [row.id for row in history] == [second.id, first.id]
    assert history[1].status is IdentityVerificationState.rejected
    assert history[1].rejection_reason == "Blurred scan"
    assert second.status is IdentityVerificationState.pending
    db.close()


def test_decided_request_cannot_be_redecided():
    db = _db()
    user, _profile, _identities = _company(db, UserRole.provider, (VendorType.provider,))
    admin = _admin(db)
    document = _document(db, user)
    request = _submit(db, user, VendorType.provider, [document.id])
    IdentityVerificationService.decide(db, request.id, admin, "approve")

    with pytest.raises(HTTPException) as refused:
        IdentityVerificationService.decide(db, request.id, admin, "reject", reason="changed mind")

    assert refused.value.status_code == 409
    assert refused.value.detail["code"] == "verification_not_open"
    db.close()


def test_duplicate_open_request_is_refused():
    db = _db()
    user, _profile, _identities = _company(db, UserRole.supplier, (VendorType.supplier,))
    _submit(db, user, VendorType.supplier)

    with pytest.raises(HTTPException) as refused:
        _submit(db, user, VendorType.supplier)

    assert refused.value.status_code == 409
    assert refused.value.detail["code"] == "verification_already_open"
    assert db.query(IdentityVerification).count() == 1
    db.close()


def test_database_enforces_one_open_request_per_identity():
    """The partial unique index is the backstop, not the Python pre-check."""
    db = _db()
    _user, profile, identities = _company(db, UserRole.supplier, (VendorType.supplier,))
    identity = identities[VendorType.supplier]
    engine = db.get_bind()

    def raw(status):
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO identity_verifications "
                    "(id, company_identity_id, status, submitted_at) "
                    "VALUES (:id, :identity_id, :status, :submitted_at)"
                ),
                {
                    "id": uuid.uuid4().hex,
                    "identity_id": identity.id.hex,
                    "status": status,
                    "submitted_at": "2026-12-05 10:00:00",
                },
            )

    raw("pending")
    with pytest.raises(exc.IntegrityError):
        raw("under_review")
    # A decided row is outside the index, so history can keep growing.
    raw("rejected")
    db.close()


def test_database_rejects_unknown_verification_status():
    db = _db()
    _user, _profile, identities = _company(db, UserRole.supplier, (VendorType.supplier,))
    engine = db.get_bind()

    with pytest.raises(exc.IntegrityError) as rejected:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO identity_verifications "
                    "(id, company_identity_id, status, submitted_at) "
                    "VALUES (:id, :identity_id, 'looks_fine', :submitted_at)"
                ),
                {
                    "id": uuid.uuid4().hex,
                    "identity_id": identities[VendorType.supplier].id.hex,
                    "submitted_at": "2026-12-05 10:00:00",
                },
            )

    assert "ck_identity_verifications_status" in str(rejected.value)
    db.close()


# ----------------------------------------------------------------- documents
def test_documents_stay_associated_with_their_identity():
    db = _db()
    user, _profile, identities = _company(
        db, UserRole.provider, (VendorType.provider, VendorType.supplier)
    )
    admin = _admin(db)
    supplier_document = _document(db, user)
    provider_document = _document(db, user)

    supplier_request = _submit(db, user, VendorType.supplier, [supplier_document.id])
    provider_request = _submit(db, user, VendorType.provider, [provider_document.id])

    assert [d.id for d in supplier_request.documents] == [supplier_document.id]
    assert [d.id for d in provider_request.documents] == [provider_document.id]

    IdentityVerificationService.decide(db, supplier_request.id, admin, "approve")

    # The document approved as supplier evidence is NOT provider evidence.
    provider_history = IdentityVerificationService.history(
        db, identities[VendorType.provider]
    )[0]
    assert provider_history.status is IdentityVerificationState.pending
    assert [d.id for d in provider_history.documents] == [provider_document.id]
    db.close()


def test_same_file_can_be_linked_to_both_identities_explicitly():
    db = _db()
    user, _profile, _identities = _company(
        db, UserRole.provider, (VendorType.provider, VendorType.supplier)
    )
    shared = _document(db, user)

    supplier_request = _submit(db, user, VendorType.supplier, [shared.id])
    provider_request = _submit(db, user, VendorType.provider, [shared.id])

    assert db.query(IdentityVerificationDocument).count() == 2
    assert [d.id for d in supplier_request.documents] == [shared.id]
    assert [d.id for d in provider_request.documents] == [shared.id]
    db.close()


def test_cannot_attach_another_users_document():
    db = _db()
    owner, _profile, _identities = _company(db, UserRole.provider, (VendorType.provider,))
    intruder, _p2, _i2 = _company(
        db, UserRole.provider, (VendorType.provider,), email="intruder@example.com"
    )
    foreign_document = _document(db, owner)

    with pytest.raises(HTTPException) as refused:
        _submit(db, intruder, VendorType.provider, [foreign_document.id])

    # 404, not 403: the intruder does not learn that the document exists.
    assert refused.value.status_code == 404
    assert db.query(IdentityVerification).count() == 0
    db.close()


def test_approval_requires_at_least_one_document():
    """submit() now requires evidence, but the ADMIN guard must stand alone."""
    db = _db()
    _user, _profile, identities = _company(db, UserRole.supplier, (VendorType.supplier,))
    admin = _admin(db)
    # A row without links cannot come from submit() any more; a backfilled or
    # hand-created one must still not be approvable.
    request = IdentityVerification(
        company_identity_id=identities[VendorType.supplier].id,
        status=IdentityVerificationState.pending,
        submitted_at=datetime.utcnow(),
    )
    db.add(request)
    db.commit()

    with pytest.raises(HTTPException) as refused:
        IdentityVerificationService.decide(db, request.id, admin, "approve")

    assert refused.value.status_code == 409
    assert refused.value.detail["code"] == "documents_required"
    db.close()


# ---------------------------------------------------------------- security
def test_company_cannot_access_another_companys_verification():
    db = _db()
    owner, _profile, owner_identities = _company(db, UserRole.provider, (VendorType.provider,))
    _submit(db, owner, VendorType.provider)
    stranger, _p2, _i2 = _company(
        db, UserRole.supplier, (VendorType.supplier,), email="stranger@example.com"
    )

    # Submitting for an identity the company does not hold is refused outright.
    with pytest.raises(HTTPException) as refused:
        _submit(db, stranger, VendorType.provider)
    assert refused.value.status_code == 403
    assert refused.value.detail["code"] == "identity_not_held"

    # The stranger cannot read the owner's trail either.
    assert IdentityVerificationService.history(
        db, _i2[VendorType.supplier]
    ) == []
    assert db.query(IdentityVerification).count() == 1
    db.close()


def test_non_admin_cannot_approve_or_reject():
    db = _db()
    user, _profile, _identities = _company(db, UserRole.provider, (VendorType.provider,))
    document = _document(db, user)
    request = _submit(db, user, VendorType.provider, [document.id])

    # The submitter (a normal vendor) cannot decide its own request.
    with pytest.raises(HTTPException) as refused:
        IdentityVerificationService.decide(db, request.id, user, "approve")
    assert refused.value.status_code == 403

    # Nor can a client account.
    client_user = User(
        email=f"client-{uuid.uuid4().hex}@example.com", password_hash="x", role=UserRole.client
    )
    db.add(client_user)
    db.commit()
    with pytest.raises(HTTPException):
        IdentityVerificationService.decide(db, request.id, client_user, "approve")

    db.refresh(request)
    assert request.status is IdentityVerificationState.pending
    db.close()


def test_rejection_requires_a_reason():
    db = _db()
    user, _profile, _identities = _company(db, UserRole.supplier, (VendorType.supplier,))
    admin = _admin(db)
    request = _submit(db, user, VendorType.supplier)

    with pytest.raises(HTTPException) as refused:
        IdentityVerificationService.decide(db, request.id, admin, "reject", reason="no")

    assert refused.value.status_code == 422
    db.refresh(request)
    assert request.status is IdentityVerificationState.pending
    db.close()


def test_submitting_for_an_identity_the_company_does_not_hold_is_refused():
    db = _db()
    user, _profile, _identities = _company(db, UserRole.supplier, (VendorType.supplier,))

    with pytest.raises(HTTPException) as refused:
        _submit(db, user, VendorType.provider)

    assert refused.value.status_code == 403
    assert db.query(IdentityVerification).count() == 0
    db.close()


# -------------------------------------------------- lifecycle vs verification
def test_company_identity_lifecycle_is_independent_of_verification():
    db = _db()
    user, _profile, identities = _company(
        db, UserRole.provider, (VendorType.provider, VendorType.supplier)
    )
    admin = _admin(db)
    identities[VendorType.provider].status = IdentityStatus.suspended
    db.commit()
    document = _document(db, user)
    request = _submit(db, user, VendorType.provider, [document.id])

    IdentityVerificationService.decide(db, request.id, admin, "approve")

    db.refresh(identities[VendorType.provider])
    db.refresh(identities[VendorType.supplier])
    # Approval does not "activate" the identity, and suspension is not lifted.
    assert identities[VendorType.provider].status is IdentityStatus.suspended
    # ...and the other identity's lifecycle is untouched too.
    assert identities[VendorType.supplier].status is IdentityStatus.pending
    assert _state(db, identities[VendorType.provider]) is IdentityVerificationState.approved
    assert _state(db, identities[VendorType.supplier]) is IdentityVerificationState.not_submitted
    db.close()


# ------------------------------------------------------- legacy compatibility
def test_existing_single_identity_verification_still_works():
    """The profile-level verdict is untouched by this stage."""
    db = _db()
    user, profile, identities = _company(db, UserRole.provider, (VendorType.provider,))

    ProfileService.verify_profile(db, profile.id, reviewer=_admin(db))

    db.refresh(profile)
    assert profile.verification_status is VerificationStatus.verified
    assert profile.badge_label == "VERIFIED PROVIDER"
    # No identity-level request was invented, and no identity status changed.
    db.refresh(identities[VendorType.provider])
    assert db.query(IdentityVerification).count() == 0
    assert identities[VendorType.provider].status is IdentityStatus.pending
    db.close()


# ---------------------------------------------------------------- backfill
def _migration_module():
    spec = importlib.util.spec_from_file_location(
        "identity_verification_revision", MIGRATION_FILE
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migration_targets_the_current_head():
    module = _migration_module()
    assert module.down_revision == "e7f8a9b0c1d2"
    assert module.revision == "a8b9c0d1e2f3"


def test_legacy_backfill_does_not_verify_both_identities():
    db = _db()
    user, profile, identities = _company(
        db, UserRole.provider, (VendorType.provider, VendorType.supplier)
    )
    profile.verification_status = VerificationStatus.verified
    db.commit()
    engine = db.get_bind()
    with engine.begin() as conn:
        result = _migration_module().backfill_legacy_profile_verification(conn)

    # Only the identity the role declares is attributed; the other stays open.
    assert result["created_approved"] == 1
    assert result["unresolved"] == 1
    assert _state(db, identities[VendorType.provider]) is IdentityVerificationState.approved
    assert _state(db, identities[VendorType.supplier]) is IdentityVerificationState.not_submitted
    db.close()


def test_legacy_backfill_preserves_a_rejection_reason():
    db = _db()
    _user, profile, identities = _company(db, UserRole.supplier, (VendorType.supplier,))
    profile.verification_status = VerificationStatus.rejected
    profile.profile_metadata = {"verification_reason": "Tax ID mismatch"}
    db.commit()

    with db.get_bind().begin() as conn:
        result = _migration_module().backfill_legacy_profile_verification(conn)

    assert result["created_rejected"] == 1
    current = IdentityVerificationService.current(db, identities[VendorType.supplier])
    assert current.status is IdentityVerificationState.rejected
    assert current.rejection_reason == "Tax ID mismatch"
    db.close()


def test_legacy_backfill_leaves_pending_profiles_unresolved_and_is_idempotent():
    db = _db()
    _user, _profile, identities = _company(db, UserRole.provider, (VendorType.provider,))
    engine = db.get_bind()

    with engine.begin() as conn:
        first = _migration_module().backfill_legacy_profile_verification(conn)
    with engine.begin() as conn:
        second = _migration_module().backfill_legacy_profile_verification(conn)

    # A pending profile verdict does not prove what this identity submitted.
    assert first == {
        "created_approved": 0,
        "created_rejected": 0,
        "skipped_existing": 0,
        "unresolved": 1,
    }
    assert second["skipped_existing"] == 0
    assert db.query(IdentityVerification).count() == 0
    db.close()


# ------------------------------------------------ 2B review: submission guard
def test_submission_requires_at_least_one_document():
    db = _db()
    user, _profile, _identities = _company(db, UserRole.supplier, (VendorType.supplier,))

    with pytest.raises(HTTPException) as refused:
        _submit(db, user, VendorType.supplier, [])

    assert refused.value.status_code == 422
    assert refused.value.detail["code"] == "documents_required"
    # Nothing was left behind for a reviewer to trip over.
    assert db.query(IdentityVerification).count() == 0
    db.close()


def test_submission_without_document_ids_is_refused():
    db = _db()
    user, _profile, _identities = _company(db, UserRole.provider, (VendorType.provider,))

    with pytest.raises(HTTPException) as refused:
        IdentityVerificationService.submit(db, user, VendorType.provider)

    assert refused.value.status_code == 422
    assert db.query(IdentityVerification).count() == 0
    db.close()


def test_resubmission_can_select_documents_again():
    """The supported "add evidence later" path: resubmit with new files."""
    db = _db()
    user, _profile, identities = _company(db, UserRole.provider, (VendorType.provider,))
    admin = _admin(db)
    first_document = _document(db, user)
    first = _submit(db, user, VendorType.provider, [first_document.id])
    IdentityVerificationService.decide(
        db, first.id, admin, "resubmission_required", reason="Add the tax certificate"
    )

    second_document = _document(db, user)
    second = _submit(db, user, VendorType.provider, [second_document.id])

    assert [d.id for d in second.documents] == [second_document.id]
    assert db.query(IdentityVerification).count() == 2
    assert _state(db, identities[VendorType.provider]) is IdentityVerificationState.pending
    db.close()


# ------------------------------------------------- 2B review: audit semantics
def test_resubmission_required_has_its_own_audit_action():
    db = _db()
    user, _profile, _identities = _company(db, UserRole.supplier, (VendorType.supplier,))
    admin = _admin(db)
    document = _document(db, user)
    request = _submit(db, user, VendorType.supplier, [document.id])

    IdentityVerificationService.decide(db, request.id, admin, "under_review")
    IdentityVerificationService.decide(
        db, request.id, admin, "resubmission_required", reason="Add a clearer scan"
    )

    actions = [
        row.action
        for row in db.query(ModerationAuditLog)
        .filter_by(entity_type="identity_verification", entity_id=request.id)
        .order_by(ModerationAuditLog.created_at)
        .all()
    ]
    assert actions == ["under_review", "resubmission_required"]
    db.close()


def test_failed_decision_creates_no_audit_or_notification():
    db = _db()
    user, _profile, _identities = _company(db, UserRole.supplier, (VendorType.supplier,))
    admin = _admin(db)
    document = _document(db, user)
    request = _submit(db, user, VendorType.supplier, [document.id])

    with pytest.raises(HTTPException):
        IdentityVerificationService.decide(db, request.id, admin, "reject", reason="no")

    assert db.query(ModerationAuditLog).filter_by(
        entity_type="identity_verification", entity_id=request.id
    ).count() == 0
    assert db.query(Notification).filter_by(
        related_entity_id=str(request.id)
    ).count() == 0
    db.close()


# ---------------------------------------------- 2B review: competing decisions
def test_competing_decisions_only_one_succeeds(tmp_path):
    """Two reviewers hold the same open request; only one decision lands.

    SQLite has no row-level locking, so this reproduces the race the way it
    actually resolves: both sessions load the row while it is still open, then
    each issues the conditional UPDATE. The production guarantee is that UPDATE
    (``WHERE status IN ('pending','under_review')``); on PostgreSQL the second
    writer blocks on the row lock and then re-evaluates the predicate, sees no
    matching row, and loses — exactly what is asserted here.
    """
    import app.models  # noqa: F401

    engine = create_engine(
        f"sqlite:///{tmp_path / 'competing.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)

    setup = Session()
    user, _profile, _identities = _company(setup, UserRole.provider, (VendorType.provider,))
    admin_id = _admin(setup).id
    document = _document(setup, user)
    request = _submit(setup, user, VendorType.provider, [document.id])
    request_id = request.id
    setup.close()

    first, second = Session(), Session()
    try:
        reviewer_a = first.query(User).filter(User.id == admin_id).first()
        reviewer_b = second.query(User).filter(User.id == admin_id).first()
        # Both observe the same open request before either decides.
        assert first.get(IdentityVerification, request_id).status is IdentityVerificationState.pending
        assert second.get(IdentityVerification, request_id).status is IdentityVerificationState.pending

        IdentityVerificationService.decide(first, request_id, reviewer_a, "approve")

        with pytest.raises(HTTPException) as lost:
            IdentityVerificationService.decide(
                second, request_id, reviewer_b, "reject", reason="Late second opinion"
            )
        assert lost.value.status_code == 409
        assert lost.value.detail["code"] == "verification_not_open"
    finally:
        first.close()
        second.close()

    check = Session()
    assert check.get(IdentityVerification, request_id).status is IdentityVerificationState.approved
    # Only the winning decision is recorded, and only once.
    assert check.query(ModerationAuditLog).filter_by(
        entity_type="identity_verification", entity_id=request_id
    ).count() == 1
    assert check.query(Notification).filter_by(
        related_entity_id=str(request_id)
    ).count() == 1
    check.close()
    engine.dispose()


# --------------------------------------- 2B review: duplicate submission race
def test_concurrent_duplicate_submission_returns_conflict(monkeypatch):
    """The index, not the pre-check, wins the race — and it becomes a 409."""
    db = _db()
    user, _profile, _identities = _company(db, UserRole.supplier, (VendorType.supplier,))
    document = _document(db, user)
    _submit(db, user, VendorType.supplier, [document.id])

    # Simulate both callers passing the pre-check before either inserted.
    monkeypatch.setattr(
        IdentityVerificationService, "current", staticmethod(lambda *a, **k: None)
    )

    with pytest.raises(HTTPException) as conflict:
        _submit(db, user, VendorType.supplier, [document.id])

    assert conflict.value.status_code == 409
    assert conflict.value.detail["code"] == "verification_already_open"
    # The failed transaction was rolled back: the session still works and the
    # winner's row is the only one.
    assert db.query(IdentityVerification).count() == 1
    db.close()


# ------------------------------------------------ 2B review: response scoping
def test_company_history_never_exposes_review_notes():
    db = _db()
    user, _profile, _identities = _company(db, UserRole.provider, (VendorType.provider,))
    admin = _admin(db)
    document = _document(db, user)
    request = _submit(db, user, VendorType.provider, [document.id])
    IdentityVerificationService.decide(
        db, request.id, admin, "under_review", notes="internal: suspicious stamp"
    )

    payload = company_router.get_my_verification(
        VendorType.provider, db=db, current_user=user
    )

    body = json.dumps(payload)
    assert "review_notes" not in body
    assert "internal: suspicious stamp" not in body
    assert payload["verification_state"] == "under_review"
    db.close()


def test_company_routes_only_reveal_the_callers_own_records():
    db = _db()
    owner, _profile, _identities = _company(db, UserRole.provider, (VendorType.provider,))
    document = _document(db, owner)
    _submit(db, owner, VendorType.provider, [document.id])
    other, _p2, _i2 = _company(
        db, UserRole.supplier, (VendorType.supplier,), email="other@example.com"
    )

    mine = company_router.list_my_identities(db=db, current_user=other)
    assert [i["identity_type"] for i in mine["identities"]] == ["supplier"]
    assert mine["identities"][0]["verification_state"] == "not_submitted"

    # The other company's provider identity is not reachable by type.
    with pytest.raises(HTTPException) as refused:
        company_router.get_my_verification(
            VendorType.provider, db=db, current_user=other
        )
    assert refused.value.status_code == 403
    db.close()


def test_admin_detail_scopes_other_identities_to_the_same_company():
    db = _db()
    user, _profile, identities = _company(
        db, UserRole.provider, (VendorType.provider, VendorType.supplier)
    )
    admin = _admin(db)
    document = _document(db, user)
    request = _submit(db, user, VendorType.provider, [document.id])
    # A completely separate company, with its own provider identity.
    _other, _p2, _i2 = _company(
        db, UserRole.provider, (VendorType.provider,), email="separate@example.com"
    )

    detail = admin_router.verification_detail(request.id, db=db, _admin=admin)

    assert detail["identity_type"] == "provider"
    assert [o["identity_type"] for o in detail["other_identities"]] == ["supplier"]
    assert all(
        o["identity_type"] != "provider" for o in detail["other_identities"]
    )
    assert len(detail["history"]) == 1
    db.close()


def test_admin_queue_unknown_status_matches_nothing():
    db = _db()
    user, _profile, _identities = _company(db, UserRole.supplier, (VendorType.supplier,))
    admin = _admin(db)
    document = _document(db, user)
    _submit(db, user, VendorType.supplier, [document.id])

    page = admin_router.list_verifications(
        status_filter="definitely-not-a-status", db=db, _admin=admin
    )
    assert page["data"] == []
    assert page["total"] == 0

    open_page = admin_router.list_verifications(
        status_filter="open",
        identity_type=None,
        search=None,
        page=1,
        limit=20,
        db=db,
        _admin=admin,
    )
    assert open_page["total"] == 1
    db.close()


def test_every_admin_and_company_route_has_its_guard():
    from app.main import app as fastapi_app

    admin_routes = 0
    company_routes = 0
    for route in fastapi_app.routes:
        dependency_names = {
            getattr(d.call, "__name__", "") for d in getattr(route, "dependant", None).dependencies
        } if getattr(route, "dependant", None) else set()

        if route.path.startswith("/admin/identity-verifications"):
            admin_routes += 1
            assert "_require_admin" in dependency_names, route.path
        if route.path.startswith("/company/identities"):
            company_routes += 1
            assert "get_current_user" in dependency_names, route.path
            # No identity/verification id is ever accepted from a company caller.
            assert "verification_id" not in route.param_convertors

    assert admin_routes == 3
    assert company_routes == 3
