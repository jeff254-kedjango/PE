/**
 * The MapLibre style of the city workspace, built from what is really there:
 *
 *   terrain      the twin's Terrarium tiles (Copernicus GLO-30 surface model), when the twin serves them: the 3D
 *                surface itself, a hillshade, and an optional elevation tint — all three from the same elevation data;
 *   basemap      the installed PMTiles archive (Protomaps schema, OpenStreetMap data), when there is one: land use,
 *                vegetation, water, roads, building footprints, mapped trees and water points, labels.
 *
 * Every drawn layer carries the workspace layer it belongs to (`metadata.layer`), and is shown or hidden — and faded —
 * by that layer's state alone. Nothing is drawn that neither source holds: no source, no layer.
 *
 * The style is rebuilt and handed to `map.setStyle` whenever an input changes; MapLibre applies the difference.
 */
import type { StyleSpecification } from "maplibre-gl";
import type { Scene3D } from "../twinApi";
import type { BasemapInfo } from "./basemap";
import { BRIDGE_KIND_COLOUR, FAMILY_COLOUR, type InfraCollection } from "./infrastructure";
import type { LayerId, LayerStates } from "./layers";
import { ELEVATION_STOPS, PALETTE, type Theme } from "./palette";

export const TERRAIN_PROTOCOL = "twin-terrain";
export const DEM_SOURCE = "twin-dem";
export const BASEMAP_SOURCE = "basemap";
export const IDENTITY_SOURCE = "identities";
export const IDENTITY_FILL_LAYER = "identities-fill";
export const INFRA_SOURCE = "infrastructure";
/** The style layers a click on the map may select an infrastructure record from (each draws admitted C0 records only). */
export const INFRA_PICK_LAYERS = ["infra-bridges-line", "infra-bridges-fill", "infra-bridges-point", "infra-roads", "infra-dams-fill", "infra-dams-line",
  "infra-facilities-fill", "infra-facilities-point"] as const;

/** Footprints of registered identities (GeoJSON, EPSG:4326), each carrying its `wsp_id` and `status`. */
export interface IdentityCollection {
  type: "FeatureCollection";
  features: { type: "Feature"; geometry: { type: string; coordinates: unknown }; properties: { wsp_id: string; status: string; selected?: boolean } }[];
}

export interface StyleInput {
  theme: Theme;
  basemap: BasemapInfo | null;
  terrain: Scene3D["terrain"] | null;
  layers: LayerStates;
  /** Registered identities in view (the "identities" layer): drawn on the ground, draped over the terrain. */
  identities?: IdentityCollection | null;
  /** Public infrastructure records in view (lib/workspace/infrastructure.ts infraCollection — admitted C0 records only).
   *  Absent: no source and no layer (as for every other source). */
  infrastructure?: InfraCollection | null;
}

type Layer = Record<string, unknown>;
const zoomWidth = (...stops: number[]) => ["interpolate", ["exponential", 1.6], ["zoom"], ...stops];
const kindIn = (...kinds: string[]) => ["in", ["get", "kind"], ["literal", kinds]];
const isLine = ["==", ["geometry-type"], "LineString"];
const isPolygon = ["==", ["geometry-type"], "Polygon"];
const name = ["coalesce", ["get", "name:en"], ["get", "name"]];

export const GREEN_SPACE_KINDS = ["park", "garden", "grass", "golf_course", "pitch", "recreation_ground", "village_green", "playground", "cemetery",
  "allotments", "zoo", "dog_park", "meadow", "grassland"];
export const TREE_COVER_KINDS = ["wood", "forest"];
export const SCRUB_FARM_KINDS = ["scrub", "farmland", "orchard", "farmyard"];
export const PROTECTED_KINDS = ["nature_reserve", "national_park", "protected_area"];
export const WATER_BODY_KINDS = ["water", "lake", "ocean", "basin", "dock", "reservoir", "river", "swimming_pool"];
export const WATERWAY_KINDS = ["river", "stream", "canal"];
export const DRAIN_KINDS = ["drain", "ditch"];
/** Point kinds of the archive's `pois` layer that are drinking-water points. (The installed archive holds
 *  drinking_water, water_point and fountain; wells, towers and works are not in it and are not claimed.) */
