// StatsPage when access ends while it is open, and when it never existed.
//
// The page declared its data hooks (agent stats, agent listings, …) BEFORE its guard and four more
// hooks AFTER the guard's early return. So (1) a visitor without the role triggered the protected
// requests on the way to the redirect, and (2) when access ended with the page mounted, the next
// render ran fewer hooks and React threw instead of redirecting. Real AuthProvider + SessionGate +
// router + query client; only `fetch` is replaced.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import StatsPage from './StatsPage';
import { deferred, renderWithAuth, type FakeReply } from '../test-utils/authHarness';
import {
  fakeToken, hookOrderMessages, profileRoute, recordObserversAtClear, seedSession, stubApi, userWithRoles,
} from '../test-utils/protectedPageHarness';
import ProtectedPage from '../test-utils/ProtectedPage';

const AGENT = userWithRoles('agent');
const TOKEN = fakeToken('sess-agent');
const LISTINGS = '/agents/me/properties';
const STATS = '/agents/me/stats';
// Everything this page (and what it renders) asks for that needs the agent's credentials.
const PROTECTED = [LISTINGS, STATS, '/analytics/agent/listings/benchmarks', '/insar/listings/confirmed'];

const listings = (title: string) => ({
  items: [{ id: 'p-1', title, price: 25000, currency: 'KES', listing_type: 'rent', view_count: 12, is_active: true }],
  total: 1, skip: 0, limit: 10,
});
const stats = { total_properties: 1, properties_for_sale: 0, properties_for_rent: 1, total_views: 12 };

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

function mount(handlers: Record<string, (c: never) => FakeReply | Promise<FakeReply>>, user: object = AGENT) {
  seedSession(TOKEN, user);
  const api = stubApi({
    'GET /auth/me': () => ({ body: user }),
    'DELETE /me/sessions/sess-agent': () => ({ body: { status: 'revoked' } }),
    [`GET ${STATS}`]: () => ({ body: stats }),
    ...handlers,
  });
  const errors: Error[] = [];
  renderWithAuth(<ProtectedPage errors={errors}><StatsPage /></ProtectedPage>, { route: '/stats', path: '/stats', extraRoutes: profileRoute });
  return { api, errors };
}

const signOut = () => act(async () => {
  fireEvent.click(screen.getByRole('button', { name: 'Sign out (test)' }));
});

describe('StatsPage', () => {
  it('shows an authorized agent the dashboard with their listings', async () => {
    const { api, errors } = mount({ [`GET ${LISTINGS}`]: () => ({ body: listings('Kilimani 2BR') }) });

    expect(await screen.findByRole('heading', { level: 1, name: 'Agent Dashboard' }, WAIT)).toBeInTheDocument();
    expect((await screen.findAllByText('Kilimani 2BR', undefined, WAIT)).length).toBeGreaterThan(0);
    expect(api.calls.some((c) => c.path === LISTINGS && c.authorized)).toBe(true);
    expect(api.calls.some((c) => c.path === STATS && c.authorized)).toBe(true);
    expect(errors).toEqual([]);
  });

  it('redirects without a hook-order error when access ends while the page is open, and asks for nothing more', async () => {
    const { api, errors } = mount({ [`GET ${LISTINGS}`]: () => ({ body: listings('Kilimani 2BR') }) });
    await screen.findAllByText('Kilimani 2BR', undefined, WAIT);

    const before = api.calls.length;
    await signOut();

    await waitFor(() => expect(screen.getByText('Profile page')).toBeInTheDocument(), WAIT);
    expect(errors).toEqual([]);
    expect(hookOrderMessages(consoleError)).toEqual([]);
    expect(screen.queryByText('Kilimani 2BR')).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Agent Dashboard' })).not.toBeInTheDocument();
    await settle();
    const after = api.calls.slice(before).map((c) => `${c.method} ${c.path}`);
    expect(after).toEqual(['DELETE /me/sessions/sess-agent']);
  });

  it('a listings response that arrives after access ended never shows', async () => {
    const pending = deferred<FakeReply>();
    const { api, errors } = mount({ [`GET ${LISTINGS}`]: () => pending.promise });
    expect(await screen.findByRole('heading', { level: 1, name: 'Agent Dashboard' }, WAIT)).toBeInTheDocument();
    await waitFor(() => expect(api.calls.some((c) => c.path === LISTINGS)).toBe(true), WAIT);   // in flight

    await signOut();
    await waitFor(() => expect(screen.getByText('Profile page')).toBeInTheDocument(), WAIT);

    await act(async () => {
      pending.resolve({ body: listings('LATE SECRET LISTING') });
    });
    await settle();
    expect(screen.queryByText(/LATE SECRET LISTING/)).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Agent Dashboard' })).not.toBeInTheDocument();
    expect(api.calls.filter((c) => c.path === LISTINGS)).toHaveLength(1);
    expect(errors).toEqual([]);
    expect(hookOrderMessages(consoleError)).toEqual([]);
  });

  it('a signed-in user without an agent/staff/admin role is redirected before any protected request', async () => {
    const { api, errors } = mount({ [`GET ${LISTINGS}`]: () => ({ body: listings('Kilimani 2BR') }) }, userWithRoles('user'));

    await waitFor(() => expect(screen.getByText('Profile page')).toBeInTheDocument(), WAIT);
    expect(screen.queryByText('Kilimani 2BR')).not.toBeInTheDocument();
    expect(api.calls.filter((c) => PROTECTED.includes(c.path)).map((c) => c.url)).toEqual([]);
    expect(errors).toEqual([]);
  });
  it('signing out unmounts the page BEFORE the query cache is cleared, so nothing can re-fetch with the old token', async () => {
    const clears = recordObserversAtClear();
    try {
      mount({ [`GET ${LISTINGS}`]: () => ({ body: listings('Kilimani 2BR') }) });
      await screen.findAllByText('Kilimani 2BR', undefined, WAIT);
      await signOut();
      await waitFor(() => expect(screen.getByText('Profile page')).toBeInTheDocument(), WAIT);
      expect(clears.seen.length).toBeGreaterThan(0);                 // logout() did clear the cache
      expect(clears.seen).toEqual(clears.seen.map(() => []));        // …with no page query still observed
    } finally {
      clears.restore();
    }
  });
});
