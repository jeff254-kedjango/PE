/**
 * The workspace's M10 infrastructure state: the twin's coverage answer (every family × county), the public records in
 * view, the selected record, an export of the view and the reviewer quality report.
 *
 * Every answer passes through lib/workspace/infrastructure.ts before it is held: the registry keeps admitted public
 * (class C0) records only, so nothing else can be drawn, selected or exported. This client never calls the restricted
 * route and never sends an access reason.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { TwinApiError, twinApi } from "../../lib/twinApi";
import {
  DRAWN_FAMILY, admitAsset, featureInfo, infraAvailability, infraCollection, qualityLines, readCoverage, registerInfrastructure, sanitizeExport,
  type InfraAssets, type InfraCollection, type InfraContext, type InfraCoverage, type InfraFeature, type SanitisedExport,
} from "../../lib/workspace/infrastructure";
import { isSwitchable, type LayerStates } from "../../lib/workspace/layers";

type Bbox = [number, number, number, number];
const DRAWN = Object.keys(DRAWN_FAMILY) as (keyof typeof DRAWN_FAMILY)[];

export type InfraDetail = { state: "idle" } | { state: "loading" } | { state: "ready"; feature: InfraFeature } | { state: "error"; message: string };
export type InfraExportState = { state: "idle" } | { state: "loading" } | { state: "done"; result: SanitisedExport } | { state: "error"; message: string };
export type InfraQualityState = { state: "idle" } | { state: "loading" } | { state: "ready"; lines: string[] } | { state: "error"; message: string };

export interface InfrastructureState {
  context: InfraContext;
  /** What the map's infrastructure source holds (admitted records only). */
  collection: InfraCollection;
  selected: InfraFeature | null;
  detail: InfraDetail;
  select: (wspId: string) => void;
  clear: () => void;
  exportState: InfraExportState;
  exportView: (() => void) | null;
  quality: InfraQualityState;
  loadQuality: () => void;
}

const message = (err: unknown, fallback: string) => (err instanceof TwinApiError ? err.message : fallback);
/** A call that may throw before it returns a promise (a mocked or missing client function) is a rejected call. */
function attempt<T>(call: () => Promise<T>): Promise<T> {
  try { return Promise.resolve(call()); } catch (err) { return Promise.reject(err); }
}

