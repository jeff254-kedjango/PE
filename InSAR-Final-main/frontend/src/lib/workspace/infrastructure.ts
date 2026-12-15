/**
 * M10 critical infrastructure in the city workspace: the twin's infrastructure answers (PE/twin/api/infrastructure.py)
 * read into what the layer registry may show. Everything the map draws, the feature panel describes and an export
 * holds passes through `registerInfrastructure` / `admitAsset` / `sanitizeExport` here — and those admit PUBLIC
 * records only.
 *
 * Rules (06 §2–§4; 23-m10-critical-infrastructure.md):
 *
 *   1. PUBLIC ONLY, FAIL CLOSED. A record is admitted only when it says `sensitivity_class: "C0"`, carries a permanent
 *      identifier (wsp_id — the one identity; the client has no other) and a family it may be public in. A class C4
 *      record, a record without a class or with any other class, a utility asset (utilities are C4 by contract), an
 *      answer of the audited read — anything else — is DROPPED: never drawn, never queried, never exported. Nothing
 *      of a dropped record is kept: not its identifier, not its attributes, not its geometry — only that one was
 *      dropped. The API never sends one to a public reader; if one arrives, that is a defect, and it stops here.
 *   2. A MISSING LAYER IS NEVER "NO INFRASTRUCTURE". Every family × county has a coverage state, said in words; a
 *      family without records is "data unavailable / not acquired", and that is never shown as an empty world. A
 *      state this client does not know is "unknown — not verified", never a reassurance.
 *   3. SYNTHETIC AND PROVISIONAL ARE SAID. A synthetic record is labelled SYNTHETIC wherever it appears; positional
 *      accuracy is NOT VERIFIED unless the API says otherwise; no completeness percentage is computed by the client.
 *   4. BRIDGES ARE A LAYER OF THEIR OWN, with their kinds (road, railway, pedestrian bridge; culvert) told apart.
 */
import type { Availability } from "./layers";

// ---- families, layers, kinds ---------------------------------------------------------------------------------------

export type InfraLayerId = "infraBridges" | "infraRoads" | "infraDams" | "infraFacilities" | "infraUtilities" | "infraRestricted";
/** The families the client draws (public), each by its own layer. Utilities are class C4 by contract: a status only. */
export const DRAWN_FAMILY: Record<"infraBridges" | "infraRoads" | "infraDams" | "infraFacilities", string> = {
  infraBridges: "bridge", infraRoads: "road", infraDams: "dam_reservoir", infraFacilities: "facility",
};
export const FAMILY_LAYER: Record<string, InfraLayerId> = {
  bridge: "infraBridges", road: "infraRoads", dam_reservoir: "infraDams", facility: "infraFacilities", utility: "infraUtilities",
};
/** Families that are never public (infrastructure contract: `must_be: "C4"`). A record of one is dropped whatever it says. */
export const NEVER_PUBLIC_FAMILIES = new Set(["utility"]);
/** Asset types that are class C4 by type (06 §2 "dam internals"; infrastructure contract DAM_INTERNAL_TYPES): dropped
 *  whatever class the record states — and any other `dam_`-prefixed type that is not a public dam type. */
export const NEVER_PUBLIC_TYPES = new Set(["dam_spillway_gate", "dam_outlet_works", "dam_instrumentation", "dam_internal_gallery", "dam_internal_other"]);
const PUBLIC_DAM_TYPES = new Set(["dam", "dam_and_reservoir"]);
const neverPublicType = (t: unknown) => typeof t === "string" && (NEVER_PUBLIC_TYPES.has(t) || (t.startsWith("dam_") && !PUBLIC_DAM_TYPES.has(t)));
/** The contract's families and counties, used when an answer does not list them (the API's own lists win). */
export const KNOWN_FAMILIES: Record<string, string> = {
  road: "Roads (segments)", bridge: "Bridges and culverts", dam_reservoir: "Dams and reservoirs",
  utility: "Utility assets (power, water, sanitation)", facility: "Facilities (health, schools, other)",
};
export const KNOWN_COUNTIES: Record<string, string> = { "KE-28": "Mombasa", "KE-30": "Nairobi", "KE-31": "Nakuru" };
/** The largest view the client asks the assets route for (km²): the twin API's default bounding-box limit (05 P-01). */
export const INFRA_MAX_VIEW_KM2 = 1;
export const NOT_VERIFIED = "NOT VERIFIED";
export const NOT_NO_INFRASTRUCTURE = "This is not ‘no infrastructure’: nothing is known here.";

