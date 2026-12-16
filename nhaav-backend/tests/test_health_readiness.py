"""Deployment probes.

`/health` is liveness only; `/health/ready` additionally proves the configured
DATABASE_URL is reachable, which is what a deployer should gate traffic on.
"""
import hashlib
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("DATABASE_URL", "sqlite:///./test_health_readiness.db")
os.environ.setdefault("JWT_SECRET", "test-secret")
os.environ.setdefault("ENVIRONMENT", "development")
os.environ.setdefault("EMAIL_BACKEND", "console")

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.main import app
from app import database as app_database

client = TestClient(app)

# The temporary database used by this module's isolation fixture.
TMP_DB_NAME = "test_health_readiness_test.db"
_TEMP_DB_PATH = None

# The fixed database file this module must never open or modify.
LEGACY_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "test_health_readiness.db",
)
LEGACY_DB_SHA256 = "5C9DEC1886CC01F5F2307EE1EA87F9B32A4CEF0F8F9A2C68BEEBC558013BEDAB"
LEGACY_DB_SIZE = 4096


@pytest.fixture(scope="module", autouse=True)
def setup_temp_db(tmp_path_factory):
    """Replace app.database's engine and SessionLocal with temporary ones.

    The readiness endpoint imports SessionLocal from app.database at request
    time, so replacing the module globals is enough to make it use the
    temporary database. Teardown restores the exact previous objects and
    disposes the temporary engine, even if setup fails.
    """
    global _TEMP_DB_PATH

    _MISSING = object()
    previous_engine = getattr(app_database, "engine", _MISSING)
    previous_session_local = getattr(app_database, "SessionLocal", _MISSING)

    temp_engine = None
    try:
        db_path = tmp_path_factory.mktemp("health_readiness") / TMP_DB_NAME
        _TEMP_DB_PATH = Path(db_path).resolve()

        temp_engine = create_engine(
            f"sqlite:///{db_path}",
            connect_args={"check_same_thread": False, "timeout": 30},
            pool_pre_ping=True,
            echo=False,
        )
        temp_session_local = sessionmaker(
            autocommit=False, autoflush=False, bind=temp_engine
        )

        app_database.engine = temp_engine
        app_database.SessionLocal = temp_session_local

        yield
    finally:
        try:
            if previous_engine is _MISSING:
                if hasattr(app_database, "engine"):
                    delattr(app_database, "engine")
            else:
                app_database.engine = previous_engine
        finally:
            try:
                if previous_session_local is _MISSING:
                    if hasattr(app_database, "SessionLocal"):
                        delattr(app_database, "SessionLocal")
                else:
                    app_database.SessionLocal = previous_session_local
            finally:
                if temp_engine is not None:
                    temp_engine.dispose()
                _TEMP_DB_PATH = None


def test_liveness_is_io_free():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readiness_confirms_the_database_answers():
    response = client.get("/health/ready")
    assert response.status_code == 200, response.text
    assert response.json() == {"status": "ready"}


class TestDatabaseIsolation:
    """The readiness probe must use the temporary database, not the fixed file."""

    def test_engine_points_to_temporary_db_and_legacy_file_is_untouched(self):
        active_engine = app_database.engine
        active_path = Path(active_engine.url.database).resolve()

        assert _TEMP_DB_PATH is not None, "setup_temp_db did not bind a temporary database"
        assert active_path == _TEMP_DB_PATH, f"Engine uses {active_path}"
        assert active_path.name == TMP_DB_NAME

        with active_engine.connect() as connection:
            connection.execute(text("SELECT 1"))

        assert active_path.exists()
        assert active_path != Path(LEGACY_DB_PATH).resolve()

        session = app_database.SessionLocal()
        try:
            assert session.bind.url == active_engine.url
        finally:
            session.close()

        assert os.path.exists(LEGACY_DB_PATH), "Legacy DB file should still exist (untouched)"
        assert os.path.getsize(LEGACY_DB_PATH) == LEGACY_DB_SIZE, (
            f"Legacy DB size changed: {os.path.getsize(LEGACY_DB_PATH)} != {LEGACY_DB_SIZE}"
        )
        with open(LEGACY_DB_PATH, "rb") as handle:
            digest = hashlib.sha256(handle.read()).hexdigest().upper()
        assert digest == LEGACY_DB_SHA256, (
            f"Legacy DB content changed: {digest} != {LEGACY_DB_SHA256}"
        )
