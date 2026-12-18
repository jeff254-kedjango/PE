// Words for the shop-side finance screens (Commerce M10 / WP-C10): labels for what the backend returns and
// one plain sentence for each refusal of docs/commerce/financial-records.md / financial-authority.md. Nothing
// here decides anything — no permission, no amount, no state: it only words what the API said.
import { ShopOpsError } from '../../../../api/shopOperations';
import { FIN_PERMISSION, type FinancialAuthority, type MoneyAction } from '../../../../api/finance';
import { formatMoney, opsRefusalMessage } from '../../ops/opsText';

/** The label every receipt carries, verbatim (OD-34). */
export { TAX_NOTICE } from '../../../../api/receipts';

/** The backend's policy label of default deny (commerce/core/financial_authority.py POLICY_DEFAULT_DENY). */
export function noAuthorityInForce(policy: string): boolean {
  return policy.trim().toLowerCase().startsWith('default deny');
}

/** What the screens say when the service reports that no Owner-approved financial authority is in force. */
export const NO_AUTHORITY_NOTICE =
  'No financial authority is in force — recording payments is disabled. Until the Project Owner approves a '
  + 'financial authority, the service refuses every payment, refund, correction and delegation in every shop.';

const pick = (labels: Record<string, string>) => (word: string | null | undefined): string =>
  (word ? labels[word] ?? word : '—');

/** A financial state, as the service names it. An unknown word is shown as sent. */
export const financialStateLabel = pick({
  none: 'No payment recorded', paid: 'Paid', settled: 'Paid and settled', partially_refunded: 'Partially refunded',
  refunded: 'Refunded', reversed: 'Reversed',
});

export const recordTypeLabel = pick({
  payment: 'Payment', settlement: 'Settlement', refund: 'Refund', reversal: 'Reversal', correction: 'Correction',
  chargeback: 'Chargeback', adjustment: 'Adjustment',
});

/** How a payment was recorded. The rail is the inert stub: the label says so wherever it is shown. */
export const payMethodLabel = pick({ cash: 'Cash', rail: 'Payment rail (inert stub — no money moved)' });

export const delegationStateLabel = pick({ scheduled: 'Not started yet', active: 'In force', expired: 'Expired', revoked: 'Revoked' });

/** The delivery of a receipt notice to its customer (services/receipt_outbox.py): pending | delivered | failed. */
export const deliveryStateLabel = pick({
  pending: 'Not delivered yet', delivered: 'Delivered in the app', failed: 'Not delivered (attempts used up)',
});

export const channelLabel = pick({ in_app: 'In the app', push: 'Push', sms: 'SMS', whatsapp: 'WhatsApp', transport: 'Transport' });

export const channelStatusLabel = pick({
  delivered: 'Delivered', duplicate: 'Already delivered', failed: 'Failed', disabled: 'Channel disabled',
  no_consent: 'No consent from the customer', not_attempted: 'Not attempted',
});

export const outcomeWord = pick({ allowed: 'Allowed', denied: 'Not allowed', approval_required: 'Needs approval' });

const PERMISSION_LABELS: Record<string, string> = {
  [FIN_PERMISSION.cash]: 'Record a cash payment',
  [FIN_PERMISSION.rail]: 'Take a payment through the payment rail (inert stub)',
  [FIN_PERMISSION.refund]: 'Issue a refund',
  [FIN_PERMISSION.reversal]: 'Reverse a payment',
  [FIN_PERMISSION.correction]: 'Record a correction',
  [FIN_PERMISSION.adjustment]: 'Record an adjustment',
  [FIN_PERMISSION.chargeback]: 'Record a chargeback',
  [FIN_PERMISSION.delegationGrant]: 'Lend payment actions to a Staff member',
  [FIN_PERMISSION.delegationRevoke]: 'End a delegation',
  [FIN_PERMISSION.delegationRead]: 'See the shop’s delegations',
};

/** A financial permission key in words; an unknown key is shown as the key. */
export function permissionLabel(key: string): string {
  return PERMISSION_LABELS[key] ?? key;
}

