// ShopOrdering — the buying half of the ONE storefront (ported from the retired ShopBasketPage tests).
// Public shapes only: the public hours, the public items, the shared category names and the caller's own
// basket, never a member route. Every price and total shown is the server's; the component sends an item and a
// quantity, and an Idempotency-Key with the checkout. No payment is taken and nothing says "paid".
//
// It is rendered through a small harness that loads the hours the way Storefront does (usePublicHours, then
// ShopFacts + ShopOrdering once the hours have answered). Page-level behaviour (sign-in gate, an unknown shop)
// is covered by Storefront.test.tsx and ShopPage.test.tsx.
import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, fireEvent, waitFor, within } from "@testing-library/react";
import { Route, Routes } from "react-router";

vi.mock("../../../api/shopOperations", async (importOriginal) => {
  const { mockShopOpsApi } = await import("../../../test-utils/shopOpsMock");
  return mockShopOpsApi(await importOriginal<typeof import("../../../api/shopOperations")>());
});
const toast = { success: vi.fn(), error: vi.fn(), info: vi.fn() };
vi.mock("../../../context/ToastContext", () => ({ useToast: () => ({ toast }) }));

import * as ops from "../../../api/shopOperations";
import type { BasketOut, PublicItem, PublicVariant } from "../../../api/shopOperations";
import { usePublicHours } from "../../../hooks/useShopOperations";
import { SHOP_OPS_MEMBER_FUNCTIONS, SHOP_OPS_NETWORK_FUNCTIONS } from "../../../test-utils/shopOpsMock";
import { SESSION, SHOP, renderTeam } from "../../../test-utils/governanceHarness";
import { ITEM, basket, basketLine, openingStatus, opsRefusal, page, publicHours, publicItem, shopOrder } from "../../../test-utils/shopOpsHarness";
import { OpsRefusal } from "../ops/OpsRefusal";
import ShopOrdering, { ShopFacts } from "./ShopOrdering";

const mockHours = vi.mocked(ops.getPublicHours);
const mockItems = vi.mocked(ops.listPublicItems);
const mockBasket = vi.mocked(ops.getBasket);
const mockSet = vi.mocked(ops.setBasketItem);
const mockAbandon = vi.mocked(ops.abandonBasket);
const mockCheckout = vi.mocked(ops.checkoutBasket);
const mockCategories = vi.mocked(ops.getCatalogueCategories);

const KANGA = "item-2";
const BOTH = { collection_offered: true, delivery_offered: true, preparation_minutes: 20 };
/** The reads a customer's ordering surface makes: hours, items, the shared category names, the own basket. */
const PUBLIC_READS = ["getPublicHours", "listPublicItems", "getCatalogueCategories", "getBasket"];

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

/** Loads the hours as Storefront does, and mounts the ordering surface only once they have answered. */
function OrderingHarness({ shopId }: { shopId: string }) {
  const hours = usePublicHours(SESSION, shopId);
  if (hours.isError) return <OpsRefusal error={hours.error} lead="This shop’s items cannot be shown." />;
  if (!hours.data) return <p role="status">Loading the shop…</p>;
  return (
    <>
      <ShopFacts hours={hours.data} />
      <ShopOrdering session={SESSION} shopId={shopId} hours={hours.data} />
    </>
  );
}

function renderOrdering(shopId = SHOP) {
  return renderTeam(
    <Routes>
      <Route path="/shop/:key" element={<OrderingHarness shopId={shopId} />} />
      <Route path="/trade/orders/:orderId" element={<div data-testid="order-page" />} />
    </Routes>,
    "/shop/sel-1",
  );
}

const card = (itemId: string) => {
  const found = screen.getAllByTestId("shop-item").find((c) => c.getAttribute("data-item-id") === itemId);
  if (!found) throw new Error(`no item card ${itemId}`);
  return found;
};
const addButton = (itemId: string) => within(card(itemId)).getByTestId("item-add");
const variantChip = (itemId: string, variantId: string) => {
  const found = within(card(itemId)).getAllByTestId("item-variant").find((c) => c.getAttribute("data-variant-id") === variantId);
  if (!found) throw new Error(`no variant chip ${variantId}`);
  return found;
};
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
const checkoutKey = (call: number) => mockCheckout.mock.calls[call][3];

/** Click "Place the order" and wait until the service's answer to that attempt has been handled. */
async function placeOrder(attempt: number) {
  await waitFor(() => expect(screen.getByTestId("basket-checkout")).toBeEnabled());
  fireEvent.click(screen.getByTestId("basket-checkout"));
  await waitFor(() => expect(mockCheckout).toHaveBeenCalledTimes(attempt));
}

beforeEach(() => {
  vi.resetAllMocks();
  mockHours.mockResolvedValue(publicHours());
  mockItems.mockResolvedValue(itemsPage([publicItem()]));
  mockBasket.mockResolvedValue(basket([]));
  mockCategories.mockResolvedValue({ categories: [{ slug: "clothing", name: "Clothing", kind: "product" }] });
});

describe("ShopOrdering — reaching the shop", () => {
  it("loading: the items and the basket, each with its own state", async () => {
    mockItems.mockReturnValue(new Promise(() => undefined));
    mockBasket.mockReturnValue(new Promise(() => undefined));
    renderOrdering();
    expect(await screen.findByTestId("open-status")).toBeInTheDocument();
    expect(within(screen.getByTestId("shop-items")).getByRole("status")).toHaveTextContent("Loading the items…");
    expect(within(screen.getByTestId("basket")).getByRole("status")).toHaveTextContent("Loading your basket…");
    expect(screen.queryByTestId("shop-item")).not.toBeInTheDocument();
    expect(screen.queryByTestId("basket-empty")).not.toBeInTheDocument();
    expect(screen.queryByTestId("checkout-form")).not.toBeInTheDocument();
  });

  it("asks exactly the public hours, the public items, the category names and the caller’s own basket of THIS shop", async () => {
    renderOrdering();
    await screen.findByTestId("shop-item");
    await screen.findByTestId("basket-empty");
    expect(mockHours).toHaveBeenCalledWith(SESSION, SHOP);
    expect(mockItems).toHaveBeenCalledWith(SESSION, SHOP, { category: undefined, limit: 50, cursor: undefined });
    expect(mockBasket).toHaveBeenCalledWith(SESSION, SHOP);
    expect(mockCategories).toHaveBeenCalledWith(SESSION);
    expect(screen.getByTestId("nav-my-orders")).toHaveAttribute("href", "/trade/orders");
  });

  it("the items could not be loaded: the refusal in place, the basket still shown", async () => {
    mockItems.mockRejectedValue(opsRefusal(503, "unavailable"));
    renderOrdering();
    const alert = await within(await screen.findByTestId("shop-items")).findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "unavailable");
    expect(alert).toHaveTextContent("Couldn’t load the items.");
    expect(await screen.findByTestId("basket-empty")).toBeInTheDocument();
  });
});