export const WATER_POINT_KINDS = ["drinking_water", "water_point", "fountain"];
/** Individually mapped trees: POINT features — a different thing from the woodland / forest POLYGONS of tree cover. */
export const TREE_POINT_KINDS = ["tree"];
export const RESIDENTIAL_KINDS = ["residential"];
export const DEVELOPED_KINDS = ["industrial", "commercial", "railway", "aerodrome", "military", "pier"];
export const INSTITUTIONAL_KINDS = ["school", "university", "college", "hospital", "kindergarten"];
export const SAND_KINDS = ["beach", "sand"];
/** The zoom from which the archive carries point features (trees, water points) and open drains: its deepest level.
 *  Read from the installed archive (max zoom 15): at 14 and below these kinds are absent from its tiles. */
export const POINT_MIN_ZOOM = 15;
export const DRAIN_MIN_ZOOM = 15;

export function buildStyle({ theme, basemap, terrain, layers, identities, infrastructure }: StyleInput): StyleSpecification {
  const c = PALETTE[theme];
  const sources: Record<string, unknown> = {};
  const out: Layer[] = [{ id: "land", type: "background", paint: { "background-color": c.land } }];
  const state = (id: LayerId) => layers[id] ?? { on: false, opacity: 1 };
  /** A layer of the map that belongs to workspace layer `owner`: its visibility and opacity follow that layer.
   *  `requires`: workspace layers that must be on as well — a name is not drawn for a feature that is switched off. */
  const add = (owner: LayerId, layer: Layer, opacityProps: string[] = [], requires: LayerId[] = []) => {
    const s = state(owner);
    const shown = s.on && requires.every((r) => state(r).on);
    const paint = { ...(layer.paint as Record<string, unknown> | undefined) };
    for (const prop of opacityProps) {
      const base = paint[prop];
      paint[prop] = typeof base === "number" ? base * s.opacity : base === undefined ? s.opacity : ["*", base, s.opacity];
    }
    out.push({ ...layer, paint, metadata: { layer: owner, opacity: opacityProps, ...(requires.length ? { requires } : {}) },
               layout: { ...(layer.layout as Record<string, unknown> | undefined), visibility: shown ? "visible" : "none" } });
  };
  const has = (sourceLayer: string) => !!basemap?.available && basemap.layers.has(sourceLayer);
  const hasTerrain = !!(terrain?.available && terrain.tiles);
  const base = (id: string, sourceLayer: string, rest: Layer): Layer => ({ id, source: BASEMAP_SOURCE, "source-layer": sourceLayer, ...rest });

  if (basemap?.available) {
    sources[BASEMAP_SOURCE] = { type: "vector", url: `pmtiles://${basemap.url}`, attribution: "© OpenStreetMap contributors · Protomaps" };
  }
  if (hasTerrain) {
    sources[DEM_SOURCE] = { type: "raster-dem", tiles: [`${TERRAIN_PROTOCOL}://{z}/{x}/{y}`], tileSize: terrain?.tile_size ?? 256,
                            minzoom: terrain?.min_zoom ?? 8, maxzoom: terrain?.max_zoom ?? 12, encoding: "terrarium" };
  }

  // ---- ground: land use (part of the base map) ---------------------------------------------------------------------
  if (has("landuse")) {
    add("landUse", base("landuse-residential", "landuse", { type: "fill", filter: kindIn(...RESIDENTIAL_KINDS), paint: { "fill-color": c.residential, "fill-opacity": 1 } }), ["fill-opacity"]);
    add("landUse", base("landuse-developed", "landuse", { type: "fill", filter: kindIn(...DEVELOPED_KINDS), paint: { "fill-color": c.developed, "fill-opacity": 1 } }), ["fill-opacity"]);
    add("landUse", base("landuse-institutional", "landuse", { type: "fill", filter: kindIn(...INSTITUTIONAL_KINDS), paint: { "fill-color": c.institutional, "fill-opacity": 1 } }), ["fill-opacity"]);
    add("landUse", base("landuse-sand", "landuse", { type: "fill", filter: kindIn(...SAND_KINDS), paint: { "fill-color": c.sand, "fill-opacity": 1 } }), ["fill-opacity"]);
  }

  // ---- elevation tint: under the vegetation, so mapped green space stays readable on top of it ----------------------
  if (hasTerrain) {
    add("elevationTint", { id: "elevation-tint", type: "color-relief", source: DEM_SOURCE,
      paint: { "color-relief-color": ["interpolate", ["linear"], ["elevation"], ...ELEVATION_STOPS.flatMap(([m, colour]) => [m, colour])], "color-relief-opacity": 0.75 } },
      ["color-relief-opacity"]);
  }

  // ---- vegetation ----------------------------------------------------------------------------------------------------
  if (has("landuse")) {
    add("scrubFarm", base("veg-scrub", "landuse", { type: "fill", filter: kindIn("scrub"), paint: { "fill-color": c.scrub, "fill-opacity": 0.9 } }), ["fill-opacity"]);
    add("scrubFarm", base("veg-farmland", "landuse", { type: "fill", filter: kindIn("farmland", "orchard", "farmyard"), paint: { "fill-color": c.farmland, "fill-opacity": 0.9 } }), ["fill-opacity"]);
    add("greenSpace", base("veg-green", "landuse", { type: "fill", filter: kindIn(...GREEN_SPACE_KINDS), paint: { "fill-color": c.greenSpace, "fill-opacity": 0.95 } }), ["fill-opacity"]);
    add("treeCover", base("veg-trees", "landuse", { type: "fill", filter: kindIn(...TREE_COVER_KINDS), paint: { "fill-color": c.treeCover, "fill-opacity": 0.95 } }), ["fill-opacity"]);
    add("treeCover", base("veg-trees-edge", "landuse", { type: "line", filter: kindIn(...TREE_COVER_KINDS), minzoom: 13,
      paint: { "line-color": c.treeCoverEdge, "line-width": 0.8, "line-opacity": 0.8 } }), ["line-opacity"]);
    add("greenSpace", base("veg-protected", "landuse", { type: "line", filter: kindIn(...PROTECTED_KINDS),
      paint: { "line-color": c.protectedEdge, "line-width": 1.4, "line-dasharray": [3, 2], "line-opacity": 0.9 } }), ["line-opacity"]);
  }

  // ---- relief shading --------------------------------------------------------------------------------------------------
  if (hasTerrain) {
    add("relief", { id: "relief", type: "hillshade", source: DEM_SOURCE,
      paint: { "hillshade-exaggeration": theme === "dark" ? 0.55 : 0.42, "hillshade-shadow-color": c.hillShadow,
               "hillshade-highlight-color": c.hillHighlight, "hillshade-accent-color": c.hillAccent } }, ["hillshade-exaggeration"]);
  }

  // ---- water -----------------------------------------------------------------------------------------------------------
  if (has("landuse")) {
    add("wetlands", base("wetland-fill", "landuse", { type: "fill", filter: kindIn("wetland"), paint: { "fill-color": c.wetland, "fill-opacity": 0.75 } }), ["fill-opacity"]);
    add("wetlands", base("wetland-edge", "landuse", { type: "line", filter: kindIn("wetland"),
      paint: { "line-color": c.wetlandEdge, "line-width": 1, "line-dasharray": [1, 2], "line-opacity": 0.9 } }), ["line-opacity"]);
  }
  if (has("water")) {
    add("waterBodies", base("water-fill", "water", { type: "fill", filter: ["all", isPolygon, ["!", kindIn("reef")]], paint: { "fill-color": c.water, "fill-opacity": 1 } }), ["fill-opacity"]);
    add("waterBodies", base("water-edge", "water", { type: "line", filter: ["all", isPolygon, ["!", kindIn("reef", "ocean")]], minzoom: 12,
      paint: { "line-color": c.waterEdge, "line-width": 0.8, "line-opacity": 0.9 } }), ["line-opacity"]);
    add("waterways", base("waterway-river", "water", { type: "line", filter: ["all", isLine, kindIn("river")], layout: { "line-cap": "round", "line-join": "round" },
      paint: { "line-color": c.river, "line-width": zoomWidth(8, 1, 12, 2.2, 15, 4.5, 18, 9), "line-opacity": 1 } }), ["line-opacity"]);
    add("waterways", base("waterway-stream", "water", { type: "line", filter: ["all", isLine, kindIn("stream")], minzoom: 11, layout: { "line-cap": "round", "line-join": "round" },
      paint: { "line-color": c.stream, "line-width": zoomWidth(11, 0.8, 15, 2, 18, 4), "line-opacity": 1 } }), ["line-opacity"]);
    add("waterways", base("waterway-canal", "water", { type: "line", filter: ["all", isLine, kindIn("canal")], minzoom: 10,
      paint: { "line-color": c.canal, "line-width": zoomWidth(10, 1, 15, 2.6, 18, 5), "line-dasharray": [4, 2], "line-opacity": 1 } }), ["line-opacity"]);
    add("waterways", base("waterway-drain", "water", { type: "line", filter: ["all", isLine, kindIn(...DRAIN_KINDS)], minzoom: DRAIN_MIN_ZOOM,
      paint: { "line-color": c.canal, "line-width": zoomWidth(DRAIN_MIN_ZOOM, 1, 18, 2.6), "line-dasharray": [1, 2], "line-opacity": 1 } }), ["line-opacity"]);
  }

  // ---- building footprints of the basemap (flat) ---------------------------------------------------------------------
  if (has("buildings")) {
    add("footprints", base("footprints-fill", "buildings", { type: "fill", minzoom: 13, filter: isPolygon, paint: { "fill-color": c.footprint, "fill-opacity": 0.9 } }), ["fill-opacity"]);
    add("footprints", base("footprints-edge", "buildings", { type: "line", minzoom: 15, filter: isPolygon,
      paint: { "line-color": c.footprintEdge, "line-width": 0.6, "line-opacity": 0.9 } }), ["line-opacity"]);
  }

  // ---- roads: casing below, ribbons above; minor < major < highway -------------------------------------------------
  if (has("roads")) {
    const cap = { "line-cap": "round", "line-join": "round" };
    add("roads", base("road-path", "roads", { type: "line", filter: kindIn("path"), minzoom: 14,
      paint: { "line-color": c.path, "line-width": zoomWidth(14, 0.6, 18, 2), "line-dasharray": [2, 1.5], "line-opacity": 1 } }), ["line-opacity"]);
    add("roads", base("road-minor-casing", "roads", { type: "line", filter: kindIn("minor_road", "other"), minzoom: 12, layout: cap,
      paint: { "line-color": c.roadCasing, "line-width": zoomWidth(12, 1.2, 15, 4.5, 18, 14), "line-opacity": 1 } }), ["line-opacity"]);
    add("roads", base("road-major-casing", "roads", { type: "line", filter: kindIn("major_road"), minzoom: 8, layout: cap,
      paint: { "line-color": c.roadCasing, "line-width": zoomWidth(8, 1.2, 12, 3, 15, 8, 18, 22), "line-opacity": 1 } }), ["line-opacity"]);
    add("roads", base("road-highway-casing", "roads", { type: "line", filter: kindIn("highway"), minzoom: 6, layout: cap,
      paint: { "line-color": c.roadHighwayCasing, "line-width": zoomWidth(6, 1.6, 12, 4.5, 15, 11, 18, 28), "line-opacity": 1 } }), ["line-opacity"]);
    add("roads", base("road-minor", "roads", { type: "line", filter: kindIn("minor_road", "other"), minzoom: 12, layout: cap,
      paint: { "line-color": c.roadMinor, "line-width": zoomWidth(12, 0.5, 15, 3, 18, 11), "line-opacity": 1 } }), ["line-opacity"]);
    add("roads", base("road-major", "roads", { type: "line", filter: kindIn("major_road"), minzoom: 8, layout: cap,
      paint: { "line-color": c.roadMajor, "line-width": zoomWidth(8, 0.6, 12, 2, 15, 6, 18, 18), "line-opacity": 1 } }), ["line-opacity"]);
    add("roads", base("road-highway", "roads", { type: "line", filter: kindIn("highway"), minzoom: 6, layout: cap,
      paint: { "line-color": c.roadHighway, "line-width": zoomWidth(6, 0.9, 12, 3, 15, 8.5, 18, 23), "line-opacity": 1 } }), ["line-opacity"]);
    add("roads", base("road-rail", "roads", { type: "line", filter: kindIn("rail"), minzoom: 10,
      paint: { "line-color": c.rail, "line-width": zoomWidth(10, 0.8, 15, 1.8, 18, 3), "line-dasharray": [5, 3], "line-opacity": 1 } }), ["line-opacity"]);
  }
  if (has("boundaries")) {
    add("boundaries", base("boundaries", "boundaries", { type: "line", paint: { "line-color": c.boundary, "line-dasharray": [3, 2], "line-width": 0.8, "line-opacity": 1 } }), ["line-opacity"]);
  }

  // ---- points: mapped trees, water points --------------------------------------------------------------------------
  if (has("pois")) {
    // (point features are in the archive at its deepest level only — POINT_MIN_ZOOM — whatever the layer is asked for)
    add("mappedTrees", base("trees", "pois", { type: "circle", minzoom: POINT_MIN_ZOOM, filter: kindIn(...TREE_POINT_KINDS),
      paint: { "circle-color": c.tree, "circle-radius": zoomWidth(POINT_MIN_ZOOM, 3, 18, 6), "circle-stroke-color": c.treeEdge, "circle-stroke-width": 1, "circle-opacity": 1,
               "circle-stroke-opacity": 1, "circle-pitch-alignment": "map" } }), ["circle-opacity", "circle-stroke-opacity"]);
    add("waterPoints", base("water-points", "pois", { type: "circle", minzoom: POINT_MIN_ZOOM, filter: kindIn(...WATER_POINT_KINDS),
      paint: { "circle-color": c.waterPoint, "circle-radius": zoomWidth(POINT_MIN_ZOOM, 3, 18, 5.5), "circle-stroke-color": "#ffffff", "circle-stroke-width": 1.2, "circle-opacity": 1,
               "circle-stroke-opacity": 1 } }), ["circle-opacity", "circle-stroke-opacity"]);
  }

  // ---- registered identities: footprints from the twin's registry, on the ground ---------------------------------
  if (identities) {
    sources[IDENTITY_SOURCE] = { type: "geojson", data: identities };
    const ended = ["!=", ["get", "status"], "active"];
    add("identities", { id: IDENTITY_FILL_LAYER, type: "fill", source: IDENTITY_SOURCE,
      paint: { "fill-color": ["case", ["boolean", ["get", "selected"], false], "#22d3ee", ended, "#ef4444", "#7c3aed"], "fill-opacity": 0.28 } }, ["fill-opacity"]);
    add("identities", { id: "identities-edge", type: "line", source: IDENTITY_SOURCE,
      paint: { "line-color": ["case", ["boolean", ["get", "selected"], false], "#0891b2", ended, "#ef4444", "#7c3aed"],
               "line-width": ["case", ["boolean", ["get", "selected"], false], 3, 1.6], "line-opacity": 1 } }, ["line-opacity"]);
  }

  // ---- critical infrastructure (M10): the twin's public records — each family its own layer, bridges first-class ----
  // (no source, no layer: drawn only when the workspace hands a collection — empty when nothing is in view)
  if (infrastructure) {
  sources[INFRA_SOURCE] = { type: "geojson", data: infrastructure };
  const fam = (f: string) => ["==", ["get", "family"], f];
  const geom = (...types: string[]) => ["in", ["geometry-type"], ["literal", types]];
  const sel = (on: unknown, off: unknown) => ["case", ["boolean", ["get", "selected"], false], on, off];
  const bridgeColour = ["match", ["get", "kind"], ...Object.entries(BRIDGE_KIND_COLOUR).filter(([k]) => k !== "other").flat(), BRIDGE_KIND_COLOUR.other];
  add("infraRoads", { id: "infra-roads", type: "line", source: INFRA_SOURCE, filter: ["all", fam("road"), geom("LineString", "MultiLineString")],
    paint: { "line-color": sel("#22d3ee", FAMILY_COLOUR.road), "line-width": sel(5, 3), "line-opacity": 0.95, "line-dasharray": [3, 1] } }, ["line-opacity"]);
  add("infraDams", { id: "infra-dams-fill", type: "fill", source: INFRA_SOURCE, filter: ["all", fam("dam_reservoir"), geom("Polygon", "MultiPolygon")],
    paint: { "fill-color": sel("#22d3ee", FAMILY_COLOUR.dam_reservoir), "fill-opacity": 0.45 } }, ["fill-opacity"]);
  add("infraDams", { id: "infra-dams-line", type: "line", source: INFRA_SOURCE, filter: ["all", fam("dam_reservoir")],
    paint: { "line-color": sel("#0891b2", "#1e3a8a"), "line-width": sel(4, 2), "line-opacity": 1 } }, ["line-opacity"]);
  add("infraFacilities", { id: "infra-facilities-fill", type: "fill", source: INFRA_SOURCE, filter: ["all", fam("facility"), geom("Polygon", "MultiPolygon")],
    paint: { "fill-color": sel("#22d3ee", FAMILY_COLOUR.facility), "fill-opacity": 0.4 } }, ["fill-opacity"]);
  add("infraFacilities", { id: "infra-facilities-point", type: "circle", source: INFRA_SOURCE, filter: ["all", fam("facility"), geom("Point", "MultiPoint")],
    paint: { "circle-color": sel("#22d3ee", FAMILY_COLOUR.facility), "circle-radius": 6, "circle-stroke-color": "#ffffff", "circle-stroke-width": 1.5,
             "circle-opacity": 1, "circle-stroke-opacity": 1 } }, ["circle-opacity", "circle-stroke-opacity"]);
  // bridges last of the infrastructure: a bridge is drawn over the road it carries
  add("infraBridges", { id: "infra-bridges-fill", type: "fill", source: INFRA_SOURCE, filter: ["all", fam("bridge"), geom("Polygon", "MultiPolygon")],
    paint: { "fill-color": sel("#22d3ee", bridgeColour), "fill-opacity": 0.55 } }, ["fill-opacity"]);
  add("infraBridges", { id: "infra-bridges-line", type: "line", source: INFRA_SOURCE, filter: ["all", fam("bridge"), geom("LineString", "MultiLineString", "Polygon", "MultiPolygon")],
    paint: { "line-color": sel("#22d3ee", bridgeColour), "line-width": sel(8, 5), "line-opacity": 1 } }, ["line-opacity"]);
  add("infraBridges", { id: "infra-bridges-point", type: "circle", source: INFRA_SOURCE, filter: ["all", fam("bridge"), geom("Point", "MultiPoint")],
    paint: { "circle-color": sel("#22d3ee", bridgeColour), "circle-radius": 6, "circle-stroke-color": "#0c0f14", "circle-stroke-width": 1.5,
             "circle-opacity": 1, "circle-stroke-opacity": 1 } }, ["circle-opacity", "circle-stroke-opacity"]);
  }

  // ---- labels (last) -------------------------------------------------------------------------------------------------
  const text = { "text-font": ["Noto Sans Regular"] };
  if (has("water")) {
    add("labels", base("water-labels", "water", { type: "symbol", minzoom: 12, filter: ["all", isLine, ["has", "name"]],
      layout: { ...text, "symbol-placement": "line", "text-field": name, "text-size": 11, "text-max-angle": 30, "symbol-spacing": 320 },
      paint: { "text-color": c.waterLabel, "text-halo-color": c.labelHalo, "text-halo-width": 1.3, "text-opacity": 1 } }), ["text-opacity"], ["waterways"]);
  }
  if (has("roads")) {
    add("labels", base("road-labels", "roads", { type: "symbol", minzoom: 13, filter: ["has", "name"],
      layout: { ...text, "symbol-placement": "line", "text-field": name, "text-size": ["interpolate", ["linear"], ["zoom"], 13, 10, 18, 14],
                "text-max-angle": 30, "symbol-spacing": 280 },
      paint: { "text-color": c.label, "text-halo-color": c.labelHalo, "text-halo-width": 1.4, "text-opacity": 1 } }), ["text-opacity"], ["roads"]);
  }
  if (has("places")) {
    add("labels", base("place-labels", "places", { type: "symbol", minzoom: 9, filter: ["has", "name"],
      layout: { ...text, "text-field": name, "text-size": ["interpolate", ["linear"], ["zoom"], 9, 11, 16, 15], "text-anchor": "center" },
      paint: { "text-color": c.label, "text-halo-color": c.labelHalo, "text-halo-width": 1.6, "text-opacity": 1 } }), ["text-opacity"]);
  }

  // No paint transitions. With terrain on, MapLibre draws the draped layers into cached textures and does not redraw
  // them while a colour or an opacity is in transition: a change would stay at its first frame (the OLD colour) until
  // something else invalidated the cache. A layer switched, faded or re-themed is drawn as it now is, at once.
  const style: Record<string, unknown> = { version: 8, glyphs: "/fonts/{fontstack}/{range}.pbf", transition: { duration: 0, delay: 0 }, sources, layers: out };
  // the 3D surface is on whenever the elevation data is there: the twin's buildings carry absolute heights and stand on it
  if (hasTerrain) style.terrain = { source: DEM_SOURCE, exaggeration: 1 };
  return style as unknown as StyleSpecification;
}

