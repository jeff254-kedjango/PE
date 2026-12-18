// M11 / WP-C11 — the client of Commerce's public discovery contract (pe-commerce-discovery/1) in the Twin City.
// SYNTHETIC fixtures only: made-up shops and canonical-form test identities. Component tests — not browser evidence.
import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const session: { token: string | null } = { token: "t" };
vi.mock("../telemetry", async (orig) => {
  const actual = await orig<typeof import("../telemetry")>();
  return { ...actual, getTelemetryToken: () => session.token, authHeaders: () => (session.token ? { Authorization: `Bearer ${session.token}` } : {}) };
});
const revoked = vi.fn();
vi.mock("../access", async (orig) => ({ ...(await orig<typeof import("../access")>()), reportAccessRevoked: () => revoked() }));

import {
  DiscoveryCache, askDiscovery, bboxParam, checkIdentity, deriveShown, devPlacementsEnabled, fetchCompare, fetchDevPlacements,
  fetchDiscoveryBuildings, fetchShops, fetchStreet, formatRating, parseCard, selectMarkers, sessionKey, spreadOffsets,
  standalonePoints, useDiscoveryBuildings, verifyIdentity, type BuildingsAnswer, type DiscoveryCard, type IdentityVerdict,
} from "./commerceDiscovery";

const W1 = "wsp:building:01J0C11TEST0000000000000A1";
const W2 = "wsp:building:01J0C11TEST0000000000000B3";
const W9 = "wsp:building:01J0C11TEST0000000000000C8";
const FORMAT = "pe-commerce-discovery/1";

const raw = (shop: string, wsp: string | null, extra: Record<string, unknown> = {}) => ({
  shop_id: shop, business_id: `biz-${shop}`, trading_name: "Synthetic Traders", name: `Shop ${shop}`, shop_category: "butchery",
  description: null, media: { avatar_url: null, banner_url: null }, location: { status: "mapped", lat: -1.29, lng: 36.78, basis: "shop_published_point" },
  building: wsp ? { wsp_id: wsp, floor: "G", unit: "3", shop_number: null, entrance: null, wayfinding: null } : null,
  // the Weespas door's registry verdict on the named building (a card without it is withheld) and the provenance
  ...(wsp ? { building_identity: { state: "eligible", development_data: false } } : {}),
  provenance: { development_data: false, basis: "synthetic_provenance" },
  neighbourhood: { slug: "kilimani", name: "Kilimani" }, rating: { average: 4.5, count: 2, available: true, basis: "verified_purchase", scope: "seller" }, ...extra,
});
const card = (shop: string, wsp: string | null) => parseCard(raw(shop, wsp))!;
const res = (body: unknown, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => body }) as Response;
const asset = (w: string, over: Record<string, unknown> = {}) => ({
  wsp_id: w, kind: "building", status: "active", origin_class: "external_reference",
  admission_record: { present: true, admitted_at: "2026-12-01T00:00:00Z" },
  identity: { wsp_id: w, status: "active", permanent: true, valid_from: null, valid_to: null, current: [w], successors: [] },
  // the twin's server-side verdict for its environment (a production twin, a genuine real-data identity)
  discovery_eligibility: { contract: "pe-twin-discovery-eligibility/1", environment: "production", eligible: true, development_data: false,
    origin_class: "external_reference", origin_allowlist: ["satellite_derived", "field_observation", "external_reference"], evidence_class: "real_data",
    permanent: true, valid_now: true, current_identities: 1, admission_present: true, reasons: [] },
  ...over,
});
const ID = (w: string, over: Record<string, unknown> = {}) => ({ wsp_id: w, status: "active", permanent: true, valid_from: null, valid_to: null, current: [w], ...over });
const jwt = (claims: Record<string, unknown>) => `h.${btoa(JSON.stringify(claims)).replace(/=+$/, "")}.s`;
const ELIGIBLE: IdentityVerdict = { state: "eligible", reason: "confirmed", development: false };
const NO: IdentityVerdict = { state: "ineligible", reason: "inactive" };
const answer = (m: [string, DiscoveryCard[]][], answered: string[], partial = false): BuildingsAnswer => ({ byWsp: new Map(m), answered, partial, reason: partial ? "commerce-timeout" : null });

beforeEach(() => { session.token = jwt({ sub: "u1", sid: "s1", ae: 0 }); revoked.mockClear(); });
afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers(); });

