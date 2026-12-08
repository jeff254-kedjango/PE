// TransfersPanel: stock moves between shops of ONE business. The destination can only be picked from the
// other shops the backend listed; the request carries one Idempotency-Key per action; each transfer is shown
// with the ledger rows the answer carries; the backend's refusal is what is shown.
import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, fireEvent, waitFor, within } from "@testing-library/react";

vi.mock("../../../../api/shopOperations", async (importOriginal) => {
  const { mockShopOpsApi } = await import("../../../../test-utils/shopOpsMock");
  return mockShopOpsApi(await importOriginal<typeof import("../../../../api/shopOperations")>());
});
const toast = { success: vi.fn(), error: vi.fn(), info: vi.fn() };
vi.mock("../../../../context/ToastContext", () => ({ useToast: () => ({ toast }) }));

import * as ops from "../../../../api/shopOperations";
import type { PermissionsMineOut, ShopRef } from "../../../../api/governance";
import { SHOP_OPS_NETWORK_FUNCTIONS } from "../../../../test-utils/shopOpsMock";
import { MANAGER, OWNER, SESSION, SHOP, renderTeam } from "../../../../test-utils/governanceHarness";
import {
  ITEM, SHOP_B, VARIANT, inventoryRow, ledgerEntry, opsPermissions, opsRefusal, page, transfer,
} from "../../../../test-utils/shopOpsHarness";
import { formatWhen } from "../team/teamText";
import TransfersPanel from "./TransfersPanel";

const mockInventory = vi.mocked(ops.getInventory);
const mockTransfers = vi.mocked(ops.listTransfers);
const mockCreate = vi.mocked(ops.createTransfer);

const SHOP_C = "shop-3";
const HERE: ShopRef = { shop_id: SHOP, name: "Mama Mboga Kiambu" };
const WESTLANDS: ShopRef = { shop_id: SHOP_B, name: "Mama Mboga Westlands" };
const THIKA: ShopRef = { shop_id: SHOP_C, name: "Mama Mboga Thika" };
const TWO_SHOPS = [HERE, WESTLANDS];

const HERE_UNIT = `${ITEM}|`;
const THERE_UNIT = "item-2|";
const THERE_VARIANT_UNIT = `item-3|${VARIANT}`;
const STOCK: Record<string, ReturnType<typeof inventoryRow>[]> = {
  [SHOP]: [inventoryRow()],
  [SHOP_B]: [
    inventoryRow({ listing_id: "item-2", title: "Sukuma (Westlands)", stock_qty: 0 }),
    inventoryRow({ listing_id: "item-3", variant_id: VARIANT, title: "T-shirt", variant_name: "M / Blue" }),
  ],
  [SHOP_C]: [],
};

function renderPanel(opts: { mine?: PermissionsMineOut; me?: string | null; shops?: ShopRef[] } = {}) {
  return renderTeam(
    <TransfersPanel session={SESSION} shopId={SHOP} mine={opts.mine ?? opsPermissions("manager")} me={opts.me ?? MANAGER} shops={opts.shops ?? TWO_SHOPS} />,
  );
}

const form = () => within(screen.getByTestId("transfer-form"));
const set = (label: string | RegExp, value: string) => fireEvent.change(form().getByLabelText(label), { target: { value } });
const optionValues = (label: string | RegExp) =>
  within(form().getByLabelText(label)).getAllByRole<HTMLOptionElement>("option").map((o) => o.value);

/** Fill the whole transfer form: the item here, the destination branch, the item there, the quantity. */
async function fill(fields: { to?: string; quantity?: string; note?: string } = {}) {
  await waitFor(() => expect(optionValues("Item here")).toContain(HERE_UNIT));
  set("Item here", HERE_UNIT);
  set(/^To branch/, SHOP_B);
  await waitFor(() => expect(optionValues("Item there")).toContain(THERE_UNIT));
  set("Item there", fields.to ?? THERE_UNIT);
  set("Quantity", fields.quantity ?? "5");
  if (fields.note !== undefined) set(/^Note/, fields.note);
}
const submit = () => fireEvent.submit(screen.getByTestId("transfer-form"));
const refusalInForm = () => form().findByTestId("ops-refusal");
const keyOf = (call: number) => mockCreate.mock.calls[call][3];

