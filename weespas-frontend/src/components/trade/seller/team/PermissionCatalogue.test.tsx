// PermissionCatalogue: a read-only rendering of GET /permissions/catalogue, labelled from the backend's policy.
import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, within } from "@testing-library/react";

vi.mock("../../../../api/governance", async (importOriginal) => {
  const { mockGovernanceApi } = await import("../../../../test-utils/governanceMock");
  return mockGovernanceApi(await importOriginal<typeof import("../../../../api/governance")>());
});

import { getPermissionCatalogue } from "../../../../api/governance";
import { POLICY, SESSION, catalogue, refusal, renderTeam } from "../../../../test-utils/governanceHarness";
import PermissionCatalogue from "./PermissionCatalogue";

const mockCatalogue = vi.mocked(getPermissionCatalogue);
const renderView = () => renderTeam(<PermissionCatalogue session={SESSION} />);

beforeEach(() => {
  vi.resetAllMocks();
  mockCatalogue.mockResolvedValue(catalogue());
});

describe("PermissionCatalogue", () => {
  it("says it is loading until the backend answers", () => {
    mockCatalogue.mockReturnValue(new Promise(() => undefined));
    renderView();
    expect(screen.getByRole("status")).toHaveTextContent("Loading the permission catalogue…");
  });

  it("shows the backend’s refusal when it cannot be loaded", async () => {
    mockCatalogue.mockRejectedValue(refusal(503, "unavailable"));
    renderView();
    expect(await screen.findByTestId("team-refusal")).toHaveTextContent("Couldn’t load the permission catalogue.");
    expect(screen.queryByTestId("catalogue-area")).not.toBeInTheDocument();
  });

  it("names the policy in force as the backend returned it, and says the grid awaits the Owner’s decision", async () => {
    renderView();
    expect(await screen.findByTestId("catalogue-policy")).toHaveTextContent(POLICY);
    expect(screen.getByTestId("catalogue-awaiting")).toHaveTextContent(
      "The detailed permission grid has not been decided yet (awaiting the Project Owner’s decision).",
    );
  });

  it("does not claim the grid is undecided once the backend reports an approved grid", async () => {
    mockCatalogue.mockResolvedValue(catalogue({ policy: "approved grid (OD-29/2027-01)" }));
    renderView();
    expect(await screen.findByTestId("catalogue-policy")).toHaveTextContent("approved grid (OD-29/2027-01)");
    expect(screen.queryByTestId("catalogue-awaiting")).not.toBeInTheDocument();
  });

  it("lists each duty profile with its bundle — empty ones said to be empty", async () => {
    mockCatalogue.mockResolvedValue(catalogue({ duty_profiles: [
      { key: "cashier", title: "Cashier", permissions: [] },
      { key: "stock_assistant", title: "Stock assistant", permissions: ["inventory.stock.adjust", "inventory.stock.read"] },
    ] }));
    renderView();
    const items = within(await screen.findByTestId("catalogue-profiles")).getAllByRole("listitem");
    expect(items[0]).toHaveTextContent("Cashier — no shop permissions in force");
    expect(items[1]).toHaveTextContent("Stock assistant — 2 permissions: inventory.stock.adjust, inventory.stock.read");
  });

  it("renders every area and permission with the outcome per role and per duty profile, as returned", async () => {
    const data = catalogue();
    data.areas[0].permissions[0].staff = { cashier: "approval_required", stock_assistant: "allowed" };
    mockCatalogue.mockResolvedValue(data);
    renderView();
    const areas = await screen.findAllByTestId("catalogue-area");
    expect(areas).toHaveLength(2);
    expect(within(areas[0]).getByRole("heading")).toHaveTextContent("Catalogue, media, variants, prices, discounts and promotions");
    const headers = within(areas[0]).getAllByRole("columnheader").map((h) => h.textContent);
    expect(headers).toEqual(["Permission", "Status", "Owner", "Manager", "Staff: Cashier", "Staff: Stock assistant"]);

    const [create, variant] = within(areas[0]).getAllByTestId("catalogue-permission");
    expect(create).toHaveTextContent("Create a product, service or post");
    expect(create).toHaveTextContent("catalogue.listing.create");
    expect(within(create).getAllByRole("cell").map((c) => c.textContent))
      .toEqual(["In use", "Allowed", "Allowed", "Needs approval", "Allowed"]);
    expect(within(variant).getAllByRole("cell").map((c) => c.textContent))
      .toEqual(["Planned (WP-C9)", "Allowed", "Allowed", "Not allowed", "Not allowed"]);

    const [read] = within(areas[1]).getAllByTestId("catalogue-permission");
    expect(within(read).getAllByRole("cell").map((c) => c.textContent))
      .toEqual(["In use", "Allowed", "Not allowed", "Not allowed", "Not allowed"]);
  });

  it("is read-only: there is nothing to press or type", async () => {
    renderView();
    await screen.findAllByTestId("catalogue-area");
    expect(screen.queryAllByRole("button")).toHaveLength(0);
    expect(screen.queryAllByRole("textbox")).toHaveLength(0);
    expect(screen.queryAllByRole("checkbox")).toHaveLength(0);
    expect(screen.queryAllByRole("combobox")).toHaveLength(0);
  });
});
