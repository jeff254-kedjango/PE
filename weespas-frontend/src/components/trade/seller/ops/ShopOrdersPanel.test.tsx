// ShopOrdersPanel: a branch's shop orders and their fulfilment. The machine is the SERVER's — the buttons
// are exactly the order's `allowed_transitions`; cancelling needs a reason; the backend's refusal is shown
// in place; and a fulfilment state is never presented as a payment.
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
import type { ShopOrder } from "../../../../api/shopOperations";
import { SHOP_OPS_NETWORK_FUNCTIONS } from "../../../../test-utils/shopOpsMock";
import { MANAGER, OWNER, SESSION, SHOP, renderTeam } from "../../../../test-utils/governanceHarness";
import { CUSTOMER, ORDER, basket, basketLine, opsPermissions, opsRefusal, page, shopOrder } from "../../../../test-utils/shopOpsHarness";
import { formatWhen } from "../team/teamText";
import ShopOrdersPanel from "./ShopOrdersPanel";

const mockList = vi.mocked(ops.listShopOrders);
const mockOrder = vi.mocked(ops.getShopOrder);
const mockMove = vi.mocked(ops.moveShopOrder);
const mockCancel = vi.mocked(ops.cancelShopOrder);
const mockNote = vi.mocked(ops.addShopOrderNote);
const mockBaskets = vi.mocked(ops.listShopBaskets);

/** A list row: the backend sends no lines and no history there. */
const listed = (over: Partial<ShopOrder> = {}) => shopOrder({ lines: null, history: null, ...over });
const cancelled = (over: Partial<ShopOrder> = {}) => shopOrder({
  fulfilment_status: "cancelled", allowed_transitions: [],
  cancellation: { reason: "out of stock", by_role: "manager", by_user_uuid: MANAGER, at: "2026-12-07T09:30:00Z" },
  ...over,
});

function renderPanel(opts: { mine?: PermissionsMineOut; me?: string | null } = {}) {
  return renderTeam(<ShopOrdersPanel session={SESSION} shopId={SHOP} mine={opts.mine ?? opsPermissions("manager")} me={opts.me ?? MANAGER} />);
}

/** Render, open the (first) order and wait for it. */
async function openOrder(opts: Parameters<typeof renderPanel>[0] = {}) {
  renderPanel(opts);
  fireEvent.click((await screen.findAllByTestId("shop-order-open"))[0]);
  return screen.findByTestId("order-view");
}
const moves = () => screen.queryAllByTestId("order-move");
const detail = () => within(screen.getByTestId("shop-order-detail"));
const noOpsCall = () => {
  for (const name of SHOP_OPS_NETWORK_FUNCTIONS) expect(vi.mocked(ops[name]), name).not.toHaveBeenCalled();
};

beforeEach(() => {
  vi.resetAllMocks();
  mockList.mockResolvedValue(page("items", [listed()]));
  mockOrder.mockResolvedValue(shopOrder());
  mockBaskets.mockResolvedValue({ baskets: [] });
});

