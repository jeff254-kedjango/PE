/**
 * PE's own shops in the Twin City — the client side of Commerce's public discovery contract `pe-commerce-discovery/1`
 * (M11 / WP-C11; docs/commerce/public-discovery-contract.md). Asked through Weespas (`/insar/discovery/*`,
 * weespas/routers/insar_discovery.py): this client holds a Weespas telemetry token, never a Commerce token.
 *
 * THE BUILDING RULE. A shop is drawn under a building ONLY when
 *   1. Commerce lists it for that building — which Commerce does only when the twin LINKED the shop's reference to that
 *      exact canonical `wsp_id` (never proximity, never a candidate footprint, never a derived id), and
 *   2. the twin itself says, NOW, that the identity is an ACTIVE, ADMITTED, non-simulated building
 *      (`GET /v1/assets/{wsp_id}`: kind `building`, status `active`, origin_class not `simulated`, the identity is its
 *      own current one). In the twin a non-simulated building identity exists only through an admission (twin
 *      migration 0007, trg_asset_admission_required). An identity the twin does not confirm gets NO marker — its shops
 *      stay discoverable in the ordinary lists, never under an invented marker.
 * The building identities asked about come from the drawn 3D tiles (a tile carries a `wsp_id` only from the registry's
 * identity map; a candidate is never asked about).
 *
 * Requests: one batched buildings request per settled view for identities never asked (≤ BATCH per request); one twin
 * identity check per building that HAS shops (cached for the page load). A degraded answer (`partial`) is not kept and
 * is asked again with the next view. INERT without a Weespas session. Never throws.
 */
import { useEffect, useRef, useState } from "react";
import { WEESPAS_API, WEESPAS_WEB_ORIGIN, authHeaders, getTelemetryToken } from "../telemetry";
import { twinApi, type Asset } from "../twinApi";

export const DISCOVERY_FORMAT = "pe-commerce-discovery/1";
export const BATCH = 50;
export const SETTLE_MS = 300;

export interface DiscoveryRating { average: number | null; count: number; basis: "verified_purchase"; scope: "seller" }
export interface DiscoveryBuilding { wsp_id: string; floor: string | null; unit: string | null; shop_number: string | null; entrance: string | null; wayfinding: string | null }
export interface DiscoveryCard {
  shop_id: string;
  business_id: string;
  trading_name: string | null;
  name: string;
  shop_category: string | null;
  description: string | null;
  media: { avatar_url: string | null; banner_url: string | null };
  location: { status: "mapped" | "unmapped"; lat: number | null; lng: number | null; basis: string };
  building: DiscoveryBuilding | null;
  neighbourhood: { slug: string; name: string } | null;
  rating: DiscoveryRating;
}
export interface StreetCard extends DiscoveryCard { street: { along_m: number; offset_m: number } }
export interface ComparedShop extends DiscoveryCard {
  hours: { state: string; open_now: boolean; next_change_at: string | null };
  fulfilment: { collection_offered: boolean | null; delivery_offered: boolean | null };
  catalogue: { published_items: number; product_categories: string[]; price_range_cents: { min: number; max: number } | null; currency: string | null };
}

const str = (v: unknown): string | null => (typeof v === "string" && v ? v : null);
const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);

/** One card of the contract, or null when malformed. Only the contract's fields are kept (nothing else is shown). */
export function parseCard(raw: unknown): DiscoveryCard | null {
  if (typeof raw !== "object" || raw === null) return null;
  const r = raw as Record<string, unknown>;
  const shopId = str(r.shop_id), businessId = str(r.business_id), name = str(r.name);
  if (!shopId || !businessId || !name) return null;
  const loc = (r.location ?? {}) as Record<string, unknown>;
  const rat = (r.rating ?? {}) as Record<string, unknown>;
  const media = (r.media ?? {}) as Record<string, unknown>;
  const b = r.building as Record<string, unknown> | null | undefined;
  const nb = r.neighbourhood as Record<string, unknown> | null | undefined;
  const building = b && typeof b === "object" && str(b.wsp_id)
    ? { wsp_id: str(b.wsp_id)!, floor: str(b.floor), unit: str(b.unit), shop_number: str(b.shop_number), entrance: str(b.entrance), wayfinding: str(b.wayfinding) }
    : null;
  return {
    shop_id: shopId, business_id: businessId, trading_name: str(r.trading_name), name, shop_category: str(r.shop_category),
    description: str(r.description), media: { avatar_url: str(media.avatar_url), banner_url: str(media.banner_url) },
    location: { status: loc.status === "mapped" ? "mapped" : "unmapped", lat: num(loc.lat), lng: num(loc.lng), basis: str(loc.basis) ?? "shop_published_point" },
    building,
    neighbourhood: nb && typeof nb === "object" && str(nb.slug) && str(nb.name) ? { slug: str(nb.slug)!, name: str(nb.name)! } : null,
    // the existing verified-purchase rating only: a count of 0 is "no verified rating yet", never a score
    rating: { average: num(rat.average), count: num(rat.count) ?? 0, basis: "verified_purchase", scope: "seller" },
  };
}

