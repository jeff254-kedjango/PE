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

  it('a Manager or Staff member gets no “Manage people” — only their shops', () => {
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
  });

  it('says when an authority covers no shop yet, and falls back to the business id when no name was returned', () => {
    renderTeam(<MyRoles data={myMemberships([authority({ business_name: null, shops: [] })])} />);
    const role = screen.getByTestId('my-role');
    expect(role).toHaveTextContent(`Business ${BUSINESS}`);
    expect(role).toHaveTextContent('No shop is covered yet.');
    expect(screen.queryByTestId('my-role-shop-link')).not.toBeInTheDocument();
  });
});
