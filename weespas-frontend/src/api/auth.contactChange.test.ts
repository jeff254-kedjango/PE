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

describe('phone change re-authentication and token rotation', () => {
  it('sends the current password with the start, and the current-phone code with the confirm', async () => {
    const api = mockApi({
      'POST /me/phone/start-change': () => ({ body: { ok: true, expires_in: 300, current_phone_code_sent: false } }),
      'POST /me/phone/confirm': () => ({ body: { id: 'u1', phone: '+254712345678', token: 'fresh-token' } }),
    });
    const started = await startPhoneChange(TOKEN, '+254712345678', 'my-password');
    expect(api.calls[0].body).toEqual({ new_phone: '+254712345678', current_password: 'my-password' });
    expect(started.current_phone_code_sent).toBe(false);

    const confirmed = await confirmPhoneChange(TOKEN, '123456', '654321');
    expect(api.calls[1].body).toEqual({ otp: '123456', current_otp: '654321' });
    // The fresh token for this device comes back with the user.
    expect(confirmed.token).toBe('fresh-token');
  });

  it('a refused re-authentication (403) is a readable error and does NOT sign the user out', async () => {
    mockApi({
      'POST /me/phone/start-change': () => ({
        status: 403,
        body: { detail: { code: 'reauthentication_required', message: 'Enter your current password to change your phone number.' } },
      }),
    });
    const err = await startPhoneChange(TOKEN, '+254712345678', 'wrong').catch((e) => e);
    expect(err).toBeInstanceOf(AuthError);
    expect(err.message).toBe('Enter your current password to change your phone number.');
    expect(localStorage.getItem('weespas_token')).toBe(TOKEN);
  });

  it('a revoked session (401) is dropped like any dead session', async () => {
    mockApi({
      'POST /me/phone/confirm': () => ({
        status: 401,
        body: { detail: { code: 'session_revoked', message: 'Your session has ended. Please sign in again.' } },
      }),
    });
    await confirmPhoneChange(TOKEN, '123456').catch(() => undefined);
    expect(localStorage.getItem('weespas_token')).toBeNull();
  });
});
