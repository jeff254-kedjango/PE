/**
 * The WebGL scene of the 3D city model: MapLibre (camera, terrain) + deck.gl (buildings), as the 2D views (ADR-0007).
 *
 *   terrain    MapLibre's own terrain over the Terrarium tiles of the twin API (the Copernicus GLO-30 surface model),
 *              with a hillshade so that the relief is visible on the otherwise empty dark ground;
 *   buildings  OGC 3D Tiles streamed by lib/twin3d/tileStream and drawn tile by tile as pre-triangulated meshes
 *              (deck.gl SolidPolygonLayer in binary mode, 64-bit lon/lat/height positions): the GLB's own triangles,
 *              no client-side extrusion;
 *   picking    deck.gl returns the tile's layer and the BUILDING index; the building's row of tile metadata gives
 *              its reference (lib/twin3d/identity). Nothing is resolved by position, list order or guesswork.
 *
 * Every request carries the session (lib/twinApi.twinFetch); a 401 ends the session for the whole client.
 */
import { useEffect, useRef, useState } from "react";
import maplibregl from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
import { MapboxOverlay } from "@deck.gl/mapbox";
import { SolidPolygonLayer } from "@deck.gl/layers";
import { twinFetch, type Scene3D } from "../../lib/twinApi";
import { takePrefetched, terrainTileUrl } from "../../lib/twin3d/terrainPrefetch";
import { viewGeometry } from "../../lib/twin3d/geodesy";
import { heightColourKind, indexOfRef, readBuilding, type PickedBuilding } from "../../lib/twin3d/identity";
import { colourTile, type Rgb } from "../../lib/twin3d/mesh";
import { E2E_HOOKS, twin3dOptions } from "../../lib/twin3d/options";
import { fitTerrainMesh } from "../../lib/twin3d/terrainMesh";
import type { DrawableTile, StreamStats, TileSource } from "../../lib/twin3d/tileStream";
import { INITIAL_PITCH, initialView, type Place } from "./places";

const UNKNOWN_HEIGHT: Rgb = [120, 134, 150];
const STATED_HEIGHT: Rgb = [214, 170, 96];
const SELECTED: Rgb = [34, 211, 238];
const LAYER_PREFIX = "twin3d-buildings:";
const TERRAIN_PROTOCOL = "twin-terrain";

let flatTile: Promise<ArrayBuffer> | null = null;
/** A Terrarium tile of elevation 0 (R 128, G 0, B 0), for map tiles outside the terrain's coverage. */
function flatTerrainTile(): Promise<ArrayBuffer> {
  if (!flatTile) {
    flatTile = (async () => {
      const canvas = document.createElement("canvas");
      canvas.width = canvas.height = 256;
      const ctx = canvas.getContext("2d") as CanvasRenderingContext2D;
      ctx.fillStyle = "rgb(128,0,0)";
      ctx.fillRect(0, 0, 256, 256);
      const blob = await new Promise<Blob>((ok, no) => canvas.toBlob((b) => (b ? ok(b) : no(new Error("no canvas"))), "image/png"));
      return blob.arrayBuffer();
    })();
  }
  return flatTile.then((b) => b.slice(0));
}

function tileBox(z: number, x: number, y: number): [number, number, number, number] {
  const n = 2 ** z;
  const lat = (yy: number) => (Math.atan(Math.sinh(Math.PI * (1 - (2 * yy) / n))) * 180) / Math.PI;
  return [(x / n) * 360 - 180, lat(y + 1), ((x + 1) / n) * 360 - 180, lat(y)];
}

