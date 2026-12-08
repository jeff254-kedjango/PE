// Shop-operations hooks (M9 / WP-C9) — react-query over api/shopOperations.ts.
//
// Same conventions as hooks/useGovernance.ts: keyed under ['commerce', …] and by the commerce base, short
// staleTime, UI-agnostic, nothing persisted. A refusal by the backend is an ANSWER, never retried; an
// AUTHORITY refusal (the uniform 404, 403 permission-denied) also drops the cached introspection answers, so
// a screen drawn from an earlier `…/permissions/mine` turns into what the backend says now.
//
// Nothing here computes a price, a stock level, an opening state or a transition: answers are cached and
// shown as returned.
import { useCallback, useRef } from 'react';
import {
  useInfiniteQuery, useMutation, useQuery, useQueryClient, type InfiniteData, type QueryClient,
} from '@tanstack/react-query';
import type { CommerceSession } from '../api/commerce';
import { DownstreamAuthError } from '../api/config';
import { GovernanceApiError, isAuthorityRefusal } from '../api/governance';
import * as api from '../api/shopOperations';
import { GOVERNANCE_KEY, governanceRetry } from './useGovernance';

export const OPS_KEY = ['commerce', 'ops'] as const;
const STALE_MS = 15_000;
const PAGE = 50;

const key = (session: CommerceSession | null, ...rest: unknown[]) => [...OPS_KEY, session?.commerce_url, ...rest] as const;

function need<T>(value: T | null | undefined): T {
  if (value === null || value === undefined) throw new Error('Shop-operations request made before it was ready.');
  return value;
}

/** Drop the cached introspection answers when the backend refused for lack of authority. */
function reaskAuthority(qc: QueryClient, session: CommerceSession | null, error: unknown): void {
  if (!isAuthorityRefusal(error)) return;
  void qc.invalidateQueries({
    queryKey: [...GOVERNANCE_KEY, session?.commerce_url],
    predicate: (q) => q.queryKey.includes('permissions-mine') || q.queryKey.includes('memberships'),
  });
}

function guarded<T>(qc: QueryClient, session: CommerceSession | null, run: () => Promise<T>): () => Promise<T> {
  return async () => {
    try {
      return await run();
    } catch (error) {
      reaskAuthority(qc, session, error);
      throw error;
    }
  };
}

function useOpsQuery<T>(session: CommerceSession | null, parts: unknown[], run: (s: CommerceSession) => Promise<T>, enabled = true) {
  const qc = useQueryClient();
  return useQuery<T, Error>({
    queryKey: key(session, ...parts),
    queryFn: guarded(qc, session, () => run(need(session))),
    enabled: !!session && enabled,
    staleTime: STALE_MS,
    retry: governanceRetry,
  });
}

/** A cursor-paged list (newest first): the next page is asked with the server's `next_cursor`. */
function useOpsPages<T extends { next_cursor: string | null }>(
  session: CommerceSession | null,
  parts: unknown[],
  run: (s: CommerceSession, cursor: string | undefined) => Promise<T>,
  enabled = true,
) {
  const qc = useQueryClient();
  return useInfiniteQuery<T, Error, InfiniteData<T>, readonly unknown[], string | undefined>({
    queryKey: key(session, ...parts),
    queryFn: ({ pageParam }) => guarded(qc, session, () => run(need(session), pageParam))(),
    initialPageParam: undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    enabled: !!session && enabled,
    staleTime: STALE_MS,
    retry: governanceRetry,
  });
}

/** A write. Whatever the answer, the named parts of the cache are re-read (the server's state is shown, not
 *  an assumption), and an authority refusal re-asks the introspection. */
function useOpsMutation<T, V>(
  session: CommerceSession | null,
  run: (s: CommerceSession, variables: V) => Promise<T>,
  invalidate: (variables: V) => unknown[][],
) {
  const qc = useQueryClient();
  return useMutation<T, Error, V>({
    mutationFn: (variables) => run(need(session), variables),
    onSettled: (_data, error, variables) => {
      for (const parts of invalidate(variables)) void qc.invalidateQueries({ queryKey: key(session, ...parts) });
      reaskAuthority(qc, session, error);
    },
  });
}

/** True when the outcome of a failed request is UNKNOWN (no answer, or a server fault): the same action may
 *  be sent again with the SAME Idempotency-Key. A 4xx is an answer — the action is over. */
export function outcomeUnknown(error: unknown): boolean {
  if (error instanceof DownstreamAuthError) return true;
  if (error instanceof GovernanceApiError) return error.status >= 500;
  return true;
}

