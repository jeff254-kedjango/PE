// MyShopOrdersPage (/trade/orders and /trade/orders/:orderId) — the signed-in person's OWN shop orders
// (M9 / WP-C9, shop-operations.md §9): the list with each order's fulfilment state, and one order with its
// lines, history, cancellation — plus the two things a customer may do: cancel while the service still
// allows it (it lists `cancelled` in `allowed_transitions`), and add a note.
//
// Self routes only (/me/shop-orders…): another person's order is the backend's 404. The shop's people appear
// as "The shop" because that is all the customer view carries. FULFILMENT IS NOT PAYMENT: nothing here says
// an order is paid — M9 takes no payment, and the page states that on every order. Once the order reports a money
// state (M10: a payment recorded by the shop), its RECEIPT is shown below it (components/trade/receipts — NOT A
// TAX INVOICE); the in-app receipt notice links here.
import React, { useState } from 'react';
import { Link, useParams } from 'react-router';
import { useToast } from '../context/ToastContext';
import { useMyBaskets, useMyShopOrder, useMyShopOrderAction, useMyShopOrders } from '../hooks/useShopOperations';
import type { CommerceSession } from '../api/commerce';
import { CANCEL_REASON_MAX, CANCEL_REASON_MIN, FULFILMENT_STATUSES, ORDER_NOTE_MAX } from '../api/shopOperations';
import TeamShell from '../components/trade/seller/team/TeamShell';
import { formatWhen } from '../components/trade/seller/team/teamText';
import OrderView from '../components/trade/ops/OrderView';
import MyOrderReceipt from '../components/trade/receipts/MyOrderReceipt';
import { LoadMore, OpsRefusal } from '../components/trade/ops/OpsRefusal';
import { MY_ORDERS_PATH, myOrderPath, shopBasketPath } from '../components/trade/ops/opsPaths';
import { formatMoney, fulfilmentLabel, methodLabel } from '../components/trade/ops/opsText';
import '../components/trade/ops/ops.css';
import RadarLoader from '../components/ui/RadarLoader';

const MONEY_NOTE =
  'An order’s state here is about fulfilment only — it says nothing about money. Whether a payment has been recorded '
  + 'is shown on the order itself, with its receipt.';

const Nav: React.FC<{ back?: boolean }> = ({ back }) => (
  <nav className="team-nav" aria-label="Shopping">
    {back && <Link to={MY_ORDERS_PATH} className="seller-btn seller-btn--ghost">All my orders</Link>}
    <Link to="/trade" className="seller-btn seller-btn--ghost">Back to Trade</Link>
  </nav>
);