/** Terrain tiles go through the twin API with the session; tiles outside every county's extent are flat. */
function registerTerrainProtocol(terrain: Scene3D["terrain"]): void {
  const extents = Object.values(terrain.counties ?? {}).map((c) => c.extent);
  maplibregl.addProtocol(TERRAIN_PROTOCOL, async (params, abort) => {
    const m = /^[a-z-]+:\/\/(\d+)\/(\d+)\/(\d+)$/.exec(params.url);
    if (!m) throw new Error("bad terrain tile address");
    const [z, x, y] = [Number(m[1]), Number(m[2]), Number(m[3])];
    const [w, s, e, n] = tileBox(z, x, y);
    if (!extents.some((b) => b[0] <= e && b[2] >= w && b[1] <= n && b[3] >= s)) return { data: await flatTerrainTile() };
    const url = terrainTileUrl(terrain, z, x, y);
    const ahead = takePrefetched(url);                    // asked for before the map existed (lib/twin3d/terrainPrefetch)
    if (ahead) { try { return { data: await ahead }; } catch { /* the prefetch failed: ask again, below */ } }
    try {
      return { data: await (await twinFetch(url, abort.signal)).arrayBuffer() };
    } catch (err) {
      if ((err as { status?: number } | null)?.status === 404) return { data: await flatTerrainTile() };
      throw err;
    }
  });
}

function styleFor(terrain: Scene3D["terrain"]): maplibregl.StyleSpecification {
  const style: Record<string, unknown> = {
    version: 8, sources: {},
    layers: [{ id: "ground", type: "background", paint: { "background-color": "#0b0f14" } }],
  };
  if (terrain.available && terrain.tiles) {
    style.sources = { "twin-dem": { type: "raster-dem", tiles: [`${TERRAIN_PROTOCOL}://{z}/{x}/{y}`], tileSize: terrain.tile_size ?? 256,
                                    minzoom: terrain.min_zoom ?? 8, maxzoom: terrain.max_zoom ?? 12, encoding: "terrarium" } };
    (style.layers as unknown[]).push({ id: "relief", type: "hillshade", source: "twin-dem",
      paint: { "hillshade-exaggeration": 0.55, "hillshade-shadow-color": "#03060a", "hillshade-highlight-color": "#3d4d61", "hillshade-accent-color": "#18222e" } });
    style.terrain = { source: "twin-dem", exaggeration: 1 };
  }
  return style as unknown as maplibregl.StyleSpecification;
}

export interface Twin3DMapProps {
  scene: Scene3D;
  /** The scene's tile stream — already running: it was started when the scene became known (sceneStream.ts). */
  stream: TileSource;
  selectedRef: string | null;
  place: { place: Place; n: number } | null;
  retry: number;
  onPick: (b: PickedBuilding | null) => void;
  onResolved: (b: PickedBuilding | null) => void;
  onStats: (s: StreamStats) => void;
}