export interface BuildingsAnswer {
  /** Asked identity → its cards (each card names that building). An identity with no shops is absent. */
  byWsp: Map<string, DiscoveryCard[]>;
  answered: string[];
  partial: boolean;
}

/** Ask for the cards of these buildings, BATCH identities per request. Never rejects. */
export async function fetchDiscoveryBuildings(wspIds: readonly string[], fetcher: typeof fetch = fetch): Promise<BuildingsAnswer> {
  const out: BuildingsAnswer = { byWsp: new Map(), answered: [], partial: false };
  const ids = [...new Set(wspIds)];
  if (!getTelemetryToken() || ids.length === 0) return out;
  const batches: string[][] = [];
  for (let i = 0; i < ids.length; i += BATCH) batches.push(ids.slice(i, i + BATCH));
  await Promise.all(batches.map(async (batch) => {
    try {
      const q = batch.map((w) => `wsp_id=${encodeURIComponent(w)}`).join("&");
      const res = await fetcher(`${WEESPAS_API}/insar/discovery/buildings?${q}`, { headers: authHeaders() });
      if (!res.ok) { out.partial = true; return; }
      const body = (await res.json()) as { format?: unknown; partial?: unknown; buildings?: unknown } | null;
      if (!body || body.format !== DISCOVERY_FORMAT || body.partial === true || !Array.isArray(body.buildings)) { out.partial = true; return; }
      const asked = new Set(batch);
      for (const entry of body.buildings as unknown[]) {
        const e = entry as { wsp_id?: unknown; shops?: unknown } | null;
        const wsp = str(e?.wsp_id);
        if (!wsp || !asked.has(wsp) || !Array.isArray(e?.shops)) continue;      // only what was asked
        const cards = (e!.shops as unknown[]).map(parseCard)
          .filter((c): c is DiscoveryCard => c !== null && c.building?.wsp_id === wsp);   // each card names THIS building
        if (cards.length) out.byWsp.set(wsp, cards);
      }
      out.answered.push(...batch);
    } catch {
      out.partial = true;
    }
  }));
  return out;
}

/** Is this twin answer an ACTIVE, ADMITTED, non-simulated building identity (the marker rule, point 2)? */
export function isAdmittedActiveBuilding(asset: Pick<Asset, "wsp_id" | "kind" | "status" | "origin_class"> & { identity?: { current?: string[] } } | null, wspId: string): boolean {
  if (!asset || asset.wsp_id !== wspId) return false;
  if (asset.kind !== "building" || asset.status !== "active") return false;
  if (!asset.origin_class || asset.origin_class === "simulated") return false;
  const current = asset.identity?.current;
  return !Array.isArray(current) || current.includes(wspId);
}

export type IdentityCheck = "admitted" | "not_admitted" | "unverified";

/** Ask the twin about each identity (sequentially bounded by the caller's batch). Never rejects. */
export async function checkIdentities(wspIds: readonly string[], getAsset: (w: string) => Promise<Asset> = twinApi.asset): Promise<Map<string, IdentityCheck>> {
  const out = new Map<string, IdentityCheck>();
  await Promise.all([...new Set(wspIds)].map(async (w) => {
    try {
      out.set(w, isAdmittedActiveBuilding(await getAsset(w), w) ? "admitted" : "not_admitted");
    } catch (err) {
      const status = (err as { status?: number } | null)?.status;
      out.set(w, status === 404 ? "not_admitted" : "unverified");     // a twin outage is not a "no"; it is not a "yes" either
    }
  }));
  return out;
}

