// Commerce core shop operations client (M9 / WP-C9) — branch profile / settings / hours, catalogue and
// variants, offers, the inventory ledger, suppliers, transfers, baskets, shop orders and fulfilment.
//
// Reference: docs/commerce/shop-operations.md (the HTTP contract, including its §12 changes of 2026-12-07;
// section numbers below are its). Same
// transport as api/governance.ts: the commerce-scoped bearer, cross-origin without the Weespas cookie, and
// commerceFetch's one renewal of a refused commerce token.
//
// AUTHORISATION IS THE SERVER'S. Nothing here decides a permission, a price, a stock level, an opening state
// or an order transition: every function sends what the person asked for and returns what Commerce answered.
// A refusal is a ShopOpsError carrying the status, the backend's code and whatever else it sent (the
// permission, the lines that block a checkout, the transitions it would accept) — never a bare string.
//
// MONEY is integer minor units (`*_cents`). A shop order is NOT money in M9 (`financial_state: "none"`).
import { apiBase, commerceFetch, type CommerceSession, type HeroMedia } from './commerce';
import { APPROVAL_HEADER, GovernanceApiError, type BusinessRole } from './governance';

// ----------------------------- errors -----------------------------

/** One entry of FastAPI's 422 `detail` list. */
export interface FieldError {
  /** e.g. "body.price_cents". */
  field: string;
  message: string;
}

/** A WP-C9 route refused the request. It IS a GovernanceApiError (same envelope, same handling: never
 *  retried, an authority refusal re-asks the introspection) and additionally keeps the rest of the answer. */
export class ShopOpsError extends GovernanceApiError {
  constructor(
    status: number,
    code: string,
    permission: string | null = null,
    approvalId: string | null = null,
    /** Everything else of `detail` (e.g. `reason`, `lines`, `from`, `to`, `allowed`). */
    readonly extra: Readonly<Record<string, unknown>> = {},
    /** 422 body / query validation: the fields FastAPI named. */
    readonly fieldErrors: readonly FieldError[] = [],
    /** A legacy string `detail` (e.g. the token-scope error), verbatim. */
    readonly text: string | null = null,
  ) {
    super(status, code, permission, approvalId);
    this.name = 'ShopOpsError';
  }

  /** `detail.reason` when the backend sent one (e.g. `business-wide-membership-required`, `price-required`). */
  get reason(): string | null {
    return typeof this.extra.reason === 'string' ? this.extra.reason : null;
  }
}

/** The lines a `409 basket-unavailable` / `insufficient-stock` checkout answer names (§8.5). */
export interface ProblemLine {
  line_id: string;
  listing_id: string;
  variant_id: string | null;
  problem: string;
}

export function problemLines(err: unknown): ProblemLine[] {
  if (!(err instanceof ShopOpsError) || !Array.isArray(err.extra.lines)) return [];
  return (err.extra.lines as unknown[]).filter(
    (l): l is ProblemLine => !!l && typeof l === 'object' && typeof (l as ProblemLine).problem === 'string',
  );
}

async function parseError(response: Response): Promise<ShopOpsError> {
  let detail: unknown;
  try {
    detail = ((await response.json()) as { detail?: unknown })?.detail;
  } catch {
    detail = undefined;
  }
  if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
    const { code, permission, approval_id: approvalId, ...extra } = detail as Record<string, unknown>;
    if (typeof code === 'string' && code) {
      return new ShopOpsError(
        response.status,
        code,
        typeof permission === 'string' ? permission : null,
        typeof approvalId === 'string' ? approvalId : null,
        extra,
      );
    }
  }
  if (Array.isArray(detail)) {
    const fields: FieldError[] = [];
    for (const entry of detail as unknown[]) {
      if (!entry || typeof entry !== 'object') continue;
      const { loc, msg } = entry as { loc?: unknown; msg?: unknown };
      fields.push({
        field: Array.isArray(loc) ? loc.map(String).join('.') : '',
        message: typeof msg === 'string' ? msg : 'not accepted',
      });
    }
    return new ShopOpsError(response.status, 'validation', null, null, {}, fields);
  }
  const text = typeof detail === 'string' && detail ? detail : null;
  if (response.status === 422) return new ShopOpsError(422, 'validation', null, null, {}, [], text);
  if (response.status === 503) return new ShopOpsError(503, 'unavailable', null, null, {}, [], text);
  return new ShopOpsError(response.status, 'unknown', null, null, {}, [], text);
}

// ----------------------------- transport -----------------------------

export const IDEMPOTENCY_HEADER = 'Idempotency-Key';

/** A fresh key for ONE user action (§1 "Idempotency": 1–128 chars). The caller keeps it for as long as the
 *  outcome of that action is unknown (a network fault, a 5xx) and sends it again on the retry. */
