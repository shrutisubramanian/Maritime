"""Dual-identity foundation: one account, one company, up to two identities.

Covers the model and its constraints, the authorization helper's scoping, and the
migration's deterministic backfill. Nothing here exercises verification,
payments, visibility, ranking or listings: those stay on ``users.role`` until
their own stage, and the tests assert that this foundation changes none of it.
"""

import importlib.util
import uuid
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import CheckConstraint, create_engine, exc, text
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models.company_identity import CompanyIdentity, IdentityOrigin, IdentityStatus
from app.models.profile import Profile, VerificationStatus
from app.models.user import User, UserRole
from app.models.vendor_category import VendorType
from app.services.company_identity_service import CompanyIdentityService
from app.services.vendor_taxonomy_service import VendorTaxonomyService

MIGRATION_FILE = (
    Path(__file__).resolve().parents[1]
    / "alembic" / "versions" / "e7f8a9b0c1d2_company_identities.py"
)


def _db():
    import app.models  # noqa: F401 - registers every mapper

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine)()


def _company(db, role=UserRole.provider, email=None):
    """One account + its single company profile, as registration creates them."""
    user = User(
        email=email or f"{uuid.uuid4().hex}@example.com",
        password_hash="x",
        role=role,
    )
    db.add(user)
    db.flush()
    profile = Profile(user_id=user.id, company_name="Acme Marine")
    db.add(profile)
    db.commit()
    return user, profile


def _identity(db, profile, identity_type, status=IdentityStatus.active, **kwargs):
    identity = CompanyIdentity(
        profile_id=profile.id, identity_type=identity_type, status=status, **kwargs
    )
    db.add(identity)
    db.commit()
    return identity


# ------------------------------------------------------------- possession
def test_company_can_have_a_supplier_identity():
    db = _db()
    _, profile = _company(db, UserRole.supplier)

    identity = _identity(db, profile, VendorType.supplier)

    assert identity.profile_id == profile.id
    assert identity.identity_type is VendorType.supplier
    db.close()


def test_company_can_have_a_provider_identity():
    db = _db()
    _, profile = _company(db, UserRole.provider)

    identity = _identity(db, profile, VendorType.provider)

    assert identity.profile_id == profile.id
    assert identity.identity_type is VendorType.provider
    db.close()


def test_company_can_have_both_identities():
    db = _db()
    _, profile = _company(db, UserRole.provider)

    _identity(db, profile, VendorType.provider)
    _identity(db, profile, VendorType.supplier)

    held = {i.identity_type for i in CompanyIdentityService.identities(db, profile.id)}
    assert held == {VendorType.provider, VendorType.supplier}
    # Still ONE account and ONE company profile.
    assert db.query(Profile).count() == 1
    assert db.query(User).count() == 1
    db.close()


def test_different_companies_can_independently_hold_the_same_identity_type():
    db = _db()
    _, first = _company(db, UserRole.supplier, email="a@example.com")
    _, second = _company(db, UserRole.supplier, email="b@example.com")

    _identity(db, first, VendorType.supplier)
    _identity(db, second, VendorType.supplier)

    assert db.query(CompanyIdentity).filter_by(
        identity_type=VendorType.supplier
    ).count() == 2
    db.close()


# -------------------------------------------------------------- uniqueness
def test_duplicate_supplier_identity_is_rejected():
    db = _db()
    _, profile = _company(db, UserRole.supplier)
    _identity(db, profile, VendorType.supplier)

    db.add(CompanyIdentity(profile_id=profile.id, identity_type=VendorType.supplier))
    with pytest.raises(exc.IntegrityError):
        db.commit()
    db.rollback()
    db.close()


def test_duplicate_provider_identity_is_rejected():
    db = _db()
    _, profile = _company(db, UserRole.provider)
    _identity(db, profile, VendorType.provider)

    db.add(CompanyIdentity(profile_id=profile.id, identity_type=VendorType.provider))
    with pytest.raises(exc.IntegrityError):
        db.commit()
    db.rollback()
    db.close()


# ------------------------------------------------------------- ownership
def test_identity_belongs_to_the_correct_company_profile():
    db = _db()
    _, first = _company(db, UserRole.supplier, email="a@example.com")
    _, second = _company(db, UserRole.provider, email="b@example.com")

    identity = _identity(db, first, VendorType.supplier)

    db.refresh(identity)
    assert identity.profile.id == first.id
    assert identity.profile_id != second.id
    assert CompanyIdentityService.get(db, second.id, VendorType.supplier) is None
    db.close()


def test_existing_user_profile_relationship_remains_valid():
    """One user still owns exactly one profile — this change adds no account."""
    db = _db()
    user, profile = _company(db, UserRole.provider)

    assert profile.user_id == user.id
    assert user.profile.id == profile.id

    db.add(Profile(user_id=user.id, company_name="Second Co"))
    with pytest.raises(exc.IntegrityError):
        db.commit()
    db.rollback()
    db.close()


