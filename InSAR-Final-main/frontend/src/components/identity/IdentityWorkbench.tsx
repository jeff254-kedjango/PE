/**
 * Identity review — the reviewer's workbench of the twin client.
 *
 *   queue (left)      open match proposals, or the decided ones
 *   map (centre)      building identities by wsp_id; the two subjects of the proposal under review
 *   panel (right)     evidence and decision · the selected identity (status, references, lineage, history)
 *
 * Access: the session is the Weespas session the client already holds. The twin API says what the account may do
 * (GET /v1/me, decided by the Weespas session authority on every request). A signed-in user who is not a reviewer
 * can look buildings up on the map and read their identity; the queue, the evidence and decisions are not offered
 * — and the API refuses them whatever this component shows.
 *
 * Selection is by permanent identity: the map, the list of buildings in view and the URL (`?wsp=`) all carry the
 * wsp_id; a proposal is addressed by its own id (`?proposal=`).
 */
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { navigate, useView } from "../../lib/view";
import {
  twinApi, TwinApiError,
  type Band, type Feature, type Me, type Proposal, type ProposalSummary, type QueueSummary,
} from "../../lib/twinApi";
import { AssetPanel } from "./AssetPanel";
import { DecisionForm } from "./DecisionForm";
import { EvidencePanel } from "./EvidencePanel";
import { ReviewQueue, type QueueTab } from "./ReviewQueue";
import { boundsOf, type Bbox } from "./geometry";
import { Chip, ErrorNote, Section, Spinner, statusTone } from "./ui";

const IdentityMap = lazy(() => import("./IdentityMap").then((m) => ({ default: m.IdentityMap })));
const MAX_VIEW_KM2 = 1.0;                      // the API's spatial bound (05 P-01); larger views ask the user to zoom in
type PanelTab = "evidence" | "identity";

