/**
 * The InSAR study area as layers of the city scene (deck.gl), with everything the risk map did with them:
 * per-building colour by the chosen reading, the time series, selection glow, the watch cohort, the block summary,
 * the reference point, shop pins and the pair-radiate contact glow.
 *
 * Performance model (unchanged from the risk map):
 *   - One bundle fetch per AOI per session (cached). Slider/play/click never refetch.
 *   - Geometry is uploaded to the GPU once per AOI via deck.gl's binary data path (no per-feature objects).
 *   - Slider tick = one `updateTriggers` flip. The colour accessor reads from a typed array.
 *   - Building click → O(1) index lookup via `byBuildingId`.
 *
 * What is new: the footprints stand ON the terrain. Every building is a prism drawn from the ground height under it
 * (lib/workspace/dem — the same elevation tiles the map's terrain is made of), so the study area sits in the 3D city
 * instead of on a separate flat map. Without terrain the ground height is 0 and the scene is the flat one it was.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Classification, blockPolygon, buildingCentroid, buildingTooltipText, coherenceAt, horizontalVelocityAt, riskRankWithinAoi, velocityAt,
  type Bundle,
} from "../../lib/bundle";
import { CONTACT_GLOW_DEFAULT_MS, postContact, subscribeContact } from "../../lib/contact";
import { meterBuildingView } from "../../lib/telemetry";
import { useShopsOnMap } from "../../lib/useShopsOnMap";
import type { GroundHeights } from "../../lib/workspace/dem";
import { SELECT_PULSE_PERIOD_MS, contactGlow, driftToRGBA, riskRankToRGBA, selectHalo, velocityToRGBA, type HaloStyle } from "../../lib/workspace/insarPaint";
import type { BlockDatum, InsarOverlay, ShopPin } from "./insarOverlay";

/** How the study-area buildings are coloured: the within-area screening rank, or one of the two measured movements. */
export type Metric = "rank" | "subsidence" | "drift";

const ELEVATION_GAIN = 1.0;       // true scale — buildings extrude at their height estimate
/**
 * Drift visualization: in Drift mode, each building's rendered footprint is translated east-west by an amount
 * proportional to (fused_height × ew_velocity). This is *not* a literal physical projection — it conveys "structural
 * displacement direction and magnitude" at a glance. Tuned so a 10 m tall building with ±10 mm/yr drift shifts ~3 m.
 */
const DRIFT_VISUAL_GAIN_M_PER_MM_PER_M = 0.03;

export interface InsarLayersInput {
  bundle: Bundle | null;
  activeCode: string | null;
  metric: Metric;
  monthIdx: number;
  selectedRow: number | null;
  onSelect: (row: number) => void;
  show: { buildings: boolean; blocks: boolean; watch: boolean; reference: boolean; shops: boolean };
  /** Ground heights of the bundle's footprints; null while they are being read (nothing is drawn until then). */
  ground: GroundHeights | null;
  /** Ground height at a position (0 without terrain) — for the block grid and the reference point. */
  groundAt: (lon: number, lat: number) => number;
  flyTo: (center: [number, number], zoom: number) => void;
  deepLinkBuilding: number | null;
  onDeepLinkFocus: () => void;
  /** The live scene, for the dev-only e2e hook's render-buffer pick. */
  scene?: () => { pickObjects: (o: { x: number; y: number; width: number; height: number; layerIds: string[] }) => { object?: unknown }[]; canvas: HTMLCanvasElement } | null;
}

export interface InsarLayers {
  /** What the scene draws for the study area (null: nothing yet) — turned into deck.gl layers by the map's chunk. */
  overlay: InsarOverlay | null;
  getTooltip: (info: { layer?: { id?: string } | null; object?: unknown; index?: number }) => { text: string } | null;
  watchOrder: number[];
  focusBuilding: (row: number) => void;
  shops: { count: number; partial: boolean };
}

