// BusinessTeamPage: the Owner's management page. What it shows follows the backend's introspection; a person
// with no authority who opens the address is shown the backend's refusal and no data.
import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, fireEvent, waitFor } from "@testing-library/react";
import { Route, Routes } from "react-router";

vi.mock("../api/governance", async (importOriginal) => {
  const { mockGovernanceApi } = await import("../test-utils/governanceMock");
  return mockGovernanceApi(await importOriginal<typeof import("../api/governance")>());
});
vi.mock("../context/AuthContext", () => ({
  useAuth: vi.fn(() => ({ isAuthenticated: true, token: "t", user: { id: "u-1" } })),
}));
vi.mock("../hooks/useCommerceSession", () => ({
  useCommerceSession: vi.fn(() => ({ session: { token: "ctok", commerce_url: "http://c" }, isLoading: false, error: null })),
}));
const toast = { success: vi.fn(), error: vi.fn(), info: vi.fn() };
vi.mock("../context/ToastContext", () => ({ useToast: () => ({ toast }) }));

import * as api from "../api/governance";
import { useAuth } from "../context/AuthContext";
import { useCommerceSession } from "../hooks/useCommerceSession";
import { GOVERNANCE_NETWORK_FUNCTIONS } from "../test-utils/governanceMock";

import {
  BUSINESS, MANAGER, MANAGER_STAFF_MANAGEMENT, OWNER, POLICY, SESSION, SHOP, STAFF, authority, catalogue, invitation,
  member, myMemberships, ownerMember, permissionsMine, refusal, renderTeam,
} from "../test-utils/governanceHarness";
import BusinessTeamPage from "./BusinessTeamPage";

const mockMine = vi.mocked(api.getMyBusinessPermissions);
const mockMemberships = vi.mocked(api.getMyMemberships);
const mockCatalogue = vi.mocked(api.getPermissionCatalogue);
const mockMembers = vi.mocked(api.listMembers);
const mockInvitations = vi.mocked(api.listBusinessInvitations);
const mockDecisions = vi.mocked(api.listPermissionDecisions);
const mockCreate = vi.mocked(api.createInvitation);

/** Every management call — none of these may be made for a person the backend gave no authority. */
const MANAGEMENT = ["listMembers", "revokeMembership", "listBusinessInvitations", "createInvitation", "revokeInvitation",
  "listPermissionDecisions"] as const;
const expectNoManagementCall = () => {
  for (const name of MANAGEMENT) expect(vi.mocked(api[name]), name).not.toHaveBeenCalled();
};

function renderPage(businessId = BUSINESS) {
  return renderTeam(
    <Routes><Route path="/trade/sell/team/businesses/:businessId" element={<BusinessTeamPage />} /></Routes>,
    `/trade/sell/team/businesses/${businessId}`,
  );
}
const tab = (name: string) => fireEvent.click(screen.getByRole("tab", { name }));

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(useAuth).mockReturnValue({ isAuthenticated: true, token: "t", user: { id: "u-1" } } as ReturnType<typeof useAuth>);
  vi.mocked(useCommerceSession).mockReturnValue({ session: SESSION, isLoading: false, error: null });
  mockMine.mockResolvedValue(permissionsMine("owner"));
  mockMemberships.mockResolvedValue(myMemberships([authority()], OWNER));
  mockCatalogue.mockResolvedValue(catalogue());
  mockMembers.mockResolvedValue({ business_id: BUSINESS, members: [ownerMember(), member()] });
  mockInvitations.mockResolvedValue({ invitations: [invitation()] });
  mockDecisions.mockResolvedValue({ business_id: BUSINESS, decisions: [] });
});