describe("ShopOrdersPanel — the list", () => {
  it("asks the member route of this shop, any state", async () => {
    renderPanel();
    await screen.findByTestId("shop-orders-table");
    expect(mockList).toHaveBeenCalledWith(SESSION, SHOP, { status: undefined, limit: 50, cursor: undefined });
    expect(mockList.mock.calls[0][2]?.status).toBeUndefined();
    expect(mockOrder).not.toHaveBeenCalled();
  });

  it("each row: when, the buyer, the method, the state as returned, the lines and the order total", async () => {
    mockList.mockResolvedValue(page("items", [
      listed(),
      listed({ id: "order-2", buyer_name: "Brian", fulfilment_method: "delivery", fulfilment_status: "dispatched", total_cents: 45050, line_count: 3,
        created_at: "2026-12-06T09:00:00Z" }),
      listed({ id: "order-3", buyer_name: null, fulfilment_status: "ready" }),
    ]));
    renderPanel();
    const rows = await screen.findAllByTestId("shop-order-row");
    expect(rows.map((r) => r.getAttribute("data-order-id"))).toEqual([ORDER, "order-2", "order-3"]);
    expect(rows.map((r) => r.getAttribute("data-status"))).toEqual(["placed", "dispatched", "ready"]);
    const cells = (row: HTMLElement) => within(row).getAllByRole("cell").slice(0, 6).map((c) => c.textContent);
    expect(cells(rows[0])).toEqual([formatWhen("2026-12-07T09:00:00Z"), "Amina", "Collection", "Placed", "1", "KES 2,160"]);
    expect(cells(rows[1])).toEqual([formatWhen("2026-12-06T09:00:00Z"), "Brian", "Delivery", "Dispatched", "3", "KES 450.50"]);
    expect(cells(rows[2]).slice(1, 4)).toEqual(["—", "Collection", "Ready"]);
  });

  it("the state filter asks the server with that status", async () => {
    renderPanel();
    await screen.findByTestId("shop-orders-table");
    expect(within(screen.getByTestId("shop-orders-status")).getAllByRole<HTMLOptionElement>("option").map((o) => o.value))
      .toEqual(["", "placed", "accepted", "prepared", "ready", "collected", "dispatched", "delivered", "cancelled"]);
    mockList.mockResolvedValue(page("items", [listed({ id: "order-9", fulfilment_status: "ready" })]));
    fireEvent.change(screen.getByTestId("shop-orders-status"), { target: { value: "ready" } });
    await waitFor(() => expect(mockList).toHaveBeenLastCalledWith(SESSION, SHOP, { status: "ready", limit: 50, cursor: undefined }));
    await waitFor(() => expect(screen.getByTestId("shop-order-row")).toHaveAttribute("data-order-id", "order-9"));
  });

  it("a filter that matches nothing names the state", async () => {
    renderPanel();
    await screen.findByTestId("shop-orders-table");
    mockList.mockResolvedValue(page("items", []));
    fireEvent.change(screen.getByTestId("shop-orders-status"), { target: { value: "ready" } });
    expect(await screen.findByTestId("shop-orders-empty")).toHaveTextContent("No orders in state “Ready”.");
  });

  it("“Load older” only with the server's next_cursor, and asks with exactly that cursor", async () => {
    mockList.mockImplementation((_s, _shop, q) => Promise.resolve(q?.cursor === "cur-1"
      ? page("items", [listed({ id: "order-0" })])
      : page("items", [listed()], "cur-1")));
    renderPanel();
    await screen.findByTestId("shop-orders-table");
    fireEvent.click(screen.getByTestId("ops-load-more"));
    await waitFor(() => expect(screen.getAllByTestId("shop-order-row")).toHaveLength(2));
    expect(mockList).toHaveBeenLastCalledWith(SESSION, SHOP, { status: undefined, limit: 50, cursor: "cur-1" });
    expect(screen.queryByTestId("ops-load-more")).not.toBeInTheDocument();
  });

  it("no orders yet: said as such", async () => {
    mockList.mockResolvedValue(page("items", []));
    renderPanel();
    expect(await screen.findByTestId("shop-orders-empty")).toHaveTextContent("No orders have been placed with this branch yet.");
    expect(screen.queryByTestId("shop-orders-table")).not.toBeInTheDocument();
    expect(screen.queryByTestId("ops-load-more")).not.toBeInTheDocument();
  });

  it("while loading: says so, and shows neither a table nor “empty”", () => {
    mockList.mockReturnValue(new Promise(() => undefined));
    mockBaskets.mockReturnValue(new Promise(() => undefined));
    renderPanel();
    expect(screen.getAllByRole("status").map((s) => s.textContent)).toEqual(["Loading the orders…", "Loading the open baskets…"]);
    expect(screen.queryByTestId("shop-orders-table")).not.toBeInTheDocument();
    expect(screen.queryByTestId("shop-orders-empty")).not.toBeInTheDocument();
  });

  it("a load error is shown with the backend's code, never as “no orders”", async () => {
    mockList.mockRejectedValue(opsRefusal(503, "unavailable"));
    renderPanel();
    const alert = await screen.findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "unavailable");
    expect(alert).toHaveTextContent("Couldn’t load the orders.");
    expect(screen.queryByTestId("shop-orders-table")).not.toBeInTheDocument();
    expect(screen.queryByTestId("shop-orders-empty")).not.toBeInTheDocument();
  });
});