beforeEach(() => {
  vi.resetAllMocks();
  mockInventory.mockImplementation((_s, shopId) => Promise.resolve({ shop_id: shopId, ...page("items", STOCK[shopId] ?? []) }));
  mockTransfers.mockResolvedValue(page("transfers", [transfer()]));
  mockCreate.mockResolvedValue({ result: transfer({ id: "tr-2" }), replayed: false });
});

describe("TransfersPanel — the destination", () => {
  it("lists ONLY the other shops the backend listed — never this one", async () => {
    renderPanel({ shops: [HERE, WESTLANDS, THIKA] });
    await screen.findByTestId("transfers-table");
    const select = form().getByLabelText(/^To branch/);
    expect(within(select).getAllByRole<HTMLOptionElement>("option").map((o) => [o.value, o.textContent])).toEqual([
      ["", "Choose…"], [SHOP_B, "Mama Mboga Westlands"], [SHOP_C, "Mama Mboga Thika"],
    ]);
    expect(optionValues(/^To branch/)).not.toContain(SHOP);
  });

  it.each([["only this shop is listed", [HERE]], ["no shop is listed", [] as ShopRef[]]])(
    "when %s: says there is nowhere to transfer to, and offers no form", async (_label, shops) => {
      renderPanel({ shops });
      expect(screen.getByTestId("transfer-no-destination")).toHaveTextContent("The service lists no other shop of this business for you");
      expect(screen.queryByTestId("transfer-form")).not.toBeInTheDocument();
      expect(screen.queryByTestId("transfer-submit")).not.toBeInTheDocument();
      // The transfers already made are still listed.
      expect(await screen.findByTestId("transfers-table")).toBeInTheDocument();
      expect(mockCreate).not.toHaveBeenCalled();
    },
  );

  it("no other shop's stock is asked for until a destination is chosen; then that shop's is", async () => {
    renderPanel();
    await waitFor(() => expect(optionValues("Item here")).toContain(HERE_UNIT));
    expect(mockInventory).toHaveBeenCalledWith(SESSION, SHOP, { low: false, limit: 100, cursor: undefined });
    expect(mockInventory.mock.calls.every(([, shopId]) => shopId === SHOP)).toBe(true);
    expect(form().getByLabelText("Item there")).toBeDisabled();
    expect(optionValues("Item there")).toEqual([""]);

    set(/^To branch/, SHOP_B);
    await waitFor(() => expect(mockInventory).toHaveBeenCalledWith(SESSION, SHOP_B, { low: false, limit: 100, cursor: undefined }));
    await waitFor(() => expect(optionValues("Item there")).toEqual(["", THERE_UNIT, THERE_VARIANT_UNIT]));
    expect(form().getByLabelText("Item there")).toBeEnabled();
    expect(within(form().getByLabelText("Item there")).getByRole("option", { name: "T-shirt — M / Blue" })).toBeInTheDocument();
  });

  it("the source items carry the stock the server reports", async () => {
    renderPanel();
    await waitFor(() => expect(optionValues("Item here")).toContain(HERE_UNIT));
    expect(within(form().getByLabelText("Item here")).getByRole("option", { name: "Sukuma (12 in stock)" })).toBeInTheDocument();
  });

  it("a destination with no item to receive the stock says so", async () => {
    renderPanel({ shops: [HERE, WESTLANDS, THIKA] });
    await screen.findByTestId("transfers-table");
    set(/^To branch/, SHOP_C);
    expect(await screen.findByTestId("transfer-destination-empty")).toHaveTextContent("Create the item there first.");
  });

  it("a destination whose stock the backend refuses to show: the refusal, in place", async () => {
    mockInventory.mockImplementation((_s, shopId) => (shopId === SHOP_B
      ? Promise.reject(opsRefusal(404, "not-found"))
      : Promise.resolve({ shop_id: shopId, ...page("items", STOCK[shopId] ?? []) })));
    renderPanel();
    await screen.findByTestId("transfers-table");
    set(/^To branch/, SHOP_B);
    const alert = await refusalInForm();
    expect(alert).toHaveAttribute("data-code", "not-found");
    expect(alert).toHaveTextContent("Couldn’t load the destination’s items.");
    expect(optionValues("Item there")).toEqual([""]);
  });

  it("changing the destination clears the item chosen in the previous one", async () => {
    renderPanel({ shops: [HERE, WESTLANDS, THIKA] });
    await fill();
    expect(form().getByLabelText("Item there")).toHaveValue(THERE_UNIT);
    set(/^To branch/, SHOP_C);
    expect(form().getByLabelText("Item there")).toHaveValue("");
    await screen.findByTestId("transfer-destination-empty");
    submit();
    expect(mockCreate).not.toHaveBeenCalled();
  });
});

