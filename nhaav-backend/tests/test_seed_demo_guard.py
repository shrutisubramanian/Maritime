"""
Seed-script production guard regression tests.

seed_demo.py creates demo accounts with a publicly-known password
("Demo@123") and fake verified profiles with artificial ratings. These tests
pin the guard that makes production execution impossible by default.
"""
import importlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
SEED_DEMO = BACKEND_DIR / "app" / "seed_demo.py"

# Database file name inside each invocation's own temporary directory.
TEMP_DB_NAME = "test_seed_guard.db"

# Project-root database the guard tests must never create.
LEGACY_DB_PATH = BACKEND_DIR / "test_seed_guard.db"


def _build_env(env_overrides, db_path):
    """Build the subprocess env with DATABASE_URL pinned to `db_path`."""
    env = os.environ.copy()  # inherit a working runtime env (PATH etc.)
    env.setdefault("JWT_SECRET", "test-secret-for-seed-guard")
    env.update(env_overrides)
    # Set last so neither inherited values nor caller overrides can redirect
    # the subprocess to another database.
    env["DATABASE_URL"] = f"sqlite:///{db_path}"
    return env


def _run_with_env(env_overrides, venv_python):
    """Run `python -c "import app.seed_demo"` with the given env overrides.

    Each invocation gets its own temporary SQLite database. The temporary
    directory stays alive until the subprocess finishes.
    """
    with tempfile.TemporaryDirectory() as tmp_dir:
        db_path = Path(tmp_dir) / TEMP_DB_NAME
        env = _build_env(env_overrides, db_path)
        return subprocess.run(
            [venv_python, "-c", "import app.seed_demo"],
            cwd=str(BACKEND_DIR),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )


# Full, valid production config: the ONLY thing under test here is the
# seed-demo guard, so every other production fail-fast must pass first.
PRODUCTION_ENV = {
    "ENVIRONMENT": "production",
    # Explicit test-only secret: the subprocess may inherit a short value.
    "JWT_SECRET": "test-only-seed-guard-jwt-secret-32-chars-min",
    "STORAGE_BACKEND": "s3",
    "S3_BUCKET": "b",
    "S3_ACCESS_KEY_ID": "k",
    "S3_SECRET_ACCESS_KEY": "s",
    "GEMINI_API_KEY": "g",
    "CORS_ORIGINS": "https://app.example.com",
    "FRONTEND_URL": "https://app.example.com",
    "COOKIE_SECURE": "true",
    "EMAIL_BACKEND": "smtp",
    "EMAIL_HOST": "smtp.test.local",
    "EMAIL_HOST_USER": "no-reply@test.local",
    "EMAIL_HOST_PASSWORD": "test-smtp-password",
    "EMAIL_FROM": "no-reply@test.local",
}


@pytest.mark.skipif(not (BACKEND_DIR / ".venv").exists(), reason="venv not found")
class TestSeedDemoProductionGuard:
    """The guard raises at import time when ENVIRONMENT=production."""

    def test_production_import_refused(self):
        result = _run_with_env(dict(PRODUCTION_ENV), sys.executable)
        assert result.returncode != 0
        assert "Refusing to seed demo data" in (result.stderr or "")
        assert "ENVIRONMENT=production" in (result.stderr or "")

    def test_production_import_refused_even_with_existing_db(self):
        # Simulate a fully-configured production environment (S3 etc.):
        # the demo-seed guard must still fire.
        result = _run_with_env(dict(PRODUCTION_ENV), sys.executable)
        assert result.returncode != 0
        assert "Refusing to seed demo data" in (result.stderr or "")

    def test_development_import_allowed(self):
        result = _run_with_env({"ENVIRONMENT": "development"}, sys.executable)
        assert result.returncode == 0, result.stderr

    def test_explicit_override_is_respected(self):
        # The documented escape hatch: explicit, deliberate, and rare.
        result = _run_with_env(
            {**PRODUCTION_ENV, "SEED_DEMO_ALLOW_PRODUCTION": "1"},
            sys.executable,
        )
        assert result.returncode == 0, result.stderr

    def test_module_exports_seed_demo_function(self, monkeypatch):
        # Dev usage contract: the function is still importable/callable.
        monkeypatch.setenv("ENVIRONMENT", "development")
        import app.seed_demo as sd

        assert callable(sd.seed_demo)


class TestDatabaseIsolation:
    """The guard subprocesses must use a temporary database."""

    def test_helper_pins_database_url_to_temporary_path(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            db_path = Path(tmp_dir) / TEMP_DB_NAME
            env = _build_env({"ENVIRONMENT": "development"}, db_path)

            assert env["DATABASE_URL"] == f"sqlite:///{db_path}"
            assert "test_seed_guard.db" in env["DATABASE_URL"]
            resolved = Path(env["DATABASE_URL"].replace("sqlite:///", "")).resolve()
            assert resolved.parent == Path(tmp_dir).resolve()
            assert resolved != LEGACY_DB_PATH.resolve()

    def test_inherited_database_url_is_overridden(self, monkeypatch):
        monkeypatch.setenv("DATABASE_URL", "sqlite:///./somewhere_else.db")
        with tempfile.TemporaryDirectory() as tmp_dir:
            db_path = Path(tmp_dir) / TEMP_DB_NAME
            env = _build_env({}, db_path)
        assert env["DATABASE_URL"] == f"sqlite:///{db_path}"

    def test_override_database_url_does_not_win(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            db_path = Path(tmp_dir) / TEMP_DB_NAME
            env = _build_env(
                {"DATABASE_URL": "sqlite:///./caller_supplied.db"}, db_path
            )
        assert env["DATABASE_URL"] == f"sqlite:///{db_path}"

    def test_legacy_project_root_database_is_absent(self):
        assert not LEGACY_DB_PATH.exists(), (
            f"Legacy DB must not exist: {LEGACY_DB_PATH}"
        )