# --------------------------------------------------------------- isolation
def test_identity_cannot_be_accessed_by_an_unrelated_company():
    db = _db()
    owner, owner_profile = _company(db, UserRole.provider, email="owner@example.com")
    stranger, _ = _company(db, UserRole.provider, email="stranger@example.com")
    identity = _identity(db, owner_profile, VendorType.provider)

    # by id: another company's identity resolves to nothing
    with pytest.raises(HTTPException) as not_found:
        CompanyIdentityService.get_owned(db, stranger, identity.id)
    assert not_found.value.status_code == 404

    # by type: the caller's own (absent) identity is refused, never borrowed
    with pytest.raises(HTTPException) as forbidden:
        CompanyIdentityService.require(db, stranger, VendorType.provider)
    assert forbidden.value.status_code == 403

    # the owner still reaches their own row
    assert CompanyIdentityService.get_owned(db, owner, identity.id).id == identity.id
    assert CompanyIdentityService.require(
        db, owner, VendorType.provider
    ).id == identity.id
    db.close()


def test_holding_one_identity_does_not_grant_the_other():
    db = _db()
    user, profile = _company(db, UserRole.supplier)
    _identity(db, profile, VendorType.supplier)

    assert CompanyIdentityService.has(db, profile.id, VendorType.supplier) is True
    assert CompanyIdentityService.has(db, profile.id, VendorType.provider) is False
    with pytest.raises(HTTPException) as forbidden:
        CompanyIdentityService.require(db, user, VendorType.provider)
    assert forbidden.value.status_code == 403
    db.close()


def test_identity_status_is_independent_of_the_other_identity():
    db = _db()
    _, profile = _company(db, UserRole.provider)

    provider = _identity(db, profile, VendorType.provider, IdentityStatus.suspended)
    supplier = _identity(db, profile, VendorType.supplier, IdentityStatus.active)

    db.refresh(provider)
    db.refresh(supplier)
    assert provider.status is IdentityStatus.suspended
    assert supplier.status is IdentityStatus.active
    db.close()


# ------------------------------------------- existing behaviour unchanged
def test_existing_single_identity_functionality_is_not_broken():
    """Adding an identity touches neither the role nor the profile's state."""
    db = _db()
    user, profile = _company(db, UserRole.provider)
    before_status = profile.verification_status

    _identity(db, profile, VendorType.provider)

    db.refresh(user)
    db.refresh(profile)
    assert user.role is UserRole.provider
    assert profile.verification_status is before_status
    # The existing role-based taxonomy guard still answers from users.role.
    assert VendorTaxonomyService.vendor_type_for_user(user) is VendorType.provider
    db.close()


def test_identity_reaches_the_company_profile_only_through_its_fk():
    """A profile with no identities is valid — identities are never mandatory."""
    db = _db()
    _, profile = _company(db, UserRole.client)

    assert CompanyIdentityService.identities(db, profile.id) == []
    assert db.query(CompanyIdentity).count() == 0
    db.close()


# ------------------------------------------------- database-level rejection
def _raw_insert(engine, profile_id, identity_type="supplier",
                status="active", origin="self_service"):
    """Write straight to the table: no ORM, no Python enum conversion."""
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO company_identities "
                "(id, profile_id, identity_type, status, origin) "
                "VALUES (:id, :profile_id, :identity_type, :status, :origin)"
            ),
            {
                "id": uuid.uuid4().hex,
                "profile_id": profile_id.hex,
                "identity_type": identity_type,
                "status": status,
                "origin": origin,
            },
        )


def test_model_declares_the_database_check_constraints():
    names = {
        c.name
        for c in CompanyIdentity.__table__.constraints
        if isinstance(c, CheckConstraint)
    }
    assert names == {
        "ck_company_identities_identity_type",
        "ck_company_identities_status",
        "ck_company_identities_origin",
    }


def test_database_rejects_an_unknown_identity_type():
    db = _db()
    _, profile = _company(db, UserRole.supplier)

    with pytest.raises(exc.IntegrityError) as rejected:
        _raw_insert(db.get_bind(), profile.id, identity_type="gadget")

    assert "ck_company_identities_identity_type" in str(rejected.value)
    assert db.query(CompanyIdentity).count() == 0
    db.close()


def test_database_rejects_an_unknown_status():
    db = _db()
    _, profile = _company(db, UserRole.provider)

    with pytest.raises(exc.IntegrityError) as rejected:
        _raw_insert(db.get_bind(), profile.id, identity_type="provider",
                    status="dormant")

    assert "ck_company_identities_status" in str(rejected.value)
    assert db.query(CompanyIdentity).count() == 0
    db.close()


