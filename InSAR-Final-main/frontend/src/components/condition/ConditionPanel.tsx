/**
 * "Building condition" of a selected permanent identity (M12; PE/twin/api/condition.py).
 *
 *   public scope   read on selection: public-class values only (today the InSAR velocity attribute), each with its
 *                  source category, evidence state, confidence (null = "unknown"), provenance (or PROVENANCE MISSING)
 *                  and limitations. It never says whether owner records exist.
 *   owner scope    read ONLY when the user asks ("Show my owner records"): every such call is an audited read and a
 *                  refusal is logged, so it is never made on its own. 403 is not an error here — it is what everyone
 *                  but the verified owner gets, and is said neutrally.
 *   BIM            after a successful owner read, the BIM record of the building (owner only); its geometry is read
 *                  on a second explicit click (BimBlock).
 *
 * Nothing here is a judgement: an attribute without a record is "not recorded", never good, stable or safe.
 */
import { useEffect, useState } from "react";
import { TwinApiError, twinApi, type BimView, type ConditionView } from "../../lib/twinApi";
import { Chip, ErrorNote, Section, Spinner } from "../identity/ui";
import { AttributeRow } from "./AssertionView";
import { BimBlock } from "./BimBlock";

export const OWNER_FORBIDDEN_NOTE = "Owner records are shown only to the verified owner of this building. Owners submit and review them in Weespas (property → Building condition & BIM).";
const small = "m-0 text-[11px] leading-relaxed text-slate-400";
const button = "rounded border border-wire-600 px-2 py-1 text-xs text-slate-200 hover:border-signal-cyan focus-visible:outline focus-visible:outline-2 focus-visible:outline-signal-cyan";

const asError = (err: unknown, fallback: string) => (err instanceof TwinApiError ? err : new TwinApiError(0, "error", fallback));
/** The client in use has no such call (it threw before any request was made): nothing was asked, nothing failed. */
class NotAsked extends Error {}
/** A call that may throw before it returns a promise (a client without the method), as a rejected promise. */
function ask<T>(f: () => Promise<T>): Promise<T> {
  try { return Promise.resolve(f()); } catch (err) { return Promise.reject(err instanceof TwinApiError ? err : new NotAsked()); }
}

type Owner =
  | { state: "idle" } | { state: "loading" } | { state: "forbidden" }
  | { state: "unavailable"; error: TwinApiError } | { state: "error"; error: TwinApiError }
  | { state: "ready"; view: ConditionView };
type Bim = { state: "idle" } | { state: "loading" } | { state: "ready"; view: BimView } | { state: "error"; error: TwinApiError };

