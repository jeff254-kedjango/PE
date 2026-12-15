// api/governance.ts against a fake fetch: the path, method, query, body and headers of every call
// (docs/commerce/shop-governance.md §4), the approval header of the retry flow, and how each refusal shape
// becomes a GovernanceApiError.
import { describe, it, expect, afterEach, vi } from 'vitest';
import { mockApi } from '../test-utils/authHarness';
import { DownstreamAuthError } from './config';
import {
  APPROVAL_HEADER,
  GovernanceApiError,
  acceptInvitation,
  approvalRequestedBy,
  cancelApproval,
  createInvitation,
  deactivateMembership,
  decideApproval,
  declineInvitation,
  getApproval,
  getMyBusinessPermissions,
  getMyMemberships,
  getMyShopPermissions,
  getPermissionCatalogue,
  governanceRequest,
  isAuthorityRefusal,
  listBusinessInvitations,
  listMembers,
  listMyInvitations,
  listPermissionDecisions,
  listShopApprovals,
  reactivateMembership,
  retryWithApproval,
  revokeInvitation,
  revokeMembership,
} from './governance';

const SESSION = { token: 'commerce-token', commerce_url: 'http://commerce.test/' };
const ok = () => ({ body: { ok: true } });

afterEach(() => {
  vi.unstubAllGlobals();
});

/** Run one client call against a handler for exactly `key`; returns the recorded request. */
async function one(key: string, call: () => Promise<unknown>) {
  const api = mockApi({ [key]: ok });
  await expect(call()).resolves.toEqual({ ok: true });
  expect(api.calls).toHaveLength(1);
  return api.calls[0];
}

describe('transport', () => {
  it('sends the commerce bearer, no cookie, to the commerce origin under /api/v1', async () => {
    const api = mockApi({ 'GET /me/memberships': ok });
    await getMyMemberships(SESSION);
    const [url, init] = api.fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe('http://commerce.test/api/v1/me/memberships');
    expect(init.credentials).toBe('omit');
    expect(init.method).toBe('GET');
    expect(init.headers).toEqual({ Authorization: 'Bearer commerce-token' });
    expect(init.body).toBeUndefined();
  });

  it('sends a JSON body with its content type', async () => {
    const call = await one('POST /x', () => governanceRequest(SESSION, '/x', { method: 'POST', body: { a: 1 } }));
    expect(call.body).toEqual({ a: 1 });
    expect(call.headers['Content-Type']).toBe('application/json');
  });

  it('leaves empty query values out and encodes the rest', async () => {
    await one('GET /x?a=1&c=two+words', () =>
      governanceRequest(SESSION, '/x', { query: { a: 1, b: undefined, c: 'two words', d: null, e: '' } }));
  });

  it('a commerce 401 is a refused commerce token (DownstreamAuthError), not a governance refusal', async () => {
    mockApi({ 'GET /me/memberships': () => ({ status: 401, body: { detail: 'Token has been revoked' } }) });
    await expect(getMyMemberships(SESSION)).rejects.toBeInstanceOf(DownstreamAuthError);
  });
});

describe('introspection', () => {
  it('GET /permissions/catalogue', () => one('GET /permissions/catalogue', () => getPermissionCatalogue(SESSION)));
  it('GET /me/memberships', () => one('GET /me/memberships', () => getMyMemberships(SESSION)));
  it('GET /shops/{id}/permissions/mine', () =>
    one('GET /shops/shop-1/permissions/mine', () => getMyShopPermissions(SESSION, 'shop-1')));
  it('GET /businesses/{id}/permissions/mine', () =>
    one('GET /businesses/biz-1/permissions/mine', () => getMyBusinessPermissions(SESSION, 'biz-1')));
  it('encodes an id in the path', () =>
    one('GET /shops/a%2Fb%3Fc/permissions/mine', () => getMyShopPermissions(SESSION, 'a/b?c')));
});

