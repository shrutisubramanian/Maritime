"""Session cookies.

The browser client no longer keeps a JWT in `localStorage` (where any script —
including a compromised dependency — could read it). The access and refresh
tokens are set as **httpOnly** cookies instead:

  * `nhaav_access`  — the JWT, path `/`, httpOnly.
  * `nhaav_refresh` — the refresh JWT, path `/auth` (only the refresh and
    logout endpoints receive it), httpOnly.
  * `nhaav_csrf`    — the double-submit half of the CSRF defence. The server
    refuses a cookie-authenticated state-changing request whose `X-CSRF-Token`
    header does not match this cookie. It is NOT read by browser JS: when the
    app and API are on different subdomains the host-only cookie is invisible
    to `document.cookie` on the app origin. The SPA fetches the token from the
    authenticated `GET /auth/csrf` endpoint (or from an auth response body) and
    keeps it in memory. That response is protected by the CORS origin allow-list
    and an explicit Origin/Referer check.

All three cookies stay host-only (no `Domain` attribute), so the browser only
sends them to the API host. `SameSite=Lax` and the API's CORS allow-list stop a
cross-site page from riding the session, and the CSRF token is defence in
depth.

`Secure` is controlled explicitly by `COOKIE_SECURE` (default true in staging
and production, false only for local HTTP development). The API and the app
must share a registrable domain for the cookies to be sent (e.g.
`app.example.com` + `api.example.com`).
"""
import re
import secrets
from urllib.parse import urlsplit

from fastapi import HTTPException, Request, Response, status

from app.config import settings

ACCESS_COOKIE = "nhaav_access"
REFRESH_COOKIE = "nhaav_refresh"
CSRF_COOKIE = "nhaav_csrf"
CSRF_HEADER = "X-CSRF-Token"
REFRESH_COOKIE_PATH = "/auth"

_REFRESH_MAX_AGE = 7 * 24 * 60 * 60


def _secure() -> bool:
    # Explicit configuration so staging (and any other HTTPS deployment) also
    # gets Secure cookies. Local HTTP development opts out via COOKIE_SECURE.
    return bool(settings.COOKIE_SECURE)


def set_session_cookies(
    response: Response,
    access_token: str,
    refresh_token: str | None = None,
) -> str:
    """Attach the session to a response (login, refresh).

    Returns the new CSRF token so the same value can be included in the JSON
    body (an authenticated response the app can read cross-origin under CORS).
    """
    response.set_cookie(
        ACCESS_COOKIE,
        access_token,
        max_age=settings.JWT_EXPIRE_MINUTES * 60,
        httponly=True,
        samesite="lax",
        secure=_secure(),
        path="/",
    )
    if refresh_token:
        response.set_cookie(
            REFRESH_COOKIE,
            refresh_token,
            max_age=_REFRESH_MAX_AGE,
            httponly=True,
            samesite="lax",
            secure=_secure(),
            path=REFRESH_COOKIE_PATH,
        )
    # A fresh CSRF secret per login/refresh keeps a leaked old value useless.
    csrf_token = secrets.token_urlsafe(32)
    response.set_cookie(
        CSRF_COOKIE,
        csrf_token,
        max_age=settings.JWT_EXPIRE_MINUTES * 60,
        httponly=False,
        samesite="lax",
        secure=_secure(),
        path="/",
    )
    return csrf_token


def set_csrf_cookie(response: Response, csrf_token: str) -> None:
    """Set only the CSRF cookie (used to repair a missing token cookie)."""
    response.set_cookie(
        CSRF_COOKIE,
        csrf_token,
        max_age=settings.JWT_EXPIRE_MINUTES * 60,
        httponly=False,
        samesite="lax",
        secure=_secure(),
        path="/",
    )


_DEV_ORIGIN_RE = re.compile(
    r"^http://(localhost|127\.0\.0\.1)(:\d{2,5})?$"
)


def _origin_allowed(origin: str) -> bool:
    """True when the origin is in the explicit CORS allow-list (or dev loopback)."""
    if origin in set(settings.CORS_ORIGINS):
        return True
    return not settings.is_production and bool(_DEV_ORIGIN_RE.match(origin))


def assert_csrf_token_origin(request: Request) -> None:
    """Strict origin control for the CSRF token delivery endpoint.

    A browser sends `Origin` on a cross-origin request. If `Origin` is present it
    must be an allowed app origin. If only `Referer` is present its origin must
    also be allowed. Non-browser callers (no Origin/Referer/Sec-Fetch-Site) are
    allowed so API clients and tests keep working; a browser request marked
    cross-site by `Sec-Fetch-Site` is refused even when Origin is absent.
    """
    origin = request.headers.get("origin")
    if origin is not None:
        if not _origin_allowed(origin):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="CSRF token request origin is not allowed",
            )
        return

    referer = request.headers.get("referer")
    if referer:
        parsed = urlsplit(referer)
        referer_origin = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else ""
        if not referer_origin or not _origin_allowed(referer_origin):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="CSRF token request origin is not allowed",
            )
        return

    fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if fetch_site and fetch_site not in ("same-origin", "same-site"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="CSRF token request origin is not allowed",
        )


def clear_session_cookies(response: Response) -> None:
    """Remove the session from the browser (logout)."""
    response.delete_cookie(
        ACCESS_COOKIE, path="/", samesite="lax", secure=_secure(), httponly=True
    )
    response.delete_cookie(
        REFRESH_COOKIE,
        path=REFRESH_COOKIE_PATH,
        samesite="lax",
        secure=_secure(),
        httponly=True,
    )
    response.delete_cookie(
        CSRF_COOKIE, path="/", samesite="lax", secure=_secure(), httponly=False
    )
