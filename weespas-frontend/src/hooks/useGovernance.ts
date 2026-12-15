// Shop-governance hooks (M8 / WP-C8) — react-query over api/governance.ts.
//
// Same conventions as the other commerce hooks: keyed under ['commerce', …] and by the commerce base, short
// staleTime, UI-agnostic (no toasts). AuthContext wipes the whole query cache on an identity change, so
// nothing here outlives the signed-in person. Nothing is persisted.
//
// A refusal by the backend (GovernanceApiError) is an ANSWER, not a fault: it is never retried. The screens
// show it.
import { useInfiniteQuery, useMutation, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query';
import { DownstreamAuthError } from '../api/config';
import type { CommerceSession } from '../api/commerce';
import {
  GovernanceApiError,
  isAuthorityRefusal,
  acceptInvitation,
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
  listBusinessInvitations,
  listMembers,
  listMyInvitations,
  listPermissionDecisions,
  listShopApprovals,
  reactivateMembership,
  revokeInvitation,
  revokeMembership,
  type ApprovalOut,
  type ApprovalState,
  type ApprovalsOut,
  type CatalogueOut,
  type DecisionsOut,
  type InvitationCreate,
  type InvitationOut,
  type InvitationState,
  type InvitationsOut,
  type MemberOut,
  type MembersOut,
  type MyMembershipsOut,
  type PermissionsMineOut,
} from '../api/governance';

export const GOVERNANCE_KEY = ['commerce', 'governance'] as const;

const key = (session: CommerceSession | null, ...rest: unknown[]) =>
  [...GOVERNANCE_KEY, session?.commerce_url, ...rest] as const;

/** One retry for a fault (network blip); none for an answer (a refusal, a refused token). */
export function governanceRetry(failureCount: number, error: Error): boolean {
  if (error instanceof GovernanceApiError || error instanceof DownstreamAuthError) return false;
  return failureCount < 1;
}

const STALE_MS = 15_000;

/** A query / mutation runs only once its inputs exist (`enabled`, or a rendered control); this states it
 *  for the type checker without a non-null assertion. */
function need<T>(value: T | null | undefined): T {
  if (value === null || value === undefined) throw new Error('Governance request made before it was ready.');
  return value;
}

/** The backend refused a management request for lack of authority (the uniform 404, or 403 permission-denied)
 *  although the screen that made it was drawn from an earlier introspection answer — the caller was removed,
 *  or their role ended, in between. The introspection (…/permissions/mine, /me/memberships) is asked again, so
 *  the page shows what the backend says NOW: its refusal, in place of the role, the controls and the rows the
 *  earlier answer had allowed. Nothing is decided here; only the cached answer is dropped. */
function reaskAuthority(qc: QueryClient, session: CommerceSession | null, error: unknown): void {
  if (!isAuthorityRefusal(error)) return;
  void qc.invalidateQueries({
    queryKey: key(session),
    predicate: (q) => q.queryKey.includes('permissions-mine') || q.queryKey.includes('memberships'),
  });
}

/** A management read: its answer as it is; an authority refusal also re-asks the introspection (above). */
function managed<T>(qc: QueryClient, session: CommerceSession | null, run: () => Promise<T>): () => Promise<T> {
  return async () => {
    try {
      return await run();
    } catch (error) {
      reaskAuthority(qc, session, error);
      throw error;
    }
  };
}

// ----------------------------- introspection -----------------------------

export function usePermissionCatalogue(session: CommerceSession | null, enabled = true) {
  return useQuery<CatalogueOut, Error>({
    queryKey: key(session, 'catalogue'),
    queryFn: () => getPermissionCatalogue(need(session)),
    enabled: !!session && enabled,
    staleTime: 5 * 60_000, // reference data: changes only with a release / an approved grid
    retry: governanceRetry,
  });
}

export function useMyMemberships(session: CommerceSession | null) {
  return useQuery<MyMembershipsOut, Error>({
    queryKey: key(session, 'me', 'memberships'),
    queryFn: () => getMyMemberships(need(session)),
    enabled: !!session,
    staleTime: STALE_MS,
    retry: governanceRetry,
  });
}

export function useMyShopPermissions(session: CommerceSession | null, shopId: string | null) {
  return useQuery<PermissionsMineOut, Error>({
    queryKey: key(session, 'shop', shopId, 'permissions-mine'),
    queryFn: () => getMyShopPermissions(need(session), need(shopId)),
    enabled: !!session && !!shopId,
    staleTime: STALE_MS,
    retry: governanceRetry,
  });
}

export function useMyBusinessPermissions(session: CommerceSession | null, businessId: string | null) {
  return useQuery<PermissionsMineOut, Error>({
    queryKey: key(session, 'business', businessId, 'permissions-mine'),
    queryFn: () => getMyBusinessPermissions(need(session), need(businessId)),
    enabled: !!session && !!businessId,
    staleTime: STALE_MS,
    retry: governanceRetry,
  });
}

// ----------------------------- the invited person -----------------------------

export function useMyInvitations(session: CommerceSession | null, state?: InvitationState) {
  return useQuery<InvitationsOut, Error>({
    queryKey: key(session, 'me', 'invitations', state ?? 'all'),
    queryFn: () => listMyInvitations(need(session), state),
    enabled: !!session,
    staleTime: STALE_MS,
    retry: governanceRetry,
  });
}

/** Accept / decline. Whatever the answer — a refusal included — the caller's invitations and authority are
 *  re-read, so the list shows what the server now holds (e.g. an invitation that turned out expired). */
export function useAnswerInvitation(session: CommerceSession | null) {
  const qc = useQueryClient();
  return useMutation<MemberOut | InvitationOut, Error, { invitationId: string; answer: 'accept' | 'decline' }>({
    mutationFn: ({ invitationId, answer }) =>
      answer === 'accept' ? acceptInvitation(need(session), invitationId) : declineInvitation(need(session), invitationId),
    onSettled: () => {
      qc.invalidateQueries({ queryKey: key(session, 'me') });
    },
  });
}

// ----------------------------- the Owner: members and invitations -----------------------------

export function useMembers(session: CommerceSession | null, businessId: string, includeEnded: boolean, enabled = true) {
  const qc = useQueryClient();
  return useQuery<MembersOut, Error>({
    queryKey: key(session, 'business', businessId, 'members', includeEnded),
    queryFn: managed(qc, session, () => listMembers(need(session), businessId, includeEnded)),
    enabled: !!session && enabled,
    staleTime: STALE_MS,
    retry: governanceRetry,
  });
}

export function useRevokeMembership(session: CommerceSession | null, businessId: string) {
  const qc = useQueryClient();
  return useMutation<MemberOut, Error, { membershipId: string; reason?: string }>({
    mutationFn: ({ membershipId, reason }) => revokeMembership(need(session), businessId, membershipId, reason),
    onSettled: (_data, error) => {
      qc.invalidateQueries({ queryKey: key(session, 'business', businessId, 'members') });
      reaskAuthority(qc, session, error);
    },
  });
}

/** Deactivate (`active: false`) or reactivate (`active: true`) a Staff member — OD-30. */
export function useSetMembershipActive(session: CommerceSession | null, businessId: string) {
  const qc = useQueryClient();
  return useMutation<MemberOut, Error, { membershipId: string; active: boolean; reason?: string }>({
    mutationFn: ({ membershipId, active, reason }) =>
      active
        ? reactivateMembership(need(session), businessId, membershipId)
        : deactivateMembership(need(session), businessId, membershipId, reason),
    onSettled: (_data, error) => {
      qc.invalidateQueries({ queryKey: key(session, 'business', businessId, 'members') });
      reaskAuthority(qc, session, error);
    },
  });
}

export function useBusinessInvitations(
  session: CommerceSession | null,
  businessId: string,
  state: InvitationState | undefined,
  enabled = true,
) {
  const qc = useQueryClient();
  return useQuery<InvitationsOut, Error>({
    queryKey: key(session, 'business', businessId, 'invitations', state ?? 'all'),
    queryFn: managed(qc, session, () => listBusinessInvitations(need(session), businessId, state)),
    enabled: !!session && enabled,
    staleTime: STALE_MS,
    retry: governanceRetry,
  });
}

export function useCreateInvitation(session: CommerceSession | null, businessId: string) {
  const qc = useQueryClient();
  return useMutation<InvitationOut, Error, InvitationCreate>({
    mutationFn: (body) => createInvitation(need(session), businessId, body),
    onSettled: (_data, error) => {
      qc.invalidateQueries({ queryKey: key(session, 'business', businessId, 'invitations') });
      reaskAuthority(qc, session, error);
    },
  });
}

export function useRevokeInvitation(session: CommerceSession | null, businessId: string) {
  const qc = useQueryClient();
  return useMutation<InvitationOut, Error, { invitationId: string; reason?: string }>({
    mutationFn: ({ invitationId, reason }) => revokeInvitation(need(session), businessId, invitationId, reason),
    onSettled: (_data, error) => {
      qc.invalidateQueries({ queryKey: key(session, 'business', businessId, 'invitations') });
      reaskAuthority(qc, session, error);
    },
  });
}

// ----------------------------- the decision log -----------------------------

export const DECISIONS_PAGE_SIZE = 50;

/** Newest first; the next page is "before the oldest row shown" (`before` = its created_at). A page shorter
 *  than the page size is the last one. */
export function usePermissionDecisions(
  session: CommerceSession | null,
  businessId: string,
  shopId: string | undefined,
  enabled = true,
) {
  const qc = useQueryClient();
  return useInfiniteQuery<DecisionsOut, Error>({
    queryKey: key(session, 'business', businessId, 'decisions', shopId ?? 'all'),
    queryFn: ({ pageParam }) =>
      managed(qc, session, () => listPermissionDecisions(need(session), businessId, {
        shop_id: shopId,
        limit: DECISIONS_PAGE_SIZE,
        before: (pageParam as string | undefined) ?? undefined,
      }))(),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) =>
      last.decisions.length < DECISIONS_PAGE_SIZE ? undefined : last.decisions[last.decisions.length - 1].created_at,
    enabled: !!session && enabled,
    staleTime: STALE_MS,
    retry: governanceRetry,
  });
}

