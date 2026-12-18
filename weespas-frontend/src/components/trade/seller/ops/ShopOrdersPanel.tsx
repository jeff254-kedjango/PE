// ShopOrdersPanel — the shop orders of one branch (shop-operations.md §9) and their fulfilment.
//
// The fulfilment machine is the SERVER's. For an opened order this screen offers exactly the moves the
// answer lists in `allowed_transitions` (and only where `…/permissions/mine` allows the operation); it
// never derives the next state itself, and whatever the server answers to a move — the refusal included —
// is what is shown. Cancelling is its own action and needs a reason. A fulfilment state is not a payment
// state: no payment exists for a shop order in M9, and the order view says so.
import React, { useState } from 'react';
import { useToast } from '../../../../context/ToastContext';
import { useShopBaskets, useShopOrder, useShopOrderAction, useShopOrders } from '../../../../hooks/useShopOperations';
import type { CommerceSession } from '../../../../api/commerce';
import type { PermissionsMineOut } from '../../../../api/governance';
import { CANCEL_REASON_MAX, CANCEL_REASON_MIN, FULFILMENT_NOTE_MAX, FULFILMENT_STATUSES, OPS_PERMISSION } from '../../../../api/shopOperations';
import { formatWhen } from '../team/teamText';
import OrderView from '../../ops/OrderView';
import OrderMoneyPanel from '../finance/OrderMoneyPanel';
import { LoadMore, NotAllowed, OpsRefusal } from '../../ops/OpsRefusal';
import { formatMoney, fulfilmentLabel, methodLabel, permits, transitionAction } from '../../ops/opsText';
import RadarLoader from '../../../ui/RadarLoader';

interface ShopOrdersPanelProps {
  session: CommerceSession;
  shopId: string;
  mine: PermissionsMineOut;
  me?: string | null;
}

