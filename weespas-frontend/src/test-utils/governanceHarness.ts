// Fixtures and a render helper for the staff-and-roles tests (M8 / WP-C8). Shapes follow
// commerce/schemas/governance.py; the API itself is mocked at the client boundary (governanceMock.ts).
import React from 'react';
import { render } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import type { CommerceSession } from '../api/commerce';
import {
  GovernanceApiError,
  type ApprovalOut,
  type AuthorityOut,
  type CatalogueOut,
  type DecisionOut,
  type InvitationOut,
  type MemberOut,
  type MyMembershipsOut,
  type PermissionOutcome,
  type PermissionsMineOut,
} from '../api/governance';

export const SESSION: CommerceSession = { token: 'ctok', commerce_url: 'http://c' };
export const OWNER = 'user-owner';
export const MANAGER = 'user-manager';
export const STAFF = 'user-staff';
export const BUSINESS = 'biz-1';
export const SHOP = 'shop-1';
export const POLICY = 'safe-minimum (awaiting OD-29 / OD-30)';

/** What the backend answers when it refuses. */
export function refusal(
  status: number,
  code: string,
  extra: { permission?: string; approvalId?: string } = {},
): GovernanceApiError {
  return new GovernanceApiError(status, code, extra.permission ?? null, extra.approvalId ?? null);
}

export function renderTeam(ui: React.ReactElement, route = '/trade/sell/team') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(
    React.createElement(
      QueryClientProvider,
      { client },
      React.createElement(MemoryRouter, { initialEntries: [route] }, ui),
    ),
  );
}

export function authority(over: Partial<AuthorityOut> = {}): AuthorityOut {
  return {
    business_id: BUSINESS, business_name: 'Mama Mboga Ltd', shop_id: null, role: 'owner', duty_profile: null,
    membership_id: null, granted_at: '2026-11-01T08:00:00Z', ends_at: null,
    shops: [{ shop_id: SHOP, name: 'Mama Mboga Kiambu' }],
    ...over,
  };
}

export function myMemberships(authorities: AuthorityOut[] = [authority()], user = OWNER): MyMembershipsOut {
  return { user_uuid: user, authorities };
}

const OWNER_OUTCOMES: Record<string, PermissionOutcome> = {
  'staff.member.read': 'allowed',
  'staff.member.remove': 'allowed',
  'staff.member.deactivate': 'allowed',
  'staff.manager.appoint': 'allowed',
  'staff.invitation.read': 'allowed',
  'staff.invitation.create': 'allowed',
  'staff.invitation.revoke': 'allowed',
  'staff.audit.read': 'allowed',
  'staff.approval.decide': 'allowed',
  'staff.approval.request': 'allowed',
  'staff.membership.read_own': 'allowed',
  'catalogue.listing.create': 'allowed',
  'payments.refund.issue': 'denied',
};

/** What the backend answers a MANAGER since OD-30 (decided 2026-12-08; commerce/core/permissions.py
 *  `staff_management`): it manages Staff — never a Manager, never the audit log. Pass as
 *  `permissionsMine('manager', { permissions: { ...permissionsMine('manager').permissions, ...MANAGER_STAFF_MANAGEMENT } })`. */
export const MANAGER_STAFF_MANAGEMENT: Record<string, PermissionOutcome> = {
  'staff.member.read': 'allowed',
  'staff.member.remove': 'allowed',
  'staff.member.deactivate': 'allowed',
  'staff.invitation.read': 'allowed',
  'staff.invitation.create': 'allowed',
  'staff.invitation.revoke': 'allowed',
  'staff.manager.appoint': 'denied',
  'staff.audit.read': 'denied',
};

/** GET …/permissions/mine for a role. `manager` / `staff` default to a role that manages nobody (what a Staff
 *  member is answered; for a Manager see MANAGER_STAFF_MANAGEMENT). */
export function permissionsMine(
  role: 'owner' | 'manager' | 'staff' = 'owner',
  over: Partial<PermissionsMineOut> = {},
): PermissionsMineOut {
  const permissions: Record<string, PermissionOutcome> = { ...OWNER_OUTCOMES };
  if (role !== 'owner') {
    for (const k of ['staff.member.read', 'staff.member.remove', 'staff.member.deactivate', 'staff.manager.appoint',
      'staff.invitation.read', 'staff.invitation.create', 'staff.invitation.revoke', 'staff.audit.read']) {
      permissions[k] = 'denied';
    }
  }
  if (role === 'staff') {
    permissions['staff.approval.decide'] = 'denied';
    permissions['catalogue.listing.create'] = 'denied';
  }
  return {
    business_id: BUSINESS, shop_id: null, role, duty_profile: role === 'staff' ? 'cashier' : null,
    membership_id: role === 'owner' ? null : `m-${role}`, policy: POLICY, permissions,
    ...over,
  };
}

