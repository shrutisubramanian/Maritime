"""Admin-issued access packs: the two fixed options.

The admin panel may hand an account passes directly, but only in the two sizes
the product offers — 10 passes for 6 months, or 100 passes for 12 months. The
server owns both numbers, so a crafted request cannot mint an arbitrary pack.

A CLIENT also has to clear the onboarding gate (verified profile + paid platform
fee), so granting passes to a client whose plan is not active opens the plan for
the pack's window. Otherwise the admin would hand out passes that change nothing.

Isolation
---------
The database is a temporary file under pytest's ``tmp_path_factory``. The whole
module shares one database on purpose: the seeded admin, the client, its
profile and the passes granted in one test are used by the later tests. Nothing
is dropped, here or at teardown, so the fixed ``test_admin_grant_passes.db``
file is never opened, created or written. A safety test below proves it.
"""
import hashlib
import os
import sys
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.database import Base, get_db
from app.main import app
from app.models.access_token import AccessPack, AccessToken
from app.models.profile import Profile, VerificationStatus
from app.models.subscription import Subscription, SubscriptionStatus
from app.models.user import User, UserRole
from app.utils.password import hash_password

# The fixed database file this module must never create or modify. Its parent
# is the backend root, which is the directory pytest runs from.
LEGACY_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "test_admin_grant_passes.db",
)
# Recorded baseline of the fixed file, read read-only before the change, so any
# write by a test fails the safety check below.
LEGACY_DB_SHA256 = "3DF82AC8DB9B641E19F229EFF9A1C004F1197B86A2F92D13093CD619D370923A"
LEGACY_DB_SIZE = 905216
LEGACY_DB_MTIME = "2026-12-08 19:35:07"

# These module-level names stay because the helpers and test bodies use them.
# The module-scoped fixture below binds them to the temporary database before
# the first test runs, and unbinds them at teardown.
engine = None
TestingSessionLocal = None  # type: ignore[assignment]
_TMP_DIR = None
# TestClients the test bodies create; closed at teardown.
_CLIENTS = []

PASSWORD = "Password123!"
ADMIN_EMAIL = "grant_admin@nhaav.com"
CLIENT_EMAIL = "grant_client@nhaav.com"


def override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


def _new_client() -> TestClient:
    """A TestClient for this module, tracked so teardown can close it."""
    client = TestClient(app)
    _CLIENTS.append(client)
    return client