describe("ShopOrdering — opening hours (ShopFacts)", () => {
  it.each([
    ["open", openingStatus(), "Open now", "closes 2026-12-07 18:00 (Africa/Nairobi)"],
    ["closed", openingStatus({ state: "closed", open_now: false, next_change_at: "2026-12-08T05:00:00Z", next_change_local: "2026-12-08T08:00:00+03:00" }),
      "Closed now", "opens 2026-12-08 08:00 (Africa/Nairobi)"],
  ] as const)("the backend says %s: that is what is said, with the shop’s own clock", async (state, status, label, next) => {
    mockHours.mockResolvedValue(publicHours({ status }));
    renderOrdering();
    const shown = await screen.findByTestId("open-status");
    expect(shown).toHaveAttribute("data-state", state);
    expect(shown).toHaveTextContent(label);
    expect(screen.getByTestId("open-status-next")).toHaveTextContent(next);
  });

  it("the backend says unknown: “Opening hours not set” — not “closed”", async () => {
    mockHours.mockResolvedValue(publicHours({ weekly: [], status: openingStatus({ state: "unknown", open_now: null, next_change_at: null, next_change_local: null }) }));
    renderOrdering();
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
    renderOrdering();
    expect(await screen.findByTestId("shop-weekly")).toHaveTextContent("Monday 08:00–18:00 · Friday 20:00–02:00 (next day)");
    expect(screen.getByTestId("shop-fulfilment")).toHaveTextContent("Offers: collection and delivery. Usual preparation time: 20 minutes.");
  });

  it("no way of receiving an order: said", async () => {
    mockHours.mockResolvedValue(publicHours({ fulfilment: { collection_offered: false, delivery_offered: false, preparation_minutes: null } }));
    renderOrdering();
    expect(await screen.findByTestId("shop-fulfilment")).toHaveTextContent(/^This shop states no way of receiving an order\.$/);
  });
});

