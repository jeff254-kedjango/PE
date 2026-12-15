// Commerce shop governance client (M8 / WP-C8) — the people of a business, their authority, approvals.
//
// Reference: docs/commerce/shop-governance.md §4 and commerce/schemas/governance.py. Same transport as
// api/commerce.ts: the commerce-scoped bearer, cross-origin without the Weespas cookie, and commerceFetch's
// one renewal of a refused commerce token (a second 401 is a DownstreamAuthError).
//
// What differs from the rest of the commerce client is the ERROR: these routes answer
// `{"detail": {"code": "<word>", …}}`, and the screens must tell a person exactly which refusal they got.
// So a non-2xx answer here is a GovernanceApiError carrying the status and the backend's code — never a
// bare "Request failed" string.
//
// AUTHORISATION IS THE SERVER'S. Nothing in this file (or the screens over it) decides a permission: the
// introspection calls return what the backend says the caller may do, and every action can still be refused.
//
// A person is always a Weespas `user_uuid`: Commerce holds no name or phone of a member, and there is no
// lookup here.
import { apiBase, commerceFetch, type CommerceSession } from './commerce';

// ----------------------------- errors -----------------------------

/** The refusal codes of the governance routes (docs/commerce/shop-governance.md §4), plus three this client
 *  derives when the answer carries no code: `validation` (FastAPI's 422 list), `unavailable` (503) and
 *  `unknown`. */
export type GovernanceErrorCode =
  | 'not-found'
  | 'permission-denied'
  | 'approval-required'
  | 'approval-invalid'
  | 'self-approval'
  | 'grant-beyond-authority'
  | 'invitation-pending'
  | 'membership-exists'
  | 'manager-exists'
  | 'invitation-not-pending'
  | 'invitation-not-acceptable'
  | 'membership-not-active'
  | 'approval-not-pending'
  | 'approval-not-decidable'
  | 'invitation-expired'
  | 'approval-expired'
  | 'role-invalid'
  | 'duty-profile-required'
  | 'duty-profile-not-allowed'
  | 'invitee-invalid'
  | 'invitee-is-owner'
  | 'shop-not-in-business'
  | 'expiry-invalid'
  | 'membership-end-invalid'
  | 'validation'
  | 'unavailable'
  | 'unknown';

/** A governance route refused the request. `code` is the backend's word when it sent one (kept verbatim,
 *  even if this client does not know it yet). */
export class GovernanceApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: GovernanceErrorCode | string,
    /** 403 `permission-denied`: the permission the backend named. */
    readonly permission: string | null = null,
    /** 403 `approval-required`: the request the refused attempt filed. */
    readonly approvalId: string | null = null,
  ) {
    super(`Commerce refused the request: ${status} ${code}`);
    this.name = 'GovernanceApiError';
  }
}

async function parseError(response: Response): Promise<GovernanceApiError> {
  let detail: unknown;
  try {
    detail = ((await response.json()) as { detail?: unknown })?.detail;
  } catch {
    detail = undefined;
  }
  if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
    const d = detail as { code?: unknown; permission?: unknown; approval_id?: unknown };
    if (typeof d.code === 'string' && d.code) {
      return new GovernanceApiError(
        response.status,
        d.code,
        typeof d.permission === 'string' ? d.permission : null,
        typeof d.approval_id === 'string' ? d.approval_id : null,
      );
    }
  }
  if (response.status === 422) return new GovernanceApiError(422, 'validation');
  if (response.status === 503) return new GovernanceApiError(503, 'unavailable');
  return new GovernanceApiError(response.status, 'unknown');
}

/** True when the backend answered that the caller has no authority for what was asked: the uniform 404
 *  `not-found` (no role in force there — or it ended a moment ago) or 403 `permission-denied`. A screen that
 *  was drawn from an earlier introspection answer must then ask the backend for the caller's authority again
 *  instead of going on showing what that earlier answer allowed. */
export function isAuthorityRefusal(err: unknown): boolean {
  return err instanceof GovernanceApiError
    && ((err.status === 404 && err.code === 'not-found') || (err.status === 403 && err.code === 'permission-denied'));
}

// ----------------------------- transport -----------------------------

/** The header that names an approved request when the SAME operation is repeated (§3 "Approval"). */
export const APPROVAL_HEADER = 'X-PE-Approval-Id';

export interface GovernanceRequestOptions {
  method?: 'GET' | 'POST' | 'PATCH' | 'PUT' | 'DELETE';
  /** Sent as JSON. */
  body?: unknown;
  /** Query parameters; `undefined` / `null` / '' are left out. */
  query?: Record<string, string | number | boolean | null | undefined>;
  /** Repeat of an operation that was answered 403 `approval-required`: the approved request's id. */
  approvalId?: string;
}