describe("TransfersPanel — sending a transfer", () => {
  it("names the source unit, the destination shop and unit, the quantity and the note", async () => {
    renderPanel();
    await fill({ quantity: "5", note: "  restock Westlands " });
    submit();
    await waitFor(() => expect(mockCreate).toHaveBeenCalledTimes(1));
    const [session, shop, body, key] = mockCreate.mock.calls[0];
    expect(session).toBe(SESSION);
    expect(shop).toBe(SHOP);
    expect(body).toStrictEqual({
      from: { listing_id: ITEM, variant_id: null },
      to: { shop_id: SHOP_B, listing_id: "item-2", variant_id: null },
      quantity: 5,
      note: "restock Westlands",
    });
    expect(typeof key).toBe("string");
    expect(key.length).toBeGreaterThan(0);
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Transferred."));
  });

  it("a variant on the receiving side is named by its variant_id; no note key when none was typed", async () => {
    renderPanel();
    await fill({ to: THERE_VARIANT_UNIT, quantity: "2" });
    submit();
    await waitFor(() => expect(mockCreate).toHaveBeenCalledTimes(1));
    expect(mockCreate.mock.calls[0][2]).toStrictEqual({
      from: { listing_id: ITEM, variant_id: null },
      to: { shop_id: SHOP_B, listing_id: "item-3", variant_id: VARIANT },
      quantity: 2,
    });
  });

  it("nothing is sent while the item here, the branch or the item there is missing", async () => {
    renderPanel();
    await waitFor(() => expect(optionValues("Item here")).toContain(HERE_UNIT));
    submit();
    set("Item here", HERE_UNIT);
    submit();
    set(/^To branch/, SHOP_B);
    await waitFor(() => expect(optionValues("Item there")).toContain(THERE_UNIT));
    submit();
    expect(mockCreate).not.toHaveBeenCalled();
  });

  it("after a success the form is cleared and the list is read again", async () => {
    renderPanel();
    await fill();
    const before = mockTransfers.mock.calls.length;
    submit();
    await waitFor(() => expect(toast.success).toHaveBeenCalledTimes(1));
    expect(form().getByLabelText("Item here")).toHaveValue("");
    expect(form().getByLabelText(/^To branch/)).toHaveValue("");
    expect(form().getByLabelText("Quantity")).toHaveValue(null);
    await waitFor(() => expect(mockTransfers.mock.calls.length).toBeGreaterThan(before));
  });
});

