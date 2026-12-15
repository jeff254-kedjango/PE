/**
 * The layer control of the city workspace: every layer the map can show, grouped, with its state.
 *
 * A row says, without being opened: what the layer is, whether it is on, and whether it has anything to show here
 * (a status chip appears only when it has not). Opened, it shows the legend, the source, what the layer does not
 * tell you, and an opacity control where fading makes sense. A layer with nothing to show cannot be switched on, and
 * a dataset PE does not have is listed with exactly what is missing — never as an empty switch.
 */
import { useState, type ReactNode } from "react";
import type { AoiSummary } from "../../lib/useAois";
import {
  AVAILABILITY_LABEL, GROUPS, LAYER, availabilityText, isSwitchable, layersOf,
  type Availability, type GroupId, type HazardCoverage, type LayerDef, type LayerId, type LayerStates, type LegendItem,
} from "../../lib/workspace/layers";
import type { Theme } from "../../lib/workspace/palette";
import type { Metric } from "./useInsarLayers";
import { Chevron, LegendList, Switch } from "./ui";

const CHIP: Record<Availability["state"], string> = {
  available: "border-signal-green/50 text-signal-green",
  limited: "border-sky-400/60 text-sky-300",
  unavailable: "border-slate-500 text-slate-300",
  missing: "border-signal-amber/60 text-signal-amber",
  status_only: "border-sky-400/60 text-sky-300",
  loading: "border-wire-500 text-slate-400",
};

export function StatusChip({ a }: { a: Availability }) {
  return (
    <span data-testid="layer-status" data-state={a.state}
      className={`inline-flex shrink-0 items-center rounded border px-1.5 py-px text-[11px] uppercase tracking-wider ${CHIP[a.state]}`}>
      {AVAILABILITY_LABEL[a.state]}
    </span>
  );
}

export interface MetricOption { value: Metric; label: string; unit: string; note: string; disabled?: string | null }

export interface LayerPanelProps {
  theme: Theme;
  onTheme: (t: Theme) => void;
  states: LayerStates;
  availability: Record<LayerId, Availability>;
  onToggle: (id: LayerId, on: boolean) => void;
  onOpacity: (id: LayerId, opacity: number) => void;
  /** Legend of a layer as it is drawn now (the registry's, or the workspace's own for the buildings). */
  legendOf: (id: LayerId) => LegendItem[];
  cityLabel: string;
  aois: AoiSummary[];
  activeCode: string | null;
  onAoi: (code: string) => void;
  metric: Metric;
  metricOptions: MetricOption[];
  onMetric: (m: Metric) => void;
  hazards: { floodScreening: HazardCoverage; landslideScreening: HazardCoverage };
  /** The infrastructure group's own panel (coverage of every family and county, export, quality), when there is one. */
  infrastructure?: ReactNode;
}

