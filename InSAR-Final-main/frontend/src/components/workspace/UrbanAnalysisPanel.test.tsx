// M11 urban analysis panel. SYNTHETIC answers shaped as twin/urban writes them, a stand-in map and a mocked client:
// component tests — NOT browser evidence (the browser journey is twin/e2e/urban-panel.e2e.cjs).
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { TwinApiError, type Geometry } from "../../lib/twinApi";
import type { UrbanApi } from "../../lib/workspace/urbanAnalysis";
import { UrbanAnalysis, UrbanAnalysisPanel, URBAN_LEGAL_SHORT } from "./UrbanAnalysisPanel";
import { URBAN_AREA_SOURCE, URBAN_POINT_SOURCE, URBAN_SEPARATION_LINE, URBAN_SEPARATION_SOURCE, URBAN_SHADOW_FILL, URBAN_SHADOW_SOURCE, drawUrban, keepUrbanOverlay, NO_URBAN_OVERLAY, type UrbanMap } from "./urbanOverlay";

const LEGAL = { measurement_kind: "geometric", legal_status: "not a statutory/legal determination",
  legal_note: "Geometric measurement only. Compliance with planning regulations (setbacks, plot ratio, right-to-light) is a legal determination; it is out of scope for automated output (02 §7.4) and nothing here states compliance or non-compliance." };
const env = (quality: string, reasons: string[] = [], extra: Record<string, unknown> = {}) => ({
  ...LEGAL, quality, quality_reasons: reasons, value_withheld: quality === "data_blocked" || quality === "unavailable",
  inputs: [], method: { name: "test method" }, limitations: ["LoD1 prisms only"], contract: "pe-m11-urban/1", ...extra });
const TWIN_SRC = { source: "twin", note: "building assets of this twin database" };
const M6_SRC = { source: "m6_candidates", evidence_class: "artificial_test_fixture", tileset_manifest_sha256: "ddeffce9aaaa", identity_scope: "test",
  build_report: { file_sha256: "b111", matches_manifest: true, finished_utc: "2026-12-01T00:00:00Z" }, m4_execution_id: "m4run-315a9a014dfc261d",
  d4_note: "internal engineering use only — owner decision D-4 is open", identity_note: "identity = the M4 candidate_id" };
const WSP_A = "wsp:building:01J0M11TEST0000000000000A1", WSP_B = "wsp:building:01J0M11TEST0000000000000B2";
const SQ = (x: number): Geometry => ({ type: "Polygon", coordinates: [[[x, -1.28], [x + 0.0001, -1.28], [x + 0.0001, -1.2799], [x, -1.2799], [x, -1.28]]] });
const building = (id: string, synthetic = true) => ({ role: "caster", id, identity: synthetic ? "synthetic" : "admitted", synthetic, height_m: 12, height_sigma_m: 0.5,
  provenance: { source_id: "fixture", origin_class: synthetic ? "simulated" : "ground_survey", rests_on_simulation: synthetic } });

const STATUS = {
  inputs: { active_building_assets: 12, admin_units: { county: { genuine: 0, test_fixture: 0 } }, terrain: { kind: "dsm_only" } }, input_source: TWIN_SRC,
  analyses: {
    sun: { best_possible_quality: "verified", reason: null },
    shadow: { best_possible_quality: "indicative", reason: null },
    sunlight: { best_possible_quality: "not_verified", reason: null },
    separation: { best_possible_quality: "not_verified", reason: null },
    setbacks: { best_possible_quality: "data_blocked", reason: "no genuine, authorised parcel boundary is held" },
    wards: { best_possible_quality: "unavailable", reason: "no admitted ward boundary; no admitted county boundary either" },
    privacy: { best_possible_quality: "data_blocked", reason: "no window/opening and floor-level evidence from field survey or BIM" },
  },
  gates: { height_sigma_max_m: 1.5, positional_rmse_max_m: 1, status: "provisional engineering gate" }, ...LEGAL, lod: "LoD1 (flat-roof prism)", lod_note: "no LoD2 claim", contract: "pe-m11-urban/1",
};
const SHADOW = {
  bbox: [36.8, -1.29, 36.81, -1.28], input_source: TWIN_SRC, at: "2026-06-21T07:00:00+00:00",
  sun: { azimuth_deg: 62.1, elevation_deg: 40.2, apparent_elevation_deg: 40.22, zenith_deg: 49.8, declination_deg: 23.4, equation_of_time_min: -1.8 },
  counts: { verified: 1, indicative: 0, not_verified: 1, data_blocked: 1, unavailable: 0 },
  features: [
    { id: WSP_A, shadow_length_m: 14.2, shadow_azimuth_deg: 242.1, shadow_geometry: SQ(36.8), ...env("verified", [], { inputs: [building(WSP_A, false)], quality_by_input: { identity: "verified", height: "verified", terrain: "verified", solar: "verified" } }) },
    { id: WSP_B, shadow_length_m: 9.5, shadow_azimuth_deg: 242.1, shadow_geometry: SQ(36.801), ...env("not_verified", ["synthetic / test-fixture input — never real-data evidence"], { inputs: [building(WSP_B)], quality_by_input: { identity: "not_verified", height: "verified", terrain: "indicative", solar: "verified" } }) },
    { id: "wsp:building:01J0M11TEST0000000000000C3", shadow_length_m: null, shadow_azimuth_deg: null, shadow_geometry: null, ...env("data_blocked", ["no height assertion: height unknown (nominal drawing heights are never used)"], { quality_by_input: { identity: "verified", height: "data_blocked" } }) },
  ],
  ...env("not_verified", ["1 of 3 buildings have no value for their OWN missing input", "synthetic / test-fixture input — never real-data evidence"], { terrain: "only a DSM exists" }),
};

