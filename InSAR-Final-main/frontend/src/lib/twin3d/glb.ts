/**
 * Reader of one M6 building tile: a binary glTF 2.0 file with a single triangle primitive, per-vertex feature ids
 * (EXT_mesh_features) and one metadata row per building (EXT_structural_metadata property table) — the format
 * `pe-m6-lod1-tileset/1` written by PE/twin/tiles3d. It reads exactly that; anything else is a TileFormatError and
 * is shown as a failed tile, never drawn half-understood.
 */
export class TileFormatError extends Error {
  constructor(message: string) { super(message); this.name = "TileFormatError"; }
}

export type Column = string[] | Float32Array | Int16Array | Uint8Array | Uint16Array | Int32Array | Uint32Array | Float64Array | Int8Array;

export interface ParsedTile {
  positions: Float32Array;       // x east, y up, z -north (glTF axes), metres in the tile frame
  normals: Float32Array;
  featureIds: Float32Array;
  indices: Uint32Array;
  count: number;                 // buildings in the tile
  columns: Record<string, Column>;
  extras: Record<string, unknown>;
}

export const TILE_FORMAT = "pe-m6-lod1-tileset/2";
const GLTF_MAGIC = 0x46546c67, JSON_CHUNK = 0x4e4f534a, BIN_CHUNK = 0x004e4942;
const META: Record<string, (b: ArrayBuffer) => Column> = {
  UINT8: (b) => new Uint8Array(b), INT8: (b) => new Int8Array(b), INT16: (b) => new Int16Array(b),
  UINT16: (b) => new Uint16Array(b), INT32: (b) => new Int32Array(b), UINT32: (b) => new Uint32Array(b),
  FLOAT32: (b) => new Float32Array(b), FLOAT64: (b) => new Float64Array(b),
};

function fail(message: string): never { throw new TileFormatError(message); }

export function parseTile(data: ArrayBuffer): ParsedTile {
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
  const binLength = view.getUint32(20 + jsonLength, true);
  if (binStart + binLength !== data.byteLength) fail("the chunks do not span the file");
  try {
    const views = doc.bufferViews as { byteOffset?: number; byteLength: number }[];
    // a copy per bufferView: typed arrays need aligned starts and the tile's own buffer is then free to go
    const raw = (i: number): ArrayBuffer => {
      const v = views[i];
      const start = binStart + (v.byteOffset ?? 0);
      if (start + v.byteLength > data.byteLength) fail("a bufferView runs past the file");
      return data.slice(start, start + v.byteLength);
    };
    const accessor = (i: number) => doc.accessors[i] as { bufferView: number; componentType: number; count: number; type: string };
    const prim = doc.meshes[0].primitives[0];
    if (doc.meshes.length !== 1 || doc.meshes[0].primitives.length !== 1 || (prim.mode ?? 4) !== 4) fail("expects one triangle primitive");
    const pa = accessor(prim.attributes.POSITION), na = accessor(prim.attributes.NORMAL);
    const fa = accessor(prim.attributes._FEATURE_ID_0), ia = accessor(prim.indices);
    if (pa.componentType !== 5126 || na.componentType !== 5126 || fa.componentType !== 5126 || ia.componentType !== 5125) fail("unexpected component types");
    const positions = new Float32Array(raw(pa.bufferView)), normals = new Float32Array(raw(na.bufferView));
    const featureIds = new Float32Array(raw(fa.bufferView)), indices = new Uint32Array(raw(ia.bufferView));
    if (positions.length !== pa.count * 3 || normals.length !== positions.length || featureIds.length !== pa.count || indices.length !== ia.count || indices.length % 3 !== 0) {
      fail("mesh arrays disagree with their accessors");
    }
    const meta = doc.extensions.EXT_structural_metadata;
    const table = meta.propertyTables[0];
    const fid = prim.extensions.EXT_mesh_features.featureIds[0];
    if (meta.propertyTables.length !== 1 || fid.propertyTable !== 0 || fid.featureCount !== table.count) fail("expects one property table bound to the feature ids");
    const count = table.count as number;
    const spec = meta.schema.classes[table.class].properties as Record<string, { type: string; componentType?: string; required?: boolean }>;
    const columns: Record<string, Column> = {};
    const decoder = new TextDecoder();
    for (const [name, p] of Object.entries(table.properties as Record<string, { values: number; stringOffsets?: number }>)) {
      const s = spec[name];
      if (s.type === "STRING") {
        const offsets = new Uint32Array(raw(p.stringOffsets as number));
        const bytes = new Uint8Array(raw(p.values));
        if (offsets.length !== count + 1 || offsets[count] !== bytes.length) fail(`property ${name}: bad string offsets`);
        const out = new Array<string>(count);
        for (let k = 0; k < count; k++) out[k] = decoder.decode(bytes.subarray(offsets[k], offsets[k + 1]));
        columns[name] = out;
      } else {
        const make = META[s.componentType ?? ""];
        if (!make) fail(`property ${name}: unsupported component type`);
        const col = make(raw(p.values));
        if (col.length !== count) fail(`property ${name}: wrong number of values`);
        columns[name] = col;
      }
    }
    for (const [name, s] of Object.entries(spec)) if (s.required && !(name in columns)) fail(`required property ${name} is absent`);
    const extras = (doc.asset?.extras ?? {}) as Record<string, unknown>;
    // another format version carries other metadata (/1 wrote an unknown surface elevation as 0): not read as this one
    if (extras.format !== TILE_FORMAT) fail(`tile format ${String(extras.format)} is not ${TILE_FORMAT}`);
    return { positions, normals, featureIds, indices, count, columns, extras };
  } catch (err) {
    if (err instanceof TileFormatError) throw err;
    return fail("malformed tile content");
  }
}
