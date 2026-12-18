/**
 * The one WebGL scene of the city workspace: MapLibre (camera, terrain, the basemap's roads / water / vegetation) +
 * deck.gl (the twin's 3D buildings, and whatever analysis layers the workspace hands in) — ADR-0007.
 *
 *   terrain    MapLibre's own terrain over the Terrarium tiles of the twin API (the Copernicus GLO-30 surface model),
 *              shaded, optionally tinted by elevation (lib/workspace/mapStyle);
 *   basemap    the installed vector archive, when there is one: its layers follow the workspace's layer states;
 *   buildings  OGC 3D Tiles streamed by lib/twin3d/tileStream and drawn tile by tile as pre-triangulated meshes
 *              (deck.gl SolidPolygonLayer in binary mode, 64-bit lon/lat/height positions): the GLB's own triangles,
 *              no client-side extrusion;
 *   overlay    deck.gl layers of the workspace (the InSAR study area), drawn in the same scene, on the same terrain;
 *   shops      a cart marker (DOM) over every building that holds shops, kept over the building's roof as the camera
 *              moves (placed after every deck.gl frame from the frame's own viewport; nothing is requested per frame);
 *   picking    deck.gl returns the tile's layer and the BUILDING index; the building's row of tile metadata gives
 *              its reference (lib/twin3d/identity). Nothing is resolved by position, list order or guesswork.
 *
 * The scene works with whatever is there: without the twin it is a flat map of the basemap and the study area;
 * without a basemap it is terrain and buildings. Every request to the twin carries the session
 * (lib/twinApi.twinFetch); a 401 ends the session for the whole client.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import maplibregl from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
import { Protocol } from "pmtiles";
import { MapboxOverlay } from "@deck.gl/mapbox";
import { SolidPolygonLayer } from "@deck.gl/layers";
import { twinFetch, type Scene3D } from "../../lib/twinApi";
import { takePrefetched, terrainTileUrl } from "../../lib/twin3d/terrainPrefetch";
import { viewGeometry } from "../../lib/twin3d/geodesy";
import { heightColourKind, indexOfRef, readBuilding, type PickedBuilding } from "../../lib/twin3d/identity";
import { colourTile } from "../../lib/twin3d/mesh";
import { E2E_HOOKS, twin3dOptions } from "../../lib/twin3d/options";
import { fitTerrainMesh } from "../../lib/twin3d/terrainMesh";
import type { DrawableTile, StreamStats, TileSource } from "../../lib/twin3d/tileStream";
import type { BasemapInfo } from "../../lib/workspace/basemap";
import type { Bbox } from "../../lib/workspace/cities";
import type { LayerStates } from "../../lib/workspace/layers";
import { IDENTITY_FILL_LAYER, INFRA_PICK_LAYERS, TERRAIN_PROTOCOL, buildStyle, describeStyle, type IdentityCollection } from "../../lib/workspace/mapStyle";
import type { InfraCollection } from "../../lib/workspace/infrastructure";
import { BUILDING_RGB, SELECTED_RGB, type Theme } from "../../lib/workspace/palette";
import { ShopCartButton } from "./BuildingShops";
import { spreadOffsets } from "../../lib/workspace/commerceDiscovery";
import { insarDeckLayers } from "./insarDeckLayers";
import type { InsarOverlay } from "./insarOverlay";

export const INITIAL_PITCH = 60;
export const INITIAL_BEARING = -20;
const LAYER_PREFIX = "twin3d-buildings:";
const MIN_ZOOM = 9;
const MAX_ZOOM = 19;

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

let pmtilesUsers = 0;
function usePmtilesProtocol(): () => void {
  if (pmtilesUsers++ === 0) maplibregl.addProtocol("pmtiles", new Protocol().tile);
  return () => { if (--pmtilesUsers === 0) maplibregl.removeProtocol("pmtiles"); };
}

export interface ViewReport { center: [number, number]; zoom: number; pitch: number; bearing: number; bbox: Bbox; km2: number }
/** A twin building that holds shops: where its roof is, and how many shops. */
export interface ShopMarker { wspId: string; lon: number; lat: number; top: number; count: number;
  /** WP-C11: a DEVELOPMENT building identity (labelled on the marker); the building of the shop selected in the list. */
  development?: boolean; selected?: boolean }
