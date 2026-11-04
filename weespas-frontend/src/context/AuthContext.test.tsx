// AuthContext: what counts as "signed in" comes from the server, never from stored state.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, screen, waitFor } from '@testing-library/react';
import { useAuth } from './AuthContext';
import { AuthError } from '../api/authErrors';
import type { User } from '../types/auth';
import { CODE_SENT, VERIFIED_USER, deferred, mockApi, rateLimited, renderWithAuth } from '../test-utils/authHarness';

let auth: ReturnType<typeof useAuth>;

const Probe = () => {
  auth = useAuth();
  return (
    <div>
      <span data-testid="authed">{String(auth.isAuthenticated)}</span>
      <span data-testid="restoring">{String(auth.isRestoring)}</span>
      <span data-testid="role">{auth.user?.role ?? 'none'}</span>
      <span data-testid="token">{auth.token ?? 'none'}</span>
    </div>
  );
};

const STALE_ADMIN = { ...VERIFIED_USER, role: 'admin', roles: ['admin'] };

function seedStorage(user: object = STALE_ADMIN, token = 'stored-token') {
  localStorage.setItem('weespas_token', token);
  localStorage.setItem('weespas_user', JSON.stringify(user));
}

beforeEach(() => {
  localStorage.clear();
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('restoring a stored session', () => {
  it('is not authenticated while the server has not answered, whatever localStorage says', async () => {
    seedStorage();
    const gate = deferred<{ status: number; body: unknown }>();
    mockApi({ 'GET /auth/me': () => gate.promise });

    renderWithAuth(<Probe />);
    expect(screen.getByTestId('restoring')).toHaveTextContent('true');
    expect(screen.getByTestId('authed')).toHaveTextContent('false');
    expect(screen.getByTestId('role')).toHaveTextContent('none'); // NOT "admin" from storage

    await act(async () => {
      gate.resolve({ status: 200, body: VERIFIED_USER });
    });
    await waitFor(() => expect(screen.getByTestId('restoring')).toHaveTextContent('false'));
    expect(screen.getByTestId('authed')).toHaveTextContent('true');
  });

  it('takes the role from the server, not from the stored user', async () => {
    seedStorage(STALE_ADMIN);
    mockApi({ 'GET /auth/me': () => ({ body: VERIFIED_USER }) }); // server: plain user

    renderWithAuth(<Probe />);
    await waitFor(() => expect(screen.getByTestId('authed')).toHaveTextContent('true'));
    expect(screen.getByTestId('role')).toHaveTextContent('user');
    expect(JSON.parse(localStorage.getItem('weespas_user')!).role).toBe('user');
  });

  it.each([
    ['an expired or invalid token', 401, { detail: 'Invalid or expired token' }],
    ['a deactivated account', 401, { detail: 'User not found' }],
    ['an account whose phone was never verified', 401, { detail: { code: 'phone_verification_required', message: 'Please verify your phone number to continue.' } }],
    ['a forbidden session', 403, { detail: 'Forbidden' }],
  ])('signs out and wipes storage for %s', async (_label, status, body) => {
    seedStorage();
    mockApi({ 'GET /auth/me': () => ({ status, body }) });

    renderWithAuth(<Probe />);
    await waitFor(() => expect(screen.getByTestId('restoring')).toHaveTextContent('false'));
    expect(screen.getByTestId('authed')).toHaveTextContent('false');
    expect(screen.getByTestId('role')).toHaveTextContent('none');
    expect(screen.getByTestId('token')).toHaveTextContent('none');
    expect(localStorage.getItem('weespas_token')).toBeNull();
    expect(localStorage.getItem('weespas_user')).toBeNull();
  });

  it('stays signed out when the server cannot be reached — but keeps the token for next time', async () => {
    vi.useFakeTimers();
    seedStorage();
    const api = mockApi({}); // every request rejects like a dead network

    renderWithAuth(<Probe />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000); // past both retries
    });

    expect(api.callsTo('GET /auth/me')).toHaveLength(3); // initial + 2 retries
    expect(screen.getByTestId('restoring')).toHaveTextContent('false');
    expect(screen.getByTestId('authed')).toHaveTextContent('false'); // the stored admin is NOT trusted
    expect(screen.getByTestId('role')).toHaveTextContent('none');
    expect(localStorage.getItem('weespas_token')).toBe('stored-token'); // not thrown away
  });

  it('recovers when a retry reaches the server', async () => {
    vi.useFakeTimers();
    seedStorage();
    let attempts = 0;
    mockApi({
      'GET /auth/me': () => {
        attempts += 1;
        return attempts === 1 ? { status: 503, body: { detail: 'down' } } : { body: VERIFIED_USER };
      },
    });

    renderWithAuth(<Probe />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(screen.getByTestId('authed')).toHaveTextContent('true');
    expect(localStorage.getItem('weespas_token')).toBe('stored-token');
  });

  it('has nothing to restore for a first-time visitor (no flash of a loading gate)', () => {
    const api = mockApi({});
    renderWithAuth(<Probe />);
    expect(screen.getByTestId('restoring')).toHaveTextContent('false');
    expect(screen.getByTestId('authed')).toHaveTextContent('false');
    expect(api.calls).toHaveLength(0);
  });
});

describe('sign-up', () => {
  it('step one stores no session and step two does', async () => {
    const api = mockApi({
      'POST /auth/register': () => ({
        status: 202,
        body: {
          verification_required: true, registration_id: 'reg-123', phone_hint: '+254•••••678',
          message: 'We sent a 6-digit code to your phone.', expires_in: 300, resend_after: 60,
        },
      }),
      'POST /auth/register/verify': () => ({ status: 201, body: { token: 'fresh-token', user: VERIFIED_USER } }),
    });
    renderWithAuth(<Probe />);

    let pending: any;
    await act(async () => {
      pending = await auth.register({ name: 'A', email: 'a@b.co', phone: '+254712345678', password: 'long-enough' });
    });
    expect(pending.registration_id).toBe('reg-123');
    expect(screen.getByTestId('authed')).toHaveTextContent('false');
    expect(localStorage.getItem('weespas_token')).toBeNull();

    await act(async () => {
      await auth.verifyRegistration('reg-123', '123456');
    });
    expect(api.callsTo('POST /auth/register/verify')[0].body).toEqual({ registration_id: 'reg-123', otp: '123456' });
    expect(screen.getByTestId('authed')).toHaveTextContent('true');
    expect(localStorage.getItem('weespas_token')).toBe('fresh-token');
  });

  it('does not treat a legacy "token in the register response" as a sign-in', async () => {
    mockApi({ 'POST /auth/register': () => ({ status: 201, body: { token: 'sneaky', user: VERIFIED_USER } }) });
    renderWithAuth(<Probe />);
    await act(async () => {
      await expect(
        auth.register({ name: 'A', email: 'a@b.co', phone: '+254712345678', password: 'long-enough' }),
      ).rejects.toBeInstanceOf(AuthError);
    });
    expect(screen.getByTestId('authed')).toHaveTextContent('false');
    expect(localStorage.getItem('weespas_token')).toBeNull();
  });
});

describe('sign-in', () => {
  it('a phone-code request yields timings and no session', async () => {
    mockApi({ 'POST /auth/login': () => ({ body: CODE_SENT }) });
    renderWithAuth(<Probe />);
    let result: any;
    await act(async () => {
      result = await auth.login({ phone: '+254712345678' });
    });
    expect(result).toEqual(CODE_SENT);
    expect(result).not.toHaveProperty('otp');
    expect(screen.getByTestId('authed')).toHaveTextContent('false');
  });

  it('surfaces "verify your phone" as a typed error and stores nothing', async () => {
    mockApi({
      'POST /auth/login': () => ({
        status: 403,
        body: { detail: { code: 'phone_verification_required', message: 'Please verify your phone number to continue.', phone_hint: '+254•••••678' } },
      }),
    });
    renderWithAuth(<Probe />);
    let caught: unknown;
    await act(async () => {
      caught = await auth.login({ email: 'a@b.co', password: 'pw' }).catch((e) => e);
    });
    expect(caught).toBeInstanceOf(AuthError);
    expect((caught as AuthError).code).toBe('phone_verification_required');
    expect((caught as AuthError).phoneHint).toBe('+254•••••678');
    expect(screen.getByTestId('authed')).toHaveTextContent('false');
    expect(localStorage.getItem('weespas_token')).toBeNull();
  });

  it('maps a rate limit and a dead network to human messages', async () => {
    const api = mockApi({
      'POST /auth/resend-otp': () => rateLimited('cooldown', 42, 'Please wait 42 seconds before requesting another code.'),
    });
    renderWithAuth(<Probe />);
    let limited: any;
    await act(async () => {
      limited = await auth.resendOtp('+254712345678').catch((e) => e);
    });
    expect(limited.retryAfter).toBe(42);
    expect(limited.message).toBe('Please wait 42 seconds before requesting another code.');

    api.fetchMock.mockRejectedValueOnce(new TypeError('Failed to fetch'));
    let offline: any;
    await act(async () => {
      offline = await auth.verifyOtp({ phone: '+254712345678', otp: '123456' }).catch((e) => e);
    });
    expect(offline.code).toBe('network');
    expect(offline.message).not.toMatch(/Failed to fetch/);
  });

  it('reports whether the server cleared the password, and refuses a reply with no session', async () => {
    const api = mockApi({
      'POST /auth/verify-otp': () => ({ body: { token: 't', user: VERIFIED_USER, password_cleared: true } }),
    });
    renderWithAuth(<Probe />);
    let result: any;
    await act(async () => {
      result = await auth.verifyOtp({ phone: '+254712345678', otp: '123456' });
    });
    expect(result).toEqual({ passwordCleared: true });

    act(() => auth.logout());
    api.fetchMock.mockResolvedValueOnce(new Response(JSON.stringify({ ok: true }), { status: 200 }));
    let caught: any;
    await act(async () => {
      caught = await auth.verifyOtp({ phone: '+254712345678', otp: '123456' }).catch((e) => e);
    });
    expect(caught).toBeInstanceOf(AuthError);
    expect(screen.getByTestId('authed')).toHaveTextContent('false');
    expect(localStorage.getItem('weespas_token')).toBeNull();
  });

  it('logout clears the session', async () => {
    mockApi({ 'POST /auth/verify-otp': () => ({ body: { token: 't', user: VERIFIED_USER } }) });
    renderWithAuth(<Probe />);
    await act(async () => {
      await auth.verifyOtp({ phone: '+254712345678', otp: '123456' });
    });
    expect(screen.getByTestId('authed')).toHaveTextContent('true');
    act(() => auth.logout());
    expect(screen.getByTestId('authed')).toHaveTextContent('false');
    expect(localStorage.getItem('weespas_token')).toBeNull();
    expect(localStorage.getItem('weespas_user')).toBeNull();
  });
});

describe('adopting a rotated token', () => {
  it('replaces the stored token in place after a revocation, keeping the session signed in', async () => {
    seedStorage(VERIFIED_USER, 'old-token');
    mockApi({ 'GET /auth/me': () => ({ body: VERIFIED_USER }) });
    renderWithAuth(<Probe />);
    await waitFor(() => expect(screen.getByTestId('authed')).toHaveTextContent('true'));

    act(() => auth.adoptToken('rotated-token', { ...VERIFIED_USER, phone: '+254700000001' } as User));
    expect(screen.getByTestId('token')).toHaveTextContent('rotated-token');
    expect(screen.getByTestId('authed')).toHaveTextContent('true');
    expect(localStorage.getItem('weespas_token')).toBe('rotated-token');
    expect(JSON.parse(localStorage.getItem('weespas_user')!).phone).toBe('+254700000001');
  });
});

describe('logout ends this device on the server too', () => {
  it('asks the server to revoke this device session, then clears the local session', async () => {
    const sid = 'sid-logout';
    const token = `h.${btoa(JSON.stringify({ sub: 'u-1', sid })).replace(/=+$/, '')}.s`;
    seedStorage(VERIFIED_USER, token);
    const api = mockApi({
      'GET /auth/me': () => ({ body: VERIFIED_USER }),
      [`DELETE /me/sessions/${sid}`]: () => ({ status: 204 }),
    });
    renderWithAuth(<Probe />);
    await waitFor(() => expect(screen.getByTestId('authed')).toHaveTextContent('true'));
    act(() => auth.logout());
    expect(localStorage.getItem('weespas_token')).toBeNull();
    await waitFor(() => expect(api.callsTo(`DELETE /me/sessions/${sid}`)).toHaveLength(1));
    expect(api.callsTo(`DELETE /me/sessions/${sid}`)[0].headers.Authorization).toBe(`Bearer ${token}`);
  });
});
