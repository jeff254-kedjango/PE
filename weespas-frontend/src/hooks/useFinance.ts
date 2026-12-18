// Shop-side finance hooks (Commerce M10 / WP-C10) — react-query over api/finance.ts.
//
// Same conventions as hooks/useShopOperations.ts: keyed by the commerce base, a refusal is an ANSWER and is
// never retried, an authority refusal re-asks the introspection. The financial authority is asked with
// staleTime 0: it is re-evaluated by the server on every request (a delegation starts, expires or is revoked
// at any moment), so a screen never goes on showing what an earlier answer allowed.
//
// Nothing here computes a total, a state, a commission or a permission.
import { useInfiniteQuery, useMutation, useQuery, useQueryClient, type InfiniteData, type QueryClient } from '@tanstack/react-query';
import type { CommerceSession } from '../api/commerce';
import { isAuthorityRefusal } from '../api/governance';
import * as api from '../api/finance';
import { GOVERNANCE_KEY, governanceRetry } from './useGovernance';
import { OPS_KEY } from './useShopOperations';

export const FINANCE_KEY = ['commerce', 'finance'] as const;
const PAGE = 25;

const key = (session: CommerceSession | null, shopId: string, ...rest: unknown[]) =>
  [...FINANCE_KEY, session?.commerce_url, shopId, ...rest] as const;

function need<T>(value: T | null | undefined): T {
  if (value === null || value === undefined) throw new Error('Finance request made before it was ready.');
  return value;
}

/** After any financial answer — performed or refused — everything money-related of the shop is read again from
 *  the server (the authority included: a delegation limit, an expiry or a withdrawal may be why it was refused),
 *  and the shop's orders too (their state may name the payment). */
function reread(qc: QueryClient, session: CommerceSession | null, shopId: string, error: unknown): void {
  void qc.invalidateQueries({ queryKey: key(session, shopId) });
  void qc.invalidateQueries({ queryKey: [...OPS_KEY, session?.commerce_url, 'shop', shopId, 'orders'] });
  if (isAuthorityRefusal(error)) {
    void qc.invalidateQueries({
      queryKey: [...GOVERNANCE_KEY, session?.commerce_url],
      predicate: (q) => q.queryKey.includes('permissions-mine') || q.queryKey.includes('memberships'),
    });
  }
}

/** What the caller may do with money in this shop right now (any member of the shop may ask). */
export function useFinancialAuthority(session: CommerceSession | null, shopId: string, enabled = true) {
  return useQuery<api.FinancialAuthority, Error>({
    queryKey: key(session, shopId, 'authority'),
    queryFn: () => api.getFinancialAuthority(need(session), shopId),
    enabled: !!session && !!shopId && enabled,
    staleTime: 0,
    retry: governanceRetry,
  });
}

/** The financial state, reconciliation and chain of one order — asked only when the introspection allows it. */
export function useOrderFinancial(session: CommerceSession | null, shopId: string, orderId: string, enabled: boolean) {
  return useQuery<api.OrderFinancial, Error>({
    queryKey: key(session, shopId, 'order', orderId),
    queryFn: () => api.getOrderFinancial(need(session), shopId, orderId),
    enabled: !!session && !!orderId && enabled,
    staleTime: 0,
    retry: governanceRetry,
  });
}

/** One financial write. The INTENT (action, body, Idempotency-Key, approval id) is the caller's and is sent as
 *  given — this hook never makes a key, so a retry of the same intent is the same request. */
export function useMoneyWrite(session: CommerceSession | null, shopId: string, orderId: string) {
  const qc = useQueryClient();
  return useMutation<api.FinancialWrite, Error, api.MoneyIntent>({
    mutationFn: (intent) => api.sendMoneyIntent(need(session), shopId, orderId, intent),
    onSettled: (_data, error) => reread(qc, session, shopId, error),
  });
}

function usePages<T extends { next_cursor: string | null }>(
  session: CommerceSession | null, shopId: string, parts: unknown[],
  run: (s: CommerceSession, cursor: string | undefined) => Promise<T>, enabled: boolean,
) {
  return useInfiniteQuery<T, Error, InfiniteData<T>, readonly unknown[], string | undefined>({
    queryKey: key(session, shopId, ...parts),
    queryFn: ({ pageParam }) => run(need(session), pageParam),
    initialPageParam: undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    enabled: !!session && enabled,
    staleTime: 15_000,
    retry: governanceRetry,
  });
}

/** The shop's financial records, newest first, a page at a time (the Owner's read-only view). */
export function useFinancialRecords(session: CommerceSession | null, shopId: string, recordType: string | undefined, enabled: boolean) {
  return usePages(session, shopId, ['records', recordType ?? 'all'],
    (s, cursor) => api.listFinancialRecords(s, shopId, { record_type: recordType, limit: PAGE, cursor }), enabled);
}

/** The shop's receipts with their delivery state, newest first, a page at a time. */
export function useShopReceipts(session: CommerceSession | null, shopId: string, enabled: boolean) {
  return usePages(session, shopId, ['receipts'], (s, cursor) => api.listShopReceipts(s, shopId, { limit: PAGE, cursor }), enabled);
}

export function useDelegations(session: CommerceSession | null, shopId: string, state: string | undefined, enabled: boolean) {
  return useQuery<{ items: api.Delegation[] }, Error>({
    queryKey: key(session, shopId, 'delegations', 'list', state ?? 'all'),
    queryFn: () => api.listDelegations(need(session), shopId, state),
    enabled: !!session && enabled,
    staleTime: 0,
    retry: governanceRetry,
  });
}

/** One delegation with every use of it. */
export function useDelegation(session: CommerceSession | null, shopId: string, delegationId: string | null) {
  return useQuery<api.Delegation, Error>({
    queryKey: key(session, shopId, 'delegations', 'one', delegationId),
    queryFn: () => api.getDelegation(need(session), shopId, need(delegationId)),
    enabled: !!session && !!delegationId,
    staleTime: 0,
    retry: governanceRetry,
  });
}

export type DelegationChange =
  | { kind: 'grant'; body: api.DelegationBody }
  | { kind: 'revoke'; delegationId: string; reason: string };

export function useDelegationChange(session: CommerceSession | null, shopId: string) {
  const qc = useQueryClient();
  return useMutation<api.Delegation, Error, DelegationChange>({
    mutationFn: (c) => (c.kind === 'grant' ? api.grantDelegation(need(session), shopId, c.body)
      : api.revokeDelegation(need(session), shopId, c.delegationId, c.reason)),
    onSettled: (_data, error) => reread(qc, session, shopId, error),
  });
}
