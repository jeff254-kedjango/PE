// SuppliersPanel: the suppliers of a business and what each charges — private, business-level records read
// and written through the member routes only; the backend's refusal is what is shown.
import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, fireEvent, waitFor, within } from "@testing-library/react";

vi.mock("../../../../api/shopOperations", async (importOriginal) => {
  const { mockShopOpsApi } = await import("../../../../test-utils/shopOpsMock");
  return mockShopOpsApi(await importOriginal<typeof import("../../../../api/shopOperations")>());
});
const toast = { success: vi.fn(), error: vi.fn(), info: vi.fn() };
vi.mock("../../../../context/ToastContext", () => ({ useToast: () => ({ toast }) }));

import * as ops from "../../../../api/shopOperations";
import type { ShopRef } from "../../../../api/governance";
import type { SupplierPrice } from "../../../../api/shopOperations";
import { BUSINESS, SESSION, SHOP, renderTeam } from "../../../../test-utils/governanceHarness";
import { ITEM, SHOP_B, VARIANT, inventoryRow, opsRefusal, page, supplier } from "../../../../test-utils/shopOpsHarness";
import { formatWhen } from "../team/teamText";
import SuppliersPanel from "./SuppliersPanel";

const mockList = vi.mocked(ops.listSuppliers);
const mockGet = vi.mocked(ops.getSupplier);
const mockCreate = vi.mocked(ops.createSupplier);
const mockUpdate = vi.mocked(ops.updateSupplier);
const mockPutPrice = vi.mocked(ops.putSupplierPrice);
const mockDeletePrice = vi.mocked(ops.deleteSupplierPrice);
const mockInventory = vi.mocked(ops.getInventory);

const TWO_SHOPS: ShopRef[] = [{ shop_id: SHOP, name: "Mama Mboga Kiambu" }, { shop_id: SHOP_B, name: "Mama Mboga Westlands" }];
const SUPPLIER = "sup-1";
const PRICE: SupplierPrice = {
  id: "price-1", listing_id: ITEM, variant_id: null, cost_cents: 3500, currency: "KES", note: "per crate", updated_at: "2026-12-05T08:00:00Z",
};
const STOCK: Record<string, ReturnType<typeof inventoryRow>[]> = {
  [SHOP]: [inventoryRow(), inventoryRow({ listing_id: "item-3", variant_id: VARIANT, title: "T-shirt", variant_name: "M / Blue" })],
  [SHOP_B]: [inventoryRow({ listing_id: "item-2", title: "Sukuma (Westlands)" })],
};

function renderPanel(shops: ShopRef[] = TWO_SHOPS) {
  return renderTeam(<SuppliersPanel session={SESSION} businessId={BUSINESS} shops={shops} />);
}
/** Render and open the (first) supplier. */
async function openSupplier() {
  renderPanel();
  fireEvent.click((await screen.findAllByTestId("supplier-open"))[0]);
  return screen.findByTestId("supplier-detail");
}
const addForm = () => within(screen.getByTestId("supplier-form"));
const editForm = () => within(screen.getByTestId("supplier-edit-form"));
const priceForm = () => within(screen.getByTestId("supplier-price-form"));
const type = (scope: ReturnType<typeof within>, label: string | RegExp, value: string) =>
  fireEvent.change(scope.getByLabelText(label), { target: { value } });
const priceUnits = () => within(priceForm().getByLabelText("Item")).getAllByRole<HTMLOptionElement>("option").map((o) => o.value);
async function choosePricedItem(shop = SHOP, unit = `${ITEM}|`) {
  type(priceForm(), "Shop", shop);
  await waitFor(() => expect(priceUnits()).toContain(unit));
  type(priceForm(), "Item", unit);
}

beforeEach(() => {
  vi.resetAllMocks();
  mockList.mockResolvedValue({ suppliers: [supplier()] });
  mockGet.mockResolvedValue(supplier({ prices: [PRICE] }));
  mockInventory.mockImplementation((_s, shopId) => Promise.resolve({ shop_id: shopId, ...page("items", STOCK[shopId] ?? []) }));
});

