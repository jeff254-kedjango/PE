/**
 * Recording a decision about a proposal: choose an outcome, say why, confirm, and see what it changed.
 *
 * Two steps on purpose. "Review decision" only validates and shows what is about to be recorded; nothing is sent
 * until the reviewer confirms. A decision is authoritative and append-only — the confirmation says so.
 *
 * One idempotency key per decision attempt: it is created when the form is opened for a proposal and reused for
 * every retry of that decision (a double click, a retry after a network error, a reload of the response), so a
 * decision is filed once however often it is sent. It changes only when the reviewer changes what is decided.
 */
import { useMemo, useRef, useState } from "react";
import {
  twinApi, refusedDecision, TwinApiError,
  type AllowedOutcome, type DecisionInput, type DecisionResult, type MergeKind, type Outcome, type Proposal,
} from "../../lib/twinApi";
import { ErrorNote, OUTCOME_LABEL, Spinner, shortId } from "./ui";
import { newIdempotencyKey } from "../../lib/idempotency";

type Phase = "editing" | "confirming" | "submitting" | "pending" | "done" | "refused" | "error";
const optionKey = (o: AllowedOutcome) => (o.merge_kind ? `${o.outcome}:${o.merge_kind}` : o.outcome);
const newKey = () => newIdempotencyKey();

