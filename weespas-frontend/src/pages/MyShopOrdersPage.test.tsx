// MyShopOrdersPage (/trade/orders and /trade/orders/:orderId): the signed-in person's own shop orders. Self
// routes only; the shop's people are "The shop"; a fulfilment state is never worded as a payment; cancelling
// is offered only while the service lists it.
import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, fireEvent, waitFor, within } from "@testing-library/react";
import { Route, Routes } from "react-router";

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

import * as ops from "../api/shopOperations";
import type { ShopOrder } from "../api/shopOperations";
import { useAuth } from "../context/AuthContext";
import { useCommerceSession } from "../hooks/useCommerceSession";
import { SHOP_OPS_MEMBER_FUNCTIONS, SHOP_OPS_NETWORK_FUNCTIONS } from "../test-utils/shopOpsMock";
import { SESSION, SHOP, renderTeam } from "../test-utils/governanceHarness";
import { CUSTOMER, ORDER, SHOP_B, basket, basketLine, opsRefusal, page, shopOrder } from "../test-utils/shopOpsHarness";
import MyShopOrdersPage from "./MyShopOrdersPage";

const mockList = vi.mocked(ops.listMyShopOrders);
const mockBaskets = vi.mocked(ops.listMyBaskets);
const mockOrder = vi.mocked(ops.getMyShopOrder);
const mockCancel = vi.mocked(ops.cancelMyShopOrder);
const mockNote = vi.mocked(ops.addMyShopOrderNote);

/** The customer view of an order (§9.1): no buyer, the shop's people as "shop". */
const mine = (over: Partial<ShopOrder> = {}) => shopOrder(over, "customer");
/** A row of GET /me/shop-orders: no lines, no history. */
const row = (over: Partial<ShopOrder> = {}) => mine({ lines: null, history: null, ...over });

const PLACED_BY_ME = { seq: 0, event: "placed", from_status: null, to_status: "placed", actor_role: "customer",
  actor_user_uuid: null, note: null, at: "2026-12-07T09:00:00Z" };
const ACCEPTED_BY_SHOP = { seq: 1, event: "accepted", from_status: "placed", to_status: "accepted", actor_role: "shop",
  actor_user_uuid: null, note: "see you at 5", at: "2026-12-07T09:10:00Z" };

function renderPage(path = "/trade/orders") {
  return renderTeam(
    <Routes>
      <Route path="/trade/orders" element={<MyShopOrdersPage />} />
      <Route path="/trade/orders/:orderId" element={<MyShopOrdersPage />} />
    </Routes>,
    path,
  );
}
const renderOrder = (id = ORDER) => renderPage(`/trade/orders/${id}`);

const pageText = () => document.body.textContent ?? "";
const noPaidClaim = () => expect(pageText()).not.toMatch(/\bpaid\b/i);
const noOpsCall = () => {
  for (const name of SHOP_OPS_NETWORK_FUNCTIONS) expect(vi.mocked(ops[name]), name).not.toHaveBeenCalled();
};
const noMemberCall = () => {
  for (const name of SHOP_OPS_MEMBER_FUNCTIONS) expect(vi.mocked(ops[name]), name).not.toHaveBeenCalled();
};
const calledFunctions = () => SHOP_OPS_NETWORK_FUNCTIONS.filter((name) => vi.mocked(ops[name]).mock.calls.length > 0);

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(useAuth).mockReturnValue({ isAuthenticated: true, token: "t", user: { id: "u-1" } } as ReturnType<typeof useAuth>);
  vi.mocked(useCommerceSession).mockReturnValue({ session: SESSION, isLoading: false, error: null });
  mockList.mockResolvedValue(page("items", [row()]));
  mockBaskets.mockResolvedValue({ baskets: [] });
  mockOrder.mockResolvedValue(mine());
});