export interface DiscoveryBuildings {
  /** Identity → its cards, ONLY for identities the twin confirmed as active admitted buildings. */
  byWsp: ReadonlyMap<string, DiscoveryCard[]>;
  partial: boolean;
  /** Buildings with shops that get no marker: the twin did not confirm the identity (not admitted / not active /
   *  simulated), or could not be asked. Shown honestly, never drawn. */
  withheld: number;
}
const NONE: DiscoveryBuildings = { byWsp: new Map(), partial: false, withheld: 0 };

/**
 * The cards of the buildings in view, kept only for identities the twin confirms. `wspIds` is the set of permanent
 * identities in view (compare by `key`, its sorted join). Nothing at all while `enabled` is false or without a session.
 */
export function useDiscoveryBuildings(wspIds: readonly string[], key: string, enabled: boolean,
  deps: { fetchBuildings?: typeof fetchDiscoveryBuildings; check?: typeof checkIdentities } = {}): DiscoveryBuildings {
  const known = useRef(new Map<string, DiscoveryCard[]>());
  const verdict = useRef(new Map<string, IdentityCheck>());
  const asked = useRef(new Set<string>());
  const [state, setState] = useState<DiscoveryBuildings>(NONE);
  const idsRef = useRef(wspIds);
  idsRef.current = wspIds;
  const depsRef = useRef(deps);
  depsRef.current = deps;
  const mounted = useRef(true);

  useEffect(() => {
    if (!enabled || !getTelemetryToken()) return;
    const wanted = idsRef.current.filter((w) => !asked.current.has(w));
    if (wanted.length === 0) return;
    const timer = window.setTimeout(() => {
      for (const w of wanted) asked.current.add(w);
      const fetchB = depsRef.current.fetchBuildings ?? fetchDiscoveryBuildings;
      const check = depsRef.current.check ?? checkIdentities;
      void fetchB(wanted).then(async (a) => {
        const answered = new Set(a.answered);
        for (const w of wanted) if (!answered.has(w)) asked.current.delete(w);
        const toCheck = [...a.byWsp.keys()].filter((w) => verdict.current.get(w) !== "admitted" && verdict.current.get(w) !== "not_admitted");
        if (toCheck.length) for (const [w, v] of await check(toCheck)) verdict.current.set(w, v);
        for (const [w, cards] of a.byWsp) {
          known.current.set(w, cards);
          if (verdict.current.get(w) === "unverified") asked.current.delete(w);   // ask the twin again next view
        }
        const shown = new Map<string, DiscoveryCard[]>();
        let withheld = 0;
        for (const [w, cards] of known.current) {
          if (verdict.current.get(w) === "admitted") shown.set(w, cards); else withheld += 1;
        }
        // always published, even when the view has moved on since (the refs hold every answer so far; an answer
        // dropped here would never be asked again — its identities are already marked as asked)
        if (mounted.current) setState({ byWsp: shown, partial: a.partial, withheld });
      });
    }, SETTLE_MS);
    return () => { window.clearTimeout(timer); };
  }, [key, enabled]);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);

  return enabled ? state : NONE;
}

// ---- street exploration and comparison --------------------------------------------------------------------------------
export interface StreetAnswer { shops: StreetCard[]; truncated: boolean; partial: boolean; lengthM: number | null; error: string | null }

