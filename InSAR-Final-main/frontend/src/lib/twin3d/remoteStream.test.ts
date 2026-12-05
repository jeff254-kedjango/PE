import { describe, expect, it, vi } from "vitest";
import { RemoteTileStream, type WorkerLike } from "./remoteStream";
import { serveStream, type FromWorker, type ToWorker, type WorkerScope } from "./streamProtocol";
import { TileStream, type StreamCamera, type TileSource } from "./tileStream";
import { WIRE_MEDIA } from "./wire";
import { TILE_INFO, countyTileset, rootTileset, tileBytes } from "../../test-utils/twin3dFixtures";

const near: StreamCamera = { lon: 36.81, lat: -1.3, height: 2600, viewportHeight: 768, fovy: 0.6435, box: null };
const far: StreamCamera = { ...near, height: 30000 };
const tick = () => new Promise((r) => setTimeout(r, 0));
async function until(fn: () => boolean) { for (let i = 0; i < 300 && !fn(); i++) await tick(); expect(fn()).toBe(true); }

/** The two ends of a worker, in one thread: every message is structured-cloned and its transfer list honoured, as
 *  postMessage does, and delivered in a later turn of the event loop. */
function pair(opts: { status?: (url: string) => number; wire?: boolean; hold?: boolean } = {}) {
  const calls: { url: string; headers: Record<string, string> }[] = [];
  const fromWorker: FromWorker[] = [];
  const toWorker: ToWorker[] = [];
  const waiting: (() => void)[] = [];
  let terminated = false;
  const scope: WorkerScope = {
    onmessage: null,
    postMessage: (message, transfer) => {
      const copy = structuredClone(message, { transfer: transfer ?? [] });
      fromWorker.push(copy);
      setTimeout(() => { if (!terminated) worker.onmessage?.({ data: copy }); }, 0);
    },
  };
  const worker: WorkerLike & { fail: () => void } = {
    onmessage: null, onerror: null,
    postMessage: (message) => {
      if (terminated) throw new Error("terminated");
      const copy = structuredClone(message);
      toWorker.push(copy);
      setTimeout(() => { if (!terminated) scope.onmessage?.({ data: copy }); }, 0);
    },
    terminate: () => { terminated = true; },
    fail: () => worker.onerror?.(new Error("worker script failed")),
  };
  serveStream(scope, async (url, init) => {
    calls.push({ url, headers: init.headers });
    if (opts.hold && url.endsWith(".glb")) await new Promise<void>((go) => waiting.push(go));
    const status = opts.status?.(url) ?? 200;
    if (status !== 200) return new Response(JSON.stringify({ error: { code: "x", message: `refused ${status}` } }), { status });
    if (url.endsWith(".glb")) {
      const packed = !!opts.wire && (init.headers.Accept ?? "").includes(WIRE_MEDIA);
      return new Response(tileBytes(packed ? "m6-tile.delta1" : "m6-tile.glb"), { headers: { "content-type": packed ? WIRE_MEDIA : "model/gltf-binary" } });
    }
    return new Response(JSON.stringify(url.endsWith("/t/tileset.json") ? rootTileset() : countyTileset()), { headers: { "content-type": "application/json" } });
  });
  return { worker, calls, fromWorker, toWorker, waiting, terminated: () => terminated };
}

function remote(p: ReturnType<typeof pair>, over: { rootDoc?: unknown; camera?: StreamCamera | null; accept?: string | null; fallback?: () => TileSource } = {}) {
  const onRevoked = vi.fn(), onChange = vi.fn();
  const stream = new RemoteTileStream(p.worker, { rootUrl: "/t/tileset.json", rootDoc: over.rootDoc, flatten: false, camera: over.camera === undefined ? near : over.camera,
                                                  accept: over.accept === undefined ? "model/vnd.pe-m6-glb-delta1, model/gltf-binary;q=0.9" : over.accept },
    { onRevoked, headers: () => ({ Authorization: "Bearer t" }), fallback: over.fallback ?? (() => { throw new Error("no fallback expected"); }) });
  stream.setOnChange(onChange);
  return { stream, onRevoked, onChange };
}