/** One request to a Commerce route that answers with the governance error shape. `path` is relative to
 *  `/api/v1` (e.g. `/me/memberships`). Throws GovernanceApiError on a refusal. */
export async function governanceRequest<T>(
  session: CommerceSession,
  path: string,
  options: GovernanceRequestOptions = {},
): Promise<T> {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(options.query ?? {})) {
    if (value !== undefined && value !== null && value !== '') params.set(key, String(value));
  }
  const qs = params.toString();
  const headers: Record<string, string> = { Authorization: `Bearer ${session.token}` };
  if (options.body !== undefined) headers['Content-Type'] = 'application/json';
  if (options.approvalId) headers[APPROVAL_HEADER] = options.approvalId;
  const response = await commerceFetch(
    `${apiBase(session.commerce_url)}${path}${qs ? `?${qs}` : ''}`,
    {
      method: options.method ?? 'GET',
      headers,
      ...(options.body !== undefined ? { body: JSON.stringify(options.body) } : {}),
    },
    'omit',
  );
  if (!response.ok) throw await parseError(response);
  return response.json() as Promise<T>;
}

// ----------------------------- the approval retry flow -----------------------------
// No production route is approval-required under the policy in force (shop-governance.md §3), so nothing
// calls these yet. They exist so the package that adds such an operation has one way to do it.

/** An operation that may be answered 403 `approval-required` and repeated once it is approved. The repeat
 *  must be the SAME request: the server compares method, path, query and body. */
export interface ApprovableRequest {
  path: string;
  options?: Omit<GovernanceRequestOptions, 'approvalId'>;
}

/** The id of the approval request a refused attempt filed — null unless `err` is 403 `approval-required`. */
export function approvalRequestedBy(err: unknown): string | null {
  return err instanceof GovernanceApiError && err.status === 403 && err.code === 'approval-required'
    ? err.approvalId
    : null;
}

/** Repeat `request` exactly, naming the approval. Refusals: 403 `approval-invalid` (not approved, expired,
 *  used, or not this exact operation). */
export function retryWithApproval<T>(
  session: CommerceSession,
  request: ApprovableRequest,
  approvalId: string,
): Promise<T> {
  return governanceRequest<T>(session, request.path, { ...request.options, approvalId });
}

// ----------------------------- shapes (commerce/schemas/governance.py) -----------------------------

export type BusinessRole = 'owner' | 'manager' | 'staff';
export type MemberRole = 'manager' | 'staff';
export type PermissionOutcome = 'allowed' | 'denied' | 'approval_required';

export interface ShopRef {
  shop_id: string;
  name: string;
}

export interface AuthorityOut {
  business_id: string;
  business_name: string | null;
  /** null: the whole business. */
  shop_id: string | null;
  role: BusinessRole;
  duty_profile: string | null;
  /** null: the Owner (the Owner is not a membership). */
  membership_id: string | null;
  granted_at: string | null;
  ends_at: string | null;
  shops: ShopRef[];
}

export interface MyMembershipsOut {
  user_uuid: string;
  authorities: AuthorityOut[];
}

export interface PermissionsMineOut {
  business_id: string;
  shop_id: string | null;
  role: BusinessRole;
  duty_profile: string | null;
  membership_id: string | null;
  policy: string;
  permissions: Record<string, PermissionOutcome>;
}

export interface CataloguePermission {
  key: string;
  title: string;
  kind: string;
  sensitive: boolean;
  /** The work package that will use it; null: in use. */
  planned: string | null;
  owner: string;
  manager: string;
  /** duty profile → outcome. */
  staff: Record<string, string>;
}

export interface CatalogueArea {
  key: string;
  title: string;
  permissions: CataloguePermission[];
}

export interface DutyProfileOut {
  key: string;
  title: string;
  /** The bundle in force — empty until the grid is approved. */
  permissions: string[];
}

export interface CatalogueOut {
  policy: string;
  roles: string[];
  outcomes: string[];
  duty_profiles: DutyProfileOut[];
  areas: CatalogueArea[];
}

export type InvitationState = 'pending' | 'accepted' | 'declined' | 'revoked' | 'expired';

export interface InvitationCreate {
  invitee_user_uuid: string;
  role: MemberRole;
  /** Required for staff; refused for manager. */
  duty_profile?: string;
  /** Omitted: the whole business. */
  shop_id?: string;
  expires_in_hours?: number;
  /** ISO-8601. */
  membership_ends_at?: string;
}

export interface InvitationOut {
  invitation_id: string;
  business_id: string;
  business_name: string;
  shop_id: string | null;
  invitee_user_uuid: string;
  role: MemberRole;
  duty_profile: string | null;
  invited_by: string;
  created_at: string;
  expires_at: string;
  membership_ends_at: string | null;
  state: InvitationState;
  responded_at: string | null;
  revoked_by: string | null;
  revoked_at: string | null;
  revocation_reason: string | null;
}

