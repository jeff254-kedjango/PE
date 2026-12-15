// MembersPanel: every state of the list, and the remove flow — shown from the backend's introspection, decided by the backend.
import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, fireEvent, waitFor, within } from "@testing-library/react";

vi.mock("../../../../api/governance", async (importOriginal) => {
  const { mockGovernanceApi } = await import("../../../../test-utils/governanceMock");
  return mockGovernanceApi(await importOriginal<typeof import("../../../../api/governance")>());
});

const toast = { success: vi.fn(), error: vi.fn(), info: vi.fn() };
vi.mock("../../../../context/ToastContext", () => ({ useToast: () => ({ toast }) }));

import { deactivateMembership, listMembers, reactivateMembership, revokeMembership } from "../../../../api/governance";
import {
  BUSINESS, MANAGER, OWNER, SESSION, SHOP, STAFF, member, ownerMember, refusal, renderTeam,
} from "../../../../test-utils/governanceHarness";
import MembersPanel from "./MembersPanel";

const mockList = vi.mocked(listMembers);
const mockRevoke = vi.mocked(revokeMembership);
const SHOPS = [{ shop_id: SHOP, name: "Mama Mboga Kiambu" }];
const PROFILES = [{ key: "cashier", title: "Cashier", permissions: [] }];

const manager = member();
const cashier = member({ membership_id: "m-2", user_uuid: STAFF, role: "staff", duty_profile: "cashier", shop_id: SHOP,
  ends_at: "2027-06-01T00:00:00Z" });

function renderPanel(canRemove = true) {
  return renderTeam(
    <MembersPanel session={SESSION} businessId={BUSINESS} shops={SHOPS} profiles={PROFILES} me={OWNER} canRemove={canRemove} />,
  );
}
const rows = () => screen.getAllByTestId("member-row");

beforeEach(() => {
  vi.resetAllMocks();
  mockList.mockResolvedValue({ business_id: BUSINESS, members: [ownerMember(), manager, cashier] });
});

describe("MembersPanel — the list", () => {
  it("says it is loading until the backend answers", () => {
    mockList.mockReturnValue(new Promise(() => undefined));
    renderPanel();
    expect(screen.getByRole("status")).toHaveTextContent("Loading members…");
    expect(screen.queryByTestId("members-table")).not.toBeInTheDocument();
  });

  it("asks for members in force first (include_ended=false)", async () => {
    renderPanel();
    await screen.findByTestId("members-table");
    expect(mockList).toHaveBeenCalledWith(SESSION, BUSINESS, false);
  });

  it("lists the Owner first, then each member with role, scope, duty profile and state", async () => {
    renderPanel();
    await screen.findByTestId("members-table");
    const [first, second, third] = rows();
    expect(first).toHaveAttribute("data-role", "owner");
    expect(first).toHaveTextContent(OWNER);
    expect(first).toHaveTextContent("(you)");
    expect(first).toHaveTextContent("Owner");
    expect(first).toHaveTextContent("Whole business");
    expect(second).toHaveTextContent(MANAGER);
    expect(second).toHaveTextContent("Manager");
    expect(second).toHaveTextContent("No end date");
    expect(second).not.toHaveTextContent("(you)");
    expect(third).toHaveTextContent(STAFF);
    expect(third).toHaveTextContent("Staff");
    expect(third).toHaveTextContent("Shop: Mama Mboga Kiambu");
    expect(third).toHaveTextContent("Cashier");
    expect(third).toHaveTextContent("Active");
  });

  it("shows a person only as the identifier the backend returned — no name, no phone", async () => {
    renderPanel();
    await screen.findByTestId("members-table");
    const cell = within(rows()[1]).getByText(MANAGER);
    expect(cell.tagName).toBe("CODE");
  });

  it("says so when nobody but the Owner has a role", async () => {
    mockList.mockResolvedValue({ business_id: BUSINESS, members: [ownerMember()] });
    renderPanel();
    expect(await screen.findByTestId("members-empty")).toHaveTextContent("Nobody else has a role in this business yet");
    expect(rows()).toHaveLength(1);
  });

  it("“Include ended” asks the backend again with include_ended=true and shows removed members with the reason", async () => {
    renderPanel();
    await screen.findByTestId("members-table");
    mockList.mockResolvedValue({
      business_id: BUSINESS,
      members: [ownerMember(), member({ membership_id: "m-0", state: "revoked", revoked_at: "2026-11-30T10:00:00Z",
        revoked_by: OWNER, revocation_reason: "left the business" }), member({ membership_id: "m-x", state: "expired" })],
    });
    fireEvent.click(screen.getByTestId("members-include-ended"));
    await waitFor(() => expect(mockList).toHaveBeenLastCalledWith(SESSION, BUSINESS, true));
    await waitFor(() => expect(rows()).toHaveLength(3));
    expect(rows()[1]).toHaveTextContent("Removed");
    expect(rows()[1]).toHaveTextContent("left the business");
    expect(rows()[2]).toHaveTextContent("Expired");
    // An ended membership cannot be removed again: no control on it.
    expect(screen.queryByTestId("member-remove")).not.toBeInTheDocument();
  });

  it.each([
    [404, "not-found", /no role in it/],
    [403, "permission-denied", /Your role does not allow this/],
    [503, "unavailable", /cannot confirm your session/],
  ])("shows the backend’s refusal (%i %s) and no table", async (status, code, text) => {
    mockList.mockRejectedValue(refusal(status, code));
    renderPanel();
    const alert = await screen.findByTestId("team-refusal");
    expect(alert).toHaveAttribute("data-code", code);
    expect(alert).toHaveTextContent(text);
    expect(screen.queryByTestId("members-table")).not.toBeInTheDocument();
  });
});