describe("tile stream in a worker, mirrored for the view", () => {
  it("streams the view's tiles in the worker and hands the view the same tiles, statistics and order", async () => {
    const p = pair({ wire: true });
    const { stream, onChange } = remote(p);
    expect(stream.stats()).toMatchObject({ ready: false, drawn: 0 });
    expect(stream.settled()).toBe(false);
    await until(() => stream.settled() && stream.stats().drawn === 5);
    expect(stream.stats()).toMatchObject({ ready: true, wanted: 5, drawn: 5, loading: 0, queued: 0, failed: 0, buildings: 15, error: null });
    expect(p.calls.map((c) => c.url)).toEqual(["/t/tileset.json", "/t/nairobi/tileset.json", ...p.calls.slice(2).map((c) => c.url)]);
    expect(p.calls.filter((c) => c.url.endsWith(".glb"))).toHaveLength(5);
    // every request carries the session it was given; a tile is asked for in its wire form and arrives decoded
    expect(p.calls.every((c) => c.headers.Authorization === "Bearer t")).toBe(true);
    expect(p.calls.filter((c) => c.url.endsWith(".glb")).every((c) => c.headers.Accept?.startsWith(WIRE_MEDIA))).toBe(true);
    expect(p.calls.filter((c) => c.url.endsWith(".json")).every((c) => c.headers.Accept === undefined)).toBe(true);
    const tiles = stream.tiles();
    expect(tiles).toHaveLength(5);
    expect(stream.cached()).toHaveLength(5);
    const t = tiles[0];
    expect(stream.tile(t.id)).toBe(t);
    // the arrays arrived whole (transferred, not emptied): the mesh the view draws and the rows a pick reads
    expect(t.mesh.count).toBe(TILE_INFO.count);
    expect(ArrayBuffer.isView(t.mesh.positions) && t.mesh.positions.BYTES_PER_ELEMENT).toBe(8);
    expect(t.mesh.positions.length).toBeGreaterThan(0);
    expect(t.mesh.indices.length).toBe(TILE_INFO.triangles * 3);
    expect(t.mesh.startIndices.length).toBe(TILE_INFO.count + 1);
    expect(t.columns.candidate_id).toEqual(TILE_INFO.candidates);
    expect(Array.from(t.columns.height_m as Float32Array)).toEqual([3, 12, 3]);
    // exactly what a stream on this thread makes of the same tile
    const local = new TileStream({ rootUrl: "/t/tileset.json", fetchJson: async (url) => (url.endsWith("/t/tileset.json") ? rootTileset() : countyTileset()), fetchBinary: async () => tileBytes() });
    await local.start(); local.update(near);
    await until(() => local.settled() && local.stats().drawn === 5);
    expect(tiles.map((x) => x.id)).toEqual(local.tiles().map((x) => x.id));
    expect(Array.from(t.mesh.positions)).toEqual(Array.from(local.tiles()[0].mesh.positions));
    expect(stream.stats()).toEqual(local.stats());
    expect(onChange).toHaveBeenCalled();
    // each tile was sent to the view once
    const sentIds = p.fromWorker.flatMap((m) => (m.type === "state" ? m.loaded.map((x) => x.id) : []));
    expect(sentIds.sort()).toEqual(tiles.map((x) => x.id).sort());
  });

  it("does not fetch the root tileset when the scene description carried it, and asks for the GLB itself when told to", async () => {
    const p = pair();
    const { stream } = remote(p, { rootDoc: rootTileset(), accept: null });
    await until(() => stream.settled() && stream.stats().drawn === 5);
    expect(p.calls.map((c) => c.url)).not.toContain("/t/tileset.json");
    expect(p.calls[0].url).toBe("/t/nairobi/tileset.json");
    expect(p.calls.every((c) => c.headers.Accept === undefined)).toBe(true);
  });

  it("is not settled between a camera change and the worker's answer to it — a stale state is never 'usable'", async () => {
    const p = pair();
    const { stream, onChange } = remote(p, { camera: far });
    await until(() => stream.settled() && stream.stats().drawn === 1);
    stream.update(near);                                   // the map's real camera: four more tiles are needed
    expect(stream.settled()).toBe(false);                  // at once, before the worker has seen the camera
    expect(stream.stats().drawn).toBe(1);                  // (the mirror itself is still the old state)
    await until(() => stream.settled());
    expect(stream.stats()).toMatchObject({ wanted: 5, drawn: 5 });
    // a camera that changes nothing: unsettled until answered, and the view is told when the answer is in — once
    onChange.mockClear();
    stream.update({ ...near, lon: near.lon + 1e-7 });
    expect(stream.settled()).toBe(false);
    await until(() => stream.settled());
    expect(onChange).toHaveBeenCalledTimes(1);
    // … but a view that did not ask is not told anything while the camera moves within the same tiles (an orbit)
    onChange.mockClear();
    for (let k = 0; k < 5; k++) { stream.update({ ...near, lon: near.lon + k * 1e-7 }); await tick(); await tick(); }
    expect(onChange).not.toHaveBeenCalled();
    expect(stream.settled()).toBe(true);
  });

  it("keeps a tile on its way out of the 'settled' state and reports a failed tile and a retry like the stream itself", async () => {
    const failing = { on: true };
    const p = pair({ status: (url) => (failing.on && url.endsWith("r1.glb") ? 503 : 200) });
    const { stream } = remote(p);
    await until(() => stream.settled());
    expect(stream.stats()).toMatchObject({ wanted: 5, drawn: 4, failed: 1, error: "refused 503" });
    failing.on = false;
    stream.retry();
    expect(stream.settled()).toBe(false);
    await until(() => stream.settled() && stream.stats().drawn === 5);
    expect(stream.stats()).toMatchObject({ failed: 0, error: null });
    expect(p.toWorker.at(-1)).toMatchObject({ type: "retry", headers: { Authorization: "Bearer t" } });
  });

  it("a refused session (401) is reported to the client, which ends it", async () => {
    const p = pair({ status: (url) => (url.endsWith(".glb") ? 401 : 200) });
    const { stream, onRevoked } = remote(p);
    await until(() => stream.settled());
    expect(onRevoked).toHaveBeenCalled();
    expect(stream.stats()).toMatchObject({ drawn: 0, failed: 5 });
  });

  it("an unreadable root tileset is the stream's error state, as on this thread", async () => {
    const p = pair({ status: (url) => (url.endsWith("/t/tileset.json") ? 503 : 200) });
    const { stream } = remote(p);
    await until(() => stream.stats().error !== null);
    expect(stream.stats()).toMatchObject({ ready: false, error: "refused 503" });
  });

  it("drops what the worker's cache dropped", async () => {
    const p = pair();
    const { stream } = remote(p);
    await until(() => stream.settled() && stream.stats().drawn === 5);
    const state = p.fromWorker.filter((m) => m.type === "state").at(-1) as Extract<FromWorker, { type: "state" }>;
    const gone = stream.cached()[4].id;
    p.worker.onmessage?.({ data: { ...state, draw: state.draw.filter((id) => id !== gone), loaded: [], evicted: [gone] } });
    expect(stream.tile(gone)).toBeUndefined();
    expect(stream.cached()).toHaveLength(4);
    expect(stream.tiles().map((t) => t.id)).not.toContain(gone);
  });

  it("falls back to a stream on this thread when the worker fails, from the camera the view has now", async () => {
    const p = pair({ hold: true });
    const local = new TileStream({ rootUrl: "/t/tileset.json", fetchJson: async (url) => (url.endsWith("/t/tileset.json") ? rootTileset() : countyTileset()), fetchBinary: async () => tileBytes() });
    const update = vi.spyOn(local, "update");
    const { stream, onChange } = remote(p, { fallback: () => { void local.start(); return local; } });
    stream.update(far);
    await tick();
    p.worker.fail();
    expect(p.terminated()).toBe(true);
    expect(update).toHaveBeenCalledWith(far);
    await until(() => stream.settled() && stream.stats().drawn === 1);
    expect(stream.tiles()).toEqual(local.tiles());
    expect(onChange).toHaveBeenCalled();
    stream.update(near);
    await until(() => stream.settled() && stream.stats().drawn === 5);
    expect(stream.cached()).toHaveLength(5);
    stream.retry();
    stream.dispose();
    expect(local.cached()).toHaveLength(0);
  });

  it("falls back at once when the worker cannot even be given its first message", async () => {
    const dead: WorkerLike = { onmessage: null, onerror: null, postMessage: () => { throw new Error("no worker"); }, terminate: () => {} };
    const local = new TileStream({ rootUrl: "/t/tileset.json", fetchJson: async (url) => (url.endsWith("/t/tileset.json") ? rootTileset() : countyTileset()), fetchBinary: async () => tileBytes() });
    const stream = new RemoteTileStream(dead, { rootUrl: "/t/tileset.json", flatten: false, camera: near, accept: null },
      { onRevoked: () => {}, headers: () => ({}), fallback: () => { void local.start(); return local; } });
    await until(() => stream.settled() && stream.stats().drawn === 5);
  });

  it("ends the worker with the view, and a disposed stream says and asks nothing more", async () => {
    const p = pair();
    const { stream, onChange } = remote(p);
    await until(() => stream.settled() && stream.stats().drawn === 5);
    stream.dispose();
    expect(p.terminated()).toBe(true);
    expect(p.toWorker.at(-1)).toEqual({ type: "dispose" });
    expect(stream.tiles()).toEqual([]);
    expect(stream.cached()).toEqual([]);
    onChange.mockClear();
    const n = p.toWorker.length;
    stream.update(far); stream.retry(); stream.dispose();
    expect(p.toWorker).toHaveLength(n);
    expect(onChange).not.toHaveBeenCalled();
  });

  it("the map need not wait for a stream in a worker", async () => {
    const p = pair({ hold: true });
    const { stream } = remote(p);
    let primed = false;
    void stream.primed.then(() => { primed = true; });
    await tick();
    expect(primed).toBe(true);                             // although no tile has been asked for yet
  });
});
