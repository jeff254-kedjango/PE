/**
 * What the workspace shows about the selected building. Three different things can be selected, and the panel never
 * blurs them (ADR-0003):
 *
 *   an InSAR study-area building   a record of ONE dataset generation (`building_id` is not an identity). Its readings
 *                                  are the InSAR service's; a wsp_id, where the dataset links one, is shown "as
 *                                  linked" — the twin's current lifecycle was not checked.
 *   a twin building                a block of the 3D city model: a permanent identity (wsp_id) or an inventory
 *                                  candidate (no identity). Height and evidence come from the tile's own metadata.
 *                                  InSAR observations are shown only where the twin itself links them to the identity.
 *   a registered identity          a footprint of the twin's registry, selected on the identities layer.
 *
 * Nothing is joined by position: a twin building that happens to stand where a study-area building does is not given
 * that building's readings.
 */
import { useEffect, useState } from "react";
import { deformationWord, generationLabel, type Bundle } from "../../lib/bundle";
import { TwinApiError, twinApi, type Observation } from "../../lib/twinApi";
import type { PickedBuilding } from "../../lib/twin3d/identity";
import type { AoiSummary } from "../../lib/useAois";
import { SelectedBuilding } from "../ThreatSidebar";
import { AssetPanel } from "../identity/AssetPanel";
import { Chip, ErrorNote, Section, Spinner, when } from "../identity/ui";
import { BuildingPanel } from "../twin3d/BuildingPanel";

export type Selection =
  | { kind: "insar"; row: number }
  | { kind: "twin"; ref: string }
  | { kind: "identity"; wspId: string };

const closeButton = (onClose: () => void, testId: string) => (
  <button type="button" onClick={onClose} aria-label="Clear the selection" data-testid={testId}
    className="shrink-0 rounded border border-wire-600 px-2 py-0.5 text-xs text-slate-300 hover:border-signal-cyan focus-visible:outline focus-visible:outline-2 focus-visible:outline-signal-cyan">
    Clear
  </button>
);

const row = (label: string, value: React.ReactNode, testId?: string) => (
  <><dt className="text-slate-400">{label}</dt><dd className="m-0 text-slate-200" data-testid={testId}>{value}</dd></>
);

/** The observation window, source and status of an InSAR reading — what a number in the panel rests on. */
export function InsarReadingContext({ bundle, aoi, monthIdx, groundM }: { bundle: Bundle; aoi: AoiSummary | null; monthIdx: number; groundM: number | null }) {
  const h = bundle.header;
  const q = h.dataset?.quality ?? null;
  const first = h.dates[0], last = h.dates[h.dates.length - 1];
  const word = deformationWord(h);
  return (
    <Section title="Observation & source">
      <dl className="m-0 grid grid-cols-[8.5rem,1fr] gap-x-2 gap-y-1 text-xs" data-testid="insar-context">
        {row("Study area", aoi?.name ?? h.aoi.name)}
        {row("Observation period", first && last ? `${first} → ${last} (${h.n_months} epochs)` : "not stated", "insar-period")}
        {row("Reading shown for", h.dates[monthIdx] ?? "—", "insar-epoch")}
        {row("Deformation values", word === "measured" ? "Measured (Sentinel-1 InSAR)" : <span className="text-signal-amber">Simulated — generated demonstration data, not a satellite observation</span>, "insar-origin")}
        {row("External validation", <span className="text-signal-amber">{q?.external_validation ?? "NOT VALIDATED"}</span>, "insar-validation")}
        {row("Units", "velocity mm/yr · displacement mm · coherence 0–1")}
        {row("Measured against", "the study area’s reference point (⚓ on the map)")}
        {row("Footprint source", h.aoi.footprint_source)}
        {row("Dataset generation", generationLabel(h))}
        {row("Processing", h.dataset?.processing_mode ?? "not stated")}
        {groundM !== null && row("Drawn on ground at", `${groundM.toFixed(0)} m (surface model, ellipsoidal — a drawing level, not a survey)`, "insar-ground")}
      </dl>
      <p className="m-0 mt-2 text-[11px] leading-relaxed text-slate-400">
        Screening indicator — not a safety certification. The tier and the collapse score are derived from these readings with expert-set thresholds; they are not validated against ground truth.
      </p>
    </Section>
  );
}