/** One Idempotency-Key per user action: `current()` returns the key of the action in progress (creating it
 *  on first use); `settle(error)` ends the action unless its outcome is unknown, so a retry after a network
 *  fault re-uses the key and the next deliberate action gets a new one. */
export function useIdempotencyKey() {
  const ref = useRef<string | null>(null);
  const current = useCallback(() => {
    if (!ref.current) ref.current = api.newIdempotencyKey();
    return ref.current;
  }, []);
  const settle = useCallback((error?: unknown) => {
    if (error === undefined || error === null || !outcomeUnknown(error)) ref.current = null;
  }, []);
  return { current, settle };
}

const shopParts = (shopId: string, ...rest: unknown[]) => ['shop', shopId, ...rest];

// ----------------------------- §4 branch -----------------------------

export function useBranch(session: CommerceSession | null, shopId: string, enabled = true) {
  return useOpsQuery(session, shopParts(shopId, 'branch'), (s) => api.getBranch(s, shopId), enabled);
}

export type BranchChange =
  | { kind: 'profile'; body: api.BranchProfilePatch }
  | { kind: 'location'; body: api.BranchLocationPatch }
  | { kind: 'settings'; body: api.BranchSettingsPatch }
  | { kind: 'weekly'; weekly: api.WeeklyIntervalIn[] }
  | { kind: 'exception'; date: string; body: api.HoursExceptionIn }
  | { kind: 'exception-remove'; date: string };

/** Every branch write of §4; each touches only this shop's rows. */
export function useBranchChange(session: CommerceSession | null, shopId: string) {
  return useOpsMutation<api.BranchOut | void, BranchChange>(
    session,
    (s, c) => {
      switch (c.kind) {
        case 'profile': return api.updateBranchProfile(s, shopId, c.body);
        case 'location': return api.updateBranchLocation(s, shopId, c.body);
        case 'settings': return api.updateShopSettings(s, shopId, c.body);
        case 'weekly': return api.replaceWeeklyHours(s, shopId, c.weekly);
        case 'exception': return api.putHoursException(s, shopId, c.date, c.body);
        default: return api.deleteHoursException(s, shopId, c.date);
      }
    },
    () => [shopParts(shopId, 'branch'), ['public', shopId, 'hours']],
  );
}

export function usePublicHours(session: CommerceSession | null, shopId: string, enabled = true) {
  return useOpsQuery(session, ['public', shopId, 'hours'], (s) => api.getPublicHours(s, shopId), enabled);
}

// ----------------------------- §5 catalogue -----------------------------

export function useCatalogueCategories(session: CommerceSession | null, enabled = true) {
  return useOpsQuery(session, ['categories'], (s) => api.getCatalogueCategories(s), enabled);
}

export function useCatalogue(session: CommerceSession | null, shopId: string, status: api.CatalogueStatus | undefined, enabled = true) {
  return useOpsPages(session, shopParts(shopId, 'catalogue', 'list', status ?? 'all'),
    (s, cursor) => api.listCatalogue(s, shopId, { status, limit: PAGE, cursor }), enabled);
}

export function useCatalogueItem(session: CommerceSession | null, shopId: string, listingId: string | null) {
  return useOpsQuery(session, shopParts(shopId, 'catalogue', 'item', listingId),
    (s) => api.getCatalogueItem(s, shopId, need(listingId)), !!listingId);
}

export type CatalogueChange =
  | { kind: 'create'; body: api.CatalogueItemCreate }
  | { kind: 'update'; listingId: string; body: api.CatalogueItemPatch }
  | { kind: 'publish'; listingId: string; note?: string }
  | { kind: 'withdraw'; listingId: string; reason?: string }
  | { kind: 'variant-add'; listingId: string; body: api.VariantCreate }
  | { kind: 'variant-update'; listingId: string; variantId: string; body: api.VariantPatch }
  | { kind: 'variant-archive'; listingId: string; variantId: string };

export function useCatalogueChange(session: CommerceSession | null, shopId: string) {
  return useOpsMutation<api.CatalogueItem, CatalogueChange>(
    session,
    (s, c) => {
      switch (c.kind) {
        case 'create': return api.createCatalogueItem(s, shopId, c.body);
        case 'update': return api.updateCatalogueItem(s, shopId, c.listingId, c.body);
        case 'publish': return api.publishCatalogueItem(s, shopId, c.listingId, c.note);
        case 'withdraw': return api.withdrawCatalogueItem(s, shopId, c.listingId, c.reason);
        case 'variant-add': return api.addVariant(s, shopId, c.listingId, c.body);
        case 'variant-update': return api.updateVariant(s, shopId, c.listingId, c.variantId, c.body);
        default: return api.archiveVariant(s, shopId, c.listingId, c.variantId);
      }
    },
    // Stock and its ledger move with items and variants (opening balance, variant conversion).
    () => [shopParts(shopId, 'catalogue'), shopParts(shopId, 'inventory'), ['public', shopId, 'items']],
  );
}

