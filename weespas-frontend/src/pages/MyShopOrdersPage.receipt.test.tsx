// The customer's receipt journey on /trade/orders/:orderId — where the in-app receipt notice links (Weespas inbox
// `link` = /trade/orders/{shop_order_id}). The receipt is asked only once the order reports a money state; a 404 is
// "no receipt"; the label is NOT A TAX INVOICE; no commission is claimed; only the caller's own (self) route is
// asked. (Component level with a mocked client — NOT a browser test.)
import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen } from "@testing-library/react";
import { Route, Routes } from "react-router";

vi.mock("../api/shopOperations", async (importOriginal) => {
  const { mockShopOpsApi } = await import("../test-utils/shopOpsMock");
  return mockShopOpsApi(await importOriginal<typeof import("../api/shopOperations")>());
});
vi.mock("../api/receipts", async (importOriginal) => {
  const real = await importOriginal<typeof import("../api/receipts")>();
  return { ...real, getMyOrderReceipt: vi.fn(), getMyReceipt: vi.fn(), listMyReceipts: vi.fn() };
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
import * as receipts from "../api/receipts";
import type { CustomerReceipt } from "../api/receipts";
import { useAuth } from "../context/AuthContext";
import { useCommerceSession } from "../hooks/useCommerceSession";
import { SESSION, renderTeam } from "../test-utils/governanceHarness";
import { ORDER, opsRefusal, shopOrder } from "../test-utils/shopOpsHarness";
import MyShopOrdersPage from "./MyShopOrdersPage";

const mockOrder = vi.mocked(ops.getMyShopOrder);
const mockReceipt = vi.mocked(receipts.getMyOrderReceipt);

const receipt = (over: Partial<CustomerReceipt> = {}): CustomerReceipt => ({
  id: "rcpt-1", shop_order_id: ORDER, shop_id: "shop-1", shop_name: "Mama Mboga Kiambu", currency: "KES",
  lines: [{ title: "T-shirt", variant_name: "M / Blue", quantity: 2, list_price_cents: 120000, unit_price_cents: 108000,
    line_total_cents: 216000 }],
  line_count: 1, subtotal_cents: 240000, discount_cents: 24000, total_paid_cents: 216000, payment_method: "cash",
  issued_at: "2026-12-15T09:30:00Z", chain_tip_hash: "c".repeat(64), receipt_hash: "a".repeat(64),
  financial_state: "settled", returned_cents: 0, document_type: "customer_receipt", tax_invoice: false,
  tax_notice: "NOT A TAX INVOICE", statutory_invoice: null, ...over,
});

function renderOrder(id = ORDER) {
  return renderTeam(
    <Routes>
      <Route path="/trade/orders/:orderId" element={<MyShopOrdersPage />} />
    </Routes>,
    `/trade/orders/${id}`,
  );
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(useAuth).mockReturnValue({ isAuthenticated: true, token: "t", user: { id: "u-1" } } as ReturnType<typeof useAuth>);
  vi.mocked(useCommerceSession).mockReturnValue({ session: SESSION, isLoading: false, error: null });
});

describe("MyShopOrdersPage — the receipt of the order", () => {
  it("an order with no money state (M9): no receipt section and no receipt request", async () => {
    mockOrder.mockResolvedValue(shopOrder({}, "customer"));
    renderOrder();
    await screen.findByTestId("my-order");
    expect(screen.queryByTestId("my-order-receipt")).not.toBeInTheDocument();
    expect(mockReceipt).not.toHaveBeenCalled();
  });

  it("a settled order: its receipt, asked on the self route, labelled NOT A TAX INVOICE, no commission", async () => {
    mockOrder.mockResolvedValue(shopOrder({ financial_state: "settled", fulfilment_status: "collected", allowed_transitions: [] }, "customer"));
    mockReceipt.mockResolvedValue(receipt());
    renderOrder();
    const shown = await screen.findByTestId("customer-receipt");
    expect(mockReceipt).toHaveBeenCalledTimes(1);
    expect(mockReceipt).toHaveBeenCalledWith(SESSION, ORDER);
    expect(shown).toHaveAttribute("data-receipt-id", "rcpt-1");
    expect(screen.getByTestId("receipt-tax-notice-top").textContent).toBe("NOT A TAX INVOICE");
    expect(screen.getByTestId("receipt-tax-notice-bottom").textContent).toBe("NOT A TAX INVOICE");
    expect(screen.getByTestId("receipt-total")).toHaveTextContent("KES 2,160");
    expect(screen.queryByTestId("receipt-commission")).not.toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/commission/i);
    // the self route only: no shop (member) route was asked for the receipt or the order
    expect(vi.mocked(ops.getShopOrder)).not.toHaveBeenCalled();
    expect(receipts.listMyReceipts).not.toHaveBeenCalled();
  });

  it("a not-assessed commission in a payload is not shown", async () => {
    mockOrder.mockResolvedValue(shopOrder({ financial_state: "settled" }, "customer"));
    mockReceipt.mockResolvedValue(receipt({ commission_status: "not_assessed", commission_cents: 0 }));
    renderOrder();
    await screen.findByTestId("customer-receipt");
    expect(document.body.textContent).not.toMatch(/commission/i);
  });

  it("no receipt issued (the uniform 404 → null): said plainly", async () => {
    mockOrder.mockResolvedValue(shopOrder({ financial_state: "paid" }, "customer"));
    mockReceipt.mockResolvedValue(null);
    renderOrder();
    expect(await screen.findByTestId("my-order-receipt-none")).toHaveTextContent("No receipt has been issued for this order.");
    expect(screen.queryByTestId("customer-receipt")).not.toBeInTheDocument();
  });

  it("a refusal is shown as a refusal, never as a receipt", async () => {
    mockOrder.mockResolvedValue(shopOrder({ financial_state: "settled" }, "customer"));
    mockReceipt.mockRejectedValue(opsRefusal(503, "unavailable"));
    renderOrder();
    expect(await screen.findByTestId("ops-refusal")).toHaveTextContent("The receipt cannot be shown.");
    expect(screen.queryByTestId("customer-receipt")).not.toBeInTheDocument();
  });
});
