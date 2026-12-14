/**
 * The InSAR status of a building of the TWIN (the 3D city): the twin's inventory is the city, InSAR is an analysis
 * that is available for some of its buildings. The status is stated for every building, and never guessed:
 *
 *   analysed      a VERIFIED identity link: the twin building's permanent identity (wsp_id) is the identity a loaded
 *                 InSAR generation links to one (or more) of its building records (`header.identity.wsp_ids[wspIndex]`).
 *                 Nothing else links them: not position, not overlap, not a nearest footprint.
 *   awaiting      the building lies inside a study area whose data is loaded, but no record of it is linked to the
 *                 building (it has no permanent identity yet, or the generation links none to it): awaiting
 *                 processing or association. NOT a reading of low or no movement.
 *   outside       the building lies outside every InSAR study area: nothing was processed there.
 *   unavailable   what would decide it is not here (the InSAR service did not answer, the study areas are still being
 *                 read, or the study area the building lies in has no loaded data).
 *
 * `simulated` is true whenever the dataset that speaks about the building is synthetic / simulated: its numbers are
 * demonstration values and not validated, whatever the state.
 *
 * Efficiency: the identity links of a generation are indexed once (a Map from wsp_id to records); the coverage test is
 * a bounding-box test against the handful of study areas, skipped for a whole tile when the tile's bounds meet none;
 * a tile is evaluated once per index and the result kept with it. Nothing is requested per building.
 */
import { deformationWord, type Bundle } from "../bundle";
import type { Column } from "../twin3d/glb";
import { classifyRef, type BuildingRef } from "../twin3d/identity";
import type { TileMesh } from "../twin3d/mesh";
import type { AoiSummary } from "../useAois";

export type InsarState = "analysed" | "awaiting" | "outside" | "unavailable";
export const INSAR_STATES: readonly InsarState[] = ["analysed", "awaiting", "outside", "unavailable"];

export const INSAR_STATE_LABEL: Record<InsarState, string> = {
  analysed: "InSAR analysed (verified identity link)",
  awaiting: "In InSAR coverage — awaiting processing or association",
  outside: "Outside InSAR coverage",
  unavailable: "InSAR status unavailable",
};

/** What the client holds about InSAR right now. */
export interface InsarSources {
  /** The study areas of the InSAR service; null while they are being read or when the service did not answer. */
  aois: readonly AoiSummary[] | null;
  /** Why the InSAR service could not be read, or null. */
  registryError: string | null;
  /** The loaded bundles, by study-area code (the client loads the active study area's). */
  bundles: ReadonlyMap<string, Bundle>;
  /** Why a study area's bundle could not be read, by code. */
  bundleErrors?: ReadonlyMap<string, string>;
}

/** One verified link: the records of one generation that are linked to the identity (several are shown separately). */
export interface InsarLink { aoiCode: string; bundle: Bundle; rows: number[] }

export interface InsarIndex {
  sources: InsarSources;
  byWsp: ReadonlyMap<string, InsarLink[]>;
}

export interface InsarStatus {
  state: InsarState;
  /** The study area the building's footprint centre lies in, or null. */
  aoi: AoiSummary | null;
  /** The verified links (state "analysed" only). */
  links: InsarLink[];
  /** The dataset that speaks about this building is synthetic / simulated (demonstration values, not validated). */
  simulated: boolean;
  /** One sentence: why this is the state. */
  reason: string;
}

/** The generation's deformation values are simulated, or its footprints are synthetic. */
export function isSyntheticBundle(b: Bundle): boolean {
  return deformationWord(b.header) === "simulated" || b.header.data_provenance === "synthetic" || b.header.aoi.footprint_source === "synthetic";
}

/** Index the identity links of every loaded generation: wsp_id → its records. O(records), once per bundle set. */
export function buildInsarIndex(sources: InsarSources): InsarIndex {
  const byWsp = new Map<string, InsarLink[]>();
  for (const [code, b] of sources.bundles) {
    const ids = b.header.identity?.wsp_ids ?? [];
    if (ids.length === 0 || !b.wspIndex) continue;
    const rowsOf = new Map<number, number[]>();
    for (let i = 0; i < b.wspIndex.length; i++) {
      const k = b.wspIndex[i];
      if (k < 0 || k >= ids.length) continue;
      const rows = rowsOf.get(k);
      if (rows) rows.push(i); else rowsOf.set(k, [i]);
    }
    for (const [k, rows] of rowsOf) {
      const wsp = ids[k];
      if (!wsp) continue;
      const list = byWsp.get(wsp);
      const link = { aoiCode: code, bundle: b, rows };
      if (list) list.push(link); else byWsp.set(wsp, [link]);
    }
  }
  return { sources, byWsp };
}

