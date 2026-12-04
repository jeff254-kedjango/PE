import { describe, expect, it } from "vitest";
import { TileFormatError, parseTile } from "./glb";
import { TILE_INFO, tileBytes } from "../../test-utils/twin3dFixtures";

describe("M6 building tile reader", () => {
  it("reads a tile written by the real builder: mesh, feature ids and one metadata row per building", () => {
    const t = parseTile(tileBytes());
    expect(t.count).toBe(TILE_INFO.count);
    expect(t.positions.length).toBe(TILE_INFO.vertices * 3);
    expect("normals" in t).toBe(false);                                            // format /3 stores none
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
    expect(t.extras).toMatchObject({ format: "pe-m6-lod1-tileset/4", county: "nairobi", identity_scope: "test" });
    // M6-E03: a surface value, a genuine 0 m and "no value" arrive as three different things
    expect(Array.from(t.columns.base_elevation_m as Float32Array)).toEqual([1600, 0, -9999]);
    expect(Array.from(t.columns.drawn_base_m as Float32Array)).toEqual([1600, 0, 1600]);
    // format /4: the geoid undulation N of each building, as written (the source elevations above stay orthometric)
    expect(Array.from(t.columns.geoid_undulation_m as Float32Array)).toEqual(TILE_INFO.undulation);
    expect(TILE_INFO.undulation.every((n) => n < -15 && n > -17)).toBe(true);
  });

  it("reads a tile of candidates only: it stores neither building_ref nor wsp_id", () => {
    const t = parseTile(tileBytes("m6-tile-candidates.glb"));
    expect(t.count).toBe(3);
    expect(t.columns.building_ref).toBeUndefined();
    expect(t.columns.wsp_id).toBeUndefined();
    expect(t.columns.candidate_id).toEqual(TILE_INFO.candidates);
    expect(t.columns.identity_kind).toEqual(["candidate", "candidate", "candidate"]);
    expect(t.extras).toMatchObject({ identity_scope: "none" });
  });

  it("refuses a tile of another format version", () => {
    const data = tileBytes();
    const bytes = new Uint8Array(data);
    const needle = new TextEncoder().encode("pe-m6-lod1-tileset/4");
    let at = -1;
    for (let i = 0; i < bytes.length - needle.length && at < 0; i++) if (needle.every((c, k) => bytes[i + k] === c)) at = i;
    expect(at).toBeGreaterThan(0);
    bytes[at + needle.length - 1] = "3".charCodeAt(0);                             // …/3: orthometric heights used as ellipsoidal
    expect(() => parseTile(data)).toThrow("tile format pe-m6-lod1-tileset/3 is not pe-m6-lod1-tileset/4");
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