@pytest.fixture(scope="module", autouse=True)
def _module_db(tmp_path_factory):
    """Create one isolated SQLite database for the whole module.

    Lifecycle
    ---------
    1. Manual issue is turned on for the module. It is off in production; these
       tests exercise the exceptional offline path an operator must enable.
    2. A temporary directory is made with ``tmp_path_factory`` and the database
       file lives inside it -- never the fixed legacy path.
    3. A fresh engine and session factory are bound to the module globals, and
       tables are created in the temporary database only. Nothing is dropped.
    4. While the database is still empty, a fixture-time invariant checks that
       every table has zero rows.
    5. FastAPI's ``get_db`` dependency is overridden to the temporary session
       factory, then the shared admin, client and profile are seeded.
    6. Teardown always runs: the previous override is put back exactly (or
       removed if there was none), the manual-grant setting is undone, module
       globals are cleared and the temporary engine is disposed last.
    """
    _self = sys.modules[__name__]
    _manual_grants = None
    _engine = None
    _session_factory = None

    # Anything an earlier module installed is restored, not dropped.
    _had_override = get_db in app.dependency_overrides
    _previous_override = app.dependency_overrides.get(get_db)

    try:
        # 1. Manual grants ON for this module only.
        _manual_grants = pytest.MonkeyPatch()
        _manual_grants.setattr(settings, "ALLOW_MANUAL_PASS_GRANTS", True)

        # 2. Temporary database path (never the fixed legacy path).
        tmp_dir = tmp_path_factory.mktemp("admin_grant_passes")
        db_path = tmp_dir / "admin_grant_passes_test.db"
        assert os.path.abspath(str(db_path)) != os.path.abspath(LEGACY_DB_PATH), (
            "Fixture must not use the fixed legacy database path"
        )

        # 3. Fresh engine and session factory.
        _engine = create_engine(
            f"sqlite:///{db_path}",
            connect_args={"check_same_thread": False, "timeout": 30},
        )
        _session_factory = sessionmaker(
            autocommit=False, autoflush=False, bind=_engine
        )

        # Schema in the temporary database only.
        Base.metadata.create_all(bind=_engine)

        # 4. Fixture-time invariant: the brand-new database has no rows.
        with _engine.connect() as _conn:
            for _table in Base.metadata.tables:
                _count = _conn.execute(text(f"SELECT count(*) FROM {_table}")).scalar()
                assert _count == 0, (
                    f"Fresh temporary {_table} should be empty, got {_count} rows"
                )

        _self.engine = _engine
        _self.TestingSessionLocal = _session_factory
        _self._TMP_DIR = str(tmp_dir)

        # 5. Override first, then seed through the temporary factory.
        app.dependency_overrides[get_db] = override_get_db

        db = TestingSessionLocal()
        try:
            admin = User(
                email=ADMIN_EMAIL,
                password_hash=hash_password(PASSWORD),
                role=UserRole.admin,
                full_name="Grant Admin",
                is_verified=True,
            )
            client = User(
                email=CLIENT_EMAIL,
                password_hash=hash_password(PASSWORD),
                role=UserRole.client,
                full_name="Grant Client",
                is_verified=True,
            )
            db.add_all([admin, client])
            db.flush()
            # Verified but NOT paid: this is exactly the account the gate holds
            # back until an admin issues something.
            db.add(
                Profile(
                    user_id=client.id,
                    company_name="Grant Client Co",
                    verification_status=VerificationStatus.verified,
                )
            )
            db.commit()
        finally:
            db.close()

        yield
    finally:
        # 6. Nested try/finally: one failing step must not stop the others.
        try:
            try:
                while _CLIENTS:
                    _CLIENTS.pop().close()
            finally:
                try:
                    if _had_override:
                        app.dependency_overrides[get_db] = _previous_override
                    else:
                        app.dependency_overrides.pop(get_db, None)
                finally:
                    try:
                        if _manual_grants is not None:
                            _manual_grants.undo()
                    finally:
                        _self.engine = None
                        _self.TestingSessionLocal = None
                        _self._TMP_DIR = None
        finally:
            if _engine is not None:
                _engine.dispose()


