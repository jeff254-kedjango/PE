// ShopTeamPage: a member's permissions in one shop and its approval requests, inside the shop's WorkspaceShell
// (section "team"); a non-member is shown the backend's refusal and no workspace at all.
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
vi.mock("../hooks/useMemos", () => ({ useMemos: () => ({ memos: [], dismiss: () => undefined, isLoading: false }) }));

import * as api from "../api/governance";
import { useAuth } from "../context/AuthContext";
import { useCommerceSession } from "../hooks/useCommerceSession";
import { GOVERNANCE_NETWORK_FUNCTIONS } from "../test-utils/governanceMock";

import {
  MANAGER, SESSION, SHOP, STAFF, approval, authority, catalogue, myMemberships, permissionsMine, refusal, renderTeam,
} from "../test-utils/governanceHarness";
import ShopTeamPage from "./ShopTeamPage";

const mockMine = vi.mocked(api.getMyShopPermissions);
const mockMemberships = vi.mocked(api.getMyMemberships);
const mockCatalogue = vi.mocked(api.getPermissionCatalogue);
const mockApprovals = vi.mocked(api.listShopApprovals);
const mockGet = vi.mocked(api.getApproval);

function renderPage(shopId = SHOP) {
  return renderTeam(
    <Routes><Route path="/trade/sell/team/shops/:shopId" element={<ShopTeamPage />} /></Routes>,
    `/trade/sell/team/shops/${shopId}`,
  );
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(useAuth).mockReturnValue({ isAuthenticated: true, token: "t", user: { id: "u-1" } } as ReturnType<typeof useAuth>);
  vi.mocked(useCommerceSession).mockReturnValue({ session: SESSION, isLoading: false, error: null });
  mockMine.mockResolvedValue(permissionsMine("manager", { shop_id: SHOP }));
  mockMemberships.mockResolvedValue(myMemberships([authority({ role: "manager", membership_id: "m-1" })], MANAGER));
  mockCatalogue.mockResolvedValue(catalogue());
  mockApprovals.mockResolvedValue({ shop_id: SHOP, approvals: [approval()] });
  mockGet.mockResolvedValue(approval());
});