describe("MembersPanel — removing a member", () => {
  it("offers Remove only on active Manager / Staff rows — never on the Owner", async () => {
    renderPanel();
    await screen.findByTestId("members-table");
    expect(within(rows()[0]).queryByTestId("member-remove")).not.toBeInTheDocument();
    expect(within(rows()[1]).getByTestId("member-remove")).toBeInTheDocument();
    expect(within(rows()[2]).getByTestId("member-remove")).toBeInTheDocument();
  });

  it("offers no Remove at all when the backend’s introspection does not allow it", async () => {
    renderPanel(false);
    await screen.findByTestId("members-table");
    expect(screen.queryByTestId("member-remove")).not.toBeInTheDocument();
  });

  it("asks for confirmation first: nothing is sent until it is given, and “Keep” sends nothing", async () => {
    renderPanel();
    await screen.findByTestId("members-table");
    fireEvent.click(within(rows()[1]).getByTestId("member-remove"));
    const dialog = screen.getByRole("dialog", { name: "Remove this Manager?" });
    expect(dialog).toHaveTextContent(MANAGER);
    expect(dialog).toHaveTextContent("invite them again");
    expect(mockRevoke).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole("button", { name: "Keep" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(mockRevoke).not.toHaveBeenCalled();
  });

  it("sends the membership and the reason on confirmation, then closes and re-reads the list", async () => {
    mockRevoke.mockResolvedValue(member({ state: "revoked" }));
    renderPanel();
    await screen.findByTestId("members-table");
    fireEvent.click(within(rows()[1]).getByTestId("member-remove"));
    fireEvent.change(screen.getByLabelText(/Reason/), { target: { value: "  left the business  " } });
    fireEvent.click(screen.getByTestId("member-remove-confirm"));
    await waitFor(() => expect(mockRevoke).toHaveBeenCalledWith(SESSION, BUSINESS, "m-1", "left the business"));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(toast.success).toHaveBeenCalled();
    await waitFor(() => expect(mockList).toHaveBeenCalledTimes(2));
  });

  it("sends no reason when none was typed", async () => {
    mockRevoke.mockResolvedValue(member({ state: "revoked" }));
    renderPanel();
    await screen.findByTestId("members-table");
    fireEvent.click(within(rows()[2]).getByTestId("member-remove"));
    fireEvent.click(screen.getByTestId("member-remove-confirm"));
    await waitFor(() => expect(mockRevoke).toHaveBeenCalledWith(SESSION, BUSINESS, "m-2", undefined));
  });

  it.each([
    [409, "membership-not-active", /already ended/],
    [403, "permission-denied", /Your role does not allow this/],
    [404, "not-found", /no role in it/],
  ])("shows the backend’s refusal (%i %s) even though the control was shown, and claims no success", async (status, code, text) => {
    mockRevoke.mockRejectedValue(refusal(status, code));
    renderPanel();
    await screen.findByTestId("members-table");
    fireEvent.click(within(rows()[1]).getByTestId("member-remove"));
    fireEvent.click(screen.getByTestId("member-remove-confirm"));
    const dialog = screen.getByRole("dialog");
    const alert = await within(dialog).findByTestId("team-refusal");
    expect(alert).toHaveAttribute("data-code", code);
    expect(alert).toHaveTextContent("Not removed.");
    expect(alert).toHaveTextContent(text);
    expect(toast.success).not.toHaveBeenCalled();
  });
});

// OD-30 (decided by the Project Owner, 2026-12-08): a Manager manages the Staff of its scope. The backend sends a
// Manager only those Staff rows; the controls follow its introspection (staff.member.deactivate / .remove).
describe("MembersPanel — deactivating and reactivating a Staff member (OD-30)", () => {
  const mockDeactivate = vi.mocked(deactivateMembership);
  const mockReactivate = vi.mocked(reactivateMembership);
  const resting = member({ membership_id: "m-3", user_uuid: "user-staff-2", role: "staff", duty_profile: "cashier",
    shop_id: SHOP, state: "deactivated", deactivated_by: MANAGER, deactivated_at: "2026-12-10T09:00:00Z",
    deactivation_reason: "on leave" });

  function renderManagers(canDeactivate = true) {
    mockList.mockResolvedValue({ business_id: BUSINESS, members: [cashier, resting] });   // no Owner row, no Manager
    return renderTeam(
      <MembersPanel session={SESSION} businessId={BUSINESS} shops={SHOPS} profiles={PROFILES} me={MANAGER}
        canRemove canDeactivate={canDeactivate} canAppointManager={false} />,
    );
  }

  it("shows a deactivated Staff member as Deactivated, with when and why, and offers Reactivate and Remove", async () => {
    renderManagers();
    await screen.findByTestId("members-table");
    const [active, deactivated] = rows();
    expect(within(active).getByTestId("member-deactivate")).toHaveTextContent("Deactivate");
    expect(within(active).queryByTestId("member-reactivate")).not.toBeInTheDocument();
    expect(deactivated).toHaveTextContent("Deactivated");
    expect(within(deactivated).getByTestId("member-deactivated-note")).toHaveTextContent("on leave");
    expect(within(deactivated).getByTestId("member-deactivated-note")).toHaveTextContent("refused until reactivated");
    expect(within(deactivated).getByTestId("member-reactivate")).toHaveTextContent("Reactivate");
    expect(within(deactivated).getByTestId("member-remove")).toBeInTheDocument();
  });

  it("Deactivate and Reactivate send exactly the membership, then re-read the list", async () => {
    mockDeactivate.mockResolvedValue({ ...cashier, state: "deactivated" });
    mockReactivate.mockResolvedValue({ ...resting, state: "active" });
    renderManagers();
    await screen.findByTestId("members-table");
    fireEvent.click(within(rows()[0]).getByTestId("member-deactivate"));
    await waitFor(() => expect(mockDeactivate).toHaveBeenCalledWith(SESSION, BUSINESS, "m-2", undefined));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith(expect.stringContaining("Deactivated")));
    await waitFor(() => expect(mockList).toHaveBeenCalledTimes(2));
    fireEvent.click(within(rows()[1]).getByTestId("member-reactivate"));
    await waitFor(() => expect(mockReactivate).toHaveBeenCalledWith(SESSION, BUSINESS, "m-3"));
    expect(mockRevoke).not.toHaveBeenCalled();
  });

  it("offers neither control when the backend’s introspection does not allow it, and never on a Manager or the Owner", async () => {
    renderManagers(false);
    await screen.findByTestId("members-table");
    expect(screen.queryByTestId("member-deactivate")).not.toBeInTheDocument();
    expect(screen.queryByTestId("member-reactivate")).not.toBeInTheDocument();
  });

  it("the Owner’s list: Deactivate on the Staff row only — a Manager is appointed and removed, not deactivated", async () => {
    renderTeam(
      <MembersPanel session={SESSION} businessId={BUSINESS} shops={SHOPS} profiles={PROFILES} me={OWNER} canRemove canDeactivate />,
    );
    await screen.findByTestId("members-table");
    const [owner, managerRow, staffRow] = rows();
    expect(within(owner).queryByTestId("member-deactivate")).not.toBeInTheDocument();
    expect(within(managerRow).queryByTestId("member-deactivate")).not.toBeInTheDocument();
    expect(within(managerRow).getByTestId("member-remove")).toBeInTheDocument();
    expect(within(staffRow).getByTestId("member-deactivate")).toBeInTheDocument();
  });

  it.each([
    [404, "not-found", /no role in it/],
    [403, "outside-scope", /outside the shop or business your Manager role covers/],
    [409, "deactivation-staff-only", /Only a Staff member can be deactivated/],
    [409, "membership-deactivated", /already deactivated/],
  ])("shows the backend’s refusal (%i %s) and claims no success", async (status, code, text) => {
    mockDeactivate.mockRejectedValue(refusal(status, code));
    renderManagers();
    await screen.findByTestId("members-table");
    fireEvent.click(within(rows()[0]).getByTestId("member-deactivate"));
    const alert = await screen.findByTestId("team-refusal");
    expect(alert).toHaveAttribute("data-code", code);
    expect(alert).toHaveTextContent("Not changed.");
    expect(alert).toHaveTextContent(text);
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("a Manager’s empty list speaks of Staff in its scope — it does not offer to invite a Manager", async () => {
    mockList.mockResolvedValue({ business_id: BUSINESS, members: [] });
    renderTeam(
      <MembersPanel session={SESSION} businessId={BUSINESS} shops={SHOPS} profiles={PROFILES} me={MANAGER}
        canRemove canDeactivate canAppointManager={false} />,
    );
    const empty = await screen.findByTestId("members-empty");
    expect(empty).toHaveTextContent("No Staff member has a role in the scope you manage yet. Invite a Staff member.");
    expect(empty).not.toHaveTextContent("Manager or");
  });
});