describe("SuppliersPanel — the list", () => {
  it("asks the business route, active suppliers only, and nothing else", async () => {
    renderPanel();
    await screen.findByTestId("suppliers-table");
    expect(mockList).toHaveBeenCalledTimes(1);
    expect(mockList).toHaveBeenCalledWith(SESSION, BUSINESS, false);
    expect(mockGet).not.toHaveBeenCalled();
    expect(mockInventory).not.toHaveBeenCalled();
  });

  it("each row: the name, the notes, the contact and the state, as returned", async () => {
    mockList.mockResolvedValue({ suppliers: [
      supplier(),
      supplier({ id: "sup-2", name: "Green Growers", contact_name: null, phone: null, email: null, notes: null }),
      supplier({ id: "sup-3", name: "Soko Wholesale", contact_name: null, phone: null, email: "orders@soko.example", is_active: false }),
    ] });
    renderPanel();
    const rows = await screen.findAllByTestId("supplier-row");
    expect(within(rows[0]).getByRole("rowheader")).toHaveTextContent("Fresh Farms Ltddelivers Tuesdays");
    expect(within(rows[0]).getAllByRole("cell").slice(0, 2).map((c) => c.textContent)).toEqual(["W. Kamau · 0711 111111", "Active"]);
    expect(within(rows[1]).getByRole("rowheader")).toHaveTextContent(/^Green Growers$/);
    expect(within(rows[1]).getAllByRole("cell").slice(0, 2).map((c) => c.textContent)).toEqual(["—", "Active"]);
    expect(within(rows[2]).getAllByRole("cell").slice(0, 2).map((c) => c.textContent)).toEqual(["orders@soko.example", "Inactive"]);
    expect(screen.getByTestId("suppliers-panel")).toHaveTextContent("Private to this business");
  });

  it("“Include inactive” asks the server again with include_inactive", async () => {
    renderPanel();
    await screen.findByTestId("suppliers-table");
    mockList.mockResolvedValue({ suppliers: [supplier(), supplier({ id: "sup-2", name: "Old Depot", is_active: false })] });
    fireEvent.click(screen.getByTestId("suppliers-include-inactive"));
    await waitFor(() => expect(mockList).toHaveBeenLastCalledWith(SESSION, BUSINESS, true));
    await waitFor(() => expect(screen.getAllByTestId("supplier-row")).toHaveLength(2));
    expect(screen.getAllByTestId("supplier-row")[1]).toHaveTextContent("Inactive");
  });

  it("no suppliers yet: said as such, and one can be added", async () => {
    mockList.mockResolvedValue({ suppliers: [] });
    renderPanel();
    expect(await screen.findByTestId("suppliers-empty")).toHaveTextContent("This business has no suppliers yet.");
    expect(screen.queryByTestId("suppliers-table")).not.toBeInTheDocument();
    expect(screen.getByTestId("supplier-form")).toBeInTheDocument();
  });

  it("while loading: says so, and shows neither a table nor “empty”", () => {
    mockList.mockReturnValue(new Promise(() => undefined));
    renderPanel();
    expect(screen.getByRole("status")).toHaveTextContent("Loading the suppliers…");
    expect(screen.queryByTestId("suppliers-table")).not.toBeInTheDocument();
    expect(screen.queryByTestId("suppliers-empty")).not.toBeInTheDocument();
  });

  it("403 business-wide-membership-required: the sentence about the whole business, and the add form is NOT offered", async () => {
    mockList.mockRejectedValue(opsRefusal(403, "permission-denied", { reason: "business-wide-membership-required" }, "inventory.supplier.manage"));
    renderPanel();
    const alert = await screen.findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "permission-denied");
    expect(alert).toHaveTextContent(
      "Couldn’t load the suppliers. Suppliers belong to the whole business. Your role covers one shop only, so the service refuses this.");
    expect(screen.queryByTestId("supplier-form")).not.toBeInTheDocument();
    expect(screen.queryByTestId("supplier-create")).not.toBeInTheDocument();
    expect(screen.queryByTestId("suppliers-table")).not.toBeInTheDocument();
    expect(screen.queryByTestId("suppliers-empty")).not.toBeInTheDocument();
    expect(mockCreate).not.toHaveBeenCalled();
  });

  it.each([
    [404, "not-found", "Either this does not exist, or your account has no role in it"],
    [503, "unavailable", "The service cannot confirm your session right now."],
  ])("a load refused with %i %s is shown with its code, never as “no suppliers”, and nothing can be added", async (status, code, sentence) => {
    mockList.mockRejectedValue(opsRefusal(status, code));
    renderPanel();
    const alert = await screen.findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", code);
    expect(alert).toHaveTextContent(sentence);
    expect(screen.queryByTestId("suppliers-empty")).not.toBeInTheDocument();
    expect(screen.queryByTestId("supplier-form")).not.toBeInTheDocument();
  });
});

