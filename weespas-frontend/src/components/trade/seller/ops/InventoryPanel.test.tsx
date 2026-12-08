// InventoryPanel: one branch's stock and its ledger, as the member routes return them; an adjustment is sent
// with its reason and ONE Idempotency-Key per action; the backend's refusal is what is shown.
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
import type { SupplierOut } from "../../../../api/shopOperations";
import { SHOP_OPS_NETWORK_FUNCTIONS } from "../../../../test-utils/shopOpsMock";
import { MANAGER, OWNER, SESSION, SHOP, renderTeam } from "../../../../test-utils/governanceHarness";
import {
  CUSTOMER, ITEM, VARIANT, inventoryRow, ledgerEntry, opsPermissions, opsRefusal, page, supplier,
} from "../../../../test-utils/shopOpsHarness";
import { formatWhen } from "../team/teamText";
import InventoryPanel from "./InventoryPanel";

const mockInventory = vi.mocked(ops.getInventory);
const mockLedger = vi.mocked(ops.getLedger);
const mockAdjust = vi.mocked(ops.adjustInventory);

const SUKUMA = inventoryRow();
const SHIRT = inventoryRow({
  listing_id: "item-2", variant_id: VARIANT, title: "T-shirt", variant_name: "M / Blue", sku: "TS-M-BLU", status: "draft",
  stock_qty: 4, low_stock_threshold: 2,
});
const SUKUMA_UNIT = `${ITEM}|`;
const SHIRT_UNIT = `item-2|${VARIANT}`;

const inventory = (rows = [SUKUMA, SHIRT], next: string | null = null) => ({ shop_id: SHOP, ...page("items", rows, next) });
const adjusted = (stock = 17, replayed = false) => ({
  result: { entry: ledgerEntry({ delta: 5, balance_after: stock, reason: "received" }), stock_qty: stock, item: inventoryRow({ stock_qty: stock }) },
  replayed,
});

function renderPanel(opts: { mine?: PermissionsMineOut; me?: string | null; suppliers?: SupplierOut[] } = {}) {
  return renderTeam(
    <InventoryPanel session={SESSION} shopId={SHOP} mine={opts.mine ?? opsPermissions("manager")} me={opts.me ?? MANAGER} suppliers={opts.suppliers} />,
  );
}

const form = () => within(screen.getByTestId("adjust-form"));
const set = (label: string | RegExp, value: string) => fireEvent.change(form().getByLabelText(label), { target: { value } });
/** Wait for the stock (the form's item list comes from it), then fill the adjustment form. */
async function fill(fields: { unit?: string; reason?: string; amount?: string; note?: string } = {}) {
  await screen.findByTestId("inventory-table");
  set("Item", fields.unit ?? SUKUMA_UNIT);
  if (fields.reason) set("Reason", fields.reason);
  set(/^Change by/, fields.amount ?? "5");
  if (fields.note !== undefined) set(/^Note/, fields.note);
}
const submit = () => fireEvent.submit(screen.getByTestId("adjust-form"));
const refusalInForm = () => form().findByTestId("ops-refusal");
const keyOf = (call: number) => mockAdjust.mock.calls[call][3];

beforeEach(() => {
  vi.resetAllMocks();
  mockInventory.mockResolvedValue(inventory());
  mockLedger.mockResolvedValue(page("entries", [ledgerEntry()]));
  mockAdjust.mockResolvedValue(adjusted());
});