/** Bridge kinds as the map tells them apart. The contract's types and the names a later contract may use for them. */
export type BridgeKind = "road" | "railway" | "pedestrian" | "culvert" | "other";
const BRIDGE_KIND: Record<string, BridgeKind> = {
  road_bridge: "road", rail_bridge: "railway", railway_bridge: "railway", footbridge: "pedestrian", pedestrian_bridge: "pedestrian",
  foot_bridge: "pedestrian", culvert: "culvert", box_culvert: "culvert", pipe_culvert: "culvert",
};
export const BRIDGE_KIND_LABEL: Record<BridgeKind, string> = {
  road: "Road bridge", railway: "Railway bridge", pedestrian: "Pedestrian bridge", culvert: "Culvert", other: "Bridge — other or unstated type",
};
export const BRIDGE_KIND_COLOUR: Record<BridgeKind, string> = {
  road: "#f97316", railway: "#a855f7", pedestrian: "#22c55e", culvert: "#0ea5e9", other: "#94a3b8",
};
export const FAMILY_COLOUR: Record<string, string> = { road: "#e2e8f0", dam_reservoir: "#2563eb", facility: "#e11d48" };
const TYPE_LABEL: Record<string, string> = {
  road_segment: "Road segment", dam: "Dam", reservoir: "Reservoir", dam_and_reservoir: "Dam and reservoir",
  health_facility: "Health facility", school: "School", other: "Other",
};

const SUBTYPES = new Set<BridgeKind>(["road", "railway", "pedestrian", "culvert", "other"]);
/** The bridge kind: the API's `bridge_subtype` when it gives a known one (additive field), else from the asset type. */
export function bridgeKind(assetType: unknown, subtype?: unknown): BridgeKind {
  if (typeof subtype === "string" && SUBTYPES.has(subtype as BridgeKind)) return subtype as BridgeKind;
  return (typeof assetType === "string" && BRIDGE_KIND[assetType]) || "other";
}

export function typeLabel(family: string, assetType: unknown, subtype?: unknown): string {
  const t = typeof assetType === "string" ? assetType : "";
  if (family === "bridge") {
    const k = bridgeKind(t, subtype);
    return k === "other" && t && t !== "other" ? `${BRIDGE_KIND_LABEL.other} (“${t}”)` : BRIDGE_KIND_LABEL[k];
  }
  return TYPE_LABEL[t] ?? (t ? `${t.replace(/_/g, " ")} (a type this client does not know)` : "Type not stated");
}

// ---- coverage states -------------------------------------------------------------------------------------------------

export type CoverageCategory =
  | "acquired" | "processing" | "awaiting_qc" | "outdated" | "requested"
  | "not_acquired" | "unavailable" | "restricted" | "outside_coverage" | "invalid" | "unknown";

/** What each state means to a reader. Every one of them ends in the same sentence: no state is "no infrastructure". */
export const COVERAGE_TEXT: Record<CoverageCategory, { label: string; meaning: string }> = {
  acquired: { label: "Acquired — not yet processed or quality-checked", meaning: "The data has been acquired; it is not processed or checked yet." },
  processing: { label: "Processing", meaning: "The data is being processed; nothing from it is final." },
  awaiting_qc: { label: "Processed, awaiting quality check", meaning: "Processed, not quality-checked: provisional." },
  outdated: { label: "Outdated", meaning: "The data held is older than its freshness requirement." },
  requested: { label: "Acquisition requested", meaning: "Acquisition has been requested; no data is held yet." },
  not_acquired: { label: "Not acquired", meaning: "A source is catalogued, but its data has not been acquired." },
  unavailable: { label: "Data unavailable", meaning: "No dataset or acquisition route is known for this family here." },
  restricted: { label: "Restricted", meaning: "Data is held under access control and is not shown to a public reader." },
  outside_coverage: { label: "Outside coverage", meaning: "This county is outside what the twin covers for this family." },
  invalid: { label: "Invalid or inconsistent coverage record", meaning: "The coverage record is inconsistent and is not believed." },
  unknown: { label: "Unknown — not verified", meaning: "The twin gave a state this client does not know, or none." },
};
/** States under which records may exist to be drawn (the rest say that nothing public is held). */
const DATA_BEARING = new Set<CoverageCategory>(["acquired", "processing", "awaiting_qc", "outdated"]);

