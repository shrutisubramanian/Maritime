"""Marketplace service coverage uses real ports and never invents any.

Rules these tests pin:

  * a listing's explicit port is always preserved as its coverage;
  * a listing with no explicit port falls back to the provider profile's
    configured ports (``Profile.ports_served`` — the same coverage the company
    profile shows);
  * no profile coverage means zero ports, not a guessed one;
  * duplicate ports (same spelling in another case, padded, or repeated) are
    reported once, and ``ports_covered`` always equals ``len(ports)``;
  * the port filter, category totals, service detail and port availability all
    agree with the card.
"""
import os
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.database import Base, get_db
from app.main import app
from app.models.profile import Profile, VerificationStatus
from app.models.service import Service, ServiceListingStatus
from app.models.user import User, UserRole
from entitlement_helpers import grant_marketplace_access

engine = None
TestingSessionLocal = None
_TEMP_DB_PATH = None
TMP_DB_NAME = "test_marketplace_port_fallback_test.db"


def override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(scope="module", autouse=True)
def setup_db(tmp_path_factory):
    global engine, TestingSessionLocal, _TEMP_DB_PATH

    _MISSING = object()
    previous_override = app.dependency_overrides.get(get_db, _MISSING)
    temp_engine = None
    try:
        db_path = tmp_path_factory.mktemp("marketplace_port_fallback") / TMP_DB_NAME
        _TEMP_DB_PATH = Path(db_path).resolve()

        temp_engine = create_engine(
            f"sqlite:///{db_path}",
            connect_args={"check_same_thread": False},
        )
        temp_session_local = sessionmaker(
            autocommit=False, autoflush=False, bind=temp_engine
        )
        Base.metadata.create_all(bind=temp_engine)

        engine = temp_engine
        TestingSessionLocal = temp_session_local
        app.dependency_overrides[get_db] = override_get_db
        yield
    finally:
        try:
            if previous_override is _MISSING:
                app.dependency_overrides.pop(get_db, None)
            else:
                app.dependency_overrides[get_db] = previous_override
        finally:
            try:
                if temp_engine is not None:
                    temp_engine.dispose()
            finally:
                engine = None
                TestingSessionLocal = None
                _TEMP_DB_PATH = None


def _token(user: User) -> dict:
    tok = jwt.encode(
        {"sub": str(user.id)}, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM
    )
    return {"Authorization": f"Bearer {tok}"}


