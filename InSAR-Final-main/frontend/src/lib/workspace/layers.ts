/**
 * The layers of the city workspace: what each one is, where its data comes from, what its colours mean, and whether
 * it has anything to show HERE (this instance, this city).
 *
 * Three kinds of entry:
 *   map       drawn on the map; can be switched on and off (and faded) when it is available
 *   colour    one of the mutually exclusive ways the InSAR study-area buildings are coloured
 *
 * The buildings are drawn ONE way at a time (BUILDING_REPRESENTATION): the twin's inventory as the 3D city, or — the
 * standalone study-area view — the InSAR study area's own footprints. In the 3D city InSAR is not a second set of
 * buildings: it is read per twin building (lib/workspace/insarStatus.ts). The twin's geometry is never clipped,
 * replaced or hidden by InSAR; switching to the study-area view is the user's choice (or the only view there is,
 * where the twin serves no buildings).
 *   status    a dataset PE does not have, or one whose service returns coverage states only: it is listed so that the
 *             gap is visible, it says exactly what is missing, and it can NOT be switched on — nothing is ever drawn
 *             for it
 *
 * Availability is derived from facts the client holds (the basemap archive's own bounds and layer list, the twin's
 * scene description, the InSAR registry and bundle); it is never asserted from a constant.
 */
import type { Bundle } from "../bundle";
import type { Scene3D } from "../twinApi";
import type { AoiSummary } from "../useAois";
import { basemapCovers, type BasemapInfo } from "./basemap";
import { aoisOfCity, cityOf, type CityKey } from "./cities";
import {
  BRIDGE_KIND_COLOUR, BRIDGE_KIND_LABEL, FAMILY_COLOUR, infraAvailability, type BridgeKind, type InfraContext, type InfraLayerId,
} from "./infrastructure";
import { POINT_MIN_ZOOM } from "./mapStyle";
import { BUILDING_RGB, ELEVATION_STOPS, PALETTE, SELECTED_RGB, rgbCss, type Theme } from "./palette";

export type LayerId =
  // base and spatial context
  | "relief" | "elevationTint" | "landUse" | "twinBuildings" | "footprints" | "roads" | "boundaries" | "labels" | "identities" | "shops"
  // water and hydrology
  | "waterBodies" | "waterways" | "wetlands" | "waterPoints" | "drainageNetwork" | "waterDistribution" | "groundwater" | "floodScreening"
  // environment
  | "treeCover" | "greenSpace" | "scrubFarm" | "mappedTrees" | "canopyRaster" | "landslideScreening"
  // critical infrastructure (M10): public (class C0) records of the twin; sensitive (C4) ones only as a status
  | InfraLayerId
  // InSAR observations
  | "insarBuildings" | "insarReference" | "insarWatch"
  // risk and screening
  | "insarBlocks";

export type GroupId = "base" | "water" | "environment" | "infrastructure" | "insar" | "risk";
export const GROUPS: readonly { id: GroupId; label: string; blurb: string }[] = [
  { id: "base", label: "Base & spatial context", blurb: "Terrain, buildings, streets" },
  { id: "water", label: "Water & hydrology", blurb: "Rivers, water bodies, water points" },
  { id: "environment", label: "Environment", blurb: "Mapped woodland, green space and trees" },
  { id: "infrastructure", label: "Critical infrastructure", blurb: "Bridges, roads, dams, facilities — public records of the twin" },
  { id: "insar", label: "InSAR observations", blurb: "Satellite-measured ground movement" },
  { id: "risk", label: "Risk & screening", blurb: "Derived indicators — not validated" },
];

export type Swatch =
  | { kind: "fill"; colour: string; edge?: string }
  | { kind: "hatch"; colour: string; edge: string }
  | { kind: "line"; colour: string; width?: number; casing?: string }
  | { kind: "dash"; colour: string; width?: number }
  | { kind: "dot"; colour: string; width?: number }
  | { kind: "point"; colour: string; edge?: string }
  | { kind: "ring"; colour: string }
  | { kind: "outline"; colour: string }
  | { kind: "gradient"; colours: readonly string[] };
export interface LegendItem { swatch: Swatch; label: string }

export type Availability =
  | { state: "available"; note?: string }
  /** Something to show, with a stated restriction (e.g. only inside a study area). */
  | { state: "limited"; note: string }
  /** The source exists but has nothing for this city / is not answering: cannot be switched on. */
  | { state: "unavailable"; reason: string }
  /** PE has no dataset or no service for it. `dependency` names what would have to exist. */
  | { state: "missing"; reason: string; dependency: string }
  /** A service answers with coverage states and metadata only — there is no value to draw. */
  | { state: "status_only"; note: string }
  | { state: "loading"; note: string };