const OrderDetail: React.FC<ShopOrdersPanelProps & { orderId: string; onClose: () => void }> = ({ session, shopId, mine, me, orderId, onClose }) => {
  const { toast } = useToast();
  const query = useShopOrder(session, shopId, orderId);
  const action = useShopOrderAction(session, shopId, orderId);
  const [note, setNote] = useState('');
  const [reason, setReason] = useState('');
  const [cancelling, setCancelling] = useState(false);

  if (query.isLoading) return <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading the order…</p>;
  if (query.isError || !query.data) return <OpsRefusal error={query.error} lead="Couldn’t load the order." />;

  const order = query.data;
  const canFulfil = permits(mine, OPS_PERMISSION.fulfilmentUpdate);
  const canCancel = permits(mine, OPS_PERMISSION.orderCancel);
  const moves = order.allowed_transitions.filter((t) => t !== 'cancelled');
  const mayCancel = order.allowed_transitions.includes('cancelled');
  const busy = action.isPending;
  const trimmed = reason.trim();

  return (
    <div className="team__detail" data-testid="shop-order-detail">
      <div className="team__panel-head">
        <h3>Order</h3>
        <button type="button" className="seller-btn seller-btn--tertiary team__btn" onClick={onClose}>Close</button>
      </div>
      <OrderView order={order} me={me} />
      <OrderMoneyPanel session={session} shopId={shopId} order={order} mine={mine} me={me} />

      {order.allowed_transitions.length === 0 ? (
        <p className="team__note" data-testid="order-no-moves">The service offers no further move for this order.</p>
      ) : (
        <div className="ops__stack" data-testid="order-actions">
          {canFulfil ? (
            <div className="ops__actions">
              {/* One primary: the first move the service offers; any alternative is secondary. */}
              {moves.map((to, i) => (
                <button key={to} type="button" className={`seller-btn ${i === 0 ? 'seller-btn--primary' : 'seller-btn--ghost'}`} disabled={busy} data-testid="order-move" data-to={to}
                        onClick={() => action.mutate({ kind: 'move', to, note: note.trim() || undefined },
                          { onSuccess: () => { toast.success(`Order is now “${fulfilmentLabel(to)}”.`); setNote(''); } })}>
                  {transitionAction(to)}
                </button>
              ))}
            </div>
          ) : (
            <p className="team__note">Your role here does not include moving orders along.</p>
          )}
          {canFulfil && (
            <div className="seller-field">
              <label htmlFor="order-note">Note <span className="seller-field__hint">(optional — kept in the order’s history, visible to the customer)</span></label>
              <textarea id="order-note" className="seller-field__textarea" maxLength={FULFILMENT_NOTE_MAX} value={note} disabled={busy}
                        onChange={(e) => setNote(e.target.value)} />
              <div className="ops__actions">
                <button type="button" className="seller-btn seller-btn--ghost team__btn" disabled={busy || !note.trim()} data-testid="order-note-add"
                        onClick={() => action.mutate({ kind: 'note', note: note.trim() }, { onSuccess: () => { toast.success('Note added.'); setNote(''); } })}>
                  Add as a note only
                </button>
              </div>
            </div>
          )}
          {mayCancel && canCancel && !cancelling && (
            <div>
              <button type="button" className="seller-btn seller-btn--danger" disabled={busy} onClick={() => setCancelling(true)} data-testid="order-cancel-open">
                Cancel the order…
              </button>
            </div>
          )}
          {mayCancel && canCancel && cancelling && (
            <form className="ops__form" aria-label="Cancel the order" data-testid="order-cancel-form"
                  onSubmit={(e) => {
                    e.preventDefault();
                    action.mutate({ kind: 'cancel', reason: trimmed },
                      { onSuccess: () => { toast.success('Order cancelled. Its stock was returned.'); setCancelling(false); setReason(''); } });
                  }}>
              <div className="seller-field">
                <label htmlFor="order-cancel-reason">
                  Reason <span className="seller-field__hint">(required, {CANCEL_REASON_MIN}–{CANCEL_REASON_MAX} characters — shown to the customer)</span>
                </label>
                <textarea id="order-cancel-reason" className="seller-field__textarea" required minLength={CANCEL_REASON_MIN}
                          maxLength={CANCEL_REASON_MAX} value={reason} disabled={busy} onChange={(e) => setReason(e.target.value)} />
              </div>
              <div className="ops__actions">
                <button type="submit" className="seller-btn seller-btn--danger" disabled={busy || trimmed.length < CANCEL_REASON_MIN} data-testid="order-cancel-confirm">
                  {busy ? 'Cancelling…' : 'Cancel the order'}
                </button>
                <button type="button" className="seller-btn seller-btn--ghost" disabled={busy} onClick={() => setCancelling(false)}>Keep the order</button>
              </div>
            </form>
          )}
          {mayCancel && !canCancel && <p className="team__note">Your role here does not include cancelling orders.</p>}
        </div>
      )}
      {action.isError && <OpsRefusal error={action.error} lead="Nothing was changed." />}
    </div>
  );
};