describe("MyShopOrdersPage — signed out", () => {
  it.each(["/trade/orders", `/trade/orders/${ORDER}`])("%s: the sign-in gate and no request to Commerce", (path) => {
    vi.mocked(useAuth).mockReturnValue({ isAuthenticated: false, token: null, user: null } as ReturnType<typeof useAuth>);
    vi.mocked(useCommerceSession).mockReturnValue({ session: null, isLoading: false, error: null });
    renderPage(path);
    expect(screen.getByText("Sign in to see your orders.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Sign in" })).toHaveAttribute("href", "/login?next=trade");
    expect(screen.queryByTestId("my-orders")).not.toBeInTheDocument();
    expect(screen.queryByTestId("my-order")).not.toBeInTheDocument();
    noOpsCall();
  });
});

describe("MyShopOrdersPage — the list", () => {
  it("asks the caller’s own orders and baskets, and nothing else", async () => {
    renderPage();
    await screen.findByTestId("my-orders-table");
    expect(mockList).toHaveBeenCalledWith(SESSION, { status: undefined, limit: 50, cursor: undefined });
    expect(mockBaskets).toHaveBeenCalledWith(SESSION);
    expect([...calledFunctions()].sort()).toEqual(["listMyBaskets", "listMyShopOrders"]);
    noMemberCall();
  });

  it("each row: the shop’s name linked to the order, how, the fulfilment state, the order total", async () => {
    mockList.mockResolvedValue(page("items", [
      row(),
      row({ id: "order-2", shop_name: "Duka Mpya Thika", fulfilment_method: "delivery", fulfilment_status: "dispatched",
        allowed_transitions: [], total_cents: 777750 }),
    ]));
    renderPage();
    await screen.findByTestId("my-orders-table");
    const [first, second] = screen.getAllByTestId("my-order-row");
    expect(first).toHaveAttribute("data-order-id", ORDER);
    expect(first).toHaveAttribute("data-status", "placed");
    const link = within(first).getByTestId("my-order-link");
    expect(link).toHaveTextContent("Mama Mboga Kiambu");
    expect(link).toHaveAttribute("href", `/trade/orders/${ORDER}`);
    const cells = within(first).getAllByRole("cell").map((c) => c.textContent);
    expect(cells.slice(1)).toEqual(["Collection", "Placed", "KES 2,160"]);

    expect(within(second).getByTestId("my-order-link")).toHaveAttribute("href", "/trade/orders/order-2");
    expect(within(second).getByTestId("my-order-link")).toHaveTextContent("Duka Mpya Thika");
    expect(within(second).getAllByRole("cell").map((c) => c.textContent).slice(1)).toEqual(["Delivery", "Dispatched", "KES 7,777.50"]);
    // List rows carry no lines and no history, and the list does not read single orders.
    expect(mockOrder).not.toHaveBeenCalled();
  });

  it("the state filter asks the server for that state", async () => {
    mockList.mockResolvedValueOnce(page("items", [row()]));
    mockList.mockResolvedValue(page("items", [row({ id: "order-3", fulfilment_status: "ready", allowed_transitions: [] })]));
    renderPage();
    await screen.findByTestId("my-orders-table");
    const filter = screen.getByLabelText("State");
    expect(within(filter).getAllByRole("option").map((o) => o.textContent)).toEqual(
      ["Any", "Placed", "Accepted", "Prepared", "Ready", "Collected", "Dispatched", "Delivered", "Cancelled"],
    );
    fireEvent.change(filter, { target: { value: "ready" } });
    await waitFor(() => expect(mockList).toHaveBeenLastCalledWith(SESSION, { status: "ready", limit: 50, cursor: undefined }));
    await waitFor(() => expect(screen.getByTestId("my-order-row")).toHaveAttribute("data-order-id", "order-3"));
    expect(screen.getByTestId("my-order-row")).toHaveAttribute("data-status", "ready");
  });

  it("no order yet: said", async () => {
    mockList.mockResolvedValue(page("items", []));
    renderPage();
    expect(await screen.findByTestId("my-orders-empty")).toHaveTextContent("You have not placed a shop order yet.");
    expect(screen.queryByTestId("my-orders-table")).not.toBeInTheDocument();
  });

  it("no order in the chosen state: said with that state’s name", async () => {
    mockList.mockResolvedValueOnce(page("items", [row()]));
    mockList.mockResolvedValue(page("items", []));
    renderPage();
    await screen.findByTestId("my-orders-table");
    fireEvent.change(screen.getByLabelText("State"), { target: { value: "delivered" } });
    expect(await screen.findByTestId("my-orders-empty")).toHaveTextContent("You have no orders in state “Delivered”.");
  });

  it("loading", () => {
    mockList.mockReturnValue(new Promise(() => undefined));
    renderPage();
    expect(within(screen.getByTestId("my-orders")).getByRole("status")).toHaveTextContent("Loading your orders…");
    expect(screen.queryByTestId("my-orders-table")).not.toBeInTheDocument();
    expect(screen.queryByTestId("my-orders-empty")).not.toBeInTheDocument();
  });

  it("the service could not answer: the refusal, not an empty list", async () => {
    mockList.mockRejectedValue(opsRefusal(503, "unavailable"));
    renderPage();
    const alert = await screen.findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "unavailable");
    expect(alert).toHaveTextContent("Couldn’t load your orders. The service cannot confirm your session right now. Try again in a moment.");
    expect(screen.queryByTestId("my-orders-empty")).not.toBeInTheDocument();
    expect(screen.queryByTestId("my-orders-table")).not.toBeInTheDocument();
  });

  it("older orders are asked for with the server’s cursor, in the chosen state", async () => {
    mockList.mockResolvedValueOnce(page("items", [row()], "cursor-2"));
    mockList.mockResolvedValueOnce(page("items", [row({ id: "order-0" })]));
    renderPage();
    fireEvent.click(await screen.findByTestId("ops-load-more"));
    await waitFor(() => expect(screen.getAllByTestId("my-order-row")).toHaveLength(2));
    expect(mockList).toHaveBeenLastCalledWith(SESSION, { status: undefined, limit: 50, cursor: "cursor-2" });
  });

  it("baskets not yet ordered: each open one linked to its shop, with the server’s total; an empty one is not listed", async () => {
    mockBaskets.mockResolvedValue({ baskets: [
      basket([basketLine()], { total_cents: 777750 }),
      basket([basketLine(), basketLine({ line_id: "line-2" })], { basket_id: "basket-2", shop_id: SHOP_B }),
      basket([], { shop_id: "shop-3" }),
    ] });
    renderPage();
    const section = await screen.findByTestId("my-baskets");
    const cards = within(section).getAllByTestId("my-basket");
    expect(cards).toHaveLength(2);
    expect(cards[0]).toHaveTextContent("1 line · KES 7,777.50 as priced now");
    expect(within(cards[0]).getByRole("link", { name: "Open the basket" })).toHaveAttribute("href", `/trade/shops/${SHOP}`);
    expect(cards[1]).toHaveTextContent("2 lines · KES 2,160 as priced now");
    expect(within(cards[1]).getByRole("link", { name: "Open the basket" })).toHaveAttribute("href", `/trade/shops/${SHOP_B}`);
    expect(section).not.toHaveTextContent("shop-3");
  });

  it("no open basket: no basket section", async () => {
    renderPage();
    await screen.findByTestId("my-orders-table");
    expect(screen.queryByTestId("my-baskets")).not.toBeInTheDocument();
  });

  it("the money note is there, and no state in the list is worded as paid", async () => {
    mockList.mockResolvedValue(page("items", ops.FULFILMENT_STATUSES.map((s, i) => row({ id: `order-${i}`, fulfilment_status: s, allowed_transitions: [] }))));
    renderPage();
    const note = await screen.findByTestId("my-orders-money-note");
    expect(note).toHaveAttribute("role", "note");
    expect(note).toHaveTextContent("An order’s state here is about fulfilment only — it says nothing about money. Whether a payment has been recorded is shown on the order itself, with its receipt.");
    await waitFor(() => expect(screen.getAllByTestId("my-order-row")).toHaveLength(8));
    expect(screen.getAllByTestId("my-order-row").map((r) => within(r).getAllByRole("cell")[2].textContent)).toEqual(
      ["Placed", "Accepted", "Prepared", "Ready", "Collected", "Dispatched", "Delivered", "Cancelled"],
    );
    noPaidClaim();
  });

  it("the money note is shown while loading and when there is no order too", async () => {
    mockList.mockResolvedValue(page("items", []));
    renderPage();
    expect(screen.getByTestId("my-orders-money-note")).toBeInTheDocument();
    await screen.findByTestId("my-orders-empty");
    expect(screen.getByTestId("my-orders-money-note")).toBeInTheDocument();
  });
});

