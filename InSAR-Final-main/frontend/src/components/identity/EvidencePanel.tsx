/**
 * Everything a reviewer needs to judge one proposal: what the two subjects ARE (a run-scoped candidate has no
 * permanent identity; an asset has one), the source records and releases behind each, the measurements, the method
 * that produced them, the versions the evidence is bound to, and what was decided before.
 *
 * The banner never lets a proposal pass for a decision: an open proposal says so in words and colour; a decided
 * one names the decision.
 */
import type { Proposal, SourceRecord, Subject } from "../../lib/twinApi";
import { BAND_LABEL, Chip, OUTCOME_LABEL, Section, STATE_LABEL, bandTone, fmt, shortId, statusTone, when } from "./ui";

const METRICS: [key: string, label: string, digits: number, unit: string][] = [
  ["iou", "Intersection over union (IoU)", 3, ""],
  ["overlap_of_smaller", "Overlap of the smaller footprint", 3, ""],
  ["centroid_distance_m", "Centroid distance", 2, " m"],
  ["hausdorff_m", "Hausdorff distance", 2, " m"],
  ["area_ratio", "Area ratio (smaller ÷ larger)", 3, ""],
  ["a_area_m2", "Area of A", 1, " m²"],
  ["b_area_m2", "Area of B", 1, " m²"],
  ["a_source_confidence", "Source confidence of A", 2, ""],
  ["b_source_confidence", "Source confidence of B", 2, ""],
  ["height_agreement", "Height agreement", 2, ""],
  ["geometry_conflict", "Geometry conflict", 0, ""],
];

function Records({ records }: { records: SourceRecord[] }) {
  if (records.length === 0) return <p className="text-xs text-slate-500">No source record is referenced.</p>;
  return (
    <ul className="space-y-1" data-testid="source-records">
      {records.map((r) => (
        <li key={r.source_record_key} className="rounded border border-wire-800 px-2 py-1 text-[11px] leading-snug">
          <div className="text-slate-200">{r.source_id}</div>
          <div className="text-slate-400">release <span className="text-slate-200">{r.source_release}</span>
            {r.source_native_id ? <> · native id <span className="text-slate-200 break-all">{r.source_native_id}</span></> : null}
          </div>
          <div className="text-slate-500" title={r.source_record_key}>{shortId(r.source_record_key)}</div>
        </li>
      ))}
    </ul>
  );
}

function SubjectCard({ label, s }: { label: "A" | "B"; s: Subject }) {
  return (
    <div className="rounded border border-wire-700 bg-ink-900 p-2" data-testid={`subject-${label}`}>
      <div className="flex flex-wrap items-center gap-1.5">
        <span className={`inline-block h-2.5 w-2.5 rounded-sm ${label === "A" ? "bg-signal-amber" : "bg-[#22d3ee]"}`} aria-hidden />
        <span className="text-xs font-semibold text-slate-100">{label} · {s.kind === "asset" ? "Permanent identity" : "Candidate"}</span>
        {s.kind === "asset"
          ? <Chip tone={statusTone(s.status)}>{s.status}</Chip>
          : <Chip tone="amber" title="A run-scoped grouping made by the inventory pipeline">No permanent identity</Chip>}
      </div>
      {s.kind === "asset" ? (
        <div className="mt-1 text-xs text-slate-200 break-all" data-testid={`subject-${label}-wsp`}>{s.wsp_id}</div>
      ) : (
        <div className="mt-1 text-[11px] text-slate-400 break-all">
          {s.candidate_id}<br />run {s.processing_run_id}
        </div>
      )}
      <div className="mt-1 text-[10px] text-slate-500">
        {s.kind === "asset"
          ? <>geometry version {s.geometry_version}{s.current_geometry_version !== s.geometry_version ? ` (current: ${s.current_geometry_version})` : ""}</>
          : <>{(s.members ?? s.source_records).length} source record{(s.members ?? s.source_records).length === 1 ? "" : "s"}</>}
      </div>
      <div className="mt-2"><Records records={s.members ?? s.source_records} /></div>
    </div>
  );
}

