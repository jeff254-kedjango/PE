// SuppliersPage: the backend's introspection (GET /businesses/{id}/permissions/mine) is asked first and
// decides what the page asks for and offers — a non-member gets the refusal and nothing else, a Staff member
// (safe minimum) is told the service refuses and no supplier route is called, an Owner gets the suppliers.
import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, fireEvent, waitFor, within } from "@testing-library/react";
import { Route, Routes } from "react-router";

vi.mock("../api/governance", async (importOriginal) => {
  const { mockGovernanceApi } = await import("../test-utils/governanceMock");
  return mockGovernanceApi(await importOriginal<typeof import("../api/governance")>());
});
vi.mock("../api/shopOperations", async (importOriginal) => {
  const { mockShopOpsApi } = await import("../test-utils/shopOpsMock");
  return mockShopOpsApi(await importOriginal<typeof import("../api/shopOperations")>());
});
vi.mock("../context/AuthContext", () => ({
  useAuth: vi.fn(() => ({ isAuthenticated: true, token: "t", user: { id: "u-1" } })),
}));
vi.mock("../hooks/useCommerceSession", () => ({
  useCommerceSession: vi.fn(() => ({ session: { token: "ctok", commerce_url: "http://c" }, isLoading: false, error: null })),
}));
const toast = { success: vi.fn(), error: vi.fn(), info: vi.fn() };
vi.mock("../context/ToastContext", () => ({ useToast: () => ({ toast }) }));

import * as gov from "../api/governance";
import * as ops from "../api/shopOperations";
import { useAuth } from "../context/AuthContext";
import { useCommerceSession } from "../hooks/useCommerceSession";
import { SHOP_OPS_NETWORK_FUNCTIONS } from "../test-utils/shopOpsMock";
import { BUSINESS, MANAGER, OWNER, SESSION, SHOP, STAFF, authority, myMemberships, refusal, renderTeam } from "../test-utils/governanceHarness";
import { SHOP_B, opsPermissions, opsRefusal, supplier } from "../test-utils/shopOpsHarness";
import SuppliersPage from "./SuppliersPage";

const mockBusinessMine = vi.mocked(gov.getMyBusinessPermissions);
const mockShopMine = vi.mocked(gov.getMyShopPermissions);
const mockMemberships = vi.mocked(gov.getMyMemberships);
const mockList = vi.mocked(ops.listSuppliers);

const TWO_SHOPS = [{ shop_id: SHOP, name: "Mama Mboga Kiambu" }, { shop_id: SHOP_B, name: "Mama Mboga Westlands" }];

function renderPage(path = `/trade/sell/businesses/${BUSINESS}/suppliers`) {
  return renderTeam(
    <Routes><Route path="/trade/sell/businesses/:businessId/suppliers" element={<SuppliersPage />} /></Routes>,
    path,
  );
}

const noOpsCall = () => {
  for (const name of SHOP_OPS_NETWORK_FUNCTIONS) expect(vi.mocked(ops[name]), name).not.toHaveBeenCalled();
};

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(useAuth).mockReturnValue({ isAuthenticated: true, token: "t", user: { id: "u-1" } } as ReturnType<typeof useAuth>);
  vi.mocked(useCommerceSession).mockReturnValue({ session: SESSION, isLoading: false, error: null });
  mockBusinessMine.mockResolvedValue(opsPermissions("owner", {}, null));
  mockMemberships.mockResolvedValue(myMemberships([authority({ shops: TWO_SHOPS })], OWNER));
  mockList.mockResolvedValue({ suppliers: [supplier()] });
  vi.mocked(ops.getSupplier).mockResolvedValue(supplier({ prices: [] }));
});