describe("InventoryPanel — stock", () => {
  it("asks the member routes for this shop's stock and ledger", async () => {
    renderPanel();
    await screen.findByTestId("inventory-table");
    expect(mockInventory).toHaveBeenCalledWith(SESSION, SHOP, { low: false, limit: 100, cursor: undefined });
    expect(mockLedger).toHaveBeenCalledWith(SESSION, SHOP, { listing_id: undefined, variant_id: undefined, reason: undefined, limit: 50, cursor: undefined });
    expect(mockAdjust).not.toHaveBeenCalled();
  });

  it("shows one row per unit as returned: name, SKU, catalogue state and quantity", async () => {
    renderPanel();
    const rows = await screen.findAllByTestId("inventory-row");
    expect(rows.map((r) => r.getAttribute("data-unit"))).toEqual([SUKUMA_UNIT, SHIRT_UNIT]);
    expect(within(rows[0]).getByRole("rowheader")).toHaveTextContent(/^Sukuma$/);
    expect(within(rows[0]).getByTestId("inventory-qty")).toHaveTextContent(/^12$/);
    expect(rows[0]).toHaveTextContent("Published");
    expect(within(rows[1]).getByRole("rowheader")).toHaveTextContent("T-shirt — M / Blue");
    expect(rows[1]).toHaveTextContent("TS-M-BLU");
    expect(rows[1]).toHaveTextContent("Draft");
    expect(within(rows[1]).getByTestId("inventory-qty")).toHaveTextContent(/^4$/);
  });

  it("the low / out badges are the server's flags, never worked out from the numbers", async () => {
    mockInventory.mockResolvedValue(inventory([
      inventoryRow({ listing_id: "a", title: "Out", stock_qty: 0, is_out_of_stock: true, is_low_stock: true }),
      inventoryRow({ listing_id: "b", title: "Low", stock_qty: 3, low_stock_threshold: 5, is_low_stock: true }),
      // The numbers alone would suggest "out" and "low" — the server said neither.
      inventoryRow({ listing_id: "c", title: "Zero but not flagged", stock_qty: 0, low_stock_threshold: 5 }),
      inventoryRow({ listing_id: "d", title: "Fine", stock_qty: 40, low_stock_threshold: 5 }),
    ]));
    renderPanel();
    const rows = await screen.findAllByTestId("inventory-row");
    const level = (row: HTMLElement) => within(row).getAllByRole("cell").slice(-1)[0].textContent;
    expect(rows.map(level)).toEqual(["Out of stock", "Low (threshold 5)", "OK", "OK"]);
  });

  it("“only low” asks the server with low: true and shows what it answers", async () => {
    mockInventory.mockImplementation((_s, _shop, q) => Promise.resolve(q?.low ? inventory([inventoryRow({ stock_qty: 1, is_low_stock: true })]) : inventory()));
    renderPanel();
    expect(await screen.findAllByTestId("inventory-row")).toHaveLength(2);
    expect(mockInventory.mock.calls.every(([, , q]) => q?.low === false)).toBe(true);
    fireEvent.click(screen.getByTestId("inventory-low"));
    await waitFor(() => expect(mockInventory).toHaveBeenCalledWith(SESSION, SHOP, { low: true, limit: 100, cursor: undefined }));
    await waitFor(() => expect(screen.getAllByTestId("inventory-row")).toHaveLength(1));
    expect(screen.getByTestId("inventory-qty")).toHaveTextContent(/^1$/);
  });

  it("“only low” with nothing low says so", async () => {
    mockInventory.mockImplementation((_s, _shop, q) => Promise.resolve(q?.low ? inventory([]) : inventory()));
    renderPanel();
    await screen.findByTestId("inventory-table");
    fireEvent.click(screen.getByTestId("inventory-low"));
    expect(await screen.findByTestId("inventory-empty")).toHaveTextContent("Nothing is low or out of stock.");
    expect(screen.queryByTestId("inventory-table")).not.toBeInTheDocument();
  });

  it("an empty branch and an empty ledger are said as such", async () => {
    mockInventory.mockResolvedValue(inventory([]));
    mockLedger.mockResolvedValue(page("entries", []));
    renderPanel();
    expect(await screen.findByTestId("inventory-empty")).toHaveTextContent("This branch holds no stock yet: it has no items.");
    expect(await screen.findByTestId("ledger-empty")).toHaveTextContent("No ledger entries match.");
    expect(screen.queryByTestId("inventory-table")).not.toBeInTheDocument();
    expect(screen.queryByTestId("ledger-table")).not.toBeInTheDocument();
  });

  it("while loading: says so, and shows no table", () => {
    mockInventory.mockReturnValue(new Promise(() => undefined));
    mockLedger.mockReturnValue(new Promise(() => undefined));
    renderPanel();
    expect(screen.getAllByRole("status").map((s) => s.textContent)).toEqual(["Loading the stock…", "Loading the ledger…"]);
    expect(screen.queryByTestId("inventory-table")).not.toBeInTheDocument();
    expect(screen.queryByTestId("ledger-table")).not.toBeInTheDocument();
    expect(screen.queryByTestId("inventory-empty")).not.toBeInTheDocument();
  });

  it("a load error is shown with the backend's code, never as an empty branch", async () => {
    mockInventory.mockRejectedValue(opsRefusal(503, "unavailable"));
    mockLedger.mockRejectedValue(opsRefusal(503, "unavailable"));
    renderPanel();
    await waitFor(() => expect(screen.getAllByTestId("ops-refusal")).toHaveLength(2));
    const alerts = screen.getAllByTestId("ops-refusal");
    expect(alerts[0]).toHaveAttribute("data-code", "unavailable");
    expect(alerts[0]).toHaveTextContent("Couldn’t load the stock.");
    expect(alerts[1]).toHaveTextContent("Couldn’t load the ledger.");
    expect(screen.queryByTestId("inventory-table")).not.toBeInTheDocument();
    expect(screen.queryByTestId("inventory-empty")).not.toBeInTheDocument();
    expect(screen.queryByTestId("ledger-empty")).not.toBeInTheDocument();
  });
});