function fakeMap() {
  const sources = new Map<string, { data: unknown }>();
  const layers = new Map<string, unknown>();
  const handlers = new Map<string, Set<(e: never) => void>>();
  const canvas = { style: { cursor: "" } };
  const map: UrbanMap = {
    on: (t, fn) => { (handlers.get(t) ?? handlers.set(t, new Set()).get(t)!).add(fn as never); },
    off: (t, fn) => { handlers.get(t)?.delete(fn as never); },
    getSource: (id) => { const s = sources.get(id); return s ? { setData: (d: unknown) => { s.data = d; } } : undefined; },
    addSource: (id, s) => { sources.set(id, { data: (s as { data: unknown }).data }); },
    getLayer: (id) => layers.get(id), addLayer: (l) => { layers.set((l as { id: string }).id, l); },
    removeLayer: (id) => { layers.delete(id); }, removeSource: (id) => { sources.delete(id); }, getCanvas: () => canvas,
  };
  const count = (id: string) => ((sources.get(id)?.data as { features?: unknown[] } | undefined)?.features ?? []).length;
  const fire = (t: string, e: unknown = {}) => { for (const fn of [...(handlers.get(t) ?? [])]) (fn as (x: unknown) => void)(e); };
  return { map, sources, layers, handlers, canvas, count, fire };
}

function makeApi(over: Partial<Record<keyof UrbanApi, unknown>> = {}): UrbanApi {
  return {
    status: vi.fn(async () => STATUS), sun: vi.fn(), shadow: vi.fn(async () => SHADOW), sunlight: vi.fn(), separation: vi.fn(), setbacks: vi.fn(), wards: vi.fn(), privacy: vi.fn(),
    ...over,
  } as unknown as UrbanApi;
}
const VIEW = { bbox: [36.79, -1.30, 36.83, -1.27] as [number, number, number, number], center: [36.81, -1.285] as [number, number], km2: 14.7 };

function open(api: UrbanApi, extra: Partial<Parameters<typeof UrbanAnalysisPanel>[0]> = {}) {
  const m = fakeMap();
  const onClose = vi.fn();
  const utils = render(<UrbanAnalysisPanel onClose={onClose} getMap={() => m.map} view={VIEW} building={null} county="KE-30" api={api}
    footprints={async () => new Map()} now={() => new Date("2026-06-21T06:00:00Z")} {...extra} />);
  return { m, onClose, ...utils };
}
const choose = (id: string) => userEvent.selectOptions(screen.getByTestId("urban-analysis"), id);
const runIt = () => userEvent.click(screen.getByTestId("urban-run"));