export function usePublicItems(session: CommerceSession | null, shopId: string, category: string | undefined, enabled = true) {
  return useOpsPages(session, ['public', shopId, 'items', category ?? 'all'],
    (s, cursor) => api.listPublicItems(s, shopId, { category, limit: PAGE, cursor }), enabled);
}

// ----------------------------- §6 offers -----------------------------

export function useOffers(session: CommerceSession | null, shopId: string, state: api.OfferState | undefined, enabled = true) {
  return useOpsQuery(session, shopParts(shopId, 'offers', state ?? 'all'), (s) => api.listOffers(s, shopId, state), enabled);
}

export type OfferChange =
  | { kind: 'create'; body: api.OfferCreate }
  | { kind: 'update'; offerId: string; body: api.OfferPatch }
  | { kind: 'end'; offerId: string };

export function useOfferChange(session: CommerceSession | null, shopId: string) {
  return useOpsMutation<api.OfferOut, OfferChange>(
    session,
    (s, c) => (c.kind === 'create' ? api.createOffer(s, shopId, c.body)
      : c.kind === 'update' ? api.updateOffer(s, shopId, c.offerId, c.body)
        : api.endOffer(s, shopId, c.offerId)),
    () => [shopParts(shopId, 'offers'), ['public', shopId, 'items']],
  );
}

// ----------------------------- §7 inventory -----------------------------

export function useInventory(session: CommerceSession | null, shopId: string | null, low: boolean, enabled = true) {
  return useOpsPages(session, shopParts(shopId ?? '', 'inventory', 'stock', low),
    (s, cursor) => api.getInventory(s, need(shopId), { low, limit: 100, cursor }), enabled && !!shopId);
}

export function useLedger(session: CommerceSession | null, shopId: string, q: Omit<api.LedgerQuery, 'limit' | 'cursor'>, enabled = true) {
  return useOpsPages(session, shopParts(shopId, 'inventory', 'ledger', q.listing_id ?? '', q.variant_id ?? '', q.reason ?? ''),
    (s, cursor) => api.getLedger(s, shopId, { ...q, limit: PAGE, cursor }), enabled);
}

export function useAdjustInventory(session: CommerceSession | null, shopId: string) {
  return useOpsMutation<api.Idempotent<api.AdjustmentOut>, { body: api.AdjustmentIn; idempotencyKey: string }>(
    session,
    (s, v) => api.adjustInventory(s, shopId, v.body, v.idempotencyKey),
    () => [shopParts(shopId, 'inventory'), shopParts(shopId, 'catalogue')],
  );
}

export function useTransfers(session: CommerceSession | null, shopId: string, enabled = true) {
  return useOpsPages(session, shopParts(shopId, 'inventory', 'transfers'),
    (s, cursor) => api.listTransfers(s, shopId, { limit: PAGE, cursor }), enabled);
}

export function useCreateTransfer(session: CommerceSession | null, shopId: string) {
  return useOpsMutation<api.Idempotent<api.TransferOut>, { body: api.TransferIn; idempotencyKey: string }>(
    session,
    (s, v) => api.createTransfer(s, shopId, v.body, v.idempotencyKey),
    (v) => [shopParts(shopId, 'inventory'), shopParts(shopId, 'catalogue'),
      shopParts(v.body.to.shop_id, 'inventory'), shopParts(v.body.to.shop_id, 'catalogue')],
  );
}

// ----------------------------- §7.6 suppliers (business) -----------------------------

export function useSuppliers(session: CommerceSession | null, businessId: string, includeInactive: boolean, enabled = true) {
  return useOpsQuery(session, ['business', businessId, 'suppliers', 'list', includeInactive],
    (s) => api.listSuppliers(s, businessId, includeInactive), enabled);
}

export function useSupplier(session: CommerceSession | null, businessId: string, supplierId: string | null) {
  return useOpsQuery(session, ['business', businessId, 'suppliers', 'one', supplierId],
    (s) => api.getSupplier(s, businessId, need(supplierId)), !!supplierId);
}

export type SupplierChange =
  | { kind: 'create'; body: api.SupplierCreate }
  | { kind: 'update'; supplierId: string; body: api.SupplierPatch }
  | { kind: 'price'; supplierId: string; body: api.SupplierPriceIn }
  | { kind: 'price-remove'; supplierId: string; priceId: string };

