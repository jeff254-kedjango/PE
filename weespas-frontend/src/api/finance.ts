// Shop-side finance client (Commerce M10 / WP-C10) — the money of a shop order as the SHOP's people reach it:
// payments, the linked corrections, the financial records and receipts the Owner reads, and delegations.
//
// Reference: commerce/routers/finance.py, commerce/schemas/finance.py, docs/commerce/financial-records.md,
// docs/commerce/financial-authority.md. Same transport as api/shopOperations.ts (the commerce-scoped bearer).
//
// AUTHORITY IS THE SERVER'S, AND IT IS DEFAULT DENY. Nothing here decides who may record money:
//   * `GET /shops/{id}/financial-authority` says, for the caller, at this moment, the outcome of every financial
//     permission (allowed | denied | approval_required), the reason of each denial, the delegations it holds, which
//     actions it may lend (`delegable`) and the policy in force. With no Owner-approved financial authority that
//     policy is "default deny …" and every write is denied — the production default.
//   * every write is authorised again by the server and by PostgreSQL; a refusal is a ShopOpsError and is shown.
//
// EVERY FINANCIAL WRITE NEEDS AN Idempotency-Key that stands for ONE intent (one exact request). The caller makes
// the key once per intent and sends the SAME key with the SAME body on a retry: the server then answers with the
// first result (`replayed: true`) instead of writing twice. A key that already stood for a different request is
// refused (409 idempotency-key-reused); a key stored before fingerprints existed can never be verified as the same
// request (409 idempotency-key-unverifiable). Neither writes anything.
//
// APPROVAL. An `approval_required` action answered 403 `approval-required` filed a request (`approvalId`). Once
// somebody else approved it, the SAME request (same path, same body bytes) is sent again with X-PE-Approval-Id.
//
// MONEY is integer minor units. NO MONEY MOVES: cash is a record of what the shop received; the "rail" is the
// inert stub (services/payment_rail.py). Commission on shop-order sales is NOT ASSESSED. A receipt is NOT A TAX
// INVOICE.
import type { CommerceSession } from './commerce';
import { opsRequest } from './shopOperations';
import type { CustomerReceipt } from './receipts';

// ----------------------------- permissions (commerce/core/permissions.py) -----------------------------

/** The financial permission each route declares — looked up in the financial-authority answer, never guessed. */
export const FIN_PERMISSION = {
  cash: 'payments.cash.record',
  rail: 'payments.payment.take',
  refund: 'payments.refund.issue',
  reversal: 'payments.reversal.issue',
  correction: 'payments.correction.record',
  adjustment: 'payments.adjustment.record',
  chargeback: 'payments.chargeback.record',
  delegationGrant: 'staff.delegation.grant',
  delegationRevoke: 'staff.delegation.revoke',
  delegationRead: 'staff.delegation.read',
  /** General engine (`…/permissions/mine`): the Owner's read-only view. */
  statementRead: 'records.statement.read',
  receiptRead: 'records.receipt.read',
} as const;

export type MoneyAction = 'cash' | 'rail' | 'refund' | 'reversal' | 'correction' | 'adjustment' | 'chargeback';
export const MONEY_ACTIONS: readonly MoneyAction[] = ['cash', 'rail', 'refund', 'reversal', 'correction', 'adjustment', 'chargeback'];

const ACTION_PATH: Record<MoneyAction, string> = {
  cash: 'payments/cash', rail: 'payments/rail', refund: 'refunds', reversal: 'reversals', correction: 'corrections',
  adjustment: 'adjustments', chargeback: 'chargebacks',
};

export const REASON_MIN = 3;
export const REASON_MAX = 300;
export const RECORD_TYPES = ['payment', 'settlement', 'refund', 'reversal', 'correction', 'chargeback', 'adjustment'] as const;
export const DELEGATION_STATES = ['scheduled', 'active', 'expired', 'revoked'] as const;
export type DelegationState = (typeof DELEGATION_STATES)[number];

// ----------------------------- shapes (commerce/schemas/finance.py) -----------------------------

export type FinancialOutcome = 'allowed' | 'denied' | 'approval_required';

