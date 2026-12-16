"""
H4 regression tests — provider/supplier search crashes on `skill` filter.

Finding (Enterprise Readiness Report): ProfileService.search_providers /
search_suppliers filtered on `Profile.skills`, which did not exist on the
model. Any GET /profiles/providers?skill=... raised AttributeError -> 500.
The frontend (providers.ts / marketplace pages) exposes this filter.

Fix under test:
  * Profile.skills JSON column added (model + schema + migration
    b5a6c7d8e9f4)
  * skill filter now cast(Profile.skills, String).ilike(...) — same
    convention as the `port` filter, case-insensitive, portable
  * skills persist via the normal profile create/update API path
"""
import hashlib
import os
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.main import app
from app.database import Base, get_db
from app.models.user import User, UserRole
from app.models.profile import Profile, VerificationStatus
from app.utils.password import hash_password

# The database is a temporary file under pytest's tmp_path_factory. The engine
# and the session factory are bound to it inside setup_db, so no engine exists
# at import time and the protected ./test_h4_skills.db file is never opened,
# changed or deleted.
TMP_DB_NAME = "test_h4_skills_test.db"
engine = None  # type: ignore[assignment]
TestingSessionLocal = None  # type: ignore[assignment]
_TEMP_DB_PATH = None

# The fixed database file this module must never create or modify. Its parent is
# the backend root, which is the directory pytest runs from.
LEGACY_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "test_h4_skills.db",
)
# Recorded baseline of the fixed file, read read-only before the change, so any
# write by a test fails the safety check in TestDatabaseIsolation.
LEGACY_DB_SHA256 = "5E5452C4273F8592BCF8486C03F4BBAF8DF06F1B99A68DA4568F63A1A2F12FB9"
LEGACY_DB_SIZE = 843776


def override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(scope="module", autouse=True)
def setup_db(tmp_path_factory):
    """Bind the module, and all its tests, to one temporary SQLite database.

    The module shares one database on purpose: the five seeded users, their
    roles, skills, verification status and tokens must stay visible to all eight
    tests. Teardown restores the exact previous get_db override, disposes the
    temporary engine and clears the module globals, even when setup or a test
    fails.
    """
    global engine, TestingSessionLocal, _TEMP_DB_PATH

    # Read before anything is installed, so teardown restores the exact previous
    # state, including "there was no override".
    _MISSING = object()
    previous = app.dependency_overrides.get(get_db, _MISSING)

    try:
        db_path = tmp_path_factory.mktemp("h4_skills") / TMP_DB_NAME
        _TEMP_DB_PATH = Path(db_path).resolve()
        assert str(_TEMP_DB_PATH) != os.path.abspath(LEGACY_DB_PATH), (
            "Fixture must not use the fixed legacy database path"
        )
        # Same SQLite setting as before: the TestClient runs in other threads.
        # The temporary file starts empty, so create_all builds a clean schema.
        engine = create_engine(
            f"sqlite:///{db_path}",
            connect_args={"check_same_thread": False},
        )
        TestingSessionLocal = sessionmaker(
            autocommit=False, autoflush=False, bind=engine
        )
        Base.metadata.create_all(bind=engine)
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


client = TestClient(app)

PASSWORD = "Password123!"


