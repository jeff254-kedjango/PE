// Shared pieces of the shop-side finance screens (Commerce M10 / WP-C10). Each shows what the service returned,
// as returned: a refusal with its code, the policy in force, a list of financial records, an order's
// reconciliation, a receipt as the shop's side reads it.
//
//   * COMMISSION: shop-order sales carry `commission_status: "not_assessed"` (no Owner-approved commission). The
//     screens show that status and NEVER a commission amount or a "net after commission" derived from one.
//   * RECEIPTS: "NOT A TAX INVOICE" first and last, verbatim, whatever else the payload says.
//   * Nothing is added up here: every total is a field of the answer.
import React from 'react';
import type { FinancialAuthority, FinancialRecord, OrderFinancial, ShopReceipt } from '../../../../api/finance';
import { TAX_NOTICE } from '../../../../api/receipts';
import PersonId from '../team/PersonId';
import { formatWhen, refusalCode, roleLabel } from '../team/teamText';
import { formatMoney } from '../../ops/opsText';
import {
  NO_AUTHORITY_NOTICE, channelLabel, channelStatusLabel, deliveryStateLabel, financeRefusalMessage, financialStateLabel,
  noAuthorityInForce, payMethodLabel, recordTypeLabel,
} from './financeText';

export const FinanceRefusal: React.FC<{ error: unknown; lead?: string; currency?: string }> = ({ error, lead, currency }) => (
  <p className="team__refusal" role="alert" data-testid="finance-refusal" data-code={refusalCode(error)}>
    {lead ? `${lead} ` : ''}{financeRefusalMessage(error, currency)}
  </p>
);

/** The policy in force, verbatim — and, under default deny, the plain statement that nothing can be recorded.
 *  Drawn from the authority ANSWER only: without an answer nothing is claimed. */
export const AuthorityPolicy: React.FC<{ authority: FinancialAuthority }> = ({ authority }) => {
  const denied = noAuthorityInForce(authority.policy);
  return (
    <div data-testid="finance-policy" data-default-deny={denied ? 'true' : 'false'}>
      {denied && (
        <p className="team__notice" role="note" data-testid="finance-default-deny">{NO_AUTHORITY_NOTICE}</p>
      )}
      <p className="team__note">
        Financial policy reported by the service: <span data-testid="finance-policy-label">{authority.policy}</span>
        <span className="team__sub">Your role here: {roleLabel(authority.role)}. The service decides again on every request.</span>
      </p>
    </div>
  );
};

/** Commission as the service states it: only ever the status of an unassessed commission. */
export const CommissionStatus: React.FC<{ status: string | null | undefined }> = ({ status }) => {
  if (!status) return <>—</>;
  return (
    <span data-testid="commission-status" data-status={status}>
      {status === 'not_assessed' ? 'Not assessed (no commission applies to this sale)' : `Reported as “${status}”`}
    </span>
  );
};

/** An order's money as the service reconciled it. */
export const FinancialSummary: React.FC<{ financial: OrderFinancial }> = ({ financial: f }) => {
  const money = (cents: number) => formatMoney(cents, f.currency);
  return (
    <div data-testid="finance-summary" data-financial-state={f.financial_state}>
      <p className="ops__state" data-testid="finance-state">
        Money: <strong>{financialStateLabel(f.financial_state)}</strong>
        <span className="team__sub">State reported by the service: “{f.financial_state}”</span>
      </p>
      <dl className="team__dl" data-testid="finance-totals">
        <dt>Order total</dt><dd>{money(f.order_total_cents)}</dd>
        <dt>Payments recorded</dt><dd data-testid="finance-paid">{money(f.totals.paid_cents)}</dd>
        <dt>Refunded</dt><dd>{money(f.totals.refunded_cents)}</dd>
        <dt>Reversed</dt><dd>{money(f.totals.reversed_cents)}</dd>
        <dt>Charged back</dt><dd>{money(f.totals.charged_back_cents)}</dd>
        <dt>Adjustments</dt><dd>{money(f.totals.adjustments_cents)}</dd>
        <dt>Net held for the order</dt><dd data-testid="finance-net"><strong>{money(f.totals.net_cents)}</strong></dd>
        <dt>Reconciliation</dt>
        <dd data-testid="finance-reconciles" data-reconciles={String(f.totals.reconciles)}>
          {f.totals.reconciles ? 'The records add up to the net (reconciles)' : 'DOES NOT RECONCILE — the records do not add up to the net'}
        </dd>
        <dt>Record chain</dt>
        <dd data-testid="finance-chain" data-verified={String(f.chain_verified)}>
          {f.chain_verified ? 'Verified — every record links to the one before it' : 'NOT VERIFIED — the chain of records is broken'}
        </dd>
      </dl>
      {(!f.totals.reconciles || !f.chain_verified) && (
        <p className="team__refusal" role="alert" data-testid="finance-integrity-alert">
          The service reports a problem with this order’s financial records. Do not record anything further; tell the Owner.
        </p>
      )}
    </div>
  );
};

