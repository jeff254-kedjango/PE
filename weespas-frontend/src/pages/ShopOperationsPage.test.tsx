// ShopOperationsPage: the backend's introspection decides what the page asks for and offers — a non-member
// gets the refusal and nothing else, a Staff member (safe minimum) is offered no M9 operation and no member
// route is called, an Owner / Manager gets the tabs.
import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, fireEvent, waitFor } from "@testing-library/react";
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
import { SHOP_B, branch, catalogueItem, inventoryRow, ledgerEntry, opsPermissions, opsRefusal, page, shopOrder, supplier, transfer } from "../test-utils/shopOpsHarness";
import ShopOperationsPage from "./ShopOperationsPage";

const mockMine = vi.mocked(gov.getMyShopPermissions);
const mockBusinessMine = vi.mocked(gov.getMyBusinessPermissions);
const mockMemberships = vi.mocked(gov.getMyMemberships);

const TWO_SHOPS = [{ shop_id: SHOP, name: "Mama Mboga Kiambu" }, { shop_id: SHOP_B, name: "Mama Mboga Westlands" }];

function renderPage(path = `/trade/sell/shops/${SHOP}`) {
  return renderTeam(
    <Routes><Route path="/trade/sell/shops/:shopId/:tab?" element={<ShopOperationsPage />} /></Routes>,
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
  mockMine.mockResolvedValue(opsPermissions("owner"));
  mockBusinessMine.mockResolvedValue(opsPermissions("owner", {}, null));
  mockMemberships.mockResolvedValue(myMemberships([authority({ shops: TWO_SHOPS })], OWNER));
  vi.mocked(ops.getBranch).mockResolvedValue(branch());
  vi.mocked(ops.listCatalogue).mockResolvedValue(page("items", [catalogueItem()]));
  vi.mocked(ops.getCatalogueCategories).mockResolvedValue({ categories: [{ slug: "clothing", name: "Clothing", kind: "product" }] });
  vi.mocked(ops.listOffers).mockResolvedValue({ offers: [] });
  vi.mocked(ops.getInventory).mockResolvedValue({ shop_id: SHOP, ...page("items", [inventoryRow()]) });
  vi.mocked(ops.getLedger).mockResolvedValue(page("entries", [ledgerEntry()]));
  vi.mocked(ops.listTransfers).mockResolvedValue(page("transfers", [transfer()]));
  vi.mocked(ops.listShopOrders).mockResolvedValue(page("items", [shopOrder({ lines: null, history: null })]));
  vi.mocked(ops.listShopBaskets).mockResolvedValue({ baskets: [] });
  vi.mocked(ops.listSuppliers).mockResolvedValue({ suppliers: [supplier()] });
});

