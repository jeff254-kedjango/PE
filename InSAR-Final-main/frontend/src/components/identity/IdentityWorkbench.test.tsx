import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

// The WebGL map cannot run in jsdom: it is replaced by a stand-in that exposes exactly its contract — the assets it
// was given, the selection, and the two callbacks. The real map is exercised in the browser suite (twin/e2e).
vi.mock("./IdentityMap", () => ({
  IdentityMap: (p: { assets: { wsp_id: string }[]; selectedWspId: string | null; onSelect: (id: string) => void; onViewport: (b: number[], km2: number) => void }) => (
    <div data-testid="map-stub" data-selected={p.selectedWspId ?? ""} data-assets={p.assets.map((a) => a.wsp_id).join(",")}>
      <button type="button" onClick={() => p.onViewport([36.80, -1.30, 36.81, -1.29], 0.6)}>report viewport</button>
      <button type="button" onClick={() => p.onViewport([36.0, -2.0, 37.0, -1.0], 12000)}>report wide viewport</button>
      {p.assets.map((a) => <button key={a.wsp_id} type="button" onClick={() => p.onSelect(a.wsp_id)}>pick {a.wsp_id}</button>)}
    </div>
  ),
}));

const api = {
  me: vi.fn(), queue: vi.fn(), decided: vi.fn(), proposal: vi.fn(), assetsInBbox: vi.fn(), asset: vi.fn(), xrefs: vi.fn(), lineage: vi.fn(),
  geometryVersions: vi.fn(), hierarchy: vi.fn(), assetDecisions: vi.fn(), decide: vi.fn(), decision: vi.fn(),
};
vi.mock("../../lib/twinApi", async (orig) => {
  const actual = await orig<typeof import("../../lib/twinApi")>();
  return { ...actual, twinApi: new Proxy({}, { get: (_t, k: string) => (...a: unknown[]) => (api as Record<string, (...x: unknown[]) => unknown>)[k](...a) }) };
});

import { TwinApiError } from "../../lib/twinApi";
import { navigate } from "../../lib/view";
import { IdentityWorkbench } from "./IdentityWorkbench";
import { PROPOSAL_UID, WSP_A, WSP_B, applied, asset, feature, plainUser, proposal, queuePage, reviewer, summary } from "../../test-utils/identityFixtures";

function identityAnswers(wsp = WSP_A, over = {}) {
  api.asset.mockResolvedValue(asset(wsp, over));
  api.xrefs.mockResolvedValue({ items: [{ source_id: "footprints.google_open_buildings", external_id: "srk1:" + "2".repeat(32), source_version: "v3",
    match_method: "m4_candidate_member", review_state: "auto_accepted", valid_from: "2026-11-28T09:00:00Z", valid_to: null, open: true,
    source_native_id: "6GCRPR00+W004", source_name: "Google", licence_verified: false }], next_cursor: null });
  api.lineage.mockResolvedValue({ events: [], successors: [] });
  api.geometryVersions.mockResolvedValue({ versions: [{ version: 1, geometry_sha256: "bb".repeat(32), valid_from: null, valid_to: null,
    recorded_at: "2026-11-28T09:00:00Z", superseded_at: null, current: true, provenance: feature(wsp).provenance, area_m2: 200 }] });
  api.hierarchy.mockResolvedValue({ wsp_id: wsp, kind: "building", parents: [], children: [], restricted_relations: "none", note: "" });
  api.assetDecisions.mockResolvedValue({ decisions: [] });
}

