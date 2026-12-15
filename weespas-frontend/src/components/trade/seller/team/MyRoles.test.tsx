// MyRoles: the caller's authority in force, as GET /me/memberships returned it.
import { describe, it, expect } from 'vitest';
import { screen, within } from '@testing-library/react';
import { BUSINESS, MANAGER, OWNER, SHOP, STAFF, authority, myMemberships, renderTeam } from '../../../../test-utils/governanceHarness';
import MyRoles from './MyRoles';

const PROFILES = [{ key: 'cashier', title: 'Cashier', permissions: [] }];

describe('MyRoles', () => {
  it('shows the caller’s own user id (what an Owner needs to invite them) and says when there is no role', () => {
    renderTeam(<MyRoles data={myMemberships([], STAFF)} />);
    expect(screen.getByTestId('my-user-id')).toHaveTextContent(STAFF);
    expect(screen.getByTestId('my-roles-empty')).toHaveTextContent('You have no role in any business right now.');
    expect(screen.queryByTestId('my-role-manage')).not.toBeInTheDocument();
  });

  it('an Owner gets “Manage people” for that business, and a link for each shop', () => {
    renderTeam(<MyRoles data={myMemberships([authority()], OWNER)} />);
    const role = screen.getByTestId('my-role');
    expect(role).toHaveAttribute('data-role', 'owner');
    expect(role).toHaveTextContent('Mama Mboga Ltd');
    expect(role).toHaveTextContent('Owner');
    expect(role).toHaveTextContent('the whole business');
    expect(within(role).getByTestId('my-role-manage')).toHaveAttribute('href', `/trade/sell/team/businesses/${BUSINESS}`);
    expect(within(role).getByTestId('my-role-shop-link')).toHaveAttribute('href', `/trade/sell/team/shops/${SHOP}`);
  });

  // Reconciliation 2026-12-15 (OD-30, decided 2026-12-08): until then this test also asserted that a Manager
  // gets no management link at all. A Manager now gets “Manage staff”; “Manage people” stays the Owner’s, and
  // a Staff member still gets neither.
  it('a Manager gets “Manage staff” (not “Manage people”); a Staff member gets neither — only their shops', () => {
    renderTeam(
      <MyRoles
        data={myMemberships([
          authority({ role: 'manager', membership_id: 'm-1' }),
          authority({ business_id: 'biz-2', business_name: 'Duka Mpya', role: 'staff', duty_profile: 'cashier',
            membership_id: 'm-2', shop_id: 'shop-9', ends_at: '2027-06-01T00:00:00Z',
            shops: [{ shop_id: 'shop-9', name: 'Duka Mpya Thika' }] }),
        ], MANAGER)}
        profiles={PROFILES}
      />,
    );
    const [manager, staff] = screen.getAllByTestId('my-role');
    expect(manager).toHaveTextContent('Manager');
    expect(manager).toHaveTextContent('no end date');
    expect(staff).toHaveTextContent('Duka Mpya');
    expect(staff).toHaveTextContent('Staff — Cashier');
    expect(staff).toHaveTextContent('one shop');
    expect(staff).toHaveTextContent('ends');
    expect(within(staff).getByTestId('my-role-shop-link')).toHaveAttribute('href', '/trade/sell/team/shops/shop-9');
    expect(screen.queryByTestId('my-role-manage')).not.toBeInTheDocument();
    expect(within(manager).getByTestId('my-role-manage-staff')).toHaveAttribute('href', `/trade/sell/team/businesses/${BUSINESS}`);
    expect(within(manager).getByTestId('my-role-manage-staff')).toHaveTextContent('Manage staff');
    expect(within(staff).queryByTestId('my-role-manage-staff')).not.toBeInTheDocument();
  });

  it('says when an authority covers no shop yet, and falls back to the business id when no name was returned', () => {
    renderTeam(<MyRoles data={myMemberships([authority({ business_name: null, shops: [] })])} />);
    const role = screen.getByTestId('my-role');
    expect(role).toHaveTextContent(`Business ${BUSINESS}`);
    expect(role).toHaveTextContent('No shop is covered yet.');
    expect(screen.queryByTestId('my-role-shop-link')).not.toBeInTheDocument();
  });

  // M9 / WP-C9: each shop an authority covers links to that shop's operations page (navigation only — the
  // page itself asks the backend what the caller may do there).
  it('each shop row has a “Run the shop” link to that shop’s operations', () => {
    renderTeam(
      <MyRoles
        data={myMemberships([
          authority({ shops: [{ shop_id: SHOP, name: 'Mama Mboga Kiambu' }, { shop_id: 'shop-2', name: 'Mama Mboga Westlands' }] }),
          authority({ business_id: 'biz-2', business_name: 'Duka Mpya', role: 'staff', duty_profile: 'cashier', membership_id: 'm-2',
            shop_id: 'shop-9', shops: [{ shop_id: 'shop-9', name: 'Duka Mpya Thika' }] }),
        ], OWNER)}
        profiles={PROFILES}
      />,
    );
    const [owner, staff] = screen.getAllByTestId('my-role');
    const ownerLinks = within(owner).getAllByTestId('my-role-shop-ops');
    expect(ownerLinks.map((l) => l.getAttribute('href'))).toEqual([`/trade/sell/shops/${SHOP}`, '/trade/sell/shops/shop-2']);
    expect(ownerLinks.map((l) => l.textContent)).toEqual(['Run the shop Mama Mboga Kiambu', 'Run the shop Mama Mboga Westlands']);
    expect(within(staff).getByTestId('my-role-shop-ops')).toHaveAttribute('href', '/trade/sell/shops/shop-9');
    // One per shop row, next to (not instead of) the permissions link.
    expect(screen.getAllByTestId('my-role-shop-ops')).toHaveLength(3);
    expect(screen.getAllByTestId('my-role-shop-link')).toHaveLength(3);
    for (const item of screen.getAllByRole('listitem').filter((li) => li.closest('.team__shops'))) {
      expect(within(item).getAllByTestId('my-role-shop-ops')).toHaveLength(1);
    }
  });

  it('an authority that covers no shop has no “Run the shop” link', () => {
    renderTeam(<MyRoles data={myMemberships([authority({ shops: [] })])} />);
    expect(screen.queryByTestId('my-role-shop-ops')).not.toBeInTheDocument();
  });
});
