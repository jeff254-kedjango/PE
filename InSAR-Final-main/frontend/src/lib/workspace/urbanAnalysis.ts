/**
 * Client of the twin's M11 urban-planning analysis (PE/twin/api/urban.py, contract `pe-m11-urban/1` —
 * PE/twin/urban/contract.py; docs/insar-city-digital-twin/25).
 *
 *   GET /v1/urban/status | sun | shadow | sunlight | separation | setbacks | wards | privacy
 *
 * Every answer is a GEOMETRIC measurement in an envelope: `quality` (verified | indicative | not_verified |
 * data_blocked | unavailable), `quality_reasons`, `quality_by_input`, `value_withheld`, `inputs`, `method`,
 * `limitations`, `legal_status` / `legal_note`. This client reads those answers as they are and adds nothing:
 *
 *   - a quality it does not know is NOT read as one it knows (qualityOf -> null; the panel shows it as unrecognised);
 *   - a withheld value stays absent — nothing here turns `null` into 0 (see `numberOrNull`);
 *   - a 413 is a refusal, never a truncated answer (describeUrbanError);
 *   - with `source=m6_candidates` an id is an M4 candidate_id: a candidate footprint, never a building identity.
 *
 * Requests follow lib/twinApi.ts: same base, the Weespas session on every call, a 401 ends the session for the whole
 * client, errors are TwinApiError (with the API's `details`, which a 413 uses to state its limit).
 */
import { reportAccessRevoked } from "../access";
import { authHeaders } from "../telemetry";
import { TWIN_API, TwinApiError, type Geometry } from "../twinApi";

export const URBAN_CONTRACT = "pe-m11-urban/1";
export const URBAN_QUALITIES = ["verified", "indicative", "not_verified", "data_blocked", "unavailable"] as const;
export type UrbanQuality = (typeof URBAN_QUALITIES)[number];
export type UrbanSource = "twin" | "m6_candidates";
export const URBAN_SOURCES: { id: UrbanSource; label: string; note: string }[] = [
  { id: "twin", label: "Twin database", note: "Building assets registered in this twin database." },
  { id: "m6_candidates", label: "M6 candidate footprints",
    note: "The M4 inventory's candidate footprints, read from the M6 tiles. Candidates — not building identities. Internal engineering use only." },
];
export type UrbanAnalysis = "sun" | "shadow" | "sunlight" | "separation" | "setbacks" | "wards" | "privacy";
export const URBAN_ANALYSES: { id: UrbanAnalysis; label: string; needs: "point" | "area" | "building" | "none"; about: string }[] = [
  { id: "sun", label: "Sun position", needs: "point", about: "Where the sun is at a point and instant (ephemeris only — says nothing about obstruction)." },
  { id: "shadow", label: "Shadows", needs: "area", about: "Shadows of the building prisms in the area at an instant." },
  { id: "sunlight", label: "Sunlight at a point", needs: "point", about: "Direct-sun hours at a ground point over one day (cloudless, geometric)." },
  { id: "separation", label: "Building separation", needs: "area", about: "Minimum distances between building footprints in the area." },
  { id: "setbacks", label: "Distance to parcel boundary", needs: "area", about: "Building-to-parcel-boundary distances (genuine, authorised parcels only). Never a compliance statement." },
  { id: "wards", label: "Ward / county indicators", needs: "none", about: "Building counts and footprint areas per admitted ward (county level where only counties are held)." },
  { id: "privacy", label: "Privacy / overlooking", needs: "building", about: "The overlooking evidence gate of one building. Needs window and floor evidence from the field or BIM." },
];

