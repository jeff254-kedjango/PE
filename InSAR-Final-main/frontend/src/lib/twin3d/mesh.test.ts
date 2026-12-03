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
    expect(m.startIndices[3]).toBe(TILE_INFO.vertices);
    for (let k = 0; k < 3; k++) {
      let lon = 0, lat = 0, lo = Infinity, hi = -Infinity;
      const a = m.startIndices[k], b = m.startIndices[k + 1];
      for (let i = a; i < b; i++) { lon += m.positions[i * 3]; lat += m.positions[i * 3 + 1]; lo = Math.min(lo, m.positions[i * 3 + 2]); hi = Math.max(hi, m.positions[i * 3 + 2]); }
      if (k !== 1) {                                                              // building 1 has a courtyard: its vertex mean is not its centre
        expect(lon / (b - a)).toBeCloseTo(TILE_INFO.centres[k][0], 6);
        expect(lat / (b - a)).toBeCloseTo(TILE_INFO.centres[k][1], 6);
      }
      expect(hi).toBeCloseTo(TILE_INFO.base[k] + TILE_INFO.height[k], 2);         // roof = surface + height
      expect(lo).toBeCloseTo(TILE_INFO.base[k] - 3, 2);                           // walls reach 3 m below the surface
    }
    expect(m.bounds[0]).toBeLessThan(m.bounds[2]);
    expect(m.bounds[0]).toBeCloseTo(36.8, 3);
    expect(m.indices).toBe(tile.indices);
  });

  it("without terrain lowers each building by its own surface elevation", () => {
    const m = buildTileMesh(tile, TILE_INFO.transform, true);
    for (let k = 0; k < 3; k++) {
      let hi = -Infinity;
      for (let i = m.startIndices[k]; i < m.startIndices[k + 1]; i++) hi = Math.max(hi, m.positions[i * 3 + 2]);
      expect(hi).toBeCloseTo(TILE_INFO.height[k], 2);
    }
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