describe("parseCard", () => {
  it("keeps only the contract's fields, and a malformed card is dropped", () => {
    const c = parseCard({ ...raw("s1", W1), stock_qty: 12, credit_limit_cents: 5, legal_name: "X" }) as DiscoveryCard & Record<string, unknown>;
    expect(c.shop_id).toBe("s1");
    expect("stock_qty" in c || "credit_limit_cents" in c || "legal_name" in c).toBe(false);
    expect(parseCard({ name: "no id" })).toBeNull();
    expect(parseCard(null)).toBeNull();
    expect(parseCard([raw("s1", W1)])).toBeNull();
  });

  it("ratings: none yet, a verified score, and UNAVAILABLE (never shown as none)", () => {
    expect(formatRating(card("s2", null).rating)).toBe("4.5 ★ · 2 verified purchases");
    const none = parseCard(raw("s1", null, { rating: { average: null, count: 0, available: true, basis: "verified_purchase", scope: "seller" } }))!;
    expect(formatRating(none.rating)).toBe("No verified ratings yet");
    const unavailable = parseCard(raw("s1", null, { rating: { average: null, count: null, available: false } }))!;
    expect(formatRating(unavailable.rating)).toBe("Ratings unavailable");
    const missing = parseCard(raw("s1", null, { rating: { average: 5, count: 9 } }))!;     // no `available`: not trusted
    expect(missing.rating.available).toBe(false);
  });

  it("an invalid published point is unmapped (no standalone point), a non-canonical building is dropped", () => {
    const c = parseCard(raw("s1", "building-17", { location: { status: "mapped", lat: 200, lng: 36.7 } }))!;
    expect(c.building).toBeNull();
    expect(c.location.status).toBe("unmapped");
  });
});

describe("the twin's independent identity verification — FAIL CLOSED", () => {
  it("an active, admitted, non-simulated building that is its own current identity is eligible", () => {
    expect(verifyIdentity(asset(W1), W1)).toEqual(ELIGIBLE);
  });

  const cases: [string, unknown, string][] = [
    ["not an object", null, "malformed"],
    ["an array", [asset(W1)], "malformed"],
    ["a string", "active", "malformed"],
    ["another identity", asset(W2), "other-identity"],
    ["not a building", asset(W1, { kind: "building_part" }), "not-building"],
    ["kind missing", asset(W1, { kind: undefined }), "not-building"],
    ["retired", asset(W1, { status: "retired" }), "inactive"],
    ["demolished / withdrawn", asset(W1, { status: "demolished" }), "inactive"],
    ["status missing", asset(W1, { status: undefined }), "inactive"],
    ["simulated origin without the twin's development verdict", asset(W1, { origin_class: "simulated" }), "eligibility-malformed"],
    ["origin missing", asset(W1, { origin_class: undefined }), "origin-missing"],
    ["origin unknown", asset(W1, { origin_class: "rumour" }), "origin-unknown"],
    ["no admission record", asset(W1, { admission_record: { present: false, admitted_at: null } }), "not-admitted"],
    ["admission record missing", asset(W1, { admission_record: undefined }), "admission-unknown"],
    ["admission record malformed", asset(W1, { admission_record: { present: "yes" } }), "admission-unknown"],
    ["identity missing", asset(W1, { identity: undefined }), "identity-missing"],
    ["identity of another", asset(W1, { identity: ID(W2, { current: [W1] }) }), "identity-other"],
    ["identity ended", asset(W1, { identity: ID(W1, { status: "merged", current: [W2] }) }), "identity-inactive"],
    ["identity.current missing", asset(W1, { identity: ID(W1, { current: undefined }) }), "identity-current-malformed"],
    ["identity.current not an array", asset(W1, { identity: ID(W1, { current: W1 }) }), "identity-current-malformed"],
    ["identity.current empty", asset(W1, { identity: ID(W1, { current: [] }) }), "identity-current-empty"],
    ["identity.current malformed entries", asset(W1, { identity: ID(W1, { current: [W1, 7] }) }), "identity-current-malformed"],
    ["identity.current not itself", asset(W1, { identity: ID(W1, { current: [W2] }) }), "not-own-current"],
  ];
  it.each(cases)("%s → no marker", (_label, body, reason) => {
    expect(verifyIdentity(body, W1)).toEqual({ state: "ineligible", reason });
  });

  it("a non-canonical identity is never asked about", async () => {
    const fetcher = vi.fn();
    expect(await checkIdentity("m4cand:abc:123", fetcher as never)).toEqual({ state: "ineligible", reason: "not-canonical" });
    expect(fetcher).not.toHaveBeenCalled();
  });

  it("404 is unresolved (ineligible); an outage, a 5xx, non-JSON and a timeout are unverified — never a yes", async () => {
    expect(await checkIdentity(W1, (async () => res({ error: {} }, 404)) as never)).toEqual({ state: "ineligible", reason: "unresolved" });
    expect((await checkIdentity(W1, (async () => res({}, 503)) as never)).state).toBe("unverified");
    expect((await checkIdentity(W1, (async () => { throw new TypeError("net"); }) as never)).reason).toBe("twin-unreachable");
    expect((await checkIdentity(W1, (async () => ({ ok: true, status: 200, json: async () => { throw new Error("x"); } })) as never)).reason).toBe("twin-malformed");
    const hang = ((_u: string, init: RequestInit) => new Promise((_r, rej) => init.signal!.addEventListener("abort", () => rej(Object.assign(new Error("a"), { name: "AbortError" }))))) as never;
    expect(await checkIdentity(W1, hang, 20)).toEqual({ state: "unverified", reason: "twin-timeout" });
    expect(await checkIdentity(W1, (async () => res(asset(W1))) as never)).toEqual(ELIGIBLE);
  });
});