describe("UrbanAnalysisPanel — quality labels", () => {
  it("renders every one of the five qualities distinctly, in words (and an unknown one as unrecognised)", async () => {
    const api = makeApi({ status: vi.fn(async () => ({ ...STATUS, analyses: { ...STATUS.analyses, surface: { best_possible_quality: "mostly_fine", reason: null } } })) });
    open(api);
    const items = await screen.findAllByTestId("urban-status-item");
    const seen = Object.fromEntries(items.map((li) => [li.getAttribute("data-analysis"), within(li).getByTestId("urban-status-quality")]));
    expect(seen.sun).toHaveTextContent("Verified");
    expect(seen.shadow).toHaveTextContent("Indicative");
    expect(seen.sunlight).toHaveTextContent("Not verified");
    expect(seen.setbacks).toHaveTextContent("Data blocked — no value");
    expect(seen.wards).toHaveTextContent("Unavailable — not zero");
    expect(seen.surface).toHaveTextContent("Unrecognised quality “mostly_fine” — read as no value");
    // five different words, five different marks, five different outlines: never colour alone
    const five = ["sun", "shadow", "sunlight", "setbacks", "wards"].map((k) => seen[k]);
    expect(new Set(five.map((b) => b.getAttribute("data-quality"))).size).toBe(5);
    expect(new Set(five.map((b) => b.textContent)).size).toBe(5);
    expect(new Set(five.map((b) => b.querySelector("[aria-hidden]")?.textContent)).size).toBe(5);
    expect(new Set(five.map((b) => b.className.replace(/text-\S+|bg-\S+|border-(emerald|amber|fuchsia|red|slate)-\S+/g, "").replace(/\s+/g, " ").trim())).size).toBeGreaterThanOrEqual(4);
    expect(seen.surface).toHaveAttribute("data-quality", "unrecognised");
    // the reason of a blocked / unavailable analysis is on screen
    expect(within(items.find((li) => li.getAttribute("data-analysis") === "wards")!).getByTestId("urban-status-reason")).toHaveTextContent("no admitted ward boundary");
    expect(screen.getByTestId("urban-legal-standing")).toHaveTextContent(URBAN_LEGAL_SHORT);
  });

  it("shadow: overall and PER-BUILDING quality, quality by input, reasons, the legal note, provenance — and the outlines on the map", async () => {
    const api = makeApi();
    const { m } = open(api);
    await screen.findByTestId("urban-status");
    expect(screen.getByTestId("urban-idle")).toBeInTheDocument();
    await runIt();
    const result = await screen.findByTestId("urban-result");
    expect(within(result).getByTestId("urban-result-quality")).toHaveTextContent("Not verified");
    expect(within(result).getByTestId("urban-legal-note")).toHaveTextContent("Geometric measurement — not a statutory/legal determination.");
    expect(within(result).getByTestId("urban-legal-note")).toHaveTextContent("nothing here states compliance or non-compliance");
    const rows = within(result).getAllByTestId("urban-shadow-item");
    expect(rows.map((r) => r.getAttribute("data-quality"))).toEqual(["verified", "not_verified", "data_blocked"]);
    expect(within(rows[0]).getByTestId("urban-quality")).toHaveTextContent("Verified");
    expect(within(rows[1]).getByTestId("urban-quality")).toHaveTextContent("Not verified");
    expect(within(rows[1]).getByTestId("urban-reasons")).toHaveTextContent("synthetic / test-fixture input — never real-data evidence");
    expect(within(rows[1]).getByTestId("urban-input-marks")).toHaveTextContent("synthetic / test-fixture input · identity: synthetic · origin: simulated · rests on simulation");
    expect(within(rows[1]).getByTestId("urban-by-input")).toHaveTextContent("terrain:≈Indicative");
    // the building without a height: no value, said so — not 0
    expect(within(rows[2]).getByTestId("urban-shadow-withheld")).toHaveTextContent("No shadow value for this building.");
    expect(within(rows[2]).queryByTestId("urban-shadow-length")).toBeNull();
    expect(within(rows[2]).getByTestId("urban-reasons")).toHaveTextContent("no height assertion");
    expect(within(result).getByTestId("urban-counts")).toHaveTextContent("1 verified · 0 indicative · 1 not verified · 1 data blocked · 0 unavailable");
    expect(within(result).getAllByTestId("urban-input-source").pop()).toHaveAttribute("data-source", "twin");
    expect(within(result).getByTestId("urban-limitations")).toHaveTextContent("LoD1 prisms only");
    expect(within(result).getByTestId("urban-method")).toHaveTextContent("test method");
    // map: the two returned outlines are drawn; the analysed box too
    expect(m.count(URBAN_SHADOW_SOURCE)).toBe(2);
    expect(m.layers.has(URBAN_SHADOW_FILL)).toBe(true);
    expect(within(result).getByTestId("urban-shadow-drawn")).toHaveAttribute("data-drawn", "2");
    expect(m.count(URBAN_AREA_SOURCE)).toBe(1);
    expect(api.shadow).toHaveBeenCalledWith(expect.objectContaining({ source: "twin", at: "2026-06-21T10:00:00+03:00" }), expect.anything());
    const sent = (api.shadow as ReturnType<typeof vi.fn>).mock.calls[0][0].bbox as number[];
    expect((sent[2] - sent[0]) * 111.32).toBeLessThan(0.6);                  // the default 500 m box, not the 14.7 km² view
  });

  it("changing the analysis, the source, or closing the panel removes what was drawn", async () => {
    const { m, unmount } = open(makeApi());
    await screen.findByTestId("urban-status");
    await runIt();
    await screen.findByTestId("urban-result");
    expect(m.count(URBAN_SHADOW_SOURCE)).toBe(2);
    await choose("separation");
    expect(screen.queryByTestId("urban-result")).toBeNull();
    expect(m.sources.has(URBAN_SHADOW_SOURCE)).toBe(false);
    await choose("shadow");
    await runIt();
    await screen.findByTestId("urban-result");
    await userEvent.click(screen.getByTestId("urban-source-m6_candidates"));
    expect(screen.queryByTestId("urban-result")).toBeNull();
    expect(m.sources.has(URBAN_SHADOW_SOURCE)).toBe(false);
    await runIt();
    await screen.findByTestId("urban-result");
    unmount();
    expect([...m.sources.keys()]).toEqual([]);
    expect([...m.layers.keys()]).toEqual([]);
    expect(m.handlers.get("styledata")?.size ?? 0).toBe(0);
  });
});