describe("SuppliersPanel — adding a supplier", () => {
  it("sends the name and ONLY the fields that were filled, trimmed", async () => {
    mockCreate.mockResolvedValue(supplier({ id: "sup-2", name: "Green Growers" }));
    renderPanel();
    await screen.findByTestId("suppliers-table");
    type(addForm(), "Name", "Green Growers");
    type(addForm(), /^Phone/, "  0722 222222 ");
    type(addForm(), /^Email/, "   ");
    fireEvent.submit(screen.getByTestId("supplier-form"));
    await waitFor(() => expect(mockCreate).toHaveBeenCalledTimes(1));
    const [session, business, body] = mockCreate.mock.calls[0];
    expect(session).toBe(SESSION);
    expect(business).toBe(BUSINESS);
    expect(body).toStrictEqual({ name: "Green Growers", phone: "0722 222222" });
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Supplier added."));
    expect(addForm().getByLabelText("Name")).toHaveValue("");
    expect(addForm().getByLabelText(/^Phone/)).toHaveValue("");
  });

  it("every field filled: all of them are sent", async () => {
    mockCreate.mockResolvedValue(supplier({ id: "sup-2" }));
    renderPanel();
    await screen.findByTestId("suppliers-table");
    type(addForm(), "Name", "Green Growers");
    type(addForm(), /^Contact person/, "N. Otieno");
    type(addForm(), /^Phone/, "0722 222222");
    type(addForm(), /^Email/, "sales@green.example");
    type(addForm(), /^Notes/, "cash on delivery");
    fireEvent.submit(screen.getByTestId("supplier-form"));
    await waitFor(() => expect(mockCreate).toHaveBeenCalledTimes(1));
    expect(mockCreate.mock.calls[0][2]).toStrictEqual({
      name: "Green Growers", contact_name: "N. Otieno", phone: "0722 222222", email: "sales@green.example", notes: "cash on delivery",
    });
  });

  it("after adding, the list is read again", async () => {
    mockCreate.mockResolvedValue(supplier({ id: "sup-2", name: "Green Growers" }));
    renderPanel();
    await screen.findByTestId("suppliers-table");
    mockList.mockResolvedValue({ suppliers: [supplier(), supplier({ id: "sup-2", name: "Green Growers" })] });
    type(addForm(), "Name", "Green Growers");
    fireEvent.submit(screen.getByTestId("supplier-form"));
    await waitFor(() => expect(screen.getAllByTestId("supplier-row")).toHaveLength(2));
    expect(mockList).toHaveBeenCalledTimes(2);
  });

  it.each([
    [409, "supplier-name-taken", {}, "This business already has a supplier with that name."],
    [403, "permission-denied", { reason: "business-wide-membership-required" }, "Suppliers belong to the whole business."],
  ])("%i %s: shown in the form with its code; what was typed is kept and nothing is claimed", async (status, code, extra, sentence) => {
    mockCreate.mockRejectedValue(opsRefusal(status, code, extra));
    renderPanel();
    await screen.findByTestId("suppliers-table");
    type(addForm(), "Name", "Fresh Farms Ltd");
    fireEvent.submit(screen.getByTestId("supplier-form"));
    const alert = await addForm().findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", code);
    expect(alert).toHaveTextContent("Not added.");
    expect(alert).toHaveTextContent(sentence);
    expect(toast.success).not.toHaveBeenCalled();
    expect(addForm().getByLabelText("Name")).toHaveValue("Fresh Farms Ltd");
  });
});

