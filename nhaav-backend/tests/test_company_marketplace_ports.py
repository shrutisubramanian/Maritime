"""
Head-office ports, "other ports" and the company brochure.

The rules these tests protect:

  * the port catalogue is real database state, seeded with the Indian seaport
    list, and an admin can add a missing port during verification;
  * a company's HEAD OFFICE must be a catalogue port, and it is stored in its
    canonical form no matter how it was typed;
  * the marketplace port filter matches HEAD OFFICE ONLY — the other ports a
    company works in are profile information and never create extra discovery
    entries;
  * a brochure is a PDF of at most 15 MB, and it is served only while the
    company is still discoverable.
"""
import hashlib
import os
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
import jwt
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.database import Base, get_db
from app.main import app
from app.models.profile import Profile, VerificationStatus
from app.models.profile_visibility import (
    ProfileVisibility,
    ProfileVisibilityPlan,
    ProfileVisibilityStatus,
)
from app.models.service_category import ServiceCategory
from app.models.user import User, UserRole
from app.services.port_catalogue_service import DEFAULT_PORTS
from entitlement_helpers import grant_marketplace_access

# The database is a temporary file under pytest's tmp_path_factory. The engine
# and the session factory are bound to it inside setup_db, before seeding, so no
# engine exists at import time and the protected ./test_company_marketplace_ports.db
# file is never opened, changed or deleted.
TMP_DB_NAME = "company_marketplace_ports_test.db"
engine = None  # type: ignore[assignment]
TestingSessionLocal = None  # type: ignore[assignment]
_TEMP_DB_PATH = None

# The fixed database file this module must never create or modify. Its parent is
# the backend root, which is the directory pytest runs from.
LEGACY_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "test_company_marketplace_ports.db",
)
# Recorded baseline of the fixed file, read read-only before the change, so any
# write by a test fails the safety check in TestDatabaseIsolation.
LEGACY_DB_SHA256 = "18D59D6794474F5BE98DF0E79705B6A79CBC1FDBE8608E412631C5818D847981"
LEGACY_DB_SIZE = 851968


def override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(scope="module", autouse=True)
def setup_db(tmp_path_factory):
    """Bind the module, and all its tests, to one temporary SQLite database.

    The module shares one database on purpose, so the seeded state stays
    visible across tests. Teardown restores the exact previous get_db override,
    disposes the temporary engine and clears the module globals, even when a
    test fails.
    """
    global engine, TestingSessionLocal, _TEMP_DB_PATH

    # Read before anything is installed, so teardown restores the exact previous
    # state, including "there was no override".
    _MISSING = object()
    previous = app.dependency_overrides.get(get_db, _MISSING)

    try:
        db_path = tmp_path_factory.mktemp("company_marketplace_ports") / TMP_DB_NAME
        _TEMP_DB_PATH = Path(db_path).resolve()
        assert str(_TEMP_DB_PATH) != os.path.abspath(LEGACY_DB_PATH), (
            "Fixture must not use the fixed legacy database path"
        )
        engine = create_engine(
            f"sqlite:///{db_path}",
            connect_args={"check_same_thread": False},
        )
        TestingSessionLocal = sessionmaker(
            autocommit=False, autoflush=False, bind=engine
        )
        Base.metadata.create_all(bind=engine)
        # Installed here, before any TestClient request, never at import time.
        app.dependency_overrides[get_db] = override_get_db

        yield
    finally:
        try:
            if previous is _MISSING:
                app.dependency_overrides.pop(get_db, None)
            else:
                app.dependency_overrides[get_db] = previous
        finally:
            try:
                if engine is not None:
                    engine.dispose()
            finally:
                engine = None
                TestingSessionLocal = None
                _TEMP_DB_PATH = None


@pytest.fixture(scope="module")
def api(setup_db):
    return TestClient(app)


def _token(user: User) -> dict:
    tok = jwt.encode({"sub": str(user.id)}, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)
    return {"Authorization": f"Bearer {tok}"}


