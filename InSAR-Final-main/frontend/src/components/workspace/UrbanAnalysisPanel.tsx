/**
 * M11 urban-planning analysis in the city workspace (docs/insar-city-digital-twin/25; twin/api/urban.py).
 *
 * The user chooses an analysis (sun position, shadows, sunlight at a point, building separation, distance to parcel
 * boundary, ward / county indicators, the privacy evidence gate), the input source (the twin database | the M6
 * candidate footprints) and where (a box around the map centre or the map view, a point, a building), and reads the
 * twin's answer AS IT IS:
 *
 *   - every result, and every building / pair / unit in it, carries its quality label in WORDS (verified, indicative,
 *     not verified, data blocked, unavailable), the quality each input contributes, and the reasons;
 *   - the legal note is always on screen: these are geometric measurements, not statutory / legal determinations;
 *   - a withheld value is shown as withheld (with the bounds and the reason the API gives) — never as 0;
 *     an unavailable indicator is "unavailable", never zero;
 *   - an M6 candidate is labelled a candidate footprint, never a building identity; synthetic / test-fixture inputs
 *     are labelled as the API marks them;
 *   - a refusal (413: the area is too large) is a plain "narrow the area" — never part of an answer.
 *
 * Shadow outlines, separation lines, the analysed area and point are drawn in the same MapLibre map (urbanOverlay.ts)
 * and removed when the analysis or the source changes and when the panel closes.
 */
import { useCallback, useEffect, useId, useRef, useState, type ReactNode } from "react";
import { twinApi, type Geometry } from "../../lib/twinApi";
import type { BuildingRef } from "../../lib/twin3d/identity";
import {
  DEFAULT_MAX_BBOX_KM2, QUALITY_META, URBAN_ANALYSES, URBAN_QUALITIES, URBAN_SOURCES, bboxKm2, boxAround, describeUrbanError, eatInstant,
  numberOrNull, qualityOf, separationCollection, shadowCollection, sourceIsSynthetic, urbanApi,
  type Bbox4, type InputSource, type PrivacyAnswer, type SeparationAnswer, type SetbacksAnswer, type ShadowAnswer, type SunAnswer, type SunlightAnswer,
  type SurfaceAnswer, type UrbanAnalysis, type UrbanApi, type UrbanEnvelope, type UrbanInput, type UrbanProblem, type UrbanSource, type UrbanStatus,
  type WardUnit, type WardsAnswer,
} from "../../lib/workspace/urbanAnalysis";
import { NO_URBAN_OVERLAY, drawUrban, eraseUrban, keepUrbanOverlay, type UrbanMap, type UrbanOverlayData } from "./urbanOverlay";

export const URBAN_LEGAL_SHORT = "Geometric measurement — not a statutory/legal determination.";
const PAGE = 25;
const BOX_SIDES = [250, 500, 900];
const FOCUS = "focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-signal-cyan";
const BTN = `rounded border border-wire-600 px-2 py-1 text-xs text-slate-200 hover:border-signal-cyan disabled:cursor-not-allowed disabled:opacity-50 ${FOCUS}`;
const FIELD = `rounded border border-wire-600 bg-ink-950 px-1.5 py-1 text-xs text-slate-100 ${FOCUS}`;

export interface UrbanView { bbox: Bbox4; center: [number, number]; km2: number }
export interface UrbanAnalysisPanelProps {
  onClose: () => void;
  /** The live MapLibre map (or a stand-in), or null while there is none. Read as urbanOverlay.UrbanMap. */
  getMap: () => unknown;
  /** The settled map view: its bounding box, its centre and its area. */
  view: UrbanView | null;
  /** The building selected in the workspace: a permanent identity or an inventory candidate. */
  building: BuildingRef | null;
  /** The county of the city in view (ISO 3166-2, e.g. KE-30), for the ward / county indicators. */
  county?: string | null;
  api?: UrbanApi;
  /** Footprints of the twin's building assets in a box (for drawing separation lines). Default: GET /v1/assets. */
  footprints?: (bbox: Bbox4) => Promise<Map<string, Geometry>>;
  now?: () => Date;
}

async function twinFootprints(bbox: Bbox4): Promise<Map<string, Geometry>> {
  const page = await twinApi.assetsInBbox([...bbox] as [number, number, number, number], 500);
  return new Map((page.features ?? []).map((f) => [f.wsp_id, f.geometry]));
}

type Run =
  | { state: "idle" }
  | { state: "loading" }
  | { state: "error"; problem: UrbanProblem }
  | { state: "ready"; analysis: "sun"; answer: SunAnswer }
  | { state: "ready"; analysis: "shadow"; answer: ShadowAnswer }
  | { state: "ready"; analysis: "sunlight"; answer: SunlightAnswer }
  | { state: "ready"; analysis: "separation"; answer: SeparationAnswer }
  | { state: "ready"; analysis: "setbacks"; answer: SetbacksAnswer }
  | { state: "ready"; analysis: "wards"; answer: WardsAnswer }
  | { state: "ready"; analysis: "privacy"; answer: PrivacyAnswer };

// ---- small pieces ------------------------------------------------------------------------------------------------
const BADGE: Record<string, string> = {
  verified: "border-emerald-400 bg-emerald-400/10 text-emerald-200",
  indicative: "border-amber-300 bg-amber-300/10 text-amber-200",
  not_verified: "border-dashed border-fuchsia-300 text-fuchsia-200",
  data_blocked: "border-double border-4 border-red-400 text-red-200",
  unavailable: "border-dotted border-slate-400 text-slate-300",
  unrecognised: "border-dashed border-red-400 text-red-200",
};

/** A quality, in words and with its own mark and outline — never by colour alone. An unknown quality is said to be one. */
export function QualityBadge({ quality, testId = "urban-quality" }: { quality: unknown; testId?: string }) {
  const q = qualityOf(quality);
  const meta = q ? QUALITY_META[q] : null;
  const text = meta ? (meta.value ? meta.label : `${meta.label} — ${q === "unavailable" ? "not zero" : "no value"}`) : `Unrecognised quality “${String(quality)}” — read as no value`;
  return (
    <span data-testid={testId} data-quality={q ?? "unrecognised"} title={meta?.meaning ?? "This client does not know this quality label; it is not read as any other."}
      className={`inline-flex items-center gap-1 rounded border px-1.5 py-px text-[11px] font-semibold ${BADGE[q ?? "unrecognised"]}`}>
      <span aria-hidden="true">{meta?.mark ?? "!"}</span>{text}
    </span>
  );
}

function fmt(v: unknown, digits = 1): string | null {
  const n = numberOrNull(v);
  return n === null ? null : n.toLocaleString("en-GB", { maximumFractionDigits: digits });
}

/** A generic, read-only rendering of what the API states (provenance, method, inputs): keys and values as given. */
function Tree({ value }: { value: unknown }): JSX.Element {
  if (value === null || value === undefined) return <span className="text-slate-500">not stated</span>;
  if (typeof value === "boolean") return <span>{value ? "yes" : "no"}</span>;
  if (typeof value === "number" || typeof value === "string") return <span className="break-words">{String(value)}</span>;
  if (Array.isArray(value)) {
    if (value.length === 0) return <span className="text-slate-500">none</span>;
    if (value.every((v) => v === null || typeof v !== "object")) return <span className="break-words">{value.map(String).join(", ")}</span>;
    return (
      <ol className="m-0 list-decimal pl-4">
        {value.slice(0, 10).map((v, i) => <li key={i}><Tree value={v} /></li>)}
        {value.length > 10 && <li className="list-none text-slate-500">… and {value.length - 10} more</li>}
      </ol>
    );
  }
  return (
    <dl className="m-0 grid grid-cols-[minmax(0,auto)_minmax(0,1fr)] gap-x-2 gap-y-0.5">
      {Object.entries(value as Record<string, unknown>).map(([k, v]) => (
        <div key={k} className="contents"><dt className="text-slate-400">{k.replace(/_/g, " ")}</dt><dd className="m-0 min-w-0"><Tree value={v} /></dd></div>
      ))}
    </dl>
  );
}