/** What a quality means, in words (contract.py). The label and the mark are text: never colour alone. */
export const QUALITY_META: Record<UrbanQuality, { label: string; mark: string; meaning: string; value: boolean }> = {
  verified: { label: "Verified", mark: "✓", value: true, meaning: "Computed from genuine, admitted inputs that meet every provisional gate." },
  indicative: { label: "Indicative", mark: "≈", value: true, meaning: "Computed from genuine inputs, but a gate is not met: shown with its limitation, not metre-level." },
  not_verified: { label: "Not verified", mark: "?", value: true, meaning: "Computed, but an input is synthetic / test-fixture data or a footprint whose identity is not admitted. Never real-data evidence." },
  data_blocked: { label: "Data blocked", mark: "⊘", value: false, meaning: "A required input does not exist: no value is given." },
  unavailable: { label: "Unavailable", mark: "∅", value: false, meaning: "The coverage itself is absent: no value is given — and unavailable is never zero." },
};

/** The quality an answer states, or null when it is not one of the five the contract defines (never guessed). */
export function qualityOf(q: unknown): UrbanQuality | null {
  return typeof q === "string" && (URBAN_QUALITIES as readonly string[]).includes(q) ? (q as UrbanQuality) : null;
}

/** A finite number, or null. `null`, `undefined`, NaN, a string and a boolean are all "no value" — never 0. */
export function numberOrNull(v: unknown): number | null {
  return typeof v === "number" && Number.isFinite(v) ? v : null;
}

// ---- shapes (as twin/urban/contract.py, analysis.py and api/urban.py write them) -----------------------------------
export type UrbanInput = Record<string, unknown> & { role?: string };
export type InputSource = Record<string, unknown> & { source?: string };
export interface UrbanEnvelope {
  measurement_kind?: string; legal_status?: string; legal_note?: string;
  quality: string; quality_reasons?: string[]; value_withheld?: boolean;
  inputs?: UrbanInput[]; method?: Record<string, unknown>; limitations?: string[]; contract?: string;
  quality_by_input?: Record<string, string>; terrain?: string;
}
export interface StatusAnalysis { best_possible_quality: string; reason: string | null; note?: string }
export interface UrbanStatus {
  inputs: Record<string, unknown>; input_source: InputSource; analyses: Record<string, StatusAnalysis>;
  gates?: { height_sigma_max_m?: number; positional_rmse_max_m?: number; status?: string };
  measurement_kind?: string; legal_status?: string; legal_note?: string; lod?: string; lod_note?: string; qualities?: string[]; contract?: string;
}
export interface SunDict { azimuth_deg: number; elevation_deg: number; apparent_elevation_deg: number; zenith_deg: number; declination_deg: number; equation_of_time_min: number }
export interface SurfaceAnswer extends UrbanEnvelope {
  point?: { lon: number; lat: number }; surface_kind?: string; dsm_elevation_m: number | null; scene_surface_h_m?: number | null;
  used_as_ground?: boolean; county?: string; dsm_vertical_datum?: string; scene_vertical_datum?: string;
}
export interface SunAnswer extends UrbanEnvelope { at: string; lat: number; lon: number; sun: SunDict; sun_up: boolean; surface?: SurfaceAnswer }
export interface ShadowFeature extends UrbanEnvelope {
  id: string; id_kind?: string; lod?: { lod?: string; lod_note?: string }; shadow_length_m: number | null; shadow_azimuth_deg: number | null;
  shadow_geometry: Geometry | null; height_note?: string; surface?: Record<string, unknown>;
}
export interface ShadowAnswer extends UrbanEnvelope {
  bbox: number[]; input_source: InputSource; at?: string; sun: SunDict | null; features: ShadowFeature[];
  counts?: Record<string, number>; height_quality_counts?: Record<string, number>; frame_origin?: { lon: number; lat: number };
}
export interface SunlightAnswer extends UrbanEnvelope {
  point: { lon: number; lat: number }; date: string; sun_above_horizon_hours: number; direct_sun_hours: number | null;
  buildings_considered: number; buildings_without_usable_height: number;
  direct_sun_hours_bounds?: { min: number; max: number; basis: string };
  obstruction_check?: { rule?: string; sun_up_samples?: number; undetermined_samples?: number; buildings_without_usable_height?: number;
                        could_obstruct?: { id: string; samples: number }[]; could_obstruct_count?: number };
  input_source: InputSource; surface?: SurfaceAnswer;
}
export interface SeparationPair extends UrbanEnvelope {
  a: string; b: string; distance_m: number | null; resolution_m?: number; uncertainty_m?: number | null; touching_or_overlapping?: boolean;
}
export interface SeparationNearest { id: string; nearest_id: string; distance_m: number | null; quality: string; quality_by_input?: Record<string, string> }
export interface SeparationAnswer extends UrbanEnvelope {
  bbox: number[]; input_source: InputSource; max_distance_m?: number; pairs: SeparationPair[]; nearest: SeparationNearest[];
  truncated?: boolean; counts?: Record<string, number>;
}
export interface SetbackDistance extends UrbanEnvelope { building: string; parcel: string; distance_to_parcel_boundary_m: number | null; resolution_m?: number }
export interface SetbacksAnswer extends UrbanEnvelope { bbox: number[]; parcels: number; input_source: InputSource; distances: SetbackDistance[] }
export interface WardIndicators {
  building_assets: number; admitted_real_buildings: number; synthetic_buildings: number; not_admitted_buildings: number;
  footprint_area_m2: number; unit_area_m2: number; built_fraction: number | null;
}
export interface CandidateCoverage extends UrbanEnvelope { m6_county: string | null; m4_candidates: number | null; source_reported_heights?: number | null }
export interface WardUnit extends UrbanEnvelope {
  code: string; level: string; name: string; parent: string | null;
  boundary?: { legal_status?: string; source_id?: string; version?: number; operational_baseline?: boolean; held_sources?: string[] };
  indicators: WardIndicators | null; zero_status: "genuine_zero" | "unknown_not_zero" | null;
  candidate_inventory_coverage?: CandidateCoverage;
}
export interface WardsAnswer extends UrbanEnvelope {
  level: string | null; scope_note?: string | null; units: WardUnit[]; next_cursor: string | null; input_source: InputSource;
  m6_candidate_inventory?: { note?: string; wording?: string };
}
export interface PrivacyAnswer extends UrbanEnvelope {
  wsp_id: string | null; candidate_id?: string; id_kind?: string; status: string; overlooking: null; evidence: Record<string, boolean>; input_source: InputSource;
}

