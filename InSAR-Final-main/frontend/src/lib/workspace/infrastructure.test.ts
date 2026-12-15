// M10 critical infrastructure in the workspace's layer registry. Every answer below has the shape of the twin's
// infrastructure routes (twin/api/infrastructure.py, as tested in twin/tests/test_twin_api_infrastructure.py) and is
// SYNTHETIC: a test of the client software with controlled fixtures (unit tests, no browser, no twin), not evidence
// about any real road, bridge, dam, utility or facility — none is acquired.
import { afterEach, describe, expect, it, vi } from "vitest";
import { AOIS, AOI_HURUMA, basemap, bundle } from "../../test-utils/workspaceFixtures";
import { scene } from "../../test-utils/twin3dFixtures";
import {
  C4_BRIDGE, C4_DAM_INTERNAL, C0_BRIDGES, C0_DAM, C0_FACILITY, C0_ROAD, COUNTIES, FAMILIES, STATES, assetsPage, coverageAnswer, exportAnswer,
  FORBIDDEN, feature,
} from "../../test-utils/infrastructureFixtures";
import {
  BRIDGE_KIND_LABEL, NOT_NO_INFRASTRUCTURE, admitAsset, coverageCategory, coverageText, featureInfo, infraCollection, pickInfrastructure, qualityLines,
  readCoverage, registerInfrastructure, sanitizeExport, type InfraContext, type InfraLayerId,
} from "./infrastructure";
import { LAYER, LAYERS, availability, availabilityText, defaultLayerStates, isSwitchable, type AvailabilityContext } from "./layers";
import { buildStyle, describeStyle, INFRA_SOURCE } from "./mapStyle";
import { twinApi } from "../twinApi";

const ctx = (infrastructure: InfraContext | undefined, over: Partial<AvailabilityContext> = {}): AvailabilityContext => ({
  city: "nairobi", basemap: basemap(), scene: scene(), sceneState: "ready", aois: AOIS, insarError: null, activeAoi: AOI_HURUMA, bundle: bundle(),
  shops: { count: 0, partial: false, signedIn: true }, flood: { state: "loading" }, landslide: { state: "loading" }, viewKm2: 0.5, infrastructure, ...over,
});
const ready = (answer = coverageAnswer(), page: unknown = null): InfraContext => ({
  coverage: readCoverage(answer), assets: page ? { state: "ready", registry: registerInfrastructure(page) } : { state: "idle" },
});
const INFRA: InfraLayerId[] = ["infraBridges", "infraRoads", "infraDams", "infraFacilities", "infraUtilities", "infraRestricted"];
/** Words that would turn a missing layer into a statement about the world. The one sentence allowed to name
 *  "no infrastructure" is the one that says a state is NOT that — removed before the search. */
const claimsAbsence = (text: string | null) =>
  /\bno (infrastructure|bridges?|roads?|dams?|facilit(y|ies)|utilit(y|ies))\b|\bnone (here|exist)|\bcomplete\b|\d+(\.\d+)?\s?%/i
    .test((text ?? "").replace(/not ‘no (sensitive )?infrastructure’/gi, "").replace(/not 'no infrastructure'/gi, ""));

afterEach(() => vi.unstubAllGlobals());