export function newIdempotencyKey(): string {
  const c = globalThis.crypto as Crypto | undefined;
  if (c && typeof c.randomUUID === 'function') return c.randomUUID();
  const bytes = new Uint8Array(16);
  if (c && typeof c.getRandomValues === 'function') c.getRandomValues(bytes);
  else for (let i = 0; i < bytes.length; i += 1) bytes[i] = Math.floor(Math.random() * 256);
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
}

export interface OpsRequestOptions {
  method?: 'GET' | 'POST' | 'PATCH' | 'PUT' | 'DELETE';
  body?: unknown;
  /** `undefined` / `null` / '' are left out. */
  query?: Record<string, string | number | boolean | null | undefined>;
  idempotencyKey?: string;
  approvalId?: string;
}

export interface OpsAnswer<T> {
  status: number;
  /** `undefined` for a 204. */
  data: T;
}

/** One request to a WP-C9 route; `path` is relative to `/api/v1`. Throws ShopOpsError on a refusal. */
export async function opsRequest<T>(
  session: CommerceSession,
  path: string,
  options: OpsRequestOptions = {},
): Promise<OpsAnswer<T>> {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(options.query ?? {})) {
    if (value !== undefined && value !== null && value !== '') params.set(key, String(value));
  }
  const qs = params.toString();
  const headers: Record<string, string> = { Authorization: `Bearer ${session.token}` };
  if (options.body !== undefined) headers['Content-Type'] = 'application/json';
  if (options.idempotencyKey) headers[IDEMPOTENCY_HEADER] = options.idempotencyKey;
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
  if (response.status === 204) return { status: 204, data: undefined as T };
  return { status: response.status, data: (await response.json()) as T };
}

async function ask<T>(session: CommerceSession, path: string, options?: OpsRequestOptions): Promise<T> {
  return (await opsRequest<T>(session, path, options)).data;
}

/** The answer of an `Idempotency-Key` route: `replayed` is true when the server returned the FIRST result
 *  of that key again (status 200 instead of 201) and changed nothing. */
export interface Idempotent<T> {
  result: T;
  replayed: boolean;
}

async function askOnce<T>(
  session: CommerceSession,
  path: string,
  body: unknown,
  idempotencyKey: string,
): Promise<Idempotent<T>> {
  const answer = await opsRequest<T>(session, path, { method: 'POST', body, idempotencyKey });
  return { result: answer.data, replayed: answer.status === 200 };
}

const enc = encodeURIComponent;
const shop = (shopId: string) => `/shops/${enc(shopId)}`;
const business = (businessId: string) => `/businesses/${enc(businessId)}`;

/** The permission each member route declares (§3) — what the screens look up in `…/permissions/mine`. */
export const OPS_PERMISSION = {
  storefrontRead: 'shop_profile.storefront.read',
  profileUpdate: 'shop_profile.profile.update',
  locationUpdate: 'shop_profile.location.update',
  settingsManage: 'shop_profile.settings.manage',
  hoursManage: 'shop_profile.hours.manage',
  listingCreate: 'catalogue.listing.create',
  listingUpdate: 'catalogue.listing.update',
  publish: 'catalogue.publish',
  variantManage: 'catalogue.variant.manage',
  discountManage: 'catalogue.discount.manage',
  stockRead: 'inventory.stock.read',
  stockAdjust: 'inventory.stock.adjust',
  transferManage: 'inventory.transfer.manage',
  supplierManage: 'inventory.supplier.manage',
  basketManage: 'sales.basket.manage',
  orderRead: 'sales.order.read',
  fulfilmentUpdate: 'sales.fulfilment.update',
  orderCancel: 'sales.order.cancel',
} as const;

export interface PageQuery {
  /** 1–100 (ledger: ≤ 200); default 20. */
  limit?: number;
  cursor?: string | null;
}

// ----------------------------- §4 branch profile, settings, hours -----------------------------

export interface WeeklyInterval {
  /** 0 = Monday … 6 = Sunday. */
  weekday: number;
  /** HH:MM, the shop's timezone. */
  opens: string;
  closes: string;
  /** Set by the server: the interval ends at `closes` on the NEXT day. */
  overnight: boolean;
}

export interface WeeklyIntervalIn {
  weekday: number;
  opens: string;
  closes: string;
}

export interface HoursException {
  /** YYYY-MM-DD, a local date of the shop. */
  date: string;
  closed: boolean;
  opens: string | null;
  closes: string | null;
  note: string | null;
}

export type HoursExceptionIn =
  | { closed: true; note?: string | null }
  | { closed: false; opens: string | null; closes: string | null; note?: string | null };

/** "Open now" as the SERVER evaluated it (§4.7). `unknown`: no schedule configured — not "closed". */
export interface OpeningStatus {
  state: 'open' | 'closed' | 'unknown';
  open_now: boolean | null;
  next_change_at: string | null;
  /** The same instant in the shop's timezone, with its offset. */
  next_change_local: string | null;
  evaluated_at: string;
  timezone: string;
}

export interface FulfilmentOffer {
  collection_offered: boolean;
  delivery_offered: boolean;
  preparation_minutes: number | null;
}

