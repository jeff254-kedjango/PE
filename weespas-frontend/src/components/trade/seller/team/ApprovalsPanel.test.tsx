// ApprovalsPanel: list, detail, approve / reject, cancel — controls from the backend's introspection, the decision the backend's.
import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, fireEvent, waitFor, within } from "@testing-library/react";

vi.mock("../../../../api/governance", async (importOriginal) => {
  const { mockGovernanceApi } = await import("../../../../test-utils/governanceMock");
  return mockGovernanceApi(await importOriginal<typeof import("../../../../api/governance")>());
});

const toast = { success: vi.fn(), error: vi.fn(), info: vi.fn() };
vi.mock("../../../../context/ToastContext", () => ({ useToast: () => ({ toast }) }));

import { cancelApproval, decideApproval, getApproval, listShopApprovals } from "../../../../api/governance";
import { MANAGER, SESSION, SHOP, STAFF, approval, refusal, renderTeam } from "../../../../test-utils/governanceHarness";
import ApprovalsPanel from "./ApprovalsPanel";

const mockList = vi.mocked(listShopApprovals);
const mockGet = vi.mocked(getApproval);
const mockDecide = vi.mocked(decideApproval);
const mockCancel = vi.mocked(cancelApproval);

function renderPanel(me: string = MANAGER, canDecide = true) {
  return renderTeam(<ApprovalsPanel session={SESSION} shopId={SHOP} me={me} canDecide={canDecide} />);
}
const rows = () => screen.getAllByTestId("approval-row");
async function openFirst() {
  fireEvent.click((await screen.findAllByTestId("approval-open"))[0]);
  await screen.findByTestId("approval-detail-state");
  return screen.getByTestId("approval-detail");
}

beforeEach(() => {
  vi.resetAllMocks();
  mockList.mockResolvedValue({ shop_id: SHOP, approvals: [approval()] });
  mockGet.mockResolvedValue(approval());
});

describe("ApprovalsPanel — the list", () => {
  it("says it is loading, asks for the pending requests of the shop, and says when none is waiting", async () => {
    let answer: (v: { shop_id: string; approvals: [] }) => void = () => undefined;
    mockList.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
    renderPanel();
    expect(screen.getByRole("status")).toHaveTextContent("Loading requests…");
    expect(mockList).toHaveBeenCalledWith(SESSION, SHOP, { state: "pending", mine: false });
    answer({ shop_id: SHOP, approvals: [] });
    expect(await screen.findByTestId("approvals-empty")).toHaveTextContent("No request is waiting for a decision.");
  });

  it("lists who asked, the permission, the operation and the state", async () => {
    renderPanel();
    await screen.findByTestId("approvals-table");
    expect(rows()[0]).toHaveTextContent(STAFF);
    expect(rows()[0]).toHaveTextContent("inventory.stock.adjust");
    expect(rows()[0]).toHaveTextContent("PATCH /api/v1/listings/l-1/stock");
    expect(rows()[0]).toHaveTextContent("Pending");
  });

  it("the state filter and “only my requests” are the backend’s parameters", async () => {
    renderPanel();
    await screen.findByTestId("approvals-table");
    fireEvent.change(screen.getByTestId("approvals-state"), { target: { value: "used" } });
    await waitFor(() => expect(mockList).toHaveBeenLastCalledWith(SESSION, SHOP, { state: "used", mine: false }));
    fireEvent.click(screen.getByTestId("approvals-mine"));
    await waitFor(() => expect(mockList).toHaveBeenLastCalledWith(SESSION, SHOP, { state: "used", mine: true }));
    fireEvent.change(screen.getByTestId("approvals-state"), { target: { value: "" } });
    await waitFor(() => expect(mockList).toHaveBeenLastCalledWith(SESSION, SHOP, { state: undefined, mine: true }));
  });

  it("offers every state the backend knows, the derived ones included", () => {
    renderPanel();
    const options = Array.from(screen.getByTestId("approvals-state").querySelectorAll("option")).map((o) => o.getAttribute("value"));
    expect(options).toEqual(["", "pending", "approved", "rejected", "cancelled", "voided", "expired", "used"]);
  });

  it.each([
    [404, "not-found", /no role in it/],
    [403, "permission-denied", /Your role does not allow this/],
  ])("shows the backend’s refusal (%i %s) and no list", async (status, code, text) => {
    mockList.mockRejectedValue(refusal(status, code));
    renderPanel();
    const alert = await screen.findByTestId("team-refusal");
    expect(alert).toHaveAttribute("data-code", code);
    expect(alert).toHaveTextContent(text);
    expect(screen.queryByTestId("approvals-table")).not.toBeInTheDocument();
  });
});