describe("ShopOrdersPanel — an opened order", () => {
  it("opening asks for that order and shows it as returned", async () => {
    const view = await openOrder();
    expect(mockOrder).toHaveBeenCalledWith(SESSION, SHOP, ORDER);
    expect(view).toHaveAttribute("data-order-id", ORDER);
    expect(screen.getByTestId("order-buyer")).toHaveTextContent("for Amina");
    expect(screen.getByTestId("order-status")).toHaveAttribute("data-status", "placed");
    expect(screen.getByTestId("order-status")).toHaveTextContent("Fulfilment: Placed");
    expect(screen.getByTestId("order-line")).toHaveTextContent("T-shirt — M / Blue");
    expect(screen.getByTestId("order-total")).toHaveTextContent("KES 2,160");
    expect(screen.getByTestId("order-event")).toHaveTextContent(`Customer${CUSTOMER}`);
    expect(screen.getByTestId("shop-order-row")).toHaveAttribute("aria-current", "true");
  });

  it("the order asked for is the row that was opened", async () => {
    mockList.mockResolvedValue(page("items", [listed(), listed({ id: "order-2", buyer_name: "Brian" })]));
    mockOrder.mockImplementation((_s, _shop, id) => Promise.resolve(shopOrder({ id, buyer_name: "Brian" })));
    renderPanel();
    fireEvent.click((await screen.findAllByTestId("shop-order-open"))[1]);
    expect(await screen.findByTestId("order-view")).toHaveAttribute("data-order-id", "order-2");
    expect(mockOrder).toHaveBeenCalledTimes(1);
    expect(mockOrder).toHaveBeenCalledWith(SESSION, SHOP, "order-2");
  });

  it("“Close” puts the order away", async () => {
    await openOrder();
    fireEvent.click(detail().getByRole("button", { name: "Close" }));
    expect(screen.queryByTestId("shop-order-detail")).not.toBeInTheDocument();
    expect(screen.getByTestId("shop-order-row")).not.toHaveAttribute("aria-current");
  });

  it("an order that cannot be loaded: the refusal, and no control", async () => {
    mockOrder.mockRejectedValue(opsRefusal(404, "order-not-found"));
    renderPanel();
    fireEvent.click(await screen.findByTestId("shop-order-open"));
    const alert = await screen.findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "order-not-found");
    expect(alert).toHaveTextContent("Couldn’t load the order. That order does not exist here.");
    expect(screen.queryByTestId("order-view")).not.toBeInTheDocument();
    expect(moves()).toEqual([]);
    expect(screen.queryByTestId("order-cancel-open")).not.toBeInTheDocument();
  });
});

