"""Resend HTTPS email backend tests.

Nothing here touches the network: ``httpx.Client`` is replaced by a fake that
records the request and returns a chosen status (or raises a transport error).
The suite pins the delivery contract:

  * a successful send POSTs to https://api.resend.com/emails with the
    Authorization, Content-Type and User-Agent headers Resend requires;
  * both the plain-text and branded HTML bodies are sent, and the configured
    timeout is passed to the HTTP client;
  * timeout, connection error, authentication rejection, provider error and
    rate limit each surface as ``EmailDeliveryError`` without the API key,
    message body or any token;
  * every transactional workflow routes through the Resend backend when
    EMAIL_BACKEND=resend;
  * production configuration validation rejects a missing key or sender.
"""
import contextlib
import logging

import httpx
import pytest

from app.config import Settings
from app.services import email_service as es


class FakeResponse:
    def __init__(self, status_code: int):
        self.status_code = status_code
        self.text = ""
        self.headers: dict[str, str] = {}


class FakeClient:
    """Records httpx.Client usage instead of performing HTTP requests."""

    instances: list["FakeClient"] = []
    status_code: int = 200
    error: Exception | None = None

    def __init__(self, timeout=None):
        self.timeout = timeout
        self.calls: list[dict] = []
        FakeClient.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def post(self, url, json=None, headers=None):
        self.calls.append({"url": url, "json": json, "headers": headers})
        if FakeClient.error is not None:
            raise FakeClient.error
        return FakeResponse(FakeClient.status_code)


@pytest.fixture(autouse=True)
def _fake_resend(monkeypatch):
    FakeClient.instances = []
    FakeClient.status_code = 200
    FakeClient.error = None
    monkeypatch.setattr(es.httpx, "Client", FakeClient)
    yield
    FakeClient.instances = []


@contextlib.contextmanager
def _capture_email_log():
    messages: list[str] = []

    class _Sink(logging.Handler):
        def emit(self, record):
            messages.append(record.getMessage())

    logger = logging.getLogger("nhaav.email")
    sink = _Sink()
    previous_level, previous_disabled = logger.level, logger.disabled
    logger.addHandler(sink)
    logger.setLevel(logging.DEBUG)
    logger.disabled = False
    try:
        yield messages
    finally:
        logger.removeHandler(sink)
        logger.setLevel(previous_level)
        logger.disabled = previous_disabled


def _backend(**overrides):
    kwargs = dict(
        api_key="re_test_secret_key_value",
        from_addr="no-reply@nhaav.com",
        from_name="Nhaav",
        timeout=10,
    )
    kwargs.update(overrides)
    return es.ResendEmailBackend(**kwargs)


# ----------------------------------------------------------------- happy path
def test_successful_send_posts_to_resend_with_required_headers():
    result = _backend().send(
        "captain@example.com",
        "Verify your email address — Nhaav Maritime",
        "Welcome.\n\nhttps://app.nhaav.com/login?verify_token=VTOKEN\n",
    )

    assert result is True
    client = FakeClient.instances[-1]
    assert client.timeout == 10
    assert len(client.calls) == 1
    call = client.calls[0]
    assert call["url"] == "https://api.resend.com/emails"

    headers = call["headers"]
    assert headers["Authorization"] == "Bearer re_test_secret_key_value"
    assert headers["Content-Type"] == "application/json"
    assert headers["User-Agent"].strip() != ""

    payload = call["json"]
    assert payload["from"] == "Nhaav <no-reply@nhaav.com>"
    assert payload["to"] == ["captain@example.com"]
    assert payload["subject"] == "Verify your email address — Nhaav Maritime"
    assert "verify_token=VTOKEN" in payload["text"]
    assert "verify_token=VTOKEN" in payload["html"]
    assert ">Continue<" in payload["html"]


def test_payload_preserves_plain_text_and_html_bodies():
    body = "First line.\n\nhttps://app.nhaav.com/reset?token=ABC\n\nSecond line."
    backend = _backend(from_name="")
    backend.send("a@example.com", "Reset", body)

    payload = FakeClient.instances[-1].calls[0]["json"]
    assert payload["from"] == "no-reply@nhaav.com"
    assert payload["text"] == body
    assert "<!doctype html>" in payload["html"]
    assert "First line." in payload["html"]
    assert "Second line." in payload["html"]


def test_configured_timeout_is_passed_to_the_http_client():
    _backend(timeout=7).send("a@example.com", "s", "body")
    assert FakeClient.instances[-1].timeout == 7