describe("SuppliersPage", () => {
  it("signed out: the sign-in gate and no request to Commerce", () => {
    vi.mocked(useAuth).mockReturnValue({ isAuthenticated: false, token: null, user: null } as ReturnType<typeof useAuth>);
    vi.mocked(useCommerceSession).mockReturnValue({ session: null, isLoading: false, error: null });
    renderPage();
    expect(screen.getByRole("heading", { level: 1, name: "Suppliers" })).toBeInTheDocument();
    expect(screen.getByText("Sign in to see your business’s suppliers.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Sign in" })).toBeInTheDocument();
    expect(screen.queryByTestId("suppliers-panel")).not.toBeInTheDocument();
    expect(mockBusinessMine).not.toHaveBeenCalled();
    expect(mockMemberships).not.toHaveBeenCalled();
    noOpsCall();
  });

  it("signed in but the seller session is still connecting: nothing is asked yet", () => {
    vi.mocked(useCommerceSession).mockReturnValue({ session: null, isLoading: true, error: null });
    renderPage();
    expect(screen.getByRole("status")).toHaveTextContent("Connecting…");
    expect(mockBusinessMine).not.toHaveBeenCalled();
    noOpsCall();
  });

  it("asks the backend's introspection for THIS business first, and nothing else until it answers", () => {
    mockBusinessMine.mockReturnValue(new Promise(() => undefined));
    renderPage();
    expect(screen.getByRole("status")).toHaveTextContent("Checking your role in this business…");
    expect(mockBusinessMine).toHaveBeenCalledWith(SESSION, BUSINESS);
    expect(mockShopMine).not.toHaveBeenCalled();
    expect(screen.queryByTestId("suppliers-panel")).not.toBeInTheDocument();
    expect(screen.queryByTestId("suppliers-role")).not.toBeInTheDocument();
    noOpsCall();
  });

  it.each([
    [404, "not-found", /no role in it/],
    [503, "unavailable", /cannot confirm your session/],
  ])("another business / a non-member (%i %s): the refusal is the page — no supplier request", async (status, code, text) => {
    mockBusinessMine.mockRejectedValue(refusal(status, code));
    renderPage("/trade/sell/businesses/someone-elses-business/suppliers");
    const alert = await screen.findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", code);
    expect(alert).toHaveTextContent("This page cannot be shown.");
    expect(alert).toHaveTextContent(text);
    expect(mockBusinessMine).toHaveBeenCalledWith(SESSION, "someone-elses-business");
    expect(screen.queryByTestId("suppliers-panel")).not.toBeInTheDocument();
    expect(screen.queryByTestId("suppliers-role")).not.toBeInTheDocument();
    expect(screen.queryByTestId("ops-not-allowed")).not.toBeInTheDocument();
    noOpsCall();
  });

  it("a Staff member under the safe minimum: told that the service refuses, the provisional notice, and NO supplier route called", async () => {
    mockBusinessMine.mockResolvedValue(opsPermissions("staff", {}, null));
    mockMemberships.mockResolvedValue(myMemberships([authority({ role: "staff", duty_profile: "cashier", membership_id: "m-2", shops: TWO_SHOPS })], STAFF));
    renderPage();
    expect(await screen.findByTestId("suppliers-role")).toHaveTextContent("your role: Staff");
    const refused = screen.getByTestId("ops-not-allowed");
    expect(refused).toHaveAttribute("data-permission", "inventory.supplier.manage");
    expect(refused).toHaveTextContent("your role here (Staff) does not include seeing or managing suppliers. Nothing was requested.");
    const notice = screen.getByTestId("ops-provisional");
    expect(notice).toHaveTextContent("has not been decided yet (awaiting the Project Owner’s decision)");
    expect(notice).toHaveTextContent("the service currently refuses shop operations to Staff");
    expect(notice).toHaveTextContent("safe-minimum");
    expect(screen.queryByTestId("suppliers-panel")).not.toBeInTheDocument();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    await waitFor(() => expect(mockMemberships).toHaveBeenCalled());
    expect(mockList).not.toHaveBeenCalled();
    noOpsCall();
  });

  it.each(["denied", "approval_required"] as const)(
    "a Manager for whom inventory.supplier.manage is %s: not allowed, nothing requested", async (outcome) => {
      mockBusinessMine.mockResolvedValue(opsPermissions("manager", { "inventory.supplier.manage": outcome }, null));
      renderPage();
      expect(await screen.findByTestId("ops-not-allowed")).toHaveAttribute("data-permission", "inventory.supplier.manage");
      expect(screen.queryByTestId("suppliers-panel")).not.toBeInTheDocument();
      noOpsCall();
    },
  );

  it("a permission key the answer does not carry is treated as not allowed", async () => {
    const mine = opsPermissions("manager", {}, null);
    delete mine.permissions["inventory.supplier.manage"];
    mockBusinessMine.mockResolvedValue(mine);
    renderPage();
    expect(await screen.findByTestId("ops-not-allowed")).toHaveAttribute("data-permission", "inventory.supplier.manage");
    noOpsCall();
  });

  it("a forged role in localStorage or the address changes nothing: only the backend's answer is used", async () => {
    window.localStorage.setItem("role", "owner");
    window.localStorage.setItem("weespas_user", JSON.stringify({ role: "admin", business_role: "owner" }));
    mockBusinessMine.mockResolvedValue(opsPermissions("staff", {}, null));
    renderPage(`/trade/sell/businesses/${BUSINESS}/suppliers?role=owner&as=owner`);
    expect(await screen.findByTestId("suppliers-role")).toHaveTextContent("your role: Staff");
    expect(screen.getByTestId("ops-not-allowed")).toBeInTheDocument();
    noOpsCall();
    window.localStorage.clear();
  });

  it("an Owner: the business named, the role as returned, and the suppliers read from the member route", async () => {
    renderPage();
    expect(await screen.findByTestId("suppliers-role")).toHaveTextContent("Mama Mboga Ltd · your role: Owner");
    expect(await screen.findByTestId("suppliers-table")).toBeInTheDocument();
    expect(screen.getByTestId("supplier-row")).toHaveTextContent("Fresh Farms Ltd");
    expect(mockList).toHaveBeenCalledWith(SESSION, BUSINESS, false);
    expect(screen.getByTestId("supplier-form")).toBeInTheDocument();
    expect(screen.queryByTestId("ops-provisional")).not.toBeInTheDocument();
    expect(screen.queryByTestId("ops-not-allowed")).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "My roles" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Seller console" })).toHaveAttribute("href", "/trade/sell");
  });

  it("the supplier request is made only AFTER the introspection allowed it", async () => {
    let answer: (mine: ReturnType<typeof opsPermissions>) => void = () => undefined;
    mockBusinessMine.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
    renderPage();
    await waitFor(() => expect(mockBusinessMine).toHaveBeenCalled());
    expect(mockList).not.toHaveBeenCalled();
    answer(opsPermissions("owner", {}, null));
    expect(await screen.findByTestId("suppliers-table")).toBeInTheDocument();
    expect(mockList).toHaveBeenCalledTimes(1);
  });

  it("a business-wide Manager: the provisional notice (without the Staff sentence) and the suppliers", async () => {
    mockBusinessMine.mockResolvedValue(opsPermissions("manager", {}, null));
    mockMemberships.mockResolvedValue(myMemberships([authority({ role: "manager", membership_id: "m-1", shops: TWO_SHOPS })], MANAGER));
    renderPage();
    expect(await screen.findByTestId("suppliers-role")).toHaveTextContent("your role: Manager");
    expect(screen.getByTestId("ops-provisional")).not.toHaveTextContent("refuses shop operations to Staff");
    expect(await screen.findByTestId("suppliers-table")).toBeInTheDocument();
  });

  it("the shops offered for a price are those the backend lists for THIS business — once each, no other business's", async () => {
    mockMemberships.mockResolvedValue(myMemberships([
      authority({ shops: TWO_SHOPS }),
      authority({ role: "manager", membership_id: "m-1", shop_id: SHOP, shops: [TWO_SHOPS[0]] }),
      authority({ business_id: "biz-2", business_name: "Duka Mpya", shops: [{ shop_id: "shop-9", name: "Duka Mpya CBD" }] }),
    ], OWNER));
    renderPage();
    fireEvent.click(await screen.findByTestId("supplier-open"));
    const form = within(await screen.findByTestId("supplier-price-form"));
    await waitFor(() => expect(within(form.getByLabelText("Shop")).getAllByRole<HTMLOptionElement>("option").map((o) => o.value)).toEqual(["", SHOP, SHOP_B]));
    expect(vi.mocked(ops.getSupplier)).toHaveBeenCalledWith(SESSION, BUSINESS, "sup-1");
  });

  it("the memberships could not be read: the business is not named, and the suppliers are still shown", async () => {
    mockMemberships.mockRejectedValue(refusal(503, "unavailable"));
    renderPage();
    expect(await screen.findByTestId("suppliers-role")).toHaveTextContent("This business · your role: Owner");
    expect(await screen.findByTestId("suppliers-table")).toBeInTheDocument();
  });

  it("a control the introspection offered can still be refused by the backend (membership limited to one shop): the refusal is shown, nothing can be added", async () => {
    mockBusinessMine.mockResolvedValue(opsPermissions("manager", {}, null));
    mockList.mockRejectedValue(opsRefusal(403, "permission-denied", { reason: "business-wide-membership-required" }, "inventory.supplier.manage"));
    renderPage();
    const alert = await screen.findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "permission-denied");
    expect(alert).toHaveTextContent("Suppliers belong to the whole business. Your role covers one shop only, so the service refuses this.");
    expect(screen.queryByTestId("suppliers-table")).not.toBeInTheDocument();
    expect(screen.queryByTestId("supplier-form")).not.toBeInTheDocument();
  });

  it("removed in between (the supplier read answered 404): the page asks the backend again and becomes the refusal", async () => {
    mockBusinessMine.mockResolvedValueOnce(opsPermissions("manager", {}, null));
    mockBusinessMine.mockRejectedValue(refusal(404, "not-found"));
    mockList.mockRejectedValue(opsRefusal(404, "not-found"));
    renderPage();
    await waitFor(() => expect(mockBusinessMine.mock.calls.length).toBeGreaterThanOrEqual(2));
    await waitFor(() => expect(screen.queryByTestId("suppliers-role")).not.toBeInTheDocument());
    const alert = await screen.findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "not-found");
    expect(alert).toHaveTextContent("This page cannot be shown.");
    expect(screen.queryByTestId("suppliers-panel")).not.toBeInTheDocument();
  });
});
