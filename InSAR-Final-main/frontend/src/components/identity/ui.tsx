/** Small shared pieces of the identity workbench: labels, formatters, chips. No state, no data fetching. */
import type { ReactNode } from "react";
import type { Band, ProposalState } from "../../lib/twinApi";
import RadarLoader from "../ui/RadarLoader";

export const BAND_LABEL: Record<Band, string> = {
  auto_match_band: "High-score band",
  review_band: "Review band",
  distinct_band: "Distinct band",
  not_comparable: "Not comparable",
};

export const STATE_LABEL: Record<ProposalState, string> = {
  open: "Proposal — awaiting a decision",
  adjudicated: "Decided",
  superseded: "Superseded by newer evidence",
  closed_asset_not_active: "Closed — an identity involved has ended",
  closed_candidate_settled: "Closed — the candidate was settled",
};

export const OUTCOME_LABEL: Record<string, string> = {
  same: "Same building",
  different: "Different buildings",
  split: "Split into several buildings",
  merge: "Merge",
  not_a_building: "Not a building",
  duplicate_correction: "Duplicate identity (correction)",
  physical_merge: "Physically merged into one new building",
};

export function shortId(id: string | null | undefined): string {
  if (!id) return "—";
  if (id.startsWith("wsp:")) return id;                       // a permanent identity is always shown whole
  if (id.startsWith("m4cand:")) return "candidate …" + id.slice(-8);
  if (id.startsWith("srk1:")) return "record …" + id.slice(-8);
  return id.length > 14 ? id.slice(0, 8) + "…" : id;
}

export function fmt(v: unknown, digits = 2, unit = ""): string {
  if (v === null || v === undefined) return "not available";
  if (typeof v === "number") return (Number.isInteger(v) ? String(v) : v.toFixed(digits)) + unit;
  if (typeof v === "boolean") return v ? "yes" : "no";
  return String(v).replace(/_/g, " ");            // enumerated values of the API (not_available, …) read as words
}

export function when(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toISOString().replace("T", " ").slice(0, 16) + " UTC";
}

const TONE = {
  neutral: "border-wire-600 text-slate-300",
  cyan: "border-[#22d3ee]/60 text-[#22d3ee]",
  amber: "border-signal-amber/60 text-signal-amber",
  green: "border-signal-green/60 text-signal-green",
  red: "border-signal-red/60 text-signal-red",
} as const;

export function Chip({ tone = "neutral", children, title }: { tone?: keyof typeof TONE; children: ReactNode; title?: string }) {
  return (
    <span title={title} className={`inline-flex items-center rounded border px-1.5 py-0.5 text-[11px] uppercase tracking-wider whitespace-nowrap ${TONE[tone]}`}>
      {children}
    </span>
  );
}

export function bandTone(band: Band): keyof typeof TONE {
  return band === "auto_match_band" ? "cyan" : band === "review_band" ? "amber" : "neutral";
}

export function statusTone(status: string | null | undefined): keyof typeof TONE {
  return status === "active" ? "green" : status ? "red" : "neutral";
}

export function Section({ title, children, aside }: { title: string; children: ReactNode; aside?: ReactNode }) {
  return (
    <section className="border-t border-wire-800 pt-3 mt-3 first:border-t-0 first:pt-0 first:mt-0">
      <div className="flex items-baseline justify-between gap-2 mb-2">
        <h3 className="text-[11px] uppercase tracking-[0.25em] text-slate-400">{title}</h3>
        {aside}
      </div>
      {children}
    </section>
  );
}

export function Spinner({ label }: { label: string }) {
  return (
    <div className="flex items-center gap-2 text-sm text-slate-400" role="status" aria-live="polite">
      <RadarLoader size="sm" decorative inline className="radar-loader--flush" />
      {label}
    </div>
  );
}

export function ErrorNote({ title, message, requestId, onRetry }: { title: string; message: string; requestId?: string | null; onRetry?: () => void }) {
  return (
    <div role="alert" className="rounded border border-signal-red/50 bg-signal-red/10 p-3 text-sm text-slate-200">
      <div className="font-semibold text-signal-red">{title}</div>
      <p className="mt-1 text-slate-300">{message}</p>
      {requestId && <p className="mt-1 text-[11px] text-slate-400">reference {requestId}</p>}
      {onRetry && (
        <button type="button" onClick={onRetry} className="mt-2 rounded border border-wire-600 px-2 py-1 text-xs text-slate-200 hover:border-[#22d3ee]">
          Try again
        </button>
      )}
    </div>
  );
}