export function coverageCategory(state: unknown): CoverageCategory {
  if (typeof state !== "string" || !state.trim()) return "unknown";
  const s = state.trim().toLowerCase().replace(/[\s-]+/g, "_");
  // no infrastructure layer is validated in this version: a record that claims it is not believed (contract rule 5)
  if (s.includes("invalid") || s.includes("inconsistent") || s.startsWith("validated")) return "invalid";   // incl. invalid_inconsistent
  switch (s) {
    case "acquired": return "acquired";
    case "processing": return "processing";
    case "processed_awaiting_qc": case "awaiting_qc": case "processed_awaiting_quality_check": return "awaiting_qc";
    case "outdated": return "outdated";
    case "acquisition_requested": return "requested";
    case "not_acquired": return "not_acquired";
    case "unavailable": case "data_unavailable": return "unavailable";
    case "restricted": return "restricted";
    case "outside_coverage": case "outside": case "out_of_coverage": case "not_covered": return "outside_coverage";
    default: return "unknown";
  }
}

export interface CoverageCell {
  family: string; familyTitle: string; county: string; countyName: string;
  /** The state as the twin said it (null: the twin gave none for this family and county). */
  state: string | null;
  category: CoverageCategory; label: string; meaning: string;
  reason: string | null; dependency: string | null; stateSource: string | null;
  /** Public (C0) record counts as the API states them; null when it does not. */
  real: number | null; synthetic: number | null;
}
export type InfraCoverage =
  | { state: "loading" }
  | { state: "error"; message: string }
  | { state: "ready"; statement: string; validation: string | null; families: Record<string, string>; counties: Record<string, string>; cells: CoverageCell[] };

const str = (v: unknown): string | null => (typeof v === "string" && v.trim() ? v : null);
const count = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) && v >= 0 ? Math.floor(v) : null);
const isObj = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null && !Array.isArray(v);
const strMap = (v: unknown): Record<string, string> | null =>
  isObj(v) ? Object.fromEntries(Object.entries(v).filter(([, x]) => typeof x === "string")) as Record<string, string> : null;

/**
 * The coverage answer as a full family × county matrix: one cell for every family and county the answer (or the
 * contract) names, in that order. A cell the answer does not hold is "unknown — not verified"; a state the client
 * does not know is the same. Throws nothing: an unreadable answer is an error state.
 */
export function readCoverage(answer: unknown): InfraCoverage {
  if (!isObj(answer) || !Array.isArray(answer.coverage)) return { state: "error", message: "the coverage answer could not be read" };
  const families = { ...KNOWN_FAMILIES, ...(strMap(answer.families) ?? {}) };
  const counties = { ...KNOWN_COUNTIES, ...(strMap(answer.counties) ?? {}) };
  const byKey = new Map<string, Record<string, unknown>>();
  for (const e of answer.coverage) {
    if (!isObj(e) || typeof e.family !== "string" || typeof e.county !== "string") continue;
    if (!families[e.family]) families[e.family] = str(e.title) ?? e.family;
    if (!counties[e.county]) counties[e.county] = str(e.county_name) ?? e.county;
    byKey.set(`${e.family}|${e.county}`, e);
  }
  const cells: CoverageCell[] = [];
  for (const family of Object.keys(families)) {
    for (const county of Object.keys(counties).sort()) {
      const e = byKey.get(`${family}|${county}`);
      // `coverage_state` (the API's eight-value state, additive) is what a consumer acts on; `state` otherwise
      const state = e ? str(e.coverage_state) ?? str(e.state) : null;
      const category = coverageCategory(state);
      const pr = e && isObj(e.public_records) ? e.public_records : null;
      cells.push({
        family, familyTitle: families[family], county, countyName: counties[county], state, category,
        label: COVERAGE_TEXT[category].label, meaning: COVERAGE_TEXT[category].meaning,
        reason: e ? str(e.reason) : null, dependency: e ? str(e.external_dependency) : null, stateSource: e ? str(e.state_source) : null,
        real: pr ? count(pr.real) : null, synthetic: pr ? count(pr.synthetic) : null,
      });
    }
  }
  return { state: "ready", statement: str(answer.statement) ?? "", validation: str(answer.validation), families, counties, cells };
}