function Fold({ title, children, testId }: { title: string; children: ReactNode; testId?: string }) {
  return (
    <details className="rounded border border-wire-800 px-2 py-1" data-testid={testId}>
      <summary className={`cursor-pointer text-[11px] font-semibold text-slate-300 ${FOCUS}`}>{title}</summary>
      <div className="mt-1 text-[11px] leading-relaxed text-slate-300">{children}</div>
    </details>
  );
}

function Reasons({ reasons, testId = "urban-reasons" }: { reasons?: string[]; testId?: string }) {
  if (!reasons || reasons.length === 0) return null;
  return (
    <ul className="m-0 list-disc pl-4 text-[11px] leading-relaxed text-slate-300" data-testid={testId} aria-label="Why this quality">
      {reasons.map((r, i) => <li key={i}>{r}</li>)}
    </ul>
  );
}

function ByInput({ by }: { by?: Record<string, string> }) {
  const entries = Object.entries(by ?? {});
  if (entries.length === 0) return null;
  return (
    <ul className="m-0 flex list-none flex-wrap gap-x-2 gap-y-1 p-0 text-[11px] text-slate-400" data-testid="urban-by-input" aria-label="Quality by input">
      {entries.map(([k, q]) => <li key={k} data-input={k} className="flex items-center gap-1"><span>{k}:</span><QualityBadge quality={q} testId="urban-input-quality" /></li>)}
    </ul>
  );
}

/** The legal note of an answer — the API's own words when it gives them, the contract's standing wording otherwise. */
function LegalNote({ env }: { env: { legal_status?: string; legal_note?: string; measurement_kind?: string } }) {
  return (
    <p role="note" data-testid="urban-legal-note" className="m-0 rounded border border-amber-300/40 bg-amber-300/5 px-2 py-1 text-[11px] leading-relaxed text-amber-100">
      <strong>{(env.measurement_kind ?? "geometric").replace(/^./, (c) => c.toUpperCase())} measurement — {env.legal_status ?? "not a statutory/legal determination"}.</strong>
      {env.legal_note ? ` ${env.legal_note}` : ""}
    </p>
  );
}

/** Where an answer's inputs came from (`input_source`), as the API states it; synthetic inputs are said to be so. */
function InputSourceBlock({ src }: { src: InputSource | null | undefined }) {
  if (!src) {
    return <p className="m-0 text-[11px] text-slate-400" data-testid="urban-input-source" data-source="none">Input source: none — this answer reads no building input (solar ephemeris only).</p>;
  }
  const m6 = src.source === "m6_candidates";
  return (
    <div className="rounded border border-wire-800 px-2 py-1.5 text-[11px] leading-relaxed text-slate-300" data-testid="urban-input-source" data-source={String(src.source ?? "unknown")}>
      <div className="font-semibold text-slate-100">Input source: {m6 ? "M6 candidate footprints (M4 inventory candidates — not building identities)" : src.source === "twin" ? "twin database (registered building assets)" : String(src.source ?? "not stated")}</div>
      {sourceIsSynthetic(src) && (
        <p className="m-0 mt-1 rounded border border-dashed border-fuchsia-300 px-1.5 py-0.5 font-semibold text-fuchsia-200" data-testid="urban-source-synthetic">
          Development data — synthetic test fixture ({String(src.evidence_class ?? `identity scope ${String(src.identity_scope)}`)}). Never real-data evidence.
        </p>
      )}
      {typeof src.d4_note === "string" && <p className="m-0 mt-1 text-amber-200" data-testid="urban-source-d4">{src.d4_note}</p>}
      {m6 && (
        <dl className="m-0 mt-1 grid grid-cols-[minmax(0,auto)_minmax(0,1fr)] gap-x-2 gap-y-0.5">
          <dt className="text-slate-400">tileset manifest SHA-256</dt><dd className="m-0 break-all" data-testid="urban-source-manifest"><Tree value={src.tileset_manifest_sha256} /></dd>
          <dt className="text-slate-400">build report</dt><dd className="m-0 min-w-0" data-testid="urban-source-build-report"><Tree value={src.build_report} /></dd>
          <dt className="text-slate-400">M4 execution id</dt><dd className="m-0 break-all" data-testid="urban-source-execution"><Tree value={src.m4_execution_id} /></dd>
        </dl>
      )}
      <Fold title="Full provenance of this input source" testId="urban-source-full"><Tree value={src} /></Fold>
    </div>
  );
}

function inputOf(env: UrbanEnvelope, id: string): UrbanInput | undefined {
  return (env.inputs ?? []).find((i) => i.id === id);
}

/** A building of an answer: a candidate footprint is called one — never a building identity. */
function Ident({ id, candidate, input, what = "Twin building asset" }: { id: string; candidate: boolean; input?: UrbanInput; what?: string }) {
  const prov = input && typeof input.provenance === "object" && input.provenance !== null ? (input.provenance as Record<string, unknown>) : null;
  const marks: string[] = [];
  if (input?.synthetic === true) marks.push("synthetic / test-fixture input");
  if (!candidate && typeof input?.identity === "string") marks.push(`identity: ${input.identity.replace(/_/g, " ")}`);
  if (prov && typeof prov.origin_class === "string") marks.push(`origin: ${prov.origin_class}`);
  if (prov && prov.rests_on_simulation === true) marks.push("rests on simulation");
  return (
    <span className="min-w-0">
      {candidate
        ? <span data-testid="urban-candidate" data-id={id}><span className="font-semibold text-amber-200">Candidate footprint</span> <code className="break-all">{id}</code> <span className="text-amber-200">— not a building identity</span></span>
        : <span data-testid="urban-asset" data-id={id}><span className="font-semibold text-slate-100">{what}</span> <code className="break-all">{id}</code></span>}
      {marks.length > 0 && <span className="ml-1 text-fuchsia-200" data-testid="urban-input-marks">({marks.join(" · ")})</span>}
    </span>
  );
}

/** Everything an envelope says about itself, under the value: quality by input, reasons, method, limitations, inputs. */
function EnvelopeDetails({ env, compact = false }: { env: UrbanEnvelope; compact?: boolean }) {
  return (
    <div className="flex flex-col gap-1">
      <ByInput by={env.quality_by_input} />
      <Reasons reasons={env.quality_reasons} />
      {!compact && typeof env.terrain === "string" && <p className="m-0 text-[11px] text-slate-400" data-testid="urban-terrain">Terrain: {env.terrain}</p>}
      {!compact && (env.limitations?.length ?? 0) > 0 && (
        <Fold title={`Limitations (${env.limitations!.length})`} testId="urban-limitations"><ul className="m-0 list-disc pl-4">{env.limitations!.map((l, i) => <li key={i}>{l}</li>)}</ul></Fold>
      )}
      {!compact && env.method && Object.keys(env.method).length > 0 && <Fold title="Method" testId="urban-method"><Tree value={env.method} /></Fold>}
      {(env.inputs?.length ?? 0) > 0 && <Fold title={`Inputs and provenance (${env.inputs!.length})`} testId="urban-inputs"><Tree value={env.inputs} /></Fold>}
    </div>
  );
}

function Withheld({ children, testId }: { children: ReactNode; testId: string }) {
  return <span data-testid={testId} className="font-semibold text-red-200">{children}</span>;
}

/** A list shown a page at a time (a keyboard-reachable "show more"), with the total always stated. */
function Paged<T>({ items, render, label, testId }: { items: readonly T[]; render: (item: T, i: number) => ReactNode; label: string; testId: string }) {
  const [shown, setShown] = useState(PAGE);
  if (items.length === 0) return null;
  return (
    <div>
      <p className="m-0 mb-1 text-[11px] text-slate-400">{label}: {Math.min(shown, items.length)} of {items.length} shown</p>
      <ul className="m-0 flex list-none flex-col gap-1.5 p-0" data-testid={testId}>{items.slice(0, shown).map(render)}</ul>
      {shown < items.length && <button type="button" className={`${BTN} mt-1`} onClick={() => setShown((n) => n + PAGE)} data-testid={`${testId}-more`}>Show {Math.min(PAGE, items.length - shown)} more</button>}
    </div>
  );
}

