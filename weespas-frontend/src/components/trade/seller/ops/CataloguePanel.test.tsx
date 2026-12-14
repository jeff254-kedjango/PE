// CataloguePanel: the branch's items in the status the service gives them, a form that creates a DRAFT
// (price in integer cents), and for one opened item its details, publishing (an ACTION, never a state),
// variants and history — every control offered only where the backend's introspection allows it.
import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, fireEvent, waitFor, within } from "@testing-library/react";

vi.mock("../../../../api/shopOperations", async (importOriginal) => {
  const { mockShopOpsApi } = await import("../../../../test-utils/shopOpsMock");
  return mockShopOpsApi(await importOriginal<typeof import("../../../../api/shopOperations")>());
});
const toast = { success: vi.fn(), error: vi.fn(), info: vi.fn() };
vi.mock("../../../../context/ToastContext", () => ({ useToast: () => ({ toast }) }));

import * as ops from "../../../../api/shopOperations";
import type { PermissionsMineOut } from "../../../../api/governance";
import { SHOP_OPS_NETWORK_FUNCTIONS } from "../../../../test-utils/shopOpsMock";
import { MANAGER, OWNER, SESSION, SHOP, renderTeam } from "../../../../test-utils/governanceHarness";
import { ITEM, VARIANT, catalogueItem, opsPermissions, opsRefusal, page, variant } from "../../../../test-utils/shopOpsHarness";
import CataloguePanel from "./CataloguePanel";

const listCatalogue = vi.mocked(ops.listCatalogue);
const getCategories = vi.mocked(ops.getCatalogueCategories);
const getItem = vi.mocked(ops.getCatalogueItem);
const createItem = vi.mocked(ops.createCatalogueItem);
const updateItem = vi.mocked(ops.updateCatalogueItem);
const publishItem = vi.mocked(ops.publishCatalogueItem);
const withdrawItem = vi.mocked(ops.withdrawCatalogueItem);
const addVariant = vi.mocked(ops.addVariant);
const updateVariant = vi.mocked(ops.updateVariant);
const archiveVariant = vi.mocked(ops.archiveVariant);

const WRITES = [createItem, updateItem, publishItem, withdrawItem, addVariant, updateVariant, archiveVariant];
const READ_ONLY = opsPermissions("manager", {
  "catalogue.listing.create": "denied", "catalogue.listing.update": "denied", "catalogue.publish": "denied",
  "catalogue.variant.manage": "denied",
});
const WITH_VARIANT = { has_variants: true, stock_qty: 4, variants: [variant()] };

function renderPanel(mine: PermissionsMineOut = opsPermissions("owner"), me: string | null = null) {
  return renderTeam(<CataloguePanel session={SESSION} shopId={SHOP} mine={mine} me={me} />);
}

const noOpsCall = () => {
  for (const name of SHOP_OPS_NETWORK_FUNCTIONS) expect(vi.mocked(ops[name]), name).not.toHaveBeenCalled();
};
const noWrite = () => { for (const fn of WRITES) expect(fn).not.toHaveBeenCalled(); };
const type = (el: HTMLElement, value: string) => fireEvent.change(el, { target: { value } });

const createForm = () => within(screen.getByRole("form", { name: "New item (created as a draft)" }));
const detail = () => within(screen.getByTestId("item-detail"));
const detailsForm = () => within(screen.getByRole("form", { name: "Item details" }));
const variantForm = () => within(screen.getByRole("form", { name: "Add a variant" }));

/** Arrange the single-item read, render, open the listed item and wait for its detail. */
async function openItem(item = catalogueItem(), mine?: PermissionsMineOut, me: string | null = null) {
  listCatalogue.mockResolvedValue(page("items", [{ ...item, history: null }]));
  getItem.mockResolvedValue(item);
  renderPanel(mine, me);
  fireEvent.click(await screen.findByRole("button", { name: `Open ${item.title}` }));
  await screen.findByTestId("item-detail");
}

beforeEach(() => {
  vi.resetAllMocks();
  listCatalogue.mockResolvedValue(page("items", [catalogueItem({ history: null })]));
  getCategories.mockResolvedValue({ categories: [
    { slug: "clothing", name: "Clothing", kind: "product" },
    { slug: "fresh-produce", name: "Fresh produce", kind: "product" },
  ] });
  getItem.mockResolvedValue(catalogueItem());
});

