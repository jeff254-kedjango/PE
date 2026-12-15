// SYNTHETIC answers of the twin's M10 infrastructure routes (twin/api/infrastructure.py), shaped as the API returns
// them (twin/tests/test_twin_api_infrastructure.py). For unit tests of the client only: no record here is a real
// road, bridge, dam, utility or facility, and none comes from a real source. The records that must NEVER reach the map
// (class C4, unclassified, another class, a utility, an audited read, a malformed identity) carry marker strings
// listed in FORBIDDEN, so a test can search everything the client holds for them.

export const FAMILIES = ["road", "bridge", "dam_reservoir", "utility", "facility"] as const;
export const COUNTIES = ["KE-28", "KE-30", "KE-31"] as const;
const COUNTY_NAME: Record<string, string> = { "KE-28": "Mombasa", "KE-30": "Nairobi", "KE-31": "Nakuru" };
const TITLE: Record<string, string> = {
  road: "Roads (segments)", bridge: "Bridges and culverts", dam_reservoir: "Dams and reservoirs",
  utility: "Utility assets (power, water, sanitation)", facility: "Facilities (health, schools, other)",
};
/** The contract's default while nothing is acquired (infrastructure_contract.default_state). */
const DEFAULT_STATE: Record<string, string> = { road: "not_acquired", bridge: "unavailable", dam_reservoir: "not_acquired", utility: "not_acquired", facility: "not_acquired" };

/** Every state the twin may give (today's and the ones the backend is adding), and how the client must read it. */
export const STATES: [string | null, string][] = [
  ["acquired", "acquired"], ["processing", "processing"], ["processed_awaiting_qc", "awaiting_qc"], ["processed awaiting QC", "awaiting_qc"],
  ["outdated", "outdated"], ["acquisition_requested", "requested"], ["not_acquired", "not_acquired"], ["not acquired", "not_acquired"],
  ["unavailable", "unavailable"], ["restricted", "restricted"], ["outside_coverage", "outside_coverage"], ["outside coverage", "outside_coverage"],
  ["invalid", "invalid"], ["invalid_inconsistent", "invalid"], ["inconsistent", "invalid"], ["inconsistent_coverage_record", "invalid"], ["validated", "invalid"],
  ["a_state_added_later", "unknown"], [null, "unknown"],
];

export function coverageAnswer(opts: { state?: (family: string, county: string) => string | null; synthetic?: Record<string, number>; real?: Record<string, number> } = {}) {
  const coverage = FAMILIES.flatMap((family) => COUNTIES.map((county) => ({
    family, layer: `infrastructure_${family}`, title: TITLE[family], county, county_name: COUNTY_NAME[county],
    state: opts.state ? opts.state(family, county) : DEFAULT_STATE[family], state_source: "infrastructure_contract_default", dimensions: {},
    acquisition_status: "NOT ACQUIRED", reason: `SYNTHETIC reason for ${family} in ${county}`, external_dependency: "SYNTHETIC dependency",
    catalogue_sources: ["DS-INF-000"],
    public_records: { real: opts.real?.[`${family}|${county}`] ?? 0, synthetic: opts.synthetic?.[`${family}|${county}`] ?? 0,
                      note: "class C0 records only; class C4 counts are not disclosed" },
    positional_accuracy: "NOT VERIFIED", meaning: "no data for this family here is NOT 'no infrastructure' — nothing is known",
  })));
  return {
    statement: "Infrastructure coverage states. No real infrastructure dataset is acquired: a family without data is NOT 'no infrastructure' — nothing is known.",
    counties: COUNTY_NAME, families: TITLE, dimensions: ["geographic", "inventory", "quality", "freshness"], contract: "pe-infrastructure-contract/1",
    classification: { C0: { name: "Public geographic", default_access: "Public" }, C4: { name: "Sensitive infrastructure", default_access: "Institutional / authorised operator" } },
    validation: "NOT VERIFIED — no independent reference sample; thresholds provisional (05 §6.8)",
    coverage,
  };
}

const ulid = (n: number) => `01JF${String(n).padStart(22, "0")}`;
const line = (n: number) => ({ type: "LineString", coordinates: [[36.8100 + n * 0.0005, -1.2900], [36.8104 + n * 0.0005, -1.2896]] });

/** A public (C0) SYNTHETIC record, as GET /v1/infrastructure/assets lists it; `over` replaces fields. */
export function feature(over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    wsp_id: `wsp:bridge:${ulid(999)}`, status: "active", family: "bridge", asset_type: "road_bridge", sensitivity_class: "C0", sensitivity: "Public geographic",
    attributes: { asset_class: "SYNTHETIC class", owner_operator: "SYNTHETIC operator", source_date: "2026-12-01", missing: [],
                  note: "an attribute that is missing was not supplied by the source; it is not a value" },
    county: "KE-30", geometry_type: "LineString", geometry_version: 1, geometry: line(0), crs: "EPSG:4326", positional_accuracy: "NOT VERIFIED",
    source: { source_id: "m10.synthetic_fixture", catalogue_ref: "SYNTHETIC", source_version: "fixture-1", source_date: "2026-12-01", licence: "synthetic_no_licence" },
    synthetic: true, synthetic_note: "SYNTHETIC TEST FIXTURE — not a road, bridge, dam, utility or facility of the real world",
    ...over,
  };
}