export interface LayerDef {
  id: LayerId;
  group: GroupId;
  kind: "map" | "status";
  label: string;
  /** One line under the label: what the layer is. */
  summary: string;
  /** Where the data comes from, as the legend states it. */
  source: string;
  /** What the layer does not tell you. */
  limitation?: string;
  defaultOn: boolean;
  /** An opacity control makes sense for it. */
  fade?: boolean;
  /** The map zoom from which the layer's data exists (the archive carries point features at its deepest level only).
   *  Below it nothing is drawn, and the layer says "zoom in" instead of looking empty. */
  minZoom?: number;
  legend: (theme: Theme) => LegendItem[];
}

export interface LayerState { on: boolean; opacity: number }
export type LayerStates = Record<LayerId, LayerState>;

const OSM = "OpenStreetMap contributors, via the installed basemap archive (Protomaps schema)";
const DSM = "Copernicus GLO-30 surface model, served by the twin";
const INFRA_SOURCE = "Twin infrastructure register (GET /v1/infrastructure/assets): public (class C0) records, each with its source, version, date and licence";
const INFRA_LIMITS = "Only records registered AND public: an empty map is not ‘no infrastructure’ — see the coverage state. Positional accuracy NOT VERIFIED. Records read for views of 1 km² or less.";

export const LAYERS: readonly LayerDef[] = [
  // ---- base ----------------------------------------------------------------------------------------------------------
  { id: "relief", group: "base", kind: "map", label: "Terrain relief", summary: "Hills and valleys as shaded relief on the 3D ground surface",
    source: DSM, limitation: "A surface model: it includes buildings and tree canopy and is not bare earth. 30 m grid.", defaultOn: true, fade: true,
    legend: (t) => [{ swatch: { kind: "gradient", colours: [PALETTE[t].hillShadow, PALETTE[t].land, PALETTE[t].hillHighlight] }, label: "Shaded slope → lit slope (light from the north-west)" }] },
  { id: "elevationTint", group: "base", kind: "map", label: "Elevation tint", summary: "Ground height as colour, low to high",
    source: DSM, limitation: "Colour shows height only — it is not land cover or vegetation. Heights are WGS 84 ellipsoidal (12–30 m off sea-level heights here); a surface model, not bare earth.", defaultOn: false, fade: true,
    legend: () => [{ swatch: { kind: "gradient", colours: ELEVATION_STOPS.map(([, c]) => c) },
                     label: `Sea level → ${ELEVATION_STOPS[ELEVATION_STOPS.length - 1][0].toLocaleString()} m (green → khaki → brown → pale); height only, not land cover` }] },
  { id: "landUse", group: "base", kind: "map", label: "Land-use tint", summary: "Residential, industrial, institutional and sandy ground as soft tints",
    source: OSM, limitation: "Mapped land-use areas only: an untinted area is unmapped, not unused.", defaultOn: true, fade: true,
    legend: (t) => [
      { swatch: { kind: "fill", colour: PALETTE[t].residential, edge: PALETTE[t].roadCasing }, label: "Residential" },
      { swatch: { kind: "fill", colour: PALETTE[t].developed, edge: PALETTE[t].roadCasing }, label: "Industrial, commercial, rail, airfield, military" },
      { swatch: { kind: "fill", colour: PALETTE[t].institutional, edge: PALETTE[t].roadCasing }, label: "School, university, hospital" },
      { swatch: { kind: "fill", colour: PALETTE[t].sand, edge: PALETTE[t].roadCasing }, label: "Beach, sand" },
    ] },
  { id: "twinBuildings", group: "base", kind: "map", label: "Buildings (3D)", summary: "Every building of the twin's inventory as a 3D block on the terrain; select one for its InSAR status",
    source: "Twin building inventory (Google Open Buildings, Microsoft Building Footprints, OpenStreetMap), LoD1",
    limitation: "A building without a stated height is drawn 3 m tall so that it is visible — that is not its height. Stated heights are unverified.", defaultOn: true,
    legend: (t) => [
      { swatch: { kind: "fill", colour: rgbCss(BUILDING_RGB[t].unknown), edge: "#8b8b8b" }, label: "Height unknown — drawn at a nominal height" },
      { swatch: { kind: "fill", colour: rgbCss(BUILDING_RGB[t].stated), edge: "#8b8b8b" }, label: "Height stated by a source (unverified)" },
      { swatch: { kind: "fill", colour: rgbCss(SELECTED_RGB) }, label: "Selected" },
    ] },
  { id: "footprints", group: "base", kind: "map", label: "Building footprints (flat)", summary: "Outlines of mapped buildings on the ground",
    source: OSM, limitation: "Only buildings mapped in OpenStreetMap; no heights.", defaultOn: false, fade: true,
    legend: (t) => [{ swatch: { kind: "fill", colour: PALETTE[t].footprint, edge: PALETTE[t].footprintEdge }, label: "Mapped building" }] },
  { id: "roads", group: "base", kind: "map", label: "Roads & streets", summary: "The street network by class, with railways and footpaths",
    source: OSM, defaultOn: true, fade: true,
    legend: (t) => [
      { swatch: { kind: "line", colour: PALETTE[t].roadHighway, width: 5, casing: PALETTE[t].roadHighwayCasing }, label: "Highway" },
      { swatch: { kind: "line", colour: PALETTE[t].roadMajor, width: 4, casing: PALETTE[t].roadCasing }, label: "Main road" },
      { swatch: { kind: "line", colour: PALETTE[t].roadMinor, width: 3, casing: PALETTE[t].roadCasing }, label: "Street" },
      { swatch: { kind: "dash", colour: PALETTE[t].path, width: 1.5 }, label: "Footpath" },
      { swatch: { kind: "dash", colour: PALETTE[t].rail, width: 2 }, label: "Railway" },
    ] },
  { id: "boundaries", group: "base", kind: "map", label: "Administrative boundaries", summary: "County, region and locality lines",
    source: OSM, limitation: "Lines as mapped in OpenStreetMap — not a legal or cadastral boundary.", defaultOn: true, fade: true,
    legend: (t) => [{ swatch: { kind: "dash", colour: PALETTE[t].boundary, width: 1.5 }, label: "Administrative boundary" }] },
  { id: "labels", group: "base", kind: "map", label: "Place & street names", summary: "Names of places, and of the streets and rivers that are switched on",
    source: OSM, limitation: "A street's or river's name is drawn only while its own layer is on.", defaultOn: true, fade: true, legend: () => [] },
  { id: "identities", group: "base", kind: "map", label: "Registered identities", summary: "Footprints of buildings that hold a permanent Weespas identity",
    source: "Twin identity registry (GET /v1/assets)", limitation: "Shown when zoomed in to 1 km² or less — the registry's own limit for one request.", defaultOn: false, fade: true,
    legend: () => [
      { swatch: { kind: "outline", colour: "#7c3aed" }, label: "Active identity" },
      { swatch: { kind: "outline", colour: "#ef4444" }, label: "Ended identity" },
    ] },
  { id: "shops", group: "base", kind: "map", label: "Shops", summary: "Weespas shops, marked on the building they are in",
    source: "Weespas commerce: shops linked to a building's permanent identity (3D city); resolved to study-area buildings (study-area view)",
    limitation: "Only for a signed-in session. In the 3D city a building is marked only when commerce links a shop to its permanent identity — never by proximity; a building without a permanent identity is never marked.", defaultOn: true,
    legend: () => [
      { swatch: { kind: "point", colour: "#C1121F", edge: "#ffffff" }, label: "Cart: the building holds shops (3D city) — select it to list them" },
      { swatch: { kind: "point", colour: "#facc15", edge: "#0c0f14" }, label: "Shop (study-area view)" },
      { swatch: { kind: "point", colour: "#fde047", edge: "#0c0f14" }, label: "Shop on a footprint with a recorded structural assessment (provenance, not a safety claim)" },
    ] },

  // ---- water ---------------------------------------------------------------------------------------------------------
  { id: "waterBodies", group: "water", kind: "map", label: "Water bodies", summary: "Lakes, reservoirs, basins, docks and the ocean",
    source: OSM, defaultOn: true, fade: true,
    legend: (t) => [{ swatch: { kind: "fill", colour: PALETTE[t].water, edge: PALETTE[t].waterEdge }, label: "Open water" }] },
  { id: "waterways", group: "water", kind: "map", label: "Rivers & streams", summary: "Rivers, streams, canals and mapped open drains",
    source: OSM, limitation: "Mapped watercourses only — not an engineered drainage network, and nothing about flow or flooding. Streams appear from zoom 13; the few mapped open drains and ditches from zoom 15.", defaultOn: true, fade: true,
    legend: (t) => [
      { swatch: { kind: "line", colour: PALETTE[t].river, width: 4 }, label: "River" },
      { swatch: { kind: "line", colour: PALETTE[t].stream, width: 2 }, label: "Stream" },
      { swatch: { kind: "dash", colour: PALETTE[t].canal, width: 3 }, label: "Canal" },
      { swatch: { kind: "dot", colour: PALETTE[t].canal, width: 2 }, label: "Open drain or ditch (where mapped)" },
    ] },
  { id: "wetlands", group: "water", kind: "map", label: "Wetlands", summary: "Marsh, swamp and mangrove areas",
    source: OSM, defaultOn: true, fade: true,
    legend: (t) => [{ swatch: { kind: "hatch", colour: PALETTE[t].wetland, edge: PALETTE[t].wetlandEdge }, label: "Wetland" }] },
  { id: "waterPoints", group: "water", kind: "map", label: "Water points", summary: "Mapped public drinking-water points and fountains",
    source: OSM, limitation: "Community-mapped points — not the water-distribution network, and far from complete (dense in some Nairobi settlements, almost none in Mombasa). Wells, tanks and treatment works are not in the installed archive.",
    defaultOn: false, fade: true, minZoom: POINT_MIN_ZOOM,
    legend: (t) => [{ swatch: { kind: "point", colour: PALETTE[t].waterPoint, edge: "#ffffff" }, label: "Water point" }] },
  { id: "drainageNetwork", group: "water", kind: "status", label: "Urban drainage network", summary: "Storm drains and sewers as a network",
    source: "—", defaultOn: false, legend: () => [] },
  { id: "waterDistribution", group: "water", kind: "status", label: "Water distribution network", summary: "Mains, pipes and service areas",
    source: "—", defaultOn: false, legend: () => [] },
  { id: "groundwater", group: "water", kind: "status", label: "Groundwater / water table", summary: "Depth to water table, groundwater anomaly",
    source: "—", defaultOn: false, legend: () => [] },
  { id: "floodScreening", group: "water", kind: "status", label: "Flood screening", summary: "Regional terrain and rainfall screening indices",
    source: "Twin flood contract (GET /v1/flood/coverage)", defaultOn: false, legend: () => [] },

  // ---- environment ---------------------------------------------------------------------------------------------------
  { id: "treeCover", group: "environment", kind: "map", label: "Woodland & forest (mapped)", summary: "Areas mapped as wood or forest — not measured canopy",
    source: OSM, limitation: "Areas mapped as wood or forest — not a canopy measurement. Street trees and garden trees are not in it.", defaultOn: true, fade: true,
    legend: (t) => [{ swatch: { kind: "fill", colour: PALETTE[t].treeCover, edge: PALETTE[t].treeCoverEdge }, label: "Woodland / forest" }] },
  { id: "greenSpace", group: "environment", kind: "map", label: "Parks & green space", summary: "Parks, gardens, grass, sports grounds, cemeteries, reserves",
    source: OSM, defaultOn: true, fade: true,
    legend: (t) => [
      { swatch: { kind: "fill", colour: PALETTE[t].greenSpace }, label: "Park, garden, grass, sports ground" },
      { swatch: { kind: "dash", colour: PALETTE[t].protectedEdge, width: 2 }, label: "Protected area boundary" },
    ] },
  { id: "scrubFarm", group: "environment", kind: "map", label: "Scrub & farmland", summary: "Scrubland, farmland and orchards",
    source: OSM, defaultOn: true, fade: true,
    legend: (t) => [
      { swatch: { kind: "fill", colour: PALETTE[t].scrub }, label: "Scrub" },
      { swatch: { kind: "fill", colour: PALETTE[t].farmland }, label: "Farmland / orchard" },
    ] },
  { id: "mappedTrees", group: "environment", kind: "map", label: "Individual trees", summary: "Single trees someone has mapped — not a street-tree inventory",
    source: OSM, limitation: "Very incomplete: only trees individually mapped in OpenStreetMap (about a hundred in all of Nairobi county's sampled tiles, a handful in Mombasa). An empty street is not a treeless street. Separate from the woodland polygons.",
    defaultOn: true, fade: true, minZoom: POINT_MIN_ZOOM,
    legend: (t) => [{ swatch: { kind: "point", colour: PALETTE[t].tree, edge: PALETTE[t].treeEdge }, label: "Mapped tree" }] },
  { id: "canopyRaster", group: "environment", kind: "status", label: "Tree-canopy / land-cover raster", summary: "Measured canopy cover from satellite land cover",
    source: "—", defaultOn: false, legend: () => [] },
  { id: "landslideScreening", group: "environment", kind: "status", label: "Landslide screening", summary: "Regional terrain screening factors",
    source: "Twin landslide contract (GET /v1/landslide/coverage)", defaultOn: false, legend: () => [] },

  // ---- critical infrastructure (M10) ---------------------------------------------------------------------------------
  { id: "infraBridges", group: "infrastructure", kind: "map", label: "Bridges & culverts", summary: "Road, railway and pedestrian bridges, and culverts",
    source: INFRA_SOURCE, limitation: INFRA_LIMITS, defaultOn: true, fade: true,
    legend: () => (Object.keys(BRIDGE_KIND_LABEL) as BridgeKind[]).map((k) => ({ swatch: { kind: "line", colour: BRIDGE_KIND_COLOUR[k], width: 4, casing: "#0c0f14" }, label: BRIDGE_KIND_LABEL[k] })) },
  { id: "infraRoads", group: "infrastructure", kind: "map", label: "Road segments (register)", summary: "Road segments registered in the twin — not the basemap's streets",
    source: INFRA_SOURCE, limitation: INFRA_LIMITS, defaultOn: false, fade: true,
    legend: () => [{ swatch: { kind: "line", colour: FAMILY_COLOUR.road, width: 3, casing: "#0c0f14" }, label: "Registered road segment" }] },
  { id: "infraDams", group: "infrastructure", kind: "map", label: "Dams & reservoirs", summary: "Dams and reservoirs registered in the twin",
    source: INFRA_SOURCE, limitation: `${INFRA_LIMITS} Internal dam components are sensitive (class C4) and are never shown.`, defaultOn: false, fade: true,
    legend: () => [{ swatch: { kind: "fill", colour: FAMILY_COLOUR.dam_reservoir, edge: "#1e3a8a" }, label: "Dam or reservoir" }] },
  { id: "infraFacilities", group: "infrastructure", kind: "map", label: "Facilities", summary: "Health facilities, schools and other public facilities",
    source: INFRA_SOURCE, limitation: INFRA_LIMITS, defaultOn: false, fade: true,
    legend: () => [{ swatch: { kind: "point", colour: FAMILY_COLOUR.facility, edge: "#ffffff" }, label: "Facility" }] },
  { id: "infraUtilities", group: "infrastructure", kind: "status", label: "Utility networks", summary: "Power, water and sanitation assets — sensitive (C4)",
    source: "Twin infrastructure contract (GET /v1/infrastructure/coverage)", defaultOn: false, legend: () => [] },
  { id: "infraRestricted", group: "infrastructure", kind: "status", label: "Sensitive infrastructure (C4)", summary: "Withheld from this map — its status only",
    source: "Twin infrastructure contract (06 §2 class C4)", defaultOn: false, legend: () => [] },

  // ---- InSAR ---------------------------------------------------------------------------------------------------------
  { id: "insarBuildings", group: "insar", kind: "map", label: "Study-area buildings", summary: "The study-area view: the InSAR study area's own footprints, coloured by the reading chosen below",
    source: "InSAR read service (AOI bundle)", limitation: "One building layer at a time: switching this on switches the 3D city's buildings off (and the reverse). In the 3D city, select a building for its InSAR status. Synthetic footprints are demonstration shapes: they stand for no real building.", defaultOn: false,
    legend: () => [] },
  { id: "insarReference", group: "insar", kind: "map", label: "Reference point", summary: "The stable point every velocity is measured against",
    source: "InSAR read service (AOI bundle)", defaultOn: true,
    legend: () => [{ swatch: { kind: "ring", colour: "#38bdf8" }, label: "InSAR reference point" }] },
  { id: "insarWatch", group: "insar", kind: "map", label: "Watch cohort", summary: "Buildings whose movement is trustworthy but not linear",
    source: "InSAR classification (MIXED_SIGNAL)", limitation: "A cohort to look at, not a confirmed threat. Drawn on the study-area buildings, in the study-area view.", defaultOn: false,
    legend: () => [{ swatch: { kind: "outline", colour: "#fbbf24" }, label: "Watch — accelerating or curving movement" }] },

  // ---- risk ----------------------------------------------------------------------------------------------------------
  { id: "insarBlocks", group: "risk", kind: "map", label: "Block summary", summary: "Each grid block coloured by its fastest-sinking building",
    source: "InSAR read service (block aggregates of the AOI bundle)", limitation: "An aggregate of the building readings — not a separate assessment.", defaultOn: false,
    legend: () => [{ swatch: { kind: "gradient", colours: ["#ef4444", "#f59e0b", "#22c55e"] }, label: "Worst vertical velocity in the block: −10 → +5 mm/yr" }] },
];