// ----------------------------- approvals -----------------------------

export function useShopApprovals(
  session: CommerceSession | null,
  shopId: string,
  state: ApprovalState | undefined,
  mine: boolean,
  enabled = true,
) {
  const qc = useQueryClient();
  return useQuery<ApprovalsOut, Error>({
    queryKey: key(session, 'shop', shopId, 'approvals', 'list', state ?? 'all', mine),
    queryFn: managed(qc, session, () => listShopApprovals(need(session), shopId, { state, mine })),
    enabled: !!session && enabled,
    staleTime: STALE_MS,
    retry: governanceRetry,
  });
}

export function useApproval(session: CommerceSession | null, shopId: string, approvalId: string | null) {
  const qc = useQueryClient();
  return useQuery<ApprovalOut, Error>({
    queryKey: key(session, 'shop', shopId, 'approvals', 'one', approvalId),
    queryFn: managed(qc, session, () => getApproval(need(session), shopId, need(approvalId))),
    enabled: !!session && !!approvalId,
    staleTime: 0, // a request can be decided, cancelled or expire at any moment: always the server's state
    retry: governanceRetry,
  });
}

export type ApprovalAction =
  | { approvalId: string; action: 'approve' | 'reject'; note?: string }
  | { approvalId: string; action: 'cancel' };

/** Decide (approve / reject) or cancel. Re-reads the shop's approvals whatever the answer. */
export function useApprovalAction(session: CommerceSession | null, shopId: string) {
  const qc = useQueryClient();
  return useMutation<ApprovalOut, Error, ApprovalAction>({
    mutationFn: (a) =>
      a.action === 'cancel'
        ? cancelApproval(need(session), shopId, a.approvalId)
        : decideApproval(need(session), shopId, a.approvalId, a.action, a.note),
    onSettled: (_data, error) => {
      qc.invalidateQueries({ queryKey: key(session, 'shop', shopId, 'approvals') });
      reaskAuthority(qc, session, error);
    },
  });
}
