/**
 * What a picked 3D building IS, and how it is described — from the tile's own metadata, never guessed.
 *
 *   wsp_id      a permanent Weespas identity (`wsp:<kind>:<ULID>`): resolved through the twin API's lookup by
 *               identity, the same one the 2D identity view uses;
 *   candidate   an M4 inventory candidate (`m4cand:…`), scoped to one processing run and NOT a permanent identity:
 *               it is shown as a candidate, is never sent to the identity lookup and never turned into a wsp_id.
 */
import type { Column } from "./glb";

const WSP_ID = /^wsp:[a-z_]+:[0-7][0-9A-HJKMNP-TV-Z]{25}$/;
const CANDIDATE_ID = /^m4cand:[0-9a-f]{12}:[0-9a-f]{20}$/;

export type BuildingRef = { kind: "wsp"; wspId: string } | { kind: "candidate"; candidateId: string };

export function classifyRef(ref: string | null | undefined): BuildingRef | null {
  if (!ref) return null;
  if (WSP_ID.test(ref)) return { kind: "wsp", wspId: ref };
  if (CANDIDATE_ID.test(ref)) return { kind: "candidate", candidateId: ref };
  return null;
}

export interface BuildingProperties {
  buildingRef: string;
  identityKind: string;
  wspId: string;
  candidateId: string;
  evidenceStatus: string;
  canonicalSource: string;
  canonicalFootprintId: string;
  sources: number;
  heightM: number;
  heightKind: string;
  levels: number | null;
  /** Surface elevation under the building, or null: NO surface value exists — unknown, which is not 0. */
  baseElevationM: number | null;
  /** Where the prism is drawn from. Equal to baseElevationM when that is known; otherwise a drawing fallback.
   *  EGM2008 orthometric, like baseElevationM. */
  drawnBaseM: number;
  /** EGM2008 geoid undulation N at the building: the prism stands at drawnBaseM + geoidUndulationM, a WGS 84
   *  ellipsoidal height (format /4). A drawing quantity, not shown as an elevation. */
  geoidUndulationM: number;
}

/** noData value of `base_elevation_m` in the tiles (PE/twin/tiles3d NO_ELEVATION). */
export const NO_ELEVATION = -9999;

/** A tile's `base_elevation_m` value as an elevation, or null when it is the noData value / absent / not a number. */
export function asElevation(value: unknown): number | null {
  if (value === null || value === undefined) return null;
  const v = Number(value);
  return Number.isFinite(v) && v !== NO_ELEVATION ? v : null;
}

export interface PickedBuilding { tileId: string; index: number; ref: BuildingRef; properties: BuildingProperties }

function str(columns: Record<string, Column>, name: string, k: number): string {
  const c = columns[name];
  return c ? String((c as ArrayLike<unknown>)[k] ?? "") : "";
}
function num(columns: Record<string, Column>, name: string, k: number): number {
  const c = columns[name];
  return c ? Number((c as ArrayLike<unknown>)[k]) : NaN;
}

/** The reference selection resolves for building `k`: the tile's `building_ref` where it stores one (a tile in which
 *  some building has a wsp_id), else the candidate reference — a tile of candidates only does not repeat it. */
export function refOf(columns: Record<string, Column>, k: number): string {
  return columns.building_ref ? str(columns, "building_ref", k) : str(columns, "candidate_id", k);
}

/** Index of the building with that reference in a tile, or -1. */
export function indexOfRef(columns: Record<string, Column>, ref: string): number {
  return ((columns.building_ref ?? columns.candidate_id) as string[] | undefined)?.indexOf(ref) ?? -1;
}

/** The metadata row of building `k` of a tile, and its identity. Null when the row names no usable reference, or
 *  when the row contradicts itself (e.g. says "wsp_id" but carries a candidate reference): such a building is not
 *  selectable rather than selectable as the wrong thing. */