const inBox = (b: readonly number[], lon: number, lat: number) => b[0] <= lon && lon <= b[2] && b[1] <= lat && lat <= b[3];

/** The study area whose extent holds the point, or null. */
export function aoiAt(aois: readonly AoiSummary[] | null, lon: number, lat: number): AoiSummary | null {
  if (!aois || !Number.isFinite(lon) || !Number.isFinite(lat)) return null;
  return aois.find((a) => inBox(a.bbox, lon, lat)) ?? null;
}

/**
 * The InSAR status of one twin building, from its identity and its footprint centre. `ref` is the identity the
 * building's tile row states (lib/twin3d/identity): only a permanent wsp_id can be linked.
 */
export function classifyTwinBuilding(index: InsarIndex, ref: BuildingRef | null, centre: readonly [number, number] | null): InsarStatus {
  const { sources } = index;
  const wsp = ref?.kind === "wsp" ? ref.wspId : null;
  const links = wsp ? index.byWsp.get(wsp) ?? [] : [];
  const aoi = centre ? aoiAt(sources.aois, centre[0], centre[1]) : null;
  if (links.length > 0) {
    const where = sources.aois?.find((a) => a.aoi_code === links[0].aoiCode) ?? aoi;
    const records = links.reduce((n, l) => n + l.rows.length, 0);
    return { state: "analysed", aoi: where, links, simulated: links.some((l) => isSyntheticBundle(l.bundle)),
             reason: `The InSAR generation of ${where?.name ?? links[0].aoiCode} links ${records === 1 ? "a building record" : `${records} building records`} to this identity (${wsp}).` };
  }
  if (sources.aois === null) {
    return { state: "unavailable", aoi: null, links: [], simulated: false,
             reason: sources.registryError
               ? `The InSAR service did not answer (${sources.registryError}): whether this building is analysed is not known.`
               : "The InSAR study areas are still being read." };
  }
  if (!aoi) {
    return { state: "outside", aoi: null, links: [], simulated: false,
             reason: "The building lies outside every InSAR study area: nothing has been processed here. No observation is not an observation of no movement." };
  }
  const bundle = sources.bundles.get(aoi.aoi_code);
  if (!bundle) {
    const err = sources.bundleErrors?.get(aoi.aoi_code);
    return { state: "unavailable", aoi, links: [], simulated: aoi.footprint_source === "synthetic",
             reason: err ? `The data of ${aoi.name} could not be read (${err}).` : `The data of ${aoi.name} is being loaded.` };
  }
  return { state: "awaiting", aoi, links: [], simulated: isSyntheticBundle(bundle),
           reason: wsp
             ? `Inside ${aoi.name}, but no record of its InSAR generation is linked to this identity: awaiting processing or association. This is not a reading of low or no movement.`
             : `Inside ${aoi.name}, but this building has no permanent identity, and InSAR results are linked to buildings by identity only — never by position. Awaiting association.` };
}

// ---- per tile ------------------------------------------------------------------------------------------------------

/** Where a building of a tile stands: the mean of its roof vertices, the roof height, and its footprint's extent. */
export interface BuildingAnchor { lon: number; lat: number; top: number; bbox: [number, number, number, number] }

export function buildingAnchor(mesh: TileMesh, k: number): BuildingAnchor | null {
  const a = mesh.startIndices[k], b = mesh.startIndices[k + 1];
  if (!(b > a)) return null;
  const p = mesh.positions;
  let top = -Infinity, w = Infinity, s = Infinity, e = -Infinity, n = -Infinity;
  for (let i = a; i < b; i++) {
    const x = p[i * 3], y = p[i * 3 + 1];
    top = Math.max(top, p[i * 3 + 2]);
    if (x < w) w = x; if (x > e) e = x; if (y < s) s = y; if (y > n) n = y;
  }
  let lon = 0, lat = 0, c = 0;
  for (let i = a; i < b; i++) if (p[i * 3 + 2] >= top - 0.01) { lon += p[i * 3]; lat += p[i * 3 + 1]; c++; }
  return c ? { lon: lon / c, lat: lat / c, top, bbox: [w, s, e, n] } : null;
}

/** The permanent identity a tile row states, or null (a candidate, or a row that contradicts itself). */
export function wspAt(columns: Record<string, Column>, k: number): string | null {
  const refs = columns.building_ref as ArrayLike<unknown> | undefined;
  if (!refs) return null;                                     // a tile of candidates only
  const ref = String(refs[k] ?? "");
  const kind = (columns.identity_kind as ArrayLike<unknown> | undefined)?.[k];
  const wsp = (columns.wsp_id as ArrayLike<unknown> | undefined)?.[k];
  if (kind !== "wsp_id" || wsp !== ref) return null;
  const c = classifyRef(ref);
  return c?.kind === "wsp" ? c.wspId : null;
}

