// Fixtures and the client boundary for the shop-side finance tests (Commerce M10 / WP-C10). Shapes follow
// commerce/schemas/finance.py. `mockFinanceApi` replaces every NETWORK function of api/finance.ts by a vi.fn()
// that rejects loudly unless a test arranged it — so a screen that asks for something the authority did not
// allow fails the test. Used from a vi.mock factory, so this file imports api/finance for TYPES only.
import { vi } from 'vitest';
import type {
  Delegation, FinancialAuthority, FinancialRecord, FinancialWrite, OrderFinancial, ShopReceipt,
} from '../api/finance';
import { BUSINESS, MANAGER, SHOP, STAFF } from './governanceHarness';
import { CUSTOMER, ORDER } from './shopOpsHarness';

export const FINANCE_NETWORK_FUNCTIONS = [
  'getFinancialAuthority', 'sendMoneyIntent', 'getOrderFinancial', 'listFinancialRecords', 'listShopReceipts',
  'getShopReceipt', 'listDelegations', 'getDelegation', 'grantDelegation', 'revokeDelegation', 'listMyDelegations',
] as const;

export function mockFinanceApi<T extends object>(actual: T): T {
  const mocked: Record<string, unknown> = { ...(actual as Record<string, unknown>) };
  for (const name of FINANCE_NETWORK_FUNCTIONS) {
    mocked[name] = vi.fn(() => Promise.reject(new Error(`unexpected call: ${name}`)));
  }
  return mocked as T;
}

export const DEFAULT_DENY = 'default deny (no Owner-approved financial authority)';
export const APPROVED = 'approved financial authority (owner decision #1 (database-verified))';

const WRITES = [
  'payments.cash.record', 'payments.payment.take', 'payments.refund.issue', 'payments.reversal.issue',
  'payments.correction.record', 'payments.adjustment.record', 'payments.chargeback.record',
];

/** GET /shops/{id}/financial-authority. With no `allowed` it is the production default: default deny, every
 *  write denied (`permission-denied`). `allowed` / `approval` name the permissions the answer marks so. */
export function financialAuthority(
  role: 'owner' | 'manager' | 'staff',
  opts: { policy?: string; allowed?: string[]; approval?: string[]; reason?: string; delegations?: Delegation[]; delegable?: string[] } = {},
): FinancialAuthority {
  const allowed = opts.allowed ?? [];
  const approval = opts.approval ?? [];
  const permissions: Record<string, string> = {};
  const reasons: Record<string, string> = {};
  for (const k of [...WRITES, 'staff.delegation.grant', 'staff.delegation.read', 'staff.delegation.revoke']) {
    const ownerRead = role === 'owner' && (k === 'staff.delegation.read' || k === 'staff.delegation.revoke');
    permissions[k] = allowed.includes(k) || ownerRead ? 'allowed' : approval.includes(k) ? 'approval_required' : 'denied';
    if (permissions[k] === 'denied') reasons[k] = opts.reason ?? 'permission-denied';
  }
  return {
    shop_id: SHOP, role, policy: opts.policy ?? (allowed.length || approval.length ? APPROVED : DEFAULT_DENY),
    permissions, reasons, delegations: opts.delegations ?? [], delegable: opts.delegable ?? [], limits_enabled: false,
  };
}

export function record(over: Partial<FinancialRecord> = {}): FinancialRecord {
  return {
    id: 'rec-1', shop_order_id: ORDER, shop_id: SHOP, business_id: BUSINESS, seq: 1, record_type: 'payment', method: 'cash',
    original_record_id: null, payment_record_id: null, amount_cents: 216000, effect_cents: 216000, currency: 'KES',
    commission_cents: null, net_to_shop_cents: null, commission_status: null, rail_ref: null, reason: null,
    actor_user_uuid: MANAGER, actor_role: 'manager', permission: 'payments.cash.record', delegation_id: null,
    correlation_id: 'corr-1', state_before: 'none', state_after: 'paid', classification: 'confidential',
    prev_hash: null, row_hash: 'h1', created_at: '2026-12-17T09:00:00Z',
    ...over,
  };
}

