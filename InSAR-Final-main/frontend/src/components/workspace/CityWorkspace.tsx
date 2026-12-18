/**
 * The city workspace — the one geospatial screen of the InSAR client.
 *
 * InSAR is the platform; the twin is the city it is read in. One map holds both: the twin's terrain and 3D buildings
 * and the basemap's roads, water and vegetation are the city; the InSAR study areas are layers of that city, drawn on
 * the same terrain. What the user looks at is chosen with layers, not with pages:
 *
 *   map (centre)        WorkspaceMap — the single WebGL scene
 *   layers (left)       LayerPanel — every layer, grouped, with its availability HERE and its legend
 *   details (right)     collapsible cards: the selected building, the study area, the map key, data and sources
 *   small screens       the map stays the screen; layers and details live in a bottom sheet that collapses to a tab bar
 *
 * The buildings are drawn one way at a time (lib/workspace/layers BUILDING_REPRESENTATION): the twin's inventory as the
 * 3D city — where InSAR is an analysis read per building (its status for every building, lib/workspace/insarStatus;
 * the readings of a building whose identity a generation links) — or the standalone study-area view, the InSAR
 * study area's own footprints, its time series, CSV export and deep links. InSAR never clips or hides the twin.
 *
 * The workspace degrades by source, never as a whole: without the twin it is a flat map with the InSAR study areas;
 * without the InSAR service it is the 3D city; without a basemap archive it is terrain and buildings. Each layer says
 * which of those it is missing.
 *
 * URL: `/` and `?view=3d` both open the workspace (`?view=3d` is the address the 3D city model had, and still works);
 * `ref` is the selected twin building, `at=lon,lat[,zoom]` a place to open on. The Weespas deep link (`?aoi=&building=`)
 * selects a study-area building.
 */
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { deformationWord, type Bundle } from "../../lib/bundle";
import { getReturnUrl, getTelemetryToken, initTelemetryFromUrl } from "../../lib/telemetry";
import { TwinApiError, twinApi, type Feature, type Scene3D } from "../../lib/twinApi";
import type { PickedBuilding } from "../../lib/twin3d/identity";
import { createSceneStream, warmStreamWorker } from "../../lib/twin3d/sceneStream";
import { clearPrefetched, prefetchTerrain } from "../../lib/twin3d/terrainPrefetch";
import { E2E_HOOKS } from "../../lib/twin3d/options";
import type { StreamStats, TileSource } from "../../lib/twin3d/tileStream";
import { useAoiBundle, useAoiRegistry, type ApiError } from "../../lib/useAois";
import { initialCamera, navigate, useView } from "../../lib/view";
import { basemapCovers, probeBasemap, type BasemapInfo } from "../../lib/workspace/basemap";
import { CITIES, aoisOfCity, cityAt, cityOf, cityOfAoi, type CityKey } from "../../lib/workspace/cities";
import { DemSampler, groundHeights, type GroundHeights } from "../../lib/workspace/dem";
import {
  GROUPS, LAYER, LAYERS, availability, deckLayersAllowed, defaultLayerStates, isSwitchable, switchLayer,
  type Availability, type AvailabilityContext, type HazardCoverage, type LayerId, type LayerStates, type LegendItem,
} from "../../lib/workspace/layers";
import {
  INSAR_STATE_LABEL, aoiAt, buildInsarIndex, buildingAnchor, centreOf, classifyTwinBuilding, countStates, identitiesOf, type InsarCounts,
} from "../../lib/workspace/insarStatus";
const SETTLE_SHOP_POINTS_MS = 400;
// M11 / WP-C11: the shops of the twin's buildings come from Commerce's public discovery contract, drawn only for
// identities the twin confirms as active admitted buildings (lib/workspace/commerceDiscovery.ts)
import {
  bboxParam, devPlacementsEnabled, fetchDevPlacements, fetchShops, selectMarkers, standalonePoints, useDiscoveryBuildings,
  type DiscoveryCard, type MarkerInput, type SimulatedPlacement,
} from "../../lib/workspace/commerceDiscovery";
import type { IdentityCollection } from "../../lib/workspace/mapStyle";
import { INFRA_MAX_VIEW_KM2 } from "../../lib/workspace/infrastructure";
import type { Theme } from "../../lib/workspace/palette";
import { DataProvenanceNote, ExportButton, NarrativeCard, PhenomenonLegend } from "../ThreatSidebar";
import { Chip, ErrorNote } from "../identity/ui";
import RadarLoader from "../ui/RadarLoader";
import { BuildingInspector, type Selection } from "./BuildingInspector";
import { DiscoveryPopup, ShopCard } from "./DiscoveryPopup";
import { DiscoveryWorkbench } from "./DiscoveryWorkbench";
import { StreetExplorer, type TraceMap } from "./StreetExplorer";
import { UrbanAnalysis } from "./UrbanAnalysisPanel";
import { LayerPanel, type MetricOption } from "./LayerPanel";
import { InfrastructureInfo, InfrastructurePanel } from "./Infrastructure";
import { useInfrastructure } from "./useInfrastructure";
import type { SceneHandle, ShopMarker, ShopPoint, ViewReport } from "./WorkspaceMap";
import { InsarScene, NO_INSAR_INFO, type InsarInfo } from "./InsarScene";
import type { InsarLayersInput, Metric } from "./useInsarLayers";
import { Card, Icon, IconButton, LegendList } from "./ui";

// The worker the tile stream runs in is started as soon as this module runs (code only): it is running when the scene
// description arrives. It is asked for before the map's chunks, which are ~30 times its size (14 §15).
warmStreamWorker();
// The WebGL scene's chunk — and with it the map libraries, chunks of their own (vite.config.ts) — is requested now as
// well, while the scene description is being asked for, not when the scene is first rendered (05 P-07).
const mapChunk = import("./WorkspaceMap");
const WorkspaceMap = lazy(() => mapChunk.then((m) => ({ default: m.WorkspaceMap })));

/** The longest the map waits for a stream ON THIS THREAD to have asked for the first view's tiles. */
const PRIME_WAIT_MS = 2500;
/** The longest the map waits for the twin and the InSAR registry to answer before it opens with what it has. */
const SOURCES_WAIT_MS = 4000;
const AOI_ZOOM = 15.2;

type CardId = "building" | "area" | "key" | "data";
type SheetTab = "layers" | "building" | "area";
type SheetSize = "peek" | "half" | "full";

function useWide(query: string): boolean {
  const read = () => (typeof window === "undefined" || typeof window.matchMedia !== "function" ? true : window.matchMedia(query).matches);
  const [wide, setWide] = useState(read);
  useEffect(() => {
    if (typeof window.matchMedia !== "function") return;
    const mq = window.matchMedia(query);
    const on = () => setWide(mq.matches);
    mq.addEventListener("change", on);
    on();
    return () => mq.removeEventListener("change", on);
  }, [query]);
  return wide;
}

const errorText = (e: ApiError | null): string | null =>
  !e ? null : e.kind === "http" ? `HTTP ${e.status}` : e.kind === "parse" ? "the answer could not be decoded" : "unreachable";

