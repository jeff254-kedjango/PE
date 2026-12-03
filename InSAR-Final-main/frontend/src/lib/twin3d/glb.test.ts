import { describe, expect, it } from "vitest";
import { TileFormatError, parseTile } from "./glb";
import { TILE_INFO, tileBytes } from "../../test-utils/twin3dFixtures";

describe("M6 building tile reader", () => {
  it("reads a tile written by the real builder: mesh, feature ids and one metadata row per building", () => {
    const t = parseTile(tileBytes());
    expect(t.count).toBe(TILE_INFO.count);
    expect(t.positions.length).toBe(TILE_INFO.vertices * 3);
    expect(t.normals.length).toBe(t.positions.length);
    expect(t.featureIds.length).toBe(TILE_INFO.vertices);
    expect(t.indices.length).toBe(TILE_INFO.triangles * 3);
    expect(Math.max(...t.indices)).toBeLessThan(TILE_INFO.vertices);
    expect([...new Set(t.featureIds)]).toEqual([0, 1, 2]);
    expect(t.columns.building_ref).toEqual([TILE_INFO.wsp_id, TILE_INFO.candidates[1], TILE_INFO.candidates[2]]);
    expect(t.columns.identity_kind).toEqual(["wsp_id", "candidate", "candidate"]);
    expect(t.columns.wsp_id).toEqual([TILE_INFO.wsp_id, "", ""]);
    expect(t.columns.candidate_id).toEqual(TILE_INFO.candidates);
    expect(t.columns.height_kind).toEqual(["nominal_height_unknown", "source_reported", "nominal_height_unknown"]);
    expect(Array.from(t.columns.height_m as Float32Array)).toEqual([3, 12, 3]);
    expect(Array.from(t.columns.levels as Int16Array)).toEqual([-1, 4, -1]);
    expect(Array.from(t.columns.n_sources as Uint8Array)).toEqual([3, 1, 1]);
    expect(t.extras).toMatchObject({ format: "pe-m6-lod1-tileset/1", county: "nairobi", identity_scope: "test" });
  });

  it("refuses damaged or foreign content instead of drawing it", () => {
    const good = tileBytes();
    const cases: [string, ArrayBuffer][] = [
      ["truncated", good.slice(0, good.byteLength / 2)],
      ["zero-filled", new ArrayBuffer(good.byteLength)],
      ["empty", new ArrayBuffer(0)],
      ["not a glb", new TextEncoder().encode("<!doctype html><html>503</html>").buffer as ArrayBuffer],
    ];
    for (const [name, data] of cases) expect(() => parseTile(data), name).toThrow(TileFormatError);
    const bad = good.slice(0);
    new Uint8Array(bad).fill(0x7b, 20, 28);                                       // break the JSON chunk
    expect(() => parseTile(bad)).toThrow(TileFormatError);
  });
});