describe("MyShopOrdersPage — one order", () => {
  it("asks the caller’s own order by its id, and nothing else", async () => {
    renderOrder();
    await screen.findByTestId("my-order");
    expect(mockOrder).toHaveBeenCalledWith(SESSION, ORDER);
    expect(calledFunctions()).toEqual(["getMyShopOrder"]);
    noMemberCall();
    expect(screen.getByRole("link", { name: "All my orders" })).toHaveAttribute("href", "/trade/orders");
  });

  it("loading", () => {
    mockOrder.mockReturnValue(new Promise(() => undefined));
    renderOrder();
    expect(screen.getByRole("status")).toHaveTextContent("Loading the order…");
    expect(screen.queryByTestId("my-order")).not.toBeInTheDocument();
  });

  it("lines, totals and history, as returned", async () => {
    mockOrder.mockResolvedValue(mine({
      fulfilment_status: "accepted", allowed_transitions: [], subtotal_cents: 999900, discount_cents: 12345, total_cents: 777750,
      history: [PLACED_BY_ME, ACCEPTED_BY_SHOP],
    }));
    renderOrder();
    await screen.findByTestId("my-order");
    const view = screen.getByTestId("order-view");
    expect(view).toHaveAttribute("data-order-id", ORDER);
    expect(view).toHaveTextContent("Mama Mboga Kiambu");

    const line = screen.getByTestId("order-line");
    expect(line).toHaveTextContent("T-shirt — M / Blue");
    expect(line).toHaveTextContent("December 10%: KES 120 off each");
    const cells = within(line).getAllByRole("cell");
    expect(cells[0]).toHaveTextContent(/^2$/);
    expect(cells[1]).toHaveTextContent("KES 1,080");
    expect(cells[1].querySelector("s")).toHaveTextContent("KES 1,200");
    expect(cells[2]).toHaveTextContent(/^KES 2,160$/);

    // The order's own totals — not a sum of its lines.
    const totals = screen.getByTestId("order-totals");
    expect(totals).toHaveTextContent("SubtotalKES 9,999");
    expect(totals).toHaveTextContent("Offers−KES 123.45");
    expect(screen.getByTestId("order-total")).toHaveTextContent(/^KES 7,777\.50$/);
    expect(totals).toHaveTextContent("after 5 pm");

    const events = screen.getAllByTestId("order-event");
    expect(events.map((e) => e.getAttribute("data-to"))).toEqual(["placed", "accepted"]);
    expect(within(events[0]).getAllByRole("cell")[1]).toHaveTextContent("Placed");
    expect(within(events[0]).getAllByRole("cell")[2]).toHaveTextContent("Customer");
    expect(within(events[1]).getAllByRole("cell")[1]).toHaveTextContent("Accepted");
    expect(within(events[1]).getAllByRole("cell")[3]).toHaveTextContent("see you at 5");
  });

  it("the shop’s actions show “The shop” — no member is named, no person id, no buyer line", async () => {
    mockOrder.mockResolvedValue(mine({ fulfilment_status: "accepted", allowed_transitions: [], history: [PLACED_BY_ME, ACCEPTED_BY_SHOP] }));
    renderOrder();
    await screen.findByTestId("my-order");
    const accepted = screen.getAllByTestId("order-event")[1];
    expect(within(accepted).getAllByRole("cell")[2]).toHaveTextContent(/^The shop$/);
    expect(screen.getByTestId("my-order").querySelector("code")).toBeNull();
    expect(screen.queryByTestId("order-buyer")).not.toBeInTheDocument();
    expect(pageText()).not.toMatch(/\b(Owner|Manager|Staff)\b/);
    expect(pageText()).not.toContain("user-");
  });

  it.each([
    ["placed", "Placed", ["cancelled"]],
    ["accepted", "Accepted", []],
    ["prepared", "Prepared", []],
    ["ready", "Ready", []],
    ["collected", "Collected", []],
    ["dispatched", "Dispatched", []],
    ["delivered", "Delivered", []],
    ["cancelled", "Cancelled", []],
  ] as const)("fulfilment state %s: its label, the no-payment note, and nothing that says “paid”", async (state, label, allowed) => {
    mockOrder.mockResolvedValue(mine({
      fulfilment_status: state, allowed_transitions: [...allowed],
      fulfilment_method: state === "dispatched" || state === "delivered" ? "delivery" : "collection",
      cancellation: state === "cancelled" ? { reason: "changed my mind", by_role: "customer", by_user_uuid: null, at: "2026-12-07T09:05:00Z" } : null,
      history: [PLACED_BY_ME, ...(state === "placed" ? [] : [{ ...ACCEPTED_BY_SHOP, event: state, to_status: state, note: null }])],
    }));
    renderOrder();
    const status = await screen.findByTestId("order-status");
    expect(status).toHaveAttribute("data-status", state);
    expect(status).toHaveTextContent(`Fulfilment: ${label}`);
    const note = screen.getByTestId("order-payment-note");
    expect(note).toHaveAttribute("data-financial-state", "none");
    expect(note).toHaveTextContent("No payment has been taken or recorded for this order on Weespas.");
    expect(note).toHaveTextContent("it says nothing about money");
    noPaidClaim();
  });

  it("another person’s order (404 order-not-found): the refusal is the page", async () => {
    mockOrder.mockRejectedValue(opsRefusal(404, "order-not-found"));
    renderOrder("order-of-someone-else");
    const alert = await screen.findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "order-not-found");
    expect(alert).toHaveTextContent("This order cannot be shown. That order does not exist here.");
    expect(mockOrder).toHaveBeenCalledWith(SESSION, "order-of-someone-else");
    expect(screen.queryByTestId("my-order")).not.toBeInTheDocument();
    expect(screen.queryByTestId("order-view")).not.toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    expect(calledFunctions()).toEqual(["getMyShopOrder"]);
  });
});

