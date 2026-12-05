/**
 * The building-tile stream of a scene, started as soon as the scene is known — before the map chunk has loaded and
 * the map and its WebGL contexts exist. The first view's camera is known from the URL (or the default place) and the
 * window, so its tilesets and tiles are requested while the map is being set up, instead of after (05 P-07: on the
 * LC reference link every round trip before the first tile request is time the scene is not usable).
 *
 * The stream runs in a worker where the browser has one (streamProtocol.ts): the chain of tileset requests, the
 * downloads and the decoding of tiles then do not wait for the map's set-up on this thread, and the map does not
 * wait for them. Without a worker — or when it fails — the same stream runs on this thread, as it did before.
 * The root tileset is not fetched when the scene description carries it.
 */
import { reportAccessRevoked } from "../access";
import { authHeaders } from "../telemetry";
import { twinFetch, twinUrl, type Scene3D } from "../twinApi";
import { MAP_FOVY, viewGeometry } from "./geodesy";
import { twin3dOptions } from "./options";
import { RemoteTileStream, type WorkerLike } from "./remoteStream";
import { TileStream, type StreamCamera, type TileSource } from "./tileStream";
import { TILE_ACCEPT, tileOf } from "./wire";

export interface StartView { center: readonly [number, number]; zoom: number; pitch: number; bearing: number; width: number; height: number }

let warm: WorkerLike | null = null;

function spawn(): WorkerLike | null {
  if (typeof Worker === "undefined") return null;
  try {
    return new Worker(new URL("./stream.worker.ts", import.meta.url), { type: "module" }) as unknown as WorkerLike;
  } catch {
    return null;
  }
}

/** Start the stream's worker ahead of the scene (code only — no request for data leaves before the scene is asked
 *  for): its script is then loaded and running when the scene description arrives. */
export function warmStreamWorker(): void {
  if (!warm && twin3dOptions().worker) warm = spawn();
}

function takeWorker(): WorkerLike | null {
  const w = warm ?? (twin3dOptions().worker ? spawn() : null);
  warm = null;
  return w;
}

export function createSceneStream(scene: Scene3D, view: StartView, worker: () => WorkerLike | null = takeWorker): TileSource {
  const rootUrl = twinUrl(scene.buildings.tileset as string);
  const options = twin3dOptions();
  const rootDoc = options.inlineRoot ? scene.buildings.tileset_document ?? undefined : undefined;
  const accept = options.wireForm ? TILE_ACCEPT : null;
  const flatten = !(scene.terrain.available && scene.terrain.tiles);
  const g = viewGeometry({ ...view, fovy: MAP_FOVY });
  const camera: StreamCamera = { lon: g.lon, lat: g.lat, height: 0, aboveGround: g.aboveGround, focus: view.center, viewportHeight: view.height,
                                 fovy: MAP_FOVY, box: g.box, footprint: g.footprint };
  const onThisThread = (): TileSource => {
    const stream = new TileStream({
      rootUrl, rootDoc, flatten,
      fetchJson: async (url, signal) => (await twinFetch(url, signal)).json(),
      fetchBinary: async (url, signal) => tileOf(await twinFetch(url, signal, accept ? { Accept: accept } : undefined)),
    });
    stream.update(camera);
    stream.start().catch(() => { /* the view shows the stream's own error state */ });
    return stream;
  };
  const w = worker();
  if (!w) return onThisThread();
  return new RemoteTileStream(w, { rootUrl, rootDoc, flatten, camera, accept }, { onRevoked: reportAccessRevoked, fallback: onThisThread, headers: authHeaders });
}