const ITEM = "rounded border border-wire-800 bg-ink-950/60 px-2 py-1.5 text-[11px] leading-relaxed text-slate-300";

function SurfaceBlock({ s }: { s: SurfaceAnswer }) {
  const v = fmt(s.dsm_elevation_m, 2);
  return (
    <div className={ITEM} data-testid="urban-surface" data-quality={qualityOf(s.quality) ?? "unrecognised"}>
      <div className="flex flex-wrap items-center gap-2"><span className="font-semibold text-slate-100">DSM surface elevation at the point</span><QualityBadge quality={s.quality} /></div>
      <p className="m-0 mt-1">
        {v !== null ? <span data-testid="urban-surface-value">{v} m — the elevation of the surface (roofs, canopy or ground, whichever is on top). Not bare earth; not used as ground.</span>
          : <Withheld testId="urban-surface-withheld">No surface elevation — unavailable (never 0 m).</Withheld>}
      </p>
      <EnvelopeDetails env={s} compact />
    </div>
  );
}

// ---- results, one view per analysis --------------------------------------------------------------------------------
function SunTable({ sun }: { sun: SunAnswer["sun"] }) {
  const rows: [string, unknown, string][] = [["Azimuth (clockwise from north)", sun.azimuth_deg, "°"], ["Elevation", sun.elevation_deg, "°"],
    ["Apparent elevation (with refraction)", sun.apparent_elevation_deg, "°"], ["Zenith angle", sun.zenith_deg, "°"]];
  return (
    <dl className="m-0 grid grid-cols-[minmax(0,1fr)_auto] gap-x-3 gap-y-0.5 text-[11px]" data-testid="urban-sun-values">
      {rows.map(([k, v, u]) => <div key={k} className="contents"><dt className="text-slate-400">{k}</dt><dd className="m-0 tabular-nums text-slate-100">{fmt(v, 2) ?? "not stated"}{fmt(v, 2) !== null ? u : ""}</dd></div>)}
    </dl>
  );
}

function SunView({ a }: { a: SunAnswer }) {
  return (
    <>
      <p className="m-0 text-xs text-slate-200" data-testid="urban-sun-up">{a.sun_up ? "The sun is above the horizon" : "The sun is below the horizon"} at {a.at}.</p>
      {a.sun && <SunTable sun={a.sun} />}
      {a.surface && <SurfaceBlock s={a.surface} />}
    </>
  );
}

function Counts({ counts, label }: { counts?: Record<string, number>; label: string }) {
  if (!counts) return null;
  return (
    <p className="m-0 text-[11px] text-slate-300" data-testid="urban-counts">{label}: {URBAN_QUALITIES.map((q) => `${counts[q] ?? 0} ${QUALITY_META[q].label.toLowerCase()}`).join(" · ")}</p>
  );
}

function ShadowView({ a, candidates, drawn }: { a: ShadowAnswer; candidates: boolean; drawn: number }) {
  return (
    <>
      {a.sun && <SunTable sun={a.sun} />}
      <Counts counts={a.counts} label={`${a.features.length} building${a.features.length === 1 ? "" : "s"}`} />
      <p className="m-0 text-[11px] text-slate-300" data-testid="urban-shadow-drawn" data-drawn={drawn}>
        {drawn > 0 ? `${drawn} shadow outline${drawn === 1 ? "" : "s"} drawn on the map (dark fill, pale outline).` : "No shadow outline was returned: nothing is drawn on the map."}
      </p>
      {a.features.length === 0 && <p className="m-0 text-xs text-slate-300" data-testid="urban-empty">No building footprint in this area — no shadow is given (this is not “no shadow”).</p>}
      <Paged items={a.features} label="Per building" testId="urban-shadow-list" render={(f) => {
        const len = fmt(f.shadow_length_m, 1);
        return (
          <li key={f.id} className={ITEM} data-testid="urban-shadow-item" data-quality={qualityOf(f.quality) ?? "unrecognised"}>
            <div className="flex flex-wrap items-center gap-2"><Ident id={f.id} candidate={candidates || f.id_kind === "candidate_id"} input={inputOf(f, f.id)} /><QualityBadge quality={f.quality} /></div>
            <p className="m-0 mt-0.5">
              {len !== null ? <span data-testid="urban-shadow-length">Shadow length {len} m{fmt(f.shadow_azimuth_deg, 0) !== null ? `, towards ${fmt(f.shadow_azimuth_deg, 0)}°` : ""}.</span>
                : <Withheld testId="urban-shadow-withheld">No shadow value for this building.</Withheld>}
              {f.height_note ? ` ${f.height_note}` : ""}
            </p>
            <EnvelopeDetails env={f} compact />
          </li>
        );
      }} />
    </>
  );
}

function SunlightView({ a, candidates }: { a: SunlightAnswer; candidates: boolean }) {
  const withheld = a.value_withheld === true || numberOrNull(a.direct_sun_hours) === null;
  const b = a.direct_sun_hours_bounds;
  const could = a.obstruction_check?.could_obstruct ?? [];
  return (
    <>
      <p className="m-0 text-xs text-slate-200">
        Direct-sun hours on {a.date}:{" "}
        {withheld ? <Withheld testId="urban-sunlight-withheld">withheld — no value is given</Withheld>
          : <span className="font-semibold text-slate-100" data-testid="urban-sunlight-value">{fmt(a.direct_sun_hours, 2)} h</span>}
      </p>
      {withheld && b && fmt(b.min, 2) !== null && fmt(b.max, 2) !== null && (
        <p className="m-0 text-[11px] text-slate-300" data-testid="urban-sunlight-bounds">Bounds the API gives: between {fmt(b.min, 2)} h and {fmt(b.max, 2)} h. {b.basis}</p>
      )}
      <p className="m-0 text-[11px] text-slate-400" data-testid="urban-sunlight-context">
        Sun above the horizon: {fmt(a.sun_above_horizon_hours, 2) ?? "not stated"} h · buildings considered: {fmt(a.buildings_considered, 0) ?? "not stated"} · without a usable height: {fmt(a.buildings_without_usable_height, 0) ?? "not stated"}
      </p>
      {could.length > 0 && (
        <Fold title={`Footprints of unknown height that could block the sun (${a.obstruction_check?.could_obstruct_count ?? could.length})`} testId="urban-could-obstruct">
          <ul className="m-0 list-none p-0">{could.map((c) => <li key={c.id}><Ident id={c.id} candidate={candidates} input={inputOf(a, c.id)} /> — {c.samples} instant{c.samples === 1 ? "" : "s"}</li>)}</ul>
        </Fold>
      )}
      {a.surface && <SurfaceBlock s={a.surface} />}
    </>
  );
}