describe("ShopOrdersPanel — the moves offered are the server's", () => {
  it.each([
    ["placed", ["accepted", "cancelled"], ["Accept the order"], true],
    ["accepted", ["prepared", "cancelled"], ["Mark prepared"], true],
    ["prepared", ["ready", "cancelled"], ["Mark ready"], true],
    ["ready", ["collected", "cancelled"], ["Mark collected"], true],
    ["ready", ["collected"], ["Mark collected"], false],
    ["ready", ["dispatched", "cancelled"], ["Mark dispatched"], true],
    ["dispatched", ["delivered"], ["Mark delivered"], false],
    // Whatever the server lists is what is offered — even where this screen might "expect" something else.
    ["placed", ["ready"], ["Mark ready"], false],
    ["placed", ["cancelled"], [], true],
    ["ready", ["collected", "dispatched", "cancelled"], ["Mark collected", "Mark dispatched"], true],
  ] as const)("a %s order with allowed_transitions %j → buttons %j (cancel offered: %s)", async (status, allowed, buttons, cancel) => {
    mockOrder.mockResolvedValue(shopOrder({ fulfilment_status: status, allowed_transitions: [...allowed] }));
    await openOrder();
    expect(moves().map((b) => b.textContent)).toEqual([...buttons]);
    expect(moves().map((b) => b.getAttribute("data-to"))).toEqual(allowed.filter((t) => t !== "cancelled"));
    expect(screen.queryAllByTestId("order-cancel-open")).toHaveLength(cancel ? 1 : 0);
    expect(screen.queryByTestId("order-no-moves")).not.toBeInTheDocument();
  });

  it.each(["placed", "collected", "delivered", "cancelled"])(
    "a %s order with NO allowed transition: says so and offers no button at all — no next state is invented", async (status) => {
      mockOrder.mockResolvedValue(shopOrder({ fulfilment_status: status, allowed_transitions: [] }));
      await openOrder();
      expect(screen.getByTestId("order-no-moves")).toHaveTextContent("The service offers no further move for this order.");
      expect(moves()).toEqual([]);
      expect(screen.queryByTestId("order-actions")).not.toBeInTheDocument();
      expect(screen.queryByTestId("order-cancel-open")).not.toBeInTheDocument();
      expect(screen.queryByTestId("order-note-add")).not.toBeInTheDocument();
      expect(detail().getAllByRole("button").map((b) => b.textContent)).toEqual(["Close"]);
    },
  );

  it("clicking a move asks the server for exactly that state, without a note when none was typed", async () => {
    await openOrder();
    fireEvent.click(screen.getByTestId("order-move"));
    await waitFor(() => expect(mockMove).toHaveBeenCalledTimes(1));
    expect(mockMove).toHaveBeenCalledWith(SESSION, SHOP, ORDER, "accepted", undefined);
    expect(mockMove.mock.calls[0][4]).toBeUndefined();
    expect(mockCancel).not.toHaveBeenCalled();
    expect(mockNote).not.toHaveBeenCalled();
  });

  it("a typed note goes with the move, trimmed", async () => {
    mockMove.mockResolvedValue(shopOrder({ fulfilment_status: "accepted", allowed_transitions: ["prepared", "cancelled"] }));
    await openOrder();
    fireEvent.change(detail().getByLabelText(/^Note/), { target: { value: "  ready by 4 pm " } });
    fireEvent.click(screen.getByTestId("order-move"));
    await waitFor(() => expect(mockMove).toHaveBeenCalledWith(SESSION, SHOP, ORDER, "accepted", "ready by 4 pm"));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Order is now “Accepted”."));
    expect(detail().getByLabelText(/^Note/)).toHaveValue("");
  });

  it("after a move the order is read again and the NEW answer decides what is offered", async () => {
    mockOrder.mockResolvedValueOnce(shopOrder());
    mockOrder.mockResolvedValue(shopOrder({ fulfilment_status: "accepted", allowed_transitions: ["prepared", "cancelled"] }));
    mockMove.mockResolvedValue(shopOrder({ fulfilment_status: "accepted", allowed_transitions: ["prepared", "cancelled"] }));
    await openOrder();
    fireEvent.click(screen.getByTestId("order-move"));
    await waitFor(() => expect(moves().map((b) => b.textContent)).toEqual(["Mark prepared"]));
    expect(screen.getByTestId("order-status")).toHaveAttribute("data-status", "accepted");
    expect(mockOrder.mock.calls.length).toBeGreaterThanOrEqual(2);
    fireEvent.click(screen.getByTestId("order-move"));
    await waitFor(() => expect(mockMove).toHaveBeenLastCalledWith(SESSION, SHOP, ORDER, "prepared", undefined));
  });

  it("each of several offered moves asks for its own state", async () => {
    mockOrder.mockResolvedValue(shopOrder({ fulfilment_status: "ready", allowed_transitions: ["collected", "dispatched"] }));
    mockMove.mockResolvedValue(shopOrder({ fulfilment_status: "ready", allowed_transitions: ["collected", "dispatched"] }));
    await openOrder();
    fireEvent.click(screen.getByRole("button", { name: "Mark dispatched" }));
    await waitFor(() => expect(mockMove).toHaveBeenCalledWith(SESSION, SHOP, ORDER, "dispatched", undefined));
    expect(mockMove).toHaveBeenCalledTimes(1);
  });
});