def _make_user(email: str, role: UserRole, skills=None) -> tuple[User, Profile]:
    db = TestingSessionLocal()
    try:
        # Public marketplace search is verified-only; these fixtures exercise
        # the skill filter, so they must be eligible for public discovery.
        user = User(
            email=email,
            password_hash=hash_password(PASSWORD),
            role=role,
            full_name=f"User {email}",
            is_verified=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        profile = Profile(
            user_id=user.id,
            company_name=f"Co {email}",
            skills=skills or [],
            verification_status=VerificationStatus.verified,
        )
        db.add(profile)
        db.commit()
        db.refresh(profile)
        return user, profile
    finally:
        db.close()


def _token(email: str) -> str:
    res = client.post("/auth/login", json={"email": email, "password": PASSWORD})
    assert res.status_code == 200, res.text
    return res.json()["access_token"]


@pytest.fixture(scope="module")
def seeded():
    _make_user("h4_a@example.com", UserRole.provider, skills=["welding", "Underwater Inspection"])
    _make_user("h4_b@example.com", UserRole.provider, skills=["Cathodic Protection"])
    _make_user("h4_c@example.com", UserRole.provider, skills=[])
    _make_user("h4_s@example.com", UserRole.supplier, skills=["welding Supply"])
    _make_user("h4_client@example.com", UserRole.client)
    return {
        "a": _token("h4_a@example.com"),
        "client": _token("h4_client@example.com"),
    }


# ---------------------------------------------------------------------------
# The original crash
# ---------------------------------------------------------------------------

def test_h4_skill_filter_no_longer_500s(seeded):
    """GET /profiles/providers?skill=... returned 500 (AttributeError) before."""
    res = client.get("/profiles/providers", params={"skill": "welding"})
    assert res.status_code == 200, f"skill filter must not crash: {res.status_code} {res.text}"
    body = res.json()
    assert body["total"] >= 1
    assert all("welding" in str(p.get("skills", [])).lower() for p in body["data"])


def test_h4_skill_filter_case_insensitive_match(seeded):
    res = client.get("/profiles/providers", params={"skill": "UNDERWATER"})
    assert res.status_code == 200
    assert res.json()["total"] == 1, res.json()


def test_h4_skill_filter_no_match_returns_empty_not_error(seeded):
    res = client.get("/profiles/providers", params={"skill": "quantum-teleportation"})
    assert res.status_code == 200
    assert res.json()["total"] == 0 and res.json()["data"] == []


def test_h4_suppliers_skill_filter_no_longer_500s(seeded):
    res = client.get("/profiles/suppliers", params={"skill": "welding"})
    assert res.status_code == 200, f"supplier skill filter must not crash: {res.status_code} {res.text}"
    body = res.json()
    assert body["total"] >= 1
    assert all("welding" in str(p.get("skills", [])).lower() for p in body["data"])


def test_h4_providers_search_without_skill_still_works(seeded):
    res = client.get("/profiles/providers")
    assert res.status_code == 200
    assert res.json()["total"] == 3


# ---------------------------------------------------------------------------
# skills persist through the API (create/update path)
# ---------------------------------------------------------------------------

def test_h4_skills_round_trip_via_profile_update(seeded):
    """The frontend AddService flow sends `skills` in the profile update."""
    headers = {"Authorization": f"Bearer {seeded['a']}"}
    res = client.put("/profiles/me", headers=headers, json={"skills": ["Hull Cleaning", "NDT"]})
    assert res.status_code == 200, res.text
    assert set(res.json().get("skills", [])) == {"Hull Cleaning", "NDT"}

    # The filter immediately reflects the update
    res2 = client.get("/profiles/providers", params={"skill": "hull cleaning"})
    assert res2.status_code == 200
    assert res2.json()["total"] == 1


def test_h4_skills_rejected_payload_still_valid(seeded):
    """Empty skills list is accepted (frontend default)."""
    headers = {"Authorization": f"Bearer {seeded['a']}"}
    res = client.put("/profiles/me", headers=headers, json={"skills": []})
    assert res.status_code == 200
    assert res.json()["skills"] == []


# ---------------------------------------------------------------------------
# Migration b5a6c7d8e9f4
# ---------------------------------------------------------------------------

def _alembic_config(db_url):
    from alembic.config import Config
    from app.config import settings
    cfg = Config(str(__import__("pathlib").Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    settings.DATABASE_URL = db_url
    return cfg


def test_h4_migration_adds_and_reverses_skills_column(tmp_path):
    from alembic import command
    from sqlalchemy import inspect, text as sql_text

    db_url = f"sqlite:///{tmp_path / 'h4_mig.db'}"
    cfg = _alembic_config(db_url)

    # Old head (the revision immediately before skills) -> head. The original
    # test pinned "e4f5a6b7c8d9", which is not part of this chain; the real
    # pre-skills head is b7c8d9e0f1a2 (skills lands in b5a6c7d8e9f4).
    OLD_HEAD = "b7c8d9e0f1a2"
    command.upgrade(cfg, OLD_HEAD)
    insp = inspect(__import__("sqlalchemy").create_engine(db_url))
    assert "skills" not in {c["name"] for c in insp.get_columns("profiles")}

    command.upgrade(cfg, "head")
    insp2 = inspect(__import__("sqlalchemy").create_engine(db_url))
    cols = {c["name"]: c for c in insp2.get_columns("profiles")}
    assert "skills" in cols and cols["skills"]["nullable"] is True

    # Existing rows keep working (skills is NULL) and the ORM accepts values
    # NOTE: SQLAlchemy's Uuid type stores as 32-char hex on SQLite — raw SQL
    # inserts must use .hex, not the dashed form, or ORM updates won't match.
    user_hex = uuid.UUID("11111111-1111-1111-1111-111111111111").hex
    profile_hex = uuid.UUID("22222222-2222-2222-2222-222222222222").hex
    engine2 = __import__("sqlalchemy").create_engine(db_url)
    with engine2.connect() as conn:
        conn.execute(sql_text(
            "INSERT INTO users (id, email, password_hash, role, is_verified, created_at) "
            "VALUES (:i, 'mig@example.com', 'x', 'provider', 0, '2026-01-01')"
        ), {"i": user_hex})
        conn.execute(sql_text(
            "INSERT INTO profiles (id, user_id, years_experience, availability_status, verification_status, "
            "rating_avg, jobs_completed, created_at, updated_at) VALUES "
            "(:p, :u, 3, 'available', 'pending', 0.0, 0, '2026-01-01', '2026-01-01')"
        ), {"p": profile_hex, "u": user_hex})
        conn.commit()

    from app.models.profile import Profile
    from sqlalchemy.orm import Session
    with Session(engine2) as s:
        p = s.query(Profile).filter(Profile.company_name.is_(None)).first()
        p.skills = ["post-migration skill"]
        s.commit()
        s.refresh(p)
        assert p.skills == ["post-migration skill"]

    # Downgrade removes the column again
    command.downgrade(cfg, OLD_HEAD)
    insp3 = inspect(engine2)
    assert "skills" not in {c["name"] for c in insp3.get_columns("profiles")}


class TestDatabaseIsolation:
    """The module must run on a temporary database, never on the fixed file."""

    def test_engine_points_to_temporary_db_and_legacy_file_is_untouched(self):
        active_path = Path(engine.url.database).resolve()
        assert _TEMP_DB_PATH is not None, "setup_db did not bind a temporary database"
        assert active_path == _TEMP_DB_PATH, f"Engine uses {active_path}"
        assert active_path.name == TMP_DB_NAME
        assert active_path.exists()
        assert active_path != Path(LEGACY_DB_PATH).resolve()

        # TestingSessionLocal must yield sessions on that engine.
        session = TestingSessionLocal()
        try:
            assert session.bind.url == engine.url
        finally:
            session.close()

        # The FastAPI dependency override must yield a session on that engine.
        override_fn = app.dependency_overrides.get(get_db)
        assert override_fn is not None, "FastAPI get_db override is missing"
        generator = override_fn()
        override_session = next(generator)
        try:
            assert override_session.bind.url == engine.url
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
