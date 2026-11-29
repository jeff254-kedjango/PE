/**
 * One permanent identity: its status and validity, the source records that refer to it, its geometry versions,
 * its lifecycle and lineage, where it leads when it has ended, the decisions about it and its place in the
 * property hierarchy. Selected by wsp_id — from the map, from a proposal, or from the result of a decision.
 */
import { useEffect, useState } from "react";
import {
  twinApi, TwinApiError,
  type Asset, type DecisionHistoryItem, type GeometryVersion, type Hierarchy, type LineageEvent, type Xref,
} from "../../lib/twinApi";
import { Chip, ErrorNote, OUTCOME_LABEL, Section, Spinner, shortId, statusTone, when } from "./ui";

interface Loaded { asset: Asset; xrefs: Xref[]; lineage: LineageEvent[]; versions: GeometryVersion[]; hierarchy: Hierarchy | null; decisions: DecisionHistoryItem[] }

export function AssetPanel({ wspId, isReviewer, refresh, onSelect }: { wspId: string; isReviewer: boolean; refresh: number; onSelect: (wspId: string) => void }) {
  const [data, setData] = useState<Loaded | null>(null);
  const [error, setError] = useState<TwinApiError | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let alive = true;
    setData(null);
    setError(null);
    (async () => {
      try {
        const [asset, xrefs, lineage, versions, hierarchy, decisions] = await Promise.all([
          twinApi.asset(wspId), twinApi.xrefs(wspId), twinApi.lineage(wspId), twinApi.geometryVersions(wspId),
          twinApi.hierarchy(wspId).catch(() => null),
          isReviewer ? twinApi.assetDecisions(wspId) : Promise.resolve({ decisions: [] as DecisionHistoryItem[] }),
        ]);
        if (alive) setData({ asset, xrefs: xrefs.items, lineage: lineage.events, versions: versions.versions, hierarchy, decisions: decisions.decisions });
      } catch (err) {
        if (alive) setError(err instanceof TwinApiError ? err : new TwinApiError(0, "error", "The identity could not be loaded"));
      }
    })();
    return () => { alive = false; };
  }, [wspId, isReviewer, refresh, attempt]);

  if (error) {
    return <ErrorNote title={error.status === 404 ? "No such identity" : "The identity could not be loaded"} message={error.message}
      requestId={error.requestId} onRetry={error.unavailable ? () => setAttempt((n) => n + 1) : undefined} />;
  }
  if (!data) return <Spinner label="Loading the identity…" />;
  const { asset, xrefs, lineage, versions, hierarchy, decisions } = data;
  const id = asset.identity;
  const provenance = typeof asset.provenance === "string" || asset.provenance === null ? null : asset.provenance;

  return (
    <div data-testid="asset-panel" data-wsp={asset.wsp_id}>
      <div className="rounded border border-wire-700 bg-ink-900 p-3">
        <div className="text-[10px] uppercase tracking-[0.25em] text-slate-500">Permanent identity</div>
        <div className="mt-1 break-all text-sm font-semibold text-slate-100" data-testid="asset-wsp-id">{asset.wsp_id}</div>
        <div className="mt-2 flex flex-wrap items-center gap-1.5">
          <Chip tone={statusTone(asset.status)}><span data-testid="asset-status">{asset.status}</span></Chip>
          <Chip>{asset.kind}</Chip>
          {asset.origin_class === "simulated" && <Chip tone="amber" title="Known only from synthetic data: not a real building">synthetic</Chip>}
        </div>
        <dl className="mt-2 grid grid-cols-[auto,1fr] gap-x-3 gap-y-0.5 text-[11px]">
          <dt className="text-slate-500">Issued</dt><dd className="text-slate-200">{when(id.issued_at ?? id.created_at)}</dd>
          <dt className="text-slate-500">Valid</dt><dd className="text-slate-200">{id.valid_from ?? "—"} → {id.valid_to ?? "now"}</dd>
          <dt className="text-slate-500">Geometry</dt>
          <dd className="text-slate-200">{asset.geometry_version ? `version ${asset.geometry_version} of ${asset.geometry_versions}` : "none"}</dd>
          <dt className="text-slate-500">Provenance</dt>
          <dd className={provenance ? "text-slate-200" : "text-signal-red"}>
            {provenance ? `${provenance.source_id} · ${provenance.review_state}${provenance.rests_on_simulation ? " · rests on simulation" : ""}` : "PROVENANCE MISSING"}
          </dd>
        </dl>
        {asset.status !== "active" && (
          <div className="mt-2 rounded border border-signal-amber/50 p-2 text-[11px] text-slate-300" data-testid="asset-successors">
            This identity has ended and is never reused.
            {id.successors.length > 0 ? " It leads to:" : " It has no successor."}
            <ul className="mt-1 space-y-0.5">
              {id.successors.map((s) => (
                <li key={s.wsp_id}>
                  <button type="button" onClick={() => onSelect(s.wsp_id)} className="break-all text-left text-[#22d3ee] underline decoration-dotted">{s.wsp_id}</button>
                  <span className="text-slate-500"> ({s.via.replace(/_/g, " ")}, {s.status})</span>
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>

      <Section title={`Source references (${xrefs.filter((x) => x.open).length} open)`}>
        <ul className="space-y-1" data-testid="asset-xrefs">
          {xrefs.map((x) => (
            <li key={`${x.source_id}|${x.external_id}|${x.valid_from}`} className={`rounded border px-2 py-1 text-[11px] leading-snug ${x.open ? "border-wire-700" : "border-wire-800 opacity-60"}`}
              data-source={x.source_id} data-open={x.open}>
              <div className="text-slate-200">{x.source_id}</div>
              <div className="text-slate-400">release {x.source_version} · {x.review_state} · {x.match_method.split(":")[0].replace(/_/g, " ")}</div>
              <div className="text-slate-500">{shortId(x.external_id)}{x.source_native_id ? ` · ${x.source_native_id}` : ""} · {x.open ? `since ${when(x.valid_from)}` : `closed ${when(x.valid_to)}`}</div>
            </li>
          ))}
        </ul>
        {xrefs.length === 0 && <p className="text-xs text-slate-500">No source record refers to this identity.</p>}
      </Section>

      <Section title={`Lifecycle and lineage (${lineage.length})`}>
        {lineage.length === 0 && <p className="text-xs text-slate-500">No lifecycle event: the identity is as it was issued.</p>}
        <ol className="space-y-1" data-testid="asset-lineage">
          {lineage.map((e) => (
            <li key={e.event_uid} className="rounded border border-wire-800 px-2 py-1 text-[11px] leading-snug" data-event={e.event_type}>
              <div className="text-slate-200">{e.event_type.replace(/_/g, " ")} <span className="text-slate-500">· {e.change_class.replace(/_/g, " ")}</span></div>
              {e.reason && <div className="text-slate-400">“{e.reason}”</div>}
              {e.to.filter((w) => w !== asset.wsp_id).length > 0 && <div className="break-all text-slate-400">→ {e.to.filter((w) => w !== asset.wsp_id).join(", ")}</div>}
              {e.from.filter((w) => w !== asset.wsp_id).length > 0 && <div className="break-all text-slate-400">← {e.from.filter((w) => w !== asset.wsp_id).join(", ")}</div>}
              <div className="text-slate-500">{when(e.recorded_at)}{e.effective_date ? ` · effective ${e.effective_date}` : ""}{e.actor_subject ? ` · by ${e.actor_subject}` : ""}</div>
            </li>
          ))}
        </ol>
      </Section>

      {isReviewer && (
        <Section title={`Decision history (${decisions.length})`}>
          {decisions.length === 0 && <p className="text-xs text-slate-500">No decision has been recorded about this identity.</p>}
          <ol className="space-y-1" data-testid="asset-decisions">
            {decisions.map((d) => (
              <li key={d.request_uid} className="rounded border border-wire-800 px-2 py-1 text-[11px] leading-snug" data-status={d.status}>
                <div className="text-slate-200">{OUTCOME_LABEL[d.merge_kind ?? d.outcome]} <Chip tone={d.status === "applied" ? "green" : d.status === "refused" ? "amber" : "neutral"}>{d.status}</Chip></div>
                <div className="text-slate-400">“{d.reason}”</div>
                {d.refusal && <div className="text-signal-amber">{d.refusal}</div>}
                <div className="text-slate-500">{when(d.decided_at ?? d.submitted_at)} · by {d.reviewer_subject} ({d.reviewer_role})</div>
              </li>
            ))}
          </ol>
        </Section>
      )}

      <Section title="Geometry versions">
        <ul className="space-y-1 text-[11px]">
          {versions.map((v) => (
            <li key={v.version} className="text-slate-300">
              version {v.version} · {v.area_m2.toFixed(1)} m² · {v.current ? <span className="text-signal-green">current</span> : `superseded ${when(v.superseded_at)}`}
            </li>
          ))}
        </ul>
      </Section>

      {hierarchy && (hierarchy.parents.length > 0 || hierarchy.children.length > 0 || hierarchy.restricted_relations === "withheld") && (
        <Section title="Property hierarchy">
          <ul className="space-y-0.5 text-[11px] text-slate-300" data-testid="asset-hierarchy">
            {hierarchy.parents.map((r) => <li key={r.relation_uid}>on {r.parent_kind} <span className="break-all text-slate-200">{r.parent_wsp_id}</span></li>)}
            {hierarchy.children.map((r) => <li key={r.relation_uid}>{r.child_kind.replace(/_/g, " ")} <span className="break-all text-slate-200">{r.child_wsp_id}</span></li>)}
          </ul>
          {hierarchy.restricted_relations === "withheld" && (
            <p className="mt-1 text-[11px] text-slate-500">Dwelling records exist and are restricted; they are not shown here.</p>
          )}
        </Section>
      )}
    </div>
  );
}