export function useSupplierChange(session: CommerceSession | null, businessId: string) {
  return useOpsMutation<api.SupplierOut | void, SupplierChange>(
    session,
    (s, c) => {
      switch (c.kind) {
        case 'create': return api.createSupplier(s, businessId, c.body);
        case 'update': return api.updateSupplier(s, businessId, c.supplierId, c.body);
        case 'price': return api.putSupplierPrice(s, businessId, c.supplierId, c.body);
        default: return api.deleteSupplierPrice(s, businessId, c.supplierId, c.priceId);
      }
    },
    () => [['business', businessId, 'suppliers']],
  );
}

// ----------------------------- §8 baskets -----------------------------

export function useBasket(session: CommerceSession | null, shopId: string, enabled = true) {
  return useOpsQuery(session, ['me', 'basket', shopId], (s) => api.getBasket(s, shopId), enabled);
}

export function useMyBaskets(session: CommerceSession | null) {
  return useOpsQuery(session, ['me', 'baskets'], (s) => api.listMyBaskets(s));
}

export function useSetBasketItem(session: CommerceSession | null, shopId: string) {
  return useOpsMutation<api.BasketOut, api.BasketItemIn>(
    session,
    (s, body) => api.setBasketItem(s, shopId, body),
    () => [['me', 'basket', shopId], ['me', 'baskets']],
  );
}

export function useAbandonBasket(session: CommerceSession | null, shopId: string) {
  return useOpsMutation<void, void>(session, (s) => api.abandonBasket(s, shopId), () => [['me', 'basket', shopId], ['me', 'baskets']]);
}

export function useCheckout(session: CommerceSession | null, shopId: string) {
  return useOpsMutation<api.Idempotent<api.ShopOrder>, { body: api.CheckoutIn; idempotencyKey: string }>(
    session,
    (s, v) => api.checkoutBasket(s, shopId, v.body, v.idempotencyKey),
    // The basket is re-read whatever the answer: a refused checkout marks the lines that block it.
    () => [['me', 'basket', shopId], ['me', 'baskets'], ['me', 'orders'], ['public', shopId, 'items']],
  );
}

export function useShopBaskets(session: CommerceSession | null, shopId: string, enabled = true) {
  return useOpsQuery(session, shopParts(shopId, 'baskets'), (s) => api.listShopBaskets(s, shopId), enabled);
}

// ----------------------------- §9 shop orders -----------------------------

export function useMyShopOrders(session: CommerceSession | null, status: string | undefined) {
  return useOpsPages(session, ['me', 'orders', 'list', status ?? 'all'],
    (s, cursor) => api.listMyShopOrders(s, { status, limit: PAGE, cursor }));
}

export function useMyShopOrder(session: CommerceSession | null, orderId: string | null) {
  return useOpsQuery(session, ['me', 'orders', 'one', orderId], (s) => api.getMyShopOrder(s, need(orderId)), !!orderId);
}

export type MyOrderAction = { kind: 'cancel'; reason: string } | { kind: 'note'; note: string };

export function useMyShopOrderAction(session: CommerceSession | null, orderId: string) {
  return useOpsMutation<api.ShopOrder, MyOrderAction>(
    session,
    (s, a) => (a.kind === 'cancel' ? api.cancelMyShopOrder(s, orderId, a.reason) : api.addMyShopOrderNote(s, orderId, a.note)),
    () => [['me', 'orders']],
  );
}

export function useShopOrders(session: CommerceSession | null, shopId: string, status: string | undefined, enabled = true) {
  return useOpsPages(session, shopParts(shopId, 'orders', 'list', status ?? 'all'),
    (s, cursor) => api.listShopOrders(s, shopId, { status, limit: PAGE, cursor }), enabled);
}

export function useShopOrder(session: CommerceSession | null, shopId: string, orderId: string | null) {
  return useOpsQuery(session, shopParts(shopId, 'orders', 'one', orderId), (s) => api.getShopOrder(s, shopId, need(orderId)), !!orderId);
}

export type ShopOrderAction =
  | { kind: 'move'; to: string; note?: string }
  | { kind: 'cancel'; reason: string }
  | { kind: 'note'; note: string };

export function useShopOrderAction(session: CommerceSession | null, shopId: string, orderId: string) {
  return useOpsMutation<api.ShopOrder, ShopOrderAction>(
    session,
    (s, a) => (a.kind === 'move' ? api.moveShopOrder(s, shopId, orderId, a.to, a.note)
      : a.kind === 'cancel' ? api.cancelShopOrder(s, shopId, orderId, a.reason)
        : api.addShopOrderNote(s, shopId, orderId, a.note)),
    // A cancellation returns the stock: the ledger and balances are re-read too.
    () => [shopParts(shopId, 'orders'), shopParts(shopId, 'inventory'), shopParts(shopId, 'catalogue')],
  );
}