describe("ApprovalsPanel — the detail", () => {
  it("reads the request from the backend and shows what was attempted", async () => {
    renderPanel();
    const detail = await openFirst();
    expect(mockGet).toHaveBeenCalledWith(SESSION, SHOP, "ap-1");
    expect(detail).toHaveTextContent("Pending");
    expect(detail).toHaveTextContent(STAFF);
    expect(detail).toHaveTextContent("inventory.stock.adjust");
    expect(detail).toHaveTextContent("PATCH /api/v1/listings/l-1/stock");
    expect(detail).toHaveTextContent('{"delta": -3}');
  });

  it("shows the backend’s refusal when the request cannot be read (404)", async () => {
    mockGet.mockRejectedValue(refusal(404, "not-found"));
    renderPanel();
    fireEvent.click((await screen.findAllByTestId("approval-open"))[0]);
    const alert = await within(screen.getByTestId("approval-detail")).findByTestId("team-refusal");
    expect(alert).toHaveTextContent("Couldn’t load this request.");
    expect(screen.queryByTestId("approval-decide")).not.toBeInTheDocument();
  });

  it("a decided request shows who decided, as which role, and the note — and offers nothing to do", async () => {
    mockGet.mockResolvedValue(approval({ state: "used", decided_by: MANAGER, decided_role: "manager",
      decided_at: "2026-12-06T09:05:00Z", decision_note: "count checked", consumed_at: "2026-12-06T09:06:00Z" }));
    renderPanel();
    const detail = await openFirst();
    expect(detail).toHaveTextContent("Used");
    expect(detail).toHaveTextContent("(Manager)");
    expect(detail).toHaveTextContent("count checked");
    expect(screen.queryByTestId("approval-decide")).not.toBeInTheDocument();
    expect(screen.queryByTestId("approval-cancel")).not.toBeInTheDocument();
  });

  it.each(["approved", "rejected", "cancelled", "voided", "expired"] as const)("a %s request offers no decision and no cancel", async (state) => {
    mockGet.mockResolvedValue(approval({ state }));
    renderPanel();
    await openFirst();
    expect(screen.queryByTestId("approval-decide")).not.toBeInTheDocument();
    expect(screen.queryByTestId("approval-cancel")).not.toBeInTheDocument();
  });
});

