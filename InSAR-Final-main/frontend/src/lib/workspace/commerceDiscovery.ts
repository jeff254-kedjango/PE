/**
 * PE's own shops in the Twin City — the client side of Commerce's public discovery contract `pe-commerce-discovery/1`
 * (M11 / WP-C11; docs/commerce/public-discovery-contract.md). Asked ONLY through Weespas (`/insar/discovery/*`,
 * weespas/routers/insar_discovery.py): this client presents its Weespas telemetry token to Weespas and never holds,
 * sees or stores a Commerce token (Weespas mints a short-lived one server-side for each upstream request).
 *
 * THE BUILDING RULE. A shop is drawn under a building marker ONLY when
 *   1. Commerce lists it for that building — which Commerce does only when the twin LINKED the shop's reference to that
 *      exact canonical `wsp_id` (never proximity, never a candidate footprint, never a derived id), and
 *   2. the WEESPAS door verified the identity server-side at the Twin registry for that very answer (the building entry
 *      carries `identity.state === "eligible"`; every other building arrives as `withheld`, WITHOUT cards), and
 *   3. the twin itself confirms, NOW, the identity to this client (verifyIdentity — FAIL CLOSED, the full lifecycle):
 *      the answer of `GET /v1/assets/{wsp_id}` is a well-formed object for exactly that canonical identity, kind
 *      `building`, status `active`, PERMANENT (`identity.permanent === true`), with a CURRENT validity period
 *      (`identity.valid_from` ≤ now < `identity.valid_to` where set), an admission record present, EXACTLY ONE current
 *      identity which is itself (`identity.current` = [wsp_id]; zero or several → withheld), and the twin's own
 *      server-side verdict `discovery_eligibility` (contract `pe-twin-discovery-eligibility/1`) says `eligible: true`
 *      with the origin class on the EXPLICIT allowlist of the twin's environment.
 *      THE TWO TAPS are the SERVERS' environment settings, never a build flag of this client: a production twin admits
 *      real-data origins only; a development twin additionally admits DEVELOPMENT identities (origin `simulated`,
 *      `development_data: true`) — those markers, popups and cards are labelled "Development data". A simulated
 *      origin answered by a production twin, or without the development flag, is refused here as well.
 *      Anything missing, malformed, of another shape, not a building, provisional, retired / inactive / withdrawn,
 *      expired, ambiguous, unresolved (404), or a twin timeout / outage → NO marker. A missing field is never read as
 *      "active".
 *   4. the identity is in a tile feature that is drawn NOW and its anchor is inside the current view (selectMarkers):
 *      cached data never creates a marker off the visible set.
 *
 * SYNTHETIC PROVENANCE. Every card and product keeps the contract's `provenance.development_data` (true / false /
 * null = unknown); every surface that shows one labels it (provenanceLabel): "Development data" / "Provenance
 * unavailable". An absent indicator is UNKNOWN — never genuine.
 *
 * FRESHNESS. Commerce cards and twin verdicts are cached per SESSION (key = telemetry token's `sid` + `ae`); a new
 * session, epoch or token drops every cached entry. Entries live CACHE_TTL_MS; eligible identities in view are
 * revalidated every REVALIDATE_MS, so an identity withdrawn at the twin stops being eligible on an open page within
 * that bound; an expired verdict is not eligible (fail closed). An answer that arrives after the view moved is merged
 * into the cache (never dropped), and what is shown is always recomputed from the CURRENT visible set (never a stale
 * overwrite).
 *
 * Never throws; every failure is an explicit state (partial / unavailable / unverified), never an empty "no shops".
 */
import { useEffect, useMemo, useRef, useState } from "react";
import { reportAccessRevoked } from "../access";
import { WEESPAS_API, WEESPAS_WEB_ORIGIN, authHeaders, getTelemetryToken } from "../telemetry";
import { twinUrl } from "../twinApi";

export const DISCOVERY_FORMAT = "pe-commerce-discovery/1";
export const BATCH = 50;
export const SETTLE_MS = 300;
export const CACHE_TTL_MS = 60_000;
// a development build may shorten it for a browser journey (VITE_DISCOVERY_REVALIDATE_MS, ≥ 1 s); production: 30 s
export const REVALIDATE_MS = import.meta.env.MODE !== "production" && Number(import.meta.env.VITE_DISCOVERY_REVALIDATE_MS) >= 1000
  ? Number(import.meta.env.VITE_DISCOVERY_REVALIDATE_MS) : 30_000;
export const TWIN_TIMEOUT_MS = 6_000;
export const WEESPAS_TIMEOUT_MS = 8_000;
export const BBOX_MAX_DEG = 0.5;
export const SIMULATED_PLACEMENT_LABEL = "simulated_development_placement";
const CANONICAL_BUILDING = /^wsp:building:[0-7][0-9A-HJKMNP-TV-Z]{25}$/;
const CANONICAL_ANY = /^wsp:[a-z_]+:[0-7][0-9A-HJKMNP-TV-Z]{25}$/;
const ORIGINS = new Set(["satellite_derived", "field_observation", "external_reference"]);
const DEVELOPMENT_ORIGINS = new Set(["simulated"]);
export const ELIGIBILITY_CONTRACT = "pe-twin-discovery-eligibility/1";
export const DEVELOPMENT_LABEL = "Development data";
export const PROVENANCE_UNKNOWN_LABEL = "Provenance unavailable";

/** Synthetic provenance of a card / product: true = development-generated, false = not recorded, null = UNKNOWN. */
export interface Provenance { development_data: boolean | null }
/** The label every surface shows for a record that is not positively genuine; null for a genuine one. */
export function provenanceLabel(p: Provenance | null | undefined): string | null {
  if (p?.development_data === false) return null;
  return p?.development_data === true ? DEVELOPMENT_LABEL : PROVENANCE_UNKNOWN_LABEL;
}
const parseProvenance = (raw: unknown): Provenance => {
  const flag = obj(raw)?.development_data;
  return { development_data: flag === true ? true : flag === false ? false : null };
};