export function useInfrastructure(opts: {
  sceneState: "loading" | "ready" | "error"; layerStates: LayerStates; county: string; viewKm2: number | null;
  /** The view's bounding box when it is small enough to ask for (≤ INFRA_MAX_VIEW_KM2), else null. */
  viewBox: Bbox | null;
}): InfrastructureState {
  const { sceneState, layerStates, county, viewKm2, viewBox } = opts;
  const [coverage, setCoverage] = useState<InfraCoverage>({ state: "loading" });
  useEffect(() => {
    if (sceneState === "loading") return;
    if (sceneState === "error") { setCoverage({ state: "error", message: "the twin is not answering" }); return; }
    let alive = true;
    setCoverage({ state: "loading" });
    attempt(() => twinApi.infrastructureCoverage())
      .then((a) => { if (alive) setCoverage(readCoverage(a)); })
      .catch((err) => { if (alive) setCoverage({ state: "error", message: message(err, "the coverage service is not answering") }); });
    return () => { alive = false; };
  }, [sceneState]);

  // records are asked for only while a drawn family is switched on and has records in this county
  const wanted = DRAWN.some((id) => layerStates[id]?.on && isSwitchable(infraAvailability(id, { coverage, assets: { state: "idle" } }, county, viewKm2)));
  const box = viewBox ? viewBox.map((v) => v.toFixed(5)).join(",") : null;
  const [assets, setAssets] = useState<InfraAssets>({ state: "idle" });
  useEffect(() => {
    if (!wanted || !box || sceneState !== "ready") { setAssets({ state: "idle" }); return; }
    let alive = true;
    setAssets((a) => (a.state === "ready" ? a : { state: "loading" }));
    const bbox = box.split(",").map(Number) as Bbox;
    attempt(() => twinApi.infrastructureAssets(bbox))
      .then((page) => { if (alive) setAssets({ state: "ready", registry: registerInfrastructure(page) }); })
      .catch((err) => {
        if (!alive) return;
        setAssets({ state: "error", message: message(err, "the infrastructure service is not answering"), tooLarge: err instanceof TwinApiError && err.status === 413 });
      });
    return () => { alive = false; };
  }, [wanted, box, sceneState]);

  const registry = assets.state === "ready" ? assets.registry : null;
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const selected = featureInfo(registry, selectedId);
  useEffect(() => { if (selectedId && !selected) setSelectedId(null); }, [selectedId, selected]);
  const [detail, setDetail] = useState<InfraDetail>({ state: "idle" });
  const select = useCallback((wspId: string) => {
    // only a record the registry holds can be selected: a click on anything else selects nothing
    if (!featureInfo(registry, wspId)) return;
    setSelectedId(wspId);
  }, [registry]);
  const clear = useCallback(() => { setSelectedId(null); setDetail({ state: "idle" }); }, []);
  useEffect(() => {
    if (!selectedId) { setDetail({ state: "idle" }); return; }
    let alive = true;
    setDetail({ state: "loading" });
    attempt(() => twinApi.infrastructureAsset(selectedId)).then((raw) => {
      if (!alive) return;
      const a = admitAsset(raw);
      if ("feature" in a && a.feature.wspId === selectedId) { setDetail({ state: "ready", feature: a.feature }); return; }
      // the twin's answer for this record is not a public record (a defect): drop it from the map and from the panel
      setAssets((s) => (s.state === "ready"
        ? { state: "ready", registry: { ...s.registry, features: s.registry.features.filter((f) => f.wspId !== selectedId), withheld: s.registry.withheld + 1 } }
        : s));
      setSelectedId(null);
    }).catch((err) => { if (alive) setDetail({ state: "error", message: message(err, "the record could not be read") }); });
    return () => { alive = false; };
  }, [selectedId]);

  const [exportState, setExportState] = useState<InfraExportState>({ state: "idle" });
  useEffect(() => { setExportState({ state: "idle" }); }, [box]);
  const exportView = useMemo(() => (!box || !registry ? null : () => {
    const bbox = box.split(",").map(Number) as Bbox;
    setExportState({ state: "loading" });
    attempt(() => twinApi.infrastructureExport(bbox)).then((fc) => {
      const result = sanitizeExport(fc);
      setExportState({ state: "done", result });
      download(result);
    }).catch((err) => setExportState({ state: "error", message: message(err, "the export could not be made") }));
  }), [box, registry]);

  const [quality, setQuality] = useState<InfraQualityState>({ state: "idle" });
  const loadQuality = useCallback(() => {
    setQuality({ state: "loading" });
    attempt(() => twinApi.infrastructureQuality()).then((r) => setQuality({ state: "ready", lines: qualityLines(r) })).catch((err) => setQuality({
      state: "error", message: err instanceof TwinApiError && err.status === 403 ? "The quality report is for reviewers." : message(err, "the quality report could not be read"),
    }));
  }, []);

  const collection = useMemo(() => infraCollection(registry, selectedId), [registry, selectedId]);
  const context = useMemo<InfraContext>(() => ({ coverage, assets }), [coverage, assets]);
  return { context, collection, selected, detail, select, clear, exportState, exportView, quality, loadQuality };
}

/** Hand the sanitised collection to the browser as a file (nothing happens where there is no URL API, e.g. jsdom). */
function download(result: SanitisedExport) {
  if (typeof URL === "undefined" || typeof URL.createObjectURL !== "function" || typeof document === "undefined") return;
  const url = URL.createObjectURL(new Blob([JSON.stringify(result.collection, null, 1)], { type: "application/geo+json" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = "pe-infrastructure-public.geojson";
  a.dataset.testid = "infra-export-link";
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 0);
}
