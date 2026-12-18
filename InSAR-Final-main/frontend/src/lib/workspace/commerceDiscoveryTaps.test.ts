// WP-C11 (2026-12-17) — the strengthened identity verification, THE TWO-TAP RULE and synthetic provenance in the Twin
// client. SYNTHETIC fixtures only (made-up shops, canonical-form test identities, hand-written twin answers). Unit /
// component tests — not browser evidence, and a development identity here is never genuine linked-shop evidence.
import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const session: { token: string | null } = { token: "t" };
vi.mock("../telemetry", async (orig) => {
  const actual = await orig<typeof import("../telemetry")>();
  return { ...actual, getTelemetryToken: () => session.token, authHeaders: () => (session.token ? { Authorization: `Bearer ${session.token}` } : {}) };
});

import {
  DEVELOPMENT_LABEL, DiscoveryCache, PROVENANCE_UNKNOWN_LABEL, deriveShown, fetchDiscoveryBuildings, fetchProductCompare, fetchProducts,
  fetchShops, parseCard, parseProduct, provenanceLabel, selectMarkers, standalonePoints, useDiscoveryBuildings, verifyIdentity, whereNote,
  type BuildingsAnswer, type DiscoveryCard, type IdentityVerdict,
} from "./commerceDiscovery";

const W1 = "wsp:building:01J0C11TEST0000000000000A1";
const W2 = "wsp:building:01J0C11TEST0000000000000B3";
const W3 = "wsp:building:01J0C11TEST0000000000000C8";
const FORMAT = "pe-commerce-discovery/1";
const NOW = Date.parse("2026-12-17T12:00:00Z");
const REAL = ["satellite_derived", "field_observation", "external_reference"];
const res = (body: unknown, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => body }) as Response;
const jwt = (claims: Record<string, unknown>) => `h.${btoa(JSON.stringify(claims)).replace(/=+$/, "")}.s`;

type Over = Record<string, unknown>;
/** A twin answer: `tap` is the TWIN's environment; `dev` a development identity (origin simulated, flagged). */
const asset = (w: string, { tap = "production", dev = false, identity = {}, eligibility = {}, ...over }: { tap?: string; dev?: boolean; identity?: Over; eligibility?: Over } & Over = {}) => ({
  wsp_id: w, kind: "building", status: "active", origin_class: dev ? "simulated" : "external_reference",
  admission_record: { present: true, admitted_at: "2026-12-01T00:00:00Z" },
  identity: { wsp_id: w, status: "active", permanent: true, valid_from: null, valid_to: null, current: [w], successors: [], ...identity },
  discovery_eligibility: { contract: "pe-twin-discovery-eligibility/1", environment: tap, eligible: true, development_data: dev,
    origin_class: dev ? "simulated" : "external_reference", origin_allowlist: tap === "development" ? [...REAL, "simulated"] : REAL,
    evidence_class: dev ? "artificial_test_fixture" : "real_data", permanent: true, valid_now: true, current_identities: 1, admission_present: true, reasons: [], ...eligibility },
  ...over,
});
const raw = (shop: string, wsp: string | null, extra: Over = {}) => ({
  shop_id: shop, business_id: `biz-${shop}`, trading_name: "Synthetic Traders", name: `Shop ${shop}`, shop_category: "butchery", description: null,
  media: { avatar_url: null, banner_url: null }, location: { status: "mapped", lat: -1.29, lng: 36.78, basis: "shop_published_point" },
  building: wsp ? { wsp_id: wsp, floor: "G", unit: null, shop_number: null, entrance: null, wayfinding: null } : null,
  ...(wsp ? { building_identity: { state: "eligible", development_data: true } } : {}),
  neighbourhood: null, rating: { average: null, count: 0, available: true, basis: "verified_purchase", scope: "seller" },
  provenance: { development_data: true, basis: "synthetic_provenance" }, ...extra,
});
const card = (shop: string, wsp: string | null, extra: Over = {}) => parseCard(raw(shop, wsp, extra))!;

beforeEach(() => { session.token = jwt({ sub: "u1", sid: "s1", ae: 0 }); });
afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers(); });