describe("UrbanAnalysisPanel — sources and candidates", () => {
  it("the source switch sends source=, shows the M6 provenance, and labels candidates as candidates — never as building identities", async () => {
    const m6Shadow = { ...SHADOW, input_source: { ...M6_SRC, read: { leaf_tiles_read: 2, candidates_selected: 2 } },
      features: [{ ...SHADOW.features[1], id: "cand-0001", id_kind: "candidate_id", inputs: [{ ...building("cand-0001"), provenance: { source: "m6_candidates", tile: "0/0.glb" } }] }] };
    const api = makeApi({ status: vi.fn(async (s: string) => (s === "m6_candidates" ? { ...STATUS, input_source: M6_SRC } : STATUS)), shadow: vi.fn(async () => m6Shadow) });
    open(api);
    await screen.findByTestId("urban-status");
    expect(api.status).toHaveBeenLastCalledWith("twin", expect.anything());
    await userEvent.click(screen.getByTestId("urban-source-m6_candidates"));
    await waitFor(() => expect(api.status).toHaveBeenLastCalledWith("m6_candidates", expect.anything()));
    await waitFor(() => expect(screen.getByTestId("urban-status")).toHaveAttribute("data-source", "m6_candidates"));
    await runIt();
    const result = await screen.findByTestId("urban-result");
    expect(api.shadow).toHaveBeenLastCalledWith(expect.objectContaining({ source: "m6_candidates" }), expect.anything());
    const src = within(result).getByTestId("urban-input-source");
    expect(src).toHaveAttribute("data-source", "m6_candidates");
    expect(within(src).getByTestId("urban-source-manifest")).toHaveTextContent("ddeffce9aaaa");
    expect(within(src).getByTestId("urban-source-build-report")).toHaveTextContent("b111");
    expect(within(src).getByTestId("urban-source-execution")).toHaveTextContent("m4run-315a9a014dfc261d");
    expect(within(src).getByTestId("urban-source-d4")).toHaveTextContent("D-4 is open");
    expect(within(src).getByTestId("urban-source-synthetic")).toHaveTextContent("Development data — synthetic test fixture (artificial_test_fixture). Never real-data evidence.");
    const row = within(result).getByTestId("urban-shadow-item");
    expect(within(row).getByTestId("urban-candidate")).toHaveTextContent("Candidate footprint cand-0001 — not a building identity");
    expect(within(row).queryByTestId("urban-asset")).toBeNull();
    expect(row.textContent).not.toMatch(/Building identity|wsp:/);
  });

  it("privacy: the selected building fills the reference only when it is of the kind the source takes", async () => {
    const privacy = vi.fn(async (p: { source: string; ref: string }) => ({
      ...(p.source === "twin" ? { wsp_id: p.ref } : { candidate_id: p.ref, id_kind: "candidate_id", wsp_id: null }), status: "data_blocked", overlooking: null,
      evidence: { window_openings: false, floor_levels: false }, input_source: p.source === "twin" ? TWIN_SRC : M6_SRC,
      ...env("data_blocked", ["privacy / overlooking needs genuine window/opening positions AND floor levels from field survey or BIM (02 §7.4); missing: window_openings, floor_levels. Not available from any public source; never inferred"]) }));
    const api = makeApi({ privacy });
    open(api, { building: { kind: "candidate", candidateId: "cand-0042" } });
    await screen.findByTestId("urban-status");
    await choose("privacy");
    expect(screen.getByTestId("urban-ref")).toHaveValue("");               // a candidate is not offered as a wsp_id
    expect(screen.getByTestId("urban-ref-note")).toHaveTextContent("candidate footprint: it has no building identity");
    expect(screen.getByTestId("urban-ref-selected")).toBeDisabled();
    await runIt();
    expect(screen.getByTestId("urban-invalid")).toHaveTextContent("permanent identifier");
    expect(privacy).not.toHaveBeenCalled();
    await userEvent.click(screen.getByTestId("urban-source-m6_candidates"));
    await waitFor(() => expect(screen.getByTestId("urban-ref")).toHaveValue("cand-0042"));
    await runIt();
    const result = await screen.findByTestId("urban-result");
    expect(privacy).toHaveBeenLastCalledWith({ source: "m6_candidates", ref: "cand-0042" }, expect.anything());
    expect(within(result).getByTestId("urban-result-quality")).toHaveTextContent("Data blocked — no value");
    expect(within(result).getByTestId("urban-privacy-blocked")).toHaveTextContent("data blocked — no overlooking value");
    expect(within(result).getByTestId("urban-reasons")).toHaveTextContent("missing: window_openings, floor_levels");
    expect(within(result).getByTestId("urban-candidate")).toHaveTextContent("Candidate footprint cand-0042 — not a building identity");
    expect(within(result).getByTestId("urban-privacy-evidence")).toHaveTextContent("window openings: missing");
    expect(within(result).getByTestId("urban-legal-note")).toBeInTheDocument();
  });
});