/** Shops along a traced centreline (`[lng, lat]` vertices). Never rejects. */
export async function fetchStreet(line: readonly [number, number][], widthM: number, shopCategory: string | null = null,
  fetcher: typeof fetch = fetch): Promise<StreetAnswer> {
  const empty: StreetAnswer = { shops: [], truncated: false, partial: false, lengthM: null, error: null };
  if (!getTelemetryToken()) return { ...empty, error: "signed-out" };
  if (line.length < 2) return { ...empty, error: "line-invalid" };
  const q = new URLSearchParams({ line: line.map(([x, y]) => `${x.toFixed(6)},${y.toFixed(6)}`).join(";"), width_m: String(widthM) });
  if (shopCategory) q.set("shop_category", shopCategory);
  try {
    const res = await fetcher(`${WEESPAS_API}/insar/discovery/street?${q.toString()}`, { headers: authHeaders() });
    const body = (await res.json().catch(() => null)) as Record<string, unknown> | null;
    if (!res.ok) {
      const code = (body?.detail as { code?: string } | undefined)?.code;
      return { ...empty, error: code ?? `http-${res.status}` };
    }
    if (!body || body.format !== DISCOVERY_FORMAT) return { ...empty, partial: true };
    const shops = (Array.isArray(body.shops) ? body.shops : []).map((raw) => {
      const card = parseCard(raw);
      const st = (raw as { street?: { along_m?: unknown; offset_m?: unknown } }).street;
      return card && st && num(st.along_m) !== null ? { ...card, street: { along_m: num(st.along_m)!, offset_m: num(st.offset_m) ?? 0 } } : null;
    }).filter((c): c is StreetCard => c !== null);
    const street = body.street as { length_m?: unknown } | undefined;
    return { shops, truncated: body.truncated === true, partial: body.partial === true, lengthM: num(street?.length_m), error: null };
  } catch {
    return { ...empty, partial: true };
  }
}

export interface CompareAnswer { shops: ComparedShop[]; error: string | null }

export async function fetchCompare(shopIds: readonly string[], fetcher: typeof fetch = fetch): Promise<CompareAnswer> {
  if (!getTelemetryToken() || shopIds.length === 0) return { shops: [], error: "signed-out" };
  const [first, ...rest] = shopIds;
  const q = rest.map((s) => `with=${encodeURIComponent(s)}`).join("&");
  try {
    const res = await fetcher(`${WEESPAS_API}/insar/discovery/compare/${encodeURIComponent(first)}${q ? `?${q}` : ""}`, { headers: authHeaders() });
    const body = (await res.json().catch(() => null)) as Record<string, unknown> | null;
    if (!res.ok || !body || body.format !== DISCOVERY_FORMAT || !Array.isArray(body.shops)) return { shops: [], error: res.ok ? "unavailable" : `http-${res.status}` };
    const shops = (body.shops as unknown[]).map((raw) => {
      const card = parseCard(raw);
      const r = raw as Record<string, unknown>;
      const hours = (r.hours ?? {}) as Record<string, unknown>;
      const f = (r.fulfilment ?? {}) as Record<string, unknown>;
      const c = (r.catalogue ?? {}) as Record<string, unknown>;
      const pr = c.price_range_cents as { min?: unknown; max?: unknown } | null | undefined;
      if (!card) return null;
      return {
        ...card,
        hours: { state: str(hours.state) ?? "unknown", open_now: hours.open_now === true, next_change_at: str(hours.next_change_at) },
        fulfilment: { collection_offered: typeof f.collection_offered === "boolean" ? f.collection_offered : null, delivery_offered: typeof f.delivery_offered === "boolean" ? f.delivery_offered : null },
        catalogue: {
          published_items: num(c.published_items) ?? 0,
          product_categories: Array.isArray(c.product_categories) ? (c.product_categories as unknown[]).filter((x): x is string => typeof x === "string") : [],
          price_range_cents: pr && num(pr.min) !== null && num(pr.max) !== null ? { min: num(pr.min)!, max: num(pr.max)! } : null,
          currency: str(c.currency),
        },
      } satisfies ComparedShop;
    }).filter((s): s is ComparedShop => s !== null);
    return { shops, error: null };
  } catch {
    return { shops: [], error: "unavailable" };
  }
}

/** The shop's page in the Weespas app — its published catalogue and the basket there (the existing customer path). */
export function shopPageUrl(shopId: string): string {
  return `${WEESPAS_WEB_ORIGIN}/trade/shops/${encodeURIComponent(shopId)}`;
}

export function formatRating(r: DiscoveryRating): string {
  if (r.count === 0 || r.average === null) return "No verified ratings yet";
  return `${r.average.toFixed(1)} ★ · ${r.count} verified purchase${r.count === 1 ? "" : "s"}`;
}

export function formatPrice(cents: number, currency: string | null): string {
  return `${currency ?? ""} ${(cents / 100).toLocaleString("en-KE", { maximumFractionDigits: 2 })}`.trim();
}