describe("CataloguePanel — the list", () => {
  it("an Owner: the items as returned (status, price, stock), read from the member route", async () => {
    listCatalogue.mockResolvedValue(page("items", [
      catalogueItem({ history: null }),
      catalogueItem({ id: "item-2", title: "Haircut", item_kind: "service", status: "published", is_public: true, price_cents: 50050, stock_qty: 0, history: null }),
      catalogueItem({ id: "item-3", title: "Kanga", status: "withdrawn", history: null, has_variants: true, stock_qty: 4,
        variants: [variant(), variant({ id: "var-2", name: "L / Red", is_active: false, stock_qty: 0 })] }),
    ]));
    renderPanel();
    const table = await screen.findByRole("table", { name: "Catalogue items of this branch" });
    expect(listCatalogue).toHaveBeenCalledWith(SESSION, SHOP, { status: undefined, limit: 50, cursor: undefined });
    const rows = within(table).getAllByTestId("catalogue-row");
    expect(rows.map((r) => r.getAttribute("data-item-id"))).toEqual([ITEM, "item-2", "item-3"]);
    const cells = (row: HTMLElement) => [within(row).getByRole("rowheader"), ...within(row).getAllByRole("cell")].slice(0, 4).map((c) => c.textContent);
    expect(cells(rows[0])).toEqual(["T-shirtProduct", "Draft", "KES 1,200", "9"]);
    expect(cells(rows[1])).toEqual(["HaircutService", "Published", "KES 500.50", "0"]);
    expect(cells(rows[2])).toEqual(["KangaProduct · 1 variant", "Withdrawn", "KES 1,200", "4"]);
    expect(within(table).getAllByTestId("item-status").map((s) => s.getAttribute("data-status"))).toEqual(["draft", "published", "withdrawn"]);
    for (const title of ["T-shirt", "Haircut", "Kanga"]) expect(screen.getByRole("button", { name: `Open ${title}` })).toBeEnabled();
    // Nothing is opened, and no single item read, until asked.
    expect(screen.queryByTestId("item-detail")).not.toBeInTheDocument();
    expect(getItem).not.toHaveBeenCalled();
    noWrite();
  });

  it("the status filter asks the service for that status", async () => {
    renderPanel();
    await screen.findByTestId("catalogue-table");
    listCatalogue.mockResolvedValue(page("items", []));
    const filter = screen.getByRole("combobox", { name: /^Status/ });
    expect(within(filter).getAllByRole("option").map((o) => o.textContent)).toEqual(["All but removed", "Draft", "Published", "Withdrawn", "Removed"]);
    type(filter, "published");
    expect(await screen.findByTestId("catalogue-empty")).toHaveTextContent("No published items.");
    expect(listCatalogue).toHaveBeenLastCalledWith(SESSION, SHOP, { status: "published", limit: 50, cursor: undefined });
    expect(screen.queryByTestId("catalogue-table")).not.toBeInTheDocument();
  });

  it("older items are asked for with the server's cursor", async () => {
    listCatalogue.mockResolvedValueOnce(page("items", [catalogueItem({ history: null })], "cursor-2"));
    listCatalogue.mockResolvedValueOnce(page("items", [catalogueItem({ id: "item-2", title: "Kanga", history: null })]));
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: "Load older items" }));
    await waitFor(() => expect(screen.getAllByTestId("catalogue-row")).toHaveLength(2));
    expect(listCatalogue).toHaveBeenLastCalledWith(SESSION, SHOP, { status: undefined, limit: 50, cursor: "cursor-2" });
    expect(screen.queryByRole("button", { name: "Load older items" })).not.toBeInTheDocument();
  });

  it("an empty catalogue is said; the draft form is still offered", async () => {
    listCatalogue.mockResolvedValue(page("items", []));
    renderPanel();
    expect(await screen.findByTestId("catalogue-empty")).toHaveTextContent("This branch has no catalogue items yet.");
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create draft" })).toBeEnabled();
  });
});