describe("BusinessTeamPage — a person with no authority", () => {
  it.each([
    [404, "not-found", /no role in it/],
    [403, "permission-denied", /Your role does not allow this/],
    [503, "unavailable", /cannot confirm your session/],
  ])("a direct URL shows the backend’s refusal (%i %s) — no tabs, no data, no management request", async (status, code, text) => {
    mockMine.mockRejectedValue(refusal(status, code));
    renderPage("someone-elses-business");
    const alert = await screen.findByTestId("team-refusal");
    expect(alert).toHaveAttribute("data-code", code);
    expect(alert).toHaveTextContent("This page cannot be shown.");
    expect(alert).toHaveTextContent(text);
    expect(mockMine).toHaveBeenCalledWith(SESSION, "someone-elses-business");
    expect(screen.queryByRole("tablist")).not.toBeInTheDocument();
    expect(screen.queryByTestId("members-table")).not.toBeInTheDocument();
    expect(screen.queryByTestId("invite-form")).not.toBeInTheDocument();
    expectNoManagementCall();
    expect(mockCatalogue).not.toHaveBeenCalled();
  });

  it("asks nothing and shows nothing until the backend has answered who the caller is here", () => {
    mockMine.mockReturnValue(new Promise(() => undefined));
    renderPage();
    expect(screen.getByRole("status")).toHaveTextContent("Checking your role in this business…");
    expect(screen.queryByRole("tablist")).not.toBeInTheDocument();
    expectNoManagementCall();
  });

  it("signed out: the sign-in gate, and no request at all", () => {
    vi.mocked(useAuth).mockReturnValue({ isAuthenticated: false, token: null, user: null } as ReturnType<typeof useAuth>);
    vi.mocked(useCommerceSession).mockReturnValue({ session: null, isLoading: false, error: null });
    renderPage();
    expect(screen.getByRole("link", { name: "Sign in" })).toBeInTheDocument();
    for (const name of GOVERNANCE_NETWORK_FUNCTIONS) expect(vi.mocked(api[name]), name).not.toHaveBeenCalled();
  });

  it("no commerce session: says so, and no request", () => {
    vi.mocked(useCommerceSession).mockReturnValue({ session: null, isLoading: false, error: new Error("bridge down") });
    renderPage();
    expect(screen.getByRole("alert")).toHaveTextContent("Couldn’t start a seller session. bridge down");
    for (const name of GOVERNANCE_NETWORK_FUNCTIONS) expect(vi.mocked(api[name]), name).not.toHaveBeenCalled();
  });
});

describe("BusinessTeamPage — a Manager (the backend’s introspection denies management)", () => {
  beforeEach(() => {
    mockMine.mockResolvedValue(permissionsMine("manager"));
    mockMemberships.mockResolvedValue(myMemberships([authority({ role: "manager", membership_id: "m-1" })], MANAGER));
  });

  it("each management section says the role does not include it — and none of them is requested", async () => {
    renderPage();
    expect(await screen.findByTestId("business-team-role")).toHaveTextContent("your role: Manager");
    expect(screen.getByTestId("team-not-allowed")).toHaveAttribute("data-permission", "staff.member.read");
    expect(screen.getByTestId("team-not-allowed")).toHaveTextContent("The service reports that your role here (Manager) does not include seeing the members.");
    tab("Invitations");
    expect(screen.getAllByTestId("team-not-allowed").map((e) => e.getAttribute("data-permission")))
      .toEqual(["staff.invitation.create", "staff.invitation.read"]);
    expect(screen.queryByTestId("invite-form")).not.toBeInTheDocument();
    tab("Activity log");
    expect(screen.getByTestId("team-not-allowed")).toHaveAttribute("data-permission", "staff.audit.read");
    expectNoManagementCall();
  });

  it("the permission catalogue (reference data for any signed-in person) is still readable", async () => {
    renderPage();
    await screen.findByTestId("business-team-role");
    tab("Permissions");
    expect(await screen.findByTestId("catalogue-policy")).toBeInTheDocument();
  });
});

