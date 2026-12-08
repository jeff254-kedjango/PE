// One shop order as the backend returned it (shop-operations.md §9.1): its fulfilment state, lines with the
// price snapshot taken at checkout, totals, the cancellation (reason, who, when) and the history. Shared by
// the customer's order page and the seller's order panel — the member view simply carries more (the buyer,
// the acting member); the customer view shows the shop's people as "The shop" because that is what it gets.
//
// MONEY: a shop order is not a payment. Nothing here may say or imply "paid" from a fulfilment state.
import React from 'react';
import type { ShopOrder } from '../../../api/shopOperations';
import PersonId from '../seller/team/PersonId';
import { formatWhen } from '../seller/team/teamText';
import { actorLabel, formatMoney, fulfilmentLabel, historyEventLabel, methodLabel, paymentNote } from './opsText';

interface OrderViewProps {
  order: ShopOrder;
  /** The viewer's own id (GET /me/memberships) — adds "(you)" to a person; member view only. */
  me?: string | null;
}

const OrderView: React.FC<OrderViewProps> = ({ order, me }) => (
  <div className="ops__order" data-testid="order-view" data-order-id={order.id}>
    <p className="team__note">
      <strong>{order.shop_name}</strong>{' · '}{methodLabel(order.fulfilment_method)}
      {order.buyer_name !== undefined && <span data-testid="order-buyer">{' · '}for {order.buyer_name || 'a customer'}</span>}
      <span className="team__sub">Placed {formatWhen(order.created_at)} · order {order.id}</span>
    </p>
    <p className="ops__state" data-testid="order-status" data-status={order.fulfilment_status}>
      Fulfilment: <strong>{fulfilmentLabel(order.fulfilment_status)}</strong>
    </p>
    <p className="team__notice" role="note" data-testid="order-payment-note" data-financial-state={order.financial_state}>
      {paymentNote(order)}
    </p>

    {order.cancellation && (
      <p className="team__refusal" data-testid="order-cancellation">
        Cancelled by {actorLabel(order.cancellation.by_role)}
        {order.cancellation.by_user_uuid && <> (<PersonId uuid={order.cancellation.by_user_uuid} me={me} />)</>}
        {' '}on {formatWhen(order.cancellation.at)}. Reason: <span data-testid="order-cancel-reason">{order.cancellation.reason}</span>
      </p>
    )}

    {order.lines && (
      <div className="team__table-wrap">
        <table className="team__table" data-testid="order-lines">
          <caption className="team__sr">The lines of this order, with the prices fixed when it was placed</caption>
          <thead>
            <tr>
              <th scope="col">Item</th><th scope="col">Quantity</th><th scope="col">Unit price</th><th scope="col">Line total</th>
            </tr>
          </thead>
          <tbody>
            {order.lines.map((l) => (
              <tr key={l.line_id} data-testid="order-line">
                <th scope="row">
                  {l.title}{l.variant_name ? ` — ${l.variant_name}` : ''}
                  {l.offer && <span className="team__sub">{l.offer.name || (l.offer.kind === 'flash_sale' ? 'Flash sale' : 'Offer')}: {formatMoney(l.discount_cents, order.currency)} off each</span>}
                </th>
                <td>{l.quantity}</td>
                <td>
                  {formatMoney(l.unit_price_cents, order.currency)}
                  {l.list_price_cents !== l.unit_price_cents && (
                    <span className="team__sub">list <s>{formatMoney(l.list_price_cents, order.currency)}</s></span>
                  )}
                </td>
                <td>{formatMoney(l.line_total_cents, order.currency)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    )}

    <dl className="team__dl" data-testid="order-totals">
      <dt>Subtotal</dt><dd>{formatMoney(order.subtotal_cents, order.currency)}</dd>
      <dt>Offers</dt><dd>{order.discount_cents ? formatMoney(-order.discount_cents, order.currency) : '—'}</dd>
      <dt>Order total</dt><dd data-testid="order-total"><strong>{formatMoney(order.total_cents, order.currency)}</strong></dd>
      {order.customer_note && (<><dt>Customer’s note</dt><dd>{order.customer_note}</dd></>)}
    </dl>

    {order.history && (
      <div className="team__table-wrap">
        <table className="team__table" data-testid="order-history">
          <caption className="team__sr">What happened to this order, oldest first</caption>
          <thead>
            <tr><th scope="col">When</th><th scope="col">What</th><th scope="col">By</th><th scope="col">Note</th></tr>
          </thead>
          <tbody>
            {order.history.map((h) => (
              <tr key={h.seq} data-testid="order-event" data-event={h.event} data-to={h.to_status ?? ''}>
                <td>{formatWhen(h.at)}</td>
                <td>
                  {h.to_status && h.to_status !== h.from_status ? fulfilmentLabel(h.to_status) : historyEventLabel(h.event)}
                </td>
                <td>
                  {actorLabel(h.actor_role)}
                  {h.actor_user_uuid && <span className="team__sub"><PersonId uuid={h.actor_user_uuid} me={me} /></span>}
                </td>
                <td>{h.note ?? '—'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    )}
  </div>
);

export default OrderView;