export function coverageCell(c: InfraCoverage, family: string, county: string): CoverageCell | null {
  return c.state === "ready" ? c.cells.find((x) => x.family === family && x.county === county) ?? null : null;
}

/** One line for a cell, as the panel shows it. */
export function coverageText(cell: CoverageCell): string {
  const said = cell.state === null ? "no state given" : cell.category === "unknown" ? `state “${cell.state}”` : null;
  return `${cell.label}${said ? ` (${said})` : ""}. ${cell.meaning} ${NOT_NO_INFRASTRUCTURE}`;
}

// ---- the registry: what may be drawn, queried and exported ----------------------------------------------------------

/** Permanent identifier (twin identity/keys.py WSP_ID_RE). The client knows no other identity of an asset. */
export const WSP_ID_RE = /^wsp:([a-z_]+):([0-9A-HJKMNP-TV-Z]{26})$/;
const GEOMETRY_TYPES = new Set(["Point", "MultiPoint", "LineString", "MultiLineString", "Polygon", "MultiPolygon"]);

export interface InfraSourceInfo {
  sourceId: string | null; catalogueRef: string | null; version: string | null; date: string | null; licence: string | null;
  /** Multi-source observations (additive): what kind of evidence the source is, and its review state. */
  evidence?: string | null; review?: string | null;
}
export interface InfraFeature {
  wspId: string; family: string; assetType: string | null; typeLabel: string; bridgeKind: BridgeKind | null;
  status: string | null; county: string | null; geometry: { type: string; coordinates: unknown }; geometryVersion: number | null; crs: string | null;
  sources: InfraSourceInfo[]; positionalAccuracy: string; synthetic: boolean; syntheticNote: string | null;
  assetClass: string | null; ownerOperator: string | null; sourceDate: string | null; missing: string[];
  /** A source observation of this record awaits review (additive `review_pending`): provisional. */
  reviewPending: boolean;
}

/** Why a record is not admitted (for the count only — nothing else of it is kept). */
export type RejectReason = "not_public" | "never_public_family" | "no_identity" | "no_geometry" | "unknown_family" | "malformed";

/** Does a record show any sign of being sensitive? Any C4 marker anywhere at its top level or in its properties. */
function sensitiveMarker(r: Record<string, unknown>): boolean {
  const props = isObj(r.properties) ? r.properties : null;
  for (const o of props ? [r, props] : [r]) {
    if ("sensitivity_class" in o && o.sensitivity_class !== "C0") return true;
    if (o.audited === true || o.capability !== undefined || o.restricted === true) return true;
  }
  return false;
}

function sourcesOf(r: Record<string, unknown>): InfraSourceInfo[] {
  const one = (s: unknown): InfraSourceInfo | null => isObj(s) ? {
    sourceId: str(s.source_id), catalogueRef: str(s.catalogue_ref), version: str(s.source_version), date: str(s.source_date) ?? str(s.observed_on),
    licence: str(s.licence), evidence: str(s.evidence_kind), review: str(s.review_state),
  } : null;
  // one source today; several (multi-source observations) when the contract adds them — each kept as given
  const many = Array.isArray(r.sources) ? r.sources.map(one).filter((x): x is InfraSourceInfo => x !== null) : [];
  const first = one(r.source);
  return first && !many.some((m) => m.sourceId === first.sourceId && m.version === first.version) ? [first, ...many] : many;
}

/**
 * Admit ONE record, or say why not. The only door into the registry: a record is admitted when it is class C0
 * (stated, exactly), has a permanent identifier, a family that may be public and that a layer draws, and a geometry.
 */
