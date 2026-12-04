import { describe, expect, it } from "vitest";
import { TileFormatError, parseTile } from "./glb";
import { buildTileMesh, colourTile } from "./mesh";
import { TILE_INFO, tileBytes } from "../../test-utils/twin3dFixtures";

describe("tile mesh for the map", () => {
  const tile = parseTile(tileBytes());

  it("places every building at its longitude, latitude and height through the tile transform", () => {
    const m = buildTileMesh(tile, TILE_INFO.transform);
    expect(m.count).toBe(3);
    expect(Array.from(m.startIndices)).toHaveLength(4);
    expect(m.startIndices[0]).toBe(0);
    // a stored vertex is drawn once per differently lit face it belongs to (a flat-shaded prism)
    expect(m.startIndices[3]).toBe(m.shade.length);
    expect(m.positions.length).toBe(m.shade.length * 3);
    expect(m.shade.length).toBeGreaterThan(TILE_INFO.vertices);
    for (let k = 0; k < 3; k++) {
      let w = Infinity, e = -Infinity, s = Infinity, n = -Infinity, lo = Infinity, hi = -Infinity;
      const a = m.startIndices[k], b = m.startIndices[k + 1];
      for (let i = a; i < b; i++) {
        w = Math.min(w, m.positions[i * 3]); e = Math.max(e, m.positions[i * 3]); s = Math.min(s, m.positions[i * 3 + 1]); n = Math.max(n, m.positions[i * 3 + 1]);
        lo = Math.min(lo, m.positions[i * 3 + 2]); hi = Math.max(hi, m.positions[i * 3 + 2]);
      }
      expect((w + e) / 2).toBeCloseTo(TILE_INFO.centres[k][0], 6);                // the footprint's box is centred where the builder put it
      expect((s + n) / 2).toBeCloseTo(TILE_INFO.centres[k][1], 6);
      // format /4: heights are ellipsoidal — the roof at drawn base + N + height, each once; walls 3 m below the base
      expect(hi).toBeCloseTo(TILE_INFO.drawn[k] + TILE_INFO.undulation[k] + TILE_INFO.height[k], 2);
      expect(lo).toBeCloseTo(TILE_INFO.drawn[k] + TILE_INFO.undulation[k] - 3, 2);
    }
    expect(m.bounds[0]).toBeLessThan(m.bounds[2]);
    expect(m.bounds[0]).toBeCloseTo(36.8, 3);
    // the same triangles, each inside its own building's vertex range
    expect(m.indices.length).toBe(tile.indices.length);
    for (let t = 0; t < m.indices.length; t++) {
      const k = tile.featureIds[tile.indices[t]];
      expect(m.indices[t]).toBeGreaterThanOrEqual(m.startIndices[k]);
      expect(m.indices[t]).toBeLessThan(m.startIndices[k + 1]);
    }
  });

  const span = (m: ReturnType<typeof buildTileMesh>, k: number) => {
    let lo = Infinity, hi = -Infinity;
    for (let i = m.startIndices[k]; i < m.startIndices[k + 1]; i++) { lo = Math.min(lo, m.positions[i * 3 + 2]); hi = Math.max(hi, m.positions[i * 3 + 2]); }
    return [lo, hi];
  };

  // M6-E04, terrain present: heights are absolute (ellipsoidal, h = H + N) and the base is in them exactly once
  it("with terrain keeps each building at the level it was drawn from: a surface value, a genuine 0 m, a fallback", () => {
    const m = buildTileMesh(tile, TILE_INFO.transform);
    expect(TILE_INFO.base).toEqual([1600, 0, null]);                              // known, a real zero, unknown
    const at = (k: number, v: number) => +(v + TILE_INFO.undulation[k]).toFixed(2);
    expect(span(m, 0).map((v) => +v.toFixed(2))).toEqual([at(0, 1597), at(0, 1603)]);
    expect(span(m, 1).map((v) => +v.toFixed(2))).toEqual([at(1, -3), at(1, 12)]);   // 0 m is an elevation like any other
    expect(span(m, 2).map((v) => +v.toFixed(2))).toEqual([at(2, 1597), at(2, 1603)]); // unknown: at the fallback level
    // the separation is applied once: not zero times (orthometric used as ellipsoidal), not twice
    expect(span(m, 0)[1]).toBeLessThan(1603 - 15);
    expect(span(m, 0)[1]).toBeGreaterThan(1603 - 17);
  });

  // M6-E04, terrain absent: every prism rises from the drawing plane; the base is removed exactly once
  it("without terrain stands every building on the drawing plane, whatever is known about its elevation", () => {
    const m = buildTileMesh(tile, TILE_INFO.transform, true);
    for (let k = 0; k < 3; k++) {
      const [lo, hi] = span(m, k);
      expect(lo).toBeCloseTo(-3, 2);                                              // the skirt, below the plane
      expect(hi).toBeCloseTo(TILE_INFO.height[k], 2);                             // not height + base, not ± N
    }
    // the tile's own statement of what is known is untouched by how it is drawn
    expect(Array.from(tile.columns.base_elevation_m as Float32Array)).toEqual([1600, 0, TILE_INFO.no_data]);
  });

  it("refuses to flatten a tile that does not say where its buildings are drawn from", () => {
    const { drawn_base_m: _gone, ...columns } = tile.columns;
    expect(() => buildTileMesh({ ...tile, columns }, TILE_INFO.transform, true)).toThrow(TileFormatError);
    expect(() => buildTileMesh({ ...tile, columns }, TILE_INFO.transform)).not.toThrow();   // absolute heights need no base
    const { geoid_undulation_m: _n, ...noGeoid } = tile.columns;                  // … nor without N (format /4)
    expect(() => buildTileMesh({ ...tile, columns: noGeoid }, TILE_INFO.transform, true)).toThrow(TileFormatError);
  });

  // format /3 stores no normals: light comes from each face's winding
  it("lights each face from its own winding: a roof is one brightness, walls differ by the way they face", () => {
    const m = buildTileMesh(tile, TILE_INFO.transform);
    const roofShade = new Set<number>(), wallShade = new Set<number>();
    for (let t = 0; t < m.indices.length; t += 3) {
      const v = [m.indices[t], m.indices[t + 1], m.indices[t + 2]];
      if (v[0] >= m.startIndices[1]) continue;                                    // building 0: a square, 3 m, on 1600 m
      const s = new Set(v.map((i) => m.shade[i]));
      expect(s.size).toBe(1);                                                     // flat: one light value per face
      const z = v.map((i) => m.positions[i * 3 + 2]);
      (Math.min(...z) > 1600 + TILE_INFO.undulation[0] + 2.9 ? roofShade : wallShade).add([...s][0]);
    }
    expect(roofShade.size).toBe(1);
    expect(wallShade.size).toBe(3);                                               // lit from the north-west: the south and east walls are both unlit
    expect([...roofShade][0]).toBeGreaterThan(Math.max(...wallShade));           // light comes from above
    expect(Math.min(...wallShade)).toBe(128);                                     // a wall facing away: ambient only
  });

  it("refuses a tile whose triangles wind the other way round less silently than drawing them dark", () => {
    // the reader does not repair geometry: a reversed tile draws its roof unlit — the builder's validator is what
    // refuses such a tile (PE/twin/tests); here the contract is only that the light follows the winding
    const reversed = { ...tile, indices: Uint32Array.from(tile.indices) };
    for (let t = 0; t < reversed.indices.length; t += 3) { const a = reversed.indices[t]; reversed.indices[t] = reversed.indices[t + 1]; reversed.indices[t + 1] = a; }
    const m = buildTileMesh(tile, TILE_INFO.transform), r = buildTileMesh(reversed, TILE_INFO.transform);
    expect(Math.max(...r.shade)).toBeLessThan(Math.max(...m.shade));
  });

  it("refuses a tile whose vertices are not grouped by building", () => {
    const shuffled = { ...tile, featureIds: Float32Array.from(tile.featureIds) };
    shuffled.featureIds[0] = 2;
    expect(() => buildTileMesh(shuffled, TILE_INFO.transform)).toThrow(TileFormatError);
    const short = { ...tile, count: 4 };
    expect(() => buildTileMesh(short, TILE_INFO.transform)).toThrow(TileFormatError);
  });

  it("colours a building's own vertices and nothing else", () => {
    const m = buildTileMesh(tile, TILE_INFO.transform);
    const c = colourTile(m, (k) => (k === 1 ? [255, 0, 0] : [0, 0, 255]));
    for (let k = 0; k < 3; k++) {
      for (let i = m.startIndices[k]; i < m.startIndices[k + 1]; i++) {
        expect(c[i * 4 + 3]).toBe(255);
        if (k === 1) { expect(c[i * 4]).toBeGreaterThan(100); expect(c[i * 4 + 2]).toBe(0); }
        else { expect(c[i * 4]).toBe(0); expect(c[i * 4 + 2]).toBeGreaterThan(100); }
      }
    }
    // roofs are lit more than the walls facing away from the light
    const shades = new Set(Array.from(m.shade));
    expect(shades.size).toBeGreaterThan(2);
    expect(Math.max(...m.shade)).toBeGreaterThan(Math.min(...m.shade));
  });
});
