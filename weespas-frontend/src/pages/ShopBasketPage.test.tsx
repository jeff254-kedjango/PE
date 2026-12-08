// ShopBasketPage (/trade/shops/:shopId): the customer's side of one shop. Public shapes only — the page reads
// the public hours, the public items and the caller's own basket, never a member route. Every price and total
// shown is the server's; the page sends an item and a quantity, and an Idempotency-Key with the checkout.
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
import type { BasketOut, PublicItem, PublicVariant } from "../api/shopOperations";
import { useAuth } from "../context/AuthContext";
import { useCommerceSession } from "../hooks/useCommerceSession";
import { SHOP_OPS_MEMBER_FUNCTIONS, SHOP_OPS_NETWORK_FUNCTIONS } from "../test-utils/shopOpsMock";
import { SESSION, SHOP, renderTeam } from "../test-utils/governanceHarness";
import { ITEM, basket, basketLine, openingStatus, opsRefusal, page, publicHours, publicItem, shopOrder } from "../test-utils/shopOpsHarness";
import ShopBasketPage from "./ShopBasketPage";

const mockHours = vi.mocked(ops.getPublicHours);
const mockItems = vi.mocked(ops.listPublicItems);
const mockBasket = vi.mocked(ops.getBasket);
const mockSet = vi.mocked(ops.setBasketItem);
const mockAbandon = vi.mocked(ops.abandonBasket);
const mockCheckout = vi.mocked(ops.checkoutBasket);

const KANGA = "item-2";
const BOTH = { collection_offered: true, delivery_offered: true, preparation_minutes: 20 };
const PUBLIC_READS = ["getPublicHours", "listPublicItems", "getBasket"];

function publicVariant(over: Partial<PublicVariant> = {}): PublicVariant {
  return { id: "var-1", name: "Red", attributes: { colour: "Red" }, price_cents: 90000, effective_price_cents: 81000,
    offer: { kind: "offer", name: "Red week", percent_off: null, amount_off_cents: 9000, ends_at: null }, in_stock: true, ...over };
}

/** An item sold in three variants: Red (reduced), Blue (not available), Green. */
function kanga(over: Partial<PublicItem> = {}): PublicItem {
  return publicItem({
    id: KANGA, title: "Kanga", description: null, price_cents: 90000, effective_price_cents: 90000, offer: null, has_variants: true,
    variants: [
      publicVariant(),
      publicVariant({ id: "var-2", name: "Blue", attributes: { colour: "Blue" }, price_cents: 95000, effective_price_cents: 95000, offer: null, in_stock: false }),
      publicVariant({ id: "var-3", name: "Green", attributes: { colour: "Green" }, price_cents: 100050, effective_price_cents: 100050, offer: null }),
    ],
    ...over,
  });
}

const itemsPage = (items: PublicItem[], nextCursor: string | null = null) => ({ shop_id: SHOP, ...page("items", items, nextCursor) });

function renderPage(shopId = SHOP) {
  return renderTeam(
    <Routes>
      <Route path="/trade/shops/:shopId" element={<ShopBasketPage />} />
      <Route path="/trade/orders/:orderId" element={<div data-testid="order-page" />} />
    </Routes>,
    `/trade/shops/${shopId}`,
  );
}

const card = (itemId: string) => {
  const found = screen.getAllByTestId("shop-item").find((c) => c.getAttribute("data-item-id") === itemId);
  if (!found) throw new Error(`no item card ${itemId}`);
  return found;
};
const addButton = (itemId: string) => within(card(itemId)).getByTestId("item-add");
const line = (lineId: string) => {
  const found = screen.getAllByTestId("basket-line").find((r) => r.getAttribute("data-line-id") === lineId);
  if (!found) throw new Error(`no basket line ${lineId}`);
  return found;
};
const pageText = () => document.body.textContent ?? "";
const noPaidClaim = () => expect(pageText()).not.toMatch(/\bpaid\b/i);
const noMemberCall = () => {
  for (const name of SHOP_OPS_MEMBER_FUNCTIONS) expect(vi.mocked(ops[name]), name).not.toHaveBeenCalled();
};
const noOpsCall = () => {
  for (const name of SHOP_OPS_NETWORK_FUNCTIONS) expect(vi.mocked(ops[name]), name).not.toHaveBeenCalled();
};
const checkoutKey = (call: number) => mockCheckout.mock.calls[call][3];

/** Click "Place the order" and wait until the service's answer to that attempt has been handled. */
async function placeOrder(attempt: number) {
  await waitFor(() => expect(screen.getByTestId("basket-checkout")).toBeEnabled());
  fireEvent.click(screen.getByTestId("basket-checkout"));
  await waitFor(() => expect(mockCheckout).toHaveBeenCalledTimes(attempt));
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(useAuth).mockReturnValue({ isAuthenticated: true, token: "t", user: { id: "u-1" } } as ReturnType<typeof useAuth>);
  vi.mocked(useCommerceSession).mockReturnValue({ session: SESSION, isLoading: false, error: null });
  mockHours.mockResolvedValue(publicHours());
  mockItems.mockResolvedValue(itemsPage([publicItem()]));
  mockBasket.mockResolvedValue(basket([]));
});

