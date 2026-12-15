/**
 * M10 critical infrastructure in the workspace's panels: the coverage of every family in every county, said in words
 * (a missing layer is never "no infrastructure"); the export of the public records in view; the reviewer quality
 * report; and the panel of a selected public record — its family and type, source, version, date, licence, what is
 * missing, positional accuracy, and SYNTHETIC where it is synthetic. Nothing here ever holds a class C4 record: the
 * state it is given is built from admitted records only (lib/workspace/infrastructure.ts).
 */
import { useState } from "react";
import { BRIDGE_KIND_COLOUR, KNOWN_FAMILIES, NOT_VERIFIED, type InfraCoverage, type InfraFeature } from "../../lib/workspace/infrastructure";
import type { InfraDetail, InfraExportState, InfraQualityState } from "./useInfrastructure";

const CATEGORY_TONE: Record<string, string> = {
  acquired: "text-sky-300", processing: "text-sky-300", awaiting_qc: "text-sky-300", outdated: "text-signal-amber", requested: "text-slate-300",
  not_acquired: "text-slate-300", unavailable: "text-slate-300", restricted: "text-signal-amber", outside_coverage: "text-slate-400",
  invalid: "text-red-300", unknown: "text-signal-amber",
};

export function InfrastructurePanel({ coverage, county, exportState, onExport, quality, onQuality }: {
  coverage: InfraCoverage; county: string; exportState: InfraExportState; onExport: (() => void) | null;
  quality: InfraQualityState; onQuality: () => void;
}) {
  const [all, setAll] = useState(false);
  return (
    <div className="mt-1 flex flex-col gap-1.5 rounded-md border border-wire-800 px-2 py-1.5 text-[11px] leading-snug text-slate-400" data-testid="infra-panel">
      <p className="m-0 text-slate-300" data-testid="infra-statement">
        {coverage.state === "ready" && coverage.statement ? coverage.statement
          : "Infrastructure coverage states. A family without data is not ‘no infrastructure’ — nothing is known."}
      </p>
      {coverage.state === "loading" && <p className="m-0" data-testid="infra-coverage-loading">Asking the twin for its infrastructure coverage…</p>}
      {coverage.state === "error" && (
        <p className="m-0 text-slate-200" data-testid="infra-coverage-error">
          Infrastructure coverage could not be read ({coverage.message}). Nothing is known — this is not ‘no infrastructure’.
        </p>
      )}
      {coverage.state === "ready" && (
        <>
          <div className="flex items-center justify-between">
            <span className="uppercase tracking-[0.18em] text-slate-400">Coverage{all ? " — all counties" : ""}</span>
            <button type="button" onClick={() => setAll((v) => !v)} data-testid="infra-coverage-all"
              className="rounded px-1 text-sky-300 hover:bg-white/5 focus-visible:outline focus-visible:outline-2 focus-visible:outline-signal-cyan">
              {all ? "This county" : "All counties"}
            </button>
          </div>
          <ul className="m-0 flex list-none flex-col gap-1 p-0" data-testid="infra-coverage">
            {coverage.cells.filter((c) => all || c.county === county).map((c) => (
              <li key={`${c.family}|${c.county}`} data-testid="infra-coverage-cell" data-family={c.family} data-county={c.county} data-category={c.category}
                title={[c.reason, c.dependency ? `Needs: ${c.dependency}` : null].filter(Boolean).join("\n") || undefined}>
                <span className="flex items-baseline justify-between gap-2">
                  <span className="min-w-0 truncate text-slate-300">{c.familyTitle}{all ? ` · ${c.countyName}` : ""}</span>
                  <span className={`shrink-0 ${CATEGORY_TONE[c.category]}`}>{c.label}{c.category === "unknown" && c.state ? ` (“${c.state}”)` : ""}</span>
                </span>
                <span className="block text-slate-400">
                  {c.meaning}
                  {c.real !== null || c.synthetic !== null
                    ? ` Public records: ${c.real ?? "not stated"} real${c.synthetic ? `, ${c.synthetic} SYNTHETIC` : ""}.` : ""}
                  {" "}Not ‘no infrastructure’.
                </span>
              </li>
            ))}
          </ul>
          {coverage.validation && <p className="m-0" data-testid="infra-validation">Validation: {coverage.validation}</p>}
        </>
      )}
      <div className="flex flex-wrap items-center gap-2 pt-1">
        <button type="button" disabled={!onExport || exportState.state === "loading"} onClick={() => onExport?.()} data-testid="infra-export"
          title={onExport ? "A GeoJSON file of the public (class C0) records in view" : "Switch on an infrastructure layer and zoom in to 1 km² or less"}
          className="rounded border border-wire-600 px-2 py-1 text-slate-200 hover:bg-white/5 disabled:opacity-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-signal-cyan">
          Export public records in view
        </button>
        <button type="button" onClick={onQuality} disabled={quality.state === "loading"} data-testid="infra-quality"
          className="rounded border border-wire-600 px-2 py-1 text-slate-200 hover:bg-white/5 disabled:opacity-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-signal-cyan">
          Quality report (reviewers)
        </button>
      </div>
      {exportState.state === "done" && (
        <p className="m-0 text-slate-300" data-testid="infra-export-result">
          {exportState.result.kept} public record{exportState.result.kept === 1 ? "" : "s"} exported
          {exportState.result.synthetic ? ` (${exportState.result.synthetic} SYNTHETIC)` : ""}. Sensitive infrastructure (class C4) is never exported
          {exportState.result.withheld ? `; ${exportState.result.withheld} record${exportState.result.withheld === 1 ? " was" : "s were"} not public and left out` : ""}.
          {exportState.result.kept === 0 ? " An empty file is not ‘no infrastructure’." : ""}
        </p>
      )}
      {exportState.state === "error" && <p className="m-0 text-slate-200" data-testid="infra-export-error">Export failed: {exportState.message}</p>}
      {quality.state === "ready" && (
        <ul className="m-0 flex list-none flex-col gap-0.5 p-0 text-slate-300" data-testid="infra-quality-report">
          {quality.lines.map((l) => <li key={l}>{l}</li>)}
        </ul>
      )}
      {quality.state === "error" && <p className="m-0" data-testid="infra-quality-error">{quality.message}</p>}
    </div>
  );
}