export interface BranchProfile {
  name: string;
  description: string | null;
  contact: string | null;
  avatar_url: string | null;
  banner_url: string | null;
  /** Storefront hero slides, in order (≤ 6). Optional: an older service omits it (read via heroMediaOf ⇒ []). */
  hero_media?: HeroMedia[];
  category: string | null;
  handle: string | null;
}

export interface BranchLocation {
  floor: string | null;
  unit: string | null;
  shop_number: string | null;
  entrance: string | null;
  wayfinding: string | null;
  location_status: string;
  /** Read-only here: the building is the twin's. */
  wsp_id: string | null;
  building_identity_status: string | null;
}

export interface BranchSettings extends FulfilmentOffer {
  timezone: string;
  updated_at: string | null;
}

/** The branch as its members see it (§4.1). */
export interface BranchOut {
  shop_id: string;
  business_id: string;
  role: BusinessRole;
  profile: BranchProfile;
  location: BranchLocation;
  settings: BranchSettings;
  hours: { weekly: WeeklyInterval[]; exceptions: HoursException[] };
  status: OpeningStatus;
}

export type BranchProfilePatch = Partial<Omit<BranchProfile, 'handle' | 'name' | 'hero_media'>> & {
  name?: string;
  /** The whole slide list, replaced in the order sent; [] clears. */
  hero_media?: HeroMedia[];
};
export type BranchLocationPatch = Partial<Pick<BranchLocation, 'floor' | 'unit' | 'shop_number' | 'entrance' | 'wayfinding'>>;
export interface BranchSettingsPatch {
  timezone?: string;
  collection_offered?: boolean;
  delivery_offered?: boolean;
  preparation_minutes?: number | null;
}

/** Public opening hours (§4.7) — any signed-in person. */
export interface PublicHoursOut {
  shop_id: string;
  timezone: string;
  weekly: WeeklyInterval[];
  exceptions: HoursException[];
  status: OpeningStatus;
  fulfilment: FulfilmentOffer;
}

export function getBranch(session: CommerceSession, shopId: string): Promise<BranchOut> {
  return ask<BranchOut>(session, `${shop(shopId)}/branch`);
}

export function updateBranchProfile(session: CommerceSession, shopId: string, body: BranchProfilePatch): Promise<BranchOut> {
  return ask<BranchOut>(session, `${shop(shopId)}/branch/profile`, { method: 'PATCH', body });
}

export function updateBranchLocation(session: CommerceSession, shopId: string, body: BranchLocationPatch): Promise<BranchOut> {
  return ask<BranchOut>(session, `${shop(shopId)}/branch/location`, { method: 'PATCH', body });
}

export function updateShopSettings(session: CommerceSession, shopId: string, body: BranchSettingsPatch): Promise<BranchOut> {
  return ask<BranchOut>(session, `${shop(shopId)}/settings`, { method: 'PATCH', body });
}

/** Replace the weekly schedule; `[]` removes it. */
export function replaceWeeklyHours(session: CommerceSession, shopId: string, weekly: WeeklyIntervalIn[]): Promise<BranchOut> {
  return ask<BranchOut>(session, `${shop(shopId)}/hours`, { method: 'PUT', body: { weekly } });
}

export function putHoursException(
  session: CommerceSession,
  shopId: string,
  onDate: string,
  body: HoursExceptionIn,
): Promise<BranchOut> {
  return ask<BranchOut>(session, `${shop(shopId)}/hours/exceptions/${enc(onDate)}`, { method: 'PUT', body });
}

export function deleteHoursException(session: CommerceSession, shopId: string, onDate: string): Promise<void> {
  return ask<void>(session, `${shop(shopId)}/hours/exceptions/${enc(onDate)}`, { method: 'DELETE' });
}

export function getPublicHours(session: CommerceSession, shopId: string, at?: string): Promise<PublicHoursOut> {
  return ask<PublicHoursOut>(session, `${shop(shopId)}/hours`, { query: { at } });
}

// ----------------------------- §5 catalogue, variants, publishing -----------------------------

export type ItemKind = 'product' | 'service';
export type CatalogueStatus = 'draft' | 'published' | 'withdrawn' | 'removed';
export const CATALOGUE_STATUSES: readonly CatalogueStatus[] = ['draft', 'published', 'withdrawn', 'removed'];

export interface ProductCategory {
  slug: string;
  name: string;
  kind: ItemKind;
}

export interface VariantOut {
  id: string;
  name: string;
  attributes: Record<string, string>;
  sku: string | null;
  price_cents: number;
  stock_qty: number;
  is_active: boolean;
  position: number;
}

export interface CatalogueEvent {
  event: string;
  from_status: string | null;
  to_status: string | null;
  actor_user_uuid: string | null;
  actor_role: string | null;
  note: string | null;
  at: string;
}