describe("UrbanAnalysisPanel — no value is never zero", () => {
  it("sunlight withheld: the bounds and the reason, and NO value", async () => {
    const sunlight = vi.fn(async () => ({
      point: { lon: 36.81, lat: -1.285 }, date: "2026-06-21", sun_above_horizon_hours: 12.0, direct_sun_hours: null, buildings_considered: 4, buildings_without_usable_height: 2,
      direct_sun_hours_bounds: { min: 6.5, max: 9.25, basis: "min: every undetermined instant shaded; max: every undetermined instant lit — among the modelled footprints only" },
      obstruction_check: { could_obstruct: [{ id: WSP_B, samples: 17 }], could_obstruct_count: 1 }, input_source: TWIN_SRC,
      surface: { dsm_elevation_m: null, ...env("unavailable", ["no terrain output is configured on this server (TWIN_TERRAIN_ROOT): no surface elevation (unavailable, never 0 m)"]) },
      ...env("data_blocked", ["17 of 72 sun-up instants: the ray towards the sun crosses the footprint of 1 building(s) without a usable height, which could be of any height — the point's direct-sun value is withheld (only this point; the bounds are given)"],
             { quality_by_input: { identity: "not_verified", height: "data_blocked", terrain: "indicative", solar: "verified" } }) }));
    const api = makeApi({ sunlight });
    open(api);
    await screen.findByTestId("urban-status");
    await choose("sunlight");
    await runIt();
    expect(screen.getByTestId("urban-invalid")).toHaveTextContent("Give the point");
    await userEvent.click(screen.getByTestId("urban-point-centre"));
    expect(screen.getByTestId("urban-lon")).toHaveValue("36.810000");
    await runIt();
    const result = await screen.findByTestId("urban-result");
    expect(sunlight).toHaveBeenCalledWith({ lon: 36.81, lat: -1.285, date: "2026-06-21", stepMin: 10, source: "twin" }, expect.anything());
    expect(within(result).getByTestId("urban-sunlight-withheld")).toHaveTextContent("withheld — no value is given");
    expect(within(result).queryByTestId("urban-sunlight-value")).toBeNull();
    expect(within(result).getByTestId("urban-sunlight-bounds")).toHaveTextContent("between 6.5 h and 9.25 h");
    expect(within(result).getByTestId("urban-sunlight-bounds")).toHaveTextContent("every undetermined instant shaded");
    expect(within(result).getAllByTestId("urban-reasons").some((n) => /direct-sun value is withheld/.test(n.textContent ?? ""))).toBe(true);
    expect(within(result).getByTestId("urban-value-withheld")).toBeInTheDocument();
    expect(result.textContent).not.toMatch(/Direct-sun hours on 2026-06-21:\s*0/);
    expect(within(result).getByTestId("urban-surface-withheld")).toHaveTextContent("unavailable (never 0 m)");
    expect(within(result).queryByTestId("urban-surface-value")).toBeNull();
  });

  it("sunlight with a value shows the value (0 h included, when the API says 0)", async () => {
    const sunlight = vi.fn(async () => ({ point: { lon: 1, lat: 1 }, date: "2026-06-21", sun_above_horizon_hours: 12, direct_sun_hours: 0, buildings_considered: 3, buildings_without_usable_height: 0,
      input_source: TWIN_SRC, ...env("indicative", ["only a DSM exists"]) }));
    open(makeApi({ sunlight }));
    await screen.findByTestId("urban-status");
    await choose("sunlight");
    await userEvent.type(screen.getByTestId("urban-lon"), "36.81");
    await userEvent.type(screen.getByTestId("urban-lat"), "-1.285");
    await runIt();
    expect(await screen.findByTestId("urban-sunlight-value")).toHaveTextContent("0 h");
    expect(screen.queryByTestId("urban-sunlight-withheld")).toBeNull();
  });

  it("wards: unavailable is shown as unavailable with its reason — never 0, never blank", async () => {
    const unit = (code: string, over: Record<string, unknown>) => ({ code, level: "county", name: `County ${code}`, parent: null,
      boundary: { legal_status: "derived", source_id: "m3.geoboundaries_ken_adm1", operational_baseline: true, held_sources: ["m3.geoboundaries_ken_adm1"] }, ...over });
    const wards = vi.fn(async () => ({
      level: "county", scope_note: "wards unavailable: no admitted ward boundary is held — county level only", next_cursor: null, input_source: M6_SRC,
      units: [
        unit("KE-28", { indicators: null, zero_status: "unknown_not_zero",
          candidate_inventory_coverage: { m6_county: "mombasa", m4_candidates: 512, source_reported_heights: 3, ...env("not_verified", ["footprint identity not admitted (M5): a candidate footprint, not a canonical building"]) },
          ...env("unavailable", ["no building asset is held in this unit and its building inventory coverage is not validated: UNKNOWN, not zero"]) }),
        unit("KE-30", { indicators: { building_assets: 12, admitted_real_buildings: 0, synthetic_buildings: 12, not_admitted_buildings: 0, footprint_area_m2: 2400.5, unit_area_m2: 696000000, built_fraction: null },
          zero_status: null, candidate_inventory_coverage: { m6_county: null, m4_candidates: null, ...env("unavailable", ["this county is not covered by the M6 output (Nairobi, Mombasa, Nakuru only): candidate inventory coverage unknown — never zero"]) },
          ...env("not_verified", ["12 synthetic and 0 non-admitted building assets are counted"]) }),
        unit("KE-31", { indicators: { building_assets: 0, admitted_real_buildings: 0, synthetic_buildings: 0, not_admitted_buildings: 0, footprint_area_m2: 0, unit_area_m2: 7500000000, built_fraction: 0 },
          zero_status: "genuine_zero", ...env("indicative", ["genuine zero: the building inventory coverage of this unit is validated"]) }),
      ],
      ...env("unavailable", ["wards unavailable: no admitted ward boundary is held — county level only"]) }));
    open(makeApi({ wards }));
    await screen.findByTestId("urban-status");
    await choose("wards");
    await runIt();
    const result = await screen.findByTestId("urban-result");
    expect(wards).toHaveBeenCalledWith({ county: null, limit: 50, source: "twin" }, expect.anything());
    expect(within(result).getByTestId("urban-result-quality")).toHaveTextContent("Unavailable — not zero");
    const units = within(result).getAllByTestId("urban-ward-unit");
    // KE-28: no indicators at all — "unavailable", with the reason; no number is rendered for it
    expect(within(units[0]).getByTestId("urban-ward-unavailable")).toHaveTextContent("Indicators unavailable — unknown, not zero.");
    expect(within(units[0]).queryByTestId("urban-ward-indicators")).toBeNull();
    expect(within(units[0]).getByTestId("urban-ward-unknown")).toHaveTextContent("unknown — not zero");
    expect(within(units[0]).getByTestId("urban-reasons")).toHaveTextContent("UNKNOWN, not zero");
    expect(within(units[0]).getByTestId("urban-ward-candidates-value")).toHaveTextContent("512 candidate footprints, 3 with a source-reported height");
    // KE-30: a null indicator among values is "unavailable"; its candidate coverage is unavailable, not 0
    expect(within(units[1]).getByTestId("urban-ward-indicators")).toHaveTextContent("Built fractionunavailable");
    expect(within(units[1]).getByTestId("urban-ward-candidates-unavailable")).toHaveTextContent("unknown, never zero");
    expect(within(units[1]).queryByTestId("urban-ward-candidates-value")).toBeNull();
    expect(within(units[1]).getByTestId("urban-ward-candidates-reasons")).toHaveTextContent("not covered by the M6 output");
    // KE-31: a zero the API vouches for is shown as a genuine zero
    expect(within(units[2]).getByTestId("urban-ward-genuine-zero")).toBeInTheDocument();
    expect(within(units[2]).getByTestId("urban-ward-indicators")).toHaveTextContent("Building assets held0");
  });

  it("wards with no boundary at all: unavailable, not an empty list read as zero", async () => {
    const wards = vi.fn(async () => ({ level: null, units: [], next_cursor: null, input_source: TWIN_SRC,
      ...env("unavailable", ["no admitted ward or county boundary is held in this twin database: ward indicators are unavailable (unavailable is not zero)"]) }));
    open(makeApi({ wards }));
    await screen.findByTestId("urban-status");
    await choose("wards");
    await userEvent.selectOptions(screen.getByTestId("urban-ward-scope"), "county");
    await runIt();
    const result = await screen.findByTestId("urban-result");
    expect(wards).toHaveBeenCalledWith({ county: "KE-30", limit: 50, source: "twin" }, expect.anything());
    expect(within(result).getByTestId("urban-wards-unavailable")).toHaveTextContent("unavailable — not zero");
    expect(within(result).getByTestId("urban-reasons")).toHaveTextContent("unavailable is not zero");
    expect(within(result).queryByTestId("urban-ward-list")).toBeNull();
  });

  it("setbacks: data-blocked with the API's reason, no distance", async () => {
    const setbacks = vi.fn(async () => ({ bbox: [36.8, -1.29, 36.81, -1.28], parcels: 0, input_source: TWIN_SRC, distances: [],
      ...env("data_blocked", ["no genuine, authorised parcel boundary is held for this area: building-to-parcel-boundary (setback geometry) cannot be measured"]) }));
    open(makeApi({ setbacks }));
    await screen.findByTestId("urban-status");
    await choose("setbacks");
    await runIt();
    const result = await screen.findByTestId("urban-result");
    expect(within(result).getByTestId("urban-result-quality")).toHaveTextContent("Data blocked — no value");
    expect(within(result).getByTestId("urban-setbacks-withheld")).toHaveTextContent("No building-to-parcel-boundary distance is given.");
    expect(within(result).getByTestId("urban-reasons")).toHaveTextContent("no genuine, authorised parcel boundary is held");
    expect(within(result).getByTestId("urban-legal-note")).toHaveTextContent("not a statutory/legal determination");
    expect(within(result).queryByTestId("urban-setback-item")).toBeNull();
  });
});