describe("verifyIdentity — the full lifecycle", () => {
  it("a genuine identity answered by a production twin is eligible and not development data", () => {
    expect(verifyIdentity(asset(W1), W1, NOW)).toEqual({ state: "eligible", reason: "confirmed", development: false });
  });

  const lifecycle: [string, unknown, string][] = [
    ["provisional (permanent false)", asset(W1, { identity: { permanent: false } }), "not-permanent"],
    ["permanent missing", asset(W1, { identity: { permanent: undefined } }), "not-permanent"],
    ["expired (end date in the past)", asset(W1, { identity: { valid_to: "2026-12-16" } }), "expired"],
    ["expired (ends today)", asset(W1, { identity: { valid_to: "2026-12-17" } }), "expired"],
    ["expired (end instant passed)", asset(W1, { identity: { valid_to: "2026-12-17T11:59:59Z" } }), "expired"],
    ["unreadable end", asset(W1, { identity: { valid_to: "sometime" } }), "validity-unknown"],
    ["not yet valid", asset(W1, { identity: { valid_from: "2027-01-01" } }), "not-yet-valid"],
    ["unreadable start", asset(W1, { identity: { valid_from: 20260101 } }), "validity-unknown"],
    ["zero current identities", asset(W1, { identity: { current: [] } }), "identity-current-empty"],
    ["several current identities", asset(W1, { identity: { current: [W1, W2] } }), "ambiguous-current-identity"],
    ["the same identity twice", asset(W1, { identity: { current: [W1, W1] } }), "ambiguous-current-identity"],
    ["another current identity", asset(W1, { identity: { current: [W2] } }), "not-own-current"],
    ["no eligibility verdict", asset(W1, { discovery_eligibility: undefined }), "eligibility-missing"],
    ["another eligibility contract", asset(W1, { eligibility: { contract: "x/1" } }), "eligibility-missing"],
    ["verdict says no", asset(W1, { eligibility: { eligible: false, reasons: ["expired"] } }), "twin-refused"],
    ["verdict not a boolean", asset(W1, { eligibility: { eligible: "yes" } }), "eligibility-malformed"],
    ["unknown environment", asset(W1, { eligibility: { environment: "staging" } }), "eligibility-malformed"],
    ["verdict about another origin", asset(W1, { eligibility: { origin_class: "field_observation" } }), "eligibility-malformed"],
    ["development flag missing", asset(W1, { eligibility: { development_data: undefined } }), "eligibility-malformed"],
    ["origin not on the allowlist", asset(W1, { eligibility: { origin_allowlist: ["field_observation"] } }), "origin-not-allowlisted"],
    ["verdict inconsistent with the identity", asset(W1, { eligibility: { current_identities: 2 } }), "eligibility-inconsistent"],
    ["a candidate id as the identity", asset("m4cand:9a014dfc261d:c97031fbfb0c2bced71c"), "other-identity"],
  ];
  it.each(lifecycle)("%s → withheld", (_l, body, reason) => {
    expect(verifyIdentity(body, W1, NOW)).toEqual({ state: "ineligible", reason });
  });

  it("an open-ended, already started validity period is current", () => {
    expect(verifyIdentity(asset(W1, { identity: { valid_from: "2020-01-01", valid_to: "2026-12-18" } }), W1, NOW).state).toBe("eligible");
  });

  it("a candidate id presented as a permanent identity is refused before anything is read", () => {
    const cand = "m4cand:9a014dfc261d:c97031fbfb0c2bced71c";
    expect(verifyIdentity(asset(cand), cand, NOW)).toEqual({ state: "ineligible", reason: "not-canonical" });
  });
});

describe("THE TWO TAPS — decided by the twin's environment, never by this client", () => {
  it("DEVELOPMENT tap: a development identity is eligible and flagged development data", () => {
    expect(verifyIdentity(asset(W1, { tap: "development", dev: true }), W1, NOW)).toEqual({ state: "eligible", reason: "confirmed", development: true });
    // a genuine identity served by a development twin is eligible and NOT flagged
    expect(verifyIdentity(asset(W1, { tap: "development" }), W1, NOW)).toEqual({ state: "eligible", reason: "confirmed", development: false });
    // a non-simulated origin the twin flags as development data (a non-real admission) keeps the flag
    expect(verifyIdentity(asset(W1, { tap: "development", eligibility: { development_data: true } }), W1, NOW).development).toBe(true);
  });

  it("PRODUCTION tap: the same development identity is refused — and a production twin can never be made to admit one", () => {
    // what a production twin answers for it: eligible false
    expect(verifyIdentity(asset(W1, { tap: "production", dev: true, eligibility: { eligible: false, reasons: ["development-identity-refused"] } }), W1, NOW))
      .toEqual({ state: "ineligible", reason: "simulated" });
    // a forged / inconsistent answer: production + eligible + simulated → refused here too
    expect(verifyIdentity(asset(W1, { tap: "production", dev: true, eligibility: { origin_allowlist: [...REAL, "simulated"] } }), W1, NOW))
      .toEqual({ state: "ineligible", reason: "simulated" });
    expect(verifyIdentity(asset(W1, { tap: "production", eligibility: { development_data: true } }), W1, NOW)).toEqual({ state: "ineligible", reason: "simulated" });
  });

  it("origins on no allowlist are refused on both taps", () => {
    for (const origin of ["derived", "unavailable", "rumour"]) {
      for (const tap of ["production", "development"]) {
        const a = asset(W1, { tap, origin_class: origin, eligibility: { origin_class: origin, origin_allowlist: [...REAL, origin] } });
        expect(verifyIdentity(a, W1, NOW)).toEqual({ state: "ineligible", reason: "origin-unknown" });
      }
    }
  });
});