/** The item, private seller-console shape (§5.2). */
export interface CatalogueItem {
  id: string;
  shop_id: string;
  business_id: string;
  title: string;
  description: string | null;
  media_urls: string[];
  item_kind: ItemKind;
  product_category: string | null;
  price_cents: number;
  currency: string;
  pricing_mode: 'fixed' | 'bargain';
  status: CatalogueStatus;
  is_public: boolean;
  has_variants: boolean;
  stock_qty: number;
  low_stock_threshold: number;
  is_out_of_stock: boolean;
  is_low_stock: boolean;
  variants: VariantOut[];
  /** The item carries no `updated_at` (contract §12 #1): `created_at` and `history[].at` are its timestamps. */
  created_at: string;
  /** Filled on single reads and write answers; null in lists. */
  history: CatalogueEvent[] | null;
}

export interface CataloguePage {
  items: CatalogueItem[];
  next_cursor: string | null;
}

export interface CatalogueItemCreate {
  title: string;
  description?: string | null;
  media_urls?: string[];
  item_kind?: ItemKind;
  product_category?: string | null;
  price_cents: number;
  currency?: string;
  pricing_mode?: 'fixed' | 'bargain';
  stock_qty?: number;
  low_stock_threshold?: number;
}

export interface CatalogueItemPatch {
  title?: string;
  description?: string | null;
  media_urls?: string[];
  item_kind?: ItemKind;
  product_category?: string | null;
  price_cents?: number;
  pricing_mode?: 'fixed' | 'bargain';
  low_stock_threshold?: number;
}

export interface VariantCreate {
  name: string;
  attributes?: Record<string, string>;
  sku?: string | null;
  price_cents: number;
  stock_qty?: number;
}

export interface VariantPatch {
  name?: string;
  attributes?: Record<string, string>;
  sku?: string | null;
  price_cents?: number;
  position?: number;
}

/** The public terms of the reduction applied to a price (§5.8 / §6) — never its authorship. */
export interface PublicOffer {
  kind: 'offer' | 'flash_sale';
  /** null for a flash sale (it has no name of its own). */
  name: string | null;
  percent_off: number | null;
  amount_off_cents: number | null;
  ends_at: string | null;
}

export interface PublicVariant {
  id: string;
  name: string;
  attributes: Record<string, string>;
  price_cents: number;
  effective_price_cents: number;
  offer: PublicOffer | null;
  in_stock: boolean;
}

/** A published item as any signed-in person sees it (§5.8). No quantity, threshold, SKU or supplier. */
export interface PublicItem {
  id: string;
  shop_id: string;
  business_id: string;
  title: string;
  description: string | null;
  media_urls: string[];
  item_kind: ItemKind;
  product_category: string | null;
  currency: string;
  pricing_mode: 'fixed' | 'bargain';
  price_cents: number;
  effective_price_cents: number;
  offer: PublicOffer | null;
  in_stock: boolean;
  has_variants: boolean;
  variants: PublicVariant[];
}

export interface PublicItemsPage {
  shop_id: string;
  items: PublicItem[];
  next_cursor: string | null;
}

export function getCatalogueCategories(session: CommerceSession): Promise<{ categories: ProductCategory[] }> {
  return ask<{ categories: ProductCategory[] }>(session, '/catalogue/categories');
}

export function listCatalogue(
  session: CommerceSession,
  shopId: string,
  q: PageQuery & { status?: CatalogueStatus } = {},
): Promise<CataloguePage> {
  return ask<CataloguePage>(session, `${shop(shopId)}/catalogue`, {
    query: { status: q.status, limit: q.limit, cursor: q.cursor },
  });
}

/** Creates a DRAFT (in no public response until published). */
export function createCatalogueItem(session: CommerceSession, shopId: string, body: CatalogueItemCreate): Promise<CatalogueItem> {
  return ask<CatalogueItem>(session, `${shop(shopId)}/catalogue/items`, { method: 'POST', body });
}

export function getCatalogueItem(session: CommerceSession, shopId: string, listingId: string): Promise<CatalogueItem> {
  return ask<CatalogueItem>(session, `${shop(shopId)}/catalogue/items/${enc(listingId)}`);
}

export function updateCatalogueItem(
  session: CommerceSession,
  shopId: string,
  listingId: string,
  body: CatalogueItemPatch,
): Promise<CatalogueItem> {
  return ask<CatalogueItem>(session, `${shop(shopId)}/catalogue/items/${enc(listingId)}`, { method: 'PATCH', body });
}

export function publishCatalogueItem(
  session: CommerceSession,
  shopId: string,
  listingId: string,
  note?: string,
): Promise<CatalogueItem> {
  return ask<CatalogueItem>(session, `${shop(shopId)}/catalogue/items/${enc(listingId)}/publish`, {
    method: 'POST',
    body: note ? { note } : {},
  });
}

export function withdrawCatalogueItem(
  session: CommerceSession,
  shopId: string,
  listingId: string,
  reason?: string,
): Promise<CatalogueItem> {
  return ask<CatalogueItem>(session, `${shop(shopId)}/catalogue/items/${enc(listingId)}/withdraw`, {
    method: 'POST',
    body: reason ? { reason } : {},
  });
}

