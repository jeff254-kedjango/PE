import { describe, expect, it } from "vitest";
import { TileFormatError, parseTile } from "./glb";
import { TILE_ACCEPT, WIRE_MEDIA, decodeWire, tileOf } from "./wire";
import { TILE_INFO, tileBytes } from "../../test-utils/twin3dFixtures";

const bytes = (b: ArrayBuffer) => Array.from(new Uint8Array(b));
const response = (type: string | null, body: ArrayBuffer) => ({ headers: { get: (n: string) => (n.toLowerCase() === "content-type" ? type : null) }, arrayBuffer: async () => body });

describe("wire form of a building tile", () => {
  // a cross-language contract: the fixtures were written by the real encoder (dev/m6/make-frontend-tile-fixture.py)
  it.each([["m6-tile.delta1", "m6-tile.glb"], ["m6-tile-candidates.delta1", "m6-tile-candidates.glb"]] as const)(
    "decodes %s to the tile beside it, byte for byte", (packed, plain) => {
      const sent = tileBytes(packed);
      expect(sent.byteLength).toBe(tileBytes(plain).byteLength);
      expect(bytes(sent)).not.toEqual(bytes(tileBytes(plain)));                    // it really was rearranged
      const back = decodeWire(sent);
      expect(back).toBe(sent);                                                     // in place: no second copy of a tile
      expect(bytes(back)).toEqual(bytes(tileBytes(plain)));
      expect(parseTile(back).count).toBe(TILE_INFO.count);
    });

  it("is asked for beside the GLB itself, and a response is decoded only when the API says it sent the wire form", async () => {
    expect(TILE_ACCEPT).toBe("model/vnd.pe-m6-glb-delta1, model/gltf-binary;q=0.9");
    const plain = bytes(tileBytes());
    expect(bytes(await tileOf(response(WIRE_MEDIA, tileBytes("m6-tile.delta1"))))).toEqual(plain);
    expect(bytes(await tileOf(response("Model/VND.pe-m6-glb-delta1; charset=binary", tileBytes("m6-tile.delta1"))))).toEqual(plain);
    expect(bytes(await tileOf(response("model/gltf-binary", tileBytes())))).toEqual(plain);          // untouched
    expect(bytes(await tileOf(response(null, tileBytes())))).toEqual(plain);
  });

  it("refuses what is not a tile rather than rearranging bytes it does not understand", () => {
    expect(() => decodeWire(new ArrayBuffer(8))).toThrow(TileFormatError);
    const notGlb = tileBytes("m6-tile.delta1");
    new Uint8Array(notGlb)[0] = 0;
    expect(() => decodeWire(notGlb)).toThrow(/glTF/);
    const truncated = tileBytes("m6-tile.delta1").slice(0, 400);
    expect(() => decodeWire(truncated)).toThrow(TileFormatError);
    // 16-bit indices are not what the builder writes: the JSON chunk is patched in place (same length)
    const other = tileBytes("m6-tile.delta1");
    const head = new Uint8Array(other, 20, new DataView(other).getUint32(12, true));
    const text = new TextDecoder().decode(head);
    expect(text.split('"componentType":5125').length).toBe(2);
    head.set(new TextEncoder().encode(text.replace('"componentType":5125', '"componentType":5123')));
    expect(() => decodeWire(other)).toThrow(/plain 32-bit/);
  });

  it("carries differences modulo 2^32 (bit patterns of opposite sign) and a y stride of two", () => {
    // a hand-made wire block checked against the definition: v = running sum of zig-zag decoded differences
    const glb = tileBytes();
    const view = new DataView(glb);
    const jsonLength = view.getUint32(12, true);
    const doc = JSON.parse(new TextDecoder().decode(new Uint8Array(glb, 20, jsonLength)));
    const prim = doc.meshes[0].primitives[0];
    const at = (accessor: number) => 20 + jsonLength + 8 + (doc.bufferViews[doc.accessors[accessor].bufferView].byteOffset ?? 0);
    const n = doc.accessors[prim.attributes.POSITION].count as number;
    const want = new Uint32Array(glb.slice(at(prim.attributes.POSITION), at(prim.attributes.POSITION) + n * 12));
    want[0] = 0x80000000; want[3] = 0x00000001; want[1] = 0xffffffff; want[7] = 0x00000000;       // wraps both ways
    const zig = (d: number) => ((d << 1) ^ (d >> 31)) >>> 0;
    const packed = new Uint8Array(n * 12);
    const strides = [1, 2, 1];
    for (let c = 0; c < 3; c++) for (let i = 0; i < n; i++) {
      const z = zig(((want[i * 3 + c] - (i >= strides[c] ? want[(i - strides[c]) * 3 + c] : 0)) | 0));
      for (let k = 0; k < 4; k++) packed[k * n * 3 + c * n + i] = (z >>> (8 * k)) & 255;
    }
    const sent = tileBytes("m6-tile.delta1");
    new Uint8Array(sent, at(prim.attributes.POSITION), n * 12).set(packed);
    const got = new Uint32Array(decodeWire(sent).slice(at(prim.attributes.POSITION), at(prim.attributes.POSITION) + n * 12));
    expect(Array.from(got)).toEqual(Array.from(want));
  });
});
