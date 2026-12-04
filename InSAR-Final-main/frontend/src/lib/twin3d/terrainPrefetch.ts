/**
 * Terrain tiles asked for before the map exists (05 P-07).
 *
 * The map requests its terrain only once it is set up, and setting it up (the WebGL contexts) takes about a second
 * during which nothing is on its way; at a place with few buildings the terrain is then the last thing to arrive.
 * The tiles the map is certain to want for the first view are known from the view alone: the terrain tile under its
 * centre at the deepest level the view uses, its parent, and the same place at the terrain's coarsest level (which
 * the map always loads as the fallback under everything). Exactly those — nothing speculative, on a slow link a tile
 * that is not used is paid for by one that is — are requested when the scene is known, and handed to the map's
 * terrain protocol when it asks for them. A prefetch that fails is forgotten: the map then asks itself.
 */
import { twinFetch, twinUrl, type Scene3D } from "../twinApi";

const ahead = new Map<string, Promise<ArrayBuffer>>();

export function terrainTileUrl(terrain: Scene3D["terrain"], z: number, x: number, y: number): string {
  return twinUrl((terrain.tiles ?? "").replace("{z}", String(z)).replace("{x}", String(x)).replace("{y}", String(y)));
}

/** The web-mercator tile (x, y) containing a position at level z. */
export function tileAt(lon: number, lat: number, z: number): [number, number] {
  const n = 2 ** z, rad = (lat * Math.PI) / 180;
  const clamp = (v: number) => Math.min(n - 1, Math.max(0, Math.floor(v)));
  return [clamp(((lon + 180) / 360) * n), clamp(((1 - Math.asinh(Math.tan(rad)) / Math.PI) / 2) * n)];
}

/** The levels asked for ahead of a view at `zoom`: the deepest the view uses, its parent, and the coarsest. */
export function prefetchLevels(terrain: Scene3D["terrain"], zoom: number): number[] {
  const min = terrain.min_zoom ?? 8, max = terrain.max_zoom ?? 12;
  const top = Math.max(min, Math.min(max, Math.floor(zoom)));
  return [...new Set([top, top - 1, min].filter((z) => z >= min))];
}

/** Ask for the first view's certain terrain tiles; returns the addresses asked for (none when the centre is outside
 *  the terrain's coverage, or there is no terrain). */
export function prefetchTerrain(terrain: Scene3D["terrain"], center: readonly [number, number], zoom: number): string[] {
  if (!terrain.available || !terrain.tiles) return [];
  const inside = Object.values(terrain.counties ?? {}).some((c) => c.extent[0] <= center[0] && center[0] <= c.extent[2] && c.extent[1] <= center[1] && center[1] <= c.extent[3]);
  if (!inside) return [];
  const urls: string[] = [];
  for (const z of prefetchLevels(terrain, zoom)) {
    const [x, y] = tileAt(center[0], center[1], z);
    const url = terrainTileUrl(terrain, z, x, y);
    urls.push(url);
    if (ahead.has(url)) continue;
    const p = twinFetch(url).then((r) => r.arrayBuffer());
    p.catch(() => { if (ahead.get(url) === p) ahead.delete(url); });        // forgotten: the map asks itself
    ahead.set(url, p);
  }
  return urls;
}

/** The prefetched tile of that address, once: null when it was not prefetched (or was already taken, or failed). */
export function takePrefetched(url: string): Promise<ArrayBuffer> | null {
  const p = ahead.get(url) ?? null;
  if (p) ahead.delete(url);
  return p;
}

export function clearPrefetched(): void { ahead.clear(); }
