/**
 * Street exploration in the Twin City (M11 / WP-C11): trace a street on the map (click its centreline, 2 … 20 points),
 * and list PE's own shops whose published point lies along it, in order — linked shops with their building identity,
 * unlinked ones with their own point only ("not linked to a building"). The traced line is drawn in the same MapLibre
 * map (its own source and layer); nothing is added to the 3D scene and no shop is placed in a building here.
 *
 * The street geometry is the user's trace over the basemap — PE holds no street register — and is labelled so. A card
 * leads on: to the shop's profile and catalogue in the workbench, to the shop on the map, and to the Weespas shop page.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { fetchStreet, whereNote, type DiscoveryCard, type StreetAnswer } from "../../lib/workspace/commerceDiscovery";
import { ShopCard } from "./DiscoveryPopup";

export const TRACE_SOURCE = "wpc11-street-trace";
export const TRACE_LAYER = "wpc11-street-trace-line";
const MAX_POINTS = 20;

/** The subset of the MapLibre map this panel uses (so tests can hand in a stand-in). */
export interface TraceMap {
  on(type: "click", fn: (e: { lngLat: { lng: number; lat: number } }) => void): unknown;
  off(type: "click", fn: (e: { lngLat: { lng: number; lat: number } }) => void): unknown;
  getSource(id: string): { setData(d: unknown): void } | undefined;
  addSource(id: string, s: unknown): unknown;
  getLayer(id: string): unknown;
  addLayer(l: unknown): unknown;
  removeLayer(id: string): unknown;
  removeSource(id: string): unknown;
  getCanvas?(): { style: { cursor: string } };
}

function draw(map: TraceMap, pts: [number, number][]) {
  const data = { type: "FeatureCollection", features: pts.length >= 2 ? [{ type: "Feature", properties: {}, geometry: { type: "LineString", coordinates: pts } }] : [] };
  try {
    const src = map.getSource(TRACE_SOURCE);
    if (src) src.setData(data);
    else map.addSource(TRACE_SOURCE, { type: "geojson", data });
    if (!map.getLayer(TRACE_LAYER)) map.addLayer({ id: TRACE_LAYER, type: "line", source: TRACE_SOURCE, paint: { "line-color": "#C1121F", "line-width": 4, "line-opacity": 0.85 } });
  } catch { /* the style is being replaced: drawn again with the next point */ }
}

function erase(map: TraceMap) {
  try {
    if (map.getLayer(TRACE_LAYER)) map.removeLayer(TRACE_LAYER);
    if (map.getSource(TRACE_SOURCE)) map.removeSource(TRACE_SOURCE);
  } catch { /* already gone with the style */ }
}