describe("IdentityWorkbench", () => {
  beforeEach(() => {
    Object.values(api).forEach((f) => f.mockReset());
    window.history.replaceState({}, "", "/?view=identity");
    navigate({ view: "identity", proposal: null, wsp: null }, true);
    api.me.mockResolvedValue(reviewer);
    api.queue.mockResolvedValue(queuePage());
    api.decided.mockResolvedValue({ items: [], next_cursor: null });
    api.assetsInBbox.mockResolvedValue({ features: [feature(WSP_A), feature(WSP_B, 0.0003)], count: 2, next_cursor: null });
    api.proposal.mockResolvedValue(proposal());
    identityAnswers();
  });

  it("shows a loading state, then the reviewer's queue", async () => {
    let release: (m: typeof reviewer) => void = () => undefined;
    api.me.mockReturnValue(new Promise((r) => { release = r; }));
    render(<IdentityWorkbench />);
    expect(screen.getByTestId("workbench-loading")).toHaveTextContent("Opening identity review");
    expect(api.queue).not.toHaveBeenCalled();
    release(reviewer);
    expect(await screen.findByTestId("review-queue")).toBeInTheDocument();
    expect(screen.getByTestId("session")).toHaveTextContent("Reviewer");
    expect(await screen.findByRole("tab", { name: /To review \(1\)/ })).toBeInTheDocument();
    const item = await screen.findByTestId("queue-item");
    expect(item).toHaveTextContent("Review band");
    expect(item).toHaveTextContent(WSP_A);
    expect(item).toHaveTextContent("candidate ↔ identity");
    expect(item).not.toHaveTextContent(/match/i);                           // a queue item is never called a match
  });

  it("shows an empty queue as empty, not as an error", async () => {
    api.queue.mockResolvedValue(queuePage([]));
    render(<IdentityWorkbench />);
    expect(await screen.findByTestId("queue-empty")).toHaveTextContent("Nothing is waiting for review");
    expect(screen.getByTestId("no-proposal")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("shows an unavailable service as an error that can be retried", async () => {
    api.me.mockRejectedValueOnce(new TwinApiError(503, "authorization_unavailable", "Authentication is temporarily unavailable", "req-1"));
    render(<IdentityWorkbench />);
    const box = await screen.findByTestId("workbench-error");
    expect(box).toHaveTextContent("The identity service is not available");
    expect(box).toHaveTextContent("req-1");
    expect(screen.queryByTestId("review-queue")).toBeNull();
    await userEvent.setup().click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByTestId("review-queue")).toBeInTheDocument();
  });

  it("offers a signed-in user who is not a reviewer the map and identities only — and asks the API for nothing else", async () => {
    api.me.mockResolvedValue(plainUser);
    const user = userEvent.setup();
    render(<IdentityWorkbench />);
    const note = await screen.findByTestId("not-a-reviewer");
    expect(note).toHaveTextContent("Review is limited to Weespas staff");
    expect(screen.getByTestId("session")).toHaveTextContent("Read only");
    expect(screen.queryByTestId("review-queue")).toBeNull();
    expect(screen.queryByTestId("tab-evidence")).toBeNull();
    expect(screen.queryByTestId("decision-form")).toBeNull();
    expect(api.queue).not.toHaveBeenCalled();
    expect(api.proposal).not.toHaveBeenCalled();
    // a deep link to a proposal does not load it either
    navigate({ proposal: PROPOSAL_UID }, true);
    await user.click(await screen.findByText("report viewport"));
    await user.click(await screen.findByText(`pick ${WSP_A}`));
    expect(await screen.findByTestId("asset-wsp-id")).toHaveTextContent(WSP_A);
    expect(api.proposal).not.toHaveBeenCalled();
    expect(api.assetDecisions).not.toHaveBeenCalled();                       // decision history is for reviewers
    expect(screen.queryByTestId("asset-decisions")).toBeNull();
  });

  it("reports a queue that cannot be loaded without hiding the rest of the workbench", async () => {
    api.queue.mockRejectedValueOnce(new TwinApiError(503, "database_unavailable", "The twin database is not available", "req-2"));
    render(<IdentityWorkbench />);
    expect(await screen.findByText("The review queue could not be loaded")).toBeInTheDocument();
    expect(screen.getByTestId("buildings-in-view")).toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByTestId("queue-item")).toBeInTheDocument();
  });

  it("opens a proposal from the queue with its evidence and keeps it in the URL", async () => {
    const user = userEvent.setup();
    render(<IdentityWorkbench />);
    await user.click(await screen.findByTestId("queue-item"));
    expect(await screen.findByTestId("evidence-panel")).toBeInTheDocument();
    expect(api.proposal).toHaveBeenCalledWith(PROPOSAL_UID);
    expect(window.location.search).toContain(`proposal=${PROPOSAL_UID}`);
    expect(screen.getByTestId("decision-status")).toHaveTextContent("PROPOSAL — not an identity decision");
    expect(screen.getByTestId("decision-form")).toBeInTheDocument();
    expect(screen.getByTestId("queue-item")).toHaveAttribute("aria-current", "true");
  });

  it("selects buildings by permanent identity — from the map, from the list, and through the URL", async () => {
    const user = userEvent.setup();
    render(<IdentityWorkbench />);
    await user.click(await screen.findByText("report viewport"));
    await waitFor(() => expect(screen.getByTestId("map-stub")).toHaveAttribute("data-assets", `${WSP_A},${WSP_B}`));
    expect(api.assetsInBbox).toHaveBeenCalledWith([36.80, -1.30, 36.81, -1.29]);
    const list = screen.getByTestId("buildings-in-view");
    const buttons = within(list).getAllByTestId("building");
    expect(buttons.map((b) => b.getAttribute("data-wsp"))).toEqual([WSP_A, WSP_B]);     // keyed by wsp_id, not by position
    // from the map: the map hands back a wsp_id and nothing else
    identityAnswers(WSP_B);
    await user.click(screen.getByText(`pick ${WSP_B}`));
    expect(await screen.findByTestId("asset-wsp-id")).toHaveTextContent(WSP_B);
    expect(window.location.search).toContain(`wsp=${encodeURIComponent(WSP_B)}`);
    expect(screen.getByTestId("map-stub")).toHaveAttribute("data-selected", WSP_B);
    expect(api.asset).toHaveBeenCalledWith(WSP_B);
    // from the list
    identityAnswers(WSP_A);
    await user.click(within(list).getAllByTestId("building")[0]);
    await waitFor(() => expect(screen.getByTestId("asset-wsp-id")).toHaveTextContent(WSP_A));
    expect(within(list).getAllByTestId("building")[0]).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByTestId("asset-status")).toHaveTextContent("active");
    expect(screen.getByTestId("asset-xrefs")).toHaveTextContent("release v3");
  });

  it("does not ask for buildings over an area larger than the API's bound", async () => {
    const user = userEvent.setup();
    render(<IdentityWorkbench />);
    await user.click(await screen.findByText("report wide viewport"));
    expect(await screen.findByText("Zoom in to load building identities.")).toBeInTheDocument();
    expect(api.assetsInBbox).not.toHaveBeenCalled();
  });

  it("after a confirmed decision shows the new state of the proposal, the queue and the identity", async () => {
    const user = userEvent.setup();
    api.decide.mockResolvedValue(applied());
    render(<IdentityWorkbench />);
    await user.click(await screen.findByTestId("queue-item"));
    await screen.findByTestId("decision-form");
    await user.click(screen.getByLabelText(/Same building/));
    await user.type(screen.getByTestId("decision-reason"), "one house");
    await user.click(screen.getByTestId("decision-review"));
    // what the API answers once the decision is applied
    api.queue.mockResolvedValue(queuePage([]));
    api.proposal.mockResolvedValue(proposal({
      state: "adjudicated", adjudicated_outcome: "same", decided_at: "2026-11-28T10:05:00Z", allowed_outcomes: [],
      decisions: [{ request_uid: "r-1", proposal_uid: PROPOSAL_UID, outcome: "same", merge_kind: null, reason: "one house", reviewer_subject: "weespas-user-0042",
        reviewer_role: "staff", submitted_at: "2026-11-28T10:05:00Z", status: "applied", refusal: null, decided_at: "2026-11-28T10:05:00Z",
        adjudication_uid: "a-1", evidence_fingerprint: proposal().evidence_fingerprint, effects: {} }] }));
    api.lineage.mockResolvedValue({ events: [{ event_uid: "e-1", event_type: "source_reference_added", change_class: "administrative_correction",
      effective_date: null, recorded_at: "2026-11-28T10:05:00Z", actor_subject: "weespas-user-0042", adjudication_request_uid: "r-1",
      reason: "one house", from: [WSP_A], to: [WSP_A] }], successors: [] });
    api.assetDecisions.mockResolvedValue({ decisions: [{ request_uid: "r-1", proposal_uid: PROPOSAL_UID, outcome: "same", merge_kind: null, reason: "one house",
      reviewer_subject: "weespas-user-0042", reviewer_role: "staff", submitted_at: "2026-11-28T10:05:00Z", status: "applied", refusal: null,
      decided_at: "2026-11-28T10:05:00Z", adjudication_uid: "a-1", evidence_fingerprint: "x", effects: {} }] });
    await user.click(screen.getByTestId("decision-confirm-button"));
    // the proposal is now a decision, the form is gone, the queue is empty
    await waitFor(() => expect(screen.getByTestId("decision-status")).toHaveTextContent("DECIDED — Same building"));
    expect(screen.queryByTestId("decision-form")).toBeNull();
    expect(await screen.findByTestId("queue-empty")).toBeInTheDocument();
    expect(screen.getByTestId("proposal-decisions")).toHaveTextContent("one house");
    // the identity view shows the lineage and the decision history
    await user.click(screen.getByTestId("open-identity"));
    expect(await screen.findByTestId("asset-wsp-id")).toHaveTextContent(WSP_A);
    expect(screen.getByTestId("asset-lineage")).toHaveTextContent("source reference added");
    expect(screen.getByTestId("asset-lineage")).toHaveTextContent("by weespas-user-0042");
    expect(screen.getByTestId("asset-decisions")).toHaveTextContent("Same building");
  });

  it("revisits decisions on the Decided tab", async () => {
    const user = userEvent.setup();
    api.decided.mockResolvedValue({ items: [summary({ state: "adjudicated", adjudicated_outcome: "different" })], next_cursor: null });
    render(<IdentityWorkbench />);
    await user.click(await screen.findByRole("tab", { name: "Decided" }));
    const item = await screen.findByTestId("queue-item");
    expect(item).toHaveTextContent("Decided: Different buildings");
    expect(api.decided).toHaveBeenCalled();
  });

  it("shows where an identity that has ended leads, and follows it by wsp_id", async () => {
    const user = userEvent.setup();
    navigate({ wsp: WSP_A }, true);
    identityAnswers(WSP_A, { status: "split", identity: { ...asset(WSP_A).identity, status: "split", valid_to: "2026-06-30",
      successors: [{ wsp_id: WSP_B, status: "active", via: "split", depth: 1 }], current: [WSP_B] } });
    render(<IdentityWorkbench />);
    const box = await screen.findByTestId("asset-successors");
    expect(box).toHaveTextContent("has ended and is never reused");
    expect(screen.getByTestId("asset-status")).toHaveTextContent("split");
    identityAnswers(WSP_B);
    await user.click(within(box).getByRole("button", { name: WSP_B }));
    await waitFor(() => expect(screen.getByTestId("asset-wsp-id")).toHaveTextContent(WSP_B));
  });
  it("says that dwelling records are withheld only to a session that was told so", async () => {
    // WS1.b: the API no longer tells other sessions whether a building has dwelling records
    navigate({ wsp: WSP_A }, true);
    identityAnswers(WSP_A);
    api.hierarchy.mockResolvedValue({ wsp_id: WSP_A, kind: "building", parents: [], children: [], restricted_relations: "not_disclosed", note: "" });
    const first = render(<IdentityWorkbench />);
    await screen.findByTestId("asset-wsp-id");
    await waitFor(() => expect(api.hierarchy).toHaveBeenCalled());
    expect(screen.queryByText(/Dwelling records exist/)).toBeNull();
    expect(screen.queryByTestId("asset-hierarchy")).toBeNull();
    first.unmount();
    api.hierarchy.mockResolvedValue({ wsp_id: WSP_A, kind: "building", parents: [], children: [], restricted_relations: "withheld", note: "" });
    render(<IdentityWorkbench />);
    expect(await screen.findByText(/Dwelling records exist and are restricted/)).toBeInTheDocument();
  });
});