function Panel({ wspId }: { wspId: string }) {
  const [pub, setPub] = useState<{ view: ConditionView | null; error: TwinApiError | null; notAsked?: boolean }>({ view: null, error: null });
  const [attempt, setAttempt] = useState(0);
  const [owner, setOwner] = useState<Owner>({ state: "idle" });
  const [bim, setBim] = useState<Bim>({ state: "idle" });
  const [alive] = useState(() => ({ current: true }));
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, [alive]);

  useEffect(() => {
    let live = true;
    setPub({ view: null, error: null });
    ask(() => twinApi.condition(wspId))
      .then((view) => {
        if (!live) return;
        if (!view || !Array.isArray(view.attributes)) throw new TwinApiError(0, "error", "The condition answer was not understood");
        setPub({ view, error: null });
      })
      .catch((err) => { if (live) setPub({ view: null, error: asError(err, "The building condition could not be read"), notAsked: err instanceof NotAsked }); });
    return () => { live = false; };
  }, [wspId, attempt]);

  const loadBim = () => {
    setBim({ state: "loading" });
    ask(() => twinApi.bim(wspId))
      .then((view) => { if (alive.current) setBim({ state: "ready", view }); })
      .catch((err) => { if (alive.current) setBim({ state: "error", error: asError(err, "The BIM record could not be read") }); });
  };
  // Only ever called from the button: an audited read, and a logged refusal for anyone who is not the owner.
  const loadOwner = () => {
    setOwner({ state: "loading" });
    ask(() => twinApi.condition(wspId, "owner"))
      .then((view) => {
        if (!alive.current) return;
        if (!view || !Array.isArray(view.attributes)) throw new TwinApiError(0, "error", "The owner records answer was not understood");
        setOwner({ state: "ready", view });
        loadBim();
      })
      .catch((err) => {
        if (!alive.current) return;
        const error = asError(err, "The owner records could not be read");
        setOwner(error.forbidden ? { state: "forbidden" } : error.unavailable ? { state: "unavailable", error } : { state: "error", error });
      });
  };

  if (pub.notAsked) {
    // not an alert: no request was made (the client has no condition call), so there is nothing to retry or report
    return <p className={small} data-testid="condition-not-available">Building condition is not available in this view.</p>;
  }
  if (pub.error) {
    return (
      <ErrorNote title="The building condition could not be loaded" message={pub.error.message} requestId={pub.error.requestId}
        onRetry={pub.error.forbidden ? undefined : () => setAttempt((n) => n + 1)} />
    );
  }
  if (!pub.view) return <Spinner label="Reading the building condition…" />;

  const view = owner.state === "ready" ? owner.view : pub.view;
  const insar = view.remote_sensing?.insar;
  const dev = view.development_data === true;
  return (
    <div data-testid="condition-panel" data-wsp={wspId} data-scope={owner.state === "ready" ? "owner" : "public"}>
      {dev && (
        <div className="mb-2" data-testid="condition-development-data">
          <Chip tone="amber" title={view.development_note ?? undefined}>{view.development_label ?? "Development data"}</Chip>
        </div>
      )}
      <p className="m-0 text-xs leading-relaxed text-slate-300" data-testid="condition-disclaimer">{view.disclaimer}</p>

      {insar && (
        <div className="mt-2 rounded border border-wire-800 px-2 py-1.5 text-xs" data-testid="condition-insar" data-state={insar.state}>
          <div className="flex flex-wrap items-center gap-1">
            <span className="font-semibold text-slate-200">Remote sensing (InSAR)</span>
            {insar.state === "synthetic_only" && <span data-testid="condition-insar-synthetic"><Chip tone="amber" title="Simulated values are not observations of the real world">Simulated · not condition evidence</Chip></span>}
          </div>
          <p className="m-0 mt-1 leading-relaxed text-slate-300" data-testid="condition-insar-detail">{insar.detail}</p>
          <p className={`${small} mt-1`} data-testid="condition-insar-rule">{insar.rule}</p>
        </div>
      )}

      <ul className="m-0 mt-2 flex list-none flex-col gap-1.5 p-0" data-testid="condition-attributes">
        {view.attributes.map((a) => <AttributeRow key={a.attribute} attr={a} />)}
      </ul>
      {view.attributes.length === 0 && (
        <p className="m-0 mt-2 text-xs leading-relaxed text-slate-400" data-testid="condition-empty">No condition attribute is listed in this scope. That is the absence of a record — not evidence of good condition.</p>
      )}
      {view.professional_verification && view.professional_verification.available !== true && (
        <p className={`${small} mt-2`} data-testid="condition-professional">Professional verification is not available: {view.professional_verification.reason}</p>
      )}
      {view.note && <p className={`${small} mt-2`} data-testid="condition-note">{view.note}</p>}

      <div className="mt-3 border-t border-wire-800 pt-3" data-testid="condition-owner">
        {owner.state === "idle" && (
          <>
            <button type="button" className={button} onClick={loadOwner} data-testid="condition-owner-load">Show my owner records</button>
            <p className={`${small} mt-1`}>For the verified owner of this building. Each request is recorded as an access to the building’s records.</p>
          </>
        )}
        {owner.state === "loading" && <Spinner label="Asking for the owner records…" />}
        {owner.state === "forbidden" && (
          <p className="m-0 rounded border border-wire-600 px-2 py-1.5 text-xs leading-relaxed text-slate-300" data-testid="condition-owner-forbidden">{OWNER_FORBIDDEN_NOTE}</p>
        )}
        {owner.state === "unavailable" && (
          <div className="rounded border border-wire-600 px-2 py-1.5 text-xs leading-relaxed text-slate-300" data-testid="condition-owner-unavailable">
            <p className="m-0">Owner records cannot be read right now: {owner.error.message}.</p>
            {owner.error.requestId && <p className={`${small} mt-1`}>reference {owner.error.requestId}</p>}
            <button type="button" className={`${button} mt-2`} onClick={loadOwner} data-testid="condition-owner-retry">Try again</button>
          </div>
        )}
        {owner.state === "error" && (
          <ErrorNote title="The owner records could not be loaded" message={owner.error.message} requestId={owner.error.requestId} onRetry={loadOwner} />
        )}
        {owner.state === "ready" && (
          <div data-testid="condition-owner-view">
            <div className="flex flex-wrap items-center gap-1">
              <Chip tone="cyan" title="Shown to the verified owner of this building only">Your owner records</Chip>
              <span className="text-xs text-slate-300" data-testid="condition-owner-submissions">Submissions recorded: {(owner.view.submissions ?? []).length}</span>
            </div>
            <p className={`${small} mt-1`} data-testid="condition-owner-audited">Audited read — this view of your records was recorded.</p>
            {bim.state === "loading" && <div className="mt-2"><Spinner label="Reading the BIM record…" /></div>}
            {bim.state === "error" && (
              <div className="mt-2 rounded border border-wire-600 px-2 py-1.5 text-xs leading-relaxed text-slate-300" data-testid="bim-unavailable">
                <p className="m-0">The BIM record could not be read: {bim.error.message}.</p>
                {!bim.error.forbidden && <button type="button" className={`${button} mt-2`} onClick={loadBim} data-testid="bim-retry">Try again</button>}
              </div>
            )}
            {bim.state === "ready" && <BimBlock wspId={wspId} bim={bim.view} />}
          </div>
        )}
      </div>
    </div>
  );
}

/** The section the workspace mounts for a selected building with a permanent identity. */
export function ConditionPanel({ wspId }: { wspId: string }) {
  return (
    <Section title="Building condition">
      <Panel key={wspId} wspId={wspId} />
    </Section>
  );
}