describe("MyShopOrdersPage — cancelling", () => {
  const open = () => fireEvent.click(screen.getByTestId("my-order-cancel-open"));
  const reason = () => screen.getByLabelText(/^Reason/);

  it("offered while the service lists “cancelled” among the allowed transitions", async () => {
    renderOrder();
    await screen.findByTestId("my-order");
    expect(screen.getByTestId("my-order-cancel-open")).toHaveTextContent("Cancel this order…");
    expect(screen.queryByTestId("my-order-no-cancel")).not.toBeInTheDocument();
    expect(screen.queryByTestId("my-order-cancel-form")).not.toBeInTheDocument();
  });

  it.each(["accepted", "prepared", "ready"])("an open order (%s) the service no longer lets the customer cancel: said, and not offered", async (state) => {
    mockOrder.mockResolvedValue(mine({ fulfilment_status: state, allowed_transitions: [] }));
    renderOrder();
    await screen.findByTestId("my-order");
    expect(screen.getByTestId("my-order-no-cancel")).toHaveTextContent("The service no longer lets you cancel this order yourself. Ask the shop about it.");
    expect(screen.queryByTestId("my-order-cancel-open")).not.toBeInTheDocument();
    expect(screen.queryByTestId("my-order-cancel-form")).not.toBeInTheDocument();
  });

  it("it is the service’s list that decides, not the state: a placed order without “cancelled” is not cancellable here", async () => {
    mockOrder.mockResolvedValue(mine({ fulfilment_status: "placed", allowed_transitions: [] }));
    renderOrder();
    await screen.findByTestId("my-order");
    expect(screen.queryByTestId("my-order-cancel-open")).not.toBeInTheDocument();
    expect(screen.getByTestId("my-order-no-cancel")).toBeInTheDocument();
  });

  it.each(["collected", "delivered", "cancelled"])("a finished order (%s): no cancel, no “ask the shop”, no note form", async (state) => {
    mockOrder.mockResolvedValue(mine({ fulfilment_status: state, allowed_transitions: [] }));
    renderOrder();
    await screen.findByTestId("my-order");
    expect(screen.queryByTestId("my-order-cancel-open")).not.toBeInTheDocument();
    expect(screen.queryByTestId("my-order-no-cancel")).not.toBeInTheDocument();
    expect(screen.queryByTestId("my-order-note-form")).not.toBeInTheDocument();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("a reason is required: fewer than 3 characters after trimming cannot be sent", async () => {
    renderOrder();
    await screen.findByTestId("my-order");
    open();
    const confirm = screen.getByTestId("my-order-cancel-confirm");
    expect(confirm).toBeDisabled();
    expect(reason()).toBeRequired();
    for (const value of ["ab", "   ", "  ab   ", " a "]) {
      fireEvent.change(reason(), { target: { value } });
      expect(confirm).toBeDisabled();
    }
    fireEvent.change(reason(), { target: { value: " abc " } });
    expect(confirm).toBeEnabled();
    expect(mockCancel).not.toHaveBeenCalled();
  });

  it("“Keep the order” closes the form without asking anything", async () => {
    renderOrder();
    await screen.findByTestId("my-order");
    open();
    fireEvent.change(reason(), { target: { value: "changed my mind" } });
    fireEvent.click(screen.getByRole("button", { name: "Keep the order" }));
    expect(screen.queryByTestId("my-order-cancel-form")).not.toBeInTheDocument();
    expect(screen.getByTestId("my-order-cancel-open")).toBeInTheDocument();
    expect(mockCancel).not.toHaveBeenCalled();
  });

  it("cancelling sends the trimmed reason; the order is read again and shows the reason and who cancelled", async () => {
    const cancelled = mine({
      fulfilment_status: "cancelled", allowed_transitions: [],
      cancellation: { reason: "changed my mind", by_role: "customer", by_user_uuid: null, at: "2026-12-07T09:05:00Z" },
      history: [PLACED_BY_ME, { seq: 1, event: "cancelled", from_status: "placed", to_status: "cancelled", actor_role: "customer",
        actor_user_uuid: null, note: "changed my mind", at: "2026-12-07T09:05:00Z" }],
    });
    mockOrder.mockResolvedValueOnce(mine());
    mockOrder.mockResolvedValue(cancelled);
    mockCancel.mockResolvedValue(cancelled);
    renderOrder();
    await screen.findByTestId("my-order");
    open();
    fireEvent.change(reason(), { target: { value: "   changed my mind  " } });
    fireEvent.click(screen.getByTestId("my-order-cancel-confirm"));
    await waitFor(() => expect(mockCancel).toHaveBeenCalledTimes(1));
    expect(mockCancel).toHaveBeenCalledWith(SESSION, ORDER, "changed my mind");
    expect(mockCancel.mock.calls[0]).toHaveLength(3);

    const cancellation = await screen.findByTestId("order-cancellation");
    expect(cancellation).toHaveTextContent("Cancelled by Customer");
    expect(screen.getByTestId("order-cancel-reason")).toHaveTextContent(/^changed my mind$/);
    expect(screen.getByTestId("order-status")).toHaveAttribute("data-status", "cancelled");
    expect(toast.success).toHaveBeenCalledWith("Order cancelled.");
    expect(mockOrder.mock.calls.length).toBeGreaterThanOrEqual(2);
    // Finished: nothing more is offered.
    await waitFor(() => expect(screen.queryByTestId("my-order-cancel-form")).not.toBeInTheDocument());
    expect(screen.queryByTestId("my-order-cancel-open")).not.toBeInTheDocument();
    expect(screen.queryByTestId("my-order-note-form")).not.toBeInTheDocument();
    noPaidClaim();
  });

  it("an order cancelled by the shop: the reason, and “The shop” — nobody is named", async () => {
    mockOrder.mockResolvedValue(mine({
      fulfilment_status: "cancelled", allowed_transitions: [],
      cancellation: { reason: "closed for a funeral", by_role: "shop", by_user_uuid: null, at: "2026-12-07T09:20:00Z" },
    }));
    renderOrder();
    const cancellation = await screen.findByTestId("order-cancellation");
    expect(cancellation).toHaveTextContent("Cancelled by The shop");
    expect(screen.getByTestId("order-cancel-reason")).toHaveTextContent(/^closed for a funeral$/);
    expect(cancellation.querySelector("code")).toBeNull();
  });

  it("an order the customer cancelled, carrying their own id: shown as the customer", async () => {
    mockOrder.mockResolvedValue(mine({
      fulfilment_status: "cancelled", allowed_transitions: [],
      cancellation: { reason: "ordered twice", by_role: "customer", by_user_uuid: CUSTOMER, at: "2026-12-07T09:05:00Z" },
    }));
    renderOrder();
    const cancellation = await screen.findByTestId("order-cancellation");
    expect(cancellation).toHaveTextContent("Cancelled by Customer");
    expect(cancellation).toHaveTextContent("Reason: ordered twice");
  });

  it("409 invalid-transition (the shop accepted it meanwhile): refused in place, the order re-read, cancel no longer offered", async () => {
    mockOrder.mockResolvedValueOnce(mine());
    mockOrder.mockResolvedValue(mine({ fulfilment_status: "accepted", allowed_transitions: [], history: [PLACED_BY_ME, ACCEPTED_BY_SHOP] }));
    mockCancel.mockRejectedValue(opsRefusal(409, "invalid-transition", { from: "accepted", to: "cancelled", allowed: [] }));
    renderOrder();
    await screen.findByTestId("my-order");
    open();
    fireEvent.change(reason(), { target: { value: "changed my mind" } });
    fireEvent.click(screen.getByTestId("my-order-cancel-confirm"));
    const alert = await screen.findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "invalid-transition");
    expect(alert).toHaveTextContent("Nothing was changed. The service refused that move (Accepted → Cancelled).");
    expect(within(screen.getByTestId("my-order")).getByTestId("ops-refusal")).toBe(alert);
    expect(toast.success).not.toHaveBeenCalled();
    expect(screen.queryByTestId("order-cancellation")).not.toBeInTheDocument();
    // The server's state now: accepted, and the customer can no longer cancel.
    await waitFor(() => expect(screen.getByTestId("order-status")).toHaveAttribute("data-status", "accepted"));
    expect(screen.queryByTestId("my-order-cancel-form")).not.toBeInTheDocument();
    expect(screen.queryByTestId("my-order-cancel-open")).not.toBeInTheDocument();
    expect(screen.getByTestId("my-order-no-cancel")).toBeInTheDocument();
  });

  it("409 order-changed on cancel: refused in place, and the order is read again", async () => {
    mockCancel.mockRejectedValue(opsRefusal(409, "order-changed"));
    renderOrder();
    await screen.findByTestId("my-order");
    open();
    fireEvent.change(reason(), { target: { value: "changed my mind" } });
    fireEvent.click(screen.getByTestId("my-order-cancel-confirm"));
    const alert = await screen.findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "order-changed");
    expect(alert).toHaveTextContent("Nothing was changed. This order was changed by someone else a moment ago. It has been reloaded — check it and try again.");
    await waitFor(() => expect(mockOrder.mock.calls.length).toBeGreaterThanOrEqual(2));
    expect(screen.getByTestId("order-status")).toHaveAttribute("data-status", "placed");
    expect(screen.queryByTestId("order-cancellation")).not.toBeInTheDocument();
    // The reason typed is kept for the second try.
    expect(reason()).toHaveValue("changed my mind");
  });
});

