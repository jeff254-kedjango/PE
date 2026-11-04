// Revoked / rejected credentials: which 401 ends the Weespas session and which does not.
//  * a Weespas 401 (expired, invalid, `session_revoked`) clears the session and goes to sign-in;
//  * a 401 to a token this device has already REPLACED is a stale request, not a dead session;
//  * a wrong old password on change-password (the backend answers 401) is not a dead session;
//  * a COMMERCE 401 rejects the commerce token only — renewed and the request re-sent once,
//    Weespas untouched; a refused renewal is an error, not a loop or a sign-out.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { changePassword, revokeAllOtherSessions } from './auth';
import { AuthError } from './authErrors';
import { getCommerceSession, getMyStorefront } from './commerce';
import { DownstreamAuthError, fetchJson, setDownstreamRenewer, API_BASE_URL } from './config';
import { mockApi } from '../test-utils/authHarness';

const TOKEN = 'session-token';
const REVOKED = {
  status: 401,
  body: { detail: { code: 'session_revoked', message: 'Your session has ended. Please sign in again.' } },
};
const COMMERCE = { token: 'commerce-token', commerce_url: 'http://commerce.test' };

beforeEach(() => {
  localStorage.clear();
  localStorage.setItem('weespas_token', TOKEN);
  localStorage.setItem('weespas_user', JSON.stringify({ id: 'u-1' }));
});
afterEach(() => {
  vi.unstubAllGlobals();
});

describe('change password', () => {
  it('a wrong old password is a readable error and keeps the session', async () => {
    const api = mockApi({
      'POST /auth/change-password': () => ({ status: 401, body: { detail: 'Current password is incorrect' } }),
      'GET /auth/me': () => ({ body: { id: 'u-1' } }),
    });
    const err = await changePassword(TOKEN, 'not-it', 'brand-new-pass').catch((e) => e);
    expect(err).toBeInstanceOf(AuthError);
    expect(err.message).toBe('Your current password is incorrect.');
    expect(localStorage.getItem('weespas_token')).toBe(TOKEN);
    expect(api.callsTo('GET /auth/me')).toHaveLength(1);
  });

  it('a revoked session is dropped', async () => {
    mockApi({
      'POST /auth/change-password': () => REVOKED,
      'GET /auth/me': () => REVOKED,
    });
    await changePassword(TOKEN, 'old', 'brand-new-pass').catch(() => undefined);
    expect(localStorage.getItem('weespas_token')).toBeNull();
    expect(localStorage.getItem('weespas_user')).toBeNull();
  });

  it('returns the fresh token on success', async () => {
    mockApi({ 'POST /auth/change-password': () => ({ body: { ok: true, token: 'fresh' } }) });
    await expect(changePassword(TOKEN, 'old', 'brand-new-pass')).resolves.toEqual({ ok: true, token: 'fresh' });
  });

  it('other failures (400) carry the server sentence and keep the session', async () => {
    mockApi({
      'POST /auth/change-password': () => ({ status: 400, body: { detail: 'New password must differ from the old one' } }),
    });
    const err = await changePassword(TOKEN, 'same-pass', 'same-pass').catch((e) => e);
    expect(err.message).toBe('New password must differ from the old one');
    expect(localStorage.getItem('weespas_token')).toBe(TOKEN);
  });
});

describe('sign out other devices', () => {
  it('a revoked session is dropped instead of a raw "revoke-all failed: 401"', async () => {
    mockApi({ 'DELETE /me/sessions': () => REVOKED });
    await revokeAllOtherSessions(TOKEN).catch(() => undefined);
    expect(localStorage.getItem('weespas_token')).toBeNull();
  });

  it('a server error keeps the session and reads as a sentence', async () => {
    mockApi({ 'DELETE /me/sessions': () => ({ status: 503, body: { detail: 'Temporarily unavailable' } }) });
    const err = await revokeAllOtherSessions(TOKEN).catch((e) => e);
    expect(err).toBeInstanceOf(AuthError);
    expect(err.message).not.toMatch(/revoke-all failed|\{|detail/);
    expect(localStorage.getItem('weespas_token')).toBe(TOKEN);
  });
});

describe('a 401 to a token this device already replaced', () => {
  it('fails that request but keeps the (newer) stored session', async () => {
    mockApi({ 'GET /me/sessions': () => REVOKED });
    localStorage.setItem('weespas_token', 'rotated-token');
    const err = await fetchJson(`${API_BASE_URL}/me/sessions`, {
      headers: { Authorization: `Bearer ${TOKEN}` },
    }).catch((e) => e);
    expect(err).toBeInstanceOf(Error);
    expect(localStorage.getItem('weespas_token')).toBe('rotated-token');
  });

  it('the current token being refused still ends the session', async () => {
    mockApi({ 'GET /me/sessions': () => REVOKED });
    await fetchJson(`${API_BASE_URL}/me/sessions`, { headers: { Authorization: `Bearer ${TOKEN}` } })
      .catch(() => undefined);
    expect(localStorage.getItem('weespas_token')).toBeNull();
  });
});

describe('commerce (downstream) credentials', () => {
  const bearer = (call: { headers: unknown }) => new Headers(call.headers as HeadersInit).get('Authorization');

  it('a commerce 401 renews the commerce token and re-sends the request once; Weespas kept', async () => {
    const renewer = vi.fn(async () => 'fresh-commerce-token');
    const off = setDownstreamRenewer(renewer);
    const api = mockApi({
      'GET /shops/mine': (call) =>
        bearer(call) === 'Bearer fresh-commerce-token'
          ? { body: { shops: [] } }
          : { status: 401, body: { detail: 'Session revoked' } },
    });
    await expect(getMyStorefront(COMMERCE)).resolves.toEqual({ shops: [] });
    off();
    expect(renewer).toHaveBeenCalledWith('commerce', 'commerce-token');
    expect(api.callsTo('GET /shops/mine').map(bearer)).toEqual([
      'Bearer commerce-token',
      'Bearer fresh-commerce-token',
    ]);
    expect(localStorage.getItem('weespas_token')).toBe(TOKEN);
  });

  it('a refused renewal is a DownstreamAuthError: no third attempt, no sign-out', async () => {
    const off = setDownstreamRenewer(async () => 'fresh-commerce-token');
    const api = mockApi({ 'GET /shops/mine': () => ({ status: 401, body: { detail: 'Session revoked' } }) });
    const err = await getMyStorefront(COMMERCE).catch((e) => e);
    off();
    expect(err).toBeInstanceOf(DownstreamAuthError);
    expect(err.token).toBe('commerce-token');
    expect(api.callsTo('GET /shops/mine')).toHaveLength(2);
    expect(localStorage.getItem('weespas_token')).toBe(TOKEN);
  });

  it('with no renewal available the first refusal is the error', async () => {
    const off = setDownstreamRenewer(async () => null);
    const api = mockApi({ 'GET /shops/mine': () => ({ status: 401, body: { detail: 'Token expired' } }) });
    await expect(getMyStorefront(COMMERCE)).rejects.toBeInstanceOf(DownstreamAuthError);
    off();
    expect(api.callsTo('GET /shops/mine')).toHaveLength(1);
    expect(localStorage.getItem('weespas_token')).toBe(TOKEN);
  });

  it('a Weespas 401 while minting the commerce token is the Weespas session ending', async () => {
    mockApi({ 'GET /commerce/session-token': () => REVOKED });
    await getCommerceSession(TOKEN).catch(() => undefined);
    expect(localStorage.getItem('weespas_token')).toBeNull();
  });
});