describe('invitations', () => {
  it('POST /businesses/{id}/invitations sends exactly the body given', async () => {
    const body = {
      invitee_user_uuid: 'user-9', role: 'staff' as const, duty_profile: 'cashier', shop_id: 'shop-1',
      expires_in_hours: 24, membership_ends_at: '2027-01-01T00:00:00.000Z',
    };
    const call = await one('POST /businesses/biz-1/invitations', () => createInvitation(SESSION, 'biz-1', body));
    expect(call.body).toEqual(body);
  });

  it('a Manager invitation carries no duty profile unless the caller put one', async () => {
    const call = await one('POST /businesses/biz-1/invitations', () =>
      createInvitation(SESSION, 'biz-1', { invitee_user_uuid: 'user-9', role: 'manager' }));
    expect(call.body).toEqual({ invitee_user_uuid: 'user-9', role: 'manager' });
  });

  it('GET /businesses/{id}/invitations, with and without a state', async () => {
    await one('GET /businesses/biz-1/invitations', () => listBusinessInvitations(SESSION, 'biz-1'));
    await one('GET /businesses/biz-1/invitations?state=pending', () =>
      listBusinessInvitations(SESSION, 'biz-1', 'pending'));
  });

  it('POST …/invitations/{id}/revoke sends the reason, or an empty object', async () => {
    const withReason = await one('POST /businesses/biz-1/invitations/inv-1/revoke', () =>
      revokeInvitation(SESSION, 'biz-1', 'inv-1', 'sent to the wrong person'));
    expect(withReason.body).toEqual({ reason: 'sent to the wrong person' });
    const without = await one('POST /businesses/biz-1/invitations/inv-1/revoke', () =>
      revokeInvitation(SESSION, 'biz-1', 'inv-1'));
    expect(without.body).toEqual({});
  });

  it('GET /me/invitations, with and without a state', async () => {
    await one('GET /me/invitations', () => listMyInvitations(SESSION));
    await one('GET /me/invitations?state=pending', () => listMyInvitations(SESSION, 'pending'));
  });

  it('POST /me/invitations/{id}/accept and /decline carry no body', async () => {
    const accept = await one('POST /me/invitations/inv-1/accept', () => acceptInvitation(SESSION, 'inv-1'));
    expect(accept.body).toBeUndefined();
    const decline = await one('POST /me/invitations/inv-1/decline', () => declineInvitation(SESSION, 'inv-1'));
    expect(decline.body).toBeUndefined();
  });
});

describe('members', () => {
  it('GET /businesses/{id}/members says include_ended explicitly', async () => {
    await one('GET /businesses/biz-1/members?include_ended=false', () => listMembers(SESSION, 'biz-1'));
    await one('GET /businesses/biz-1/members?include_ended=true', () => listMembers(SESSION, 'biz-1', true));
  });

  it('POST …/members/{id}/revoke sends the reason, or an empty object', async () => {
    const withReason = await one('POST /businesses/biz-1/members/m-1/revoke', () =>
      revokeMembership(SESSION, 'biz-1', 'm-1', 'left the business'));
    expect(withReason.body).toEqual({ reason: 'left the business' });
    const without = await one('POST /businesses/biz-1/members/m-1/revoke', () =>
      revokeMembership(SESSION, 'biz-1', 'm-1'));
    expect(without.body).toEqual({});
  });

  // OD-30 (decided 2026-12-08): commerce/routers/governance.py deactivate_membership / reactivate_membership
  it('POST …/members/{id}/deactivate sends the reason, or an empty object', async () => {
    const withReason = await one('POST /businesses/biz-1/members/m-2/deactivate', () =>
      deactivateMembership(SESSION, 'biz-1', 'm-2', 'on leave'));
    expect(withReason.body).toEqual({ reason: 'on leave' });
    const without = await one('POST /businesses/biz-1/members/m-2/deactivate', () =>
      deactivateMembership(SESSION, 'biz-1', 'm-2'));
    expect(without.body).toEqual({});
  });

  it('POST …/members/{id}/reactivate sends no body', async () => {
    const call = await one('POST /businesses/biz-1/members/m-2/reactivate', () =>
      reactivateMembership(SESSION, 'biz-1', 'm-2'));
    expect(call.body).toBeUndefined();
  });
});

