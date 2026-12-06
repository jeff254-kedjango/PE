// MyInvitations: the invited person's own invitations — accept / decline, and what the backend answers.
import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, fireEvent, waitFor, within } from "@testing-library/react";

vi.mock("../../../../api/governance", async (importOriginal) => {
  const { mockGovernanceApi } = await import("../../../../test-utils/governanceMock");
  return mockGovernanceApi(await importOriginal<typeof import("../../../../api/governance")>());
});

const toast = { success: vi.fn(), error: vi.fn(), info: vi.fn() };
vi.mock("../../../../context/ToastContext", () => ({ useToast: () => ({ toast }) }));

import { acceptInvitation, declineInvitation, listMyInvitations } from "../../../../api/governance";
import { SESSION, SHOP, invitation, member, refusal, renderTeam } from "../../../../test-utils/governanceHarness";
import MyInvitations from "./MyInvitations";

const mockList = vi.mocked(listMyInvitations);
const mockAccept = vi.mocked(acceptInvitation);
const mockDecline = vi.mocked(declineInvitation);
const PROFILES = [{ key: "cashier", title: "Cashier", permissions: [] }];

const renderList = () => renderTeam(<MyInvitations session={SESSION} profiles={PROFILES} />);
const cards = () => screen.getAllByTestId("my-invitation");

beforeEach(() => {
  vi.resetAllMocks();
  mockList.mockResolvedValue({ invitations: [invitation()] });
});

describe("MyInvitations", () => {
  it("says it is loading, asks for the pending ones, and says when none is waiting", async () => {
    let answer: (v: { invitations: [] }) => void = () => undefined;
    mockList.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
    renderList();
    expect(screen.getByRole("status")).toHaveTextContent("Loading your invitations…");
    expect(mockList).toHaveBeenCalledWith(SESSION, "pending");
    answer({ invitations: [] });
    expect(await screen.findByTestId("my-invitations-empty")).toHaveTextContent("No invitation is waiting for your answer.");
  });

  it("shows what is offered — the business, the role and duty profile, the scope — with Accept and Decline", async () => {
    renderList();
    const card = (await screen.findAllByTestId("my-invitation"))[0];
    expect(card).toHaveTextContent("Mama Mboga Ltd");
    expect(card).toHaveTextContent("Staff — Cashier");
    expect(card).toHaveTextContent("the whole business");
    expect(card).toHaveTextContent("Answer by");
    expect(within(card).getByRole("button", { name: /Accept/ })).toBeEnabled();
    expect(within(card).getByRole("button", { name: /Decline/ })).toBeEnabled();
  });

  it("shows the backend’s refusal when the list cannot be loaded", async () => {
    mockList.mockRejectedValue(refusal(503, "unavailable"));
    renderList();
    expect(await screen.findByTestId("team-refusal")).toHaveTextContent("Couldn’t load your invitations.");
  });

  it("“Include answered and expired” asks for every state; a non-pending invitation has no buttons", async () => {
    renderList();
    await screen.findAllByTestId("my-invitation");
    mockList.mockResolvedValue({ invitations: [
      invitation({ invitation_id: "i-exp", state: "expired" }),
      invitation({ invitation_id: "i-rev", state: "revoked", shop_id: SHOP }),
      invitation({ invitation_id: "i-acc", state: "accepted" }),
    ] });
    fireEvent.click(screen.getByTestId("my-invitations-all"));
    await waitFor(() => expect(mockList).toHaveBeenLastCalledWith(SESSION, undefined));
    await waitFor(() => expect(cards()).toHaveLength(3));
    expect(cards()[0]).toHaveTextContent("Expired");
    expect(cards()[1]).toHaveTextContent("Withdrawn by the business");
    expect(cards()[1]).toHaveTextContent("one shop of the business");
    expect(cards()[2]).toHaveTextContent("Accepted");
    expect(screen.queryByTestId("my-invitation-accept")).not.toBeInTheDocument();
    expect(screen.queryByTestId("my-invitation-decline")).not.toBeInTheDocument();
  });

  it("Accept sends the invitation id, says the role is now held, and re-reads the list", async () => {
    mockAccept.mockResolvedValue(member({ role: "staff", duty_profile: "cashier" }));
    renderList();
    fireEvent.click(await screen.findByTestId("my-invitation-accept"));
    await waitFor(() => expect(mockAccept).toHaveBeenCalledWith(SESSION, "inv-9"));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("You are now Staff at Mama Mboga Ltd."));
    expect(mockDecline).not.toHaveBeenCalled();
    await waitFor(() => expect(mockList).toHaveBeenCalledTimes(2));
  });

  it("Decline sends the invitation id", async () => {
    mockDecline.mockResolvedValue(invitation({ state: "declined" }));
    renderList();
    fireEvent.click(await screen.findByTestId("my-invitation-decline"));
    await waitFor(() => expect(mockDecline).toHaveBeenCalledWith(SESSION, "inv-9"));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Invitation declined."));
    expect(mockAccept).not.toHaveBeenCalled();
  });

  it.each([
    [410, "invitation-expired", /This invitation has expired\. Ask the business Owner for a new one\./],
    [409, "invitation-not-pending", /no longer pending/],
    [409, "invitation-not-acceptable", /can no longer be accepted/],
    [409, "manager-exists", /This business already has a Manager/],
    [409, "membership-exists", /already has a role here/],
    [404, "not-found", /no role in it/],
  ])("Accept refused by the backend (%i %s): the refusal is shown on the invitation, no success is claimed", async (status, code, text) => {
    mockAccept.mockRejectedValue(refusal(status, code));
    renderList();
    fireEvent.click(await screen.findByTestId("my-invitation-accept"));
    const alert = await within(cards()[0]).findByTestId("team-refusal");
    expect(alert).toHaveAttribute("data-code", code);
    expect(alert).toHaveTextContent("Your answer was not recorded.");
    expect(alert).toHaveTextContent(text);
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("Decline refused (409 invitation-not-pending) is shown too", async () => {
    mockDecline.mockRejectedValue(refusal(409, "invitation-not-pending"));
    renderList();
    fireEvent.click(await screen.findByTestId("my-invitation-decline"));
    expect(await screen.findByTestId("team-refusal")).toHaveTextContent(/no longer pending/);
  });

  it("after a refusal the list is re-read; if the invitation is no longer listed the refusal still shows", async () => {
    mockAccept.mockRejectedValue(refusal(410, "invitation-expired"));
    renderList();
    const accept = await screen.findByTestId("my-invitation-accept");
    mockList.mockResolvedValue({ invitations: [] }); // expired → no longer among the pending
    fireEvent.click(accept);
    await waitFor(() => expect(screen.queryByTestId("my-invitation")).not.toBeInTheDocument());
    expect(screen.getByTestId("team-refusal")).toHaveTextContent(/This invitation has expired/);
    expect(screen.getByTestId("my-invitations-empty")).toBeInTheDocument();
  });
});