export interface DiscoveryRating { average: number | null; count: number | null; available: boolean; basis: "verified_purchase"; scope: "seller" }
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
  provenance: Provenance;
  /** The Weespas door's registry verdict on the building Commerce names for this shop; null when it names none.
   *  `building` is kept ONLY for "eligible" — a withheld / unverified association is never shown as a building. */
  link: BuildingLink | null;
}
export interface BuildingLink { state: "eligible" | "ineligible" | "unverified"; development: boolean; reason: string | null }
/** What a card says about where the shop is — a building only when the registry confirmed it. */
export function whereNote(c: DiscoveryCard): string {
  if (c.building && c.link?.state === "eligible") return c.link.development ? "In a building (development identity, confirmed by the twin)" : "In a building (linked and confirmed by the twin)";
  if (c.link?.state === "unverified") return "Building link could not be checked (the twin did not answer) — withheld";
  if (c.link?.state === "ineligible") return "Building link withheld — the twin did not confirm the identity";
  return c.location.status === "mapped" ? "Own published location — not linked to a building" : "No published location";
}
export interface StreetCard extends DiscoveryCard { street: { along_m: number; offset_m: number } }
export interface ShopDetail extends DiscoveryCard {
  hours: { state: string; open_now: boolean | null; next_change_at: string | null };
  fulfilment: { collection_offered: boolean | null; delivery_offered: boolean | null };
}
export interface ComparedShop extends ShopDetail {
  catalogue: { published_items: number; product_categories: string[]; price_range_cents: { min: number; max: number } | null; currency: string | null };
}
export interface ProductCard {
  id: string; shop_id: string; business_id: string; title: string; description: string | null; media_urls: string[];
  product_category: string | null; currency: string; price_cents: number; effective_price_cents: number; in_stock: boolean;
  has_variants: boolean; shop: DiscoveryCard; provenance: Provenance;
}

const str = (v: unknown): string | null => (typeof v === "string" && v ? v : null);
const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);
const obj = (v: unknown): Record<string, unknown> | null => (typeof v === "object" && v !== null && !Array.isArray(v) ? v as Record<string, unknown> : null);

/** One card of the contract, or null when malformed. Only the contract's fields are kept (nothing else is shown). */
export function parseCard(raw: unknown): DiscoveryCard | null {
  const r = obj(raw);
  if (!r) return null;
  const shopId = str(r.shop_id), businessId = str(r.business_id), name = str(r.name);
  if (!shopId || !businessId || !name) return null;
  const loc = obj(r.location) ?? {};
  const rat = obj(r.rating) ?? {};
  const media = obj(r.media) ?? {};
  const b = obj(r.building);
  const nb = obj(r.neighbourhood);
  const wsp = b ? str(b.wsp_id) : null;
  // the door's verdict: an association is kept only when it says "eligible" with a boolean development flag —
  // a card naming a building WITHOUT that verdict is withheld here too (fail closed)
  const bi = obj(r.building_identity);
  const confirmed = bi?.state === "eligible" && typeof bi.development_data === "boolean";
  const link: BuildingLink | null = confirmed ? { state: "eligible", development: bi!.development_data === true, reason: null }
    : bi ? { state: bi.state === "unverified" ? "unverified" : "ineligible", development: false, reason: str(bi.reason) }
    : b ? { state: "ineligible", development: false, reason: "door-verdict-missing" } : null;
  const building = confirmed && b && wsp && CANONICAL_BUILDING.test(wsp)
    ? { wsp_id: wsp, floor: str(b.floor), unit: str(b.unit), shop_number: str(b.shop_number), entrance: str(b.entrance), wayfinding: str(b.wayfinding) }
    : null;
  const lat = num(loc.lat), lng = num(loc.lng);
  const mapped = loc.status === "mapped" && lat !== null && lng !== null && Math.abs(lat) <= 90 && Math.abs(lng) <= 180;
  return {
    shop_id: shopId, business_id: businessId, trading_name: str(r.trading_name), name, shop_category: str(r.shop_category),
    description: str(r.description), media: { avatar_url: str(media.avatar_url), banner_url: str(media.banner_url) },
    location: { status: mapped ? "mapped" : "unmapped", lat: mapped ? lat : null, lng: mapped ? lng : null, basis: str(loc.basis) ?? "shop_published_point" },
    building,
    neighbourhood: nb && str(nb.slug) && str(nb.name) ? { slug: str(nb.slug)!, name: str(nb.name)! } : null,
    // the existing verified-purchase rating over reviews with no development provenance; unavailable is not "none"
    rating: rat.available === true
      ? { average: num(rat.average), count: num(rat.count) ?? 0, available: true, basis: "verified_purchase", scope: "seller" }
      : { average: null, count: null, available: false, basis: "verified_purchase", scope: "seller" },
    provenance: parseProvenance(r.provenance),
    link: building ? link : link && link.state === "eligible" ? { state: "ineligible", development: false, reason: "not-canonical" } : link,
  };
}

export function parseDetail(raw: unknown): ShopDetail | null {
  const card = parseCard(raw);
  if (!card) return null;
  const r = raw as Record<string, unknown>;
  const hours = obj(r.hours) ?? {};
  const f = obj(r.fulfilment) ?? {};
  return {
    ...card,
    hours: { state: str(hours.state) ?? "unknown", open_now: typeof hours.open_now === "boolean" ? hours.open_now : null, next_change_at: str(hours.next_change_at) },
    fulfilment: { collection_offered: typeof f.collection_offered === "boolean" ? f.collection_offered : null, delivery_offered: typeof f.delivery_offered === "boolean" ? f.delivery_offered : null },
  };
}

export function parseProduct(raw: unknown): ProductCard | null {
  const r = obj(raw);
  if (!r) return null;
  const shop = parseCard(r.shop);
  const id = str(r.id), shopId = str(r.shop_id), title = str(r.title);
  if (!shop || !id || !shopId || !title || shop.shop_id !== shopId) return null;
  return {
    id, shop_id: shopId, business_id: str(r.business_id) ?? shop.business_id, title, description: str(r.description),
    media_urls: Array.isArray(r.media_urls) ? r.media_urls.filter((x): x is string => typeof x === "string") : [],
    product_category: str(r.product_category), currency: str(r.currency) ?? "", price_cents: num(r.price_cents) ?? 0,
    effective_price_cents: num(r.effective_price_cents) ?? num(r.price_cents) ?? 0, in_stock: r.in_stock === true,
    has_variants: r.has_variants === true, shop,
    // a product is development data when it says so, or when its shop is; unknown stays unknown
    provenance: shop.provenance.development_data === true ? { development_data: true } : parseProvenance(r.provenance),
  };
}

