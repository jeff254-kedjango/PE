// Harness for "access ends while a protected page is open" tests (StaffPage, StatsPage).
//
// The REAL AuthProvider, SessionGate, router and query client (renderWithAuth) with only `fetch`
// replaced. Access is removed through the real context method — `logout()` — while the page is
// mounted, which is the in-app transition that keeps the page alive (a 401 from the API instead
// reloads the whole document: api/config.ts handleSessionExpired).
// The page wrapper itself (SessionGate, error capture, sign-out control) is ProtectedPage.tsx.
import { vi } from 'vitest';
import { QueryClient } from '@tanstack/react-query';
import { Route } from 'react-router-dom';
import { VERIFIED_USER, type FakeReply } from './authHarness';

export interface Call {
  method: string;
  /** Path relative to /api/v1, WITHOUT the query string. */
  path: string;
  /** Full path relative to /api/v1, query string included. */
  url: string;
  authorized: boolean;
}

type Handler = (call: Call) => FakeReply | Promise<FakeReply>;

/** `fetch` replaced by a router keyed by "METHOD /path" (query string ignored for matching).
 *  Unhandled endpoints answer 404 — never 401, which would make the API client reload the page. */
export function stubApi(handlers: Record<string, Handler>) {
  const calls: Call[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const raw = typeof input === 'string' ? input : input.toString();
    const url = raw.replace(/^https?:\/\/[^/]+/, '').replace(/^\/api\/v1/, '');
    const path = url.split('?')[0];
    const method = (init?.method ?? 'GET').toUpperCase();
    const headers = (init?.headers ?? {}) as Record<string, string>;
    const call: Call = { method, path, url, authorized: Boolean(headers.Authorization ?? headers.authorization) };
    calls.push(call);
    const handler = handlers[`${method} ${path}`];
    const reply: FakeReply = handler ? await handler(call) : { status: 404, body: { detail: 'Not Found' } };
    return new Response(reply.body === undefined ? null : JSON.stringify(reply.body), {
      status: reply.status ?? 200,
      headers: { 'Content-Type': 'application/json', ...(reply.headers ?? {}) },
    });
  });
  vi.stubGlobal('fetch', fetchMock);
  return { calls, fetchMock };
}

/** An unsigned JWT-shaped token carrying a session id, so `logout()` revokes "this device". */
export function fakeToken(sid = 'sess-1'): string {
  const b64 = (o: object) => btoa(JSON.stringify(o)).replace(/=+$/, '').replace(/\+/g, '-').replace(/\//g, '_');
  return `${b64({ alg: 'none' })}.${b64({ sub: 'u-1', sid })}.sig`;
}

/** A user the server confirms, with the given roles. */
export function userWithRoles(...roles: string[]) {
  return { ...VERIFIED_USER, role: roles[0], roles };
}

/** Seed the browser as a signed-in device (the server still confirms it via /auth/me). */
export function seedSession(token: string, user: object) {
  localStorage.setItem('weespas_token', token);
  localStorage.setItem('weespas_user', JSON.stringify(user));
}

export const profileRoute = <Route path="/profile" element={<div>Profile page</div>} />;

/** console.error output React writes for a hook-order violation. */
export function hookOrderMessages(spy: { mock: { calls: unknown[][] } }): string[] {
  return spy.mock.calls
    .map((args) => args.map(String).join(' '))
    .filter((m) => /order of Hooks|Rendered (fewer|more) hooks|Should have a queue/i.test(m));
}

/** Records, at every QueryClient.clear(), the queries that still had a MOUNTED observer.
 *
 *  logout() clears the query cache. If a protected component is still mounted at that moment, a
 *  passive effect it committed earlier (react-query's observer.setOptions) can run right after the
 *  clear, find the cache empty, BUILD A NEW QUERY and fetch it with the token that is being revoked
 *  — measured: 1 sign-out in 25 under load sent `GET /staff/users` after `DELETE /me/sessions`.
 *  So the protected tree must be gone before the cache is cleared: every entry here must be []. */
export function recordObserversAtClear() {
  const seen: string[][] = [];
  const original = QueryClient.prototype.clear;
  const spy = vi.spyOn(QueryClient.prototype, 'clear').mockImplementation(function (this: QueryClient) {
    seen.push(this.getQueryCache().getAll().filter((q) => q.getObserversCount() > 0).map((q) => JSON.stringify(q.queryKey)));
    return original.call(this);
  });
  return { seen, restore: () => spy.mockRestore() };
}
