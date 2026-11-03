// Protected pages must not render from stale browser state.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, screen, waitFor } from '@testing-library/react';
import { Navigate, Route } from 'react-router-dom';
import SessionGate from './SessionGate';
import { useAuth } from '../../context/AuthContext';
import { VERIFIED_USER, deferred, mockApi, renderWithAuth } from '../../test-utils/authHarness';

// Same shape as the real page guards (AdminPage/StaffPage/StatsPage): redirect unless the
// CONTEXT user has the role. Records every render so a single flash of the secret is caught.
let secretRenders = 0;
const AdminOnly = () => {
  const { user, isAuthenticated } = useAuth();
  if (!isAuthenticated || !user || user.role !== 'admin') {
    return <Navigate to="/profile" replace />;
  }
  secretRenders += 1;
  return <h1>Admin console</h1>;
};

const gated = (
  <SessionGate fallback={<div role="status">Checking your session…</div>}>
    <AdminOnly />
  </SessionGate>
);
const profileRoute = <Route path="/profile" element={<div>Profile page</div>} />;

function seedStaleAdmin() {
  localStorage.setItem('weespas_token', 'stale-token');
  localStorage.setItem('weespas_user', JSON.stringify({ ...VERIFIED_USER, role: 'admin', roles: ['admin'] }));
}

beforeEach(() => {
  localStorage.clear();
  secretRenders = 0;
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('SessionGate', () => {
  it('never shows an admin page to a stored "admin" the server rejects', async () => {
    seedStaleAdmin();
    const gate = deferred<{ status: number; body: unknown }>();
    mockApi({ 'GET /auth/me': () => gate.promise });

    renderWithAuth(gated, { route: '/admin', path: '/admin', extraRoutes: profileRoute });

    // While the check is in flight: neither the page nor a premature redirect.
    expect(screen.getByRole('status')).toHaveTextContent('Checking your session');
    expect(screen.queryByText('Admin console')).not.toBeInTheDocument();
    expect(screen.getByTestId('location')).toHaveTextContent('/admin');

    await act(async () => {
      gate.resolve({ status: 401, body: { detail: 'Invalid or expired token' } });
    });
    await waitFor(() => expect(screen.getByText('Profile page')).toBeInTheDocument());
    expect(secretRenders).toBe(0);
    expect(localStorage.getItem('weespas_user')).toBeNull();
  });

  it('does not let a stored admin role outrank what the server says', async () => {
    seedStaleAdmin();
    mockApi({ 'GET /auth/me': () => ({ body: VERIFIED_USER }) }); // really a plain user

    renderWithAuth(gated, { route: '/admin', path: '/admin', extraRoutes: profileRoute });
    await waitFor(() => expect(screen.getByText('Profile page')).toBeInTheDocument());
    expect(secretRenders).toBe(0);
  });

  it('does not show it when the server is unreachable either', async () => {
    vi.useFakeTimers();
    seedStaleAdmin();
    mockApi({});

    renderWithAuth(gated, { route: '/admin', path: '/admin', extraRoutes: profileRoute });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(screen.getByText('Profile page')).toBeInTheDocument();
    expect(secretRenders).toBe(0);
  });

  it('lets a real admin reload a deep link without being bounced', async () => {
    seedStaleAdmin();
    const gate = deferred<{ status: number; body: unknown }>();
    mockApi({ 'GET /auth/me': () => gate.promise });

    renderWithAuth(gated, { route: '/admin', path: '/admin', extraRoutes: profileRoute });
    expect(screen.queryByText('Profile page')).not.toBeInTheDocument(); // no premature redirect

    await act(async () => {
      gate.resolve({ status: 200, body: { ...VERIFIED_USER, role: 'admin', roles: ['admin'] } });
    });
    await waitFor(() => expect(screen.getByRole('heading', { name: 'Admin console' })).toBeInTheDocument());
    expect(screen.getByTestId('location')).toHaveTextContent('/admin');
  });

  it('renders immediately for a visitor with no stored session', () => {
    mockApi({});
    renderWithAuth(gated, { route: '/admin', path: '/admin', extraRoutes: profileRoute });
    expect(screen.getByText('Profile page')).toBeInTheDocument();
  });
});
