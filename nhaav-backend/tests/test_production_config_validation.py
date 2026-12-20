"""Production configuration validation tests.

Pins the production hardening added on top of the Phase 3A review:

  * ENVIRONMENT=production refuses COOKIE_SECURE=false while keeping secure
    defaults, local HTTP development and existing staging behaviour;
  * ENVIRONMENT=production requires an explicit FRONTEND_URL that is a valid
    HTTPS origin with no credentials, path, query, fragment, localhost,
    loopback or unspecified address;
  * the production preflight script reports the same failures as Settings;
  * existing SMTP, Resend, storage, JWT and CORS production checks still work.

No database, network or real .env is touched: every test builds its own
environment with monkeypatch, and the suite's conftest disables dotenv.
"""
import importlib.util
from pathlib import Path

import pytest

from app.config import Settings, validate_production_frontend_url


PREFLIGHT_PATH = (
    Path(__file__).resolve().parents[1] / "ops" / "check_production_config.py"
)

_BASE_PRODUCTION = {
    "ENVIRONMENT": "production",
    "DATABASE_URL": "postgresql+psycopg://u:p@localhost:5432/db",
    "JWT_SECRET": "x" * 48,
    "JWT_ALGORITHM": "HS256",
    "JWT_EXPIRE_MINUTES": "1440",
    "ADMIN_JWT_EXPIRE_MINUTES": "30",
    "CORS_ORIGINS": "https://nhaav.com",
    "EMAIL_BACKEND": "smtp",
    "EMAIL_HOST": "smtp.test.local",
    "EMAIL_PORT": "587",
    "EMAIL_HOST_USER": "user@test.local",
    "EMAIL_HOST_PASSWORD": "test-password",
    "EMAIL_FROM": "no-reply@nhaav.com",
    "EMAIL_FROM_NAME": "Nhaav",
    "EMAIL_USE_TLS": "true",
    "EMAIL_TIMEOUT_SECONDS": "10",
    "STORAGE_BACKEND": "s3",
    "S3_BUCKET": "nhaav-test",
    "S3_ACCESS_KEY_ID": "test-key",
    "S3_SECRET_ACCESS_KEY": "test-secret",
    "COOKIE_SECURE": "true",
    "FRONTEND_URL": "https://nhaav.com",
    "EXPOSE_SESSION_TOKENS": "false",
    "ALLOW_MANUAL_PASS_GRANTS": "false",
}

_KEYS_TO_CLEAR = tuple(_BASE_PRODUCTION) + (
    "SMTP_BACKEND",
    "SMTP_HOST",
    "SMTP_PORT",
    "SMTP_USERNAME",
    "SMTP_PASSWORD",
    "SMTP_FROM_EMAIL",
    "SMTP_FROM_NAME",
    "SMTP_USE_TLS",
    "SMTP_TIMEOUT_SECONDS",
    "RESEND_API_KEY",
    "S3_REGION",
    "S3_ENDPOINT_URL",
    "TRUSTED_PROXIES",
)


def _set_production(monkeypatch, **overrides):
    """Set a complete, valid production environment, then apply overrides.

    An override value of None deletes that variable.
    """
    for key in _KEYS_TO_CLEAR:
        monkeypatch.delenv(key, raising=False)
    env = dict(_BASE_PRODUCTION)
    env.update(overrides)
    for key, value in env.items():
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    return env


def _configure_console(monkeypatch):
    """A minimal non-production environment for development/staging tests."""
    for key in (
        "FRONTEND_URL",
        "COOKIE_SECURE",
        "EMAIL_BACKEND",
        "STORAGE_BACKEND",
        "CORS_ORIGINS",
    ):
        monkeypatch.delenv(key, raising=False)


