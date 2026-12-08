// Fixtures for the shop-operations tests (M9 / WP-C9). Shapes follow docs/commerce/shop-operations.md; the
// API itself is mocked at the client boundary (shopOpsMock.ts). Rendering: governanceHarness.renderTeam.
import type { PermissionOutcome, PermissionsMineOut } from '../api/governance';
import {
  OPS_PERMISSION, ShopOpsError,
  type BasketLine, type BasketOut, type BranchOut, type CatalogueItem, type InventoryRow, type LedgerEntry, type OfferOut,
  type OpeningStatus, type PublicHoursOut, type PublicItem, type ShopOrder, type SupplierOut, type TransferOut, type VariantOut,
} from '../api/shopOperations';
import { BUSINESS, MANAGER, OWNER, POLICY, SHOP } from './governanceHarness';

export const SHOP_B = 'shop-2';
export const ITEM = 'item-1';
export const VARIANT = 'var-1';
export const ORDER = 'order-1';
export const CUSTOMER = 'user-customer';

/** What the backend answers when it refuses a WP-C9 request. */
export function opsRefusal(status: number, code: string, extra: Record<string, unknown> = {}, permission: string | null = null): ShopOpsError {
  return new ShopOpsError(status, code, permission, null, extra);
}

/** GET /shops/{id}/permissions/mine under the safe minimum: Owner and Manager are allowed every M9
 *  operation; a Staff member none of them (every duty-profile bundle is empty). `over` changes single keys. */
export function opsPermissions(
  role: 'owner' | 'manager' | 'staff' = 'owner',
  over: Record<string, PermissionOutcome> = {},
  shopId: string | null = SHOP,
): PermissionsMineOut {
  const permissions: Record<string, PermissionOutcome> = {};
  for (const key of Object.values(OPS_PERMISSION)) permissions[key] = role === 'staff' ? 'denied' : 'allowed';
  permissions['staff.membership.read_own'] = 'allowed';
  return {
    business_id: BUSINESS, shop_id: shopId, role, duty_profile: role === 'staff' ? 'cashier' : null,
    membership_id: role === 'owner' ? null : `m-${role}`, policy: POLICY, permissions: { ...permissions, ...over },
  };
}

export function openingStatus(over: Partial<OpeningStatus> = {}): OpeningStatus {
  return {
    state: 'open', open_now: true, next_change_at: '2026-12-07T15:00:00Z', next_change_local: '2026-12-07T18:00:00+03:00',
    evaluated_at: '2026-12-07T09:30:00Z', timezone: 'Africa/Nairobi', ...over,
  };
}

export function branch(over: Partial<BranchOut> = {}): BranchOut {
  return {
    shop_id: SHOP, business_id: BUSINESS, role: 'owner',
    profile: { name: 'Mama Mboga Kiambu', description: 'Fresh every morning', contact: '0700 000000', avatar_url: null,
      banner_url: null, category: null, handle: 'mama-mboga' },
    location: { floor: '1', unit: 'B4', shop_number: null, entrance: 'North gate', wayfinding: null,
      location_status: 'mapped', wsp_id: 'wsp:building:1', building_identity_status: 'linked' },
    settings: { timezone: 'Africa/Nairobi', collection_offered: true, delivery_offered: false, preparation_minutes: 20,
      updated_at: '2026-12-07T08:00:00Z' },
    hours: {
      weekly: [
        { weekday: 0, opens: '08:00', closes: '18:00', overnight: false },
        { weekday: 4, opens: '20:00', closes: '02:00', overnight: true },
      ],
      exceptions: [{ date: '2026-12-25', closed: true, opens: null, closes: null, note: 'Christmas' }],
    },
    status: openingStatus(),
    ...over,
  };
}