export function Twin3DMap({ scene, stream, selectedRef, place, retry, onPick, onResolved, onStats }: Twin3DMapProps) {
  const el = useRef<HTMLDivElement>(null);
  const mapRef = useRef<maplibregl.Map | null>(null);
  const overlayRef = useRef<MapboxOverlay | null>(null);
  const streamRef = useRef<TileSource | null>(null);
  const layerData = useRef(new Map<string, { key: string; data: unknown }>());
  const usable = useRef<number | null>(null);
  const layerCount = useRef(0);
  const [version, setVersion] = useState(0);
  const cb = useRef({ onPick, onResolved, onStats });
  cb.current = { onPick, onResolved, onStats };
  const selected = useRef<{ ref: string | null; tileId: string | null; index: number }>({ ref: null, tileId: null, index: -1 });

  // ---- map, overlay, stream ------------------------------------------------------------------------------------------
  useEffect(() => {
    if (!el.current || !scene.buildings.tileset) return;
    const hasTerrain = !!(scene.terrain.available && scene.terrain.tiles);
    if (hasTerrain) registerTerrainProtocol(scene.terrain);
    const start = initialView(scene);                     // a place linked in the URL, else the first county with tiles
    const map = new maplibregl.Map({
      container: el.current, style: styleFor(scene.terrain), center: start.center, zoom: start.zoom, pitch: start.pitch,
      bearing: start.bearing, maxPitch: 75, maxZoom: 19, minZoom: Math.max(8, (scene.terrain.min_zoom ?? 8) + 1), attributionControl: false,
    });
    mapRef.current = map;
    map.on("error", () => { /* a failed terrain tile is not fatal: the relief is simply missing there */ });
    if (hasTerrain && twin3dOptions().fitTerrainMesh) {
      // the terrain mesh at the density of the elevation data (lib/twin3d/terrainMesh): fitted when MapLibre has
      // made its terrain — before its first frame — and again should the terrain be made anew
      const fit = () => { fitTerrainMesh(map as unknown as { terrain?: unknown }, scene.terrain.max_zoom ?? 12, scene.terrain.tile_size ?? 256); };
      map.on("terrain", fit);
      map.on("styledata", fit);
    }
    const overlay = new MapboxOverlay({
      interleaved: false, layers: [],
      onClick: (info: { layer?: { id: string } | null; index: number }) => {
        const tileId = info.layer?.id.startsWith(LAYER_PREFIX) ? info.layer.id.slice(LAYER_PREFIX.length) : null;
        const tile = tileId ? streamRef.current?.tile(tileId) : undefined;
        cb.current.onPick(tile && info.index >= 0 ? readBuilding(tile.id, tile.columns, info.index) : null);
      },
    } as never);
    overlayRef.current = overlay;
    map.addControl(overlay as unknown as maplibregl.IControl);
    map.addControl(new maplibregl.NavigationControl({ visualizePitch: true }), "top-right");

    streamRef.current = stream;
    stream.setOnChange(() => setVersion((v) => v + 1));

    let frame = 0;
    const camera = () => {
      frame = 0;
      // The camera and the ground it sees, from the view's own parameters (lib/twin3d/geodesy viewGeometry) — NOT from
      // map.unproject / map.getBounds: with terrain on, those read a pixel back from the GPU for every point, every
      // frame the camera moves. The camera's height is the map's (terrain under the centre included).
      const tr = map.transform as unknown as { getCameraAltitude: () => number };
      const { clientWidth: cw, clientHeight: ch } = map.getContainer();
      const c = map.getCenter();
      const fovy = (map.getVerticalFieldOfView() * Math.PI) / 180;
      const g = viewGeometry({ center: [c.lng, c.lat], zoom: map.getZoom(), pitch: map.getPitch(), bearing: map.getBearing(), width: cw || 1, height: ch || 1, fovy });
      stream.update({ lon: g.lon, lat: g.lat, height: tr.getCameraAltitude(), viewportHeight: ch || 1, fovy, box: g.box, footprint: g.footprint });
    };
    const schedule = () => { if (!frame) frame = requestAnimationFrame(camera); };
    map.on("move", schedule);
    map.on("load", schedule);
    map.on("idle", () => setVersion((v) => v + 1));
    setVersion((v) => v + 1);                               // draw what the stream already has
    return () => {
      if (frame) cancelAnimationFrame(frame);
      stream.setOnChange(() => {});                         // the stream belongs to the view (Twin3DView), not to the map
      map.remove();
      if (hasTerrain) maplibregl.removeProtocol(TERRAIN_PROTOCOL);
      mapRef.current = null; overlayRef.current = null; streamRef.current = null;
      layerData.current.clear();
      usable.current = null;
    };
  }, [scene, stream]);

  useEffect(() => { if (place) mapRef.current?.flyTo({ center: place.place.center, zoom: place.place.zoom, pitch: INITIAL_PITCH, essential: true }); }, [place]);
  useEffect(() => { if (retry) streamRef.current?.retry(); }, [retry]);

  // ---- layers, selection, status -------------------------------------------------------------------------------------
  useEffect(() => {
    const stream = streamRef.current, overlay = overlayRef.current, map = mapRef.current;
    if (!stream || !overlay || !map) return;
    const tiles = stream.tiles();

    // where is the selected building? (a pick names its tile; a deep link is found when its tile has loaded)
    const sel = selected.current;
    if (sel.ref !== selectedRef) { sel.ref = selectedRef; sel.tileId = null; sel.index = -1; }
    if (selectedRef && (sel.tileId === null || !stream.tile(sel.tileId))) {
      sel.tileId = null; sel.index = -1;
      for (const t of tiles) {
        const k = indexOfRef(t.columns, selectedRef);
        if (k >= 0) { sel.tileId = t.id; sel.index = k; cb.current.onResolved(readBuilding(t.id, t.columns, k)); break; }
      }
    }

    // One layer per tile HELD, visible when the tile is part of what is drawn now. A tile that leaves the selection
    // and comes back (every turn of an orbit, every zoom out and in) keeps its GPU buffers: it is switched off and
    // on, not destroyed and uploaded again. What is held is bounded by the stream's cache budget.
    const shown = new Set(tiles.map((t) => t.id));
    const held = stream.cached();
    const layers = held.map((t) => {
      const chosen = t.id === sel.tileId ? sel.index : -1;
      const key = String(chosen);
      let cached = layerData.current.get(t.id);
      if (!cached || cached.key !== key) {
        const kinds = t.columns.height_kind as string[] | undefined;
        const colours = colourTile(t.mesh, (k) => (k === chosen ? SELECTED : heightColourKind(kinds?.[k]) === "stated" ? STATED_HEIGHT : UNKNOWN_HEIGHT));
        cached = { key, data: { length: t.mesh.count, startIndices: t.mesh.startIndices,
                                attributes: { getPolygon: { value: t.mesh.positions, size: 3 }, indices: { value: t.mesh.indices, size: 1 },
                                              getFillColor: { value: colours, size: 4 } } } };
        layerData.current.set(t.id, cached);
      }
      return new SolidPolygonLayer({ id: LAYER_PREFIX + t.id, data: cached.data, _normalize: false, extruded: false, filled: true,
                                     positionFormat: "XYZ", pickable: true, visible: shown.has(t.id), parameters: { depthCompare: "less-equal", depthWriteEnabled: true } } as never);
    });
    const live = new Set(held.map((t) => t.id));
    for (const id of layerData.current.keys()) if (!live.has(id)) layerData.current.delete(id);
    overlay.setProps({ layers });
    layerCount.current = shown.size;

    const stats = stream.stats();
    cb.current.onStats(stats);
    // P-07 "twin:3d-usable": the terrain and the buildings of the view are drawn and can be picked
    if (usable.current === null && stats.ready && stats.drawn > 0 && stream.settled() && map.loaded()) {
      const mark = requestAnimationFrame(() => {
        if (usable.current !== null) return;
        usable.current = performance.now();
        try { performance.mark("twin:3d-usable"); } catch { /* no User Timing */ }
      });
      return () => cancelAnimationFrame(mark);
    }
  }, [version, selectedRef]);

  /* e2e hook (the pattern of the 2D views; see E2E_HOOKS): lets a browser test read what was really streamed and
   * drawn, where a building is on screen, and what a pick at a pixel resolves to. Tree-shaken out of a normal
   * production build. */
  useEffect(() => {
    if (!E2E_HOOKS || typeof window === "undefined") return;
    const viewport = () => (overlayRef.current as unknown as { _deck?: { getViewports: () => { project: (p: number[]) => number[] }[] } } | null)?._deck?.getViewports()[0];
    const describe = (t: DrawableTile, k: number) => {
      const m = t.mesh, a = m.startIndices[k], b = m.startIndices[k + 1];
      let lon = 0, lat = 0, top = -Infinity, foot = Infinity, w = Infinity, s = Infinity, e = -Infinity, n = -Infinity;
      for (let i = a; i < b; i++) {
        const x = m.positions[i * 3], y = m.positions[i * 3 + 1];
        lon += x; lat += y; top = Math.max(top, m.positions[i * 3 + 2]); foot = Math.min(foot, m.positions[i * 3 + 2]);
        w = Math.min(w, x); e = Math.max(e, x); s = Math.min(s, y); n = Math.max(n, y);
      }
      // (lon, lat): a point that is certainly ON the roof — the centre of the building's largest roof triangle. (The
      // mean of its vertices can lie outside an L-shaped building or in a courtyard, where a pick finds a neighbour.)
      let best = -1;
      for (let q = 0; q + 2 < m.indices.length; q += 3) {
        const i = m.indices[q], j = m.indices[q + 1], l = m.indices[q + 2];
        if (i < a || i >= b) continue;
        if (m.positions[i * 3 + 2] < top - 0.01 || m.positions[j * 3 + 2] < top - 0.01 || m.positions[l * 3 + 2] < top - 0.01) continue;
        const area = Math.abs((m.positions[j * 3] - m.positions[i * 3]) * (m.positions[l * 3 + 1] - m.positions[i * 3 + 1]) - (m.positions[l * 3] - m.positions[i * 3]) * (m.positions[j * 3 + 1] - m.positions[i * 3 + 1]));
        if (area > best) { best = area; lon = (m.positions[i * 3] + m.positions[j * 3] + m.positions[l * 3]) / 3; lat = (m.positions[i * 3 + 1] + m.positions[j * 3 + 1] + m.positions[l * 3 + 1]) / 3; }
      }
      if (best < 0) { lon /= b - a; lat /= b - a; }
      const row = readBuilding(t.id, t.columns, k);
      return { tileId: t.id, index: k, ref: row?.properties.buildingRef ?? null, kind: row?.ref.kind ?? null, lon, lat, top, foot, bbox: [w, s, e, n], drawnBaseM: row?.properties.drawnBaseM ?? null,
               geoidUndulationM: row?.properties.geoidUndulationM ?? null,
               heightKind: row?.properties.heightKind ?? null, heightM: row?.properties.heightM ?? null, baseElevationM: row?.properties.baseElevationM ?? null };
    };
    (window as unknown as { __twin3dE2E?: unknown }).__twin3dE2E = {
      stats: () => ({ ...(streamRef.current?.stats() ?? {}), settled: streamRef.current?.settled() ?? false, usableAt: usable.current,
                      terrain: !!mapRef.current?.getTerrain(), mapLoaded: !!mapRef.current?.loaded(),
                      terrainMeshFitted: !!(mapRef.current as unknown as { terrain?: { __twinFitted?: boolean } } | null)?.terrain?.__twinFitted,
                      layers: layerCount.current }),
      camera: () => { const m = mapRef.current; return m ? { center: m.getCenter().toArray(), zoom: m.getZoom(), pitch: m.getPitch(), bearing: m.getBearing() } : null; },
      buildings: (limit = 50) => (streamRef.current?.tiles() ?? []).flatMap((t) => Array.from({ length: Math.min(t.mesh.count, limit) }, (_, k) => describe(t, k))),
      find: (ref: string) => { for (const t of streamRef.current?.tiles() ?? []) { const k = indexOfRef(t.columns, ref); if (k >= 0) return describe(t, k); } return null; },
      project: (lon: number, lat: number, h: number) => { const p = viewport()?.project([lon, lat, h]); return p ? { x: p[0], y: p[1] } : null; },
      // `radius` 0 = what a click at that pixel selects (the click handler picks the exact pixel); the default 1
      // tolerates a one-pixel miss and is for locating a building, not for predicting a click
      pickAt: (x: number, y: number, radius = 1) => {
        try {
          const hit = overlayRef.current?.pickObject({ x, y, radius });
          const id = hit?.layer?.id.startsWith(LAYER_PREFIX) ? hit.layer.id.slice(LAYER_PREFIX.length) : null;
          const t = id ? streamRef.current?.tile(id) : undefined;
          return t && hit && hit.index >= 0 ? readBuilding(t.id, t.columns, hit.index)?.properties.buildingRef ?? null : null;
        } catch { return null; }
      },
      terrainElevation: (lon: number, lat: number) => mapRef.current?.queryTerrainElevation([lon, lat]) ?? null,
      // where MapLibre itself puts a ground position on screen (on the terrain surface when there is terrain)
      groundPoint: (lon: number, lat: number) => { const p = mapRef.current?.project([lon, lat]); return p ? { x: p.x, y: p.y } : null; },
      jumpTo: (o: maplibregl.JumpToOptions) => mapRef.current?.jumpTo(o),
      easeTo: (o: maplibregl.EaseToOptions) => mapRef.current?.easeTo(o),
      flyTo: (o: maplibregl.FlyToOptions) => mapRef.current?.flyTo(o),
      selected: () => selected.current.ref,
      map: () => mapRef.current,
      deck: () => (overlayRef.current as unknown as { _deck?: unknown } | null)?._deck ?? null,
    };
    return () => { delete (window as unknown as { __twin3dE2E?: unknown }).__twin3dE2E; };
  }, []);

  return <div ref={el} className="h-full w-full" data-testid="twin3d-map" aria-label="3D scene of buildings over the terrain" />;
}
