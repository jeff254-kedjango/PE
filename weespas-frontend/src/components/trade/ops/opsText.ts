// Words for the shop-operations screens (M9 / WP-C9): labels for what the backend returns and one plain
// sentence for each refusal of docs/commerce/shop-operations.md. Nothing here decides anything — no price,
// no stock level, no opening state, no transition: it only says, in the console's language, what the API said.
import { centsToMajor } from '../../../api/commerce';
import { ShopOpsError } from '../../../api/shopOperations';
import type { PermissionsMineOut } from '../../../api/governance';
import { refusalMessage } from '../seller/team/teamText';

/** `…/permissions/mine` says this permission is `allowed` for the caller. Anything else — denied,
 *  approval-required, or a key the answer does not carry — offers nothing. */
export function permits(mine: PermissionsMineOut, permission: string): boolean {
  return mine.permissions[permission] === 'allowed';
}


/** Integer minor units as money, e.g. `KES 1,200` / `KES 1,200.50`. Formatting only — never arithmetic. */
export function formatMoney(cents: number, currency: string): string {
  const [whole, fraction] = centsToMajor(Math.abs(cents)).split('.');
  const grouped = Number(whole).toLocaleString('en-KE');
  return `${cents < 0 ? '−' : ''}${currency} ${grouped}${fraction ? `.${fraction.padEnd(2, '0')}` : ''}`;
}

/** One stock-holding unit (an item, or one of its variants) as a key and as words. */
export const unitKey = (u: { listing_id: string; variant_id: string | null }) => `${u.listing_id}|${u.variant_id ?? ''}`;
export const unitName = (u: { title: string; variant_name: string | null }) => `${u.title}${u.variant_name ? ` — ${u.variant_name}` : ''}`;

const WEEKDAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];

/** 0 = Monday … 6 = Sunday (the contract's numbering). */
export function weekdayName(weekday: number): string {
  return WEEKDAYS[weekday] ?? `Day ${weekday}`;
}

/** A `*_local` instant ("2026-12-07T18:00:00+03:00") as the shop's own clock reads it: the date and time
 *  are taken from the text the server sent, not converted by this device. */
export function localStamp(local: string | null | undefined): string {
  if (!local) return '—';
  const m = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})/.exec(local);
  return m ? `${m[1]} ${m[2]}` : local;
}

const pick = (labels: Record<string, string>) => (word: string | null | undefined): string =>
  (word ? labels[word] ?? word : '—');

/** A fulfilment state. These describe FULFILMENT only — none of them means that money changed hands. */
export const fulfilmentLabel = pick({
  placed: 'Placed', accepted: 'Accepted', prepared: 'Prepared', ready: 'Ready', collected: 'Collected',
  dispatched: 'Dispatched', delivered: 'Delivered', cancelled: 'Cancelled',
});

/** The button that asks the server for a move to `state`. */
export const transitionAction = pick({
  accepted: 'Accept the order', prepared: 'Mark prepared', ready: 'Mark ready', collected: 'Mark collected',
  dispatched: 'Mark dispatched', delivered: 'Mark delivered',
});

export const methodLabel = pick({ collection: 'Collection', delivery: 'Delivery' });

export const catalogueStatusLabel = pick({
  draft: 'Draft', published: 'Published', withdrawn: 'Withdrawn', removed: 'Removed',
});

export const offerStateLabel = pick({ scheduled: 'Scheduled', active: 'Active', expired: 'Expired', ended: 'Ended' });

export const ledgerReasonLabel = pick({
  opening_balance: 'Opening balance', received: 'Received', returned_to_supplier: 'Returned to supplier',
  damaged: 'Damaged', lost: 'Lost', found: 'Found', correction: 'Correction', stock_take: 'Stock take',
  manual_adjustment: 'Manual adjustment', bulk_update: 'Bulk update', variant_conversion: 'Moved to variants',
  transfer_out: 'Transfer out', transfer_in: 'Transfer in', sale: 'Sale', sale_reversal: 'Sale reversed',
  order_cancelled: 'Order cancelled',
});

/** Who acted, as the backend names the kind / role. `shop`: the customer view never names a staff member. */
export const actorLabel = pick({
  owner: 'Owner', manager: 'Manager', staff: 'Staff', customer: 'Customer', shop: 'The shop', system: 'System',
  migration: 'Data migration',
});

