// ShopBasketPage (/trade/shops/:shopId) — the customer's side of one shop (M9 / WP-C9): whether it is open
// (the server's evaluation), its PUBLISHED items with their variants, and the caller's basket there —
// add / change / remove lines, then check out into ONE shop order.
//
// PUBLIC SHAPES ONLY (contract §10): this page reads GET /shops/{id}/hours, GET /shops/{id}/items and the
// caller's own basket. It never asks a member route, so no stock quantity, threshold, SKU, supplier or sales
// figure can reach it — availability is the boolean the service returns.
//
// PRICES ARE THE SERVER'S: every price, offer and total shown is the one in the latest answer; this page
// sends an item and a quantity, never a price or a total. Checkout sends an Idempotency-Key, so a retry
// after a lost answer returns the same order instead of placing a second one. NO PAYMENT IS TAKEN in M9,
// and the page says so where a person could assume otherwise.
import React, { useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router';
import { useToast } from '../context/ToastContext';
import {
  useAbandonBasket, useBasket, useCheckout, useIdempotencyKey, usePublicHours, usePublicItems, useSetBasketItem,
} from '../hooks/useShopOperations';
import type { CommerceSession } from '../api/commerce';
import { problemLines, type BasketLine, type BasketOut, type FulfilmentMethod, type PublicItem } from '../api/shopOperations';
import TeamShell from '../components/trade/seller/team/TeamShell';
import OpenStatus from '../components/trade/ops/OpenStatus';
import { LoadMore, OpsRefusal } from '../components/trade/ops/OpsRefusal';
import { MY_ORDERS_PATH, myOrderPath } from '../components/trade/ops/opsPaths';
import { basketProblemLabel, formatMoney, methodLabel, offerTerms, weekdayName } from '../components/trade/ops/opsText';
import '../components/trade/ops/ops.css';
import RadarLoader from '../components/ui/RadarLoader';
import { useShopFloorPresence } from '../hooks/useShopFloorPresence';
import ShopFloorLauncher from '../components/shopfloor/ShopFloorLauncher';

const CustomerNav: React.FC = () => (
  <nav className="team-nav" aria-label="Shopping">
    <Link to={MY_ORDERS_PATH} className="seller-btn seller-btn--ghost" data-testid="nav-my-orders">My orders</Link>
    <Link to="/trade" className="seller-btn seller-btn--ghost">Back to Trade</Link>
  </nav>
);

const Price: React.FC<{ list: number; effective: number; currency: string }> = ({ list, effective, currency }) => (
  <span className="ops__price" data-testid="item-price">
    <strong>{formatMoney(effective, currency)}</strong>
    {effective !== list && <> <s>{formatMoney(list, currency)}</s></>}
  </span>
);

const ItemCard: React.FC<{
  item: PublicItem; basket: BasketOut | undefined; busy: boolean;
  onSet: (listingId: string, variantId: string | null, quantity: number) => void;
}> = ({ item, basket, busy, onSet }) => {
  const [variantId, setVariantId] = useState('');
  const [quantity, setQuantity] = useState('1');
  const variant = item.variants.find((v) => v.id === variantId);
  const chosen = item.has_variants ? variant : item;
  const line = basket?.lines.find((l) => l.listing_id === item.id && (l.variant_id ?? '') === (item.has_variants ? variantId : ''));
  const count = Math.floor(Number(quantity));
  const basketable = item.pricing_mode === 'fixed';
  const canAdd = basketable && !!chosen && chosen.in_stock && count >= 1;

  return (
    <li className="ops__item" data-testid="shop-item" data-item-id={item.id}>
      <h3>{item.title}</h3>
      {item.description && <p className="team__note">{item.description}</p>}
      {chosen
        ? <Price list={chosen.price_cents} effective={chosen.effective_price_cents} currency={item.currency} />
        : <span className="team__muted">Choose a variant to see its price.</span>}
      {chosen?.offer && <span className="ops__badge" data-tone="good" data-testid="item-offer">{offerTerms(chosen.offer, item.currency)}</span>}
      {item.has_variants && (
        <div className="seller-field">
          <label htmlFor={`variant-${item.id}`}>Variant of {item.title}</label>
          <select id={`variant-${item.id}`} value={variantId} onChange={(e) => setVariantId(e.target.value)} data-testid="item-variant">
            <option value="">Choose…</option>
            {item.variants.map((v) => (
              <option key={v.id} value={v.id} disabled={!v.in_stock}>
                {v.name} — {formatMoney(v.effective_price_cents, item.currency)}{v.in_stock ? '' : ' (unavailable)'}
              </option>
            ))}
          </select>
        </div>
      )}
      {chosen && !chosen.in_stock && <span className="team__muted" data-testid="item-unavailable">Not available right now.</span>}
      {!basketable && <span className="team__muted">This item is sold by bargaining with the shop, not from the basket.</span>}
      {basketable && (
        <div className="ops__inline">
          <label htmlFor={`qty-${item.id}`}>Quantity</label>
          <input id={`qty-${item.id}`} type="number" min={1} max={999} step={1} value={quantity} onChange={(e) => setQuantity(e.target.value)} />
          <button type="button" className="seller-btn seller-btn--primary team__btn" disabled={busy || !canAdd} data-testid="item-add"
                  onClick={() => onSet(item.id, item.has_variants ? variantId : null, (line?.quantity ?? 0) + count)}>
            Add to basket<span className="team__sr">: {item.title}{variant ? ` — ${variant.name}` : ''}</span>
          </button>
        </div>
      )}
      {line && <span className="team__sub" data-testid="item-in-basket">{line.quantity} in your basket</span>}
    </li>
  );
};

const BasketLineRow: React.FC<{
  line: BasketLine; currency: string; busy: boolean; onSet: (line: BasketLine, quantity: number) => void;
}> = ({ line, currency, busy, onSet }) => {
  const [quantity, setQuantity] = useState(String(line.quantity));
  const name = `${line.title}${line.variant_name ? ` — ${line.variant_name}` : ''}`;
  return (
    <tr data-testid="basket-line" data-line-id={line.line_id} data-problem={line.problem ?? ''}>
      <th scope="row">
        {name}
        {line.offer && <span className="team__sub" data-testid="basket-line-offer">{offerTerms(line.offer, currency)}</span>}
        {line.assisted && <span className="team__sub">Set by the shop for you</span>}
        {line.problem && <span className="team__sub" role="alert" data-testid="basket-line-problem">{basketProblemLabel(line.problem)}</span>}
      </th>
      <td>
        <span className="ops__inline">
          <label className="team__sr" htmlFor={`line-${line.line_id}`}>Quantity of {name}</label>
          <input id={`line-${line.line_id}`} type="number" min={1} max={999} step={1} value={quantity} disabled={busy}
                 onChange={(e) => setQuantity(e.target.value)} />
          <button type="button" className="seller-btn seller-btn--ghost team__btn" data-testid="basket-line-update"
                  disabled={busy || !(Math.floor(Number(quantity)) >= 1) || Math.floor(Number(quantity)) === line.quantity}
                  onClick={() => onSet(line, Math.floor(Number(quantity)))}>
            Update<span className="team__sr"> {name}</span>
          </button>
        </span>
      </td>
      <td className="ops__num"><Price list={line.list_price_cents} effective={line.unit_price_cents} currency={currency} /></td>
      <td className="ops__num" data-testid="basket-line-total">{formatMoney(line.line_total_cents, currency)}</td>
      <td>
        <button type="button" className="seller-btn seller-btn--danger team__btn" disabled={busy} data-testid="basket-line-remove"
                onClick={() => onSet(line, 0)}>
          Remove<span className="team__sr"> {name}</span>
        </button>
      </td>
    </tr>
  );
};

const ShopFront: React.FC<{ session: CommerceSession; shopId: string }> = ({ session, shopId }) => {
  const { toast } = useToast();
  const navigate = useNavigate();
  const hours = usePublicHours(session, shopId);
  useShopFloorPresence(shopId);   // WP-C12: this open shop page puts the customer on the shop's digital floor
  const found = !!hours.data;
  const items = usePublicItems(session, shopId, undefined, found);
  const basket = useBasket(session, shopId, found);
  const setItem = useSetBasketItem(session, shopId);
  const abandon = useAbandonBasket(session, shopId);
  const checkout = useCheckout(session, shopId);
  const idem = useIdempotencyKey();
  const [method, setMethod] = useState<FulfilmentMethod | ''>('');
  const [note, setNote] = useState('');

  if (hours.isLoading) return <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading the shop…</p>;
  if (hours.isError || !hours.data) return <OpsRefusal error={hours.error} lead="This shop cannot be shown." />;

  const list = items.data?.pages.flatMap((p) => p.items) ?? [];
  const mine = basket.data;
  const offered: FulfilmentMethod[] = [];
  const fulfilment = mine?.fulfilment ?? hours.data.fulfilment;
  if (fulfilment.collection_offered) offered.push('collection');
  if (fulfilment.delivery_offered) offered.push('delivery');
  const chosenMethod = method && offered.includes(method) ? method : offered.length === 1 ? offered[0] : '';
  const busy = setItem.isPending || abandon.isPending || checkout.isPending;

  const set = (listingId: string, variantId: string | null, quantity: number) => {
    idem.settle();          // the basket changes: the next checkout is a new action
    checkout.reset();
    setItem.mutate({ listing_id: listingId, variant_id: variantId, quantity });
  };

  const place = (e: React.FormEvent) => {
    e.preventDefault();
    if (!chosenMethod) return;
    checkout.mutate(
      { body: { fulfilment_method: chosenMethod, ...(note.trim() ? { customer_note: note.trim() } : {}) }, idempotencyKey: idem.current() },
      {
        onSuccess: (answer) => {
          idem.settle();
          toast.success(answer.replayed ? 'This order was already placed.' : 'Order placed. No payment was taken.');
          navigate(myOrderPath(answer.result.id));
        },
        onError: (error) => idem.settle(error),
      },
    );
  };

  const blocked = problemLines(checkout.error);

  return (
    <>
      <ShopFloorLauncher shopId={shopId} />
      <section className="team__panel" aria-labelledby="shop-hours-h" data-testid="shop-hours">
        <div className="team__panel-head"><h2 id="shop-hours-h">Opening hours</h2></div>
        <OpenStatus status={hours.data.status} />
        {hours.data.weekly.length > 0 && (
          <p className="team__note" data-testid="shop-weekly">
            {hours.data.weekly.map((w) => `${weekdayName(w.weekday)} ${w.opens}–${w.closes}${w.overnight ? ' (next day)' : ''}`).join(' · ')}
          </p>
        )}
        <p className="team__note" data-testid="shop-fulfilment">
          {offered.length ? `Offers: ${offered.map((m) => methodLabel(m).toLowerCase()).join(' and ')}.` : 'This shop states no way of receiving an order.'}
          {fulfilment.preparation_minutes != null && ` Usual preparation time: ${fulfilment.preparation_minutes} minutes.`}
        </p>
      </section>

      <section className="team__panel" aria-labelledby="shop-items-h" data-testid="shop-items">
        <div className="team__panel-head"><h2 id="shop-items-h">Items</h2></div>
        {items.isLoading && <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading the items…</p>}
        {items.isError && <OpsRefusal error={items.error} lead="Couldn’t load the items." />}
        {items.data && list.length === 0 && <p className="team__state" role="status" data-testid="shop-items-empty">This shop has nothing on offer right now.</p>}
        {list.length > 0 && (
          <ul className="ops__items">
            {/* Nothing can be added until the server's basket is known: the quantity sent builds on its line. */}
            {list.map((item) => <ItemCard key={item.id} item={item} basket={mine} busy={busy || !mine} onSet={set} />)}
          </ul>
        )}
        <LoadMore query={items} what="items" />
        {setItem.isError && <OpsRefusal error={setItem.error} lead="The basket was not changed." />}
      </section>

      <section className="team__panel" aria-labelledby="shop-basket-h" data-testid="basket">
        <div className="team__panel-head">
          <h2 id="shop-basket-h">Your basket here</h2>
          {mine && mine.lines.length > 0 && (
            <button type="button" className="seller-btn seller-btn--ghost team__btn" disabled={busy} data-testid="basket-clear"
                    onClick={() => { idem.settle(); checkout.reset(); abandon.mutate(); }}>
              Empty the basket
            </button>
          )}
        </div>
        {basket.isLoading && <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading your basket…</p>}
        {basket.isError && <OpsRefusal error={basket.error} lead="Couldn’t load your basket." />}
        {abandon.isError && <OpsRefusal error={abandon.error} lead="The basket was not emptied." />}
        {mine && mine.lines.length === 0 && <p className="team__state" role="status" data-testid="basket-empty">Your basket in this shop is empty.</p>}
        {mine && mine.lines.length > 0 && (
          <>
            <div className="team__table-wrap">
              <table className="team__table" data-testid="basket-lines">
                <caption className="team__sr">The lines of your basket, priced by the service just now</caption>
                <thead>
                  <tr>
                    <th scope="col">Item</th><th scope="col">Quantity</th><th scope="col">Unit price</th><th scope="col">Line total</th>
                    <th scope="col"><span className="team__sr">Actions</span></th>
                  </tr>
                </thead>
                <tbody>
                  {mine.lines.map((l) => (
                    <BasketLineRow key={`${l.line_id}:${l.quantity}`} line={l} currency={mine.currency} busy={busy}
                                   onSet={(line, quantity) => set(line.listing_id, line.variant_id, quantity)} />
                  ))}
                </tbody>
              </table>
            </div>
            <dl className="team__dl" data-testid="basket-totals">
              <dt>Subtotal</dt><dd data-testid="basket-subtotal">{formatMoney(mine.subtotal_cents, mine.currency)}</dd>
              <dt>Offers</dt><dd data-testid="basket-discount">{mine.discount_cents ? formatMoney(-mine.discount_cents, mine.currency) : '—'}</dd>
              <dt>Total</dt><dd data-testid="basket-total"><strong>{formatMoney(mine.total_cents, mine.currency)}</strong></dd>
            </dl>
            <p className="team__note">
              Prices, offers and totals are calculated by the service each time the basket is shown, and again —
              then fixed — when the order is placed. A basket reserves nothing.
            </p>

            <form className="ops__form" onSubmit={place} aria-labelledby="shop-checkout-h" data-testid="checkout-form">
              <h3 id="shop-checkout-h">Place the order</h3>
              <fieldset className="team__fieldset">
                <legend>How will you receive it?</legend>
                {offered.length === 0 && <span className="team__muted">This shop states no way of receiving an order.</span>}
                {offered.map((m) => (
                  <label key={m} className="seller-toggle">
                    <input type="radio" name="fulfilment-method" value={m} checked={chosenMethod === m} disabled={busy}
                           onChange={() => { idem.settle(); setMethod(m); }} />
                    {methodLabel(m)}
                  </label>
                ))}
              </fieldset>
              <div className="seller-field">
                <label htmlFor="checkout-note">Note to the shop <span className="seller-field__hint">(optional)</span></label>
                <textarea id="checkout-note" className="seller-field__textarea" maxLength={500} value={note} disabled={busy}
                          onChange={(e) => { idem.settle(); setNote(e.target.value); }} />
              </div>
              <p className="team__notice" role="note" data-testid="checkout-payment-note">
                Placing the order takes no payment: Weespas does not collect or record money for shop orders yet.
              </p>
              <div className="ops__actions">
                <button type="submit" className="seller-btn seller-btn--primary" disabled={busy || !chosenMethod} data-testid="basket-checkout">
                  {checkout.isPending ? 'Placing the order…' : 'Place the order'}
                </button>
              </div>
              {checkout.isError && <OpsRefusal error={checkout.error} lead="No order was placed." />}
              {blocked.length > 0 && (
                <ul className="ops__entries" data-testid="checkout-problem-lines">
                  {blocked.map((p) => {
                    const line = mine.lines.find((l) => l.line_id === p.line_id);
                    return (
                      <li key={p.line_id}>
                        {line ? `${line.title}${line.variant_name ? ` — ${line.variant_name}` : ''}` : 'A line'}: {basketProblemLabel(p.problem)}
                      </li>
                    );
                  })}
                </ul>
              )}
            </form>
          </>
        )}
      </section>
    </>
  );
};

const ShopBasketPage: React.FC = () => {
  const { shopId = '' } = useParams<{ shopId: string }>();
  return (
    <TeamShell title="Order from this shop" eyebrow="Shop" nav={<CustomerNav />} gateText="Sign in to see this shop’s items and order from it." gateNext="trade">
      {(session) => <ShopFront session={session} shopId={shopId} />}
    </TeamShell>
  );
};

export default ShopBasketPage;
