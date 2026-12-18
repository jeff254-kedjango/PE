// M11 urban analysis — the client of /v1/urban/*. SYNTHETIC answers, a mocked fetch: unit tests, not browser evidence.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const revoked = vi.fn();
vi.mock("../access", () => ({ reportAccessRevoked: () => revoked() }));
vi.mock("../telemetry", () => ({ authHeaders: () => ({ Authorization: "Bearer test-token" }) }));

import { TwinApiError } from "../twinApi";
import {
  bboxKm2, boxAround, describeUrbanError, eatInstant, nearestSegment, numberOrNull, qualityOf, separationCollection, shadowCollection, sourceIsSynthetic,
  urbanApi, type SeparationPair, type ShadowAnswer,
} from "./urbanAnalysis";

const calls: { url: URL; init: RequestInit }[] = [];
function answer(status: number, body: unknown) {
  return vi.fn(async (url: string, init: RequestInit) => {
    calls.push({ url: new URL(url, "http://twin.test"), init });
    return new Response(body === undefined ? "" : JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  });
}
const lastQuery = () => Object.fromEntries(calls[calls.length - 1].url.searchParams.entries());
const BBOX: [number, number, number, number] = [36.81, -1.29, 36.815, -1.285];

beforeEach(() => { calls.length = 0; revoked.mockClear(); });
afterEach(() => vi.unstubAllGlobals());

describe("urbanApi requests", () => {
  it("every building analysis names its input source; the bbox is west,south,east,north; the session is sent", async () => {
    vi.stubGlobal("fetch", answer(200, { quality: "verified" }));
    await urbanApi.shadow({ bbox: BBOX, at: "2026-06-21T09:00:00+03:00", source: "m6_candidates" });
    expect(calls[0].url.pathname).toBe("/twin-api/v1/urban/shadow");
    expect(lastQuery()).toEqual({ bbox: "36.8100000,-1.2900000,36.8150000,-1.2850000", at: "2026-06-21T09:00:00+03:00", source: "m6_candidates" });
    expect((calls[0].init.headers as Record<string, string>).Authorization).toBe("Bearer test-token");
    await urbanApi.separation({ bbox: BBOX, maxDistanceM: 25, source: "twin" });
    expect(lastQuery()).toMatchObject({ source: "twin", max_distance_m: "25" });
    await urbanApi.sunlight({ lon: 36.8, lat: -1.28, date: "2026-06-21", stepMin: 15, source: "twin" });
    expect(lastQuery()).toEqual({ lon: "36.8", lat: "-1.28", date: "2026-06-21", step_min: "15", source: "twin" });
    await urbanApi.setbacks({ bbox: BBOX, source: "m6_candidates" });
    expect(lastQuery().source).toBe("m6_candidates");
    await urbanApi.wards({ county: "KE-30", limit: 50, source: "twin" });
    expect(lastQuery()).toEqual({ county: "KE-30", limit: "50", source: "twin" });
    await urbanApi.status("m6_candidates");
    expect(calls[calls.length - 1].url.pathname).toBe("/twin-api/v1/urban/status");
    expect(lastQuery()).toEqual({ source: "m6_candidates" });
  });

  it("the sun position takes no source (an ephemeris reads no building input)", async () => {
    vi.stubGlobal("fetch", answer(200, { quality: "verified" }));
    await urbanApi.sun({ lon: 36.8, lat: -1.28, at: "2026-06-21T09:00:00+03:00" });
    expect(lastQuery()).toEqual({ lon: "36.8", lat: "-1.28", at: "2026-06-21T09:00:00+03:00" });
    await urbanApi.sun({ lon: 36.8, lat: -1.28, at: "2026-06-21T09:00:00+03:00", surface: true });
    expect(lastQuery().surface).toBe("true");
  });

  it("privacy: a candidate is asked for as a candidate_id, never as a wsp_id — and the other way round", async () => {
    vi.stubGlobal("fetch", answer(200, { quality: "data_blocked" }));
    await urbanApi.privacy({ source: "m6_candidates", ref: "cand-000123" });
    expect(lastQuery()).toEqual({ candidate_id: "cand-000123", source: "m6_candidates" });
    await urbanApi.privacy({ source: "twin", ref: "wsp:building:01J0M11TEST0000000000000A1" });
    expect(lastQuery()).toEqual({ wsp_id: "wsp:building:01J0M11TEST0000000000000A1", source: "twin" });
  });
});

describe("refusals and failures", () => {
  it("413 is a refusal with the API's limit: 'narrow the area', never an answer", async () => {
    vi.stubGlobal("fetch", answer(413, { error: { code: "query_too_large", message: "bbox covers 3.20 km²; the limit is 1 km²", request_id: "req-1", details: { area_km2: 3.2, max_km2: 1 } } }));
    const err = await urbanApi.shadow({ bbox: BBOX, at: "x", source: "twin" }).catch((e) => e);
    expect(err).toBeInstanceOf(TwinApiError);
    const p = describeUrbanError(err);
    expect(p).toMatchObject({ kind: "too_large", title: "Narrow the area", maxKm2: 1, maxBuildings: null, retry: false, requestId: "req-1" });
    expect(p.message).toMatch(/never computed on part of an area/);
    expect(p.detail).toBe("bbox covers 3.20 km²; the limit is 1 km²");
    const many = describeUrbanError(new TwinApiError(413, "query_too_large", "more than 1000 building footprints", null, { max_buildings: 1000 }));
    expect(many).toMatchObject({ kind: "too_large", maxBuildings: 1000, maxKm2: null });
  });

  it("401 ends the session for the whole client; 403, 404, 422 and 503 are told apart", async () => {
    vi.stubGlobal("fetch", answer(401, { error: { code: "unauthorized", message: "no session" } }));
    const err = await urbanApi.status("twin").catch((e) => e);
    expect(revoked).toHaveBeenCalledTimes(1);
    expect(describeUrbanError(err).kind).toBe("signed_out");
    expect(describeUrbanError(new TwinApiError(403, "forbidden", "no")).kind).toBe("forbidden");
    expect(describeUrbanError(new TwinApiError(404, "not_found", "No building has this identifier")).kind).toBe("not_found");
    expect(describeUrbanError(new TwinApiError(422, "invalid_input", "`at` needs a UTC offset"))).toMatchObject({ kind: "invalid", detail: "`at` needs a UTC offset" });
    expect(describeUrbanError(new TwinApiError(503, "content_unavailable", "No M6 candidate tile output is configured"))).toMatchObject({ kind: "source_unavailable", retry: true });
    expect(describeUrbanError(new TwinApiError(503, "content_stale", "stale")).message).toMatch(/out of date/);
    expect(describeUrbanError(new TwinApiError(503, "unavailable", "db")).kind).toBe("network");
    expect(describeUrbanError(new Error("boom")).kind).toBe("error");
  });

  it("a network failure is a TwinApiError of status 0; an abort stays an abort; a non-object body is not an answer", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("failed to fetch"); }));
    const err = await urbanApi.status("twin").catch((e) => e);
    expect(err).toBeInstanceOf(TwinApiError);
    expect(describeUrbanError(err)).toMatchObject({ kind: "network", retry: true });
    vi.stubGlobal("fetch", vi.fn(async () => { throw Object.assign(new Error("aborted"), { name: "AbortError" }); }));
    await expect(urbanApi.status("twin")).rejects.toMatchObject({ name: "AbortError" });
    vi.stubGlobal("fetch", answer(200, undefined));
    await expect(urbanApi.status("twin")).rejects.toMatchObject({ code: "unreadable_answer" });
  });
});