describe("InventoryPanel — ledger", () => {
  it("each row: reason, the person and their kind, time, signed change, balance after, reference, note", async () => {
    mockLedger.mockResolvedValue(page("entries", [
      ledgerEntry({ id: 3, listing_id: "item-2", variant_id: VARIANT, delta: 6, balance_after: 16, reason: "received", actor_user_uuid: OWNER,
        actor_kind: "owner", reference_type: "supplier", reference_id: "sup-1", note: null, created_at: "2026-12-07T11:00:00Z" }),
      ledgerEntry(),
      ledgerEntry({ id: 1, delta: -1, balance_after: 12, reason: "sale", actor_user_uuid: CUSTOMER, actor_kind: "customer",
        reference_type: "shop_order", reference_id: "order-1", note: null, created_at: "2026-12-07T08:00:00Z" }),
    ]));
    renderPanel({ me: MANAGER });
    const rows = await screen.findAllByTestId("ledger-row");
    expect(rows.map((r) => r.getAttribute("data-reason"))).toEqual(["received", "damaged", "sale"]);

    const received = within(rows[0]);
    const cells = received.getAllByRole("cell").map((c) => c.textContent);
    expect(cells[0]).toBe(formatWhen("2026-12-07T11:00:00Z"));
    await waitFor(() => expect(within(rows[0]).getAllByRole("cell")[1]).toHaveTextContent("T-shirt — M / Blue"));
    expect(received.getByTestId("ledger-delta")).toHaveTextContent(/^\+6$/);
    expect(received.getByTestId("ledger-delta")).toHaveAttribute("data-sign", "+");
    expect(received.getByTestId("ledger-balance")).toHaveTextContent(/^16$/);
    expect(cells[4]).toBe("Received");
    expect(received.getByTestId("ledger-actor")).toHaveTextContent(`Owner${OWNER}`);
    expect(received.getByTestId("ledger-actor")).not.toHaveTextContent("(you)");
    expect(cells[6]).toBe("supplier sup-1");
    expect(cells[7]).toBe("—");

    const damaged = within(rows[1]);
    expect(damaged.getByTestId("ledger-delta")).toHaveTextContent(/^-2$/);
    expect(damaged.getByTestId("ledger-delta")).toHaveAttribute("data-sign", "-");
    expect(damaged.getByTestId("ledger-balance")).toHaveTextContent(/^10$/);
    expect(rows[1]).toHaveTextContent("Damaged");
    expect(damaged.getByTestId("ledger-actor")).toHaveTextContent(`Manager${MANAGER} (you)`);
    expect(rows[1]).toHaveTextContent("crate fell");
    expect(damaged.getAllByRole("cell")[6]).toHaveTextContent(/^—$/);
    expect(damaged.getAllByRole("cell")[0]).toHaveTextContent(formatWhen("2026-12-07T09:00:00Z"));

    const sale = within(rows[2]);
    expect(rows[2]).toHaveTextContent("Sale");
    expect(sale.getByTestId("ledger-actor")).toHaveTextContent(`Customer${CUSTOMER}`);
    expect(sale.getAllByRole("cell")[6]).toHaveTextContent("shop_order order-1");
  });

  it("“(you)” only when the entry's person is the viewer", async () => {
    renderPanel({ me: OWNER });
    expect(await screen.findByTestId("ledger-actor")).toHaveTextContent(MANAGER);
    expect(screen.getByTestId("ledger-actor")).not.toHaveTextContent("(you)");
  });

  it("the item filter asks with listing_id and variant_id; the reason filter with reason", async () => {
    renderPanel();
    await screen.findByTestId("inventory-table");
    fireEvent.change(screen.getByTestId("ledger-unit"), { target: { value: SHIRT_UNIT } });
    await waitFor(() => expect(mockLedger).toHaveBeenCalledWith(SESSION, SHOP,
      { listing_id: "item-2", variant_id: VARIANT, reason: undefined, limit: 50, cursor: undefined }));
    fireEvent.change(screen.getByTestId("ledger-reason"), { target: { value: "damaged" } });
    await waitFor(() => expect(mockLedger).toHaveBeenCalledWith(SESSION, SHOP,
      { listing_id: "item-2", variant_id: VARIANT, reason: "damaged", limit: 50, cursor: undefined }));
    fireEvent.change(screen.getByTestId("ledger-unit"), { target: { value: SUKUMA_UNIT } });
    await waitFor(() => expect(mockLedger).toHaveBeenLastCalledWith(SESSION, SHOP,
      { listing_id: ITEM, variant_id: undefined, reason: "damaged", limit: 50, cursor: undefined }));
    expect(mockLedger.mock.lastCall?.[2]?.variant_id).toBeUndefined();
  });

  it("no “Load older” without a next_cursor", async () => {
    renderPanel();
    await screen.findByTestId("ledger-table");
    expect(screen.queryByTestId("ops-load-more")).not.toBeInTheDocument();
  });

  it("“Load older” appears with the server's next_cursor and asks with exactly that cursor", async () => {
    mockLedger.mockImplementation((_s, _shop, q) => Promise.resolve(q?.cursor === "cur-1"
      ? page("entries", [ledgerEntry({ id: 9, reason: "opening_balance", delta: 12, balance_after: 12, note: null })])
      : page("entries", [ledgerEntry()], "cur-1")));
    renderPanel();
    await screen.findByTestId("ledger-table");
    const more = screen.getByTestId("ops-load-more");
    expect(more).toHaveTextContent("Load older entries");
    expect(screen.getAllByTestId("ledger-row")).toHaveLength(1);
    fireEvent.click(more);
    await waitFor(() => expect(screen.getAllByTestId("ledger-row")).toHaveLength(2));
    expect(mockLedger).toHaveBeenLastCalledWith(SESSION, SHOP, { listing_id: undefined, variant_id: undefined, reason: undefined, limit: 50, cursor: "cur-1" });
    expect(screen.getAllByTestId("ledger-row").map((r) => r.getAttribute("data-reason"))).toEqual(["damaged", "opening_balance"]);
    expect(screen.queryByTestId("ops-load-more")).not.toBeInTheDocument();
  });
});

