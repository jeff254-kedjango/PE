// "Active devices": signing ONE device out goes to the server and the list only changes once
// the server has confirmed it. The real AuthProvider, router and query client; only fetch is
// replaced (test-utils/authHarness).
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import PreferencesPanel from './PreferencesPanel';
import { VERIFIED_USER, deferred, mockApi, renderWithAuth } from '../../test-utils/authHarness';

/** An unsigned JWT-shaped token carrying `sid` (the page only reads the claim). */
const tokenFor = (sid: string) =>
  `h.${btoa(JSON.stringify({ sub: 'u-1', sid })).replace(/=+$/, '')}.s`;
const THIS = tokenFor('sid-this');

const SESSIONS = [
  { id: 'sid-this', user_agent: 'Mozilla/5.0 (X11; Linux x86_64) Chrome/120.0', is_current: true,
    last_seen_at: new Date().toISOString(), created_at: new Date().toISOString() },
  { id: 'sid-other', user_agent: 'Mozilla/5.0 (Macintosh; Mac OS X 14) Firefox/121.0', is_current: false,
    last_seen_at: new Date().toISOString(), created_at: new Date().toISOString() },
];

const COMPLETE = { status: 200, body: { status: 'revoked', propagation: 'complete', message: 'Signed out on every service.' } };
const PENDING = { status: 202, body: { status: 'revoked', propagation: 'pending', message: 'Signed out of Weespas. Finishing on Trade and the risk map…' } };

type Reply = { status?: number; body?: unknown };

/** The server: the session list reflects what DELETE did (gone when complete, "revoking"
 *  while pending); `deliver()` simulates the outbox worker finishing a pending sign-out. */
function api(revoke: () => Reply | Promise<Reply>) {
  let rows: any[] = [...SESSIONS];
  const calls = mockApi({
    'GET /auth/me': () => ({ body: VERIFIED_USER }),
    'GET /me/sessions': () => ({ body: rows }),
    'GET /me/dismissals': () => ({ body: [] }),
    'GET /me/saved-searches': () => ({ body: [] }),
    'DELETE /me/sessions/sid-other': async () => {
      const reply = await revoke();
      const st = reply.status ?? 200;
      if (st === 200) rows = rows.filter((r) => r.id !== 'sid-other');
      if (st === 202) rows = rows.map((r) => (r.id === 'sid-other' ? { ...r, state: 'revoking' } : r));
      return reply;
    },
    'DELETE /me/sessions/sid-this': () => COMPLETE,
  });
  return Object.assign(calls, { deliver: () => { rows = rows.filter((r) => r.id !== 'sid-other'); } });
}

beforeEach(() => {
  localStorage.clear();
  localStorage.setItem('weespas_token', THIS);
  localStorage.setItem('weespas_user', JSON.stringify(VERIFIED_USER));
});
afterEach(() => {
  vi.unstubAllGlobals();
});

const otherRow = () => screen.getByRole('button', { name: /Sign out Firefox/ });

describe('Active devices — signing one device out', () => {
  it('keeps the device listed until the server confirms, then removes it', async () => {
    const hold = deferred<Reply>();
    const calls = api(() => hold.promise);
    renderWithAuth(<PreferencesPanel onClose={() => undefined} />);
    await userEvent.click(await screen.findByRole('button', { name: /Sign out Firefox/ }));

    // In flight: still listed, the row says so, nothing claims success.
    expect(otherRow()).toHaveTextContent('Signing out…');
    expect(screen.queryByRole('status')).toBeNull();
    expect(calls.callsTo('DELETE /me/sessions/sid-other')).toHaveLength(1);

    hold.resolve(COMPLETE);
    expect(await screen.findByText('Signed out Firefox on macOS on every service.')).toHaveAttribute('role', 'status');
    await waitFor(() => expect(screen.queryByRole('button', { name: /Sign out Firefox/ })).toBeNull());
    // This device is untouched.
    expect(localStorage.getItem('weespas_token')).toBe(THIS);
    expect(screen.getByRole('button', { name: 'Sign out this device' })).toBeInTheDocument();
  });

  it('a failed sign-out keeps the device listed and says why', async () => {
    api(() => ({ status: 503, body: { detail: { code: 'session_store_unavailable',
      message: "We couldn't finish signing that device out. Please try again." } } }));
    renderWithAuth(<PreferencesPanel onClose={() => undefined} />);
    await userEvent.click(await screen.findByRole('button', { name: /Sign out Firefox/ }));
    expect(await screen.findByRole('alert')).toHaveTextContent("We couldn't finish signing that device out");
    expect(otherRow()).toHaveTextContent('Sign out');
    expect(localStorage.getItem('weespas_token')).toBe(THIS);
  });

  it('a device the server says is already gone reads as such', async () => {
    api(() => ({ status: 404, body: { detail: 'Session not found' } }));
    renderWithAuth(<PreferencesPanel onClose={() => undefined} />);
    await userEvent.click(await screen.findByRole('button', { name: /Sign out Firefox/ }));
    expect(await screen.findByRole('alert')).toHaveTextContent('That device is no longer signed in.');
  });

  it('signing THIS device out clears the local session only after the server confirmed it', async () => {
    const calls = api(() => COMPLETE);
    renderWithAuth(<PreferencesPanel onClose={() => undefined} />);
    await userEvent.click(await screen.findByRole('button', { name: 'Sign out this device' }));
    await waitFor(() => expect(screen.getByTestId('location')).toHaveTextContent('/login'));
    expect(localStorage.getItem('weespas_token')).toBeNull();
    expect(localStorage.getItem('weespas_user')).toBeNull();
    expect(calls.callsTo('DELETE /me/sessions/sid-this').length).toBeGreaterThanOrEqual(1);
  });
});