def test_success_logs_summary_without_key_or_token():
    with _capture_email_log() as logged:
        _backend().send("a@example.com", "Verify", "token: SUPERSECRETTOKEN\n")

    summary = " ".join(logged)
    assert "a@example.com" in summary
    assert "Verify" in summary
    assert "re_test_secret_key_value" not in summary
    assert "SUPERSECRETTOKEN" not in summary


# -------------------------------------------------------------------- failures
def test_timeout_raises_delivery_error_without_secret_or_token():
    FakeClient.error = httpx.ReadTimeout("timed out")

    with pytest.raises(es.EmailDeliveryError) as excinfo:
        _backend().send("a@example.com", "Verify", "token: SUPERSECRETTOKEN")

    message = str(excinfo.value)
    assert "timed out" in message.lower()
    assert "re_test_secret_key_value" not in message
    assert "SUPERSECRETTOKEN" not in message


def test_connection_error_raises_delivery_error():
    FakeClient.error = httpx.ConnectError("connection refused")

    with pytest.raises(es.EmailDeliveryError) as excinfo:
        _backend().send("a@example.com", "Verify", "body")

    assert "ConnectError" in str(excinfo.value)
    assert "re_test_secret_key_value" not in str(excinfo.value)


@pytest.mark.parametrize("status", [401, 403])
def test_authentication_rejection_raises_delivery_error(status):
    FakeClient.status_code = status

    with pytest.raises(es.EmailDeliveryError) as excinfo:
        _backend().send("a@example.com", "Verify", "body")

    message = str(excinfo.value)
    assert "rejected" in message.lower()
    assert str(status) in message
    assert "re_test_secret_key_value" not in message


def test_rate_limit_raises_delivery_error():
    FakeClient.status_code = 429

    with pytest.raises(es.EmailDeliveryError) as excinfo:
        _backend().send("a@example.com", "Verify", "body")

    assert "rate limit" in str(excinfo.value).lower()
    assert "429" in str(excinfo.value)


def test_provider_error_raises_delivery_error():
    FakeClient.status_code = 500

    with pytest.raises(es.EmailDeliveryError) as excinfo:
        _backend().send("a@example.com", "Verify", "body")

    assert "500" in str(excinfo.value)


def test_failed_send_never_reports_success(monkeypatch):
    monkeypatch.setattr(es.settings, "EMAIL_BACKEND", "resend")
    monkeypatch.setattr(es.settings, "RESEND_API_KEY", "re_test_secret_key_value")
    monkeypatch.setattr(es.settings, "EMAIL_FROM", "no-reply@nhaav.com")
    FakeClient.status_code = 503

    with pytest.raises(es.EmailDeliveryError):
        es.EmailService.send_verification_email("a@example.com", "VTOKEN")


# ----------------------------------------------------- workflow integration
def _configure_resend(monkeypatch):
    monkeypatch.setattr(es.settings, "EMAIL_BACKEND", "resend")
    monkeypatch.setattr(es.settings, "RESEND_API_KEY", "re_test_secret_key_value")
    monkeypatch.setattr(es.settings, "EMAIL_FROM", "no-reply@nhaav.com")
    monkeypatch.setattr(es.settings, "EMAIL_FROM_NAME", "Nhaav")
    monkeypatch.setattr(es.settings, "EMAIL_TIMEOUT_SECONDS", 10)


def test_all_transactional_workflows_route_through_resend(monkeypatch):
    _configure_resend(monkeypatch)

    assert es.EmailService.send_verification_email("v@example.com", "VTOKEN")
    assert es.EmailService.send_password_reset_email("r@example.com", "RTOKEN")
    assert es.EmailService.send_password_reset_code("c@example.com", "123456")
    assert es.EmailService.send_support_ticket_email(
        ticket_number="NH-1",
        subject_line="Help",
        message="Need help",
        contact_name="Ravi",
        contact_email="ravi@example.com",
        category="technical",
    )
    assert es.EmailService.send_contact_enquiry_email(
        ticket_number="NH-2",
        subject_line="Demo",
        message="Interested",
        contact_name="Asha",
        contact_email="asha@example.com",
    )

    calls = [c for client in FakeClient.instances for c in client.calls]
    assert len(calls) == 5
    recipients = [c["json"]["to"] for c in calls]
    assert recipients[0] == ["v@example.com"]
    assert "verify_token=VTOKEN" in calls[0]["json"]["text"]
    assert "reset_token=RTOKEN" in calls[1]["json"]["text"]
    assert "123456" in calls[2]["json"]["text"]
    assert recipients[3] == [es.settings.SUPPORT_EMAIL]
    assert recipients[4] == [es.settings.CONTACT_EMAIL]
    for call in calls:
        assert call["url"] == "https://api.resend.com/emails"
        assert "<!doctype html>" in call["json"]["html"]
        assert "re_test_secret_key_value" not in str(call["json"])


