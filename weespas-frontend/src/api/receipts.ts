// Customer receipts client (Commerce M10 / WP-C10) — the signed-in person's OWN receipts of shop-order sales.
//
// Reference: docs/commerce/receipts-and-notifications.md. SELF routes only:
//   GET /me/shop-orders/{order_id}/receipt   the receipt of one of the caller's orders (404: none, or not theirs)
//   GET /me/shop-receipts/{receipt_id}       one of the caller's receipts
//   GET /me/shop-receipts                    the caller's receipts, newest first
// Another person's order or receipt is the backend's uniform 404 — this client never asks a shop route.
//
// WHAT THE CUSTOMER'S RECEIPT CARRIES (schemas/finance.py MyShopReceiptOut): the shop, the lines, what was paid
// and how, the hashes and the label. NOT the shop's commission or net, who at the shop took the payment, the
// buyer id or the notification delivery record. A receipt is NOT A TAX INVOICE: every payload says so
// (`tax_notice`, `tax_invoice: false`, `document_type: customer_receipt`) and the screen always shows the label.
//
// COMMISSION. The shop-order commission is not approved: new sales record it as NOT ASSESSED. The customer payload
// does not carry it at all today. Should a payload ever carry `commission_status`, a screen shows a commission ONLY
// when it is exactly "assessed" and an amount is present (`assessedCommission`) — never inferred from a number.
import type { CommerceSession } from './commerce';
import { ShopOpsError, opsRequest } from './shopOperations';

/** The label every receipt carries, verbatim (OD-34). */
export const TAX_NOTICE = 'NOT A TAX INVOICE';

export interface ReceiptLine {
  title: string;
  variant_name: string | null;
  quantity: number;
  list_price_cents: number;
  unit_price_cents: number;
  line_total_cents: number;
}

export interface StatutoryInvoice {
  scheme: string;
  reference: string;
  recorded_at: string;
}

/** GET /me/shop-receipts/{id} — the receipt as its customer receives it. */
export interface CustomerReceipt {
  id: string;
  shop_order_id: string;
  shop_id: string;
  shop_name: string;
  currency: string;
  lines: ReceiptLine[];
  line_count: number;
  subtotal_cents: number;
  discount_cents: number;
  total_paid_cents: number;
  payment_method: string;
  issued_at: string;
  chain_tip_hash: string;
  receipt_hash: string;
  /** The order's money state NOW (a refund does not change the receipt; it shows here). Quoted verbatim. */
  financial_state: string;
  returned_cents: number;
  document_type: string;
  tax_invoice: boolean;
  tax_notice: string;
  statutory_invoice: StatutoryInvoice | null;
  /** Not in the customer payload today (see the module text); honoured only if a future contract adds them. */
  commission_status?: string | null;
  commission_cents?: number | null;
}

export interface CustomerReceiptPage {
  items: CustomerReceipt[];
  next_cursor: string | null;
}

const enc = encodeURIComponent;

/** The receipt of one of the caller's orders, or `null` when the backend has none to show (404: no receipt was
 *  issued — the order is not paid — or the order is not the caller's; the two are deliberately indistinguishable). */
export async function getMyOrderReceipt(session: CommerceSession, orderId: string): Promise<CustomerReceipt | null> {
  try {
    return (await opsRequest<CustomerReceipt>(session, `/me/shop-orders/${enc(orderId)}/receipt`)).data;
  } catch (error) {
    if (error instanceof ShopOpsError && error.status === 404) return null;
    throw error;
  }
}

export async function getMyReceipt(session: CommerceSession, receiptId: string): Promise<CustomerReceipt> {
  return (await opsRequest<CustomerReceipt>(session, `/me/shop-receipts/${enc(receiptId)}`)).data;
}

export async function listMyReceipts(
  session: CommerceSession,
  q: { limit?: number; cursor?: string } = {},
): Promise<CustomerReceiptPage> {
  return (await opsRequest<CustomerReceiptPage>(session, '/me/shop-receipts', { query: { limit: q.limit, cursor: q.cursor } })).data;
}

/** The commission to show, or `null`: only an explicitly ASSESSED commission with an amount. "not_assessed",
 *  a missing status, or any other value shows nothing. */
export function assessedCommission(r: Pick<CustomerReceipt, 'commission_status' | 'commission_cents'>): number | null {
  return r.commission_status === 'assessed' && typeof r.commission_cents === 'number' ? r.commission_cents : null;
}