export const settlement = (over: Partial<FinancialRecord> = {}) => record({
  id: 'rec-2', seq: 2, record_type: 'settlement', method: null, effect_cents: 0, original_record_id: 'rec-1',
  payment_record_id: 'rec-1', commission_cents: 0, net_to_shop_cents: 216000, commission_status: 'not_assessed',
  state_before: 'paid', state_after: 'settled', prev_hash: 'h1', row_hash: 'h2', ...over,
});

export function orderFinancial(over: Partial<OrderFinancial> = {}): OrderFinancial {
  return {
    shop_order_id: ORDER, shop_id: SHOP, currency: 'KES', order_total_cents: 216000, fulfilment_status: 'placed',
    financial_state: 'settled',
    totals: { paid_cents: 216000, refunded_cents: 0, reversed_cents: 0, charged_back_cents: 0, adjustments_cents: 0, net_cents: 216000, reconciles: true },
    chain_verified: true, records: [record(), settlement()],
    ...over,
  };
}

export const unpaid = (): OrderFinancial => orderFinancial({
  financial_state: 'none', records: [],
  totals: { paid_cents: 0, refunded_cents: 0, reversed_cents: 0, charged_back_cents: 0, adjustments_cents: 0, net_cents: 0, reconciles: true },
});

export function shopReceipt(over: Partial<ShopReceipt> = {}): ShopReceipt {
  return {
    id: 'rcpt-1', shop_order_id: ORDER, shop_id: SHOP, shop_name: 'Mama Mboga Kiambu', currency: 'KES',
    lines: [{ title: 'T-shirt', variant_name: 'M / Blue', quantity: 2, list_price_cents: 120000, unit_price_cents: 108000, line_total_cents: 216000 }],
    line_count: 1, subtotal_cents: 240000, discount_cents: 24000, total_paid_cents: 216000, payment_method: 'cash',
    issued_at: '2026-12-17T09:00:00Z', chain_tip_hash: 'h2', receipt_hash: 'rh-1', financial_state: 'settled', returned_cents: 0,
    document_type: 'customer_receipt', tax_invoice: false, tax_notice: 'NOT A TAX INVOICE', statutory_invoice: null,
    buyer_uuid: CUSTOMER, commission_cents: 0, net_to_shop_cents: 216000, commission_status: 'not_assessed', rail_ref: null,
    issued_by: MANAGER, payment_record_id: 'rec-1', settlement_record_id: 'rec-2',
    delivery: { event_id: 'ev-1', state: 'delivered', attempts: 1,
      channels: [{ channel: 'in_app', status: 'delivered', failure_code: null, attempt: 1, at: '2026-12-17T09:00:05Z' },
        { channel: 'sms', status: 'disabled', failure_code: null, attempt: 1, at: '2026-12-17T09:00:05Z' }] },
    ...over,
  };
}

export function financialWrite(over: Partial<FinancialWrite> = {}): FinancialWrite {
  // The write's answer carries the reconciled state without the chain (financial_out(records=False)).
  return { record: record(), settlement: settlement(), receipt: shopReceipt(), financial: orderFinancial({ records: null }), replayed: false, ...over };
}

export function delegation(over: Partial<Delegation> = {}): Delegation {
  return {
    id: 'del-1', business_id: BUSINESS, shop_id: SHOP, granted_by: MANAGER, staff_user_uuid: STAFF,
    actions: ['payments.cash.record'], starts_at: '2026-12-17T08:00:00Z', expires_at: '2026-12-17T20:00:00Z',
    reason: 'evening shift', limits: null, state: 'active', created_at: '2026-12-17T08:00:00Z', classification: 'confidential',
    revocation: null, uses: null,
    ...over,
  };
}
