// The caller's own receipts (Commerce M10 / WP-C10) — react-query over api/receipts.ts. Self routes only; an
// answer is shown as returned (nothing here computes a total, a commission or a tax status).
import { useQuery } from '@tanstack/react-query';
import type { CommerceSession } from '../api/commerce';
import * as api from '../api/receipts';
import { governanceRetry } from './useGovernance';

export const RECEIPTS_KEY = ['commerce', 'receipts'] as const;

/** The receipt of one of the caller's orders (`null`: none issued / not theirs). Asked only when `enabled`. */
export function useMyOrderReceipt(session: CommerceSession | null, orderId: string | null, enabled = true) {
  return useQuery<api.CustomerReceipt | null, Error>({
    queryKey: [...RECEIPTS_KEY, session?.commerce_url, 'order', orderId],
    queryFn: () => {
      if (!session || !orderId) throw new Error('Receipt request made before it was ready.');
      return api.getMyOrderReceipt(session, orderId);
    },
    enabled: !!session && !!orderId && enabled,
    staleTime: 15_000,
    retry: governanceRetry,
  });
}