describe("SuppliersPanel — one supplier", () => {
  it("opening asks for that supplier and shows its details and prices as returned", async () => {
    const detail = await openSupplier();
    expect(mockGet).toHaveBeenCalledWith(SESSION, BUSINESS, SUPPLIER);
    expect(within(detail).getByRole("heading", { level: 3 })).toHaveTextContent(/^Fresh Farms Ltd\s*$/);
    expect(editForm().getByLabelText("Name")).toHaveValue("Fresh Farms Ltd");
    expect(editForm().getByLabelText("Contact person")).toHaveValue("W. Kamau");
    expect(editForm().getByLabelText("Phone")).toHaveValue("0711 111111");
    expect(editForm().getByLabelText("Email")).toHaveValue("");
    expect(editForm().getByLabelText("Notes")).toHaveValue("delivers Tuesdays");
    const row = screen.getByTestId("supplier-price-row");
    expect(within(row).getAllByRole("cell").slice(0, 3).map((c) => c.textContent)).toEqual(["KES 35", "per crate", formatWhen("2026-12-05T08:00:00Z")]);
    expect(screen.getByTestId("supplier-row")).toHaveAttribute("aria-current", "true");
  });

  it("opening a supplier never shows a refusal the backend did not give, not even for a moment", async () => {
    renderPanel();
    const open = await screen.findByTestId("supplier-open");
    // Every node ever added is recorded, so an alert that was rendered and replaced straight away is seen too.
    const seen: string[] = [];
    const collect = (records: MutationRecord[]) => {
      for (const record of records) {
        for (const node of Array.from(record.addedNodes)) {
          if (!(node instanceof HTMLElement)) continue;
          const alerts = node.matches("[data-testid='ops-refusal']") ? [node] : Array.from(node.querySelectorAll<HTMLElement>("[data-testid='ops-refusal']"));
          for (const alert of alerts) seen.push(alert.textContent ?? "");
        }
      }
    };
    const observer = new MutationObserver(collect);
    observer.observe(document.body, { childList: true, subtree: true });
    fireEvent.click(open);
    await screen.findByTestId("supplier-detail");
    collect(observer.takeRecords());
    observer.disconnect();
    expect(seen).toEqual([]);
  });

  it("the supplier asked for is the row that was opened", async () => {
    mockList.mockResolvedValue({ suppliers: [supplier(), supplier({ id: "sup-2", name: "Green Growers" })] });
    mockGet.mockImplementation((_s, _b, id) => Promise.resolve(supplier({ id, name: "Green Growers", prices: [] })));
    renderPanel();
    fireEvent.click((await screen.findAllByTestId("supplier-open"))[1]);
    await screen.findByTestId("supplier-detail");
    expect(mockGet).toHaveBeenCalledTimes(1);
    expect(mockGet).toHaveBeenCalledWith(SESSION, BUSINESS, "sup-2");
    expect(screen.getByTestId("supplier-prices-empty")).toHaveTextContent("No price is recorded for this supplier.");
  });

  it("404 supplier-not-found: the refusal instead of the detail", async () => {
    mockGet.mockRejectedValue(opsRefusal(404, "supplier-not-found"));
    renderPanel();
    fireEvent.click(await screen.findByTestId("supplier-open"));
    const alert = await screen.findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "supplier-not-found");
    expect(alert).toHaveTextContent("Couldn’t load the supplier. That supplier is not in this business.");
    expect(screen.queryByTestId("supplier-detail")).not.toBeInTheDocument();
    expect(screen.queryByTestId("supplier-save")).not.toBeInTheDocument();
  });

  it("“Close” puts the supplier away", async () => {
    const detail = await openSupplier();
    fireEvent.click(within(detail).getByRole("button", { name: "Close" }));
    expect(screen.queryByTestId("supplier-detail")).not.toBeInTheDocument();
  });

  it("saving sends ONLY the fields that changed; a cleared field is sent as null", async () => {
    mockUpdate.mockResolvedValue(supplier({ phone: "0733 333333", notes: null }));
    await openSupplier();
    type(editForm(), "Phone", " 0733 333333 ");
    type(editForm(), "Notes", "");
    fireEvent.submit(screen.getByTestId("supplier-edit-form"));
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledTimes(1));
    const [session, business, id, body] = mockUpdate.mock.calls[0];
    expect([session, business, id]).toEqual([SESSION, BUSINESS, SUPPLIER]);
    expect(body).toStrictEqual({ phone: "0733 333333", notes: null });
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Supplier saved."));
  });

  it("a new name and a newly filled field", async () => {
    mockUpdate.mockResolvedValue(supplier());
    await openSupplier();
    type(editForm(), "Name", "Fresh Farms (K) Ltd");
    type(editForm(), "Email", "orders@fresh.example");
    fireEvent.submit(screen.getByTestId("supplier-edit-form"));
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledTimes(1));
    expect(mockUpdate.mock.calls[0][3]).toStrictEqual({ name: "Fresh Farms (K) Ltd", email: "orders@fresh.example" });
  });

  it("nothing changed: nothing is sent", async () => {
    await openSupplier();
    fireEvent.submit(screen.getByTestId("supplier-edit-form"));
    type(editForm(), "Phone", "0700");
    type(editForm(), "Phone", "0711 111111");
    fireEvent.submit(screen.getByTestId("supplier-edit-form"));
    expect(mockUpdate).not.toHaveBeenCalled();
  });

  it("409 supplier-name-taken on a rename: shown in place, the typed name kept", async () => {
    mockUpdate.mockRejectedValue(opsRefusal(409, "supplier-name-taken"));
    const detail = await openSupplier();
    type(editForm(), "Name", "Green Growers");
    fireEvent.submit(screen.getByTestId("supplier-edit-form"));
    const alert = await within(detail).findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "supplier-name-taken");
    expect(alert).toHaveTextContent("Nothing was changed. This business already has a supplier with that name.");
    expect(toast.success).not.toHaveBeenCalled();
    expect(editForm().getByLabelText("Name")).toHaveValue("Green Growers");
  });

  it("“Mark inactive” sends is_active: false and nothing else", async () => {
    mockUpdate.mockResolvedValue(supplier({ is_active: false }));
    await openSupplier();
    expect(screen.getByTestId("supplier-toggle-active")).toHaveTextContent("Mark inactive");
    fireEvent.click(screen.getByTestId("supplier-toggle-active"));
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledTimes(1));
    expect([mockUpdate.mock.calls[0][0], mockUpdate.mock.calls[0][1], mockUpdate.mock.calls[0][2]]).toEqual([SESSION, BUSINESS, SUPPLIER]);
    expect(mockUpdate.mock.calls[0][3]).toStrictEqual({ is_active: false });
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Supplier marked inactive."));
  });

  it("an inactive supplier is marked as such and can be made active again", async () => {
    mockGet.mockResolvedValue(supplier({ is_active: false, prices: [] }));
    mockUpdate.mockResolvedValue(supplier());
    const detail = await openSupplier();
    expect(within(detail).getByRole("heading", { level: 3 })).toHaveTextContent("Fresh Farms Ltd Inactive");
    expect(screen.getByTestId("supplier-toggle-active")).toHaveTextContent("Mark active");
    fireEvent.click(screen.getByTestId("supplier-toggle-active"));
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledTimes(1));
    expect(mockUpdate.mock.calls[0][3]).toStrictEqual({ is_active: true });
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Supplier marked active."));
  });

  it("404 supplier-not-found on a write (removed meanwhile): shown in place, nothing claimed", async () => {
    mockUpdate.mockRejectedValue(opsRefusal(404, "supplier-not-found"));
    const detail = await openSupplier();
    fireEvent.click(screen.getByTestId("supplier-toggle-active"));
    const alert = await within(detail).findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "supplier-not-found");
    expect(alert).toHaveTextContent("Nothing was changed. That supplier is not in this business.");
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("after a save the supplier is read again and the form shows what the server now holds", async () => {
    mockUpdate.mockResolvedValue(supplier({ phone: "0733 333333" }));
    await openSupplier();
    mockGet.mockResolvedValue(supplier({ phone: "0733 333333", updated_at: "2026-12-07T12:00:00Z", prices: [PRICE] }));
    type(editForm(), "Phone", "0733 333333  ");
    fireEvent.submit(screen.getByTestId("supplier-edit-form"));
    await waitFor(() => expect(editForm().getByLabelText("Phone")).toHaveValue("0733 333333"));
    expect(mockGet).toHaveBeenCalledTimes(2);
  });
});