export function addVariant(
  session: CommerceSession,
  shopId: string,
  listingId: string,
  body: VariantCreate,
): Promise<CatalogueItem> {
  return ask<CatalogueItem>(session, `${shop(shopId)}/catalogue/items/${enc(listingId)}/variants`, { method: 'POST', body });
}

export function updateVariant(
  session: CommerceSession,
  shopId: string,
  listingId: string,
  variantId: string,
  body: VariantPatch,
): Promise<CatalogueItem> {
  return ask<CatalogueItem>(session, `${shop(shopId)}/catalogue/items/${enc(listingId)}/variants/${enc(variantId)}`, {
    method: 'PATCH',
    body,
  });
}

/** Archives the variant (`is_active: false`); refused while it holds stock. */
export function archiveVariant(
  session: CommerceSession,
  shopId: string,
  listingId: string,
  variantId: string,
): Promise<CatalogueItem> {
  return ask<CatalogueItem>(session, `${shop(shopId)}/catalogue/items/${enc(listingId)}/variants/${enc(variantId)}`, {
    method: 'DELETE',
  });
}

export function listPublicItems(
  session: CommerceSession,
  shopId: string,
  q: PageQuery & { category?: string } = {},
): Promise<PublicItemsPage> {
  return ask<PublicItemsPage>(session, `${shop(shopId)}/items`, {
    query: { category: q.category, limit: q.limit, cursor: q.cursor },
  });
}

export function getPublicItem(session: CommerceSession, listingId: string): Promise<PublicItem> {
  return ask<PublicItem>(session, `/catalogue/items/${enc(listingId)}`);
}

// ----------------------------- §6 offers -----------------------------

export type OfferKind = 'percent' | 'amount';
export type OfferState = 'scheduled' | 'active' | 'expired' | 'ended';
export const OFFER_STATES: readonly OfferState[] = ['scheduled', 'active', 'expired', 'ended'];

export interface OfferOut {
  id: string;
  shop_id: string;
  name: string;
  kind: OfferKind;
  percent_off: number | null;
  amount_off_cents: number | null;
  scope: string;
  listing_id: string | null;
  variant_id: string | null;
  starts_at: string;
  ends_at: string;
  state: OfferState;
  created_by: string | null;
  created_at: string;
  ended_by: string | null;
  ended_at: string | null;
}

export interface OfferCreate {
  name: string;
  kind: OfferKind;
  percent_off?: number;
  amount_off_cents?: number;
  listing_id?: string;
  variant_id?: string;
  starts_at?: string;
  ends_at: string;
}

/** Only the name and the window: the value and scope of an offer are immutable. */
export interface OfferPatch {
  name?: string;
  starts_at?: string;
  ends_at?: string;
}

export function listOffers(session: CommerceSession, shopId: string, state?: OfferState): Promise<{ offers: OfferOut[] }> {
  return ask<{ offers: OfferOut[] }>(session, `${shop(shopId)}/offers`, { query: { state } });
}

export function createOffer(session: CommerceSession, shopId: string, body: OfferCreate): Promise<OfferOut> {
  return ask<OfferOut>(session, `${shop(shopId)}/offers`, { method: 'POST', body });
}

export function updateOffer(session: CommerceSession, shopId: string, offerId: string, body: OfferPatch): Promise<OfferOut> {
  return ask<OfferOut>(session, `${shop(shopId)}/offers/${enc(offerId)}`, { method: 'PATCH', body });
}

export function endOffer(session: CommerceSession, shopId: string, offerId: string): Promise<OfferOut> {
  return ask<OfferOut>(session, `${shop(shopId)}/offers/${enc(offerId)}/end`, { method: 'POST', body: {} });
}

// ----------------------------- §7 inventory, transfers, suppliers -----------------------------

/** One stock-holding unit: an item without variants, or one active variant (§7.2). */
export interface InventoryRow {
  listing_id: string;
  variant_id: string | null;
  title: string;
  variant_name: string | null;
  sku: string | null;
  status: CatalogueStatus;
  stock_qty: number;
  low_stock_threshold: number;
  is_out_of_stock: boolean;
  is_low_stock: boolean;
}

export interface InventoryPage {
  shop_id: string;
  items: InventoryRow[];
  next_cursor: string | null;
}

export type ActorKind = 'owner' | 'manager' | 'staff' | 'customer' | 'system' | 'migration';

export interface LedgerEntry {
  id: number;
  shop_id: string;
  listing_id: string;
  variant_id: string | null;
  delta: number;
  balance_after: number;
  reason: string;
  actor_user_uuid: string | null;
  actor_kind: ActorKind | string;
  reference_type: string | null;
  reference_id: string | null;
  note: string | null;
  created_at: string;
}

export interface LedgerPage {
  entries: LedgerEntry[];
  next_cursor: string | null;
}