describe("ShopOrdersPanel — cancelling", () => {
  const reasonBox = () => within(screen.getByTestId("order-cancel-form")).getByLabelText(/^Reason/);
  const typeReason = (value: string) => fireEvent.change(reasonBox(), { target: { value } });

  it("needs a reason: the confirm button stays disabled until 3 characters remain after trimming", async () => {
    await openOrder();
    expect(screen.queryByTestId("order-cancel-form")).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId("order-cancel-open"));
    const confirm = screen.getByTestId("order-cancel-confirm");
    expect(confirm).toBeDisabled();
    for (const tooShort of ["", "   ", "ab", "  ab  ", " a      "]) {
      typeReason(tooShort);
      expect(confirm, JSON.stringify(tooShort)).toBeDisabled();
    }
    typeReason(" abc ");
    expect(confirm).toBeEnabled();
    expect(mockCancel).not.toHaveBeenCalled();
  });

  it("sends the trimmed reason to the cancel route — never a move to “cancelled”", async () => {
    mockCancel.mockResolvedValue(cancelled());
    await openOrder();
    fireEvent.click(screen.getByTestId("order-cancel-open"));
    typeReason("  out of stock  ");
    fireEvent.submit(screen.getByTestId("order-cancel-form"));
    await waitFor(() => expect(mockCancel).toHaveBeenCalledTimes(1));
    expect(mockCancel).toHaveBeenCalledWith(SESSION, SHOP, ORDER, "out of stock");
    expect(mockMove).not.toHaveBeenCalled();
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Order cancelled. Its stock was returned."));
  });

  it("“Keep the order” closes the form and sends nothing", async () => {
    await openOrder();
    fireEvent.click(screen.getByTestId("order-cancel-open"));
    typeReason("changed my mind");
    fireEvent.click(screen.getByRole("button", { name: "Keep the order" }));
    expect(screen.queryByTestId("order-cancel-form")).not.toBeInTheDocument();
    expect(screen.getByTestId("order-cancel-open")).toBeInTheDocument();
    expect(mockCancel).not.toHaveBeenCalled();
  });

  it("a cancelled order shows the reason and the person (role and id) as returned, and offers nothing more", async () => {
    mockOrder.mockResolvedValue(cancelled());
    await openOrder({ me: OWNER });
    const note = screen.getByTestId("order-cancellation");
    expect(note).toHaveTextContent(`Cancelled by Manager (${MANAGER}) on ${formatWhen("2026-12-07T09:30:00Z")}. Reason: out of stock`);
    expect(note).not.toHaveTextContent("(you)");
    expect(screen.getByTestId("order-cancel-reason")).toHaveTextContent(/^out of stock$/);
    expect(screen.getByTestId("order-status")).toHaveTextContent("Fulfilment: Cancelled");
    expect(screen.getByTestId("order-no-moves")).toBeInTheDocument();
    expect(moves()).toEqual([]);
    expect(screen.queryByTestId("order-cancel-open")).not.toBeInTheDocument();
  });

  it("“(you)” on the cancellation when the viewer cancelled it", async () => {
    mockOrder.mockResolvedValue(cancelled());
    await openOrder({ me: MANAGER });
    expect(screen.getByTestId("order-cancellation")).toHaveTextContent(`Cancelled by Manager (${MANAGER} (you))`);
  });

  it("a cancellation by the customer names the customer", async () => {
    mockOrder.mockResolvedValue(cancelled({ cancellation: { reason: "ordered twice", by_role: "customer", by_user_uuid: CUSTOMER, at: "2026-12-07T09:30:00Z" } }));
    await openOrder();
    expect(screen.getByTestId("order-cancellation")).toHaveTextContent(`Cancelled by Customer (${CUSTOMER})`);
    expect(screen.getByTestId("order-cancel-reason")).toHaveTextContent("ordered twice");
  });

  it("an order that is not cancelled shows no cancellation", async () => {
    await openOrder();
    expect(screen.queryByTestId("order-cancellation")).not.toBeInTheDocument();
  });
});

describe("ShopOrdersPanel — notes", () => {
  it("“Add as a note only” is disabled until something is typed, then sends the trimmed note — no move", async () => {
    mockNote.mockResolvedValue(shopOrder());
    await openOrder();
    const add = screen.getByTestId("order-note-add");
    expect(add).toBeDisabled();
    fireEvent.change(detail().getByLabelText(/^Note/), { target: { value: "   " } });
    expect(add).toBeDisabled();
    fireEvent.change(detail().getByLabelText(/^Note/), { target: { value: " customer called: collecting at 6 " } });
    fireEvent.click(add);
    await waitFor(() => expect(mockNote).toHaveBeenCalledWith(SESSION, SHOP, ORDER, "customer called: collecting at 6"));
    expect(mockMove).not.toHaveBeenCalled();
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Note added."));
    expect(detail().getByLabelText(/^Note/)).toHaveValue("");
  });
});