describe("ShopBasketPage — reaching the shop", () => {
  it("signed out: the sign-in gate and no request to Commerce", () => {
    vi.mocked(useAuth).mockReturnValue({ isAuthenticated: false, token: null, user: null } as ReturnType<typeof useAuth>);
    vi.mocked(useCommerceSession).mockReturnValue({ session: null, isLoading: false, error: null });
    renderPage();
    expect(screen.getByText("Sign in to see this shop’s items and order from it.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Sign in" })).toHaveAttribute("href", "/login?next=trade");
    expect(screen.queryByTestId("shop-items")).not.toBeInTheDocument();
    noOpsCall();
  });

  it("while the commerce session is being set up: nothing is asked", () => {
    vi.mocked(useCommerceSession).mockReturnValue({ session: null, isLoading: true, error: null });
    renderPage();
    expect(screen.getByRole("status")).toHaveTextContent("Connecting…");
    noOpsCall();
  });

  it("an unknown shop (404 not-found): the refusal is the page — neither the items nor a basket are asked for", async () => {
    mockHours.mockRejectedValue(opsRefusal(404, "not-found"));
    renderPage("no-such-shop");
    const alert = await screen.findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "not-found");
    expect(alert).toHaveTextContent("This shop cannot be shown.");
    expect(alert).toHaveTextContent("Nothing to show here.");
    expect(mockHours).toHaveBeenCalledWith(SESSION, "no-such-shop");
    expect(screen.queryByTestId("shop-hours")).not.toBeInTheDocument();
    expect(screen.queryByTestId("shop-items")).not.toBeInTheDocument();
    expect(screen.queryByTestId("basket")).not.toBeInTheDocument();
    expect(mockItems).not.toHaveBeenCalled();
    expect(mockBasket).not.toHaveBeenCalled();
  });

  it("loading: the shop first — items and basket are not asked for until the shop is known", () => {
    mockHours.mockReturnValue(new Promise(() => undefined));
    renderPage();
    expect(screen.getByRole("status")).toHaveTextContent("Loading the shop…");
    expect(screen.queryByTestId("shop-items")).not.toBeInTheDocument();
    expect(mockItems).not.toHaveBeenCalled();
    expect(mockBasket).not.toHaveBeenCalled();
  });

  it("loading: then the items and the basket, each with its own state", async () => {
    mockItems.mockReturnValue(new Promise(() => undefined));
    mockBasket.mockReturnValue(new Promise(() => undefined));
    renderPage();
    expect(await screen.findByTestId("open-status")).toBeInTheDocument();
    expect(within(screen.getByTestId("shop-items")).getByRole("status")).toHaveTextContent("Loading the items…");
    expect(within(screen.getByTestId("basket")).getByRole("status")).toHaveTextContent("Loading your basket…");
    expect(screen.queryByTestId("shop-item")).not.toBeInTheDocument();
    expect(screen.queryByTestId("basket-empty")).not.toBeInTheDocument();
    expect(screen.queryByTestId("checkout-form")).not.toBeInTheDocument();
  });

  it("asks exactly the public hours, the public items and the caller’s own basket of THIS shop", async () => {
    renderPage();
    await screen.findByTestId("shop-item");
    await screen.findByTestId("basket-empty");
    expect(mockHours).toHaveBeenCalledWith(SESSION, SHOP);
    expect(mockItems).toHaveBeenCalledWith(SESSION, SHOP, { category: undefined, limit: 50, cursor: undefined });
    expect(mockBasket).toHaveBeenCalledWith(SESSION, SHOP);
    expect(screen.getByTestId("nav-my-orders")).toHaveAttribute("href", "/trade/orders");
  });

  it("the items could not be loaded: the refusal in place, the basket still shown", async () => {
    mockItems.mockRejectedValue(opsRefusal(503, "unavailable"));
    renderPage();
    const alert = await within(await screen.findByTestId("shop-items")).findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "unavailable");
    expect(alert).toHaveTextContent("Couldn’t load the items.");
    expect(await screen.findByTestId("basket-empty")).toBeInTheDocument();
  });
});

describe("ShopBasketPage — opening hours", () => {
  it.each([
    ["open", openingStatus(), "Open now", "closes 2026-12-07 18:00 (Africa/Nairobi)"],
    ["closed", openingStatus({ state: "closed", open_now: false, next_change_at: "2026-12-08T05:00:00Z", next_change_local: "2026-12-08T08:00:00+03:00" }),
      "Closed now", "opens 2026-12-08 08:00 (Africa/Nairobi)"],
  ] as const)("the backend says %s: that is what the page says, with the shop’s own clock", async (state, status, label, next) => {
    mockHours.mockResolvedValue(publicHours({ status }));
    renderPage();
    const shown = await screen.findByTestId("open-status");
    expect(shown).toHaveAttribute("data-state", state);
    expect(shown).toHaveTextContent(label);
    expect(screen.getByTestId("open-status-next")).toHaveTextContent(next);
  });

  it("the backend says unknown: “Opening hours not set” — not “closed”", async () => {
    mockHours.mockResolvedValue(publicHours({ weekly: [], status: openingStatus({ state: "unknown", open_now: null, next_change_at: null, next_change_local: null }) }));
    renderPage();
    const shown = await screen.findByTestId("open-status");
    expect(shown).toHaveAttribute("data-state", "unknown");
    expect(shown).toHaveTextContent("Opening hours not set");
    expect(shown).not.toHaveTextContent(/closed/i);
    expect(screen.queryByTestId("open-status-next")).not.toBeInTheDocument();
    expect(screen.queryByTestId("shop-weekly")).not.toBeInTheDocument();
  });

  it("the week and the ways of receiving an order, as returned", async () => {
    mockHours.mockResolvedValue(publicHours({
      weekly: [{ weekday: 0, opens: "08:00", closes: "18:00", overnight: false }, { weekday: 4, opens: "20:00", closes: "02:00", overnight: true }],
      fulfilment: BOTH,
    }));
    mockBasket.mockResolvedValue(basket([], { fulfilment: BOTH }));
    renderPage();
    expect(await screen.findByTestId("shop-weekly")).toHaveTextContent("Monday 08:00–18:00 · Friday 20:00–02:00 (next day)");
    expect(screen.getByTestId("shop-fulfilment")).toHaveTextContent("Offers: collection and delivery. Usual preparation time: 20 minutes.");
  });
});