describe("ShopOperationsPage", () => {
  it("signed out: the sign-in gate and no request to Commerce", () => {
    vi.mocked(useAuth).mockReturnValue({ isAuthenticated: false, token: null, user: null } as ReturnType<typeof useAuth>);
    vi.mocked(useCommerceSession).mockReturnValue({ session: null, isLoading: false, error: null });
    renderPage();
    expect(screen.getByRole("link", { name: "Sign in" })).toBeInTheDocument();
    expect(mockMine).not.toHaveBeenCalled();
    noOpsCall();
  });

  it("waits for the backend's introspection before asking or showing anything else", () => {
    mockMine.mockReturnValue(new Promise(() => undefined));
    renderPage();
    expect(screen.getByRole("status")).toHaveTextContent("Checking your role in this shop…");
    expect(screen.queryByRole("tablist")).not.toBeInTheDocument();
    noOpsCall();
  });

  it.each([
    [404, "not-found", /no role in it/],
    [503, "unavailable", /cannot confirm your session/],
  ])("another business’s Owner / a non-member (%i %s): the refusal is the page — no tabs, no member request", async (status, code, text) => {
    mockMine.mockRejectedValue(refusal(status, code));
    renderPage("/trade/sell/shops/someone-elses-shop/stock");
    const alert = await screen.findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", code);
    expect(alert).toHaveTextContent("This page cannot be shown.");
    expect(alert).toHaveTextContent(text);
    expect(mockMine).toHaveBeenCalledWith(SESSION, "someone-elses-shop");
    expect(screen.queryByRole("tablist")).not.toBeInTheDocument();
    expect(screen.queryByTestId("inventory-table")).not.toBeInTheDocument();
    noOpsCall();
  });

  it("an Owner: the shop named, the role as returned, the tabs, and the branch read from the member route", async () => {
    renderPage();
    expect(await screen.findByTestId("shop-ops-role")).toHaveTextContent("Mama Mboga Kiambu · your role: Owner");
    expect(screen.getAllByRole("tab").map((t) => t.textContent)).toEqual(["Branch", "Hours", "Catalogue", "Offers", "Stock", "Transfers", "Orders", "Money"]);
    expect(screen.getByRole("tab", { name: "Branch" })).toHaveAttribute("aria-selected", "true");
    expect(await screen.findByTestId("branch-panel")).toBeInTheDocument();
    expect(vi.mocked(ops.getBranch)).toHaveBeenCalledWith(SESSION, SHOP);
    expect(screen.queryByTestId("ops-provisional")).not.toBeInTheDocument();
    expect(screen.getByTestId("shop-ops-suppliers")).toHaveAttribute("href", `/trade/sell/businesses/${BUSINESS}/suppliers`);
  });

  it("the tab is taken from the address and changed by the tab buttons (navigation only)", async () => {
    renderPage(`/trade/sell/shops/${SHOP}/stock`);
    expect(await screen.findByTestId("inventory-panel")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Stock" })).toHaveAttribute("aria-selected", "true");
    fireEvent.click(screen.getByRole("tab", { name: "Orders" }));
    expect(await screen.findByTestId("shop-orders-panel")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: "Transfers" }));
    expect(await screen.findByTestId("transfers-panel")).toBeInTheDocument();
    // Both ledger sides of the transfer, as the backend returned them.
    const entries = await screen.findAllByTestId("transfer-entry");
    expect(entries.map((e) => e.getAttribute("data-reason"))).toEqual(["transfer_out", "transfer_in"]);
  });

  it("an unknown tab in the address falls back to the branch", async () => {
    renderPage(`/trade/sell/shops/${SHOP}/payroll`);
    expect(await screen.findByTestId("branch-panel")).toBeInTheDocument();
  });

  it.each(["branch", "hours", "catalogue", "offers", "stock", "transfers", "orders"])(
    "a Staff member under the safe minimum, tab %s: the service’s answer is shown, no control is offered and NO member route is called",
    async (tab) => {
      mockMine.mockResolvedValue(opsPermissions("staff"));
      mockMemberships.mockResolvedValue(myMemberships([authority({ role: "staff", duty_profile: "cashier", membership_id: "m-2", shops: TWO_SHOPS })], STAFF));
      renderPage(`/trade/sell/shops/${SHOP}/${tab}`);
      expect(await screen.findByTestId("shop-ops-role")).toHaveTextContent("your role: Staff");
      const notice = screen.getByTestId("ops-provisional");
      expect(notice).toHaveTextContent("has not been decided yet (awaiting the Project Owner’s decision)");
      expect(notice).toHaveTextContent("the service currently refuses shop operations to Staff");
      expect(notice).toHaveTextContent("safe-minimum");
      const refused = await screen.findAllByTestId("ops-not-allowed");
      expect(refused.length).toBeGreaterThan(0);
      expect(refused[0]).toHaveTextContent("your role here (Staff) does not include");
      expect(refused[0]).toHaveTextContent("Nothing was requested.");
      expect(screen.queryAllByRole("button").filter((b) => b.getAttribute("role") !== "tab")).toEqual([]);
      expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
      noOpsCall();
    },
  );

  it("a forged role in localStorage or the address changes nothing: only the backend's answer is used", async () => {
    window.localStorage.setItem("role", "owner");
    window.localStorage.setItem("weespas_user", JSON.stringify({ role: "admin", business_role: "owner" }));
    mockMine.mockResolvedValue(opsPermissions("staff"));
    renderPage(`/trade/sell/shops/${SHOP}/stock?role=owner&as=owner`);
    expect(await screen.findByTestId("shop-ops-role")).toHaveTextContent("your role: Staff");
    expect(await screen.findByTestId("ops-not-allowed")).toHaveAttribute("data-permission", "inventory.stock.read");
    noOpsCall();
    window.localStorage.clear();
  });

  it("a permission key the answer does not carry is treated as not allowed", async () => {
    const mine = opsPermissions("manager");
    delete mine.permissions["inventory.stock.read"];
    mockMine.mockResolvedValue(mine);
    renderPage(`/trade/sell/shops/${SHOP}/stock`);
    expect(await screen.findByTestId("ops-not-allowed")).toHaveAttribute("data-permission", "inventory.stock.read");
    expect(vi.mocked(ops.getInventory)).not.toHaveBeenCalled();
    expect(vi.mocked(ops.getLedger)).not.toHaveBeenCalled();
  });

  it("a Manager limited to this shop: works within it; suppliers (business records) are neither linked nor asked for", async () => {
    mockMine.mockResolvedValue(opsPermissions("manager"));
    mockMemberships.mockResolvedValue(myMemberships([authority({ role: "manager", membership_id: "m-1", shop_id: SHOP, shops: [TWO_SHOPS[0]] })], MANAGER));
    renderPage(`/trade/sell/shops/${SHOP}/stock`);
    expect(await screen.findByTestId("inventory-table")).toBeInTheDocument();
    expect(screen.getByTestId("shop-ops-role")).toHaveTextContent("your role: Manager");
    expect(screen.getByTestId("ops-provisional")).not.toHaveTextContent("refuses shop operations to Staff");
    expect(screen.queryByTestId("shop-ops-suppliers")).not.toBeInTheDocument();
    expect(mockBusinessMine).not.toHaveBeenCalled();
    expect(vi.mocked(ops.listSuppliers)).not.toHaveBeenCalled();
    // The only shop the backend lists for them is this one: there is nowhere to transfer to.
    fireEvent.click(screen.getByRole("tab", { name: "Transfers" }));
    expect(await screen.findByTestId("transfer-no-destination")).toBeInTheDocument();
  });

  it("removed in between (a member read answered 404): the page asks the backend again and becomes the refusal", async () => {
    mockMine.mockResolvedValueOnce(opsPermissions("manager"));
    mockMine.mockRejectedValue(refusal(404, "not-found"));
    vi.mocked(ops.getInventory).mockRejectedValue(opsRefusal(404, "not-found"));
    vi.mocked(ops.getLedger).mockRejectedValue(opsRefusal(404, "not-found"));
    renderPage(`/trade/sell/shops/${SHOP}/stock`);
    await waitFor(() => expect(screen.queryByTestId("shop-ops-role")).not.toBeInTheDocument());
    const alert = await screen.findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "not-found");
    expect(alert).toHaveTextContent("This page cannot be shown.");
    expect(screen.queryByRole("tablist")).not.toBeInTheDocument();
    expect(screen.queryByTestId("inventory-table")).not.toBeInTheDocument();
    expect(mockMine.mock.calls.length).toBeGreaterThanOrEqual(2);
  });

  it("a control the introspection offered can still be refused by the backend: the refusal is shown in place", async () => {
    vi.mocked(ops.getInventory).mockRejectedValue(opsRefusal(403, "permission-denied", {}, "inventory.stock.read"));
    vi.mocked(ops.getLedger).mockRejectedValue(opsRefusal(403, "permission-denied", {}, "inventory.stock.read"));
    renderPage(`/trade/sell/shops/${SHOP}/stock`);
    const alerts = await screen.findAllByTestId("ops-refusal");
    expect(alerts[0]).toHaveAttribute("data-code", "permission-denied");
    expect(alerts[0]).toHaveTextContent("Your role does not allow this (permission: inventory.stock.read).");
    expect(screen.queryByTestId("inventory-table")).not.toBeInTheDocument();
  });
});
