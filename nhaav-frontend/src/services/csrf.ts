/**
 * CSRF token manager for the cross-subdomain setup.
 *
 * The backend sets `nhaav_csrf` as a host-only cookie on the API origin
 * (api.nhaav.com). JavaScript on the frontend origin (nhaav.com) cannot read
 * that cookie with `document.cookie`. The token is therefore delivered by the
 * authenticated `GET /auth/csrf` endpoint (and in login/refresh responses) and
 * kept only in memory here. Access and refresh JWTs stay in httpOnly cookies
 * and are never exposed to this module.
 *
 * The module is pure (no import.meta.env) so it can be tested with Node.
 */

export const CSRF_HEADER = 'X-CSRF-Token';
export const CSRF_COOKIE_NAME = 'nhaav_csrf';

export interface CsrfTokenManagerOptions {
  apiBaseUrl: string;
  fetchImpl?: typeof fetch;
  getDeviceHeaders?: () => Record<string, string>;
}

export interface CsrfTokenManager {
  /** Store a token returned by login, admin login, refresh or /auth/csrf. */
  setToken(token: unknown): void;
  /** Capture `csrf_token` from an authenticated API response body. */
  captureToken(data: unknown): void;
  /** Drop the in-memory token (logout, session expiry, CSRF rejection). */
  clearToken(): void;
  /** Current in-memory token, if any. Never reads document.cookie. */
  getToken(): string | null;
  /** Get the token, fetching it once from the API when it is not in memory. */
  ensureToken(forceRefresh?: boolean): Promise<string | null>;
  /** Force a fetch of the current token (used after a 403 rotation). */
  refreshToken(): Promise<string | null>;
  /** Headers for a request method; empty for safe methods. */
  getHeaders(method?: string): Promise<Record<string, string>>;
}

const SAFE_METHODS = new Set(['GET', 'HEAD', 'OPTIONS', 'TRACE']);

export function isSafeMethod(method: string = 'GET'): boolean {
  return SAFE_METHODS.has((method || 'GET').toUpperCase());
}

export function isCsrfRejection(error: any): boolean {
  const response = error?.response;
  if (!response || response.status !== 403) return false;
  const detail = response.data?.detail;
  return typeof detail === 'string' && /csrf/i.test(detail);
}

export function createCsrfTokenManager(
  options: CsrfTokenManagerOptions,
): CsrfTokenManager {
  let token: string | null = null;
  let pending: Promise<string | null> | null = null;

  const base = (options.apiBaseUrl || '').replace(/\/+$/, '');
  const doFetch = () => options.fetchImpl || fetch;

  async function fetchToken(): Promise<string | null> {
    try {
      const headers: Record<string, string> = { Accept: 'application/json' };
      if (options.getDeviceHeaders) {
        Object.assign(headers, options.getDeviceHeaders());
      }
      const response = await doFetch()(`${base}/auth/csrf`, {
        method: 'GET',
        credentials: 'include',
        headers,
      });
      if (!response.ok) return null;
      const data = await response.json().catch(() => null);
      if (data && typeof data.csrf_token === 'string' && data.csrf_token) {
        token = data.csrf_token;
        return token;
      }
      return null;
    } catch {
      return null;
    }
  }

  function ensureToken(forceRefresh: boolean = false): Promise<string | null> {
    if (token && !forceRefresh) return Promise.resolve(token);
    if (pending && !forceRefresh) return pending;
    if (forceRefresh) token = null;
    const request = fetchToken();
    pending = request;
    request.finally(() => {
      if (pending === request) pending = null;
    });
    return request;
  }

  return {
    setToken(value: unknown) {
      if (typeof value === 'string' && value) {
        token = value;
        pending = null;
      }
    },
    captureToken(data: unknown) {
      if (data && typeof data === 'object') {
        const value = (data as { csrf_token?: unknown }).csrf_token;
        if (typeof value === 'string' && value) {
          token = value;
          pending = null;
        }
      }
    },
    clearToken() {
      token = null;
      pending = null;
    },
    getToken() {
      return token;
    },
    ensureToken,
    refreshToken() {
      return ensureToken(true);
    },
    async getHeaders(method: string = 'GET'): Promise<Record<string, string>> {
      if (isSafeMethod(method)) return {};
      const current = await ensureToken(false);
      if (!current) return {};
      return { [CSRF_HEADER]: current };
    },
  };
}

/**
 * Retry a rejected cookie-authenticated write once with a fresh CSRF token.
 *
 * A refresh or login in another tab rotates the CSRF cookie. This tab's cached
 * token is then stale and the next write gets 403. Fetching the current token
 * from /auth/csrf repairs the tab without reloading the page.
 */
export async function retryAfterCsrfRejection<T>(
  error: any,
  manager: CsrfTokenManager,
  retry: (config: any) => Promise<T>,
): Promise<T | null> {
  const config = error?.config;
  if (!config || config._csrfRetried || !isCsrfRejection(error)) return null;
  config._csrfRetried = true;
  const fresh = await manager.refreshToken();
  if (!fresh) return null;
  const headers = config.headers || {};
  if (typeof headers.set === 'function') {
    headers.set(CSRF_HEADER, fresh);
  } else {
    headers[CSRF_HEADER] = fresh;
  }
  config.headers = headers;
  return retry(config);
}