export function admitAsset(raw: unknown, knownFamilies: Record<string, string> = KNOWN_FAMILIES): { feature: InfraFeature } | { rejected: RejectReason } {
  if (!isObj(raw)) return { rejected: "malformed" };
  // a GeoJSON Feature of the export carries the record in its properties
  const r: Record<string, unknown> = raw.type === "Feature" && isObj(raw.properties) ? { ...raw.properties, geometry: raw.geometry, wsp_id: raw.properties.wsp_id ?? raw.id } : raw;
  if (r.sensitivity_class !== "C0" || sensitiveMarker(r) || sensitiveMarker(raw)) return { rejected: "not_public" };
  const family = r.family;
  if (typeof family === "string" && NEVER_PUBLIC_FAMILIES.has(family)) return { rejected: "never_public_family" };
  if (neverPublicType(r.asset_type)) return { rejected: "not_public" };
  if (typeof r.wsp_id !== "string" || !WSP_ID_RE.test(r.wsp_id)) return { rejected: "no_identity" };
  if (typeof family !== "string" || !knownFamilies[family]) return { rejected: "unknown_family" };
  const g = r.geometry;
  if (!isObj(g) || typeof g.type !== "string" || !GEOMETRY_TYPES.has(g.type) || !Array.isArray(g.coordinates)) return { rejected: "no_geometry" };
  const attrs = isObj(r.attributes) ? r.attributes : {};
  const synthetic = r.synthetic === true || (Array.isArray(r.labels) && r.labels.includes("SYNTHETIC"));
  return { feature: {
    wspId: r.wsp_id, family, assetType: str(r.asset_type), typeLabel: typeLabel(family, r.asset_type, r.bridge_subtype),
    bridgeKind: family === "bridge" ? bridgeKind(r.asset_type, r.bridge_subtype) : null,
    status: str(r.status), county: str(r.county), geometry: { type: g.type, coordinates: g.coordinates },
    geometryVersion: count(r.geometry_version), crs: str(r.crs), sources: sourcesOf(r),
    positionalAccuracy: str(r.positional_accuracy) ?? NOT_VERIFIED,
    synthetic, syntheticNote: synthetic ? str(r.synthetic_note) ?? "SYNTHETIC — not real infrastructure" : null,
    assetClass: str(attrs.asset_class), ownerOperator: str(attrs.owner_operator), sourceDate: str(attrs.source_date),
    missing: Array.isArray(attrs.missing) ? attrs.missing.filter((m): m is string => typeof m === "string") : [],
    reviewPending: r.review_pending === true,
  } };
}

export interface InfraRegistry {
  features: InfraFeature[];
  /** Records that arrived and were dropped (class C4, unclassified, a utility, malformed …). Nothing else of them is kept. */
  withheld: number;
  /** Records of a family this client does not draw (a family added later): not drawn, counted. */
  unknownFamily: number;
  /** More public records exist in the view than this page holds. */
  truncated: boolean;
  /** Families for which the API published generalised presence cells of sensitive assets — the cells are NOT kept. */
  generalisedFamilies: string[];
}

export const EMPTY_REGISTRY: InfraRegistry = { features: [], withheld: 0, unknownFamily: 0, truncated: false, generalisedFamilies: [] };

/** The answer of GET /v1/infrastructure/assets as the layer registry holds it: public records only. */
export function registerInfrastructure(page: unknown, knownFamilies: Record<string, string> = KNOWN_FAMILIES): InfraRegistry {
  if (!isObj(page) || !Array.isArray(page.features)) return { ...EMPTY_REGISTRY };
  const seen = new Set<string>();
  const features: InfraFeature[] = [];
  let withheld = 0, unknownFamily = 0;
  for (const raw of page.features) {
    const a = admitAsset(raw, knownFamilies);
    if ("rejected" in a) { if (a.rejected === "unknown_family") unknownFamily += 1; else withheld += 1; continue; }
    if (seen.has(a.feature.wspId)) continue;
    seen.add(a.feature.wspId);
    features.push(a.feature);
  }
  const cells = isObj(page.restricted) && Array.isArray(page.restricted.cells) ? page.restricted.cells : [];
  const generalisedFamilies = [...new Set(cells.map((c) => (isObj(c) && typeof c.family === "string" ? c.family : null)).filter((f): f is string => f !== null))].sort();
  return { features, withheld, unknownFamily, truncated: typeof page.next_cursor === "string" && page.next_cursor !== "", generalisedFamilies };
}

/** A feature of the registry by its permanent identifier — null for anything the registry does not hold (C4 included). */
export function featureInfo(reg: InfraRegistry | null, wspId: unknown): InfraFeature | null {
  return reg && typeof wspId === "string" ? reg.features.find((f) => f.wspId === wspId) ?? null : null;
}