describe("reading answers", () => {
  it("only the five contract qualities are qualities; no value is never zero", () => {
    for (const q of ["verified", "indicative", "not_verified", "data_blocked", "unavailable"]) expect(qualityOf(q)).toBe(q);
    for (const q of ["VERIFIED", "ok", "", null, undefined, 1]) expect(qualityOf(q)).toBeNull();
    for (const v of [null, undefined, NaN, "3", true, Infinity]) expect(numberOrNull(v)).toBeNull();
    expect(numberOrNull(0)).toBe(0);
  });

  it("only the shadow outlines the API returned are drawn", () => {
    const poly = { type: "Polygon", coordinates: [[[36.81, -1.29], [36.811, -1.29], [36.811, -1.289], [36.81, -1.29]]] };
    const a = { features: [{ id: "a", quality: "not_verified", shadow_length_m: 12, shadow_geometry: poly }, { id: "b", quality: "data_blocked", shadow_length_m: null, shadow_geometry: null }] } as unknown as ShadowAnswer;
    const fc = shadowCollection(a);
    expect(fc.features).toHaveLength(1);
    expect(fc.features[0].properties).toEqual({ id: "a", quality: "not_verified", shadow_length_m: 12 });
  });

  it("separation lines join the nearest points of two known footprints; a pair without both footprints is not drawn", () => {
    const sq = (x: number, y: number, d = 0.0001) => ({ type: "Polygon", coordinates: [[[x, y], [x + d, y], [x + d, y + d], [x, y + d], [x, y]]] });
    const a = sq(36.8, -1.28), b = sq(36.8002, -1.28);                    // 0.0001° apart in longitude ≈ 11.1 m
    const seg = nearestSegment(a, b)!;
    expect(seg[0][0]).toBeCloseTo(36.8001, 6);
    expect(seg[1][0]).toBeCloseTo(36.8002, 6);
    const metres = (seg[1][0] - seg[0][0]) * 111320 * Math.cos((-1.28 * Math.PI) / 180);
    expect(metres).toBeGreaterThan(10.9);
    expect(metres).toBeLessThan(11.3);
    expect(nearestSegment(a, a)).toBeNull();                               // touching outlines: nothing to draw
    expect(nearestSegment(a, null)).toBeNull();
    const pairs = [{ a: "A", b: "B", quality: "indicative", distance_m: 11 }, { a: "A", b: "C", quality: "indicative", distance_m: 30 }] as unknown as SeparationPair[];
    const out = separationCollection(pairs, new Map([["A", a], ["B", b]]));
    expect(out).toMatchObject({ drawn: 1, missing: 1 });
    expect(out.collection.features[0].properties).toMatchObject({ a: "A", b: "B", distance_m: 11 });
  });

  it("areas, instants and synthetic sources", () => {
    const b = boxAround([36.8, -1.28], 500);
    expect(bboxKm2(b)).toBeCloseTo(0.25, 2);
    expect(bboxKm2(boxAround([36.8, -1.28], 900))).toBeLessThan(1);
    expect(eatInstant("2026-06-21T09:00")).toBe("2026-06-21T09:00:00+03:00");
    expect(eatInstant("2026-06-21T09:00:30")).toBe("2026-06-21T09:00:30+03:00");
    expect(eatInstant("yesterday")).toBeNull();
    expect(sourceIsSynthetic({ source: "m6_candidates", evidence_class: "artificial_test_fixture" })).toBe(true);
    expect(sourceIsSynthetic({ source: "m6_candidates", evidence_class: "real_data_derived", identity_scope: "none" })).toBe(false);
    expect(sourceIsSynthetic({ source: "twin" })).toBe(false);
  });
});
