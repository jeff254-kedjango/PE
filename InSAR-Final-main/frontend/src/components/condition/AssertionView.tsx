/** One condition attribute and its assertions, as the twin states them (M12). No state beyond what it is given. */
import type { ConditionAssertion, ConditionAttribute } from "../../lib/twinApi";
import { Chip, when } from "../identity/ui";

export const NOT_RECORDED = "Not recorded — not evidence of good condition";
const PROVENANCE_MISSING = "PROVENANCE MISSING";
const small = "m-0 text-[11px] leading-relaxed text-slate-400";

export function valueText(value: unknown, unit: string | null | undefined): string {
  if (value === null || value === undefined) return "no value";
  const v = typeof value === "boolean" ? (value ? "yes" : "no") : typeof value === "object" ? JSON.stringify(value) : String(value);
  return unit && unit !== "1" ? `${v} ${unit}` : v;
}

/** `null` confidence is UNKNOWN — never a number, never a default. */
export function confidenceText(a: Pick<ConditionAssertion, "confidence" | "confidence_label">): string {
  if (a.confidence === null || a.confidence === undefined) return "unknown";
  return a.confidence_label || String(a.confidence);
}

export function AssertionLines({ a, dated = false }: { a: ConditionAssertion; dated?: boolean }) {
  const present = a.provenance?.present === true && !!a.provenance.source_id;
  const verified = a.verified === true && present;
  const superseded = !!a.superseded_at || a.evidence_state === "superseded";
  return (
    <div data-testid="condition-assertion" data-verified={verified ? "true" : "false"} data-provenance={present ? "present" : "missing"}
      data-superseded={superseded ? "true" : "false"}>
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <span className="tabular-nums text-slate-100" data-testid="condition-value">{valueText(a.value, a.unit)}</span>
        <span className="flex flex-wrap gap-1">
          {superseded && <Chip>Superseded</Chip>}
          {verified ? <Chip tone="green">Professionally verified</Chip> : <span className="text-[11px] uppercase tracking-wider text-slate-400" data-testid="condition-not-verified">not verified</span>}
        </span>
      </div>
      <dl className="m-0 mt-1 grid grid-cols-[5.5rem,minmax(0,1fr)] gap-x-2 gap-y-0.5 text-[11px] [overflow-wrap:anywhere]">
        <dt className="text-slate-400">Source</dt><dd className="m-0 text-slate-300" data-testid="condition-source">{a.source_category_label}</dd>
        <dt className="text-slate-400">Evidence</dt><dd className="m-0 text-slate-300" data-testid="condition-evidence">{a.evidence_state_label ?? "not stated"}</dd>
        <dt className="text-slate-400">Confidence</dt><dd className="m-0 text-slate-300" data-testid="condition-confidence">Confidence: {confidenceText(a)}</dd>
        <dt className="text-slate-400">Provenance</dt>
        <dd className={`m-0 ${present ? "text-slate-300" : "font-semibold text-signal-red"}`} data-testid="condition-provenance">
          {present ? `${a.provenance.source_id} · ${a.provenance.method ?? "method not stated"}${a.provenance.rests_on_simulation ? " · rests on simulation" : ""}` : PROVENANCE_MISSING}
        </dd>
        {(dated || superseded) && (
          <>
            <dt className="text-slate-400">Recorded</dt><dd className="m-0 text-slate-300">{when(a.recorded_at)}</dd>
            {(a.valid_from || a.valid_to) && (<><dt className="text-slate-400">Valid</dt><dd className="m-0 text-slate-300">{when(a.valid_from)} → {a.valid_to ? when(a.valid_to) : "open"}</dd></>)}
            {a.superseded_at && (<><dt className="text-slate-400">Superseded</dt><dd className="m-0 text-slate-300" data-testid="condition-superseded-at">{when(a.superseded_at)}</dd></>)}
          </>
        )}
      </dl>
      {(a.limitations ?? []).map((l, i) => <p key={i} className={`${small} mt-1`} data-testid="condition-limitation">{l}</p>)}
    </div>
  );
}

export function AttributeRow({ attr }: { attr: ConditionAttribute }) {
  const history = attr.history;
  return (
    <li className="rounded border border-wire-800 px-2 py-1.5 text-xs" data-testid="condition-attribute" data-attribute={attr.attribute} data-state={attr.current ? "recorded" : "not_recorded"}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="font-semibold text-slate-200" title={attr.note ?? undefined}>{attr.label}</span>
        {attr.has_conflict && <span data-testid="condition-conflict"><Chip tone="red" title="More than one live value is recorded; all of them are listed">Conflict</Chip></span>}
      </div>
      {attr.current ? (
        <div className="mt-1"><AssertionLines a={attr.current} /></div>
      ) : (
        <p className="m-0 mt-1 text-slate-400" data-testid="condition-not-recorded">{NOT_RECORDED}</p>
      )}
      {attr.has_conflict && (
        <div className="mt-2 border-t border-wire-800 pt-1.5" data-testid="condition-conflicts">
          <p className={small}>Other live values recorded for this attribute ({attr.conflicts.length}) — the value above is chosen by the precedence rule; none of these is discarded:</p>
          <ul className="m-0 mt-1 flex list-none flex-col gap-1.5 p-0">
            {attr.conflicts.map((c, i) => <li key={c.assertion_uid ?? i} className="rounded border border-signal-amber/40 px-2 py-1" data-testid="condition-conflict-value"><AssertionLines a={c} dated /></li>)}
          </ul>
        </div>
      )}
      {history && history.length > 0 && (
        <details className="mt-2" data-testid="condition-history">
          <summary className="cursor-pointer text-[11px] text-slate-300">History — every assertion recorded, including superseded ({history.length})</summary>
          <ul className="m-0 mt-1 flex list-none flex-col gap-1.5 p-0">
            {history.map((h, i) => <li key={h.assertion_uid ?? i} className="rounded border border-wire-800 px-2 py-1" data-testid="condition-history-entry"><AssertionLines a={h} dated /></li>)}
          </ul>
        </details>
      )}
    </li>
  );
}