describe("Weespas only — never Commerce, never a Commerce token", () => {
  it("every discovery request goes to the Weespas door with the telemetry token", async () => {
    const urls: string[] = [];
    const fetcher = vi.fn(async (u: string, init: RequestInit) => {
      urls.push(u);
      expect((init.headers as Record<string, string>).Authorization).toBe(`Bearer ${session.token}`);
      return res({ format: FORMAT, shops: [], buildings: [], partial: false, status: "ok" });
    });
    await fetchShops({ q: "steak" }, {}, fetcher as never);
    await fetchDiscoveryBuildings([W1], fetcher as never);
    await fetchCompare(["s1", "s2"], fetcher as never);
    await fetchStreet([[36.78, -1.29], [36.79, -1.29]], 40, null, fetcher as never);
    expect(urls.every((u) => u.includes("/insar/discovery/"))).toBe(true);
    expect(urls.some((u) => /\/api\/v1\/discovery|:8003/.test(u))).toBe(false);
  });

  it("an explicit unavailable answer is unavailable, never an empty list", async () => {
    const down = (async () => res({ format: FORMAT, shops: null, partial: true, status: "unavailable", reason: "commerce-timeout" })) as never;
    const a = await fetchShops({}, {}, down);
    expect(a).toEqual({ items: null, state: "unavailable", reason: "commerce-timeout", nextCursor: null });
    const b = await fetchDiscoveryBuildings([W1], (async () => res({ format: FORMAT, buildings: null, partial: true, status: "unavailable", reason: "commerce-timeout" })) as never);
    expect(b.partial).toBe(true);
    expect(b.answered).toEqual([]);                           // nothing is taken as "no shops here"
    expect(b.reason).toBe("commerce-timeout");
    const st = await fetchStreet([[36.78, -1.29], [36.79, -1.29]], 40, null, down);
    expect(st.partial).toBe(true);
  });

  it("a slow Weespas is a bounded timeout; a refused ward filter is reported as refused (409)", async () => {
    const hang = ((_u: string, init: RequestInit) => new Promise((_r, rej) => init.signal!.addEventListener("abort", () => rej(Object.assign(new Error("a"), { name: "AbortError" }))))) as never;
    expect(await askDiscovery("/shops", [], hang, 20)).toEqual({ state: "unavailable", reason: "weespas-timeout" });
    const ward = await fetchShops({ ward: "x" }, {}, (async () => res({ detail: { code: "ward-boundaries-unavailable" } }, 409)) as never);
    expect(ward.state).toBe("refused");
    expect(ward.reason).toBe("ward-boundaries-unavailable");
  });

  it("a 401 from the door ends the session client-side", async () => {
    expect(await askDiscovery("/shops", [], (async () => res({ detail: "x" }, 401)) as never)).toEqual({ state: "signed-out" });
    expect(revoked).toHaveBeenCalled();
  });
});

