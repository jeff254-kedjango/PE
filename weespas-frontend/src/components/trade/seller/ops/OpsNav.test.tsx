// OpsNav: the shop-operations entries of the console header come from the backend's introspection
// (GET /me/memberships) — and from nothing else.
import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, waitFor } from "@testing-library/react";

vi.mock("../../../../api/governance", async (importOriginal) => {
  const { mockGovernanceApi } = await import("../../../../test-utils/governanceMock");
  return mockGovernanceApi(await importOriginal<typeof import("../../../../api/governance")>());
});
vi.mock("../../../../api/shopOperations", async (importOriginal) => {
  const { mockShopOpsApi } = await import("../../../../test-utils/shopOpsMock");
  return mockShopOpsApi(await importOriginal<typeof import("../../../../api/shopOperations")>());
});

import * as gov from "../../../../api/governance";
import * as ops from "../../../../api/shopOperations";
import { GOVERNANCE_NETWORK_FUNCTIONS } from "../../../../test-utils/governanceMock";
import { SHOP_OPS_NETWORK_FUNCTIONS } from "../../../../test-utils/shopOpsMock";
import {
  BUSINESS, MANAGER, SESSION, SHOP, STAFF, authority, myMemberships, refusal, renderTeam,
} from "../../../../test-utils/governanceHarness";
import { SHOP_B } from "../../../../test-utils/shopOpsHarness";
import OpsNav from "./OpsNav";

const mockMemberships = vi.mocked(gov.getMyMemberships);

const KIAMBU = { shop_id: SHOP, name: "Mama Mboga Kiambu" };
const WESTLANDS = { shop_id: SHOP_B, name: "Mama Mboga Westlands" };

const renderNav = () => renderTeam(<OpsNav session={SESSION} />, "/trade/sell");
/** The introspection call has been answered (or refused) and the result rendered. */
const settled = async () => {
  await waitFor(() => expect(mockMemberships).toHaveBeenCalled());
  await Promise.all(mockMemberships.mock.results.map((r) => Promise.resolve(r.value).catch(() => undefined)));
  await new Promise((resolve) => setTimeout(resolve, 0));
};
const shopLinks = () => screen.queryAllByTestId("ops-nav-shop");
const supplierLinks = () => screen.queryAllByTestId("ops-nav-suppliers");

beforeEach(() => {
  vi.resetAllMocks();
  mockMemberships.mockResolvedValue(myMemberships([]));
});