const BRIDGE_TYPES = ["road_bridge", "rail_bridge", "railway_bridge", "footbridge", "pedestrian_bridge", "culvert"];
export const C0_BRIDGES = BRIDGE_TYPES.map((t, i) => feature({
  wsp_id: `wsp:bridge:${ulid(i + 1)}`, asset_type: t, geometry: line(i),
  ...(i === 1 ? { attributes: { asset_class: "SYNTHETIC class", owner_operator: null, source_date: "2026-12-01", missing: ["owner_operator"] } } : {}),
})) as (Record<string, unknown> & { wsp_id: string; asset_type: string })[];
export const C0_ROAD = feature({ wsp_id: `wsp:road_segment:${ulid(11)}`, family: "road", asset_type: "road_segment", geometry: line(8) }) as { wsp_id: string };
export const C0_DAM = feature({ wsp_id: `wsp:dam_reservoir:${ulid(12)}`, family: "dam_reservoir", asset_type: "dam", geometry_type: "Polygon",
  geometry: { type: "Polygon", coordinates: [[[36.812, -1.291], [36.813, -1.291], [36.813, -1.290], [36.812, -1.290], [36.812, -1.291]]] } }) as { wsp_id: string };
export const C0_FACILITY = feature({ wsp_id: `wsp:facility:${ulid(13)}`, family: "facility", asset_type: "health_facility", geometry_type: "Point",
  geometry: { type: "Point", coordinates: [36.8115, -1.2905] } }) as { wsp_id: string };

/** Records that must never be drawn, queried or exported. Each carries markers listed in FORBIDDEN. */
const forbidden = (n: number, over: Record<string, unknown>) => feature({
  wsp_id: `wsp:bridge:${ulid(900 + n)}`,
  attributes: { asset_class: `FORBIDDEN-CLASS-${n}`, owner_operator: `FORBIDDEN-OPERATOR-${n}`, source_date: "2026-12-01", missing: [] },
  geometry: { type: "LineString", coordinates: [[36.7771111 + n / 1e7, -1.2771111], [36.7772222, -1.2772222]] },
  ...over,
});
export const C4_BRIDGE = forbidden(1, { sensitivity_class: "C4", sensitivity: "Sensitive infrastructure" }) as { wsp_id: string };
export const C4_DAM_INTERNAL = forbidden(2, { wsp_id: `wsp:dam_reservoir:${ulid(902)}`, family: "dam_reservoir", asset_type: "dam_spillway_gate",
  sensitivity_class: "C4", sensitivity: "Sensitive infrastructure" }) as { wsp_id: string };
const UNCLASSIFIED = (() => { const f = forbidden(3, {}); delete f.sensitivity_class; return f; })();
const OTHER_CLASS = forbidden(4, { sensitivity_class: "C1" });
const UTILITY_SAID_C0 = forbidden(5, { wsp_id: `wsp:utility_asset:${ulid(905)}`, family: "utility", asset_type: "power_substation" });
const AUDITED_READ = forbidden(6, { sensitivity_class: "C4", audited: true, capability: "institutional_read" });
const MALFORMED_ID = forbidden(7, { wsp_id: "FORBIDDEN-ID-7" });
const LOWER_CASE_CLASS = forbidden(8, { sensitivity_class: "c0" });

export const FORBIDDEN = [
  ...[1, 2, 3, 4, 5, 6, 7, 8].flatMap((n) => [`FORBIDDEN-OPERATOR-${n}`, `FORBIDDEN-CLASS-${n}`, String(36.7771111 + n / 1e7)]),
  C4_BRIDGE.wsp_id, C4_DAM_INTERNAL.wsp_id, ulid(903), ulid(904), ulid(905), ulid(906), "FORBIDDEN-ID-7", ulid(908), "36.7772222", "dam_spillway_gate",
  "power_substation", "institutional_read", "36.7779999",
];

/** GET /v1/infrastructure/assets for a view of the synthetic Nairobi square. `extra`: with the records that must be
 *  dropped (a defect of the server if it ever happened); `cells`: with a generalised C4 cell (family and cell only). */
export function assetsPage(opts: { extra?: boolean; cells?: boolean } = {}) {
  const features = [...C0_BRIDGES, C0_ROAD, C0_DAM, C0_FACILITY,
    ...(opts.extra ? [C4_BRIDGE, C4_DAM_INTERNAL, UNCLASSIFIED, OTHER_CLASS, UTILITY_SAID_C0, AUDITED_READ, MALFORMED_ID, LOWER_CASE_CLASS] : [])];
  return {
    features, count: features.length, next_cursor: null,
    bounds: { limit: 500, page_max: 500, max_bbox_km2: 1, crs: "EPSG:4326", families: [...FAMILIES].sort() },
    restricted: { class: "C4", disclosure: "generalised cells only where a dataset records that decision; otherwise withheld", cell_size_m: 1000,
      cells: opts.cells ? [{ family: "utility", county: "KE-30", cell_size_m: 1000, synthetic: true, synthetic_note: "SYNTHETIC",
        cell: { type: "Polygon", coordinates: [[[36.7779999, -1.28], [36.787, -1.28], [36.787, -1.271], [36.7779999, -1.271], [36.7779999, -1.28]]] } }] : [],
      truncated: false, note: "a cell says that at least one sensitive asset of the family lies within it" },
    note: "this list holds only what is registered AND public (class C0). An empty or short list is not 'no infrastructure'",
    coverage: [],
  };
}

/** GET /v1/infrastructure/export for the same view — with two records that must not be written to the file. */
export function exportAnswer() {
  const page = [...C0_BRIDGES, C0_ROAD, C0_DAM, C0_FACILITY, C4_BRIDGE, UNCLASSIFIED] as Record<string, unknown>[];
  return {
    type: "FeatureCollection",
    features: page.map((f) => ({ type: "Feature", id: f.wsp_id, geometry: f.geometry,
                                 properties: Object.fromEntries(Object.entries(f).filter(([k]) => k !== "geometry")) })),
    count: page.length, next_cursor: null, crs: "EPSG:4326", restricted: { class: "C4", exported: false },
    note: "this list holds only what is registered AND public (class C0)",
  };
}
