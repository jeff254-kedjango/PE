/**
 * Reader of an owner BIM product (PE/twin/bim/product.py, tile format `pe-bim-ifc-tileset/1`): a 3D Tiles 1.1
 * `tileset.json` whose root carries the transform of a local east-north-up frame and whose children are `shell.glb`
 * (exterior shell) and, when the model has any, `interior.glb`.
 *
 * Why not lib/twin3d/glb.ts: that reader accepts only `asset.extras.format = pe-m6-lod1-tileset/4` (the M6 LoD1
 * building tile) and is not this module's to change. The binary layout IS the same (one indexed triangle primitive,
 * float32 POSITION, float32 `_FEATURE_ID_0`, uint32 indices, EXT_mesh_features + one EXT_structural_metadata property
 * table), so this is the same strict reading with the BIM format and the BIM element table (element_index, ifc_type,
 * storey_index, element_class) instead. Anything else is a BimFormatError: a model is never drawn half-understood.
 */
import { ecefToGeodetic } from "../twin3d/geodesy";
import { buildTree, type TileNode } from "../twin3d/tileset";

export const BIM_TILE_FORMAT = "pe-bim-ifc-tileset/1";
export const BIM_CONTENT = { shell: "shell.glb", interior: "interior.glb" } as const;
export type BimClass = keyof typeof BIM_CONTENT;

export class BimFormatError extends Error {
  constructor(message: string) { super(message); this.name = "BimFormatError"; }
}
function fail(message: string): never { throw new BimFormatError(message); }

export interface BimMesh {
  elementClass: BimClass;
  positions: Float32Array;       // x east, y up, z -north (glTF axes), metres in the product's frame
  featureIds: Float32Array;
  indices: Uint32Array;
  count: number;                 // elements in the file
  elementIndex: Uint32Array;
  ifcType: string[];
  storeyIndex: Int16Array;       // -1 = not assigned to a storey
  extras: Record<string, unknown>;
}

const GLTF_MAGIC = 0x46546c67, JSON_CHUNK = 0x4e4f534a, BIN_CHUNK = 0x004e4942;

