"""Offline tests for the disposable-server guard in test_migrations_postgres.

The guard is a pure function plus an import-time fail-closed check, so it can be
tested without a database. No connection is opened here.
"""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
MODULE_PATH = BACKEND_DIR / "tests" / "test_migrations_postgres.py"

LOOPBACK_URL = "postgresql+psycopg2://postgres:pw@127.0.0.1:55432/nhaav_test"
REMOTE_URLS = {
    "supabase-pooler": "postgresql+psycopg2://postgres:pw@"
                       "aws-0-ap-south-1.pooler.supabase.com:6543/postgres",
    "supabase-direct": "postgresql+psycopg2://postgres:pw@"
                       "db.abcdefgh.supabase.co:5432/postgres",
    "railway": "postgresql+psycopg2://postgres:pw@"
              "monorail.proxy.rlwy.net:12345/railway",
    "rds": "postgresql+psycopg2://postgres:pw@"
           "nhaav-prod.abc123.ap-south-1.rds.amazonaws.com:5432/nhaav",
    "lan-ip": "postgresql+psycopg2://postgres:pw@10.0.0.5:5432/nhaav",
}


def _load_module(monkeypatch):
    """Import the test module with no ambient opt-in or URL."""
    monkeypatch.delenv("TEST_POSTGRES_URL", raising=False)
    monkeypatch.delenv("TEST_POSTGRES_DISPOSABLE", raising=False)
    pytest.importorskip("psycopg2")
    spec = importlib.util.spec_from_file_location(
        "test_migrations_postgres_under_test", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_missing_opt_in_refuses(monkeypatch):
    module = _load_module(monkeypatch)
    problem = module.disposable_server_problem(LOOPBACK_URL, environ={})

    assert problem is not None
    assert module.OPT_IN_ENV in problem
    assert "disposable" in problem


def test_opt_in_must_be_exactly_one(monkeypatch):
    module = _load_module(monkeypatch)
    for value in ("", "0", "true", "yes", "TRUE"):
        assert module.disposable_server_problem(
            LOOPBACK_URL, environ={module.OPT_IN_ENV: value}) is not None


def test_non_loopback_host_refuses(monkeypatch):
    module = _load_module(monkeypatch)
    problem = module.disposable_server_problem(
        REMOTE_URLS["lan-ip"], environ={module.OPT_IN_ENV: "1"})

    assert problem is not None
    assert "not loopback" in problem


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "[::1]"])
def test_loopback_host_with_opt_in_passes(monkeypatch, host):
    module = _load_module(monkeypatch)
    url = f"postgresql+psycopg2://postgres:pw@{host}:55432/nhaav_test"

    assert module.disposable_server_problem(
        url, environ={module.OPT_IN_ENV: "1"}) is None


@pytest.mark.parametrize("name", sorted(REMOTE_URLS))
def test_production_like_urls_refuse(monkeypatch, name):
    module = _load_module(monkeypatch)

    problem = module.disposable_server_problem(
        REMOTE_URLS[name], environ={module.OPT_IN_ENV: "1"})

    assert problem is not None, name


UNSUPPORTED_SCHEME_URLS = {
    "postgres": "postgres://postgres:pw@127.0.0.1:55432/nhaav_test",
    "http": "http://127.0.0.1:55432/nhaav_test",
    "sqlite": "sqlite:///./test.db",
    "mysql": "mysql://root:pw@127.0.0.1:3306/nhaav_test",
    "empty": "127.0.0.1:55432/nhaav_test",
}


@pytest.mark.parametrize("name", sorted(UNSUPPORTED_SCHEME_URLS))
def test_unsupported_scheme_refuses(monkeypatch, name):
    module = _load_module(monkeypatch)

    problem = module.disposable_server_problem(
        UNSUPPORTED_SCHEME_URLS[name], environ={module.OPT_IN_ENV: "1"})

    assert problem is not None, name
    assert "scheme" in problem


@pytest.mark.parametrize("scheme", ["postgresql", "postgresql+psycopg2"])
def test_supported_schemes_on_loopback_pass(monkeypatch, scheme):
    module = _load_module(monkeypatch)
    url = f"{scheme}://postgres:pw@127.0.0.1:55432/nhaav_test"

    assert module.disposable_server_problem(
        url, environ={module.OPT_IN_ENV: "1"}) is None


@pytest.mark.parametrize("word", ["supabase", "railway", "neon", "rlwy"])
def test_provider_word_in_password_or_database_name_is_allowed(monkeypatch, word):
    """Only the hostname decides; credentials and the database name do not."""
    module = _load_module(monkeypatch)
    url = (f"postgresql+psycopg2://{word}_admin:{word}_pw@"
           f"127.0.0.1:55432/nhaav_{word}_test")

    assert module.disposable_server_problem(
        url, environ={module.OPT_IN_ENV: "1"}) is None


def test_missing_url_refuses(monkeypatch):
    module = _load_module(monkeypatch)
    assert module.disposable_server_problem(None, environ={}) is not None
    assert module.disposable_server_problem("", environ={}) is not None


def test_head_constant_matches_the_migration_chain(monkeypatch):
    """HEAD must be the revision that nothing else depends on."""
    module = _load_module(monkeypatch)
    assert module.HEAD == "b7c1d2e3f4a5"


def test_a_bad_url_stops_collection_before_any_connection():
    """The import-time guard must fail the whole run, not skip it."""
    env = dict(os.environ)
    env["TEST_POSTGRES_URL"] = REMOTE_URLS["supabase-pooler"]
    env["TEST_POSTGRES_DISPOSABLE"] = "1"
    proc = subprocess.run(
        [sys.executable, "-c",
         "import importlib.util,sys;"
         f"spec=importlib.util.spec_from_file_location('m', r'{MODULE_PATH}');"
         "m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)"],
        cwd=str(BACKEND_DIR), env=env, capture_output=True, text=True,
        timeout=120,
    )
    assert proc.returncode != 0
    assert "REFUSED" in proc.stderr
    assert "supabase" in proc.stderr.lower()