# ------------------------------------------------------------ URL validator
@pytest.mark.parametrize(
    "url, expected",
    [
        ("https://nhaav.com", "https://nhaav.com"),
        ("https://nhaav.com/", "https://nhaav.com"),
        ("https://app.nhaav.com", "https://app.nhaav.com"),
        ("https://nhaav.com:8443", "https://nhaav.com:8443"),
        ("  https://nhaav.com  ", "https://nhaav.com"),
    ],
)
def test_valid_https_origins_are_accepted(url, expected):
    assert validate_production_frontend_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "http://nhaav.com",
        "ftp://nhaav.com",
        "https://localhost",
        "https://localhost:5173",
        "https://app.localhost",
        "https://127.0.0.1",
        "https://127.0.0.1:8443",
        "https://127.1",
        "https://[::1]",
        "https://0.0.0.0",
        "https://[::]",
        "https://[::ffff:127.0.0.1]",
        "https://user:pass@nhaav.com",
        "https://user@nhaav.com",
        "https://nhaav.com?x=1",
        "https://nhaav.com/?x=1",
        "https://nhaav.com#top",
        "https://nhaav.com/#top",
        "https://nhaav.com/login",
        "https://nhaav.com/app/",
        "https://nhaav.com//",
        "https://nhaav.com:99999",
        "https://",
        "nhaav.com",
        "https://[::1",
        "https://nhaav .com",
        "https://nhaav.com\\@evil.com",
    ],
)
def test_invalid_production_frontend_urls_are_rejected(url):
    with pytest.raises(ValueError, match="FRONTEND_URL"):
        validate_production_frontend_url(url)


@pytest.mark.parametrize("value", ["", "   "])
def test_blank_frontend_url_is_rejected_in_production(monkeypatch, value):
    _set_production(monkeypatch, FRONTEND_URL=value)
    with pytest.raises(ValueError, match="FRONTEND_URL is required"):
        Settings()


def test_missing_frontend_url_is_rejected_in_production(monkeypatch):
    _set_production(monkeypatch, FRONTEND_URL=None)
    with pytest.raises(ValueError, match="FRONTEND_URL is required"):
        Settings()


def test_production_accepts_https_nhaav_com_and_normalizes_trailing_slash(monkeypatch):
    _set_production(monkeypatch, FRONTEND_URL="https://nhaav.com")
    assert Settings().FRONTEND_URL == "https://nhaav.com"

    _set_production(monkeypatch, FRONTEND_URL="https://nhaav.com/")
    assert Settings().FRONTEND_URL == "https://nhaav.com"


def test_production_rejects_malformed_url_through_settings(monkeypatch):
    _set_production(monkeypatch, FRONTEND_URL="https://nhaav.com/login")
    with pytest.raises(ValueError, match="FRONTEND_URL"):
        Settings()


# --------------------------------------------------------------- cookies
def test_production_cookie_secure_defaults_to_true(monkeypatch):
    _set_production(monkeypatch, COOKIE_SECURE=None)
    assert Settings().COOKIE_SECURE is True


@pytest.mark.parametrize("value", ["true", "1", "yes", "on"])
def test_production_accepts_secure_cookie_values(monkeypatch, value):
    _set_production(monkeypatch, COOKIE_SECURE=value)
    assert Settings().COOKIE_SECURE is True


@pytest.mark.parametrize("value", ["false", "0", "no", "off", ""])
def test_production_rejects_insecure_cookie_values(monkeypatch, value):
    _set_production(monkeypatch, COOKIE_SECURE=value)
    with pytest.raises(ValueError, match="COOKIE_SECURE must be true"):
        Settings()


# ------------------------------------------- valid production combinations
def test_production_accepts_smtp_configuration(monkeypatch):
    _set_production(monkeypatch)
    settings = Settings()
    assert settings.EMAIL_BACKEND == "smtp"
    assert settings.COOKIE_SECURE is True
    assert settings.FRONTEND_URL == "https://nhaav.com"


def test_production_accepts_resend_configuration(monkeypatch):
    _set_production(
        monkeypatch,
        EMAIL_BACKEND="resend",
        RESEND_API_KEY="re_test_secret",
        EMAIL_FROM="no-reply@nhaav.com",
        EMAIL_HOST=None,
        EMAIL_HOST_USER=None,
        EMAIL_HOST_PASSWORD=None,
    )
    settings = Settings()
    assert settings.EMAIL_BACKEND == "resend"
    assert settings.RESEND_API_KEY == "re_test_secret"