describe("layer registration", () => {
  it("registers the infrastructure group: bridges first-class and on by default, utilities and C4 as status only", () => {
    const infra = LAYERS.filter((l) => l.group === "infrastructure").map((l) => [l.id, l.kind, l.defaultOn]);
    expect(infra).toEqual([["infraBridges", "map", true], ["infraRoads", "map", false], ["infraDams", "map", false], ["infraFacilities", "map", false],
                           ["infraUtilities", "status", false], ["infraRestricted", "status", false]]);
    expect(defaultLayerStates().infraBridges.on).toBe(true);
    expect(defaultLayerStates().infraUtilities.on).toBe(false);
    expect(LAYER.infraBridges.legend("dark").map((i) => i.label)).toEqual(Object.values(BRIDGE_KIND_LABEL));
    expect(LAYER.infraBridges.legend("dark").map((i) => i.label)).toEqual(["Road bridge", "Railway bridge", "Pedestrian bridge", "Culvert", "Bridge — other or unstated type"]);
    expect(LAYER.infraDams.limitation).toContain("Internal dam components are sensitive (class C4) and are never shown");
    for (const id of ["infraUtilities", "infraRestricted"] as const) expect(LAYER[id].legend("natural")).toEqual([]);
  });

  it("draws each family through its own style layers, from one source, controlled by its own switch", () => {
    const states = defaultLayerStates();
    for (const id of ["infraRoads", "infraDams", "infraFacilities"] as const) states[id] = { on: true, opacity: 1 };
    const layers = describeStyle(buildStyle({ theme: "dark", basemap: null, terrain: null, layers: states, identities: null,
                                              infrastructure: infraCollection(registerInfrastructure(assetsPage())) }));
    const of = (owner: string) => layers.filter((l) => l.owner === owner).map((l) => [l.id, l.visible]);
    expect(of("infraBridges")).toEqual([["infra-bridges-fill", true], ["infra-bridges-line", true], ["infra-bridges-point", true]]);
    expect(of("infraRoads")).toEqual([["infra-roads", true]]);
    states.infraBridges = { on: false, opacity: 1 };
    const off = describeStyle(buildStyle({ theme: "dark", basemap: null, terrain: null, layers: states, infrastructure: infraCollection(null) }));
    expect(off.filter((l) => l.owner === "infraBridges").every((l) => !l.visible)).toBe(true);
    expect(off.find((l) => l.id === "infra-roads")?.visible).toBe(true);
  });
});

describe("bridges are a visible layer of their own, their kinds told apart", () => {
  it("is switchable where the county holds public bridge records, and draws road, railway, pedestrian bridges and culverts", () => {
    const c = ready(coverageAnswer({ synthetic: { "bridge|KE-30": 6 } }), assetsPage());
    const a = availability("infraBridges", ctx(c));
    expect(a.state).toBe("limited");
    expect(isSwitchable(a)).toBe(true);
    expect(availabilityText(a)).toContain("6 public records registered — 6 of them SYNTHETIC test records, not real infrastructure");
    expect(availabilityText(a)).toContain("6 records in view (6 SYNTHETIC)");
    expect(availabilityText(a)).toContain("Positional accuracy NOT VERIFIED");
    const kinds = infraCollection(registerInfrastructure(assetsPage())).features.filter((f) => f.properties.family === "bridge")
      .map((f) => [f.properties.wsp_id, f.properties.kind]);
    expect(kinds).toEqual(C0_BRIDGES.map((b) => [b.wsp_id, ({ road_bridge: "road", rail_bridge: "railway", railway_bridge: "railway", footbridge: "pedestrian",
      pedestrian_bridge: "pedestrian", culvert: "culvert" } as Record<string, string>)[b.asset_type]]));
    // the style colours them by kind
    const raw = buildStyle({ theme: "dark", basemap: null, terrain: null, layers: defaultLayerStates(), infrastructure: infraCollection(null) }).layers.find((l) => l.id === "infra-bridges-line") as unknown as { paint: Record<string, unknown> };
    expect(JSON.stringify(raw.paint["line-color"])).toContain("railway");
    expect(JSON.stringify(raw.paint["line-color"])).toContain("culvert");
  });

  it("an unknown bridge type is drawn as 'other or unstated' — never as a road bridge", () => {
    const reg = registerInfrastructure({ features: [feature({ family: "bridge", asset_type: "aqueduct_bridge" })], next_cursor: null });
    expect(reg.features[0].bridgeKind).toBe("other");
    expect(reg.features[0].typeLabel).toBe("Bridge — other or unstated type (“aqueduct_bridge”)");
  });

  it("zoomed out: still switchable, and says to zoom in instead of looking empty", () => {
    const a = availability("infraBridges", ctx(ready(coverageAnswer({ synthetic: { "bridge|KE-30": 6 } })), { viewKm2: 4 }));
    expect(a.state).toBe("limited");
    expect(availabilityText(a)).toContain("Zoom in: records are read for views of 1 km² or less. Nothing drawn at this zoom is not an absence.");
  });
});