/**
 * Workspace layers drawn by deck.gl rather than by the map style, with the deck layer ids each one controls (a prefix
 * ends in ":"). Together with the map style's own owner metadata (mapStyle.describeStyle) this is the complete
 * parent → child relationship of the layer panel: every drawn layer of kind "map" is in exactly one of the two.
 */
export const DECK_LAYERS: Partial<Record<LayerId, readonly string[]>> = {
  twinBuildings: ["twin3d-buildings:"],
  insarBuildings: ["buildings-3d"],
  insarReference: ["reference-ring", "reference-label"],
  insarWatch: ["watch-overlay"],
  insarBlocks: ["block-overlay"],
  shops: ["shop-pins", "shop-confirmed-shield"],
};

/** The ways the buildings can be drawn: exactly one of them at a time (switching one on switches the other off). */
export const BUILDING_REPRESENTATION: readonly LayerId[] = ["twinBuildings", "insarBuildings"];

/** The layer states after a switch: a building representation switched on switches the other one off. */
export function switchLayer(states: LayerStates, id: LayerId, on: boolean): LayerStates {
  const next = { ...states, [id]: { ...states[id], on } };
  if (on && BUILDING_REPRESENTATION.includes(id)) for (const other of BUILDING_REPRESENTATION) if (other !== id) next[other] = { ...next[other], on: false };
  return next;
}