export function IdentityWorkbench() {
  const { proposal: proposalId, wsp: wspId } = useView();
  const [me, setMe] = useState<Me | null>(null);
  const [fatal, setFatal] = useState<TwinApiError | null>(null);
  const [bootAttempt, setBootAttempt] = useState(0);

  // ---- who is asking ---------------------------------------------------------------------------------------------
  useEffect(() => {
    let alive = true;
    setFatal(null);
    twinApi.me().then((m) => { if (alive) setMe(m); }).catch((err) => {
      if (alive) setFatal(err instanceof TwinApiError ? err : new TwinApiError(0, "error", "The identity service could not be reached"));
    });
    return () => { alive = false; };
  }, [bootAttempt]);
  const reviewer = !!me?.is_reviewer;

  // ---- the queue -------------------------------------------------------------------------------------------------
  const [tab, setTab] = useState<QueueTab>("open");
  const [band, setBand] = useState<Band | null>(null);
  const [items, setItems] = useState<ProposalSummary[]>([]);
  const [summary, setSummary] = useState<QueueSummary | null>(null);
  const [cursor, setCursor] = useState<string | null>(null);
  const [queueLoading, setQueueLoading] = useState(false);
  const [queueError, setQueueError] = useState<TwinApiError | null>(null);
  const [queueVersion, setQueueVersion] = useState(0);
  const queueRequest = useRef(0);

  const loadQueue = useCallback(async (after: string | null) => {
    const mine = ++queueRequest.current;
    setQueueLoading(true);
    setQueueError(null);
    try {
      let page: { items: ProposalSummary[]; next_cursor: string | null };
      if (tab === "open") {
        const q = await twinApi.queue({ band, cursor: after });
        if (mine === queueRequest.current) setSummary(q.summary);
        page = q;
      } else {
        page = await twinApi.decided({ cursor: after });
      }
      if (mine !== queueRequest.current) return;                 // a newer request superseded this one
      setItems((cur) => (after ? [...cur, ...page.items] : page.items));
      setCursor(page.next_cursor);
    } catch (err) {
      if (mine === queueRequest.current) setQueueError(err instanceof TwinApiError ? err : new TwinApiError(0, "error", "The queue could not be loaded"));
    } finally {
      if (mine === queueRequest.current) setQueueLoading(false);
    }
  }, [tab, band]);

  useEffect(() => { if (reviewer) void loadQueue(null); }, [reviewer, loadQueue, queueVersion]);

  // ---- the proposal under review ---------------------------------------------------------------------------------
  const [proposal, setProposal] = useState<Proposal | null>(null);
  const [proposalError, setProposalError] = useState<TwinApiError | null>(null);
  const [proposalVersion, setProposalVersion] = useState(0);
  useEffect(() => {
    if (!reviewer || !proposalId) { setProposal(null); setProposalError(null); return; }
    let alive = true;
    setProposalError(null);
    setProposal((cur) => (cur?.proposal_uid === proposalId ? cur : null));
    twinApi.proposal(proposalId).then((p) => { if (alive) setProposal(p); }).catch((err) => {
      if (alive) setProposalError(err instanceof TwinApiError ? err : new TwinApiError(0, "error", "The proposal could not be loaded"));
    });
    return () => { alive = false; };
  }, [reviewer, proposalId, proposalVersion]);

  // ---- the map ---------------------------------------------------------------------------------------------------
  const [assets, setAssets] = useState<Feature[]>([]);
  const [mapNote, setMapNote] = useState<string | null>(null);
  const [assetVersion, setAssetVersion] = useState(0);
  const viewport = useRef<{ bbox: Bbox; km2: number } | null>(null);
  const assetRequest = useRef(0);
  const loadAssets = useCallback(async () => {
    const v = viewport.current;
    if (!v) return;
    if (v.km2 > MAX_VIEW_KM2) { setAssets([]); setMapNote("Zoom in to load building identities."); return; }
    const mine = ++assetRequest.current;
    try {
      const page = await twinApi.assetsInBbox(v.bbox);
      if (mine !== assetRequest.current) return;
      setAssets(page.features);
      setMapNote(page.next_cursor ? `Showing the first ${page.features.length} buildings in view; zoom in for the rest.` : null);
    } catch (err) {
      if (mine === assetRequest.current) setMapNote(err instanceof TwinApiError && err.unavailable ? "Buildings could not be loaded; the identity service is not answering." : "Buildings could not be loaded.");
    }
  }, []);
  const onViewport = useCallback((bbox: Bbox, km2: number) => { viewport.current = { bbox, km2 }; void loadAssets(); }, [loadAssets]);
  useEffect(() => { void loadAssets(); }, [assetVersion, loadAssets]);

  const [selectedGeometry, setSelectedGeometry] = useState<Bbox | null>(null);
  const focus = useMemo<Bbox | null>(() => {
    if (proposal) return boundsOf([proposal.a.geometry, proposal.b.geometry]);
    return selectedGeometry;
  }, [proposal, selectedGeometry]);

  // ---- selection (always by wsp_id) --------------------------------------------------------------------------------
  const [panel, setPanel] = useState<PanelTab>("evidence");
  const selectAsset = useCallback((id: string) => { navigate({ wsp: id }, true); setPanel("identity"); }, []);
  const selectProposal = useCallback((uid: string) => { navigate({ proposal: uid, wsp: null }); setPanel("evidence"); }, []);
  useEffect(() => { if (wspId && !proposalId) setPanel("identity"); }, [wspId, proposalId]);
  useEffect(() => {
    if (!wspId || proposal) return;
    const known = assets.find((a) => a.wsp_id === wspId);
    if (known) { setSelectedGeometry(boundsOf([known.geometry])); return; }
    let alive = true;
    twinApi.asset(wspId).then((a) => { if (alive && a.geometry) setSelectedGeometry(boundsOf([a.geometry])); }).catch(() => undefined);
    return () => { alive = false; };
  }, [wspId, proposal, assets]);

  const onDecided = useCallback(() => {
    setQueueVersion((n) => n + 1);
    setProposalVersion((n) => n + 1);
    setAssetVersion((n) => n + 1);
  }, []);

  // ---- render ----------------------------------------------------------------------------------------------------
  if (fatal) {
    return (
      <Shell me={null}>
        <div className="grid h-full place-items-center p-6" data-testid="workbench-error">
          <div className="max-w-md">
            <ErrorNote title={fatal.unavailable ? "The identity service is not available" : "Identity review could not be opened"}
              message={fatal.message} requestId={fatal.requestId} onRetry={() => setBootAttempt((n) => n + 1)} />
          </div>
        </div>
      </Shell>
    );
  }
  if (!me) {
    return <Shell me={null}><div className="grid h-full place-items-center" data-testid="workbench-loading"><Spinner label="Opening identity review…" /></div></Shell>;
  }

  return (
    <Shell me={me}>
      <div className="grid h-full min-h-0 grid-cols-1 lg:grid-cols-[19rem,minmax(0,1fr),26rem]">
        <aside className="min-h-0 border-r border-wire-800 bg-ink-900 max-lg:max-h-[35vh]" aria-label="Review queue">
          {reviewer ? (
            queueError
              ? <div className="p-3"><ErrorNote title="The review queue could not be loaded" message={queueError.message} requestId={queueError.requestId}
                  onRetry={() => setQueueVersion((n) => n + 1)} /></div>
              : <ReviewQueue tab={tab} onTab={(t) => { setItems([]); setTab(t); }} items={items} summary={summary} loading={queueLoading}
                  hasMore={!!cursor} onMore={() => void loadQueue(cursor)} selected={proposalId} onSelect={selectProposal}
                  band={band} onBand={(b) => { setItems([]); setBand(b); }} />
          ) : (
            <div className="p-4 text-sm" role="note" data-testid="not-a-reviewer">
              <div className="font-semibold text-slate-100">Review is limited to Weespas staff</div>
              <p className="mt-2 leading-relaxed text-slate-400">
                Your account ({me.role}) can look up building identities on the map. The review queue, the matching
                evidence and identity decisions are available to Weespas staff reviewers only.
              </p>
            </div>
          )}
        </aside>

        <main className="relative flex min-h-0 flex-col">
          <div className="relative min-h-[16rem] flex-1">
            <Suspense fallback={<div className="grid h-full place-items-center"><Spinner label="Loading the map…" /></div>}>
              <IdentityMap assets={assets} selectedWspId={wspId} proposal={proposal} focus={focus} onSelect={selectAsset} onViewport={onViewport} />
            </Suspense>
            <div className="pointer-events-none absolute left-3 top-3 flex flex-col gap-1 text-[10px] text-slate-300">
              <span><span className="mr-1 inline-block h-2 w-3 border border-signal-amber bg-signal-amber/30 align-middle" />A — {proposal?.a.kind === "asset" ? "identity" : "candidate (no identity)"}</span>
              <span><span className="mr-1 inline-block h-2 w-3 border border-[#22d3ee] bg-[#22d3ee]/30 align-middle" />B — permanent identity</span>
              <span><span className="mr-1 inline-block h-2 w-3 border border-wire-500 bg-wire-600/40 align-middle" />other identities</span>
            </div>
            {mapNote && <div className="absolute bottom-3 left-3 rounded bg-ink-950/90 px-2 py-1 text-xs text-slate-300" role="status">{mapNote}</div>}
          </div>
          <div className="max-h-32 overflow-y-auto border-t border-wire-800 bg-ink-900 px-3 py-2" data-testid="buildings-in-view">
            <div className="mb-1 text-[10px] uppercase tracking-[0.25em] text-slate-500">Buildings in view ({assets.length}) — selected by permanent identity</div>
            <div className="flex flex-wrap gap-1">
              {assets.map((a) => (
                <button key={a.wsp_id} type="button" onClick={() => selectAsset(a.wsp_id)} data-testid="building" data-wsp={a.wsp_id}
                  aria-pressed={a.wsp_id === wspId} title={`${a.wsp_id} · ${a.status}`}
                  className={`rounded border px-1.5 py-0.5 text-[10px] ${a.wsp_id === wspId ? "border-white text-white" : "border-wire-700 text-slate-400 hover:border-[#22d3ee] hover:text-slate-100"}`}>
                  {a.wsp_id.slice(-10)}
                </button>
              ))}
              {assets.length === 0 && <span className="text-xs text-slate-500">No building identity in this view.</span>}
            </div>
          </div>
        </main>

        <aside className="flex min-h-0 flex-col border-l border-wire-800 bg-ink-900" aria-label="Details">
          <div className="flex border-b border-wire-800 text-xs" role="tablist">
            {reviewer && (
              <button role="tab" aria-selected={panel === "evidence"} type="button" onClick={() => setPanel("evidence")} data-testid="tab-evidence"
                className={`flex-1 px-3 py-2 uppercase tracking-widest ${panel === "evidence" ? "border-b-2 border-[#22d3ee] text-[#22d3ee]" : "text-slate-500 hover:text-slate-300"}`}>
                Evidence &amp; decision
              </button>
            )}
            <button role="tab" aria-selected={panel === "identity" || !reviewer} type="button" onClick={() => setPanel("identity")} data-testid="tab-identity"
              className={`flex-1 px-3 py-2 uppercase tracking-widest ${panel === "identity" || !reviewer ? "border-b-2 border-[#22d3ee] text-[#22d3ee]" : "text-slate-500 hover:text-slate-300"}`}>
              Identity
            </button>
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto p-3">
            {reviewer && panel === "evidence" && (
              proposalError
                ? <ErrorNote title={proposalError.status === 404 ? "This proposal does not exist" : "The proposal could not be loaded"} message={proposalError.message}
                    requestId={proposalError.requestId} onRetry={proposalError.unavailable ? () => setProposalVersion((n) => n + 1) : undefined} />
                : !proposalId ? <p className="text-sm text-slate-400" data-testid="no-proposal">Select an item of the queue to see its evidence.</p>
                  : !proposal ? <Spinner label="Loading the evidence…" />
                    : (
                      <>
                        <EvidencePanel proposal={proposal} />
                        <Section title="Identities involved">
                          <div className="flex flex-col gap-1">
                            {[proposal.a.wsp_id, proposal.b.wsp_id].filter((w): w is string => !!w).map((w) => (
                              <button key={w} type="button" onClick={() => selectAsset(w)} data-testid="open-identity" data-wsp={w}
                                className="break-all text-left text-xs text-[#22d3ee] underline decoration-dotted hover:brightness-125">{w}</button>
                            ))}
                          </div>
                        </Section>
                        {proposal.state === "open" && (
                          <Section title="Record a decision">
                            <DecisionForm key={proposal.proposal_uid + proposal.evidence_fingerprint} proposal={proposal} onDecided={onDecided} onShowAsset={selectAsset} />
                          </Section>
                        )}
                        {proposal.decisions.length > 0 && (
                          <Section title={`Decision history (${proposal.decisions.length})`}>
                            <ol className="space-y-1" data-testid="proposal-decisions">
                              {proposal.decisions.map((d) => (
                                <li key={d.request_uid} className="rounded border border-wire-800 px-2 py-1 text-[11px] leading-snug" data-status={d.status} data-outcome={d.outcome}>
                                  <span className="text-slate-200">{d.outcome.replace(/_/g, " ")}</span>{" "}
                                  <Chip tone={d.status === "applied" ? "green" : d.status === "refused" ? "amber" : "neutral"}>{d.status}</Chip>
                                  <div className="text-slate-400">“{d.reason}” — {d.reviewer_subject} ({d.reviewer_role})</div>
                                  {d.refusal && <div className="text-signal-amber">{d.refusal}</div>}
                                </li>
                              ))}
                            </ol>
                          </Section>
                        )}
                      </>
                    )
            )}
            {(panel === "identity" || !reviewer) && (
              wspId
                ? <AssetPanel wspId={wspId} isReviewer={reviewer} refresh={assetVersion} onSelect={selectAsset} />
                : <p className="text-sm text-slate-400" data-testid="no-identity">Select a building on the map to see its permanent identity.</p>
            )}
          </div>
        </aside>
      </div>
    </Shell>
  );
}