describe("coverage states — every state, every family × county, said truthfully", () => {
  it("reads every family × county (15) into a cell for every state the twin may give — and never as 'no infrastructure'", () => {
    let checked = 0;
    for (const [state, category] of STATES) {
      const cov = readCoverage(coverageAnswer({ state: () => state }));
      if (cov.state !== "ready") throw new Error("not ready");
      expect(cov.cells).toHaveLength(15);
      expect(new Set(cov.cells.map((c) => `${c.family}|${c.county}`)).size).toBe(15);
      for (const family of FAMILIES) for (const county of COUNTIES) {
        const cell = cov.cells.find((c) => c.family === family && c.county === county)!;
        expect([family, county, state, cell.category]).toEqual([family, county, state, category]);
        expect(coverageText(cell)).toContain(NOT_NO_INFRASTRUCTURE);
        expect(claimsAbsence(coverageText(cell)), coverageText(cell)).toBe(false);
        checked += 1;
      }
    }
    expect(checked).toBe(15 * STATES.length);
  });

  it("each state's availability for every drawn family and county: data unavailable / not acquired is not 'no infrastructure'", () => {
    const cities = { "KE-30": "nairobi", "KE-28": "mombasa", "KE-31": "nakuru" } as const;
    for (const [state, category] of STATES) {
      const c = ready(coverageAnswer({ state: () => state }));
      for (const county of COUNTIES) for (const id of INFRA) {
        const a = availability(id, ctx(c, { city: cities[county] }));
        const text = availabilityText(a);
        expect(claimsAbsence(text), `${state} ${county} ${id}: ${text}`).toBe(false);
        if (id === "infraUtilities" || id === "infraRestricted") { expect(a.state).toBe("status_only"); continue; }
        // zero public records: whatever the state, nothing can be switched on — and it says why, in the state's words
        expect(a.state).toBe("unavailable");
        expect(text).toContain(NOT_NO_INFRASTRUCTURE);
        if (category === "not_acquired") expect(text).toContain("Not acquired");
        if (category === "unavailable") expect(text).toContain("Data unavailable");
        if (category === "unknown") expect(text).toContain("Unknown — not verified");
      }
    }
  });

  it("maps the states it knows, the backend's additional spellings, and refuses 'validated' — anything else is unknown", () => {
    expect(coverageCategory("processed awaiting QC")).toBe("awaiting_qc");
    expect(coverageCategory("outside_coverage")).toBe("outside_coverage");
    expect(coverageCategory("Not acquired")).toBe("not_acquired");
    expect(coverageCategory("inconsistent_coverage_record")).toBe("invalid");
    expect(coverageCategory("invalid")).toBe("invalid");
    expect(coverageCategory("validated")).toBe("invalid");                    // no infrastructure layer is validated in this version
    expect(coverageCategory("validated_with_limitations")).toBe("invalid");
    expect(coverageCategory("no_infrastructure")).toBe("unknown");            // not a state: never believed as an absence
    expect(coverageCategory(null)).toBe("unknown");
    expect(coverageCategory(42)).toBe("unknown");
  });

  it("a family × county the answer leaves out is unknown, not verified — never an empty world", () => {
    const answer = coverageAnswer();
    answer.coverage = answer.coverage.filter((e) => !(e.family === "bridge" && e.county === "KE-28"));
    const cov = readCoverage(answer);
    if (cov.state !== "ready") throw new Error("not ready");
    expect(cov.cells).toHaveLength(15);
    const cell = cov.cells.find((c) => c.family === "bridge" && c.county === "KE-28")!;
    expect([cell.state, cell.category]).toEqual([null, "unknown"]);
    expect(coverageText(cell)).toContain("no state given");
    const a = availability("infraBridges", ctx({ coverage: cov, assets: { state: "idle" } }, { city: "mombasa" }));
    expect(a.state).toBe("unavailable");
    expect(availabilityText(a)).toContain("Unknown — not verified");
  });

  it("while the twin is asked, and when it does not answer: nothing is known — said as such", () => {
    expect(availability("infraBridges", ctx(undefined)).state).toBe("loading");
    expect(availability("infraBridges", ctx({ coverage: { state: "loading" }, assets: { state: "idle" } })).state).toBe("loading");
    const down = availability("infraBridges", ctx({ coverage: { state: "error", message: "the twin is not answering" }, assets: { state: "idle" } }));
    expect(down.state).toBe("unavailable");
    expect(availabilityText(down)).toContain("could not be read (the twin is not answering)");
    expect(availabilityText(down)).toContain(NOT_NO_INFRASTRUCTURE);
    expect(readCoverage({ nope: 1 }).state).toBe("error");
    expect(readCoverage(null).state).toBe("error");
  });

  it("computes no completeness percentage: only the counts and statuses the API states", () => {
    const lines = qualityLines({ scope: "class C0 records only", summary: { real_records: 0, synthetic_records: 108, attribute_completeness: "NOT RUN",
      sensitivity_assignment: "NOT RUN", positional_accuracy: "NOT VERIFIED", freshness: "NOT VERIFIED" },
      cells: [{ family: "road", attribute_completeness: { value: 0.5, status: "FAIL" } }] });
    expect(lines.join(" ")).toContain("Attribute completeness: NOT RUN");
    expect(lines.join(" ")).not.toMatch(/%/);
    expect(qualityLines({})).toEqual(["The quality report could not be read."]);
  });
});