const SOURCE_FIELDS: [keyof InfraFeature["sources"][number], string][] = [
  ["sourceId", "Source"], ["catalogueRef", "Catalogue"], ["version", "Version"], ["date", "Source date"], ["licence", "Licence"],
  ["evidence", "Evidence"], ["review", "Review"],
];

/** The panel of a selected public record (a click on the map). Built from the admitted record only. */
export function InfrastructureInfo({ feature, detail, onClose }: { feature: InfraFeature; detail: InfraDetail; onClose: () => void }) {
  const f = detail.state === "ready" && detail.feature.wspId === feature.wspId ? detail.feature : feature;
  return (
    <section aria-label="Infrastructure record" data-testid="infra-info" data-wsp={f.wspId} data-family={f.family}
      className="pointer-events-auto w-[19rem] max-w-[calc(100vw-1rem)] rounded-md border border-wire-700 bg-ink-950/95 p-2 text-[11px] leading-snug text-slate-300 shadow-lg">
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="text-xs font-semibold text-slate-100" data-testid="infra-info-type">
            {f.bridgeKind && <span aria-hidden="true" className="mr-1 inline-block h-2 w-3 rounded-sm align-middle" style={{ background: BRIDGE_KIND_COLOUR[f.bridgeKind] }} />}
            {f.typeLabel}
          </div>
          <div className="text-slate-400">{KNOWN_FAMILIES[f.family] ?? f.family}{f.county ? ` · ${f.county}` : ""}</div>
        </div>
        <button type="button" onClick={onClose} data-testid="infra-info-close" aria-label="Close the infrastructure record"
          className="rounded px-1 text-slate-400 hover:bg-white/5 hover:text-white focus-visible:outline focus-visible:outline-2 focus-visible:outline-signal-cyan">×</button>
      </div>
      {f.synthetic && (
        <p className="m-0 mt-1 rounded border border-signal-amber/60 px-1.5 py-1 font-medium text-signal-amber" data-testid="infra-info-synthetic">
          SYNTHETIC — {f.syntheticNote}
        </p>
      )}
      <dl className="m-0 mt-1 grid grid-cols-[6.5rem_1fr] gap-x-2 gap-y-0.5">
        <dt className="text-slate-400">Identity</dt><dd className="m-0 break-all font-mono text-slate-200" data-testid="infra-info-wsp">{f.wspId}</dd>
        <dt className="text-slate-400">Status</dt><dd className="m-0">{f.status ?? "not stated"}</dd>
        <dt className="text-slate-400">Class</dt><dd className="m-0">Public geographic (C0)</dd>
        <dt className="text-slate-400">Positional accuracy</dt><dd className="m-0" data-testid="infra-info-accuracy">{f.positionalAccuracy}</dd>
        <dt className="text-slate-400">Geometry</dt><dd className="m-0">{f.geometry.type}{f.geometryVersion !== null ? ` · version ${f.geometryVersion}` : ""}{f.crs ? ` · ${f.crs}` : ""}</dd>
        <dt className="text-slate-400">Source class</dt><dd className="m-0">{f.assetClass ?? "not supplied"}</dd>
        <dt className="text-slate-400">Operator</dt><dd className="m-0">{f.ownerOperator ?? "not supplied"}</dd>
        <dt className="text-slate-400">Attribute date</dt><dd className="m-0">{f.sourceDate ?? "not supplied"}</dd>
      </dl>
      {f.reviewPending && (
        <p className="m-0 mt-1 text-signal-amber" data-testid="infra-info-review">A source observation of this record awaits review: provisional.</p>
      )}
      {f.missing.length > 0 && (
        <p className="m-0 mt-1 text-slate-400" data-testid="infra-info-missing">
          Not supplied by the source: {f.missing.join(", ").replace(/_/g, " ")} — missing, not a value.
        </p>
      )}
      <div className="mt-1" data-testid="infra-info-sources">
        {f.sources.length === 0 && <p className="m-0 text-signal-amber">No source is stated for this record.</p>}
        {f.sources.map((s, i) => (
          <dl key={i} className="m-0 grid grid-cols-[6.5rem_1fr] gap-x-2 border-t border-wire-800 pt-0.5">
            {SOURCE_FIELDS.filter(([k]) => (k !== "evidence" && k !== "review") || s[k]).map(([k, label]) => (
              <div key={k} className="contents"><dt className="text-slate-400">{label}</dt><dd className="m-0 break-words">{s[k] ?? "not stated"}</dd></div>
            ))}
          </dl>
        ))}
      </div>
      {detail.state === "loading" && <p className="m-0 mt-1 text-slate-400">Reading the record from the twin…</p>}
      {detail.state === "error" && <p className="m-0 mt-1 text-slate-400" data-testid="infra-info-detail-error">The twin's current record could not be read ({detail.message}); shown as listed.</p>}
      <p className="m-0 mt-1 text-slate-400">
        Positional accuracy {f.positionalAccuracy === NOT_VERIFIED ? "is NOT VERIFIED (no independent reference sample)" : `as stated: ${f.positionalAccuracy}`}.
        {" "}Provisional: no infrastructure record is validated in this version.
      </p>
    </section>
  );
}
