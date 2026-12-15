// The customer's receipt of a shop-order sale (Commerce M10 / WP-C10) — what GET /me/shop-orders/{id}/receipt
// answered, shown as returned.
//
//   * NOT A TAX INVOICE — always, first and last, verbatim (the constant, whatever the payload says beside it);
//   * the shop, the lines, subtotal / discount / total paid and how, the issue time, the order's money state NOW
//     (quoted verbatim) and what was returned since, a statutory invoice reference only if one is linked;
//   * NO commission unless the payload explicitly says it is ASSESSED (api/receipts.ts assessedCommission) — the
//     shop-order commission is not approved and new sales record it as not assessed;
//   * never the buyer id, who at the shop took the payment, the shop's net, or the notification delivery record
//     (none of which the customer payload carries).
import React from 'react';
import { Link } from 'react-router';
import { TAX_NOTICE, assessedCommission, type CustomerReceipt } from '../../../api/receipts';
import { formatWhen } from '../seller/team/teamText';
import { formatMoney } from '../ops/opsText';
import { myOrderPath } from '../ops/opsPaths';

const PAYMENT_METHODS: Record<string, string> = { cash: 'Cash', rail: 'Payment rail' };
export const paymentMethodLabel = (m: string) => PAYMENT_METHODS[m] ?? m;

const Label: React.FC<{ where: 'top' | 'bottom' }> = ({ where }) => (
  <p className="receipt__tax-notice" data-testid={`receipt-tax-notice-${where}`}>{TAX_NOTICE}</p>
);

export const CustomerReceiptView: React.FC<{ receipt: CustomerReceipt; showOrderLink?: boolean }> = ({ receipt: r, showOrderLink }) => {
  const money = (cents: number) => formatMoney(cents, r.currency);
  const commission = assessedCommission(r);
  return (
    <article className="team__panel receipt" aria-labelledby={`receipt-${r.id}-h`} data-testid="customer-receipt"
             data-receipt-id={r.id} data-document-type={r.document_type}>
      <Label where="top" />
      <div className="team__panel-head">
        <h3 id={`receipt-${r.id}-h`}>Receipt from {r.shop_name}</h3>
      </div>
      <dl className="receipt__meta">
        <dt>Issued</dt><dd data-testid="receipt-issued">{formatWhen(r.issued_at)}</dd>
        <dt>Receipt</dt><dd><code>{r.id}</code></dd>
        <dt>Order</dt>
        <dd>{showOrderLink ? <Link to={myOrderPath(r.shop_order_id)}>{r.shop_order_id}</Link> : <code>{r.shop_order_id}</code>}</dd>
      </dl>
      <div className="team__table-wrap">
        <table className="team__table" data-testid="receipt-lines">
          <caption className="team__sr">What this receipt is for</caption>
          <thead><tr><th scope="col">Item</th><th scope="col">Qty</th><th scope="col">Unit price</th><th scope="col">Line total</th></tr></thead>
          <tbody>
            {r.lines.map((l, i) => (
              <tr key={`${l.title}-${l.variant_name ?? ''}-${i}`} data-testid="receipt-line">
                <th scope="row">{l.title}{l.variant_name ? ` — ${l.variant_name}` : ''}</th>
                <td className="ops__num">{l.quantity}</td>
                <td className="ops__num">{money(l.unit_price_cents)}</td>
                <td className="ops__num">{money(l.line_total_cents)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <dl className="receipt__totals" data-testid="receipt-totals">
        <dt>Subtotal</dt><dd data-testid="receipt-subtotal">{money(r.subtotal_cents)}</dd>
        {r.discount_cents > 0 && (<><dt>Discount</dt><dd data-testid="receipt-discount">{money(r.discount_cents)}</dd></>)}
        <dt>Total paid ({paymentMethodLabel(r.payment_method)})</dt><dd data-testid="receipt-total">{money(r.total_paid_cents)}</dd>
        {r.returned_cents > 0 && (<><dt>Returned since</dt><dd data-testid="receipt-returned">{money(r.returned_cents)}</dd></>)}
        {commission !== null && (<><dt>Commission (assessed)</dt><dd data-testid="receipt-commission">{money(commission)}</dd></>)}
      </dl>
      <p className="team__sub" data-testid="receipt-financial-state">
        Payment state reported by the service: “{r.financial_state}”.
      </p>
      {r.statutory_invoice && (
        <p className="team__sub" data-testid="receipt-statutory">
          Statutory invoice reference ({r.statutory_invoice.scheme}): {r.statutory_invoice.reference}
        </p>
      )}
      <p className="team__sub receipt__hash">Receipt hash <code data-testid="receipt-hash">{r.receipt_hash}</code></p>
      <p className="team__note" data-testid="receipt-not-invoice-note">This customer receipt is not a tax invoice.</p>
      <Label where="bottom" />
    </article>
  );
};

export default CustomerReceiptView;