describe("class C4 never enters the layer registry", () => {
  it("drops C4 (dam internals included), unclassified, other classes, utilities, audited reads and malformed identities — keeping nothing of them", () => {
    const reg = registerInfrastructure(assetsPage({ extra: true }));
    expect(reg.features.map((f) => f.wspId).sort()).toEqual([...C0_BRIDGES, C0_ROAD, C0_DAM, C0_FACILITY].map((f) => f.wsp_id).sort());
    expect(reg.withheld).toBe(8);
    expect(reg.features.every((f) => f.family !== "utility")).toBe(true);
    const held = JSON.stringify([reg, infraCollection(reg)]);
    for (const s of FORBIDDEN) expect(held, s).not.toContain(s);
    // … and the map's source is built from it alone
    const style = buildStyle({ theme: "natural", basemap: null, terrain: null, layers: defaultLayerStates(), infrastructure: infraCollection(reg) });
    const source = JSON.stringify((style.sources as Record<string, unknown>)[INFRA_SOURCE]);
    for (const s of FORBIDDEN) expect(source, s).not.toContain(s);
  });

  it("refuses a record whatever else it says, unless it states class C0 exactly", () => {
    for (const cls of ["C4", "c0", "C1", "", null, undefined]) {
      expect("rejected" in admitAsset(feature({ sensitivity_class: cls as string })), String(cls)).toBe(true);
    }
    expect(admitAsset(feature({ wsp_id: "not-an-id" }))).toEqual({ rejected: "no_identity" });
    expect(admitAsset(feature({ family: "utility", asset_type: "power_line" }))).toEqual({ rejected: "never_public_family" });
    expect(admitAsset(feature({ audited: true }))).toEqual({ rejected: "not_public" });
    expect(admitAsset(feature({ geometry: null }))).toEqual({ rejected: "no_geometry" });
    expect(admitAsset(feature({ family: "pipeline" }))).toEqual({ rejected: "unknown_family" });
    expect("feature" in admitAsset(feature())).toBe(true);
  });

  it("the C4 status row says it is withheld, notes generalised cells without drawing them, and that dropped records were not shown", () => {
    const a = availability("infraRestricted", ctx(ready(coverageAnswer(), assetsPage({ extra: true, cells: true }))));
    expect(a.state).toBe("status_only");
    expect(isSwitchable(a)).toBe(false);
    const t = availabilityText(a)!;
    expect(t).toContain("Sensitive infrastructure (class C4) is withheld from this map");
    expect(t).toContain("generalised presence (1 km cells) for: Utility assets (power, water, sanitation) — not drawn by this client");
    expect(t).toContain("8 records that this client may not show reached it and were dropped unseen");
    for (const s of FORBIDDEN) expect(t).not.toContain(s);
    expect(claimsAbsence(t)).toBe(false);
    const u = availability("infraUtilities", ctx(ready()));
    expect(u.state).toBe("status_only");
    expect(availabilityText(u)).toContain("Utility assets are sensitive infrastructure (class C4): never shown to a public reader");
  });
});