describe("UrbanAnalysisPanel — separation", () => {
  const pair = (a: string, b: string, q: string, d: number | null) => ({ a, b, distance_m: d, resolution_m: 1, uncertainty_m: null, touching_or_overlapping: false,
    ...env(q, q === "verified" ? [] : ["positional accuracy not assessed"], { inputs: [building(a), building(b)], quality_by_input: { identity: "not_verified", positional: "indicative" } }) });
  const SEP = { bbox: [36.8, -1.29, 36.81, -1.28], input_source: TWIN_SRC, max_distance_m: 20, truncated: false,
    counts: { verified: 0, indicative: 1, not_verified: 1, data_blocked: 0, unavailable: 0 },
    pairs: [pair(WSP_A, WSP_B, "not_verified", 11), pair(WSP_A, "wsp:building:01J0M11TEST0000000000000C3", "indicative", 18)],
    nearest: [{ id: WSP_A, nearest_id: WSP_B, distance_m: 11, quality: "not_verified", quality_by_input: { identity: "not_verified" } }],
    ...env("not_verified", ["synthetic / test-fixture input — never real-data evidence"]) };

  it("per-pair quality and distance; lines for the pairs whose footprints are known are drawn, the rest are said not to be", async () => {
    const api = makeApi({ separation: vi.fn(async () => SEP) });
    const footprints = vi.fn(async () => new Map<string, Geometry>([[WSP_A, SQ(36.8)], [WSP_B, SQ(36.8002)]]));
    const { m } = open(api, { footprints });
    await screen.findByTestId("urban-status");
    await choose("separation");
    await userEvent.clear(screen.getByTestId("urban-max-distance"));
    await userEvent.type(screen.getByTestId("urban-max-distance"), "99");
    await runIt();
    expect(screen.getByTestId("urban-invalid")).toHaveTextContent("at most 50 m");
    await userEvent.clear(screen.getByTestId("urban-max-distance"));
    await userEvent.type(screen.getByTestId("urban-max-distance"), "20");
    await runIt();
    const result = await screen.findByTestId("urban-result");
    expect(api.separation).toHaveBeenCalledWith(expect.objectContaining({ source: "twin", maxDistanceM: 20 }), expect.anything());
    const rows = within(result).getAllByTestId("urban-pair-item");
    expect(rows.map((r) => r.getAttribute("data-quality"))).toEqual(["not_verified", "indicative"]);
    expect(within(rows[0]).getByTestId("urban-pair-distance")).toHaveTextContent("11 m");
    expect(within(rows[0]).getByTestId("urban-quality")).toHaveTextContent("Not verified");
    expect(within(rows[1]).getByTestId("urban-quality")).toHaveTextContent("Indicative");
    expect(rows[0]).toHaveTextContent("uncertainty not assessed");
    await waitFor(() => expect(within(result).getByTestId("urban-separation-lines")).toHaveTextContent("1 of 2 pair lines drawn"));
    expect(within(result).getByTestId("urban-separation-lines")).toHaveTextContent("1 not drawn");
    expect(m.count(URBAN_SEPARATION_SOURCE)).toBe(1);
    expect(m.layers.has(URBAN_SEPARATION_LINE)).toBe(true);
  });

  it("candidates: pairs are candidate footprints, and no line is claimed", async () => {
    const api = makeApi({ separation: vi.fn(async () => ({ ...SEP, input_source: M6_SRC, pairs: [pair("cand-1", "cand-2", "not_verified", 7)], nearest: [] })) });
    const footprints = vi.fn(async () => new Map<string, Geometry>());
    const { m } = open(api, { footprints });
    await screen.findByTestId("urban-status");
    await userEvent.click(screen.getByTestId("urban-source-m6_candidates"));
    await choose("separation");
    await runIt();
    const row = await screen.findByTestId("urban-pair-item");
    expect(within(row).getAllByTestId("urban-candidate").map((n) => n.textContent)).toEqual(["Candidate footprint cand-1 — not a building identity", "Candidate footprint cand-2 — not a building identity"]);
    expect(screen.getByTestId("urban-separation-lines")).toHaveTextContent("Lines are not drawn for candidate footprints");
    expect(footprints).not.toHaveBeenCalled();
    expect(m.sources.has(URBAN_SEPARATION_SOURCE)).toBe(false);
  });

  it("a truncated pair list is said to be incomplete", async () => {
    open(makeApi({ separation: vi.fn(async () => ({ ...SEP, truncated: true })) }));
    await screen.findByTestId("urban-status");
    await choose("separation");
    await runIt();
    expect(await screen.findByTestId("urban-separation-truncated")).toHaveTextContent("NOT the complete answer — narrow the area");
  });
});