export const ACTION_PERMISSION: Record<MoneyAction, string> = {
  cash: FIN_PERMISSION.cash, rail: FIN_PERMISSION.rail, refund: FIN_PERMISSION.refund, reversal: FIN_PERMISSION.reversal,
  correction: FIN_PERMISSION.correction, adjustment: FIN_PERMISSION.adjustment, chargeback: FIN_PERMISSION.chargeback,
};

export const ACTION_LABEL: Record<MoneyAction, string> = {
  cash: 'Record cash payment', rail: 'Take rail payment (inert stub)', refund: 'Refund', reversal: 'Reverse the payment',
  correction: 'Correction', adjustment: 'Adjustment', chargeback: 'Chargeback',
};

/** What each action does, said before it is sent. */
export const ACTION_HELP: Record<MoneyAction, string> = {
  cash: 'Records that the shop received the order’s full total in cash. The sale is completed and a receipt is issued.',
  rail: 'INERT STUB — no money moves. The payment rail is not connected to any provider: this only records the '
    + 'order as paid through the stub, for development.',
  refund: 'Records a refund of part or all of the payment as a new linked record. The payment record is not changed.',
  reversal: 'Reverses the whole payment (recorded in error) as a new linked record, for its full amount.',
  correction: 'Corrects one record of this order by a new record that references it. Amount 0 corrects a fact without moving the net.',
  adjustment: 'Adjusts what the shop holds for the order, up or down, as a new linked record.',
  chargeback: 'Records that the rail took money back for a rail payment, as a new linked record.',
};

/** Why the service denies a financial permission to the caller (the `reasons` of the authority answer). */
const DENIAL: Record<string, string> = {
  'permission-denied': 'your role does not hold it',
  'delegation-required': 'no delegation lends it to you',
  'delegation-not-started': 'a delegation lends it to you, but it has not started yet',
  'delegation-expired': 'the delegation that lent it to you has expired',
  'delegation-revoked': 'the delegation that lent it to you was revoked',
  'delegation-granter-ended': 'the Manager who lent it to you no longer has a role here',
  'delegation-wider-than-authority': 'the Manager who lent it to you no longer holds it',
};

/** One denial of the authority answer in words, with the service's own word kept. */
export function denialReason(authority: FinancialAuthority, permission: string): string {
  const why = authority.reasons[permission];
  if (!why) return 'the service gave no reason';
  if (why === 'permission-denied') {
    if (authority.role === 'owner') return 'the Owner reads the financial records and never writes them';
    if (noAuthorityInForce(authority.policy)) return 'no financial authority is in force';
    if (authority.role === 'staff') return 'Staff hold it only through a delegation from the Manager';
  }
  return DENIAL[why] ?? why;
}

const CODES: Record<string, string> = {
  'delegation-required': 'You hold no delegation that lends this action. Ask the shop’s Manager.',
  'delegation-not-started': 'Your delegation for this action has not started yet.',
  'delegation-expired': 'Your delegation for this action has expired.',
  'delegation-revoked': 'Your delegation for this action was revoked.',
  'delegation-granter-ended': 'The Manager who lent you this action no longer has a role here, so the delegation lends nothing.',
  'delegation-refused': 'The database refused this delegation. Nothing was written.',
  'delegation-already-revoked': 'This delegation was already revoked.',
  'onward-delegation-refused': 'A delegation cannot itself be lent on.',
  'actions-invalid': 'Choose at least one action to lend.',
  'action-unknown': 'The service does not know one of those actions.',
  'window-invalid': 'The delegation must end after it starts, and in the future.',
  'window-exceeds-membership': 'The delegation would outlast your own role, or the Staff member’s, in this shop. Choose an earlier end.',
  'recipient-not-staff': 'That person is not an active Staff member of this shop.',
  'limits-not-enabled': 'Delegation limits are not switched on in this service.',
  'limits-invalid': 'The delegation’s limits were not accepted.',
  'reason-required': 'Give a reason (3 to 300 characters).',
  'amount-invalid': 'That amount is not a valid whole number of minor units.',
  'correlation-id-invalid': 'The request’s correlation id was not accepted.',
  'financial-write-refused': 'The database refused this financial record. Nothing was written.',
  'idempotency-key-reused': 'This repeat-protection key already stood for a DIFFERENT request. Nothing was written. '
    + 'Start the action again.',
  'idempotency-key-unverifiable': 'An earlier request used this repeat-protection key before requests could be compared, '
    + 'so the service cannot confirm it is the same request. Nothing was written. Check the order’s records, then start again.',
  'idempotency-key-invalid': 'The repeat-protection key was not accepted. Start the action again.',
  'method-unknown': 'The service does not know that way of paying.',
  'order-cancelled': 'This order was cancelled: no payment can be recorded for it.',
  'rail-failed': 'The payment rail did not confirm the payment. Nothing was recorded.',
  'record-type-unknown': 'The service does not know that kind of record.',
  'direction-unknown': 'Choose whether the amount goes up or down.',
  'not-paid': 'No payment is recorded for this order, so there is nothing to refund, reverse or correct.',
  'original-not-found': 'That record is not a record of this order.',
  'original-must-be-the-payment': 'A refund or a chargeback refers to the payment record itself.',
  'already-reversed': 'This payment was already reversed.',
  'reversed': 'This payment was reversed: its net can no longer be changed.',
  'chargeback-needs-rail-payment': 'A chargeback can be recorded only for a payment taken through the rail.',
  'operation-too-large-for-approval': 'This request is too large to be filed for approval.',
};