/** A point on the ground that is NOT a building marker: an unlinked shop's own published point ("shop"), or — in a
 *  development build only — a SIMULATED development placement ("simulated"), which is labelled as such. */
export interface ShopPoint { id: string; kind: "shop" | "simulated"; lon: number; lat: number; label: string;
  /** WP-C11: the shop's synthetic provenance when it is not positively genuine; the shop selected in the list. */
  provenance?: "development" | "unknown" | null; selected?: boolean }
export interface SceneHandle { map: maplibregl.Map; overlay: MapboxOverlay }

export interface WorkspaceMapProps {
  /** What the twin serves; null when it did not answer (the scene is then flat and has no 3D buildings). */
  scene: Scene3D | null;
  /** The scene's building-tile stream — already running: it was started when the scene became known (sceneStream.ts). */
  stream: TileSource | null;
  basemap: BasemapInfo | null;
  theme: Theme;
  layerStates: LayerStates;
  dimension: "3d" | "2d";
  /** Where the scene opens (a place linked in the URL, the selected city or study area). Read once per scene. */
  start: { center: [number, number]; zoom: number };
  selectedRef: string | null;
  goTo: { center: [number, number]; zoom: number; n: number } | null;
  retry: number;
  /** What the workspace draws with the buildings: the InSAR study area and its overlays, as plain data
   *  (insarOverlay.ts) — the deck.gl layers are made here, in the map's chunk. */
  overlay: InsarOverlay | null;
  getTooltip?: (info: { layer?: { id?: string } | null; object?: unknown; index?: number }) => { text: string } | null;
  /** Cart markers over the twin buildings that hold shops (null: none are drawn). */
  shopMarkers?: readonly ShopMarker[] | null;
  onShopMarker?: (wspId: string) => void;
  /** Ground points of unlinked shops (and, in development, simulated placements) — never building markers. */
  shopPoints?: readonly ShopPoint[] | null;
  onShopPoint?: (p: ShopPoint) => void;
  /** Footprints of registered identities in view (the "identities" layer), or null. */
  identities: IdentityCollection | null;
  /** Public infrastructure records in view (admitted C0 records only — lib/workspace/infrastructure.ts), or null. */
  infrastructure?: InfraCollection | null;
  /** A click on an infrastructure record: its permanent identifier (the workspace checks it against its registry). */
  onInfrastructure?: (wspId: string) => void;
  onPick: (b: PickedBuilding | null) => void;
  onResolved: (b: PickedBuilding | null) => void;
  onStats: (s: StreamStats) => void;
  onView?: (v: ViewReport) => void;
  onIdentity?: (wspId: string) => void;
  /** The live map and overlay, for hooks that need a render-buffer pick; null when the scene is torn down. */
  onScene?: (handle: SceneHandle | null) => void;
}