/** Decode one GLB of a BIM product. `expect` is the class its file name states (shell.glb / interior.glb). */
export function parseBimGlb(data: ArrayBuffer, expect: BimClass): BimMesh {
  if (data.byteLength < 28) fail("not a GLB file");
  const view = new DataView(data);
  if (view.getUint32(0, true) !== GLTF_MAGIC || view.getUint32(4, true) !== 2) fail("not a glTF 2.0 binary");
  if (view.getUint32(8, true) !== data.byteLength) fail("the file is truncated");
  const jsonLength = view.getUint32(12, true);
  if (view.getUint32(16, true) !== JSON_CHUNK || 20 + jsonLength + 8 > data.byteLength) fail("bad JSON chunk");
  let doc: any;
  try { doc = JSON.parse(new TextDecoder().decode(new Uint8Array(data, 20, jsonLength))); } catch { fail("the JSON chunk does not parse"); }
  const binStart = 20 + jsonLength + 8;
  if (view.getUint32(20 + jsonLength + 4, true) !== BIN_CHUNK) fail("bad BIN chunk");
  if (binStart + view.getUint32(20 + jsonLength, true) !== data.byteLength) fail("the chunks do not span the file");
  try {
    const extras = (doc.asset?.extras ?? {}) as Record<string, unknown>;
    if (extras.format !== BIM_TILE_FORMAT) fail(`tile format ${String(extras.format)} is not ${BIM_TILE_FORMAT}`);
    if (extras.element_class !== expect) fail(`the file is of class ${String(extras.element_class)}, not ${expect}`);
    const views = doc.bufferViews as { byteOffset?: number; byteLength: number }[];
    const raw = (i: number): ArrayBuffer => {
      const v = views[i];
      const start = binStart + (v.byteOffset ?? 0);
      if (!v || start + v.byteLength > data.byteLength) fail("a bufferView runs past the file");
      return data.slice(start, start + v.byteLength);
    };
    const accessor = (i: number) => doc.accessors[i] as { bufferView: number; componentType: number; count: number };
    if (doc.meshes.length !== 1 || doc.meshes[0].primitives.length !== 1) fail("expects one triangle primitive");
    const prim = doc.meshes[0].primitives[0];
    if ((prim.mode ?? 4) !== 4) fail("expects one triangle primitive");
    const pa = accessor(prim.attributes.POSITION), fa = accessor(prim.attributes._FEATURE_ID_0), ia = accessor(prim.indices);
    if (pa.componentType !== 5126 || fa.componentType !== 5126 || ia.componentType !== 5125) fail("unexpected component types");
    const positions = new Float32Array(raw(pa.bufferView)), featureIds = new Float32Array(raw(fa.bufferView));
    const indices = new Uint32Array(raw(ia.bufferView));
    if (positions.length !== pa.count * 3 || featureIds.length !== pa.count || indices.length !== ia.count || indices.length === 0 || indices.length % 3 !== 0) {
      fail("mesh arrays disagree with their accessors");
    }
    for (let i = 0; i < positions.length; i++) if (!Number.isFinite(positions[i])) fail("a position is not a finite number");
    for (let i = 0; i < indices.length; i++) if (indices[i] >= pa.count) fail("an index points past the vertex array");
    const meta = doc.extensions.EXT_structural_metadata;
    const table = meta.propertyTables[0];
    const fid = prim.extensions.EXT_mesh_features.featureIds[0];
    if (meta.propertyTables.length !== 1 || fid.propertyTable !== 0 || fid.featureCount !== table.count) fail("expects one property table bound to the feature ids");
    const count = table.count as number;
    if (!Number.isInteger(count) || count < 1) fail("the element table is empty");
    for (let i = 0; i < featureIds.length; i++) {
      const f = featureIds[i];
      if (!Number.isInteger(f) || f < 0 || f >= count) fail("a feature id is not an element of the table");
    }
    const props = table.properties as Record<string, { values: number; stringOffsets?: number }>;
    const names = Object.keys(props).sort().join(",");
    if (names !== "element_class,element_index,ifc_type,storey_index") fail("the property table is not the BIM element table");
    const decoder = new TextDecoder();
    const strings = (name: string): string[] => {
      const p = props[name];
      const offsets = new Uint32Array(raw(p.stringOffsets as number)), bytes = new Uint8Array(raw(p.values));
      if (offsets.length !== count + 1 || offsets[count] !== bytes.length) fail(`property ${name}: bad string offsets`);
      return Array.from({ length: count }, (_, k) => decoder.decode(bytes.subarray(offsets[k], offsets[k + 1])));
    };
    const elementIndex = new Uint32Array(raw(props.element_index.values)), storeyIndex = new Int16Array(raw(props.storey_index.values));
    if (elementIndex.length !== count || storeyIndex.length !== count) fail("an element column has the wrong number of values");
    const classes = strings("element_class");
    if (classes.some((c) => c !== expect)) fail(`an element of another class is in the ${expect} file`);
    return { elementClass: expect, positions, featureIds, indices, count, elementIndex, ifcType: strings("ifc_type"), storeyIndex, extras };
  } catch (err) {
    if (err instanceof BimFormatError) throw err;
    return fail("malformed BIM tile content");
  }
}

export interface BimTileset {
  /** The product's frame (local east-north-up) -> ECEF, column-major. Both files stand in this one frame. */
  transform: readonly number[];
  /** Where the frame's origin is: lon°, lat°, height m AS THE IFC FILE DECLARES IT (vertical datum not verified). */
  origin: [number, number, number];
  heightReference: string | null;
  productId: string | null;
  /** Content files the tileset references, by class, as file names beside the tileset. */
  files: Partial<Record<BimClass, string>>;
}

