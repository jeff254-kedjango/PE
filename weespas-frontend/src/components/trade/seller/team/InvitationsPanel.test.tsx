// InvitationsPanel: the Owner's list of invitations and withdrawing a pending one.
import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, fireEvent, waitFor, within } from "@testing-library/react";

vi.mock("../../../../api/governance", async (importOriginal) => {
  const { mockGovernanceApi } = await import("../../../../test-utils/governanceMock");
  return mockGovernanceApi(await importOriginal<typeof import("../../../../api/governance")>());
});

const toast = { success: vi.fn(), error: vi.fn(), info: vi.fn() };
vi.mock("../../../../context/ToastContext", () => ({ useToast: () => ({ toast }) }));

import { listBusinessInvitations, revokeInvitation } from "../../../../api/governance";
import { BUSINESS, SESSION, SHOP, STAFF, invitation, refusal, renderTeam } from "../../../../test-utils/governanceHarness";
import InvitationsPanel from "./InvitationsPanel";

const mockList = vi.mocked(listBusinessInvitations);
const mockRevoke = vi.mocked(revokeInvitation);
const SHOPS = [{ shop_id: SHOP, name: "Mama Mboga Kiambu" }];
const PROFILES = [{ key: "cashier", title: "Cashier", permissions: [] }];

function renderPanel(canRevoke = true) {
  return renderTeam(
    <InvitationsPanel session={SESSION} businessId={BUSINESS} shops={SHOPS} profiles={PROFILES} canRevoke={canRevoke} />,
  );
}
const rows = () => screen.getAllByTestId("invitation-row");

beforeEach(() => {
  vi.resetAllMocks();
  mockList.mockResolvedValue({ invitations: [invitation(), invitation({ invitation_id: "inv-10", role: "manager",
    duty_profile: null, invitee_user_uuid: "user-m2", shop_id: SHOP })] });
});

describe("InvitationsPanel", () => {
  it("says it is loading, then asks for the pending invitations first", async () => {
    let answer: (v: { invitations: [] }) => void = () => undefined;
    mockList.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
    renderPanel();
    expect(screen.getByRole("status")).toHaveTextContent("Loading invitations…");
    expect(mockList).toHaveBeenCalledWith(SESSION, BUSINESS, "pending");
    answer({ invitations: [] });
    expect(await screen.findByTestId("invitations-empty")).toHaveTextContent("No invitation is waiting for an answer.");
  });

  it("lists what was offered: the person, role, scope, duty profile and state", async () => {
    renderPanel();
    await screen.findByTestId("invitations-table");
    expect(rows()[0]).toHaveTextContent(STAFF);
    expect(rows()[0]).toHaveTextContent("Staff");
    expect(rows()[0]).toHaveTextContent("Whole business");
    expect(rows()[0]).toHaveTextContent("Cashier");
    expect(rows()[0]).toHaveTextContent("Pending");
    expect(rows()[1]).toHaveTextContent("Manager");
    expect(rows()[1]).toHaveTextContent("Shop: Mama Mboga Kiambu");
  });

  it("the state filter is the backend’s: “All” sends no state, another state sends that state", async () => {
    renderPanel();
    await screen.findByTestId("invitations-table");
    mockList.mockResolvedValue({ invitations: [invitation({ state: "expired" }), invitation({ invitation_id: "i2",
      state: "revoked", revocation_reason: "sent to the wrong person" })] });
    fireEvent.change(screen.getByTestId("invitations-state"), { target: { value: "" } });
    await waitFor(() => expect(mockList).toHaveBeenLastCalledWith(SESSION, BUSINESS, undefined));
    await waitFor(() => expect(rows()[0]).toHaveTextContent("Expired"));
    expect(rows()[1]).toHaveTextContent("Withdrawn");
    expect(rows()[1]).toHaveTextContent("sent to the wrong person");
    // Only a pending invitation can be withdrawn.
    expect(screen.queryByTestId("invitation-withdraw")).not.toBeInTheDocument();
    fireEvent.change(screen.getByTestId("invitations-state"), { target: { value: "expired" } });
    await waitFor(() => expect(mockList).toHaveBeenLastCalledWith(SESSION, BUSINESS, "expired"));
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
    expect(screen.queryByTestId("invitations-table")).not.toBeInTheDocument();
  });

  it("offers no Withdraw when the backend’s introspection does not allow it", async () => {
    renderPanel(false);
    await screen.findByTestId("invitations-table");
    expect(screen.queryByTestId("invitation-withdraw")).not.toBeInTheDocument();
  });

  it("withdraws after a confirmation, with the reason, and re-reads the list", async () => {
    mockRevoke.mockResolvedValue(invitation({ state: "revoked" }));
    renderPanel();
    await screen.findByTestId("invitations-table");
    fireEvent.click(within(rows()[0]).getByTestId("invitation-withdraw"));
    const dialog = screen.getByRole("dialog", { name: "Withdraw this invitation?" });
    expect(dialog).toHaveTextContent(STAFF);
    expect(mockRevoke).not.toHaveBeenCalled();
    fireEvent.change(within(dialog).getByLabelText(/Reason/), { target: { value: "sent to the wrong person" } });
    fireEvent.click(screen.getByTestId("invitation-withdraw-confirm"));
    await waitFor(() => expect(mockRevoke).toHaveBeenCalledWith(SESSION, BUSINESS, "inv-9", "sent to the wrong person"));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(toast.success).toHaveBeenCalledWith("Invitation withdrawn.");
    await waitFor(() => expect(mockList).toHaveBeenCalledTimes(2));
  });

  it.each([
    [409, "invitation-not-pending", /no longer pending/],
    [403, "permission-denied", /Your role does not allow this/],
    [404, "not-found", /no role in it/],
  ])("shows the backend’s refusal (%i %s) even though the control was shown", async (status, code, text) => {
    mockRevoke.mockRejectedValue(refusal(status, code));
    renderPanel();
    await screen.findByTestId("invitations-table");
    fireEvent.click(within(rows()[0]).getByTestId("invitation-withdraw"));
    fireEvent.click(screen.getByTestId("invitation-withdraw-confirm"));
    const alert = await within(screen.getByRole("dialog")).findByTestId("team-refusal");
    expect(alert).toHaveAttribute("data-code", code);
    expect(alert).toHaveTextContent("Not withdrawn.");
    expect(alert).toHaveTextContent(text);
    expect(toast.success).not.toHaveBeenCalled();
  });
});
