// ShopOperationsPage: the backend's introspection decides what the page asks for and offers — a non-member
// gets the refusal and nothing else, a Staff member (safe minimum) is offered no M9 operation and no member
// route is called, an Owner / Manager gets the workspace: a section rail (navigation links, Orders first and by
// default), Weespas memos pinned to the workspace, and the section itself.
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
vi.mock("../hooks/useMemos", () => ({ useMemos: vi.fn() }));

import * as gov from "../api/governance";
import * as ops from "../api/shopOperations";
import { useAuth } from "../context/AuthContext";
import { useCommerceSession } from "../hooks/useCommerceSession";
import { useMemos } from "../hooks/useMemos";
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

/** The section rail (navigation only). */
const rail = () => screen.queryByRole("navigation", { name: "Sections of this shop" });
const railLink = (id: string) => screen.getByTestId(`ws-nav-${id}`);
const memoDismiss = vi.fn();

const noOpsCall = () => {
  for (const name of SHOP_OPS_NETWORK_FUNCTIONS) expect(vi.mocked(ops[name]), name).not.toHaveBeenCalled();
};

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(useAuth).mockReturnValue({ isAuthenticated: true, token: "t", user: { id: "u-1" } } as ReturnType<typeof useAuth>);
  vi.mocked(useCommerceSession).mockReturnValue({ session: SESSION, isLoading: false, error: null });
  vi.mocked(useMemos).mockReturnValue({ memos: [], dismiss: memoDismiss, isLoading: false });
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
    expect(rail()).not.toBeInTheDocument();
    expect(screen.queryByTestId("memo-bar-workspace")).not.toBeInTheDocument();
    noOpsCall();
  });

  it.each([
    [404, "not-found", /no role in it/],
    [503, "unavailable", /cannot confirm your session/],
  ])("another business’s Owner / a non-member (%i %s): the refusal is the page — no rail, no member request", async (status, code, text) => {
    mockMine.mockRejectedValue(refusal(status, code));
    renderPage("/trade/sell/shops/someone-elses-shop/stock");
    const alert = await screen.findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", code);
    expect(alert).toHaveTextContent("This page cannot be shown.");
    expect(alert).toHaveTextContent(text);
    expect(mockMine).toHaveBeenCalledWith(SESSION, "someone-elses-shop");
    expect(rail()).not.toBeInTheDocument();
    expect(screen.queryByTestId("shop-ops-role")).not.toBeInTheDocument();
    expect(screen.queryByTestId("inventory-table")).not.toBeInTheDocument();
    noOpsCall();
  });

  it("an Owner: the shop named, the role as returned, the section rail, and Orders by default from the member route", async () => {
    renderPage();
    const role = await screen.findByTestId("shop-ops-role");
    expect(role).toHaveTextContent("Mama Mboga Kiambu");
    expect(role).toHaveTextContent("your role: Owner");
    const links = within(rail()!).getAllByRole("link");
    expect(links.map((l) => l.textContent)).toEqual([
      "Orders", "Catalogue", "Offers", "Stock", "Transfers", "Shop floor", "Money", "Branch & storefront", "Hours", "Team & approvals", "Suppliers",
    ]);
    expect(links.map((l) => l.getAttribute("href"))).toEqual([
      `/trade/sell/shops/${SHOP}/orders`, `/trade/sell/shops/${SHOP}/catalogue`, `/trade/sell/shops/${SHOP}/offers`,
      `/trade/sell/shops/${SHOP}/stock`, `/trade/sell/shops/${SHOP}/transfers`, `/trade/sell/shops/${SHOP}/floor`,
      `/trade/sell/shops/${SHOP}/money`, `/trade/sell/shops/${SHOP}/branch`, `/trade/sell/shops/${SHOP}/hours`,
      `/trade/sell/team/shops/${SHOP}`, `/trade/sell/businesses/${BUSINESS}/suppliers`,
    ]);
    // Navigation only: no tab widgets and no buttons in the rail.
    expect(screen.queryByRole("tablist")).not.toBeInTheDocument();
    expect(within(rail()!).queryAllByRole("button")).toEqual([]);
    expect(railLink("orders")).toHaveClass("ws-rail__item--active");
    expect(railLink("branch")).not.toHaveClass("ws-rail__item--active");
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Orders");
    expect(await screen.findByTestId("shop-orders-panel")).toBeInTheDocument();
    expect(screen.getByTestId("ops-section-orders")).toBeInTheDocument();
    expect(vi.mocked(ops.listShopOrders)).toHaveBeenCalled();
    expect(vi.mocked(ops.getBranch)).not.toHaveBeenCalled();
    expect(screen.queryByTestId("ops-provisional")).not.toBeInTheDocument();
    expect(railLink("suppliers")).toHaveAttribute("href", `/trade/sell/businesses/${BUSINESS}/suppliers`);
    // What customers see: the retired basket address, which resolves to the shop's ONE storefront.
    expect(screen.getByTestId("shop-ops-public")).toHaveAttribute("href", `/trade/shops/${SHOP}`);
  });

  it("the branch section reads the branch from the member route", async () => {
    renderPage(`/trade/sell/shops/${SHOP}/branch`);
    expect(await screen.findByTestId("branch-panel")).toBeInTheDocument();
    expect(vi.mocked(ops.getBranch)).toHaveBeenCalledWith(SESSION, SHOP);
    expect(railLink("branch")).toHaveAttribute("aria-current", "page");
  });

  it("the section is taken from the address and changed by the rail links (navigation only)", async () => {
    renderPage(`/trade/sell/shops/${SHOP}/stock`);
    expect(await screen.findByTestId("inventory-panel")).toBeInTheDocument();
    expect(railLink("stock")).toHaveAttribute("aria-current", "page");
    expect(railLink("stock")).toHaveClass("ws-rail__item--active");
    expect(railLink("orders")).not.toHaveAttribute("aria-current");
    fireEvent.click(railLink("orders"));
    expect(await screen.findByTestId("shop-orders-panel")).toBeInTheDocument();
    expect(railLink("orders")).toHaveAttribute("aria-current", "page");
    expect(railLink("stock")).not.toHaveAttribute("aria-current");
    fireEvent.click(railLink("transfers"));
    expect(await screen.findByTestId("transfers-panel")).toBeInTheDocument();
    // Both ledger sides of the transfer, as the backend returned them.
    const entries = await screen.findAllByTestId("transfer-entry");
    expect(entries.map((e) => e.getAttribute("data-reason"))).toEqual(["transfer_out", "transfer_in"]);
  });

  it("an unknown section in the address falls back to Orders", async () => {
    renderPage(`/trade/sell/shops/${SHOP}/payroll`);
    expect(await screen.findByTestId("shop-orders-panel")).toBeInTheDocument();
    expect(screen.queryByTestId("branch-panel")).not.toBeInTheDocument();
    expect(railLink("orders")).toHaveClass("ws-rail__item--active");
  });

  it("Weespas memos pinned to the workspace are shown above the section, and can be closed", async () => {
    vi.mocked(useMemos).mockReturnValue({
      memos: [{ id: "memo-1", title: "Stock-take on Friday", body: "Count the shelves.", severity: "important", placement: "workspace",
        link_url: null, link_label: null, starts_at: "2026-12-18T00:00:00Z", ends_at: null }],
      dismiss: memoDismiss, isLoading: false,
    });
    renderPage();
    const bar = await screen.findByTestId("memo-bar-workspace");
    expect(vi.mocked(useMemos)).toHaveBeenCalledWith("workspace");
    expect(bar).toHaveTextContent("Stock-take on Friday");
    fireEvent.click(within(bar).getByTestId("memo-close"));
    expect(memoDismiss).toHaveBeenCalledWith("memo-1");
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
      expect(screen.queryAllByRole("button")).toEqual([]);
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
    expect(screen.queryByTestId("ws-nav-suppliers")).not.toBeInTheDocument();
    expect(mockBusinessMine).not.toHaveBeenCalled();
    expect(vi.mocked(ops.listSuppliers)).not.toHaveBeenCalled();
    // The only shop the backend lists for them is this one: there is nowhere to transfer to.
    fireEvent.click(railLink("transfers"));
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
    expect(rail()).not.toBeInTheDocument();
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