/** Which deck.gl layers each owner may put on the map in each building representation ("twin": the 3D city; "insar":
 *  the study-area view). The study-area footprints, their watch outlines and their shop pins exist in the study-area
 *  view only; the twin's buildings in the 3D city only. */
export function deckLayersAllowed(mode: "twin" | "insar"): LayerId[] {
  return mode === "twin" ? ["twinBuildings", "insarReference", "insarBlocks"] : ["insarBuildings", "insarReference", "insarWatch", "insarBlocks", "shops"];
}

export const LAYER: Record<LayerId, LayerDef> = Object.fromEntries(LAYERS.map((l) => [l.id, l])) as Record<LayerId, LayerDef>;
export const layersOf = (group: GroupId): LayerDef[] => LAYERS.filter((l) => l.group === group);

export function defaultLayerStates(): LayerStates {
  return Object.fromEntries(LAYERS.map((l) => [l.id, { on: l.kind === "map" && l.defaultOn, opacity: 1 }])) as LayerStates;
}

// ---- availability ----------------------------------------------------------------------------------------------------

/** How a hazard-screening service answered for the city (the twin's flood / landslide coverage routes). */
export type HazardCoverage =
  | { state: "loading" }
  | { state: "error"; message: string }
  | { state: "ready"; statement: string; layers: { layer: string; title: string; state: string; products: number }[] };