export const historyEventLabel = pick({
  placed: 'Placed', note: 'Note', created: 'Created', published: 'Published', withdrawn: 'Withdrawn',
  cancelled: 'Cancelled', updated: 'Updated', removed: 'Removed',
});

export const basketProblemLabel = pick({
  unavailable: 'No longer available — remove it to place the order.',
  'insufficient-stock': 'Not enough in stock for this quantity — lower it to place the order.',
});

/** The public terms of a reduction, as returned. */
export function offerTerms(
  offer: { name: string | null; percent_off?: number | null; amount_off_cents?: number | null; kind?: string } | null | undefined,
  currency: string,
): string {
  if (!offer) return '';
  const value = offer.percent_off != null ? `${offer.percent_off}% off`
    : offer.amount_off_cents != null ? `${formatMoney(offer.amount_off_cents, currency)} off` : '';
  const what = offer.kind === 'flash_sale' ? 'Flash sale' : offer.name || 'Offer';
  return value ? `${what} (${value})` : what;
}

/** "size: M, colour: Blue" → {size: "M", colour: "Blue"}; blank → {}. null when a pair is not `name: value`. */
export function parseAttributes(text: string): Record<string, string> | null {
  const out: Record<string, string> = {};
  for (const part of text.split(',').map((p) => p.trim()).filter(Boolean)) {
    const at = part.indexOf(':');
    if (at <= 0 || at === part.length - 1) return null;
    out[part.slice(0, at).trim()] = part.slice(at + 1).trim();
  }
  return out;
}

export function formatAttributes(attributes: Record<string, string> | null | undefined): string {
  return Object.entries(attributes ?? {}).map(([k, v]) => `${k}: ${v}`).join(', ');
}

/** What the screens say about money on a shop order. M9 takes no payment: `financial_state` is "none", and
 *  a fulfilment state (even Delivered / Collected) says nothing about money. Any other value is shown as the
 *  service sent it — never translated into a claim. */
export function paymentNote(order: { financial_state: string }): string {
  if (order.financial_state === 'none') {
    return 'No payment has been taken or recorded for this order on Weespas. The state shown here is about '
      + 'fulfilment only — it says nothing about money.';
  }
  return `Financial state reported by the service: “${order.financial_state}”. The fulfilment state shown here says `
    + 'nothing about money.';
}

const NOT_PUBLISHABLE: Record<string, string> = {
  'price-required': 'it needs a price of at least 1',
  'variant-required': 'it has variants but none is active',
};