const cents = (err: ShopOpsError, field: string): number | null =>
  (typeof err.extra[field] === 'number' ? (err.extra[field] as number) : null);

/** One plain sentence for whatever a finance call threw. The backend's code is authoritative; this only words
 *  it, with the figures the refusal itself carries. Other codes fall through to the shop-operations wording. */
export function financeRefusalMessage(err: unknown, currency?: string): string {
  if (!(err instanceof ShopOpsError)) return opsRefusalMessage(err);
  const money = (n: number | null) => (n === null ? null : currency ? formatMoney(n, currency) : String(n));
  switch (err.code) {
    case 'permission-denied':
      return err.permission
        ? `The service refuses this to you now (permission: ${err.permission}). Nothing was written.`
        : 'The service refuses this to you now. Nothing was written.';
    case 'already-paid': {
      const state = typeof err.extra.financial_state === 'string' ? err.extra.financial_state : null;
      return `A payment is already recorded for this order${state ? ` (state reported: “${state}”)` : ''}. Nothing was written.`;
    }
    case 'amount-mismatch': {
      const total = money(cents(err, 'order_total_cents') ?? cents(err, 'payment_cents'));
      return `The amount must be exactly ${total ?? 'the amount the service holds'}. Nothing was written.`;
    }
    case 'currency-mismatch':
      return `The order is in ${typeof err.extra.order_currency === 'string' ? err.extra.order_currency : 'another currency'}. Nothing was written.`;
    case 'exceeds-net': {
      const net = money(cents(err, 'net_cents'));
      return `That is more than what is still held for this order${net ? ` (${net})` : ''}. Nothing was written.`;
    }
    case 'exceeds-payment': {
      const paid = money(cents(err, 'payment_cents'));
      return `That would take the order above its payment${paid ? ` (${paid})` : ''}. Nothing was written.`;
    }
    case 'reversal-needs-untouched-payment': {
      const net = money(cents(err, 'net_cents'));
      return `Only a payment that nothing has been returned from can be reversed${net ? ` (net now: ${net})` : ''}. Use a refund instead.`;
    }
    case 'delegation-limit-exceeded':
      return `Your delegation’s limit was reached${typeof err.extra.limit === 'string' ? ` (${err.extra.limit})` : ''}. Nothing was written.`;
    case 'delegation-wider-than-authority':
      return `${typeof err.extra.action === 'string' ? `“${permissionLabel(err.extra.action)}”` : 'One of those actions'} `
        + 'is not the Manager’s to lend under the financial authority in force. Nothing was written.';
    case 'delegation-expired':
      return err.status === 409 ? 'This delegation has already expired — there is nothing to revoke.' : CODES['delegation-expired'];
    default:
      return CODES[err.code] ?? opsRefusalMessage(err);
  }
}

/** A datetime-local value ("2026-12-17T18:30", the device's own clock) as the ISO instant the service takes;
 *  null when it is not a time. */
export function localInputToIso(value: string): string | null {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date.toISOString();
}