// ---- requests ------------------------------------------------------------------------------------------------------
type Query = Record<string, string | number | boolean | null | undefined>;
/** west, south, east, north — readonly, like the map's own view box (lib/workspace/cities.ts Bbox). */
export type Bbox4 = readonly [number, number, number, number];
const bboxParam = (b: Bbox4) => b.map((v) => v.toFixed(7)).join(",");

async function urbanGet<T>(path: string, query: Query, signal?: AbortSignal): Promise<T> {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(query)) if (v !== null && v !== undefined && v !== "") qs.set(k, String(v));
  let res: Response;
  try {
    res = await fetch(`${TWIN_API}${path}?${qs.toString()}`, { method: "GET", headers: { Accept: "application/json", ...authHeaders() }, signal });
  } catch (err) {
    if ((err as { name?: string } | null)?.name === "AbortError") throw err;
    throw new TwinApiError(0, "network_error", "The twin's urban analysis service could not be reached");
  }
  let payload: unknown = null;
  try { payload = await res.json(); } catch { /* an empty or non-JSON body: handled below */ }
  if (res.ok) {
    if (payload === null || typeof payload !== "object") throw new TwinApiError(res.status, "unreadable_answer", "The answer could not be read");
    return payload as T;
  }
  const err = (payload as { error?: { code?: string; message?: string; request_id?: string; details?: unknown } } | null)?.error;
  if (res.status === 401) reportAccessRevoked();
  throw new TwinApiError(res.status, err?.code ?? "error", err?.message ?? `The twin answered ${res.status}`,
    err?.request_id ?? res.headers.get("X-Request-ID"), err?.details ?? null);
}

