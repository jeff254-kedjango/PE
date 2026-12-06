// MyPermissions: the caller's effective permissions, exactly as …/permissions/mine returned them.
import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { SHOP, catalogue, permissionsMine } from '../../../../test-utils/governanceHarness';
import MyPermissions from './MyPermissions';

const outcomes = () =>
  Object.fromEntries(screen.getAllByTestId('my-permission').map((r) => [
    r.querySelector('code')?.textContent ?? r.querySelector('th')?.textContent, r.getAttribute('data-outcome'),
  ]));

describe('MyPermissions', () => {
  it('shows the role, the scope and the policy in force as returned', () => {
    render(<MyPermissions mine={permissionsMine('staff', { shop_id: SHOP })} catalogue={catalogue()} />);
    const role = screen.getByTestId('my-permissions-role');
    expect(role).toHaveTextContent('Your role: Staff — Cashier');
    expect(role).toHaveTextContent('this shop');
    expect(role).toHaveTextContent('Policy in force: safe-minimum (awaiting OD-29 / OD-30)');
    expect(screen.getByRole('note')).toHaveTextContent('has not been decided yet');
  });

  it('lists every permission with the backend’s outcome — nothing is computed here', () => {
    const mine = permissionsMine('manager', {
      permissions: { 'catalogue.listing.create': 'allowed', 'staff.member.read': 'denied', 'inventory.stock.adjust': 'approval_required' },
    });
    render(<MyPermissions mine={mine} catalogue={catalogue()} />);
    expect(outcomes()).toEqual({
      'catalogue.listing.create': 'allowed', 'staff.member.read': 'denied', 'inventory.stock.adjust': 'approval_required',
    });
    expect(screen.getByText('Create a product, service or post')).toBeInTheDocument(); // the catalogue's title
    expect(screen.getByText('Needs approval')).toBeInTheDocument();
    expect(screen.getByTestId('my-permissions-summary')).toHaveTextContent('1 of 3 permissions allowed, 1 need approval.');
  });

  it('works without the catalogue (keys instead of titles) and does not call an approved grid undecided', () => {
    render(<MyPermissions mine={permissionsMine('owner', { policy: 'approved grid (OD-29/2027-01)' })} />);
    expect(screen.getByText('staff.member.read')).toBeInTheDocument();
    expect(screen.queryByRole('note')).not.toBeInTheDocument();
    expect(screen.getByTestId('my-permissions-role')).toHaveTextContent('the whole business');
  });

  it('says so when no permission is listed', () => {
    render(<MyPermissions mine={permissionsMine('staff', { permissions: {} })} />);
    expect(screen.getByRole('status')).toHaveTextContent('No permissions are listed.');
  });
});