export function StreetExplorer({ getMap, onClose, street = fetchStreet, onProfile, onShowShop, selectedShopId = null }: {
  getMap: () => TraceMap | null | undefined; onClose: () => void; street?: typeof fetchStreet;
  /** Open a shop's profile and catalogue (the discovery workbench). */
  onProfile?: (shopId: string) => void;
  /** Select a shop of the list on the map. */
  onShowShop?: (card: DiscoveryCard) => void;
  selectedShopId?: string | null;
}) {
  const [tracing, setTracing] = useState(false);
  const [points, setPoints] = useState<[number, number][]>([]);
  const [width, setWidth] = useState(40);
  const [answer, setAnswer] = useState<StreetAnswer | null>(null);
  const [busy, setBusy] = useState(false);
  const pointsRef = useRef(points);
  pointsRef.current = points;

  useEffect(() => {
    const map = getMap();
    if (!map || !tracing) return;
    const onClick = (e: { lngLat: { lng: number; lat: number } }) => {
      if (pointsRef.current.length >= MAX_POINTS) return;
      const next = [...pointsRef.current, [e.lngLat.lng, e.lngLat.lat] as [number, number]];
      setPoints(next);
      draw(map, next);
    };
    map.on("click", onClick);
    const canvas = map.getCanvas?.();
    if (canvas) canvas.style.cursor = "crosshair";
    return () => { map.off("click", onClick); if (canvas) canvas.style.cursor = ""; };
  }, [tracing, getMap]);

  const clear = useCallback(() => {
    setPoints([]); setAnswer(null);
    const map = getMap();
    if (map) erase(map);
  }, [getMap]);
  useEffect(() => () => { const map = getMap(); if (map) erase(map); }, [getMap]);

  const search = () => {
    setBusy(true); setTracing(false);
    void street(points, width).then((a) => { setAnswer(a); setBusy(false); });
  };

  return (
    <section className="pointer-events-auto w-[min(22rem,calc(100vw-1.5rem))] rounded-lg border border-wire-600 bg-ink-900/95 p-2.5 text-sm text-slate-200 shadow-xl shadow-black/50"
      aria-labelledby="street-explorer-title" data-testid="street-explorer">
      <div className="flex items-center justify-between gap-2">
        <h2 id="street-explorer-title" className="m-0 text-xs font-semibold uppercase tracking-[0.18em] text-slate-300">Shops along a street</h2>
        <button type="button" onClick={() => { clear(); onClose(); }} className="rounded border border-wire-600 px-1.5 text-[11px] text-slate-300" data-testid="street-explorer-close" aria-label="Close street exploration">Close</button>
      </div>
      <p className="m-0 mt-1 text-[11px] text-slate-400">
        {tracing ? `Click along the street's centreline on the map (${points.length} point${points.length === 1 ? "" : "s"}; at most ${MAX_POINTS}).`
          : "Trace a street on the map, then list PE's shops along it. The street is your trace, not an official street register."}
      </p>
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <button type="button" onClick={() => setTracing((t) => !t)} data-testid="street-trace" aria-pressed={tracing}
          className="rounded border border-wire-600 px-2 py-0.5 text-xs hover:border-signal-cyan">{tracing ? "Stop tracing" : "Trace a street"}</button>
        <label className="flex items-center gap-1 text-[11px] text-slate-300">width
          <select value={width} onChange={(e) => setWidth(Number(e.target.value))} data-testid="street-width" className="rounded bg-ink-950 px-1 text-xs">
            {[20, 40, 80, 150].map((w) => <option key={w} value={w}>{w} m</option>)}
          </select>
        </label>
        <button type="button" disabled={points.length < 2 || busy} onClick={search} data-testid="street-search"
          className="rounded bg-[#C1121F] px-2 py-0.5 text-xs font-semibold text-white disabled:opacity-50">{busy ? "Searching…" : "List shops"}</button>
        <button type="button" onClick={clear} disabled={points.length === 0} data-testid="street-clear" className="text-[11px] text-slate-400 hover:underline disabled:opacity-40">Clear</button>
      </div>
      {answer && (
        <div className="mt-2" data-testid="street-results">
          {answer.error ? <p className="m-0 text-[11px] text-amber-300" data-testid="street-error">{answer.error === "line-too-long" ? "That trace is longer than 5 km: trace a shorter street." : `Unavailable (${answer.error}).`}</p>
            : answer.partial ? <p className="m-0 text-[11px] text-amber-300" data-testid="street-partial">Shops unavailable — the answer is incomplete, not "no shops".</p>
            : answer.shops.length === 0 ? <p className="m-0 text-[11px] text-slate-400" data-testid="street-empty">No PE shop has published a point along this trace.</p>
            : (
              <>
                <p className="m-0 text-[11px] text-slate-400">{answer.shops.length} shop{answer.shops.length === 1 ? "" : "s"} along {answer.lengthM !== null ? `${Math.round(answer.lengthM)} m` : "the trace"}{answer.truncated ? " (first 200)" : ""}, in order</p>
                <ol className="m-0 mt-1 flex max-h-72 list-none flex-col gap-1.5 overflow-y-auto p-0" data-testid="street-list">
                  {answer.shops.map((s) => (
                    <ShopCard key={s.shop_id} card={s} testId="street-shop" onProfile={onProfile} onSelect={onShowShop} current={selectedShopId === s.shop_id}
                      note={`${Math.round(s.street.along_m)} m along · ${s.building ? `in building ${s.building.wsp_id}${s.link?.development ? " (development identity)" : ""}` : s.link ? whereNote(s) : "not linked to a building (its own published point)"}`} />
                  ))}
                </ol>
              </>
            )}
        </div>
      )}
    </section>
  );
}