// ---- the session key: the cache belongs to ONE session and epoch ------------------------------------------------------
/** `sid:ae` of the telemetry token (read, not verified — Weespas verifies; this only scopes the cache), or null. */
export function sessionKey(token: string | null = getTelemetryToken()): string | null {
  if (!token) return null;
  try {
    const part = token.split(".")[1];
    const json = JSON.parse(atob(part.replace(/-/g, "+").replace(/_/g, "/").padEnd(Math.ceil(part.length / 4) * 4, "="))) as Record<string, unknown>;
    const sid = typeof json.sid === "string" ? json.sid : "-";
    const ae = typeof json.ae === "number" ? json.ae : 0;
    const sub = typeof json.sub === "string" ? json.sub : "-";
    return `${sub}:${sid}:${ae}`;
  } catch {
    return `opaque:${token.length}:${token.slice(-12)}`;
  }
}

// ---- one Weespas discovery request ---------------------------------------------------------------------------------
export type Ask =
  | { state: "ok"; body: Record<string, unknown> }
  | { state: "unavailable"; reason: string }
  | { state: "refused"; status: number; code: string | null }
  | { state: "signed-out" };

async function withTimeout(fetcher: typeof fetch, url: string, init: RequestInit, ms: number): Promise<Response> {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), ms);
  try {
    return await fetcher(url, { ...init, signal: ctrl.signal });
  } finally {
    clearTimeout(timer);
  }
}

/** GET a Weespas discovery route. The Weespas door answers a Commerce failure as `partial` / `unavailable`; that is
 *  passed on as "unavailable" (never as an empty list). Never rejects. */
export async function askDiscovery(path: string, params: [string, string][] = [], fetcher: typeof fetch = fetch,
  timeoutMs = WEESPAS_TIMEOUT_MS): Promise<Ask> {
  if (!getTelemetryToken()) return { state: "signed-out" };
  const q = new URLSearchParams(params).toString();
  let res: Response;
  try {
    res = await withTimeout(fetcher, `${WEESPAS_API}/insar/discovery${path}${q ? `?${q}` : ""}`, { headers: authHeaders() }, timeoutMs);
  } catch (err) {
    return { state: "unavailable", reason: (err as { name?: string } | null)?.name === "AbortError" ? "weespas-timeout" : "weespas-unreachable" };
  }
  const body = obj(await res.json().catch(() => null));
  if (res.status === 401) { reportAccessRevoked(); return { state: "signed-out" }; }
  if (!res.ok) {
    const detail = body?.detail;
    const code = typeof detail === "string" ? detail : str(obj(detail)?.code);
    if (res.status === 503) return { state: "unavailable", reason: str(obj(detail)?.reason) ?? "unavailable" };
    if (res.status === 429) return { state: "unavailable", reason: "rate-limited" };
    return { state: "refused", status: res.status, code };
  }
  if (!body || body.format !== DISCOVERY_FORMAT) return { state: "unavailable", reason: "malformed" };
  if (body.partial === true || body.status === "unavailable") return { state: "unavailable", reason: str(body.reason) ?? "partial" };
  return { state: "ok", body };
}

// ---- buildings: Commerce cards, grouped by building ----------------------------------------------------------------
export interface BuildingsAnswer {
  /** Asked identity → its cards (each card names that building). An identity with no shops is absent. */
  byWsp: Map<string, DiscoveryCard[]>;
  answered: string[];
  partial: boolean;
  reason: string | null;
  /** Buildings with shops whose identity the Weespas door did NOT confirm at the registry (no cards came). */
  withheld?: Map<string, ServerWithheld>;
  /** Identity → the door's verdict says it is a DEVELOPMENT identity. */
  development?: Map<string, boolean>;
}
export interface ServerWithheld { state: "ineligible" | "unverified"; reason: string; shops: number }

/** Ask for the cards of these buildings, BATCH identities per request. Never rejects. */
export async function fetchDiscoveryBuildings(wspIds: readonly string[], fetcher: typeof fetch = fetch): Promise<BuildingsAnswer> {
  const out: BuildingsAnswer = { byWsp: new Map(), answered: [], partial: false, reason: null, withheld: new Map(), development: new Map() };
  const ids = [...new Set(wspIds)].filter((w) => CANONICAL_BUILDING.test(w));
  if (!getTelemetryToken() || ids.length === 0) return out;
  const batches: string[][] = [];
  for (let i = 0; i < ids.length; i += BATCH) batches.push(ids.slice(i, i + BATCH));
  await Promise.all(batches.map(async (batch) => {
    const a = await askDiscovery("/buildings", batch.map((w) => ["wsp_id", w] as [string, string]), fetcher);
    if (a.state !== "ok" || !Array.isArray(a.body.buildings)) {
      out.partial = true;
      out.reason = a.state === "unavailable" ? a.reason : a.state === "refused" ? `http-${a.status}` : a.state === "ok" ? "malformed" : a.state;
      return;
    }
    const asked = new Set(batch);
    for (const entry of a.body.buildings as unknown[]) {
      const e = obj(entry);
      const wsp = e ? str(e.wsp_id) : null;
      if (!e || !wsp || !asked.has(wsp) || !Array.isArray(e.shops)) continue;      // only what was asked
      const cards = (e.shops as unknown[]).map(parseCard)
        .filter((c): c is DiscoveryCard => c !== null && c.building?.wsp_id === wsp);   // each card names THIS building
      if (!cards.length) continue;
      // the door's own server-side verdict must be there, positively: an entry without it is withheld (fail closed)
      const id = obj(e.identity);
      if (id?.state === "eligible" && typeof id.development_data === "boolean") {
        out.byWsp.set(wsp, cards);
        out.development!.set(wsp, id.development_data);
      } else out.withheld!.set(wsp, { state: "ineligible", reason: "door-verdict-missing", shops: cards.length });
    }
    for (const entry of Array.isArray(a.body.withheld) ? a.body.withheld as unknown[] : []) {
      const e = obj(entry);
      const wsp = e ? str(e.wsp_id) : null;
      if (!e || !wsp || !asked.has(wsp)) continue;
      out.byWsp.delete(wsp);                                                         // never both
      out.withheld!.set(wsp, { state: e.state === "unverified" ? "unverified" : "ineligible", reason: str(e.reason) ?? "withheld", shops: num(e.shops) ?? 0 });
    }
    out.answered.push(...batch);
  }));
  return out;
}