describe("map queries and feature information", () => {
  const reg = registerInfrastructure(assetsPage({ extra: true }));

  it("a click selects only a record the registry holds: a C4 identifier under the pointer selects nothing", () => {
    expect(pickInfrastructure([{ properties: { wsp_id: C4_BRIDGE.wsp_id } }], reg)).toBeNull();
    expect(pickInfrastructure([{ properties: { wsp_id: C4_DAM_INTERNAL.wsp_id } }, { properties: { wsp_id: C0_DAM.wsp_id } }], reg)?.wspId).toBe(C0_DAM.wsp_id);
    expect(pickInfrastructure([{ properties: null }, {}], reg)).toBeNull();
    expect(featureInfo(reg, C4_BRIDGE.wsp_id)).toBeNull();
    expect(featureInfo(null, C0_DAM.wsp_id)).toBeNull();
  });

  it("describes a record by family and type, with its source, version, date, licence, missing attributes, accuracy and SYNTHETIC label", () => {
    const f = featureInfo(reg, C0_BRIDGES[1].wsp_id)!;
    expect(f).toMatchObject({ family: "bridge", typeLabel: "Railway bridge", bridgeKind: "railway", synthetic: true, positionalAccuracy: "NOT VERIFIED",
                              county: "KE-30", missing: ["owner_operator"], ownerOperator: null });
    expect(f.syntheticNote).toContain("SYNTHETIC TEST FIXTURE");
    expect(f.sources).toMatchObject([{ sourceId: "m10.synthetic_fixture", catalogueRef: "SYNTHETIC", version: "fixture-1", date: "2026-12-01", licence: "synthetic_no_licence" }]);
  });

  it("keeps several sources of one record when the contract lists them (multi-source), each as given", () => {
    const one = admitAsset(feature({ sources: [{ source_id: "m10.synthetic_fixture", source_version: "fixture-2", licence: "synthetic_no_licence" }] }));
    if (!("feature" in one)) throw new Error("rejected");
    expect(one.feature.sources.map((s) => s.version)).toEqual(["fixture-1", "fixture-2"]);
  });
});