def _token(email: str) -> str:
    r = _new_client().post("/auth/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _client_profile_id() -> str:
    db = TestingSessionLocal()
    try:
        user = db.query(User).filter(User.email == CLIENT_EMAIL).first()
        return str(db.query(Profile).filter(Profile.user_id == user.id).first().id)
    finally:
        db.close()


def _passed_days(pack_id: str) -> int:
    """Days between issuance and the unused-expiry stamped on the pack's passes."""
    db = TestingSessionLocal()
    try:
        row = (
            db.query(AccessToken)
            .filter(AccessToken.pack_id == uuid.UUID(pack_id))
            .first()
        )
        assert row is not None
        return round((row.unused_expires_at - row.available_at).total_seconds() / 86400)
    finally:
        db.close()


def test_client_is_locked_until_passes_are_granted():
    headers = _auth(_token(CLIENT_EMAIL))
    state = _new_client().get("/access/onboarding", headers=headers).json()
    assert state["payment_required"] is True
    assert state["subscription_active"] is False
    assert state["marketplace_unlocked"] is False


def test_admin_grants_ten_passes_for_six_months():
    admin = _new_client()
    headers = _auth(_token(ADMIN_EMAIL))

    res = admin.post(
        f"/admin/verification/providers/{_client_profile_id()}/grant-passes",
        json={
            "pack": "10",
            "reason": "Bank transfer settled offline, UTR-ABC-123",
            "confirm_no_payment": True,
        },
        headers=headers,
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["passes_granted"] == 10
    assert body["validity_months"] == 6
    assert 180 <= body["validity_days"] <= 185
    assert body["subscription_opened"] is True

    # The passes are real, with the pack's own six-month window.
    assert 180 <= _passed_days(body["pack_id"]) <= 185

    db = TestingSessionLocal()
    try:
        user = db.query(User).filter(User.email == CLIENT_EMAIL).first()
        assert db.query(AccessToken).filter(AccessToken.owner_user_id == user.id).count() == 10
        active = (
            db.query(Subscription)
            .filter(
                Subscription.owner_user_id == user.id,
                Subscription.status == SubscriptionStatus.ACTIVE,
            )
            .count()
        )
        assert active == 1
    finally:
        db.close()

    # …and the client can actually get in now.
    client_headers = _auth(_token(CLIENT_EMAIL))
    state = _new_client().get("/access/onboarding", headers=client_headers).json()
    assert state["subscription_active"] is True
    assert state["marketplace_unlocked"] is True


def test_admin_grants_a_hundred_passes_for_twelve_months():
    admin = _new_client()
    headers = _auth(_token(ADMIN_EMAIL))

    res = admin.post(
        f"/admin/verification/providers/{_client_profile_id()}/grant-passes",
        json={
            "pack": "100",
            "reason": "Annual fee settled offline, UTR-DEF-456",
            "confirm_no_payment": True,
        },
        headers=headers,
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["passes_granted"] == 100
    assert body["validity_months"] == 12
    assert 360 <= body["validity_days"] <= 366
    assert 360 <= _passed_days(body["pack_id"]) <= 366

    # A second pack is additive; the earlier active plan is left alone.
    db = TestingSessionLocal()
    try:
        user = db.query(User).filter(User.email == CLIENT_EMAIL).first()
        assert db.query(AccessToken).filter(AccessToken.owner_user_id == user.id).count() == 110
    finally:
        db.close()


def test_a_non_admin_cannot_grant_passes():
    headers = _auth(_token(CLIENT_EMAIL))
    res = _new_client().post(
        f"/admin/verification/providers/{_client_profile_id()}/grant-passes",
        json={"pack": "10"},
        headers=headers,
    )
    assert res.status_code == 403, res.text


def test_an_unsupported_pack_is_refused_with_the_two_options():
    headers = _auth(_token(ADMIN_EMAIL))
    res = _new_client().post(
        f"/admin/verification/providers/{_client_profile_id()}/grant-passes",
        json={"pack": "500"},
        headers=headers,
    )
    assert res.status_code == 422, res.text
    detail = res.json()["detail"]
    assert detail["code"] == "unsupported_pack"
    assert {(o["pack"], o["passes"], o["validity_months"]) for o in detail["options"]} == {
        ("10", 10, 6),
        ("100", 100, 12),
    }


def test_manual_grants_are_disabled_by_default(monkeypatch):
    """The production rule is payment-first: without an explicit operator
    switch the endpoint refuses and mints nothing."""
    monkeypatch.setattr(settings, "ALLOW_MANUAL_PASS_GRANTS", False)
    headers = _auth(_token(ADMIN_EMAIL))

    db = TestingSessionLocal()
    try:
        user = db.query(User).filter(User.email == CLIENT_EMAIL).first()
        before = db.query(AccessToken).filter(AccessToken.owner_user_id == user.id).count()
    finally:
        db.close()

    res = _new_client().post(
        f"/admin/verification/providers/{_client_profile_id()}/grant-passes",
        json={
            "pack": "10",
            "reason": "Trying the disabled manual path",
            "confirm_no_payment": True,
        },
        headers=headers,
    )
    assert res.status_code == 403, res.text
    assert res.json()["detail"]["code"] == "manual_grants_disabled"

    db = TestingSessionLocal()
    try:
        user = db.query(User).filter(User.email == CLIENT_EMAIL).first()
        after = db.query(AccessToken).filter(AccessToken.owner_user_id == user.id).count()
    finally:
        db.close()
    assert after == before, "a disabled manual grant must not mint passes"


def test_a_manual_grant_needs_a_reason_and_no_payment_confirmation():
    headers = _auth(_token(ADMIN_EMAIL))
    path = f"/admin/verification/providers/{_client_profile_id()}/grant-passes"

    no_reason = _new_client().post(
        path,
        json={"pack": "10", "confirm_no_payment": True},
        headers=headers,
    )
    assert no_reason.status_code == 422, no_reason.text
    assert no_reason.json()["detail"]["code"] == "grant_reason_required"

    no_confirmation = _new_client().post(
        path,
        json={"pack": "10", "reason": "Bank transfer settled offline, UTR-GHI-789"},
        headers=headers,
    )
    assert no_confirmation.status_code == 422, no_confirmation.text
    assert (
        no_confirmation.json()["detail"]["code"]
        == "no_payment_confirmation_required"
    )


def test_the_manual_grant_is_reported_as_not_payment_linked():
    headers = _auth(_token(ADMIN_EMAIL))
    reason = "Complimentary access approved by the director"
    res = _new_client().post(
        f"/admin/verification/providers/{_client_profile_id()}/grant-passes",
        json={"pack": "10", "reason": reason, "confirm_no_payment": True},
        headers=headers,
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["payment_linked"] is False
    assert body["reason"] == reason


def test_the_grant_policy_reports_the_payment_rule():
    headers = _auth(_token(ADMIN_EMAIL))
    res = _new_client().get(
        "/admin/verification/pass-grants/policy", headers=headers
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["enabled"] is True
    assert body["requires_reason"] is True
    assert body["requires_no_payment_confirmation"] is True
    assert {p["passes"] for p in body["packs"]} == {10, 100}


def test_a_non_admin_cannot_read_the_grant_policy():
    headers = _auth(_token(CLIENT_EMAIL))
    res = _new_client().get(
        "/admin/verification/pass-grants/policy", headers=headers
    )
    assert res.status_code == 403, res.text


# ── Isolation safety check ───────────────────────────────────────────────────
def test_isolation_uses_tmp_path_never_legacy_db():
    """Prove the module's isolation invariants hold.

    1. The active engine is SQLite and its file is inside the module's own
       temporary directory, never the fixed ``test_admin_grant_passes.db``.
    2. The FastAPI dependency override uses the temporary session factory.
    3. The fixed database file still exists and matches its recorded baseline.

    Emptiness is not checked here: this test runs after the other tests have
    written rows on purpose. The fixture checks that the fresh database has no
    rows, immediately after ``create_all`` and before any test runs.
    """
    _self = sys.modules[__name__]

    # 1. Active engine: SQLite, inside the module temp dir, not the legacy file.
    assert _self.engine is not None, "Module-scoped fixture did not run"
    active_url = str(_self.engine.url)
    assert active_url.startswith("sqlite:///"), f"Engine is not SQLite: {active_url}"
    active_path = Path(active_url.removeprefix("sqlite:///")).resolve()
    assert _self._TMP_DIR is not None, "Module temp directory is not recorded"
    assert Path(_self._TMP_DIR).resolve() in active_path.parents, (
        f"Engine file is not under the module temp dir: {active_path}"
    )
    assert active_path != Path(LEGACY_DB_PATH).resolve(), (
        f"Engine is using the fixed legacy path: {active_url}"
    )

    # 2. The override must resolve to the temporary engine.
    override_fn = app.dependency_overrides.get(get_db)
    assert override_fn is not None, "FastAPI get_db override is missing"
    gen = override_fn()
    db_from_override = next(gen)
    try:
        assert db_from_override.bind.url == _self.engine.url, (
            "get_db override does not use the temporary session factory"
        )
    finally:
        try:
            next(gen)
        except StopIteration:
            pass
        db_from_override.close()

    # 3. The fixed file must exist and still match its recorded baseline.
    assert os.path.exists(LEGACY_DB_PATH), "Legacy DB file should still exist (untouched)"
    with open(LEGACY_DB_PATH, "rb") as _fh:
        _digest = hashlib.sha256(_fh.read()).hexdigest().upper()
    assert _digest == LEGACY_DB_SHA256, (
        f"Legacy DB content changed: {_digest} != {LEGACY_DB_SHA256}"
    )
    assert os.path.getsize(LEGACY_DB_PATH) == LEGACY_DB_SIZE, (
        f"Legacy DB size changed: {os.path.getsize(LEGACY_DB_PATH)} != {LEGACY_DB_SIZE}"
    )
    # Filesystem mtime has sub-second precision; compare at whole seconds.
    _mtime = datetime.fromtimestamp(os.path.getmtime(LEGACY_DB_PATH)).strftime(
        "%Y-%m-%d %H:%M:%S"
    )
    assert _mtime == LEGACY_DB_MTIME, (
        f"Legacy DB modification time changed: {_mtime} != {LEGACY_DB_MTIME}"
    )