export function WorkspaceMap({
  scene, stream, basemap, theme, layerStates, dimension, start, selectedRef, goTo, retry, overlay, getTooltip, identities, infrastructure = null,
  shopMarkers = null, onShopMarker, shopPoints = null, onShopPoint, onPick, onResolved, onStats, onView, onIdentity, onInfrastructure, onScene,
}: WorkspaceMapProps) {
  const el = useRef<HTMLDivElement>(null);
  const overlayLayers = useMemo(() => insarDeckLayers(overlay), [overlay]);
  const mapRef = useRef<maplibregl.Map | null>(null);
  const overlayRef = useRef<MapboxOverlay | null>(null);
  const streamRef = useRef<TileSource | null>(null);
  const layerData = useRef(new Map<string, { key: string; data: unknown }>());
  // ---- shop markers: DOM nodes placed over their roofs after every frame -----------------------------------------
  const markerEls = useRef(new Map<string, HTMLDivElement>());
  const markersRef = useRef(shopMarkers);
  markersRef.current = shopMarkers;
  const pointEls = useRef(new Map<string, HTMLDivElement>());
  const pointsRef = useRef(shopPoints);
  pointsRef.current = shopPoints;
  const placeMarkers = useCallback(() => {
    const map = mapRef.current;
    if (!map) return;
    const { clientWidth: w, clientHeight: h } = map.getContainer();
    const inside = (p: number[] | null): p is number[] => !!p && Number.isFinite(p[0]) && Number.isFinite(p[1]) && p[0] > -40 && p[0] < w + 40 && p[1] > -40 && p[1] < h + 60;
    const list = markersRef.current;
    if (list && list.length > 0) {
      const vp = (overlayRef.current as unknown as { _deck?: { getViewports?: () => { project: (p: number[]) => number[] }[] } } | null)?._deck?.getViewports?.()[0];
      const shown: { id: string; x: number; y: number }[] = [];
      for (const m of list) {
        let p: number[] | null = null;
        try { p = vp ? vp.project([m.lon, m.lat, m.top]) : null; } catch { p = null; }
        if (!p) { const q = map.project([m.lon, m.lat]); p = [q.x, q.y]; }
        const node = markerEls.current.get(m.wspId);
        if (!node) continue;
        if (inside(p)) shown.push({ id: m.wspId, x: p[0], y: p[1] }); else node.style.display = "none";
      }
      // neighbouring buildings: each marker keeps its own button, spread so each can be pointed at / tapped
      const offsets = spreadOffsets(shown);
      for (const { id, x, y } of shown) {
        const node = markerEls.current.get(id)!;
        const [dx, dy] = offsets.get(id) ?? [0, 0];
        node.style.display = "";
        node.dataset.spread = dx || dy ? "yes" : "no";
        node.style.transform = `translate(${(x + dx).toFixed(1)}px, ${(y + dy).toFixed(1)}px) translate(-50%, calc(-100% - 12px))`;
      }
    }
    const points = pointsRef.current;
    if (points && points.length > 0) {
      for (const pt of points) {
        const node = pointEls.current.get(pt.id);
        if (!node) continue;
        const q = map.project([pt.lon, pt.lat]);
        const p = [q.x, q.y];
        node.style.display = inside(p) ? "" : "none";
        if (inside(p)) node.style.transform = `translate(${p[0].toFixed(1)}px, ${p[1].toFixed(1)}px) translate(-50%, -50%)`;
      }
    }
  }, []);
  useEffect(() => { placeMarkers(); }, [shopMarkers, shopPoints, placeMarkers]);
  const usable = useRef<number | null>(null);
  const layerCount = useRef(0);
  const camera = useRef<{ center: [number, number]; zoom: number; pitch: number; bearing: number } | null>(null);
  const [version, setVersion] = useState(0);
  const cb = useRef({ onPick, onResolved, onStats, onView, onIdentity, onInfrastructure, onScene });
  cb.current = { onPick, onResolved, onStats, onView, onIdentity, onInfrastructure, onScene };
  const selected = useRef<{ ref: string | null; tileId: string | null; index: number }>({ ref: null, tileId: null, index: -1 });
  const terrain = scene?.terrain ?? null;
  const styleInput = { theme, basemap, terrain, layers: layerStates, identities, infrastructure };
  const styleRef = useRef(styleInput);
  styleRef.current = styleInput;
  const dimensionRef = useRef(dimension);
  dimensionRef.current = dimension;
  const startRef = useRef(start);
  startRef.current = start;
  /** The view mode the live map's camera is in. */
  const applied = useRef<"3d" | "2d">(dimension);

  // ---- map, overlay, stream ------------------------------------------------------------------------------------------
  useEffect(() => {
    if (!el.current) return;
    const hasTerrain = !!(terrain?.available && terrain.tiles);
    if (hasTerrain && terrain) registerTerrainProtocol(terrain);
    const releasePmtiles = usePmtilesProtocol();
    // the camera of the scene this one replaces (the twin answered late, or was asked again), else where it opens
    const at = camera.current ?? { ...startRef.current, pitch: dimensionRef.current === "2d" ? 0 : INITIAL_PITCH, bearing: dimensionRef.current === "2d" ? 0 : INITIAL_BEARING };
    const map = new maplibregl.Map({
      container: el.current, style: buildStyle(styleRef.current), center: at.center, zoom: at.zoom, pitch: at.pitch, bearing: at.bearing,
      maxPitch: 75, maxZoom: MAX_ZOOM, minZoom: Math.max(MIN_ZOOM, (terrain?.min_zoom ?? 8) + 1), attributionControl: false,
    });
    mapRef.current = map;
    applied.current = at.pitch === 0 ? "2d" : dimensionRef.current;
    map.on("error", () => { /* a failed tile is not fatal: the relief or the basemap is simply missing there */ });
    if (hasTerrain && terrain && twin3dOptions().fitTerrainMesh) {
      // the terrain mesh at the density of the elevation data (lib/twin3d/terrainMesh): fitted when MapLibre has
      // made its terrain — before its first frame — and again should the terrain be made anew
      const fit = () => { fitTerrainMesh(map as unknown as { terrain?: unknown }, terrain.max_zoom ?? 12, terrain.tile_size ?? 256); };
      map.on("terrain", fit);
      map.on("styledata", fit);
    }
    const overlay = new MapboxOverlay({
      interleaved: false, layers: [],
      onAfterRender: () => placeMarkers(),
      onClick: (info: { layer?: { id: string } | null; index: number; x: number; y: number }) => {
        const tileId = info.layer?.id.startsWith(LAYER_PREFIX) ? info.layer.id.slice(LAYER_PREFIX.length) : null;
        const tile = tileId ? streamRef.current?.tile(tileId) : undefined;
        if (tile && info.index >= 0) { cb.current.onPick(readBuilding(tile.id, tile.columns, info.index)); return; }
        // no building under the pointer: an infrastructure record, a registered identity's footprint, or nothing
        const infraLayers = INFRA_PICK_LAYERS.filter((id) => map.getLayer(id));
        if (infraLayers.length > 0 && Number.isFinite(info.x) && Number.isFinite(info.y)) {
          const wspId = map.queryRenderedFeatures([info.x, info.y], { layers: infraLayers })[0]?.properties?.wsp_id;
          if (typeof wspId === "string" && wspId) { cb.current.onInfrastructure?.(wspId); return; }
        }
        if (map.getLayer(IDENTITY_FILL_LAYER) && Number.isFinite(info.x) && Number.isFinite(info.y)) {
          const hit = map.queryRenderedFeatures([info.x, info.y], { layers: [IDENTITY_FILL_LAYER] })[0];
          const wspId = hit?.properties?.wsp_id;
          if (typeof wspId === "string" && wspId) { cb.current.onIdentity?.(wspId); return; }
        }
        cb.current.onPick(null);
      },
    } as never);
    overlayRef.current = overlay;
    map.addControl(overlay as unknown as maplibregl.IControl);
    map.addControl(new maplibregl.NavigationControl({ visualizePitch: true }), "bottom-right");
    cb.current.onScene?.({ map, overlay });

    streamRef.current = stream;
    stream?.setOnChange(() => setVersion((v) => v + 1));

    let frame = 0;
    const follow = () => {
      frame = 0;
      if (!stream) return;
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
    const schedule = () => { if (!frame) frame = requestAnimationFrame(follow); };
    const report = () => {
      const c = map.getCenter();
      camera.current = { center: [c.lng, c.lat], zoom: map.getZoom(), pitch: map.getPitch(), bearing: map.getBearing() };
      if (!cb.current.onView) return;
      const { clientWidth: cw, clientHeight: ch } = map.getContainer();
      const g = viewGeometry({ center: [c.lng, c.lat], zoom: map.getZoom(), pitch: map.getPitch(), bearing: map.getBearing(), width: cw || 1, height: ch || 1,
                               fovy: (map.getVerticalFieldOfView() * Math.PI) / 180 });
      const [w, s, e, n] = g.box;
      const midLat = ((s + n) / 2) * (Math.PI / 180);
      cb.current.onView({ ...camera.current, bbox: [w, s, e, n], km2: (e - w) * 111.32 * Math.cos(midLat) * (n - s) * 110.57 });
    };
    map.on("move", schedule);
    map.on("load", schedule);
    map.on("moveend", report);
    map.on("load", report);
    map.on("idle", () => setVersion((v) => v + 1));
    // the map measures its container once: follow it when panels collapse, the sheet moves or the map goes fullscreen
    const resize = new ResizeObserver(() => map.resize());
    resize.observe(el.current);
    setVersion((v) => v + 1);                               // draw what the stream already has
    return () => {
      if (frame) cancelAnimationFrame(frame);
      resize.disconnect();
      stream?.setOnChange(() => {});                        // the stream belongs to the workspace, not to the map
      cb.current.onScene?.(null);
      map.remove();
      releasePmtiles();
      if (hasTerrain) maplibregl.removeProtocol(TERRAIN_PROTOCOL);
      mapRef.current = null; overlayRef.current = null; streamRef.current = null;
      layerData.current.clear();
      usable.current = null;
    };
  }, [terrain, stream, placeMarkers]);

  // ---- the style follows the layer states, the theme and what is installed -----------------------------------------
  const styleKey = JSON.stringify([theme, basemap?.available ? [basemap.url, [...basemap.layers]] : null, layerStates, identities ? identities.features.length : -1,
                                   infrastructure ? infrastructure.features.length : -1]);
  const identitiesRef = useRef(identities);
  const infrastructureRef = useRef(infrastructure);
  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;
    map.setStyle(buildStyle(styleRef.current));
    identitiesRef.current = styleRef.current.identities;
    infrastructureRef.current = styleRef.current.infrastructure;
  }, [styleKey, terrain]);
  useEffect(() => {                                         // the same count of other records: only the data changed
    const map = mapRef.current;
    if (!map || infrastructureRef.current === infrastructure) return;
    infrastructureRef.current = infrastructure;
    map.setStyle(buildStyle(styleRef.current));
  }, [infrastructure]);
  useEffect(() => {                                         // the same count of other identities: only the data changed
    const map = mapRef.current;
    if (!map || identitiesRef.current === identities) return;
    identitiesRef.current = identities;
    map.setStyle(buildStyle(styleRef.current));
  }, [identities]);

  // ---- 2D / 3D: one scene, two ways of looking at it ---------------------------------------------------------------
  // (The camera is moved only when the mode really changes: a move while the terrain is still arriving would freeze
  // the ground level the camera stands on — MapLibre does not follow the terrain during a camera animation.)
  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;
    const flat = dimension === "2d";
    for (const h of [map.dragRotate, map.touchPitch] as { enable: () => void; disable: () => void }[]) (flat ? h.disable() : h.enable());
    if (flat) { map.touchZoomRotate.disableRotation(); map.keyboard.disableRotation(); }
    else { map.touchZoomRotate.enableRotation(); map.keyboard.enableRotation(); }
    if (applied.current === dimension) return;              // the scene opened in this mode already
    applied.current = dimension;
    const still = typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    map.easeTo({ pitch: flat ? 0 : INITIAL_PITCH, bearing: flat ? 0 : INITIAL_BEARING, duration: still ? 0 : 700, essential: true });
  }, [dimension, terrain, stream]);

  useEffect(() => {
    if (!goTo) return;
    const map = mapRef.current;
    if (!map) return;
    const flat = dimensionRef.current === "2d";
    const to = { center: goTo.center, zoom: goTo.zoom, pitch: flat ? 0 : INITIAL_PITCH, bearing: flat ? 0 : map.getBearing() };
    // a visitor who prefers reduced motion is taken there at once, not flown there
    if (typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches) map.jumpTo(to);
    else map.flyTo({ ...to, essential: true });
  }, [goTo]);
  useEffect(() => { if (retry) streamRef.current?.retry(); }, [retry]);

  // ---- layers, selection, status -------------------------------------------------------------------------------------
  const showBuildings = layerStates.twinBuildings?.on ?? true;
  useEffect(() => {
    const stream = streamRef.current, overlay = overlayRef.current, map = mapRef.current;
    if (!overlay || !map) return;
    if (!stream) {
      overlay.setProps({ layers: overlayLayers as never, getTooltip: getTooltip as never });
      layerCount.current = 0;
      return;
    }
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
    const colours = BUILDING_RGB[theme];
    const layers = held.map((t) => {
      const chosen = t.id === sel.tileId ? sel.index : -1;
      const key = `${chosen}|${theme}`;
      let cached = layerData.current.get(t.id);
      if (!cached || cached.key !== key) {
        const kinds = t.columns.height_kind as string[] | undefined;
        const rgba = colourTile(t.mesh, (k) => (k === chosen ? SELECTED_RGB : heightColourKind(kinds?.[k]) === "stated" ? colours.stated : colours.unknown));
        // every building of the tile is drawn: InSAR never clips, replaces or hides the twin's geometry
        cached = { key, data: { length: t.mesh.count, startIndices: t.mesh.startIndices,
                                attributes: { getPolygon: { value: t.mesh.positions, size: 3 }, indices: { value: t.mesh.indices, size: 1 },
                                              getFillColor: { value: rgba, size: 4 } } } };
        layerData.current.set(t.id, cached);
      }
      return new SolidPolygonLayer({ id: LAYER_PREFIX + t.id, data: cached.data, _normalize: false, extruded: false, filled: true,
                                     positionFormat: "XYZ", pickable: true, visible: showBuildings && shown.has(t.id),
                                     parameters: { depthCompare: "less-equal", depthWriteEnabled: true } } as never);
    });
    const live = new Set(held.map((t) => t.id));
    for (const id of layerData.current.keys()) if (!live.has(id)) layerData.current.delete(id);
    overlay.setProps({ layers: [...layers, ...overlayLayers] as never, getTooltip: getTooltip as never });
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
  }, [version, selectedRef, overlayLayers, getTooltip, theme, showBuildings, terrain, stream]);

  /* e2e hook (see E2E_HOOKS): lets a browser test read what was really streamed and drawn, where a building is on
   * screen, what a pick at a pixel resolves to, and which layers of the style are visible. Tree-shaken out of a
   * normal production build. */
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
      /** What deck.gl draws at a pixel, whichever layer it belongs to: `{ layer, index }` or null. */
      pickAny: (x: number, y: number, radius = 1) => {
        try { const hit = overlayRef.current?.pickObject({ x, y, radius }); return hit?.layer ? { layer: hit.layer.id, index: hit.index } : null; } catch { return null; }
      },
      terrainElevation: (lon: number, lat: number) => mapRef.current?.queryTerrainElevation([lon, lat]) ?? null,
      // where MapLibre itself puts a ground position on screen (on the terrain surface when there is terrain)
      groundPoint: (lon: number, lat: number) => { const p = mapRef.current?.project([lon, lat]); return p ? { x: p.x, y: p.y } : null; },
      jumpTo: (o: maplibregl.JumpToOptions) => mapRef.current?.jumpTo(o),
      easeTo: (o: maplibregl.EaseToOptions) => mapRef.current?.easeTo(o),
      flyTo: (o: maplibregl.FlyToOptions) => mapRef.current?.flyTo(o),
      selected: () => selected.current.ref,
      /** The style's drawn layers as the MAP holds them now: the workspace layer each belongs to, the layers it also
       *  needs, whether it is visible, and the current value of every paint property its opacity control drives. */
      styleLayers: () => { const m = mapRef.current; if (!m) return [];
        return describeStyle(m.getStyle()).map((l) => ({ ...l, paint: Object.fromEntries(l.opacity.map((p) => [p, m.getPaintProperty(l.id, p)])) })); },
      /** How many features of a style layer are drawn in the view now (0 when the layer is hidden or has none here). */
      rendered: (layerId: string) => { const m = mapRef.current; return m && m.getLayer(layerId) ? m.queryRenderedFeatures({ layers: [layerId] }).length : 0; },
      overlayLayers: () => ((overlayRef.current as unknown as { _deck?: { props: { layers: { id: string; props: { visible?: boolean } }[] } } } | null)?._deck?.props.layers ?? [])
        .filter((l) => l.props.visible !== false).map((l) => l.id),
      map: () => mapRef.current,
      deck: () => (overlayRef.current as unknown as { _deck?: unknown } | null)?._deck ?? null,
    };
    return () => { delete (window as unknown as { __twin3dE2E?: unknown }).__twin3dE2E; };
  }, []);

  return (
    <div className="relative h-full w-full">
      <div ref={el} className="h-full w-full" data-testid="twin3d-map" data-dimension={dimension}
        aria-label="City map: terrain, buildings and the layers that are switched on" />
      {shopPoints && shopPoints.length > 0 && onShopPoint && (
        <div className="pointer-events-none absolute inset-0 z-[3] overflow-hidden" data-testid="shop-points">
          {shopPoints.map((pt) => (
            <div key={pt.id} className="absolute left-0 top-0" style={{ display: "none" }}
              ref={(node) => { if (node) pointEls.current.set(pt.id, node); else pointEls.current.delete(pt.id); }}>
              <button type="button" data-testid={pt.kind === "simulated" ? "simulated-placement" : "shop-point"} data-shop={pt.id}
                data-provenance={pt.kind === "simulated" ? "development" : pt.provenance ?? "none"} data-selected={pt.selected ? "yes" : "no"} aria-current={pt.selected ? "true" : undefined}
                aria-label={pt.kind === "simulated" ? `Simulated development placement: ${pt.label}` : `Shop (its own published location, not linked to a building)${pt.provenance === "development" ? " — development data" : pt.provenance === "unknown" ? " — provenance unavailable" : ""}: ${pt.label}`}
                title={pt.kind === "simulated" ? `SIMULATED DEVELOPMENT PLACEMENT — ${pt.label}` : `${pt.label} — the shop's own published location (not linked to a building)${pt.provenance === "development" ? " — DEVELOPMENT DATA" : pt.provenance === "unknown" ? " — provenance unavailable" : ""}`}
                onClick={(e) => { e.stopPropagation(); onShopPoint(pt); }} onPointerDown={(e) => e.stopPropagation()}
                className={`pointer-events-auto flex h-6 w-6 items-center justify-center rounded-full border-2 shadow shadow-black/50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-signal-cyan [@media(pointer:coarse)]:h-10 [@media(pointer:coarse)]:w-10 ${pt.kind === "simulated" ? "border-dashed border-fuchsia-300 bg-ink-950/80 text-[9px] font-bold text-fuchsia-200" : pt.provenance ? "border-dashed border-fuchsia-300 bg-emerald-700 text-[8px] font-bold text-white" : "border-white bg-emerald-600 text-[10px] text-white"} ${pt.selected ? "ring-4 ring-signal-cyan" : ""}`}>
                {pt.kind === "simulated" ? "SIM" : pt.provenance === "development" ? "DEV" : pt.provenance === "unknown" ? "?" : "●"}
              </button>
            </div>
          ))}
        </div>
      )}
      {shopMarkers && shopMarkers.length > 0 && onShopMarker && (
        <div className="pointer-events-none absolute inset-0 z-[3] overflow-hidden" data-testid="shop-carts">
          {shopMarkers.map((m) => (
            <div key={m.wspId} className="absolute left-0 top-0" style={{ display: "none" }}
              ref={(node) => { if (node) markerEls.current.set(m.wspId, node); else markerEls.current.delete(m.wspId); }}>
              <ShopCartButton wspId={m.wspId} count={m.count} onOpen={onShopMarker} development={m.development} selected={m.selected} />
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