// ---- the twin's independent identity verification (FAIL CLOSED) -----------------------------------------------------
export type IdentityState = "eligible" | "ineligible" | "unverified";
export interface IdentityVerdict { state: IdentityState; reason: string; /** a DEVELOPMENT identity (development tap only) */ development?: boolean }

const instant = (v: unknown): number | null => {
  if (typeof v !== "string" || !v) return null;
  const t = Date.parse(/^\d{4}-\d{2}-\d{2}$/.test(v) ? `${v}T00:00:00Z` : v);
  return Number.isFinite(t) ? t : null;
};

/** Is this twin answer, for `wspId`, an ACTIVE, PERMANENT, currently VALID, ADMITTED building that is its ONE current
 *  identity, on the origin allowlist of the twin's environment (its server-side `discovery_eligibility` verdict)?
 *  Every check must pass positively; a missing or malformed field fails. */
export function verifyIdentity(raw: unknown, wspId: string, now: number = Date.now()): IdentityVerdict {
  const no = (reason: string): IdentityVerdict => ({ state: "ineligible", reason });
  if (!CANONICAL_BUILDING.test(wspId)) return no("not-canonical");
  const a = obj(raw);
  if (!a) return no("malformed");
  if (a.wsp_id !== wspId) return no("other-identity");
  if (a.kind !== "building") return no("not-building");
  if (a.status !== "active") return no("inactive");
  if (typeof a.origin_class !== "string") return no("origin-missing");
  const origin = a.origin_class;
  if (!ORIGINS.has(origin) && !DEVELOPMENT_ORIGINS.has(origin)) return no("origin-unknown");
  const adm = obj(a.admission_record);
  if (!adm || typeof adm.present !== "boolean") return no("admission-unknown");
  if (adm.present !== true) return no("not-admitted");
  const id = obj(a.identity);
  if (!id) return no("identity-missing");
  if (id.wsp_id !== wspId) return no("identity-other");
  if (id.status !== "active") return no("identity-inactive");
  if (id.permanent !== true) return no("not-permanent");                       // provisional / missing: never permanent
  if (id.valid_from !== null && id.valid_from !== undefined) {                 // a null start is an open start
    const from = instant(id.valid_from);
    if (from === null) return no("validity-unknown");
    if (from > now) return no("not-yet-valid");
  }
  if (id.valid_to !== null && id.valid_to !== undefined) {
    const to = instant(id.valid_to);
    if (to === null) return no("validity-unknown");
    if (to <= now) return no("expired");
  }
  const current = id.current;
  if (!Array.isArray(current)) return no("identity-current-malformed");
  if (current.length === 0) return no("identity-current-empty");
  if (!current.every((c) => typeof c === "string" && CANONICAL_ANY.test(c))) return no("identity-current-malformed");
  if (current.length !== 1) return no("ambiguous-current-identity");           // exactly one, never several
  if (current[0] !== wspId) return no("not-own-current");
  // the twin's own server-side verdict for ITS environment (the tap) — required, well-formed, positive
  const e = obj(a.discovery_eligibility);
  if (!e || e.contract !== ELIGIBILITY_CONTRACT) return no("eligibility-missing");
  if ((e.environment !== "production" && e.environment !== "development") || typeof e.eligible !== "boolean"
    || typeof e.development_data !== "boolean" || !Array.isArray(e.origin_allowlist) || e.origin_class !== origin) return no("eligibility-malformed");
  if (e.eligible !== true) return no(DEVELOPMENT_ORIGINS.has(origin) ? "simulated" : "twin-refused");
  if (e.current_identities !== 1 || e.permanent !== true || e.valid_now !== true) return no("eligibility-inconsistent");
  if (!e.origin_allowlist.includes(origin)) return no("origin-not-allowlisted");
  const development = e.development_data || DEVELOPMENT_ORIGINS.has(origin);
  if (development && e.environment !== "development") return no("simulated");  // production never admits development data
  return { state: "eligible", reason: "confirmed", development };
}

/** Ask the twin about one identity, bounded by `timeoutMs`. A 404 is "unresolved" (ineligible); a timeout, an outage,
 *  a non-JSON body or any other status is "unverified" — not a yes. Never rejects. */
export async function checkIdentity(wspId: string, fetcher: typeof fetch = fetch, timeoutMs = TWIN_TIMEOUT_MS): Promise<IdentityVerdict> {
  if (!CANONICAL_BUILDING.test(wspId)) return { state: "ineligible", reason: "not-canonical" };
  let res: Response;
  try {
    res = await withTimeout(fetcher, twinUrl(`/v1/assets/${encodeURIComponent(wspId)}`),
      { headers: { Accept: "application/json", ...authHeaders() } }, timeoutMs);
  } catch (err) {
    return { state: "unverified", reason: (err as { name?: string } | null)?.name === "AbortError" ? "twin-timeout" : "twin-unreachable" };
  }
  if (res.status === 404) return { state: "ineligible", reason: "unresolved" };
  if (res.status === 401) { reportAccessRevoked(); return { state: "unverified", reason: "signed-out" }; }
  if (!res.ok) return { state: "unverified", reason: `twin-http-${res.status}` };
  let body: unknown;
  try { body = await res.json(); } catch { return { state: "unverified", reason: "twin-malformed" }; }
  return verifyIdentity(body, wspId);
}

export async function checkIdentities(wspIds: readonly string[], check: (w: string) => Promise<IdentityVerdict> = (w) => checkIdentity(w)): Promise<Map<string, IdentityVerdict>> {
  const out = new Map<string, IdentityVerdict>();
  await Promise.all([...new Set(wspIds)].map(async (w) => {
    try { out.set(w, await check(w)); } catch { out.set(w, { state: "unverified", reason: "error" }); }
  }));
  return out;
}