def _user(db, role, company, verified=True, email_prefix="u"):
    user = User(
        email=f"{uuid.uuid4().hex[:8]}_{email_prefix}@nhaav.test",
        password_hash="x",
        role=role,
        full_name=company,
        is_verified=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    db.add(
        Profile(
            user_id=user.id,
            company_name=company,
            verification_status=(
                VerificationStatus.verified if verified else VerificationStatus.pending
            ),
        )
    )
    db.commit()
    return user


def _buyer(db):
    buyer = _user(db, UserRole.client, "Port Buyer", email_prefix="client")
    grant_marketplace_access(db, buyer)
    return buyer


def _provider(db, company, head_office=None, other_ports=None, verified=True, paid=True):
    user = _user(db, UserRole.provider, company, verified=verified, email_prefix="vendor")
    profile = db.query(Profile).filter(Profile.user_id == user.id).first()
    profile.head_office = head_office
    profile.ports_served = other_ports or []
    db.commit()
    if paid:
        now = datetime.utcnow()
        db.add(
            ProfileVisibility(
                profile_id=profile.id,
                owner_user_id=profile.user_id,
                plan=ProfileVisibilityPlan.monthly,
                period_days=30,
                base_amount_paise=100_000,
                gst_rate_percent=18,
                gst_amount_paise=18_000,
                total_amount_paise=118_000,
                utr=f"UTR{uuid.uuid4().hex[:10].upper()}",
                payment_date=now,
                receipt_path="uploads/payment_receipts/test.pdf",
                receipt_filename="test.pdf",
                status=ProfileVisibilityStatus.VERIFIED,
                starts_at=now,
                expires_at=now + timedelta(days=30),
            )
        )
        db.commit()
    return user, profile


def _seed_category(db):
    if db.query(ServiceCategory).filter(ServiceCategory.name == "Underwater Hull Cleaning").first() is None:
        db.add(ServiceCategory(name="Underwater Hull Cleaning", category_group="Hull & Underwater"))
        db.commit()


class TestPortCatalogue:
    def test_catalogue_is_seeded_with_the_indian_seaport_list(self, api):
        db = TestingSessionLocal()
        buyer = _buyer(db)
        resp = api.get("/ports", headers=_token(buyer))
        db.close()

        assert resp.status_code == 200
        names = {row["name"] for row in resp.json()["data"]}
        # Ports from the reference map, including the intermediate ones that
        # were missing before this change.
        for expected in (
            "Kandla", "Mumbai", "JNPT", "Mormugao", "New Mangalore", "Cochin",
            "Tuticorin", "Chennai", "Ennore", "Visakhapatnam", "Paradip", "Haldia",
            "Okha", "Bhavnagar", "Bharuch", "Surat", "Veraval", "Ratnagiri",
            "Kozhikode", "Alappuzha", "Karaikal", "Nagapattinam", "Machilipatnam",
        ):
            assert expected in names, expected

    def test_every_default_port_is_unique(self):
        names = [row[0].strip().lower() for row in DEFAULT_PORTS]
        assert len(names) == len(set(names))

    def test_ports_endpoint_requires_authentication(self, api):
        assert api.get("/ports").status_code in (401, 403)

    def test_only_an_admin_can_add_a_port(self, api):
        db = TestingSessionLocal()
        vendor, _ = _provider(db, "No Port Rights Ltd", head_office="Mumbai", paid=False)
        payload = {"name": "Kollam", "state": "Kerala"}
        assert api.post("/ports", json=payload, headers=_token(vendor)).status_code == 403

        admin = _user(db, UserRole.admin, "Nhaav Admin", email_prefix="admin")
        headers = _token(admin)
        created = api.post("/ports", json=payload, headers=headers)
        assert created.status_code == 201, created.text
        assert created.json()["name"] == "Kollam"

        # Duplicates (including an alias of an existing port) are refused.
        assert api.post("/ports", json=payload, headers=headers).status_code == 409
        assert (
            api.post("/ports", json={"name": "Nhava Sheva"}, headers=headers).status_code
            == 409
        )
        # And the new port is immediately selectable by vendors.
        listed = api.get("/ports", headers=headers).json()["data"]
        assert "Kollam" in {row["name"] for row in listed}
        db.close()


class TestVendorHeadOffice:
    def test_head_office_is_canonicalised_from_any_alias(self, api):
        db = TestingSessionLocal()
        vendor, profile = _provider(db, "Alias Marine", paid=False)
        headers = _token(vendor)

        resp = api.put("/profiles/me", json={"head_office": "nhava sheva"}, headers=headers)
        assert resp.status_code == 200, resp.text
        db.refresh(profile)
        assert profile.head_office == "JNPT"

        # An update to the other ports canonicalises and de-duplicates them too.
        resp = api.put(
            "/profiles/me",
            json={"ports_served": ["cochin", "Kochi", "Chennai", ""]},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        db.refresh(profile)
        assert profile.ports_served == ["Cochin", "Chennai"]
        db.close()

    def test_unknown_head_office_is_refused(self, api):
        db = TestingSessionLocal()
        vendor, profile = _provider(db, "Wrong Port Ltd", head_office="Mumbai", paid=False)
        resp = api.put(
            "/profiles/me",
            json={"head_office": "Atlantis Deep Harbour"},
            headers=_token(vendor),
        )
        assert resp.status_code == 400
        assert resp.json()["detail"]["code"] == "unknown_port"
        db.refresh(profile)
        assert profile.head_office == "Mumbai"  # unchanged
        db.close()


class TestMarketplacePortFilter:
    def test_filter_uses_head_office_only(self, api):
        db = TestingSessionLocal()
        _seed_category(db)
        buyer = _buyer(db)
        vendor, profile = _provider(
            db,
            "Based In Mumbai Marine",
            head_office="Mumbai",
            other_ports=["Cochin", "Chennai", "Visakhapatnam"],
        )
        # Give it a live capability so nothing else filters it out.
        resp = api.put(
            "/profiles/me",
            json={
                "primary_category": "Hull & Underwater",
                "subcategories": ["Underwater Hull Cleaning"],
            },
            headers=_token(vendor),
        )
        assert resp.status_code == 200, resp.text

        headers = _token(buyer)

        def names(port):
            result = api.get(
                "/marketplace/companies",
                params={"vendor_type": "provider", "port": port, "limit": 50},
                headers=headers,
            )
            assert result.status_code == 200, result.text
            return {card["company_name"] for card in result.json()["data"]}

        assert "Based In Mumbai Marine" in names("Mumbai")
        # The other ports it merely works in must NOT surface the company.
        for other in ("Cochin", "Chennai", "Visakhapatnam"):
            assert "Based In Mumbai Marine" not in names(other), other

        # And the profile itself still advertises the wider coverage.
        cards = api.get(
            "/marketplace/companies",
            params={"vendor_type": "provider", "port": "Mumbai"},
            headers=headers,
        ).json()["data"]
        card = next(c for c in cards if c["company_name"] == "Based In Mumbai Marine")
        assert card["head_office"] == "Mumbai"
        assert set(card["ports"]) == {"Cochin", "Chennai", "Visakhapatnam"}
        db.close()


PDF_MIN = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


class TestCompanyBrochure:
    def _upload(self, api, user, content, filename="brochure.pdf", content_type="application/pdf"):
        return api.put(
            "/profiles/me/brochure",
            files={"file": (filename, content, content_type)},
            headers=_token(user),
        )

    def test_only_pdf_under_the_limit_is_accepted(self, api, tmp_path, monkeypatch):
        # The brochure is stored through the storage backend (key
        # brochures/<profile-id>.pdf) under UPLOAD_DIR for the local backend.
        from app.services import storage_service

        monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
        monkeypatch.setattr(settings, "STORAGE_BACKEND", "local")
        monkeypatch.setattr(settings, "PROFILE_BROCHURE_MAX_BYTES", 1024)
        storage_service.reset_storage_backend_cache()
        db = TestingSessionLocal()
        vendor, profile = _provider(db, "Brochure Marine", head_office="Mumbai", paid=False)

        not_pdf = self._upload(api, vendor, b"<html>not a pdf</html>", "brochure.pdf")
        assert not_pdf.status_code == 400
        assert not_pdf.json()["detail"]["code"] == "brochure_not_a_pdf"

        wrong_type = self._upload(api, vendor, PDF_MIN, "notes.txt", "text/plain")
        assert wrong_type.status_code == 400
        assert wrong_type.json()["detail"]["code"] == "brochure_must_be_pdf"

        too_big = self._upload(api, vendor, PDF_MIN + b"x" * 2000)
        assert too_big.status_code == 413
        assert too_big.json()["detail"]["code"] == "brochure_too_large"

        ok = self._upload(api, vendor, PDF_MIN)
        assert ok.status_code == 200, ok.text
        assert ok.json()["status"] == "success"
        assert ok.json()["brochure"]["filename"] == "brochure.pdf"
        db.refresh(profile)
        assert profile.brochure_path and profile.brochure_path.endswith(".pdf")
        assert profile.brochure_size_bytes == len(PDF_MIN)

        # Replacing keeps exactly one stored object for the company.
        second = self._upload(api, vendor, PDF_MIN, "brochure-v2.pdf")
        assert second.status_code == 200, second.text
        assert len([p for p in tmp_path.rglob("*.pdf") if p.is_file()]) == 1

        removed = api.delete("/profiles/me/brochure", headers=_token(vendor))
        assert removed.status_code == 200
        db.refresh(profile)
        assert profile.brochure_path is None
        db.close()

    def test_clients_cannot_attach_a_company_brochure(self, api):
        db = TestingSessionLocal()
        client = _buyer(db)
        resp = self._upload(api, client, PDF_MIN)
        assert resp.status_code == 403
        db.close()

    def test_download_requires_discovery(self, api, tmp_path, monkeypatch):
        monkeypatch.setattr(settings, "PROFILE_BROCHURE_DIR", str(tmp_path))
        db = TestingSessionLocal()
        buyer = _buyer(db)
        # Approved and paid: the buyer can download it.
        listed_vendor, listed_profile = _provider(
            db, "Listed Brochure Co", head_office="Mumbai", paid=True
        )
        assert self._upload(api, listed_vendor, PDF_MIN).status_code == 200

        # Verified but NOT paid: not discoverable, so no download even with the id.
        unlisted_vendor, unlisted_profile = _provider(
            db, "Unlisted Brochure Co", head_office="Mumbai", paid=False
        )
        assert self._upload(api, unlisted_vendor, PDF_MIN).status_code == 200

        headers = _token(buyer)
        ok = api.get(f"/marketplace/companies/{listed_profile.id}/brochure", headers=headers)
        assert ok.status_code == 200
        assert ok.content.startswith(b"%PDF-")

        blocked = api.get(
            f"/marketplace/companies/{unlisted_profile.id}/brochure", headers=headers
        )
        assert blocked.status_code == 404

        anonymous = api.get(f"/marketplace/companies/{listed_profile.id}/brochure")
        assert anonymous.status_code in (401, 403)
        db.close()

    def test_company_profile_exposes_brochure_metadata_only(self, api, tmp_path, monkeypatch):
        monkeypatch.setattr(settings, "PROFILE_BROCHURE_DIR", str(tmp_path))
        db = TestingSessionLocal()
        buyer = _buyer(db)
        vendor, profile = _provider(db, "Meta Brochure Co", head_office="Kandla", paid=True)
        assert self._upload(api, vendor, PDF_MIN).status_code == 200

        resp = api.get(
            f"/marketplace/companies/{profile.id}", headers=_token(buyer)
        )
        assert resp.status_code == 200, resp.text
        brochure = resp.json()["brochure"]
        assert brochure["filename"] == "brochure.pdf"
        assert brochure["download_url"].endswith(f"/marketplace/companies/{profile.id}/brochure")
        # Never the storage path.
        assert "path" not in brochure
        db.close()


class TestDatabaseIsolation:
    """The module must run on a temporary database, never on the fixed file."""

    def test_engine_points_to_temporary_db_and_legacy_file_is_untouched(self):
        active_path = Path(engine.url.database).resolve()
        assert _TEMP_DB_PATH is not None, "setup_db did not bind a temporary database"
        assert active_path == _TEMP_DB_PATH, f"Engine uses {active_path}"
        assert active_path.name == TMP_DB_NAME
        assert active_path.exists()
        assert active_path != Path(LEGACY_DB_PATH).resolve()

        # The FastAPI dependency override must yield a session on that engine.
        override_fn = app.dependency_overrides.get(get_db)
        assert override_fn is not None, "FastAPI get_db override is missing"
        generator = override_fn()
        session = next(generator)
        try:
            assert session.bind.url == engine.url
        finally:
            generator.close()

        # The fixed file must still exist and match its recorded baseline.
        assert os.path.exists(LEGACY_DB_PATH), "Legacy DB file should still exist (untouched)"
        assert os.path.getsize(LEGACY_DB_PATH) == LEGACY_DB_SIZE, (
            f"Legacy DB size changed: {os.path.getsize(LEGACY_DB_PATH)} != {LEGACY_DB_SIZE}"
        )
        with open(LEGACY_DB_PATH, "rb") as handle:
            digest = hashlib.sha256(handle.read()).hexdigest().upper()
        assert digest == LEGACY_DB_SHA256, (
            f"Legacy DB content changed: {digest} != {LEGACY_DB_SHA256}"
        )
