// "Active devices": signing ONE device out goes to the server and the list only changes once
// the server has confirmed the revocation committed (in force on every service at once). The real AuthProvider, router and query client; only fetch is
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
const UNKNOWN = { status: 503, body: { detail: { code: 'revocation_outcome_unknown',
  message: "We couldn't confirm that went through. Please try again — repeating it is safe." } } };

type Reply = { status?: number; body?: unknown };

/** The server: the session list reflects what DELETE did (gone once revoked). `committed`
 *  lets a test say the database committed a revocation whose response was an error. */
function api(revoke: () => Reply | Promise<Reply>, opts: { committedAnyway?: boolean } = {}) {
  let rows: any[] = [...SESSIONS];
  const calls = mockApi({
    'GET /auth/me': () => ({ body: VERIFIED_USER }),
    'GET /me/sessions': () => ({ body: rows }),
    'GET /me/dismissals': () => ({ body: [] }),
    'GET /me/saved-searches': () => ({ body: [] }),
    'DELETE /me/sessions/sid-other': async () => {
      const reply = await revoke();
      if ((reply.status ?? 200) === 200 || opts.committedAnyway) rows = rows.filter((r) => r.id !== 'sid-other');
      return reply;
    },
    'GET /me/sessions/sid-other/revocation': () => ({ body: {
      status: rows.some((r) => r.id === 'sid-other') ? 'active' : 'revoked',
      propagation: rows.some((r) => r.id === 'sid-other') ? null : 'complete', message: '' } }),
    'DELETE /me/sessions/sid-this': () => COMPLETE,
  });
  return calls;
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

  it('a sign-out the database did not record keeps the device listed and says why', async () => {
    api(() => ({ status: 503, body: { detail: { code: 'revocation_not_recorded',
      message: "That didn't go through — nothing was changed. Please try again." } } }));
    renderWithAuth(<PreferencesPanel onClose={() => undefined} />);
    await userEvent.click(await screen.findByRole('button', { name: /Sign out Firefox/ }));
    expect(await screen.findByRole('alert')).toHaveTextContent("That didn't go through — nothing was changed");
    expect(screen.queryByText(/on every service/)).toBeNull();
    expect(otherRow()).toHaveTextContent('Sign out');
    expect(localStorage.getItem('weespas_token')).toBe(THIS);
  });

  it('an unavailable authority is an error, not a sign-out of this device', async () => {
    api(() => ({ status: 503, body: { detail: { code: 'authorization_unavailable',
      message: "We couldn't confirm your session right now. Please try again in a moment." } } }));
    renderWithAuth(<PreferencesPanel onClose={() => undefined} />);
    await userEvent.click(await screen.findByRole('button', { name: /Sign out Firefox/ }));
    expect(await screen.findByRole('alert')).toHaveTextContent("We couldn't confirm your session");
    expect(otherRow()).toBeInTheDocument();
    expect(localStorage.getItem('weespas_token')).toBe(THIS);       // still signed in here
    expect(screen.getByTestId('location')).not.toHaveTextContent('/login');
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

describe('Active devices — uncertain outcomes are resolved from the server, never guessed', () => {
  it('an unknown outcome whose revocation DID commit is reported as signed out (re-read from the server)', async () => {
    const server = api(() => UNKNOWN, { committedAnyway: true });
    renderWithAuth(<PreferencesPanel onClose={() => undefined} />);
    await userEvent.click(await screen.findByRole('button', { name: /Sign out Firefox/ }));
    expect(await screen.findByText('Signed out Firefox on macOS on every service.')).toHaveAttribute('role', 'status');
    expect(server.callsTo('GET /me/sessions/sid-other/revocation')).toHaveLength(1);
    await waitFor(() => expect(screen.queryByRole('button', { name: /Sign out Firefox/ })).toBeNull());
  });

  it('an unknown outcome that did NOT commit is an error, the device stays listed, and the retry works', async () => {
    let first = true;
    const server = api(() => { if (first) { first = false; return UNKNOWN; } return COMPLETE; });
    renderWithAuth(<PreferencesPanel onClose={() => undefined} />);
    await userEvent.click(await screen.findByRole('button', { name: /Sign out Firefox/ }));
    expect(await screen.findByRole('alert')).toHaveTextContent('repeating it is safe');
    expect(screen.queryByText(/on every service/)).toBeNull();
    await userEvent.click(otherRow());
    expect(await screen.findByText('Signed out Firefox on macOS on every service.')).toBeInTheDocument();
    expect(server.callsTo('DELETE /me/sessions/sid-other')).toHaveLength(2);
  });

  it('there is no "signing out…" state any more: a 200 that is not "revoked" is not a success', async () => {
    api(() => ({ status: 200, body: { status: 'active', propagation: null, message: '' } }));
    renderWithAuth(<PreferencesPanel onClose={() => undefined} />);
    await userEvent.click(await screen.findByRole('button', { name: /Sign out Firefox/ }));
    expect(await screen.findByRole('alert')).toHaveTextContent("Couldn't confirm that device was signed out");
    expect(screen.queryByText(/on every service/)).toBeNull();
  });

  it('"sign out of all other devices" reports completion everywhere', async () => {
    const rotated = `h.${btoa(JSON.stringify({ sub: 'u-1', sid: 'sid-this' })).replace(/=+$/, '')}.s2`;
    mockApi({
      'GET /auth/me': () => ({ body: VERIFIED_USER }),
      'GET /me/sessions': () => ({ body: SESSIONS.slice(0, 1) }),
      'GET /me/dismissals': () => ({ body: [] }),
      'GET /me/saved-searches': () => ({ body: [] }),
      'DELETE /me/sessions': () => ({ body: { ok: true, token: rotated, propagation: 'complete' } }),
    });
    renderWithAuth(<PreferencesPanel onClose={() => undefined} />);
    await userEvent.click(await screen.findByRole('button', { name: 'Sign out of all other devices' }));
    await userEvent.click(screen.getByRole('button', { name: 'Confirm' }));
    expect(await screen.findByRole('status')).toHaveTextContent('Signed out of every other device on every service');
    expect(localStorage.getItem('weespas_token')).toBe(rotated);
  });

  it('"sign out of all other devices" that fails keeps this device and claims nothing', async () => {
    mockApi({
      'GET /auth/me': () => ({ body: VERIFIED_USER }),
      'GET /me/sessions': () => ({ body: SESSIONS }),
      'GET /me/dismissals': () => ({ body: [] }),
      'GET /me/saved-searches': () => ({ body: [] }),
      'DELETE /me/sessions': () => ({ status: 503, body: { detail: { code: 'revocation_not_recorded',
        message: "That didn't go through — nothing was changed. Please try again." } } }),
    });
    renderWithAuth(<PreferencesPanel onClose={() => undefined} />);
    await userEvent.click(await screen.findByRole('button', { name: 'Sign out of all other devices' }));
    await userEvent.click(screen.getByRole('button', { name: 'Confirm' }));
    expect(await screen.findByRole('alert')).toHaveTextContent("nothing was changed");
    expect(screen.queryByText(/on every service/)).toBeNull();
    expect(localStorage.getItem('weespas_token')).toBe(THIS);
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