const CODES: Record<string, string> = {
  'item-not-found': 'That item is not in this shop (or is not available).',
  'variant-not-found': 'That variant is not part of this item.',
  'offer-not-found': 'That offer is not in this shop.',
  'supplier-not-found': 'That supplier is not in this business.',
  'price-not-found': 'That supplier price no longer exists.',
  'order-not-found': 'That order does not exist here.',
  'basket-not-found': 'That basket is not in this shop.',
  'exception-not-found': 'There is no exception on that date.',
  'shop-location-duplicate': 'Another shop of this business already has that floor / unit in the same building.',
  'fulfilment-method-required': 'At least one of collection and delivery must stay offered.',
  'timezone-invalid': 'That is not a timezone name the service knows (for example Africa/Nairobi).',
  'hours-overlap': 'Two intervals that start on the same day overlap.',
  'exception-interval-required': 'An exception that is not “closed” needs both an opening and a closing time.',
  'shop-location-unmapped': 'This shop has no point on the map yet. The Owner sets it in the shop’s location first.',
  'category-unknown': 'That category is not in the service’s list.',
  'item-removed': 'This item was removed and can no longer be changed or published.',
  'pricing-mode-with-variants': 'An item with variants is fixed-price.',
  'already-published': 'This item is already published.',
  'not-published': 'This item is not published, so it cannot be withdrawn.',
  'variant-name-taken': 'This item already has a variant with that name.',
  'item-not-variantable': 'This item cannot have variants (a bargain-priced item or a social post).',
  'variant-limit': 'This item already has the most variants the service allows.',
  'variant-archived': 'This variant is archived and can no longer be changed.',
  'variant-has-stock': 'This variant still holds stock. Adjust its stock to 0 first.',
  'offer-value-invalid': 'Give exactly the value of the chosen kind: a percentage (1–95) or an amount.',
  'offer-window-invalid': 'The offer must end after it starts, within 366 days.',
  'offer-limit': 'This shop already has the most offers the service allows.',
  'offer-ended': 'This offer has ended and can no longer be changed.',
  'idempotency-key-required': 'The request was sent without its repeat-protection key. Reload the page and try again.',
  'variant-required': 'This item has variants: choose the variant.',
  'reason-invalid': 'Choose one of the reasons in the list.',
  'reason-sign-mismatch': 'The direction of the change does not match the reason (for example “Damaged” takes stock out).',
  'insufficient-stock': 'Not enough stock: the service refused, and nothing was changed.',
  'no-change': 'The stock is already at that number. Nothing was written.',
  'listing-has-variants': 'This item has variants: its stock moves per variant.',
  'transfer-cross-business': 'Stock can only be transferred between shops of the same business.',
  'transfer-same-shop': 'The destination must be a different shop.',
  'supplier-name-taken': 'This business already has a supplier with that name.',
  'item-not-basketable': 'This item cannot be ordered from the basket.',
  'own-shop': 'You own this business, so you cannot order from its shops.',
  'basket-full': 'The basket already has the most lines the service allows.',
  'basket-empty': 'The basket is empty.',
  'fulfilment-method-not-offered': 'This shop does not offer that way of receiving the order.',
  'basket-unavailable': 'Something in the basket is no longer available. Nothing was ordered.',
  'basket-not-active': 'That basket is no longer active.',
  'state-unknown': 'The service does not know that order state.',
  'use-cancel-route': 'Cancelling an order needs a reason: use Cancel.',
  'order-changed': 'This order was changed by someone else a moment ago. It has been reloaded — check it and try again.',
  'order-closed': 'This order is finished: nothing more can be added to it.',
  // Added to the contract after CONTRACT-READY (§12).
  'supplier-not-applicable': 'A supplier can be named only with “Received” or “Returned to supplier”.',
  'offer-scope-invalid': 'An offer for a variant must also name the item the variant belongs to.',
  'basket-mixed-currency': 'The basket holds items priced in different currencies: they cannot be one order.',
  'time-invalid': 'One of the times is not a valid time of day (HH:MM, 00:00 to 23:59).',
  'hours-too-many-intervals': 'A day can have at most three opening intervals.',
  'weekday-invalid': 'One of the days is not a day of the week.',
  'status-unknown': 'The service does not know that status.',
  'cursor-invalid': 'That page of the list is no longer available. Reload the list.',
  'attributes-invalid': 'The variant’s attributes were not accepted: at most six short “name: value” pairs.',
};

/** One plain sentence for whatever a shop-operations call threw. The backend's code is authoritative; this
 *  only words it. Codes shared with the staff-and-roles screens fall through to their wording. */
export function opsRefusalMessage(err: unknown): string {
  if (!(err instanceof ShopOpsError)) return refusalMessage(err);
  if (err.code === 'permission-denied' && err.reason === 'business-wide-membership-required') {
    return 'Suppliers belong to the whole business. Your role covers one shop only, so the service refuses this.';
  }
  if (err.code === 'not-publishable') {
    const why = err.reason ? NOT_PUBLISHABLE[err.reason] ?? err.reason : null;
    return `This item cannot be published yet${why ? `: ${why}` : ''}.`;
  }
  if (err.code === 'invalid-transition') {
    const allowed = Array.isArray(err.extra.allowed) ? (err.extra.allowed as unknown[]).map(String) : [];
    const from = typeof err.extra.from === 'string' ? fulfilmentLabel(err.extra.from) : null;
    const to = typeof err.extra.to === 'string' ? fulfilmentLabel(err.extra.to) : null;
    return `The service refused that move${from && to ? ` (${from} → ${to})` : ''}. `
      + (allowed.length ? `From here it accepts: ${allowed.map((s) => fulfilmentLabel(s)).join(', ')}.` : 'Nothing more can be done with this order.');
  }
  if (err.code === 'validation' && err.fieldErrors.length) {
    return `The service did not accept what was sent: ${err.fieldErrors.map((f) => `${f.field.replace(/^body\./, '')} — ${f.message}`).join('; ')}.`;
  }
  if (err.code === 'unknown' && err.text) return `The service refused this (${err.status}): ${err.text}`;
  return CODES[err.code] ?? refusalMessage(err);
}