describe("the session-scoped cache", () => {
  it("the key is sub + sid + epoch; another session / epoch / token drops everything", () => {
    expect(sessionKey(jwt({ sub: "u1", sid: "s1", ae: 0 }))).toBe("u1:s1:0");
    expect(sessionKey(jwt({ sub: "u1", sid: "s1", ae: 1 }))).toBe("u1:s1:1");
    expect(sessionKey(null)).toBeNull();
    const c = new DiscoveryCache(1000);
    c.bind("u1:s1:0");
    c.cards.set(W1, { value: [card("a", W1)], at: 0 });
    c.setVerdict(W1, ELIGIBLE, 0);
    expect(c.bind("u1:s1:0")).toBe(false);
    expect(c.verdictOf(W1, 10)).toEqual(ELIGIBLE);
    expect(c.bind("u1:s1:1")).toBe(true);                      // epoch rotated
    expect(c.verdictOf(W1, 10)).toBeUndefined();
    expect(c.cardsOf(W1, 10)).toBeUndefined();
  });

  it("entries expire after the TTL; an unverified answer is never cached; a changed verdict drops the cards", () => {
    const c = new DiscoveryCache(1000);
    c.bind("k");
    c.cards.set(W1, { value: [card("a", W1)], at: 0 });
    c.setVerdict(W1, ELIGIBLE, 0);
    expect(c.verdictOf(W1, 999)).toEqual(ELIGIBLE);
    expect(c.verdictOf(W1, 1000)).toBeUndefined();            // expired: not eligible
    c.setVerdict(W1, { state: "unverified", reason: "twin-timeout" }, 1);
    expect(c.verdicts.has(W1)).toBe(false);
    c.setVerdict(W1, ELIGIBLE, 2);
    c.setVerdict(W1, NO, 3);                                   // withdrawn
    expect(c.cardsOf(W1, 3)).toBeUndefined();
  });

  it("deriveShown: only VISIBLE identities, only fresh ELIGIBLE verdicts; the rest withheld / unverified", () => {
    const c = new DiscoveryCache(1000);
    c.bind("k");
    for (const w of [W1, W2, W9]) c.cards.set(w, { value: [card(`s-${w.slice(-2)}`, w)], at: 0 });
    c.setVerdict(W1, ELIGIBLE, 0);
    c.setVerdict(W2, NO, 0);
    const shown = deriveShown([W1, W2], c, 10, new Set(), { on: false, reason: null }, false);
    expect([...shown.byWsp.keys()]).toEqual([W1]);            // W9 is cached but not visible: nothing for it
    expect(shown.withheld).toBe(1);
    for (const w of [W1, W2, W9]) c.cards.set(w, { value: [card(`s-${w.slice(-2)}`, w)], at: 1400 });   // cards renewed
    const later = deriveShown([W1, W2, W9], c, 1500, new Set([W9]), { on: false, reason: null }, false);
    expect(later.byWsp.size).toBe(0);                          // expired verdicts are not eligible
    expect(later.withheld).toBe(3);
    expect(later.unverified).toBe(3);
  });
});

describe("markers: drawn features in view only, one per building", () => {
  const eligible = new Map([[W1, [card("a", W1), card("b", W1), card("c", W1)]], [W2, [card("d", W2)]]]);
  it("one marker per eligible canonical building with the count of its shops; never outside the view, never for cached-only data", () => {
    const features = [
      { wsp: W1, lon: 36.780, lat: -1.290, top: 10 }, { wsp: W1, lon: 36.780, lat: -1.290, top: 10 },   // the same building in two tiles
      { wsp: W2, lon: 37.5, lat: -1.0, top: 5 },                                                      // off the view
      { wsp: W9, lon: 36.781, lat: -1.291, top: 5 },                                                  // not eligible
    ];
    const m = selectMarkers(features, eligible, [36.7, -1.4, 36.9, -1.2]);
    expect(m).toEqual([{ wspId: W1, lon: 36.78, lat: -1.29, top: 10, count: 3, development: false }]);
    expect(selectMarkers(features, eligible, [36.7, -1.4, 36.9, -1.2], new Set([W1]))[0].development).toBe(true);
    expect(selectMarkers(features, eligible, null)).toEqual([]);
    expect(selectMarkers([], eligible, [36.7, -1.4, 36.9, -1.2])).toEqual([]);       // eligible but not drawn: no marker
  });

  it("colliding markers are spread so each keeps its own pointable button", () => {
    const off = spreadOffsets([{ id: "b", x: 100, y: 100 }, { id: "a", x: 101, y: 100 }, { id: "c", x: 300, y: 300 }], 34);
    expect(off.get("a")).toEqual([0, 0]);
    const [dx, dy] = off.get("b")!;
    expect(Math.hypot(100 + dx - 101, 100 + dy - 100)).toBeGreaterThanOrEqual(34);
    expect(off.get("c")).toEqual([0, 0]);
  });
});

