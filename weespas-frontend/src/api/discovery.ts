// Commerce's public discovery contract `pe-commerce-discovery/1` (M11 / WP-C11) — PE's own shops and products.
// docs/commerce/public-discovery-contract.md is the contract; commerce/schemas/discovery.py its allow-list. Reads only:
// a card leads to the existing shop page (/trade/shops/:shopId — catalogue, basket, order), nothing here orders.
import { apiBase, commerceFetch, type CommerceSession } from './commerce';

export const DISCOVERY_FORMAT = 'pe-commerce-discovery/1';

// `available: false` (no average, no count): Commerce could not read the provenance that excludes development-generated
// reviews — ratings are unavailable, never "none".
export interface DiscoveryRating { average: number | null; count: number | null; available: boolean; basis: 'verified_purchase'; scope: 'seller' }
export interface DiscoveryCard {
  shop_id: string;
  business_id: string;
  trading_name: string | null;
  name: string;
  shop_category: string | null;
  description: string | null;
  media: { avatar_url: string | null; banner_url: string | null };
  location: { status: 'mapped' | 'unmapped'; lat: number | null; lng: number | null; basis: string };
  building: { wsp_id: string; floor: string | null; unit: string | null; shop_number: string | null; entrance: string | null; wayfinding: string | null } | null;
  neighbourhood: { slug: string; name: string } | null;
  rating: DiscoveryRating;
}
export interface DiscoveryProduct {
  id: string; shop_id: string; business_id: string; title: string; description: string | null; media_urls: string[];
  product_category: string | null; currency: string; pricing_mode: string; price_cents: number; effective_price_cents: number;
  in_stock: boolean; has_variants: boolean; shop: DiscoveryCard;
}
export interface ComparedShop extends DiscoveryCard {
  hours: { state: string; open_now: boolean; next_change_at: string | null };
  fulfilment: { collection_offered: boolean | null; delivery_offered: boolean | null };
  catalogue: { published_items: number; product_categories: string[]; price_range_cents: { min: number; max: number } | null; currency: string | null };
}
export interface ShopFilters { shop_category?: string; product_category?: string; neighbourhood?: string; q?: string }
export interface Neighbourhoods { neighbourhoods: { slug: string; name: string }[]; neighbourhood_basis: string; wards: { available: boolean; reason: string } }

export class DiscoveryError extends Error {
  constructor(readonly status: number, readonly code: string | null) {
    super(code ? `Discovery refused: ${code}` : `Discovery answered ${status}`);
    this.name = 'DiscoveryError';
  }
}

async function get<T>(session: CommerceSession, path: string, params: [string, string][] = []): Promise<T> {
  const q = new URLSearchParams(params).toString();
  const res = await commerceFetch(`${apiBase(session.commerce_url)}/discovery${path}${q ? `?${q}` : ''}`,
    { headers: { Authorization: `Bearer ${session.token}` } }, 'omit');
  const body = await res.json().catch(() => null) as { format?: string; detail?: { code?: string } } | null;
  if (!res.ok) throw new DiscoveryError(res.status, body?.detail?.code ?? null);
  if (!body || body.format !== DISCOVERY_FORMAT) throw new DiscoveryError(res.status, 'unexpected-document');
  return body as unknown as T;
}

const filters = (f: ShopFilters): [string, string][] =>
  (Object.entries(f) as [string, string | undefined][]).filter((e): e is [string, string] => !!e[1]);

export const discoveryApi = {
  neighbourhoods: (s: CommerceSession) => get<Neighbourhoods>(s, '/neighbourhoods'),
  shops: (s: CommerceSession, f: ShopFilters, cursor?: string) =>
    get<{ shops: DiscoveryCard[]; next_cursor: string | null }>(s, '/shops', [...filters(f), ['limit', '30'], ...(cursor ? [['cursor', cursor] as [string, string]] : [])]),
  products: (s: CommerceSession, f: ShopFilters, cursor?: string) =>
    get<{ products: DiscoveryProduct[]; next_cursor: string | null }>(s, '/products', [...filters(f), ['limit', '30'], ...(cursor ? [['cursor', cursor] as [string, string]] : [])]),
  compare: (s: CommerceSession, shopIds: string[]) =>
    get<{ shops: ComparedShop[] }>(s, `/compare/${encodeURIComponent(shopIds[0])}`, shopIds.slice(1).map((id) => ['with', id] as [string, string])),
};

export function ratingText(r: DiscoveryRating): string {
  if (r.available !== true) return 'Ratings unavailable';
  if (!r.count || r.average === null) return 'No verified ratings yet';
  return `${r.average.toFixed(1)} ★ · ${r.count} verified purchase${r.count === 1 ? '' : 's'}`;
}