export function useInsarLayers({
  bundle, activeCode, metric, monthIdx, selectedRow, onSelect, show, ground, groundAt, flyTo, deepLinkBuilding, onDeepLinkFocus, scene,
}: InsarLayersInput): InsarLayers {
  /* ---- §8.1a shops-on-map: which footprints in this AOI are commerce shops. INERT without a Weespas telemetry token.
   * `partial` = the commerce read degraded; the map still renders, we just note shops may be incomplete. */
  const { shops, partial: shopsPartial } = useShopsOnMap(activeCode);

  /* ---- Screening rank: percentile rank of the composite score WITHIN this AOI. Computed once per bundle. */
  const riskRank = useMemo<Float32Array | null>(() => (bundle ? riskRankWithinAoi(bundle) : null), [bundle]);

  /* ---- deck.gl binary data, once per bundle and ground ---------------------------------------------------------
   * SolidPolygonLayer in binary mode: per-vertex attributes sized to the TOTAL VERTEX COUNT. Positions are
   * lon / lat / ground height: the prism rises from the lowest ground under the footprint to the roof, which is the
   * building's height above the MEAN ground under it (so a building on a slope keeps its height and leaves no gap). */
  const staticBinary = useMemo(() => {
    if (!bundle || !ground) return null;
    const n_polys = bundle.header.n_buildings;
    const n_vertices = bundle.ringCoords.length / 2;
    const startIndices = new Int32Array(bundle.ringOffsets.length);
    for (let i = 0; i < bundle.ringOffsets.length; i++) startIndices[i] = bundle.ringOffsets[i] >> 1;

    const upright = new Float32Array(n_vertices * 3);
    const elevation = new Float32Array(n_vertices);
    const top = new Float32Array(n_polys);                // roof level of each building (ground + height)
    for (let i = 0; i < n_polys; i++) {
      const start = startIndices[i], end = startIndices[i + 1];
      const fused = bundle.fusedHeightM[i];
      const h = (Number.isFinite(fused) && fused > 0 ? fused : (bundle.heightM[i] || 6)) * ELEVATION_GAIN;
      const base = ground.base[i];
      const rise = ground.mean[i] - base + h;
      top[i] = base + rise;
      for (let v = start; v < end; v++) {
        upright[v * 3] = bundle.ringCoords[v * 2];
        upright[v * 3 + 1] = bundle.ringCoords[v * 2 + 1];
        upright[v * 3 + 2] = base;
        elevation[v] = rise;
      }
    }
    // Drift-skewed positions: same shape as `upright`; rewritten by the drift effect below.
    const positions = new Float32Array(upright);
    const fillColor = new Uint8Array(n_vertices * 4);
    return { n_polys, n_vertices, startIndices, upright, positions, elevation, top, fillColor };
  }, [bundle, ground]);

  /* ---- block summary polygons, once per bundle: one feature per non-empty block, draped at ground height */
  const blockData = useMemo(() => {
    if (!bundle || !ground) return [];
    const n = bundle.header.block_grid.n_blocks;
    const out: BlockDatum[] = [];
    for (let b = 0; b < n; b++) {
      const count = bundle.blockCount[b];
      if (count <= 0) continue;
      out.push({
        polygon: blockPolygon(bundle, b).map(([lon, lat]) => [lon, lat, groundAt(lon, lat) + 0.5] as [number, number, number]),
        worstVelocity: bundle.blockWorstVelocity[b], meanRisk: bundle.blockMeanRisk[b], maxRisk: bundle.blockMaxRisk[b],
        count, confirmed: bundle.blockConfirmed[b],
      });
    }
    return out;
  }, [bundle, ground, groundAt]);

  /* ---- WATCH cohort (MIXED_SIGNAL): trustworthy-but-non-linear movers. An amber outline at roof level + a
   * worst-first index list (by cohort_composite_pct desc, tie-broken by most-negative accel) the stepper walks. */
  const watchData = useMemo(() => {
    if (!bundle) return { polygons: [] as { polygon: [number, number, number][] }[], order: [] as number[] };
    const { ringCoords, ringOffsets, classification, cohortCompositePct, velocityAccelMmYr2 } = bundle;
    const n = bundle.header.n_buildings;
    const polygons: { polygon: [number, number, number][] }[] = [];
    const idx: number[] = [];
    for (let i = 0; i < n; i++) {
      if (classification[i] !== Classification.MIXED_SIGNAL) continue;
      idx.push(i);
      const s = ringOffsets[i] >> 1, e = ringOffsets[i + 1] >> 1;
      const z = (staticBinary?.top[i] ?? 0) + 0.3;
      const polygon: [number, number, number][] = [];
      for (let v = s; v < e; v++) polygon.push([ringCoords[v * 2], ringCoords[v * 2 + 1], z]);
      if (polygon.length >= 3) polygons.push({ polygon });
    }
    const order = idx.slice().sort((a, b) => {
      const pc = cohortCompositePct[b] - cohortCompositePct[a];
      if (pc !== 0) return pc;
      const aa = Number.isFinite(velocityAccelMmYr2[a]) ? velocityAccelMmYr2[a] : Infinity;
      const bb = Number.isFinite(velocityAccelMmYr2[b]) ? velocityAccelMmYr2[b] : Infinity;
      return aa - bb;
    });
    return { polygons, order };
  }, [bundle, staticBinary]);

  /* ---- §8.1a shop pins: each shop resolved via the footprint ALREADY in the bundle (O(1) building_id→row). A shop
   * whose building isn't in this AOI's bundle is silently dropped (nothing to anchor to). */
  const shopPins = useMemo(() => {
    if (!bundle || shops.length === 0) return [] as ShopPin[];
    const out: ShopPin[] = [];
    for (const s of shops) {
      const row = bundle.byBuildingId.get(s.insar_building_id);
      if (row == null) continue;
      const centre = buildingCentroid(bundle, row);
      if (!centre) continue;
      out.push({ shop: s, row, position: [centre[0], centre[1], (staticBinary?.top[row] ?? 0) + 1] });
    }
    return out;
  }, [bundle, shops, staticBinary]);

  /* ---- Focus a specific building: select it and fly the camera to its footprint centroid. */
  const focusBuilding = useCallback((row: number) => {
    onSelect(row);
    if (!bundle) return;
    const centre = buildingCentroid(bundle, row);
    if (centre) flyTo(centre, 17);
  }, [bundle, flyTo, onSelect]);

  /* ---- Deep-link fly-to: arriving from a Weespas "View on risk map" link, once the matching AOI's bundle is
   * loaded, select + fly to the requested building. Runs once. No-op for ordinary visits. */
  const deepLinkDone = useRef(false);
  useEffect(() => {
    if (deepLinkDone.current || deepLinkBuilding == null || !bundle) return;
    const row = bundle.byBuildingId.get(deepLinkBuilding);
    if (row == null) return;            // not in this AOI's bundle — leave the default view
    deepLinkDone.current = true;
    focusBuilding(row);
    onDeepLinkFocus();
  }, [bundle, deepLinkBuilding, focusBuilding, onDeepLinkFocus]);

  /* ---- Commercial-usage telemetry: each DISTINCT building the user inspects (deduped + inert without a token). */
  useEffect(() => {
    if (selectedRow == null || !bundle) return;
    meterBuildingView(bundle.buildingId[selectedRow], activeCode);
  }, [selectedRow, bundle, activeCode]);

  /* ---- §8.1b pair-radiate glow state: bundle row → glow expiry (performance.now() ms). */
  const contactRef = useRef<Map<number, number>>(new Map());
  const contactAmpRef = useRef(0);
  const [contactVersion, setContactVersion] = useState(0);
  const bundleRef = useRef<Bundle | null>(bundle);
  bundleRef.current = bundle;
  useEffect(() => { contactRef.current.clear(); }, [bundle]);      // rows belong to one bundle

  const addContactGlow = useCallback((rows: number[], ttlMs: number) => {
    if (rows.length === 0) return;
    const expiry = performance.now() + ttlMs;
    for (const row of rows) contactRef.current.set(row, expiry);
    setContactVersion((v) => v + 1);
  }, []);

  /* ---- BUYER half: opening a shop pin selects it AND registers a contact. The POST returns the buyer's OWN
   * footprints in this AOI, glowed locally from the response. Best-effort + inert without a token. */
  const openShopPin = useCallback((pin: ShopPin) => {
    onSelect(pin.row);
    void postContact(pin.shop.shop_id, activeCode ?? "", pin.shop.insar_building_id).then((res) => {
      if (!res) return;
      const b = bundleRef.current;
      if (!b) return;
      const rows: number[] = [];
      const shopRow = b.byBuildingId.get(pin.shop.insar_building_id);
      if (shopRow != null) rows.push(shopRow);
      for (const bid of res.own_building_ids) {
        const row = b.byBuildingId.get(bid);
        if (row != null) rows.push(row);
      }
      addContactGlow(rows, res.glow_ttl_ms);
    });
  }, [activeCode, addContactGlow, onSelect]);

  /* ---- SELLER half: one long-lived SSE stream on this user's OWN channel. Open while there is a study area to show
   * a pulse on (a pulse is resolved to a footprint of the CURRENT study area; a city without one has nothing a pulse
   * could land on, and no connection is made for it); it stays open across study areas. Inert without a token; never
   * throws. */
  const hasArea = activeCode !== null;
  useEffect(() => {
    if (!hasArea) return;
    return subscribeContact((evt) => {
      const b = bundleRef.current;
      if (!b) return;
      const row = b.byBuildingId.get(evt.shop_building_id);
      if (row == null) return;
      addContactGlow([row], CONTACT_GLOW_DEFAULT_MS);
    });
  }, [addContactGlow, hasArea]);

  /* ---- Glow animation loop: while anything glows (a selection and / or contacts), breathe on the shared
   * SELECT_PULSE_PERIOD_MS (1-cos) curve. Each frame overwrites only the glowing rows' vertices — O(selected + live
   * contacts) — then bumps colorVersion so deck.gl re-uploads. Runs only while something glows; a visitor who prefers
   * reduced motion gets the steady selection colour instead of the breath. */
  const [colorVersion, setColorVersion] = useState(0);
  const haloRef = useRef<HaloStyle>(selectHalo(0));
  useEffect(() => {
    const hasSelection = selectedRow != null;
    const hasContacts = contactRef.current.size > 0;
    if ((!hasSelection && !hasContacts) || !bundle || !staticBinary) {
      haloRef.current = selectHalo(0);
      contactAmpRef.current = 0;
      return;
    }
    const still = typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const { startIndices, fillColor } = staticBinary;
    const paintRow = (row: number, rgb: readonly number[]) => {
      const start = startIndices[row] * 4, end = startIndices[row + 1] * 4;
      for (let off = start; off < end; off += 4) { fillColor[off] = rgb[0]; fillColor[off + 1] = rgb[1]; fillColor[off + 2] = rgb[2]; fillColor[off + 3] = 255; }
    };
    let raf = 0, timer = 0, t0 = 0;
    const tick = (ts: number) => {
      if (!t0) t0 = ts;
      const phase = ((ts - t0) / SELECT_PULSE_PERIOD_MS) * Math.PI * 2;
      const amp = still ? 1 : (1 - Math.cos(phase)) / 2;       // steady cyan when motion is reduced
      const halo = selectHalo(amp);
      haloRef.current = halo;
      contactAmpRef.current = amp;
      let expired = false;
      for (const [row, deadline] of contactRef.current) {
        if (ts >= deadline) { contactRef.current.delete(row); expired = true; }
      }
      const glowRgb = contactGlow(amp);
      for (const row of contactRef.current.keys()) if (row !== selectedRow) paintRow(row, glowRgb);
      if (selectedRow != null) paintRow(selectedRow, halo.inner);
      setColorVersion((v) => v + 1);
      if (expired) setContactVersion((v) => v + 1);
      if (still) {
        // no breath: only come back when a contact glow is due to end
        if (contactRef.current.size > 0) timer = window.setTimeout(() => { raf = requestAnimationFrame(tick); }, 500);
        return;
      }
      if (selectedRow != null || contactRef.current.size > 0) raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => { cancelAnimationFrame(raf); window.clearTimeout(timer); };
  }, [selectedRow, bundle, staticBinary, contactVersion]);

  /* ---- Repaint the per-vertex colour buffer when the month, the reading or the selection changes. O(n_buildings)
   * writes, zero allocations: the same Uint8Array is mutated in place and re-uploaded via updateTriggers. */
  useEffect(() => {
    if (!bundle || !staticBinary) return;
    const { n_polys, startIndices, fillColor } = staticBinary;
    const m = monthIdx;
    for (let i = 0; i < n_polys; i++) {
      const coh = coherenceAt(bundle, i, m);
      let r: number, g: number, b: number, a: number;
      if (metric === "rank" && riskRank) [r, g, b, a] = riskRankToRGBA(riskRank[i], coh);
      else if (metric === "drift") [r, g, b, a] = driftToRGBA(horizontalVelocityAt(bundle, i, m), coh);
      else [r, g, b, a] = velocityToRGBA(velocityAt(bundle, i, m), coh);
      // a "connected" building glows fuchsia; applied BEFORE the selection override so selection wins
      if (contactRef.current.has(i)) {
        const glow = contactGlow(contactAmpRef.current);
        r = glow[0]; g = glow[1]; b = glow[2]; a = 255;
      }
      if (i === selectedRow) {
        const glow = haloRef.current.inner;
        r = glow[0]; g = glow[1]; b = glow[2]; a = 255;
      }
      const start = startIndices[i] * 4, end = startIndices[i + 1] * 4;
      for (let off = start; off < end; off += 4) { fillColor[off] = r; fillColor[off + 1] = g; fillColor[off + 2] = b; fillColor[off + 3] = a; }
    }
    setColorVersion((v) => v + 1);
  }, [bundle, staticBinary, monthIdx, metric, riskRank, selectedRow, contactVersion]);

  /* ---- Rebuild the drift-skewed positions when the month or the reading changes. Drift: each polygon's vertices are
   * offset east-west by fused_height × ew_velocity × VISUAL_GAIN, converted to degrees at the polygon's latitude. */
  const [driftVersion, setDriftVersion] = useState(0);
  useEffect(() => {
    if (!bundle || !staticBinary) return;
    const { n_polys, startIndices, upright, positions } = staticBinary;
    if (metric !== "drift") {
      positions.set(upright);
      setDriftVersion((v) => v + 1);
      return;
    }
    for (let i = 0; i < n_polys; i++) {
      const start = startIndices[i], end = startIndices[i + 1];
      const fused = bundle.fusedHeightM[i];
      const h_m = Number.isFinite(fused) && fused > 0 ? fused : (bundle.heightM[i] || 6);
      const ew = horizontalVelocityAt(bundle, i, monthIdx);
      const offset_m = Number.isFinite(ew) ? h_m * ew * DRIFT_VISUAL_GAIN_M_PER_MM_PER_M : 0;
      const cosLat = Math.cos((upright[start * 3 + 1] * Math.PI) / 180);
      const dLon = offset_m / (111_320.0 * (cosLat || 1));
      for (let v = start; v < end; v++) positions[v * 3] = upright[v * 3] + dLon;
    }
    setDriftVersion((v) => v + 1);
  }, [bundle, staticBinary, monthIdx, metric]);

  /* ---- what the scene draws: plain data. The deck.gl layers are made from it by the map's own chunk
   * (insarDeckLayers.ts) — this hook, and with it the workspace's first chunk, does not import the map libraries. */
  const overlay = useMemo<InsarOverlay | null>(() => {
    if (!bundle || !staticBinary) return null;
    const ref = bundle.header.aoi.reference;
    const reference = show.reference && ref && Number.isFinite(ref.lon) && Number.isFinite(ref.lat)
      ? [{ position: [ref.lon, ref.lat, groundAt(ref.lon, ref.lat) + 2] as [number, number, number], note: ref.note }]
      : [];
    return {
      count: staticBinary.n_polys, startIndices: staticBinary.startIndices, positions: staticBinary.positions, elevation: staticBinary.elevation,
      fillColor: staticBinary.fillColor, colorVersion, driftVersion,
      buildings: show.buildings, blocks: show.blocks ? blockData : null, watch: show.watch ? watchData.polygons : null, reference,
      shops: show.shops ? shopPins : null, onSelect, onShop: openShopPin,
    };
  }, [bundle, staticBinary, colorVersion, driftVersion, show.blocks, show.buildings, show.watch, show.reference, show.shops,
      blockData, watchData, shopPins, openShopPin, onSelect, groundAt]);

  /* ---- tooltips: a short reading for buildings (the full analysis is in the panel), the block summary, the
   * reference pin and the shop pins */
  const getTooltip = useCallback((info: { layer?: { id?: string } | null; object?: unknown; index?: number }) => {
    const id = info.layer?.id;
    if (id === "buildings-3d" && bundle && typeof info.index === "number" && info.index >= 0 && info.index < bundle.buildingId.length) {
      return { text: buildingTooltipText(bundle, info.index) };
    }
    const o = info.object as Record<string, number> | { note?: string } | undefined;
    if (!o) return null;
    if (id === "block-overlay") {
      const d = o as Record<string, number>;
      return {
        text: `block · ${d.count} buildings\n`
          + (Number.isFinite(d.worstVelocity) ? `worst velocity: ${d.worstVelocity.toFixed(1)} mm/yr\n` : "worst velocity: no data\n")
          + (Number.isFinite(d.maxRisk) ? `mean score: ${(d.meanRisk * 100).toFixed(0)} · max ${(d.maxRisk * 100).toFixed(0)}\n` : "score: no data\n")
          + `confirmed threats: ${d.confirmed}`,
      };
    }
    if (id === "reference-ring" || id === "reference-label") {
      const note = (o as { note?: string }).note;
      return note ? { text: `⚓ reference\n${note}` } : null;
    }
    if (id === "shop-pins") {
      const { shop } = o as unknown as ShopPin;
      return { text: `${shop.name}${shop.category ? `\n${shop.category}` : ""}${shop.confirmed ? "\n🛡 Confirmed footprint" : ""}` };
    }
    return null;
  }, [bundle]);

  /* ---- DEV-only e2e hook (§8.1a shops-on-map): deck's REAL render-buffer picking, so a browser check can prove a
   * shop pin actually PAINTED. Tree-shaken out of a production build. See PE/commerce/e2e/shops_on_map.fe.e2e.js. */
  useEffect(() => {
    if (!import.meta.env.DEV || typeof window === "undefined") return;
    const w = window as unknown as { __insarShopsE2E?: unknown };
    w.__insarShopsE2E = {
      resolved: () => shopPins.map((p) => ({ building_id: p.shop.insar_building_id, name: p.shop.name, confirmed: p.shop.confirmed })),
      partial: () => shopsPartial,
      pickPainted: () => {
        try {
          const s = scene?.();
          if (!s) return [];
          const objs = s.pickObjects({ x: 0, y: 0, width: s.canvas.clientWidth || s.canvas.width, height: s.canvas.clientHeight || s.canvas.height,
                                       layerIds: ["shop-pins", "shop-confirmed-shield"] });
          return objs.map((o) => {
            const sp = o.object as ShopPin | undefined;
            return sp ? { building_id: sp.shop.insar_building_id, confirmed: sp.shop.confirmed } : null;
          }).filter(Boolean);
        } catch {
          return [];
        }
      },
      contactGlowing: () => {
        const b = bundleRef.current;
        if (!b) return [] as number[];
        return Array.from(contactRef.current.keys()).filter((row) => row >= 0 && row < b.buildingId.length).map((row) => b.buildingId[row]);
      },
      openShop: (buildingId: number) => {
        const pin = shopPins.find((p) => p.shop.insar_building_id === buildingId);
        if (!pin) return false;
        openShopPin(pin);
        return true;
      },
    };
    return () => { delete (window as unknown as { __insarShopsE2E?: unknown }).__insarShopsE2E; };
  }, [shopPins, shopsPartial, contactVersion, openShopPin, scene]);

  return { overlay, getTooltip, watchOrder: watchData.order, focusBuilding, shops: { count: shopPins.length, partial: shopsPartial } };
}