describe("CataloguePanel — creating a draft", () => {
  it("sends the contract's body with the price in integer cents, then opens the draft the service returned", async () => {
    const created = catalogueItem({ id: "item-9", title: "Kanga", description: "Hand printed", price_cents: 15050, stock_qty: 3, low_stock_threshold: 1 });
    createItem.mockResolvedValue(created);
    getItem.mockResolvedValue(created);
    renderPanel();
    await screen.findByTestId("catalogue-table");
    const form = createForm();
    type(form.getByLabelText("Title"), "Kanga");
    type(form.getByLabelText("Price (KES)"), "150.50");
    type(form.getByLabelText("Kind"), "product");
    type(await form.findByRole("combobox", { name: "Category" }), "clothing");
    type(form.getByLabelText("Pricing"), "bargain");
    type(form.getByLabelText("Opening stock"), "3");
    type(form.getByLabelText("Low-stock threshold"), "1");
    type(form.getByLabelText(/^Description/), "Hand printed");
    fireEvent.click(form.getByRole("button", { name: "Create draft" }));

    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Draft created. It is not visible to customers until you publish it."));
    expect(createItem.mock.calls).toStrictEqual([[SESSION, SHOP, {
      title: "Kanga", price_cents: 15050, item_kind: "product", pricing_mode: "bargain", stock_qty: 3, low_stock_threshold: 1,
      description: "Hand printed", product_category: "clothing",
    }]]);
    // The draft is opened from the service's own single-item read, and shown as a draft, not public.
    const opened = await screen.findByTestId("item-detail");
    expect(opened).toHaveAttribute("data-item-id", "item-9");
    expect(getItem.mock.calls).toStrictEqual([[SESSION, SHOP, "item-9"]]);
    expect(within(opened).getByTestId("item-status")).toHaveAttribute("data-status", "draft");
    expect(within(opened).getByTestId("item-visibility")).toHaveTextContent("Visible to customers: no (as the service reports). A draft is seen only by this shop’s members.");
    // The form is emptied for the next item.
    expect(createForm().getByLabelText("Title")).toHaveValue("");
    expect(createForm().getByLabelText("Price (KES)")).toHaveValue(null);
    expect(publishItem).not.toHaveBeenCalled();
  });

  it("only a title and a price: no description and no category key is sent", async () => {
    createItem.mockResolvedValue(catalogueItem({ id: "item-9", title: "Sukuma" }));
    renderPanel();
    await screen.findByTestId("catalogue-table");
    type(createForm().getByLabelText("Title"), "Sukuma");
    type(createForm().getByLabelText("Price (KES)"), "30");
    fireEvent.click(createForm().getByRole("button", { name: "Create draft" }));
    await waitFor(() => expect(createItem).toHaveBeenCalled());
    expect(createItem.mock.calls).toStrictEqual([[SESSION, SHOP, {
      title: "Sukuma", price_cents: 3000, item_kind: "product", pricing_mode: "fixed", stock_qty: 0, low_stock_threshold: 0,
    }]]);
  });

  it("a service: item_kind is sent as chosen", async () => {
    createItem.mockResolvedValue(catalogueItem({ id: "item-9", title: "Haircut", item_kind: "service" }));
    renderPanel();
    await screen.findByTestId("catalogue-table");
    type(createForm().getByLabelText("Title"), "Haircut");
    type(createForm().getByLabelText("Price (KES)"), "500");
    type(createForm().getByLabelText("Kind"), "service");
    fireEvent.click(createForm().getByRole("button", { name: "Create draft" }));
    await waitFor(() => expect(createItem).toHaveBeenCalled());
    expect(createItem.mock.calls[0][2]).toStrictEqual({
      title: "Haircut", price_cents: 50000, item_kind: "service", pricing_mode: "fixed", stock_qty: 0, low_stock_threshold: 0,
    });
  });

  it("a price that is not a number is not sent at all", async () => {
    renderPanel();
    await screen.findByTestId("catalogue-table");
    type(createForm().getByLabelText("Title"), "Kanga");
    fireEvent.submit(screen.getByTestId("catalogue-create-form"));
    expect(createForm().getByRole("alert")).toHaveTextContent("Enter the price as a number.");
    await Promise.resolve();
    noWrite();
  });

  it.each([
    [409, "shop-location-unmapped", "Not created. This shop has no point on the map yet. The Owner sets it in the shop’s location first."],
    [422, "category-unknown", "Not created. That category is not in the service’s list."],
  ])("%i %s: the refusal in the form, no toast, nothing opened, what was typed is kept", async (status, code, text) => {
    createItem.mockRejectedValue(opsRefusal(status, code));
    renderPanel();
    await screen.findByTestId("catalogue-table");
    type(createForm().getByLabelText("Title"), "Kanga");
    type(createForm().getByLabelText("Price (KES)"), "150");
    fireEvent.click(createForm().getByRole("button", { name: "Create draft" }));
    const alert = await createForm().findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", code);
    expect(alert).toHaveTextContent(text);
    expect(toast.success).not.toHaveBeenCalled();
    expect(screen.queryByTestId("item-detail")).not.toBeInTheDocument();
    expect(getItem).not.toHaveBeenCalled();
    expect(createForm().getByLabelText("Title")).toHaveValue("Kanga");
  });

  it("403 permission-denied names the permission the backend refused", async () => {
    createItem.mockRejectedValue(opsRefusal(403, "permission-denied", {}, "catalogue.listing.create"));
    renderPanel();
    await screen.findByTestId("catalogue-table");
    type(createForm().getByLabelText("Title"), "Kanga");
    type(createForm().getByLabelText("Price (KES)"), "150");
    fireEvent.click(createForm().getByRole("button", { name: "Create draft" }));
    const alert = await createForm().findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "permission-denied");
    expect(alert).toHaveTextContent("Not created. Your role does not allow this (permission: catalogue.listing.create).");
    expect(toast.success).not.toHaveBeenCalled();
  });
});