export interface InvitationsOut {
  invitations: InvitationOut[];
}

// 'deactivated' (OD-30, decided 2026-12-08): a Staff membership that is kept but not in force until reactivated.
export type MembershipState = 'active' | 'deactivated' | 'expired' | 'revoked';

export interface MemberOut {
  /** null: the Owner. */
  membership_id: string | null;
  business_id: string;
  shop_id: string | null;
  user_uuid: string;
  role: BusinessRole;
  duty_profile: string | null;
  state: MembershipState;
  invitation_id: string | null;
  granted_by: string | null;
  granted_at: string | null;
  ends_at: string | null;
  revoked_by: string | null;
  revoked_at: string | null;
  revocation_reason: string | null;
  /** A deactivated Staff membership: who, when, why (absent / null otherwise). */
  deactivated_by?: string | null;
  deactivated_at?: string | null;
  deactivation_reason?: string | null;
}

export interface MembersOut {
  business_id: string;
  members: MemberOut[];
}

export type ApprovalState = 'pending' | 'approved' | 'rejected' | 'cancelled' | 'voided' | 'expired' | 'used';
export const APPROVAL_STATES: readonly ApprovalState[] = [
  'pending', 'approved', 'rejected', 'cancelled', 'voided', 'expired', 'used',
];

export interface ApprovalOut {
  approval_id: string;
  business_id: string;
  shop_id: string;
  permission: string;
  /** "METHOD /path" of the refused attempt. */
  operation_ref: string;
  /** The body of the refused attempt, as the server received it. */
  operation_detail: string | null;
  requested_by: string;
  requested_at: string;
  expires_at: string;
  state: ApprovalState;
  decided_by: string | null;
  decided_role: 'owner' | 'manager' | null;
  decided_at: string | null;
  decision_note: string | null;
  confirmation_method: 'in_app';
  consumed_at: string | null;
}

export interface ApprovalsOut {
  shop_id: string;
  approvals: ApprovalOut[];
}

export interface DecisionOut {
  decision_id: string;
  created_at: string;
  actor_user_uuid: string;
  actor_role: BusinessRole;
  duty_profile: string | null;
  membership_id: string | null;
  business_id: string;
  shop_id: string | null;
  permission: string;
  outcome: PermissionOutcome;
  effect: 'performed' | 'refused';
  reason: string | null;
  operation_ref: string;
  approval_id: string | null;
  approver_user_uuid: string | null;
  /** A small JSON object of identifiers, as a string. */
  detail: string | null;
}

export interface DecisionsOut {
  business_id: string;
  decisions: DecisionOut[];
}

/** Longest reason / note the backend accepts (ReasonIn.reason, ApprovalDecideIn.note). */
export const REASON_MAX_LEN = 500;
/** Longest invitee identifier the backend accepts (InvitationCreate.invitee_user_uuid). */
export const INVITEE_MAX_LEN = 255;

const enc = encodeURIComponent;

// ----------------------------- introspection (§4.1) -----------------------------

export function getPermissionCatalogue(session: CommerceSession): Promise<CatalogueOut> {
  return governanceRequest<CatalogueOut>(session, '/permissions/catalogue');
}

/** Where the caller holds authority now. Only authority in force is listed. */
export function getMyMemberships(session: CommerceSession): Promise<MyMembershipsOut> {
  return governanceRequest<MyMembershipsOut>(session, '/me/memberships');
}

/** The caller's role in this shop and the outcome of every permission in use. 404 for a non-member. */
export function getMyShopPermissions(session: CommerceSession, shopId: string): Promise<PermissionsMineOut> {
  return governanceRequest<PermissionsMineOut>(session, `/shops/${enc(shopId)}/permissions/mine`);
}

export function getMyBusinessPermissions(
  session: CommerceSession,
  businessId: string,
): Promise<PermissionsMineOut> {
  return governanceRequest<PermissionsMineOut>(session, `/businesses/${enc(businessId)}/permissions/mine`);
}

// ----------------------------- invitations (§4.2) -----------------------------

export function createInvitation(
  session: CommerceSession,
  businessId: string,
  body: InvitationCreate,
): Promise<InvitationOut> {
  return governanceRequest<InvitationOut>(session, `/businesses/${enc(businessId)}/invitations`, {
    method: 'POST',
    body,
  });
}

export function listBusinessInvitations(
  session: CommerceSession,
  businessId: string,
  state?: InvitationState,
): Promise<InvitationsOut> {
  return governanceRequest<InvitationsOut>(session, `/businesses/${enc(businessId)}/invitations`, {
    query: { state },
  });
}