describe("TransfersPanel — one Idempotency-Key per action", () => {
  it.each([
    ["no answer at all (network fault)", () => new Error("Failed to fetch"), ""],
    ["503 unavailable", () => opsRefusal(503, "unavailable"), "unavailable"],
  ])("a retry after %s re-uses the SAME key", async (_label, fault, code) => {
    mockCreate.mockRejectedValueOnce(fault());
    renderPanel();
    await fill();
    submit();
    expect(await refusalInForm()).toHaveAttribute("data-code", code);
    expect(toast.success).not.toHaveBeenCalled();
    submit();
    await waitFor(() => expect(toast.success).toHaveBeenCalledTimes(1));
    expect(mockCreate).toHaveBeenCalledTimes(2);
    expect(keyOf(0)).toBeTruthy();
    expect(keyOf(1)).toBe(keyOf(0));
    expect(mockCreate.mock.calls[1][2]).toStrictEqual(mockCreate.mock.calls[0][2]);
  });

  it("a replayed answer is said as “Already transferred”", async () => {
    mockCreate.mockRejectedValueOnce(new Error("Failed to fetch")).mockResolvedValueOnce({ result: transfer({ id: "tr-2" }), replayed: true });
    renderPanel();
    await fill();
    submit();
    await refusalInForm();
    submit();
    await waitFor(() => expect(toast.success).toHaveBeenCalledTimes(1));
    expect(toast.success).toHaveBeenCalledWith("Already transferred — nothing was moved twice.");
  });

  it("after a definite refusal (409 insufficient-stock) the next submit uses a DIFFERENT key", async () => {
    mockCreate.mockRejectedValueOnce(opsRefusal(409, "insufficient-stock"));
    renderPanel();
    await fill({ quantity: "500" });
    submit();
    expect(await refusalInForm()).toHaveAttribute("data-code", "insufficient-stock");
    submit();
    await waitFor(() => expect(mockCreate).toHaveBeenCalledTimes(2));
    expect(keyOf(0)).toBeTruthy();
    expect(keyOf(1)).toBeTruthy();
    expect(keyOf(1)).not.toBe(keyOf(0));
  });

  it("after a success the next transfer uses a DIFFERENT key", async () => {
    renderPanel();
    await fill();
    submit();
    await waitFor(() => expect(toast.success).toHaveBeenCalledTimes(1));
    await fill();
    submit();
    await waitFor(() => expect(mockCreate).toHaveBeenCalledTimes(2));
    expect(keyOf(1)).toBeTruthy();
    expect(keyOf(1)).not.toBe(keyOf(0));
  });

  it("editing the form after a fault makes it a new action: a DIFFERENT key, and the old refusal is gone", async () => {
    mockCreate.mockRejectedValueOnce(new Error("Failed to fetch"));
    renderPanel();
    await fill({ quantity: "5" });
    submit();
    await refusalInForm();
    set("Quantity", "6");
    expect(form().queryByTestId("ops-refusal")).not.toBeInTheDocument();
    submit();
    await waitFor(() => expect(mockCreate).toHaveBeenCalledTimes(2));
    expect(mockCreate.mock.calls[1][2]).toMatchObject({ quantity: 6 });
    expect(keyOf(1)).toBeTruthy();
    expect(keyOf(1)).not.toBe(keyOf(0));
  });
});

describe("TransfersPanel — the backend's refusals", () => {
  it.each([
    [409, "transfer-cross-business", null, "Stock can only be transferred between shops of the same business."],
    [409, "transfer-same-shop", null, "The destination must be a different shop."],
    [409, "insufficient-stock", null, "Not enough stock: the service refused, and nothing was changed."],
    [404, "not-found", null, "Either this does not exist, or your account has no role in it"],
    [403, "permission-denied", "inventory.transfer.manage", "Your role does not allow this (permission: inventory.transfer.manage)."],
    [409, "variant-required", null, "This item has variants: choose the variant."],
  ])("%i %s is shown in the form with its code, and nothing is claimed", async (status, code, permission, sentence) => {
    mockCreate.mockRejectedValue(opsRefusal(status, code, {}, permission));
    renderPanel();
    await fill();
    submit();
    const alert = await refusalInForm();
    expect(alert).toHaveAttribute("data-code", code);
    expect(alert).toHaveTextContent("Nothing was moved.");
    expect(alert).toHaveTextContent(sentence);
    expect(toast.success).not.toHaveBeenCalled();
    // What was chosen is kept.
    expect(form().getByLabelText(/^To branch/)).toHaveValue(SHOP_B);
    expect(form().getByLabelText("Quantity")).toHaveValue(5);
  });
});