describe("OpsNav", () => {
  it("asks the backend who the caller is — that one question, and no shop-operations route", async () => {
    mockMemberships.mockResolvedValue(myMemberships([authority()]));
    renderNav();
    await screen.findByTestId("ops-nav");
    expect(mockMemberships).toHaveBeenCalledWith(SESSION);
    for (const name of GOVERNANCE_NETWORK_FUNCTIONS) {
      if (name !== "getMyMemberships") expect(vi.mocked(gov[name]), name).not.toHaveBeenCalled();
    }
    for (const name of SHOP_OPS_NETWORK_FUNCTIONS) expect(vi.mocked(ops[name]), name).not.toHaveBeenCalled();
  });

  it("shows nothing while the backend has not answered", () => {
    mockMemberships.mockReturnValue(new Promise(() => undefined));
    renderNav();
    expect(screen.queryByTestId("ops-nav")).not.toBeInTheDocument();
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });

  it.each([
    ["refuses (404)", () => refusal(404, "not-found")],
    ["cannot confirm the session (503)", () => refusal(503, "unavailable")],
  ])("shows nothing when the backend %s — an entry is never assumed", async (_label, error) => {
    mockMemberships.mockRejectedValue(error());
    renderNav();
    await settled();
    expect(screen.queryByTestId("ops-nav")).not.toBeInTheDocument();
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });

  it("a person with no authority sees no entry at all", async () => {
    renderNav();
    await settled();
    expect(screen.queryByTestId("ops-nav")).not.toBeInTheDocument();
    expect(screen.queryByText(/Run /)).not.toBeInTheDocument();
    expect(screen.queryByText(/Suppliers/)).not.toBeInTheDocument();
  });

  it("asks nothing and shows nothing without a commerce session", () => {
    renderTeam(<OpsNav session={null} />);
    expect(mockMemberships).not.toHaveBeenCalled();
    expect(screen.queryByTestId("ops-nav")).not.toBeInTheDocument();
  });

  it("an Owner: one “Run <shop>” per shop the backend lists, and “Suppliers” for the business", async () => {
    mockMemberships.mockResolvedValue(myMemberships([authority({ shops: [KIAMBU, WESTLANDS] })]));
    renderNav();
    expect(await screen.findByTestId("ops-nav")).toHaveAccessibleName("Shop operations");
    expect(shopLinks().map((l) => [l.textContent, l.getAttribute("href"), l.getAttribute("data-shop-id")])).toEqual([
      ["Run Mama Mboga Kiambu", `/trade/sell/shops/${SHOP}`, SHOP],
      ["Run Mama Mboga Westlands", `/trade/sell/shops/${SHOP_B}`, SHOP_B],
    ]);
    expect(supplierLinks()).toHaveLength(1);
    expect(supplierLinks()[0]).toHaveTextContent(/^Suppliers$/);
    expect(supplierLinks()[0]).toHaveAttribute("href", `/trade/sell/businesses/${BUSINESS}/suppliers`);
  });

  it("a shop listed under several authorities gets ONE link", async () => {
    mockMemberships.mockResolvedValue(myMemberships([
      authority({ role: "manager", membership_id: "m-1", shops: [KIAMBU, WESTLANDS] }),
      authority({ role: "staff", duty_profile: "cashier", membership_id: "m-2", shop_id: SHOP, shops: [KIAMBU] }),
    ], MANAGER));
    renderNav();
    await screen.findByTestId("ops-nav");
    expect(shopLinks().map((l) => l.getAttribute("data-shop-id"))).toEqual([SHOP, SHOP_B]);
    expect(supplierLinks()).toHaveLength(1);
  });

  it("several businesses: every shop gets its link, and each “Suppliers” entry is named", async () => {
    mockMemberships.mockResolvedValue(myMemberships([
      authority({ shops: [KIAMBU] }),
      authority({ business_id: "biz-2", business_name: "Duka Mpya", role: "manager", membership_id: "m-9", shops: [{ shop_id: "shop-9", name: "Duka Mpya CBD" }] }),
    ]));
    renderNav();
    await screen.findByTestId("ops-nav");
    expect(shopLinks().map((l) => l.getAttribute("href"))).toEqual([`/trade/sell/shops/${SHOP}`, "/trade/sell/shops/shop-9"]);
    expect(supplierLinks().map((l) => [l.textContent, l.getAttribute("href")])).toEqual([
      ["Suppliers: Mama Mboga Ltd", `/trade/sell/businesses/${BUSINESS}/suppliers`],
      ["Suppliers: Duka Mpya", "/trade/sell/businesses/biz-2/suppliers"],
    ]);
  });

  it("a business the backend did not name is shown by its id", async () => {
    mockMemberships.mockResolvedValue(myMemberships([
      authority({ shops: [KIAMBU] }),
      authority({ business_id: "biz-2", business_name: null as unknown as string, shops: [] }),
    ]));
    renderNav();
    await screen.findByTestId("ops-nav");
    expect(supplierLinks().map((l) => l.textContent)).toEqual(["Suppliers: Mama Mboga Ltd", "Suppliers: biz-2"]);
  });

  it.each([
    ["Manager", authority({ role: "manager", membership_id: "m-1", shop_id: SHOP, shops: [KIAMBU] }), MANAGER],
    ["Staff member", authority({ role: "staff", duty_profile: "cashier", membership_id: "m-2", shop_id: SHOP, shops: [KIAMBU] }), STAFF],
  ] as const)("a %s limited to one shop gets that shop's link and NO suppliers link", async (_label, own, user) => {
    mockMemberships.mockResolvedValue(myMemberships([own], user));
    renderNav();
    await screen.findByTestId("ops-nav");
    expect(shopLinks().map((l) => l.getAttribute("href"))).toEqual([`/trade/sell/shops/${SHOP}`]);
    expect(supplierLinks()).toEqual([]);
    expect(screen.queryByText(/Suppliers/)).not.toBeInTheDocument();
  });

  it("shop-limited in one business and business-wide in another: “Suppliers” only for the latter, unnamed", async () => {
    mockMemberships.mockResolvedValue(myMemberships([
      authority({ role: "manager", membership_id: "m-1", shop_id: SHOP, shops: [KIAMBU] }),
      authority({ business_id: "biz-2", business_name: "Duka Mpya", role: "manager", membership_id: "m-9", shops: [{ shop_id: "shop-9", name: "Duka Mpya CBD" }] }),
    ], MANAGER));
    renderNav();
    await screen.findByTestId("ops-nav");
    expect(shopLinks()).toHaveLength(2);
    expect(supplierLinks().map((l) => [l.textContent, l.getAttribute("href")])).toEqual([["Suppliers", "/trade/sell/businesses/biz-2/suppliers"]]);
  });

  it("a business-wide authority over a business with no shop yet still gets “Suppliers”", async () => {
    mockMemberships.mockResolvedValue(myMemberships([authority({ shops: [] })]));
    renderNav();
    await screen.findByTestId("ops-nav");
    expect(shopLinks()).toEqual([]);
    expect(supplierLinks()).toHaveLength(1);
  });

  it("a forged role in localStorage adds nothing: only the backend's answer is used", async () => {
    window.localStorage.setItem("role", "owner");
    window.localStorage.setItem("weespas_user", JSON.stringify({ role: "admin", business_role: "owner" }));
    renderNav();
    await settled();
    expect(screen.queryByTestId("ops-nav")).not.toBeInTheDocument();
    window.localStorage.clear();
  });
});