describe("SuppliersPanel — supplier prices", () => {
  it("the shop is picked from the shops passed in; its items are then asked from that shop's member route", async () => {
    await openSupplier();
    expect(within(priceForm().getByLabelText("Shop")).getAllByRole<HTMLOptionElement>("option").map((o) => [o.value, o.textContent])).toEqual([
      ["", "Choose…"], [SHOP, "Mama Mboga Kiambu"], [SHOP_B, "Mama Mboga Westlands"],
    ]);
    expect(priceForm().getByLabelText("Item")).toBeDisabled();
    expect(mockInventory).not.toHaveBeenCalled();
    type(priceForm(), "Shop", SHOP_B);
    await waitFor(() => expect(mockInventory).toHaveBeenCalledWith(SESSION, SHOP_B, { low: false, limit: 100, cursor: undefined }));
    await waitFor(() => expect(priceUnits()).toEqual(["", "item-2|"]));
    expect(mockInventory.mock.calls.every(([, shopId]) => shopId === SHOP_B)).toBe(true);
  });

  it("setting a price: the item, no variant, the cost in minor units and the note", async () => {
    mockPutPrice.mockResolvedValue(supplier({ prices: [PRICE] }));
    await openSupplier();
    await choosePricedItem();
    type(priceForm(), /^Cost/, "35.50");
    type(priceForm(), /^Note/, " per crate ");
    fireEvent.submit(screen.getByTestId("supplier-price-form"));
    await waitFor(() => expect(mockPutPrice).toHaveBeenCalledTimes(1));
    const [session, business, id, body] = mockPutPrice.mock.calls[0];
    expect([session, business, id]).toEqual([SESSION, BUSINESS, SUPPLIER]);
    expect(body).toStrictEqual({ listing_id: ITEM, variant_id: null, cost_cents: 3550, note: "per crate" });
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Supplier price saved."));
    // The shop stays chosen for the next price; the rest is cleared.
    expect(priceForm().getByLabelText("Shop")).toHaveValue(SHOP);
    expect(priceForm().getByLabelText("Item")).toHaveValue("");
    expect(priceForm().getByLabelText(/^Cost/)).toHaveValue(null);
  });

  it("a variant is named by its variant_id; no note key when none was typed; a cost of 0 is a cost", async () => {
    mockPutPrice.mockResolvedValue(supplier({ prices: [] }));
    await openSupplier();
    await choosePricedItem(SHOP, `item-3|${VARIANT}`);
    type(priceForm(), /^Cost/, "0");
    fireEvent.submit(screen.getByTestId("supplier-price-form"));
    await waitFor(() => expect(mockPutPrice).toHaveBeenCalledTimes(1));
    expect(mockPutPrice.mock.calls[0][3]).toStrictEqual({ listing_id: "item-3", variant_id: VARIANT, cost_cents: 0 });
  });

  it("without an item or a usable cost nothing is sent, and the person is told what is missing", async () => {
    const detail = await openSupplier();
    fireEvent.submit(screen.getByTestId("supplier-price-form"));
    expect(within(detail).getByText("Choose the item and enter the cost as a number.")).toHaveAttribute("role", "alert");
    await choosePricedItem();
    fireEvent.submit(screen.getByTestId("supplier-price-form"));
    expect(mockPutPrice).not.toHaveBeenCalled();
    type(priceForm(), /^Cost/, "12");
    mockPutPrice.mockResolvedValue(supplier({ prices: [] }));
    fireEvent.submit(screen.getByTestId("supplier-price-form"));
    await waitFor(() => expect(mockPutPrice).toHaveBeenCalledTimes(1));
    expect(within(detail).queryByText("Choose the item and enter the cost as a number.")).not.toBeInTheDocument();
  });

  it("404 item-not-found on a price: shown in place, nothing claimed", async () => {
    mockPutPrice.mockRejectedValue(opsRefusal(404, "item-not-found"));
    const detail = await openSupplier();
    await choosePricedItem();
    type(priceForm(), /^Cost/, "12");
    fireEvent.submit(screen.getByTestId("supplier-price-form"));
    const alert = await within(detail).findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "item-not-found");
    expect(alert).toHaveTextContent("Nothing was changed. That item is not in this shop (or is not available).");
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("a shop whose items the backend refuses to show: the refusal, in place", async () => {
    mockInventory.mockRejectedValue(opsRefusal(403, "permission-denied", {}, "inventory.stock.read"));
    await openSupplier();
    type(priceForm(), "Shop", SHOP);
    const alert = await priceForm().findByTestId("ops-refusal");
    expect(alert).toHaveTextContent("Couldn’t load that shop’s items. Your role does not allow this (permission: inventory.stock.read).");
    expect(priceUnits()).toEqual([""]);
  });

  it("a priced item is named once its shop's items are known; before that, by its id", async () => {
    await openSupplier();
    const cell = () => within(screen.getByTestId("supplier-price-row")).getByRole("rowheader");
    expect(cell()).toHaveTextContent(ITEM);
    type(priceForm(), "Shop", SHOP);
    await waitFor(() => expect(cell()).toHaveTextContent(/^Sukuma$/));
  });

  it("removing a price names the supplier and the price", async () => {
    mockDeletePrice.mockResolvedValue(undefined);
    await openSupplier();
    mockGet.mockResolvedValue(supplier({ updated_at: "2026-12-07T12:00:00Z", prices: [] }));
    fireEvent.click(screen.getByTestId("supplier-price-remove"));
    fireEvent.click(screen.getByTestId("supplier-price-remove-confirm"));
    await waitFor(() => expect(mockDeletePrice).toHaveBeenCalledTimes(1));
    expect(mockDeletePrice).toHaveBeenCalledWith(SESSION, BUSINESS, SUPPLIER, "price-1");
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Price removed."));
    expect(await screen.findByTestId("supplier-prices-empty")).toBeInTheDocument();
  });

  it("404 price-not-found on a removal: shown in place, nothing claimed", async () => {
    mockDeletePrice.mockRejectedValue(opsRefusal(404, "price-not-found"));
    const detail = await openSupplier();
    fireEvent.click(screen.getByTestId("supplier-price-remove"));
    fireEvent.click(screen.getByTestId("supplier-price-remove-confirm"));
    const alert = await within(detail).findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "price-not-found");
    expect(alert).toHaveTextContent("Nothing was changed. That supplier price no longer exists.");
    expect(toast.success).not.toHaveBeenCalled();
  });
});