def _user(db, role, company, prefix="u"):
    user = User(
        email=f"{uuid.uuid4().hex[:8]}_{prefix}@example.com",
        password_hash="x",
        role=role,
        full_name=company,
        is_verified=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


@pytest.fixture(scope="module")
def buyer():
    db = TestingSessionLocal()
    try:
        user = _user(db, UserRole.client, "Coverage Buyer Co", "buyer")
        grant_marketplace_access(db, user)
        headers = _token(user)
    finally:
        db.close()
    return TestClient(app), headers


def _provider(db, company, ports, prefix="prov"):
    user = _user(db, UserRole.provider, company, prefix)
    profile = Profile(
        user_id=user.id,
        company_name=company,
        verification_status=VerificationStatus.verified,
        ports_served=ports,
    )
    db.add(profile)
    db.commit()
    db.refresh(profile)
    return user, profile


def _service(db, provider_id, name, port_id=None, days=30):
    now = datetime.utcnow()
    row = Service(
        provider_id=provider_id,
        name=name,
        service_id=name.lower().replace(" ", "_"),
        port_id=port_id,
        category="Inspection & Survey",
        description=f"{name} inspection.",
        is_active=True,
        status=ServiceListingStatus.approved,
        published_at=now,
        expires_at=now + timedelta(days=days),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _card(client, headers, service_name, company):
    resp = client.get(
        "/marketplace/services",
        params={"search": service_name, "limit": 50},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    matches = [
        c
        for c in resp.json()["data"]
        if c["service_name"] == service_name and c["company_name"] == company
    ]
    assert len(matches) == 1, f"expected one card for {company}/{service_name}"
    return matches[0]


class TestExplicitListingPort:
    def test_explicit_port_wins_over_profile_coverage(self, buyer):
        client, headers = buyer
        db = TestingSessionLocal()
        try:
            provider, _ = _provider(
                db,
                "Explicit Port Marine",
                ["Mumbai", "Chennai"],
                prefix="explicit",
            )
            _service(db, provider.id, "Explicit Hull Audit", port_id="Kochi")
        finally:
            db.close()

        card = _card(client, headers, "Explicit Hull Audit", "Explicit Port Marine")
        assert card["ports_covered"] == 1 == len(card["ports"])
        assert [p["port_name"] for p in card["ports"]] == ["Kochi"]
        assert card["ports"][0]["provider_count"] == 1
        assert card["preview_ports"] == ["Kochi"]


class TestProfileFallback:
    def test_missing_listing_port_uses_all_profile_ports(self, buyer):
        client, headers = buyer
        db = TestingSessionLocal()
        try:
            provider, profile = _provider(
                db,
                "Fallback Coverage Co",
                ["Mumbai", "Chennai"],
                prefix="fallback",
            )
            _service(db, provider.id, "Fallback Engine Survey", port_id=None)
            profile_id = profile.id
        finally:
            db.close()

        card = _card(client, headers, "Fallback Engine Survey", "Fallback Coverage Co")
        assert [p["port_name"] for p in card["ports"]] == ["Chennai", "Mumbai"]
        assert card["ports_covered"] == 2 == len(card["ports"])
        assert card["preview_ports"] == ["Chennai", "Mumbai"]
        assert all(p["provider_count"] == 1 for p in card["ports"])

        # Service detail aggregates the same coverage.
        detail = client.get(
            "/marketplace/services/aggregate/Fallback Engine Survey", headers=headers
        )
        assert detail.status_code == 200, detail.text
        body = detail.json()
        assert body["exists"] is True
        assert body["ports_covered"] == 2 == len(body["port_coverage"])
        assert [p["port_name"] for p in body["port_coverage"]] == ["Chennai", "Mumbai"]
        assert any(p["provider_count"] == 1 for p in body["port_coverage"])

        # Port-specific availability agrees with the coverage shown.
        chennai = client.get(
            "/marketplace/services/aggregate/Fallback Engine Survey/availability",
            params={"port": "Chennai"},
            headers=headers,
        )
        assert chennai.status_code == 200, chennai.text
        assert chennai.json()["available"] is True
        assert str(profile_id) in {p["id"] for p in chennai.json()["providers"]}

        kochi = client.get(
            "/marketplace/services/aggregate/Fallback Engine Survey/availability",
            params={"port": "Kochi"},
            headers=headers,
        )
        assert kochi.json()["available"] is False
        assert kochi.json()["provider_count"] == 0

        # Category totals report the same port list (never a duplicate).
        groups = client.get("/marketplace/category-groups", headers=headers)
        assert groups.status_code == 200, groups.text
        services = [
            s
            for group in groups.json()["data"]
            for s in group["services"]
            if s["name"] == "Fallback Engine Survey"
        ]
        assert services and services[0]["ports_covered"] == 2
        assert services[0]["ports"] == ["Chennai", "Mumbai"]

    def test_missing_listing_port_without_profile_coverage_is_empty(self, buyer):
        client, headers = buyer
        db = TestingSessionLocal()
        try:
            no_ports, _ = _provider(db, "Empty Coverage Co", [], prefix="empty")
            _service(db, no_ports.id, "Empty Coverage Survey", port_id=None)

            none_ports, _ = _provider(db, "None Coverage Co", None, prefix="none")
            _service(db, none_ports.id, "None Coverage Survey", port_id=None)
        finally:
            db.close()

        for service_name, company in (
            ("Empty Coverage Survey", "Empty Coverage Co"),
            ("None Coverage Survey", "None Coverage Co"),
        ):
            card = _card(client, headers, service_name, company)
            assert card["ports"] == []
            assert card["ports_covered"] == 0 == len(card["ports"])
            assert card["preview_ports"] == []

    def test_duplicate_profile_ports_are_collapsed(self, buyer):
        client, headers = buyer
        db = TestingSessionLocal()
        try:
            provider, _ = _provider(
                db,
                "Duplicate Ports Co",
                ["Mumbai", "mumbai", " Mumbai ", "", "Chennai", "CHENNAI"],
                prefix="dupe",
            )
            _service(db, provider.id, "Duplicate Ports Survey", port_id=None)
            _service(
                db,
                provider.id,
                "Blank Port Treated As Missing",
                port_id="   ",
            )
        finally:
            db.close()

        card = _card(client, headers, "Duplicate Ports Survey", "Duplicate Ports Co")
        names = [p["port_name"] for p in card["ports"]]
        assert names == ["Chennai", "Mumbai"]
        assert card["ports_covered"] == 2 == len(card["ports"])

        # A whitespace-only explicit port counts as missing, same fallback.
        blank = _card(
            client, headers, "Blank Port Treated As Missing", "Duplicate Ports Co"
        )
        assert [p["port_name"] for p in blank["ports"]] == ["Chennai", "Mumbai"]
        assert blank["ports_covered"] == 2 == len(blank["ports"])

    def test_shared_fallback_port_counts_distinct_providers(self, buyer):
        client, headers = buyer
        db = TestingSessionLocal()
        try:
            one, _ = _provider(db, "Shared Port One", ["Mumbai"], prefix="share1")
            two, _ = _provider(db, "Shared Port Two", ["Mumbai", "mumbai"], prefix="share2")
            _service(db, one.id, "Shared Fallback Survey", port_id=None)
            _service(db, two.id, "Shared Fallback Survey", port_id=None)
        finally:
            db.close()

        detail = client.get(
            "/marketplace/services/aggregate/Shared Fallback Survey", headers=headers
        )
        assert detail.status_code == 200, detail.text
        body = detail.json()
        assert body["ports_covered"] == 1 == len(body["port_coverage"])
        assert body["port_coverage"] == [{"port_name": "Mumbai", "provider_count": 2}]

        # Each company's own card still shows one provider (itself).
        for company in ("Shared Port One", "Shared Port Two"):
            card = _card(client, headers, "Shared Fallback Survey", company)
            assert card["ports_covered"] == 1
            assert card["ports"] == [{"port_name": "Mumbai", "provider_count": 1}]


class TestPortFilter:
    def test_filter_matches_fallback_coverage_and_explicit_ports(self, buyer):
        client, headers = buyer
        db = TestingSessionLocal()
        try:
            fallback_provider, _ = _provider(
                db, "Filter Fallback Co", ["Mumbai", "Chennai"], prefix="filter1"
            )
            _service(db, fallback_provider.id, "Filter Fallback Survey", port_id=None)

            explicit_provider, _ = _provider(
                db, "Filter Explicit Co", ["Mumbai"], prefix="filter2"
            )
            _service(
                db, explicit_provider.id, "Filter Explicit Survey", port_id="Kochi"
            )
        finally:
            db.close()

        def companies(port):
            resp = client.get(
                "/marketplace/services",
                params={"port": port, "limit": 50},
                headers=headers,
            )
            assert resp.status_code == 200, resp.text
            return {
                c["company_name"]
                for c in resp.json()["data"]
                if c["service_name"] in {"Filter Fallback Survey", "Filter Explicit Survey"}
            }

        assert companies("chennai") == {"Filter Fallback Co"}
        assert companies("Mumbai") == {"Filter Fallback Co"}
        # Explicit listing coverage is not widened by unrelated profile ports.
        assert companies("kochi") == {"Filter Explicit Co"}
        assert companies("Kolkata") == set()