describe("ShopBasketPage — the items", () => {
  it("an empty shop says so", async () => {
    mockItems.mockResolvedValue(itemsPage([]));
    renderPage();
    expect(await screen.findByTestId("shop-items-empty")).toHaveTextContent("This shop has nothing on offer right now.");
    expect(screen.queryByTestId("shop-item")).not.toBeInTheDocument();
  });

  it("nothing can be added until the server’s basket is known (the quantity sent builds on its line)", async () => {
    mockBasket.mockReturnValue(new Promise(() => undefined));
    mockItems.mockResolvedValue(itemsPage([publicItem()]));
    renderPage();
    await waitFor(() => expect(addButton(ITEM)).toBeDisabled());
    fireEvent.click(addButton(ITEM));
    expect(mockSet).not.toHaveBeenCalled();
  });

  it("an item without variants: the server’s effective price, the list price struck, the offer’s terms as returned", async () => {
    renderPage();
    const item = await screen.findByTestId("shop-item");
    expect(item).toHaveAttribute("data-item-id", ITEM);
    expect(within(item).getByRole("heading", { name: "T-shirt" })).toBeInTheDocument();
    expect(item).toHaveTextContent("Cotton");
    const price = within(item).getByTestId("item-price");
    expect(price.querySelector("strong")).toHaveTextContent(/^KES 1,080$/);
    expect(price.querySelector("s")).toHaveTextContent(/^KES 1,200$/);
    expect(within(item).getByTestId("item-offer")).toHaveTextContent(/^December 10% \(10% off\)$/);
    expect(within(item).queryByTestId("item-variant")).not.toBeInTheDocument();
    expect(within(item).getByTestId("item-add")).toBeEnabled();
  });

  it("an item at its list price: one price, nothing struck, no offer badge", async () => {
    mockItems.mockResolvedValue(itemsPage([publicItem({ effective_price_cents: 120000, offer: null })]));
    renderPage();
    const price = within(await screen.findByTestId("shop-item")).getByTestId("item-price");
    expect(price).toHaveTextContent(/^KES 1,200$/);
    expect(price.querySelector("s")).toBeNull();
    expect(screen.queryByTestId("item-offer")).not.toBeInTheDocument();
  });

  it("the effective price is shown as returned even when it is not what the offer’s terms would give", async () => {
    // 10% off 1,200 would be 1,080; the server said 1,111.11 — the page shows the server's figure.
    mockItems.mockResolvedValue(itemsPage([publicItem({ effective_price_cents: 111111 })]));
    renderPage();
    const price = within(await screen.findByTestId("shop-item")).getByTestId("item-price");
    expect(price.querySelector("strong")).toHaveTextContent(/^KES 1,111\.11$/);
    expect(pageText()).not.toContain("1,080");
  });

  it("an item that is not available: said, and not addable", async () => {
    mockItems.mockResolvedValue(itemsPage([publicItem({ in_stock: false })]));
    renderPage();
    const item = await screen.findByTestId("shop-item");
    expect(within(item).getByTestId("item-unavailable")).toHaveTextContent("Not available right now.");
    expect(within(item).getByTestId("item-add")).toBeDisabled();
  });

  it("an item with variants: nothing can be added until a variant is chosen; each variant shows its own price; an unavailable one cannot be chosen", async () => {
    mockItems.mockResolvedValue(itemsPage([kanga()]));
    renderPage();
    const item = await screen.findByTestId("shop-item");
    expect(item).toHaveTextContent("Choose a variant to see its price.");
    expect(within(item).queryByTestId("item-price")).not.toBeInTheDocument();
    expect(within(item).getByTestId("item-add")).toBeDisabled();

    const select = within(item).getByLabelText("Variant of Kanga");
    const options = within(select).getAllByRole("option") as HTMLOptionElement[];
    expect(options.map((o) => o.textContent)).toEqual([
      "Choose…", "Red — KES 810", "Blue — KES 950 (unavailable)", "Green — KES 1,000.50",
    ]);
    expect(options.map((o) => o.disabled)).toEqual([false, false, true, false]);

    fireEvent.change(select, { target: { value: "var-1" } });
    const price = within(item).getByTestId("item-price");
    expect(price.querySelector("strong")).toHaveTextContent(/^KES 810$/);
    expect(price.querySelector("s")).toHaveTextContent(/^KES 900$/);
    expect(within(item).getByTestId("item-offer")).toHaveTextContent("Red week (KES 90 off)");
    expect(within(item).getByTestId("item-add")).toBeEnabled();

    fireEvent.change(select, { target: { value: "var-3" } });
    expect(within(item).getByTestId("item-price")).toHaveTextContent(/^KES 1,000\.50$/);
    expect(within(item).queryByTestId("item-offer")).not.toBeInTheDocument();

    fireEvent.change(select, { target: { value: "" } });
    expect(within(item).getByTestId("item-add")).toBeDisabled();
    expect(mockSet).not.toHaveBeenCalled();
  });

  it("a variant is added by its id — and the variant’s quantity already in the basket is the one counted", async () => {
    mockItems.mockResolvedValue(itemsPage([kanga()]));
    mockBasket.mockResolvedValue(basket([basketLine({ line_id: "line-9", listing_id: KANGA, variant_id: "var-1", title: "Kanga", variant_name: "Red", quantity: 2 })]));
    mockSet.mockResolvedValue(basket([]));
    renderPage();
    const item = await screen.findByTestId("shop-item");
    await screen.findByTestId("basket-lines");
    const select = within(item).getByLabelText("Variant of Kanga");

    // Green is not in the basket yet: 0 + 1.
    fireEvent.change(select, { target: { value: "var-3" } });
    expect(within(item).queryByTestId("item-in-basket")).not.toBeInTheDocument();
    fireEvent.click(within(item).getByTestId("item-add"));
    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    expect(mockSet).toHaveBeenLastCalledWith(SESSION, SHOP, { listing_id: KANGA, variant_id: "var-3", quantity: 1 });

    // Red has 2 there: 2 + 4.
    await waitFor(() => expect(within(item).getByTestId("item-add")).toBeEnabled());
    fireEvent.change(select, { target: { value: "var-1" } });
    expect(within(item).getByTestId("item-in-basket")).toHaveTextContent("2 in your basket");
    fireEvent.change(within(item).getByLabelText("Quantity"), { target: { value: "4" } });
    fireEvent.click(within(item).getByTestId("item-add"));
    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(2));
    expect(mockSet).toHaveBeenLastCalledWith(SESSION, SHOP, { listing_id: KANGA, variant_id: "var-1", quantity: 6 });
  });

  it("a bargain-priced item is not sold from the basket: no quantity, no button", async () => {
    mockItems.mockResolvedValue(itemsPage([publicItem({ pricing_mode: "bargain", effective_price_cents: 120000, offer: null })]));
    renderPage();
    const item = await screen.findByTestId("shop-item");
    expect(item).toHaveTextContent("This item is sold by bargaining with the shop, not from the basket.");
    expect(within(item).queryByTestId("item-add")).not.toBeInTheDocument();
    expect(within(item).queryByLabelText("Quantity")).not.toBeInTheDocument();
    expect(within(item).queryByRole("button")).not.toBeInTheDocument();
  });

  it("older items are asked for with the server’s cursor", async () => {
    mockItems.mockResolvedValueOnce(itemsPage([publicItem()], "cursor-2"));
    mockItems.mockResolvedValueOnce(itemsPage([kanga()]));
    renderPage();
    fireEvent.click(await screen.findByTestId("ops-load-more"));
    await waitFor(() => expect(screen.getAllByTestId("shop-item")).toHaveLength(2));
    expect(mockItems).toHaveBeenLastCalledWith(SESSION, SHOP, { category: undefined, limit: 50, cursor: "cursor-2" });
    expect(screen.queryByTestId("ops-load-more")).not.toBeInTheDocument();
  });
});

