import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  createCsrfTokenManager,
  isCsrfRejection,
  retryAfterCsrfRejection,
} from './csrf.ts';

function jsonResponse(body: unknown, ok = true, status = ok ? 200 : 400) {
  return {
    ok,
    status,
    json: async () => body,
  } as unknown as Response;
}

test('safe methods need no CSRF token and do not fetch one', async () => {
  let calls = 0;
  const manager = createCsrfTokenManager({
    apiBaseUrl: 'https://api.nhaav.com',
    fetchImpl: (async () => {
      calls += 1;
      return jsonResponse({ csrf_token: 'tok' });
    }) as typeof fetch,
  });

  assert.deepEqual(await manager.getHeaders('GET'), {});
  assert.deepEqual(await manager.getHeaders('OPTIONS'), {});
  assert.equal(calls, 0);
});

test('page reload fetches the token once from /auth/csrf with credentials and device headers', async () => {
  const calls: Array<{ url: string; init: RequestInit }> = [];
  const manager = createCsrfTokenManager({
    apiBaseUrl: 'https://api.nhaav.com/',
    getDeviceHeaders: () => ({ 'X-Device-Id': 'device-1' }),
    fetchImpl: (async (url: string, init: RequestInit) => {
      calls.push({ url, init });
      return jsonResponse({ csrf_token: 'reloaded-token' });
    }) as unknown as typeof fetch,
  });

  const [a, b] = await Promise.all([
    manager.getHeaders('POST'),
    manager.getHeaders('PATCH'),
  ]);
  assert.deepEqual(a, { 'X-CSRF-Token': 'reloaded-token' });
  assert.deepEqual(b, { 'X-CSRF-Token': 'reloaded-token' });
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, 'https://api.nhaav.com/auth/csrf');
  assert.equal(calls[0].init.credentials, 'include');
  assert.equal(calls[0].init.method, 'GET');
  assert.equal(
    (calls[0].init.headers as Record<string, string>)['X-Device-Id'],
    'device-1',
  );

  // Cached token is reused for the next write in the same page.
  await manager.getHeaders('DELETE');
  assert.equal(calls.length, 1);
});

test('login and refresh responses update the in-memory token', async () => {
  const manager = createCsrfTokenManager({ apiBaseUrl: 'https://api.nhaav.com' });
  manager.captureToken({ csrf_token: 'login-token' });
  assert.deepEqual(await manager.getHeaders('POST'), {
    'X-CSRF-Token': 'login-token',
  });
  manager.captureToken({ csrf_token: 'refresh-token' });
  assert.deepEqual(await manager.getHeaders('PUT'), {
    'X-CSRF-Token': 'refresh-token',
  });
  manager.clearToken();
  assert.equal(manager.getToken(), null);
});

test('missing csrf_token in a response leaves the current token in place', () => {
  const manager = createCsrfTokenManager({ apiBaseUrl: 'https://api.nhaav.com' });
  manager.setToken('keep-me');
  manager.captureToken({ user: { id: '1' } });
  assert.equal(manager.getToken(), 'keep-me');
});

test('rotation in another tab: a stale token is refreshed and the write retried once', async () => {
  let fetches = 0;
  const manager = createCsrfTokenManager({
    apiBaseUrl: 'https://api.nhaav.com',
    fetchImpl: (async () => {
      fetches += 1;
      return jsonResponse({ csrf_token: 'fresh-token' });
    }) as typeof fetch,
  });
  manager.setToken('stale-token');

  const error = {
    response: { status: 403, data: { detail: 'CSRF token missing or invalid' } },
    config: { url: '/auth/logout', headers: {} as Record<string, string> },
  };
  let retriedConfig: any = null;
  const result = await retryAfterCsrfRejection(error, manager, async (config) => {
    retriedConfig = config;
    return 'ok';
  });
  assert.equal(result, 'ok');
  assert.equal(fetches, 1);
  assert.equal(retriedConfig.headers['X-CSRF-Token'], 'fresh-token');
  assert.equal(retriedConfig._csrfRetried, true);

  // A second rejection on the retry is not retried again.
  const again = await retryAfterCsrfRejection(error, manager, async () => 'unexpected');
  assert.equal(again, null);
});

test('non-CSRF 403 errors are not retried', async () => {
  const manager = createCsrfTokenManager({ apiBaseUrl: 'https://api.nhaav.com' });
  assert.equal(
    isCsrfRejection({
      response: { status: 403, data: { detail: 'Admin access required' } },
      config: {},
    }),
    false,
  );
  const result = await retryAfterCsrfRejection(
    {
      response: { status: 403, data: { detail: 'Admin access required' } },
      config: { headers: {} },
    },
    manager,
    async () => 'unexpected',
  );
  assert.equal(result, null);
});

test('csrf module never reads document.cookie or stores tokens in web storage', () => {
  const source = readFileSync(new URL('./csrf.ts', import.meta.url), 'utf8')
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/\/\/.*/g, '');
  assert.equal(source.includes('document.cookie'), false);
  assert.equal(source.includes('localStorage'), false);
  assert.equal(source.includes('sessionStorage'), false);
});