/** What a click on the map selects: the first rendered infrastructure feature whose identifier the registry holds. */
export function pickInfrastructure(hits: readonly { properties?: Record<string, unknown> | null }[], reg: InfraRegistry | null): InfraFeature | null {
  for (const h of hits) {
    const f = featureInfo(reg, h.properties?.wsp_id);
    if (f) return f;
  }
  return null;
}

/** The registry as the map's GeoJSON source. Built from admitted features only: nothing else can reach the map. */
export interface InfraCollection {
  type: "FeatureCollection";
  features: { type: "Feature"; geometry: { type: string; coordinates: unknown };
              properties: { wsp_id: string; family: string; kind: string; synthetic: boolean; selected: boolean } }[];
}
export function infraCollection(reg: InfraRegistry | null, selected: string | null = null): InfraCollection {
  return { type: "FeatureCollection", features: (reg?.features ?? []).map((f) => ({
    type: "Feature", geometry: f.geometry,
    properties: { wsp_id: f.wspId, family: f.family, kind: f.bridgeKind ?? f.assetType ?? "other", synthetic: f.synthetic, selected: f.wspId === selected },
  })) };
}

/** How many admitted features of a family the registry holds, and how many of them are synthetic. */
export function familyCounts(reg: InfraRegistry | null, family: string): { n: number; synthetic: number } {
  const of = (reg?.features ?? []).filter((f) => f.family === family);
  return { n: of.length, synthetic: of.filter((f) => f.synthetic).length };
}

// ---- export ----------------------------------------------------------------------------------------------------------

export interface SanitisedExport {
  collection: { type: "FeatureCollection"; features: { type: "Feature"; id: string; geometry: unknown; properties: Record<string, unknown> }[];
                crs: string; restricted: { class: "C4"; exported: false }; note: string; next_cursor: string | null };
  kept: number; withheld: number; synthetic: number;
}

/** GET /v1/infrastructure/export, re-checked: the same admission as the map — a C4 or unclassified feature is not
 *  written to the file, whatever the answer held. Properties of an admitted feature are kept as the API gave them. */
export function sanitizeExport(fc: unknown): SanitisedExport {
  const features: SanitisedExport["collection"]["features"] = [];
  let withheld = 0, synthetic = 0;
  const raws = isObj(fc) && Array.isArray(fc.features) ? fc.features : [];
  for (const raw of raws) {
    const a = admitAsset(raw);
    if ("rejected" in a) { withheld += 1; continue; }
    const props = isObj(raw) && isObj(raw.properties) ? { ...raw.properties } : {};
    delete props.geometry;
    if (a.feature.synthetic) synthetic += 1;
    features.push({ type: "Feature", id: a.feature.wspId, geometry: a.feature.geometry, properties: props });
  }
  const note = [
    "Public (class C0) infrastructure records only. Sensitive infrastructure (class C4) is never exported.",
    "An empty or short file is not 'no infrastructure': see the coverage state of each family.",
    `Positional accuracy ${NOT_VERIFIED}.`,
    synthetic > 0 ? `${synthetic} record(s) are SYNTHETIC test fixtures — not real infrastructure.` : null,
  ].filter(Boolean).join(" ");
  return { collection: { type: "FeatureCollection", features, crs: "EPSG:4326", restricted: { class: "C4", exported: false }, note,
                         next_cursor: isObj(fc) && typeof fc.next_cursor === "string" ? fc.next_cursor : null },
           kept: features.length, withheld, synthetic };
}

// ---- quality --------------------------------------------------------------------------------------------------------

/** The reviewer quality report as lines of text: its statuses and counts as stated — no percentage is computed here. */
export function qualityLines(report: unknown): string[] {
  if (!isObj(report) || !isObj(report.summary)) return ["The quality report could not be read."];
  const s = report.summary;
  const word = (v: unknown) => (typeof v === "string" ? v : typeof v === "number" && Number.isFinite(v) ? String(v) : "not stated");
  return [
    `Real records: ${word(s.real_records)} · synthetic records: ${word(s.synthetic_records)}`,
    `Attribute completeness: ${word(s.attribute_completeness)}`,
    `Sensitivity assignment: ${word(s.sensitivity_assignment)}`,
    `Positional accuracy: ${word(s.positional_accuracy)}`,
    `Freshness: ${word(s.freshness)}`,
    ...(typeof report.scope === "string" ? [`Scope: ${report.scope}`] : []),
  ];
}

