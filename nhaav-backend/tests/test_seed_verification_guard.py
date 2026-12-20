"""
Seed-script production guard regression tests — seed_verification.py.

seed_verification.py creates five demo provider accounts with a publicly-known
password ("Demo@123") and artificial verification documents. These tests pin
the guard (added alongside the deployment security gate, see
DEPLOY_SECURITY_GATE.md Finding A) that makes production execution impossible
by default, mirroring the guard already present in seed_demo.py and
seed_demo_e2e.py.

    ENVIRONMENT=production → import refused → no demo accounts created.

Development behavior must remain unchanged: the module imports and the seed
function still runs and creates its accounts when pointed at a scratch DB.
"""
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
# A provider only this script creates — its presence/absence in the scratch
# DB is the observable "demo accounts created or not" signal.
CANARY_EMAIL = "nordic.marine@nhaavmaritime.com"

# Fixed database path this test must never create or touch.
FIXED_DB_PATH = BACKEND_DIR / "test_seed_verification_guard.db"


def _run_with_env(env_overrides, code, db_path):
    """Run a snippet with the given env overrides against a temporary DB."""
    for candidate in (db_path, Path(str(db_path) + "-wal"), Path(str(db_path) + "-shm")):
        if candidate.exists():
            candidate.unlink()
    env = os.environ.copy()  # inherit a working runtime env (PATH etc.)
    env.update(env_overrides)
    env["DATABASE_URL"] = f"sqlite:///{Path(db_path).resolve().as_posix()}"
    env.setdefault("JWT_SECRET", "test-secret-for-seed-guard")
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(BACKEND_DIR),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def _canary_exists(db_path) -> bool:
    if not Path(db_path).exists():
        return False
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            "SELECT 1 FROM users WHERE email = ?", (CANARY_EMAIL,)
        ).fetchone()
    finally:
        conn.close()
    return row is not None


# Full, valid production config: the ONLY thing under test here is the
# seed-verification guard, so every other production fail-fast must pass
# first (mirrors PRODUCTION_ENV in test_seed_demo_guard.py).
PRODUCTION_ENV = {
    "ENVIRONMENT": "production",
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
class TestSeedVerificationProductionGuard:
    """The guard raises at import time when ENVIRONMENT=production."""

    def test_production_import_refused(self, tmp_path):
        db_path = tmp_path / "scratch.db"
        result = _run_with_env(
            dict(PRODUCTION_ENV), "import app.seed_verification", db_path
        )
        assert result.returncode != 0
        assert "Refusing to seed verification data" in (result.stderr or "")
        assert "ENVIRONMENT=production" in (result.stderr or "")

    def test_production_refusal_creates_no_demo_accounts(self, tmp_path):
        # The core deployment-gate requirement: a refused run must leave the
        # database untouched — no schema creation, no canary provider.
        db_path = tmp_path / "scratch.db"
        result = _run_with_env(
            dict(PRODUCTION_ENV), "import app.seed_verification", db_path
        )
        assert result.returncode != 0
        assert not _canary_exists(db_path)

    def test_development_import_allowed(self, tmp_path):
        db_path = tmp_path / "scratch.db"
        result = _run_with_env(
            {"ENVIRONMENT": "development"}, "import app.seed_verification", db_path
        )
        assert result.returncode == 0, result.stderr

    def test_development_seeding_behavior_unchanged(self, tmp_path):
        # Dev contract: the seed function still runs end-to-end and creates
        # its five demo providers (spot-checked via the canary account).
        db_path = tmp_path / "scratch.db"
        result = _run_with_env(
            {"ENVIRONMENT": "development"},
            "from app.seed_verification import seed_verification_data; "
            "seed_verification_data()",
            db_path,
        )
        assert result.returncode == 0, result.stderr
        assert _canary_exists(db_path)

    def test_explicit_override_is_respected(self, tmp_path):
        # The documented escape hatch: explicit, deliberate, and rare.
        db_path = tmp_path / "scratch.db"
        result = _run_with_env(
            {**PRODUCTION_ENV, "SEED_DEMO_ALLOW_PRODUCTION": "1"},
            "import app.seed_verification",
            db_path,
        )
        assert result.returncode == 0, result.stderr

    def test_module_exports_seed_function(self, monkeypatch):
        # Dev usage contract: the function is still importable/callable.
        monkeypatch.setenv("ENVIRONMENT", "development")
        import app.seed_verification as sv

        assert callable(sv.seed_verification_data)

    def test_subprocess_uses_temporary_database(self, tmp_path):
        # Isolation safety: the subprocess must use the temporary database and
        # must not create the legacy fixed database in the project root.
        db_path = tmp_path / "scratch.db"
        result = _run_with_env(
            {"ENVIRONMENT": "development"},
            "from app.seed_verification import seed_verification_data; "
            "seed_verification_data()",
            db_path,
        )
        assert result.returncode == 0, result.stderr
        assert _canary_exists(db_path)
        assert not FIXED_DB_PATH.exists()
        assert not (BACKEND_DIR / (FIXED_DB_PATH.name + "-wal")).exists()
        assert not (BACKEND_DIR / (FIXED_DB_PATH.name + "-shm")).exists()
