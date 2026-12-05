/**
 * The wire form of a building tile, decoded (05 P-07).
 *
 * The twin API sends a tile to a client that asks for it as the SAME bytes rearranged so that gzip finds what repeats
 * (PE/twin/tiles3d/wire.py: the three mesh arrays stored as zig-zag coded differences between neighbouring values,
 * byte plane by byte plane) — about 40 % less to transfer over the LC link. Decoding is exact: what comes out is the
 * GLB the tile output holds, byte for byte, and is read by glb.ts as before. Nothing else of the file is touched.
 *
 *   indices, feature ids   v[i] = v[i-1] + d[i]
 *   positions              per component, x and z against the previous vertex, y (up) against the vertex two before
 */
import { TileFormatError } from "./glb";

/** What the client names in Accept, and the Content-Type of a tile sent in its wire form. */
export const WIRE_MEDIA = "model/vnd.pe-m6-glb-delta1";
/** Accept of a tile request: the wire form, else the GLB itself. */
export const TILE_ACCEPT = `${WIRE_MEDIA}, model/gltf-binary;q=0.9`;

const GLTF_MAGIC = 0x46546c67, JSON_CHUNK = 0x4e4f534a, BIN_CHUNK = 0x004e4942;
const POSITION_STRIDES = [1, 2, 1] as const;

function fail(message: string): never { throw new TileFormatError(message); }

/** Byte ranges [start, end) of the POSITION, _FEATURE_ID_0 and index arrays in the file. */
function spans(data: ArrayBuffer): [number, number][] {
  if (data.byteLength < 28) fail("not a GLB file");
  const view = new DataView(data);
  if (view.getUint32(0, true) !== GLTF_MAGIC || view.getUint32(4, true) !== 2 || view.getUint32(8, true) !== data.byteLength) fail("not a glTF 2.0 binary");
  const jsonLength = view.getUint32(12, true);
  if (view.getUint32(16, true) !== JSON_CHUNK || 20 + jsonLength + 8 > data.byteLength) fail("bad JSON chunk");
  if (view.getUint32(20 + jsonLength + 4, true) !== BIN_CHUNK) fail("bad BIN chunk");
  const binStart = 20 + jsonLength + 8;
  try {
    const doc = JSON.parse(new TextDecoder().decode(new Uint8Array(data, 20, jsonLength)));
    if (doc.meshes.length !== 1 || doc.meshes[0].primitives.length !== 1) fail("expects one triangle primitive");
    const prim = doc.meshes[0].primitives[0];
    const out: [number, number][] = [];
    for (const [accessor, component, per] of [[prim.attributes.POSITION, 5126, 3], [prim.attributes._FEATURE_ID_0, 5126, 1], [prim.indices, 5125, 1]] as const) {
      const a = doc.accessors[accessor] as { bufferView: number; componentType: number; count: number; byteOffset?: number };
      const v = doc.bufferViews[a.bufferView] as { byteOffset?: number; byteLength: number; byteStride?: number };
      if (a.componentType !== component || a.byteOffset || v.byteStride || v.byteLength !== a.count * per * 4) fail("a mesh array is not a plain 32-bit array");
      const start = binStart + (v.byteOffset ?? 0);
      if (start % 4 !== 0 || start + v.byteLength > data.byteLength) fail("a mesh array is misplaced");
      out.push([start, start + v.byteLength]);
    }
    const sorted = [...out].sort((p, q) => p[0] - q[0]);
    if (sorted.some((s, i) => i > 0 && sorted[i - 1][1] > s[0])) fail("mesh arrays overlap");
    return out;
  } catch (err) {
    if (err instanceof TileFormatError) throw err;
    return fail("malformed tile content");
  }
}

/** `n` values of `stride`-spaced running sums, read from four byte planes at `src` and written to `out[at + i * step]`. */
function undo(src: Uint8Array, plane: number, first: number, n: number, out: Uint32Array, at: number, step: number, stride: number): void {
  const b0 = first, b1 = plane + first, b2 = 2 * plane + first, b3 = 3 * plane + first;
  for (let i = 0; i < n; i++) {
    const z = (src[b0 + i] | (src[b1 + i] << 8) | (src[b2 + i] << 16) | (src[b3 + i] << 24)) >>> 0;
    const d = (z >>> 1) ^ -(z & 1);                                        // zig-zag undone (32-bit)
    out[at + i * step] = i >= stride ? out[at + (i - stride) * step] + d : d;   // modulo 2^32: a Uint32Array wraps
  }
}

/** The GLB a wire form was made from. Decoded IN PLACE: the returned buffer is `data`. */
export function decodeWire(data: ArrayBuffer): ArrayBuffer {
  const [pos, fid, idx] = spans(data);
  const vertices = (pos[1] - pos[0]) / 12;
  const packed = new Uint8Array(data.slice(pos[0], pos[1]));
  const positions = new Uint32Array(data, pos[0], vertices * 3);
  for (let c = 0; c < 3; c++) undo(packed, vertices * 3, c * vertices, vertices, positions, c, 3, POSITION_STRIDES[c]);
  for (const [a, b] of [fid, idx]) {
    const n = (b - a) / 4;
    undo(new Uint8Array(data.slice(a, b)), n, 0, n, new Uint32Array(data, a, n), 0, 1, 1);
  }
  return data;
}

/** The tile of a response: decoded when the API sent its wire form, as it is otherwise. */
export async function tileOf(res: { headers: { get(name: string): string | null }; arrayBuffer(): Promise<ArrayBuffer> }): Promise<ArrayBuffer> {
  const body = await res.arrayBuffer();
  return (res.headers.get("content-type") ?? "").toLowerCase().startsWith(WIRE_MEDIA) ? decodeWire(body) : body;
}