/** The workspace layer a drawn layer of the style belongs to (tests, and the "what is drawn" hook). */
export function ownerOf(layer: { metadata?: unknown }): LayerId | null {
  return ((layer.metadata as { layer?: LayerId } | undefined)?.layer) ?? null;
}

/** The one style layer that belongs to no workspace layer: the ground colour everything is drawn on. */
export const CANVAS_LAYER = "land";

export interface StyleLayerInfo {
  id: string; type: string; owner: LayerId | null;
  /** Workspace layers that must ALSO be on for it to be drawn (a river's name needs the rivers). */
  requires: LayerId[];
  /** Paint properties the owner's opacity control scales. */
  opacity: string[];
  visible: boolean;
}

/** Every layer of a built style with the workspace layer that controls it — the parent → child relationship the layer
 *  panel relies on, as data (regression tests and the browser hook read it; nothing is inferred from layer ids). */
export function describeStyle(style: { layers: readonly unknown[] }): StyleLayerInfo[] {
  return (style.layers as { id: string; type: string; metadata?: { layer?: LayerId; requires?: LayerId[]; opacity?: string[] }; layout?: { visibility?: string } }[]).map((l) => ({
    id: l.id, type: l.type, owner: l.metadata?.layer ?? null, requires: l.metadata?.requires ?? [], opacity: l.metadata?.opacity ?? [],
    visible: l.layout?.visibility !== "none",
  }));
}
