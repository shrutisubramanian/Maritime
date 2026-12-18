// Single source of truth for the Nhaav backend URL.
//
// SECURITY NOTE: no credential is stored in JavaScript. The session is carried
// by httpOnly cookies (`nhaav_access` / `nhaav_refresh`) that the browser sends
// automatically. The CSRF token is NOT read from document.cookie: the backend
// sets `nhaav_csrf` as a host-only cookie on the API subdomain, so JS on the
// frontend subdomain cannot see it. The token comes from the authenticated
// `GET /auth/csrf` endpoint (or an auth response body) and stays in memory.
//
// Production config: set VITE_API_URL (no trailing slash) and make sure the API
// and the app share a registrable domain, or the cookies will not be sent.
import { createCsrfTokenManager, isCsrfRejection, retryAfterCsrfRejection } from './csrf';
import { getDeviceHeaders } from './device';

/** Normalized (no trailing slash) backend URL. Never throws at import time. */
export const API_BASE_URL = (import.meta.env.VITE_API_URL || 'http://localhost:8000').replace(/\/+$/, '');

const csrfManager = createCsrfTokenManager({
  apiBaseUrl: API_BASE_URL,
  getDeviceHeaders,
});

/** Store a CSRF token returned by an authenticated auth response. */
export function setCsrfToken(token: unknown): void {
  csrfManager.setToken(token);
}

/** Capture `csrf_token` from any authenticated API response body. */
export function captureCsrfToken(data: unknown): void {
  csrfManager.captureToken(data);
}

/** Drop the in-memory CSRF token on logout, expiry or rejection. */
export function clearCsrfToken(): void {
  csrfManager.clearToken();
}

/**
 * Headers that prove a cookie-authenticated request came from the app.
 * Empty for safe methods: a GET changes nothing, so it needs no proof.
 * Async because a page reload must first fetch the token from the API.
 */
export async function getCsrfHeaders(method: string = 'GET'): Promise<Record<string, string>> {
  return csrfManager.getHeaders(method);
}

export function retryWithFreshCsrf<T>(
  error: any,
  retry: (config: any) => Promise<T>,
): Promise<T | null> {
  return retryAfterCsrfRejection(error, csrfManager, retry);
}

export { isCsrfRejection };
