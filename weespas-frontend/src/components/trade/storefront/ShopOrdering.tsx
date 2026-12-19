// ShopOrdering — the buying half of the ONE storefront page: one shop's published items as a product grid
// (search, category chips with counts, inline add / quantity steppers, variant choice on the card) and the
// caller's basket there as a sticky "Your order" panel with the whole checkout in it. Browsing, filling the
// basket and placing the order happen on this page; nothing navigates away until the customer chooses to
// open the order they placed.
//
// PUBLIC SHAPES ONLY (shop-operations contract §10): GET /shops/{id}/hours, GET /shops/{id}/items and the
// caller's own basket. No member route, so no stock quantity, threshold, SKU, supplier or sales figure can
// reach it — availability is the boolean the service returns.
//
// PRICES ARE THE SERVER'S: every price, offer and total shown is the one in the latest answer; the page sends an
// item and a quantity, never a price or a total. Checkout sends an Idempotency-Key: a retry after a lost answer
// returns the same order instead of placing a second one; a definite refusal, or any change to what is asked
// (basket, method, note), makes the next attempt a new action with a new key. NO PAYMENT IS TAKEN, and the
// panel says so where a person could assume otherwise.
import React, { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router';
import { useToast } from '../../../context/ToastContext';
import {
  useAbandonBasket, useBasket, useCatalogueCategories, useCheckout, useIdempotencyKey, usePublicHours,
  usePublicItems, useSetBasketItem,
} from '../../../hooks/useShopOperations';
import type { CommerceSession } from '../../../api/commerce';
import {
  problemLines, type BasketLine, type BasketOut, type FulfilmentMethod, type PublicHoursOut, type PublicItem,
  type ShopOrder,
} from '../../../api/shopOperations';
import TrustedImage from '../../ui/TrustedImage';
import RadarLoader from '../../ui/RadarLoader';
import OpenStatus from '../ops/OpenStatus';
import { OpsRefusal } from '../ops/OpsRefusal';
import { MY_ORDERS_PATH, myOrderPath } from '../ops/opsPaths';
import { basketProblemLabel, formatMoney, methodLabel, offerTerms, weekdayName } from '../ops/opsText';

/** Items are loaded page by page until this many are on screen, so search and the category counts cover the
 *  whole of an ordinary shop; a larger catalogue keeps a "Show more" at the end. */
const AUTO_LOAD_LIMIT = 200;

type SetLine = (listingId: string, variantId: string | null, quantity: number) => void;

const Price: React.FC<{ list: number; effective: number; currency: string }> = ({ list, effective, currency }) => (
  <span className="st-price" data-testid="item-price">
    <strong>{formatMoney(effective, currency)}</strong>
    {effective !== list && <> <s>{formatMoney(list, currency)}</s></>}
  </span>
);

/** − n + for a quantity the SERVER's basket holds. "+" sends n + 1, "−" sends n − 1 (0 removes the line). */
const Stepper: React.FC<{ quantity: number; busy: boolean; name: string; onSet: (q: number) => void; size?: 'sm' }> = ({ quantity, busy, name, onSet, size }) => (
  <span className={`st-stepper${size ? ` st-stepper--${size}` : ''}`} data-testid="stepper">
    <button type="button" disabled={busy} onClick={() => onSet(quantity - 1)} aria-label={`One less ${name}`} data-testid="stepper-less">−</button>
    <output aria-live="polite" aria-label={`Quantity of ${name}`} data-testid="stepper-quantity">{quantity}</output>
    <button type="button" disabled={busy} onClick={() => onSet(quantity + 1)} aria-label={`One more ${name}`} data-testid="stepper-more">+</button>
  </span>
);

const ItemCard: React.FC<{ item: PublicItem; basket: BasketOut | undefined; busy: boolean; onSet: SetLine }> = ({ item, basket, busy, onSet }) => {
  const [variantId, setVariantId] = useState('');
  const variant = item.variants.find((v) => v.id === variantId);
  const chosen = item.has_variants ? variant : item;
  const line = basket?.lines.find((l) => l.listing_id === item.id && (l.variant_id ?? '') === (item.has_variants ? variantId : ''));
  const basketable = item.pricing_mode === 'fixed';
  const canAdd = basketable && !!chosen && chosen.in_stock;
  const offer = chosen?.offer ?? (item.has_variants ? null : item.offer);
  const name = `${item.title}${variant ? ` — ${variant.name}` : ''}`;
  // The price a card shows before a variant is chosen: the lowest of its variants, said as "from".
  const from = item.has_variants && !variant && item.variants.length
    ? Math.min(...item.variants.map((v) => v.effective_price_cents)) : null;

  return (
    <li className="st-card" data-testid="shop-item" data-item-id={item.id}>
      <div className="st-card__media">
        <TrustedImage
          src={item.media_urls[0]}
          alt=""
          aria-hidden="true"
          loading="lazy"
          fallback={<span className="st-card__media-fallback" aria-hidden="true">{item.title.slice(0, 1)}</span>}
        />
        {offer && <span className="st-card__badge" data-testid="item-offer">{offerTerms(offer, item.currency)}</span>}
      </div>
      <div className="st-card__body">
        <h3 className="st-card__title">{item.title}</h3>
        {item.description && <p className="st-card__desc">{item.description}</p>}
        {item.has_variants && (
          <div className="st-variants" role="radiogroup" aria-label={`Variant of ${item.title}`} data-testid="item-variants">
            {item.variants.map((v) => (
              <button
                key={v.id}
                type="button"
                role="radio"
                aria-checked={variantId === v.id}
                disabled={!v.in_stock}
                className="st-chip st-chip--sm"
                onClick={() => setVariantId(variantId === v.id ? '' : v.id)}
                data-testid="item-variant"
                data-variant-id={v.id}
                title={v.in_stock ? formatMoney(v.effective_price_cents, item.currency) : 'Unavailable'}
              >
                {v.name}{v.in_stock ? '' : ' · unavailable'}
              </button>
            ))}
          </div>
        )}
        {chosen && !chosen.in_stock && <span className="st-card__note" data-testid="item-unavailable">Not available right now.</span>}
        {!basketable && <span className="st-card__note">Sold by agreeing a price with the shop — ask them in the chat.</span>}
        <div className="st-card__foot">
          {chosen
            ? <Price list={chosen.price_cents} effective={chosen.effective_price_cents} currency={item.currency} />
            : <span className="st-price st-price--from" data-testid="item-price-from">{from !== null ? <>from <strong>{formatMoney(from, item.currency)}</strong></> : 'Choose a variant'}</span>}
          {basketable && (line
            ? <Stepper quantity={line.quantity} busy={busy} name={name} onSet={(q) => onSet(item.id, item.has_variants ? variantId : null, q)} />
            : (
              <button
                type="button"
                className="st-add"
                disabled={busy || !canAdd}
                onClick={() => onSet(item.id, item.has_variants ? variantId : null, 1)}
                data-testid="item-add"
                title={item.has_variants && !variant ? 'Choose a variant first' : undefined}
              >
                <span aria-hidden="true">+</span> Add<span className="st-sr">: {name}</span>
              </button>
            ))}
        </div>
      </div>
    </li>
  );
};

const BasketLineRow: React.FC<{ line: BasketLine; currency: string; busy: boolean; onSet: (line: BasketLine, quantity: number) => void }> = ({ line, currency, busy, onSet }) => {
  const name = `${line.title}${line.variant_name ? ` — ${line.variant_name}` : ''}`;
  return (
    <li className="st-line" data-testid="basket-line" data-line-id={line.line_id} data-problem={line.problem ?? ''}>
      <div className="st-line__thumb">
        <TrustedImage src={line.media_url} alt="" aria-hidden="true" fallback={<span aria-hidden="true">{line.title.slice(0, 1)}</span>} />
      </div>
      <div className="st-line__main">
        <p className="st-line__name">{line.title}</p>
        {line.variant_name && <p className="st-line__sub">{line.variant_name}</p>}
        {line.offer && <p className="st-line__offer" data-testid="basket-line-offer">{offerTerms(line.offer, currency)}</p>}
        {line.assisted && <p className="st-line__sub">Set by the shop for you</p>}
        {line.problem && <p className="st-line__problem" role="alert" data-testid="basket-line-problem">{basketProblemLabel(line.problem)}</p>}
        <div className="st-line__row">
          <Stepper size="sm" quantity={line.quantity} busy={busy} name={name} onSet={(q) => onSet(line, q)} />
          <span className="st-line__total" data-testid="basket-line-total">{formatMoney(line.line_total_cents, currency)}</span>
        </div>
        <span className="st-line__unit" data-testid="basket-line-unit">
          <Price list={line.list_price_cents} effective={line.unit_price_cents} currency={currency} /> each
        </span>
      </div>
      <button type="button" className="st-line__remove" disabled={busy} onClick={() => onSet(line, 0)} data-testid="basket-line-remove" aria-label={`Remove ${name}`}>
        ×
      </button>
    </li>
  );
};

/** The placed order, kept in the panel: the customer stays in the shop and opens the order when they want. */
const Placed: React.FC<{ order: ShopOrder; replayed: boolean; onDone: () => void }> = ({ order, replayed, onDone }) => (
  <div className="st-placed" role="status" data-testid="order-placed">
    <span className="st-placed__mark" aria-hidden="true">✓</span>
    <h3>{replayed ? 'This order was already placed' : 'Order placed'}</h3>
    <p>The shop has your order. No payment was taken — Weespas does not collect money for shop orders yet.</p>
    <div className="st-placed__actions">
      <Link to={myOrderPath(order.id)} className="st-btn st-btn--primary" data-testid="order-placed-open">Track this order</Link>
      <button type="button" className="st-btn st-btn--ghost" onClick={onDone}>Keep shopping</button>
    </div>
  </div>
);

interface PanelProps {
  session: CommerceSession;
  shopId: string;
  hours: PublicHoursOut;
  basket: ReturnType<typeof useBasket>;
  busy: boolean;
  set: SetLine;
  onOrdered: (order: ShopOrder, replayed: boolean) => void;
  checkout: ReturnType<typeof useCheckout>;
  idem: ReturnType<typeof useIdempotencyKey>;
}

const OrderPanel: React.FC<PanelProps> = ({ shopId, session, hours, basket, busy, set, onOrdered, checkout, idem }) => {
  const abandon = useAbandonBasket(session, shopId);
  const [method, setMethod] = useState<FulfilmentMethod | ''>('');
  const [note, setNote] = useState('');
  const mine = basket.data;
  const fulfilment = mine?.fulfilment ?? hours.fulfilment;
  const offered: FulfilmentMethod[] = [];
  if (fulfilment.collection_offered) offered.push('collection');
  if (fulfilment.delivery_offered) offered.push('delivery');
  const chosenMethod = method && offered.includes(method) ? method : offered.length === 1 ? offered[0] : '';
  const working = busy || abandon.isPending;
  const blocked = problemLines(checkout.error);
  const lines = mine?.lines ?? [];
  const count = lines.reduce((n, l) => n + l.quantity, 0);

  const place = (e: React.FormEvent) => {
    e.preventDefault();
    if (!chosenMethod) return;
    checkout.mutate(
      { body: { fulfilment_method: chosenMethod, ...(note.trim() ? { customer_note: note.trim() } : {}) }, idempotencyKey: idem.current() },
      {
        onSuccess: (answer) => { idem.settle(); setNote(''); onOrdered(answer.result, !!answer.replayed); },
        onError: (error) => idem.settle(error),
      },
    );
  };

  return (
    <section className="st-order" aria-labelledby="st-order-h" data-testid="basket">
      <header className="st-order__head">
        <h2 id="st-order-h">Your order</h2>
        {lines.length > 0 && (
          <button type="button" className="st-link" disabled={working} data-testid="basket-clear"
                  onClick={() => { idem.settle(); checkout.reset(); abandon.mutate(); }}>
            Clear
          </button>
        )}
      </header>
      {basket.isLoading && <p className="st-order__state" role="status"><RadarLoader size="sm" decorative inline />Loading your basket…</p>}
      {basket.isError && <OpsRefusal error={basket.error} lead="Couldn’t load your basket." />}
      {abandon.isError && <OpsRefusal error={abandon.error} lead="The basket was not emptied." />}
      {mine && lines.length === 0 && (
        <div className="st-order__empty" role="status" data-testid="basket-empty">
          <span className="st-order__empty-mark" aria-hidden="true">+</span>
          <p>Your basket here is empty.</p>
          <p className="st-muted">Add items from the menu to start an order.</p>
        </div>
      )}
      {mine && lines.length > 0 && (
        <>
          <ul className="st-order__lines" data-testid="basket-lines">
            {lines.map((l) => (
              <BasketLineRow key={`${l.line_id}:${l.quantity}`} line={l} currency={mine.currency} busy={working}
                             onSet={(line, quantity) => set(line.listing_id, line.variant_id, quantity)} />
            ))}
          </ul>
          <dl className="st-order__totals" data-testid="basket-totals">
            <div><dt>Subtotal · {count} item{count === 1 ? '' : 's'}</dt><dd data-testid="basket-subtotal">{formatMoney(mine.subtotal_cents, mine.currency)}</dd></div>
            <div><dt>Offers</dt><dd data-testid="basket-discount">{mine.discount_cents ? formatMoney(-mine.discount_cents, mine.currency) : '—'}</dd></div>
            <div className="st-order__total"><dt>Total</dt><dd data-testid="basket-total">{formatMoney(mine.total_cents, mine.currency)}</dd></div>
          </dl>

          <form className="st-order__form" onSubmit={place} aria-label="Place the order" data-testid="checkout-form">
            <fieldset className="st-segment">
              <legend>How will you receive it?</legend>
              {offered.length === 0 && <span className="st-muted">This shop states no way of receiving an order.</span>}
              <div className="st-segment__options">
                {offered.map((m) => (
                  <label key={m} className={`st-segment__option${chosenMethod === m ? ' st-segment__option--on' : ''}`}>
                    <input type="radio" name="fulfilment-method" value={m} checked={chosenMethod === m} disabled={working}
                           onChange={() => { idem.settle(); setMethod(m); }} />
                    {methodLabel(m)}
                  </label>
                ))}
              </div>
            </fieldset>
            <label className="st-field">
              <span>Note to the shop <em>(optional)</em></span>
              <textarea id="checkout-note" maxLength={500} rows={2} value={note} disabled={working}
                        onChange={(e) => { idem.settle(); setNote(e.target.value); }} />
            </label>
            <button type="submit" className="st-btn st-btn--primary st-btn--block" disabled={working || !chosenMethod} data-testid="basket-checkout">
              {checkout.isPending ? 'Placing the order…' : <>Place the order <span className="st-btn__amount">{formatMoney(mine.total_cents, mine.currency)}</span></>}
            </button>
            <p className="st-order__fine" role="note" data-testid="checkout-payment-note">
              Placing the order takes no payment: Weespas does not collect or record money for shop orders yet.
              Prices and totals are the shop’s, recalculated now and fixed when the order is placed. A basket reserves nothing.
            </p>
            {checkout.isError && <OpsRefusal error={checkout.error} lead="No order was placed." />}
            {blocked.length > 0 && (
              <ul className="st-order__blocked" data-testid="checkout-problem-lines">
                {blocked.map((p) => {
                  const line = lines.find((l) => l.line_id === p.line_id);
                  return <li key={p.line_id}>{line ? `${line.title}${line.variant_name ? ` — ${line.variant_name}` : ''}` : 'A line'}: {basketProblemLabel(p.problem)}</li>;
                })}
              </ul>
            )}
          </form>
        </>
      )}
      <Link to={MY_ORDERS_PATH} className="st-order__orders" data-testid="nav-my-orders">My orders</Link>
    </section>
  );
};

/** Hours, ways of receiving an order and preparation time — the shop's practical facts, as the server says. */
export const ShopFacts: React.FC<{ hours: PublicHoursOut }> = ({ hours }) => {
  const f = hours.fulfilment;
  const offered = [f.collection_offered && 'collection', f.delivery_offered && 'delivery'].filter(Boolean) as FulfilmentMethod[];
  return (
    <section className="st-facts" aria-label="Opening hours and ordering" data-testid="shop-hours">
      <OpenStatus status={hours.status} />
      {hours.weekly.length > 0 && (
        <p className="st-facts__week" data-testid="shop-weekly">
          {hours.weekly.map((w) => `${weekdayName(w.weekday)} ${w.opens}–${w.closes}${w.overnight ? ' (next day)' : ''}`).join(' · ')}
        </p>
      )}
      <p className="st-facts__ways" data-testid="shop-fulfilment">
        {offered.length ? `Offers: ${offered.map((m) => methodLabel(m).toLowerCase()).join(' and ')}.` : 'This shop states no way of receiving an order.'}
        {f.preparation_minutes != null && ` Usual preparation time: ${f.preparation_minutes} minutes.`}
      </p>
    </section>
  );
};

interface ShopOrderingProps {
  session: CommerceSession;
  shopId: string;
  /** The shop's hours answer, already loaded by the page (it is also how the page knows the shop exists). */
  hours: PublicHoursOut;
}

const ShopOrdering: React.FC<ShopOrderingProps> = ({ session, shopId, hours }) => {
  const { toast } = useToast();
  const items = usePublicItems(session, shopId, undefined, true);
  const basket = useBasket(session, shopId, true);
  const categories = useCatalogueCategories(session);
  const setItem = useSetBasketItem(session, shopId);
  const checkout = useCheckout(session, shopId);
  const idem = useIdempotencyKey();
  const [query, setQuery] = useState('');
  const [category, setCategory] = useState<string>('');
  const [placed, setPlaced] = useState<{ order: ShopOrder; replayed: boolean } | null>(null);
  const [sheetOpen, setSheetOpen] = useState(false);

  const list = useMemo(() => items.data?.pages.flatMap((p) => p.items) ?? [], [items.data]);
  // Load the rest of an ordinary catalogue so search and the counts are about the whole shop.
  useEffect(() => {
    if (items.hasNextPage && !items.isFetchingNextPage && list.length < AUTO_LOAD_LIMIT) void items.fetchNextPage();
  }, [items, list.length]);

  const labels = useMemo(() => new Map((categories.data?.categories ?? []).map((c) => [c.slug, c.name])), [categories.data]);
  const counts = useMemo(() => {
    const m = new Map<string, number>();
    for (const it of list) if (it.product_category) m.set(it.product_category, (m.get(it.product_category) ?? 0) + 1);
    return [...m.entries()].sort((a, b) => b[1] - a[1]);
  }, [list]);
  const q = query.trim().toLowerCase();
  const shown = list.filter((it) => (!category || it.product_category === category)
    && (!q || it.title.toLowerCase().includes(q) || (it.description ?? '').toLowerCase().includes(q)));

  const mine = basket.data;
  const busy = setItem.isPending || checkout.isPending;
  const set: SetLine = (listingId, variantId, quantity) => {
    idem.settle();          // the basket changes: the next checkout is a new action
    checkout.reset();
    setPlaced(null);
    setItem.mutate({ listing_id: listingId, variant_id: variantId, quantity: Math.max(0, quantity) });
  };
  const onOrdered = (order: ShopOrder, replayed: boolean) => {
    toast.success(replayed ? 'This order was already placed.' : 'Order placed. No payment was taken.');
    setPlaced({ order, replayed });
  };
  const count = mine?.lines.reduce((n, l) => n + l.quantity, 0) ?? 0;

  return (
    <div className="st-shop" data-testid="shop-ordering">
      <div className="st-shop__catalogue" data-testid="shop-items">
        <div className="st-toolbar">
          <label className="st-search">
            <span className="st-sr">Search this shop</span>
            <span className="st-search__icon" aria-hidden="true">⌕</span>
            <input type="search" placeholder="Search this shop" value={query} onChange={(e) => setQuery(e.target.value)} data-testid="shop-search" />
          </label>
          {counts.length > 0 && (
            <div className="st-chips" role="group" aria-label="Categories" data-testid="shop-categories">
              <button type="button" className="st-chip" aria-pressed={!category} onClick={() => setCategory('')} data-testid="shop-category">
                All <span className="st-chip__count">{list.length}</span>
              </button>
              {counts.map(([slug, n]) => (
                <button key={slug} type="button" className="st-chip" aria-pressed={category === slug} onClick={() => setCategory(category === slug ? '' : slug)} data-testid="shop-category">
                  {labels.get(slug) ?? slug} <span className="st-chip__count">{n}</span>
                </button>
              ))}
            </div>
          )}
        </div>
        {items.isLoading && <p className="st-state" role="status"><RadarLoader size="sm" decorative inline />Loading the items…</p>}
        {items.isError && <OpsRefusal error={items.error} lead="Couldn’t load the items." />}
        {items.data && list.length === 0 && <p className="st-state" role="status" data-testid="shop-items-empty">This shop has nothing on offer right now.</p>}
        {list.length > 0 && shown.length === 0 && <p className="st-state" role="status" data-testid="shop-items-none">Nothing here matches “{query}”.</p>}
        {shown.length > 0 && (
          <ul className="st-grid">
            {/* Nothing can be added until the server's basket is known: the quantity sent builds on its line. */}
            {shown.map((item) => <ItemCard key={item.id} item={item} basket={mine} busy={busy || !mine} onSet={set} />)}
          </ul>
        )}
        {items.hasNextPage && list.length >= AUTO_LOAD_LIMIT && (
          <button type="button" className="st-btn st-btn--ghost st-more" disabled={items.isFetchingNextPage} onClick={() => void items.fetchNextPage()} data-testid="load-more-items">
            {items.isFetchingNextPage ? 'Loading…' : 'Show more items'}
          </button>
        )}
        {setItem.isError && <OpsRefusal error={setItem.error} lead="The basket was not changed." />}
      </div>

      <aside className={`st-shop__panel${sheetOpen ? ' st-shop__panel--open' : ''}`} aria-label="Your order">
        <button type="button" className="st-sheet-close" onClick={() => setSheetOpen(false)} aria-label="Close your order">×</button>
        {placed
          ? <Placed order={placed.order} replayed={placed.replayed} onDone={() => setPlaced(null)} />
          : <OrderPanel session={session} shopId={shopId} hours={hours} basket={basket} busy={busy} set={set} onOrdered={onOrdered} checkout={checkout} idem={idem} />}
      </aside>

      {/* Narrow screens: the panel is a sheet, opened from this bar. */}
      {mine && count > 0 && !sheetOpen && (
        <button type="button" className="st-basket-bar" onClick={() => setSheetOpen(true)} data-testid="basket-bar">
          <span className="st-basket-bar__count">{count}</span>
          <span>View your order</span>
          <strong>{formatMoney(mine.total_cents, mine.currency)}</strong>
        </button>
      )}
    </div>
  );
};

export default ShopOrdering;