const OrdersList: React.FC<{ session: CommerceSession }> = ({ session }) => {
  const [status, setStatus] = useState('');
  const orders = useMyShopOrders(session, status || undefined);
  const baskets = useMyBaskets(session);
  const rows = orders.data?.pages.flatMap((p) => p.items) ?? [];
  const open = baskets.data?.baskets.filter((b) => b.lines.length > 0) ?? [];

  return (
    <>
      {open.length > 0 && (
        <section className="team__panel" aria-labelledby="my-baskets-h" data-testid="my-baskets">
          <div className="team__panel-head"><h2 id="my-baskets-h">Baskets not yet ordered</h2></div>
          <ul className="team__cards">
            {open.map((b) => (
              <li key={b.basket_id ?? b.shop_id} className="team__card" data-testid="my-basket">
                <div className="team__card-main">
                  <span>{b.line_count} line{b.line_count === 1 ? '' : 's'} · {formatMoney(b.total_cents, b.currency)} as priced now</span>
                  <span className="team__sub">Updated {formatWhen(b.updated_at)}</span>
                </div>
                <div className="team__card-actions">
                  <Link to={shopBasketPath(b.shop_id)} className="seller-btn seller-btn--ghost team__btn">Open the basket</Link>
                </div>
              </li>
            ))}
          </ul>
        </section>
      )}

      <section className="team__panel" aria-labelledby="my-orders-h" data-testid="my-orders">
        <div className="team__panel-head">
          <h2 id="my-orders-h">Orders</h2>
          <label className="team__filter">
            State
            <select value={status} onChange={(e) => setStatus(e.target.value)} data-testid="my-orders-status">
              <option value="">Any</option>
              {FULFILMENT_STATUSES.map((s) => <option key={s} value={s}>{fulfilmentLabel(s)}</option>)}
            </select>
          </label>
        </div>
        <p className="team__notice" role="note" data-testid="my-orders-money-note">{MONEY_NOTE}</p>
        {orders.isLoading && <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading your orders…</p>}
        {orders.isError && <OpsRefusal error={orders.error} lead="Couldn’t load your orders." />}
        {orders.data && rows.length === 0 && (
          <p className="team__state" role="status" data-testid="my-orders-empty">
            {status ? `You have no orders in state “${fulfilmentLabel(status)}”.` : 'You have not placed a shop order yet.'}
          </p>
        )}
        {rows.length > 0 && (
          <div className="team__table-wrap">
            <table className="team__table" data-testid="my-orders-table">
              <caption className="team__sr">Your shop orders, newest first</caption>
              <thead>
                <tr><th scope="col">Shop</th><th scope="col">Placed</th><th scope="col">How</th><th scope="col">Fulfilment</th><th scope="col">Order total</th></tr>
              </thead>
              <tbody>
                {rows.map((o) => (
                  <tr key={o.id} data-testid="my-order-row" data-order-id={o.id} data-status={o.fulfilment_status}>
                    <th scope="row"><Link to={myOrderPath(o.id)} data-testid="my-order-link">{o.shop_name}</Link></th>
                    <td>{formatWhen(o.created_at)}</td>
                    <td>{methodLabel(o.fulfilment_method)}</td>
                    <td>{fulfilmentLabel(o.fulfilment_status)}</td>
                    <td className="ops__num">{formatMoney(o.total_cents, o.currency)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        <LoadMore query={orders} what="orders" />
      </section>
    </>
  );
};

const OrderDetail: React.FC<{ session: CommerceSession; orderId: string }> = ({ session, orderId }) => {
  const { toast } = useToast();
  const query = useMyShopOrder(session, orderId);
  const action = useMyShopOrderAction(session, orderId);
  const [reason, setReason] = useState('');
  const [note, setNote] = useState('');
  const [cancelling, setCancelling] = useState(false);

  if (query.isLoading) return <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading the order…</p>;
  if (query.isError || !query.data) return <OpsRefusal error={query.error} lead="This order cannot be shown." />;

  const order = query.data;
  const mayCancel = order.allowed_transitions.includes('cancelled');
  const closed = ['collected', 'delivered', 'cancelled'].includes(order.fulfilment_status);
  const busy = action.isPending;
  const trimmed = reason.trim();

  return (
    <section className="team__panel" aria-labelledby="my-order-h" data-testid="my-order">
      <div className="team__panel-head"><h2 id="my-order-h">Your order</h2></div>
      <OrderView order={order} />
      <MyOrderReceipt session={session} orderId={order.id} financialState={order.financial_state} />

      {mayCancel && !cancelling && (
        <div>
          <button type="button" className="seller-btn seller-btn--danger" disabled={busy} onClick={() => setCancelling(true)} data-testid="my-order-cancel-open">
            Cancel this order…
          </button>
        </div>
      )}
      {mayCancel && cancelling && (
        <form className="ops__form" aria-label="Cancel this order" data-testid="my-order-cancel-form"
              onSubmit={(e) => {
                e.preventDefault();
                action.mutate({ kind: 'cancel', reason: trimmed }, { onSuccess: () => { toast.success('Order cancelled.'); setCancelling(false); setReason(''); } });
              }}>
          <div className="seller-field">
            <label htmlFor="my-order-cancel-reason">
              Reason <span className="seller-field__hint">(required, {CANCEL_REASON_MIN}–{CANCEL_REASON_MAX} characters — the shop sees it)</span>
            </label>
            <textarea id="my-order-cancel-reason" className="seller-field__textarea" required minLength={CANCEL_REASON_MIN} maxLength={CANCEL_REASON_MAX}
                      value={reason} disabled={busy} onChange={(e) => setReason(e.target.value)} />
          </div>
          <div className="ops__actions">
            <button type="submit" className="seller-btn seller-btn--danger" disabled={busy || trimmed.length < CANCEL_REASON_MIN} data-testid="my-order-cancel-confirm">
              {busy ? 'Cancelling…' : 'Cancel the order'}
            </button>
            <button type="button" className="seller-btn seller-btn--ghost" disabled={busy} onClick={() => setCancelling(false)}>Keep the order</button>
          </div>
        </form>
      )}
      {!mayCancel && !closed && (
        <p className="team__note" data-testid="my-order-no-cancel">
          The service no longer lets you cancel this order yourself. Ask the shop about it.
        </p>
      )}

      {!closed && (
        <form className="ops__form" aria-label="Add a note to this order" data-testid="my-order-note-form"
              onSubmit={(e) => {
                e.preventDefault();
                action.mutate({ kind: 'note', note: note.trim() }, { onSuccess: () => { toast.success('Note added.'); setNote(''); } });
              }}>
          <div className="seller-field">
            <label htmlFor="my-order-note">Add a note for the shop</label>
            <textarea id="my-order-note" className="seller-field__textarea" maxLength={ORDER_NOTE_MAX} value={note} disabled={busy}
                      onChange={(e) => setNote(e.target.value)} />
          </div>
          <div className="ops__actions">
            <button type="submit" className="seller-btn seller-btn--ghost" disabled={busy || !note.trim()} data-testid="my-order-note-add">Add note</button>
          </div>
        </form>
      )}
      {action.isError && <OpsRefusal error={action.error} lead="Nothing was changed." />}
    </section>
  );
};

const MyShopOrdersPage: React.FC = () => {
  const { orderId } = useParams<{ orderId?: string }>();
  return (
    <TeamShell title={orderId ? 'Order' : 'My orders'} eyebrow="Shop orders" nav={<Nav back={!!orderId} />}
               gateText="Sign in to see your orders." gateNext="trade">
      {(session) => (orderId ? <OrderDetail key={orderId} session={session} orderId={orderId} /> : <OrdersList session={session} />)}
    </TeamShell>
  );
};

export default MyShopOrdersPage;
