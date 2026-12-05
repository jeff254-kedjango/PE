import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it, vi } from "vitest";
import { CELLS_PER_PIXEL, fitTerrainMesh, terrainMeshSize } from "./terrainMesh";

/** A stand-in with exactly the two internals of MapLibre's Terrain that terrainMesh.ts touches, behaving as MapLibre's
 *  does: one mesh, cached under a key that does not depend on its size, built with the size current at that moment. */
function terrain() {
  const built: number[] = [];
  const destroyed: number[] = [];
  const t = {
    meshSize: 128,
    _meshCache: {} as Record<string, { size: number; destroy: () => void }>,
    getTerrainMesh(_tileId: { overscaledZ: number }) {
      if (!this._meshCache.m__) { const size = this.meshSize; built.push(size); this._meshCache.m__ = { size, destroy: () => destroyed.push(size) }; }
      return this._meshCache.m__;
    },
    destroy() { for (const m of Object.values(this._meshCache)) m.destroy(); this._meshCache = {}; },
  };
  return { t, built, destroyed };
}
const sizeAt = (t: ReturnType<typeof terrain>["t"], z: number) => (t.getTerrainMesh({ overscaledZ: z }) as { size: number }).size;

describe("terrain mesh fitted to the elevation data", () => {
  it("gives a terrain tile two mesh cells per elevation pixel: never fewer, never more than MapLibre's own mesh", () => {
    expect(CELLS_PER_PIXEL).toBe(2);
    // elevation tiles of 256 px up to z 12: a map tile at z <= 13 spans 128 px, at 14 64 px, at 15 32 px, …
    expect([9, 12, 13, 14, 15, 16, 17, 18, 19, 22].map((z) => terrainMeshSize(z, 12))).toEqual([128, 128, 128, 128, 64, 32, 16, 8, 8, 8]);
    for (let z = 8; z <= 22; z++) {
      const pixels = 128 / 2 ** Math.max(0, z - 13), cells = terrainMeshSize(z, 12);
      expect(cells).toBeLessThanOrEqual(128);
      if (cells < 128 && cells > 8) expect(cells / pixels).toBe(2);
      expect(cells / pixels).toBeGreaterThanOrEqual(1);                            // one a pixel is the floor only above 128
    }
    // deeper elevation data keeps the full mesh for longer; larger elevation tiles need more cells
    expect([14, 15, 16, 17].map((z) => terrainMeshSize(z, 14))).toEqual([128, 128, 128, 64]);
    expect(terrainMeshSize(15, 12, 512)).toBe(128);
    expect(terrainMeshSize(16, 12, 512)).toBe(64);
  });

  it("makes MapLibre build one mesh per size and reuse it, whatever order the tiles are drawn in", () => {
    const { t, built } = terrain();
    expect(fitTerrainMesh({ terrain: t }, 12)).toBe(true);
    expect([15, 13, 15, 16, 13, 14, 16, 15].map((z) => sizeAt(t, z))).toEqual([64, 128, 64, 32, 128, 128, 32, 64]);
    expect(built).toEqual([64, 128, 32]);                                          // each size built once
    expect(fitTerrainMesh({ terrain: t }, 12)).toBe(true);                         // again: nothing wrapped twice
    expect(sizeAt(t, 15)).toBe(64);
    expect(built).toEqual([64, 128, 32]);
  });

  it("keeps a mesh MapLibre had already built at full size, and frees every size with the terrain", () => {
    const { t, built, destroyed } = terrain();
    expect(sizeAt(t, 15)).toBe(128);                                               // drawn once before the fit
    fitTerrainMesh({ terrain: t }, 12);
    expect([13, 15, 16].map((z) => sizeAt(t, z))).toEqual([128, 64, 32]);
    expect(built).toEqual([128, 64, 32]);
    t.destroy();
    expect(destroyed.sort((a, b) => a - b)).toEqual([32, 64, 128]);
  });

  it("the benchmark's probe can hold every tile at one size, and give the fit back", () => {
    const { t } = terrain();
    fitTerrainMesh({ terrain: t }, 12);
    (t as unknown as { __twinMeshOverride?: number | null }).__twinMeshOverride = 128;
    expect([13, 15, 17].map((z) => sizeAt(t, z))).toEqual([128, 128, 128]);
    (t as unknown as { __twinMeshOverride?: number | null }).__twinMeshOverride = null;
    expect([13, 15, 17].map((z) => sizeAt(t, z))).toEqual([128, 64, 16]);
  });

  it("leaves a terrain it does not recognise exactly as it is, and says so", () => {
    expect(fitTerrainMesh({}, 12)).toBe(false);
    expect(fitTerrainMesh({ terrain: null }, 12)).toBe(false);
    const other = { getTerrainMesh: vi.fn(() => "mesh") };                         // a MapLibre without those internals
    const before = other.getTerrainMesh;
    expect(fitTerrainMesh({ terrain: other }, 12)).toBe(false);
    expect(other.getTerrainMesh).toBe(before);
    const noCache = { meshSize: 128, getTerrainMesh: before };
    expect(fitTerrainMesh({ terrain: noCache }, 12)).toBe(false);
    expect(noCache.getTerrainMesh).toBe(before);
  });

  // the two internals are not API: this pins them to the MapLibre the client is locked to, so that an upgrade which
  // renames them fails here instead of silently drawing the full mesh again
  it("the pinned MapLibre's terrain has the mesh size and the mesh cache this relies on", () => {
    const src = readFileSync(resolve(__dirname, "../../../node_modules/maplibre-gl/dist/maplibre-gl-dev.js"), "utf8");
    const cls = src.slice(src.indexOf("class Terrain {"), src.indexOf("class Terrain {") + 20000);
    expect(cls).toContain("this.meshSize = 128;");
    expect(cls).toContain("this._meshCache = {};");
    expect(cls).toMatch(/getTerrainMesh\(tileId\) \{[\s\S]{0,700}if \(this\._meshCache\[key\]\) \{\s*return this\._meshCache\[key\];/);
    expect(cls).toMatch(/const meshSize = this\.meshSize;/);
    // a map tile reads the elevation tile ONE level above it (what terrainMeshSize assumes)
    expect(src).toMatch(/this\.deltaZoom = 1;\s*this\.tileSize = tileManager\._source\.tileSize \* 2 \*\* this\.deltaZoom;/);
  });
});