/** Read the product's tileset.json (parsed JSON) with the project's own 3D Tiles tree builder. */
export function readBimTileset(doc: unknown): BimTileset {
  const extras = ((doc as { asset?: { extras?: Record<string, unknown> } } | null)?.asset?.extras ?? {}) as Record<string, unknown>;
  if (extras.format !== BIM_TILE_FORMAT) fail(`tileset format ${String(extras.format)} is not ${BIM_TILE_FORMAT}`);
  let root: TileNode;
  try { root = buildTree(doc, "tileset.json"); } catch (err) { return fail(err instanceof Error ? err.message : "not a 3D Tiles tileset"); }
  const files: Partial<Record<BimClass, string>> = {};
  const visit = (n: TileNode) => {
    if (n.externalUrl) fail("a BIM product does not reference another tileset");
    if (n.contentUrl) {
      const cls = (Object.keys(BIM_CONTENT) as BimClass[]).find((c) => BIM_CONTENT[c] === n.contentUrl);
      if (!cls) fail(`unexpected content ${n.contentUrl}`);
      if (n.transform.some((v, i) => v !== root.transform[i])) fail("the files of a BIM product share one frame");
      files[cls] = n.contentUrl;
    }
    n.children.forEach(visit);
  };
  visit(root);
  if (!files.shell) fail("the tileset does not reference shell.glb");
  const m = root.transform;
  if (m.length !== 16 || m.some((v) => !Number.isFinite(v))) fail("the tileset has no usable transform");
  const origin: [number, number, number] = [0, 0, 0];
  ecefToGeodetic(m[12], m[13], m[14], origin);
  return { transform: m, origin, files, heightReference: typeof extras.height_reference === "string" ? extras.height_reference : null,
           productId: typeof extras.product_id === "string" ? extras.product_id : null };
}

// ---- the preview -----------------------------------------------------------------------------------------------------

export interface BimWire {
  elementClass: BimClass;
  /** Line segments in the frame's east / north / up metres: [e0, n0, u0, e1, n1, u1] per edge. */
  segments: Float32Array;
  edges: number;
  triangles: number;
  elements: number;
  /** Edges not drawn because the model has more than the preview draws (0 = every edge is drawn). */
  omitted: number;
}

export const MAX_PREVIEW_EDGES = 40_000;

/**
 * The edges of a mesh for a wireframe: every edge of every triangle once, WITHOUT the diagonals a tessellation adds
 * inside a flat face (an edge shared by exactly two triangles that lie in one plane). Vertices are joined by position
 * (the converter stores a vertex per element, and may repeat a corner per face).
 */
export function wireframe(mesh: BimMesh, maxEdges = MAX_PREVIEW_EDGES): BimWire {
  const p = mesh.positions, idx = mesh.indices;
  const key = new Map<string, number>();
  const canon = new Int32Array(p.length / 3);
  for (let i = 0; i < canon.length; i++) {
    const k = `${Math.round(p[i * 3] * 1000)},${Math.round(p[i * 3 + 1] * 1000)},${Math.round(p[i * 3 + 2] * 1000)}`;
    let c = key.get(k);
    if (c === undefined) { c = i; key.set(k, c); }
    canon[i] = c;
  }
  // edge -> [a, b, uses, nx, ny, nz of its first triangle, coplanar so far]
  const edges = new Map<string, { a: number; b: number; uses: number; n: [number, number, number]; flat: boolean }>();
  for (let t = 0; t < idx.length; t += 3) {
    const v = [canon[idx[t]], canon[idx[t + 1]], canon[idx[t + 2]]];
    const [a, b, c] = v;
    const ux = p[b * 3] - p[a * 3], uy = p[b * 3 + 1] - p[a * 3 + 1], uz = p[b * 3 + 2] - p[a * 3 + 2];
    const vx = p[c * 3] - p[a * 3], vy = p[c * 3 + 1] - p[a * 3 + 1], vz = p[c * 3 + 2] - p[a * 3 + 2];
    let nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx;
    const len = Math.hypot(nx, ny, nz);
    if (len === 0) continue;                                    // a degenerate triangle has no face to outline
    nx /= len; ny /= len; nz /= len;
    for (let k = 0; k < 3; k++) {
      const i = v[k], j = v[(k + 1) % 3];
      if (i === j) continue;
      const lo = Math.min(i, j), hi = Math.max(i, j), id = `${lo}:${hi}`;
      const e = edges.get(id);
      if (!e) edges.set(id, { a: lo, b: hi, uses: 1, n: [nx, ny, nz], flat: true });
      else {
        e.uses += 1;
        // the winding of a tessellated face set is the exporter's and is not verified: parallel either way is flat
        if (Math.abs(e.n[0] * nx + e.n[1] * ny + e.n[2] * nz) < 0.9999) e.flat = false;
      }
    }
  }
  const kept = [...edges.values()].filter((e) => !(e.uses === 2 && e.flat));
  const drawn = Math.min(kept.length, Math.max(0, maxEdges));
  const segments = new Float32Array(drawn * 6);
  for (let k = 0; k < drawn; k++) {
    const { a, b } = kept[k];
    // glTF (x, y, z) = (east, up, -north) -> (east, north, up)
    segments[k * 6] = p[a * 3]; segments[k * 6 + 1] = -p[a * 3 + 2]; segments[k * 6 + 2] = p[a * 3 + 1];
    segments[k * 6 + 3] = p[b * 3]; segments[k * 6 + 4] = -p[b * 3 + 2]; segments[k * 6 + 5] = p[b * 3 + 1];
  }
  return { elementClass: mesh.elementClass, segments, edges: drawn, triangles: idx.length / 3, elements: mesh.count, omitted: kept.length - drawn };
}