/** InSAR observations the TWIN holds for a permanent identity: values, units, times and provenance as stored. */
export function TwinObservations({ wspId }: { wspId: string }) {
  const [state, setState] = useState<{ wspId: string; items: Observation[] | null; note: string | null; error: TwinApiError | null }>({ wspId, items: null, note: null, error: null });
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let alive = true;
    setState({ wspId, items: null, note: null, error: null });
    let call: Promise<{ observations: Observation[]; note: string }>;
    try { call = twinApi.observations(wspId); } catch (err) { call = Promise.reject(err); }
    call.then((page) => { if (alive) setState({ wspId, items: page.observations ?? [], note: page.note ?? null, error: null }); })
      .catch((err) => { if (alive) setState({ wspId, items: null, note: null, error: err instanceof TwinApiError ? err : new TwinApiError(0, "error", "The observations could not be read") }); });
    return () => { alive = false; };
  }, [wspId, attempt]);

  return (
    <Section title="InSAR observations (twin)">
      {state.error ? (
        <ErrorNote title="The observations could not be loaded" message={state.error.message} requestId={state.error.requestId}
          onRetry={state.error.forbidden ? undefined : () => setAttempt((n) => n + 1)} />
      ) : state.items === null ? (
        <Spinner label="Reading the observations…" />
      ) : state.items.length === 0 ? (
        <p className="m-0 text-xs leading-relaxed text-slate-400" data-testid="twin-observations-none">
          No InSAR observation is linked to this identity. That is the absence of a measurement — not a measurement of no movement.
        </p>
      ) : (
        <ul className="m-0 flex list-none flex-col gap-1.5 p-0" data-testid="twin-observations">
          {state.items.map((o) => (
            <li key={o.observation_uid} className="rounded border border-wire-800 px-2 py-1.5 text-xs">
              <div className="flex items-baseline justify-between gap-2">
                <span className="text-slate-300">{o.quantity.replace(/_/g, " ")}</span>
                <span className="tabular-nums text-slate-100">
                  {o.value !== null ? o.value : o.value_text ?? "—"}{o.unit && o.unit !== "1" ? ` ${o.unit}` : ""}
                  {o.uncertainty !== null ? <span className="text-slate-400"> ± {o.uncertainty}</span> : null}
                </span>
              </div>
              <div className="mt-0.5 text-[11px] text-slate-400">
                {o.observed_from || o.observed_to ? `${when(o.observed_from)} → ${when(o.observed_to)}` : when(o.observed_at)}
                {o.origin_class ? ` · ${o.origin_class.replace(/_/g, " ")}` : ""}{o.generation_id ? ` · ${o.generation_id}` : ""}
              </div>
            </li>
          ))}
        </ul>
      )}
      {state.note && <p className="m-0 mt-2 text-[11px] leading-relaxed text-slate-400">{state.note}</p>}
    </Section>
  );
}

export interface BuildingInspectorProps {
  selection: Selection | null;
  /** The twin building the scene resolved for a `twin` selection (null while its tile is still loading). */
  picked: PickedBuilding | null;
  bundle: Bundle | null;
  aoi: AoiSummary | null;
  monthIdx: number;
  identityScope: string | undefined;
  /** Ground level an InSAR building is drawn from, or null without terrain. */
  groundM: number | null;
  isReviewer: boolean;
  onClear: () => void;
  onSelectIdentity: (wspId: string) => void;
  /** What to say when nothing is selected (the workspace knows what can be selected here). */
  empty: React.ReactNode;
}

export function BuildingInspector({ selection, picked, bundle, aoi, monthIdx, identityScope, groundM, isReviewer, onClear, onSelectIdentity, empty }: BuildingInspectorProps) {
  if (!selection) return <>{empty}</>;

  if (selection.kind === "insar") {
    if (!bundle || selection.row >= bundle.header.n_buildings) return <>{empty}</>;
    return (
      <div data-testid="insar-building" data-building={bundle.buildingId[selection.row]}>
        <div className="mb-2 flex items-center justify-between gap-2">
          <Chip tone="cyan" title="A record of this InSAR dataset generation — its number is not a building identity">InSAR study-area building</Chip>
          {closeButton(onClear, "insar-building-clear")}
        </div>
        <SelectedBuilding bundle={bundle} row={selection.row} monthIdx={monthIdx} />
        <InsarReadingContext bundle={bundle} aoi={aoi} monthIdx={monthIdx} groundM={groundM} />
      </div>
    );
  }

  if (selection.kind === "identity") {
    return (
      <div data-testid="identity-building" data-wsp={selection.wspId}>
        <div className="mb-2 flex items-center justify-between gap-2">
          <Chip tone="cyan" title="A footprint of the twin's identity registry">Registered identity</Chip>
          {closeButton(onClear, "identity-building-clear")}
        </div>
        <AssetPanel wspId={selection.wspId} isReviewer={isReviewer} refresh={0} onSelect={onSelectIdentity} />
        <TwinObservations wspId={selection.wspId} />
      </div>
    );
  }

  if (!picked) {
    return <div data-testid="building-pending"><Spinner label="Looking for the selected building in the tiles in view…" /></div>;
  }
  return (
    <div>
      <BuildingPanel building={picked} identityScope={identityScope} onClose={onClear} />
      {picked.ref.kind === "wsp" ? (
        <TwinObservations wspId={picked.ref.wspId} />
      ) : (
        <Section title="InSAR observations">
          <p className="m-0 text-xs leading-relaxed text-slate-400" data-testid="twin-candidate-insar">
            None can be shown for this building: it is an inventory candidate without a permanent identity, and InSAR
            readings are linked to buildings by identity — never by position. Inside a study area, switch on
            “Study-area buildings” to see the InSAR footprints and their readings.
          </p>
        </Section>
      )}
    </div>
  );
}