describe("the backend's additive fields (contract hardening, read tolerantly)", () => {
  it("acts on `coverage_state` when the answer gives it, over the ADR-0009 `state`", () => {
    const answer = coverageAnswer();
    answer.coverage = answer.coverage.map((e) => (e.family === "utility" ? { ...e, state: "acquired", coverage_state: "restricted" } : e));
    const cov = readCoverage(answer);
    if (cov.state !== "ready") throw new Error("not ready");
    expect(cov.cells.filter((c) => c.family === "utility").map((c) => c.category)).toEqual(["restricted", "restricted", "restricted"]);
    expect(coverageCategory("invalid_inconsistent")).toBe("invalid");
  });

  it("takes the bridge kind from `bridge_subtype`, drops a dam-internal component even if it says C0, and flags a pending review", () => {
    const reg = registerInfrastructure({ next_cursor: null, features: [
      feature({ wsp_id: "wsp:bridge:01JF0000000000000000000071", asset_type: "other", bridge_subtype: "pedestrian" }),
      feature({ wsp_id: "wsp:bridge:01JF0000000000000000000072", asset_type: "rail_bridge", bridge_subtype: "not-a-subtype" }),
      feature({ wsp_id: "wsp:dam_reservoir:01JF0000000000000000000073", family: "dam_reservoir", asset_type: "dam_outlet_works" }),
      feature({ wsp_id: "wsp:dam_reservoir:01JF0000000000000000000074", family: "dam_reservoir", asset_type: "dam_internal_newly_named" }),
      feature({ wsp_id: "wsp:bridge:01JF0000000000000000000075", review_pending: true,
                sources: [{ source_id: "m10.synthetic_fixture", source_record_id: "SYN-2", source_version: "fixture-2", observed_on: "2026-12-10",
                            evidence_kind: "observed_feature_candidate", review_state: "pending_review", synthetic: true }] }),
    ] });
    expect(reg.features.map((f) => [f.wspId.slice(-2), f.bridgeKind, f.typeLabel])).toEqual([
      ["71", "pedestrian", "Pedestrian bridge"], ["72", "railway", "Railway bridge"], ["75", "road", "Road bridge"]]);
    expect(reg.withheld).toBe(2);
    const f = reg.features[2];
    expect(f.reviewPending).toBe(true);
    expect(f.sources[1]).toMatchObject({ version: "fixture-2", date: "2026-12-10", evidence: "observed_feature_candidate", review: "pending_review" });
  });
});

describe("export", () => {
  it("writes admitted public records only, even if the answer held a C4 record; says what it is", () => {
    const out = sanitizeExport(exportAnswer());
    expect(out.kept).toBe(C0_BRIDGES.length + 3);
    expect(out.withheld).toBe(2);
    expect(out.collection.restricted).toEqual({ class: "C4", exported: false });
    expect(out.collection.note).toContain("Sensitive infrastructure (class C4) is never exported");
    expect(out.collection.note).toContain("not 'no infrastructure'");
    expect(out.collection.note).toContain("SYNTHETIC");
    expect(out.collection.features.every((f) => f.properties.sensitivity_class === "C0")).toBe(true);
    for (const s of FORBIDDEN) expect(JSON.stringify(out), s).not.toContain(s);
    expect(sanitizeExport(null).kept).toBe(0);
  });

  it("asks the export route for public records only: never include_restricted, never an access reason; and has no restricted call", async () => {
    const calls: { url: string; headers: Record<string, string> }[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init: RequestInit) => {
      calls.push({ url: String(url), headers: init.headers as Record<string, string> });
      return new Response(JSON.stringify(exportAnswer()), { status: 200, headers: { "Content-Type": "application/json" } });
    }));
    await twinApi.infrastructureExport([36.8, -1.3, 36.81, -1.29]);
    await twinApi.infrastructureAssets([36.8, -1.3, 36.81, -1.29]);
    await twinApi.infrastructureAsset(C0_DAM.wsp_id);
    expect(calls.map((c) => c.url.replace(/\?.*/, ""))).toEqual(["/twin-api/v1/infrastructure/export", "/twin-api/v1/infrastructure/assets",
      `/twin-api/v1/infrastructure/assets/${encodeURIComponent(C0_DAM.wsp_id)}`]);
    for (const c of calls) {
      expect(c.url).not.toContain("include_restricted");
      expect(Object.keys(c.headers).map((h) => h.toLowerCase())).not.toContain("x-access-reason");
    }
    expect(Object.keys(twinApi).filter((k) => /restricted/i.test(k))).toEqual([]);
  });
});