export interface BimPreview {
  width: number; height: number;
  /** One SVG path (`M x y L x y …`) per class that is drawn. */
  paths: { elementClass: BimClass; d: string; edges: number }[];
  /** Extent of everything loaded, metres: east-west, north-south, up. */
  extent: [number, number, number];
  /** Metres per SVG unit. */
  scale: number;
}

/**
 * An axonometric drawing of the wireframes: the model turned `azimuthDeg` about the vertical (0 = seen from the
 * south, north is into the page), tilted `elevationDeg` above the horizon, orthographic — lengths along one direction
 * keep one scale, and nothing is foreshortened by distance. The view box is fitted to ALL wires given in `fit`
 * (so hiding the interior does not rescale the shell).
 */
export function previewPaths(wires: BimWire[], opts: { azimuthDeg?: number; elevationDeg?: number; width?: number; height?: number; pad?: number; fit?: BimWire[] } = {}): BimPreview {
  const width = opts.width ?? 320, height = opts.height ?? 220, pad = opts.pad ?? 10;
  const az = ((opts.azimuthDeg ?? 30) * Math.PI) / 180, el = ((opts.elevationDeg ?? 30) * Math.PI) / 180;
  const ca = Math.cos(az), sa = Math.sin(az), se = Math.sin(el), ce = Math.cos(el);
  const project = (e: number, n: number, u: number): [number, number] => {
    const x = e * ca - n * sa, depth = e * sa + n * ca;
    return [x, -(u * ce + depth * se)];                          // SVG y grows downwards
  };
  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
  const lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity];
  for (const w of opts.fit ?? wires) {
    for (let i = 0; i < w.segments.length; i += 3) {
      const [x, y] = project(w.segments[i], w.segments[i + 1], w.segments[i + 2]);
      if (x < minX) minX = x; if (x > maxX) maxX = x; if (y < minY) minY = y; if (y > maxY) maxY = y;
      for (let k = 0; k < 3; k++) { const v = w.segments[i + k]; if (v < lo[k]) lo[k] = v; if (v > hi[k]) hi[k] = v; }
    }
  }
  if (!Number.isFinite(minX)) return { width, height, paths: [], extent: [0, 0, 0], scale: 1 };
  const spanX = Math.max(maxX - minX, 1e-6), spanY = Math.max(maxY - minY, 1e-6);
  const k = Math.min((width - 2 * pad) / spanX, (height - 2 * pad) / spanY);
  const ox = (width - spanX * k) / 2 - minX * k, oy = (height - spanY * k) / 2 - minY * k;
  const paths = wires.filter((w) => w.edges > 0).map((w) => {
    const parts: string[] = [];
    for (let i = 0; i < w.segments.length; i += 6) {
      const [x0, y0] = project(w.segments[i], w.segments[i + 1], w.segments[i + 2]);
      const [x1, y1] = project(w.segments[i + 3], w.segments[i + 4], w.segments[i + 5]);
      parts.push(`M${(x0 * k + ox).toFixed(1)} ${(y0 * k + oy).toFixed(1)}L${(x1 * k + ox).toFixed(1)} ${(y1 * k + oy).toFixed(1)}`);
    }
    return { elementClass: w.elementClass, d: parts.join(""), edges: w.edges };
  });
  return { width, height, paths, extent: [hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]], scale: 1 / k };
}