// ---- availability of the infrastructure layers --------------------------------------------------------------------

export type InfraAssets =
  | { state: "idle" }
  | { state: "loading" }
  | { state: "ready"; registry: InfraRegistry }
  | { state: "error"; message: string; tooLarge?: boolean };

export interface InfraContext { coverage: InfraCoverage; assets: InfraAssets }

const plural = (n: number, one: string, many = `${one}s`) => `${n.toLocaleString()} ${n === 1 ? one : many}`;

export function infraAvailability(id: InfraLayerId, ctx: InfraContext | undefined, county: string, viewKm2: number | null): Availability {
  const cov = ctx?.coverage ?? { state: "loading" as const };
  if (cov.state === "loading") return { state: "loading", note: "Asking the twin for its infrastructure coverage…" };
  if (cov.state === "error") {
    return { state: "unavailable", reason: `The twin's infrastructure coverage could not be read (${cov.message}). ${NOT_NO_INFRASTRUCTURE}` };
  }
  const reg = ctx?.assets.state === "ready" ? ctx.assets.registry : null;
  if (id === "infraRestricted") {
    const parts = ["Sensitive infrastructure (class C4) is withheld from this map: no identifier, attribute or position of it is shown, queried or exported here."];
    if (reg && reg.generalisedFamilies.length > 0) {
      parts.push(`The twin publishes generalised presence (1 km cells) for: ${reg.generalisedFamilies.map((f) => KNOWN_FAMILIES[f] ?? f).join(", ")} — not drawn by this client.`);
    }
    if (reg && reg.withheld > 0) parts.push(`${plural(reg.withheld, "record")} that this client may not show reached it and ${reg.withheld === 1 ? "was" : "were"} dropped unseen.`);
    parts.push("No sensitive record shown is not ‘no sensitive infrastructure’.");
    return { state: "status_only", note: parts.join(" ") };
  }
  const family = id === "infraUtilities" ? "utility" : DRAWN_FAMILY[id];
  const cell = coverageCell(cov, family, county);
  if (!cell) return { state: "unavailable", reason: `The twin gave no coverage state for this family here: unknown, not verified. ${NOT_NO_INFRASTRUCTURE}` };
  const where = cell.countyName;
  if (id === "infraUtilities") {
    return { state: "status_only",
             note: `Utility assets are sensitive infrastructure (class C4): never shown to a public reader. Coverage in ${where}: ${coverageText(cell)}` };
  }
  const total = cell.real === null && cell.synthetic === null ? null : (cell.real ?? 0) + (cell.synthetic ?? 0);
  const hasRecords = total !== null ? total > 0 : DATA_BEARING.has(cell.category);
  if (!hasRecords) {
    return { state: "unavailable", reason: `${where}: ${cell.label}. No public record is registered for this family. ${cell.meaning} ${NOT_NO_INFRASTRUCTURE}` };
  }
  const notes = [`${where}: ${cell.label}.`];
  if (total !== null) {
    notes.push(`${plural(total, "public record")} registered${cell.synthetic ? ` — ${cell.synthetic.toLocaleString()} of them SYNTHETIC test records, not real infrastructure` : ""}.`);
  }
  if (viewKm2 !== null && viewKm2 > INFRA_MAX_VIEW_KM2) notes.push(`Zoom in: records are read for views of ${INFRA_MAX_VIEW_KM2} km² or less. Nothing drawn at this zoom is not an absence.`);
  else if (ctx?.assets.state === "error") notes.push(ctx.assets.tooLarge ? "Zoom in: the view is larger than the twin answers for." : `The records in view could not be read (${ctx.assets.message}).`);
  else if (reg) {
    const n = familyCounts(reg, family);
    notes.push(`${plural(n.n, "record")} in view${n.synthetic ? ` (${n.synthetic} SYNTHETIC)` : ""}${reg.truncated ? " — more exist than one page holds; not all are drawn" : ""}.`);
  }
  notes.push(`Positional accuracy ${NOT_VERIFIED}. An empty map here is not ‘no infrastructure’.`);
  return { state: "limited", note: notes.join(" ") };
}
