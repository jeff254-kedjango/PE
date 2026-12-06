import { describe, it, expect } from 'vitest';
import { DownstreamAuthError } from '../../../../api/config';
import { GovernanceApiError } from '../../../../api/governance';
import {
  dutyProfileLabel, isSafeMinimum, outcomeLabel, refusalCode, refusalMessage, roleLabel, scopeLabel, stateLabel,
} from './teamText';

const refused = (status: number, code: string, permission: string | null = null, approvalId: string | null = null) =>
  new GovernanceApiError(status, code, permission, approvalId);

describe('refusalMessage — one plain sentence per backend refusal', () => {
  it.each([
    [404, 'not-found', /no role in it/],
    [403, 'permission-denied', /Your role does not allow this\./],
    [403, 'approval-invalid', /approval cannot be used/],
    [403, 'self-approval', /cannot decide your own request/],
    [403, 'grant-beyond-authority', /beyond your own authority/],
    [409, 'invitation-pending', /already has a pending invitation/],
    [409, 'membership-exists', /already has a role here.*remove them first, then invite/],
    [409, 'invitation-not-pending', /no longer pending/],
    [409, 'invitation-not-acceptable', /can no longer be accepted/],
    [410, 'invitation-expired', /has expired/],
    [409, 'membership-not-active', /already ended/],
    [409, 'approval-not-pending', /no longer pending/],
    [409, 'approval-not-decidable', /can no longer be decided/],
    [410, 'approval-expired', /has expired/],
    [422, 'role-invalid', /Manager or Staff/],
    [422, 'duty-profile-required', /needs a duty profile/],
    [422, 'duty-profile-not-allowed', /Manager has no duty profile/],
    [422, 'invitee-invalid', /not a valid Weespas user ID/],
    [422, 'invitee-is-owner', /cannot invite yourself or the business Owner/],
    [422, 'shop-not-in-business', /does not belong to this business/],
    [422, 'expiry-invalid', /1 to 720 hours/],
    [422, 'membership-end-invalid', /later than the moment the invitation expires/],
    [422, 'validation', /did not accept what was sent/],
    [503, 'unavailable', /cannot confirm your session right now/],
  ])('%i %s', (status, code, expected) => {
    const message = refusalMessage(refused(status, code));
    expect(message).toMatch(expected);
    // Plain language: the raw code is not the message.
    expect(message).not.toContain(code);
  });

  it('permission-denied names the permission the backend named', () => {
    expect(refusalMessage(refused(403, 'permission-denied', 'staff.member.remove')))
      .toBe('Your role does not allow this (permission: staff.member.remove).');
  });

  it('approval-required says a request was filed, with its id', () => {
    expect(refusalMessage(refused(403, 'approval-required', null, 'ap-7'))).toMatch(/needs approval.*request ap-7/);
  });

  it('manager-exists says which scope, and that replacing is remove-then-invite', () => {
    expect(refusalMessage(refused(409, 'manager-exists'), { scope: 'business' }))
      .toBe('This business already has a Manager. Remove the current Manager first, then invite the new one — replacing a Manager is two steps.');
    expect(refusalMessage(refused(409, 'manager-exists'), { scope: 'shop' })).toMatch(/^This shop already has a Manager\. Remove the current Manager first/);
    expect(refusalMessage(refused(409, 'manager-exists'))).toMatch(/^This business or shop already has a Manager/);
  });

  it('an unknown code is reported with its status and code, not guessed at', () => {
    expect(refusalMessage(refused(409, 'something-new'))).toBe('The service refused this (409 something-new).');
    expect(refusalMessage(refused(500, 'unknown'))).toBe('The service refused this (500 unknown).');
  });

  it('a refused commerce token and a network failure are not worded as a permission refusal', () => {
    expect(refusalMessage(new DownstreamAuthError('commerce'))).toMatch(/session needs to be renewed/);
    expect(refusalMessage(new TypeError('Failed to fetch'))).toMatch(/Couldn’t reach the service/);
    expect(refusalMessage(undefined)).toMatch(/Couldn’t reach the service/);
  });

  it('refusalCode is the backend code, or empty', () => {
    expect(refusalCode(refused(404, 'not-found'))).toBe('not-found');
    expect(refusalCode(new Error('x'))).toBe('');
  });
});

describe('labels', () => {
  it('roles, states and outcomes; an unknown word is shown as sent', () => {
    expect([roleLabel('owner'), roleLabel('manager'), roleLabel('staff'), roleLabel('auditor')])
      .toEqual(['Owner', 'Manager', 'Staff', 'auditor']);
    expect(stateLabel('revoked')).toBe('Removed');
    expect(stateLabel('revoked', 'Withdrawn')).toBe('Withdrawn');
    expect(stateLabel('used')).toBe('Used');
    expect(stateLabel('frozen')).toBe('frozen');
    expect([outcomeLabel('allowed'), outcomeLabel('denied'), outcomeLabel('approval_required'), outcomeLabel('x')])
      .toEqual(['Allowed', 'Not allowed', 'Needs approval', 'x']);
  });

  it('a duty profile is titled from the backend catalogue when loaded, else its key', () => {
    expect(dutyProfileLabel('cashier', [{ key: 'cashier', title: 'Cashier' }])).toBe('Cashier');
    expect(dutyProfileLabel('cashier')).toBe('cashier');
    expect(dutyProfileLabel(null)).toBe('—');
  });

  it('scope: the whole business, a named shop, or the shop id when no name was returned', () => {
    expect(scopeLabel(null)).toBe('Whole business');
    expect(scopeLabel('s1', [{ shop_id: 's1', name: 'Kiambu' }])).toBe('Shop: Kiambu');
    expect(scopeLabel('s2', [{ shop_id: 's1', name: 'Kiambu' }])).toBe('Shop s2');
  });

  it('isSafeMinimum reads the backend policy label', () => {
    expect(isSafeMinimum('safe-minimum (awaiting OD-29 / OD-30)')).toBe(true);
    expect(isSafeMinimum('approved grid (OD-29/2027-01)')).toBe(false);
  });
});