const CODE: Record<InsarState, number> = { analysed: 0, awaiting: 1, outside: 2, unavailable: 3 };
export const STATE_OF_CODE: readonly InsarState[] = ["analysed", "awaiting", "outside", "unavailable"];
/** Bit set on a code when the dataset speaking about the building is synthetic. */
export const SIMULATED_BIT = 0x10;

interface TileLike { id: string; mesh: TileMesh; columns: Record<string, Column> }
const evaluated = new WeakMap<TileLike, { index: InsarIndex; codes: Uint8Array }>();
const centres = new WeakMap<TileMesh, Float64Array>();

function centresOf(mesh: TileMesh): Float64Array {
  let c = centres.get(mesh);
  if (c) return c;
  c = new Float64Array(mesh.count * 2).fill(Number.NaN);
  const p = mesh.positions;
  for (let k = 0; k < mesh.count; k++) {
    const a = mesh.startIndices[k], b = mesh.startIndices[k + 1];
    if (!(b > a)) continue;
    let lon = 0, lat = 0;
    for (let i = a; i < b; i++) { lon += p[i * 3]; lat += p[i * 3 + 1]; }
    c[k * 2] = lon / (b - a); c[k * 2 + 1] = lat / (b - a);
  }
  centres.set(mesh, c);
  return c;
}

/** The footprint centre of building `k` of a tile (the mean of its vertices), or null. */
export function centreOf(mesh: TileMesh, k: number): [number, number] | null {
  const c = centresOf(mesh);
  return Number.isFinite(c[k * 2]) ? [c[k * 2], c[k * 2 + 1]] : null;
}

/**
 * The status code of every building of a tile (CODE | SIMULATED_BIT), computed once per tile and index. A tile whose
 * bounds meet no study area is decided without looking at its buildings' positions.
 */
export function evaluateTile(index: InsarIndex, tile: TileLike): Uint8Array {
  const held = evaluated.get(tile);
  if (held && held.index === index) return held.codes;
  const { mesh, columns } = tile;
  const codes = new Uint8Array(mesh.count);
  const aois = index.sources.aois;
  const near = aois?.filter((a) => !(mesh.bounds[0] > a.bbox[2] || mesh.bounds[2] < a.bbox[0] || mesh.bounds[1] > a.bbox[3] || mesh.bounds[3] < a.bbox[1])) ?? [];
  const linkable = index.byWsp.size > 0 && !!columns.building_ref;
  for (let k = 0; k < mesh.count; k++) {
    const wsp = linkable ? wspAt(columns, k) : null;
    if (aois === null || near.length > 0 || (wsp && index.byWsp.has(wsp))) {
      const s = classifyTwinBuilding(index, wsp ? { kind: "wsp", wspId: wsp } : null, near.length > 0 ? centreOf(mesh, k) : null);
      codes[k] = CODE[s.state] | (s.simulated ? SIMULATED_BIT : 0);
    } else {
      codes[k] = CODE.outside;
    }
  }
  evaluated.set(tile, { index, codes });
  return codes;
}

export type InsarCounts = Record<InsarState, number> & { simulated: number; total: number };

/** How many buildings of the tiles are in each state (the tiles' evaluations are kept: only a new tile is evaluated). */
export function countStates(index: InsarIndex, tiles: readonly TileLike[]): InsarCounts {
  const out: InsarCounts = { analysed: 0, awaiting: 0, outside: 0, unavailable: 0, simulated: 0, total: 0 };
  for (const t of tiles) {
    const codes = evaluateTile(index, t);
    for (let k = 0; k < codes.length; k++) {
      out[STATE_OF_CODE[codes[k] & 0x0f]]++;
      if (codes[k] & SIMULATED_BIT) out.simulated++;
    }
    out.total += codes.length;
  }
  return out;
}

const identities = new WeakMap<object, { k: number; wsp: string }[]>();
/** The buildings of a tile that hold a permanent identity, with it (kept with the tile: read once). */
export function identitiesOf(tile: { columns: Record<string, Column>; mesh: TileMesh }): { k: number; wsp: string }[] {
  let out = identities.get(tile);
  if (out) return out;
  out = [];
  if (tile.columns.building_ref) for (let k = 0; k < tile.mesh.count; k++) { const w = wspAt(tile.columns, k); if (w) out.push({ k, wsp: w }); }
  identities.set(tile, out);
  return out;
}
