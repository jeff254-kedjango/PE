/**
 * SYNTHETIC fixtures of the M12 building-condition component tests. Nothing here describes a real building.
 *
 * The payloads have the shape PE/twin/api/condition.py answers with (texts copied from PE/twin/condition/vocabulary.py).
 * `bimGlb` writes a GLB in the binary layout of PE/twin/bim/product.py `encode_glb` (format pe-bim-ifc-tileset/1) —
 * hand-built here, in TypeScript. `realBimProduct()` returns the files of a product written by the real Python
 * converter from its synthetic IFC fixture, when they are present under fixtures/m12-bim/.
 */
import { existsSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import type { BimProduct, BimView, ConditionAssertion, ConditionAttribute, ConditionView } from "../lib/twinApi";

export const WSP = "wsp:building:01JSYNTHET1CC0ND1T10N00001";
export const DISCLAIMER = "An assertion recorded here is a statement by its source. It is not a professional certification, not a regulatory determination and not a safety guarantee. Absence of a record is not evidence of good condition.";
export const DEVELOPMENT_NOTE = "Development data: this building identity is a development identity for a candidate footprint — it is not a real-data admission, and nothing recorded against it is evidence about a real building.";
export const INSAR_RULE = "InSAR measures line-of-sight ground or structure motion with stated uncertainty: a screening indicator — not a safety certification, and never proof by itself that a building is structurally safe or unsafe.";

const envelope = (scope: "public" | "owner", dev: boolean) => ({
  contract: "pe-m12-condition/1", wsp_id: WSP, scope,
  building: { eligible: true, environment: dev ? "development" : "production", development_data: dev, origin_class: dev ? "simulated" : "external_reference", reasons: [] },
  development_data: dev, development_label: dev ? "Development data" : null, development_note: dev ? DEVELOPMENT_NOTE : null,
  disclaimer: DISCLAIMER,
  precedence: [{ tier: 1, name: "professionally verified", rule: "evidence_state = professionally_verified (M13 — not installed)" }],
  recency_rule: "within a tier the most recently recorded live assertion is the current value; every other live value stays visible as a conflict",
  professional_verification: { available: false, reason: "Professional verification needs a verified professional credential and an active assignment to the building (M13, 06 §6.1)." },
  unknown_confidence: "unknown", provenance_missing_label: "PROVENANCE MISSING",
});

export function assertion(over: Partial<ConditionAssertion> = {}): ConditionAssertion {
  return {
    attribute: "insar_vertical_velocity", value: -2.4, unit: "mm/yr", confidence: null, confidence_label: "unknown",
    evidence_state: "not_applicable", evidence_state_label: "Measurement — evidence states do not apply", verified: false,
    source_category: "remote_sensing_measurement", source_category_label: "Remote-sensing measurement",
    origin_class: "satellite_derived", precedence_tier: 3, valid_from: "2024-01-01T00:00:00Z", valid_to: null,
    recorded_at: "2026-11-02T10:00:00Z", superseded_at: null, live: true,
    provenance: { state: "present", present: true, source_id: "insar.sentinel1", source_name: "Sentinel-1 InSAR", source_version: "gen-7",
                  method: "building summary of a PS/SBAS velocity layer", review_state: "unreviewed", access_class: "public",
                  rests_on_simulation: false, limitations: ["line-of-sight motion projected to vertical; σ is the observation's, not a confidence"] },
    provenance_state: "present", limitations: ["line-of-sight motion projected to vertical; σ is the observation's, not a confidence"],
    ...over,
  };
}

export const missingProvenance = (over: Partial<ConditionAssertion> = {}): ConditionAssertion => assertion({
  provenance: { state: "PROVENANCE MISSING", present: false }, provenance_state: "PROVENANCE MISSING",
  source_category: "unknown", source_category_label: "Source unknown",
  limitations: ["PROVENANCE MISSING: the source of this value cannot be shown; it is not verified"], ...over,
});

export function attribute(over: Partial<ConditionAttribute> = {}): ConditionAttribute {
  return {
    attribute: "insar_vertical_velocity", label: "InSAR vertical velocity", unit: "mm/yr", value_kind: "number", allowed_values: null,
    data_class: "C1", owner_submittable: false, note: "a measurement, not a conclusion", state: "not_recorded", current: null,
    has_conflict: false, conflicts: [], ...over,
  };
}
export const recorded = (a: ConditionAssertion, over: Partial<ConditionAttribute> = {}) => attribute({ state: "recorded", current: a, ...over });

export function publicView(over: Partial<ConditionView> = {}, dev = false): ConditionView {
  return {
    ...envelope("public", dev),
    remote_sensing: { insar: { state: "no_linked_measurement", detail: "no InSAR observation is linked to this building — not observed is never 'stable' or 'safe'",
                               measured_observations: 0, simulated_observations: 0, dependency: "M7 real products", rule: INSAR_RULE } },
    attributes: [attribute()],
    note: "public scope: measured / reference values only. Owner-controlled records are shown to the verified owner of the building only — this answer does not say whether any exist.",
    ...over,
  } as ConditionView;
}

const ownerAssertion = (over: Partial<ConditionAssertion>): ConditionAssertion => assertion({
  attribute: "roof_condition_observed", value: "minor_defects", unit: null, confidence: null, confidence_label: "unknown",
  evidence_state: "submitted", evidence_state_label: "Submitted — not verified", source_category: "owner_submitted",
  source_category_label: "Owner-submitted assertion (declared by the verified owner; unchecked)", origin_class: "field_observation", precedence_tier: 2,
  provenance: { state: "present", present: true, source_id: "owner.property_condition", source_version: "UNKNOWN", method: "owner declaration through Weespas",
                review_state: "unreviewed", access_class: "owner", rests_on_simulation: false, limitations: ["declared by the owner; not inspected"] },
  limitations: ["declared by the owner; not inspected"], ...over,
});

/** The owner view: one attribute with a current value and a superseded one in its history; one not recorded. */
export function ownerView(over: Partial<ConditionView> = {}, dev = false): ConditionView {
  const current = ownerAssertion({ assertion_uid: "a-2", recorded_at: "2026-12-01T09:30:00Z" });
  const old = ownerAssertion({ assertion_uid: "a-1", value: "no_defects_seen", recorded_at: "2025-06-10T08:00:00Z", superseded_at: "2026-12-01T09:30:00Z",
                               evidence_state: "superseded", evidence_state_label: "Superseded", live: false });
  return {
    ...publicView({}, dev), scope: "owner", audited: true,
    attributes: [
      attribute(),
      attribute({ attribute: "roof_condition_observed", label: "Roof condition (observed)", unit: null, value_kind: "enum", data_class: "C3", owner_submittable: true,
                  state: "recorded", current, history: [current, old] }),
      attribute({ attribute: "year_built", label: "Year built", unit: null, value_kind: "integer", data_class: "C3", owner_submittable: true, history: [] }),
    ],
    submissions: [{ submission_uid: "s-1" }, { submission_uid: "s-2" }],
    note: "owner scope: every assertion recorded for this building, including superseded ones. This read was recorded.",
    ...over,
  } as ConditionView;
}

export const BIM_LIMITATIONS = [
  "vertical_datum_unverified: heights are used exactly as the IFC file declares them; the file's vertical datum is NOT verified.",
  "horizontal_position_declared: the position is the file's own georeferencing; it is not checked against a survey or a footprint.",
  "interior_not_public: interior.glb is C3 content and must not be served publicly.",
];

export function bimProduct(over: Partial<BimProduct> = {}): BimProduct {
  return {
    product_uid: "11111111-1111-4111-8111-111111111111", status: "accepted", reasons: [], ifc_sha256: "ab".repeat(32), profile: "pe-bim-ifc-profile/1",
    converter: "PE twin/bim", converter_version: "1.0.0",
    facts: { schema: "IFC4", storeys: [{ name: "s0" }, { name: "s1" }], element_counts: { IFCWALL: 4, IFCSLAB: 3 }, exterior_elements: 6, interior_elements: 3, triangle_count: 14 },
    recorded_at: "2026-12-10T12:00:00Z", current: true, published: true, development_data: false,
    provenance: { state: "present", present: true, source_id: "owner.bim_ifc", method: "IFC validated against pe-bim-ifc-profile/1 and converted to 3D Tiles", limitations: BIM_LIMITATIONS },
    ...over,
  };
}

export function bimView(over: Partial<BimView> = {}, dev = false): BimView {
  const current = bimProduct({ development_data: dev });
  return {
    ...envelope("owner", dev), contract: "pe-m12-bim/1", current_product_uid: current.product_uid, current,
    products: [
      current,
      bimProduct({ product_uid: "22222222-2222-4222-8222-222222222222", status: "rejected", current: false, published: false, provenance: null, facts: {},
                   reasons: [{ code: "bim.georeferencing_missing", message: "The file has no georeferencing: add IfcMapConversion or IfcSite reference coordinates." }] }),
      bimProduct({ product_uid: "33333333-3333-4333-8333-333333333333", status: "quarantined", current: false, published: false, provenance: null, facts: {},
                   reasons: [{ code: "bim.sha256_mismatch", message: "The bytes received do not match the declared SHA-256; the file was isolated." }] }),
    ],
    access: "owner-controlled (C3): the verified owner only; there is no public BIM product",
    tiles: { tileset: `/v1/assets/${WSP}/bim/tiles/tileset.json`, files: ["interior.glb", "shell.glb", "tileset.json"] },
    note: "a rejected or quarantined file never becomes a product; the previous accepted product stays current until a new one validates",
    configured: true, audited: true, ...over,
  } as BimView;
}

// ---- a hand-built BIM product (binary layout of PE/twin/bim/product.py encode_glb) -----------------------------------

export interface GlbElement { index: number; ifc_type: string; storey_index: number; class: string }

/** `positions`: glTF axes (x east, y up, z -north), metres. `overrides` replaces fields to make an invalid file. */
export function bimGlb(positions: number[], featureIds: number[], indices: number[], elements: GlbElement[], cls: string,
                       overrides: { format?: string; extrasClass?: string; dropProperty?: string } = {}): ArrayBuffer {
  const chunks: Uint8Array[] = [];
  const views: { buffer: number; byteOffset: number; byteLength: number }[] = [];
  let offset = 0;
  const view = (bytes: Uint8Array): number => {
    views.push({ buffer: 0, byteOffset: offset, byteLength: bytes.length });
    const padded = new Uint8Array(bytes.length + ((4 - (bytes.length % 4)) % 4));
    padded.set(bytes);
    chunks.push(padded);
    offset += padded.length;
    return views.length - 1;
  };
  const bytesOf = (a: ArrayBufferView) => new Uint8Array(a.buffer, a.byteOffset, a.byteLength);
  const enc = new TextEncoder();
  const strings = (values: string[]) => {
    const encoded = values.map((v) => enc.encode(v));
    const offsets = new Uint32Array(values.length + 1);
    encoded.forEach((e, i) => { offsets[i + 1] = offsets[i] + e.length; });
    const all = new Uint8Array(offsets[values.length]);
    encoded.forEach((e, i) => all.set(e, offsets[i]));
    return { values: view(all), stringOffsets: view(bytesOf(offsets)), stringOffsetType: "UINT32" };
  };
  const accessors = [
    { bufferView: view(bytesOf(new Float32Array(positions))), componentType: 5126, count: positions.length / 3, type: "VEC3" },
    { bufferView: view(bytesOf(new Float32Array(featureIds))), componentType: 5126, count: featureIds.length, type: "SCALAR" },
    { bufferView: view(bytesOf(new Uint32Array(indices))), componentType: 5125, count: indices.length, type: "SCALAR" },
  ];
  const properties: Record<string, unknown> = {
    element_index: { values: view(bytesOf(new Uint32Array(elements.map((e) => e.index)))) },
    ifc_type: strings(elements.map((e) => e.ifc_type)),
    storey_index: { values: view(bytesOf(new Int16Array(elements.map((e) => e.storey_index)))) },
    element_class: strings(elements.map((e) => e.class)),
  };
  if (overrides.dropProperty) delete properties[overrides.dropProperty];
  const doc = {
    asset: { version: "2.0", generator: "SYNTHETIC test fixture", extras: { format: overrides.format ?? "pe-bim-ifc-tileset/1", element_class: overrides.extrasClass ?? cls, product_id: "synthetic" } },
    extensionsUsed: ["EXT_mesh_features", "EXT_structural_metadata"],
    extensions: { EXT_structural_metadata: { schema: { id: "pe_bim_ifc_element_1", classes: { element: { properties: {} } } },
      propertyTables: [{ name: "elements", class: "element", count: elements.length, properties }] } },
    scene: 0, scenes: [{ nodes: [0] }], nodes: [{ mesh: 0 }],
    meshes: [{ primitives: [{ attributes: { POSITION: 0, _FEATURE_ID_0: 1 }, indices: 2, mode: 4,
      extensions: { EXT_mesh_features: { featureIds: [{ featureCount: elements.length, attribute: 0, propertyTable: 0 }] } } }] }],
    buffers: [{ byteLength: offset }], bufferViews: views, accessors,
  };
  let json = enc.encode(JSON.stringify(doc));
  if (json.length % 4) { const p = new Uint8Array(json.length + (4 - (json.length % 4))).fill(0x20); p.set(json); json = p; }
  const total = 12 + 8 + json.length + 8 + offset;
  const out = new Uint8Array(total);
  const dv = new DataView(out.buffer);
  dv.setUint32(0, 0x46546c67, true); dv.setUint32(4, 2, true); dv.setUint32(8, total, true);
  dv.setUint32(12, json.length, true); dv.setUint32(16, 0x4e4f534a, true);
  out.set(json, 20);
  dv.setUint32(20 + json.length, offset, true); dv.setUint32(24 + json.length, 0x004e4942, true);
  let at = 28 + json.length;
  for (const c of chunks) { out.set(c, at); at += c.length; }
  return out.buffer;
}

/** A 10 m (east) × 8 m (north) × 6 m (up) box: 8 vertices, 12 triangles, ONE element. glTF z = -north. */
export function boxShellGlb(overrides: Parameters<typeof bimGlb>[5] = {}): ArrayBuffer {
  const P: number[] = [];
  for (const y of [0, 6]) for (const [x, n] of [[0, 0], [10, 0], [10, 8], [0, 8]]) P.push(x, y, -n);
  const I = [0, 2, 1, 0, 3, 2, 4, 5, 6, 4, 6, 7, 0, 1, 5, 0, 5, 4, 1, 2, 6, 1, 6, 5, 2, 3, 7, 2, 7, 6, 3, 0, 4, 3, 4, 7];
  return bimGlb(P, new Array(8).fill(0), I, [{ index: 0, ifc_type: "IFCWALL", storey_index: 0, class: "shell" }], "shell", overrides);
}
/** A floor slab inside the box at 3 m: one flat quad (2 triangles), ONE element. */
export function slabInteriorGlb(): ArrayBuffer {
  const P = [1, 3, -1, 9, 3, -1, 9, 3, -7, 1, 3, -7];
  return bimGlb(P, [0, 0, 0, 0], [0, 1, 2, 0, 2, 3], [{ index: 1, ifc_type: "IFCSLAB", storey_index: 1, class: "interior" }], "interior");
}

export const BIM_ORIGIN = { lon: 36.816, lat: -1.293, h: 1700 };
/** Column-major transform of the local east-north-up frame at BIM_ORIGIN to ECEF (WGS 84). */
export function enuToEcef(lonDeg = BIM_ORIGIN.lon, latDeg = BIM_ORIGIN.lat, h = BIM_ORIGIN.h): number[] {
  const lon = (lonDeg * Math.PI) / 180, lat = (latDeg * Math.PI) / 180;
  const a = 6378137, f = 1 / 298.257223563, e2 = f * (2 - f);
  const n = a / Math.sqrt(1 - e2 * Math.sin(lat) ** 2);
  const x = (n + h) * Math.cos(lat) * Math.cos(lon), y = (n + h) * Math.cos(lat) * Math.sin(lon), z = (n * (1 - e2) + h) * Math.sin(lat);
  const east = [-Math.sin(lon), Math.cos(lon), 0];
  const north = [-Math.sin(lat) * Math.cos(lon), -Math.sin(lat) * Math.sin(lon), Math.cos(lat)];
  const up = [Math.cos(lat) * Math.cos(lon), Math.cos(lat) * Math.sin(lon), Math.sin(lat)];
  return [...east, 0, ...north, 0, ...up, 0, x, y, z, 1];
}

export function bimTileset(files: string[] = ["shell.glb", "interior.glb"], over: { format?: string } = {}) {
  const RAD = Math.PI / 180;
  const region = [(BIM_ORIGIN.lon - 0.001) * RAD, (BIM_ORIGIN.lat - 0.001) * RAD, (BIM_ORIGIN.lon + 0.001) * RAD, (BIM_ORIGIN.lat + 0.001) * RAD, 1690, 1720];
  return {
    asset: { version: "1.1", tilesetVersion: "synthetic", extras: { format: over.format ?? "pe-bim-ifc-tileset/1", profile: "pe-bim-ifc-profile/1", product_id: "synthetic",
      height_reference: "ifc_declared_unverified" } },
    geometricError: 12.8,
    root: { boundingVolume: { region }, geometricError: 12.8, refine: "ADD", transform: enuToEcef(),
            children: files.map((uri) => ({ boundingVolume: { region }, geometricError: 0, content: { uri } })) },
  };
}
export const jsonBytes = (doc: unknown): ArrayBuffer => new TextEncoder().encode(JSON.stringify(doc)).buffer as ArrayBuffer;

/** Files of a product written by the REAL converter (PE.twin.bim) from its SYNTHETIC IFC fixture, or null if absent. */
export function realBimProduct(): { tileset: ArrayBuffer; shell: ArrayBuffer; interior: ArrayBuffer | null; info: Record<string, any> } | null {
  const dir = resolve(__dirname, "fixtures", "m12-bim");
  if (!existsSync(resolve(dir, "tileset.json"))) return null;
  const read = (name: string): ArrayBuffer => { const b = readFileSync(resolve(dir, name)); return b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength) as ArrayBuffer; };
  return { tileset: read("tileset.json"), shell: read("shell.glb"), interior: existsSync(resolve(dir, "interior.glb")) ? read("interior.glb") : null,
           info: JSON.parse(readFileSync(resolve(dir, "info.json"), "utf8")) };
}