describe("UrbanAnalysisPanel — loading, empty, refusals and failures", () => {
  it("loading, then an empty area: said to be empty and data-blocked, nothing drawn", async () => {
    let release: (v: unknown) => void = () => undefined;
    const shadow = vi.fn(() => new Promise((r) => { release = r; }));
    const { m } = open(makeApi({ shadow }));
    await screen.findByTestId("urban-status");
    await runIt();
    expect(screen.getByTestId("urban-loading")).toHaveTextContent("Running shadows…");
    expect(screen.getByTestId("urban-run")).toBeDisabled();
    expect(screen.getByTestId("urban-live")).toHaveTextContent("Running shadows…");
    release({ bbox: [36.8, -1.29, 36.81, -1.28], input_source: TWIN_SRC, sun: null, features: [],
      ...env("data_blocked", ["no building footprint in this area to cast a shadow from", "no active building asset with a footprint in this bbox"]) });
    const result = await screen.findByTestId("urban-result");
    expect(within(result).getByTestId("urban-empty")).toHaveTextContent("No building footprint in this area");
    expect(within(result).getByTestId("urban-result-quality")).toHaveTextContent("Data blocked — no value");
    expect(within(result).getByTestId("urban-shadow-drawn")).toHaveAttribute("data-drawn", "0");
    expect(m.sources.has(URBAN_SHADOW_SOURCE)).toBe(false);
    expect(screen.getByTestId("urban-live")).toHaveTextContent("Shadows: Data blocked — no value is given.");
  });

  it("413: a plain 'narrow the area' with the API's limit — no result, nothing drawn", async () => {
    const shadow = vi.fn(async () => { throw new TwinApiError(413, "query_too_large", "bbox covers 14.70 km²; the limit is 1 km²", "req-9", { area_km2: 14.7, max_km2: 1 }); });
    const { m } = open(makeApi({ shadow }));
    await screen.findByTestId("urban-status");
    await userEvent.click(screen.getByTestId("urban-area-view"));
    expect(screen.getByTestId("urban-area-too-large")).toHaveTextContent("the twin will refuse it rather than analyse part of it");
    await runIt();
    const err = await screen.findByTestId("urban-error");
    expect(err).toHaveAttribute("data-kind", "too_large");
    expect(err).toHaveAttribute("role", "alert");
    expect(err).toHaveTextContent("Narrow the area");
    expect(err).toHaveTextContent("never computed on part of an area");
    expect(within(err).getByTestId("urban-error-limit")).toHaveTextContent("The largest area the twin analyses is 1 km².");
    expect(within(err).getByTestId("urban-error-detail")).toHaveTextContent("bbox covers 14.70 km²; the limit is 1 km²");
    expect(within(err).queryByTestId("urban-retry")).toBeNull();
    expect(screen.queryByTestId("urban-result")).toBeNull();
    expect(m.sources.has(URBAN_SHADOW_SOURCE)).toBe(false);
  });

  it("422, 401, 403, a network failure and an unavailable source are each said in plain words", async () => {
    const errors: [TwinApiError, string, string][] = [
      [new TwinApiError(422, "invalid_input", "`at` must lie between the years 1800 and 2100"), "invalid", "The request was not accepted"],
      [new TwinApiError(401, "unauthorized", "no session"), "signed_out", "Your session has ended"],
      [new TwinApiError(403, "forbidden", "no"), "forbidden", "This account cannot use urban analysis"],
      [new TwinApiError(0, "network_error", "unreachable"), "network", "The twin could not be reached"],
      [new TwinApiError(503, "content_unavailable", "No M6 candidate tile output is configured on this server (TWIN_TILES3D_ROOT): source=m6_candidates is unavailable"), "source_unavailable", "This input source is unavailable on this server"],
    ];
    const shadow = vi.fn();
    open(makeApi({ shadow }));
    await screen.findByTestId("urban-status");
    for (const [e, kind, title] of errors) {
      shadow.mockRejectedValueOnce(e);
      await runIt();
      await waitFor(() => expect(screen.getByTestId("urban-error")).toHaveAttribute("data-kind", kind));
      expect(screen.getByTestId("urban-error")).toHaveTextContent(title);
      expect(screen.queryByTestId("urban-result")).toBeNull();
    }
    // a failure that may pass can be tried again
    shadow.mockResolvedValueOnce(SHADOW);
    await userEvent.click(screen.getByTestId("urban-retry"));
    expect(await screen.findByTestId("urban-result")).toBeInTheDocument();
  });

  it("the status of an unavailable source says so (503), and can be asked again", async () => {
    const status = vi.fn().mockRejectedValueOnce(new TwinApiError(503, "content_unavailable", "No M6 candidate tile output is configured")).mockResolvedValue(STATUS);
    open(makeApi({ status }));
    const err = await screen.findByTestId("urban-status-error");
    expect(err).toHaveTextContent("This input source is unavailable on this server");
    await userEvent.click(within(err).getByTestId("urban-retry"));
    expect(await screen.findByTestId("urban-status")).toBeInTheDocument();
  });

  it("an answer that arrives after the analysis was changed is not shown", async () => {
    let release: (v: unknown) => void = () => undefined;
    const { m } = open(makeApi({ shadow: vi.fn(() => new Promise((r) => { release = r; })) }));
    await screen.findByTestId("urban-status");
    await runIt();
    await choose("wards");
    release(SHADOW);
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByTestId("urban-result")).toBeNull();
    expect(screen.getByTestId("urban-idle")).toBeInTheDocument();
    expect(m.sources.has(URBAN_SHADOW_SOURCE)).toBe(false);
  });
});