describe("ShopBasketPage — adding to the basket", () => {
  it("“Add to basket” sends the item and a quantity — nothing else, no price and no total", async () => {
    mockSet.mockResolvedValue(basket([basketLine({ quantity: 1, line_total_cents: 108000 })]));
    renderPage();
    await screen.findByTestId("basket-empty");
    fireEvent.click(addButton(ITEM));
    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    expect(mockSet).toHaveBeenCalledWith(SESSION, SHOP, { listing_id: ITEM, variant_id: null, quantity: 1 });
    const [, , body] = mockSet.mock.calls[0];
    expect(Object.keys(body).sort()).toEqual(["listing_id", "quantity", "variant_id"]);
    expect(mockSet.mock.calls[0]).toHaveLength(3);
  });

  it("the quantity sent is what the server’s basket line already has plus the number entered", async () => {
    mockBasket.mockResolvedValueOnce(basket([basketLine({ quantity: 2 })]));
    mockBasket.mockResolvedValue(basket([basketLine({ quantity: 5, line_total_cents: 540000 })]));
    mockSet.mockResolvedValue(basket([basketLine({ quantity: 5, line_total_cents: 540000 })]));
    renderPage();
    expect(await screen.findByTestId("item-in-basket")).toHaveTextContent("2 in your basket");
    fireEvent.change(within(card(ITEM)).getByLabelText("Quantity"), { target: { value: "3" } });
    fireEvent.click(addButton(ITEM));
    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    expect(mockSet).toHaveBeenCalledWith(SESSION, SHOP, { listing_id: ITEM, variant_id: null, quantity: 5 });
    expect(Object.keys(mockSet.mock.calls[0][2]).sort()).toEqual(["listing_id", "quantity", "variant_id"]);
    // The basket is read again from the server, and that answer is what the page then shows.
    await waitFor(() => expect(screen.getByTestId("item-in-basket")).toHaveTextContent("5 in your basket"));
    expect(mockBasket.mock.calls.length).toBeGreaterThanOrEqual(2);
    expect(within(line("line-1")).getByTestId("basket-line-total")).toHaveTextContent("KES 5,400");
  });

  it.each(["0", "", "-2", "abc"])("a quantity of “%s” cannot be added", async (value) => {
    renderPage();
    await screen.findByTestId("basket-empty");
    fireEvent.change(within(card(ITEM)).getByLabelText("Quantity"), { target: { value } });
    expect(addButton(ITEM)).toBeDisabled();
  });

  it("403 own-shop on add: the refusal in place, nothing pretended", async () => {
    mockSet.mockRejectedValue(opsRefusal(403, "own-shop"));
    renderPage();
    await screen.findByTestId("basket-empty");
    fireEvent.click(addButton(ITEM));
    const alert = await within(screen.getByTestId("shop-items")).findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "own-shop");
    expect(alert).toHaveTextContent("The basket was not changed. You own this business, so you cannot order from its shops.");
    expect(screen.queryByTestId("item-in-basket")).not.toBeInTheDocument();
    expect(await screen.findByTestId("basket-empty")).toBeInTheDocument();
    expect(screen.queryByTestId("checkout-form")).not.toBeInTheDocument();
  });

  it("409 variant-required on add: the refusal in place", async () => {
    mockSet.mockRejectedValue(opsRefusal(409, "variant-required"));
    renderPage();
    await screen.findByTestId("basket-empty");
    fireEvent.click(addButton(ITEM));
    const alert = await within(screen.getByTestId("shop-items")).findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "variant-required");
    expect(alert).toHaveTextContent("The basket was not changed. This item has variants: choose the variant.");
  });
});