function Shell({ me, children }: { me: Me | null; children: React.ReactNode }) {
  return (
    <div className="flex h-screen w-screen flex-col bg-ink-950 font-mono text-slate-200" data-testid="identity-workbench">
      <header className="flex items-center gap-3 border-b border-wire-800 px-4 py-2">
        <button type="button" onClick={() => navigate({ view: "map" })} className="text-xs text-slate-400 hover:text-white" data-testid="back-to-map">
          ← City workspace
        </button>
        <div>
          <div className="text-[10px] uppercase tracking-[0.3em] text-slate-500">digital twin / permanent identity</div>
          <h1 className="text-sm font-semibold tracking-tight text-slate-100">Identity review</h1>
        </div>
        <button type="button" onClick={() => navigate({ view: "3d" })} className="text-xs text-slate-400 hover:text-white" data-testid="open-3d-view">
          3D city model →
        </button>
        {me && (
          <div className="ml-auto flex items-center gap-2 text-[11px] text-slate-400" data-testid="session">
            <Chip tone={me.is_reviewer ? statusTone("active") : "neutral"}>{me.is_reviewer ? "Reviewer" : "Read only"}</Chip>
            <span data-testid="session-role">{me.role}</span>
          </div>
        )}
      </header>
      <div className="min-h-0 flex-1">{children}</div>
    </div>
  );
}
