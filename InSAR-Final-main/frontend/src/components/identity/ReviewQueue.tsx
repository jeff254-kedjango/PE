/**
 * The review queue: open match proposals that wait for a decision (or, on the "Decided" tab, the ones that have
 * one). An item is a PROPOSAL — the list never calls it a match. Items are keyed and selected by proposal id; the
 * buildings they name are shown by permanent wsp_id.
 */
import type { Band, ProposalSummary, QueueSummary } from "../../lib/twinApi";
import { BAND_LABEL, Chip, OUTCOME_LABEL, Spinner, bandTone, fmt, shortId } from "./ui";

export type QueueTab = "open" | "decided";

export function ReviewQueue({
  tab, onTab, items, summary, loading, hasMore, onMore, selected, onSelect, band, onBand,
}: {
  tab: QueueTab; onTab: (t: QueueTab) => void;
  items: ProposalSummary[]; summary: QueueSummary | null; loading: boolean; hasMore: boolean; onMore: () => void;
  selected: string | null; onSelect: (uid: string) => void;
  band: Band | null; onBand: (b: Band | null) => void;
}) {
  return (
    <div className="flex h-full flex-col" data-testid="review-queue">
      <div className="flex border-b border-wire-800 text-xs" role="tablist" aria-label="Review queue">
        {(["open", "decided"] as const).map((t) => (
          <button key={t} role="tab" aria-selected={tab === t} type="button" onClick={() => onTab(t)}
            className={`flex-1 px-3 py-2 uppercase tracking-widest ${tab === t ? "text-[#22d3ee] border-b-2 border-[#22d3ee]" : "text-slate-500 hover:text-slate-300"}`}>
            {t === "open" ? `To review${summary ? ` (${summary.open_items})` : ""}` : "Decided"}
          </button>
        ))}
      </div>
      {tab === "open" && (
        <div className="flex items-center gap-2 border-b border-wire-800 px-3 py-2 text-xs text-slate-400">
          <label htmlFor="band-filter">Band</label>
          <select id="band-filter" value={band ?? ""} onChange={(e) => onBand((e.target.value || null) as Band | null)}
            className="rounded border border-wire-700 bg-ink-900 px-1.5 py-1 text-slate-200">
            <option value="">All</option>
            <option value="auto_match_band">{BAND_LABEL.auto_match_band}</option>
            <option value="review_band">{BAND_LABEL.review_band}</option>
            <option value="not_comparable">{BAND_LABEL.not_comparable}</option>
          </select>
          {summary && <span className="ml-auto text-slate-500">{summary.candidate_groups} candidate groups</span>}
        </div>
      )}
      <div className="min-h-0 flex-1 overflow-y-auto">
        {items.length === 0 && !loading && (
          <p className="p-4 text-sm text-slate-400" data-testid="queue-empty">
            {tab === "open" ? "Nothing is waiting for review." : "No decision has been recorded yet."}
          </p>
        )}
        <ul>
          {items.map((p) => (
            <li key={p.proposal_uid}>
              <button type="button" onClick={() => onSelect(p.proposal_uid)} data-testid="queue-item" data-proposal={p.proposal_uid}
                aria-current={selected === p.proposal_uid}
                className={`block w-full border-b border-wire-800 px-3 py-2 text-left hover:bg-ink-800 ${selected === p.proposal_uid ? "bg-ink-800 ring-1 ring-inset ring-[#22d3ee]/50" : ""}`}>
                <div className="flex items-center gap-1.5">
                  {p.state === "adjudicated"
                    ? <Chip tone="green">Decided: {OUTCOME_LABEL[p.adjudicated_outcome ?? ""] ?? p.adjudicated_outcome}</Chip>
                    : <Chip tone={bandTone(p.band)} title="Provisional band of an uncalibrated score">{BAND_LABEL[p.band]}</Chip>}
                  <span className="ml-auto text-[11px] tabular-nums text-slate-400" title="Uncalibrated rule-baseline rank, not a probability">
                    rank {fmt(p.score)}
                  </span>
                </div>
                <div className="mt-1 text-xs text-slate-300">
                  {p.proposal_kind === "candidate_asset" ? shortId(p.candidate_id) : p.a_wsp_id}
                  <span className="text-slate-500"> ↔ </span>
                </div>
                <div className="text-xs text-slate-200 break-all">{p.b_wsp_id}</div>
                <div className="mt-1 text-[10px] text-slate-500">
                  {p.proposal_kind === "candidate_asset" ? "candidate ↔ identity" : "identity ↔ identity"} · {p.relationship.replace(/_/g, " ")}
                  {p.county_key ? ` · ${p.county_key}` : ""}
                </div>
              </button>
            </li>
          ))}
        </ul>
        {loading && <div className="p-3"><Spinner label="Loading the queue…" /></div>}
        {hasMore && !loading && (
          <button type="button" onClick={onMore} className="m-3 rounded border border-wire-600 px-3 py-1.5 text-xs text-slate-200 hover:border-[#22d3ee]">
            Load more
          </button>
        )}
      </div>
    </div>
  );
}