/** The reasons an adjustment may carry (§7.4); every other ledger reason is written by the server. */
export const ADJUSTMENT_REASONS = [
  'received', 'returned_to_supplier', 'damaged', 'lost', 'found', 'correction', 'stock_take',
] as const;
export type AdjustmentReason = (typeof ADJUSTMENT_REASONS)[number];

/** Exactly one of `delta` (non-zero) or `set_to` (≥ 0; only with `stock_take` / `correction`). */
export interface AdjustmentIn {
  listing_id: string;
  variant_id?: string | null;
  delta?: number;
  set_to?: number;
  reason: AdjustmentReason;
  note?: string;
  supplier_id?: string;
}

export interface AdjustmentOut {
  entry: LedgerEntry;
  stock_qty: number;
  item: InventoryRow;
}

export interface StockUnitRef {
  listing_id: string;
  variant_id: string | null;
}

export interface TransferIn {
  from: StockUnitRef;
  to: StockUnitRef & { shop_id: string };
  quantity: number;
  note?: string;
}

export interface TransferOut {
  id: string;
  business_id: string;
  from_shop_id: string;
  to_shop_id: string;
  from: StockUnitRef;
  to: StockUnitRef;
  quantity: number;
  actor_user_uuid: string | null;
  actor_kind: ActorKind | string;
  note: string | null;
  created_at: string;
  /** The ledger rows of the shops the caller may read: `transfer_out` and `transfer_in`. */
  entries: LedgerEntry[];
}

export interface TransfersPage {
  transfers: TransferOut[];
  next_cursor: string | null;
}

export function getInventory(
  session: CommerceSession,
  shopId: string,
  q: PageQuery & { low?: boolean } = {},
): Promise<InventoryPage> {
  return ask<InventoryPage>(session, `${shop(shopId)}/inventory`, {
    query: { low: q.low ? true : undefined, limit: q.limit, cursor: q.cursor },
  });
}

export interface LedgerQuery extends PageQuery {
  listing_id?: string;
  variant_id?: string;
  reason?: string;
}

export function getLedger(session: CommerceSession, shopId: string, q: LedgerQuery = {}): Promise<LedgerPage> {
  return ask<LedgerPage>(session, `${shop(shopId)}/inventory/ledger`, {
    query: { listing_id: q.listing_id, variant_id: q.variant_id, reason: q.reason, limit: q.limit, cursor: q.cursor },
  });
}

/** `Idempotency-Key` required: the same key returns the first result and writes nothing. */
export function adjustInventory(
  session: CommerceSession,
  shopId: string,
  body: AdjustmentIn,
  idempotencyKey: string,
): Promise<Idempotent<AdjustmentOut>> {
  return askOnce<AdjustmentOut>(session, `${shop(shopId)}/inventory/adjustments`, body, idempotencyKey);
}

export function listTransfers(session: CommerceSession, shopId: string, q: PageQuery = {}): Promise<TransfersPage> {
  return ask<TransfersPage>(session, `${shop(shopId)}/inventory/transfers`, { query: { limit: q.limit, cursor: q.cursor } });
}

/** `shopId` is the SOURCE branch. `Idempotency-Key` required. */
export function createTransfer(
  session: CommerceSession,
  shopId: string,
  body: TransferIn,
  idempotencyKey: string,
): Promise<Idempotent<TransferOut>> {
  return askOnce<TransferOut>(session, `${shop(shopId)}/inventory/transfers`, body, idempotencyKey);
}

export interface SupplierPrice {
  id: string;
  listing_id: string;
  variant_id: string | null;
  cost_cents: number;
  currency: string;
  note: string | null;
  updated_at: string;
}

/** A supplier of a BUSINESS — private: never in a public or customer response (§7.6). */
export interface SupplierOut {
  id: string;
  business_id: string;
  name: string;
  contact_name: string | null;
  phone: string | null;
  email: string | null;
  notes: string | null;
  is_active: boolean;
  created_at: string;
  updated_at: string;
  /** null in the list. */
  prices: SupplierPrice[] | null;
}

export interface SupplierCreate {
  name: string;
  contact_name?: string | null;
  phone?: string | null;
  email?: string | null;
  notes?: string | null;
}

export type SupplierPatch = Partial<SupplierCreate> & { is_active?: boolean };

export interface SupplierPriceIn {
  listing_id: string;
  variant_id?: string | null;
  cost_cents: number;
  currency?: string;
  note?: string | null;
}

export function listSuppliers(
  session: CommerceSession,
  businessId: string,
  includeInactive = false,
): Promise<{ suppliers: SupplierOut[] }> {
  return ask<{ suppliers: SupplierOut[] }>(session, `${business(businessId)}/suppliers`, {
    query: { include_inactive: includeInactive ? true : undefined },
  });
}

export function createSupplier(session: CommerceSession, businessId: string, body: SupplierCreate): Promise<SupplierOut> {
  return ask<SupplierOut>(session, `${business(businessId)}/suppliers`, { method: 'POST', body });
}