export function LayerPanel(p: LayerPanelProps) {
  const [open, setOpen] = useState<Record<GroupId, boolean>>({ base: true, water: true, environment: true, infrastructure: true, insar: true, risk: true });
  const [detail, setDetail] = useState<LayerId | null>(null);
  const measured = p.metricOptions.filter((m) => m.value !== "rank");
  const derived = p.metricOptions.filter((m) => m.value === "rank");
  const insarOn = p.states.insarBuildings.on && isSwitchable(p.availability.insarBuildings);

  const metricPicker = (options: MetricOption[], heading: string) => (
    <fieldset className="m-0 mb-1 rounded-md border border-wire-800 p-2" disabled={!insarOn} data-testid="metric-picker">
      <legend className="px-1 text-[11px] uppercase tracking-[0.18em] text-slate-400">{heading}</legend>
      {options.map((m) => (
        <label key={m.value} className={`flex items-start gap-2 rounded px-1 py-1 text-xs ${m.disabled || !insarOn ? "opacity-60" : "cursor-pointer hover:bg-white/5"}`}>
          <input type="radio" name="insar-metric" className="mt-0.5 accent-cyan-400" value={m.value} checked={p.metric === m.value} disabled={!!m.disabled || !insarOn}
            onChange={() => p.onMetric(m.value)} data-testid={`metric-${m.value}`} />
          <span className="min-w-0">
            <span className="text-slate-100">{m.label}</span> <span className="text-slate-400">· {m.unit}</span>
            <span className="block text-[11px] leading-snug text-slate-400">{m.disabled ?? m.note}</span>
          </span>
        </label>
      ))}
      {!insarOn && <p className="m-0 px-1 pt-1 text-[11px] text-slate-400">Switch on “Study-area buildings” to colour them.</p>}
    </fieldset>
  );

  return (
    <div className="flex h-full min-h-0 flex-col" data-testid="layer-panel">
      <div className="flex items-center justify-between gap-2 border-b border-wire-800 px-3 py-2">
        <div>
          <div className="text-[11px] font-semibold uppercase tracking-[0.18em] text-slate-200">Map layers</div>
          <div className="text-[11px] text-slate-400">{p.cityLabel} · {countOn(p)} on</div>
        </div>
        <div role="group" aria-label="Base map style" className="flex overflow-hidden rounded-md border border-wire-600 text-[11px]">
          {(["natural", "dark"] as const).map((t) => (
            <button key={t} type="button" aria-pressed={p.theme === t} onClick={() => p.onTheme(t)} data-testid={`theme-${t}`}
              className={`px-2 py-1 capitalize focus-visible:outline focus-visible:outline-2 focus-visible:outline-signal-cyan ${p.theme === t ? "bg-signal-cyan/20 text-signal-cyan" : "text-slate-300 hover:bg-white/5"}`}>
              {t}
            </button>
          ))}
        </div>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto px-2 py-2">
        {GROUPS.map((g) => {
          const layers = layersOf(g.id);
          const on = layers.filter((l) => l.kind === "map" && p.states[l.id].on && isSwitchable(p.availability[l.id])).length;
          const total = layers.filter((l) => l.kind === "map").length;
          return (
            <section key={g.id} className="mb-2" data-testid={`layer-group-${g.id}`}>
              <h3 className="m-0">
                <button type="button" onClick={() => setOpen((o) => ({ ...o, [g.id]: !o[g.id] }))} aria-expanded={open[g.id]}
                  className="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left hover:bg-white/5 focus-visible:outline focus-visible:outline-2 focus-visible:outline-signal-cyan">
                  <span className={`h-2 w-2 shrink-0 rounded-full ${GROUP_DOT[g.id]}`} aria-hidden="true" />
                  <span className="flex-1 text-xs font-semibold text-slate-100">{g.label}</span>
                  <span className="text-[11px] tabular-nums text-slate-400">{on}/{total}</span>
                  <Chevron open={open[g.id]} className="text-slate-400" />
                </button>
              </h3>
              {open[g.id] && (
                <div className="mt-1 flex flex-col gap-0.5 pl-1">
                  {g.id === "insar" && (
                    <>
                      <AoiPicker cityLabel={p.cityLabel} aois={p.aois} activeCode={p.activeCode} onAoi={p.onAoi} />
                      {p.aois.length > 0 && metricPicker(measured, "Measured movement")}
                    </>
                  )}
                  {layers.map((l) => (
                    <LayerRow key={l.id} def={l} state={p.states[l.id]} a={p.availability[l.id]} open={detail === l.id}
                      onOpen={() => setDetail((d) => (d === l.id ? null : l.id))} onToggle={(v) => p.onToggle(l.id, v)} onOpacity={(v) => p.onOpacity(l.id, v)}
                      legend={p.legendOf(l.id)} hazard={l.id === "floodScreening" || l.id === "landslideScreening" ? p.hazards[l.id] : undefined} />
                  ))}
                  {g.id === "infrastructure" && p.infrastructure}
                  {g.id === "risk" && (
                    <>
                      {p.aois.length > 0 && metricPicker(derived, "Derived screening")}
                      <p className="m-0 rounded-md border border-signal-amber/30 bg-signal-amber/5 px-2 py-1.5 text-[11px] leading-snug text-slate-300" data-testid="risk-disclaimer">
                        Screening indicators — not a safety certification. Tiers and scores are derived from the InSAR readings with
                        expert-set thresholds and are <strong className="text-signal-amber">not validated</strong> against ground truth.
                        A building’s tier, score and evidence are in its panel.
                      </p>
                    </>
                  )}
                </div>
              )}
            </section>
          );
        })}
      </div>
    </div>
  );
}

const GROUP_DOT: Record<GroupId, string> = {
  base: "bg-slate-300", water: "bg-sky-400", environment: "bg-green-500", infrastructure: "bg-orange-400", insar: "bg-signal-cyan", risk: "bg-signal-amber",
};

function countOn(p: LayerPanelProps): number {
  return (Object.keys(p.states) as LayerId[]).filter((id) => LAYER[id].kind === "map" && p.states[id].on && isSwitchable(p.availability[id])).length;
}