describe("ShopOrdering — the items", () => {
  it("an empty shop says so", async () => {
    mockItems.mockResolvedValue(itemsPage([]));
    renderOrdering();
    expect(await screen.findByTestId("shop-items-empty")).toHaveTextContent("This shop has nothing on offer right now.");
    expect(screen.queryByTestId("shop-item")).not.toBeInTheDocument();
    expect(screen.queryByTestId("shop-categories")).not.toBeInTheDocument();
  });

  it("nothing can be added until the server’s basket is known (the quantity sent builds on its line)", async () => {
    mockBasket.mockReturnValue(new Promise(() => undefined));
    renderOrdering();
    await waitFor(() => expect(addButton(ITEM)).toBeDisabled());
    fireEvent.click(addButton(ITEM));
    expect(mockSet).not.toHaveBeenCalled();
  });

  it("an item without variants: the server’s effective price, the list price struck, the offer’s terms as returned", async () => {
    renderOrdering();
    const item = await screen.findByTestId("shop-item");
    expect(item).toHaveAttribute("data-item-id", ITEM);
    expect(within(item).getByRole("heading", { name: "T-shirt" })).toBeInTheDocument();
    expect(item).toHaveTextContent("Cotton");
    const price = within(item).getByTestId("item-price");
    expect(price.querySelector("strong")).toHaveTextContent(/^KES 1,080$/);
    expect(price.querySelector("s")).toHaveTextContent(/^KES 1,200$/);
    expect(within(item).getByTestId("item-offer")).toHaveTextContent(/^December 10% \(10% off\)$/);
    expect(within(item).queryByTestId("item-variant")).not.toBeInTheDocument();
    await waitFor(() => expect(within(item).getByTestId("item-add")).toBeEnabled());
  });

  it("an item at its list price: one price, nothing struck, no offer badge", async () => {
    mockItems.mockResolvedValue(itemsPage([publicItem({ effective_price_cents: 120000, offer: null })]));
    renderOrdering();
    const price = within(await screen.findByTestId("shop-item")).getByTestId("item-price");
    expect(price).toHaveTextContent(/^KES 1,200$/);
    expect(price.querySelector("s")).toBeNull();
    expect(screen.queryByTestId("item-offer")).not.toBeInTheDocument();
  });

  it("the effective price is shown as returned even when it is not what the offer’s terms would give", async () => {
    // 10% off 1,200 would be 1,080; the server said 1,111.11 — the card shows the server's figure.
    mockItems.mockResolvedValue(itemsPage([publicItem({ effective_price_cents: 111111 })]));
    renderOrdering();
    const price = within(await screen.findByTestId("shop-item")).getByTestId("item-price");
    expect(price.querySelector("strong")).toHaveTextContent(/^KES 1,111\.11$/);
    expect(pageText()).not.toContain("1,080");
  });

  it("an item that is not available: said, and not addable", async () => {
    mockItems.mockResolvedValue(itemsPage([publicItem({ in_stock: false })]));
    renderOrdering();
    const item = await screen.findByTestId("shop-item");
    await screen.findByTestId("basket-empty");
    expect(within(item).getByTestId("item-unavailable")).toHaveTextContent("Not available right now.");
    expect(within(item).getByTestId("item-add")).toBeDisabled();
  });

  it("an item with variants: nothing can be added until a variant is chosen; each variant shows its own price; an unavailable one cannot be chosen", async () => {
    mockItems.mockResolvedValue(itemsPage([kanga()]));
    renderOrdering();
    const item = await screen.findByTestId("shop-item");
    await screen.findByTestId("basket-empty");
    // Before a choice: the lowest of the server's variant prices, said as "from" — no single price, no Add.
    expect(within(item).getByTestId("item-price-from")).toHaveTextContent(/^from KES 810$/);
    expect(within(item).queryByTestId("item-price")).not.toBeInTheDocument();
    expect(within(item).getByTestId("item-add")).toBeDisabled();

    const group = within(item).getByRole("radiogroup", { name: "Variant of Kanga" });
    const chips = within(group).getAllByRole("radio");
    expect(chips.map((c) => c.textContent)).toEqual(["Red", "Blue · unavailable", "Green"]);
    expect(chips.map((c) => c.getAttribute("data-variant-id"))).toEqual(["var-1", "var-2", "var-3"]);
    expect(chips.map((c) => (c as HTMLButtonElement).disabled)).toEqual([false, true, false]);
    expect(chips.map((c) => c.getAttribute("aria-checked"))).toEqual(["false", "false", "false"]);

    fireEvent.click(variantChip(KANGA, "var-1"));
    expect(variantChip(KANGA, "var-1")).toHaveAttribute("aria-checked", "true");
    const price = within(item).getByTestId("item-price");
    expect(price.querySelector("strong")).toHaveTextContent(/^KES 810$/);
    expect(price.querySelector("s")).toHaveTextContent(/^KES 900$/);
    expect(within(item).getByTestId("item-offer")).toHaveTextContent("Red week (KES 90 off)");
    expect(within(item).getByTestId("item-add")).toBeEnabled();

    fireEvent.click(variantChip(KANGA, "var-3"));
    expect(variantChip(KANGA, "var-1")).toHaveAttribute("aria-checked", "false");
    expect(within(item).getByTestId("item-price")).toHaveTextContent(/^KES 1,000\.50$/);
    expect(within(item).queryByTestId("item-offer")).not.toBeInTheDocument();

    // The unavailable chip cannot be chosen; clicking the chosen chip again clears the choice.
    fireEvent.click(variantChip(KANGA, "var-2"));
    expect(variantChip(KANGA, "var-2")).toHaveAttribute("aria-checked", "false");
    fireEvent.click(variantChip(KANGA, "var-3"));
    expect(within(item).getByTestId("item-add")).toBeDisabled();
    expect(mockSet).not.toHaveBeenCalled();
  });

  it("a variant is added by its id — and the variant already in the basket shows the server’s quantity on a stepper", async () => {
    mockItems.mockResolvedValue(itemsPage([kanga()]));
    mockBasket.mockResolvedValue(basket([basketLine({ line_id: "line-9", listing_id: KANGA, variant_id: "var-1", title: "Kanga", variant_name: "Red", quantity: 2 })]));
    mockSet.mockResolvedValue(basket([basketLine({ line_id: "line-9", listing_id: KANGA, variant_id: "var-1", title: "Kanga", variant_name: "Red", quantity: 2 })]));
    renderOrdering();
    const item = await screen.findByTestId("shop-item");
    await screen.findByTestId("basket-lines");

    // Green is not in the basket yet: Add sends 1.
    fireEvent.click(variantChip(KANGA, "var-3"));
    expect(within(item).queryByTestId("stepper")).not.toBeInTheDocument();
    fireEvent.click(within(item).getByTestId("item-add"));
    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    expect(mockSet).toHaveBeenLastCalledWith(SESSION, SHOP, { listing_id: KANGA, variant_id: "var-3", quantity: 1 });

    // Red has 2 there: the card shows the stepper at 2, and "+" sends 3.
    await waitFor(() => expect(within(item).getByTestId("item-add")).toBeEnabled());
    fireEvent.click(variantChip(KANGA, "var-1"));
    expect(within(item).queryByTestId("item-add")).not.toBeInTheDocument();
    expect(within(item).getByTestId("stepper-quantity")).toHaveTextContent(/^2$/);
    fireEvent.click(within(item).getByTestId("stepper-more"));
    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(2));
    expect(mockSet).toHaveBeenLastCalledWith(SESSION, SHOP, { listing_id: KANGA, variant_id: "var-1", quantity: 3 });
  });

  it("a bargain-priced item is not sold from the basket: no quantity, no button", async () => {
    mockItems.mockResolvedValue(itemsPage([publicItem({ pricing_mode: "bargain", effective_price_cents: 120000, offer: null })]));
    renderOrdering();
    const item = await screen.findByTestId("shop-item");
    await screen.findByTestId("basket-empty");
    expect(item).toHaveTextContent("Sold by agreeing a price with the shop — ask them in the chat.");
    expect(within(item).queryByTestId("item-add")).not.toBeInTheDocument();
    expect(within(item).queryByTestId("stepper")).not.toBeInTheDocument();
    expect(within(item).queryByRole("button")).not.toBeInTheDocument();
  });

  it("further items are asked for with the server’s cursor, without a click, for an ordinary catalogue", async () => {
    mockItems.mockResolvedValueOnce(itemsPage([publicItem()], "cursor-2"));
    mockItems.mockResolvedValueOnce(itemsPage([kanga()]));
    renderOrdering();
    await waitFor(() => expect(screen.getAllByTestId("shop-item")).toHaveLength(2));
    expect(mockItems).toHaveBeenCalledTimes(2);
    expect(mockItems).toHaveBeenNthCalledWith(1, SESSION, SHOP, { category: undefined, limit: 50, cursor: undefined });
    expect(mockItems).toHaveBeenLastCalledWith(SESSION, SHOP, { category: undefined, limit: 50, cursor: "cursor-2" });
    expect(screen.queryByTestId("load-more-items")).not.toBeInTheDocument();
  });

  it("a catalogue of 200 items or more stops loading on its own: “Show more items” asks the next page with the cursor", async () => {
    const many = Array.from({ length: 200 }, (_, i) => publicItem({ id: `bulk-${i}`, title: `Bulk ${i}` }));
    mockItems.mockResolvedValueOnce(itemsPage(many, "cursor-201"));
    mockItems.mockResolvedValueOnce(itemsPage([kanga()]));
    renderOrdering();
    const more = await screen.findByTestId("load-more-items");
    expect(mockItems).toHaveBeenCalledTimes(1);
    expect(screen.getAllByTestId("shop-item")).toHaveLength(200);
    fireEvent.click(more);
    await waitFor(() => expect(screen.getAllByTestId("shop-item")).toHaveLength(201));
    expect(mockItems).toHaveBeenLastCalledWith(SESSION, SHOP, { category: undefined, limit: 50, cursor: "cursor-201" });
    expect(screen.queryByTestId("load-more-items")).not.toBeInTheDocument();
  });
});