export function publicHours(over: Partial<PublicHoursOut> = {}): PublicHoursOut {
  return {
    shop_id: SHOP, timezone: 'Africa/Nairobi',
    weekly: [{ weekday: 0, opens: '08:00', closes: '18:00', overnight: false }],
    exceptions: [], status: openingStatus(),
    fulfilment: { collection_offered: true, delivery_offered: false, preparation_minutes: 20 },
    ...over,
  };
}

export function variant(over: Partial<VariantOut> = {}): VariantOut {
  return {
    id: VARIANT, name: 'M / Blue', attributes: { size: 'M', colour: 'Blue' }, sku: 'TS-M-BLU', price_cents: 120000,
    stock_qty: 4, is_active: true, position: 0, ...over,
  };
}

export function catalogueItem(over: Partial<CatalogueItem> = {}): CatalogueItem {
  return {
    id: ITEM, shop_id: SHOP, business_id: BUSINESS, title: 'T-shirt', description: 'Cotton', media_urls: [],
    item_kind: 'product', product_category: 'clothing', price_cents: 120000, currency: 'KES', pricing_mode: 'fixed',
    status: 'draft', is_public: false, has_variants: false, stock_qty: 9, low_stock_threshold: 2,
    is_out_of_stock: false, is_low_stock: false, variants: [],
    created_at: '2026-12-07T08:00:00Z',
    history: [{ event: 'created', from_status: null, to_status: 'draft', actor_user_uuid: OWNER, actor_role: 'owner', note: null,
      at: '2026-12-07T08:00:00Z' }],
    ...over,
  };
}

export function publicItem(over: Partial<PublicItem> = {}): PublicItem {
  return {
    id: ITEM, shop_id: SHOP, business_id: BUSINESS, title: 'T-shirt', description: 'Cotton', media_urls: [],
    item_kind: 'product', product_category: 'clothing', currency: 'KES', pricing_mode: 'fixed',
    price_cents: 120000, effective_price_cents: 108000,
    offer: { kind: 'offer', name: 'December 10%', percent_off: 10, amount_off_cents: null, ends_at: '2026-12-31T20:59:59Z' },
    in_stock: true, has_variants: false, variants: [],
    ...over,
  };
}

export function offer(over: Partial<OfferOut> = {}): OfferOut {
  return {
    id: 'offer-1', shop_id: SHOP, name: 'December 10%', kind: 'percent', percent_off: 10, amount_off_cents: null,
    scope: 'shop', listing_id: null, variant_id: null, starts_at: '2026-12-01T00:00:00Z', ends_at: '2026-12-31T20:59:59Z',
    state: 'active', created_by: OWNER, created_at: '2026-12-01T00:00:00Z', ended_by: null, ended_at: null,
    ...over,
  };
}

export function inventoryRow(over: Partial<InventoryRow> = {}): InventoryRow {
  return {
    listing_id: ITEM, variant_id: null, title: 'Sukuma', variant_name: null, sku: null, status: 'published',
    stock_qty: 12, low_stock_threshold: 5, is_out_of_stock: false, is_low_stock: false, ...over,
  };
}

export function ledgerEntry(over: Partial<LedgerEntry> = {}): LedgerEntry {
  return {
    id: 4812, shop_id: SHOP, listing_id: ITEM, variant_id: null, delta: -2, balance_after: 10, reason: 'damaged',
    actor_user_uuid: MANAGER, actor_kind: 'manager', reference_type: null, reference_id: null, note: 'crate fell',
    created_at: '2026-12-07T09:00:00Z', ...over,
  };
}

export function transfer(over: Partial<TransferOut> = {}): TransferOut {
  return {
    id: 'tr-1', business_id: BUSINESS, from_shop_id: SHOP, to_shop_id: SHOP_B,
    from: { listing_id: ITEM, variant_id: null }, to: { listing_id: 'item-2', variant_id: null },
    quantity: 5, actor_user_uuid: OWNER, actor_kind: 'owner', note: 'restock', created_at: '2026-12-07T10:00:00Z',
    entries: [
      ledgerEntry({ id: 1, shop_id: SHOP, delta: -5, balance_after: 7, reason: 'transfer_out', actor_user_uuid: OWNER,
        actor_kind: 'owner', reference_type: 'transfer', reference_id: 'tr-1', note: null }),
      ledgerEntry({ id: 2, shop_id: SHOP_B, listing_id: 'item-2', delta: 5, balance_after: 5, reason: 'transfer_in',
        actor_user_uuid: OWNER, actor_kind: 'owner', reference_type: 'transfer', reference_id: 'tr-1', note: null }),
    ],
    ...over,
  };
}