/** Financial records, oldest first within an order (`seq`), exactly as returned. Append-only: no row can be
 *  edited or removed, here or anywhere. */
export const RecordsTable: React.FC<{ records: FinancialRecord[]; me?: string | null; caption: string; showOrder?: boolean }> = ({ records, me, caption, showOrder }) => (
  <div className="team__table-wrap">
    <table className="team__table" data-testid="finance-records">
      <caption className="team__sr">{caption}</caption>
      <thead>
        <tr>
          <th scope="col">When</th>{showOrder && <th scope="col">Order</th>}<th scope="col">Record</th><th scope="col">Amount</th>
          <th scope="col">Effect on net</th><th scope="col">State after</th><th scope="col">By</th><th scope="col">Reason / links</th>
        </tr>
      </thead>
      <tbody>
        {records.map((r) => (
          <tr key={r.id} data-testid="finance-record" data-record-id={r.id} data-record-type={r.record_type}>
            <td>{formatWhen(r.created_at)}<span className="team__sub">#{r.seq}</span></td>
            {showOrder && <td><code className="team__id">{r.shop_order_id}</code></td>}
            <th scope="row">
              {recordTypeLabel(r.record_type)}
              {r.method && <span className="team__sub">{payMethodLabel(r.method)}</span>}
              {r.record_type === 'settlement' && (
                <span className="team__sub">Commission: <CommissionStatus status={r.commission_status} /></span>
              )}
            </th>
            <td className="ops__num">{formatMoney(r.amount_cents, r.currency)}</td>
            <td className="ops__num">{formatMoney(r.effect_cents, r.currency)}</td>
            <td>{financialStateLabel(r.state_after)}</td>
            <td>
              {roleLabel(r.actor_role)}
              <span className="team__sub"><PersonId uuid={r.actor_user_uuid} me={me} /></span>
              {r.delegation_id && <span className="team__sub" data-testid="finance-record-delegation">under delegation <code className="team__id">{r.delegation_id}</code></span>}
            </td>
            <td>
              {r.reason ?? '—'}
              {r.original_record_id && <span className="team__sub">refers to record <code className="team__id">{r.original_record_id}</code></span>}
              <span className="team__sub">record <code className="team__id">{r.id}</code></span>
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  </div>
);

const TaxLabel: React.FC<{ where: 'top' | 'bottom' }> = ({ where }) => (
  <p className="receipt__tax-notice" data-testid={`shop-receipt-tax-notice-${where}`}>{TAX_NOTICE}</p>
);

/** The delivery of a receipt's notice to its customer, per channel, as recorded. */
export const DeliveryState: React.FC<{ receipt: ShopReceipt; detail?: boolean }> = ({ receipt: r, detail }) => {
  if (!r.delivery) return <span data-testid="receipt-delivery" data-state="">No delivery record</span>;
  return (
    <span data-testid="receipt-delivery" data-state={r.delivery.state}>
      {deliveryStateLabel(r.delivery.state)}
      <span className="team__sub">{r.delivery.attempts} attempt{r.delivery.attempts === 1 ? '' : 's'}</span>
      {detail && r.delivery.channels.map((c) => (
        <span key={c.channel} className="team__sub" data-testid="receipt-channel" data-channel={c.channel} data-status={c.status}>
          {channelLabel(c.channel)}: {channelStatusLabel(c.status)}{c.failure_code ? ` (${c.failure_code})` : ''} · {formatWhen(c.at)}
        </span>
      ))}
    </span>
  );
};

/** A receipt as the SHOP's side reads it (the Owner; and the person who just recorded the payment). */
export const ShopReceiptView: React.FC<{ receipt: ShopReceipt; me?: string | null }> = ({ receipt: r, me }) => {
  const money = (cents: number) => formatMoney(cents, r.currency);
  return (
    <article className="team__panel receipt" aria-labelledby={`shop-receipt-${r.id}-h`} data-testid="shop-receipt"
             data-receipt-id={r.id} data-document-type={r.document_type}>
      <TaxLabel where="top" />
      <div className="team__panel-head"><h3 id={`shop-receipt-${r.id}-h`}>Receipt issued by {r.shop_name}</h3></div>
      <dl className="team__dl">
        <dt>Issued</dt><dd>{formatWhen(r.issued_at)}</dd>
        <dt>Receipt</dt><dd><code className="team__id">{r.id}</code></dd>
        <dt>Order</dt><dd><code className="team__id">{r.shop_order_id}</code></dd>
        <dt>Customer</dt><dd><PersonId uuid={r.buyer_uuid} me={me} /></dd>
        <dt>Payment recorded by</dt><dd><PersonId uuid={r.issued_by} me={me} /></dd>
      </dl>
      <div className="team__table-wrap">
        <table className="team__table" data-testid="shop-receipt-lines">
          <caption className="team__sr">What this receipt is for</caption>
          <thead><tr><th scope="col">Item</th><th scope="col">Qty</th><th scope="col">Unit price</th><th scope="col">Line total</th></tr></thead>
          <tbody>
            {r.lines.map((l, i) => (
              <tr key={`${l.title}-${l.variant_name ?? ''}-${i}`}>
                <th scope="row">{l.title}{l.variant_name ? ` — ${l.variant_name}` : ''}</th>
                <td className="ops__num">{l.quantity}</td>
                <td className="ops__num">{money(l.unit_price_cents)}</td>
                <td className="ops__num">{money(l.line_total_cents)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <dl className="team__dl" data-testid="shop-receipt-totals">
        <dt>Subtotal</dt><dd>{money(r.subtotal_cents)}</dd>
        {r.discount_cents > 0 && (<><dt>Discount</dt><dd>{money(r.discount_cents)}</dd></>)}
        <dt>Total paid ({payMethodLabel(r.payment_method)})</dt><dd data-testid="shop-receipt-total">{money(r.total_paid_cents)}</dd>
        {r.returned_cents > 0 && (<><dt>Returned since</dt><dd>{money(r.returned_cents)}</dd></>)}
        <dt>Commission</dt><dd><CommissionStatus status={r.commission_status} /></dd>
        <dt>Money state now</dt><dd data-testid="shop-receipt-state">{financialStateLabel(r.financial_state)} (“{r.financial_state}”)</dd>
        <dt>Notice to the customer</dt><dd><DeliveryState receipt={r} detail /></dd>
        {r.rail_ref && (<><dt>Rail reference (stub)</dt><dd><code className="team__id">{r.rail_ref}</code></dd></>)}
        {r.statutory_invoice && (<><dt>Statutory invoice ({r.statutory_invoice.scheme})</dt><dd>{r.statutory_invoice.reference}</dd></>)}
      </dl>
      <p className="team__sub">Receipt hash <code data-testid="shop-receipt-hash">{r.receipt_hash}</code></p>
      <p className="team__note">This customer receipt is not a tax invoice.</p>
      <TaxLabel where="bottom" />
    </article>
  );
};