describe("CataloguePanel — one opened item", () => {
  it("opening an item reads it from the service and shows its details; Close puts it away", async () => {
    await openItem();
    expect(getItem.mock.calls).toStrictEqual([[SESSION, SHOP, ITEM]]);
    expect(screen.getByTestId("item-detail")).toHaveAttribute("data-item-id", ITEM);
    expect(detail().getByRole("heading", { name: /^T-shirt/ })).toHaveTextContent("T-shirt Draft");
    expect(screen.getByTestId("catalogue-row")).toHaveAttribute("aria-current", "true");

    const form = detailsForm();
    expect(form.getByLabelText("Title")).toHaveValue("T-shirt");
    expect(form.getByLabelText("Price (KES)")).toHaveValue(1200);
    expect(form.getByLabelText("Kind")).toHaveValue("product");
    expect(form.getByLabelText("Category")).toHaveValue("clothing");
    expect(form.getByLabelText("Pricing")).toHaveValue("fixed");
    expect(form.getByLabelText("Low-stock threshold")).toHaveValue(2);
    expect(form.getByLabelText("Description")).toHaveValue("Cotton");
    expect(form.getByRole("button", { name: "Save details" })).toBeEnabled();
    expect(detail().getByTestId("item-visibility")).toHaveTextContent("Stock in this item: 9.");

    fireEvent.click(detail().getByRole("button", { name: "Close" }));
    expect(screen.queryByTestId("item-detail")).not.toBeInTheDocument();
    expect(screen.getByTestId("catalogue-row")).not.toHaveAttribute("aria-current");
    noWrite();
  });

  it.each([
    ["draft", false, "no"],
    ["published", true, "yes"],
    ["published", false, "no"], // published but not active: the service says it is not public
    ["withdrawn", false, "no"],
  ] as const)("“Visible to customers” is the service's is_public (%s, is_public %s → %s)", async (status, isPublic, word) => {
    await openItem(catalogueItem({ status, is_public: isPublic }));
    const line = detail().getByTestId("item-visibility");
    expect(line).toHaveAttribute("data-public", String(isPublic));
    expect(line).toHaveTextContent(`Visible to customers: ${word} (as the service reports).`);
  });

  it("a successful read never passes through a refusal: no alert is shown at any moment while the item opens", async () => {
    const alerts: string[] = [];
    const collect = (records: MutationRecord[]) => {
      for (const record of records) {
        for (const node of Array.from(record.addedNodes)) {
          if (!(node instanceof HTMLElement)) continue;
          for (const el of [node, ...Array.from(node.querySelectorAll<HTMLElement>("[role=alert]"))]) {
            if (el.getAttribute("role") === "alert") alerts.push(el.textContent ?? "");
          }
        }
      }
    };
    const observer = new MutationObserver(collect);
    observer.observe(document.body, { childList: true, subtree: true });
    try {
      await openItem();
      expect(detailsForm().getByLabelText("Title")).toHaveValue("T-shirt");
      collect(observer.takeRecords());
    } finally {
      observer.disconnect();
    }
    expect(alerts).toEqual([]);
  });

  it("the history rows: what happened, the status change, who (role and id) and the note", async () => {
    await openItem(catalogueItem({
      status: "withdrawn",
      history: [
        { event: "created", from_status: null, to_status: "draft", actor_user_uuid: OWNER, actor_role: "owner", note: null, at: "2026-12-07T08:00:00Z" },
        { event: "published", from_status: "draft", to_status: "published", actor_user_uuid: MANAGER, actor_role: "manager", note: "ready", at: "2026-12-07T09:00:00Z" },
        { event: "withdrawn", from_status: "published", to_status: "withdrawn", actor_user_uuid: OWNER, actor_role: "owner", note: "out of season", at: "2026-12-07T10:00:00Z" },
      ],
    }), undefined, OWNER);
    const table = screen.getByRole("table", { name: "Who created, published and withdrew this item" });
    const rows = within(table).getAllByTestId("item-event");
    expect(rows.map((r) => r.getAttribute("data-event"))).toEqual(["created", "published", "withdrawn"]);
    const cells = (row: HTMLElement) => within(row).getAllByRole("cell").slice(1).map((c) => c.textContent);
    expect(cells(rows[0])).toEqual(["CreatedDraft", `Owner${OWNER} (you)`, "—"]);
    expect(cells(rows[1])).toEqual(["PublishedDraft → Published", `Manager${MANAGER}`, "ready"]);
    expect(cells(rows[2])).toEqual(["WithdrawnPublished → Withdrawn", `Owner${OWNER} (you)`, "out of season"]);
  });

  it("while the item is being read: a status line, no detail", async () => {
    getItem.mockReturnValue(new Promise(() => undefined));
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: "Open T-shirt" }));
    expect(screen.getByText("Loading the item…")).toHaveAttribute("role", "status");
    expect(screen.queryByTestId("item-detail")).not.toBeInTheDocument();
  });

  it("the item read is refused (404 item-not-found): the refusal, no detail and no control for it", async () => {
    getItem.mockRejectedValue(opsRefusal(404, "item-not-found"));
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: "Open T-shirt" }));
    const alert = await screen.findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "item-not-found");
    expect(alert).toHaveTextContent("Couldn’t load the item. That item is not in this shop (or is not available).");
    expect(screen.queryByTestId("item-detail")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Publish" })).not.toBeInTheDocument();
    expect(screen.queryByRole("form", { name: "Add a variant" })).not.toBeInTheDocument();
  });
});