// ---- the session-scoped cache ---------------------------------------------------------------------------------------
interface Timed<T> { value: T; at: number }

/** Cards and verdicts of ONE session (`key`), each valid `ttlMs`. Another key empties it. */
export class DiscoveryCache {
  key: string | null = null;
  readonly cards = new Map<string, Timed<DiscoveryCard[]>>();
  readonly verdicts = new Map<string, Timed<IdentityVerdict>>();
  /** Buildings the Weespas door withheld (its server-side registry check), and the door's development flags. */
  readonly serverWithheld = new Map<string, Timed<ServerWithheld>>();
  readonly serverDevelopment = new Map<string, boolean>();
  constructor(readonly ttlMs = CACHE_TTL_MS) {}

  /** Bind to a session; a different session / epoch / token drops everything. Returns true when it was reset. */
  bind(key: string | null): boolean {
    if (key === this.key) return false;
    this.key = key;
    this.cards.clear();
    this.verdicts.clear();
    this.serverWithheld.clear();
    this.serverDevelopment.clear();
    return true;
  }
  fresh<T>(m: Map<string, Timed<T>>, k: string, now: number): T | undefined {
    const e = m.get(k);
    return e && now - e.at < this.ttlMs ? e.value : undefined;
  }
  /** Cards of `wsp` if fresh; [] when Commerce answered "no shops" for it (fresh). */
  cardsOf(wsp: string, now: number) { return this.fresh(this.cards, wsp, now); }
  verdictOf(wsp: string, now: number) { return this.fresh(this.verdicts, wsp, now); }
  withheldOf(wsp: string, now: number) { return this.fresh(this.serverWithheld, wsp, now); }
  /** Store one answered identity of a buildings answer. An UNVERIFIED one is not cached as cards (asked again). */
  setAnswer(wsp: string, a: BuildingsAnswer, now: number) {
    const held = a.withheld?.get(wsp);
    if (held) {
      this.serverWithheld.set(wsp, { value: held, at: now });
      if (held.state === "unverified") this.cards.delete(wsp); else this.cards.set(wsp, { value: [], at: now });
      this.serverDevelopment.delete(wsp);
      return;
    }
    this.serverWithheld.delete(wsp);
    this.cards.set(wsp, { value: a.byWsp.get(wsp) ?? [], at: now });
    const dev = a.development?.get(wsp);
    if (dev === undefined) this.serverDevelopment.delete(wsp); else this.serverDevelopment.set(wsp, dev);
  }
  /** An identity that changed (another verdict) loses its cards too: they are asked again. */
  setVerdict(wsp: string, v: IdentityVerdict, now: number) {
    const prev = this.verdicts.get(wsp)?.value;
    if (prev && prev.state !== v.state) this.cards.delete(wsp);
    if (v.state === "unverified") this.verdicts.delete(wsp);       // never cached: asked again
    else this.verdicts.set(wsp, { value: v, at: now });
  }
}

export interface DiscoveryBuildings {
  /** Identity → its cards, ONLY for identities in view the twin confirmed (fresh) as active admitted buildings. */
  byWsp: ReadonlyMap<string, DiscoveryCard[]>;
  /** Commerce could not answer for some identities in view (explicit — not "no shops"). */
  partial: boolean;
  reason: string | null;
  /** Buildings in view with shops but no marker: the twin did not confirm the identity. */
  withheld: number;
  /** … of which the twin could not be asked (timeout / outage): unverified, not refused. */
  unverified: number;
  loading: boolean;
  /** The shown identities that are DEVELOPMENT identities (development tap): labelled "Development data". */
  development: ReadonlySet<string>;
}
const NONE: DiscoveryBuildings = { byWsp: new Map(), partial: false, reason: null, withheld: 0, unverified: 0, loading: false, development: new Set() };

export interface BuildingsDeps {
  fetchBuildings?: typeof fetchDiscoveryBuildings;
  check?: (w: string) => Promise<IdentityVerdict>;
  now?: () => number;
  session?: () => string | null;
  revalidateMs?: number;
}

/** What is shown for the identities in view, from the cache — pure (tested directly). */
export function deriveShown(visible: readonly string[], cache: DiscoveryCache, now: number, unverified: ReadonlySet<string>,
  partial: { on: boolean; reason: string | null }, loading: boolean): DiscoveryBuildings {
  const byWsp = new Map<string, DiscoveryCard[]>();
  const development = new Set<string>();
  let withheld = 0, unv = 0;
  for (const w of new Set(visible)) {
    const held = cache.withheldOf(w, now);                 // the door's registry check refused / could not check it
    if (held) { withheld += 1; if (held.state === "unverified") unv += 1; continue; }
    const cards = cache.cardsOf(w, now);
    if (!cards || cards.length === 0) continue;
    const v = cache.verdictOf(w, now);
    if (v?.state === "eligible") {
      byWsp.set(w, cards);
      // development when EITHER check says so (the label is never lost to a disagreement)
      if (v.development === true || cache.serverDevelopment.get(w) === true) development.add(w);
    } else { withheld += 1; if (!v || unverified.has(w)) unv += 1; }
  }
  return { byWsp, partial: partial.on, reason: partial.reason, withheld, unverified: unv, loading, development };
}

/**
 * The cards of the buildings in view, kept only for identities the twin confirms. `wspIds` is the set of permanent
 * identities of the tile features drawn now (compare by `key`, its sorted join). Nothing while disabled / signed out.
 */