export function readBuilding(tileId: string, columns: Record<string, Column>, k: number): PickedBuilding | null {
  const properties: BuildingProperties = {
    buildingRef: refOf(columns, k), identityKind: str(columns, "identity_kind", k),
    wspId: str(columns, "wsp_id", k), candidateId: str(columns, "candidate_id", k),
    evidenceStatus: str(columns, "evidence_status", k), canonicalSource: str(columns, "canonical_source", k),
    canonicalFootprintId: str(columns, "canonical_footprint_id", k), sources: num(columns, "n_sources", k),
    heightM: num(columns, "height_m", k), heightKind: str(columns, "height_kind", k),
    levels: (() => { const v = num(columns, "levels", k); return Number.isFinite(v) && v >= 0 ? v : null; })(),
    baseElevationM: asElevation(columns.base_elevation_m ? (columns.base_elevation_m as ArrayLike<unknown>)[k] : null),
    drawnBaseM: num(columns, "drawn_base_m", k),
    geoidUndulationM: num(columns, "geoid_undulation_m", k),
  };
  const ref = classifyRef(properties.buildingRef);
  if (!ref) return null;
  if (ref.kind === "wsp" && (properties.identityKind !== "wsp_id" || properties.wspId !== ref.wspId)) return null;
  if (ref.kind === "candidate" && (properties.identityKind !== "candidate" || properties.wspId !== "" || properties.candidateId !== ref.candidateId)) return null;
  return { tileId, index: k, ref, properties };
}

export const HEIGHT_UNKNOWN = "nominal_height_unknown";

/** How a height may be worded. A nominal drawing height is "Height unknown" — never a number presented as a height. */
export function describeHeight(p: Pick<BuildingProperties, "heightKind" | "heightM">): { unknown: boolean; label: string; detail: string } {
  if (p.heightKind === "source_reported" && Number.isFinite(p.heightM)) {
    return { unknown: false, label: `${Number(p.heightM.toFixed(1))} m`,
             detail: "Stated by a source record (unverified). Not a measurement." };
  }
  return { unknown: true, label: "Height unknown",
           detail: `No height has been asserted for this building. It is drawn at a nominal ${Number.isFinite(p.heightM) ? Number(p.heightM.toFixed(1)) : 3} m so that it is visible; that is not its height.` };
}

/** How the surface elevation may be worded. Unknown stays unknown: the level a building is drawn at is not shown as
 *  its elevation, and a real 0 m is a value like any other. */
export function describeElevation(p: Pick<BuildingProperties, "baseElevationM">): { unknown: boolean; label: string; detail: string } {
  if (p.baseElevationM === null) {
    return { unknown: true, label: "Unknown",
             detail: "The surface model has no value here. The building is drawn at the level of a nearby building so that it is visible; that is not its elevation." };
  }
  return { unknown: false, label: `${Number(p.baseElevationM.toFixed(0))} m`,
           detail: "Copernicus GLO-30 surface model (includes buildings and vegetation; not bare earth); height above mean sea level (EGM2008 orthometric)." };
}

const EVIDENCE: Record<string, string> = {
  matched_across_sources: "Matched across sources",
  single_source_record: "Single-source record",
  ambiguous_location_awaiting_verification: "Ambiguous location — awaiting verification",
  under_review: "Under review",
};
export function evidenceLabel(status: string): string { return EVIDENCE[status] ?? status.replace(/_/g, " "); }

const SOURCE: Record<string, string> = { google: "Google Open Buildings", microsoft: "Microsoft Building Footprints", osm: "OpenStreetMap" };
export function sourceLabel(key: string): string { return SOURCE[key] ?? key; }

/** The colour class of a building in the 3D view. Only a height a source record states is "stated"; an
 *  unrecognised, empty or missing `height_kind` is "unknown" — the same rule as `describeHeight`, so the prism's
 *  colour and the panel's wording can never disagree. */
export function heightColourKind(heightKind: string | undefined | null): "stated" | "unknown" {
  return heightKind === "source_reported" ? "stated" : "unknown";
}