export function CityWorkspace() {
  const { ref: selectedRef } = useView();
  // Deep-link target from a Weespas "View on risk map" link (?aoi=&building=), read once. Also captures + strips the
  // telemetry token (?wt). Null on a normal load.
  const deepLink = useRef(initTelemetryFromUrl());
  const linked = useRef(initialCamera());

  // ---- the InSAR service: study areas, and the bundle of the active one ------------------------------------------
  const { aois, error: regErr } = useAoiRegistry();
  const [city, setCity] = useState<CityKey>(() => (linked.current ? cityAt(linked.current.center[0], linked.current.center[1]) : null) ?? "nairobi");
  const [activeCode, setActiveCode] = useState<string | null>(null);
  const seeded = useRef(false);
  useEffect(() => {
    if (seeded.current || !aois) return;
    seeded.current = true;
    const wanted = deepLink.current.aoi;
    const hit = wanted ? aois.find((a) => a.aoi_code === wanted) : undefined;
    if (hit) {
      const c = cityOfAoi(hit);
      if (c) setCity(c);
      setActiveCode(hit.aoi_code);
      return;
    }
    // the study area the place linked in the URL lies in, else the first one of the city
    const at = linked.current?.center;
    const here = aoisOfCity(aois, city);
    const inView = at ? here.find((a) => a.bbox[0] <= at[0] && at[0] <= a.bbox[2] && a.bbox[1] <= at[1] && at[1] <= a.bbox[3]) : undefined;
    setActiveCode((inView ?? here[0])?.aoi_code ?? null);
  }, [aois, city]);
  const { bundle, error: bundleErr } = useAoiBundle(activeCode);
  const cityAois = useMemo(() => aoisOfCity(aois, city), [aois, city]);
  const activeAoi = aois?.find((a) => a.aoi_code === activeCode) ?? null;
  const insarError = errorText(regErr) ?? errorText(bundleErr);

  // ---- the twin: what 3D content it serves -------------------------------------------------------------------------
  const [scene, setScene] = useState<Scene3D | null>(null);
  const [fatal, setFatal] = useState<TwinApiError | null>(null);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let alive = true;
    setFatal(null);
    twinApi.scene3d().then((s) => { if (alive) setScene(s); }).catch((err) => {
      if (alive) setFatal(err instanceof TwinApiError ? err : new TwinApiError(0, "error", "The 3D content service could not be reached"));
    });
    return () => { alive = false; };
  }, [attempt]);
  const sceneState: "loading" | "ready" | "error" = scene ? "ready" : fatal ? "error" : "loading";
  const twinBuildings = !!(scene?.buildings.available && scene.buildings.tileset);
  const hasTerrain = !!(scene?.terrain.available && scene.terrain.tiles);

  // ---- the basemap archive -----------------------------------------------------------------------------------------
  const [basemap, setBasemap] = useState<BasemapInfo | null>(null);
  useEffect(() => { let alive = true; void probeBasemap().then((b) => { if (alive) setBasemap(b); }); return () => { alive = false; }; }, []);

  // ---- what the workspace shows --------------------------------------------------------------------------------------
  const wide = useWide("(min-width: 1024px)");
  const roomy = useWide("(min-width: 1280px)");
  const [theme, setTheme] = useState<Theme>("natural");
  const [dimension, setDimension] = useState<"3d" | "2d">("3d");
  // A Weespas deep link to a study-area building (?aoi=&building=) opens the study-area view: the building is one of
  // the study area's own footprints.
  const [layerStates, setLayerStates] = useState<LayerStates>(() => (deepLink.current.building !== null && deepLink.current.aoi
    ? switchLayer(defaultLayerStates(), "insarBuildings", true) : defaultLayerStates()));
  const [metric, setMetric] = useState<Metric>("rank");
  const [monthIdx, setMonthIdx] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [collapsed, setCollapsed] = useState<Record<CardId, boolean>>({ building: false, area: false, key: false, data: true });
  const [layersOpen, setLayersOpen] = useState(roomy);
  const [detailsOpen, setDetailsOpen] = useState(true);
  const [sheet, setSheet] = useState<SheetSize>("peek");
  const [sheetTab, setSheetTab] = useState<SheetTab>("layers");
  const [fullscreen, setFullscreen] = useState(false);
  const [fsPanel, setFsPanel] = useState<"layers" | "details" | null>(null);
  const [view, setView] = useState<ViewReport | null>(null);
  const [stats, setStats] = useState<StreamStats | null>(null);
  const [retry, setRetry] = useState(0);
  const [goTo, setGoTo] = useState<{ center: [number, number]; zoom: number; n: number; key: string } | null>(null);
  const fly = useCallback((center: [number, number], zoom: number, key = "") => setGoTo((cur) => ({ center, zoom, n: (cur?.key === key ? cur.n : 0) + 1, key })), []);

  // ---- selection: one building at a time, of one kind ---------------------------------------------------------------
  const [insarRow, setInsarRow] = useState<number | null>(null);
  const [identityWsp, setIdentityWsp] = useState<string | null>(null);
  const [picked, setPicked] = useState<PickedBuilding | null>(null);
  const selection: Selection | null = insarRow !== null ? { kind: "insar", row: insarRow } : identityWsp ? { kind: "identity", wspId: identityWsp }
    : selectedRef ? { kind: "twin", ref: selectedRef } : null;
  const reveal = useCallback(() => {
    setCollapsed((c) => (c.building ? { ...c, building: false } : c));
    setSheetTab("building");
    setSheet((s) => (s === "peek" ? "half" : s));
  }, []);
  // the map reports the twin building it picked (null: a click on the ground), or the one it found for a deep-linked `ref`
  const onPick = useCallback((b: PickedBuilding | null) => {
    setPicked(b);
    setInsarRow(null);
    setIdentityWsp(null);
    navigate({ ref: b ? b.properties.buildingRef : null }, true);
    if (b) reveal();
  }, [reveal]);
  const onResolved = useCallback((b: PickedBuilding | null) => setPicked(b), []);
  useEffect(() => { if (!selectedRef) setPicked(null); }, [selectedRef]);
  const selectInsar = useCallback((row: number) => {
    setInsarRow(row);
    setIdentityWsp(null);
    setPicked(null);
    navigate({ ref: null }, true);
    reveal();
  }, [reveal]);
  const selectIdentity = useCallback((wspId: string) => {
    setIdentityWsp(wspId);
    setInsarRow(null);
    setPicked(null);
    navigate({ ref: null }, true);
    reveal();
  }, [reveal]);
  const clearSelection = useCallback(() => { setInsarRow(null); setIdentityWsp(null); setPicked(null); navigate({ ref: null }, true); }, []);
  /** Select a twin building by its reference (the map finds it in the tiles in view and reports it: onResolved). */
  const selectTwinRef = useCallback((ref: string) => {
    setInsarRow(null);
    setIdentityWsp(null);
    setPicked(null);
    navigate({ ref }, true);
    reveal();
  }, [reveal]);

  // a study area's rows, month and playback belong to it: leaving it leaves them
  useEffect(() => { setInsarRow(null); setMonthIdx(0); setPlaying(false); }, [activeCode]);

  // ---- the building-tile stream: started with the scene, before the map exists (lib/twin3d/sceneStream.ts) ---------
  const startView = useCallback((): { center: [number, number]; zoom: number } => {
    if (linked.current) return { center: linked.current.center, zoom: linked.current.zoom ?? AOI_ZOOM };
    const aoi = activeAoi ?? aoisOfCity(aois, city)[0];
    if (aoi) return { center: [aoi.center_lon, aoi.center_lat], zoom: AOI_ZOOM };
    const c = cityOf(city);
    return { center: c.center, zoom: c.zoom };
  }, [activeAoi, aois, city]);
  const startRef = useRef(startView);
  startRef.current = startView;
  const stream = useMemo(() => {
    if (!scene?.buildings.available || !scene.buildings.tileset) return null;
    const v = startRef.current();
    prefetchTerrain(scene.terrain, v.center, v.zoom);        // the terrain tiles the first view is certain to need
    return createSceneStream(scene, { ...v, pitch: 60, bearing: -20, width: Math.max(320, window.innerWidth - (window.innerWidth >= 1024 ? 384 : 0)),
                                      height: Math.max(240, window.innerHeight - 49) });
  }, [scene]);
  useEffect(() => () => { if (stream) { stream.dispose(); clearPrefetched(); } }, [stream]);
  // The map is set up once the stream says it may be (TileSource.primed): at once when the stream runs in a worker,
  // and for a stream on this thread once it has asked for the first view's tiles — or after PRIME_WAIT_MS at the latest.
  const [primed, setPrimed] = useState<TileSource | null>(null);
  useEffect(() => {
    if (!stream) return;
    let alive = true;
    const go = () => { if (alive) setPrimed(stream); };
    const timer = window.setTimeout(go, PRIME_WAIT_MS);
    void stream.primed.then(go);
    return () => { alive = false; window.clearTimeout(timer); };
  }, [stream]);
  // The map opens when its sources have answered — or, when one of them does not, with what there is.
  const [waited, setWaited] = useState(false);
  useEffect(() => { const t = window.setTimeout(() => setWaited(true), SOURCES_WAIT_MS); return () => window.clearTimeout(t); }, []);
  // Once it is open it stays open: a source that is asked again (a retry), or one that answers late, changes what the
  // one mounted map shows — the map is not taken away, and its camera is kept.
  const opened = useRef(false);
  const settledNow = (sceneState !== "loading" && (aois !== null || regErr !== null)) || waited;
  const sourcesSettled = opened.current || settledNow;
  // What the map is given: the scene and its stream together, and a new stream only once it is primed.
  const given = useRef<{ scene: Scene3D | null; stream: TileSource | null }>({ scene: null, stream: null });
  if (!stream || primed === stream) given.current = { scene, stream };
  const mapReady = sourcesSettled && (opened.current || !stream || primed === stream);
  if (mapReady) opened.current = true;

  // ---- ground heights of the study area's footprints (the same elevation tiles the terrain is drawn from) -----------
  const sampler = useMemo(() => (scene?.terrain.available && scene.terrain.tiles ? new DemSampler(scene.terrain) : null), [scene]);
  const [groundState, setGroundState] = useState<{ bundle: Bundle; sampler: DemSampler | null; ground: GroundHeights } | null>(null);
  useEffect(() => {
    if (!bundle || !sourcesSettled) return;
    let alive = true;
    (async () => {
      const [w, s, e, n] = bundle.header.aoi.bbox;
      const ref = bundle.header.aoi.reference;
      await sampler?.prepare([w, s, e, s, w, n, e, n, ...(ref && Number.isFinite(ref.lon) ? [ref.lon, ref.lat] : [])]);
      const ground = await groundHeights(sampler, bundle.ringCoords, bundle.ringOffsets);
      if (alive) setGroundState({ bundle, sampler, ground });
    })().catch(() => { /* the study area is then simply not drawn; its layer says it is loading */ });
    return () => { alive = false; };
  }, [bundle, sampler, sourcesSettled]);
  const ground = groundState && groundState.bundle === bundle && groundState.sampler === sampler ? groundState.ground : null;
  // eslint-disable-next-line react-hooks/exhaustive-deps -- `ground` is the reason the heights are there to read
  const groundAt = useCallback((lon: number, lat: number) => sampler?.at(lon, lat) ?? 0, [sampler, ground]);

  // ---- hazard screening: coverage states of the city's county, when the twin answers -------------------------------
  const [flood, setFlood] = useState<HazardCoverage>({ state: "loading" });
  const [landslide, setLandslide] = useState<HazardCoverage>({ state: "loading" });
  useEffect(() => {
    if (sceneState === "loading") return;
    if (sceneState === "error") {
      const off: HazardCoverage = { state: "error", message: "the twin is not answering" };
      setFlood(off); setLandslide(off);
      return;
    }
    let alive = true;
    const county = cityOf(city).county;
    const read = (call: () => Promise<{ statement: string; coverage: { layer: string; title: string; state: string; products: number; county: string }[] }>, set: (c: HazardCoverage) => void) => {
      set({ state: "loading" });
      let p: Promise<{ statement: string; coverage: { layer: string; title: string; state: string; products: number; county: string }[] }>;
      try { p = Promise.resolve(call()); } catch (err) { p = Promise.reject(err); }
      p.then((a) => {
        if (!alive) return;
        if (!a || !Array.isArray(a.coverage)) { set({ state: "error", message: "the answer could not be read" }); return; }
        set({ state: "ready", statement: a.statement,
              layers: a.coverage.filter((c) => c.county === county).map((c) => ({ layer: c.layer, title: c.title, state: c.state, products: c.products })) });
      }).catch((err) => { if (alive) set({ state: "error", message: err instanceof TwinApiError ? err.message : "the coverage service is not answering" }); });
    };
    read(() => twinApi.floodCoverage(county), setFlood);
    read(() => twinApi.landslideCoverage(county), setLandslide);
    return () => { alive = false; };
  }, [city, sceneState]);

  // ---- registered identities in view (the identities layer) ---------------------------------------------------------
  const [assets, setAssets] = useState<Feature[]>([]);
  const [assetsError, setAssetsError] = useState<string | null>(null);
  const identitiesOn = layerStates.identities.on;
  const viewBox = view && view.km2 <= 1 ? view.bbox.map((v) => v.toFixed(5)).join(",") : null;
  useEffect(() => {
    setAssetsError(null);
    if (!identitiesOn || !viewBox || sceneState !== "ready") { setAssets([]); return; }
    let alive = true;
    const bbox = viewBox.split(",").map(Number) as [number, number, number, number];
    let call: Promise<{ features: Feature[] }>;
    try { call = twinApi.assetsInBbox(bbox); } catch (err) { call = Promise.reject(err); }
    call.then((page) => { if (alive) setAssets(page.features ?? []); }).catch((err) => {
      if (!alive) return;
      setAssets([]);
      setAssetsError(err instanceof TwinApiError ? err.message : "the registry could not be reached");
    });
    return () => { alive = false; };
  }, [identitiesOn, viewBox, sceneState]);
  const identities = useMemo<IdentityCollection | null>(() => (!identitiesOn ? null : {
    type: "FeatureCollection",
    features: assets.map((a) => ({ type: "Feature", geometry: a.geometry, properties: { wsp_id: a.wsp_id, status: a.status, selected: a.wsp_id === identityWsp } })),
  }), [identitiesOn, assets, identityWsp]);

  // ---- critical infrastructure (M10): coverage of every family and county, public records in view -------------------
  const infra = useInfrastructure({ sceneState, layerStates, county: cityOf(city).county, viewKm2: view?.km2 ?? null,
                                    viewBox: view && view.km2 <= INFRA_MAX_VIEW_KM2 ? [...view.bbox] as [number, number, number, number] : null });

  // (what the InSAR scene last reported about shops: declared here, set further down)
  const [shopsSeen, setShopsSeen] = useState({ count: 0, partial: false });
  // ---- availability of every layer, here ---------------------------------------------------------------------------
  const signedIn = !!getTelemetryToken();
  const [twinShopsSeen, setTwinShopsSeen] = useState({ count: 0, partial: false });
  const ctx: AvailabilityContext = useMemo(() => {
    const base: AvailabilityContext = {
      city, basemap, scene, sceneState, sceneError: fatal?.message ?? null, aois, insarError, activeAoi, bundle: ground ? bundle : null,
      shops: { ...shopsSeen, signedIn }, flood, landslide, viewKm2: view?.km2 ?? null, identitiesError: assetsError,
      zoom: view ? Math.round(view.zoom * 10) / 10 : null, infrastructure: infra.context,
    };
    // the building representation: the twin's 3D buildings when they are switched on and there are any here
    const twinShown = layerStates.twinBuildings.on && isSwitchable(availability("twinBuildings", base));
    return { ...base, twinBuildingsShown: twinShown, shops: { ...(twinShown ? twinShopsSeen : shopsSeen), signedIn } };
  }, [view?.zoom, city, basemap, scene, sceneState, fatal, aois, insarError, activeAoi, bundle, ground, shopsSeen, twinShopsSeen, signedIn, flood, landslide, view?.km2, assetsError,
      layerStates.twinBuildings.on, infra.context]);
  const twinShown = !!ctx.twinBuildingsShown;
  const mode: "twin" | "insar" = twinShown ? "twin" : "insar";
  const avail = useMemo(() => Object.fromEntries(LAYERS.map((l) => [l.id, availability(l.id, ctx)])) as Record<LayerId, Availability>, [ctx]);
  /** What the map draws: a layer that has nothing to show here is off, whatever its switch says — and the buildings are
   *  drawn one way only: while the twin's 3D buildings are drawn, the study area's footprints are not. */
  const effective = useMemo(() => {
    const e = Object.fromEntries(LAYERS.map((l) => [l.id, { on: l.kind === "map" && layerStates[l.id].on && isSwitchable(avail[l.id]), opacity: layerStates[l.id].opacity }])) as LayerStates;
    if (e.twinBuildings.on) e.insarBuildings = { ...e.insarBuildings, on: false };
    return e;
  }, [layerStates, avail]);
  const isOn = useCallback((id: LayerId) => effective[id].on, [effective]);
  // without the twin's blocks, the basemap's flat footprints stand in for the buildings (once, when the twin has answered)
  const footprintsDefaulted = useRef(false);
  useEffect(() => {
    if (footprintsDefaulted.current || sceneState === "loading") return;
    footprintsDefaulted.current = true;
    // … and the study area's own footprints are the buildings: the study-area view is the only one there is
    if (!twinBuildings) setLayerStates((s) => ({ ...s, footprints: { ...s.footprints, on: true }, insarBuildings: { ...s.insarBuildings, on: true } }));
  }, [sceneState, twinBuildings]);

  // Where the basemap archive does not reach, there are no roads, water or vegetation to give the ground a face: the
  // elevation tint (the terrain's own data) stands in — until the user decides about that layer themselves.
  const tintTouched = useRef(false);
  const cityCovered = basemap === null ? null : basemapCovers(basemap, cityOf(city).center[0], cityOf(city).center[1]);
  useEffect(() => {
    if (tintTouched.current || cityCovered === null || !hasTerrain) return;
    setLayerStates((s) => (s.elevationTint.on === !cityCovered ? s : { ...s, elevationTint: { ...s.elevationTint, on: !cityCovered } }));
  }, [cityCovered, hasTerrain]);

  // ---- the InSAR study area as layers of the scene -----------------------------------------------------------------
  const sceneHandle = useRef<SceneHandle | null>(null);
  const [deepLinkFocus, setDeepLinkFocus] = useState(0);
  // The hook itself runs in InsarScene (beside the map): its per-frame state must not re-render this whole screen.
  const [insarInfo, setInsarInfo] = useState<InsarInfo>(NO_INSAR_INFO);
  const focusRef = useRef<(row: number) => void>(() => undefined);
  const focusBuilding = useCallback((row: number) => focusRef.current(row), []);
  const onDeepLinkFocus = useCallback(() => setDeepLinkFocus((n) => n + 1), []);
  const insarScene = useCallback(() => {
    const h = sceneHandle.current;
    return h ? { pickObjects: (o: { x: number; y: number; width: number; height: number; layerIds: string[] }) => h.overlay.pickObjects(o) as { object?: unknown }[],
                 canvas: h.map.getCanvas() } : null;
  }, []);
  // what the InSAR overlay may draw in this representation: in the 3D city, no study-area footprints (nor their watch
  // outlines or shop pins) — no second set of buildings over the twin's
  const allowed = deckLayersAllowed(mode);
  const insarInput: InsarLayersInput = {
    bundle, activeCode, metric, monthIdx, selectedRow: insarRow, onSelect: selectInsar,
    show: { buildings: isOn("insarBuildings") && allowed.includes("insarBuildings"), blocks: isOn("insarBlocks"), watch: isOn("insarWatch") && isOn("insarBuildings") && allowed.includes("insarWatch"),
            reference: isOn("insarReference"), shops: isOn("shops") && isOn("insarBuildings") && allowed.includes("shops") },
    ground, groundAt, flyTo: fly, deepLinkBuilding: deepLink.current.building, onDeepLinkFocus, scene: insarScene,
  };
  const onInsarInfo = useCallback((info: InsarInfo) => {
    setInsarInfo(info);
    setShopsSeen((cur) => (cur.count === info.shops.count && cur.partial === info.shops.partial ? cur : info.shops));
  }, []);
  const onScene = useCallback((h: SceneHandle | null) => { sceneHandle.current = h; }, []);
  const getTraceMap = useCallback(() => (sceneHandle.current?.map ?? null) as unknown as TraceMap | null, []);
  // Arriving via "View Building Risk Analysis": the building's analysis is brought into view (the user came for it).
  const buildingCard = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!deepLinkFocus) return;
    reveal();
    buildingCard.current?.scrollIntoView?.({ block: "start", behavior: "smooth" });
  }, [deepLinkFocus, reveal]);
  // Synthetic footprints are demonstration shapes that stand for no real building; simulated values are no
  // observation: the map says so wherever they are shown.
  const syntheticFootprints = !!bundle && (bundle.header.data_provenance === "synthetic" || bundle.header.aoi.footprint_source === "synthetic");
  const simulated = !!bundle && deformationWord(bundle.header) === "simulated";

  // ---- InSAR per twin building (the 3D city): its status, from identity links and the study areas' extents ---------
  const insarIndex = useMemo(() => buildInsarIndex({
    aois, registryError: errorText(regErr),
    bundles: bundle && activeCode ? new Map([[activeCode, bundle]]) : new Map(),
    bundleErrors: activeCode && bundleErr ? new Map([[activeCode, errorText(bundleErr) ?? "error"]]) : undefined,
  }), [aois, regErr, bundle, activeCode, bundleErr]);
  const pickedTile = picked && stream ? stream.tile(picked.tileId) : undefined;
  const pickedCentre = useMemo(() => (pickedTile && picked ? centreOf(pickedTile.mesh, picked.index) : null), [pickedTile, picked]);
  const pickedAnchor = useMemo(() => (pickedTile && picked ? buildingAnchor(pickedTile.mesh, picked.index) : null), [pickedTile, picked]);
  const twinInsar = useMemo(() => (picked ? classifyTwinBuilding(insarIndex, picked.ref, pickedCentre) : null), [picked, insarIndex, pickedCentre]);
  // a building selected inside another study area: that study area's data is read (its status is "unavailable" until then)
  const pickedAoi = pickedCentre ? aoiAt(aois, pickedCentre[0], pickedCentre[1])?.aoi_code ?? null : null;
  useEffect(() => { if (pickedAoi) setActiveCode((cur) => (cur === pickedAoi ? cur : pickedAoi)); }, [pickedAoi]);
  // every twin building in view, counted by state (a tile is evaluated once per index: lib/workspace/insarStatus)
  const insarCounts: InsarCounts | null = useMemo(() => (twinShown && stream && stats?.ready ? countStates(insarIndex, stream.tiles()) : null),
    [twinShown, stream, stats, insarIndex]);

  // ---- Weespas shops in the twin's buildings: one batched request per settled view, cart markers over the roofs ------
  const twinShopsOn = twinShown && layerStates.shops.on && signedIn;
  const inView = useMemo(() => {
    if (!twinShopsOn || !stream || !stats?.ready) return { ids: [] as string[], key: "" };
    const ids = new Set<string>();
    for (const t of stream.tiles()) for (const { wsp } of identitiesOf(t)) ids.add(wsp);
    const sorted = [...ids].sort();
    return { ids: sorted, key: sorted.join(",") };
  }, [twinShopsOn, stream, stats]);
  const buildingShops = useDiscoveryBuildings(inView.ids, inView.key, twinShopsOn);
  const [streetOpen, setStreetOpen] = useState(false);
  const [workbenchOpen, setWorkbenchOpen] = useState(false);
  // WP-C11: ONE selection shared by the discovery lists and the map (a shop, and its confirmed building if any), and a
  // request to open a shop's profile in the workbench (from a building popup, a shop point or the street list)
  const [selectedShop, setSelectedShop] = useState<{ id: string; wsp: string | null } | null>(null);
  const [profileRequest, setProfileRequest] = useState<{ shopId: string; n: number } | null>(null);
  const openProfile = useCallback((shopId: string) => { setWorkbenchOpen(true); setProfileRequest((p) => ({ shopId, n: (p?.n ?? 0) + 1 })); }, []);
  const markersMemo = useRef<{ sig: string; list: ShopMarker[] }>({ sig: "", list: [] });
  // one marker per eligible building, ONLY from the tile features drawn now and inside the current view
  const shopMarkers = useMemo(() => {
    if (!twinShopsOn || !stream || buildingShops.byWsp.size === 0) return null;
    const features: MarkerInput[] = [];
    for (const t of stream.tiles()) {
      for (const { k, wsp } of identitiesOf(t)) {
        if (!buildingShops.byWsp.has(wsp)) continue;
        const a = buildingAnchor(t.mesh, k);
        if (a) features.push({ wsp, lon: a.lon, lat: a.lat, top: a.top });
      }
    }
    // development identities (development tap) are labelled on their markers; the building of the shop selected in
    // the list is highlighted (map ↔ list selection)
    const list: ShopMarker[] = selectMarkers(features, buildingShops.byWsp, view?.bbox ?? null, buildingShops.development)
      .map((m) => ({ ...m, selected: selectedShop?.wsp === m.wspId }));
    const sig = list.map((m) => `${m.wspId}:${m.count}:${m.lon.toFixed(7)}:${m.lat.toFixed(7)}:${m.top.toFixed(2)}:${m.development ? "d" : "g"}:${m.selected ? "s" : ""}`).join("|");
    if (sig !== markersMemo.current.sig) markersMemo.current = { sig, list };
    return markersMemo.current.list;
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `stats` is the reason the tiles in view are read again
  }, [twinShopsOn, stream, stats, buildingShops.byWsp, buildingShops.development, view?.bbox, selectedShop]);
  // unlinked shops with a published point in view: standalone points (never building markers); in a development build
  // that asks for it, simulated development placements, labelled as such
  const viewBbox = view?.bbox ? bboxParam(view.bbox) : null;
  const [points, setPoints] = useState<{ shops: DiscoveryCard[]; simulated: SimulatedPlacement[]; state: string; reason: string | null }>(
    { shops: [], simulated: [], state: "idle", reason: null });
  const [pointsAgain, setPointsAgain] = useState(0);
  const pointsRetry = useRef({ n: 0 });
  useEffect(() => {
    if (!twinShopsOn) { setPoints({ shops: [], simulated: [], state: "idle", reason: null }); return; }
    if (!viewBbox) { setPoints((p) => ({ ...p, shops: [], simulated: [], state: "zoom-in", reason: null })); return; }
    let alive = true;
    let retry = 0;
    const timer = window.setTimeout(() => {
      setPoints((p) => ({ ...p, state: "loading" }));
      void Promise.all([fetchShops({}, { bbox: viewBbox, limit: 50 }),
                        devPlacementsEnabled() ? fetchDevPlacements(viewBbox) : Promise.resolve(null)]).then(([a, d]) => {
        if (!alive) return;            // a newer view asked again: this answer is for a view no longer shown
        setPoints({ shops: standalonePoints(a.items), simulated: d?.items ?? [], state: a.state, reason: a.reason });
        // WP-C11: a building link the registry could not be asked about in time ("unverified") is asked again shortly
        // (a few times) — a linked shop must not stay drawn as a standalone point because the twin was busy once
        if ((a.items ?? []).some((c) => c.link?.state === "unverified") && pointsRetry.current.n < 4) {
          pointsRetry.current.n += 1;
          retry = window.setTimeout(() => { if (alive) setPointsAgain((n) => n + 1); }, 5000);
        }
      });
    }, SETTLE_SHOP_POINTS_MS);
    return () => { alive = false; window.clearTimeout(timer); if (retry) window.clearTimeout(retry); };
  }, [twinShopsOn, viewBbox, pointsAgain]);
  useEffect(() => { pointsRetry.current = { n: 0 }; }, [viewBbox]);
  const shopPoints = useMemo<ShopPoint[] | null>(() => {
    if (!twinShopsOn) return null;
    const out: ShopPoint[] = points.shops.map((c) => ({ id: c.shop_id, kind: "shop", lon: c.location.lng!, lat: c.location.lat!, label: c.name,
      provenance: c.provenance.development_data === true ? "development" : c.provenance.development_data === false ? null : "unknown",
      selected: selectedShop?.id === c.shop_id }));
    for (const p of points.simulated) out.push({ id: `sim:${p.shop_id}`, kind: "simulated", lon: p.lng, lat: p.lat, label: p.name });
    return out.length ? out : null;
  }, [twinShopsOn, points, selectedShop]);
  const [pointOpen, setPointOpenRaw] = useState<ShopPoint | null>(null);
  // map → list: a shop point chosen on the map is the selection the workbench highlights
  const setPointOpen = useCallback((p: ShopPoint | null) => {
    setPointOpenRaw(p);
    if (p && p.kind === "shop") setSelectedShop({ id: p.id, wsp: null });
  }, []);
  useEffect(() => {
    const next = { count: shopMarkers?.length ?? 0, partial: buildingShops.partial };
    setTwinShopsSeen((cur) => (cur.count === next.count && cur.partial === next.partial ? cur : next));
  }, [shopMarkers, buildingShops.partial]);
  // leaving the 3D city for the study-area view leaves its building selection too (its building is no longer drawn)
  const wasTwinShown = useRef(twinShown);
  useEffect(() => {
    if (wasTwinShown.current && !twinShown && (picked || selectedRef)) { setPicked(null); navigate({ ref: null }, true); }
    wasTwinShown.current = twinShown;
  }, [twinShown, picked, selectedRef]);
  const [shopsOf, setShopsOf] = useState<string | null>(null);
  const openShops = useCallback((wspId: string) => setShopsOf(wspId), []);
  useEffect(() => { if (!twinShopsOn) setSelectedShop(null); }, [twinShopsOn]);
  // list → map: select the shop (and its confirmed building, whose marker is highlighted) and fly to its own point
  const showShopOnMap = useCallback((c: DiscoveryCard) => {
    setSelectedShop({ id: c.shop_id, wsp: c.building?.wsp_id ?? null });
    if (c.location.lat !== null && c.location.lng !== null) fly([c.location.lng, c.location.lat], 17, `shop:${c.shop_id}`);
  }, [fly]);
  const closeShops = useCallback(() => setShopsOf(null), []);
  useEffect(() => { if (!twinShopsOn) setShopsOf(null); }, [twinShopsOn]);

  // ---- playback ------------------------------------------------------------------------------------------------------
  useEffect(() => {
    if (!playing || !bundle) return;
    const id = window.setInterval(() => setMonthIdx((m) => (m + 1) % bundle.header.n_months), 320);
    return () => window.clearInterval(id);
  }, [playing, bundle]);
  // the time series belongs to the measured movements: playing or scrubbing shows vertical velocity
  const scrub = (m: number) => { setMonthIdx(m); if (metric === "rank") setMetric("subsidence"); };
  const togglePlay = () => { setPlaying((p) => !p); if (metric === "rank") setMetric("subsidence"); };

  // ---- places ----------------------------------------------------------------------------------------------------------
  const goCity = (key: CityKey) => {
    const first = aoisOfCity(aois, key)[0] ?? null;
    setCity(key);
    setActiveCode(first?.aoi_code ?? null);
    clearSelection();
    fly(first ? [first.center_lon, first.center_lat] : cityOf(key).center, first ? AOI_ZOOM : cityOf(key).zoom, key);
  };
  const goAoi = (code: string) => {
    const a = aois?.find((x) => x.aoi_code === code);
    if (!a) return;
    setActiveCode(code);
    fly([a.center_lon, a.center_lat], AOI_ZOOM, code);
  };
  // The city follows the camera: when the map is moved (by hand) into another city's county frame, the city tab, the
  // study areas offered and every layer's availability are that city's — not the one the user left. (Availability is
  // stated per city; without this, a map dragged from Nakuru to Nairobi would keep saying "no data here".)
  const followRef = useRef({ city, aois });
  followRef.current = { city, aois };
  useEffect(() => {
    if (!view) return;
    const here = cityAt(view.center[0], view.center[1]);
    if (!here || here === followRef.current.city) return;
    const there = aoisOfCity(followRef.current.aois, here);
    const under = there.find((a) => a.bbox[0] <= view.center[0] && view.center[0] <= a.bbox[2] && a.bbox[1] <= view.center[1] && view.center[1] <= a.bbox[3]);
    setCity(here);
    setActiveCode((under ?? there[0])?.aoi_code ?? null);
  }, [view]);
  const settled = sceneState !== "loading" && basemap !== null && (aois !== null || regErr !== null);
  const cityHasNothing = (key: CityKey) => {
    const c = cityOf(key);
    return settled && !scene?.buildings.counties?.[key] && !scene?.terrain.counties?.[key] && !basemapCovers(basemap, c.center[0], c.center[1]) && aoisOfCity(aois, key).length === 0;
  };

  // ---- fullscreen: the map takes the screen; nothing is unmounted, so nothing is lost on the way back --------------
  const root = useRef<HTMLDivElement>(null);
  const nativeWas = useRef(false);
  const enterFullscreen = () => {
    setFullscreen(true); setFsPanel(null);
    try { void root.current?.requestFullscreen?.()?.catch?.(() => undefined); } catch { /* not supported: the in-page fullscreen is the fullscreen */ }
  };
  const exitFullscreen = useCallback(() => {
    setFullscreen(false); setFsPanel(null);
    try { if (document.fullscreenElement) void document.exitFullscreen?.()?.catch?.(() => undefined); } catch { /* nothing to leave */ }
  }, []);
  useEffect(() => {
    if (!fullscreen) return;
    const onChange = () => { if (!document.fullscreenElement && nativeWas.current) exitFullscreen(); nativeWas.current = !!document.fullscreenElement; };
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") exitFullscreen(); };
    document.addEventListener("fullscreenchange", onChange);
    document.addEventListener("keydown", onKey);
    return () => { document.removeEventListener("fullscreenchange", onChange); document.removeEventListener("keydown", onKey); };
  }, [fullscreen, exitFullscreen]);

  // ---- legends ---------------------------------------------------------------------------------------------------------
  const nominal = scene?.buildings.height?.nominal_height_m ?? 3;
  const legendOf = useCallback((id: LayerId): LegendItem[] => {
    const items = LAYER[id].legend(theme);
    return id === "twinBuildings" ? items.map((it, i) => (i === 0 ? { ...it, label: `Height unknown — drawn at a nominal ${nominal} m` } : it)) : items;
  }, [theme, nominal]);
  const driftReportable = bundle?.header.dataset?.quality?.horizontal_drift?.reportable;
  const metricOptions: MetricOption[] = [
    { value: "subsidence", label: "Vertical velocity", unit: "mm/yr", note: "How fast each building sinks or rises, month by month." },
    { value: "drift", label: "East–west drift", unit: "mm/yr", note: driftReportable === false
        ? "This dataset has no validated two-direction decomposition: buildings without it are shown as no data."
        : "Sideways movement, where both satellite look directions were processed." },
    { value: "rank", label: "Screening rank", unit: "within this area", note: "Composite indicator ranking each building against the others here. Not a velocity; not validated." },
  ];

  // ---- e2e hook (see E2E_HOOKS): what the workspace holds, for a browser test --------------------------------------
  const hookState = { city, activeCode, metric, dimension, theme, fullscreen, monthIdx, selection, effective, avail, sheet, sheetTab, collapsed, layersOpen, detailsOpen,
                      groundFromTerrain: ground?.fromTerrain ?? null, insarDrawn: insarInfo.drawn, wide, mode, twinInsar: twinInsar ? { state: twinInsar.state, simulated: twinInsar.simulated } : null,
                      insarCounts, shopMarkers: shopMarkers?.map((m) => ({ wspId: m.wspId, count: m.count })) ?? [] };
  const hookRef = useRef(hookState);
  hookRef.current = hookState;
  useEffect(() => {
    if (!E2E_HOOKS || typeof window === "undefined") return;
    (window as unknown as { __cityWorkspaceE2E?: unknown }).__cityWorkspaceE2E = {
      state: () => hookRef.current,
      groundAt: (lon: number, lat: number) => samplerRef.current?.at(lon, lat) ?? null,
      selectInsar: (row: number) => selectInsarRef.current(row),
    };
    return () => { delete (window as unknown as { __cityWorkspaceE2E?: unknown }).__cityWorkspaceE2E; };
  }, []);
  const samplerRef = useRef(sampler);
  samplerRef.current = sampler;
  const selectInsarRef = useRef(selectInsar);
  selectInsarRef.current = selectInsar;

  // ---- render ------------------------------------------------------------------------------------------------------------
  const b = scene?.buildings;
  const working = !!stats && (stats.loading > 0 || stats.queued > 0);
  const onCount = LAYERS.filter((l) => effective[l.id].on).length;
  const showLayers = wide ? (fullscreen ? fsPanel === "layers" : layersOpen) : false;
  const showDetails = wide ? (fullscreen ? fsPanel === "details" : detailsOpen) : false;
  const floating = fullscreen ? "absolute inset-y-0 z-30 shadow-2xl shadow-black/60" : "";
  const twinStatus = !stream ? null
    : !stats || !stats.ready ? "Reading the tileset…"
    : working ? `Loading buildings… ${stats.drawn} of ${stats.wanted} tiles`
    : stats.wanted === 0 ? "No buildings in this view — zoom in or move to a county"
    : `${stats.buildings.toLocaleString()} buildings in view`;

  const layerPanel = (
    <LayerPanel theme={theme} onTheme={setTheme} states={layerStates} availability={avail}
      onToggle={(id, on) => { if (id === "elevationTint") tintTouched.current = true; setLayerStates((s) => switchLayer(s, id, on)); }}
      onOpacity={(id, opacity) => setLayerStates((s) => ({ ...s, [id]: { ...s[id], opacity } }))}
      legendOf={legendOf} cityLabel={cityOf(city).label} aois={cityAois} activeCode={activeCode} onAoi={goAoi}
      metric={metric} metricOptions={metricOptions} onMetric={setMetric} hazards={{ floodScreening: flood, landslideScreening: landslide }}
      infrastructure={<InfrastructurePanel coverage={infra.context.coverage} county={cityOf(city).county} exportState={infra.exportState}
        onExport={infra.exportView} quality={infra.quality} onQuality={infra.loadQuality} />} />
  );

  const emptyBuilding = (
    <div className="text-sm text-slate-400" data-testid="building-none">
      <div className="font-semibold text-slate-100">No building selected</div>
      <p className="m-0 mt-1.5 leading-relaxed">
        Select a building on the map: its identity, its sources, what is known about its height, and its InSAR status —
        with the building’s movement readings where an InSAR generation links them to its permanent identity.
      </p>
      {insarCounts && insarCounts.total > 0 && (
        <div className="mt-2 rounded border border-wire-800 px-2 py-1.5 text-xs" data-testid="insar-status-summary"
          data-analysed={insarCounts.analysed} data-awaiting={insarCounts.awaiting} data-outside={insarCounts.outside} data-unavailable={insarCounts.unavailable}>
          <div className="mb-1 text-[11px] uppercase tracking-[0.18em] text-slate-400">InSAR status of the {insarCounts.total.toLocaleString()} buildings in view</div>
          <ul className="m-0 list-none p-0 leading-relaxed text-slate-300">
            {(["analysed", "awaiting", "outside", "unavailable"] as const).map((st) => (
              <li key={st}><span className="tabular-nums text-slate-100">{insarCounts[st].toLocaleString()}</span> · {INSAR_STATE_LABEL[st]}</li>
            ))}
          </ul>
          {insarCounts.simulated > 0 && <p className="m-0 mt-1 text-[11px] text-signal-amber">{insarCounts.simulated.toLocaleString()} of them are covered by simulated, unvalidated data.</p>}
        </div>
      )}
      {insarError && <p className="m-0 mt-2 text-xs text-signal-amber" data-testid="insar-unavailable">The InSAR service is not answering ({insarError}): no movement readings can be shown.</p>}
      {b?.available && (
        <div className="mt-3 flex flex-wrap gap-1">
          <Chip>{(b.buildings ?? 0).toLocaleString()} buildings</Chip>
          {Object.entries(b.counties ?? {}).map(([k, c]) => <Chip key={k}>{k}: {c.buildings.toLocaleString()}</Chip>)}
        </div>
      )}
    </div>
  );

  const toggleCard = (id: CardId) => setCollapsed((c) => ({ ...c, [id]: !c[id] }));
  const selectionSummary = selection === null ? "none selected"
    : selection.kind === "insar" ? (bundle ? `InSAR building #${bundle.buildingId[selection.row]}` : "InSAR building")
    : selection.kind === "identity" ? "registered identity" : picked?.ref.kind === "wsp" ? "permanent identity" : "inventory candidate";

  const buildingCardEl = (
    <div ref={buildingCard}>
      <Card id="building" title="Building" summary={selectionSummary} collapsed={collapsed.building} onToggle={() => toggleCard("building")} tone={selection ? "accent" : "plain"}>
        <BuildingInspector selection={selection} picked={picked} bundle={bundle} aoi={activeAoi} monthIdx={monthIdx} identityScope={b?.identity_scope}
          groundM={selection?.kind === "insar" && ground?.fromTerrain ? ground.mean[selection.row] : null} isReviewer={false}
          onClear={clearSelection} onSelectIdentity={selectIdentity} empty={emptyBuilding} twinInsar={twinInsar} twinAnchor={pickedAnchor} />
      </Card>
    </div>
  );

  const areaCardEl = (
    <Card id="area" title="Study area" summary={activeAoi ? activeAoi.name : `none in ${cityOf(city).label}`} collapsed={collapsed.area} onToggle={() => toggleCard("area")}>
      {bundle && activeAoi ? (
        <div className="flex flex-col gap-3">
          <NarrativeCard aoi={activeAoi} bundle={bundle} watchOrder={insarInfo.watchOrder} selectedRow={insarRow} onFocusBuilding={focusBuilding} />
          <ExportButton bundle={bundle} aoiCode={activeAoi.aoi_code} />
        </div>
      ) : activeAoi && !insarError ? (
        <div className="flex items-center gap-2 text-sm text-slate-400" role="status" aria-live="polite" data-testid="bundle-loading">
          <RadarLoader size="sm" decorative inline className="radar-loader--flush" />Loading {activeAoi.name}…
        </div>
      ) : (
        <p className="m-0 text-sm leading-relaxed text-slate-400" data-testid="area-none">{avail.insarBuildings.state === "unavailable" ? avail.insarBuildings.reason : "Asking the InSAR service for its study areas…"}</p>
      )}
    </Card>
  );

  const keyGroups = GROUPS.map((g) => ({ g, layers: LAYERS.filter((l) => l.group === g.id && effective[l.id].on && legendOf(l.id).length > 0) })).filter((x) => x.layers.length > 0);
  const keyCardEl = (
    <Card id="key" title="Map key" summary={`${onCount} layers on`} collapsed={collapsed.key} onToggle={() => toggleCard("key")}>
      <div className="flex flex-col gap-3" data-testid="map-key">
        {isOn("insarBuildings") && activeAoi && bundle && (
          <div data-testid="key-insar">
            <div className="mb-1 text-[11px] font-semibold text-slate-200">Study-area buildings</div>
            <PhenomenonLegend aoi={activeAoi} mode={metric === "drift" ? "drift" : "subsidence"} idle={metric === "rank"} />
          </div>
        )}
        {keyGroups.map(({ g, layers }) => (
          <div key={g.id}>
            <div className="mb-1 text-[11px] uppercase tracking-[0.18em] text-slate-400">{g.label}</div>
            <div className="flex flex-col gap-2">
              {layers.map((l) => (
                <div key={l.id}>
                  <div className="mb-0.5 text-[11px] font-semibold text-slate-200">{l.label}</div>
                  <LegendList items={legendOf(l.id)} testId={l.id === "twinBuildings" ? "twin3d-legend" : `key-${l.id}`} />
                </div>
              ))}
            </div>
          </div>
        ))}
        {keyGroups.length === 0 && !isOn("insarBuildings") && <p className="m-0 text-xs text-slate-400">No layer with a legend is switched on.</p>}
      </div>
    </Card>
  );

  const notices = (
    <div className="text-[11px] leading-relaxed text-slate-400" data-testid="twin3d-notices" title={b?.elevation?.vertical_reference}>
      {sceneState === "loading" ? "Asking the twin what it serves…" : hasTerrain
        ? "Terrain: Copernicus GLO-30 surface model (includes buildings and vegetation; not bare earth)."
        : "No terrain is available: buildings stand on a flat drawing plane; their place above it says nothing about their elevation."}
      {(b?.elevation?.buildings_without_surface_elevation ?? 0) > 0
        ? ` ${b?.elevation?.buildings_without_surface_elevation.toLocaleString()} buildings have no surface elevation (unknown): they are drawn at a nearby level.` : ""}
      {twinBuildings && <>{" "}Buildings: LoD1 prisms from the building inventory
        {b?.identity_scope === "none" ? "; none has a permanent identity yet (candidates)." : b?.identity_scope === "test" ? "; identities are TEST identities." : "."}</>}
      {b?.distribution?.startsWith("internal_engineering_only") ? " Internal engineering use only — not for publication." : ""}
    </div>
  );
  const dataCardEl = (
    <Card id="data" title="Data & sources" summary={bundle ? (bundle.header.data_provenance === "insar" ? "InSAR: measured" : "InSAR: simulated values") : "sources and limits"}
      collapsed={collapsed.data} onToggle={() => toggleCard("data")}>
      <div className="flex flex-col gap-3">
        {bundle && <DataProvenanceNote provenance={bundle.header.data_provenance} header={bundle.header} />}
        <div>
          <div className="mb-1 text-[11px] uppercase tracking-[0.18em] text-slate-400">3D city model (twin)</div>
          {notices}
        </div>
        <div>
          <div className="mb-1 text-[11px] uppercase tracking-[0.18em] text-slate-400">Basemap</div>
          <p className="m-0 text-[11px] leading-relaxed text-slate-400" data-testid="basemap-note">
            {basemap === null ? "Looking for the basemap archive…" : basemap.available
              ? `Roads, water, land use and mapped vegetation: © OpenStreetMap contributors, ${basemap.name ?? "Protomaps schema"}${basemap.osmDate ? `, data as of ${basemap.osmDate}` : ""}. `
                + `The archive covers ${basemap.bounds ? `${basemap.bounds[0].toFixed(2)}°E–${basemap.bounds[2].toFixed(2)}°E, ${Math.abs(basemap.bounds[1]).toFixed(2)}°S–${Math.abs(basemap.bounds[3]).toFixed(2)}°${basemap.bounds[3] < 0 ? "S" : "N"}` : "an unstated area"}.`
              : basemap.reason}
          </p>
        </div>
        <p className="m-0 text-[11px] leading-relaxed text-slate-400">Coordinates: WGS 84 (EPSG:4326), drawn in Web Mercator. Scene heights: WGS 84 ellipsoidal.</p>
      </div>
    </Card>
  );

  const backHref = getReturnUrl();
  return (
    <div ref={root} className="flex h-[100svh] w-screen flex-col overflow-hidden bg-ink-950 font-sans text-slate-200" data-testid="twin3d-view"
      data-workspace="city" data-fullscreen={fullscreen ? "true" : "false"} data-layout={wide ? "wide" : "compact"}>
      {/* ---- top bar ------------------------------------------------------------------------------------------- */}
      <header hidden={fullscreen} className="flex items-center gap-2 border-b border-wire-800 bg-ink-900 px-2 py-1.5 sm:gap-3 sm:px-3">
        {backHref && (
          <a href={backHref} title="Return to Weespas" className="group inline-flex shrink-0 items-center gap-1.5 rounded px-1 text-xs font-medium text-slate-300 hover:text-white focus-visible:outline focus-visible:outline-2 focus-visible:outline-signal-cyan">
            <svg width="16" height="16" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round"><path d="M19 12H5" /><path d="m12 19-7-7 7-7" /></svg>
            <span className="max-sm:sr-only">Back to Weespas</span>
          </a>
        )}
        <div className="min-w-0 sm:shrink-0">
          <div className="truncate text-[11px] uppercase tracking-[0.25em] text-slate-400 max-sm:hidden">Weespas InSAR · city intelligence</div>
          <h1 className="m-0 truncate text-sm font-semibold tracking-tight text-slate-100 max-sm:sr-only">{dimension === "3d" ? "3D city model" : "2D city map"}</h1>
        </div>
        <nav aria-label="City" className="flex min-w-0 flex-1 items-center gap-1 sm:justify-center">
          {CITIES.map((c) => {
            const nothing = cityHasNothing(c.key);
            const county = b?.counties?.[c.key];
            return (
              <button key={c.key} type="button" data-testid={`goto-${c.key}`} disabled={nothing} aria-current={city === c.key ? "true" : undefined}
                title={nothing ? "No tiles for this county on this instance" : county ? `${county.buildings.toLocaleString()} buildings` : c.label}
                onClick={() => goCity(c.key)}
                className={[
                  "min-h-9 rounded-md border px-2.5 py-1.5 text-xs font-medium transition-[color,background-color,border-color,transform] duration-150 motion-reduce:transition-none enabled:active:scale-95 motion-reduce:enabled:active:scale-100 max-lg:min-h-10 sm:px-3",
                  "focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-signal-cyan disabled:cursor-not-allowed disabled:opacity-40",
                  city === c.key ? "border-signal-cyan bg-signal-cyan/15 text-signal-cyan" : "border-wire-600 text-slate-200 hover:border-signal-cyan",
                ].join(" ")}>
                {c.label}
              </button>
            );
          })}
        </nav>
        <button type="button" onClick={() => navigate({ view: "identity" })} data-testid="open-identity-view" title="Review building identities (staff)"
          className="min-h-9 shrink-0 rounded-md border border-wire-600 px-2.5 py-1.5 text-xs text-slate-300 hover:border-signal-cyan hover:text-white focus-visible:outline focus-visible:outline-2 focus-visible:outline-signal-cyan max-lg:min-h-10">
          <span className="max-sm:hidden">Identity review</span><span className="sm:hidden">Review</span>
        </button>
      </header>

      <div className="relative flex min-h-0 flex-1 max-lg:flex-col">
        {/* ---- layers (wide screens: a column beside the map) ------------------------------------------------- */}
        {wide && (
          <aside hidden={!showLayers} aria-label="Map layers" className={`w-[19rem] shrink-0 border-r border-wire-800 bg-ink-900 ${floating} ${fullscreen ? "left-0" : ""}`}>
            <div className="flex h-full min-h-0 flex-col">
              <div className="min-h-0 flex-1">{layerPanel}</div>
              <button type="button" onClick={() => (fullscreen ? setFsPanel(null) : setLayersOpen(false))} data-testid="layers-collapse"
                className="border-t border-wire-800 px-3 py-2 text-left text-[11px] text-slate-400 hover:bg-white/5 hover:text-white focus-visible:outline focus-visible:outline-2 focus-visible:outline-signal-cyan">
                ← Collapse layers
              </button>
            </div>
          </aside>
        )}

        {/* ---- the map ------------------------------------------------------------------------------------------- */}
        <main className="relative min-h-0 min-w-0 flex-1">
          <Suspense fallback={<div className="grid h-full place-items-center" data-testid="twin3d-priming"><RadarLoader size="lg" label="Loading the map…" showLabel /></div>}>
            {!sourcesSettled
              ? <div className="grid h-full place-items-center" data-testid="twin3d-loading"><RadarLoader size="lg" label="Opening the city…" showLabel /></div>
              : mapReady
                ? <InsarScene input={insarInput} onInfo={onInsarInfo} focusRef={focusRef} Map={WorkspaceMap} mapProps={{
                    scene: given.current.scene, stream: given.current.stream, basemap, theme, layerStates: effective, dimension, start: startView(),
                    selectedRef, goTo, retry, identities, onPick, onResolved, onStats: setStats, onView: setView, onIdentity: selectIdentity, onScene,
                    infrastructure: infra.collection, onInfrastructure: infra.select,
                    shopMarkers: twinShopsOn ? shopMarkers : null, onShopMarker: openShops,
                    shopPoints, onShopPoint: setPointOpen }} />
                : <div className="grid h-full place-items-center" data-testid="twin3d-priming"><RadarLoader size="lg" label="Loading the 3D scene…" showLabel /></div>}
          </Suspense>

          {pointOpen && (
            <div className="absolute inset-0 z-40 flex items-center justify-center bg-black/40 p-3" onClick={() => setPointOpen(null)}>
              <div role="dialog" aria-modal="true" aria-label={pointOpen.kind === "simulated" ? "Simulated development placement" : "Shop location"}
                data-testid={pointOpen.kind === "simulated" ? "simulated-placement-popup" : "shop-point-popup"} onClick={(e) => e.stopPropagation()}
                onKeyDown={(e) => { if (e.key === "Escape") setPointOpen(null); }}
                className="w-full max-w-sm rounded-lg border border-wire-600 bg-ink-900 p-3 text-sm text-slate-200 shadow-2xl">
                {pointOpen.kind === "simulated" ? (
                  <>
                    <p className="m-0 rounded border border-dashed border-fuchsia-300 px-2 py-1 text-xs font-bold uppercase tracking-wider text-fuchsia-200" data-testid="simulated-placement-label">
                      Simulated development placement
                    </p>
                    <p className="m-0 mt-2 text-xs">{pointOpen.label}: a seeded DEVELOPMENT shop placed at a generated point. Not a real location, not a building link, no building marker.</p>
                  </>
                ) : (
                  <ul className="m-0 list-none p-0">
                    {points.shops.filter((c) => c.shop_id === pointOpen.id).map((c) => (
                      <ShopCard key={c.shop_id} card={c} testId="shop-point-card" onProfile={(id) => { setPointOpen(null); openProfile(id); }}
                        note={c.link ? `The shop's own published location — ${c.link.state === "unverified" ? "its building link could not be checked (withheld)" : "its building link is withheld (not confirmed by the twin)"}` : "The shop's own published location — not linked to a building"} />
                    ))}
                  </ul>
                )}
                <button type="button" autoFocus onClick={() => setPointOpen(null)} className="mt-2 rounded border border-wire-600 px-2 py-0.5 text-xs" data-testid="shop-point-close">Close</button>
              </div>
            </div>
          )}

          {shopsOf && (buildingShops.byWsp.get(shopsOf)?.length ?? 0) > 0 && (
            <DiscoveryPopup wspId={shopsOf} cards={buildingShops.byWsp.get(shopsOf) ?? []} onClose={closeShops}
              development={buildingShops.development.has(shopsOf)} onProfile={openProfile}
              onSelectBuilding={(w) => { closeShops(); selectTwinRef(w); }} />
          )}

          {/* map tools: above the map's own canvases and controls (MapLibre gives its control container z-index 2) */}
          <div className="pointer-events-none absolute left-2 top-2 z-10 flex flex-col items-start gap-2 sm:left-3 sm:top-3">
            {wide && !showLayers && (
              <IconButton label="Show the layer panel" onClick={() => (fullscreen ? setFsPanel("layers") : setLayersOpen(true))} testId="layers-open" className="pointer-events-auto gap-1.5 shadow-lg shadow-black/40">
                <span className="flex items-center gap-1.5"><Icon name="layers" /><span>Layers</span><span className="tabular-nums text-slate-400">{onCount}</span></span>
              </IconButton>
            )}
          </div>
          <div className="pointer-events-none absolute right-2 top-2 z-10 flex flex-col items-end gap-2 sm:right-3 sm:top-3">
            <div role="group" aria-label="View" className="pointer-events-auto flex overflow-hidden rounded-md border border-wire-600 bg-ink-900/95 text-xs shadow-lg shadow-black/40">
              {(["3d", "2d"] as const).map((d) => (
                <button key={d} type="button" aria-pressed={dimension === d} onClick={() => setDimension(d)} data-testid={`mode-${d}`}
                  title={d === "3d" ? "3D: tilted view, hills and building heights" : "2D: plan view, north up"}
                  className={`h-9 px-3 font-semibold uppercase max-lg:h-10 max-lg:px-3.5 focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-signal-cyan ${dimension === d ? "bg-signal-cyan/20 text-signal-cyan" : "text-slate-300 hover:bg-white/5"}`}>
                  {d}
                </button>
              ))}
            </div>
            <IconButton label={fullscreen ? "Leave fullscreen" : "Fullscreen map"} onClick={() => (fullscreen ? exitFullscreen() : enterFullscreen())} pressed={fullscreen}
              testId="fullscreen-toggle" className="pointer-events-auto shadow-lg shadow-black/40">
              <Icon name={fullscreen ? "shrink" : "expand"} />
            </IconButton>
            {wide && !showDetails && (
              <IconButton label="Show the details panel" onClick={() => (fullscreen ? setFsPanel("details") : setDetailsOpen(true))} testId="details-open" className="pointer-events-auto shadow-lg shadow-black/40">
                <span className="flex items-center gap-1.5"><Icon name="panel" /><span>Details</span>{selection && <span className="h-2 w-2 rounded-full bg-signal-cyan" aria-label="a building is selected" />}</span>
              </IconButton>
            )}
            {!wide && fullscreen && (
              <IconButton label="Show layers and details" onClick={() => setFsPanel((p) => (p ? null : "layers"))} pressed={fsPanel !== null} testId="fs-sheet-toggle" className="pointer-events-auto shadow-lg shadow-black/40">
                <Icon name="layers" />
              </IconButton>
            )}
          </div>

          {/* notices that need attention: the twin did not open, tiles failed */}
          <div className="pointer-events-none absolute left-2 right-2 top-14 z-10 flex flex-col items-center gap-2 sm:top-16">
            {fatal && (
              <div className="pointer-events-auto w-full max-w-md" data-testid="twin3d-unavailable">
                <ErrorNote title={fatal.forbidden ? "This account cannot open the 3D city model" : "The 3D city model could not be opened"}
                  message={`${fatal.message} The map is drawn without terrain and 3D buildings.`} requestId={fatal.requestId}
                  onRetry={fatal.forbidden ? undefined : () => setAttempt((n) => n + 1)} />
              </div>
            )}
            {scene && !twinBuildings && (
              <div className="pointer-events-auto max-w-md rounded border border-wire-600 bg-ink-900/95 px-3 py-2 text-xs" role="note" data-testid="twin3d-not-configured">
                <span className="font-semibold text-slate-100">No 3D building tiles are available here.</span>{" "}
                <span className="text-slate-400">This instance does not serve the 3D building tiles. The 2D views are not affected.</span>
              </div>
            )}
          </div>

          {/* status, time, attribution: along the bottom, clear of the map's own zoom control (bottom right) */}
          <div className="pointer-events-none absolute bottom-2 left-2 right-14 z-10 flex flex-col items-start gap-1.5 sm:bottom-3 sm:left-3">
            {stats?.error && (
              <div className="pointer-events-auto max-w-md" data-testid="twin3d-tile-error">
                <ErrorNote title={stats.ready ? `${stats.failed} building tile${stats.failed === 1 ? "" : "s"} could not be loaded` : "The building tiles could not be loaded"}
                  message={stats.error} onRetry={() => setRetry((n) => n + 1)} />
              </div>
            )}
            {bundle && isOn("insarBuildings") && (
              <div className="pointer-events-auto flex w-full max-w-xl items-center gap-2 rounded-md border border-wire-700 bg-ink-900/95 px-2 py-1.5 shadow-lg shadow-black/40" data-testid="time-bar">
                <button type="button" onClick={togglePlay} disabled={bundle.header.n_months === 0} aria-label={playing ? "Pause the time series" : "Play the time series"} data-testid="time-play"
                  className="h-9 shrink-0 rounded border border-wire-600 px-2.5 text-[11px] font-semibold uppercase tracking-wider max-lg:h-10 text-slate-200 hover:border-signal-cyan hover:text-signal-cyan focus-visible:outline focus-visible:outline-2 focus-visible:outline-signal-cyan disabled:opacity-40">
                  {playing ? "Pause" : "Play"}
                </button>
                <input type="range" min={0} max={Math.max(0, bundle.header.n_months - 1)} value={monthIdx} onChange={(e) => scrub(parseInt(e.target.value, 10))}
                  aria-label="Observation date" aria-valuetext={bundle.header.dates[monthIdx]} data-testid="time-slider" className="min-w-0 flex-1" />
                <div className="shrink-0 text-right leading-tight">
                  <div className="text-[11px] uppercase tracking-wider text-slate-400 max-sm:hidden">Observation</div>
                  <div className="text-xs tabular-nums text-slate-100" data-testid="time-date">{bundle.header.dates[monthIdx] ?? "—"}</div>
                </div>
              </div>
            )}
            <div className="flex flex-wrap items-center gap-1.5">
              {twinStatus !== null && (
                <div className="flex items-center gap-1.5 rounded bg-ink-950/90 px-2 py-1 text-xs text-slate-300" role="status" aria-live="polite" data-testid="twin3d-status"
                  data-state={!stats || !stats.ready ? "starting" : working ? "loading" : "idle"}>
                  {(!stats || !stats.ready || working) && <RadarLoader size="xs" decorative inline className="radar-loader--flush" />}{twinStatus}
                </div>
              )}
              {activeAoi && !bundle && !insarError && (
                <div className="flex items-center gap-1.5 rounded bg-ink-950/90 px-2 py-1 text-xs text-slate-300" role="status" aria-live="polite" data-testid="insar-status">
                  <RadarLoader size="xs" decorative inline className="radar-loader--flush" />Loading {activeAoi.name}…
                </div>
              )}
              {(simulated || syntheticFootprints) && isOn("insarBuildings") && (
                <div className="rounded border border-signal-amber/60 bg-ink-950/90 px-2 py-1 text-[11px] font-medium text-signal-amber" data-testid="simulated-flag"
                  title="Generated demonstration data, not satellite observations of real buildings. It is not evidence about any building.">
                  <span className="sm:hidden">{simulated ? "Simulated data" : "Synthetic footprints"}</span>
                  <span className="max-sm:hidden">{[simulated ? "Simulated study-area data" : null, syntheticFootprints ? "synthetic footprints" : null].filter(Boolean).join(" · ")}</span>
                </div>
              )}
              {infra.selected && <InfrastructureInfo feature={infra.selected} detail={infra.detail} onClose={infra.clear} />}
              {assetsError && identitiesOn && (
                <div className="rounded border border-amber-300/30 bg-ink-950/90 px-2 py-1 text-[11px] text-amber-300" data-testid="identities-unavailable" title={assetsError}>Identities unavailable</div>
              )}
              {twinShown && insarCounts && simulated && insarCounts.awaiting + insarCounts.analysed > 0 && (
                <div className="rounded border border-signal-amber/60 bg-ink-950/90 px-2 py-1 text-[11px] font-medium text-signal-amber" data-testid="twin-insar-simulated-flag"
                  title="The InSAR data of the study area in view is generated demonstration data, not satellite observations of these buildings.">
                  InSAR here: simulated data
                </div>
              )}
              {twinShown && twinShopsOn && buildingShops.withheld > 0 && (
                <div className="rounded border border-amber-300/30 bg-ink-950/90 px-2 py-1 text-[11px] text-amber-300" data-testid="twin-shops-withheld"
                  data-unverified={buildingShops.unverified}
                  title="Commerce lists shops for these buildings, but the twin registry did not confirm the identity (active, permanent, currently valid, exactly one current identity, admitted, origin on this environment's allowlist): no marker is drawn (the shops stay discoverable in the shop lists).">
                  {buildingShops.withheld} building{buildingShops.withheld === 1 ? "" : "s"} with shops not confirmed by the twin: no marker
                  {buildingShops.unverified > 0 ? ` (${buildingShops.unverified} could not be checked — the twin did not answer)` : ""}
                </div>
              )}
              {twinShown && twinShopsOn && (shopMarkers ?? []).some((m) => m.development) && (
                <div className="rounded border border-dashed border-fuchsia-300 bg-ink-950/90 px-2 py-1 text-[11px] text-fuchsia-200" data-testid="twin-shops-development"
                  title="These building markers stand on DEVELOPMENT building identities (issued by the twin's identity authority in a development database). They are refused in production.">
                  Development data: {(shopMarkers ?? []).filter((m) => m.development).length} building marker{(shopMarkers ?? []).filter((m) => m.development).length === 1 ? "" : "s"} on development identities
                </div>
              )}
              {twinShown && twinShopsOn && buildingShops.loading && (
                <div className="rounded border border-wire-600 bg-ink-950/90 px-2 py-1 text-[11px] text-slate-300" data-testid="twin-shops-loading">Checking shops in view…</div>
              )}
              {twinShown && twinShopsOn && points.state === "unavailable" && (
                <div className="rounded border border-amber-300/30 bg-ink-950/90 px-2 py-1 text-[11px] text-amber-300" data-testid="shop-points-unavailable">
                  Shop locations unavailable ({points.reason ?? "unavailable"}) — not "no shops"
                </div>
              )}
              {twinShown && twinShopsOn && points.simulated.length > 0 && (
                <div className="rounded border border-dashed border-fuchsia-300 bg-ink-950/90 px-2 py-1 text-[11px] text-fuchsia-200" data-testid="simulated-placements-flag">
                  {points.simulated.length} simulated development placement{points.simulated.length === 1 ? "" : "s"} shown (development build only)
                </div>
              )}
              {twinShown && twinShopsOn && (
                workbenchOpen
                  ? <DiscoveryWorkbench onClose={() => setWorkbenchOpen(false)}
                      buildingsInView={(shopMarkers ?? []).map((m) => ({ wspId: m.wspId, count: m.count, development: m.development }))}
                      onOpenBuilding={(w) => openShops(w)}
                      selectedShopId={selectedShop?.id ?? null} viewBbox={viewBbox} profileRequest={profileRequest}
                      onExploreStreet={() => setStreetOpen(true)}
                      onShowShop={showShopOnMap} />
                  : <button type="button" onClick={() => setWorkbenchOpen(true)} data-testid="discovery-workbench-open"
                      className="pointer-events-auto rounded border border-wire-600 bg-ink-950/90 px-2 py-1 text-[11px] text-slate-200 hover:border-signal-cyan">
                      Discover shops
                    </button>
              )}
              {twinShown && twinShopsOn && (
                streetOpen
                  ? <StreetExplorer getMap={getTraceMap} onClose={() => setStreetOpen(false)} onProfile={openProfile} onShowShop={showShopOnMap}
                      selectedShopId={selectedShop?.id ?? null} />
                  : <button type="button" onClick={() => setStreetOpen(true)} data-testid="street-explorer-open"
                      className="pointer-events-auto rounded border border-wire-600 bg-ink-950/90 px-2 py-1 text-[11px] text-slate-200 hover:border-signal-cyan">
                      Shops along a street
                    </button>
              )}
              {/* M11 urban-planning analysis (CAP-063): sun, shadow, separation, parcel distance, wards, privacy gate */}
              {sceneState === "ready" && (
                <UrbanAnalysis getMap={getTraceMap} view={view} county={cityOf(city).county}
                  building={picked?.ref ?? (identityWsp ? { kind: "wsp", wspId: identityWsp } : null)} />
              )}
              {twinShown && buildingShops.partial && layerStates.shops.on && (
                <div className="rounded border border-amber-300/30 bg-ink-950/90 px-2 py-1 text-[11px] text-amber-300" data-testid="twin-shops-unavailable"
                  data-reason={buildingShops.reason ?? ""}>Shops unavailable{buildingShops.reason ? ` (${buildingShops.reason})` : ""} — incomplete, not "no shops"</div>
              )}
              {insarInfo.shops.partial && isOn("insarBuildings") && (
                <div className="rounded border border-amber-300/30 bg-ink-950/90 px-2 py-1 text-[11px] text-amber-300" data-testid="shops-unavailable">Shops unavailable</div>
              )}
            </div>
            <div className="max-w-full truncate rounded bg-ink-950/75 px-1.5 py-0.5 text-[11px] text-slate-400" data-testid="map-attribution">
              {[basemap?.available && basemapCovers(basemap, cityOf(city).center[0], cityOf(city).center[1]) ? "© OpenStreetMap contributors · Protomaps" : null,
                hasTerrain ? "Terrain: Copernicus GLO-30" : null,
                b?.distribution?.startsWith("internal_engineering_only") ? "Internal engineering use only" : null].filter(Boolean).join(" · ") || "No basemap or terrain on this instance"}
            </div>
          </div>
        </main>

        {/* ---- details (wide screens: a column beside the map) ------------------------------------------------- */}
        {wide && (
          <aside hidden={!showDetails} aria-label="Details" className={`w-[23rem] shrink-0 border-l border-wire-800 bg-ink-950 xl:w-[24rem] ${floating} ${fullscreen ? "right-0" : ""}`}>
            <div className="flex h-full min-h-0 flex-col">
              <div className="flex min-h-0 flex-1 flex-col gap-2 overflow-y-auto p-2" data-testid="details-panel">
                {buildingCardEl}{areaCardEl}{keyCardEl}{dataCardEl}
              </div>
              <button type="button" onClick={() => (fullscreen ? setFsPanel(null) : setDetailsOpen(false))} data-testid="details-collapse"
                className="border-t border-wire-800 px-3 py-2 text-right text-[11px] text-slate-400 hover:bg-white/5 hover:text-white focus-visible:outline focus-visible:outline-2 focus-visible:outline-signal-cyan">
                Collapse details →
              </button>
            </div>
          </aside>
        )}

        {/* ---- small screens: one sheet under the map; collapsed, it is its tab bar ------------------------------ */}
        {!wide && (
          <section hidden={fullscreen && fsPanel === null} aria-label="Layers and details" data-testid="sheet" data-size={sheet}
            className={`flex shrink-0 flex-col border-t border-wire-700 bg-ink-900 ${fullscreen ? "absolute inset-x-0 bottom-0 z-30 max-h-[70svh] shadow-2xl shadow-black/70" : ""}`}
            style={{ height: sheet === "peek" ? undefined : sheet === "half" ? "46svh" : "78svh" }}>
            <div className="flex items-stretch gap-1 px-1.5 py-1">
              <div role="tablist" aria-label="Panel" className="flex min-w-0 flex-1 gap-1">
                {([["layers", "Layers", "layers"], ["building", "Building", "building"], ["area", "Area & key", "area"]] as const).map(([id, label, icon]) => (
                  <button key={id} type="button" role="tab" id={`sheet-tab-${id}`} aria-selected={sheetTab === id && sheet !== "peek"} aria-controls="sheet-body" data-testid={`sheet-tab-${id}`}
                    onClick={() => { if (sheetTab === id && sheet !== "peek") setSheet("peek"); else { setSheetTab(id); if (sheet === "peek") setSheet("half"); } }}
                    className={[
                      "flex h-11 min-w-0 flex-1 items-center justify-center gap-1.5 rounded-md border px-2 text-xs font-medium",
                      "focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-signal-cyan",
                      sheetTab === id && sheet !== "peek" ? "border-signal-cyan bg-signal-cyan/15 text-signal-cyan" : "border-transparent text-slate-300 hover:bg-white/5",
                    ].join(" ")}>
                    <Icon name={icon} /><span className="truncate">{label}</span>
                    {id === "building" && selection && <span className="h-2 w-2 shrink-0 rounded-full bg-signal-cyan" aria-label="a building is selected" />}
                    {id === "layers" && <span className="tabular-nums text-slate-400">{onCount}</span>}
                  </button>
                ))}
              </div>
              <IconButton label={sheet === "peek" ? "Expand the panel" : sheet === "half" ? "Make the panel taller" : "Collapse the panel"} testId="sheet-size"
                onClick={() => setSheet(sheet === "peek" ? "half" : sheet === "half" ? "full" : "peek")} className="h-11 w-11">
                <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true" className={sheet === "full" ? "rotate-180" : ""}><path d="M3 10l5-5 5 5" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round" /></svg>
              </IconButton>
            </div>
            <div id="sheet-body" role="tabpanel" aria-labelledby={`sheet-tab-${sheetTab}`} hidden={sheet === "peek"} className="min-h-0 flex-1 overflow-y-auto border-t border-wire-800">
              <div hidden={sheetTab !== "layers"} className="h-full">{layerPanel}</div>
              <div hidden={sheetTab !== "building"} className="flex flex-col gap-2 p-2">{buildingCardEl}</div>
              <div hidden={sheetTab !== "area"} className="flex flex-col gap-2 p-2">{areaCardEl}{keyCardEl}{dataCardEl}</div>
            </div>
          </section>
        )}
      </div>
    </div>
  );
}