describe("standalone points and simulated development placements", () => {
  it("only unlinked shops with a valid published point become standalone points", () => {
    const cards = [card("linked", W1), card("free", null), parseCard(raw("nopoint", null, { location: { status: "unmapped", lat: null, lng: null } }))!];
    expect(standalonePoints(cards).map((c) => c.shop_id)).toEqual(["free"]);
    expect(standalonePoints(null)).toEqual([]);
  });

  it("the bbox must be small enough for the contract", () => {
    expect(bboxParam([36.7, -1.4, 36.9, -1.2])).toBe("36.700000,-1.400000,36.900000,-1.200000");
    expect(bboxParam([36, -2, 37, -1])).toBeNull();
  });

  it("simulated placements: development builds that ask for them only; unlabelled rows never shown", async () => {
    expect(devPlacementsEnabled({ MODE: "production", VITE_DISCOVERY_DEV_PLACEMENTS: "1" })).toBe(false);
    expect(devPlacementsEnabled({ MODE: "development" })).toBe(false);
    expect(devPlacementsEnabled({ MODE: "development", VITE_DISCOVERY_DEV_PLACEMENTS: "1" })).toBe(true);
    vi.stubEnv("VITE_DISCOVERY_DEV_PLACEMENTS", "1");
    const body = { format: FORMAT, simulated: true, label: "simulated_development_placement", partial: false, status: "ok", placements: [
      { shop_id: "d1", name: "Dev Butcher", lat: -1.29, lng: 36.78, county_code: "KE-30", label: "simulated_development_placement" },
      { shop_id: "d2", name: "Unlabelled", lat: -1.29, lng: 36.78 }] };
    const a = await fetchDevPlacements("1,2,3,4", (async () => res(body)) as never);
    expect(a.items?.map((p) => [p.shop_id, p.label])).toEqual([["d1", "simulated_development_placement"]]);
    const bad = await fetchDevPlacements("1,2,3,4", (async () => res({ ...body, simulated: false })) as never);
    expect(bad.items).toBeNull();
    vi.unstubAllEnvs();
  });
});