describe("CataloguePanel — publishing is an action the service decides", () => {
  it.each(["draft", "withdrawn"] as const)("a %s item: Publish is offered, Withdraw is not; the status shown afterwards is the answer's", async (status) => {
    await openItem(catalogueItem({ status }));
    expect(detail().queryByRole("button", { name: "Withdraw" })).not.toBeInTheDocument();
    const published = catalogueItem({ status: "published", is_public: true });
    publishItem.mockImplementation(async () => { getItem.mockResolvedValue(published); return published; });
    fireEvent.click(detail().getByRole("button", { name: "Publish" }));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Published."));
    expect(publishItem.mock.calls).toStrictEqual([[SESSION, SHOP, ITEM, undefined]]);
    await waitFor(() => expect(detail().getByTestId("item-status")).toHaveAttribute("data-status", "published"));
    expect(detail().getByTestId("item-visibility")).toHaveTextContent("Visible to customers: yes");
    expect(detail().getByRole("button", { name: "Withdraw" })).toBeEnabled();
    expect(detail().queryByRole("button", { name: "Publish" })).not.toBeInTheDocument();
  });

  it("a published item: Withdraw with the optional reason; Publish is not offered", async () => {
    await openItem(catalogueItem({ status: "published", is_public: true }));
    expect(detail().queryByRole("button", { name: "Publish" })).not.toBeInTheDocument();
    const withdrawn = catalogueItem({ status: "withdrawn", is_public: false });
    withdrawItem.mockImplementation(async () => { getItem.mockResolvedValue(withdrawn); return withdrawn; });
    type(detail().getByLabelText(/^Reason/), "  Out of season ");
    fireEvent.click(detail().getByRole("button", { name: "Withdraw" }));
    fireEvent.click(detail().getByTestId("item-withdraw-confirm"));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Withdrawn."));
    expect(withdrawItem.mock.calls).toStrictEqual([[SESSION, SHOP, ITEM, "Out of season"]]);
    expect(publishItem).not.toHaveBeenCalled();
    await waitFor(() => expect(detail().getByTestId("item-status")).toHaveAttribute("data-status", "withdrawn"));
    expect(detail().getByTestId("item-visibility")).toHaveTextContent("Visible to customers: no");
    expect(detail().getByRole("button", { name: "Publish" })).toBeEnabled();
  });

  it("Withdraw without a reason sends none", async () => {
    await openItem(catalogueItem({ status: "published", is_public: true }));
    withdrawItem.mockResolvedValue(catalogueItem({ status: "withdrawn" }));
    fireEvent.click(detail().getByRole("button", { name: "Withdraw" }));
    fireEvent.click(detail().getByTestId("item-withdraw-confirm"));
    await waitFor(() => expect(withdrawItem).toHaveBeenCalled());
    expect(withdrawItem.mock.calls).toStrictEqual([[SESSION, SHOP, ITEM, undefined]]);
  });

  it("a removed item: neither Publish nor Withdraw, no edit, no variant control", async () => {
    await openItem(catalogueItem({ status: "removed", ...WITH_VARIANT }));
    expect(detail().getByTestId("item-status")).toHaveAttribute("data-status", "removed");
    expect(detail().getByTestId("item-publishing")).toHaveTextContent("A removed item cannot be published again.");
    expect(detail().getAllByRole("button").map((b) => b.textContent)).toEqual(["Close"]);
    expect(detailsForm().getByLabelText("Title")).toBeDisabled();
    expect(detailsForm().getByText("A removed item is not edited.")).toBeInTheDocument();
    expect(screen.queryByRole("form", { name: "Add a variant" })).not.toBeInTheDocument();
    expect(screen.getByTestId("variant-row")).toHaveTextContent("M / Blue");
    noWrite();
  });

  it.each([
    [409, "not-publishable", { reason: "variant-required" }, "Nothing was changed. This item cannot be published yet: it has variants but none is active."],
    [409, "not-publishable", { reason: "price-required" }, "Nothing was changed. This item cannot be published yet: it needs a price of at least 1."],
    [409, "already-published", {}, "Nothing was changed. This item is already published."],
    [409, "item-removed", {}, "Nothing was changed. This item was removed and can no longer be changed or published."],
  ])("Publish refused (%i %s %o): the refusal, no toast, the status stays what the service last said", async (status, code, extra, text) => {
    await openItem();
    publishItem.mockRejectedValue(opsRefusal(status, code, extra));
    fireEvent.click(detail().getByRole("button", { name: "Publish" }));
    const alert = await detail().findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", code);
    expect(alert).toHaveTextContent(text);
    expect(toast.success).not.toHaveBeenCalled();
    expect(detail().getByTestId("item-status")).toHaveAttribute("data-status", "draft");
    expect(detail().getByTestId("item-visibility")).toHaveTextContent("Visible to customers: no");
  });

  it("Withdraw refused (409 not-published)", async () => {
    await openItem(catalogueItem({ status: "published", is_public: true }));
    withdrawItem.mockRejectedValue(opsRefusal(409, "not-published"));
    fireEvent.click(detail().getByRole("button", { name: "Withdraw" }));
    fireEvent.click(detail().getByTestId("item-withdraw-confirm"));
    const alert = await detail().findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "not-published");
    expect(alert).toHaveTextContent("Nothing was changed. This item is not published, so it cannot be withdrawn.");
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("403 permission-denied on Publish names the permission", async () => {
    await openItem();
    publishItem.mockRejectedValue(opsRefusal(403, "permission-denied", {}, "catalogue.publish"));
    fireEvent.click(detail().getByRole("button", { name: "Publish" }));
    const alert = await detail().findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "permission-denied");
    expect(alert).toHaveTextContent("Nothing was changed. Your role does not allow this (permission: catalogue.publish).");
    expect(toast.success).not.toHaveBeenCalled();
  });
});