export function getSupplier(session: CommerceSession, businessId: string, supplierId: string): Promise<SupplierOut> {
  return ask<SupplierOut>(session, `${business(businessId)}/suppliers/${enc(supplierId)}`);
}

export function updateSupplier(
  session: CommerceSession,
  businessId: string,
  supplierId: string,
  body: SupplierPatch,
): Promise<SupplierOut> {
  return ask<SupplierOut>(session, `${business(businessId)}/suppliers/${enc(supplierId)}`, { method: 'PATCH', body });
}

export function putSupplierPrice(
  session: CommerceSession,
  businessId: string,
  supplierId: string,
  body: SupplierPriceIn,
): Promise<SupplierOut> {
  return ask<SupplierOut>(session, `${business(businessId)}/suppliers/${enc(supplierId)}/prices`, { method: 'PUT', body });
}

export function deleteSupplierPrice(
  session: CommerceSession,
  businessId: string,
  supplierId: string,
  priceId: string,
): Promise<void> {
  return ask<void>(session, `${business(businessId)}/suppliers/${enc(supplierId)}/prices/${enc(priceId)}`, {
    method: 'DELETE',
  });
}

// ----------------------------- §8 baskets -----------------------------

export interface BasketLine {
  line_id: string;
  listing_id: string;
  variant_id: string | null;
  title: string;
  variant_name: string | null;
  media_url: string | null;
  quantity: number;
  list_price_cents: number;
  unit_price_cents: number;
  offer: PublicOffer | null;
  line_total_cents: number;
  available: boolean;
  /** null | "unavailable" | "insufficient-stock" (the number in stock is not disclosed). */
  problem: string | null;
  /** The line was last set by a shop member. */
  assisted: boolean;
}

/** Every price and total here was computed by the server at the moment of the answer. */
export interface BasketOut {
  /** null with `status: "none"` when the caller has no active basket in the shop. */
  basket_id: string | null;
  shop_id: string;
  status: string;
  currency: string;
  lines: BasketLine[];
  line_count: number;
  subtotal_cents: number;
  discount_cents: number;
  total_cents: number;
  fulfilment: FulfilmentOffer;
  updated_at: string | null;
  /** Member view only (§8.6). */
  customer_name?: string | null;
}

export interface BasketItemIn {
  listing_id: string;
  variant_id: string | null;
  /** 0 removes the line; otherwise the line's quantity is REPLACED (1–999). */
  quantity: number;
}

export type FulfilmentMethod = 'collection' | 'delivery';

export interface CheckoutIn {
  fulfilment_method: FulfilmentMethod;
  customer_note?: string;
}

export function getBasket(session: CommerceSession, shopId: string): Promise<BasketOut> {
  return ask<BasketOut>(session, `${shop(shopId)}/basket`);
}

export function listMyBaskets(session: CommerceSession): Promise<{ baskets: BasketOut[] }> {
  return ask<{ baskets: BasketOut[] }>(session, '/me/baskets');
}

export function setBasketItem(session: CommerceSession, shopId: string, body: BasketItemIn): Promise<BasketOut> {
  return ask<BasketOut>(session, `${shop(shopId)}/basket/items`, { method: 'PUT', body });
}

export function abandonBasket(session: CommerceSession, shopId: string): Promise<void> {
  return ask<void>(session, `${shop(shopId)}/basket`, { method: 'DELETE' });
}

/** Basket → ONE shop order. `Idempotency-Key` required: a replay returns the same order. No client total. */
export function checkoutBasket(
  session: CommerceSession,
  shopId: string,
  body: CheckoutIn,
  idempotencyKey: string,
): Promise<Idempotent<ShopOrder>> {
  return askOnce<ShopOrder>(session, `${shop(shopId)}/basket/checkout`, body, idempotencyKey);
}

export function listShopBaskets(session: CommerceSession, shopId: string): Promise<{ baskets: BasketOut[] }> {
  return ask<{ baskets: BasketOut[] }>(session, `${shop(shopId)}/baskets`);
}

export function getShopBasket(session: CommerceSession, shopId: string, basketId: string): Promise<BasketOut> {
  return ask<BasketOut>(session, `${shop(shopId)}/baskets/${enc(basketId)}`);
}

/** Assisted basket: a member sets a line of a customer's basket (never checks it out). */
export function setShopBasketItem(
  session: CommerceSession,
  shopId: string,
  basketId: string,
  body: BasketItemIn,
): Promise<BasketOut> {
  return ask<BasketOut>(session, `${shop(shopId)}/baskets/${enc(basketId)}/items`, { method: 'PUT', body });
}

// ----------------------------- §9 shop orders and fulfilment -----------------------------

export type FulfilmentStatus =
  | 'placed' | 'accepted' | 'prepared' | 'ready' | 'collected' | 'dispatched' | 'delivered' | 'cancelled';
export const FULFILMENT_STATUSES: readonly FulfilmentStatus[] = [
  'placed', 'accepted', 'prepared', 'ready', 'collected', 'dispatched', 'delivered', 'cancelled',
];