export function EvidencePanel({ proposal }: { proposal: Proposal }) {
  const f = proposal.evidence.features;
  const open = proposal.state === "open";
  const decided = proposal.state === "adjudicated";
  const prior = proposal.decisions.filter((d) => d.status === "applied" && d.evidence_fingerprint !== proposal.evidence_fingerprint);
  return (
    <div data-testid="evidence-panel">
      <div role="status" data-testid="decision-status" data-state={proposal.state}
        className={`rounded border px-3 py-2 text-sm ${open ? "border-signal-amber/60 bg-signal-amber/10 text-signal-amber"
          : decided ? "border-signal-green/60 bg-signal-green/10 text-signal-green" : "border-wire-600 bg-ink-900 text-slate-300"}`}>
        <div className="font-semibold">
          {open ? "PROPOSAL — not an identity decision"
            : decided ? `DECIDED — ${OUTCOME_LABEL[proposal.adjudicated_outcome ?? ""] ?? proposal.adjudicated_outcome}`
              : STATE_LABEL[proposal.state]}
        </div>
        <p className="mt-0.5 text-xs text-slate-300">
          {open
            ? "The evidence below suggests a relationship. Nothing has been changed and no identity has been approved; it waits for a reviewer."
            : decided ? `Recorded ${when(proposal.decided_at)}. The decision is bound to the evidence shown here.`
              : "This proposal can no longer be decided."}
        </p>
      </div>

      <Section title="What is compared">
        <div className="grid grid-cols-1 gap-2">
          <SubjectCard label="A" s={proposal.a} />
          <SubjectCard label="B" s={proposal.b} />
        </div>
        <p className="mt-2 text-[11px] text-slate-500">
          Relationship in the evidence: <span className="text-slate-300">{proposal.relationship.replace(/_/g, " ")}</span>
          {proposal.relationship !== "one_to_one" && " — more than one counterpart overlaps; consider a split or a merge."}
        </p>
      </Section>

      <Section title="Matching evidence" aside={<Chip tone={bandTone(proposal.band)}>{BAND_LABEL[proposal.band]}</Chip>}>
        <table className="w-full text-xs" data-testid="metrics">
          <tbody>
            {METRICS.filter(([k]) => k in f).map(([k, label, digits, unit]) => (
              <tr key={k} className="border-b border-wire-800/60">
                <th scope="row" className="py-1 pr-2 text-left font-normal text-slate-400">{label}</th>
                <td className="py-1 text-right tabular-nums text-slate-100" data-metric={k}>{fmt(f[k], digits, typeof f[k] === "number" ? unit : "")}</td>
              </tr>
            ))}
            <tr className="border-b border-wire-800/60">
              <th scope="row" className="py-1 pr-2 text-left font-normal text-slate-400">Rule</th>
              <td className="py-1 text-right text-slate-100">{proposal.rule}</td>
            </tr>
            <tr>
              <th scope="row" className="py-1 pr-2 text-left font-normal text-slate-400">Score</th>
              <td className="py-1 text-right tabular-nums text-slate-100" data-testid="score">{fmt(proposal.score)}</td>
            </tr>
          </tbody>
        </table>
        <p className="mt-2 text-[11px] leading-snug text-slate-500" data-testid="score-meaning">
          The score is an <span className="text-slate-300">uncalibrated rule-baseline rank</span>, not a probability. Bands are
          provisional and not accuracy-validated. Automatic matching (Owner decision D-2, 4 December 2026) applies only
          unambiguous matches and stays reversible; a proposal shown here is decided by a reviewer.
        </p>
        {f.comparable === false && (
          <p className="mt-1 text-[11px] text-signal-amber">These geometries could not be compared ({String(f.not_comparable_reason)}).</p>
        )}
        {proposal.evidence.m4_pairs.length > 0 && (
          <p className="mt-1 text-[11px] text-slate-500">
            The inventory run evaluated {proposal.evidence.m4_pairs.length} pair{proposal.evidence.m4_pairs.length === 1 ? "" : "s"} of these
            footprints itself: {proposal.evidence.m4_pairs.map((p) => `${String(p.rule)} (${String(p.match_band)})`).join(", ")}.
          </p>
        )}
      </Section>

      <Section title="Method and versions">
        <dl className="grid grid-cols-[auto,1fr] gap-x-3 gap-y-1 text-[11px]" data-testid="provenance">
          <dt className="text-slate-500">Method</dt><dd className="text-slate-200">{proposal.evidence.method.method_id}</dd>
          <dt className="text-slate-500">Configuration</dt><dd className="text-slate-200" title={proposal.evidence.method.config_sha256}>{proposal.evidence.method.config_sha256.slice(0, 12)}…</dd>
          <dt className="text-slate-500">Computed</dt><dd className="text-slate-200">{when(proposal.evidence.method.computed_at)}</dd>
          <dt className="text-slate-500">Evidence</dt>
          <dd className="text-slate-200" title={proposal.evidence_fingerprint}>
            {proposal.evidence_fingerprint.slice(0, 12)}…{" "}
            {proposal.version_binding.evidence_is_current
              ? <span className="text-signal-green">current</span>
              : <span className="text-signal-amber">a newer geometry version exists</span>}
          </dd>
        </dl>
        {proposal.supersedes_proposal_uid && (
          <p className="mt-2 text-[11px] text-signal-amber" data-testid="supersedes">
            This proposal replaces an earlier one: the evidence changed since it was computed.
          </p>
        )}
        {prior.length > 0 && (
          <div className="mt-2 rounded border border-wire-700 p-2 text-[11px]" data-testid="prior-decision">
            <div className="text-slate-400">Decided before, on earlier evidence (not applied to this evidence):</div>
            {prior.map((d) => (
              <div key={d.request_uid} className="mt-1 text-slate-200">
                {OUTCOME_LABEL[d.outcome] ?? d.outcome} — “{d.reason}” · {when(d.decided_at)}
              </div>
            ))}
          </div>
        )}
      </Section>
    </div>
  );
}