describe("ShopOrdering — search and categories", () => {
  const three = () => itemsPage([
    publicItem(),
    kanga(),
    publicItem({ id: "item-3", title: "Sukuma", description: "Fresh greens", product_category: "vegetables" }),
  ]);

  it("category chips carry the count of each category (named from the shared list, else the slug) and filter the grid", async () => {
    mockItems.mockResolvedValue(three());
    renderOrdering();
    await waitFor(() => expect(screen.getAllByTestId("shop-item")).toHaveLength(3));
    const chips = () => within(screen.getByTestId("shop-categories")).getAllByTestId("shop-category");
    await waitFor(() => expect(chips().map((c) => c.textContent)).toEqual(["All 3", "Clothing 2", "vegetables 1"]));
    expect(chips()[0]).toHaveAttribute("aria-pressed", "true");

    fireEvent.click(chips()[1]);
    expect(chips()[1]).toHaveAttribute("aria-pressed", "true");
    expect(chips()[0]).toHaveAttribute("aria-pressed", "false");
    expect(screen.getAllByTestId("shop-item").map((c) => c.getAttribute("data-item-id"))).toEqual([ITEM, KANGA]);

    fireEvent.click(chips()[2]);
    expect(screen.getAllByTestId("shop-item").map((c) => c.getAttribute("data-item-id"))).toEqual(["item-3"]);

    // The chosen chip again — or "All" — shows everything.
    fireEvent.click(chips()[2]);
    expect(screen.getAllByTestId("shop-item")).toHaveLength(3);
    fireEvent.click(chips()[1]);
    fireEvent.click(chips()[0]);
    expect(screen.getAllByTestId("shop-item")).toHaveLength(3);
    // Filtering happens on what is loaded: the items are asked for once, unfiltered.
    expect(mockItems).toHaveBeenCalledTimes(1);
    expect(mockItems).toHaveBeenCalledWith(SESSION, SHOP, { category: undefined, limit: 50, cursor: undefined });
  });

  it("search matches title or description, case-insensitively; nothing matching is said", async () => {
    mockItems.mockResolvedValue(three());
    renderOrdering();
    await waitFor(() => expect(screen.getAllByTestId("shop-item")).toHaveLength(3));
    const search = screen.getByTestId("shop-search");
    fireEvent.change(search, { target: { value: "KAN" } });
    expect(screen.getAllByTestId("shop-item").map((c) => c.getAttribute("data-item-id"))).toEqual([KANGA]);
    fireEvent.change(search, { target: { value: "greens" } });
    expect(screen.getAllByTestId("shop-item").map((c) => c.getAttribute("data-item-id"))).toEqual(["item-3"]);
    fireEvent.change(search, { target: { value: "zzz" } });
    expect(screen.queryByTestId("shop-item")).not.toBeInTheDocument();
    expect(screen.getByTestId("shop-items-none")).toHaveTextContent("Nothing here matches “zzz”.");
    fireEvent.change(search, { target: { value: "   " } });
    expect(screen.getAllByTestId("shop-item")).toHaveLength(3);
    // Search and a category combine.
    fireEvent.change(search, { target: { value: "s" } });
    fireEvent.click(within(screen.getByTestId("shop-categories")).getAllByTestId("shop-category")[2]);
    expect(screen.getAllByTestId("shop-item").map((c) => c.getAttribute("data-item-id"))).toEqual(["item-3"]);
    expect(mockItems).toHaveBeenCalledTimes(1);
  });
});

describe("ShopOrdering — adding to the basket", () => {
  it("“Add” sends the item and quantity 1 — nothing else, no price and no total", async () => {
    mockSet.mockResolvedValue(basket([basketLine({ quantity: 1, line_total_cents: 108000 })]));
    renderOrdering();
    await screen.findByTestId("basket-empty");
    fireEvent.click(addButton(ITEM));
    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    expect(mockSet).toHaveBeenCalledWith(SESSION, SHOP, { listing_id: ITEM, variant_id: null, quantity: 1 });
    const [, , body] = mockSet.mock.calls[0];
    expect(Object.keys(body).sort()).toEqual(["listing_id", "quantity", "variant_id"]);
    expect(mockSet.mock.calls[0]).toHaveLength(3);
  });

  it("the card’s “+” sends what the server’s basket line already has plus one; the server’s answer is then shown", async () => {
    mockBasket.mockResolvedValueOnce(basket([basketLine({ quantity: 2 })]));
    mockBasket.mockResolvedValue(basket([basketLine({ quantity: 5, line_total_cents: 540000 })]));
    mockSet.mockResolvedValue(basket([basketLine({ quantity: 5, line_total_cents: 540000 })]));
    renderOrdering();
    await screen.findByTestId("basket-lines");
    const stepper = await within(card(ITEM)).findByTestId("stepper");
    expect(within(stepper).getByTestId("stepper-quantity")).toHaveTextContent(/^2$/);
    expect(within(card(ITEM)).queryByTestId("item-add")).not.toBeInTheDocument();
    fireEvent.click(within(stepper).getByTestId("stepper-more"));
    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    expect(mockSet).toHaveBeenCalledWith(SESSION, SHOP, { listing_id: ITEM, variant_id: null, quantity: 3 });
    expect(Object.keys(mockSet.mock.calls[0][2]).sort()).toEqual(["listing_id", "quantity", "variant_id"]);
    // The basket is read again from the server, and that answer (not 3) is what is then shown.
    await waitFor(() => expect(within(card(ITEM)).getByTestId("stepper-quantity")).toHaveTextContent(/^5$/));
    expect(mockBasket.mock.calls.length).toBeGreaterThanOrEqual(2);
    expect(within(line("line-1")).getByTestId("basket-line-total")).toHaveTextContent("KES 5,400");
  });

  it("the card’s “−” sends one less; at 1 it sends 0 (the line is removed)", async () => {
    mockBasket.mockResolvedValueOnce(basket([basketLine({ quantity: 2 })]));
    mockBasket.mockResolvedValueOnce(basket([basketLine({ quantity: 1, line_total_cents: 108000 })]));
    mockBasket.mockResolvedValue(basket([]));
    mockSet.mockResolvedValue(basket([]));
    renderOrdering();
    await screen.findByTestId("basket-lines");
    fireEvent.click(within(card(ITEM)).getByTestId("stepper-less"));
    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    expect(mockSet).toHaveBeenLastCalledWith(SESSION, SHOP, { listing_id: ITEM, variant_id: null, quantity: 1 });
    await waitFor(() => expect(within(card(ITEM)).getByTestId("stepper-quantity")).toHaveTextContent(/^1$/));
    await waitFor(() => expect(within(card(ITEM)).getByTestId("stepper-less")).toBeEnabled());
    fireEvent.click(within(card(ITEM)).getByTestId("stepper-less"));
    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(2));
    expect(mockSet).toHaveBeenLastCalledWith(SESSION, SHOP, { listing_id: ITEM, variant_id: null, quantity: 0 });
    expect(await screen.findByTestId("basket-empty")).toBeInTheDocument();
    expect(await within(card(ITEM)).findByTestId("item-add")).toBeInTheDocument();
  });

  it("403 own-shop on add: the refusal in place, nothing pretended", async () => {
    mockSet.mockRejectedValue(opsRefusal(403, "own-shop"));
    renderOrdering();
    await screen.findByTestId("basket-empty");
    fireEvent.click(addButton(ITEM));
    const alert = await within(screen.getByTestId("shop-items")).findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "own-shop");
    expect(alert).toHaveTextContent("The basket was not changed. You own this business, so you cannot order from its shops.");
    expect(within(card(ITEM)).queryByTestId("stepper")).not.toBeInTheDocument();
    expect(await screen.findByTestId("basket-empty")).toBeInTheDocument();
    expect(screen.queryByTestId("checkout-form")).not.toBeInTheDocument();
    expect(screen.queryByTestId("basket-bar")).not.toBeInTheDocument();
  });

  it("409 variant-required on add: the refusal in place", async () => {
    mockSet.mockRejectedValue(opsRefusal(409, "variant-required"));
    renderOrdering();
    await screen.findByTestId("basket-empty");
    fireEvent.click(addButton(ITEM));
    const alert = await within(screen.getByTestId("shop-items")).findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "variant-required");
    expect(alert).toHaveTextContent("The basket was not changed. This item has variants: choose the variant.");
  });
});