function AoiPicker({ cityLabel, aois, activeCode, onAoi }: { cityLabel: string; aois: AoiSummary[]; activeCode: string | null; onAoi: (code: string) => void }) {
  if (aois.length === 0) {
    return (
      <p className="m-0 mb-1 rounded-md border border-wire-800 px-2 py-1.5 text-[11px] leading-snug text-slate-400" data-testid="aoi-none">
        No InSAR study area in {cityLabel}.
      </p>
    );
  }
  return (
    <label className="mb-1 flex flex-col gap-1 rounded-md border border-wire-800 px-2 py-1.5 text-[11px] text-slate-400">
      <span className="uppercase tracking-[0.18em] text-slate-400">Study area</span>
      <select value={activeCode ?? ""} onChange={(e) => onAoi(e.target.value)} data-testid="aoi-select"
        className="rounded border border-wire-600 bg-ink-950 px-2 py-1.5 text-xs text-slate-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-signal-cyan">
        {aois.map((a) => <option key={a.aoi_code} value={a.aoi_code}>{a.name}</option>)}
      </select>
    </label>
  );
}

function LayerRow({ def, state, a, open, onOpen, onToggle, onOpacity, legend, hazard }: {
  def: LayerDef; state: { on: boolean; opacity: number }; a: Availability; open: boolean; onOpen: () => void;
  onToggle: (v: boolean) => void; onOpacity: (v: number) => void; legend: LegendItem[]; hazard?: HazardCoverage;
}) {
  const switchable = def.kind === "map" && isSwitchable(a);
  const on = switchable && state.on;
  const note = availabilityText(a);
  return (
    <div data-testid={`layer-${def.id}`} data-on={on ? "true" : "false"} data-availability={a.state}
      className={`rounded-md border ${on ? "border-wire-700 bg-ink-800/70" : "border-transparent"} ${open ? "bg-ink-800/70" : ""}`}>
      <div className="flex items-center gap-2 px-2 py-1.5">
        {def.kind === "map"
          ? <Switch checked={on} onChange={onToggle} disabled={!switchable} label={`${def.label}: ${on ? "on" : "off"}`} testId={`layer-switch-${def.id}`} />
          : <span aria-hidden="true" className="grid h-5 w-9 shrink-0 place-items-center text-slate-400">—</span>}
        <button type="button" onClick={onOpen} aria-expanded={open} data-testid={`layer-details-${def.id}`}
          className="flex min-w-0 flex-1 items-center gap-2 rounded text-left focus-visible:outline focus-visible:outline-2 focus-visible:outline-signal-cyan">
          <span className="min-w-0 flex-1">
            <span className={`block text-xs leading-tight ${switchable ? "text-slate-100" : "text-slate-400"}`}>{def.label}</span>
            <span className="mt-0.5 flex items-center gap-1.5">
              {a.state !== "available" && <StatusChip a={a} />}
              <span className="min-w-0 flex-1 truncate text-[11px] text-slate-400">{def.summary}</span>
            </span>
          </span>
          <span className="sr-only">{open ? "Hide details" : "Show legend and details"}</span>
          <Chevron open={open} className="text-slate-400" />
        </button>
      </div>
      {open && (
        <div className="flex flex-col gap-2 border-t border-wire-800 px-2 py-2 text-[11px] leading-snug text-slate-400" data-testid={`layer-detail-${def.id}`}>
          {note && <p className={`m-0 ${a.state === "unavailable" || a.state === "missing" ? "text-slate-200" : "text-slate-300"}`} data-testid="layer-availability-text">{note}</p>}
          {a.state === "missing" && <p className="m-0"><span className="text-slate-400">Needs: </span>{a.dependency}</p>}
          {hazard?.state === "ready" && (
            <>
              <p className="m-0 text-slate-300">{hazard.statement}</p>
              <ul className="m-0 flex list-none flex-col gap-0.5 p-0" data-testid="hazard-coverage">
                {hazard.layers.map((l) => (
                  <li key={l.layer} className="flex items-baseline justify-between gap-2">
                    <span className="min-w-0 truncate text-slate-300" title={l.layer}>{l.title}</span>
                    <span className="shrink-0 text-slate-400">{l.state.replace(/_/g, " ")}</span>
                  </li>
                ))}
              </ul>
            </>
          )}
          {switchable && legend.length > 0 && <LegendList items={legend} />}
          {switchable && def.fade && (
            <label className="flex items-center gap-2">
              <span className="w-14 shrink-0 text-slate-400">Opacity</span>
              <input type="range" min={10} max={100} step={5} value={Math.round(state.opacity * 100)} disabled={!on}
                onChange={(e) => onOpacity(Number(e.target.value) / 100)} aria-label={`${def.label} opacity`} data-testid={`layer-opacity-${def.id}`} className="flex-1" />
              <span className="w-9 text-right tabular-nums text-slate-300">{Math.round(state.opacity * 100)}%</span>
            </label>
          )}
          {def.source !== "—" && <p className="m-0"><span className="text-slate-400">Source: </span>{def.source}</p>}
          {def.limitation && <p className="m-0"><span className="text-slate-400">Limits: </span>{def.limitation}</p>}
        </div>
      )}
    </div>
  );
}