describe("TransfersPanel — the list", () => {
  it("asks the member route of this shop", async () => {
    renderPanel();
    await screen.findByTestId("transfers-table");
    expect(mockTransfers).toHaveBeenCalledWith(SESSION, SHOP, { limit: 50, cursor: undefined });
  });

  it("shows BOTH ledger rows of a transfer as returned: out of the source, into the destination, one reference", async () => {
    renderPanel();
    const entries = await screen.findAllByTestId("transfer-entry");
    expect(entries.map((e) => e.getAttribute("data-reason"))).toEqual(["transfer_out", "transfer_in"]);
    expect(entries.map((e) => e.getAttribute("data-shop"))).toEqual([SHOP, SHOP_B]);
    expect(entries.map((e) => e.getAttribute("data-reference"))).toEqual(["tr-1", "tr-1"]);
    expect(entries[0]).toHaveTextContent("Transfer out · Mama Mboga Kiambu · -5 → balance 7");
    expect(entries[1]).toHaveTextContent("Transfer in · Mama Mboga Westlands · +5 → balance 5");
  });

  it("shows only ONE ledger row when the backend returned only one (the other shop is not the caller's to read)", async () => {
    const whole = transfer();
    mockTransfers.mockResolvedValue(page("transfers", [transfer({ entries: [whole.entries[0]] })]));
    renderPanel();
    const entries = await screen.findAllByTestId("transfer-entry");
    expect(entries).toHaveLength(1);
    expect(entries[0]).toHaveAttribute("data-reason", "transfer_out");
    expect(entries[0]).toHaveAttribute("data-shop", SHOP);
  });

  it("a transfer with no readable ledger row is still listed, with none invented", async () => {
    mockTransfers.mockResolvedValue(page("transfers", [transfer({ entries: [] })]));
    renderPanel();
    expect(await screen.findByTestId("transfer-row")).toBeInTheDocument();
    expect(screen.queryByTestId("transfer-entry")).not.toBeInTheDocument();
  });

  it("each transfer: when, from → to, the quantity, the person with their kind, the note", async () => {
    mockTransfers.mockResolvedValue(page("transfers", [
      transfer(),
      transfer({
        id: "tr-0", from_shop_id: SHOP_B, to_shop_id: SHOP, quantity: 3, actor_user_uuid: MANAGER, actor_kind: "manager", note: null,
        created_at: "2026-12-06T10:00:00Z",
        entries: [ledgerEntry({ id: 7, shop_id: SHOP, delta: 3, balance_after: 12, reason: "transfer_in", reference_type: "transfer", reference_id: "tr-0" })],
      }),
    ]));
    renderPanel({ me: OWNER });
    const rows = await screen.findAllByTestId("transfer-row");
    expect(rows.map((r) => r.getAttribute("data-transfer-id"))).toEqual(["tr-1", "tr-0"]);
    expect(rows.map((r) => r.getAttribute("data-direction"))).toEqual(["out", "in"]);

    const out = within(rows[0]).getAllByRole("cell");
    expect(out[0]).toHaveTextContent(formatWhen("2026-12-07T10:00:00Z"));
    expect(out[1]).toHaveTextContent("Mama Mboga Kiambu → Mama Mboga Westlands");
    expect(out[2]).toHaveTextContent(/^5$/);
    expect(out[3]).toHaveTextContent(`Owner${OWNER} (you)`);
    expect(out[5]).toHaveTextContent(/^restock$/);

    const incoming = within(rows[1]).getAllByRole("cell");
    expect(incoming[1]).toHaveTextContent("Mama Mboga Westlands → Mama Mboga Kiambu");
    expect(incoming[2]).toHaveTextContent(/^3$/);
    expect(incoming[3]).toHaveTextContent(`Manager${MANAGER}`);
    expect(incoming[3]).not.toHaveTextContent("(you)");
    expect(incoming[5]).toHaveTextContent(/^—$/);
    expect(within(rows[1]).getByTestId("transfer-entry")).toHaveAttribute("data-reference", "tr-0");
  });

  it("“Load older” only with the server's next_cursor, and asks with exactly that cursor", async () => {
    mockTransfers.mockImplementation((_s, _shop, q) => Promise.resolve(q?.cursor === "cur-1"
      ? page("transfers", [transfer({ id: "tr-0" })])
      : page("transfers", [transfer()], "cur-1")));
    renderPanel();
    await screen.findByTestId("transfers-table");
    fireEvent.click(screen.getByTestId("ops-load-more"));
    await waitFor(() => expect(screen.getAllByTestId("transfer-row")).toHaveLength(2));
    expect(mockTransfers).toHaveBeenLastCalledWith(SESSION, SHOP, { limit: 50, cursor: "cur-1" });
    expect(screen.queryByTestId("ops-load-more")).not.toBeInTheDocument();
  });

  it("no “Load older” without a next_cursor", async () => {
    renderPanel();
    await screen.findByTestId("transfers-table");
    expect(screen.queryByTestId("ops-load-more")).not.toBeInTheDocument();
  });

  it("no transfers yet: said as such", async () => {
    mockTransfers.mockResolvedValue(page("transfers", []));
    renderPanel();
    expect(await screen.findByTestId("transfers-empty")).toHaveTextContent("No stock has been transferred into or out of this branch.");
    expect(screen.queryByTestId("transfers-table")).not.toBeInTheDocument();
  });

  it("while loading: says so, and shows neither a table nor “empty”", () => {
    mockTransfers.mockReturnValue(new Promise(() => undefined));
    renderPanel();
    expect(screen.getByRole("status")).toHaveTextContent("Loading the transfers…");
    expect(screen.queryByTestId("transfers-table")).not.toBeInTheDocument();
    expect(screen.queryByTestId("transfers-empty")).not.toBeInTheDocument();
  });

  it("a load error is shown with the backend's code, never as “no transfers”", async () => {
    mockTransfers.mockRejectedValue(opsRefusal(503, "unavailable"));
    renderPanel();
    const alert = await screen.findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "unavailable");
    expect(alert).toHaveTextContent("Couldn’t load the transfers.");
    expect(screen.queryByTestId("transfers-table")).not.toBeInTheDocument();
    expect(screen.queryByTestId("transfers-empty")).not.toBeInTheDocument();
  });
});