describe("InventoryPanel — recording a change", () => {
  it("a change by N: listing, no variant, delta, reason and the note", async () => {
    renderPanel();
    await fill({ amount: "5", note: "  morning delivery " });
    submit();
    await waitFor(() => expect(mockAdjust).toHaveBeenCalledTimes(1));
    const [session, shop, body, key] = mockAdjust.mock.calls[0];
    expect(session).toBe(SESSION);
    expect(shop).toBe(SHOP);
    expect(body).toStrictEqual({ listing_id: ITEM, variant_id: null, reason: "received", delta: 5, note: "morning delivery" });
    expect(typeof key).toBe("string");
    expect(key.length).toBeGreaterThan(0);
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Recorded. Stock is now 17."));
  });

  it("a negative change with its reason, no note key when none was typed", async () => {
    renderPanel();
    await fill({ reason: "damaged", amount: "-2" });
    submit();
    await waitFor(() => expect(mockAdjust).toHaveBeenCalledTimes(1));
    expect(mockAdjust.mock.calls[0][2]).toStrictEqual({ listing_id: ITEM, variant_id: null, reason: "damaged", delta: -2 });
  });

  it("a counted figure is sent as set_to, never as a delta", async () => {
    renderPanel();
    await screen.findByTestId("inventory-table");
    set("Item", SUKUMA_UNIT);
    set("Reason", "stock_take");
    set("Record as", "set");
    set(/^Counted in stock/, "7");
    submit();
    await waitFor(() => expect(mockAdjust).toHaveBeenCalledTimes(1));
    expect(mockAdjust.mock.calls[0][2]).toStrictEqual({ listing_id: ITEM, variant_id: null, reason: "stock_take", set_to: 7 });
  });

  it("a counted figure is a stock take or a correction: the form offers only those reasons for it (§7.4)", async () => {
    renderPanel();
    await screen.findByTestId("inventory-table");
    const reasons = () => Array.from((form().getByLabelText("Reason") as HTMLSelectElement).options).map((o) => o.value);
    expect(reasons()).toEqual(["received", "returned_to_supplier", "damaged", "lost", "found", "correction", "stock_take"]);
    set("Item", SUKUMA_UNIT);
    set("Reason", "damaged");
    set("Record as", "set");
    expect(reasons()).toEqual(["correction", "stock_take"]);
    expect(form().getByLabelText("Reason")).toHaveValue("stock_take");      // "Damaged" cannot carry a counted figure
    set("Reason", "correction");
    set(/^Counted in stock/, "0");
    submit();
    await waitFor(() => expect(mockAdjust).toHaveBeenCalledTimes(1));
    expect(mockAdjust.mock.calls[0][2]).toStrictEqual({ listing_id: ITEM, variant_id: null, reason: "correction", set_to: 0 });
    // Back to a change: every reason again, and the chosen one is kept.
    set("Record as", "delta");
    expect(reasons()).toHaveLength(7);
  });

  it("a variant is named by its variant_id", async () => {
    renderPanel();
    await fill({ unit: SHIRT_UNIT, amount: "3" });
    submit();
    await waitFor(() => expect(mockAdjust).toHaveBeenCalledTimes(1));
    expect(mockAdjust.mock.calls[0][2]).toStrictEqual({ listing_id: "item-2", variant_id: VARIANT, reason: "received", delta: 3 });
  });

  it("nothing is sent without an item or an amount", async () => {
    renderPanel();
    await screen.findByTestId("inventory-table");
    submit();
    set("Item", SUKUMA_UNIT);
    submit();
    expect(mockAdjust).not.toHaveBeenCalled();
  });

  it("the supplier is offered only with “Received” / “Returned to supplier”, and then sent", async () => {
    renderPanel({ suppliers: [supplier(), supplier({ id: "sup-2", name: "Green Growers" })] });
    await fill({ amount: "5" });
    const select = form().getByLabelText(/^Supplier/);
    expect(within(select).getAllByRole("option").map((o) => o.textContent)).toEqual(["Not stated", "Fresh Farms Ltd", "Green Growers"]);
    fireEvent.change(select, { target: { value: "sup-2" } });
    submit();
    await waitFor(() => expect(mockAdjust).toHaveBeenCalledTimes(1));
    expect(mockAdjust.mock.calls[0][2]).toStrictEqual({ listing_id: ITEM, variant_id: null, reason: "received", delta: 5, supplier_id: "sup-2" });
    await waitFor(() => expect(toast.success).toHaveBeenCalled());

    set("Reason", "returned_to_supplier");
    expect(form().getByLabelText(/^Supplier/)).toBeInTheDocument();
    for (const reason of ["damaged", "lost", "found", "correction", "stock_take"]) {
      set("Reason", reason);
      expect(form().queryByLabelText(/^Supplier/)).not.toBeInTheDocument();
    }
  });

  it("a supplier chosen for “Received” is not sent once the reason no longer takes one", async () => {
    renderPanel({ suppliers: [supplier()] });
    await fill({ amount: "-1" });
    fireEvent.change(form().getByLabelText(/^Supplier/), { target: { value: "sup-1" } });
    set("Reason", "lost");
    submit();
    await waitFor(() => expect(mockAdjust).toHaveBeenCalledTimes(1));
    expect(mockAdjust.mock.calls[0][2]).toStrictEqual({ listing_id: ITEM, variant_id: null, reason: "lost", delta: -1 });
  });

  it.each([["no suppliers were passed", undefined], ["the business has none", [] as SupplierOut[]]])(
    "no supplier field when %s", async (_label, suppliers) => {
      renderPanel({ suppliers });
      await fill();
      expect(form().queryByLabelText(/^Supplier/)).not.toBeInTheDocument();
      submit();
      await waitFor(() => expect(mockAdjust).toHaveBeenCalledTimes(1));
      expect(mockAdjust.mock.calls[0][2]).not.toHaveProperty("supplier_id");
    },
  );

  it("“not stated” sends no supplier_id", async () => {
    renderPanel({ suppliers: [supplier()] });
    await fill();
    submit();
    await waitFor(() => expect(mockAdjust).toHaveBeenCalledTimes(1));
    expect(mockAdjust.mock.calls[0][2]).not.toHaveProperty("supplier_id");
  });

  it("after a success the stock and the ledger are read again", async () => {
    renderPanel();
    await fill();
    const before = [mockInventory.mock.calls.length, mockLedger.mock.calls.length];
    submit();
    await waitFor(() => expect(toast.success).toHaveBeenCalled());
    await waitFor(() => {
      expect(mockInventory.mock.calls.length).toBeGreaterThan(before[0]);
      expect(mockLedger.mock.calls.length).toBeGreaterThan(before[1]);
    });
  });
});

