// StaffPage when access ends while it is open.
//
// The page used to call a data hook (useStaffDeletionRequests) AFTER its guard's early return.
// When the signed-in staff member's access ended with the page mounted, the next render ran fewer
// hooks and React threw instead of redirecting. These run the page as App.tsx mounts it (real
// AuthProvider + SessionGate + router + query client); only `fetch` is replaced.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import StaffPage from './StaffPage';
import { deferred, renderWithAuth, type FakeReply } from '../test-utils/authHarness';
import {
  fakeToken, hookOrderMessages, profileRoute, recordObserversAtClear, seedSession, stubApi, userWithRoles,
} from '../test-utils/protectedPageHarness';
import ProtectedPage from '../test-utils/ProtectedPage';

const STAFF = userWithRoles('staff');
const TOKEN = fakeToken('sess-staff');
const DR_PATH = '/staff/deletion-requests';

const deletionRequests = (target: string) => ({
  items: [{
    id: 'dr-1', target_user_id: 'u-9', target_user_name: target, requested_by_id: STAFF.id,
    requested_by_name: STAFF.name, reason: 'Duplicate account', status: 'pending',
    reviewed_by_id: null, review_note: null, created_at: '2026-11-01T10:00:00Z', reviewed_at: null,
  }],
  total: 1, skip: 0, limit: 20,
});

// Generous: the full suite runs ~100 files in parallel; a slow render must not read as a failure.
const WAIT = { timeout: 10_000 };
vi.setConfig({ testTimeout: 30_000 });

/** Give anything that WOULD happen late (a render, a request) a fair chance to happen. */
const settle = () => act(async () => {
  await new Promise((r) => setTimeout(r, 500));
});

let consoleError: { mock: { calls: unknown[][] }; mockRestore: () => void };
beforeEach(() => {
  localStorage.clear();
  consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined);
});
afterEach(() => {
  consoleError.mockRestore();
  vi.unstubAllGlobals();
});

function mount(handlers: Record<string, (c: never) => FakeReply | Promise<FakeReply>>, user: object = STAFF) {
  seedSession(TOKEN, user);
  const api = stubApi({
    'GET /auth/me': () => ({ body: user }),
    'DELETE /me/sessions/sess-staff': () => ({ body: { status: 'revoked' } }),
    ...handlers,
  });
  const errors: Error[] = [];
  renderWithAuth(<ProtectedPage errors={errors}><StaffPage /></ProtectedPage>, { route: '/staff', path: '/staff', extraRoutes: profileRoute });
  return { api, errors };
}

describe('StaffPage', () => {
  it('shows an authorized staff member the dashboard and their deletion requests', async () => {
    const { api, errors } = mount({ [`GET ${DR_PATH}`]: () => ({ body: deletionRequests('Jane Kamau') }) });

    expect(await screen.findByRole('heading', { name: 'Staff Dashboard' }, WAIT)).toBeInTheDocument();
    expect(await screen.findByText('Target: Jane Kamau', undefined, WAIT)).toBeInTheDocument();
    expect(screen.getByText('Duplicate account')).toBeInTheDocument();
    expect(api.calls.filter((c) => c.path === DR_PATH && c.authorized)).toHaveLength(1);
    expect(errors).toEqual([]);
  });

  it('redirects without a hook-order error when access ends while the page is open, and asks for nothing more', async () => {
    const { api, errors } = mount({ [`GET ${DR_PATH}`]: () => ({ body: deletionRequests('Jane Kamau') }) });
    await screen.findByText('Target: Jane Kamau', undefined, WAIT);

    const before = api.calls.length;
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Sign out (test)' }));
    });

    await waitFor(() => expect(screen.getByText('Profile page')).toBeInTheDocument(), WAIT);
    expect(screen.getByTestId('location')).toHaveTextContent('/profile');
    expect(errors).toEqual([]);                                  // no crash caught
    expect(hookOrderMessages(consoleError)).toEqual([]);         // and React reported none
    expect(screen.queryByText('Target: Jane Kamau')).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Staff Dashboard' })).not.toBeInTheDocument();
    // After access ended: only this device's own sign-out, nothing the page asked for.
    await settle();
    const after = api.calls.slice(before).map((c) => `${c.method} ${c.path}`);
    expect(after).toEqual(['DELETE /me/sessions/sess-staff']);
  });

  it('a deletion-requests response that arrives after access ended never shows', async () => {
    const pending = deferred<FakeReply>();
    const { api, errors } = mount({ [`GET ${DR_PATH}`]: () => pending.promise });
    expect(await screen.findByRole('heading', { name: 'Staff Dashboard' }, WAIT)).toBeInTheDocument();
    await waitFor(() => expect(api.calls.some((c) => c.path === DR_PATH)).toBe(true), WAIT);   // in flight

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Sign out (test)' }));
    });
    await waitFor(() => expect(screen.getByText('Profile page')).toBeInTheDocument(), WAIT);

    await act(async () => {
      pending.resolve({ body: deletionRequests('LATE SECRET TARGET') });
    });
    await settle();
    expect(screen.queryByText(/LATE SECRET TARGET/)).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Staff Dashboard' })).not.toBeInTheDocument();
    expect(api.calls.filter((c) => c.path === DR_PATH)).toHaveLength(1);   // never asked again
    expect(errors).toEqual([]);
    expect(hookOrderMessages(consoleError)).toEqual([]);
  });

  it('a signed-in user without the staff role is redirected and no staff data is requested', async () => {
    const { api, errors } = mount({ [`GET ${DR_PATH}`]: () => ({ body: deletionRequests('Jane Kamau') }) }, userWithRoles('user'));

    await waitFor(() => expect(screen.getByText('Profile page')).toBeInTheDocument(), WAIT);
    expect(screen.queryByRole('heading', { name: 'Staff Dashboard' })).not.toBeInTheDocument();
    expect(api.calls.filter((c) => c.path !== '/auth/me')).toEqual([]);
    expect(errors).toEqual([]);
  });
  it('signing out unmounts the page BEFORE the query cache is cleared, so nothing can re-fetch with the old token', async () => {
    const clears = recordObserversAtClear();
    try {
      mount({ [`GET ${DR_PATH}`]: () => ({ body: deletionRequests('Jane Kamau') }) });
      await screen.findByText('Target: Jane Kamau', undefined, WAIT);
      await act(async () => {
        fireEvent.click(screen.getByRole('button', { name: 'Sign out (test)' }));
      });
      await waitFor(() => expect(screen.getByText('Profile page')).toBeInTheDocument(), WAIT);
      expect(clears.seen.length).toBeGreaterThan(0);                 // logout() did clear the cache
      expect(clears.seen).toEqual(clears.seen.map(() => []));        // …with no page query still observed
    } finally {
      clears.restore();
    }
  });
});