describe("ShopOrdering — the basket", () => {
  const TWO_LINES = () => basket(
    [
      basketLine(),
      basketLine({ line_id: "line-2", listing_id: KANGA, variant_id: "var-3", title: "Kanga", variant_name: "Green", quantity: 1,
        list_price_cents: 100050, unit_price_cents: 100050, offer: null, line_total_cents: 100050, assisted: true }),
    ],
    // Deliberately NOT what the lines add up to: the panel must show the answer's figures.
    { subtotal_cents: 999900, discount_cents: 12345, total_cents: 777750 },
  );

  it("an empty basket says so and offers no checkout", async () => {
    renderOrdering();
    expect(await screen.findByTestId("basket-empty")).toHaveTextContent("Your basket here is empty.");
    expect(screen.queryByTestId("basket-lines")).not.toBeInTheDocument();
    expect(screen.queryByTestId("basket-clear")).not.toBeInTheDocument();
    expect(screen.queryByTestId("basket-checkout")).not.toBeInTheDocument();
    expect(screen.queryByTestId("basket-bar")).not.toBeInTheDocument();
  });

  it("lines and totals are rendered exactly as returned — nothing is recomputed from the lines", async () => {
    mockBasket.mockResolvedValue(TWO_LINES());
    renderOrdering();
    await screen.findByTestId("basket-lines");
    expect(screen.getAllByTestId("basket-line").map((r) => r.getAttribute("data-line-id"))).toEqual(["line-1", "line-2"]);

    const first = line("line-1");
    expect(first).toHaveTextContent("T-shirt");
    expect(within(first).getByTestId("basket-line-offer")).toHaveTextContent("December 10% (10% off)");
    expect(within(first).getByLabelText("Quantity of T-shirt")).toHaveTextContent(/^2$/);
    const unit = within(first).getByTestId("item-price");
    expect(unit.querySelector("strong")).toHaveTextContent(/^KES 1,080$/);
    expect(unit.querySelector("s")).toHaveTextContent(/^KES 1,200$/);
    expect(within(first).getByTestId("basket-line-total")).toHaveTextContent(/^KES 2,160$/);

    const second = line("line-2");
    expect(second).toHaveTextContent("Kanga");
    expect(second).toHaveTextContent("Green");
    expect(second).toHaveTextContent("Set by the shop for you");
    expect(within(second).queryByTestId("basket-line-offer")).not.toBeInTheDocument();
    expect(within(second).getByLabelText("Quantity of Kanga — Green")).toHaveTextContent(/^1$/);
    expect(within(second).getByTestId("item-price").querySelector("s")).toBeNull();
    expect(within(second).getByTestId("basket-line-total")).toHaveTextContent(/^KES 1,000\.50$/);

    expect(screen.getByTestId("basket-subtotal")).toHaveTextContent(/^KES 9,999$/);
    expect(screen.getByTestId("basket-discount")).toHaveTextContent(/^−KES 123\.45$/);
    expect(screen.getByTestId("basket-total")).toHaveTextContent(/^KES 7,777\.50$/);
    expect(screen.getByTestId("basket-checkout")).toHaveTextContent("KES 7,777.50");
    // What a naive sum of the two lines would be appears nowhere.
    expect(pageText()).not.toContain("3,160.50");
    expect(pageText()).not.toContain("3,400.50");
  });

  it("no discount in the answer: a dash, not a zero amount", async () => {
    mockBasket.mockResolvedValue(basket([basketLine({ offer: null, unit_price_cents: 120000, line_total_cents: 240000 })], { discount_cents: 0, total_cents: 240000 }));
    renderOrdering();
    expect(await screen.findByTestId("basket-discount")).toHaveTextContent(/^—$/);
  });

  it("a line’s stepper sends the server’s quantity ± 1 for that item (and its variant)", async () => {
    mockBasket.mockResolvedValue(TWO_LINES());
    mockSet.mockResolvedValue(TWO_LINES());
    renderOrdering();
    await screen.findByTestId("basket-lines");
    fireEvent.click(within(line("line-2")).getByRole("button", { name: "One more Kanga — Green" }));
    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    expect(mockSet).toHaveBeenLastCalledWith(SESSION, SHOP, { listing_id: KANGA, variant_id: "var-3", quantity: 2 });
    expect(Object.keys(mockSet.mock.calls[0][2]).sort()).toEqual(["listing_id", "quantity", "variant_id"]);
    await waitFor(() => expect(within(line("line-1")).getByTestId("stepper-less")).toBeEnabled());
    fireEvent.click(within(line("line-1")).getByRole("button", { name: "One less T-shirt" }));
    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(2));
    expect(mockSet).toHaveBeenLastCalledWith(SESSION, SHOP, { listing_id: ITEM, variant_id: null, quantity: 1 });
  });

  it("removing a line sends quantity 0", async () => {
    mockBasket.mockResolvedValueOnce(basket([basketLine()]));
    mockBasket.mockResolvedValue(basket([]));
    mockSet.mockResolvedValue(basket([]));
    renderOrdering();
    await screen.findByTestId("basket-lines");
    fireEvent.click(within(line("line-1")).getByTestId("basket-line-remove"));
    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    expect(mockSet).toHaveBeenCalledWith(SESSION, SHOP, { listing_id: ITEM, variant_id: null, quantity: 0 });
    expect(await screen.findByTestId("basket-empty")).toBeInTheDocument();
  });

  it("“Clear” abandons the basket of this shop", async () => {
    mockBasket.mockResolvedValueOnce(basket([basketLine()]));
    mockBasket.mockResolvedValue(basket([]));
    mockAbandon.mockResolvedValue(undefined);
    renderOrdering();
    fireEvent.click(await screen.findByTestId("basket-clear"));
    await waitFor(() => expect(mockAbandon).toHaveBeenCalledTimes(1));
    expect(mockAbandon).toHaveBeenCalledWith(SESSION, SHOP);
    expect(mockSet).not.toHaveBeenCalled();
    expect(await screen.findByTestId("basket-empty")).toBeInTheDocument();
  });

  it("the basket could not be emptied: said in place, the lines stay", async () => {
    mockBasket.mockResolvedValue(basket([basketLine()]));
    mockAbandon.mockRejectedValue(opsRefusal(503, "unavailable"));
    renderOrdering();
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
    renderOrdering();
    await screen.findByTestId("basket-lines");
    const row = line("line-1");
    expect(row).toHaveAttribute("data-problem", problem);
    expect(within(row).getByTestId("basket-line-problem")).toHaveTextContent(sentence);
    expect(within(row).getByTestId("basket-line-problem")).toHaveAttribute("role", "alert");
    expect(pageText()).not.toMatch(/\d+\s+(left|in stock|available)/i);
  });

  it("a line without a problem shows none", async () => {
    mockBasket.mockResolvedValue(basket([basketLine()]));
    renderOrdering();
    await screen.findByTestId("basket-lines");
    expect(line("line-1")).toHaveAttribute("data-problem", "");
    expect(screen.queryByTestId("basket-line-problem")).not.toBeInTheDocument();
  });

  it("narrow screens: a basket bar with the server’s count and total opens the order sheet", async () => {
    mockBasket.mockResolvedValue(TWO_LINES());
    renderOrdering();
    const bar = await screen.findByTestId("basket-bar");
    expect(bar).toHaveTextContent("3");                 // 2 + 1, the quantities the server holds
    expect(bar).toHaveTextContent("View your order");
    expect(bar).toHaveTextContent("KES 7,777.50");      // the answer's total, not a sum of the lines
    const panel = screen.getByRole("complementary", { name: "Your order" });
    expect(panel).not.toHaveClass("st-shop__panel--open");
    fireEvent.click(bar);
    expect(panel).toHaveClass("st-shop__panel--open");
    expect(screen.queryByTestId("basket-bar")).not.toBeInTheDocument();
    fireEvent.click(within(panel).getByRole("button", { name: "Close your order" }));
    expect(panel).not.toHaveClass("st-shop__panel--open");
    expect(screen.getByTestId("basket-bar")).toBeInTheDocument();
  });
});