describe("InventoryPanel — one Idempotency-Key per action", () => {
  it.each([
    ["no answer at all (network fault)", () => new Error("Failed to fetch"), ""],
    ["503 unavailable", () => opsRefusal(503, "unavailable"), "unavailable"],
  ])("a retry after %s re-uses the SAME key", async (_label, fault, code) => {
    mockAdjust.mockRejectedValueOnce(fault());
    renderPanel();
    await fill();
    submit();
    expect(await refusalInForm()).toHaveAttribute("data-code", code);
    expect(toast.success).not.toHaveBeenCalled();
    submit();
    await waitFor(() => expect(toast.success).toHaveBeenCalledTimes(1));
    expect(mockAdjust).toHaveBeenCalledTimes(2);
    expect(keyOf(0)).toBeTruthy();
    expect(keyOf(1)).toBe(keyOf(0));
    expect(mockAdjust.mock.calls[1][2]).toStrictEqual(mockAdjust.mock.calls[0][2]);
  });

  it("the key survives several faults in a row", async () => {
    mockAdjust.mockRejectedValueOnce(new Error("Failed to fetch")).mockRejectedValueOnce(opsRefusal(502, "unknown"));
    renderPanel();
    await fill();
    submit();
    await refusalInForm();
    submit();
    await waitFor(() => expect(mockAdjust).toHaveBeenCalledTimes(2));
    await refusalInForm();
    submit();
    await waitFor(() => expect(toast.success).toHaveBeenCalledTimes(1));
    expect(new Set([keyOf(0), keyOf(1), keyOf(2)]).size).toBe(1);
  });

  it("a replayed answer is said as “Already recorded”, with the stock the server reports", async () => {
    mockAdjust.mockRejectedValueOnce(new Error("Failed to fetch")).mockResolvedValueOnce(adjusted(17, true));
    renderPanel();
    await fill();
    submit();
    await refusalInForm();
    submit();
    await waitFor(() => expect(toast.success).toHaveBeenCalledTimes(1));
    expect(toast.success).toHaveBeenCalledWith(expect.stringMatching(/^Already recorded — nothing was written twice\. Stock: 17\.$/));
  });

  it("after a definite refusal (409 insufficient-stock) the next submit uses a DIFFERENT key", async () => {
    mockAdjust.mockRejectedValueOnce(opsRefusal(409, "insufficient-stock"));
    renderPanel();
    await fill({ reason: "damaged", amount: "-50" });
    submit();
    expect(await refusalInForm()).toHaveAttribute("data-code", "insufficient-stock");
    submit();
    await waitFor(() => expect(mockAdjust).toHaveBeenCalledTimes(2));
    expect(keyOf(0)).toBeTruthy();
    expect(keyOf(1)).toBeTruthy();
    expect(keyOf(1)).not.toBe(keyOf(0));
  });

  it("after a success the next action uses a DIFFERENT key", async () => {
    renderPanel();
    await fill();
    submit();
    await waitFor(() => expect(toast.success).toHaveBeenCalledTimes(1));
    // The form kept the item and cleared the rest.
    expect(form().getByLabelText("Item")).toHaveValue(SUKUMA_UNIT);
    expect(form().getByLabelText(/^Change by/)).toHaveValue(null);
    set(/^Change by/, "5");
    submit();
    await waitFor(() => expect(mockAdjust).toHaveBeenCalledTimes(2));
    expect(keyOf(1)).toBeTruthy();
    expect(keyOf(1)).not.toBe(keyOf(0));
  });

  it("editing the form after a fault makes it a new action: a DIFFERENT key, and the old refusal is gone", async () => {
    mockAdjust.mockRejectedValueOnce(new Error("Failed to fetch"));
    renderPanel();
    await fill({ amount: "5" });
    submit();
    await refusalInForm();
    set(/^Change by/, "6");
    expect(form().queryByTestId("ops-refusal")).not.toBeInTheDocument();
    submit();
    await waitFor(() => expect(mockAdjust).toHaveBeenCalledTimes(2));
    expect(mockAdjust.mock.calls[1][2]).toMatchObject({ delta: 6 });
    expect(keyOf(1)).toBeTruthy();
    expect(keyOf(1)).not.toBe(keyOf(0));
  });
});

