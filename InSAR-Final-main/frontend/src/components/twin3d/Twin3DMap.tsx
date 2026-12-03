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
import { twinFetch, twinUrl, type Scene3D } from "../../lib/twinApi";
import { initialCamera } from "../../lib/view";
import { HEIGHT_UNKNOWN, readBuilding, type PickedBuilding } from "../../lib/twin3d/identity";
import { colourTile, type Rgb } from "../../lib/twin3d/mesh";
import { TileStream, type LoadedTile, type StreamStats } from "../../lib/twin3d/tileStream";
import { INITIAL_BEARING, INITIAL_PITCH, PLACES, type Place } from "./places";

const UNKNOWN_HEIGHT: Rgb = [120, 134, 150];
const STATED_HEIGHT: Rgb = [214, 170, 96];
const SELECTED: Rgb = [34, 211, 238];
const LAYER_PREFIX = "twin3d-buildings:";
const TERRAIN_PROTOCOL = "twin-terrain";

/* The test / benchmark hook (window.__twin3dE2E) exists in a development build, and in a production build made with
 * VITE_TWIN_E2E_HOOKS=1 — the "bench build" the performance campaign measures (05 P-07: the bundle as shipped, plus
 * only this hook). A normal production build has neither. */
const E2E_HOOKS = import.meta.env.DEV || import.meta.env.VITE_TWIN_E2E_HOOKS === "1";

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
  const template = terrain.tiles ?? "";
  maplibregl.addProtocol(TERRAIN_PROTOCOL, async (params, abort) => {
    const m = /^[a-z-]+:\/\/(\d+)\/(\d+)\/(\d+)$/.exec(params.url);
    if (!m) throw new Error("bad terrain tile address");
    const [z, x, y] = [Number(m[1]), Number(m[2]), Number(m[3])];
    const [w, s, e, n] = tileBox(z, x, y);
    if (!extents.some((b) => b[0] <= e && b[2] >= w && b[1] <= n && b[3] >= s)) return { data: await flatTerrainTile() };
    const url = twinUrl(template.replace("{z}", String(z)).replace("{x}", String(x)).replace("{y}", String(y)));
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
  selectedRef: string | null;
  place: { place: Place; n: number } | null;
  retry: number;
  onPick: (b: PickedBuilding | null) => void;
  onResolved: (b: PickedBuilding | null) => void;
  onStats: (s: StreamStats) => void;
}

export function Twin3DMap({ scene, selectedRef, place, retry, onPick, onResolved, onStats }: Twin3DMapProps) {
  const el = useRef<HTMLDivElement>(null);
  const mapRef = useRef<maplibregl.Map | null>(null);
  const overlayRef = useRef<MapboxOverlay | null>(null);
  const streamRef = useRef<TileStream | null>(null);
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
    const place = PLACES.find((p) => scene.buildings.counties?.[p.key]) ?? PLACES[0];
    const linked = initialCamera();                       // `at=lon,lat[,zoom]`: a link to a place
    const start = { center: linked?.center ?? place.center, zoom: linked?.zoom ?? place.zoom };
    const map = new maplibregl.Map({
      container: el.current, style: styleFor(scene.terrain), center: start.center, zoom: start.zoom, pitch: INITIAL_PITCH,
      bearing: INITIAL_BEARING, maxPitch: 75, maxZoom: 19, minZoom: Math.max(8, (scene.terrain.min_zoom ?? 8) + 1), attributionControl: false,
    });
    mapRef.current = map;
    map.on("error", () => { /* a failed terrain tile is not fatal: the relief is simply missing there */ });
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

    const stream = new TileStream({
      rootUrl: twinUrl(scene.buildings.tileset),
      fetchJson: async (url, signal) => (await twinFetch(url, signal)).json(),
      fetchBinary: async (url, signal) => (await twinFetch(url, signal)).arrayBuffer(),
      onChange: () => setVersion((v) => v + 1),
      flatten: !hasTerrain,
    });
    streamRef.current = stream;

    let frame = 0;
    const camera = () => {
      frame = 0;
      // the camera itself (not the point it looks at): position and altitude above sea level, terrain included
      const tr = map.transform as unknown as { getCameraLngLat: () => maplibregl.LngLat; getCameraAltitude: () => number };
      const at = tr.getCameraLngLat();
      const b = map.getBounds();
      // the ground the view really covers: its four corners on the ground. A corner at or above the horizon (a steep
      // pitch) has no ground point: then only the box culls.
      const { clientWidth: cw, clientHeight: ch } = map.getContainer();
      const corners = ([[0, 0], [cw, 0], [cw, ch], [0, ch]] as [number, number][]).map((p) => map.unproject(p));
      const inBox = corners.every((c) => Number.isFinite(c.lng) && Number.isFinite(c.lat)
        && c.lng >= b.getWest() - 1e-9 && c.lng <= b.getEast() + 1e-9 && c.lat >= b.getSouth() - 1e-9 && c.lat <= b.getNorth() + 1e-9);
      stream.update({ lon: at.lng, lat: at.lat, height: tr.getCameraAltitude(), viewportHeight: ch || 1,
                      fovy: (map.getVerticalFieldOfView() * Math.PI) / 180, box: [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()],
                      footprint: inBox ? corners.map((c) => [c.lng, c.lat] as [number, number]) : null });
    };
    const schedule = () => { if (!frame) frame = requestAnimationFrame(camera); };
    map.on("move", schedule);
    map.on("load", schedule);
    map.on("idle", () => setVersion((v) => v + 1));
    stream.start().then(schedule).catch(() => setVersion((v) => v + 1));
    return () => {
      if (frame) cancelAnimationFrame(frame);
      stream.dispose();
      map.remove();
      if (hasTerrain) maplibregl.removeProtocol(TERRAIN_PROTOCOL);
      mapRef.current = null; overlayRef.current = null; streamRef.current = null;
      layerData.current.clear();
      usable.current = null;
    };
  }, [scene]);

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
        const k = (t.columns.building_ref as string[]).indexOf(selectedRef);
        if (k >= 0) { sel.tileId = t.id; sel.index = k; cb.current.onResolved(readBuilding(t.id, t.columns, k)); break; }
      }
    }

    const layers = tiles.map((t) => {
      const chosen = t.id === sel.tileId ? sel.index : -1;
      const key = String(chosen);
      let cached = layerData.current.get(t.id);
      if (!cached || cached.key !== key) {
        const kinds = t.columns.height_kind as string[];
        const colours = colourTile(t.mesh, (k) => (k === chosen ? SELECTED : kinds[k] === HEIGHT_UNKNOWN ? UNKNOWN_HEIGHT : STATED_HEIGHT));
        cached = { key, data: { length: t.mesh.count, startIndices: t.mesh.startIndices,
                                attributes: { getPolygon: { value: t.mesh.positions, size: 3 }, indices: { value: t.mesh.indices, size: 1 },
                                              getFillColor: { value: colours, size: 4 } } } };
        layerData.current.set(t.id, cached);
      }
      return new SolidPolygonLayer({ id: LAYER_PREFIX + t.id, data: cached.data, _normalize: false, extruded: false, filled: true,
                                     positionFormat: "XYZ", pickable: true, parameters: { depthCompare: "less-equal", depthWriteEnabled: true } } as never);
    });
    const live = new Set(tiles.map((t) => t.id));
    for (const id of layerData.current.keys()) if (!live.has(id)) layerData.current.delete(id);
    overlay.setProps({ layers });
    layerCount.current = layers.length;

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
    const describe = (t: LoadedTile, k: number) => {
      const m = t.mesh, a = m.startIndices[k], b = m.startIndices[k + 1];
      let lon = 0, lat = 0, top = -Infinity, foot = Infinity, w = Infinity, s = Infinity, e = -Infinity, n = -Infinity;
      for (let i = a; i < b; i++) {
        const x = m.positions[i * 3], y = m.positions[i * 3 + 1];
        lon += x; lat += y; top = Math.max(top, m.positions[i * 3 + 2]); foot = Math.min(foot, m.positions[i * 3 + 2]);
        w = Math.min(w, x); e = Math.max(e, x); s = Math.min(s, y); n = Math.max(n, y);
      }
      const row = readBuilding(t.id, t.columns, k);
      return { tileId: t.id, index: k, ref: row?.properties.buildingRef ?? null, kind: row?.ref.kind ?? null, lon: lon / (b - a), lat: lat / (b - a), top, foot, bbox: [w, s, e, n], drawnBaseM: row?.properties.drawnBaseM ?? null,
               heightKind: row?.properties.heightKind ?? null, heightM: row?.properties.heightM ?? null, baseElevationM: row?.properties.baseElevationM ?? null };
    };
    (window as unknown as { __twin3dE2E?: unknown }).__twin3dE2E = {
      stats: () => ({ ...(streamRef.current?.stats() ?? {}), settled: streamRef.current?.settled() ?? false, usableAt: usable.current,
                      terrain: !!mapRef.current?.getTerrain(), mapLoaded: !!mapRef.current?.loaded(),
                      layers: layerCount.current }),
      camera: () => { const m = mapRef.current; return m ? { center: m.getCenter().toArray(), zoom: m.getZoom(), pitch: m.getPitch(), bearing: m.getBearing() } : null; },
      buildings: (limit = 50) => (streamRef.current?.tiles() ?? []).flatMap((t) => Array.from({ length: Math.min(t.mesh.count, limit) }, (_, k) => describe(t, k))),
      find: (ref: string) => { for (const t of streamRef.current?.tiles() ?? []) { const k = (t.columns.building_ref as string[]).indexOf(ref); if (k >= 0) return describe(t, k); } return null; },
      project: (lon: number, lat: number, h: number) => { const p = viewport()?.project([lon, lat, h]); return p ? { x: p[0], y: p[1] } : null; },
      pickAt: (x: number, y: number) => {
        try {
          const hit = overlayRef.current?.pickObject({ x, y, radius: 1 });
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