describe("CataloguePanel — editing the details", () => {
  it("sends only the changed fields; a new price in integer cents", async () => {
    await openItem();
    updateItem.mockResolvedValue(catalogueItem());
    type(detailsForm().getByLabelText("Price (KES)"), "1300.25");
    fireEvent.click(detailsForm().getByRole("button", { name: "Save details" }));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Item saved."));
    expect(updateItem.mock.calls).toStrictEqual([[SESSION, SHOP, ITEM, { price_cents: 130025 }]]);
  });

  it("every editable field, a cleared description and category as null — never the stock", async () => {
    await openItem();
    updateItem.mockResolvedValue(catalogueItem());
    const form = detailsForm();
    type(form.getByLabelText("Title"), "Polo shirt");
    type(form.getByLabelText("Description"), "");
    type(form.getByLabelText("Kind"), "service");
    type(form.getByLabelText("Category"), "");
    type(form.getByLabelText("Pricing"), "bargain");
    type(form.getByLabelText("Low-stock threshold"), "5");
    fireEvent.click(form.getByRole("button", { name: "Save details" }));
    await waitFor(() => expect(updateItem).toHaveBeenCalled());
    expect(updateItem.mock.calls).toStrictEqual([[SESSION, SHOP, ITEM, {
      title: "Polo shirt", description: null, item_kind: "service", product_category: null, pricing_mode: "bargain", low_stock_threshold: 5,
    }]]);
    expect(detailsForm().queryByLabelText(/stock$/i)).not.toBeInTheDocument();
  });

  it("saving with nothing changed sends nothing", async () => {
    await openItem();
    fireEvent.click(detailsForm().getByRole("button", { name: "Save details" }));
    await Promise.resolve();
    noWrite();
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("409 pricing-mode-with-variants: the refusal in the details form, no toast, the choice kept", async () => {
    await openItem(catalogueItem(WITH_VARIANT));
    updateItem.mockRejectedValue(opsRefusal(409, "pricing-mode-with-variants"));
    type(detailsForm().getByLabelText("Pricing"), "bargain");
    fireEvent.click(detailsForm().getByRole("button", { name: "Save details" }));
    const alert = await detailsForm().findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "pricing-mode-with-variants");
    expect(alert).toHaveTextContent("Not saved. An item with variants is fixed-price.");
    expect(updateItem.mock.calls).toStrictEqual([[SESSION, SHOP, ITEM, { pricing_mode: "bargain" }]]);
    expect(toast.success).not.toHaveBeenCalled();
    expect(detailsForm().getByLabelText("Pricing")).toHaveValue("bargain");
  });
});

describe("CataloguePanel — variants", () => {
  it("an item without variants says so, and that adding the first moves its stock", async () => {
    await openItem();
    expect(detail().getByTestId("variants-empty")).toHaveTextContent("This item has no variants: it has one price and one stock figure.");
    expect(screen.queryByTestId("variants-table")).not.toBeInTheDocument();
    expect(variantForm().getByRole("note")).toHaveTextContent("The service moves stock to variants when the first one is added");
  });

  it("the variants as returned: name, attributes, SKU, own price, own stock, state", async () => {
    await openItem(catalogueItem({
      has_variants: true, stock_qty: 4,
      variants: [variant(), variant({ id: "var-2", name: "L / Red", attributes: {}, sku: null, price_cents: 125050, stock_qty: 0, is_active: false })],
    }));
    const table = screen.getByRole("table", { name: "Variants of this item, each with its own price and stock" });
    const rows = within(table).getAllByTestId("variant-row");
    const cells = (row: HTMLElement) => [within(row).getByRole("rowheader"), ...within(row).getAllByRole("cell")].slice(0, 5).map((c) => c.textContent);
    expect(cells(rows[0])).toEqual(["M / Bluesize: M, colour: Blue", "TS-M-BLU", "KES 1,200", "4", "Active"]);
    expect(cells(rows[1])).toEqual(["L / Red", "—", "KES 1,250.50", "0", "Archived"]);
    expect(rows.map((r) => r.getAttribute("data-active"))).toEqual(["true", "false"]);
    expect(within(rows[0]).getByRole("button", { name: "Edit variant M / Blue" })).toBeEnabled();
    expect(within(rows[0]).getByRole("button", { name: "Archive variant M / Blue" })).toBeEnabled();
    // An archived variant is offered nothing.
    expect(within(rows[1]).queryByRole("button")).not.toBeInTheDocument();
    expect(detail().getByTestId("item-visibility")).toHaveTextContent("Stock in this item: 4 (the sum of its active variants).");
    expect(variantForm().queryByRole("note")).not.toBeInTheDocument();
  });

  it("adding a variant: name, price in cents, opening stock, SKU and the attributes parsed from “size: M, colour: Blue”", async () => {
    await openItem();
    addVariant.mockResolvedValue(catalogueItem(WITH_VARIANT));
    const form = variantForm();
    type(form.getByLabelText(/^Name/), "M / Blue");
    type(form.getByLabelText("Price (KES)"), "1250.50");
    type(form.getByLabelText("Opening stock"), "4");
    type(form.getByLabelText(/^SKU/), " TS-M-BLU ");
    type(form.getByLabelText(/^Attributes/), "size: M, colour: Blue");
    fireEvent.click(form.getByRole("button", { name: "Add variant" }));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Variant added."));
    expect(addVariant.mock.calls).toStrictEqual([[SESSION, SHOP, ITEM, {
      name: "M / Blue", price_cents: 125050, stock_qty: 4, attributes: { size: "M", colour: "Blue" }, sku: "TS-M-BLU",
    }]]);
    expect(variantForm().getByLabelText(/^Name/)).toHaveValue("");
    expect(variantForm().getByLabelText(/^Attributes/)).toHaveValue("");
  });

  it("a variant with only a name and a price: no attributes and no SKU key", async () => {
    await openItem();
    addVariant.mockResolvedValue(catalogueItem(WITH_VARIANT));
    type(variantForm().getByLabelText(/^Name/), "Large");
    type(variantForm().getByLabelText("Price (KES)"), "1300");
    fireEvent.click(variantForm().getByRole("button", { name: "Add variant" }));
    await waitFor(() => expect(addVariant).toHaveBeenCalled());
    expect(addVariant.mock.calls).toStrictEqual([[SESSION, SHOP, ITEM, { name: "Large", price_cents: 130000, stock_qty: 0 }]]);
  });

  it("the added variant appears once the service returns it", async () => {
    await openItem();
    const answered = catalogueItem({ ...WITH_VARIANT });
    addVariant.mockImplementation(async () => { getItem.mockResolvedValue(answered); return answered; });
    type(variantForm().getByLabelText(/^Name/), "M / Blue");
    type(variantForm().getByLabelText("Price (KES)"), "1200");
    fireEvent.click(variantForm().getByRole("button", { name: "Add variant" }));
    expect(await screen.findByTestId("variant-row")).toHaveAttribute("data-variant-id", VARIANT);
    expect(screen.queryByTestId("variants-empty")).not.toBeInTheDocument();
  });

  it("attributes that are not “name: value” pairs are not sent", async () => {
    await openItem();
    type(variantForm().getByLabelText(/^Name/), "M / Blue");
    type(variantForm().getByLabelText("Price (KES)"), "1200");
    type(variantForm().getByLabelText(/^Attributes/), "size M");
    fireEvent.click(variantForm().getByRole("button", { name: "Add variant" }));
    expect(await screen.findByTestId("item-input-error")).toHaveTextContent("Write attributes as “name: value”, separated by commas.");
    noWrite();
  });

  it("409 variant-name-taken on adding: the refusal, no toast, what was typed is kept", async () => {
    await openItem(catalogueItem(WITH_VARIANT));
    addVariant.mockRejectedValue(opsRefusal(409, "variant-name-taken"));
    type(variantForm().getByLabelText(/^Name/), "M / Blue");
    type(variantForm().getByLabelText("Price (KES)"), "1200");
    fireEvent.click(variantForm().getByRole("button", { name: "Add variant" }));
    const alert = await detail().findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "variant-name-taken");
    expect(alert).toHaveTextContent("Nothing was changed. This item already has a variant with that name.");
    expect(toast.success).not.toHaveBeenCalled();
    expect(variantForm().getByLabelText(/^Name/)).toHaveValue("M / Blue");
    expect(screen.getAllByTestId("variant-row")).toHaveLength(1);
  });

  it("editing a variant sends only the changed fields", async () => {
    await openItem(catalogueItem(WITH_VARIANT));
    updateVariant.mockResolvedValue(catalogueItem(WITH_VARIANT));
    fireEvent.click(screen.getByRole("button", { name: "Edit variant M / Blue" }));
    const form = within(screen.getByRole("form", { name: "Edit variant M / Blue" }));
    expect(form.getByLabelText("Name")).toHaveValue("M / Blue");
    expect(form.getByLabelText("Price (KES)")).toHaveValue(1200);
    expect(form.getByLabelText("SKU")).toHaveValue("TS-M-BLU");
    type(form.getByLabelText("Price (KES)"), "1100");
    fireEvent.click(form.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Variant saved."));
    expect(updateVariant.mock.calls).toStrictEqual([[SESSION, SHOP, ITEM, VARIANT, { price_cents: 110000 }]]);
    await waitFor(() => expect(screen.queryByRole("form", { name: "Edit variant M / Blue" })).not.toBeInTheDocument());
  });

  it("a new name and a cleared SKU: {name, sku: null}", async () => {
    await openItem(catalogueItem(WITH_VARIANT));
    updateVariant.mockResolvedValue(catalogueItem(WITH_VARIANT));
    fireEvent.click(screen.getByRole("button", { name: "Edit variant M / Blue" }));
    const form = within(screen.getByRole("form", { name: "Edit variant M / Blue" }));
    type(form.getByLabelText("Name"), "Medium / Blue");
    type(form.getByLabelText("SKU"), "");
    fireEvent.click(form.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(updateVariant).toHaveBeenCalled());
    expect(updateVariant.mock.calls).toStrictEqual([[SESSION, SHOP, ITEM, VARIANT, { name: "Medium / Blue", sku: null }]]);
  });

  it("an edit that changes nothing, or is cancelled, sends nothing", async () => {
    await openItem(catalogueItem(WITH_VARIANT));
    fireEvent.click(screen.getByRole("button", { name: "Edit variant M / Blue" }));
    fireEvent.click(within(screen.getByRole("form", { name: "Edit variant M / Blue" })).getByRole("button", { name: "Save" }));
    expect(screen.queryByRole("form", { name: "Edit variant M / Blue" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Edit variant M / Blue" }));
    type(within(screen.getByRole("form", { name: "Edit variant M / Blue" })).getByLabelText("Name"), "Other");
    fireEvent.click(within(screen.getByRole("form", { name: "Edit variant M / Blue" })).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("form", { name: "Edit variant M / Blue" })).not.toBeInTheDocument();
    await Promise.resolve();
    noWrite();
  });

  it("409 variant-name-taken on renaming: the refusal, the edit stays open", async () => {
    await openItem(catalogueItem(WITH_VARIANT));
    updateVariant.mockRejectedValue(opsRefusal(409, "variant-name-taken"));
    fireEvent.click(screen.getByRole("button", { name: "Edit variant M / Blue" }));
    type(within(screen.getByRole("form", { name: "Edit variant M / Blue" })).getByLabelText("Name"), "L / Red");
    fireEvent.click(within(screen.getByRole("form", { name: "Edit variant M / Blue" })).getByRole("button", { name: "Save" }));
    const alert = await detail().findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "variant-name-taken");
    expect(updateVariant.mock.calls).toStrictEqual([[SESSION, SHOP, ITEM, VARIANT, { name: "L / Red" }]]);
    expect(toast.success).not.toHaveBeenCalled();
    expect(within(screen.getByRole("form", { name: "Edit variant M / Blue" })).getByLabelText("Name")).toHaveValue("L / Red");
  });

  it("archiving a variant: DELETE …/variants/{id}; shown archived once the service says so", async () => {
    await openItem(catalogueItem(WITH_VARIANT));
    const answered = catalogueItem({ has_variants: true, stock_qty: 0, variants: [variant({ is_active: false, stock_qty: 0 })] });
    archiveVariant.mockImplementation(async () => { getItem.mockResolvedValue(answered); return answered; });
    fireEvent.click(screen.getByRole("button", { name: "Archive variant M / Blue" }));
    fireEvent.click(screen.getByTestId("variant-archive-confirm"));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Variant archived."));
    expect(archiveVariant.mock.calls).toStrictEqual([[SESSION, SHOP, ITEM, VARIANT]]);
    await waitFor(() => expect(screen.getByTestId("variant-row")).toHaveAttribute("data-active", "false"));
    expect(screen.getByTestId("variant-row")).toHaveTextContent("Archived");
    expect(screen.queryByRole("button", { name: "Archive variant M / Blue" })).not.toBeInTheDocument();
  });

  it("409 variant-has-stock: the refusal, no toast, the variant still active", async () => {
    await openItem(catalogueItem(WITH_VARIANT));
    archiveVariant.mockRejectedValue(opsRefusal(409, "variant-has-stock"));
    fireEvent.click(screen.getByRole("button", { name: "Archive variant M / Blue" }));
    fireEvent.click(screen.getByTestId("variant-archive-confirm"));
    const alert = await detail().findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "variant-has-stock");
    expect(alert).toHaveTextContent("Nothing was changed. This variant still holds stock. Adjust its stock to 0 first.");
    expect(toast.success).not.toHaveBeenCalled();
    expect(screen.getByTestId("variant-row")).toHaveAttribute("data-active", "true");
    expect(screen.getByTestId("variant-stock")).toHaveTextContent("4");
  });
});

describe("CataloguePanel — refused by the introspection", () => {
  it("may not read the storefront: the refusal is the panel and nothing is requested", async () => {
    renderPanel(opsPermissions("manager", { "shop_profile.storefront.read": "denied" }));
    const refused = screen.getByTestId("ops-not-allowed");
    expect(refused).toHaveAttribute("data-permission", "shop_profile.storefront.read");
    expect(refused).toHaveTextContent("your role here (Manager) does not include seeing this branch’s catalogue. Nothing was requested.");
    expect(screen.queryByTestId("catalogue-panel")).not.toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    await Promise.resolve();
    noOpsCall();
  });

  it("a Staff member (every permission denied): not allowed, nothing requested", async () => {
    renderPanel(opsPermissions("staff"));
    expect(screen.getAllByTestId("ops-not-allowed")).toHaveLength(1);
    expect(screen.getByTestId("ops-not-allowed")).toHaveTextContent("your role here (Staff) does not include");
    expect(screen.queryByTestId("catalogue-panel")).not.toBeInTheDocument();
    await Promise.resolve();
    noOpsCall();
  });

  it("may read but change nothing: the list and an opened item are shown — no draft form, save, publish or variant control", async () => {
    await openItem(catalogueItem({ status: "published", is_public: true, ...WITH_VARIANT }), READ_ONLY);
    expect(screen.getByTestId("catalogue-row")).toHaveTextContent("T-shirt");
    expect(detail().getByTestId("item-status")).toHaveAttribute("data-status", "published");
    expect(detail().getByTestId("item-visibility")).toHaveTextContent("Visible to customers: yes");
    expect(screen.getByTestId("variant-row")).toHaveTextContent("M / Blue");
    expect(screen.getByTestId("item-history")).toBeInTheDocument();

    // The only buttons are the two that read or put away: nothing that writes.
    expect(screen.getAllByRole("button").map((b) => b.textContent)).toEqual(["Open T-shirt", "Close"]);
    expect(screen.queryByTestId("catalogue-create-form")).not.toBeInTheDocument();
    expect(screen.queryByTestId("item-publishing")).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/^Reason/)).not.toBeInTheDocument();
    expect(screen.queryByRole("form", { name: "Add a variant" })).not.toBeInTheDocument();
    for (const role of ["textbox", "spinbutton"]) {
      for (const field of screen.getAllByRole(role)) expect(field, role).toBeDisabled();
    }
    for (const name of ["Kind", "Category", "Pricing"]) expect(detailsForm().getByLabelText(name)).toBeDisabled();

    expect(screen.getByTestId("ops-not-allowed")).toHaveAttribute("data-permission", "catalogue.listing.create");
    expect(screen.getByTestId("ops-not-allowed")).toHaveTextContent("does not include creating catalogue items");
    expect(detail().getByText("Your role here does not include publishing or withdrawing items.")).toBeInTheDocument();
    expect(detail().getByText("Your role here does not include changing items.")).toBeInTheDocument();
    expect(detail().getByText("Your role here does not include managing variants.")).toBeInTheDocument();
    fireEvent.submit(screen.getByTestId("item-edit-form"));
    await Promise.resolve();
    noWrite();
  });

  it("each control follows its own permission: may publish, but not create, edit or manage variants", async () => {
    await openItem(catalogueItem(WITH_VARIANT), opsPermissions("manager", {
      "catalogue.listing.create": "denied", "catalogue.listing.update": "denied", "catalogue.variant.manage": "denied",
    }));
    expect(detail().getByRole("button", { name: "Publish" })).toBeEnabled();
    expect(screen.getAllByRole("button").map((b) => b.textContent)).toEqual(["Open T-shirt", "Close", "Publish"]);
  });
});

describe("CataloguePanel — loading and load errors", () => {
  it("while the catalogue is being read: a status line, no table", () => {
    listCatalogue.mockReturnValue(new Promise(() => undefined));
    renderPanel();
    expect(screen.getByRole("status")).toHaveTextContent("Loading the catalogue…");
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(screen.queryByTestId("catalogue-empty")).not.toBeInTheDocument();
  });

  it.each([
    [503, "unavailable", "Couldn’t load the catalogue. The service cannot confirm your session right now. Try again in a moment."],
    [404, "not-found", "Couldn’t load the catalogue. Nothing to show here."],
  ])("the list read is refused (%i %s): the refusal, no table and no “empty” claim", async (status, code, text) => {
    listCatalogue.mockRejectedValue(opsRefusal(status, code));
    renderPanel();
    const alert = await screen.findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", code);
    expect(alert).toHaveTextContent(text);
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(screen.queryByTestId("catalogue-empty")).not.toBeInTheDocument();
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    expect(listCatalogue).toHaveBeenCalledTimes(1);
    noWrite();
  });
});