describe("ShopOrdering — placing the order", () => {
  const ONE_LINE = (over: Partial<BasketOut> = {}) => basket([basketLine()], over);
  const placed = (id = "order-77", replayed = false) => ({ result: shopOrder({ id }, "customer"), replayed });

  it("one method offered: it is the only choice, preselected, and the order can be placed", async () => {
    mockBasket.mockResolvedValue(ONE_LINE());
    renderOrdering();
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
    renderOrdering();
    const form = await screen.findByTestId("checkout-form");
    expect(within(form).getAllByRole("radio")).toHaveLength(1);
    expect(within(form).getByRole("radio", { name: "Delivery" })).toBeChecked();
    await placeOrder(1);
    expect(mockCheckout.mock.calls[0][2]).toEqual({ fulfilment_method: "delivery" });
  });

  it("two methods offered: “Place the order” stays disabled until one is chosen", async () => {
    mockBasket.mockResolvedValue(ONE_LINE({ fulfilment: BOTH }));
    mockCheckout.mockResolvedValue(placed());
    renderOrdering();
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
    renderOrdering();
    const form = await screen.findByTestId("checkout-form");
    expect(within(form).queryByRole("radio")).not.toBeInTheDocument();
    expect(form).toHaveTextContent("This shop states no way of receiving an order.");
    expect(screen.getByTestId("basket-checkout")).toBeDisabled();
    fireEvent.submit(form);
    expect(mockCheckout).not.toHaveBeenCalled();
  });

  it("checkout sends the method and an Idempotency-Key — no price, no total — then shows the placed order with its link", async () => {
    mockBasket.mockResolvedValue(ONE_LINE());
    mockCheckout.mockResolvedValue(placed("order-77"));
    renderOrdering();
    await screen.findByTestId("checkout-form");
    await placeOrder(1);
    expect(mockCheckout).toHaveBeenCalledWith(SESSION, SHOP, { fulfilment_method: "collection" }, expect.any(String));
    expect(mockCheckout.mock.calls[0]).toHaveLength(4);
    expect(Object.keys(mockCheckout.mock.calls[0][2])).toEqual(["fulfilment_method"]);
    expect(checkoutKey(0).trim().length).toBeGreaterThanOrEqual(16);

    // The customer stays in the shop: the panel says the order is placed and links to it.
    const done = await screen.findByTestId("order-placed");
    expect(done).toHaveAttribute("role", "status");
    expect(done).toHaveTextContent("Order placed");
    expect(done).toHaveTextContent("No payment was taken");
    expect(screen.queryByTestId("order-page")).not.toBeInTheDocument();
    expect(screen.queryByTestId("checkout-form")).not.toBeInTheDocument();
    expect(toast.success).toHaveBeenCalledWith("Order placed. No payment was taken.");
    noPaidClaim();
    const open = within(done).getByTestId("order-placed-open");
    expect(open).toHaveAttribute("href", "/trade/orders/order-77");
    fireEvent.click(open);
    expect(await screen.findByTestId("order-page")).toBeInTheDocument();
  });

  it("the placed order’s id is encoded in its link; “Keep shopping” returns to the basket panel", async () => {
    mockBasket.mockResolvedValueOnce(ONE_LINE());
    mockBasket.mockResolvedValue(basket([]));
    mockCheckout.mockResolvedValue(placed("order 8/x"));
    renderOrdering();
    await screen.findByTestId("checkout-form");
    await placeOrder(1);
    const done = await screen.findByTestId("order-placed");
    expect(within(done).getByTestId("order-placed-open")).toHaveAttribute("href", "/trade/orders/order%208%2Fx");
    fireEvent.click(within(done).getByRole("button", { name: "Keep shopping" }));
    expect(screen.queryByTestId("order-placed")).not.toBeInTheDocument();
    expect(await screen.findByTestId("basket-empty")).toBeInTheDocument();
  });

  it("a note to the shop is sent trimmed; a blank one is not sent", async () => {
    mockBasket.mockResolvedValue(ONE_LINE());
    mockCheckout.mockResolvedValue(placed());
    renderOrdering();
    await screen.findByTestId("checkout-form");
    fireEvent.change(screen.getByLabelText(/Note to the shop/), { target: { value: "   after 5 pm  " } });
    await placeOrder(1);
    expect(mockCheckout).toHaveBeenCalledWith(SESSION, SHOP, { fulfilment_method: "collection", customer_note: "after 5 pm" }, expect.any(String));
    expect(Object.keys(mockCheckout.mock.calls[0][2]).sort()).toEqual(["customer_note", "fulfilment_method"]);
  });

  it("a note of spaces only is left out of the request", async () => {
    mockBasket.mockResolvedValue(ONE_LINE());
    mockCheckout.mockResolvedValue(placed());
    renderOrdering();
    await screen.findByTestId("checkout-form");
    fireEvent.change(screen.getByLabelText(/Note to the shop/), { target: { value: "    " } });
    await placeOrder(1);
    expect(mockCheckout.mock.calls[0][2]).toEqual({ fulfilment_method: "collection" });
  });

  it("while the order is being placed nothing can be sent a second time", async () => {
    mockBasket.mockResolvedValue(ONE_LINE());
    mockCheckout.mockReturnValue(new Promise(() => undefined));
    renderOrdering();
    await screen.findByTestId("checkout-form");
    await placeOrder(1);
    const button = screen.getByTestId("basket-checkout");
    await waitFor(() => expect(button).toHaveTextContent("Placing the order…"));
    expect(button).toBeDisabled();
    fireEvent.click(button);
    expect(screen.getByTestId("basket-clear")).toBeDisabled();
    expect(within(line("line-1")).getByTestId("basket-line-remove")).toBeDisabled();
    expect(within(line("line-1")).getByTestId("stepper-more")).toBeDisabled();
    expect(within(line("line-1")).getByTestId("stepper-less")).toBeDisabled();
    expect(within(card(ITEM)).getByTestId("stepper-more")).toBeDisabled();
    expect(mockCheckout).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId("order-placed")).not.toBeInTheDocument();
  });

  it("the no-payment statement is there, and nothing says “paid”", async () => {
    mockItems.mockResolvedValue(itemsPage([publicItem(), kanga()]));
    mockBasket.mockResolvedValue(ONE_LINE());
    renderOrdering();
    const note = await screen.findByTestId("checkout-payment-note");
    expect(note).toHaveTextContent("Placing the order takes no payment: Weespas does not collect or record money for shop orders yet.");
    expect(note).toHaveAttribute("role", "note");
    await screen.findAllByTestId("shop-item");
    noPaidClaim();
  });
});

