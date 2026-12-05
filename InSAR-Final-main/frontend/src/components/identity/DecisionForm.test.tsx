import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

const decide = vi.fn();
const decision = vi.fn();
vi.mock("../../lib/twinApi", async (orig) => {
  const actual = await orig<typeof import("../../lib/twinApi")>();
  return { ...actual, twinApi: { ...actual.twinApi, decide: (...a: unknown[]) => decide(...a), decision: (...a: unknown[]) => decision(...a) } };
});

import { TwinApiError } from "../../lib/twinApi";
import { DecisionForm } from "./DecisionForm";
import { FINGERPRINT, PROPOSAL_UID, WSP_A, applied, proposal } from "../../test-utils/identityFixtures";

function setup(p = proposal()) {
  const onDecided = vi.fn(), onShowAsset = vi.fn();
  render(<DecisionForm proposal={p} onDecided={onDecided} onShowAsset={onShowAsset} />);
  return { user: userEvent.setup(), onDecided, onShowAsset };
}

describe("DecisionForm", () => {
  beforeEach(() => { decide.mockReset(); decision.mockReset(); });

  it("offers the five outcomes of a candidate–identity proposal", () => {
    setup();
    expect(screen.getAllByRole("radio").map((r) => (r as HTMLInputElement).value)).toEqual(
      ["same", "different", "split", "merge:physical_merge", "not_a_building"]);
    expect(screen.getByTestId("decision-review")).toBeDisabled();           // nothing chosen yet
  });

  it("needs an outcome and a reason, and sends nothing before the reviewer confirms", async () => {
    const { user, onDecided } = setup();
    await user.click(screen.getByLabelText(/Same building/));
    await user.click(screen.getByTestId("decision-review"));
    expect(screen.getByTestId("decision-problem")).toHaveTextContent("Give the reason");
    expect(screen.queryByTestId("decision-confirm")).toBeNull();
    await user.type(screen.getByTestId("decision-reason"), "one house, seen on site");
    await user.click(screen.getByTestId("decision-review"));
    const confirm = screen.getByTestId("decision-confirm");
    expect(confirm).toHaveTextContent("Confirm: Same building");
    expect(confirm).toHaveTextContent("authoritative identity decision");
    expect(confirm).toHaveTextContent("one house, seen on site");
    expect(decide).not.toHaveBeenCalled();                                   // reviewing is not deciding
    // "Back" returns to editing without sending anything
    await user.click(screen.getByRole("button", { name: "Back" }));
    expect(screen.queryByTestId("decision-confirm")).toBeNull();
    expect(decide).not.toHaveBeenCalled();
    expect(onDecided).not.toHaveBeenCalled();
  });

  it("files the confirmed decision bound to the evidence and shows the resulting identity", async () => {
    decide.mockResolvedValue(applied());
    const { user, onDecided, onShowAsset } = setup();
    await user.click(screen.getByLabelText(/Same building/));
    await user.type(screen.getByTestId("decision-reason"), "  one house  ");
    await user.click(screen.getByTestId("decision-review"));
    await user.click(screen.getByTestId("decision-confirm-button"));
    await screen.findByTestId("decision-success");
    expect(decide).toHaveBeenCalledTimes(1);
    const [uid, input, key] = decide.mock.calls[0];
    expect(uid).toBe(PROPOSAL_UID);
    expect(input).toEqual({ outcome: "same", merge_kind: undefined, reason: "one house", evidence_fingerprint: FINGERPRINT });
    expect(key).toMatch(/^[A-Za-z0-9._:-]{8,200}$/);
    expect(screen.getByTestId("decision-success")).toHaveTextContent("Decision recorded — Same building");
    expect(onDecided).toHaveBeenCalledWith(expect.objectContaining({ status: "applied" }));
    await user.click(screen.getByTestId("result-asset"));
    expect(onShowAsset).toHaveBeenCalledWith(WSP_A);                         // the result is addressed by wsp_id
  });

  it("retries the same decision with the same idempotency key and a changed decision with a new one", async () => {
    decide.mockRejectedValueOnce(new TwinApiError(503, "database_unavailable", "The twin database is not available", "req-9"));
    const { user } = setup();
    await user.click(screen.getByLabelText(/Different buildings/));
    await user.type(screen.getByTestId("decision-reason"), "two houses");
    await user.click(screen.getByTestId("decision-review"));
    await user.click(screen.getByTestId("decision-confirm-button"));
    expect(await screen.findByRole("alert")).toHaveTextContent("The decision was not recorded");
    expect(screen.getByRole("alert")).toHaveTextContent("req-9");
    decide.mockResolvedValueOnce(applied({ outcome: "different", affected_wsp_ids: [] }));
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await screen.findByTestId("decision-success");
    expect(decide).toHaveBeenCalledTimes(2);
    expect(decide.mock.calls[1][2]).toBe(decide.mock.calls[0][2]);           // one decision, one key
  });

  it("uses another key once what is decided changes", async () => {
    decide.mockRejectedValueOnce(new TwinApiError(503, "database_unavailable", "unavailable"));
    const { user } = setup();
    await user.click(screen.getByLabelText(/Different buildings/));
    await user.type(screen.getByTestId("decision-reason"), "two houses");
    await user.click(screen.getByTestId("decision-review"));
    await user.click(screen.getByTestId("decision-confirm-button"));
    await screen.findByRole("alert");
    await user.click(screen.getByRole("button", { name: "Change the decision" }));
    await user.click(screen.getByLabelText(/Same building/));
    decide.mockResolvedValueOnce(applied());
    await user.click(screen.getByTestId("decision-review"));
    await user.click(screen.getByTestId("decision-confirm-button"));
    await screen.findByTestId("decision-success");
    expect(decide.mock.calls[1][1].outcome).toBe("same");
    expect(decide.mock.calls[1][2]).not.toBe(decide.mock.calls[0][2]);
  });

  it("shows a refusal of the registry as a refusal, with its reason, and reports no success", async () => {
    decide.mockRejectedValue(new TwinApiError(409, "decision_refused", "twin adjudication: this evidence was already adjudicated as 'same'", "req-3",
      { decision: applied({ status: "refused", refusal: "twin adjudication: this evidence was already adjudicated as 'same'", affected_wsp_ids: [] }) }));
    const { user, onDecided } = setup();
    await user.click(screen.getByLabelText(/Different buildings/));
    await user.type(screen.getByTestId("decision-reason"), "two houses");
    await user.click(screen.getByTestId("decision-review"));
    await user.click(screen.getByTestId("decision-confirm-button"));
    const refused = await screen.findByTestId("decision-refused");
    expect(refused).toHaveTextContent("already adjudicated as 'same'");
    expect(refused).toHaveTextContent("Nothing was changed");
    expect(screen.queryByTestId("decision-success")).toBeNull();
    expect(onDecided).not.toHaveBeenCalled();
  });

  it("tells a session that may not decide, and one whose evidence went stale, what happened", async () => {
    decide.mockRejectedValueOnce(new TwinApiError(403, "forbidden", "Identity review is limited to Weespas staff", "req-4"));
    const { user } = setup();
    await user.click(screen.getByLabelText(/Same building/));
    await user.type(screen.getByTestId("decision-reason"), "one house");
    await user.click(screen.getByTestId("decision-review"));
    await user.click(screen.getByTestId("decision-confirm-button"));
    expect(await screen.findByRole("alert")).toHaveTextContent("You are not allowed to record this decision");
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();   // retrying a refusal of permission is pointless
    decide.mockRejectedValueOnce(new TwinApiError(409, "stale_evidence", "other evidence", "req-5"));
    await user.click(screen.getByRole("button", { name: "Change the decision" }));
    await user.click(screen.getByTestId("decision-review"));
    await user.click(screen.getByTestId("decision-confirm-button"));
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("The evidence changed while you were looking at it"));
    expect(screen.getByRole("alert")).toHaveTextContent("Reload the proposal");
  });

  it("waits for a decision that is filed but not yet applied", async () => {
    decide.mockResolvedValue(applied({ status: "pending", adjudication_uid: null, decided_at: null, affected_wsp_ids: [] }));
    decision.mockResolvedValue(applied());
    const { user, onDecided } = setup();
    await user.click(screen.getByLabelText(/Same building/));
    await user.type(screen.getByTestId("decision-reason"), "one house");
    await user.click(screen.getByTestId("decision-review"));
    await user.click(screen.getByTestId("decision-confirm-button"));
    expect(await screen.findByTestId("decision-pending")).toHaveTextContent("filed and waits to be applied");
    expect(onDecided).not.toHaveBeenCalled();                                // pending is not success
    await screen.findByTestId("decision-success", {}, { timeout: 4000 });
    expect(onDecided).toHaveBeenCalledTimes(1);
  });

  it("builds the split and the not-a-building payloads from what the reviewer selects", async () => {
    decide.mockResolvedValue(applied({ outcome: "split" }));
    const { user } = setup();
    await user.click(screen.getByLabelText(/Split into several buildings/));
    await user.type(screen.getByTestId("decision-reason"), "two houses under one outline");
    await user.click(screen.getByTestId("decision-review"));
    expect(screen.getByTestId("decision-problem")).toHaveTextContent("at least two candidates");
    const boxes = screen.getAllByRole("checkbox");
    expect(boxes).toHaveLength(2);
    await user.click(boxes[1]);
    await user.click(screen.getByTestId("decision-review"));
    await user.click(screen.getByTestId("decision-confirm-button"));
    await screen.findByTestId("decision-success");
    expect(decide.mock.calls[0][1].payload).toEqual({ children: [
      { processing_run_id: "m4run-0123456789abcdef", candidate_id: "m4cand:0123456789ab:0123456789abcdef0123" },
      { processing_run_id: "m4run-0123456789abcdef", candidate_id: "m4cand:0123456789ab:ffffffffffffffffffff" }] });
  });

  it("sends applies_to for not_a_building and offers only the proposal's own subjects", async () => {
    decide.mockResolvedValue(applied({ outcome: "not_a_building", affected_wsp_ids: [] }));
    const { user } = setup();
    await user.click(screen.getByLabelText(/Not a building/));
    const select = screen.getByLabelText(/What is not a building/) as HTMLSelectElement;
    expect(Array.from(select.options).map((o) => o.value)).toEqual(["candidate", WSP_A]);
    await user.selectOptions(select, WSP_A);
    await user.type(screen.getByTestId("decision-reason"), "a water tank");
    await user.click(screen.getByTestId("decision-review"));
    await user.click(screen.getByTestId("decision-confirm-button"));
    await screen.findByTestId("decision-success");
    expect(decide.mock.calls[0][1]).toMatchObject({ outcome: "not_a_building", payload: { applies_to: WSP_A } });
  });

  it("builds a physical merge from the identities and the date the reviewer gives, and nothing without them", async () => {
    // WS1.b: the one outcome no interface test ever submitted
    decide.mockResolvedValue(applied({ outcome: "merge", merge_kind: "physical_merge" }));
    const WSP_B = "wsp:building:01M8HR6FWM27TH6T93MWHCHKDD";
    const { user } = setup(proposal({ related_open_assets: [
      { wsp_id: WSP_A, band: "review_band", score: 0.7, proposal_uid: PROPOSAL_UID },
      { wsp_id: WSP_B, band: "review_band", score: 0.7, proposal_uid: "22222222-2222-4222-8222-222222222222" }] }));
    await user.click(screen.getByLabelText(/Physically merged into one new building/));
    await user.type(screen.getByTestId("decision-reason"), "two houses were joined");
    await user.click(screen.getByTestId("decision-review"));
    expect(screen.getByTestId("decision-problem")).toHaveTextContent("at least two identities and the date of the change");
    const boxes = screen.getAllByRole("checkbox") as HTMLInputElement[];
    expect(boxes).toHaveLength(2);                                          // the identities of this evidence — no free-text identifier
    for (const box of boxes) if (!box.checked) await user.click(box);
    await user.click(screen.getByTestId("decision-review"));
    expect(screen.getByTestId("decision-problem")).toHaveTextContent("date of the change");          // still no date
    await user.type(screen.getByLabelText(/Date of the change/), "2026-09-01");
    await user.click(screen.getByTestId("decision-review"));
    expect(decide).not.toHaveBeenCalled();                                  // nothing is sent before the confirmation
    await user.click(screen.getByTestId("decision-confirm-button"));
    await screen.findByTestId("decision-success");
    expect(decide.mock.calls[0][1]).toMatchObject({ outcome: "merge", merge_kind: "physical_merge", evidence_fingerprint: FINGERPRINT });
    expect([...(decide.mock.calls[0][1].payload.merged_wsp_ids as string[])].sort()).toEqual([WSP_A, WSP_B].sort());
    expect(decide.mock.calls[0][1].payload.effective_date).toBe("2026-09-01");
  });

  it("records 'different' with no payload at all", async () => {
    decide.mockResolvedValue(applied({ outcome: "different", affected_wsp_ids: [] }));
    const { user } = setup();
    await user.click(screen.getByLabelText(/Different buildings/));
    await user.type(screen.getByTestId("decision-reason"), "two separate houses");
    await user.click(screen.getByTestId("decision-review"));
    await user.click(screen.getByTestId("decision-confirm-button"));
    await screen.findByTestId("decision-success");
    expect(decide.mock.calls[0][1]).toEqual({ outcome: "different", merge_kind: undefined, reason: "two separate houses",
      evidence_fingerprint: FINGERPRINT });
  });

  it("shows an outcome the API reports as not authorised, with the reason, and does not let it be chosen", async () => {
    const reason = "not authorised: who may record this and whether a second person must confirm are open Owner decisions (OD-6, OD-16)";
    const p = proposal();
    const { user } = setup(proposal({
      allowed_outcomes: p.allowed_outcomes.map((o) => (o.outcome === "split" || o.merge_kind === "physical_merge")
        ? { ...o, authorised: false, not_authorised_reason: reason } : { ...o, authorised: true }),
    }));
    const radios = screen.getAllByRole("radio") as HTMLInputElement[];
    expect(radios.map((r) => [r.value, r.disabled])).toEqual(
      [["same", false], ["different", false], ["split", true], ["merge:physical_merge", true], ["not_a_building", false]]);
    expect(screen.getByTestId("outcome-not-authorised-split")).toHaveTextContent("OD-6, OD-16");
    expect(screen.getByTestId("outcome-not-authorised-merge:physical_merge")).toHaveTextContent("Not available");
    await user.click(radios[2]);                                             // a disabled outcome is not selectable
    expect(radios[2].checked).toBe(false);
    expect(screen.getByTestId("decision-review")).toBeDisabled();
    expect(decide).not.toHaveBeenCalled();
    await user.click(screen.getByLabelText(/Same building/));                // the ordinary outcomes still are
    expect(screen.getByTestId("decision-review")).not.toBeDisabled();
  });

  it("renders nothing to decide for a proposal that is not open", () => {
    setup(proposal({ state: "adjudicated", allowed_outcomes: [] }));
    expect(screen.queryByTestId("decision-form")).toBeNull();
  });
});