describe("ShopBasketPage — the basket", () => {
  const TWO_LINES = () => basket(
    [
      basketLine(),
      basketLine({ line_id: "line-2", listing_id: KANGA, variant_id: "var-3", title: "Kanga", variant_name: "Green", quantity: 1,
        list_price_cents: 100050, unit_price_cents: 100050, offer: null, line_total_cents: 100050, assisted: true }),
    ],
    // Deliberately NOT what the lines add up to: the page must show the answer's figures.
    { subtotal_cents: 999900, discount_cents: 12345, total_cents: 777750 },
  );

  it("an empty basket says so and offers no checkout", async () => {
    renderPage();
    expect(await screen.findByTestId("basket-empty")).toHaveTextContent("Your basket in this shop is empty.");
    expect(screen.queryByTestId("basket-lines")).not.toBeInTheDocument();
    expect(screen.queryByTestId("basket-clear")).not.toBeInTheDocument();
    expect(screen.queryByTestId("basket-checkout")).not.toBeInTheDocument();
  });

  it("lines and totals are rendered exactly as returned — nothing is recomputed from the lines", async () => {
    mockBasket.mockResolvedValue(TWO_LINES());
    renderPage();
    await screen.findByTestId("basket-lines");
    expect(screen.getAllByTestId("basket-line").map((r) => r.getAttribute("data-line-id"))).toEqual(["line-1", "line-2"]);

    const first = line("line-1");
    expect(within(first).getByRole("rowheader")).toHaveTextContent("T-shirt");
    expect(within(first).getByTestId("basket-line-offer")).toHaveTextContent("December 10% (10% off)");
    expect(within(first).getByLabelText("Quantity of T-shirt")).toHaveValue(2);
    const unit = within(first).getByTestId("item-price");
    expect(unit.querySelector("strong")).toHaveTextContent(/^KES 1,080$/);
    expect(unit.querySelector("s")).toHaveTextContent(/^KES 1,200$/);
    expect(within(first).getByTestId("basket-line-total")).toHaveTextContent(/^KES 2,160$/);

    const second = line("line-2");
    expect(within(second).getByRole("rowheader")).toHaveTextContent("Kanga — Green");
    expect(within(second).getByRole("rowheader")).toHaveTextContent("Set by the shop for you");
    expect(within(second).queryByTestId("basket-line-offer")).not.toBeInTheDocument();
    expect(within(second).getByLabelText("Quantity of Kanga — Green")).toHaveValue(1);
    expect(within(second).getByTestId("item-price").querySelector("s")).toBeNull();
    expect(within(second).getByTestId("basket-line-total")).toHaveTextContent(/^KES 1,000\.50$/);

    expect(screen.getByTestId("basket-subtotal")).toHaveTextContent(/^KES 9,999$/);
    expect(screen.getByTestId("basket-discount")).toHaveTextContent(/^−KES 123\.45$/);
    expect(screen.getByTestId("basket-total")).toHaveTextContent(/^KES 7,777\.50$/);
    // What a naive sum of the two lines would be appears nowhere.
    expect(pageText()).not.toContain("3,160.50");
    expect(pageText()).not.toContain("3,400.50");
  });

  it("no discount in the answer: a dash, not a zero amount", async () => {
    mockBasket.mockResolvedValue(basket([basketLine({ offer: null, unit_price_cents: 120000, line_total_cents: 240000 })], { discount_cents: 0, total_cents: 240000 }));
    renderPage();
    expect(await screen.findByTestId("basket-discount")).toHaveTextContent(/^—$/);
  });

  it("changing a line’s quantity sends that quantity for that item", async () => {
    mockBasket.mockResolvedValue(TWO_LINES());
    mockSet.mockResolvedValue(TWO_LINES());
    renderPage();
    await screen.findByTestId("basket-lines");
    const row = line("line-2");
    const update = within(row).getByTestId("basket-line-update");
    expect(update).toBeDisabled(); // unchanged
    fireEvent.change(within(row).getByLabelText("Quantity of Kanga — Green"), { target: { value: "0" } });
    expect(update).toBeDisabled(); // removing is the Remove button's job
    fireEvent.change(within(row).getByLabelText("Quantity of Kanga — Green"), { target: { value: "5" } });
    expect(update).toBeEnabled();
    fireEvent.click(update);
    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    expect(mockSet).toHaveBeenCalledWith(SESSION, SHOP, { listing_id: KANGA, variant_id: "var-3", quantity: 5 });
    expect(Object.keys(mockSet.mock.calls[0][2]).sort()).toEqual(["listing_id", "quantity", "variant_id"]);
  });

  it("removing a line sends quantity 0", async () => {
    mockBasket.mockResolvedValueOnce(basket([basketLine()]));
    mockBasket.mockResolvedValue(basket([]));
    mockSet.mockResolvedValue(basket([]));
    renderPage();
    await screen.findByTestId("basket-lines");
    fireEvent.click(within(line("line-1")).getByTestId("basket-line-remove"));
    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    expect(mockSet).toHaveBeenCalledWith(SESSION, SHOP, { listing_id: ITEM, variant_id: null, quantity: 0 });
    expect(await screen.findByTestId("basket-empty")).toBeInTheDocument();
  });

  it("“Empty the basket” abandons the basket of this shop", async () => {
    mockBasket.mockResolvedValueOnce(basket([basketLine()]));
    mockBasket.mockResolvedValue(basket([]));
    mockAbandon.mockResolvedValue(undefined);
    renderPage();
    fireEvent.click(await screen.findByTestId("basket-clear"));
    await waitFor(() => expect(mockAbandon).toHaveBeenCalledTimes(1));
    expect(mockAbandon).toHaveBeenCalledWith(SESSION, SHOP);
    expect(mockSet).not.toHaveBeenCalled();
    expect(await screen.findByTestId("basket-empty")).toBeInTheDocument();
  });

  it("the basket could not be emptied: said in place, the lines stay", async () => {
    mockBasket.mockResolvedValue(basket([basketLine()]));
    mockAbandon.mockRejectedValue(opsRefusal(503, "unavailable"));
    renderPage();
    fireEvent.click(await screen.findByTestId("basket-clear"));
    const alert = await within(screen.getByTestId("basket")).findByTestId("ops-refusal");
    expect(alert).toHaveTextContent("The basket was not emptied.");
    expect(screen.getByTestId("basket-lines")).toBeInTheDocument();
  });

  it.each([
    ["insufficient-stock", "Not enough in stock for this quantity — lower it to place the order."],
    ["unavailable", "No longer available — remove it to place the order."],
  ])("a line with problem “%s” says what stops the order — without a number in stock", async (problem, sentence) => {
    mockBasket.mockResolvedValue(basket([basketLine({ available: false, problem })]));
    renderPage();
    await screen.findByTestId("basket-lines");
    const row = line("line-1");
    expect(row).toHaveAttribute("data-problem", problem);
    expect(within(row).getByTestId("basket-line-problem")).toHaveTextContent(sentence);
    expect(within(row).getByTestId("basket-line-problem")).toHaveAttribute("role", "alert");
    expect(pageText()).not.toMatch(/\d+\s+(left|in stock|available)/i);
  });

  it("a line without a problem shows none", async () => {
    mockBasket.mockResolvedValue(basket([basketLine()]));
    renderPage();
    await screen.findByTestId("basket-lines");
    expect(line("line-1")).toHaveAttribute("data-problem", "");
    expect(screen.queryByTestId("basket-line-problem")).not.toBeInTheDocument();
  });
});