describe('approvals', () => {
  it('GET /shops/{id}/approvals with state and mine', async () => {
    await one('GET /shops/shop-1/approvals', () => listShopApprovals(SESSION, 'shop-1'));
    await one('GET /shops/shop-1/approvals?state=pending&mine=true', () =>
      listShopApprovals(SESSION, 'shop-1', { state: 'pending', mine: true }));
    await one('GET /shops/shop-1/approvals?state=used', () =>
      listShopApprovals(SESSION, 'shop-1', { state: 'used', mine: false }));
  });

  it('GET /shops/{id}/approvals/{approval}', () =>
    one('GET /shops/shop-1/approvals/ap-1', () => getApproval(SESSION, 'shop-1', 'ap-1')));

  it('POST …/decide sends the decision and the note when there is one', async () => {
    const approve = await one('POST /shops/shop-1/approvals/ap-1/decide', () =>
      decideApproval(SESSION, 'shop-1', 'ap-1', 'approve', 'checked the count'));
    expect(approve.body).toEqual({ decision: 'approve', note: 'checked the count' });
    const reject = await one('POST /shops/shop-1/approvals/ap-1/decide', () =>
      decideApproval(SESSION, 'shop-1', 'ap-1', 'reject'));
    expect(reject.body).toEqual({ decision: 'reject' });
  });

  it('POST …/cancel carries no body', async () => {
    const call = await one('POST /shops/shop-1/approvals/ap-1/cancel', () => cancelApproval(SESSION, 'shop-1', 'ap-1'));
    expect(call.body).toBeUndefined();
  });
});

describe('the decision log', () => {
  it('GET /businesses/{id}/permission-decisions pages with shop_id, limit and before', async () => {
    await one('GET /businesses/biz-1/permission-decisions', () => listPermissionDecisions(SESSION, 'biz-1'));
    await one(
      'GET /businesses/biz-1/permission-decisions?shop_id=shop-1&limit=50&before=2026-12-06T08%3A00%3A00Z',
      () => listPermissionDecisions(SESSION, 'biz-1', { shop_id: 'shop-1', limit: 50, before: '2026-12-06T08:00:00Z' }),
    );
  });
});

describe('the approval retry flow', () => {
  it('no approval header on an ordinary request', async () => {
    const call = await one('POST /shops/shop-1/thing', () =>
      governanceRequest(SESSION, '/shops/shop-1/thing', { method: 'POST', body: { n: 1 } }));
    expect(Object.keys(call.headers)).not.toContain(APPROVAL_HEADER);
  });

  it('a 403 approval-required names the request; the SAME request is repeated with X-PE-Approval-Id', async () => {
    const api = mockApi({
      'POST /shops/shop-1/thing?x=1': (call) =>
        call.headers[APPROVAL_HEADER] === 'ap-7'
          ? { body: { done: true } }
          : { status: 403, body: { detail: { code: 'approval-required', approval_id: 'ap-7' } } },
    });
    const request = { path: '/shops/shop-1/thing', options: { method: 'POST' as const, body: { n: 1 }, query: { x: 1 } } };

    const refused: GovernanceApiError = await governanceRequest(SESSION, request.path, request.options).then(
      () => { throw new Error('expected a refusal'); },
      (e) => e,
    );
    expect(refused).toBeInstanceOf(GovernanceApiError);
    expect(refused.status).toBe(403);
    expect(refused.code).toBe('approval-required');
    const approvalId = approvalRequestedBy(refused);
    expect(approvalId).toBe('ap-7');

    await expect(retryWithApproval(SESSION, request, approvalId as string)).resolves.toEqual({ done: true });
    const [first, second] = api.calls;
    expect(second.headers[APPROVAL_HEADER]).toBe('ap-7');
    expect(APPROVAL_HEADER).toBe('X-PE-Approval-Id');
    // The repeat is the same operation: same method, path + query and body.
    expect({ m: second.method, p: second.path, b: second.body }).toEqual({ m: first.method, p: first.path, b: first.body });
  });

  it('approvalRequestedBy is null for anything that is not 403 approval-required', () => {
    expect(approvalRequestedBy(new GovernanceApiError(403, 'permission-denied', 'x'))).toBeNull();
    expect(approvalRequestedBy(new GovernanceApiError(403, 'approval-invalid'))).toBeNull();
    expect(approvalRequestedBy(new Error('network'))).toBeNull();
    expect(approvalRequestedBy(undefined)).toBeNull();
  });
});

