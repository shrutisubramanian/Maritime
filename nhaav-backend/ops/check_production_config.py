"""Preflight for a Nhaav production configuration.

Run this with the production environment loaded (the platform's variables, or a
local `export`/`.env` that mirrors them) BEFORE deploying:

    ENVIRONMENT=production ... python ops/check_production_config.py

It builds ``Settings`` - so every fail-fast the app itself enforces runs - and
then reports the settings that are easy to get wrong and expensive to discover
in production. Secrets are never printed: only presence and length are shown.

Exit code 0 = safe to deploy, 1 = at least one check failed. It touches no
database and no bucket; it is a configuration check, not a smoke test.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PROBLEMS: list[str] = []
NOTES: list[str] = []


def _ok(label: str, detail: str = "") -> None:
    print(f"  OK    {label}" + (f" - {detail}" if detail else ""))


def _fail(label: str, detail: str) -> None:
    PROBLEMS.append(f"{label}: {detail}")
    print(f"  FAIL  {label} - {detail}")


def _note(label: str, detail: str = "") -> None:
    NOTES.append(label)
    print(f"  NOTE  {label}" + (f" - {detail}" if detail else ""))


def main() -> int:
    print("Nhaav production configuration preflight")
    print("=" * 44)

    try:
        from app.config import (  # imported late: the fail-fast is the test
            Settings,
            validate_production_frontend_url,
        )

        settings = Settings()
    except Exception as exc:  # noqa: BLE001 - the message is the report
        print(f"  FAIL  the application refuses this configuration: {exc}")
        return 1

    # ---------------------------------------------------------------- core
    print("\nCore")
    if settings.is_production:
        _ok("ENVIRONMENT", "production")
    else:
        _fail("ENVIRONMENT", f"is {settings.ENVIRONMENT!r}, expected 'production'")

    db_url = settings.DATABASE_URL or ""
    if db_url.startswith("postgresql"):
        _ok("DATABASE_URL", "PostgreSQL")
    elif db_url.startswith("sqlite"):
        _fail("DATABASE_URL", "SQLite - production needs PostgreSQL")
    else:
        _fail("DATABASE_URL", "not a PostgreSQL URL")

    if len(settings.JWT_SECRET) >= 32:
        _ok("JWT_SECRET", f"{len(settings.JWT_SECRET)} characters")
    else:
        _fail("JWT_SECRET", f"only {len(settings.JWT_SECRET)} characters")

    if settings.EXPOSE_SESSION_TOKENS:
        _fail("EXPOSE_SESSION_TOKENS", "tokens must stay in httpOnly cookies")
    else:
        _ok("EXPOSE_SESSION_TOKENS", "false")

    # --------------------------------------------------------------- storage
    print("\nUploaded files")
    if settings.STORAGE_BACKEND == "s3":
        _ok("STORAGE_BACKEND", "s3")
        for name, value in (
            ("S3_BUCKET", settings.S3_BUCKET),
            ("S3_ACCESS_KEY_ID", settings.S3_ACCESS_KEY_ID),
            ("S3_SECRET_ACCESS_KEY", settings.S3_SECRET_ACCESS_KEY),
        ):
            if value:
                _ok(name, "set")
            else:
                _fail(name, "missing")
        _ok("S3_REGION", settings.S3_REGION or "(default)")
        if settings.S3_ENDPOINT_URL:
            _note("S3_ENDPOINT_URL", "custom endpoint (Supabase/R2/MinIO)")
        else:
            _note("S3_ENDPOINT_URL", "empty - AWS S3 assumed")
    else:
        _fail("STORAGE_BACKEND", f"{settings.STORAGE_BACKEND!r} - uploads would die with the container")
    _ok("MAX_UPLOAD_SIZE_MB", str(settings.MAX_UPLOAD_SIZE_MB))

    # ----------------------------------------------------------------- email
    print("\nEmail")
    if settings.EMAIL_BACKEND == "smtp":
        _ok("EMAIL_BACKEND", "smtp")
        for name, value in (
            ("EMAIL_HOST", settings.EMAIL_HOST),
            ("EMAIL_FROM", settings.EMAIL_FROM),
            ("EMAIL_HOST_USER", settings.EMAIL_HOST_USER),
            ("EMAIL_HOST_PASSWORD", settings.EMAIL_HOST_PASSWORD),
        ):
            if value:
                _ok(name, "set")
            else:
                _fail(name, "missing")
    elif settings.EMAIL_BACKEND == "resend":
        _ok("EMAIL_BACKEND", "resend")
        for name, value in (
            ("RESEND_API_KEY", settings.RESEND_API_KEY),
            ("EMAIL_FROM", settings.EMAIL_FROM),
        ):
            if value:
                _ok(name, "set")
            else:
                _fail(name, "missing")
        _ok("EMAIL_FROM_NAME", settings.EMAIL_FROM_NAME or "(default)")
        _ok("EMAIL_TIMEOUT_SECONDS", str(settings.EMAIL_TIMEOUT_SECONDS))
    else:
        _fail("EMAIL_BACKEND", f"{settings.EMAIL_BACKEND!r} - verification mail would be logged, not sent")

    # ------------------------------------------------------- browser session
    print("\nBrowser session")
    if settings.COOKIE_SECURE:
        _ok("COOKIE_SECURE", "true")
    else:
        _fail("COOKIE_SECURE", "false - the session cookie would cross plain HTTP")

    origins = settings.CORS_ORIGINS
    if not origins:
        _fail("CORS_ORIGINS", "empty - every browser request would be refused")
    elif any("*" in origin for origin in origins):
        _fail("CORS_ORIGINS", "contains a wildcard")
    elif any("localhost" in origin or "127.0.0.1" in origin for origin in origins):
        _fail("CORS_ORIGINS", f"contains a local origin: {origins}")
    else:
        _ok("CORS_ORIGINS", ", ".join(origins))

    frontend = settings.FRONTEND_URL or ""
    try:
        validate_production_frontend_url(frontend)
    except ValueError as exc:
        _fail("FRONTEND_URL", str(exc))
    else:
        _ok("FRONTEND_URL", frontend)

    if settings.TRUST_PROXY_HEADERS:
        _note(
            "TRUST_PROXY_HEADERS",
            "true - confirm only your proxy can reach the API, otherwise "
            "per-IP rate limits are bypassable",
        )
    else:
        _ok("TRUST_PROXY_HEADERS", "false")

    # -------------------------------------------------------------- payments
    print("\nPayments")
    bank_fields = {
        "PAYMENT_BANK_ACCOUNT_HOLDER": settings.PAYMENT_BANK_ACCOUNT_HOLDER,
        "PAYMENT_BANK_NAME": settings.PAYMENT_BANK_NAME,
        "PAYMENT_BANK_ACCOUNT_NUMBER": settings.PAYMENT_BANK_ACCOUNT_NUMBER,
        "PAYMENT_BANK_IFSC": settings.PAYMENT_BANK_IFSC,
    }
    if all(bank_fields.values()):
        _ok("bank transfer details", "configured")
    else:
        missing = [name for name, value in bank_fields.items() if not value]
        _note("bank transfer details", "not fully configured: " + ", ".join(missing))

    if settings.ALLOW_MANUAL_PASS_GRANTS:
        _note("ALLOW_MANUAL_PASS_GRANTS", "true - hand-issued passes bypass the payment rule")
    else:
        _ok("ALLOW_MANUAL_PASS_GRANTS", "false")

    # ----------------------------------------------------------------- done
    print("\n" + "=" * 44)
    if PROBLEMS:
        print(f"NOT READY - {len(PROBLEMS)} problem(s):")
        for problem in PROBLEMS:
            print(f"  - {problem}")
        return 1
    print("READY - every production fail-fast passes.")
    if NOTES:
        print(f"{len(NOTES)} note(s) above are deliberate choices to review.")
    print("Next: run `alembic upgrade head` as the release step, then smoke-test")
    print("login, upload->download, a payment approval and an admin sign-in.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
