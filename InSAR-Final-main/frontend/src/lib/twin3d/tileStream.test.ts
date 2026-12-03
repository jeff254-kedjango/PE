import { describe, expect, it, vi } from "vitest";
import { TileStream } from "./tileStream";
import type { Camera } from "./tileset";
import { countyTileset, rootTileset, tileBytes } from "../../test-utils/twin3dFixtures";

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