describe("synthetic provenance survives the client and is labelled", () => {
  it("cards and products keep the indicator; absent or malformed is UNKNOWN, never genuine", () => {
    expect(card("s", null).provenance).toEqual({ development_data: true });
    expect(card("s", null, { provenance: { development_data: false } }).provenance).toEqual({ development_data: false });
    for (const p of [undefined, null, {}, { development_data: "false" }, { development_data: 0 }, "genuine"]) {
      expect(card("s", null, { provenance: p }).provenance).toEqual({ development_data: null });
    }
    expect(provenanceLabel({ development_data: true })).toBe(DEVELOPMENT_LABEL);
    expect(provenanceLabel({ development_data: null })).toBe(PROVENANCE_UNKNOWN_LABEL);
    expect(provenanceLabel(undefined)).toBe(PROVENANCE_UNKNOWN_LABEL);
    expect(provenanceLabel({ development_data: false })).toBeNull();
    const product = (extra: Over, shopExtra: Over = {}) => parseProduct({ id: "p1", shop_id: "s", business_id: "biz-s", title: "Item", media_urls: [], currency: "KES",
      price_cents: 100, effective_price_cents: 100, in_stock: true, has_variants: false, shop: raw("s", null, shopExtra), ...extra })!;
    expect(product({ provenance: { development_data: false } }, { provenance: { development_data: false } }).provenance).toEqual({ development_data: false });
    expect(product({ provenance: { development_data: true } }, { provenance: { development_data: false } }).provenance).toEqual({ development_data: true });
    // a genuine listing in a DEVELOPMENT shop is development data
    expect(product({ provenance: { development_data: false } }).provenance).toEqual({ development_data: true });
    expect(product({}, { provenance: { development_data: false } }).provenance).toEqual({ development_data: null });
  });

  it("the Weespas door is asked with the contract's parameters (product ids, bbox, cursor) and answers keep the indicator", async () => {
    const urls: string[] = [];
    const fetcher = (async (url: string) => {
      urls.push(String(url));
      return res({ format: FORMAT, partial: false, status: "ok", next_cursor: "c2", shops: [raw("a", null)],
        products: [{ id: "p2", shop_id: "a", title: "Two", shop: raw("a", null), provenance: { development_data: true } },
                   { id: "p1", shop_id: "a", title: "One", shop: raw("a", null, { provenance: { development_data: false } }), provenance: { development_data: false } }] });
    }) as never;
    const shops = await fetchShops({ q: "x" }, { bbox: "1,2,3,4", cursor: "c1", limit: 20 }, fetcher);
    expect(shops.nextCursor).toBe("c2");
    expect(shops.items![0].provenance.development_data).toBe(true);
    expect(new URL(urls[0], "http://weespas.test").searchParams.toString()).toBe("q=x&limit=20&bbox=1%2C2%2C3%2C4&cursor=c1");
    const cmp = await fetchProductCompare(["p1", "p2", "p1", "p3", "p4", "p5"], fetcher);
    expect(new URL(urls[1], "http://weespas.test").searchParams.getAll("id")).toEqual(["p1", "p2", "p3", "p4"]);          // deduplicated, at most four
    expect(cmp.items!.map((p) => [p.id, p.provenance.development_data])).toEqual([["p1", false], ["p2", true]]);   // the chosen order
    await fetchProducts({ shop_id: "a", product_category: "meat-fish" }, { cursor: "c9" }, fetcher);
    expect(new URL(urls[2], "http://weespas.test").searchParams.toString()).toBe("product_category=meat-fish&limit=30&shop_id=a&cursor=c9");
  });
});