export interface FinancialRecord {
  id: string;
  shop_order_id: string;
  shop_id: string;
  business_id: string;
  seq: number;
  record_type: string;
  method: string | null;
  original_record_id: string | null;
  payment_record_id: string | null;
  amount_cents: number;
  effect_cents: number;
  currency: string;
  commission_cents: number | null;
  net_to_shop_cents: number | null;
  /** A settlement: "not_assessed" — no Owner-approved commission applies to shop-order sales. */
  commission_status: string | null;
  rail_ref: string | null;
  reason: string | null;
  actor_user_uuid: string;
  actor_role: string;
  permission: string;
  delegation_id: string | null;
  correlation_id: string;
  state_before: string;
  state_after: string;
  classification: string;
  prev_hash: string | null;
  row_hash: string;
  created_at: string;
}

export interface FinancialTotals {
  paid_cents: number;
  refunded_cents: number;
  reversed_cents: number;
  charged_back_cents: number;
  adjustments_cents: number;
  net_cents: number;
  reconciles: boolean;
}

export interface OrderFinancial {
  shop_order_id: string;
  shop_id: string;
  currency: string;
  order_total_cents: number;
  fulfilment_status: string;
  financial_state: string;
  totals: FinancialTotals;
  chain_verified: boolean;
  records: FinancialRecord[] | null;
}

export interface RecordPage {
  items: FinancialRecord[];
  next_cursor: string | null;
}

export interface ChannelStatus {
  channel: string;
  status: string;
  failure_code: string | null;
  attempt: number;
  at: string;
}

export interface ReceiptDelivery {
  event_id: string;
  state: string;
  attempts: number;
  channels: ChannelStatus[];
}

/** The receipt as the SHOP's side reads it: the customer's receipt plus the shop's confidential side. */
export interface ShopReceipt extends CustomerReceipt {
  buyer_uuid: string | null;
  net_to_shop_cents: number | null;
  rail_ref: string | null;
  issued_by: string | null;
  payment_record_id: string | null;
  settlement_record_id: string | null;
  delivery: ReceiptDelivery | null;
}

export interface ShopReceiptPage {
  items: ShopReceipt[];
  next_cursor: string | null;
}

export interface FinancialWrite {
  record: FinancialRecord;
  settlement: FinancialRecord | null;
  receipt: ShopReceipt | null;
  financial: OrderFinancial;
  /** True: the server returned the FIRST result of this Idempotency-Key again and wrote nothing. */
  replayed: boolean;
}

export interface DelegationRevocation {
  revoked_by: string;
  revoked_role: string;
  cause: string;
  reason: string;
  revoked_at: string;
}

export interface DelegationUse {
  record_id: string;
  shop_order_id: string;
  record_type: string;
  permission: string;
  amount_cents: number;
  currency: string;
  correlation_id: string;
  at: string;
}

export interface Delegation {
  id: string;
  business_id: string;
  shop_id: string;
  granted_by: string;
  staff_user_uuid: string;
  actions: string[];
  starts_at: string;
  expires_at: string;
  reason: string;
  limits: Record<string, unknown> | null;
  state: DelegationState | string;
  created_at: string;
  classification: string;
  revocation: DelegationRevocation | null;
  uses: DelegationUse[] | null;
}

/** GET /shops/{id}/financial-authority — what the caller may do with money in this shop RIGHT NOW. */
export interface FinancialAuthority {
  shop_id: string;
  role: string;
  /** "default deny (no Owner-approved financial authority)" or "approved financial authority (…)". Verbatim. */
  policy: string;
  permissions: Record<string, FinancialOutcome | string>;
  /** Why each denied permission is denied (permission-denied | delegation-required | delegation-expired | …). */
  reasons: Record<string, string>;
  /** The delegations the caller received in this shop, with its own uses. */
  delegations: Delegation[];
  /** The payment actions the caller may lend right now ([] for the Owner, Staff and under default deny). Absent on
   *  a service that predates the field. */
  delegable?: string[];
  limits_enabled: boolean;
}

// ----------------------------- requests -----------------------------