describe("InventoryPanel — the backend's refusals", () => {
  it.each([
    [409, "insufficient-stock", "Not enough stock: the service refused, and nothing was changed."],
    [422, "reason-sign-mismatch", "The direction of the change does not match the reason"],
    [409, "no-change", "The stock is already at that number. Nothing was written."],
    [409, "variant-required", "This item has variants: choose the variant."],
    [404, "supplier-not-found", "That supplier is not in this business."],
  ])("%i %s is shown in the form with its code, and nothing is claimed", async (status, code, sentence) => {
    mockAdjust.mockRejectedValue(opsRefusal(status, code));
    renderPanel();
    await fill();
    submit();
    const alert = await refusalInForm();
    expect(alert).toHaveAttribute("data-code", code);
    expect(alert).toHaveTextContent("Not recorded.");
    expect(alert).toHaveTextContent(sentence);
    expect(toast.success).not.toHaveBeenCalled();
    // What was typed is kept for the person to correct.
    expect(form().getByLabelText(/^Change by/)).toHaveValue(5);
  });

  it("403 on the write (the role changed meanwhile) is shown with the permission the backend names", async () => {
    mockAdjust.mockRejectedValue(opsRefusal(403, "permission-denied", {}, "inventory.stock.adjust"));
    renderPanel();
    await fill();
    submit();
    const alert = await refusalInForm();
    expect(alert).toHaveAttribute("data-code", "permission-denied");
    expect(alert).toHaveTextContent("Your role does not allow this (permission: inventory.stock.adjust).");
    expect(toast.success).not.toHaveBeenCalled();
  });
});