export interface AvailabilityContext {
  city: CityKey;
  /** null while the archive is being looked at. */
  basemap: BasemapInfo | null;
  /** The twin's scene description; `sceneState` says whether it is still awaited or was refused. */
  scene: Scene3D | null;
  sceneState: "loading" | "ready" | "error";
  sceneError?: string | null;
  aois: readonly AoiSummary[] | null;
  insarError?: string | null;
  activeAoi: AoiSummary | null;
  bundle: Bundle | null;
  shops: { count: number; partial: boolean; signedIn: boolean };
  flood: HazardCoverage;
  landslide: HazardCoverage;
  /** Zoom of the map and the area in view (km²): the identity layer has a request limit. */
  viewKm2: number | null;
  /** Why the identity registry's last answer for the view failed, or null. */
  identitiesError?: string | null;
  /** The map's zoom, or null before the map has reported its view. */
  zoom?: number | null;
  /** The twin's 3D buildings are the building layer drawn now (the 3D city); false/absent: the study-area view. */
  twinBuildingsShown?: boolean;
  /** M10 infrastructure: the twin's coverage answer and the public records in view (absent: still being asked). */
  infrastructure?: InfraContext;
}

const BASEMAP_LAYER: Partial<Record<LayerId, string>> = {
  landUse: "landuse", boundaries: "boundaries", footprints: "buildings", roads: "roads", labels: "places", waterBodies: "water", waterways: "water", wetlands: "landuse", waterPoints: "pois",
  treeCover: "landuse", greenSpace: "landuse", scrubFarm: "landuse", mappedTrees: "pois",
};