describe("useDiscoveryBuildings", () => {
  const deps = (fetchBuildings: (ids: readonly string[]) => Promise<BuildingsAnswer>, check: (w: string) => Promise<IdentityVerdict>, extra = {}) =>
    ({ fetchBuildings: fetchBuildings as never, check, session: () => sessionKey(), ...extra });

  it("shows only identities the twin confirmed; the others are counted as withheld", async () => {
    const fetchBuildings = vi.fn(async () => answer([[W1, [card("a", W1)]], [W2, [card("b", W2)]]], [W1, W2]));
    const check = vi.fn(async (w: string) => (w === W1 ? ELIGIBLE : NO));
    const { result } = renderHook(() => useDiscoveryBuildings([W1, W2], `${W1},${W2}`, true, deps(fetchBuildings, check)));
    await waitFor(() => expect(result.current.byWsp.size).toBe(1));
    expect([...result.current.byWsp.keys()]).toEqual([W1]);
    expect(result.current.withheld).toBe(1);
    expect(check.mock.calls.map((c) => c[0]).sort()).toEqual([W1, W2]);
  });

  it("an answer that arrives after the view moved is merged, and the shown set follows the CURRENT view (no stale overwrite)", async () => {
    let release: () => void = () => undefined;
    const gate = new Promise<void>((r) => { release = r; });
    const fetchBuildings = vi.fn(async (ids: readonly string[]) => {
      if (ids.includes(W1)) await gate;
      return answer(ids.includes(W1) ? [[W1, [card("a", W1)]]] : [[W2, [card("b", W2)]]], [...ids]);
    });
    const check = vi.fn(async () => ELIGIBLE);
    const { result, rerender } = renderHook(({ ids }) => useDiscoveryBuildings(ids, ids.join(","), true, deps(fetchBuildings, check)),
      { initialProps: { ids: [W1] } });
    await waitFor(() => expect(fetchBuildings).toHaveBeenCalledTimes(1));
    rerender({ ids: [W2] });                                   // the view moves while W1's answer is pending
    await waitFor(() => expect([...result.current.byWsp.keys()]).toEqual([W2]));
    release();
    await waitFor(() => expect(check).toHaveBeenCalledWith(W1));
    await new Promise((r) => setTimeout(r, 50));
    expect([...result.current.byWsp.keys()]).toEqual([W2]);   // W1 (no longer visible) creates nothing
    rerender({ ids: [W1, W2] });                               // back in view: the merged answer is used, not asked again
    await waitFor(() => expect(result.current.byWsp.size).toBe(2));
    expect(fetchBuildings).toHaveBeenCalledTimes(2);
  });

  it("a withdrawn identity stops being eligible on an open page (revalidation)", async () => {
    let state: IdentityVerdict = ELIGIBLE;
    const fetchBuildings = vi.fn(async (ids: readonly string[]) => answer([[W1, [card("a", W1)]]], [...ids]));
    const check = vi.fn(async () => state);
    const { result } = renderHook(() => useDiscoveryBuildings([W1], W1, true, deps(fetchBuildings, check, { revalidateMs: 700 })));
    await waitFor(() => expect(result.current.byWsp.size).toBe(1));
    state = { state: "ineligible", reason: "inactive" };       // the twin retires / withdraws it
    await waitFor(() => expect(result.current.byWsp.size).toBe(0), { timeout: 4000 });
    await waitFor(() => expect(result.current.withheld).toBe(1), { timeout: 4000 });
    expect(result.current.byWsp.size).toBe(0);
  });

  it("a twin timeout is unverified: no marker, counted, asked again", async () => {
    const fetchBuildings = vi.fn(async (ids: readonly string[]) => answer([[W1, [card("a", W1)]]], [...ids]));
    const check = vi.fn(async (): Promise<IdentityVerdict> => ({ state: "unverified", reason: "twin-timeout" }));
    const { result } = renderHook(() => useDiscoveryBuildings([W1], W1, true, deps(fetchBuildings, check, { revalidateMs: 700 })));
    await waitFor(() => expect(result.current.unverified).toBe(1));
    expect(result.current.byWsp.size).toBe(0);
    await waitFor(() => expect(check.mock.calls.length).toBeGreaterThan(1), { timeout: 4000 });
  });

  it("a Commerce timeout is partial (explicit), not 'no shops'", async () => {
    const fetchBuildings = vi.fn(async () => answer([], [], true));
    const { result } = renderHook(() => useDiscoveryBuildings([W1], W1, true, deps(fetchBuildings, vi.fn())));
    await waitFor(() => expect(result.current.partial).toBe(true));
    expect(result.current.reason).toBe("commerce-timeout");
  });

  it("a new session / epoch drops every cached answer of the old one", async () => {
    const fetchBuildings = vi.fn(async (ids: readonly string[]) => answer([[W1, [card("a", W1)]]], [...ids]));
    const check = vi.fn(async () => ELIGIBLE);
    const { result, rerender } = renderHook(({ k }) => useDiscoveryBuildings([W1], `${W1}|${k}`, true, deps(fetchBuildings, check)), { initialProps: { k: 0 } });
    await waitFor(() => expect(result.current.byWsp.size).toBe(1));
    session.token = jwt({ sub: "u1", sid: "s1", ae: 1 });      // epoch rotated
    act(() => rerender({ k: 1 }));
    expect(result.current.byWsp.size).toBe(0);                 // nothing of the old session shows meanwhile
    await waitFor(() => expect(fetchBuildings).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(check).toHaveBeenCalledTimes(2));
  });

  it("does nothing when disabled or signed out", async () => {
    const fetchBuildings = vi.fn();
    const { result } = renderHook(() => useDiscoveryBuildings([W1], W1, false, { fetchBuildings: fetchBuildings as never }));
    session.token = null;
    const { result: r2 } = renderHook(() => useDiscoveryBuildings([W1], W1, true, { fetchBuildings: fetchBuildings as never }));
    await new Promise((r) => setTimeout(r, 400));
    expect(fetchBuildings).not.toHaveBeenCalled();
    expect(result.current.byWsp.size).toBe(0);
    expect(r2.current.byWsp.size).toBe(0);
  });
});