function SeparationView({ a, candidates, lines }: { a: SeparationAnswer; candidates: boolean; lines: string }) {
  return (
    <>
      <Counts counts={a.counts} label={`${a.pairs.length} pair${a.pairs.length === 1 ? "" : "s"} within ${fmt(a.max_distance_m, 1) ?? "the chosen"} m`} />
      {a.truncated && <p role="alert" className="m-0 text-[11px] font-semibold text-red-200" data-testid="urban-separation-truncated">The API states that its pair list is truncated (too many pairs): this is NOT the complete answer — narrow the area.</p>}
      <p className="m-0 text-[11px] text-slate-300" data-testid="urban-separation-lines">{lines}</p>
      {a.pairs.length === 0 && <p className="m-0 text-xs text-slate-300" data-testid="urban-empty">No pair of footprints closer than the chosen distance in this area.</p>}
      <Paged items={a.pairs} label="Per pair" testId="urban-pair-list" render={(p) => {
        const d = fmt(p.distance_m, 1);
        return (
          <li key={`${p.a}|${p.b}`} className={ITEM} data-testid="urban-pair-item" data-quality={qualityOf(p.quality) ?? "unrecognised"}>
            <div className="flex flex-wrap items-center gap-2">
              {d !== null ? <span className="font-semibold tabular-nums text-slate-100" data-testid="urban-pair-distance">{d} m</span> : <Withheld testId="urban-pair-withheld">No distance value</Withheld>}
              <QualityBadge quality={p.quality} />
              {p.touching_or_overlapping && <span className="text-amber-200">footprints touch or overlap</span>}
            </div>
            <div className="mt-0.5"><Ident id={p.a} candidate={candidates} input={inputOf(p, p.a)} /> ↔ <Ident id={p.b} candidate={candidates} input={inputOf(p, p.b)} /></div>
            <p className="m-0 text-slate-400">Reported to {fmt(p.resolution_m, 1) ?? "an unstated"} m; uncertainty {fmt(p.uncertainty_m, 2) !== null ? `≈ ${fmt(p.uncertainty_m, 2)} m` : "not assessed"}.</p>
            <EnvelopeDetails env={p} compact />
          </li>
        );
      }} />
      {a.nearest.length > 0 && (
        <Fold title={`Nearest neighbour of each footprint (${a.nearest.length})`} testId="urban-nearest">
          <Paged items={a.nearest} label="Per footprint" testId="urban-nearest-list" render={(n) => (
            <li key={n.id} className="flex flex-wrap items-center gap-1.5" data-testid="urban-nearest-item">
              <Ident id={n.id} candidate={candidates} /> → <Ident id={n.nearest_id} candidate={candidates} />: {fmt(n.distance_m, 1) !== null ? `${fmt(n.distance_m, 1)} m` : "no value"} <QualityBadge quality={n.quality} />
            </li>
          )} />
        </Fold>
      )}
    </>
  );
}

function SetbacksView({ a, candidates }: { a: SetbacksAnswer; candidates: boolean }) {
  return (
    <>
      <p className="m-0 text-[11px] text-slate-300" data-testid="urban-setbacks-parcels">Genuine, authorised parcels held in this area: {fmt(a.parcels, 0) ?? "not stated"}.</p>
      {a.distances.length === 0 && <p className="m-0 text-xs" data-testid="urban-setbacks-none"><Withheld testId="urban-setbacks-withheld">No building-to-parcel-boundary distance is given.</Withheld></p>}
      <Paged items={a.distances} label="Per building" testId="urban-setback-list" render={(d) => (
        <li key={`${d.building}|${d.parcel}`} className={ITEM} data-testid="urban-setback-item" data-quality={qualityOf(d.quality) ?? "unrecognised"}>
          <div className="flex flex-wrap items-center gap-2">
            {fmt(d.distance_to_parcel_boundary_m, 1) !== null ? <span className="font-semibold tabular-nums text-slate-100">{fmt(d.distance_to_parcel_boundary_m, 1)} m to the parcel boundary</span> : <Withheld testId="urban-setback-withheld">No distance value</Withheld>}
            <QualityBadge quality={d.quality} />
          </div>
          <div className="mt-0.5"><Ident id={d.building} candidate={candidates} input={inputOf(d, d.building)} /> in <Ident id={d.parcel} candidate={false} input={inputOf(d, d.parcel)} what="Parcel" /></div>
          <EnvelopeDetails env={d} compact />
        </li>
      )} />
    </>
  );
}

function WardUnitItem({ u }: { u: WardUnit }) {
  const ind = u.indicators;
  const cov = u.candidate_inventory_coverage;
  return (
    <li className={ITEM} data-testid="urban-ward-unit" data-code={u.code} data-quality={qualityOf(u.quality) ?? "unrecognised"}>
      <div className="flex flex-wrap items-center gap-2"><span className="font-semibold text-slate-100">{u.name}</span><span className="text-slate-400">{u.level} {u.code}</span><QualityBadge quality={u.quality} /></div>
      {ind ? (
        <dl className="m-0 mt-1 grid grid-cols-[minmax(0,1fr)_auto] gap-x-3 gap-y-0.5" data-testid="urban-ward-indicators">
          {([["Building assets held", ind.building_assets, 0, ""], ["… admitted real buildings", ind.admitted_real_buildings, 0, ""], ["… synthetic", ind.synthetic_buildings, 0, ""],
             ["… not admitted", ind.not_admitted_buildings, 0, ""], ["Footprint area", ind.footprint_area_m2, 0, " m²"], ["Unit area", ind.unit_area_m2, 0, " m²"]] as [string, unknown, number, string][]).map(([k, v, dg, unit]) => (
            <div key={k} className="contents"><dt className="text-slate-400">{k}</dt><dd className="m-0 tabular-nums text-slate-100">{fmt(v, dg) !== null ? `${fmt(v, dg)}${unit}` : "unavailable"}</dd></div>
          ))}
          <div className="contents"><dt className="text-slate-400">Built fraction</dt><dd className="m-0 tabular-nums text-slate-100">{numberOrNull(ind.built_fraction) !== null ? `${(ind.built_fraction! * 100).toFixed(2)} %` : "unavailable"}</dd></div>
        </dl>
      ) : (
        <p className="m-0 mt-1"><Withheld testId="urban-ward-unavailable">Indicators unavailable — unknown, not zero.</Withheld></p>
      )}
      {u.zero_status === "genuine_zero" && <p className="m-0 text-emerald-200" data-testid="urban-ward-genuine-zero">A genuine zero: the building inventory coverage of this unit is validated.</p>}
      {u.zero_status === "unknown_not_zero" && <p className="m-0 text-amber-200" data-testid="urban-ward-unknown">No building asset is held here and the coverage is not validated: unknown — not zero.</p>}
      {cov && (
        <div className="mt-1 rounded border border-wire-800 px-1.5 py-1" data-testid="urban-ward-candidates" data-quality={qualityOf(cov.quality) ?? "unrecognised"}>
          <div className="flex flex-wrap items-center gap-2"><span className="text-slate-200">M6 candidate inventory coverage (not a census; identities not admitted)</span><QualityBadge quality={cov.quality} /></div>
          <p className="m-0">{fmt(cov.m4_candidates, 0) !== null ? <span data-testid="urban-ward-candidates-value">{fmt(cov.m4_candidates, 0)} candidate footprints{fmt(cov.source_reported_heights, 0) !== null ? `, ${fmt(cov.source_reported_heights, 0)} with a source-reported height` : ""}</span>
            : <Withheld testId="urban-ward-candidates-unavailable">Candidate coverage unavailable — unknown, never zero.</Withheld>}</p>
          <Reasons reasons={cov.quality_reasons} testId="urban-ward-candidates-reasons" />
        </div>
      )}
      <EnvelopeDetails env={u} compact />
    </li>
  );
}

function WardsView({ a, onMore, loadingMore }: { a: WardsAnswer; onMore: () => void; loadingMore: boolean }) {
  return (
    <>
      <p className="m-0 text-[11px] text-slate-300" data-testid="urban-wards-level">
        {a.level ? `Level: ${a.level}.` : "No ward or county boundary is held: no indicator is given."}{a.scope_note ? ` ${a.scope_note}.` : ""}
      </p>
      {a.units.length === 0 && <p className="m-0 text-xs" data-testid="urban-wards-none"><Withheld testId="urban-wards-unavailable">Ward / county indicators: unavailable — not zero.</Withheld></p>}
      {a.units.length > 0 && <ul className="m-0 flex list-none flex-col gap-1.5 p-0" data-testid="urban-ward-list">{a.units.map((u) => <WardUnitItem key={u.code} u={u} />)}</ul>}
      {a.next_cursor && <button type="button" className={BTN} onClick={onMore} disabled={loadingMore} data-testid="urban-wards-more">{loadingMore ? "Loading…" : "Load more units"}</button>}
      {a.m6_candidate_inventory?.note && <p className="m-0 text-[11px] text-slate-400">{a.m6_candidate_inventory.note}</p>}
    </>
  );
}