describe("ApprovalsPanel — deciding", () => {
  it("Approve sends the decision with the note, says so, and re-reads the requests", async () => {
    mockDecide.mockResolvedValue(approval({ state: "approved" }));
    renderPanel();
    await openFirst();
    fireEvent.change(screen.getByLabelText(/Note/), { target: { value: " count checked " } });
    fireEvent.click(screen.getByTestId("approval-approve"));
    await waitFor(() => expect(mockDecide).toHaveBeenCalledWith(SESSION, SHOP, "ap-1", "approve", "count checked"));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Approved."));
    await waitFor(() => expect(mockList).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(mockGet).toHaveBeenCalledTimes(2));
  });

  it("Reject sends the decision, with no note when none was typed", async () => {
    mockDecide.mockResolvedValue(approval({ state: "rejected" }));
    renderPanel();
    await openFirst();
    fireEvent.click(screen.getByTestId("approval-reject"));
    fireEvent.click(screen.getByTestId("approval-reject-confirm"));
    await waitFor(() => expect(mockDecide).toHaveBeenCalledWith(SESSION, SHOP, "ap-1", "reject", undefined));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Rejected."));
  });

  it("Staff — the backend’s introspection does not allow deciding — get no Approve / Reject, and are told who decides", async () => {
    renderPanel("user-other-staff", false);
    await openFirst();
    expect(screen.queryByTestId("approval-decide")).not.toBeInTheDocument();
    expect(screen.queryByTestId("approval-approve")).not.toBeInTheDocument();
    expect(screen.getByTestId("approval-no-decide")).toHaveTextContent("Your role does not decide requests.");
  });

  it("the requester gets no Approve / Reject on their own request, even with deciding authority", async () => {
    mockList.mockResolvedValue({ shop_id: SHOP, approvals: [approval({ requested_by: MANAGER })] });
    mockGet.mockResolvedValue(approval({ requested_by: MANAGER }));
    renderPanel(MANAGER, true);
    await openFirst();
    expect(screen.queryByTestId("approval-decide")).not.toBeInTheDocument();
    expect(screen.getByTestId("approval-own-note")).toHaveTextContent("someone else");
    expect(screen.getByTestId("approval-cancel")).toBeInTheDocument();
  });

  it.each([
    [403, "self-approval", /You cannot decide your own request/],
    [403, "permission-denied", /Your role does not allow this/],
    [409, "approval-not-pending", /no longer pending/],
    [409, "approval-not-decidable", /can no longer be decided/],
    [410, "approval-expired", /This request has expired/],
    [404, "not-found", /no role in it/],
  ])("shows the backend’s refusal (%i %s) even though Approve was shown, and claims no success", async (status, code, text) => {
    mockDecide.mockRejectedValue(refusal(status, code, { permission: undefined }));
    renderPanel();
    await openFirst();
    fireEvent.click(screen.getByTestId("approval-approve"));
    const alert = await within(screen.getByTestId("approval-detail")).findByTestId("team-refusal");
    expect(alert).toHaveAttribute("data-code", code);
    expect(alert).toHaveTextContent("Nothing was changed.");
    expect(alert).toHaveTextContent(text);
    expect(toast.success).not.toHaveBeenCalled();
  });
});

describe("ApprovalsPanel — cancelling one’s own request", () => {
  beforeEach(() => {
    mockList.mockResolvedValue({ shop_id: SHOP, approvals: [approval()] });
    mockGet.mockResolvedValue(approval());
  });

  it("the requester can cancel their pending request", async () => {
    mockCancel.mockResolvedValue(approval({ state: "cancelled" }));
    renderPanel(STAFF, false);
    await openFirst();
    fireEvent.click(screen.getByTestId("approval-cancel"));
    await waitFor(() => expect(mockCancel).toHaveBeenCalledWith(SESSION, SHOP, "ap-1"));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Request cancelled."));
    expect(mockDecide).not.toHaveBeenCalled();
  });

  it("nobody else is offered Cancel", async () => {
    renderPanel(MANAGER, true);
    await openFirst();
    expect(screen.queryByTestId("approval-cancel")).not.toBeInTheDocument();
  });

  it.each([
    [409, "approval-not-pending", /no longer pending/],
    [404, "not-found", /no role in it/],
  ])("shows the backend’s refusal (%i %s) to a cancel", async (status, code, text) => {
    mockCancel.mockRejectedValue(refusal(status, code));
    renderPanel(STAFF, false);
    await openFirst();
    fireEvent.click(screen.getByTestId("approval-cancel"));
    const alert = await within(screen.getByTestId("approval-detail")).findByTestId("team-refusal");
    expect(alert).toHaveAttribute("data-code", code);
    expect(alert).toHaveTextContent(text);
    expect(toast.success).not.toHaveBeenCalled();
  });
});
