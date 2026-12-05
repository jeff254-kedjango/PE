import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createSceneStream, warmStreamWorker } from "./sceneStream";
import { twin3dOptions } from "./options";
import { RemoteTileStream, type WorkerLike } from "./remoteStream";
import type { ToWorker } from "./streamProtocol";
import { TileStream } from "./tileStream";
import { TILE_ACCEPT, WIRE_MEDIA } from "./wire";
import { countyTileset, rootTileset, scene, tileBytes } from "../../test-utils/twin3dFixtures";

const view = { center: [36.81, -1.3] as const, zoom: 15.6, pitch: 60, bearing: -20, width: 1000, height: 700 };
const tick = () => new Promise((r) => setTimeout(r, 0));
async function until(fn: () => boolean) { for (let i = 0; i < 300 && !fn(); i++) await tick(); expect(fn()).toBe(true); }

describe("the scene's tile stream", () => {
  const calls: { url: string; accept: string | null }[] = [];
  beforeEach(() => {
    calls.length = 0;
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: { headers?: Record<string, string> }) => {
      const accept = init?.headers?.Accept ?? null;
      calls.push({ url, accept });
      if (url.endsWith(".glb")) {
        const packed = (accept ?? "").includes(WIRE_MEDIA);
        return new Response(tileBytes(packed ? "m6-tile.delta1" : "m6-tile.glb"), { headers: { "content-type": packed ? WIRE_MEDIA : "model/gltf-binary" } });
      }
      return new Response(JSON.stringify(url.endsWith("/v1/3d/tiles/tileset.json") ? rootTileset() : countyTileset()), { headers: { "content-type": "application/json" } });
    }));
  });
  afterEach(() => { vi.unstubAllGlobals(); delete (window as unknown as { __twin3dOptions?: unknown }).__twin3dOptions; });

  it("without a worker runs on this thread: the root tileset comes with the scene, tiles are asked for in their wire form", async () => {
    const stream = createSceneStream(scene({ tileset_document: rootTileset() }), view, () => null);
    expect(stream).toBeInstanceOf(TileStream);
    await until(() => stream.settled() && stream.stats().drawn > 0);
    expect(calls.map((c) => c.url)).not.toContain("/twin-api/v1/3d/tiles/tileset.json");
    expect(calls[0].url).toBe("/twin-api/v1/3d/tiles/nairobi/tileset.json");
    const tiles = calls.filter((c) => c.url.endsWith(".glb"));
    expect(tiles.length).toBeGreaterThan(0);
    expect(tiles.every((c) => c.accept === TILE_ACCEPT)).toBe(true);
    expect(calls.filter((c) => c.url.endsWith(".json")).every((c) => c.accept === null)).toBe(true);
    expect(stream.stats()).toMatchObject({ failed: 0, error: null });               // the wire form was decoded and read
    expect(stream.tiles()[0].mesh.count).toBe(3);
    stream.dispose();
  });

  it("fetches the root tileset when the scene description does not carry it (an API before 14 §14)", async () => {
    const stream = createSceneStream(scene(), view, () => null);
    await until(() => stream.settled() && stream.stats().drawn > 0);
    expect(calls[0].url).toBe("/twin-api/v1/3d/tiles/tileset.json");
    stream.dispose();
  });

  it("with a worker hands it the scene, the session's headers and the first view, and does not touch the network itself", () => {
    const sent: ToWorker[] = [];
    const worker: WorkerLike = { onmessage: null, onerror: null, postMessage: (m) => { sent.push(m); }, terminate: vi.fn() };
    const stream = createSceneStream(scene({ tileset_document: rootTileset() }), view, () => worker);
    expect(stream).toBeInstanceOf(RemoteTileStream);
    expect(sent).toHaveLength(1);
    expect(sent[0]).toMatchObject({ type: "start", rootUrl: "/twin-api/v1/3d/tiles/tileset.json", rootDoc: rootTileset(), flatten: false, accept: TILE_ACCEPT, seq: 1 });
    const start = sent[0] as Extract<ToWorker, { type: "start" }>;
    expect(start.camera).toMatchObject({ viewportHeight: 700, focus: [36.81, -1.3] });
    expect(start.camera?.aboveGround).toBeGreaterThan(0);
    expect(() => structuredClone(start)).not.toThrow();                            // what a worker can be sent
    expect(calls).toHaveLength(0);
    stream.dispose();
    expect(worker.terminate).toHaveBeenCalled();
  });

  it("without terrain tells the stream to draw from the flat plane, on either thread", () => {
    const sent: ToWorker[] = [];
    const worker: WorkerLike = { onmessage: null, onerror: null, postMessage: (m) => { sent.push(m); }, terminate: () => {} };
    createSceneStream(scene({}, { available: false, tiles: undefined }), view, () => worker).dispose();
    expect(sent[0]).toMatchObject({ type: "start", flatten: true });
  });

  it("in jsdom there is no Worker: warming one is a no-op and the stream runs on this thread", () => {
    expect(typeof Worker).toBe("undefined");
    warmStreamWorker();
    const stream = createSceneStream(scene({ tileset_document: rootTileset() }), view);
    expect(stream).toBeInstanceOf(TileStream);
    stream.dispose();
  });

  // the bench build's switches (options.ts): the path before 14 §14, measured by the same build
  it("a bench build can switch the measures off one by one; everything is on otherwise", async () => {
    expect(twin3dOptions()).toEqual({ worker: true, wireForm: true, inlineRoot: true, fitTerrainMesh: true });
    (window as unknown as { __twin3dOptions?: unknown }).__twin3dOptions = { wireForm: false, inlineRoot: false, worker: false };
    expect(twin3dOptions()).toEqual({ worker: false, wireForm: false, inlineRoot: false, fitTerrainMesh: true });
    const stream = createSceneStream(scene({ tileset_document: rootTileset() }), view);
    await until(() => stream.settled() && stream.stats().drawn > 0);
    expect(calls[0].url).toBe("/twin-api/v1/3d/tiles/tileset.json");               // fetched, although the scene carried it
    expect(calls.filter((c) => c.url.endsWith(".glb")).every((c) => c.accept === null)).toBe(true);
    stream.dispose();
  });
});