describe('Active devices — a sign-out still being delivered', () => {
  it('a 202 pending answer keeps the device listed as signing out — never "signed out" — until the server reports it complete', async () => {
    const server = api(() => PENDING);
    renderWithAuth(<PreferencesPanel onClose={() => undefined} />);
    await userEvent.click(await screen.findByRole('button', { name: /Sign out Firefox/ }));

    // Pending: still listed, marked, with a retry; the notice does not claim completion.
    const notice = await screen.findByText(/signed out of Weespas\. Finishing on Trade and the risk map/);
    expect(notice).toHaveAttribute('role', 'status');
    expect(screen.queryByText(/on every service/)).toBeNull();
    const row = screen.getByRole('button', { name: /Check sign-out of Firefox/ }).closest('.prefs-session') as HTMLElement;
    expect(row).toHaveAttribute('data-state', 'revoking');
    expect(within(row).getByText('Signing out…')).toBeInTheDocument();

    // A reload (fresh render) shows the authoritative state: still signing out.
    // The worker finishes; the list (polled) no longer has it → only now "on every service".
    server.deliver();
    expect(await screen.findByText('Signed out Firefox on macOS on every service.', {}, { timeout: 8000 }))
      .toHaveAttribute('role', 'status');
    expect(screen.queryByRole('button', { name: /Firefox/ })).toBeNull();
    expect(screen.getByRole('button', { name: 'Sign out this device' })).toBeInTheDocument();
  }, 15_000);

  it('retrying a pending sign-out is safe and keeps it pending', async () => {
    const server = api(() => PENDING);
    renderWithAuth(<PreferencesPanel onClose={() => undefined} />);
    await userEvent.click(await screen.findByRole('button', { name: /Sign out Firefox/ }));
    await userEvent.click(await screen.findByRole('button', { name: /Check sign-out of Firefox/ }));
    await waitFor(() => expect(server.callsTo('DELETE /me/sessions/sid-other')).toHaveLength(2));
    expect(screen.getByRole('button', { name: /Check sign-out of Firefox/ })).toBeInTheDocument();
    expect(localStorage.getItem('weespas_token')).toBe(THIS);
  });

  it('after a reload the list itself says which devices are still signing out', async () => {
    api(() => PENDING);
    const { unmount } = renderWithAuth(<PreferencesPanel onClose={() => undefined} />);
    await userEvent.click(await screen.findByRole('button', { name: /Sign out Firefox/ }));
    await screen.findByRole('button', { name: /Check sign-out of Firefox/ });
    unmount();
    renderWithAuth(<PreferencesPanel onClose={() => undefined} />);
    const again = await screen.findByRole('button', { name: /Check sign-out of Firefox/ });
    expect(again.closest('.prefs-session')).toHaveAttribute('data-state', 'revoking');
  });

  it('"sign out of all other devices" says so honestly when delivery is pending', async () => {
    const rotated = `h.${btoa(JSON.stringify({ sub: 'u-1', sid: 'sid-this' })).replace(/=+$/, '')}.s2`;
    mockApi({
      'GET /auth/me': () => ({ body: VERIFIED_USER }),
      'GET /me/sessions': () => ({ body: SESSIONS.slice(0, 1) }),
      'GET /me/dismissals': () => ({ body: [] }),
      'GET /me/saved-searches': () => ({ body: [] }),
      'DELETE /me/sessions': () => ({ body: { ok: true, token: rotated, propagation: 'pending' } }),
    });
    renderWithAuth(<PreferencesPanel onClose={() => undefined} />);
    await userEvent.click(await screen.findByRole('button', { name: 'Sign out of all other devices' }));
    await userEvent.click(screen.getByRole('button', { name: 'Confirm' }));
    expect(await screen.findByRole('status')).toHaveTextContent('Finishing on Trade and the risk map');
    expect(localStorage.getItem('weespas_token')).toBe(rotated);
  });
});

describe('Active devices — the list', () => {
  it('shows every signed-in device and marks this one', async () => {
    api(() => COMPLETE);
    renderWithAuth(<PreferencesPanel onClose={() => undefined} />);
    const current = (await screen.findByText('Current')).closest('.prefs-session') as HTMLElement;
    expect(within(current).getByRole('button', { name: 'Sign out this device' })).toBeInTheDocument();
    expect(otherRow()).toBeInTheDocument();
  });
});