describe("ShopBasketPage — placing the order", () => {
  const ONE_LINE = (over: Partial<BasketOut> = {}) => basket([basketLine()], over);
  const placed = (id = "order-77", replayed = false) => ({ result: shopOrder({ id }, "customer"), replayed });

  it("one method offered: it is the only choice, preselected, and the order can be placed", async () => {
    mockBasket.mockResolvedValue(ONE_LINE());
    renderPage();
    const form = await screen.findByTestId("checkout-form");
    const radios = within(form).getAllByRole("radio");
    expect(radios).toHaveLength(1);
    expect(within(form).getByRole("radio", { name: "Collection" })).toBeChecked();
    expect(within(form).queryByRole("radio", { name: "Delivery" })).not.toBeInTheDocument();
    expect(screen.getByTestId("basket-checkout")).toBeEnabled();
    expect(screen.getByTestId("basket-checkout")).toHaveTextContent("Place the order");
  });

  it("only delivery offered: only delivery is listed, and that is what is sent", async () => {
    mockBasket.mockResolvedValue(ONE_LINE({ fulfilment: { collection_offered: false, delivery_offered: true, preparation_minutes: null } }));
    mockCheckout.mockResolvedValue(placed());
    renderPage();
    const form = await screen.findByTestId("checkout-form");
    expect(within(form).getAllByRole("radio")).toHaveLength(1);
    expect(within(form).getByRole("radio", { name: "Delivery" })).toBeChecked();
    await placeOrder(1);
    expect(mockCheckout.mock.calls[0][2]).toEqual({ fulfilment_method: "delivery" });
  });

  it("two methods offered: “Place the order” stays disabled until one is chosen", async () => {
    mockBasket.mockResolvedValue(ONE_LINE({ fulfilment: BOTH }));
    mockCheckout.mockResolvedValue(placed());
    renderPage();
    const form = await screen.findByTestId("checkout-form");
    expect(within(form).getAllByRole("radio").map((r) => (r as HTMLInputElement).value)).toEqual(["collection", "delivery"]);
    expect(within(form).getByRole("radio", { name: "Collection" })).not.toBeChecked();
    expect(within(form).getByRole("radio", { name: "Delivery" })).not.toBeChecked();
    expect(screen.getByTestId("basket-checkout")).toBeDisabled();
    fireEvent.submit(form);
    expect(mockCheckout).not.toHaveBeenCalled();

    fireEvent.click(within(form).getByRole("radio", { name: "Delivery" }));
    expect(within(form).getByRole("radio", { name: "Delivery" })).toBeChecked();
    await placeOrder(1);
    expect(mockCheckout.mock.calls[0][2]).toEqual({ fulfilment_method: "delivery" });
  });

  it("no method offered: said, and the order cannot be placed", async () => {
    mockBasket.mockResolvedValue(ONE_LINE({ fulfilment: { collection_offered: false, delivery_offered: false, preparation_minutes: null } }));
    renderPage();
    const form = await screen.findByTestId("checkout-form");
    expect(within(form).queryByRole("radio")).not.toBeInTheDocument();
    expect(form).toHaveTextContent("This shop states no way of receiving an order.");
    expect(screen.getByTestId("basket-checkout")).toBeDisabled();
  });

  it("checkout sends the method and an Idempotency-Key — no price, no total — then opens the order", async () => {
    mockBasket.mockResolvedValue(ONE_LINE());
    mockCheckout.mockResolvedValue(placed("order-77"));
    renderPage();
    await screen.findByTestId("checkout-form");
    await placeOrder(1);
    expect(mockCheckout).toHaveBeenCalledWith(SESSION, SHOP, { fulfilment_method: "collection" }, expect.any(String));
    expect(mockCheckout.mock.calls[0]).toHaveLength(4);
    expect(Object.keys(mockCheckout.mock.calls[0][2])).toEqual(["fulfilment_method"]);
    expect(checkoutKey(0).trim().length).toBeGreaterThanOrEqual(16);
    expect(await screen.findByTestId("order-page")).toBeInTheDocument();
    expect(screen.queryByTestId("checkout-form")).not.toBeInTheDocument();
    expect(toast.success).toHaveBeenCalledWith("Order placed. No payment was taken.");
  });

  it("a note to the shop is sent trimmed; a blank one is not sent", async () => {
    mockBasket.mockResolvedValue(ONE_LINE());
    mockCheckout.mockResolvedValue(placed());
    renderPage();
    await screen.findByTestId("checkout-form");
    fireEvent.change(screen.getByLabelText(/Note to the shop/), { target: { value: "   after 5 pm  " } });
    await placeOrder(1);
    expect(mockCheckout).toHaveBeenCalledWith(SESSION, SHOP, { fulfilment_method: "collection", customer_note: "after 5 pm" }, expect.any(String));
    expect(Object.keys(mockCheckout.mock.calls[0][2]).sort()).toEqual(["customer_note", "fulfilment_method"]);
  });

  it("a note of spaces only is left out of the request", async () => {
    mockBasket.mockResolvedValue(ONE_LINE());
    mockCheckout.mockResolvedValue(placed());
    renderPage();
    await screen.findByTestId("checkout-form");
    fireEvent.change(screen.getByLabelText(/Note to the shop/), { target: { value: "    " } });
    await placeOrder(1);
    expect(mockCheckout.mock.calls[0][2]).toEqual({ fulfilment_method: "collection" });
  });

  it("while the order is being placed nothing can be sent a second time", async () => {
    mockBasket.mockResolvedValue(ONE_LINE());
    mockCheckout.mockReturnValue(new Promise(() => undefined));
    renderPage();
    await screen.findByTestId("checkout-form");
    await placeOrder(1);
    const button = screen.getByTestId("basket-checkout");
    await waitFor(() => expect(button).toHaveTextContent("Placing the order…"));
    expect(button).toBeDisabled();
    fireEvent.click(button);
    expect(screen.getByTestId("basket-clear")).toBeDisabled();
    expect(within(line("line-1")).getByTestId("basket-line-remove")).toBeDisabled();
    expect(addButton(ITEM)).toBeDisabled();
    expect(mockCheckout).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId("order-page")).not.toBeInTheDocument();
  });

  it("the no-payment statement is there, and nothing on the page says “paid”", async () => {
    mockItems.mockResolvedValue(itemsPage([publicItem(), kanga()]));
    mockBasket.mockResolvedValue(ONE_LINE());
    renderPage();
    const note = await screen.findByTestId("checkout-payment-note");
    expect(note).toHaveTextContent("Placing the order takes no payment: Weespas does not collect or record money for shop orders yet.");
    expect(note).toHaveAttribute("role", "note");
    await screen.findAllByTestId("shop-item");
    noPaidClaim();
  });
});