export const urbanApi = {
  status: (source: UrbanSource, signal?: AbortSignal) => urbanGet<UrbanStatus>("/v1/urban/status", { source }, signal),
  /** Solar position: an ephemeris — it reads no building input, so the route takes no `source`. */
  sun: (p: { lon: number; lat: number; at: string; surface?: boolean }, signal?: AbortSignal) =>
    urbanGet<SunAnswer>("/v1/urban/sun", { lon: p.lon, lat: p.lat, at: p.at, surface: p.surface ? true : undefined }, signal),
  shadow: (p: { bbox: Bbox4; at: string; source: UrbanSource }, signal?: AbortSignal) =>
    urbanGet<ShadowAnswer>("/v1/urban/shadow", { bbox: bboxParam(p.bbox), at: p.at, source: p.source }, signal),
  sunlight: (p: { lon: number; lat: number; date: string; stepMin?: number; source: UrbanSource }, signal?: AbortSignal) =>
    urbanGet<SunlightAnswer>("/v1/urban/sunlight", { lon: p.lon, lat: p.lat, date: p.date, step_min: p.stepMin, source: p.source }, signal),
  separation: (p: { bbox: Bbox4; maxDistanceM?: number; source: UrbanSource }, signal?: AbortSignal) =>
    urbanGet<SeparationAnswer>("/v1/urban/separation", { bbox: bboxParam(p.bbox), max_distance_m: p.maxDistanceM, source: p.source }, signal),
  setbacks: (p: { bbox: Bbox4; source: UrbanSource }, signal?: AbortSignal) =>
    urbanGet<SetbacksAnswer>("/v1/urban/setbacks", { bbox: bboxParam(p.bbox), source: p.source }, signal),
  wards: (p: { county?: string | null; cursor?: string | null; limit?: number; source: UrbanSource }, signal?: AbortSignal) =>
    urbanGet<WardsAnswer>("/v1/urban/wards", { county: p.county, cursor: p.cursor, limit: p.limit, source: p.source }, signal),
  /** `source=twin` takes a wsp_id; `source=m6_candidates` takes a candidate_id (the API refuses a wsp_id there). */
  privacy: (p: { source: UrbanSource; ref: string }, signal?: AbortSignal) =>
    urbanGet<PrivacyAnswer>("/v1/urban/privacy", p.source === "m6_candidates" ? { candidate_id: p.ref, source: p.source } : { wsp_id: p.ref, source: p.source }, signal),
};
export type UrbanApi = typeof urbanApi;

// ---- errors, in plain words ----------------------------------------------------------------------------------------
export interface UrbanProblem {
  kind: "too_large" | "invalid" | "signed_out" | "forbidden" | "source_unavailable" | "not_found" | "network" | "error";
  title: string; message: string;
  /** What the API itself said (shown beside the plain message, never instead of it). */
  detail: string | null; requestId: string | null; retry: boolean;
  /** A 413 states its limit: the largest area (km²) or the most footprints an analysis is computed on. */
  maxKm2: number | null; maxBuildings: number | null;
}

export function describeUrbanError(err: unknown): UrbanProblem {
  const e = err instanceof TwinApiError ? err : null;
  const base = { detail: e?.message ?? null, requestId: e?.requestId ?? null, maxKm2: null as number | null, maxBuildings: null as number | null };
  if (!e) return { ...base, kind: "error", title: "The analysis failed", message: "Something went wrong reading the answer. Nothing is shown.", retry: true };
  if (e.status === 413) {
    const d = (e.details ?? {}) as { max_km2?: unknown; max_buildings?: unknown };
    return { ...base, kind: "too_large", title: "Narrow the area", retry: false, maxKm2: numberOrNull(d.max_km2), maxBuildings: numberOrNull(d.max_buildings),
             message: "The area is too large for this analysis. Zoom in or choose a smaller box and run it again. Nothing is shown: an analysis is never computed on part of an area." };
  }
  if (e.status === 422) return { ...base, kind: "invalid", title: "The request was not accepted", retry: false, message: "One of the inputs is not valid. Correct it and run the analysis again." };
  if (e.status === 401) return { ...base, kind: "signed_out", title: "Your session has ended", retry: false, message: "Sign in again to use urban analysis." };
  if (e.status === 403) return { ...base, kind: "forbidden", title: "This account cannot use urban analysis", retry: false, message: "The twin refused this account." };
  if (e.status === 404) return { ...base, kind: "not_found", title: "Not found", retry: false, message: "The twin holds no building with this identifier." };
  if (e.status === 503 && (e.code === "content_unavailable" || e.code === "content_stale")) {
    return { ...base, kind: "source_unavailable", title: "This input source is unavailable on this server", retry: true,
             message: e.code === "content_stale" ? "The M6 candidate output is out of date and is not used until it is rebuilt. Choose the twin database, or try again later."
               : "The M6 candidate output (or its terrain) is not available here. Choose the twin database, or try again later." };
  }
  if (e.status === 0) return { ...base, kind: "network", title: "The twin could not be reached", retry: true, message: "Check the connection and try again. Nothing is shown." };
  if (e.status === 503) return { ...base, kind: "network", title: "The twin is not answering", retry: true, message: "The service is unavailable right now. Try again shortly. Nothing is shown." };
  return { ...base, kind: "error", title: "The analysis failed", retry: true, message: `The twin answered ${e.status}. Nothing is shown.` };
}