export interface PaymentBody { amount_cents: number; currency?: string }
export interface RefundBody { amount_cents: number; reason: string }
export interface ReversalBody { reason: string }
export interface CorrectionBody { original_record_id: string; amount_cents: number; direction: 'increase' | 'decrease'; reason: string }
export interface AdjustmentBody { amount_cents: number; direction: 'increase' | 'decrease'; reason: string; original_record_id?: string }
export type MoneyBody = PaymentBody | RefundBody | ReversalBody | CorrectionBody | AdjustmentBody;

/** ONE intent of a financial write: the action, the exact body and the Idempotency-Key that stands for them. A
 *  retry sends the same intent; `approvalId` is added once the request the first attempt filed was approved. */
export interface MoneyIntent {
  action: MoneyAction;
  body: MoneyBody;
  idempotencyKey: string;
  approvalId?: string;
}

export interface DelegationBody {
  staff_user_uuid: string;
  actions: string[];
  expires_at: string;
  starts_at?: string;
  reason: string;
}

const enc = encodeURIComponent;
const shop = (shopId: string) => `/shops/${enc(shopId)}`;
const order = (shopId: string, orderId: string) => `${shop(shopId)}/shop-orders/${enc(orderId)}`;

async function ask<T>(session: CommerceSession, path: string, options?: Parameters<typeof opsRequest>[2]): Promise<T> {
  return (await opsRequest<T>(session, path, options)).data;
}

export function getFinancialAuthority(session: CommerceSession, shopId: string): Promise<FinancialAuthority> {
  return ask(session, `${shop(shopId)}/financial-authority`);
}

/** Send one intent. The key and the body are the intent's own — never regenerated here. */
export function sendMoneyIntent(session: CommerceSession, shopId: string, orderId: string, intent: MoneyIntent): Promise<FinancialWrite> {
  return ask(session, `${order(shopId, orderId)}/${ACTION_PATH[intent.action]}`, {
    method: 'POST', body: intent.body, idempotencyKey: intent.idempotencyKey, approvalId: intent.approvalId,
  });
}

export function getOrderFinancial(session: CommerceSession, shopId: string, orderId: string): Promise<OrderFinancial> {
  return ask(session, `${order(shopId, orderId)}/financial`);
}

export function listFinancialRecords(
  session: CommerceSession, shopId: string, q: { record_type?: string; limit?: number; cursor?: string } = {},
): Promise<RecordPage> {
  return ask(session, `${shop(shopId)}/financial-records`, { query: q });
}

export function listShopReceipts(session: CommerceSession, shopId: string, q: { limit?: number; cursor?: string } = {}): Promise<ShopReceiptPage> {
  return ask(session, `${shop(shopId)}/shop-receipts`, { query: q });
}

export function getShopReceipt(session: CommerceSession, shopId: string, receiptId: string): Promise<ShopReceipt> {
  return ask(session, `${shop(shopId)}/shop-receipts/${enc(receiptId)}`);
}

export function listDelegations(session: CommerceSession, shopId: string, state?: string): Promise<{ items: Delegation[] }> {
  return ask(session, `${shop(shopId)}/financial-delegations`, { query: { state } });
}

/** One delegation with every use of it. */
export function getDelegation(session: CommerceSession, shopId: string, delegationId: string): Promise<Delegation> {
  return ask(session, `${shop(shopId)}/financial-delegations/${enc(delegationId)}`);
}

export function grantDelegation(session: CommerceSession, shopId: string, body: DelegationBody): Promise<Delegation> {
  return ask(session, `${shop(shopId)}/financial-delegations`, { method: 'POST', body });
}

export function revokeDelegation(session: CommerceSession, shopId: string, delegationId: string, reason: string): Promise<Delegation> {
  return ask(session, `${shop(shopId)}/financial-delegations/${enc(delegationId)}/revoke`, { method: 'POST', body: { reason } });
}

/** The delegations the signed-in person received, in every shop, with its own uses. */
export function listMyDelegations(session: CommerceSession): Promise<{ items: Delegation[] }> {
  return ask(session, '/me/financial-delegations');
}
