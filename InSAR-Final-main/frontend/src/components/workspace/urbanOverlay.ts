/**
 * What the M11 urban analysis panel draws on the city map: shadow outlines, separation lines, the analysed area and point —
 * each its own GeoJSON source and layers in the SAME MapLibre map (the pattern of StreetExplorer's street trace;
 * nothing is added to the deck.gl scene, no other renderer). Draped over the terrain by MapLibre like every style layer.
 *
 * The workspace replaces the map's style when layers or the theme change (WorkspaceMap: map.setStyle), which removes
 * every source that is not part of it: `keepUrbanOverlay` draws the current data again when that happens.
 */
import type { GeoCollection } from "../../lib/workspace/urbanAnalysis";

export const URBAN_SHADOW_SOURCE = "m11-urban-shadows";
export const URBAN_SHADOW_FILL = "m11-urban-shadows-fill";
export const URBAN_SHADOW_LINE = "m11-urban-shadows-outline";
export const URBAN_SEPARATION_SOURCE = "m11-urban-separation";
export const URBAN_SEPARATION_LINE = "m11-urban-separation-line";
export const URBAN_POINT_SOURCE = "m11-urban-point";
export const URBAN_POINT_LAYER = "m11-urban-point-circle";
export const URBAN_AREA_SOURCE = "m11-urban-area";
export const URBAN_AREA_LINE = "m11-urban-area-outline";

type MapEvent = { lngLat: { lng: number; lat: number } };
/** The subset of the MapLibre map the panel uses (so tests can hand in a stand-in). */
export interface UrbanMap {
  on(type: string, fn: (e: MapEvent) => void): unknown;
  off(type: string, fn: (e: MapEvent) => void): unknown;
  getSource(id: string): { setData(d: unknown): void } | undefined;
  addSource(id: string, s: unknown): unknown;
  getLayer(id: string): unknown;
  addLayer(l: unknown): unknown;
  removeLayer(id: string): unknown;
  removeSource(id: string): unknown;
  getCanvas?(): { style: { cursor: string } };
}

export interface UrbanOverlayData {
  shadows: GeoCollection | null;
  separation: GeoCollection | null;
  point: [number, number] | null;
  /** The analysed (or about to be analysed) box: west, south, east, north. */
  area: readonly [number, number, number, number] | null;
}
export const NO_URBAN_OVERLAY: UrbanOverlayData = { shadows: null, separation: null, point: null, area: null };

const SETS: { source: string; layers: { id: string; spec: Record<string, unknown> }[] }[] = [
  { source: URBAN_AREA_SOURCE, layers: [
    { id: URBAN_AREA_LINE, spec: { type: "line", paint: { "line-color": "#22d3ee", "line-width": 1.5, "line-dasharray": [3, 2] } } },
  ] },
  { source: URBAN_SHADOW_SOURCE, layers: [
    { id: URBAN_SHADOW_FILL, spec: { type: "fill", paint: { "fill-color": "#0b1020", "fill-opacity": 0.45 } } },
    { id: URBAN_SHADOW_LINE, spec: { type: "line", paint: { "line-color": "#93c5fd", "line-width": 1.2, "line-opacity": 0.9 } } },
  ] },
  { source: URBAN_SEPARATION_SOURCE, layers: [
    { id: URBAN_SEPARATION_LINE, spec: { type: "line", paint: { "line-color": "#f59e0b", "line-width": 2.5, "line-dasharray": [2, 1.5] } } },
  ] },
  { source: URBAN_POINT_SOURCE, layers: [
    { id: URBAN_POINT_LAYER, spec: { type: "circle", paint: { "circle-radius": 6, "circle-color": "#22d3ee", "circle-stroke-color": "#ffffff", "circle-stroke-width": 2 } } },
  ] },
];

function dataOf(d: UrbanOverlayData, source: string): GeoCollection | null {
  if (source === URBAN_SHADOW_SOURCE) return d.shadows && d.shadows.features.length > 0 ? d.shadows : null;
  if (source === URBAN_SEPARATION_SOURCE) return d.separation && d.separation.features.length > 0 ? d.separation : null;
  if (source === URBAN_AREA_SOURCE) {
    if (!d.area) return null;
    const [w, s, e, n] = d.area;
    return { type: "FeatureCollection", features: [{ type: "Feature", properties: {}, geometry: { type: "LineString", coordinates: [[w, s], [e, s], [e, n], [w, n], [w, s]] } }] };
  }
  return d.point ? { type: "FeatureCollection", features: [{ type: "Feature", geometry: { type: "Point", coordinates: d.point }, properties: {} }] } : null;
}

function removeSet(map: UrbanMap, set: (typeof SETS)[number]): void {
  try {
    for (const l of set.layers) if (map.getLayer(l.id)) map.removeLayer(l.id);
    if (map.getSource(set.source)) map.removeSource(set.source);
  } catch { /* already gone with the style */ }
}

/** Make the map show exactly `d`: what is in it is drawn (or updated), what is not is removed. */
export function drawUrban(map: UrbanMap, d: UrbanOverlayData): void {
  for (const set of SETS) {
    const data = dataOf(d, set.source);
    if (!data) { removeSet(map, set); continue; }
    try {
      const src = map.getSource(set.source);
      if (src) src.setData(data);
      else map.addSource(set.source, { type: "geojson", data });
      for (const l of set.layers) if (!map.getLayer(l.id)) map.addLayer({ id: l.id, source: set.source, ...l.spec });
    } catch { /* the style is being replaced: drawn again when it has settled (keepUrbanOverlay) */ }
  }
}

export function eraseUrban(map: UrbanMap): void {
  for (const set of SETS) removeSet(map, set);
}

/** Does the map hold everything `d` asks for? */
export function urbanDrawn(map: UrbanMap, d: UrbanOverlayData): boolean {
  try { return SETS.every((set) => !dataOf(d, set.source) || (!!map.getSource(set.source) && set.layers.every((l) => !!map.getLayer(l.id)))); }
  catch { return false; }
}

/**
 * Keep the overlay on the map across style replacements: whenever the style settles and something is missing, it is
 * drawn again from `current()`. Returns the function that stops it.
 */
export function keepUrbanOverlay(map: UrbanMap, current: () => UrbanOverlayData): () => void {
  const again = () => { const d = current(); if (!urbanDrawn(map, d)) drawUrban(map, d); };
  map.on("styledata", again);
  map.on("idle", again);
  return () => { map.off("styledata", again); map.off("idle", again); };
}