describe("BusinessTeamPage — the Owner", () => {
  it("opens on the members, with the business named and the Remove control the introspection allows", async () => {
    renderPage();
    expect(await screen.findByTestId("business-team-role")).toHaveTextContent("Mama Mboga Ltd · your role: Owner");
    await screen.findByTestId("members-table");
    expect(mockMembers).toHaveBeenCalledWith(SESSION, BUSINESS, false);
    expect(screen.getAllByTestId("member-row")[0]).toHaveTextContent("(you)");
    expect(screen.getByTestId("member-remove")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Members" })).toHaveAttribute("aria-selected", "true");
    // Other sections are asked for only when opened.
    expect(mockInvitations).not.toHaveBeenCalled();
    expect(mockDecisions).not.toHaveBeenCalled();
  });

  it("Invitations: the invite form (duty profiles from the catalogue) and the pending invitations", async () => {
    renderPage();
    await screen.findByTestId("members-table");
    tab("Invitations");
    expect(screen.getByTestId("invite-form")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByLabelText("Duty profile")).toBeEnabled());
    expect(await screen.findByTestId("invitations-table")).toBeInTheDocument();
    expect(mockInvitations).toHaveBeenCalledWith(SESSION, BUSINESS, "pending");
    expect(screen.getByTestId("invitation-withdraw")).toBeInTheDocument();
  });

  it("Activity log and Permissions tabs load their own data", async () => {
    renderPage();
    await screen.findByTestId("members-table");
    tab("Activity log");
    expect(await screen.findByTestId("log-empty")).toBeInTheDocument();
    tab("Permissions");
    expect(await screen.findByTestId("catalogue-awaiting")).toBeInTheDocument();
    expect(screen.getByRole("tabpanel")).toHaveAttribute("aria-labelledby", "team-tab-permissions");
  });

  it("controls follow each permission separately: read allowed but remove / withdraw / invite denied → lists, no controls", async () => {
    const mine = permissionsMine("owner");
    mine.permissions["staff.member.remove"] = "denied";
    mine.permissions["staff.invitation.revoke"] = "denied";
    mine.permissions["staff.invitation.create"] = "approval_required"; // anything but "allowed" offers no form
    mockMine.mockResolvedValue(mine);
    renderPage();
    await screen.findByTestId("members-table");
    expect(screen.queryByTestId("member-remove")).not.toBeInTheDocument();
    tab("Invitations");
    await screen.findByTestId("invitations-table");
    expect(screen.queryByTestId("invitation-withdraw")).not.toBeInTheDocument();
    expect(screen.queryByTestId("invite-form")).not.toBeInTheDocument();
    expect(mockCreate).not.toHaveBeenCalled();
  });

  it("the backend’s refusal is shown even where the introspection had allowed the section", async () => {
    mockMembers.mockRejectedValue(refusal(403, "permission-denied", { permission: "staff.member.read" }));
    renderPage();
    const alert = await screen.findByTestId("team-refusal");
    expect(alert).toHaveTextContent("Couldn’t load the members. Your role does not allow this (permission: staff.member.read).");
    expect(screen.queryByTestId("members-table")).not.toBeInTheDocument();
  });

  it("authority lost in between (a management request answered 404): the page asks again and shows the refusal — no role, no tabs, no rows", async () => {
    // The page was drawn from an introspection answer that allowed everything …
    mockMine.mockResolvedValueOnce(permissionsMine("owner"));
    // … and the backend now answers the uniform 404 to every request about this business.
    mockMine.mockRejectedValue(refusal(404, "not-found"));
    mockInvitations.mockRejectedValue(refusal(404, "not-found"));
    renderPage();
    await screen.findByTestId("members-table");
    expect(screen.getByTestId("business-team-role")).toHaveTextContent("your role: Owner");
    tab("Invitations");
    await waitFor(() => expect(screen.queryByRole("tablist")).not.toBeInTheDocument());
    const alert = screen.getByTestId("team-refusal");
    expect(alert).toHaveAttribute("data-code", "not-found");
    expect(alert).toHaveTextContent("This page cannot be shown.");
    expect(screen.queryByTestId("business-team-role")).not.toBeInTheDocument();
    expect(screen.queryByTestId("members-table")).not.toBeInTheDocument();
    expect(screen.queryByTestId("invite-form")).not.toBeInTheDocument();
    expect(mockMine).toHaveBeenCalledTimes(2);
    expect(mockCreate).not.toHaveBeenCalled();
  });

  it.each([
    [POLICY, true],
    ["approved grid (OWNER-REF-1)", false],
  ])("the invite form labels the Manager rule as awaiting the Owner only when the backend’s policy says so (%s)", async (policy, shown) => {
    mockMine.mockResolvedValue(permissionsMine("owner", { policy }));
    renderPage();
    await screen.findByTestId("members-table");
    tab("Invitations");
    fireEvent.click(screen.getByRole("radio", { name: /Manager/ }));
    expect(screen.getByTestId("invite-manager-note")).toBeInTheDocument();
    expect(screen.queryAllByTestId("invite-manager-provisional")).toHaveLength(shown ? 1 : 0);
  });

  it("the backend’s refusal of an invitation is shown even though the form was offered", async () => {
    mockCreate.mockRejectedValue(refusal(409, "manager-exists"));
    renderPage();
    await screen.findByTestId("members-table");
    tab("Invitations");
    await waitFor(() => expect(screen.getByLabelText("Duty profile")).toBeEnabled());
    fireEvent.change(screen.getByLabelText("Weespas user ID"), { target: { value: "user-9" } });
    fireEvent.click(screen.getByRole("radio", { name: /Manager/ }));
    fireEvent.click(screen.getByTestId("invite-submit"));
    expect(await screen.findByTestId("team-refusal")).toHaveTextContent(
      "Not invited. This business already has a Manager. Remove the current Manager first, then invite the new one",
    );
    expect(toast.success).not.toHaveBeenCalled();
  });
});

