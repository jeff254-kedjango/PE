import { afterEach, describe, expect, it, vi } from "vitest";
import { clearPrefetched, prefetchLevels, prefetchTerrain, takePrefetched, terrainTileUrl, tileAt } from "./terrainPrefetch";
import { scene } from "../../test-utils/twin3dFixtures";

const NAIROBI: [number, number] = [36.8219, -1.2864];
const terrain = () => ({ ...scene().terrain, min_zoom: 8, max_zoom: 12, counties: { nairobi: { extent: [36.6, -1.5, 37.2, -1.1] } } }) as ReturnType<typeof scene>["terrain"];
const answer = (body = "png") => new Response(new TextEncoder().encode(body), { status: 200 });

describe("terrain tiles asked for before the map exists", () => {
  afterEach(() => { clearPrefetched(); vi.unstubAllGlobals(); });

  it("finds the web-mercator tile under a position", () => {
    // the tiles MapLibre itself requested for this view in the measured timeline (dev/bench/results/twin/m6)
    expect(tileAt(...NAIROBI, 12)).toEqual([2466, 2062]);
    expect(tileAt(...NAIROBI, 11)).toEqual([1233, 1031]);
    expect(tileAt(...NAIROBI, 8)).toEqual([154, 128]);
    expect(tileAt(-180, 85.06, 3)).toEqual([0, 0]);
    expect(tileAt(180, -85.06, 3)).toEqual([7, 7]);                               // clamped to the grid
  });

  it("asks for the deepest level the view uses, its parent and the coarsest level — and nothing else", () => {
    expect(prefetchLevels(terrain(), 15.6)).toEqual([12, 11, 8]);
    expect(prefetchLevels(terrain(), 11.9)).toEqual([11, 10, 8]);
    expect(prefetchLevels(terrain(), 9.2)).toEqual([9, 8]);
    expect(prefetchLevels(terrain(), 3)).toEqual([8]);
  });

  it("requests those tiles once, with the session, and hands each to the map exactly once", async () => {
    const fetched: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string) => { fetched.push(String(url)); return answer(String(url)); }));
    const urls = prefetchTerrain(terrain(), NAIROBI, 15.6);
    expect(urls).toEqual([[12, 2466, 2062], [11, 1233, 1031], [8, 154, 128]].map(([z, x, y]) => terrainTileUrl(terrain(), z, x, y)));
    expect(fetched).toEqual(urls);
    expect(prefetchTerrain(terrain(), NAIROBI, 15.6)).toEqual(urls);              // asked again: nothing is fetched twice
    expect(fetched).toHaveLength(3);
    const first = takePrefetched(urls[0]);
    expect(new TextDecoder().decode(await (first as Promise<ArrayBuffer>))).toBe(urls[0]);
    expect(takePrefetched(urls[0])).toBeNull();                                   // taken: the next request is the map's own
    expect(takePrefetched(terrainTileUrl(terrain(), 12, 2467, 2062))).toBeNull(); // never prefetched
  });

  it("asks for nothing without terrain or outside its coverage", () => {
    const f = vi.fn(async () => answer());
    vi.stubGlobal("fetch", f);
    expect(prefetchTerrain({ ...terrain(), available: false }, NAIROBI, 15.6)).toEqual([]);
    expect(prefetchTerrain({ ...terrain(), tiles: null } as never, NAIROBI, 15.6)).toEqual([]);
    expect(prefetchTerrain(terrain(), [10, 50], 15.6)).toEqual([]);
    expect(f).not.toHaveBeenCalled();
  });

  it("forgets a prefetch that failed, so that the map asks itself", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("offline"); }));
    const urls = prefetchTerrain(terrain(), NAIROBI, 15.6);
    await new Promise((r) => setTimeout(r, 0));
    await new Promise((r) => setTimeout(r, 0));
    expect(urls.map((u) => takePrefetched(u))).toEqual([null, null, null]);
  });
});