export function supplier(over: Partial<SupplierOut> = {}): SupplierOut {
  return {
    id: 'sup-1', business_id: BUSINESS, name: 'Fresh Farms Ltd', contact_name: 'W. Kamau', phone: '0711 111111',
    email: null, notes: 'delivers Tuesdays', is_active: true, created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-01T00:00:00Z', prices: null, ...over,
  };
}

export function basketLine(over: Partial<BasketLine> = {}): BasketLine {
  return {
    line_id: 'line-1', listing_id: ITEM, variant_id: null, title: 'T-shirt', variant_name: null, media_url: null,
    quantity: 2, list_price_cents: 120000, unit_price_cents: 108000,
    offer: { kind: 'offer', name: 'December 10%', percent_off: 10, amount_off_cents: null, ends_at: '2026-12-31T20:59:59Z' },
    line_total_cents: 216000, available: true, problem: null, assisted: false, ...over,
  };
}

export function basket(lines: BasketLine[] = [basketLine()], over: Partial<BasketOut> = {}): BasketOut {
  return {
    basket_id: lines.length ? 'basket-1' : null, shop_id: SHOP, status: lines.length ? 'active' : 'none', currency: 'KES',
    lines, line_count: lines.length, subtotal_cents: 240000, discount_cents: 24000, total_cents: 216000,
    fulfilment: { collection_offered: true, delivery_offered: false, preparation_minutes: 20 },
    updated_at: lines.length ? '2026-12-07T09:00:00Z' : null,
    ...over,
  };
}

/** A shop order; `view` picks what the backend adds or hides: the member view names the buyer and the
 *  acting member, the customer view shows the shop's people as "shop". */
export function shopOrder(over: Partial<ShopOrder> = {}, view: 'member' | 'customer' = 'member'): ShopOrder {
  return {
    id: ORDER, shop_id: SHOP, business_id: BUSINESS, shop_name: 'Mama Mboga Kiambu', fulfilment_method: 'collection',
    fulfilment_status: 'placed', currency: 'KES', subtotal_cents: 240000, discount_cents: 24000, total_cents: 216000,
    line_count: 1, customer_note: 'after 5 pm',
    lines: [{ line_id: 'ol-1', listing_id: ITEM, variant_id: VARIANT, title: 'T-shirt', variant_name: 'M / Blue', quantity: 2,
      list_price_cents: 120000, unit_price_cents: 108000, offer: { kind: 'offer', id: 'offer-1', name: 'December 10%' },
      discount_cents: 12000, line_total_cents: 216000 }],
    allowed_transitions: view === 'member' ? ['accepted', 'cancelled'] : ['cancelled'],
    cancellation: null,
    history: [{ seq: 0, event: 'placed', from_status: null, to_status: 'placed', actor_role: 'customer',
      actor_user_uuid: CUSTOMER, note: null, at: '2026-12-07T09:00:00Z' }],
    financial_state: 'none', created_at: '2026-12-07T09:00:00Z', updated_at: '2026-12-07T09:00:00Z',
    ...(view === 'member' ? { buyer_uuid: CUSTOMER, buyer_name: 'Amina' } : {}),
    ...over,
  };
}

/** One page of a cursor-paged list. */
export function page<K extends string, T>(field: K, rows: T[], nextCursor: string | null = null) {
  return { [field]: rows, next_cursor: nextCursor } as Record<K, T[]> & { next_cursor: string | null };
}
