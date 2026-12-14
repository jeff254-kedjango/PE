/**
 * Weespas shops in the buildings of the 3D city (the twin), for the cart markers.
 *
 * A shop is in a building only when commerce attributes it to the building's PERMANENT identity (the shop's `wsp_id`
 * equals the twin building's wsp_id) — never by proximity, never by a study area, never by the property stitch. The
 * question is asked of Weespas (`GET /insar/shops/by-buildings?wsp_id=…`, routers/insar.py), which asks commerce in one
 * bounded read per request; at most BATCH identities go in one request.
 *
 * Requests: identities are asked once per page load (an answer — shops or none — is kept for the identity); a view
 * asks only for the identities in it that were never asked, in as few requests as the batch size allows. A degraded
 * answer (commerce did not answer) is not kept: it is asked again with the next view.
 *
 * INERT without a Weespas session (no telemetry token): nothing is asked and nothing is marked, exactly as the shop
 * pins of the study areas (lib/useShopsOnMap.ts). Never throws.
 */
import { useEffect, useRef, useState } from "react";
import { WEESPAS_API, WEESPAS_WEB_ORIGIN, authHeaders, getTelemetryToken } from "../telemetry";

/** The colour of the cart marker. */
export const SHOP_CART_COLOUR = "#C1121F";
/** The most identities one request carries (Weespas SHOPS_BY_BUILDINGS_MAX = commerce's batch cap). */
export const BATCH = 50;
/** How long a view must hold still before its new identities are asked for. */
export const SETTLE_MS = 300;

export interface BuildingShop {
  shop_id: string;
  name: string;
  category: string | null;
  wsp_id: string;
  business_id?: string;
  floor?: string;
  unit?: string;
  shop_number?: string;
  entrance?: string;
  wayfinding?: string;
}

/** The shop's page in the Weespas app (the customer's view of one shop: its published items and the basket there —
 *  the route the Weespas frontend links a shop by its id with, `shopBasketPath`). */
export function shopProfileUrl(shopId: string): string {
  return `${WEESPAS_WEB_ORIGIN}/trade/shops/${encodeURIComponent(shopId)}`;
}

const OPTIONAL = ["business_id", "floor", "unit", "shop_number", "entrance", "wayfinding"] as const;

/** One row of the answer, or null when it is malformed or names another building than the one it is listed under. */
function parseShop(raw: unknown, building: string): BuildingShop | null {
  if (typeof raw !== "object" || raw === null) return null;
  const r = raw as Record<string, unknown>;
  if (typeof r.shop_id !== "string" || typeof r.name !== "string" || r.wsp_id !== building) return null;
  const shop: BuildingShop = { shop_id: r.shop_id, name: r.name, category: typeof r.category === "string" ? r.category : null, wsp_id: building };
  for (const k of OPTIONAL) if (typeof r[k] === "string" && r[k]) shop[k] = r[k] as string;
  return shop;
}

export interface ShopsAnswer {
  /** Asked identity → its shops (an identity with none is absent). Only identities that were asked can appear. */
  byWsp: Map<string, BuildingShop[]>;
  /** The identities this answer is complete for. */
  answered: string[];
  /** Some identities could not be answered (commerce or Weespas did not answer). */
  partial: boolean;
}

/** Ask Weespas for the shops of these buildings, BATCH identities per request. Never rejects. */
export async function fetchShopsByBuildings(wspIds: readonly string[], fetcher: typeof fetch = fetch): Promise<ShopsAnswer> {
  const out: ShopsAnswer = { byWsp: new Map(), answered: [], partial: false };
  const ids = [...new Set(wspIds)];
  if (!getTelemetryToken() || ids.length === 0) return out;
  const batches: string[][] = [];
  for (let i = 0; i < ids.length; i += BATCH) batches.push(ids.slice(i, i + BATCH));
  await Promise.all(batches.map(async (batch) => {
    try {
      const q = batch.map((w) => `wsp_id=${encodeURIComponent(w)}`).join("&");
      const res = await fetcher(`${WEESPAS_API}/insar/shops/by-buildings?${q}`, { headers: authHeaders() });
      if (!res.ok) { out.partial = true; return; }
      const body = (await res.json()) as unknown;
      const buildings = (body as { buildings?: unknown } | null)?.buildings;
      if (typeof buildings !== "object" || buildings === null || (body as { partial?: unknown }).partial === true) { out.partial = true; return; }
      const asked = new Set(batch);
      for (const [wsp, rows] of Object.entries(buildings as Record<string, unknown>)) {
        if (!asked.has(wsp) || !Array.isArray(rows)) continue;          // only what was asked: nothing is placed elsewhere
        const shops = rows.map((r) => parseShop(r, wsp)).filter((s): s is BuildingShop => s !== null);
        if (shops.length) out.byWsp.set(wsp, shops);
      }
      out.answered.push(...batch);
    } catch {
      out.partial = true;
    }
  }));
  return out;
}

export interface BuildingShops {
  /** Identity → its shops, for every identity answered so far (a stable object until an answer adds to it). */
  byWsp: ReadonlyMap<string, BuildingShop[]>;
  partial: boolean;
}
const NONE: BuildingShops = { byWsp: new Map(), partial: false };

/**
 * The shops of the buildings in view. `wspIds` is the set of permanent identities in view (compare by `key`, its sorted
 * join, so that a re-render with the same set asks nothing). One batched fetch per settled view, for identities never
 * asked before; nothing at all while `enabled` is false or without a session.
 */
export function useBuildingShops(wspIds: readonly string[], key: string, enabled: boolean): BuildingShops {
  const known = useRef(new Map<string, BuildingShop[]>());
  const asked = useRef(new Set<string>());
  const [state, setState] = useState<BuildingShops>(NONE);
  const idsRef = useRef(wspIds);
  idsRef.current = wspIds;

  useEffect(() => {
    if (!enabled || !getTelemetryToken()) return;
    const wanted = idsRef.current.filter((w) => !asked.current.has(w));
    if (wanted.length === 0) return;
    let alive = true;
    const timer = window.setTimeout(() => {
      for (const w of wanted) asked.current.add(w);
      void fetchShopsByBuildings(wanted).then((a) => {
        const answered = new Set(a.answered);
        for (const w of wanted) if (!answered.has(w)) asked.current.delete(w);   // not answered: asked again next view
        let changed = false;
        for (const [w, shops] of a.byWsp) { known.current.set(w, shops); changed = true; }
        if (!alive && !changed) return;
        setState((cur) => (changed || cur.partial !== a.partial ? { byWsp: changed ? new Map(known.current) : cur.byWsp, partial: a.partial } : cur));
      });
    }, SETTLE_MS);
    return () => { alive = false; window.clearTimeout(timer); };
  }, [key, enabled]);

  return enabled ? state : NONE;
}