function PrivacyView({ a }: { a: PrivacyAnswer }) {
  const candidate = a.id_kind === "candidate_id" || (!a.wsp_id && !!a.candidate_id);
  const id = candidate ? a.candidate_id ?? "" : a.wsp_id ?? "";
  return (
    <>
      <p className="m-0 text-xs"><Ident id={id} candidate={candidate} what="Building identity" /></p>
      <p className="m-0 text-xs text-slate-200" data-testid="urban-privacy-status" data-status={a.status}>
        Evidence gate: {a.status === "data_blocked" ? <Withheld testId="urban-privacy-blocked">data blocked — no overlooking value</Withheld> : a.status.replace(/_/g, " ")}.
        {" "}Overlooking: <span data-testid="urban-privacy-overlooking">no value is computed</span>.
      </p>
      <ul className="m-0 list-none p-0 text-[11px] text-slate-300" data-testid="urban-privacy-evidence" aria-label="Evidence held">
        {Object.entries(a.evidence ?? {}).map(([k, v]) => <li key={k}>{k.replace(/_/g, " ")}: {v ? "field / BIM evidence present" : "missing"}</li>)}
      </ul>
    </>
  );
}

/** The frame every result is shown in: its overall quality, why, the legal note, where its inputs came from. */
function ResultFrame({ title, env, source, children }: { title: string; env: UrbanEnvelope; source: InputSource | null | undefined; children: ReactNode }) {
  const q = qualityOf(env.quality);
  return (
    <section className="flex flex-col gap-1.5" data-testid="urban-result" data-quality={q ?? "unrecognised"} aria-label={`${title}: result`}>
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="m-0 text-xs font-semibold text-slate-100">{title}</h3>
        <QualityBadge quality={env.quality} testId="urban-result-quality" />
      </div>
      {(env.value_withheld === true || (q !== null && !QUALITY_META[q].value)) && (
        <p className="m-0 text-[11px] font-semibold text-red-200" data-testid="urban-value-withheld">No overall value is given for this result (it is not zero) — see the reasons.</p>
      )}
      <LegalNote env={env} />
      {children}
      <EnvelopeDetails env={env} />
      <InputSourceBlock src={source} />
      {env.contract && <p className="m-0 text-[10px] text-slate-500">Contract {env.contract}</p>}
    </section>
  );
}

function ProblemNote({ p, onRetry }: { p: UrbanProblem; onRetry?: () => void }) {
  return (
    <div role="alert" className="rounded border border-red-400/60 bg-red-400/5 px-2 py-1.5 text-xs text-red-100" data-testid="urban-error" data-kind={p.kind}>
      <div className="font-semibold">{p.title}</div>
      <p className="m-0 mt-0.5 leading-relaxed">{p.message}</p>
      {p.kind === "too_large" && (p.maxKm2 !== null || p.maxBuildings !== null) && (
        <p className="m-0 mt-0.5" data-testid="urban-error-limit">{p.maxKm2 !== null ? `The largest area the twin analyses is ${p.maxKm2} km².` : `The most footprints one analysis covers is ${p.maxBuildings}.`}</p>
      )}
      {p.detail && <p className="m-0 mt-0.5 text-[11px] text-red-200/80" data-testid="urban-error-detail">The twin said: {p.detail}</p>}
      {p.requestId && <p className="m-0 text-[10px] text-red-200/60">Request {p.requestId}</p>}
      {p.retry && onRetry && <button type="button" className={`${BTN} mt-1`} onClick={onRetry} data-testid="urban-retry">Try again</button>}
    </div>
  );
}

const STATUS_LABEL: Record<string, string> = { ...Object.fromEntries(URBAN_ANALYSES.map((a) => [a.id, a.label])), surface: "DSM surface elevation" };

function StatusBlock({ status, onRetry }: { status: { state: "loading" } | { state: "error"; problem: UrbanProblem } | { state: "ready"; data: UrbanStatus }; onRetry: () => void }) {
  if (status.state === "loading") return <p className="m-0 text-[11px] text-slate-400" data-testid="urban-status-loading">Asking the twin what each analysis can deliver…</p>;
  if (status.state === "error") return <div data-testid="urban-status-error"><ProblemNote p={status.problem} onRetry={onRetry} /></div>;
  const s = status.data;
  return (
    <div className="flex flex-col gap-1.5" data-testid="urban-status" data-source={String(s.input_source?.source ?? "")}>
      <ul className="m-0 flex list-none flex-col gap-1 p-0">
        {Object.entries(s.analyses ?? {}).map(([id, a]) => (
          <li key={id} className="text-[11px] leading-relaxed text-slate-300" data-testid="urban-status-item" data-analysis={id} data-quality={qualityOf(a.best_possible_quality) ?? "unrecognised"}>
            <span className="font-semibold text-slate-100">{STATUS_LABEL[id] ?? id}</span>: at best <QualityBadge quality={a.best_possible_quality} testId="urban-status-quality" />
            {a.reason ? <span data-testid="urban-status-reason"> — {a.reason}</span> : null}{a.note ? <span className="text-slate-400"> ({a.note})</span> : null}
          </li>
        ))}
      </ul>
      {s.gates?.status && <p className="m-0 text-[11px] text-slate-400">Gates: height σ ≤ {fmt(s.gates.height_sigma_max_m, 2) ?? "?"} m, positional RMSE ≤ {fmt(s.gates.positional_rmse_max_m, 2) ?? "?"} m — {s.gates.status}.</p>}
      {s.lod_note && <p className="m-0 text-[11px] text-slate-400">{s.lod}: {s.lod_note}.</p>}
      <Fold title="What this source holds (inputs)" testId="urban-status-inputs"><Tree value={s.inputs} /></Fold>
      <InputSourceBlock src={s.input_source} />
    </div>
  );
}

