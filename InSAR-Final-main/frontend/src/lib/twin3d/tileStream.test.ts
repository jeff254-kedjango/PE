import { describe, expect, it, vi } from "vitest";
import { TileStream } from "./tileStream";
import type { Camera } from "./tileset";
import { TILE_INFO, countyTileset, countyWithSubtree, rootTileset, tileBytes } from "../../test-utils/twin3dFixtures";

const near: Camera = { lon: 36.81, lat: -1.3, height: 2600, viewportHeight: 768, fovy: 0.6435, box: null };
const far: Camera = { ...near, height: 30000 };      // the root is refined (county roots appear), the county root is not
const tick = () => new Promise((r) => setTimeout(r, 0));
async function until(fn: () => boolean) { for (let i = 0; i < 200 && !fn(); i++) await tick(); expect(fn()).toBe(true); }

function harness(opts: { fail?: (url: string) => boolean; hold?: boolean; concurrency?: number; cacheBytes?: number } = {}) {
  const calls: string[] = [];
  const waiting: { url: string; go: () => void; signal: AbortSignal }[] = [];
  let peak = 0, active = 0;
  const onChange = vi.fn();
  const stream = new TileStream({
    rootUrl: "/t/tileset.json", onChange, concurrency: opts.concurrency, cacheBytes: opts.cacheBytes,
    fetchJson: async (url) => { calls.push(url); return url.endsWith("/t/tileset.json") ? rootTileset() : countyTileset(); },
    fetchBinary: async (url, signal) => {
      calls.push(url);
      active++; peak = Math.max(peak, active);
      try {
        if (opts.hold) await new Promise<void>((go, no) => { waiting.push({ url, go, signal }); signal.addEventListener("abort", () => no(new DOMException("aborted", "AbortError"))); });
        if (opts.fail?.(url)) throw new Error("The tile is listed but not present on this server");
        return tileBytes();
      } finally { active--; }
    },
  });
  return { stream, calls, waiting, onChange, peak: () => peak };
}

