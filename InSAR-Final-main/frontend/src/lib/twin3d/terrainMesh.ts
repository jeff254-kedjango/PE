/**
 * The terrain mesh, fitted to the terrain data (05 P-08).
 *
 * MapLibre draws every terrain tile with one regular mesh of 128 × 128 cells, whatever the tile's zoom — and draws it
 * three times a frame while the camera moves (colour, depth, coordinates). The elevation behind it is the GLO-30
 * surface model in tiles of 256 pixels up to the terrain's deepest level (z 12: ~38 m a pixel). A terrain tile of
 * the map at zoom z takes its heights from the elevation tile one level above it, at most the deepest:
 *
 *     z <= deepest + 1     128 elevation pixels across the tile: the 128-cell mesh is one cell a pixel
 *     z  = deepest + 2      64 pixels: 128 cells are two a pixel
 *     z  = deepest + 3      32 pixels: four a pixel (the first view of the 3D model, zoom 15.6: z 15)
 *     z  = deepest + 4      16 pixels: eight a pixel, …
 *
 * so from deepest + 3 on, most of the mesh's vertices sample values interpolated between the same two pixels — they
 * add triangles (measured: the frame cost of the scene is the terrain mesh, not the buildings; 14 §12.3) and no
 * relief. The mesh is therefore given TWO cells per elevation pixel, never fewer (and never more than MapLibre's
 * 128): a vertex on every pixel centre and every pixel edge, which is where the interpolated surface has its knots.
 * Against the 128-cell mesh that changes the drawn surface by 0.01 – 0.09 m at the 95th percentile and 0.4 – 1.3 m at
 * the single worst point of five real elevation tiles (dense cores, an escarpment, rural) — within the surface
 * model's own accuracy. ONE cell a pixel was measured as well and is NOT used: it smooths the surface by about 1 m at
 * the 95th percentile and up to 8.7 m at a point. No elevation data is changed; buildings do not move.
 *
 * MapLibre has no setting for the mesh: `Terrain.meshSize` and its mesh cache are internals of the pinned version
 * (5.24). This file touches exactly those two fields, checks that they are what it expects, and otherwise leaves
 * the terrain as MapLibre made it — a newer MapLibre without them draws the full mesh, as before.
 */

/** Mesh cells per elevation pixel: the lowest density that keeps a vertex on every knot of the interpolated surface. */
export const CELLS_PER_PIXEL = 2;
const FULL_MESH = 128;
const MIN_MESH = 8;

/** Cells across a terrain tile at `tileZoom` for elevation tiles of `demTileSize` pixels up to level `demMaxZoom`. */
export function terrainMeshSize(tileZoom: number, demMaxZoom: number, demTileSize = 256, full = FULL_MESH): number {
  // the map's terrain tile is twice the elevation tile's size: it reads the elevation tile one level above itself
  const pixelsAcross = (demTileSize / 2) / 2 ** Math.max(0, tileZoom - 1 - demMaxZoom);
  const cells = 2 ** Math.ceil(Math.log2(pixelsAcross * CELLS_PER_PIXEL));
  return Math.max(MIN_MESH, Math.min(full, cells));
}

interface TerrainInternals {
  meshSize: number;
  _meshCache: Record<string, unknown>;
  getTerrainMesh: (tileId: { overscaledZ: number }) => unknown;
  destroy?: () => void;
  __twinFitted?: boolean;
  __twinMeshOverride?: number | null;
}

/**
 * Make the map's terrain draw each tile with the mesh fitted to its zoom. Returns whether the terrain is fitted
 * (false: there is no terrain, or this MapLibre's terrain is not the one this was written for — nothing was changed).
 * Safe to call again (a terrain object is fitted once; a new one — `setTerrain` — is fitted when it is seen).
 */
export function fitTerrainMesh(map: { terrain?: unknown }, demMaxZoom: number, demTileSize = 256): boolean {
  const terrain = map.terrain as TerrainInternals | null | undefined;
  if (!terrain) return false;
  if (terrain.__twinFitted) return true;
  if (typeof terrain.meshSize !== "number" || typeof terrain.getTerrainMesh !== "function" || !terrain._meshCache || typeof terrain._meshCache !== "object") return false;
  const full = terrain.meshSize;
  const build = terrain.getTerrainMesh.bind(terrain);
  // MapLibre keeps ONE mesh (its cache is keyed by the tile's place on the globe, not by size): a cache per size,
  // swapped in before MapLibre looks into it
  const caches = new Map<number, Record<string, unknown>>([[full, terrain._meshCache]]);
  terrain.getTerrainMesh = (tileId) => {
    // (`__twinMeshOverride`: one size for every tile — set by the benchmark's frame-cost probe only, to measure what
    // a mesh size costs; nothing in the client sets it)
    const size = terrain.__twinMeshOverride ?? terrainMeshSize(tileId.overscaledZ, demMaxZoom, demTileSize, full);
    if (size !== terrain.meshSize) {
      let cache = caches.get(size);
      if (!cache) { cache = {}; caches.set(size, cache); }
      terrain.meshSize = size;
      terrain._meshCache = cache;
    }
    return build(tileId);
  };
  // MapLibre frees the cache it holds when the terrain goes; the others are freed with it
  const destroy = terrain.destroy?.bind(terrain);
  if (destroy) {
    terrain.destroy = () => {
      for (const cache of caches.values()) {
        if (cache === terrain._meshCache) continue;
        for (const mesh of Object.values(cache)) (mesh as { destroy?: () => void } | null)?.destroy?.();
      }
      caches.clear();
      destroy();
    };
  }
  terrain.__twinFitted = true;
  return true;
}