const ShopOrdersPanel: React.FC<ShopOrdersPanelProps> = ({ session, shopId, mine, me }) => {
  const canRead = permits(mine, OPS_PERMISSION.orderRead);
  const canBaskets = permits(mine, OPS_PERMISSION.basketManage);
  const [status, setStatus] = useState('');
  const [open, setOpen] = useState<string | null>(null);
  const orders = useShopOrders(session, shopId, status || undefined, canRead);
  // Not asked for when the panel itself is refused below ("Nothing was requested").
  const baskets = useShopBaskets(session, shopId, canRead && canBaskets);

  if (!canRead) return <NotAllowed mine={mine} what="seeing this branch’s orders" permission={OPS_PERMISSION.orderRead} />;

  const rows = orders.data?.pages.flatMap((p) => p.items) ?? [];

  return (
    <section className="team__panel" aria-labelledby="ops-orders-h" data-testid="shop-orders-panel">
      <div className="team__panel-head">
        <h2 id="ops-orders-h">Orders</h2>
        <label className="team__filter">
          State
          <select value={status} onChange={(e) => setStatus(e.target.value)} data-testid="shop-orders-status">
            <option value="">Any</option>
            {FULFILMENT_STATUSES.map((s) => <option key={s} value={s}>{fulfilmentLabel(s)}</option>)}
          </select>
        </label>
      </div>
      <p className="team__note" data-testid="shop-orders-money-note">
        These are fulfilment records: an order’s state here says nothing about money. Whether a payment has been
        recorded for an order is shown on the order itself, under “Money”.
      </p>

      {orders.isLoading && <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading the orders…</p>}
      {orders.isError && <OpsRefusal error={orders.error} lead="Couldn’t load the orders." />}
      {orders.data && rows.length === 0 && (
        <p className="team__state" role="status" data-testid="shop-orders-empty">
          {status ? `No orders in state “${fulfilmentLabel(status)}”.` : 'No orders have been placed with this branch yet.'}
        </p>
      )}
      {rows.length > 0 && (
        <div className="team__table-wrap">
          <table className="team__table" data-testid="shop-orders-table">
            <caption className="team__sr">Shop orders of this branch, newest first</caption>
            <thead>
              <tr>
                <th scope="col">Placed</th><th scope="col">Customer</th><th scope="col">How</th><th scope="col">Fulfilment</th>
                <th scope="col">Lines</th><th scope="col">Order total</th><th scope="col"><span className="team__sr">Actions</span></th>
              </tr>
            </thead>
            <tbody>
              {rows.map((o) => (
                <tr key={o.id} data-testid="shop-order-row" data-order-id={o.id} data-status={o.fulfilment_status}
                    aria-current={open === o.id ? 'true' : undefined}>
                  <td>{formatWhen(o.created_at)}</td>
                  <td>{o.buyer_name || '—'}</td>
                  <td>{methodLabel(o.fulfilment_method)}</td>
                  <td>{fulfilmentLabel(o.fulfilment_status)}</td>
                  <td className="ops__num">{o.line_count}</td>
                  <td className="ops__num">{formatMoney(o.total_cents, o.currency)}</td>
                  <td>
                    <button type="button" className="seller-btn seller-btn--ghost team__btn" onClick={() => setOpen(o.id)} data-testid="shop-order-open">
                      Open<span className="team__sr"> the order placed {formatWhen(o.created_at)}</span>
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <LoadMore query={orders} what="orders" />

      {open && <OrderDetail key={open} session={session} shopId={shopId} mine={mine} me={me} orderId={open} onClose={() => setOpen(null)} />}

      {canBaskets && (
        <>
          <h3>Open baskets</h3>
          {baskets.isLoading && <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading the open baskets…</p>}
          {baskets.isError && <OpsRefusal error={baskets.error} lead="Couldn’t load the open baskets." />}
          {baskets.data && baskets.data.baskets.length === 0 && (
            <p className="team__state" role="status" data-testid="shop-baskets-empty">No customer has an open basket in this branch.</p>
          )}
          {baskets.data && baskets.data.baskets.length > 0 && (
            <div className="team__table-wrap">
              <table className="team__table" data-testid="shop-baskets-table">
                <caption className="team__sr">Customers’ open baskets in this branch — not orders: nothing is reserved</caption>
                <thead><tr><th scope="col">Customer</th><th scope="col">Lines</th><th scope="col">Basket total now</th><th scope="col">Updated</th></tr></thead>
                <tbody>
                  {baskets.data.baskets.map((b) => (
                    <tr key={b.basket_id ?? b.updated_at} data-testid="shop-basket-row">
                      <th scope="row">{b.customer_name || 'A customer'}</th>
                      <td className="ops__num">{b.line_count}</td>
                      <td className="ops__num">{formatMoney(b.total_cents, b.currency)}</td>
                      <td>{formatWhen(b.updated_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <p className="team__note">A basket holds no stock and is not an order: placing the order stays the customer’s own act.</p>
        </>
      )}
    </section>
  );
};

export default ShopOrdersPanel;