describe("ShopOrdersPanel — the backend's refusals, in place", () => {
  const move = () => fireEvent.click(screen.getByTestId("order-move"));
  const addNote = () => {
    fireEvent.change(detail().getByLabelText(/^Note/), { target: { value: "a note" } });
    fireEvent.click(screen.getByTestId("order-note-add"));
  };
  const cancel = () => {
    fireEvent.click(screen.getByTestId("order-cancel-open"));
    fireEvent.change(within(screen.getByTestId("order-cancel-form")).getByLabelText(/^Reason/), { target: { value: "out of stock" } });
    fireEvent.submit(screen.getByTestId("order-cancel-form"));
  };

  it("409 invalid-transition: the sentence lists what the server accepts from here", async () => {
    mockMove.mockRejectedValue(opsRefusal(409, "invalid-transition", { from: "accepted", to: "accepted", allowed: ["prepared", "cancelled"] }));
    await openOrder();
    move();
    const alert = await detail().findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "invalid-transition");
    expect(alert).toHaveTextContent("Nothing was changed. The service refused that move (Accepted → Accepted). From here it accepts: Prepared, Cancelled.");
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("409 invalid-transition on a finished order: nothing more can be done", async () => {
    mockMove.mockRejectedValue(opsRefusal(409, "invalid-transition", { from: "collected", to: "accepted", allowed: [] }));
    await openOrder();
    move();
    const alert = await detail().findByTestId("ops-refusal");
    expect(alert).toHaveTextContent("The service refused that move (Collected → Accepted). Nothing more can be done with this order.");
  });

  it("409 invalid-transition on a cancellation (e.g. already dispatched) is shown the same way", async () => {
    mockCancel.mockRejectedValue(opsRefusal(409, "invalid-transition", { from: "dispatched", to: "cancelled", allowed: ["delivered"] }));
    await openOrder();
    cancel();
    const alert = await detail().findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "invalid-transition");
    expect(alert).toHaveTextContent("(Dispatched → Cancelled). From here it accepts: Delivered.");
    expect(toast.success).not.toHaveBeenCalled();
    // The reason typed is kept.
    expect(within(screen.getByTestId("order-cancel-form")).getByLabelText(/^Reason/)).toHaveValue("out of stock");
  });

  it.each([
    ["a move", move, 409, "order-changed", null, "This order was changed by someone else a moment ago."],
    ["a cancellation", cancel, 409, "order-changed", null, "This order was changed by someone else a moment ago."],
    ["a note", addNote, 409, "order-closed", null, "This order is finished: nothing more can be added to it."],
    ["a move", move, 403, "permission-denied", "sales.fulfilment.update", "Your role does not allow this (permission: sales.fulfilment.update)."],
    ["a cancellation", cancel, 403, "permission-denied", "sales.order.cancel", "Your role does not allow this (permission: sales.order.cancel)."],
    ["a move", move, 409, "use-cancel-route", null, "Cancelling an order needs a reason: use Cancel."],
  ] as const)("%s refused with %i %s: shown with its code, nothing claimed", async (_what, act, status, code, permission, sentence) => {
    const refused = opsRefusal(status, code, {}, permission);
    mockMove.mockRejectedValue(refused);
    mockCancel.mockRejectedValue(refused);
    mockNote.mockRejectedValue(refused);
    await openOrder();
    act();
    const alert = await detail().findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", code);
    expect(alert).toHaveTextContent("Nothing was changed.");
    expect(alert).toHaveTextContent(sentence);
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("409 order-changed: the order is read again, and what the server now says is what is offered", async () => {
    mockOrder.mockResolvedValueOnce(shopOrder());
    mockOrder.mockResolvedValue(shopOrder({ fulfilment_status: "accepted", allowed_transitions: ["prepared", "cancelled"] }));
    mockMove.mockRejectedValue(opsRefusal(409, "order-changed"));
    await openOrder();
    move();
    expect(await detail().findByTestId("ops-refusal")).toHaveAttribute("data-code", "order-changed");
    await waitFor(() => expect(moves().map((b) => b.textContent)).toEqual(["Mark prepared"]));
    expect(screen.getByTestId("order-status")).toHaveAttribute("data-status", "accepted");
  });

  it("no answer at all: said as unreachable, not as a refusal or a success", async () => {
    mockMove.mockRejectedValue(new Error("Failed to fetch"));
    await openOrder();
    move();
    const alert = await detail().findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "");
    expect(alert).toHaveTextContent("Nothing was changed. Couldn’t reach the service.");
    expect(toast.success).not.toHaveBeenCalled();
  });
});

describe("ShopOrdersPanel — what the introspection allows", () => {
  it.each([
    ["a Manager without sales.order.read (baskets allowed)", opsPermissions("manager", { "sales.order.read": "denied" }), "Manager"],
    ["a Staff member under the safe minimum", opsPermissions("staff"), "Staff"],
  ])("%s: said so, and NOTHING is requested", async (_label, mine, role) => {
    renderPanel({ mine });
    const refused = screen.getByTestId("ops-not-allowed");
    expect(refused).toHaveAttribute("data-permission", "sales.order.read");
    expect(refused).toHaveTextContent(`your role here (${role}) does not include seeing this branch’s orders. Nothing was requested.`);
    expect(screen.queryByTestId("shop-orders-panel")).not.toBeInTheDocument();
    await Promise.resolve();
    noOpsCall();
  });

  it("sales.fulfilment.update denied: the order is shown, but no move button and no note control", async () => {
    await openOrder({ mine: opsPermissions("manager", { "sales.fulfilment.update": "denied" }) });
    expect(moves()).toEqual([]);
    expect(screen.queryByTestId("order-note-add")).not.toBeInTheDocument();
    expect(detail().queryByLabelText(/^Note/)).not.toBeInTheDocument();
    expect(screen.getByTestId("order-actions")).toHaveTextContent("Your role here does not include moving orders along.");
    // Cancelling is its own permission.
    expect(screen.getByTestId("order-cancel-open")).toBeInTheDocument();
    expect(mockMove).not.toHaveBeenCalled();
  });

  it("sales.order.cancel denied: no cancel control; the moves stay", async () => {
    await openOrder({ mine: opsPermissions("manager", { "sales.order.cancel": "denied" }) });
    expect(screen.queryByTestId("order-cancel-open")).not.toBeInTheDocument();
    expect(screen.queryByTestId("order-cancel-form")).not.toBeInTheDocument();
    expect(screen.queryByTestId("order-cancel-confirm")).not.toBeInTheDocument();
    expect(screen.getByTestId("order-actions")).toHaveTextContent("Your role here does not include cancelling orders.");
    expect(moves().map((b) => b.textContent)).toEqual(["Accept the order"]);
  });

  it("both denied: the order can be read and nothing can be done to it", async () => {
    await openOrder({ mine: opsPermissions("manager", { "sales.fulfilment.update": "denied", "sales.order.cancel": "denied" }) });
    expect(detail().getAllByRole("button").map((b) => b.textContent)).toEqual(["Close"]);
    expect(detail().queryByRole("textbox")).not.toBeInTheDocument();
  });

  it("sales.basket.manage denied: open baskets are neither asked for nor mentioned", async () => {
    renderPanel({ mine: opsPermissions("manager", { "sales.basket.manage": "denied" }) });
    await screen.findByTestId("shop-orders-table");
    expect(mockBaskets).not.toHaveBeenCalled();
    expect(screen.queryByRole("heading", { name: "Open baskets" })).not.toBeInTheDocument();
    expect(screen.queryByTestId("shop-baskets-table")).not.toBeInTheDocument();
    expect(screen.queryByTestId("shop-baskets-empty")).not.toBeInTheDocument();
  });
});

describe("ShopOrdersPanel — open baskets (assisted)", () => {
  it("allowed: the shop's open baskets are listed with the customer's name as returned", async () => {
    mockBaskets.mockResolvedValue({ baskets: [
      basket([basketLine()], { customer_name: "Amina" }),
      basket([basketLine(), basketLine({ line_id: "line-2" })], { basket_id: "basket-2", customer_name: null, total_cents: 50000 }),
    ] });
    renderPanel();
    const rows = await screen.findAllByTestId("shop-basket-row");
    expect(mockBaskets).toHaveBeenCalledWith(SESSION, SHOP);
    expect(within(rows[0]).getByRole("rowheader")).toHaveTextContent(/^Amina$/);
    expect(within(rows[0]).getAllByRole("cell").map((c) => c.textContent)).toEqual(["1", "KES 2,160", formatWhen("2026-12-07T09:00:00Z")]);
    expect(within(rows[1]).getByRole("rowheader")).toHaveTextContent(/^A customer$/);
    expect(within(rows[1]).getAllByRole("cell")[0]).toHaveTextContent(/^2$/);
    expect(within(rows[1]).getAllByRole("cell")[1]).toHaveTextContent("KES 500");
    expect(screen.getByTestId("shop-orders-panel")).toHaveTextContent("A basket holds no stock and is not an order");
    // A member never checks a customer's basket out.
    expect(vi.mocked(ops.checkoutBasket)).not.toHaveBeenCalled();
    expect(within(screen.getByTestId("shop-baskets-table")).queryByRole("button")).not.toBeInTheDocument();
  });

  it("no open basket: said as such", async () => {
    renderPanel();
    expect(await screen.findByTestId("shop-baskets-empty")).toHaveTextContent("No customer has an open basket in this branch.");
  });

  it("the baskets could not be loaded: the refusal, and the orders are still shown", async () => {
    mockBaskets.mockRejectedValue(opsRefusal(403, "permission-denied", {}, "sales.basket.manage"));
    renderPanel();
    const alert = await screen.findByTestId("ops-refusal");
    expect(alert).toHaveTextContent("Couldn’t load the open baskets. Your role does not allow this (permission: sales.basket.manage).");
    expect(await screen.findByTestId("shop-orders-table")).toBeInTheDocument();
  });
});

describe("ShopOrdersPanel — a shop order is not money", () => {
  it("the panel states that a fulfilment state says nothing about money", async () => {
    renderPanel();
    expect(screen.getByTestId("shop-orders-money-note")).toHaveTextContent(
      "These are fulfilment records: an order’s state here says nothing about money. Whether a payment has been recorded for an order is shown on the order itself, under “Money”.");
    await screen.findByTestId("shop-orders-table");
  });

  it("the opened order carries the no-payment statement with financial_state “none”", async () => {
    await openOrder();
    const note = screen.getByTestId("order-payment-note");
    expect(note).toHaveAttribute("data-financial-state", "none");
    expect(note).toHaveTextContent("No payment has been taken or recorded for this order on Weespas.");
    expect(note).toHaveTextContent("it says nothing about money");
  });

  it.each([
    ["collected", "collection", "Collected"],
    ["delivered", "delivery", "Delivered"],
  ] as const)("a %s order is never presented as paid", async (status, method, label) => {
    const done = { fulfilment_status: status, fulfilment_method: method, allowed_transitions: [] as string[] };
    mockList.mockResolvedValue(page("items", [listed(done)]));
    mockOrder.mockResolvedValue(shopOrder({
      ...done,
      history: [
        { seq: 0, event: "placed", from_status: null, to_status: "placed", actor_role: "customer", actor_user_uuid: CUSTOMER, note: null, at: "2026-12-07T09:00:00Z" },
        { seq: 1, event: status, from_status: "ready", to_status: status, actor_role: "manager", actor_user_uuid: MANAGER, note: null, at: "2026-12-07T12:00:00Z" },
      ],
    }));
    await openOrder();
    expect(screen.getByTestId("order-status")).toHaveTextContent(`Fulfilment: ${label}`);
    expect(screen.getByTestId("order-payment-note")).toHaveAttribute("data-financial-state", "none");
    expect(screen.getByTestId("order-payment-note")).toHaveTextContent("No payment has been taken or recorded");
    const text = screen.getByTestId("shop-orders-panel").textContent ?? "";
    expect(text).not.toMatch(/\bpaid\b/i);
    expect(text).not.toMatch(/\b(settled|receipt|payment received|payment complete)\b/i);
    expect(screen.getByTestId("order-no-moves")).toBeInTheDocument();
  });

  it.each(["collected", "delivered"])("moving an order to %s announces the fulfilment state only", async (to) => {
    mockOrder.mockResolvedValue(shopOrder({ fulfilment_status: "ready", allowed_transitions: [to] }));
    mockMove.mockResolvedValue(shopOrder({ fulfilment_status: to, allowed_transitions: [] }));
    await openOrder();
    fireEvent.click(screen.getByTestId("order-move"));
    await waitFor(() => expect(toast.success).toHaveBeenCalledTimes(1));
    expect(mockMove).toHaveBeenCalledWith(SESSION, SHOP, ORDER, to, undefined);
    expect(String(toast.success.mock.calls[0][0])).not.toMatch(/\bpaid\b|payment|money/i);
  });

  it("a financial state other than “none” is shown as the service sent it, never translated into a claim", async () => {
    mockOrder.mockResolvedValue(shopOrder({ financial_state: "pending_review" }));
    await openOrder();
    const note = screen.getByTestId("order-payment-note");
    expect(note).toHaveAttribute("data-financial-state", "pending_review");
    expect(note).toHaveTextContent("Financial state reported by the service: “pending_review”.");
    expect(note.textContent).not.toMatch(/\bpaid\b/i);
  });
});