export function revokeInvitation(
  session: CommerceSession,
  businessId: string,
  invitationId: string,
  reason?: string,
): Promise<InvitationOut> {
  return governanceRequest<InvitationOut>(
    session,
    `/businesses/${enc(businessId)}/invitations/${enc(invitationId)}/revoke`,
    { method: 'POST', body: reason ? { reason } : {} },
  );
}

/** Invitations that name the caller. */
export function listMyInvitations(session: CommerceSession, state?: InvitationState): Promise<InvitationsOut> {
  return governanceRequest<InvitationsOut>(session, '/me/invitations', { query: { state } });
}

export function acceptInvitation(session: CommerceSession, invitationId: string): Promise<MemberOut> {
  return governanceRequest<MemberOut>(session, `/me/invitations/${enc(invitationId)}/accept`, {
    method: 'POST',
  });
}

export function declineInvitation(session: CommerceSession, invitationId: string): Promise<InvitationOut> {
  return governanceRequest<InvitationOut>(session, `/me/invitations/${enc(invitationId)}/decline`, {
    method: 'POST',
  });
}

// ----------------------------- members (§4.3) -----------------------------

export function listMembers(
  session: CommerceSession,
  businessId: string,
  includeEnded = false,
): Promise<MembersOut> {
  return governanceRequest<MembersOut>(session, `/businesses/${enc(businessId)}/members`, {
    query: { include_ended: includeEnded },
  });
}

export function revokeMembership(
  session: CommerceSession,
  businessId: string,
  membershipId: string,
  reason?: string,
): Promise<MemberOut> {
  return governanceRequest<MemberOut>(
    session,
    `/businesses/${enc(businessId)}/members/${enc(membershipId)}/revoke`,
    { method: 'POST', body: reason ? { reason } : {} },
  );
}

/** Deactivate a Staff member (the Owner; a Manager within its scope): kept, not in force until reactivated. */
export function deactivateMembership(
  session: CommerceSession,
  businessId: string,
  membershipId: string,
  reason?: string,
): Promise<MemberOut> {
  return governanceRequest<MemberOut>(
    session,
    `/businesses/${enc(businessId)}/members/${enc(membershipId)}/deactivate`,
    { method: 'POST', body: reason ? { reason } : {} },
  );
}

/** Lift a deactivation: the membership is in force again exactly as it was granted. */
export function reactivateMembership(
  session: CommerceSession,
  businessId: string,
  membershipId: string,
): Promise<MemberOut> {
  return governanceRequest<MemberOut>(
    session,
    `/businesses/${enc(businessId)}/members/${enc(membershipId)}/reactivate`,
    { method: 'POST' },
  );
}

// ----------------------------- approvals (§4.4) -----------------------------

export interface ApprovalsQuery {
  state?: ApprovalState;
  /** Only the caller's own requests. */
  mine?: boolean;
}

export function listShopApprovals(
  session: CommerceSession,
  shopId: string,
  q: ApprovalsQuery = {},
): Promise<ApprovalsOut> {
  return governanceRequest<ApprovalsOut>(session, `/shops/${enc(shopId)}/approvals`, {
    query: { state: q.state, mine: q.mine ? true : undefined },
  });
}

export function getApproval(session: CommerceSession, shopId: string, approvalId: string): Promise<ApprovalOut> {
  return governanceRequest<ApprovalOut>(session, `/shops/${enc(shopId)}/approvals/${enc(approvalId)}`);
}

export function decideApproval(
  session: CommerceSession,
  shopId: string,
  approvalId: string,
  decision: 'approve' | 'reject',
  note?: string,
): Promise<ApprovalOut> {
  return governanceRequest<ApprovalOut>(session, `/shops/${enc(shopId)}/approvals/${enc(approvalId)}/decide`, {
    method: 'POST',
    body: note ? { decision, note } : { decision },
  });
}

export function cancelApproval(session: CommerceSession, shopId: string, approvalId: string): Promise<ApprovalOut> {
  return governanceRequest<ApprovalOut>(session, `/shops/${enc(shopId)}/approvals/${enc(approvalId)}/cancel`, {
    method: 'POST',
  });
}

// ----------------------------- the decision log (§4.5) -----------------------------

export interface DecisionsQuery {
  shop_id?: string;
  /** ≤ 500 (backend). */
  limit?: number;
  /** Page: rows created before this `created_at`. */
  before?: string;
}

export function listPermissionDecisions(
  session: CommerceSession,
  businessId: string,
  q: DecisionsQuery = {},
): Promise<DecisionsOut> {
  return governanceRequest<DecisionsOut>(session, `/businesses/${enc(businessId)}/permission-decisions`, {
    query: { shop_id: q.shop_id, limit: q.limit, before: q.before },
  });
}