export function useDiscoveryBuildings(wspIds: readonly string[], key: string, enabled: boolean, deps: BuildingsDeps = {}): DiscoveryBuildings {
  const cache = useRef(new DiscoveryCache());
  const idsRef = useRef(wspIds);
  idsRef.current = wspIds;
  const depsRef = useRef(deps);
  depsRef.current = deps;
  const unverified = useRef(new Set<string>());
  const partialRef = useRef<{ on: boolean; reason: string | null }>({ on: false, reason: null });
  const inflight = useRef(0);
  const [version, setVersion] = useState(0);
  const [tick, setTick] = useState(0);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);

  const now = () => (depsRef.current.now ?? Date.now)();
  const session = () => (depsRef.current.session ?? sessionKey)();

  // revalidation clock: eligible identities in view are asked again before their verdict expires
  useEffect(() => {
    if (!enabled) return;
    // never shorter than the settle delay (each tick restarts it)
    const id = window.setInterval(() => setTick((t) => t + 1), Math.max(2 * SETTLE_MS, depsRef.current.revalidateMs ?? REVALIDATE_MS));
    return () => window.clearInterval(id);
  }, [enabled]);

  useEffect(() => {
    if (!enabled) return;
    const sk = session();
    if (!sk) return;
    if (cache.current.bind(sk)) { unverified.current.clear(); partialRef.current = { on: false, reason: null }; setVersion((v) => v + 1); }
    const timer = window.setTimeout(() => {
      const t0 = now();
      const visible = [...new Set(idsRef.current)];
      const every = depsRef.current.revalidateMs ?? REVALIDATE_MS;
      const needCards = visible.filter((w) => cache.current.cardsOf(w, t0) === undefined);
      // a verdict older than half the revalidation period is asked again (so each tick renews the eligible ones in view,
      // long before CACHE_TTL_MS; a failed renewal is "unverified" — never kept as eligible)
      const stale = (w: string) => { const e = cache.current.verdicts.get(w); return !e || t0 - e.at >= every / 2 || t0 - e.at >= cache.current.ttlMs; };
      if (needCards.length === 0 && !visible.some((w) => (cache.current.cardsOf(w, t0)?.length ?? 0) > 0 && stale(w))) return;
      inflight.current += 1;
      setVersion((v) => v + 1);
      const fetchB = depsRef.current.fetchBuildings ?? fetchDiscoveryBuildings;
      const check = depsRef.current.check ?? ((w: string) => checkIdentity(w));
      void (async () => {
        const a = needCards.length ? await fetchB(needCards) : { byWsp: new Map(), answered: [], partial: false, reason: null } as BuildingsAnswer;
        if (session() !== sk) return;                                  // another session meanwhile: discard, never merge
        const t1 = now();
        for (const w of a.answered) cache.current.setAnswer(w, a, t1);
        partialRef.current = a.partial ? { on: true, reason: a.reason } : needCards.length ? { on: false, reason: null } : partialRef.current;
        const withShops = visible.filter((w) => (cache.current.cardsOf(w, t1)?.length ?? 0) > 0);
        const toCheck = withShops.filter(stale);
        if (toCheck.length) {
          const verdicts = await checkIdentities(toCheck, check);
          if (session() !== sk) return;
          const t2 = now();
          for (const [w, v] of verdicts) {
            cache.current.setVerdict(w, v, t2);
            if (v.state === "unverified") unverified.current.add(w); else unverified.current.delete(w);
          }
        }
      })().finally(() => {
        inflight.current -= 1;
        // always published, even when the view has moved on since: the result is derived from the CURRENT view below
        if (mounted.current) setVersion((v) => v + 1);
      });
    }, SETTLE_MS);
    return () => { window.clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- key / tick are the reasons to look again
  }, [key, enabled, tick]);

  return useMemo(() => {
    if (!enabled || !session()) return NONE;
    if (cache.current.key !== session()) return NONE;                // a session change: nothing of the old one shows
    return deriveShown(idsRef.current, cache.current, now(), unverified.current, partialRef.current, inflight.current > 0);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [version, key, enabled, tick]);
}

// ---- markers: only for features drawn NOW and inside the view ---------------------------------------------------------
export interface MarkerInput { wsp: string; lon: number; lat: number; top: number }
export interface BuildingMarker { wspId: string; lon: number; lat: number; top: number; count: number; /** a DEVELOPMENT identity */ development: boolean }

/** One marker per eligible canonical building, from the features of the drawn tiles only, inside `bbox` only.
 *  `development`: the eligible identities that are development identities (their markers are labelled). */
export function selectMarkers(features: Iterable<MarkerInput>, eligible: ReadonlyMap<string, DiscoveryCard[]>,
  bbox: readonly [number, number, number, number] | null, development: ReadonlySet<string> = new Set()): BuildingMarker[] {
  const out: BuildingMarker[] = [];
  if (!bbox) return out;
  const [w, s, e, n] = bbox;
  const seen = new Set<string>();
  for (const f of features) {
    const cards = eligible.get(f.wsp);
    if (!cards || cards.length === 0 || seen.has(f.wsp)) continue;
    if (!(f.lon >= w && f.lon <= e && f.lat >= s && f.lat <= n)) continue;
    seen.add(f.wsp);
    out.push({ wspId: f.wsp, lon: f.lon, lat: f.lat, top: f.top, count: cards.length, development: development.has(f.wsp) });
  }
  return out;
}

/** Spread markers whose screen positions collide: each keeps its own target, but its button is offset on a ring so
 *  every marker stays separately pointable / tappable. Deterministic (sorted by id). Returns id → [dx, dy]. */
export function spreadOffsets(points: readonly { id: string; x: number; y: number }[], minPx = 34): Map<string, [number, number]> {
  const out = new Map<string, [number, number]>();
  const placed: [number, number][] = [];
  for (const p of [...points].sort((a, b) => (a.id < b.id ? -1 : a.id > b.id ? 1 : 0))) {
    let best: [number, number] = [0, 0];
    const free = (dx: number, dy: number) => placed.every(([x, y]) => Math.hypot(p.x + dx - x, p.y + dy - y) >= minPx);
    if (!free(0, 0)) {
      search: for (let ring = 1; ring <= 4; ring++) {
        const k = 6 * ring;
        for (let i = 0; i < k; i++) {
          const a = (2 * Math.PI * i) / k - Math.PI / 2;
          const dx = Math.cos(a) * minPx * ring, dy = Math.sin(a) * minPx * ring;
          if (free(dx, dy)) { best = [dx, dy]; break search; }
        }
      }
    }
    placed.push([p.x + best[0], p.y + best[1]]);
    out.set(p.id, best);
  }
  return out;
}

// ---- standalone shop points (unlinked shops with a published point) ----------------------------------------------------
export interface ListAnswer<T> { items: T[] | null; state: "ok" | "unavailable" | "refused" | "signed-out" | "idle"; reason: string | null; nextCursor: string | null }
const listOf = <T,>(a: Ask, key: string, parse: (x: unknown) => T | null): ListAnswer<T> => {
  if (a.state === "ok") {
    const raw = a.body[key];
    if (!Array.isArray(raw)) return { items: null, state: "unavailable", reason: "malformed", nextCursor: null };
    return { items: raw.map(parse).filter((x): x is T => x !== null), state: "ok", reason: null, nextCursor: str(a.body.next_cursor) };
  }
  if (a.state === "unavailable") return { items: null, state: "unavailable", reason: a.reason, nextCursor: null };
  if (a.state === "refused") return { items: null, state: "refused", reason: a.code ?? `http-${a.status}`, nextCursor: null };
  return { items: null, state: "signed-out", reason: null, nextCursor: null };
};

export function bboxParam(b: readonly [number, number, number, number]): string | null {
  const [w, s, e, n] = b;
  if (![w, s, e, n].every(Number.isFinite) || e - w > BBOX_MAX_DEG || n - s > BBOX_MAX_DEG || e <= w || n <= s) return null;
  return [w, s, e, n].map((x) => x.toFixed(6)).join(",");
}

export interface ShopFilters { shop_category?: string; product_category?: string; neighbourhood?: string; q?: string; ward?: string }
const filterParams = (f: ShopFilters): [string, string][] =>
  (Object.entries(f) as [string, string | undefined][]).filter((e): e is [string, string] => !!e[1]);

export async function fetchShops(f: ShopFilters, opts: { bbox?: string; cursor?: string; limit?: number } = {}, fetcher: typeof fetch = fetch): Promise<ListAnswer<DiscoveryCard>> {
  const params: [string, string][] = [...filterParams(f), ["limit", String(opts.limit ?? 30)]];
  if (opts.bbox) params.push(["bbox", opts.bbox]);
  if (opts.cursor) params.push(["cursor", opts.cursor]);
  return listOf(await askDiscovery("/shops", params, fetcher), "shops", parseCard);
}

export async function fetchProducts(f: ShopFilters & { shop_id?: string }, opts: { cursor?: string; limit?: number; bbox?: string; ids?: readonly string[] } = {}, fetcher: typeof fetch = fetch): Promise<ListAnswer<ProductCard>> {
  const { shop_id: shopId, ...rest } = f;
  const params: [string, string][] = [...filterParams(rest), ["limit", String(opts.limit ?? 30)]];
  if (shopId) params.push(["shop_id", shopId]);
  if (opts.bbox) params.push(["bbox", opts.bbox]);
  if (opts.cursor) params.push(["cursor", opts.cursor]);
  for (const id of opts.ids ?? []) params.push(["id", id]);
  return listOf(await askDiscovery("/products", params, fetcher), "products", parseProduct);
}

export const PRODUCT_COMPARE_MAX = 4;
/** Up to four products side by side: exactly the chosen ones that are still discoverable, in the chosen order. */
export async function fetchProductCompare(ids: readonly string[], fetcher: typeof fetch = fetch): Promise<ListAnswer<ProductCard>> {
  const chosen = [...new Set(ids)].slice(0, PRODUCT_COMPARE_MAX);
  if (chosen.length === 0) return { items: [], state: "ok", reason: null, nextCursor: null };
  const a = await fetchProducts({}, { ids: chosen, limit: 50 }, fetcher);
  // only what was chosen (an answer never adds a product), in the chosen order
  if (a.items) a.items = a.items.filter((x) => chosen.includes(x.id)).sort((x, y) => chosen.indexOf(x.id) - chosen.indexOf(y.id));
  return a;
}

export interface Neighbourhoods { items: { slug: string; name: string }[] | null; basis: string | null; wards: { available: boolean; reason: string } | null; state: ListAnswer<unknown>["state"]; reason: string | null }
export async function fetchNeighbourhoods(fetcher: typeof fetch = fetch): Promise<Neighbourhoods> {
  const a = await askDiscovery("/neighbourhoods", [], fetcher);
  const l = listOf(a, "neighbourhoods", (x) => { const o = obj(x); return o && str(o.slug) && str(o.name) ? { slug: str(o.slug)!, name: str(o.name)! } : null; });
  const body = a.state === "ok" ? a.body : {};
  const wards = obj(body.wards);
  return { items: l.items, state: l.state, reason: l.reason, basis: str(body.neighbourhood_basis),
           wards: wards ? { available: wards.available === true, reason: str(wards.reason) ?? "" } : null };
}

/** Shops with no CONFIRMED building and a valid published point: standalone points (never building markers). */
export function standalonePoints(cards: readonly DiscoveryCard[] | null): DiscoveryCard[] {
  return (cards ?? []).filter((c) => c.building === null && c.location.status === "mapped" && c.location.lat !== null && c.location.lng !== null);
}

export async function fetchShopDetail(shopId: string, fetcher: typeof fetch = fetch): Promise<{ shop: ShopDetail | null; state: ListAnswer<unknown>["state"]; reason: string | null }> {
  const a = await askDiscovery(`/shops/${encodeURIComponent(shopId)}`, [], fetcher);
  if (a.state === "ok") { const s = parseDetail(a.body.shop); return s ? { shop: s, state: "ok", reason: null } : { shop: null, state: "unavailable", reason: "malformed" }; }
  if (a.state === "unavailable") return { shop: null, state: "unavailable", reason: a.reason };
  if (a.state === "refused") return { shop: null, state: "refused", reason: a.code ?? `http-${a.status}` };
  return { shop: null, state: "signed-out", reason: null };
}

// ---- development-only simulated placements ------------------------------------------------------------------------
export interface SimulatedPlacement { shop_id: string; name: string; lat: number; lng: number; county_code: string | null; label: typeof SIMULATED_PLACEMENT_LABEL }
/** Shown only in a development build that asks for it (VITE_DISCOVERY_DEV_PLACEMENTS=1), never in production. */
export function devPlacementsEnabled(env: { MODE?: string; VITE_DISCOVERY_DEV_PLACEMENTS?: string } = import.meta.env): boolean {
  return env.MODE !== "production" && env.VITE_DISCOVERY_DEV_PLACEMENTS === "1";
}
export async function fetchDevPlacements(bbox: string, fetcher: typeof fetch = fetch): Promise<ListAnswer<SimulatedPlacement>> {
  if (!devPlacementsEnabled()) return { items: null, state: "idle", reason: "disabled", nextCursor: null };
  const a = await askDiscovery("/dev/placements", [["bbox", bbox]], fetcher);
  if (a.state === "ok" && (a.body.simulated !== true || a.body.label !== SIMULATED_PLACEMENT_LABEL)) return { items: null, state: "unavailable", reason: "malformed", nextCursor: null };
  return listOf(a, "placements", (x) => {
    const o = obj(x);
    if (!o || o.label !== SIMULATED_PLACEMENT_LABEL) return null;      // an unlabelled row is never shown
    const id = str(o.shop_id), name = str(o.name), lat = num(o.lat), lng = num(o.lng);
    return id && name && lat !== null && lng !== null ? { shop_id: id, name, lat, lng, county_code: str(o.county_code), label: SIMULATED_PLACEMENT_LABEL } : null;
  });
}

// ---- street exploration and comparison --------------------------------------------------------------------------------
export interface StreetAnswer { shops: StreetCard[]; truncated: boolean; partial: boolean; lengthM: number | null; error: string | null }

/** Shops along a traced centreline (`[lng, lat]` vertices). Never rejects. */
export async function fetchStreet(line: readonly [number, number][], widthM: number, shopCategory: string | null = null,
  fetcher: typeof fetch = fetch): Promise<StreetAnswer> {
  const empty: StreetAnswer = { shops: [], truncated: false, partial: false, lengthM: null, error: null };
  if (!getTelemetryToken()) return { ...empty, error: "signed-out" };
  if (line.length < 2) return { ...empty, error: "line-invalid" };
  const params: [string, string][] = [["line", line.map(([x, y]) => `${x.toFixed(6)},${y.toFixed(6)}`).join(";")], ["width_m", String(widthM)]];
  if (shopCategory) params.push(["shop_category", shopCategory]);
  const a = await askDiscovery("/street", params, fetcher);
  if (a.state === "refused") return { ...empty, error: a.code ?? `http-${a.status}` };
  if (a.state === "signed-out") return { ...empty, error: "signed-out" };
  if (a.state === "unavailable" || !Array.isArray(a.body.shops)) return { ...empty, partial: true, error: a.state === "unavailable" ? a.reason : "malformed" };
  const shops = (a.body.shops as unknown[]).map((raw) => {
    const card = parseCard(raw);
    const st = obj(obj(raw)?.street);
    return card && st && num(st.along_m) !== null ? { ...card, street: { along_m: num(st.along_m)!, offset_m: num(st.offset_m) ?? 0 } } : null;
  }).filter((c): c is StreetCard => c !== null);
  return { shops, truncated: a.body.truncated === true, partial: false, lengthM: num(obj(a.body.street)?.length_m), error: null };
}

export interface CompareAnswer { shops: ComparedShop[]; error: string | null }

export async function fetchCompare(shopIds: readonly string[], fetcher: typeof fetch = fetch): Promise<CompareAnswer> {
  if (!getTelemetryToken() || shopIds.length === 0) return { shops: [], error: "signed-out" };
  const [first, ...rest] = shopIds;
  const a = await askDiscovery(`/compare/${encodeURIComponent(first)}`, rest.map((s) => ["with", s] as [string, string]), fetcher);
  if (a.state !== "ok" || !Array.isArray(a.body.shops)) {
    return { shops: [], error: a.state === "unavailable" ? a.reason : a.state === "refused" ? (a.code ?? `http-${a.status}`) : a.state === "ok" ? "malformed" : a.state };
  }
  const shops = (a.body.shops as unknown[]).map((raw) => {
    const d = parseDetail(raw);
    if (!d) return null;
    const c = obj(obj(raw)?.catalogue) ?? {};
    const pr = obj(c.price_range_cents);
    return {
      ...d,
      catalogue: {
        published_items: num(c.published_items) ?? 0,
        product_categories: Array.isArray(c.product_categories) ? (c.product_categories as unknown[]).filter((x): x is string => typeof x === "string") : [],
        price_range_cents: pr && num(pr.min) !== null && num(pr.max) !== null ? { min: num(pr.min)!, max: num(pr.max)! } : null,
        currency: str(c.currency),
      },
    } satisfies ComparedShop;
  }).filter((s): s is ComparedShop => s !== null);
  return { shops, error: null };
}

/** The shop's page in the Weespas app — its published catalogue and the basket there (the existing customer path). */
export function shopPageUrl(shopId: string): string {
  return `${WEESPAS_WEB_ORIGIN}/trade/shops/${encodeURIComponent(shopId)}`;
}

export function formatRating(r: DiscoveryRating): string {
  if (!r.available) return "Ratings unavailable";
  if (!r.count || r.average === null) return "No verified ratings yet";
  return `${r.average.toFixed(1)} ★ · ${r.count} verified purchase${r.count === 1 ? "" : "s"}`;
}

export function formatPrice(cents: number, currency: string | null): string {
  return `${currency ?? ""} ${(cents / 100).toLocaleString("en-KE", { maximumFractionDigits: 2 })}`.trim();
}

export const SHOP_CATEGORIES = ["butchery", "bakery", "greengrocer", "restaurant", "boutique", "electronics", "shoes", "beauty", "hardware", "pharmacy", "general"] as const;
export const PRODUCT_CATEGORIES: readonly [string, string][] = [
  ["fresh-produce", "Fresh produce"], ["meat-fish", "Meat and fish"], ["bakery-goods", "Bread and baked goods"], ["groceries", "Groceries and household"],
  ["beverages", "Beverages"], ["prepared-food", "Prepared food and meals"], ["clothing", "Clothing"], ["footwear", "Footwear"],
  ["beauty-care", "Beauty and personal care"], ["health", "Health and pharmacy items"], ["electronics-phones", "Electronics and phones"],
  ["home-furniture", "Home and furniture"], ["hardware-tools", "Hardware and tools"], ["stationery-books", "Stationery and books"],
  ["other-products", "Other products"], ["repair-services", "Repairs and maintenance"], ["beauty-services", "Salon and beauty services"],
  ["tailoring-services", "Tailoring and alterations"], ["printing-services", "Printing and photocopy"], ["other-services", "Other services"],
];