// ---- areas ---------------------------------------------------------------------------------------------------------
/** The largest area a spatial read of the twin API accepts unless the server says otherwise (TWIN_API_MAX_BBOX_KM2
 *  default — twin/api/config.py). ADVISORY only: the API decides; its 413 states the limit that really applies. */
export const DEFAULT_MAX_BBOX_KM2 = 1.0;

export function bboxKm2(b: Bbox4): number {
  const [w, s, e, n] = b;
  return (e - w) * 111.32 * Math.cos((((s + n) / 2) * Math.PI) / 180) * (n - s) * 110.57;
}

/** A square box of `sideM` metres centred on a point (lon, lat). */
export function boxAround(center: [number, number], sideM: number): Bbox4 {
  const [lon, lat] = center;
  const dLat = sideM / 2 / 110570;
  const dLon = sideM / 2 / (111320 * Math.max(0.01, Math.cos((lat * Math.PI) / 180)));
  return [lon - dLon, lat - dLat, lon + dLon, lat + dLat];
}

// ---- what is drawn on the map --------------------------------------------------------------------------------------
export interface GeoFeature { type: "Feature"; geometry: Geometry; properties: Record<string, unknown> }
export interface GeoCollection { type: "FeatureCollection"; features: GeoFeature[] }

/** The shadow outlines the API returned (one per building that HAS one). A building without a shadow is not drawn. */
export function shadowCollection(answer: ShadowAnswer): GeoCollection {
  const features: GeoFeature[] = [];
  for (const f of answer.features ?? []) {
    if (!f.shadow_geometry || typeof f.shadow_geometry !== "object") continue;
    features.push({ type: "Feature", geometry: f.shadow_geometry, properties: { id: f.id, quality: f.quality, shadow_length_m: f.shadow_length_m } });
  }
  return { type: "FeatureCollection", features };
}

type Ring = [number, number][];
function ringsOf(g: Geometry | null | undefined): Ring[] {
  if (!g || !Array.isArray(g.coordinates)) return [];
  const polys = g.type === "Polygon" ? [g.coordinates] : g.type === "MultiPolygon" ? g.coordinates : [];
  const out: Ring[] = [];
  for (const poly of polys as unknown[]) {
    if (!Array.isArray(poly)) continue;
    for (const ring of poly as unknown[]) {
      if (!Array.isArray(ring)) continue;
      const pts = (ring as unknown[]).filter((p): p is [number, number] => Array.isArray(p) && Number.isFinite(p[0]) && Number.isFinite(p[1])).map((p) => [p[0], p[1]] as [number, number]);
      if (pts.length >= 2) out.push(pts);
    }
  }
  return out;
}