describe("ShopBasketPage — the Idempotency-Key of a checkout", () => {
  const ONE_LINE = () => basket([basketLine()]);
  const placed = (replayed = false) => ({ result: shopOrder({ id: "order-77" }, "customer"), replayed });

  it("a retry after a network fault re-uses the SAME key — and a replayed answer still opens the order", async () => {
    mockBasket.mockResolvedValue(ONE_LINE());
    mockCheckout.mockRejectedValueOnce(new Error("Failed to fetch"));
    mockCheckout.mockResolvedValueOnce(placed(true));
    renderPage();
    const form = await screen.findByTestId("checkout-form");
    await placeOrder(1);
    const alert = await within(form).findByTestId("ops-refusal");
    expect(alert).toHaveTextContent("No order was placed. Couldn’t reach the service. Check your connection and try again.");
    expect(screen.queryByTestId("order-page")).not.toBeInTheDocument();

    await placeOrder(2);
    expect(checkoutKey(0)).toBeTruthy();
    expect(checkoutKey(1)).toBe(checkoutKey(0));
    expect(mockCheckout.mock.calls[1][2]).toEqual(mockCheckout.mock.calls[0][2]);
    expect(await screen.findByTestId("order-page")).toBeInTheDocument();
    expect(toast.success).toHaveBeenCalledWith("This order was already placed.");
  });

  it("a retry after a 503 re-uses the same key too", async () => {
    mockBasket.mockResolvedValue(ONE_LINE());
    mockCheckout.mockRejectedValueOnce(opsRefusal(503, "unavailable"));
    mockCheckout.mockResolvedValueOnce(placed());
    renderPage();
    const form = await screen.findByTestId("checkout-form");
    await placeOrder(1);
    expect(await within(form).findByTestId("ops-refusal")).toHaveAttribute("data-code", "unavailable");
    await placeOrder(2);
    expect(checkoutKey(1)).toBe(checkoutKey(0));
  });

  it("after a definite refusal (409) the next attempt is a new action with a DIFFERENT key", async () => {
    mockBasket.mockResolvedValue(ONE_LINE());
    mockCheckout.mockRejectedValueOnce(opsRefusal(409, "insufficient-stock", {
      lines: [{ line_id: "line-1", listing_id: ITEM, variant_id: null, problem: "insufficient-stock" }],
    }));
    mockCheckout.mockResolvedValueOnce(placed());
    renderPage();
    const form = await screen.findByTestId("checkout-form");
    await placeOrder(1);
    expect(await within(form).findByTestId("ops-refusal")).toHaveAttribute("data-code", "insufficient-stock");
    await placeOrder(2);
    expect(checkoutKey(0)).toBeTruthy();
    expect(checkoutKey(1)).toBeTruthy();
    expect(checkoutKey(1)).not.toBe(checkoutKey(0));
  });

  it("after the basket changes the next attempt uses a DIFFERENT key, even if the last outcome was unknown", async () => {
    mockBasket.mockResolvedValueOnce(ONE_LINE());
    mockBasket.mockResolvedValueOnce(ONE_LINE()); // the re-read after the failed checkout
    mockBasket.mockResolvedValue(basket([basketLine({ quantity: 3, line_total_cents: 324000 })]));
    mockSet.mockResolvedValue(basket([basketLine({ quantity: 3, line_total_cents: 324000 })]));
    mockCheckout.mockRejectedValueOnce(new Error("Failed to fetch"));
    mockCheckout.mockResolvedValueOnce(placed());
    renderPage();
    const form = await screen.findByTestId("checkout-form");
    await placeOrder(1);
    await within(form).findByTestId("ops-refusal");

    fireEvent.change(within(line("line-1")).getByLabelText("Quantity of T-shirt"), { target: { value: "3" } });
    fireEvent.click(within(line("line-1")).getByTestId("basket-line-update"));
    await waitFor(() => expect(mockSet).toHaveBeenCalledWith(SESSION, SHOP, { listing_id: ITEM, variant_id: null, quantity: 3 }));
    // The earlier attempt's message goes with the basket it was about.
    await waitFor(() => expect(within(screen.getByTestId("checkout-form")).queryByTestId("ops-refusal")).not.toBeInTheDocument());
    await waitFor(() => expect(within(line("line-1")).getByLabelText("Quantity of T-shirt")).toHaveValue(3));

    await placeOrder(2);
    expect(checkoutKey(1)).toBeTruthy();
    expect(checkoutKey(1)).not.toBe(checkoutKey(0));
  });

  it("adding an item is also a basket change: a different key", async () => {
    mockBasket.mockResolvedValue(ONE_LINE());
    mockSet.mockResolvedValue(ONE_LINE());
    mockCheckout.mockRejectedValueOnce(new Error("Failed to fetch"));
    mockCheckout.mockResolvedValueOnce(placed());
    renderPage();
    const form = await screen.findByTestId("checkout-form");
    await placeOrder(1);
    await within(form).findByTestId("ops-refusal");
    fireEvent.click(addButton(ITEM));
    await waitFor(() => expect(mockSet).toHaveBeenCalledWith(SESSION, SHOP, { listing_id: ITEM, variant_id: null, quantity: 3 }));
    await placeOrder(2);
    expect(checkoutKey(1)).not.toBe(checkoutKey(0));
  });

  it("changing what is asked for (the note) after an unknown outcome is a different request: a different key", async () => {
    mockBasket.mockResolvedValue(ONE_LINE());
    mockCheckout.mockRejectedValueOnce(new Error("Failed to fetch"));
    mockCheckout.mockResolvedValueOnce(placed());
    renderPage();
    const form = await screen.findByTestId("checkout-form");
    await placeOrder(1);
    await within(form).findByTestId("ops-refusal");
    fireEvent.change(screen.getByLabelText(/Note to the shop/), { target: { value: "ring the bell" } });
    await placeOrder(2);
    expect(mockCheckout.mock.calls[1][2]).toEqual({ fulfilment_method: "collection", customer_note: "ring the bell" });
    expect(checkoutKey(1)).not.toBe(checkoutKey(0));
  });
});