describe("a card says 'in a building' only when the registry confirmed it", () => {
  it("eligible keeps the building; withheld / unverified / unverdicted associations are removed and said so", () => {
    const ok = card("a", W1);
    expect(ok.building?.wsp_id).toBe(W1);
    expect(ok.link).toEqual({ state: "eligible", development: true, reason: null });
    expect(whereNote(ok)).toMatch(/development identity, confirmed by the twin/);
    expect(whereNote(card("g", W1, { building_identity: { state: "eligible", development_data: false } }))).toBe("In a building (linked and confirmed by the twin)");
    const held = card("b", null, { building_identity: { state: "ineligible", reason: "inactive" } });
    expect(held.building).toBeNull();
    expect(whereNote(held)).toMatch(/withheld — the twin did not confirm/);
    const unv = card("c", null, { building_identity: { state: "unverified", reason: "twin-timeout" } });
    expect(unv.link?.state).toBe("unverified");
    expect(whereNote(unv)).toMatch(/could not be checked/);
    // a card that names a building WITHOUT the door's verdict (an old or foreign answer) is withheld here
    const bare = card("d", W1, { building_identity: undefined });
    expect(bare.building).toBeNull();
    expect(bare.link).toEqual({ state: "ineligible", development: false, reason: "door-verdict-missing" });
    // … and so is a verdict that is not exactly the positive shape
    for (const bi of [{ state: "eligible" }, { state: "eligible", development_data: "no" }, { state: "ELIGIBLE", development_data: false }, "eligible"]) {
      expect(card("e", W1, { building_identity: bi }).building).toBeNull();
    }
    // a candidate id is never a building, whatever verdict rides along
    expect(card("f", "m4cand:9a014dfc261d:c97031fbfb0c2bced71c").building).toBeNull();
    // withheld associations stay discoverable as the shop's own published point
    expect(standalonePoints([ok, held, unv, bare]).map((c) => c.shop_id)).toEqual(["b", "c", "d"]);
    expect(whereNote(card("z", null))).toBe("Own published location — not linked to a building");
  });
});

describe("the buildings answer of the Weespas door", () => {
  const body = (over: Over = {}) => ({ format: FORMAT, partial: false, status: "ok", truncated: false, building_rule: "linked_by_twin_reference_only",
    buildings: [
      { wsp_id: W1, identity: { state: "eligible", development_data: true, origin_class: "simulated" }, shops: [raw("a", W1), raw("b", W1), raw("c", W1)] },
      { wsp_id: W2, shops: [raw("d", W2)] },                                                       // no door verdict → withheld
    ],
    withheld: [{ wsp_id: W3, state: "unverified", reason: "twin-timeout", shops: 2 }], ...over });

  it("only buildings with the door's positive verdict carry cards; the rest are withheld (never an association)", async () => {
    const a = await fetchDiscoveryBuildings([W1, W2, W3], (async () => res(body())) as never);
    expect([...a.byWsp.keys()]).toEqual([W1]);
    expect(a.byWsp.get(W1)!.map((c) => c.shop_id)).toEqual(["a", "b", "c"]);                       // each its own card
    expect(a.development!.get(W1)).toBe(true);
    expect(a.withheld!.get(W2)).toEqual({ state: "ineligible", reason: "door-verdict-missing", shops: 1 });
    expect(a.withheld!.get(W3)).toEqual({ state: "unverified", reason: "twin-timeout", shops: 2 });
    expect(a.answered.sort()).toEqual([W1, W2, W3].sort());
    // an entry listed BOTH ways is withheld
    const both = await fetchDiscoveryBuildings([W1], (async () => res(body({ withheld: [{ wsp_id: W1, state: "ineligible", reason: "inactive", shops: 3 }] }))) as never);
    expect(both.byWsp.size).toBe(0);
    expect(both.withheld!.get(W1)?.reason).toBe("inactive");
  });

  it("cache: a withheld building counts as withheld, an unverified one is asked again, a recovered one shows", () => {
    const c = new DiscoveryCache(1000);
    c.bind("k");
    const answer = (byWsp: [string, DiscoveryCard[]][], withheld: [string, { state: "ineligible" | "unverified"; reason: string; shops: number }][], dev: [string, boolean][] = []): BuildingsAnswer =>
      ({ byWsp: new Map(byWsp), answered: [], partial: false, reason: null, withheld: new Map(withheld), development: new Map(dev) });
    const first = answer([[W1, [card("a", W1)]]], [[W2, { state: "ineligible", reason: "inactive", shops: 1 }], [W3, { state: "unverified", reason: "twin-timeout", shops: 2 }]], [[W1, true]]);
    for (const w of [W1, W2, W3]) c.setAnswer(w, first, 0);
    c.setVerdict(W1, { state: "eligible", reason: "confirmed", development: true }, 0);
    expect(c.cardsOf(W2, 10)).toEqual([]);                       // decided: cached (not asked again until it expires)
    expect(c.cardsOf(W3, 10)).toBeUndefined();                   // unverified: never cached — asked again
    const shown = deriveShown([W1, W2, W3], c, 10, new Set(), { on: false, reason: null }, false);
    expect([...shown.byWsp.keys()]).toEqual([W1]);
    expect([...shown.development]).toEqual([W1]);
    expect([shown.withheld, shown.unverified]).toEqual([2, 1]);
    // the twin recovers: W3 is answered with cards and confirmed → shown, no longer counted
    c.setAnswer(W3, answer([[W3, [card("x", W3), card("y", W3)]]], [], [[W3, false]]), 20);
    c.setVerdict(W3, { state: "eligible", reason: "confirmed", development: false }, 20);
    const later = deriveShown([W1, W2, W3], c, 30, new Set(), { on: false, reason: null }, false);
    expect([...later.byWsp.keys()]).toEqual([W1, W3]);
    expect([later.withheld, later.unverified]).toEqual([1, 0]);
    expect([...later.development]).toEqual([W1]);
    // the label is never lost to a disagreement: the door says development, the client's own check does not
    c.serverDevelopment.set(W3, true);
    expect([...deriveShown([W3], c, 30, new Set(), { on: false, reason: null }, false).development]).toEqual([W3]);
    // expiry: after the TTL nothing is eligible and nothing stale is shown
    expect(deriveShown([W1, W2, W3], c, 5000, new Set(), { on: false, reason: null }, false).byWsp.size).toBe(0);
    // another session drops everything, the door's verdicts included
    c.bind("other");
    expect([c.cards.size, c.verdicts.size, c.serverWithheld.size, c.serverDevelopment.size]).toEqual([0, 0, 0, 0]);
  });

  it("markers carry the development flag; real markers, development identities and withheld buildings stay distinct", () => {
    const eligible = new Map([[W1, [card("a", W1)]], [W2, [card("b", W2)]]]);
    const features = [{ wsp: W1, lon: 36.78, lat: -1.29, top: 9 }, { wsp: W2, lon: 36.781, lat: -1.291, top: 9 }, { wsp: W3, lon: 36.782, lat: -1.292, top: 9 }];
    const m = selectMarkers(features, eligible, [36.7, -1.4, 36.9, -1.2], new Set([W2]));
    expect(m.map((x) => [x.wspId, x.development])).toEqual([[W1, false], [W2, true]]);            // W3 (withheld): no marker
  });
});

