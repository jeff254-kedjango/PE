// The seller console's staff-and-roles entry (M8 / WP-C8): mounted in the console header and drawn from the
// backend's introspection. The console's own cards are not under test here and are stubbed out.
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, waitFor } from '@testing-library/react';

vi.mock('../api/governance', async (importOriginal) => {
  const { mockGovernanceApi } = await import('../test-utils/governanceMock');
  return mockGovernanceApi(await importOriginal<typeof import('../api/governance')>());
});
vi.mock('../context/AuthContext', () => ({
  useAuth: vi.fn(() => ({ isAuthenticated: true, token: 't', user: { id: 'u-1' } })),
}));
vi.mock('../hooks/useCommerceSession', () => ({
  useCommerceSession: () => ({ session: { token: 'ctok', commerce_url: 'http://c' }, isLoading: false, error: null }),
}));
vi.mock('../hooks/useMyStorefront', () => ({ useMyStorefront: () => ({ data: undefined }) }));
vi.mock('../components/trade/seller/SellerDashboard', () => ({ default: () => <div data-testid="stub-dashboard" /> }));
vi.mock('../components/trade/seller/RankingCard', () => ({ default: () => null }));
vi.mock('../components/trade/seller/ViewingCard', () => ({ default: () => null }));
vi.mock('../components/trade/seller/InquiriesCard', () => ({ default: () => null }));
vi.mock('../components/trade/seller/LowStockCard', () => ({ default: () => null }));
vi.mock('../components/trade/seller/WeesStockCard', () => ({ default: () => null }));

import { getMyMemberships, listMyInvitations } from '../api/governance';
import { BUSINESS, MANAGER, authority, myMemberships, renderTeam } from '../test-utils/governanceHarness';
import SellerConsolePage from './SellerConsolePage';

const mockMemberships = vi.mocked(getMyMemberships);
const mockInvitations = vi.mocked(listMyInvitations);

beforeEach(() => {
  vi.resetAllMocks();
  mockInvitations.mockResolvedValue({ invitations: [] });
});

describe('SellerConsolePage — the staff-and-roles entry', () => {
  it('an Owner finds “Manage people” and “My roles” in the console header', async () => {
    mockMemberships.mockResolvedValue(myMemberships([authority()]));
    renderTeam(<SellerConsolePage />, '/trade/sell');
    const manage = await screen.findByRole('link', { name: 'Manage people' });
    expect(manage).toHaveAttribute('href', `/trade/sell/team/businesses/${BUSINESS}`);
    expect(manage.closest('header')).not.toBeNull();
    expect(screen.getByRole('link', { name: 'My roles' })).toHaveAttribute('href', '/trade/sell/team');
    expect(screen.getByRole('navigation', { name: 'Staff and roles' })).toBeInTheDocument();
  });

  // Reconciliation 2026-12-15 (OD-30, decided 2026-12-08): this test was "a Manager finds My roles and no
  // management entry". A Manager now manages the Staff of its scope: it finds “Manage staff” — and still never
  // “Manage people”, the Owner’s entry.
  it('a Manager finds “My roles” and “Manage staff” — not the Owner’s “Manage people”', async () => {
    mockMemberships.mockResolvedValue(myMemberships([authority({ role: 'manager', membership_id: 'm-1' })], MANAGER));
    renderTeam(<SellerConsolePage />, '/trade/sell');
    expect(await screen.findByRole('link', { name: 'My roles' })).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /Manage people/ })).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Manage staff' })).toHaveAttribute('href', '/trade/sell/team/businesses/biz-1');
  });

  it('a seller with no authority in any business sees no entry — the console is otherwise unchanged', async () => {
    mockMemberships.mockResolvedValue(myMemberships([]));
    renderTeam(<SellerConsolePage />, '/trade/sell');
    await waitFor(() => expect(mockMemberships).toHaveBeenCalled());
    await waitFor(() => expect(mockInvitations).toHaveBeenCalled());
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(screen.queryByRole('navigation', { name: 'Staff and roles' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /Manage people/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /My roles/ })).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'View feed' })).toBeInTheDocument();
    expect(screen.getByTestId('stub-dashboard')).toBeInTheDocument();
  });
});