describe("UrbanAnalysisPanel — keyboard and the map", () => {
  it("is operable with the keyboard alone: open, choose, run, read, close — focus returns to the button", async () => {
    const m = fakeMap();
    const sun = vi.fn(async () => ({ at: "2026-06-21T07:00:00+00:00", lat: -1.285, lon: 36.81, sun_up: true,
      sun: { azimuth_deg: 62.1, elevation_deg: 40.2, apparent_elevation_deg: 40.22, zenith_deg: 49.8, declination_deg: 23.4, equation_of_time_min: -1.8 },
      ...env("verified", [], { limitations: ["solar position only: says nothing about obstruction"] }) }));
    const user = userEvent.setup();
    render(<UrbanAnalysis getMap={() => m.map} view={VIEW} building={null} county="KE-30" api={makeApi({ sun })} now={() => new Date("2026-06-21T06:00:00Z")} />);
    const opener = screen.getByTestId("urban-panel-open");
    expect(opener).toHaveAttribute("aria-expanded", "false");
    opener.focus();
    await user.keyboard("{Enter}");
    const panel = await screen.findByTestId("urban-panel");
    expect(opener).toHaveAttribute("aria-expanded", "true");
    expect(panel).toHaveAccessibleName("Urban analysis");
    await waitFor(() => expect(screen.getByRole("heading", { name: "Urban analysis" })).toHaveFocus());
    await screen.findByTestId("urban-status");
    // every control has a name
    expect(screen.getByRole("radio", { name: /Twin database/ })).toBeChecked();
    expect(screen.getByRole("radio", { name: /M6 candidate footprints/ })).not.toBeChecked();
    const select = screen.getByRole("combobox", { name: "Analysis" });
    select.focus();
    await user.selectOptions(select, "sun");
    await user.tab();                                                     // longitude
    expect(screen.getByRole("textbox", { name: "Longitude" })).toHaveFocus();
    await user.keyboard("36.81");
    await user.tab();
    expect(screen.getByRole("textbox", { name: "Latitude" })).toHaveFocus();
    await user.keyboard("-1.285{Enter}");                                 // Enter in the form runs the analysis
    const result = await screen.findByTestId("urban-result");
    expect(sun).toHaveBeenCalledWith({ lon: 36.81, lat: -1.285, at: "2026-06-21T10:00:00+03:00", surface: false }, expect.anything());
    expect(within(result).getByTestId("urban-result-quality")).toHaveTextContent("Verified");
    expect(within(result).getByTestId("urban-sun-up")).toHaveTextContent("The sun is above the horizon");
    expect(within(result).getByTestId("urban-input-source")).toHaveTextContent("Input source: none");
    expect(screen.getByRole("status")).toHaveTextContent("Sun position: Verified.");
    expect(m.count(URBAN_POINT_SOURCE)).toBe(1);                          // the analysed point is on the map
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByTestId("urban-panel")).toBeNull());
    await waitFor(() => expect(opener).toHaveFocus());
    expect(opener).toHaveAttribute("aria-expanded", "false");
    expect([...m.sources.keys()]).toEqual([]);
  });

  it("a point can be picked on the map as well (never the only way)", async () => {
    const { m } = open(makeApi());
    await screen.findByTestId("urban-status");
    await choose("sunlight");
    await userEvent.click(screen.getByTestId("urban-point-pick"));
    expect(screen.getByTestId("urban-point-pick")).toHaveAttribute("aria-pressed", "true");
    expect(m.canvas.style.cursor).toBe("crosshair");
    m.fire("click", { lngLat: { lng: 36.8123456789, lat: -1.2871234 } });
    await waitFor(() => expect(screen.getByTestId("urban-lon")).toHaveValue("36.812346"));
    expect(screen.getByTestId("urban-lat")).toHaveValue("-1.287123");
    expect(screen.getByTestId("urban-point-pick")).toHaveAttribute("aria-pressed", "false");
    expect(m.canvas.style.cursor).toBe("");
  });

  it("the overlay survives a style replacement (the workspace's setStyle) and is drawn again", () => {
    const m = fakeMap();
    const data = { ...NO_URBAN_OVERLAY, shadows: { type: "FeatureCollection" as const, features: [{ type: "Feature" as const, geometry: SQ(36.8), properties: {} }] } };
    drawUrban(m.map, data);
    const stop = keepUrbanOverlay(m.map, () => data);
    m.sources.clear(); m.layers.clear();                                    // what map.setStyle does to foreign sources
    m.fire("styledata");
    expect(m.count(URBAN_SHADOW_SOURCE)).toBe(1);
    expect(m.layers.has(URBAN_SHADOW_FILL)).toBe(true);
    stop();
    m.sources.clear(); m.layers.clear();
    m.fire("styledata");
    expect(m.sources.size).toBe(0);
  });
});
