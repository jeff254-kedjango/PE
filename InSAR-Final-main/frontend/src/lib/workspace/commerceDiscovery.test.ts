// M11 / WP-C11 — the client of Commerce's public discovery contract (pe-commerce-discovery/1) in the Twin City.
// SYNTHETIC fixtures only: made-up shops and canonical-form test identities.
import { renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const session: { token: string | null } = { token: "t" };
vi.mock("../telemetry", async (orig) => {
  const actual = await orig<typeof import("../telemetry")>();
  return { ...actual, getTelemetryToken: () => session.token, authHeaders: () => (session.token ? { Authorization: `Bearer ${session.token}` } : {}) };
});

import {
  checkIdentities, fetchCompare, fetchDiscoveryBuildings, fetchStreet, formatRating, isAdmittedActiveBuilding, parseCard,
  useDiscoveryBuildings, type DiscoveryCard,
} from "./commerceDiscovery";

const W1 = "wsp:building:01J0C11TEST0000000000000A1";
const W2 = "wsp:building:01J0C11TEST0000000000000B3";
const W9 = "wsp:building:01J0C11TEST0000000000000C8";
const FORMAT = "pe-commerce-discovery/1";

const raw = (shop: string, wsp: string | null, extra: Record<string, unknown> = {}) => ({
  shop_id: shop, business_id: `biz-${shop}`, trading_name: "Synthetic Traders", name: `Shop ${shop}`, shop_category: "butchery",
  description: null, media: { avatar_url: null, banner_url: null }, location: { status: "mapped", lat: -1.29, lng: 36.78, basis: "shop_published_point" },
  building: wsp ? { wsp_id: wsp, floor: "G", unit: "3", shop_number: null, entrance: null, wayfinding: null } : null,
  neighbourhood: { slug: "kilimani", name: "Kilimani" }, rating: { average: 4.5, count: 2, basis: "verified_purchase", scope: "seller" }, ...extra,
});
const ok = (body: unknown) => ({ ok: true, status: 200, json: async () => body }) as Response;
const admitted = (w: string) => ({ wsp_id: w, kind: "building", status: "active", origin_class: "external_reference", identity: { current: [w] } });

beforeEach(() => { session.token = "t"; });
afterEach(() => vi.restoreAllMocks());

describe("parseCard", () => {
  it("keeps only the contract's fields, and a malformed card is dropped", () => {
    const c = parseCard({ ...raw("s1", W1), stock_qty: 12, credit_limit_cents: 5, legal_name: "X" }) as DiscoveryCard & Record<string, unknown>;
    expect(c.shop_id).toBe("s1");
    expect("stock_qty" in c || "credit_limit_cents" in c || "legal_name" in c).toBe(false);
    expect(parseCard({ name: "no id" })).toBeNull();
    expect(parseCard(null)).toBeNull();
  });

  it("an unrated shop is 'no verified ratings yet', never a zero score", () => {
    const c = parseCard(raw("s1", null, { rating: { average: null, count: 0, basis: "verified_purchase", scope: "seller" } }))!;
    expect(formatRating(c.rating)).toBe("No verified ratings yet");
    expect(formatRating(parseCard(raw("s2", null))!.rating)).toBe("4.5 ★ · 2 verified purchases");
  });
});

describe("fetchDiscoveryBuildings", () => {
  it("keeps every card of each ASKED building, each naming THAT building; nothing placed elsewhere", async () => {
    const fetcher = vi.fn(async () => ok({ format: FORMAT, partial: false, buildings: [
      { wsp_id: W1, shops: [raw("a", W1), raw("b", W1), raw("c", W1)] },
      { wsp_id: W9, shops: [raw("x", W9)] },                // not asked
      { wsp_id: W2, shops: [raw("y", W1)] },                // a card that names another building
    ] }));
    const a = await fetchDiscoveryBuildings([W1, W2, W1], fetcher as unknown as typeof fetch);
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(String((fetcher.mock.calls[0] as unknown[])[0])).toContain(`/insar/discovery/buildings?wsp_id=${encodeURIComponent(W1)}&wsp_id=${encodeURIComponent(W2)}`);
    expect([...a.byWsp.keys()]).toEqual([W1]);
    expect(a.byWsp.get(W1)!.map((c) => c.shop_id)).toEqual(["a", "b", "c"]);
    expect(a.answered.sort()).toEqual([W1, W2].sort());
    expect(a.partial).toBe(false);
  });

  it("a partial or foreign answer is not an answer", async () => {
    for (const body of [{ format: FORMAT, partial: true, buildings: [] }, { format: "other/1", buildings: [] }]) {
      const a = await fetchDiscoveryBuildings([W1], (async () => ok(body)) as unknown as typeof fetch);
      expect(a.partial).toBe(true);
      expect(a.answered).toEqual([]);
    }
  });

  it("asks nothing without a session", async () => {
    session.token = null;
    const fetcher = vi.fn();
    expect((await fetchDiscoveryBuildings([W1], fetcher as unknown as typeof fetch)).byWsp.size).toBe(0);
    expect(fetcher).not.toHaveBeenCalled();
  });
});

describe("the marker rule: the twin confirms an active, admitted, non-simulated building", () => {
  it.each([
    [admitted(W1), true],
    [{ ...admitted(W1), origin_class: "simulated" }, false],
    [{ ...admitted(W1), status: "retired" }, false],
    [{ ...admitted(W1), status: "merged", identity: { current: [W2] } }, false],
    [{ ...admitted(W1), kind: "dwelling" }, false],
    [{ ...admitted(W1), wsp_id: W2 }, false],
    [null, false],
  ])("%j → %s", (asset, expected) => {
    expect(isAdmittedActiveBuilding(asset as never, W1)).toBe(expected);
  });

  it("checkIdentities: 404 is 'not admitted', an outage is 'unverified'", async () => {
    const got = await checkIdentities([W1, W2, W9], async (w) => {
      if (w === W1) return admitted(W1) as never;
      throw Object.assign(new Error("x"), { status: w === W2 ? 404 : 503 });
    });
    expect(Object.fromEntries(got)).toEqual({ [W1]: "admitted", [W2]: "not_admitted", [W9]: "unverified" });
  });
});

describe("useDiscoveryBuildings", () => {
  it("shows only identities the twin confirmed; the others are counted as withheld", async () => {
    const fetchBuildings = vi.fn(async () => ({ byWsp: new Map([[W1, [parseCard(raw("a", W1))!]], [W2, [parseCard(raw("b", W2))!]]]), answered: [W1, W2], partial: false }));
    const check = vi.fn(async (ids: readonly string[]) => new Map(ids.map((w) => [w, w === W1 ? "admitted" : "not_admitted"] as const)));
    const { result } = renderHook(() => useDiscoveryBuildings([W1, W2], `${W1},${W2}`, true, { fetchBuildings, check }));
    await waitFor(() => expect(result.current.byWsp.size).toBe(1));
    expect([...result.current.byWsp.keys()]).toEqual([W1]);
    expect(result.current.withheld).toBe(1);
    expect(check).toHaveBeenCalledWith([W1, W2]);
  });

  it("an answer that arrives after the view moved on is still published (it would never be asked again)", async () => {
    let release: () => void = () => undefined;
    const gate = new Promise<void>((r) => { release = r; });
    const fetchBuildings = vi.fn(async (ids: readonly string[]) => {
      if (ids.includes(W1)) await gate;
      return { byWsp: ids.includes(W1) ? new Map([[W1, [parseCard(raw("a", W1))!]]]) : new Map(), answered: [...ids], partial: false };
    });
    const check = vi.fn(async (ids: readonly string[]) => new Map(ids.map((w) => [w, "not_admitted"] as const)));
    const { result, rerender } = renderHook(({ ids }) => useDiscoveryBuildings(ids, ids.join(","), true, { fetchBuildings, check }),
      { initialProps: { ids: [W1] } });
    await waitFor(() => expect(fetchBuildings).toHaveBeenCalledTimes(1));
    rerender({ ids: [W1, W2] });                                     // the view changes while the first answer is pending
    release();
    await waitFor(() => expect(result.current.withheld).toBe(1));
    expect(result.current.byWsp.size).toBe(0);
  });

  it("does nothing when disabled", async () => {
    const fetchBuildings = vi.fn();
    const { result } = renderHook(() => useDiscoveryBuildings([W1], W1, false, { fetchBuildings: fetchBuildings as never }));
    await new Promise((r) => setTimeout(r, 400));
    expect(fetchBuildings).not.toHaveBeenCalled();
    expect(result.current.byWsp.size).toBe(0);
  });
});

describe("street exploration and comparison", () => {
  it("fetchStreet sends the traced line and keeps the order and the linked / unlinked distinction", async () => {
    const fetcher = vi.fn(async () => ok({ format: FORMAT, truncated: false, street: { length_m: 1650 },
      shops: [{ ...raw("a", W1), street: { along_m: 10, offset_m: 3 } }, { ...raw("b", null), street: { along_m: 400, offset_m: 12 } }] }));
    const a = await fetchStreet([[36.78, -1.2925], [36.795, -1.2925]], 40, "butchery", fetcher as unknown as typeof fetch);
    const url = new URL(String((fetcher.mock.calls[0] as unknown[])[0]), "http://x");
    expect(url.pathname).toMatch(/\/insar\/discovery\/street$/);
    expect(url.searchParams.get("line")).toBe("36.780000,-1.292500;36.795000,-1.292500");
    expect(url.searchParams.get("width_m")).toBe("40");
    expect(url.searchParams.get("shop_category")).toBe("butchery");
    expect(a.shops.map((s) => [s.shop_id, s.building?.wsp_id ?? null])).toEqual([["a", W1], ["b", null]]);
    expect(a.lengthM).toBe(1650);
  });

  it("fetchStreet relays a refusal by its code", async () => {
    const fetcher = async () => ({ ok: false, status: 422, json: async () => ({ detail: { code: "line-too-long" } }) }) as Response;
    expect((await fetchStreet([[1, 2], [3, 4]], 40, null, fetcher as unknown as typeof fetch)).error).toBe("line-too-long");
  });

  it("fetchCompare asks for the first shop with the others", async () => {
    const fetcher = vi.fn(async () => ok({ format: FORMAT, shops: [{ ...raw("a", W1), hours: { state: "open", open_now: true, next_change_at: null },
      fulfilment: { collection_offered: true, delivery_offered: false },
      catalogue: { published_items: 3, product_categories: ["meat-fish"], price_range_cents: { min: 100, max: 900 }, currency: "KES" } }] }));
    const a = await fetchCompare(["a", "b"], fetcher as unknown as typeof fetch);
    expect(String((fetcher.mock.calls[0] as unknown[])[0])).toMatch(/\/insar\/discovery\/compare\/a\?with=b$/);
    expect(a.shops[0].catalogue.price_range_cents).toEqual({ min: 100, max: 900 });
  });
});