def test_database_rejects_an_unknown_origin():
    db = _db()
    _, profile = _company(db, UserRole.supplier)

    with pytest.raises(exc.IntegrityError) as rejected:
        _raw_insert(db.get_bind(), profile.id, origin="guessed_code")

    assert "ck_company_identities_origin" in str(rejected.value)
    assert db.query(CompanyIdentity).count() == 0
    db.close()


def test_database_accepts_every_declared_status_and_origin():
    """The CHECKs are exactly the declared members — no valid value is refused."""
    db = _db()
    engine = db.get_bind()

    for status in ("pending", "active", "suspended", "inactive"):
        _, profile = _company(db, UserRole.supplier)
        _raw_insert(engine, profile.id, status=status)
    for origin in ("self_service", "admin", "backfill_user_role"):
        _, profile = _company(db, UserRole.provider)
        _raw_insert(engine, profile.id, identity_type="provider", origin=origin)

    assert db.query(CompanyIdentity).count() == 7
    db.close()


# --------------------------------------------------------------- backfill
def _migration_module():
    spec = importlib.util.spec_from_file_location(
        "company_identities_revision", MIGRATION_FILE
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _backfill_fixture():
    """A fresh schema plus one account per role, mirroring production shape."""
    import app.models  # noqa: F401

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    db = Session()

    supplier, supplier_profile = _company(db, UserRole.supplier, "s@example.com")
    provider, provider_profile = _company(db, UserRole.provider, "p@example.com")
    _client, client_profile = _company(db, UserRole.client, "c@example.com")
    _admin, admin_profile = _company(db, UserRole.admin, "a@example.com")
    return engine, db, {
        "supplier": supplier_profile,
        "provider": provider_profile,
        "client": client_profile,
        "admin": admin_profile,
    }


def test_backfill_creates_only_the_identity_the_account_declares():
    engine, db, profiles = _backfill_fixture()
    module = _migration_module()

    with engine.begin() as conn:
        result = module.backfill_deterministic_identities(conn)

    # supplier + provider get their home identity; client + admin are unresolved.
    assert result == {"created": 2, "skipped_existing": 0, "unresolved": 2}

    rows = {r.profile_id: r for r in db.query(CompanyIdentity).all()}
    assert set(rows) == {profiles["supplier"].id, profiles["provider"].id}

    supplier_identity = rows[profiles["supplier"].id]
    assert supplier_identity.identity_type is VendorType.supplier
    assert supplier_identity.status is IdentityStatus.active
    assert supplier_identity.origin is IdentityOrigin.backfill_user_role

    provider_identity = rows[profiles["provider"].id]
    assert provider_identity.identity_type is VendorType.provider

    # A provider is NOT given a supplier identity just because it might supply.
    assert not any(
        r.identity_type is VendorType.supplier and r.profile_id == profiles["provider"].id
        for r in rows.values()
    )
    db.close()
    engine.dispose()


def test_backfill_leaves_unresolved_companies_without_identities():
    engine, db, profiles = _backfill_fixture()
    module = _migration_module()

    with engine.begin() as conn:
        module.backfill_deterministic_identities(conn)

    for unresolved in ("client", "admin"):
        assert (
            db.query(CompanyIdentity)
            .filter_by(profile_id=profiles[unresolved].id)
            .count()
            == 0
        )
    db.close()
    engine.dispose()


def test_backfill_is_idempotent():
    engine, db, _profiles = _backfill_fixture()
    module = _migration_module()

    with engine.begin() as conn:
        first = module.backfill_deterministic_identities(conn)
    with engine.begin() as conn:
        second = module.backfill_deterministic_identities(conn)

    assert first["created"] == 2
    assert second == {"created": 0, "skipped_existing": 2, "unresolved": 2}
    assert db.query(CompanyIdentity).count() == 2
    db.close()
    engine.dispose()


def test_backfill_skips_a_profile_whose_user_is_missing():
    """A dangling profile is unresolved, not guessed at."""
    import app.models  # noqa: F401

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    with engine.begin() as conn:
        conn.execute(
            Base.metadata.tables["profiles"].insert(),
            {"id": uuid.uuid4(), "user_id": uuid.uuid4(), "years_experience": 0},
        )

    module = _migration_module()
    with engine.begin() as conn:
        result = module.backfill_deterministic_identities(conn)
        identities = conn.execute(
            Base.metadata.tables["company_identities"].select()
        ).fetchall()

    assert result == {"created": 0, "skipped_existing": 0, "unresolved": 1}
    assert identities == []
    engine.dispose()


def test_backfill_migration_targets_the_current_head():
    module = _migration_module()
    assert module.down_revision == "f2b3c4d5e6a7"
    assert module.revision == "e7f8a9b0c1d2"