function hazard(c: HazardCoverage, what: string): Availability {
  if (c.state === "loading") return { state: "loading", note: `Asking the twin for ${what} coverage…` };
  if (c.state === "error") {
    return { state: "unavailable", reason: `The twin's ${what} coverage could not be read (${c.message}). Nothing is known here — which is not a statement of low or no hazard.` };
  }
  const produced = c.layers.filter((l) => l.products > 0).length;
  return { state: "status_only",
           note: `${produced} of ${c.layers.length} ${what} layers have a produced product for this county. The service returns coverage states and product metadata only: `
             + "no value, class or raster is served, so nothing is drawn." };
}

export function availability(id: LayerId, ctx: AvailabilityContext): Availability {
  const city = cityOf(ctx.city);
  const sourceLayer = BASEMAP_LAYER[id];
  if (sourceLayer) {
    if (!ctx.basemap) return { state: "loading", note: "Looking for the basemap archive…" };
    if (!ctx.basemap.available) return { state: "unavailable", reason: ctx.basemap.reason ?? "No basemap archive is installed." };
    if (!ctx.basemap.layers.has(sourceLayer)) return { state: "unavailable", reason: `The installed basemap archive has no "${sourceLayer}" layer.` };
    if (!basemapCovers(ctx.basemap, city.center[0], city.center[1])) {
      const b = ctx.basemap.bounds;
      return { state: "unavailable",
               reason: `The installed basemap archive does not reach ${city.label}`
                 + (b ? ` (it covers ${b[0].toFixed(2)}°E–${b[2].toFixed(2)}°E, ${Math.abs(b[1]).toFixed(2)}°S–${Math.abs(b[3]).toFixed(2)}°${b[3] < 0 ? "S" : "N"})` : "")
                 + ". Re-extract it with a bounding box that includes the county." };
    }
    const minZoom = LAYER[id].minZoom;
    if (minZoom !== undefined && ctx.zoom !== null && ctx.zoom !== undefined && ctx.zoom < minZoom) {
      return { state: "limited", note: `Zoom in: the archive holds these from zoom ${minZoom} (the map is at ${ctx.zoom.toFixed(1)}). Nothing is drawn at this zoom — that is not an absence of them.` };
    }
    return { state: "available", note: ctx.basemap.osmDate ? `OpenStreetMap data as of ${ctx.basemap.osmDate}` : undefined };
  }

  switch (id) {
    case "relief":
    case "elevationTint": {
      if (ctx.sceneState === "loading") return { state: "loading", note: "Asking the twin what terrain it serves…" };
      if (ctx.sceneState === "error") return { state: "unavailable", reason: `The twin did not answer (${ctx.sceneError ?? "unreachable"}): no terrain. The map is drawn flat.` };
      const t = ctx.scene?.terrain;
      if (!t?.available) return { state: "unavailable", reason: "This instance serves no terrain. The map is drawn flat." };
      const extent = t.counties?.[ctx.city]?.extent;
      if (t.counties && !extent) return { state: "unavailable", reason: `The terrain served here does not include ${city.label}.` };
      return { state: "available", note: t.surface ?? undefined };
    }
    case "twinBuildings": {
      if (ctx.sceneState === "loading") return { state: "loading", note: "Asking the twin what buildings it serves…" };
      if (ctx.sceneState === "error") return { state: "unavailable", reason: `The twin did not answer (${ctx.sceneError ?? "unreachable"}): no 3D buildings.` };
      const b = ctx.scene?.buildings;
      if (!b?.available || !b.tileset) return { state: "unavailable", reason: "This instance does not serve the 3D building tiles." };
      const county = b.counties?.[ctx.city];
      if (!county) return { state: "unavailable", reason: `No building tiles for ${city.label} on this instance.` };
      return { state: "available", note: `${county.buildings.toLocaleString()} buildings in ${city.label}` };
    }
    case "identities": {
      if (ctx.sceneState === "error") return { state: "unavailable", reason: "The twin is not answering: the identity registry cannot be read." };
      if (ctx.viewKm2 !== null && ctx.viewKm2 > 1) return { state: "limited", note: "Zoom in: the registry answers for views of 1 km² or less." };
      if (ctx.identitiesError) return { state: "limited", note: `The identity registry did not answer (${ctx.identitiesError}): no footprint can be shown. This is not a statement that no building here has an identity.` };
      return { state: "available" };
    }
    case "shops": {
      if (!ctx.shops.signedIn) return { state: "unavailable", reason: "Shops are shown to a signed-in Weespas session only." };
      if (ctx.twinBuildingsShown) {
        if (ctx.shops.partial) return { state: "limited", note: "The shops of some buildings could not be read — shops may be missing." };
        return { state: "available", note: `${ctx.shops.count} building${ctx.shops.count === 1 ? "" : "s"} in view with shops linked to ${ctx.shops.count === 1 ? "its" : "their"} permanent identity` };
      }
      if (!ctx.activeAoi) return { state: "unavailable", reason: `Shops are resolved to study-area buildings, and ${city.label} has no InSAR study area.` };
      if (ctx.shops.partial) return { state: "limited", note: "The shop list could not be read completely — shops may be missing." };
      return { state: "available", note: `${ctx.shops.count} in this study area` };
    }
    case "insarBuildings":
    case "insarReference":
    case "insarWatch":
    case "insarBlocks": {
      if (ctx.insarError) return { state: "unavailable", reason: `The InSAR service did not answer (${ctx.insarError}).` };
      if (!ctx.aois) return { state: "loading", note: "Asking the InSAR service for its study areas…" };
      const here = aoisOfCity(ctx.aois, ctx.city);
      if (here.length === 0) {
        return { state: "unavailable",
                 reason: `No InSAR study area has been processed for ${city.label}. County-wide processing is planned, not run. `
                   + "No observation here is not an observation of no movement." };
      }
      if (!ctx.bundle) return { state: "loading", note: `Loading ${ctx.activeAoi?.name ?? "the study area"}…` };
      if (ctx.twinBuildingsShown && (id === "insarBuildings" || id === "insarWatch")) {
        return { state: "limited",
                 note: id === "insarBuildings"
                   ? "The 3D city is shown: InSAR is read per building — select a building for its InSAR status. Switch this on for the study-area view (it takes the place of the 3D buildings)."
                   : "Drawn on the study-area buildings: switch on “Study-area buildings” for the study-area view." };
      }
      return { state: "limited",
               note: `${here.length} study area${here.length === 1 ? "" : "s"} in ${city.label}, each about ${((ctx.activeAoi?.side_m ?? 2000) / 1000).toFixed(0)} km across — not the whole city.` };
    }
    case "drainageNetwork":
      return { state: "missing", reason: "PE holds no drainage-network dataset. The twin's flood contract lists it as a layer that was never acquired.",
               dependency: "A drainage-network dataset and a twin route that serves it (flood layer flood_urban_drainage_network)." };
    case "waterDistribution":
      return { state: "missing", reason: "PE holds no water-distribution dataset: no pipes, mains or service areas exist in any PE service.",
               dependency: "A utility network dataset and a service that serves it." };
    case "groundwater":
      return { state: "missing", reason: "No PE service exposes groundwater. The InSAR database has a groundwater-anomaly column, but no endpoint returns it.",
               dependency: "An InSAR or twin endpoint that serves groundwater observations with their source and dates." };
    case "canopyRaster":
      return { state: "missing", reason: "ESA WorldCover land cover is held as a processing input on disk, but no PE service serves it to a client.",
               dependency: "A raster or vector-tile route for the land-cover / canopy layer." };
    case "floodScreening": return hazard(ctx.flood, "flood");
    case "landslideScreening": return hazard(ctx.landslide, "landslide");
    case "infraBridges":
    case "infraRoads":
    case "infraDams":
    case "infraFacilities":
    case "infraUtilities":
    case "infraRestricted":
      return infraAvailability(id, ctx.infrastructure, city.county, ctx.viewKm2);
    default:
      return { state: "available" };
  }
}

/** Can the layer be switched on at all? */
export function isSwitchable(a: Availability): boolean {
  return a.state === "available" || a.state === "limited";
}

export const AVAILABILITY_LABEL: Record<Availability["state"], string> = {
  available: "Available", limited: "Limited", unavailable: "No data here", missing: "Not in PE", status_only: "Status only", loading: "Checking…",
};

/** The text a row shows for its availability (the reason, or the note). */
export function availabilityText(a: Availability): string | null {
  if (a.state === "unavailable" || a.state === "missing") return a.reason;
  return a.note ?? null;
}