describe("ShopTeamPage", () => {
  it.each([
    [404, "not-found", /no role in it/],
    [503, "unavailable", /cannot confirm your session/],
  ])("a non-member opening the address is shown the backend’s refusal (%i %s) — no approvals, no permissions", async (status, code, text) => {
    mockMine.mockRejectedValue(refusal(status, code));
    renderPage("someone-elses-shop");
    const alert = await screen.findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", code);
    expect(alert).toHaveTextContent("This page cannot be shown.");
    expect(alert).toHaveTextContent(text);
    expect(screen.queryByRole("navigation", { name: "Sections of this shop" })).not.toBeInTheDocument();
    expect(screen.queryByTestId("shop-ops-role")).not.toBeInTheDocument();
    expect(mockMine).toHaveBeenCalledWith(SESSION, "someone-elses-shop");
    expect(mockApprovals).not.toHaveBeenCalled();
    expect(mockGet).not.toHaveBeenCalled();
    expect(mockCatalogue).not.toHaveBeenCalled();
    expect(screen.queryByTestId("my-permissions-table")).not.toBeInTheDocument();
    expect(screen.queryByTestId("approvals-table")).not.toBeInTheDocument();
  });

  it("waits for the backend before showing or asking anything else", () => {
    mockMine.mockReturnValue(new Promise(() => undefined));
    renderPage();
    expect(screen.getByRole("status")).toHaveTextContent("Checking your role in this shop…");
    expect(screen.queryByRole("navigation", { name: "Sections of this shop" })).not.toBeInTheDocument();
    expect(mockApprovals).not.toHaveBeenCalled();
  });

  it("signed out: the sign-in gate and no request", () => {
    vi.mocked(useAuth).mockReturnValue({ isAuthenticated: false, token: null, user: null } as ReturnType<typeof useAuth>);
    vi.mocked(useCommerceSession).mockReturnValue({ session: null, isLoading: false, error: null });
    renderPage();
    expect(screen.getByRole("link", { name: "Sign in" })).toBeInTheDocument();
    for (const name of GOVERNANCE_NETWORK_FUNCTIONS) expect(vi.mocked(api[name]), name).not.toHaveBeenCalled();
  });

  it("a Manager: the shop named, their permissions as returned, the shop’s requests, and Approve / Reject", async () => {
    renderPage();
    expect(await screen.findByTestId("shop-team-name")).toHaveTextContent("Mama Mboga Kiambu");
    // The shop's workspace: the role as the backend returned it, and the Team section current in the rail.
    expect(screen.getByTestId("shop-ops-role")).toHaveTextContent("your role: Manager");
    expect(screen.getByTestId("ws-nav-team")).toHaveAttribute("aria-current", "page");
    expect(screen.getByTestId("ws-nav-team")).toHaveAttribute("href", `/trade/sell/team/shops/${SHOP}`);
    expect(screen.getByTestId("ws-nav-orders")).toHaveAttribute("href", `/trade/sell/shops/${SHOP}/orders`);
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Permissions and approvals");
    expect(screen.getByTestId("my-permissions-role")).toHaveTextContent("Your role: Manager");
    expect(screen.getByTestId("my-permissions-table")).toBeInTheDocument();
    await screen.findByTestId("approvals-table");
    expect(mockApprovals).toHaveBeenCalledWith(SESSION, SHOP, { state: "pending", mine: false });
    fireEvent.click(screen.getByTestId("approval-open"));
    expect(await screen.findByTestId("approval-approve")).toBeInTheDocument();
    expect(screen.getByTestId("approval-reject")).toBeInTheDocument();
  });

  it("a Staff member (introspection: deciding denied): their own request, Cancel — and no Approve / Reject", async () => {
    mockMine.mockResolvedValue(permissionsMine("staff", { shop_id: SHOP }));
    mockMemberships.mockResolvedValue(myMemberships([authority({ role: "staff", duty_profile: "cashier", membership_id: "m-2" })], STAFF));
    renderPage();
    await screen.findByTestId("my-permissions-role");
    // The duty profile is titled once the catalogue has answered (its key until then).
    await waitFor(() => expect(screen.getByTestId("my-permissions-role")).toHaveTextContent("Your role: Staff — Cashier"));
    fireEvent.click(await screen.findByTestId("approval-open"));
    expect(await screen.findByTestId("approval-cancel")).toBeInTheDocument();
    expect(screen.queryByTestId("approval-approve")).not.toBeInTheDocument();
    expect(screen.queryByTestId("approval-reject")).not.toBeInTheDocument();
  });

  it("removed in between (a decision answered 404): the page asks again and shows the refusal — no role, no requests, no controls", async () => {
    // Drawn from an introspection answer that made the caller a Manager of the shop …
    mockMine.mockResolvedValueOnce(permissionsMine("manager", { shop_id: SHOP }));
    // … who was removed meanwhile: the backend now answers the uniform 404 to everything about the shop.
    mockMine.mockRejectedValue(refusal(404, "not-found"));
    vi.mocked(api.decideApproval).mockRejectedValue(refusal(404, "not-found"));
    renderPage();
    fireEvent.click(await screen.findByTestId("approval-open"));
    mockApprovals.mockRejectedValue(refusal(404, "not-found"));
    mockGet.mockRejectedValue(refusal(404, "not-found"));
    fireEvent.click(await screen.findByTestId("approval-approve"));
    await waitFor(() => expect(screen.queryByTestId("my-permissions-role")).not.toBeInTheDocument());
    const alert = await screen.findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "not-found");
    expect(alert).toHaveTextContent("This page cannot be shown.");
    expect(screen.queryByTestId("shop-ops-role")).not.toBeInTheDocument();
    expect(screen.queryByTestId("approvals-table")).not.toBeInTheDocument();
    expect(screen.queryByTestId("approval-detail")).not.toBeInTheDocument();
    expect(screen.queryByTestId("approval-approve")).not.toBeInTheDocument();
    expect(screen.queryByTestId("my-permissions-table")).not.toBeInTheDocument();
    // Asked again after the first answer (once per refused request: the decision, the re-read list and detail).
    expect(mockMine.mock.calls.length).toBeGreaterThanOrEqual(2);
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("removed in between (the list answered 404 on a filter change): the page asks again and shows the refusal", async () => {
    mockMine.mockResolvedValueOnce(permissionsMine("manager", { shop_id: SHOP }));
    mockMine.mockRejectedValue(refusal(404, "not-found"));
    renderPage();
    await screen.findByTestId("approvals-table");
    mockApprovals.mockRejectedValue(refusal(404, "not-found"));
    fireEvent.change(screen.getByTestId("approvals-state"), { target: { value: "approved" } });
    await waitFor(() => expect(screen.queryByTestId("my-permissions-role")).not.toBeInTheDocument());
    expect(await screen.findByTestId("ops-refusal")).toHaveAttribute("data-code", "not-found");
    expect(screen.queryByTestId("shop-ops-role")).not.toBeInTheDocument();
    expect(screen.queryByTestId("approvals-table")).not.toBeInTheDocument();
  });

  it("the backend’s refusal of a decision is shown even though the introspection offered the control", async () => {
    vi.mocked(api.decideApproval).mockRejectedValue(refusal(403, "permission-denied", { permission: "staff.approval.decide" }));
    renderPage();
    fireEvent.click(await screen.findByTestId("approval-open"));
    fireEvent.click(await screen.findByTestId("approval-approve"));
    await waitFor(() => expect(screen.getByTestId("team-refusal")).toHaveTextContent(
      "Nothing was changed. Your role does not allow this (permission: staff.approval.decide).",
    ));
  });
});