describe("InventoryPanel — what the introspection allows", () => {
  it("may not read stock: said so, and NOTHING is requested", async () => {
    renderPanel({ mine: opsPermissions("manager", { "inventory.stock.read": "denied" }) });
    const refused = screen.getByTestId("ops-not-allowed");
    expect(refused).toHaveAttribute("data-permission", "inventory.stock.read");
    expect(refused).toHaveTextContent("your role here (Manager) does not include seeing stock levels or the stock ledger. Nothing was requested.");
    expect(screen.queryByTestId("inventory-panel")).not.toBeInTheDocument();
    expect(screen.queryByTestId("adjust-form")).not.toBeInTheDocument();
    await Promise.resolve();
    for (const name of SHOP_OPS_NETWORK_FUNCTIONS) expect(vi.mocked(ops[name]), name).not.toHaveBeenCalled();
  });

  it("a Staff member under the safe minimum: nothing requested", () => {
    renderPanel({ mine: opsPermissions("staff") });
    expect(screen.getByTestId("ops-not-allowed")).toHaveAttribute("data-permission", "inventory.stock.read");
    for (const name of SHOP_OPS_NETWORK_FUNCTIONS) expect(vi.mocked(ops[name]), name).not.toHaveBeenCalled();
  });

  it.each(["denied", "approval_required"] as const)("may read but adjusting is %s: the table and the ledger, no form", async (outcome) => {
    renderPanel({ mine: opsPermissions("manager", { "inventory.stock.adjust": outcome }) });
    expect(await screen.findByTestId("inventory-table")).toBeInTheDocument();
    expect(await screen.findByTestId("ledger-table")).toBeInTheDocument();
    expect(screen.queryByTestId("adjust-form")).not.toBeInTheDocument();
    expect(screen.queryByTestId("adjust-submit")).not.toBeInTheDocument();
    const refused = screen.getByTestId("ops-not-allowed");
    expect(refused).toHaveAttribute("data-permission", "inventory.stock.adjust");
    expect(refused).toHaveTextContent("does not include adjusting stock");
    expect(mockAdjust).not.toHaveBeenCalled();
  });
});