describe("useDiscoveryBuildings with the door's verdicts", () => {
  const ELIGIBLE_DEV: IdentityVerdict = { state: "eligible", reason: "confirmed", development: true };
  const ans = (byWsp: [string, DiscoveryCard[]][], answered: string[], withheld: [string, { state: "ineligible" | "unverified"; reason: string; shops: number }][] = []): BuildingsAnswer =>
    ({ byWsp: new Map(byWsp), answered, partial: false, reason: null, withheld: new Map(withheld), development: new Map(byWsp.map(([w]) => [w, true])) });

  it("development identities are shown and flagged; a door-withheld building never reaches the twin check; an unverified one is asked again and recovers", async () => {
    let round = 0;
    const fetchBuildings = vi.fn(async (ids: readonly string[]) => {
      round += 1;
      if (round === 1) return ans([[W1, [card("a", W1), card("b", W1)]]], [...ids], [[W2, { state: "ineligible", reason: "inactive", shops: 1 }], [W3, { state: "unverified", reason: "twin-timeout", shops: 1 }]]);
      return ans(ids.includes(W3) ? [[W3, [card("c", W3)]]] : [], [...ids]);
    });
    const check = vi.fn(async (_w: string) => ELIGIBLE_DEV);
    const { result } = renderHook(() => useDiscoveryBuildings([W1, W2, W3], "k", true, { fetchBuildings: fetchBuildings as never, check, revalidateMs: 700 }));
    await waitFor(() => expect(result.current.byWsp.has(W1)).toBe(true), { timeout: 3000 });
    expect([...result.current.development]).toEqual([W1]);
    expect([result.current.withheld, result.current.unverified]).toEqual([2, 1]);
    expect(check.mock.calls.map((c) => c[0])).toEqual([W1]);                 // only the building the door passed
    // the next revalidation asks the door again for the unverified identity only, and it recovers
    await waitFor(() => expect(result.current.byWsp.has(W3)).toBe(true), { timeout: 5000 });
    expect(fetchBuildings.mock.calls[1][0]).toEqual([W3]);
    expect([result.current.withheld, result.current.unverified]).toEqual([1, 0]);
    await act(async () => { await Promise.resolve(); });
  });
});
