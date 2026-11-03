// Phone / email change: API failures reach the profile screen as sentences, not raw JSON,
// and a mistyped code does not end the session.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { confirmEmailChange, confirmPhoneChange, startEmailChange, startPhoneChange } from './auth';
import { AuthError } from './authErrors';
import { mockApi, rateLimited } from '../test-utils/authHarness';

const TOKEN = 'session-token';

beforeEach(() => {
  localStorage.clear();
  localStorage.setItem('weespas_token', TOKEN);
});
afterEach(() => {
  vi.unstubAllGlobals();
});

describe('contact-change API helpers', () => {
  it('send the bearer token and the expected body', async () => {
    const api = mockApi({
      'POST /me/phone/start-change': () => ({ body: { ok: true, expires_in: 300 } }),
      'POST /me/email/start-change': () => ({ body: { ok: true, expires_in: 300 } }),
    });
    await startPhoneChange(TOKEN, '+254712345678');
    await startEmailChange(TOKEN, 'new@example.com');
    expect(api.calls[0].headers.Authorization).toBe(`Bearer ${TOKEN}`);
    expect(api.calls[0].body).toEqual({ new_phone: '+254712345678' });
    expect(api.calls[1].body).toEqual({ new_email: 'new@example.com' });
  });

  it('a wrong code (400) is a readable error and leaves the session alone', async () => {
    mockApi({
      'POST /me/phone/confirm': () => ({
        status: 400,
        body: { detail: { code: 'invalid_code', message: 'That code is incorrect or has expired. Check the code, or request a new one.' } },
      }),
    });
    const err = await confirmPhoneChange(TOKEN, '000000').catch((e) => e);
    expect(err).toBeInstanceOf(AuthError);
    expect(err.message).toBe('That code is incorrect or has expired. Check the code, or request a new one.');
    expect(err.message).not.toMatch(/Request failed|\{|detail/);
    expect(localStorage.getItem('weespas_token')).toBe(TOKEN);
  });

  it('a rate limit carries its wait and the server sentence', async () => {
    mockApi({
      'POST /me/email/confirm': () =>
        rateLimited('locked', 600, 'Too many incorrect codes. For your security, please wait 10 minutes before trying again.'),
      'POST /me/phone/start-change': () =>
        rateLimited('cooldown', 42, 'Please wait 42 seconds before requesting another code.'),
    });
    const locked = await confirmEmailChange(TOKEN, '000000').catch((e) => e);
    expect(locked.retryAfter).toBe(600);
    expect(locked.message).toMatch(/wait 10 minutes/);
    const cooldown = await startPhoneChange(TOKEN, '+254712345678').catch((e) => e);
    expect(cooldown.message).toBe('Please wait 42 seconds before requesting another code.');
  });

  it('keeps legacy string errors readable (e.g. a number that is already taken)', async () => {
    mockApi({
      'POST /me/phone/start-change': () => ({ status: 409, body: { detail: 'Phone number already registered to another account' } }),
    });
    const err = await startPhoneChange(TOKEN, '+254712345678').catch((e) => e);
    expect(err.message).toBe('Phone number already registered to another account');
  });

  it('never shows the browser\'s network error text', async () => {
    mockApi({});
    const err = await startEmailChange(TOKEN, 'new@example.com').catch((e) => e);
    expect(err.message).toMatch(/couldn't reach Weespas/i);
  });
});