// OD-30 (decided by the Project Owner, 2026-12-08): the backend's introspection now allows a Manager to manage the
// Staff of its scope. The page follows that answer: Staff rows with Deactivate / Remove, an invite form that
// offers Staff only (and only the Manager's own shop for a shop-scoped Manager) — and still no activity log.
describe("BusinessTeamPage — a Manager who manages the Staff of its scope (OD-30)", () => {
  const cashier = member({ membership_id: "m-2", user_uuid: STAFF, role: "staff", duty_profile: "cashier", shop_id: SHOP });
  beforeEach(() => {
    mockMine.mockResolvedValue(permissionsMine("manager", {
      permissions: { ...permissionsMine("manager").permissions, ...MANAGER_STAFF_MANAGEMENT },
    }));
    mockMemberships.mockResolvedValue(myMemberships(
      [authority({ role: "manager", membership_id: "m-1", shop_id: SHOP })], MANAGER));
    mockMembers.mockResolvedValue({ business_id: BUSINESS, members: [cashier] });      // what the backend sends a Manager
  });

  it("lists the Staff the backend sends, with Deactivate and Remove", async () => {
    renderPage();
    expect(await screen.findByTestId("business-team-role")).toHaveTextContent("your role: Manager");
    await screen.findByTestId("members-table");
    expect(mockMembers).toHaveBeenCalledWith(SESSION, BUSINESS, false);
    expect(screen.getAllByTestId("member-row").map((r) => r.getAttribute("data-role"))).toEqual(["staff"]);
    expect(screen.getByTestId("member-deactivate")).toBeInTheDocument();
    expect(screen.getByTestId("member-remove")).toBeInTheDocument();
  });

  it("the invite form offers Staff only, in the Manager’s own shop only — and sends exactly that", async () => {
    mockCreate.mockResolvedValue(invitation({ shop_id: SHOP, invited_by: MANAGER }));
    renderPage();
    await screen.findByTestId("members-table");
    tab("Invitations");
    expect(screen.getByTestId("invite-form")).toBeInTheDocument();
    expect(screen.queryByRole("radio", { name: /Manager/ })).not.toBeInTheDocument();
    expect(screen.getByTestId("invite-staff-only")).toBeInTheDocument();
    const scope = screen.getByLabelText("Scope") as HTMLSelectElement;
    expect(Array.from(scope.options).map((o) => o.value)).toEqual([SHOP]);
    await waitFor(() => expect(screen.getByLabelText("Duty profile")).toBeEnabled());
    fireEvent.change(screen.getByLabelText("Weespas user ID"), { target: { value: "user-9" } });
    fireEvent.change(screen.getByLabelText("Duty profile"), { target: { value: "cashier" } });
    fireEvent.click(screen.getByTestId("invite-submit"));
    await waitFor(() => expect(mockCreate).toHaveBeenCalledWith(SESSION, BUSINESS, {
      invitee_user_uuid: "user-9", role: "staff", duty_profile: "cashier", shop_id: SHOP,
    }));
    expect(await screen.findByTestId("invitations-table")).toBeInTheDocument();
  });

  it("the activity log stays the Owner’s: said plainly, nothing requested", async () => {
    renderPage();
    await screen.findByTestId("members-table");
    tab("Activity log");
    expect(screen.getByTestId("team-not-allowed")).toHaveAttribute("data-permission", "staff.audit.read");
    expect(mockDecisions).not.toHaveBeenCalled();
  });
});
