/**
 * The building-tile stream of a scene, started as soon as the scene is known — before the map chunk has loaded and
 * the map and its WebGL contexts exist. The first view's camera is known from the URL (or the default place) and the
 * window, so its tilesets and tiles are requested while the map is being set up, instead of after (05 P-07: on the
 * LC reference link every round trip before the first tile request is time the scene is not usable).
 */
import { twinFetch, twinUrl, type Scene3D } from "../twinApi";
import { MAP_FOVY, viewGeometry } from "./geodesy";
import { TileStream } from "./tileStream";

export interface StartView { center: readonly [number, number]; zoom: number; pitch: number; bearing: number; width: number; height: number }

export function createSceneStream(scene: Scene3D, view: StartView): TileStream {
  const stream = new TileStream({
    rootUrl: twinUrl(scene.buildings.tileset as string),
    fetchJson: async (url, signal) => (await twinFetch(url, signal)).json(),
    fetchBinary: async (url, signal) => (await twinFetch(url, signal)).arrayBuffer(),
    flatten: !(scene.terrain.available && scene.terrain.tiles),
  });
  const g = viewGeometry({ ...view, fovy: MAP_FOVY });
  stream.update({ lon: g.lon, lat: g.lat, height: 0, aboveGround: g.aboveGround, focus: view.center, viewportHeight: view.height,
                  fovy: MAP_FOVY, box: g.box, footprint: g.footprint });
  stream.start().catch(() => { /* the view shows the stream's own error state */ });
  return stream;
}