type P = [number, number];
/** Closest points of two segments (p1p2, q1q2) in a plane. */
function closestOnSegments(p1: P, p2: P, q1: P, q2: P): { a: P; b: P; d2: number } {
  const clamp = (v: number) => Math.max(0, Math.min(1, v));
  const onto = (pt: P, a: P, b: P): P => {
    const dx = b[0] - a[0], dy = b[1] - a[1];
    const len = dx * dx + dy * dy;
    const t = len === 0 ? 0 : clamp(((pt[0] - a[0]) * dx + (pt[1] - a[1]) * dy) / len);
    return [a[0] + t * dx, a[1] + t * dy];
  };
  let best = { a: p1, b: onto(p1, q1, q2), d2: Infinity };
  const tryPair = (a: P, b: P) => { const d2 = (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2; if (d2 < best.d2) best = { a, b, d2 }; };
  tryPair(p1, onto(p1, q1, q2));
  tryPair(p2, onto(p2, q1, q2));
  tryPair(onto(q1, p1, p2), q1);
  tryPair(onto(q2, p1, p2), q2);
  return best;
}

/**
 * The shortest segment between the outlines of two footprints, as [[lon, lat], [lon, lat]] — a DRAWING AID computed by
 * this client in a local tangent plane; the distance shown is always the API's. Null when a footprint is missing or
 * the outlines touch (nothing to draw).
 */
export function nearestSegment(a: Geometry | null | undefined, b: Geometry | null | undefined): [[number, number], [number, number]] | null {
  const ra = ringsOf(a), rb = ringsOf(b);
  if (ra.length === 0 || rb.length === 0) return null;
  const lat0 = ra[0][0][1], lon0 = ra[0][0][0];
  const kx = 111320 * Math.cos((lat0 * Math.PI) / 180), ky = 110570;
  const xy = (p: [number, number]): P => [(p[0] - lon0) * kx, (p[1] - lat0) * ky];
  let best: { a: P; b: P; d2: number } | null = null;
  for (const r1 of ra) for (let i = 0; i + 1 < r1.length; i++) {
    const p1 = xy(r1[i]), p2 = xy(r1[i + 1]);
    for (const r2 of rb) for (let j = 0; j + 1 < r2.length; j++) {
      const c = closestOnSegments(p1, p2, xy(r2[j]), xy(r2[j + 1]));
      if (!best || c.d2 < best.d2) best = c;
    }
  }
  if (!best || !(best.d2 > 1e-6)) return null;
  const ll = (p: P): [number, number] => [lon0 + p[0] / kx, lat0 + p[1] / ky];
  return [ll(best.a), ll(best.b)];
}

/**
 * One line per separation pair whose two footprints are known to this client. The API's separation answer carries
 * distances, not geometry: the lines join the nearest points of the footprints as /v1/assets returns them.
 * `missing` = pairs that could not be drawn (a footprint is not available, or the outlines touch).
 */
export function separationCollection(pairs: readonly SeparationPair[], footprints: ReadonlyMap<string, Geometry>): { collection: GeoCollection; drawn: number; missing: number } {
  const features: GeoFeature[] = [];
  let missing = 0;
  for (const p of pairs) {
    const seg = nearestSegment(footprints.get(p.a), footprints.get(p.b));
    if (!seg) { missing++; continue; }
    features.push({ type: "Feature", geometry: { type: "LineString", coordinates: seg }, properties: { a: p.a, b: p.b, quality: p.quality, distance_m: p.distance_m } });
  }
  return { collection: { type: "FeatureCollection", features }, drawn: features.length, missing };
}

// ---- small formatting helpers shared by the panel ------------------------------------------------------------------
/** An instant in East Africa Time (UTC+03:00, no daylight saving — Kenya) from a `datetime-local` value. */
export function eatInstant(local: string): string | null {
  const m = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})(:\d{2})?$/.exec(local.trim());
  return m ? `${m[1]}T${m[2]}${m[3] ?? ":00"}+03:00` : null;
}

/** Is the answer's input synthetic / a test fixture, as the API marks it? (input_source.evidence_class) */
export function sourceIsSynthetic(src: InputSource | null | undefined): boolean {
  return src?.evidence_class === "artificial_test_fixture" || src?.identity_scope === "test";
}