describe('error mapping', () => {
  async function refused(status: number, body: unknown): Promise<GovernanceApiError> {
    mockApi({ 'GET /me/memberships': () => ({ status, body }) });
    const err = await getMyMemberships(SESSION).catch((e) => e);
    expect(err).toBeInstanceOf(GovernanceApiError);
    return err;
  }

  it.each([
    [404, 'not-found'], [403, 'self-approval'], [403, 'approval-invalid'], [403, 'grant-beyond-authority'],
    [409, 'invitation-pending'], [409, 'membership-exists'], [409, 'manager-exists'],
    [409, 'invitation-not-pending'], [409, 'invitation-not-acceptable'], [409, 'membership-not-active'],
    [409, 'approval-not-pending'], [409, 'approval-not-decidable'], [410, 'invitation-expired'],
    [410, 'approval-expired'], [422, 'role-invalid'], [422, 'duty-profile-required'],
    [422, 'duty-profile-not-allowed'], [422, 'invitee-invalid'], [422, 'invitee-is-owner'],
    [422, 'shop-not-in-business'], [422, 'expiry-invalid'], [422, 'membership-end-invalid'],
  ])('%i {"detail": {"code": "%s"}} keeps the status and the code', async (status, code) => {
    const err = await refused(status, { detail: { code } });
    expect(err.status).toBe(status);
    expect(err.code).toBe(code);
    expect(err.permission).toBeNull();
    expect(err.approvalId).toBeNull();
  });

  it('403 permission-denied carries the permission the backend named', async () => {
    const err = await refused(403, { detail: { code: 'permission-denied', permission: 'staff.member.read' } });
    expect(err.code).toBe('permission-denied');
    expect(err.permission).toBe('staff.member.read');
  });

  it('403 approval-required carries the approval id', async () => {
    const err = await refused(403, { detail: { code: 'approval-required', approval_id: 'ap-3' } });
    expect(err.approvalId).toBe('ap-3');
  });

  it('a code this client does not know is kept verbatim', async () => {
    const err = await refused(409, { detail: { code: 'something-new' } });
    expect(err.code).toBe('something-new');
  });

  it('FastAPI validation (422 with a list) is "validation"', async () => {
    const err = await refused(422, { detail: [{ loc: ['body', 'role'], msg: 'Input should be …', type: 'literal_error' }] });
    expect(err).toMatchObject({ status: 422, code: 'validation' });
  });

  it('503 without a code is "unavailable"', async () => {
    const err = await refused(503, { detail: 'session authority unavailable' });
    expect(err).toMatchObject({ status: 503, code: 'unavailable' });
  });

  it('anything else — a string detail, no JSON at all — is "unknown" with its status', async () => {
    expect(await refused(500, { detail: 'boom' })).toMatchObject({ status: 500, code: 'unknown' });
    vi.stubGlobal('fetch', vi.fn(async () => new Response('<html>bad gateway</html>', { status: 502 })));
    const err = await getMyMemberships(SESSION).catch((e) => e);
    expect(err).toMatchObject({ status: 502, code: 'unknown' });
  });

  it('a network failure is not dressed up as a refusal', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('Failed to fetch'); }));
    const err = await getMyMemberships(SESSION).catch((e) => e);
    expect(err).toBeInstanceOf(TypeError);
    expect(err).not.toBeInstanceOf(GovernanceApiError);
  });
});

describe('isAuthorityRefusal — "the backend says you have no authority for this"', () => {
  it.each([
    [404, 'not-found', true],
    [403, 'permission-denied', true],
    // Refusals about the THING asked, not about who is asking: the screen's authority is unchanged.
    [403, 'approval-required', false],
    [403, 'approval-invalid', false],
    [403, 'self-approval', false],
    [409, 'manager-exists', false],
    [409, 'membership-not-active', false],
    [410, 'invitation-expired', false],
    [422, 'validation', false],
    [503, 'unavailable', false],
    [404, 'unknown', false],
  ])('%i %s → %s', (status, code, expected) => {
    expect(isAuthorityRefusal(new GovernanceApiError(status, code))).toBe(expected);
  });

  it('is false for anything that is not a backend answer', () => {
    expect(isAuthorityRefusal(new TypeError('Failed to fetch'))).toBe(false);
    expect(isAuthorityRefusal(new DownstreamAuthError('commerce', 'x'))).toBe(false);
    expect(isAuthorityRefusal(undefined)).toBe(false);
  });
});
