"""Project-wide pytest configuration for the Nhaav backend.

The test suite must never read a developer's real `.env` or touch real
services. This file runs before any test module imports `app`, so everything
pinned here is already in `os.environ` when `app.config` is first imported.
`python-dotenv` does not override an existing environment variable, and
`dotenv.load_dotenv` is also replaced with a no-op so a real `.env` can never
supply a credential or setting the suite does not expect.

Production configuration and safeguards are unchanged: the application still
loads `.env` normally outside pytest, and `Settings` still enforces every
production fail-fast check. Tests that exercise those checks set their own
values with `monkeypatch` and are unaffected.
"""
import atexit
import os
import shutil
import tempfile

import bcrypt
import dotenv

# Never let app.config (or alembic/env.py) load a real .env during pytest.
dotenv.load_dotenv = lambda *args, **kwargs: False

# Test-only bcrypt work factor. Production uses the library default (cost 12);
# the suite creates hundreds of synthetic accounts and verifying real bcrypt
# hashes at cost 12 makes a full run take hours. Hashes are still real bcrypt
# and are verified normally; only the work factor is faster under pytest.
_real_bcrypt_gensalt = bcrypt.gensalt


def _test_bcrypt_gensalt(rounds=4, prefix=b"2b"):
    return _real_bcrypt_gensalt(rounds=rounds, prefix=prefix)


bcrypt.gensalt = _test_bcrypt_gensalt

# Every file the suite writes goes under this temporary directory, never into
# the repository working tree.
_TEST_ROOT = tempfile.mkdtemp(prefix="nhaav-pytest-")
atexit.register(shutil.rmtree, _TEST_ROOT, ignore_errors=True)


def _tmp_path(*parts: str) -> str:
    return os.path.join(_TEST_ROOT, *parts)


def _sqlite_url(name: str) -> str:
    return "sqlite:///" + _tmp_path(name).replace("\\", "/")


os.environ["ENVIRONMENT"] = "development"
os.environ["DATABASE_URL"] = _sqlite_url("nhaav_pytest.db")
os.environ["JWT_SECRET"] = "pytest-only-secret-not-for-production-32chars"
os.environ["STORAGE_BACKEND"] = "local"
os.environ["UPLOAD_DIR"] = _tmp_path("uploads")
os.environ["DOCUMENT_UPLOAD_DIR"] = _tmp_path("document_uploads")
os.environ["PAYMENT_RECEIPTS_DIR"] = _tmp_path("payment_receipts")
os.environ["PROFILE_BROCHURE_DIR"] = _tmp_path("profile_brochures")

# The suite must never send real email or connect to a real mail server.
os.environ["EMAIL_BACKEND"] = "console"
# Pin the support-mailbox assertion to the monitored Nhaav inbox rather than a
# developer's local .env.
os.environ["SUPPORT_EMAIL"] = "nhaavnotifications@gmail.com"
os.environ["FRONTEND_URL"] = "http://localhost:5173"
os.environ["CORS_ORIGINS"] = "http://localhost:5173,http://localhost:3000"
os.environ["EXPOSE_SESSION_TOKENS"] = "true"
# The global per-user backstop is a production traffic control. Tests exercise
# the endpoint-specific limits directly and share a database across modules;
# letting the backstop run would make unrelated tests fail by request count.
os.environ["GLOBAL_API_RATE_LIMIT_ENABLED"] = "false"
# The suite sends X-Forwarded-For/X-Real-IP to isolate per-IP budgets, so it
# explicitly emulates a deployment behind a trusted proxy. Production defaults
# to false (see Settings.TRUST_PROXY_HEADERS); the direct-exposure test flips it
# back to false for its own assertion.
os.environ["TRUST_PROXY_HEADERS"] = "true"
os.environ["TRUSTED_PROXIES"] = ""
os.environ["COOKIE_SECURE"] = "false"

# Clear any real SMTP, S3, bank, or payment configuration inherited from the
# shell or a previous environment. Tests that need them set synthetic values.
for _name in (
    "EMAIL_HOST",
    "EMAIL_HOST_USER",
    "EMAIL_HOST_PASSWORD",
    "EMAIL_FROM",
    "RESEND_API_KEY",
    "SMTP_BACKEND",
    "SMTP_HOST",
    "SMTP_USERNAME",
    "SMTP_PASSWORD",
    "SMTP_FROM_EMAIL",
    "S3_BUCKET",
    "S3_REGION",
    "S3_ENDPOINT_URL",
    "S3_ACCESS_KEY_ID",
    "S3_SECRET_ACCESS_KEY",
    "PAYMENT_BANK_ACCOUNT_HOLDER",
    "PAYMENT_BANK_NAME",
    "PAYMENT_BANK_ACCOUNT_NUMBER",
    "PAYMENT_BANK_IFSC",
    "PAYMENT_BANK_BRANCH",
    "PAYMENT_BANK_ACCOUNT_TYPE",
    "PAYMENT_INSTRUCTIONS",
    "TEST_POSTGRES_URL",
    "TEST_POSTGRES_DISPOSABLE",
):
    os.environ.pop(_name, None)

os.environ["ALLOW_MANUAL_PASS_GRANTS"] = "false"