# --------------------------------------------------- configuration surface
def _clear_resend_env(monkeypatch):
    for name in (
        "EMAIL_BACKEND", "SMTP_BACKEND",
        "EMAIL_HOST", "SMTP_HOST",
        "EMAIL_PORT", "SMTP_PORT",
        "EMAIL_HOST_USER", "SMTP_USERNAME",
        "EMAIL_HOST_PASSWORD", "SMTP_PASSWORD",
        "EMAIL_FROM", "SMTP_FROM_EMAIL",
        "EMAIL_FROM_NAME", "SMTP_FROM_NAME",
        "EMAIL_USE_TLS", "SMTP_USE_TLS",
        "EMAIL_TIMEOUT_SECONDS", "SMTP_TIMEOUT_SECONDS",
        "RESEND_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)


def _set_production_s3(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    # Complete production browser settings so the email fail-fasts are what
    # these tests exercise.
    monkeypatch.setenv("COOKIE_SECURE", "true")
    monkeypatch.setenv("FRONTEND_URL", "https://app.example.com")
    monkeypatch.setenv("STORAGE_BACKEND", "s3")
    monkeypatch.setenv("S3_BUCKET", "nhaav-test")
    monkeypatch.setenv("S3_ACCESS_KEY_ID", "test-key")
    monkeypatch.setenv("S3_SECRET_ACCESS_KEY", "test-secret")


def test_get_email_backend_builds_resend_when_configured(monkeypatch):
    _configure_resend(monkeypatch)
    backend = es.get_email_backend()
    assert isinstance(backend, es.ResendEmailBackend)
    assert backend.from_addr == "no-reply@nhaav.com"
    assert backend.from_name == "Nhaav"
    assert backend.timeout == 10


def test_resend_requires_api_key():
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(es.settings, "EMAIL_BACKEND", "resend")
        mp.setattr(es.settings, "RESEND_API_KEY", "")
        mp.setattr(es.settings, "EMAIL_FROM", "no-reply@nhaav.com")
        with pytest.raises(es.EmailConfigurationError, match="RESEND_API_KEY"):
            es.get_email_backend()


def test_resend_requires_from_address():
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(es.settings, "EMAIL_BACKEND", "resend")
        mp.setattr(es.settings, "RESEND_API_KEY", "re_test_secret_key_value")
        mp.setattr(es.settings, "EMAIL_FROM", "")
        with pytest.raises(es.EmailConfigurationError, match="EMAIL_FROM"):
            es.get_email_backend()


def test_production_accepts_resend_with_key_and_sender(monkeypatch):
    _clear_resend_env(monkeypatch)
    _set_production_s3(monkeypatch)
    monkeypatch.setenv("EMAIL_BACKEND", "resend")
    monkeypatch.setenv("RESEND_API_KEY", "re_test_secret_key_value")
    monkeypatch.setenv("EMAIL_FROM", "no-reply@nhaav.com")

    settings = Settings()
    assert settings.EMAIL_BACKEND == "resend"
    assert settings.RESEND_API_KEY == "re_test_secret_key_value"
    assert settings.EMAIL_FROM == "no-reply@nhaav.com"


def test_production_resend_requires_api_key(monkeypatch):
    _clear_resend_env(monkeypatch)
    _set_production_s3(monkeypatch)
    monkeypatch.setenv("EMAIL_BACKEND", "resend")
    monkeypatch.setenv("EMAIL_FROM", "no-reply@nhaav.com")

    with pytest.raises(ValueError, match="RESEND_API_KEY"):
        Settings()


def test_production_resend_requires_from_address(monkeypatch):
    _clear_resend_env(monkeypatch)
    _set_production_s3(monkeypatch)
    monkeypatch.setenv("EMAIL_BACKEND", "resend")
    monkeypatch.setenv("RESEND_API_KEY", "re_test_secret_key_value")

    with pytest.raises(ValueError, match="EMAIL_FROM"):
        Settings()


def test_production_rejects_unknown_backend_name(monkeypatch):
    _clear_resend_env(monkeypatch)
    _set_production_s3(monkeypatch)
    monkeypatch.setenv("EMAIL_BACKEND", "sendgrid-api")

    with pytest.raises(ValueError, match="not supported"):
        Settings()


def test_console_and_smtp_backends_still_work(monkeypatch):
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(es.settings, "EMAIL_BACKEND", "console")
        assert isinstance(es.get_email_backend(), es.ConsoleEmailBackend)

        mp.setattr(es.settings, "EMAIL_BACKEND", "smtp")
        mp.setattr(es.settings, "EMAIL_HOST", "smtp.test.local")
        mp.setattr(es.settings, "EMAIL_FROM", "no-reply@test.local")
        mp.setattr(es.settings, "EMAIL_HOST_USER", "user")
        mp.setattr(es.settings, "EMAIL_HOST_PASSWORD", "pass")
        assert isinstance(es.get_email_backend(), es.SMTPEmailBackend)


# ------------------------------------------------- Phase 3B readiness checks
def test_https_frontend_links_are_used_in_resend_payloads(monkeypatch):
    _configure_resend(monkeypatch)
    monkeypatch.setattr(es.settings, "FRONTEND_URL", "https://nhaav.com")

    assert es.EmailService.send_verification_email("v@example.com", "VTOKEN")
    assert es.EmailService.send_password_reset_email("r@example.com", "RTOKEN")

    calls = [c for client in FakeClient.instances for c in client.calls]
    assert len(calls) == 2
    for call, token in zip(calls, ("verify_token=VTOKEN", "reset_token=RTOKEN")):
        expected = f"https://nhaav.com/login?{token}"
        text = call["json"]["text"]
        html = call["json"]["html"]
        assert expected in text
        assert f'href="{expected}"' in html
        assert "http://localhost" not in text
        assert "http://localhost" not in html


def test_demo_enquiry_notification_routes_to_contact_inbox_via_resend(monkeypatch):
    _configure_resend(monkeypatch)

    assert es.EmailService.send_contact_enquiry_email(
        ticket_number="NH-DEMO-1",
        subject_line="Demo request",
        message="Please show the platform to our fleet team.",
        contact_name="Asha",
        contact_email="asha@example.com",
        company="Example Shipping",
        phone="+910000000000",
        inquiry_type="other",
    )

    call = FakeClient.instances[-1].calls[0]
    assert call["json"]["to"] == [es.settings.CONTACT_EMAIL]
    assert "NH-DEMO-1" in call["json"]["subject"]
    assert "Demo request" in call["json"]["subject"]
    assert "Enquiry type: other" in call["json"]["text"]
    assert "Please show the platform" in call["json"]["text"]


def test_support_enquiry_notification_routes_to_support_inbox_via_resend(monkeypatch):
    _configure_resend(monkeypatch)

    assert es.EmailService.send_support_ticket_email(
        ticket_number="NH-SUP-1",
        subject_line="Login question",
        message="I need help signing in.",
        contact_name="Ravi",
        contact_email="ravi@example.com",
        category="technical",
    )

    call = FakeClient.instances[-1].calls[0]
    assert call["json"]["to"] == [es.settings.SUPPORT_EMAIL]
    assert "NH-SUP-1" in call["json"]["subject"]
    assert "I need help signing in." in call["json"]["text"]


def test_resend_logs_never_contain_key_tokens_links_or_body(monkeypatch):
    _configure_resend(monkeypatch)
    monkeypatch.setattr(es.settings, "FRONTEND_URL", "https://nhaav.com")

    with _capture_email_log() as success_logs:
        es.EmailService.send_verification_email("v@example.com", "VTOKEN-LOG-CHECK")

    success_summary = " ".join(success_logs)
    assert success_summary  # the summary itself is still logged
    for forbidden in (
        "re_test_secret_key_value",
        "VTOKEN-LOG-CHECK",
        "verify_token",
        "https://nhaav.com",
        "Welcome to Nhaav Maritime",
    ):
        assert forbidden not in success_summary

    FakeClient.status_code = 500
    with _capture_email_log() as failure_logs:
        with pytest.raises(es.EmailDeliveryError) as excinfo:
            es.EmailService.send_password_reset_email(
                "r@example.com", "RTOKEN-LOG-CHECK"
            )

    failure_summary = " ".join(failure_logs) + " " + str(excinfo.value)
    for forbidden in (
        "re_test_secret_key_value",
        "RTOKEN-LOG-CHECK",
        "reset_token",
        "https://nhaav.com",
        "We received a request to reset",
    ):
        assert forbidden not in failure_summary
