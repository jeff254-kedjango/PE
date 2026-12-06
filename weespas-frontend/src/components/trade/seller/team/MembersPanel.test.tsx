// MembersPanel: every state of the list, and the remove flow — shown from the backend's introspection, decided by the backend.
import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, fireEvent, waitFor, within } from "@testing-library/react";

vi.mock("../../../../api/governance", async (importOriginal) => {
  const { mockGovernanceApi } = await import("../../../../test-utils/governanceMock");
  return mockGovernanceApi(await importOriginal<typeof import("../../../../api/governance")>());
});

const toast = { success: vi.fn(), error: vi.fn(), info: vi.fn() };
vi.mock("../../../../context/ToastContext", () => ({ useToast: () => ({ toast }) }));

import { listMembers, revokeMembership } from "../../../../api/governance";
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