def test_insecure_cookie_is_rejected_even_with_valid_resend(monkeypatch):
    _set_production(
        monkeypatch,
        EMAIL_BACKEND="resend",
        RESEND_API_KEY="re_test_secret",
        COOKIE_SECURE="false",
    )
    with pytest.raises(ValueError, match="COOKIE_SECURE must be true"):
        Settings()


@pytest.mark.parametrize(
    "overrides, expected",
    [
        ({"EMAIL_BACKEND": "console"}, "EMAIL_BACKEND=console is forbidden"),
        ({"EMAIL_HOST": ""}, "EMAIL_HOST"),
        ({"EMAIL_BACKEND": "resend", "RESEND_API_KEY": None}, "RESEND_API_KEY"),
        ({"STORAGE_BACKEND": "local"}, "STORAGE_BACKEND=s3 is required"),
        ({"JWT_SECRET": "short"}, "JWT_SECRET must be at least 32"),
        ({"CORS_ORIGINS": "*"}, "CORS_ORIGINS='*' is not allowed"),
        ({"FRONTEND_URL": "http://localhost:5173"}, "FRONTEND_URL"),
    ],
)
def test_existing_production_fail_fasts_still_fire(monkeypatch, overrides, expected):
    _set_production(monkeypatch, **overrides)
    with pytest.raises(ValueError) as excinfo:
        Settings()
    assert expected in str(excinfo.value)


# --------------------------------------------- development / staging parity
def test_development_keeps_local_defaults_and_http(monkeypatch):
    _configure_console(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", "development")

    settings = Settings()
    assert settings.FRONTEND_URL == "http://localhost:5173"
    assert settings.COOKIE_SECURE is False

    monkeypatch.setenv("FRONTEND_URL", "http://localhost:5173/")
    monkeypatch.setenv("COOKIE_SECURE", "false")
    settings = Settings()
    assert settings.FRONTEND_URL == "http://localhost:5173"
    assert settings.COOKIE_SECURE is False


def test_staging_keeps_secure_default_and_existing_override(monkeypatch):
    _configure_console(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", "staging")

    settings = Settings()
    assert settings.COOKIE_SECURE is True
    assert settings.FRONTEND_URL == "http://localhost:5173"

    monkeypatch.setenv("COOKIE_SECURE", "false")
    monkeypatch.setenv("FRONTEND_URL", "http://staging.example.com/")
    settings = Settings()
    assert settings.COOKIE_SECURE is False
    assert settings.FRONTEND_URL == "http://staging.example.com"


# ---------------------------------------------------- preflight consistency
def _load_preflight():
    spec = importlib.util.spec_from_file_location(
        "nhaav_check_production_config_test", PREFLIGHT_PATH
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    module.PROBLEMS.clear()
    module.NOTES.clear()
    return module


def test_preflight_passes_valid_smtp_production_config(monkeypatch, capsys):
    _set_production(monkeypatch)
    assert _load_preflight().main() == 0
    out = capsys.readouterr().out
    assert "READY" in out
    assert "OK    FRONTEND_URL - https://nhaav.com" in out


def test_preflight_passes_valid_resend_production_config(monkeypatch, capsys):
    _set_production(
        monkeypatch,
        EMAIL_BACKEND="resend",
        RESEND_API_KEY="re_test_secret",
        EMAIL_FROM="no-reply@nhaav.com",
        EMAIL_HOST=None,
        EMAIL_HOST_USER=None,
        EMAIL_HOST_PASSWORD=None,
    )
    assert _load_preflight().main() == 0
    out = capsys.readouterr().out
    assert "READY" in out
    assert "OK    EMAIL_BACKEND - resend" in out


def test_preflight_reports_insecure_cookie_like_settings(monkeypatch, capsys):
    _set_production(monkeypatch, COOKIE_SECURE="false")
    assert _load_preflight().main() == 1
    out = capsys.readouterr().out
    assert "COOKIE_SECURE must be true" in out
    assert "NOT READY" not in out  # Settings refuses before section output


def test_preflight_reports_invalid_frontend_url_like_settings(monkeypatch, capsys):
    _set_production(monkeypatch, FRONTEND_URL="http://localhost:5173")
    assert _load_preflight().main() == 1
    out = capsys.readouterr().out
    assert "FRONTEND_URL must use https://" in out