describe("ShopOrdering — the Idempotency-Key of a checkout", () => {
  const ONE_LINE = () => basket([basketLine()]);
  const placed = (replayed = false) => ({ result: shopOrder({ id: "order-77" }, "customer"), replayed });

  it("a retry after a network fault re-uses the SAME key — and a replayed answer still shows the order", async () => {
    mockBasket.mockResolvedValue(ONE_LINE());
    mockCheckout.mockRejectedValueOnce(new Error("Failed to fetch"));
    mockCheckout.mockResolvedValueOnce(placed(true));
    renderOrdering();
    const form = await screen.findByTestId("checkout-form");
    await placeOrder(1);
    const alert = await within(form).findByTestId("ops-refusal");
    expect(alert).toHaveTextContent("No order was placed. Couldn’t reach the service. Check your connection and try again.");
    expect(screen.queryByTestId("order-placed")).not.toBeInTheDocument();

    await placeOrder(2);
    expect(checkoutKey(0)).toBeTruthy();
    expect(checkoutKey(1)).toBe(checkoutKey(0));
    expect(mockCheckout.mock.calls[1][2]).toEqual(mockCheckout.mock.calls[0][2]);
    const done = await screen.findByTestId("order-placed");
    expect(done).toHaveTextContent("This order was already placed");
    expect(within(done).getByTestId("order-placed-open")).toHaveAttribute("href", "/trade/orders/order-77");
    expect(toast.success).toHaveBeenCalledWith("This order was already placed.");
  });

  it("a retry after a 503 re-uses the same key too", async () => {
    mockBasket.mockResolvedValue(ONE_LINE());
    mockCheckout.mockRejectedValueOnce(opsRefusal(503, "unavailable"));
    mockCheckout.mockResolvedValueOnce(placed());
    renderOrdering();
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
    renderOrdering();
    const form = await screen.findByTestId("checkout-form");
    await placeOrder(1);
    expect(await within(form).findByTestId("ops-refusal")).toHaveAttribute("data-code", "insufficient-stock");
    await placeOrder(2);
    expect(checkoutKey(0)).toBeTruthy();
    expect(checkoutKey(1)).toBeTruthy();
    expect(checkoutKey(1)).not.toBe(checkoutKey(0));
  });

  it("after the basket changes (a line’s stepper) the next attempt uses a DIFFERENT key, even if the last outcome was unknown", async () => {
    mockBasket.mockResolvedValueOnce(ONE_LINE());
    mockBasket.mockResolvedValueOnce(ONE_LINE()); // the re-read after the failed checkout
    mockBasket.mockResolvedValue(basket([basketLine({ quantity: 3, line_total_cents: 324000 })]));
    mockSet.mockResolvedValue(basket([basketLine({ quantity: 3, line_total_cents: 324000 })]));
    mockCheckout.mockRejectedValueOnce(new Error("Failed to fetch"));
    mockCheckout.mockResolvedValueOnce(placed());
    renderOrdering();
    const form = await screen.findByTestId("checkout-form");
    await placeOrder(1);
    await within(form).findByTestId("ops-refusal");

    fireEvent.click(within(line("line-1")).getByTestId("stepper-more"));
    await waitFor(() => expect(mockSet).toHaveBeenCalledWith(SESSION, SHOP, { listing_id: ITEM, variant_id: null, quantity: 3 }));
    // The earlier attempt's message goes with the basket it was about.
    await waitFor(() => expect(within(screen.getByTestId("checkout-form")).queryByTestId("ops-refusal")).not.toBeInTheDocument());
    await waitFor(() => expect(within(line("line-1")).getByLabelText("Quantity of T-shirt")).toHaveTextContent(/^3$/));

    await placeOrder(2);
    expect(checkoutKey(1)).toBeTruthy();
    expect(checkoutKey(1)).not.toBe(checkoutKey(0));
  });

  it("a change from the item card is also a basket change: a different key", async () => {
    mockBasket.mockResolvedValue(ONE_LINE());
    mockSet.mockResolvedValue(ONE_LINE());
    mockCheckout.mockRejectedValueOnce(new Error("Failed to fetch"));
    mockCheckout.mockResolvedValueOnce(placed());
    renderOrdering();
    const form = await screen.findByTestId("checkout-form");
    await placeOrder(1);
    await within(form).findByTestId("ops-refusal");
    fireEvent.click(within(card(ITEM)).getByTestId("stepper-more"));
    await waitFor(() => expect(mockSet).toHaveBeenCalledWith(SESSION, SHOP, { listing_id: ITEM, variant_id: null, quantity: 3 }));
    await placeOrder(2);
    expect(checkoutKey(1)).not.toBe(checkoutKey(0));
  });

  it("changing what is asked for (the note) after an unknown outcome is a different request: a different key", async () => {
    mockBasket.mockResolvedValue(ONE_LINE());
    mockCheckout.mockRejectedValueOnce(new Error("Failed to fetch"));
    mockCheckout.mockResolvedValueOnce(placed());
    renderOrdering();
    const form = await screen.findByTestId("checkout-form");
    await placeOrder(1);
    await within(form).findByTestId("ops-refusal");
    fireEvent.change(screen.getByLabelText(/Note to the shop/), { target: { value: "ring the bell" } });
    await placeOrder(2);
    expect(mockCheckout.mock.calls[1][2]).toEqual({ fulfilment_method: "collection", customer_note: "ring the bell" });
    expect(checkoutKey(1)).not.toBe(checkoutKey(0));
  });

  it("changing the way of receiving after an unknown outcome is a different request: a different key", async () => {
    mockBasket.mockResolvedValue(basket([basketLine()], { fulfilment: BOTH }));
    mockCheckout.mockRejectedValueOnce(new Error("Failed to fetch"));
    mockCheckout.mockResolvedValueOnce(placed());
    renderOrdering();
    const form = await screen.findByTestId("checkout-form");
    fireEvent.click(within(form).getByRole("radio", { name: "Collection" }));
    await placeOrder(1);
    await within(form).findByTestId("ops-refusal");
    fireEvent.click(within(form).getByRole("radio", { name: "Delivery" }));
    await placeOrder(2);
    expect(mockCheckout.mock.calls[1][2]).toEqual({ fulfilment_method: "delivery" });
    expect(checkoutKey(1)).not.toBe(checkoutKey(0));
  });
});