describe("building tile streaming", () => {
  it("expands the county tileset when it comes into view and loads the tiles the camera needs", async () => {
    const h = harness();
    await h.stream.start();
    expect(h.stream.stats()).toMatchObject({ ready: true, drawn: 0 });
    h.stream.update(far);
    await until(() => h.stream.settled() && h.stream.stats().drawn === 1);
    expect(h.calls).toEqual(["/t/tileset.json", "/t/nairobi/tileset.json", "/t/nairobi/tiles/r.glb"]);
    h.stream.update(near);
    await until(() => h.stream.settled() && h.stream.stats().drawn === 5);
    const s = h.stream.stats();
    expect(s).toMatchObject({ wanted: 5, drawn: 5, loading: 0, queued: 0, failed: 0, buildings: 15, error: null });
    expect(h.stream.tiles().map((t) => t.node.contentUrl)[0]).toBe("/t/nairobi/tiles/r.glb");
    expect(h.calls.filter((u) => u.endsWith("r.glb"))).toHaveLength(1);           // a loaded tile is not fetched again
    expect(h.onChange).toHaveBeenCalled();
    h.stream.update(far);
    expect(h.stream.stats()).toMatchObject({ wanted: 1, drawn: 1, cached: 5 });   // the children stay cached, not drawn
  });

  // 05 P-07: the scene description carries the root tileset — one round trip less before the first tile request
  it("does not fetch a root tileset it was given, and asks for the county's in the same turn", async () => {
    const calls: string[] = [];
    const stream = new TileStream({ rootUrl: "/t/tileset.json", rootDoc: rootTileset(),
      fetchJson: async (url) => { calls.push(url); return countyTileset(); },
      fetchBinary: async (url) => { calls.push(url); return tileBytes(); } });
    stream.update(near);
    const started = stream.start();
    expect(calls).toEqual(["/t/nairobi/tileset.json"]);                            // before anything was awaited
    await started;
    await until(() => stream.settled() && stream.stats().drawn === 5);
    expect(calls).not.toContain("/t/tileset.json");
    expect(stream.stats()).toMatchObject({ ready: true, wanted: 5, drawn: 5, error: null });
  });

  it("a root tileset it was given and cannot read is the stream's error state, like one it fetched", async () => {
    const stream = new TileStream({ rootUrl: "/t/tileset.json", rootDoc: { asset: { version: "1.0" } },
      fetchJson: async () => countyTileset(), fetchBinary: async () => tileBytes() });
    await expect(stream.start()).rejects.toThrow(/3D Tiles 1.1/);
    expect(stream.stats()).toMatchObject({ ready: false, error: "not a 3D Tiles 1.1 tileset" });
  });

  // format /3 (REPLACE): opening close up asks for the tiles in view and for none of their ancestors
  it("with replacement refinement fetches the leaves in view, not the tiles above them, through a subtree file", async () => {
    const { county, subtree } = countyWithSubtree();
    const calls: string[] = [];
    const stream = new TileStream({ rootUrl: "/t/tileset.json",
      fetchJson: async (url) => { calls.push(url); return url.endsWith("/t/tileset.json") ? rootTileset() : url.endsWith("subtree-r0.json") ? subtree : county; },
      fetchBinary: async (url) => { calls.push(url); return tileBytes("m6-tile-candidates.glb"); } });
    await stream.start();
    stream.update({ ...near, lon: 36.8025, lat: -1.3075, height: 1800, box: [36.8, -1.31, 36.8049, -1.3051] });
    await until(() => stream.settled() && stream.stats().drawn === 1);
    expect(calls).toEqual(["/t/tileset.json", "/t/nairobi/tileset.json", "/t/nairobi/subtree-r0.json", "/t/nairobi/tiles/r00.glb"]);
    expect(stream.stats()).toMatchObject({ wanted: 1, drawn: 1, failed: 0, buildings: 3, error: null });
  });

  // the stream is started before the map exists: the camera is known by its height above the ground only
  it("takes a camera given by its height above the ground and finds the ground from the tiles under the view", async () => {
    const calls: string[] = [];
    const stream = new TileStream({ rootUrl: "/t/tileset.json",
      fetchJson: async (url) => { calls.push(url); return url.endsWith("/t/tileset.json") ? rootTileset() : countyTileset(TILE_INFO.transform, "REPLACE"); },
      fetchBinary: async (url) => { calls.push(url); return tileBytes(); } });
    const woken = vi.fn();
    // regions span 1500–1700 m: 1000 m above that ground is "near" (children); read as a height above the ellipsoid
    // it would be below ground. Asked before start(): the stream keeps the camera and uses it once the root is read.
    stream.update({ ...near, height: 0, aboveGround: 1000, focus: [36.81, -1.3] });
    await stream.start();
    await until(() => stream.settled() && stream.stats().drawn === 4);
    expect(calls.filter((u) => u.endsWith(".glb")).sort()).toEqual(["r0", "r1", "r2", "r3"].map((p) => `/t/nairobi/tiles/${p}.glb`));
    stream.setOnChange(woken);                                                    // the view subscribes when it mounts
    stream.update({ ...near, height: 0, aboveGround: 28400, focus: [36.81, -1.3] });         // 30 km up: the county root alone
    await until(() => stream.settled() && stream.stats().drawn === 1);
    expect(woken).toHaveBeenCalled();
    stream.dispose();
  });

  // zooming in must not blank what is on screen: until a tile's children are there, the tile itself stays
  it("keeps a loaded tile on screen while the tiles that replace it are on their way, and never fetches one for that", async () => {
    const waiting: { url: string; go: () => void }[] = [];
    const calls: string[] = [];
    const stream = new TileStream({ rootUrl: "/t/tileset.json",
      fetchJson: async (url) => (url.endsWith("/t/tileset.json") ? rootTileset() : countyTileset(TILE_INFO.transform, "REPLACE")),
      fetchBinary: async (url) => { calls.push(url); if (!url.endsWith("r.glb")) await new Promise<void>((go) => waiting.push({ url, go })); return tileBytes(); } });
    await stream.start();
    stream.update(far);
    await until(() => stream.settled() && stream.stats().drawn === 1);
    expect(stream.tiles().map((t) => t.node.contentUrl)).toEqual(["/t/nairobi/tiles/r.glb"]);
    stream.update(near);                                                          // the four children replace r …
    await until(() => waiting.length === 4);
    expect(stream.stats()).toMatchObject({ wanted: 4, loading: 4 });
    expect(stream.tiles().map((t) => t.node.contentUrl)).toEqual(["/t/nairobi/tiles/r.glb"]);    // … r stands in until they are there
    waiting.find((w) => w.url.endsWith("r2.glb"))?.go();
    await until(() => stream.stats().cached === 2);
    expect(stream.tiles().map((t) => t.node.contentUrl)).toEqual(["/t/nairobi/tiles/r2.glb", "/t/nairobi/tiles/r.glb"]);
    expect(stream.settled()).toBe(false);
    for (const w of waiting) w.go();
    await until(() => stream.settled());
    expect(stream.tiles().map((t) => t.node.contentUrl).sort()).toEqual(["r0", "r1", "r2", "r3"].map((p) => `/t/nairobi/tiles/${p}.glb`));
    expect(stream.cached().length).toBe(5);                                       // r is kept (its GPU buffers too), not drawn
    // opened close up, the parent is not there to stand in — and is not fetched to do so
    const direct: string[] = [];
    const other = new TileStream({ rootUrl: "/t/tileset.json",
      fetchJson: async (url) => (url.endsWith("/t/tileset.json") ? rootTileset() : countyTileset(TILE_INFO.transform, "REPLACE")),
      fetchBinary: async (url) => { direct.push(url); return tileBytes(); } });
    await other.start();
    other.update(near);
    await until(() => other.settled() && other.stats().drawn === 4);
    expect(direct.some((u) => u.endsWith("/r.glb"))).toBe(false);
  });

  it("says when the first view's tiles have been asked for, so that the map can be set up while they download", async () => {
    let release: (() => void) | null = null;
    const calls: string[] = [];
    const stream = new TileStream({ rootUrl: "/t/tileset.json",
      fetchJson: async (url) => { calls.push(url); if (url.endsWith("nairobi/tileset.json")) await new Promise<void>((go) => { release = go; }); return url.endsWith("/t/tileset.json") ? rootTileset() : countyTileset(TILE_INFO.transform, "REPLACE"); },
      fetchBinary: async (url) => { calls.push(url); return tileBytes(); } });
    let primed = false;
    void stream.primed.then(() => { primed = true; });
    stream.update(near);
    await stream.start();
    await until(() => release !== null);
    await tick();
    expect(primed).toBe(false);                                                   // the county tileset is still on its way
    (release as unknown as () => void)();
    await until(() => primed);
    expect(calls.filter((u) => u.endsWith(".glb")).length).toBe(4);               // primed = the tile requests are out
    // nothing in view: nothing to wait for. An unreadable root: the view must not wait either.
    const empty = new TileStream({ rootUrl: "/t/tileset.json", fetchJson: async () => rootTileset(), fetchBinary: async () => tileBytes() });
    empty.update({ ...near, box: [10, 10, 11, 11] });
    await empty.start();
    await empty.primed;
    const broken = new TileStream({ rootUrl: "/t/tileset.json", fetchJson: async () => { throw new Error("gone"); }, fetchBinary: async () => tileBytes() });
    await expect(broken.start()).rejects.toThrow("gone");
    await broken.primed;
  });

  it("does not wake the view while the camera moves within the same set of tiles", async () => {
    const h = harness();
    await h.stream.start();
    h.stream.update(near);
    await until(() => h.stream.settled() && h.stream.stats().drawn === 5);
    const calls = h.onChange.mock.calls.length;
    for (let i = 1; i <= 50; i++) h.stream.update({ ...near, lon: near.lon + i * 1e-6 });      // an orbit's frames
    expect(h.onChange.mock.calls.length).toBe(calls);
    h.stream.update(far);                                                                     // another set of tiles
    expect(h.onChange.mock.calls.length).toBe(calls + 1);
  });

  it("keeps at most the configured number of requests in flight", async () => {
    const h = harness({ hold: true, concurrency: 2 });
    await h.stream.start();
    h.stream.update(near);
    await until(() => h.waiting.length === 2);
    expect(h.stream.stats()).toMatchObject({ loading: 2, queued: 3, drawn: 0 });
    expect(h.stream.settled()).toBe(false);
    while (h.stream.stats().drawn < 5) { h.waiting.shift()?.go(); await tick(); }
    expect(h.peak()).toBe(2);
    expect(h.stream.settled()).toBe(true);
  });

  it("aborts requests for tiles the camera no longer needs", async () => {
    const h = harness({ hold: true, concurrency: 6 });
    await h.stream.start();
    h.stream.update(near);
    await until(() => h.waiting.length === 5);
    h.stream.update({ ...near, box: [10, 10, 11, 11] });                           // looked away
    expect(h.waiting.every((w) => w.signal.aborted)).toBe(true);
    await until(() => h.stream.settled());
    expect(h.stream.stats()).toMatchObject({ wanted: 0, drawn: 0, loading: 0, failed: 0 });   // an abort is not a failure
  });

  it("reports tiles that failed, draws the others, and asks again on retry", async () => {
    let failing = true;
    const h = harness({ fail: (url) => failing && /r[13]\.glb$/.test(url) });
    await h.stream.start();
    h.stream.update(near);
    await until(() => h.stream.settled() && h.stream.stats().drawn === 3);
    expect(h.stream.stats()).toMatchObject({ drawn: 3, failed: 2, error: "The tile is listed but not present on this server" });
    h.stream.update(near);
    await tick();
    expect(h.calls.filter((u) => u.endsWith("r1.glb"))).toHaveLength(1);           // a failed tile is not hammered
    failing = false;
    h.stream.retry();
    await until(() => h.stream.settled() && h.stream.stats().drawn === 5);
    expect(h.stream.stats()).toMatchObject({ failed: 0, error: null });
  });

  it("reports a tile that is not a tile as a failure of that tile", async () => {
    const stream = new TileStream({ rootUrl: "/t/tileset.json", onChange: () => {},
      fetchJson: async (url) => (url.endsWith("/t/tileset.json") ? rootTileset() : countyTileset()),
      fetchBinary: async (url) => (url.endsWith("r2.glb") ? new ArrayBuffer(4096) : tileBytes()) });   // zero-filled, as on 2026-12-03
    await stream.start();
    stream.update(near);
    await until(() => stream.settled());
    expect(stream.stats()).toMatchObject({ drawn: 4, failed: 1, error: "not a glTF 2.0 binary" });
  });

  it("rejects when the root tileset cannot be read, and says so", async () => {
    const stream = new TileStream({ rootUrl: "/t/tileset.json", onChange: () => {},
      fetchJson: async () => { throw new Error("The 3D content could not be reached"); }, fetchBinary: async () => tileBytes() });
    await expect(stream.start()).rejects.toThrow("could not be reached");
    expect(stream.stats()).toMatchObject({ ready: false, error: "The 3D content could not be reached" });
    expect(stream.settled()).toBe(false);
  });

  it("evicts least-recently-used tiles beyond the memory budget but never one it is drawing", async () => {
    const h = harness({ cacheBytes: 1 });
    await h.stream.start();
    h.stream.update(near);
    await until(() => h.stream.settled() && h.stream.stats().drawn === 5);
    expect(h.stream.stats().cached).toBe(5);                                      // all five are in use
    h.stream.update(far);
    expect(h.stream.stats()).toMatchObject({ cached: 1, drawn: 1 });
    h.stream.dispose();
    expect(h.stream.tiles()).toEqual([]);
  });
});