export interface ShopOrderLine {
  line_id: string;
  listing_id: string;
  variant_id: string | null;
  title: string;
  variant_name: string | null;
  quantity: number;
  list_price_cents: number;
  unit_price_cents: number;
  offer: { kind: string; id: string | null; name: string | null } | null;
  /** Per unit. */
  discount_cents: number;
  line_total_cents: number;
}

export interface ShopOrderEvent {
  seq: number;
  event: string;
  from_status: string | null;
  to_status: string | null;
  /** "shop" (and a null person) in the customer view: staff identities are not shown to customers. */
  actor_role: string;
  actor_user_uuid: string | null;
  note: string | null;
  at: string;
}

export interface ShopOrderCancellation {
  reason: string;
  by_role: string;
  by_user_uuid: string | null;
  at: string;
}

/** A shop order (§9.1): a FULFILMENT record. `financial_state` is "none" in M9 — no payment, receipt or
 *  settlement exists for it, and `delivered` / `collected` do not mean paid. */
export interface ShopOrder {
  id: string;
  shop_id: string;
  business_id: string;
  shop_name: string;
  fulfilment_method: FulfilmentMethod;
  fulfilment_status: FulfilmentStatus | string;
  currency: string;
  subtotal_cents: number;
  discount_cents: number;
  total_cents: number;
  line_count: number;
  customer_note: string | null;
  /** null in lists. */
  lines: ShopOrderLine[] | null;
  /** What the VIEWER may do next, as the server says. */
  allowed_transitions: string[];
  cancellation: ShopOrderCancellation | null;
  /** null in lists. */
  history: ShopOrderEvent[] | null;
  financial_state: string;
  created_at: string;
  updated_at: string;
  /** Member view only. */
  buyer_uuid?: string | null;
  buyer_name?: string | null;
}

export interface ShopOrdersPage {
  items: ShopOrder[];
  next_cursor: string | null;
}

export type OrdersQuery = PageQuery & { status?: string };

/** Shortest / longest cancellation reason the backend accepts, after trimming (§9.4). */
export const CANCEL_REASON_MIN = 3;
export const CANCEL_REASON_MAX = 300;
export const ORDER_NOTE_MAX = 500;
/** Longest note sent with a fulfilment move (§9.3). */
export const FULFILMENT_NOTE_MAX = 300;

export function listMyShopOrders(session: CommerceSession, q: OrdersQuery = {}): Promise<ShopOrdersPage> {
  return ask<ShopOrdersPage>(session, '/me/shop-orders', { query: { status: q.status, limit: q.limit, cursor: q.cursor } });
}

export function getMyShopOrder(session: CommerceSession, orderId: string): Promise<ShopOrder> {
  return ask<ShopOrder>(session, `/me/shop-orders/${enc(orderId)}`);
}

export function cancelMyShopOrder(session: CommerceSession, orderId: string, reason: string): Promise<ShopOrder> {
  return ask<ShopOrder>(session, `/me/shop-orders/${enc(orderId)}/cancel`, { method: 'POST', body: { reason } });
}

export function addMyShopOrderNote(session: CommerceSession, orderId: string, note: string): Promise<ShopOrder> {
  return ask<ShopOrder>(session, `/me/shop-orders/${enc(orderId)}/notes`, { method: 'POST', body: { note } });
}

export function listShopOrders(session: CommerceSession, shopId: string, q: OrdersQuery = {}): Promise<ShopOrdersPage> {
  return ask<ShopOrdersPage>(session, `${shop(shopId)}/shop-orders`, {
    query: { status: q.status, limit: q.limit, cursor: q.cursor },
  });
}

export function getShopOrder(session: CommerceSession, shopId: string, orderId: string): Promise<ShopOrder> {
  return ask<ShopOrder>(session, `${shop(shopId)}/shop-orders/${enc(orderId)}`);
}

/** Ask for a fulfilment move; the server checks it against its machine (409 `invalid-transition`). */
export function moveShopOrder(
  session: CommerceSession,
  shopId: string,
  orderId: string,
  to: string,
  note?: string,
): Promise<ShopOrder> {
  return ask<ShopOrder>(session, `${shop(shopId)}/shop-orders/${enc(orderId)}/fulfilment`, {
    method: 'POST',
    body: note ? { to, note } : { to },
  });
}

/** Cancellation by the shop — the reason is mandatory. */
export function cancelShopOrder(session: CommerceSession, shopId: string, orderId: string, reason: string): Promise<ShopOrder> {
  return ask<ShopOrder>(session, `${shop(shopId)}/shop-orders/${enc(orderId)}/cancel`, { method: 'POST', body: { reason } });
}

export function addShopOrderNote(session: CommerceSession, shopId: string, orderId: string, note: string): Promise<ShopOrder> {
  return ask<ShopOrder>(session, `${shop(shopId)}/shop-orders/${enc(orderId)}/notes`, { method: 'POST', body: { note } });
}