describe("ShopOrdering — a refused checkout", () => {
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
    renderOrdering();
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
    expect(screen.queryByTestId("order-placed")).not.toBeInTheDocument();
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
    renderOrdering();
    const form = await screen.findByTestId("checkout-form");
    await placeOrder(1);
    const alert = await within(form).findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "basket-unavailable");
    expect(alert).toHaveTextContent("No order was placed. Something in the basket is no longer available. Nothing was ordered.");
    expect(within(form).getByTestId("checkout-problem-lines")).toHaveTextContent("T-shirt: No longer available — remove it to place the order.");
    expect(screen.queryByTestId("order-placed")).not.toBeInTheDocument();
  });

  it("a blocking line the basket no longer lists is still reported", async () => {
    mockBasket.mockResolvedValue(basket([basketLine()]));
    mockCheckout.mockRejectedValue(opsRefusal(409, "basket-unavailable", {
      lines: [{ line_id: "line-gone", listing_id: "item-gone", variant_id: null, problem: "unavailable" }],
    }));
    renderOrdering();
    const form = await screen.findByTestId("checkout-form");
    await placeOrder(1);
    expect(await within(form).findByTestId("checkout-problem-lines")).toHaveTextContent("A line: No longer available — remove it to place the order.");
  });

  it("409 fulfilment-method-not-offered: no order, the refusal, no list of lines", async () => {
    mockBasket.mockResolvedValue(basket([basketLine()], { fulfilment: BOTH }));
    mockCheckout.mockRejectedValue(opsRefusal(409, "fulfilment-method-not-offered"));
    renderOrdering();
    const form = await screen.findByTestId("checkout-form");
    fireEvent.click(within(form).getByRole("radio", { name: "Delivery" }));
    await placeOrder(1);
    const alert = await within(form).findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "fulfilment-method-not-offered");
    expect(alert).toHaveTextContent("No order was placed. This shop does not offer that way of receiving the order.");
    expect(within(form).queryByTestId("checkout-problem-lines")).not.toBeInTheDocument();
    expect(screen.queryByTestId("order-placed")).not.toBeInTheDocument();
    expect(mockCheckout.mock.calls[0][2]).toEqual({ fulfilment_method: "delivery" });
  });

  it("403 own-shop at checkout: no order, the refusal", async () => {
    mockBasket.mockResolvedValue(basket([basketLine()]));
    mockCheckout.mockRejectedValue(opsRefusal(403, "own-shop"));
    renderOrdering();
    const form = await screen.findByTestId("checkout-form");
    await placeOrder(1);
    const alert = await within(form).findByTestId("ops-refusal");
    expect(alert).toHaveAttribute("data-code", "own-shop");
    expect(alert).toHaveTextContent("No order was placed. You own this business, so you cannot order from its shops.");
    expect(screen.queryByTestId("order-placed")).not.toBeInTheDocument();
  });
});

describe("ShopOrdering — public shapes only", () => {
  it("with everything rendered and used: only the public / self reads, no member route, no stock figure", async () => {
    // Even if a private field slipped into an answer, the surface has nowhere to show it.
    const leaky = { ...publicItem(), stock_qty: 4137, low_stock_threshold: 6229, sku: "TS-M-BLU-PRIVATE" } as PublicItem;
    mockItems.mockResolvedValue(itemsPage([leaky, kanga(), publicItem({ id: "item-3", title: "Sukuma", in_stock: false })]));
    mockBasket.mockResolvedValue(basket([
      basketLine(),
      basketLine({ line_id: "line-2", listing_id: KANGA, variant_id: "var-1", title: "Kanga", variant_name: "Red", available: false, problem: "insufficient-stock" }),
    ]));
    mockSet.mockResolvedValue(basket([basketLine({ quantity: 3 })]));
    renderOrdering();
    await waitFor(() => expect(screen.getAllByTestId("shop-item")).toHaveLength(3));
    await screen.findByTestId("basket-lines");
    fireEvent.click(variantChip(KANGA, "var-1"));
    fireEvent.click(within(card(ITEM)).getByTestId("stepper-more"));
    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(within(card(ITEM)).getByTestId("stepper-more")).toBeEnabled());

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