export function member(over: Partial<MemberOut> = {}): MemberOut {
  return {
    membership_id: 'm-1', business_id: BUSINESS, shop_id: null, user_uuid: MANAGER, role: 'manager',
    duty_profile: null, state: 'active', invitation_id: 'inv-1', granted_by: OWNER,
    granted_at: '2026-11-20T09:00:00Z', ends_at: null, revoked_by: null, revoked_at: null, revocation_reason: null,
    ...over,
  };
}

export function ownerMember(): MemberOut {
  return member({
    membership_id: null, user_uuid: OWNER, role: 'owner', invitation_id: null, granted_by: null,
    granted_at: '2026-11-01T08:00:00Z',
  });
}

export function invitation(over: Partial<InvitationOut> = {}): InvitationOut {
  return {
    invitation_id: 'inv-9', business_id: BUSINESS, business_name: 'Mama Mboga Ltd', shop_id: null,
    invitee_user_uuid: STAFF, role: 'staff', duty_profile: 'cashier', invited_by: OWNER,
    created_at: '2026-12-05T10:00:00Z', expires_at: '2026-12-08T10:00:00Z', membership_ends_at: null,
    state: 'pending', responded_at: null, revoked_by: null, revoked_at: null, revocation_reason: null,
    ...over,
  };
}

export function approval(over: Partial<ApprovalOut> = {}): ApprovalOut {
  return {
    approval_id: 'ap-1', business_id: BUSINESS, shop_id: SHOP, permission: 'inventory.stock.adjust',
    operation_ref: 'PATCH /api/v1/listings/l-1/stock', operation_detail: '{"delta": -3}',
    requested_by: STAFF, requested_at: '2026-12-06T09:00:00Z', expires_at: '2026-12-06T09:30:00Z',
    state: 'pending', decided_by: null, decided_role: null, decided_at: null, decision_note: null,
    confirmation_method: 'in_app', consumed_at: null,
    ...over,
  };
}

export function decision(over: Partial<DecisionOut> = {}): DecisionOut {
  return {
    decision_id: 'd-1', created_at: '2026-12-06T08:00:00Z', actor_user_uuid: OWNER, actor_role: 'owner',
    duty_profile: null, membership_id: null, business_id: BUSINESS, shop_id: null,
    permission: 'staff.invitation.create', outcome: 'allowed', effect: 'performed', reason: null,
    operation_ref: 'POST /api/v1/businesses/biz-1/invitations', approval_id: null, approver_user_uuid: null,
    detail: null,
    ...over,
  };
}

export function catalogue(over: Partial<CatalogueOut> = {}): CatalogueOut {
  const staff = { cashier: 'denied', stock_assistant: 'denied' };
  return {
    policy: POLICY,
    roles: ['owner', 'manager', 'staff'],
    outcomes: ['allowed', 'denied', 'approval_required'],
    duty_profiles: [
      { key: 'cashier', title: 'Cashier', permissions: [] },
      { key: 'stock_assistant', title: 'Stock assistant', permissions: [] },
    ],
    areas: [
      {
        key: 'catalogue', title: 'Catalogue, media, variants, prices, discounts and promotions',
        permissions: [
          { key: 'catalogue.listing.create', title: 'Create a product, service or post', kind: 'operation',
            sensitive: true, planned: null, owner: 'allowed', manager: 'allowed', staff },
          { key: 'catalogue.variant.manage', title: 'Manage variants and their prices', kind: 'operation',
            sensitive: true, planned: 'WP-C9', owner: 'allowed', manager: 'allowed', staff },
        ],
      },
      {
        key: 'staff', title: 'Staff, roles and approvals',
        permissions: [
          { key: 'staff.member.read', title: 'See the members of the business', kind: 'governance',
            sensitive: false, planned: null, owner: 'allowed', manager: 'denied', staff },
        ],
      },
    ],
    ...over,
  };
}