// ---- the panel -----------------------------------------------------------------------------------------------------
export function UrbanAnalysisPanel({ onClose, getMap, view, building, county = null, api = urbanApi, footprints = twinFootprints, now = () => new Date() }: UrbanAnalysisPanelProps) {
  const uid = useId();
  const [source, setSource] = useState<UrbanSource>("twin");
  const [analysis, setAnalysis] = useState<UrbanAnalysis>("shadow");
  const [status, setStatus] = useState<{ state: "loading" } | { state: "error"; problem: UrbanProblem } | { state: "ready"; data: UrbanStatus }>({ state: "loading" });
  const [statusTry, setStatusTry] = useState(0);
  const today = useRef(now().toISOString().slice(0, 10)).current;
  const [at, setAt] = useState(`${today}T10:00`);
  const [date, setDate] = useState(today);
  const [areaMode, setAreaMode] = useState<"box" | "view">("box");
  const [side, setSide] = useState(500);
  const [lon, setLon] = useState("");
  const [lat, setLat] = useState("");
  const [picking, setPicking] = useState(false);
  const [maxDistance, setMaxDistance] = useState("20");
  const [stepMin, setStepMin] = useState(10);
  const [withSurface, setWithSurface] = useState(false);
  const [wardScope, setWardScope] = useState<"all" | "county">("all");
  const [ref, setRef] = useState("");
  const refTouched = useRef(false);
  const [run, setRun] = useState<Run>({ state: "idle" });
  const [invalid, setInvalid] = useState<string | null>(null);
  const [lines, setLines] = useState("");
  const [moreLoading, setMoreLoading] = useState(false);
  const [limitKm2, setLimitKm2] = useState<number | null>(null);
  const [live, setLive] = useState("");
  const [overlay, setOverlay] = useState<UrbanOverlayData>(NO_URBAN_OVERLAY);
  const seq = useRef(0);
  const abort = useRef<AbortController | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const map = useCallback(() => (getMap() ?? null) as UrbanMap | null, [getMap]);

  const meta = URBAN_ANALYSES.find((a) => a.id === analysis)!;
  const area: { bbox: Bbox4; km2: number } | null = !view ? null : areaMode === "view" ? { bbox: view.bbox, km2: view.km2 } : (() => { const b = boxAround(view.center, side); return { bbox: b, km2: bboxKm2(b) }; })();
  const limit = limitKm2 ?? DEFAULT_MAX_BBOX_KM2;
  const tooLarge = meta.needs === "area" && area !== null && area.km2 > limit;

  useEffect(() => { heading.current?.focus(); }, []);

  // ---- what each analysis can deliver for the chosen source ------------------------------------------------------
  useEffect(() => {
    const ctrl = new AbortController();
    setStatus({ state: "loading" });
    api.status(source, ctrl.signal).then((data) => { if (!ctrl.signal.aborted) setStatus({ state: "ready", data }); })
      .catch((err) => { if (!ctrl.signal.aborted && (err as { name?: string } | null)?.name !== "AbortError") setStatus({ state: "error", problem: describeUrbanError(err) }); });
    return () => ctrl.abort();
  }, [api, source, statusTry]);

  // ---- a new analysis or source: the old result and what it drew are gone ------------------------------------------
  const reset = useCallback(() => {
    seq.current++;
    abort.current?.abort();
    setRun({ state: "idle" });
    setInvalid(null);
    setLines("");
    setLive("");
    setOverlay((o) => ({ ...NO_URBAN_OVERLAY, area: o.area }));
  }, []);
  const chooseSource = (s: UrbanSource) => { if (s !== source) { setSource(s); refTouched.current = false; setRef(""); reset(); } };
  const chooseAnalysis = (a: UrbanAnalysis) => { if (a !== analysis) { setAnalysis(a); setPicking(false); reset(); } };

  // the selected building fills the reference field — only a reference of the kind the source takes
  const selectedRef = building ? (building.kind === "wsp" ? building.wspId : building.candidateId) : null;
  const selectedFits = !!building && (source === "twin" ? building.kind === "wsp" : building.kind === "candidate");
  useEffect(() => { if (!refTouched.current) setRef(selectedFits && selectedRef ? selectedRef : ""); }, [selectedFits, selectedRef]);

  // ---- the map: the analysed area and point, the shadows and the separation lines --------------------------------
  const point: [number, number] | null = (() => {
    const x = Number(lon), y = Number(lat);
    return lon.trim() !== "" && lat.trim() !== "" && Number.isFinite(x) && Number.isFinite(y) && Math.abs(x) <= 180 && Math.abs(y) <= 90 ? [x, y] : null;
  })();
  const pendingArea = meta.needs === "area" && area ? area.bbox : null;
  const areaKey = pendingArea ? pendingArea.map((v) => v.toFixed(6)).join(",") : "";
  const pointKey = meta.needs === "point" && point ? point.join(",") : "";
  useEffect(() => {
    setOverlay((o) => ({ ...o, area: run.state === "ready" && "bbox" in run.answer && Array.isArray(run.answer.bbox) && run.answer.bbox.length === 4 ? (run.answer.bbox as unknown as Bbox4) : pendingArea,
                         point: meta.needs === "point" ? point : null }));
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the keys stand for the box and the point
  }, [areaKey, pointKey, run, meta.needs]);
  const overlayRef = useRef(overlay);
  overlayRef.current = overlay;
  useEffect(() => {
    const m = map();
    if (!m) return;
    drawUrban(m, overlay);
    return keepUrbanOverlay(m, () => overlayRef.current);
  }, [overlay, map]);
  useEffect(() => () => { abort.current?.abort(); const m = map(); if (m) eraseUrban(m); }, [map]);

  // a point picked on the map (the same point can be typed, or taken from the map centre: nothing is pointer-only)
  useEffect(() => {
    const m = map();
    if (!m || !picking) return;
    const onClick = (e: { lngLat: { lng: number; lat: number } }) => { setLon(e.lngLat.lng.toFixed(6)); setLat(e.lngLat.lat.toFixed(6)); setPicking(false); setLive("Point taken from the map."); };
    m.on("click", onClick);
    const canvas = m.getCanvas?.();
    if (canvas) canvas.style.cursor = "crosshair";
    return () => { m.off("click", onClick); if (canvas) canvas.style.cursor = ""; };
  }, [picking, map]);

  // ---- run -----------------------------------------------------------------------------------------------------------
  const execute = async () => {
    const instant = eatInstant(at);
    const needPoint = meta.needs === "point";
    if (needPoint && !point) { setInvalid("Give the point: a longitude between −180 and 180 and a latitude between −90 and 90 (or take the map centre)."); return; }
    if (meta.needs === "area" && !area) { setInvalid("The map has not reported its view yet: wait for the map, then run the analysis."); return; }
    if ((analysis === "sun" || analysis === "shadow") && !instant) { setInvalid("Give the instant as a date and a time."); return; }
    if (analysis === "sunlight" && !/^\d{4}-\d{2}-\d{2}$/.test(date)) { setInvalid("Give the day as a date."); return; }
    const dist = Number(maxDistance);
    if (analysis === "separation" && !(Number.isFinite(dist) && dist > 0 && dist <= 50)) { setInvalid("The largest distance is a number above 0 and at most 50 m."); return; }
    if (analysis === "privacy" && ref.trim() === "") { setInvalid(source === "twin" ? "Give the building's permanent identifier (wsp:building:…)." : "Give the candidate id of the footprint."); return; }
    setInvalid(null);
    const id = ++seq.current;
    abort.current?.abort();
    const ctrl = new AbortController();
    abort.current = ctrl;
    setRun({ state: "loading" });
    setLines("");
    setOverlay((o) => ({ ...o, shadows: null, separation: null }));
    setLive(`Running ${meta.label.toLowerCase()}…`);
    const mine = () => seq.current === id && !ctrl.signal.aborted;
    const done = (r: Run & { state: "ready" }) => {
      if (!mine()) return;
      setRun(r);
      const q = qualityOf(r.answer.quality);
      setLive(`${meta.label}: ${q ? QUALITY_META[q].label : "unrecognised quality"}${r.answer.value_withheld ? " — no value is given" : ""}.`);
    };
    try {
      if (analysis === "sun") done({ state: "ready", analysis, answer: await api.sun({ lon: point![0], lat: point![1], at: instant!, surface: withSurface }, ctrl.signal) });
      else if (analysis === "shadow") {
        const answer = await api.shadow({ bbox: area!.bbox, at: instant!, source }, ctrl.signal);
        if (!mine()) return;
        setOverlay((o) => ({ ...o, shadows: shadowCollection(answer) }));
        done({ state: "ready", analysis, answer });
      } else if (analysis === "sunlight") done({ state: "ready", analysis, answer: await api.sunlight({ lon: point![0], lat: point![1], date, stepMin, source }, ctrl.signal) });
      else if (analysis === "separation") {
        const answer = await api.separation({ bbox: area!.bbox, maxDistanceM: dist, source }, ctrl.signal);
        if (!mine()) return;
        done({ state: "ready", analysis, answer });
        if (answer.pairs.length === 0) setLines("No pair: no line is drawn on the map.");
        else if (source !== "twin") setLines("Lines are not drawn for candidate footprints: the twin's answer gives distances, not line geometry, and candidate footprints are not served as geometry to this client.");
        else {
          setLines("Reading the footprints to draw the lines…");
          try {
            const fp = await footprints(area!.bbox);
            if (!mine()) return;
            const { collection, drawn, missing } = separationCollection(answer.pairs, fp);
            setOverlay((o) => ({ ...o, separation: collection }));
            setLines(`${drawn} of ${answer.pairs.length} pair line${answer.pairs.length === 1 ? "" : "s"} drawn on the map (dashed amber), joining the nearest points of the two footprints as the twin's asset registry returns them — a drawing aid; every distance shown is the twin's.${missing > 0 ? ` ${missing} not drawn (footprint not available here, or the outlines touch).` : ""}`);
          } catch {
            if (mine()) setLines("The footprints could not be read: no line is drawn on the map. The distances below are unaffected.");
          }
        }
      } else if (analysis === "setbacks") done({ state: "ready", analysis, answer: await api.setbacks({ bbox: area!.bbox, source }, ctrl.signal) });
      else if (analysis === "wards") done({ state: "ready", analysis, answer: await api.wards({ county: wardScope === "county" ? county : null, limit: 50, source }, ctrl.signal) });
      else done({ state: "ready", analysis, answer: await api.privacy({ source, ref: ref.trim() }, ctrl.signal) });
    } catch (err) {
      if ((err as { name?: string } | null)?.name === "AbortError" || !mine()) return;
      const problem = describeUrbanError(err);
      if (problem.maxKm2 !== null) setLimitKm2(problem.maxKm2);
      setRun({ state: "error", problem });
      setLive(`${problem.title}. ${problem.message}`);
    }
  };

  const moreWards = async () => {
    if (run.state !== "ready" || run.analysis !== "wards" || !run.answer.next_cursor) return;
    const id = seq.current;
    const first = run.answer;
    setMoreLoading(true);
    try {
      const next = await api.wards({ county: wardScope === "county" ? county : null, limit: 50, cursor: first.next_cursor, source });
      if (seq.current === id) setRun({ state: "ready", analysis: "wards", answer: { ...first, units: [...first.units, ...next.units], next_cursor: next.next_cursor } });
    } catch (err) {
      if (seq.current === id) setLive(`More units could not be loaded: ${describeUrbanError(err).title}.`);
    } finally { setMoreLoading(false); }
  };

  const candidates = run.state === "ready" && "input_source" in run.answer ? run.answer.input_source?.source === "m6_candidates" : source === "m6_candidates";
  const drawnShadows = overlay.shadows?.features.length ?? 0;
  const id = (s: string) => `${uid}-${s}`;

  return (
    <section className="pointer-events-auto flex max-h-[72svh] w-[min(27rem,calc(100vw-1.5rem))] flex-col overflow-hidden rounded-lg border border-wire-600 bg-ink-900/95 text-sm text-slate-200 shadow-xl shadow-black/50"
      aria-labelledby={id("title")} data-testid="urban-panel" data-source={source} data-analysis={analysis} data-state={run.state}
      onKeyDown={(e) => { if (e.key === "Escape") { e.stopPropagation(); onClose(); } }}>
      <div className="flex items-center justify-between gap-2 border-b border-wire-800 px-2.5 py-2">
        <h2 id={id("title")} ref={heading} tabIndex={-1} className="m-0 text-xs font-semibold uppercase tracking-[0.18em] text-slate-300 focus:outline-none">Urban analysis</h2>
        <button type="button" onClick={onClose} className={BTN} data-testid="urban-panel-close" aria-label="Close urban analysis">Close</button>
      </div>
      <div className="flex min-h-0 flex-1 flex-col gap-2.5 overflow-y-auto px-2.5 py-2">
        <p role="note" className="m-0 rounded border border-amber-300/40 bg-amber-300/5 px-2 py-1 text-[11px] font-semibold text-amber-100" data-testid="urban-legal-standing">{URBAN_LEGAL_SHORT}</p>

        <fieldset className="m-0 rounded border border-wire-800 px-2 py-1.5">
          <legend className="px-1 text-[11px] font-semibold text-slate-300">Input source</legend>
          {URBAN_SOURCES.map((s) => (
            <label key={s.id} className="flex cursor-pointer items-start gap-1.5 py-0.5 text-xs">
              <input type="radio" name={id("source")} value={s.id} checked={source === s.id} onChange={() => chooseSource(s.id)} data-testid={`urban-source-${s.id}`} className="mt-0.5" />
              <span><span className="font-semibold text-slate-100">{s.label}</span> <span className="text-[11px] text-slate-400">— {s.note}</span></span>
            </label>
          ))}
        </fieldset>

        <section aria-labelledby={id("can")} className="flex flex-col gap-1">
          <h3 id={id("can")} className="m-0 text-[11px] font-semibold text-slate-300">What each analysis can deliver from this source</h3>
          <StatusBlock status={status} onRetry={() => setStatusTry((n) => n + 1)} />
        </section>

        <form className="flex flex-col gap-2" onSubmit={(e) => { e.preventDefault(); void execute(); }} noValidate>
          <label className="flex flex-col gap-0.5 text-[11px] text-slate-300" htmlFor={id("analysis")}>Analysis
            <select id={id("analysis")} value={analysis} onChange={(e) => chooseAnalysis(e.target.value as UrbanAnalysis)} data-testid="urban-analysis" className={FIELD}>
              {URBAN_ANALYSES.map((a) => <option key={a.id} value={a.id}>{a.label}</option>)}
            </select>
          </label>
          <p className="m-0 text-[11px] text-slate-400" data-testid="urban-about">{meta.about}{analysis === "sun" ? " It reads no building input: the input source does not apply." : ""}</p>

          {meta.needs === "area" && (
            <fieldset className="m-0 rounded border border-wire-800 px-2 py-1.5">
              <legend className="px-1 text-[11px] font-semibold text-slate-300">Area</legend>
              <label className="flex items-center gap-1.5 py-0.5 text-xs">
                <input type="radio" name={id("area")} checked={areaMode === "box"} onChange={() => setAreaMode("box")} data-testid="urban-area-box" />
                <span>A box around the map centre, side</span>
                <select value={side} onChange={(e) => { setSide(Number(e.target.value)); setAreaMode("box"); }} aria-label="Side of the box" data-testid="urban-area-side" className={FIELD}>
                  {BOX_SIDES.map((s) => <option key={s} value={s}>{s} m</option>)}
                </select>
              </label>
              <label className="flex items-center gap-1.5 py-0.5 text-xs">
                <input type="radio" name={id("area")} checked={areaMode === "view"} onChange={() => setAreaMode("view")} data-testid="urban-area-view" />
                <span>The whole map view</span>
              </label>
              <p className="m-0 mt-0.5 text-[11px] text-slate-400" data-testid="urban-area-note" data-km2={area ? area.km2.toFixed(4) : ""}>
                {area ? `${area.km2.toFixed(2)} km² (outlined on the map). The twin analyses at most ${limit} km²${limitKm2 === null ? " unless this server says otherwise" : ""}.` : "Waiting for the map to report its view…"}
              </p>
              {tooLarge && (
                <p className="m-0 mt-0.5 text-[11px] font-semibold text-amber-200" data-testid="urban-area-too-large">
                  This area is larger than that: the twin will refuse it rather than analyse part of it. Zoom in, or use a box around the map centre.
                </p>
              )}
            </fieldset>
          )}

          {meta.needs === "point" && (
            <fieldset className="m-0 rounded border border-wire-800 px-2 py-1.5">
              <legend className="px-1 text-[11px] font-semibold text-slate-300">Point (WGS 84)</legend>
              <div className="flex flex-wrap items-end gap-2">
                <label className="flex flex-col gap-0.5 text-[11px] text-slate-300" htmlFor={id("lon")}>Longitude
                  <input id={id("lon")} inputMode="decimal" value={lon} onChange={(e) => setLon(e.target.value)} data-testid="urban-lon" className={`${FIELD} w-28`} autoComplete="off" />
                </label>
                <label className="flex flex-col gap-0.5 text-[11px] text-slate-300" htmlFor={id("lat")}>Latitude
                  <input id={id("lat")} inputMode="decimal" value={lat} onChange={(e) => setLat(e.target.value)} data-testid="urban-lat" className={`${FIELD} w-28`} autoComplete="off" />
                </label>
              </div>
              <div className="mt-1 flex flex-wrap gap-1.5">
                <button type="button" className={BTN} disabled={!view} data-testid="urban-point-centre"
                  onClick={() => { if (view) { setLon(view.center[0].toFixed(6)); setLat(view.center[1].toFixed(6)); setLive("Point set to the map centre."); } }}>Use the map centre</button>
                <button type="button" className={BTN} aria-pressed={picking} onClick={() => setPicking((p) => !p)} data-testid="urban-point-pick">{picking ? "Cancel picking" : "Pick on the map"}</button>
              </div>
              {picking && <p className="m-0 mt-0.5 text-[11px] text-slate-400">Click the point on the map.</p>}
            </fieldset>
          )}

          {(analysis === "sun" || analysis === "shadow") && (
            <label className="flex flex-col gap-0.5 text-[11px] text-slate-300" htmlFor={id("at")}>Instant (East Africa Time, UTC+03:00)
              <input id={id("at")} type="datetime-local" value={at} onChange={(e) => setAt(e.target.value)} data-testid="urban-at" className={FIELD} />
            </label>
          )}
          {analysis === "sun" && (
            <label className="flex items-center gap-1.5 text-xs">
              <input type="checkbox" checked={withSurface} onChange={(e) => setWithSurface(e.target.checked)} data-testid="urban-sun-surface" />
              <span>Also give the DSM surface elevation at the point</span>
            </label>
          )}
          {analysis === "sunlight" && (
            <div className="flex flex-wrap items-end gap-2">
              <label className="flex flex-col gap-0.5 text-[11px] text-slate-300" htmlFor={id("date")}>Day
                <input id={id("date")} type="date" value={date} onChange={(e) => setDate(e.target.value)} data-testid="urban-date" className={FIELD} />
              </label>
              <label className="flex flex-col gap-0.5 text-[11px] text-slate-300" htmlFor={id("step")}>Sampling step
                <select id={id("step")} value={stepMin} onChange={(e) => setStepMin(Number(e.target.value))} data-testid="urban-step" className={FIELD}>
                  {[5, 10, 15, 30, 60].map((s) => <option key={s} value={s}>{s} min</option>)}
                </select>
              </label>
            </div>
          )}
          {analysis === "separation" && (
            <label className="flex flex-col gap-0.5 text-[11px] text-slate-300" htmlFor={id("dist")}>Report pairs closer than (m, at most 50)
              <input id={id("dist")} inputMode="decimal" value={maxDistance} onChange={(e) => setMaxDistance(e.target.value)} data-testid="urban-max-distance" className={`${FIELD} w-24`} autoComplete="off" />
            </label>
          )}
          {analysis === "wards" && (
            <label className="flex flex-col gap-0.5 text-[11px] text-slate-300" htmlFor={id("scope")}>Scope
              <select id={id("scope")} value={wardScope} onChange={(e) => setWardScope(e.target.value as "all" | "county")} data-testid="urban-ward-scope" className={FIELD}>
                <option value="all">Every unit this twin holds</option>
                {county && <option value="county">The county in view ({county})</option>}
              </select>
            </label>
          )}
          {analysis === "privacy" && (
            <div className="flex flex-col gap-1">
              <label className="flex flex-col gap-0.5 text-[11px] text-slate-300" htmlFor={id("ref")}>
                {source === "twin" ? "Building — permanent identifier (wsp_id)" : "Candidate footprint — candidate id (not a building identity)"}
                <input id={id("ref")} value={ref} onChange={(e) => { refTouched.current = true; setRef(e.target.value); }} data-testid="urban-ref" className={FIELD} autoComplete="off" spellCheck={false} />
              </label>
              <div className="flex flex-wrap items-center gap-1.5">
                <button type="button" className={BTN} disabled={!selectedFits} data-testid="urban-ref-selected"
                  onClick={() => { if (selectedFits && selectedRef) { refTouched.current = false; setRef(selectedRef); } }}>Use the selected building</button>
                <span className="text-[11px] text-slate-400" data-testid="urban-ref-note">
                  {!building ? "No building is selected on the map."
                    : selectedFits ? (building.kind === "candidate" ? "The selected building is a candidate footprint — not a building identity." : "The selected building has a permanent identity.")
                    : building.kind === "candidate" ? "The selected building is a candidate footprint: it has no building identity. Choose the M6 candidate source to ask about it as a candidate."
                    : "The selected building has a permanent identity: choose the twin database to ask about it."}
                </span>
              </div>
            </div>
          )}

          {invalid && <p role="alert" className="m-0 text-[11px] font-semibold text-red-200" data-testid="urban-invalid">{invalid}</p>}
          <div className="flex items-center gap-2">
            <button type="submit" disabled={run.state === "loading"} data-testid="urban-run"
              className={`rounded bg-signal-cyan/90 px-3 py-1 text-xs font-semibold text-ink-950 disabled:cursor-not-allowed disabled:opacity-50 ${FOCUS}`}>
              {run.state === "loading" ? "Running…" : `Run ${meta.label.toLowerCase()}`}
            </button>
            {run.state !== "idle" && run.state !== "loading" && <button type="button" className={BTN} onClick={reset} data-testid="urban-clear">Clear the result</button>}
          </div>
        </form>

        <p role="status" aria-live="polite" className="sr-only" data-testid="urban-live">{live}</p>
        {run.state === "idle" && <p className="m-0 text-[11px] text-slate-400" data-testid="urban-idle">No analysis has been run. Nothing is drawn on the map.</p>}
        {run.state === "loading" && <p className="m-0 text-xs text-slate-300" data-testid="urban-loading">Running {meta.label.toLowerCase()}…</p>}
        {run.state === "error" && <ProblemNote p={run.problem} onRetry={() => void execute()} />}
        {run.state === "ready" && (
          <ResultFrame title={URBAN_ANALYSES.find((a) => a.id === run.analysis)!.label} env={run.answer} source={"input_source" in run.answer ? run.answer.input_source : null}>
            {run.analysis === "sun" && <SunView a={run.answer} />}
            {run.analysis === "shadow" && <ShadowView a={run.answer} candidates={candidates} drawn={drawnShadows} />}
            {run.analysis === "sunlight" && <SunlightView a={run.answer} candidates={candidates} />}
            {run.analysis === "separation" && <SeparationView a={run.answer} candidates={candidates} lines={lines} />}
            {run.analysis === "setbacks" && <SetbacksView a={run.answer} candidates={candidates} />}
            {run.analysis === "wards" && <WardsView a={run.answer} onMore={() => void moreWards()} loadingMore={moreLoading} />}
            {run.analysis === "privacy" && <PrivacyView a={run.answer} />}
          </ResultFrame>
        )}
      </div>
    </section>
  );
}

/**
 * The one mount point of the panel in the workspace: a button that opens it, and the panel. Closing it (the button,
 * Close, or Escape) removes what it drew and returns the focus to the button.
 */
export function UrbanAnalysis(props: Omit<UrbanAnalysisPanelProps, "onClose">) {
  const [open, setOpen] = useState(false);
  const opener = useRef<HTMLButtonElement>(null);
  const close = useCallback(() => { setOpen(false); window.setTimeout(() => opener.current?.focus(), 0); }, []);
  return (
    <>
      <button ref={opener} type="button" onClick={() => setOpen((o) => !o)} aria-expanded={open} data-testid="urban-panel-open"
        title="Sun, shadow, separation, parcel-boundary and ward measurements (geometric — not legal determinations)"
        className={`pointer-events-auto rounded border bg-ink-950/90 px-2 py-1 text-[11px] hover:border-signal-cyan ${FOCUS} ${open ? "border-signal-cyan text-signal-cyan" : "border-wire-600 text-slate-200"}`}>
        Urban analysis
      </button>
      {open && <UrbanAnalysisPanel {...props} onClose={close} />}
    </>
  );
}