describe("TransfersPanel — what the introspection allows", () => {
  it.each([
    ["a Manager without inventory.stock.read", opsPermissions("manager", { "inventory.stock.read": "denied" }), "Manager"],
    ["a Staff member under the safe minimum", opsPermissions("staff"), "Staff"],
  ])("%s: said so, and NOTHING is requested", async (_label, mine, role) => {
    renderPanel({ mine });
    const refused = screen.getByTestId("ops-not-allowed");
    expect(refused).toHaveAttribute("data-permission", "inventory.stock.read");
    expect(refused).toHaveTextContent(`your role here (${role}) does not include seeing stock transfers. Nothing was requested.`);
    expect(screen.queryByTestId("transfers-panel")).not.toBeInTheDocument();
    expect(screen.queryByTestId("transfer-form")).not.toBeInTheDocument();
    await Promise.resolve();
    for (const name of SHOP_OPS_NETWORK_FUNCTIONS) expect(vi.mocked(ops[name]), name).not.toHaveBeenCalled();
  });

  it("may read but not transfer: the list only, no form, and no stock asked for the form", async () => {
    renderPanel({ mine: opsPermissions("manager", { "inventory.transfer.manage": "denied" }) });
    expect(await screen.findByTestId("transfers-table")).toBeInTheDocument();
    expect(screen.getAllByTestId("transfer-entry")).toHaveLength(2);
    expect(screen.queryByTestId("transfer-form")).not.toBeInTheDocument();
    expect(screen.queryByTestId("transfer-no-destination")).not.toBeInTheDocument();
    const refused = screen.getByTestId("ops-not-allowed");
    expect(refused).toHaveAttribute("data-permission", "inventory.transfer.manage");
    expect(refused).toHaveTextContent("does not include transferring stock");
    expect(mockInventory).not.toHaveBeenCalled();
    expect(mockCreate).not.toHaveBeenCalled();
  });
});