describe("ShopBasketPage — a refused checkout", () => {
  it("409 insufficient-stock: no order, the refusal, and the blocking line named", async () => {
    mockBasket.mockResolvedValueOnce(basket([
      basketLine(),
      basketLine({ line_id: "line-2", listing_id: KANGA, variant_id: "var-3", title: "Kanga", variant_name: "Green", quantity: 1 }),
    ]));
    // The re-read after the refusal marks the line, as the service does.
    mockBasket.mockResolvedValue(basket([
      basketLine(),
      basketLine({ line_id: "line-2", listing_id: KANGA, variant_id: "var-3", title: "Kanga", variant_name: "Green", quantity: 1,
        available: false, problem: "insufficient-stock" }),
    ]));
    mockCheckout.mockRejectedValue(opsRefusal(409, "insufficient-stock", {
      lines: [{ line_id: "line-2", listing_id: KANGA, variant_id: "var-3", problem: "insufficient-stock" }],
    }));
    renderPage();
    const form = await screen.findByTestId("checkout-form");
    await placeOrder(1);
    const alert = await within(form).findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "insufficient-stock");
    expect(alert).toHaveTextContent("No order was placed.");
    expect(alert).toHaveTextContent("Not enough stock: the service refused, and nothing was changed.");
    const blocked = within(form).getByTestId("checkout-problem-lines");
    expect(within(blocked).getAllByRole("listitem")).toHaveLength(1);
    expect(blocked).toHaveTextContent("Kanga — Green: Not enough in stock for this quantity — lower it to place the order.");
    expect(blocked).not.toHaveTextContent("T-shirt");
    expect(screen.queryByTestId("order-page")).not.toBeInTheDocument();
    expect(toast.success).not.toHaveBeenCalled();
    // The basket is read again, and its own marking of the line is shown.
    await waitFor(() => expect(line("line-2")).toHaveAttribute("data-problem", "insufficient-stock"));
    expect(pageText()).not.toMatch(/\d+\s+(left|in stock|available)/i);
    noPaidClaim();
  });

  it("409 basket-unavailable: no order, the refusal, the withdrawn line named", async () => {
    mockBasket.mockResolvedValue(basket([basketLine()]));
    mockCheckout.mockRejectedValue(opsRefusal(409, "basket-unavailable", {
      lines: [{ line_id: "line-1", listing_id: ITEM, variant_id: null, problem: "unavailable" }],
    }));
    renderPage();
    const form = await screen.findByTestId("checkout-form");
    await placeOrder(1);
    const alert = await within(form).findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "basket-unavailable");
    expect(alert).toHaveTextContent("No order was placed. Something in the basket is no longer available. Nothing was ordered.");
    expect(within(form).getByTestId("checkout-problem-lines")).toHaveTextContent("T-shirt: No longer available — remove it to place the order.");
    expect(screen.queryByTestId("order-page")).not.toBeInTheDocument();
  });

  it("a blocking line the basket no longer lists is still reported", async () => {
    mockBasket.mockResolvedValue(basket([basketLine()]));
    mockCheckout.mockRejectedValue(opsRefusal(409, "basket-unavailable", {
      lines: [{ line_id: "line-gone", listing_id: "item-gone", variant_id: null, problem: "unavailable" }],
    }));
    renderPage();
    const form = await screen.findByTestId("checkout-form");
    await placeOrder(1);
    expect(await within(form).findByTestId("checkout-problem-lines")).toHaveTextContent("A line: No longer available — remove it to place the order.");
  });

  it("409 fulfilment-method-not-offered: no order, the refusal, no list of lines", async () => {
    mockBasket.mockResolvedValue(basket([basketLine()], { fulfilment: BOTH }));
    mockCheckout.mockRejectedValue(opsRefusal(409, "fulfilment-method-not-offered"));
    renderPage();
    const form = await screen.findByTestId("checkout-form");
    fireEvent.click(within(form).getByRole("radio", { name: "Delivery" }));
    await placeOrder(1);
    const alert = await within(form).findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "fulfilment-method-not-offered");
    expect(alert).toHaveTextContent("No order was placed. This shop does not offer that way of receiving the order.");
    expect(within(form).queryByTestId("checkout-problem-lines")).not.toBeInTheDocument();
    expect(screen.queryByTestId("order-page")).not.toBeInTheDocument();
    expect(mockCheckout.mock.calls[0][2]).toEqual({ fulfilment_method: "delivery" });
  });

  it("403 own-shop at checkout: no order, the refusal", async () => {
    mockBasket.mockResolvedValue(basket([basketLine()]));
    mockCheckout.mockRejectedValue(opsRefusal(403, "own-shop"));
    renderPage();
    const form = await screen.findByTestId("checkout-form");
    await placeOrder(1);
    const alert = await within(form).findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "own-shop");
    expect(alert).toHaveTextContent("No order was placed. You own this business, so you cannot order from its shops.");
    expect(screen.queryByTestId("order-page")).not.toBeInTheDocument();
  });
});

describe("ShopBasketPage — public shapes only", () => {
  it("with everything rendered and used: only the three public / self reads, no member route, no stock figure", async () => {
    // Even if a private field slipped into an answer, the page has nowhere to show it.
    const leaky = { ...publicItem(), stock_qty: 4137, low_stock_threshold: 6229, sku: "TS-M-BLU-PRIVATE" } as PublicItem;
    mockItems.mockResolvedValue(itemsPage([leaky, kanga(), publicItem({ id: "item-3", title: "Sukuma", in_stock: false })]));
    mockBasket.mockResolvedValue(basket([
      basketLine(),
      basketLine({ line_id: "line-2", listing_id: KANGA, variant_id: "var-1", title: "Kanga", variant_name: "Red", available: false, problem: "insufficient-stock" }),
    ]));
    mockSet.mockResolvedValue(basket([basketLine({ quantity: 3 })]));
    renderPage();
    await waitFor(() => expect(screen.getAllByTestId("shop-item")).toHaveLength(3));
    await screen.findByTestId("basket-lines");
    fireEvent.change(within(card(KANGA)).getByLabelText("Variant of Kanga"), { target: { value: "var-1" } });
    fireEvent.click(addButton(ITEM));
    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(addButton(ITEM)).toBeEnabled());

    noMemberCall();
    const called = SHOP_OPS_NETWORK_FUNCTIONS.filter((name) => vi.mocked(ops[name]).mock.calls.length > 0);
    expect([...called].sort()).toEqual([...PUBLIC_READS, "setBasketItem"].sort());
    for (const [session, shopId] of [...mockHours.mock.calls, ...mockItems.mock.calls, ...mockBasket.mock.calls]) {
      expect(session).toBe(SESSION);
      expect(shopId).toBe(SHOP);
    }

    const text = pageText();
    expect(text).not.toMatch(/\d+\s+(left|in stock|available|remaining)/i);
    expect(text).not.toMatch(/in stock:\s*\d/i);
    expect(text).not.toContain("4137");
    expect(text).not.toContain("6229");
    expect(text).not.toContain("TS-M-BLU-PRIVATE");
    expect(text).not.toMatch(/\b(sku|supplier|threshold|ledger)\b/i);
    noPaidClaim();
  });
});