export function DecisionForm({ proposal, onDecided, onShowAsset }: {
  proposal: Proposal;
  onDecided: (result: DecisionResult) => void;
  onShowAsset: (wspId: string) => void;
}) {
  const [choice, setChoice] = useState<string>("");
  const [reason, setReason] = useState("");
  const [children, setChildren] = useState<string[]>(proposal.candidate_id ? [proposal.candidate_id] : []);
  const [merged, setMerged] = useState<string[]>(() => [proposal.a_wsp_id, proposal.b_wsp_id].filter((w): w is string => !!w));
  const [effectiveDate, setEffectiveDate] = useState("");
  const [appliesTo, setAppliesTo] = useState<string>(proposal.proposal_kind === "candidate_asset" ? "candidate" : proposal.b_wsp_id);
  const [phase, setPhase] = useState<Phase>("editing");
  const [problem, setProblem] = useState<string | null>(null);
  const [failure, setFailure] = useState<TwinApiError | null>(null);
  const [result, setResult] = useState<DecisionResult | null>(null);
  const idempotencyKey = useRef(newKey());

  const option = proposal.allowed_outcomes.find((o) => optionKey(o) === choice) ?? null;
  const input: DecisionInput | null = useMemo(() => {
    if (!option) return null;
    const payload: Record<string, unknown> = {};
    if (option.outcome === "split") {
      payload.children = proposal.related_open_candidates
        .filter((c) => children.includes(c.candidate_id))
        .map((c) => ({ processing_run_id: c.processing_run_id, candidate_id: c.candidate_id }));
      if (effectiveDate) payload.effective_date = effectiveDate;
    }
    if (option.merge_kind === "physical_merge") {
      payload.merged_wsp_ids = merged;
      payload.effective_date = effectiveDate;
    }
    if (option.outcome === "not_a_building") payload.applies_to = appliesTo;
    return {
      outcome: option.outcome as Outcome, merge_kind: option.merge_kind as MergeKind | undefined, reason: reason.trim(),
      evidence_fingerprint: proposal.evidence_fingerprint, ...(Object.keys(payload).length ? { payload } : {}),
    };
  }, [option, reason, children, merged, effectiveDate, appliesTo, proposal]);

  function changed() {
    // what is decided changed: it is another decision, with another key
    idempotencyKey.current = newKey();
    setProblem(null);
  }

  function review() {
    if (!option || !input) return setProblem("Choose an outcome.");
    if (input.reason.length < 3) return setProblem("Give the reason for this decision.");
    if (option.outcome === "split" && (input.payload?.children as unknown[]).length < 2) {
      return setProblem("A split names at least two candidates that become the new buildings.");
    }
    if (option.merge_kind === "physical_merge" && (merged.length < 2 || !effectiveDate)) {
      return setProblem("A physical merge names at least two identities and the date of the change.");
    }
    setProblem(null);
    setPhase("confirming");
  }

  async function submit() {
    if (!input) return;
    setPhase("submitting");
    setFailure(null);
    try {
      const res = await twinApi.decide(proposal.proposal_uid, input, idempotencyKey.current);
      finish(res);
      if (res.status === "pending") void poll(res.request_uid);
    } catch (err) {
      const refused = refusedDecision(err);
      if (refused) return finish(refused);
      setFailure(err instanceof TwinApiError ? err : new TwinApiError(0, "error", "The decision could not be sent"));
      setPhase("error");
    }
  }

  function finish(res: DecisionResult) {
    setResult(res);
    setPhase(res.status === "applied" ? "done" : res.status === "refused" ? "refused" : "pending");
    if (res.status === "applied") onDecided(res);
  }

  async function poll(requestUid: string) {
    for (let i = 0; i < 40; i++) {
      await new Promise((r) => setTimeout(r, 750));
      try {
        const d = await twinApi.decision(requestUid);
        if (d.status !== "pending") return finish({ ...d, request_uid: requestUid, replay: true, links: { decision: "", proposal: "" } });
      } catch { /* keep waiting: the decision is on file */ }
    }
  }

  if (proposal.allowed_outcomes.length === 0) return null;

  if (phase === "done" && result) {
    return (
      <div role="status" data-testid="decision-success" className="rounded border border-signal-green/60 bg-signal-green/10 p-3 text-sm">
        <div className="font-semibold text-signal-green">Decision recorded — {OUTCOME_LABEL[result.merge_kind ?? result.outcome]}</div>
        <p className="mt-1 text-xs text-slate-300">It is now part of the identity registry and its history.</p>
        {result.affected_wsp_ids.length > 0 && (
          <div className="mt-2 text-xs text-slate-300">
            Resulting identity state:
            <ul className="mt-1 space-y-1">
              {result.affected_wsp_ids.map((w) => (
                <li key={w}>
                  <button type="button" onClick={() => onShowAsset(w)} data-testid="result-asset" data-wsp={w}
                    className="break-all text-left text-[#22d3ee] underline decoration-dotted hover:brightness-125">{w}</button>
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    );
  }
  if (phase === "refused" && result) {
    return (
      <div role="alert" data-testid="decision-refused" className="rounded border border-signal-amber/60 bg-signal-amber/10 p-3 text-sm">
        <div className="font-semibold text-signal-amber">The registry did not accept this decision</div>
        <p className="mt-1 text-xs text-slate-200">{result.refusal}</p>
        <p className="mt-1 text-xs text-slate-400">Nothing was changed. The request and the reason for the refusal are on record.</p>
      </div>
    );
  }
  if (phase === "pending") {
    return (
      <div role="status" data-testid="decision-pending" className="rounded border border-wire-600 p-3">
        <Spinner label="The decision is filed and waits to be applied to the registry…" />
      </div>
    );
  }

  return (
    <form data-testid="decision-form" onSubmit={(e) => { e.preventDefault(); review(); }} className="space-y-3 text-sm">
      <fieldset disabled={phase !== "editing"} className="space-y-2">
        <legend className="mb-1 text-[10px] uppercase tracking-[0.25em] text-slate-500">Outcome</legend>
        {proposal.allowed_outcomes.map((o) => {
          // An outcome the API reports as not authorised is shown, not hidden — and cannot be chosen: the server
          // refuses a request for it (403), so offering it would only produce an error after the reviewer's work.
          const blocked = o.authorised === false;
          return (
            <label key={optionKey(o)} data-testid={blocked ? `outcome-not-authorised-${optionKey(o)}` : undefined}
              className={`flex gap-2 rounded border p-2 ${blocked ? "cursor-not-allowed border-wire-700 opacity-60" : `cursor-pointer ${choice === optionKey(o) ? "border-[#22d3ee] bg-ink-800" : "border-wire-700 hover:border-wire-500"}`}`}>
              <input type="radio" name="outcome" value={optionKey(o)} checked={choice === optionKey(o)} disabled={blocked}
                onChange={() => { setChoice(optionKey(o)); changed(); }} className="mt-0.5 accent-[#22d3ee]" />
              <span>
                <span className="block font-medium text-slate-100">{OUTCOME_LABEL[o.merge_kind ?? o.outcome]}</span>
                <span className="block text-[11px] leading-snug text-slate-400">{o.meaning}</span>
                {blocked && (
                  <span className="mt-1 block text-[11px] leading-snug text-amber-300">
                    Not available: {o.not_authorised_reason ?? "this outcome is not authorised"}
                  </span>
                )}
              </span>
            </label>
          );
        })}
      </fieldset>

      {option?.outcome === "split" && (
        <fieldset disabled={phase !== "editing"} className="rounded border border-wire-700 p-2">
          <legend className="px-1 text-[11px] text-slate-400">Candidates that become the new buildings (at least two)</legend>
          {proposal.related_open_candidates.map((c) => (
            <label key={c.candidate_id} className="flex items-center gap-2 py-0.5 text-xs text-slate-200">
              <input type="checkbox" checked={children.includes(c.candidate_id)} className="accent-[#22d3ee]"
                onChange={(e) => { setChildren((cur) => e.target.checked ? [...cur, c.candidate_id] : cur.filter((x) => x !== c.candidate_id)); changed(); }} />
              {shortId(c.candidate_id)}
            </label>
          ))}
        </fieldset>
      )}
      {option?.merge_kind === "physical_merge" && (
        <fieldset disabled={phase !== "editing"} className="rounded border border-wire-700 p-2">
          <legend className="px-1 text-[11px] text-slate-400">Identities that ended when the structures were joined (at least two)</legend>
          {Array.from(new Set([proposal.a_wsp_id, proposal.b_wsp_id, ...proposal.related_open_assets.map((a) => a.wsp_id)].filter((w): w is string => !!w))).map((w) => (
            <label key={w} className="flex items-center gap-2 py-0.5 text-xs text-slate-200 break-all">
              <input type="checkbox" checked={merged.includes(w)} className="accent-[#22d3ee]"
                onChange={(e) => { setMerged((cur) => e.target.checked ? [...cur, w] : cur.filter((x) => x !== w)); changed(); }} />
              {w}
            </label>
          ))}
        </fieldset>
      )}
      {(option?.outcome === "split" || option?.merge_kind === "physical_merge") && (
        <label className="block text-xs text-slate-400">
          Date of the change{option?.outcome === "split" ? " (optional)" : ""}
          <input type="date" value={effectiveDate} disabled={phase !== "editing"} onChange={(e) => { setEffectiveDate(e.target.value); changed(); }}
            className="mt-1 block rounded border border-wire-700 bg-ink-900 px-2 py-1 text-slate-100" />
        </label>
      )}
      {option?.outcome === "not_a_building" && (
        <label className="block text-xs text-slate-400">
          What is not a building
          <select value={appliesTo} disabled={phase !== "editing"} onChange={(e) => { setAppliesTo(e.target.value); changed(); }}
            className="mt-1 block w-full rounded border border-wire-700 bg-ink-900 px-2 py-1 text-slate-100">
            {proposal.proposal_kind === "candidate_asset" && <option value="candidate">The candidate (A)</option>}
            {proposal.a_wsp_id && <option value={proposal.a_wsp_id}>{proposal.a_wsp_id}</option>}
            <option value={proposal.b_wsp_id}>{proposal.b_wsp_id}</option>
          </select>
        </label>
      )}

      <label className="block text-xs text-slate-400">
        Reason <span className="text-slate-500">(recorded with the decision)</span>
        <textarea value={reason} disabled={phase !== "editing"} onChange={(e) => { setReason(e.target.value); changed(); }} rows={3} maxLength={2000}
          data-testid="decision-reason" aria-required="true"
          className="mt-1 block w-full rounded border border-wire-700 bg-ink-900 px-2 py-1.5 text-sm text-slate-100 placeholder:text-slate-600"
          placeholder="What you saw that supports this decision" />
      </label>

      {problem && <p role="alert" data-testid="decision-problem" className="text-xs text-signal-red">{problem}</p>}
      {phase === "error" && failure && (
        <ErrorNote title={failure.forbidden ? "You are not allowed to record this decision" : failure.code === "stale_evidence"
          ? "The evidence changed while you were looking at it" : "The decision was not recorded"}
          message={failure.code === "stale_evidence" ? "Reload the proposal and decide on the current evidence." : failure.message}
          requestId={failure.requestId} onRetry={failure.unavailable ? () => void submit() : undefined} />
      )}

      {phase === "editing" && (
        <button type="submit" data-testid="decision-review"
          className="w-full rounded bg-[#22d3ee] px-3 py-2 text-sm font-semibold text-ink-950 hover:brightness-110 disabled:opacity-40" disabled={!choice}>
          Review decision
        </button>
      )}
      {(phase === "confirming" || phase === "submitting") && option && (
        <div role="alertdialog" aria-labelledby="confirm-title" data-testid="decision-confirm" className="rounded border border-[#22d3ee]/60 bg-ink-900 p-3">
          <div id="confirm-title" className="font-semibold text-slate-100">Confirm: {OUTCOME_LABEL[option.merge_kind ?? option.outcome]}</div>
          <p className="mt-1 text-xs leading-snug text-slate-300">
            This records an <strong>authoritative identity decision</strong> under your Weespas account. It is permanent
            history: it can be followed by another decision, never edited or removed.
          </p>
          <p className="mt-1 text-xs text-slate-400">Reason: “{reason.trim()}”</p>
          <div className="mt-3 flex gap-2">
            <button type="button" onClick={() => void submit()} disabled={phase === "submitting"} data-testid="decision-confirm-button"
              className="flex-1 rounded bg-[#22d3ee] px-3 py-2 text-sm font-semibold text-ink-950 hover:brightness-110 disabled:opacity-50">
              {phase === "submitting" ? "Recording…" : "Confirm decision"}
            </button>
            <button type="button" onClick={() => setPhase("editing")} disabled={phase === "submitting"}
              className="rounded border border-wire-600 px-3 py-2 text-sm text-slate-200 hover:border-slate-400">
              Back
            </button>
          </div>
        </div>
      )}
      {phase === "error" && (
        <button type="button" onClick={() => setPhase("editing")} className="text-xs text-slate-400 underline">Change the decision</button>
      )}
    </form>
  );
}