describe("MyShopOrdersPage — a note for the shop", () => {
  const noteBox = () => screen.getByLabelText("Add a note for the shop");
  const NOTE_EVENT = { seq: 1, event: "note", from_status: "placed", to_status: "placed", actor_role: "customer",
    actor_user_uuid: null, note: "please ring the bell", at: "2026-12-07T09:03:00Z" };

  it("an empty note cannot be sent", async () => {
    renderOrder();
    await screen.findByTestId("my-order");
    expect(screen.getByTestId("my-order-note-add")).toBeDisabled();
    fireEvent.change(noteBox(), { target: { value: "    " } });
    expect(screen.getByTestId("my-order-note-add")).toBeDisabled();
  });

  it("a note is sent trimmed, and appears in the history the service returns", async () => {
    const noted = mine({ history: [PLACED_BY_ME, NOTE_EVENT] });
    mockOrder.mockResolvedValueOnce(mine({ history: [PLACED_BY_ME] }));
    mockOrder.mockResolvedValue(noted);
    mockNote.mockResolvedValue(noted);
    renderOrder();
    await screen.findByTestId("my-order");
    fireEvent.change(noteBox(), { target: { value: "  please ring the bell " } });
    fireEvent.click(screen.getByTestId("my-order-note-add"));
    await waitFor(() => expect(mockNote).toHaveBeenCalledTimes(1));
    expect(mockNote).toHaveBeenCalledWith(SESSION, ORDER, "please ring the bell");
    expect(mockNote.mock.calls[0]).toHaveLength(3);
    await waitFor(() => expect(screen.getAllByTestId("order-event")).toHaveLength(2));
    const event = screen.getAllByTestId("order-event")[1];
    expect(event).toHaveAttribute("data-event", "note");
    expect(within(event).getAllByRole("cell")[1]).toHaveTextContent("Note");
    expect(event).toHaveTextContent("please ring the bell");
    expect(toast.success).toHaveBeenCalledWith("Note added.");
    await waitFor(() => expect(noteBox()).toHaveValue(""));
    expect(mockCancel).not.toHaveBeenCalled();
  });

  it("a note can still be added to an open order the customer can no longer cancel", async () => {
    mockOrder.mockResolvedValue(mine({ fulfilment_status: "ready", allowed_transitions: [] }));
    renderOrder();
    await screen.findByTestId("my-order");
    expect(screen.getByTestId("my-order-note-form")).toBeInTheDocument();
    expect(screen.getByTestId("my-order-no-cancel")).toBeInTheDocument();
  });

  it("409 order-closed (the order finished meanwhile): refused in place, the order re-read, the note form gone", async () => {
    mockOrder.mockResolvedValueOnce(mine({ fulfilment_status: "ready", allowed_transitions: [] }));
    mockOrder.mockResolvedValue(mine({ fulfilment_status: "collected", allowed_transitions: [] }));
    mockNote.mockRejectedValue(opsRefusal(409, "order-closed"));
    renderOrder();
    await screen.findByTestId("my-order");
    fireEvent.change(noteBox(), { target: { value: "running late" } });
    fireEvent.click(screen.getByTestId("my-order-note-add"));
    const alert = await screen.findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "order-closed");
    expect(alert).toHaveTextContent("Nothing was changed. This order is finished: nothing more can be added to it.");
    expect(toast.success).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.getByTestId("order-status")).toHaveAttribute("data-status", "collected"));
    expect(screen.queryByTestId("my-order-note-form")).not.toBeInTheDocument();
    noPaidClaim();
  });

  it("409 order-changed on a note: refused in place, the text kept", async () => {
    mockNote.mockRejectedValue(opsRefusal(409, "order-changed"));
    renderOrder();
    await screen.findByTestId("my-order");
    fireEvent.change(noteBox(), { target: { value: "running late" } });
    fireEvent.click(screen.getByTestId("my-order-note-add"));
    const alert = await screen.findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "order-changed");
    expect(alert).toHaveTextContent("Nothing was changed.");
    expect(noteBox()).toHaveValue("running late");
  });

  it("the service could not be reached: said as that, nothing pretended", async () => {
    mockNote.mockRejectedValue(new Error("Failed to fetch"));
    renderOrder();
    await screen.findByTestId("my-order");
    fireEvent.change(noteBox(), { target: { value: "running late" } });
    fireEvent.click(screen.getByTestId("my-order-note-add"));
    const alert = await screen.findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "");
    expect(alert).toHaveTextContent("Nothing was changed. Couldn’t reach the service. Check your connection and try again.");
    expect(toast.success).not.toHaveBeenCalled();
  });
});
