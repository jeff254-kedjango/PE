// opsText: wording only. Every helper says what the backend said — it never computes a price, converts a
// shop-local time, guesses an unknown word or turns a fulfilment state into a statement about money.
import { describe, it, expect } from 'vitest';
import { DownstreamAuthError } from '../../../api/config';
import { GovernanceApiError } from '../../../api/governance';
import { ShopOpsError } from '../../../api/shopOperations';
import { opsPermissions, opsRefusal } from '../../../test-utils/shopOpsHarness';
import {
  actorLabel, basketProblemLabel, catalogueStatusLabel, formatAttributes, formatMoney, fulfilmentLabel,
  historyEventLabel, ledgerReasonLabel, localStamp, methodLabel, offerStateLabel, offerTerms, opsRefusalMessage,
  parseAttributes, paymentNote, permits, transitionAction, unitKey, unitName, weekdayName,
} from './opsText';

const NOT_FOUND_SENTENCE =
  'Nothing to show here. Either this does not exist, or your account has no role in it — the service gives the same answer for both.';

describe('formatMoney', () => {
  it.each([
    [120000, 'KES 1,200'],
    [120050, 'KES 1,200.50'],
    [120005, 'KES 1,200.05'],
    [5, 'KES 0.05'],
    [0, 'KES 0'],
    [123456789, 'KES 1,234,567.89'],
    [99, 'KES 0.99'],
  ])('%i minor units → %s', (cents, text) => {
    expect(formatMoney(cents, 'KES')).toBe(text);
  });

  it('a negative amount carries a minus sign in front of the currency', () => {
    expect(formatMoney(-24000, 'KES')).toBe('−KES 240');
    expect(formatMoney(-12345, 'KES')).toBe('−KES 123.45');
  });

  it('uses the currency as returned', () => {
    expect(formatMoney(150000, 'UGX')).toBe('UGX 1,500');
  });
});

describe('localStamp', () => {
  it('reads the date and time out of the server’s local text', () => {
    expect(localStamp('2026-12-07T18:00:00+03:00')).toBe('2026-12-07 18:00');
  });

  it('never converts to the device’s zone, whatever the offset', () => {
    expect(localStamp('2026-12-07T23:30:00-05:00')).toBe('2026-12-07 23:30');
    expect(localStamp('2026-12-08T00:15:00+13:00')).toBe('2026-12-08 00:15');
    expect(localStamp('2026-12-07T06:45:00Z')).toBe('2026-12-07 06:45');
  });

  it('nothing → a dash; text that is not a timestamp → as sent', () => {
    expect(localStamp(null)).toBe('—');
    expect(localStamp(undefined)).toBe('—');
    expect(localStamp('')).toBe('—');
    expect(localStamp('tomorrow morning')).toBe('tomorrow morning');
  });
});

describe('weekdayName', () => {
  it('0 is Monday … 6 is Sunday (the contract’s numbering)', () => {
    expect([0, 1, 2, 3, 4, 5, 6].map(weekdayName)).toEqual(
      ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'],
    );
  });

  it('a number outside the week is shown, not mapped', () => {
    expect(weekdayName(7)).toBe('Day 7');
    expect(weekdayName(-1)).toBe('Day -1');
  });
});

describe('labels', () => {
  it.each([
    ['fulfilmentLabel', fulfilmentLabel, { placed: 'Placed', accepted: 'Accepted', prepared: 'Prepared', ready: 'Ready',
      collected: 'Collected', dispatched: 'Dispatched', delivered: 'Delivered', cancelled: 'Cancelled' }],
    ['transitionAction', transitionAction, { accepted: 'Accept the order', prepared: 'Mark prepared', ready: 'Mark ready',
      collected: 'Mark collected', dispatched: 'Mark dispatched', delivered: 'Mark delivered' }],
    ['methodLabel', methodLabel, { collection: 'Collection', delivery: 'Delivery' }],
    ['catalogueStatusLabel', catalogueStatusLabel, { draft: 'Draft', published: 'Published', withdrawn: 'Withdrawn', removed: 'Removed' }],
    ['offerStateLabel', offerStateLabel, { scheduled: 'Scheduled', active: 'Active', expired: 'Expired', ended: 'Ended' }],
    ['ledgerReasonLabel', ledgerReasonLabel, { opening_balance: 'Opening balance', received: 'Received',
      returned_to_supplier: 'Returned to supplier', damaged: 'Damaged', lost: 'Lost', found: 'Found', correction: 'Correction',
      stock_take: 'Stock take', manual_adjustment: 'Manual adjustment', bulk_update: 'Bulk update',
      variant_conversion: 'Moved to variants', transfer_out: 'Transfer out', transfer_in: 'Transfer in', sale: 'Sale',
      sale_reversal: 'Sale reversed', order_cancelled: 'Order cancelled' }],
    ['actorLabel', actorLabel, { owner: 'Owner', manager: 'Manager', staff: 'Staff', customer: 'Customer', shop: 'The shop',
      system: 'System', migration: 'Data migration' }],
    ['historyEventLabel', historyEventLabel, { placed: 'Placed', note: 'Note', created: 'Created', published: 'Published',
      withdrawn: 'Withdrawn', cancelled: 'Cancelled', updated: 'Updated', removed: 'Removed' }],
    ['basketProblemLabel', basketProblemLabel, {
      unavailable: 'No longer available — remove it to place the order.',
      'insufficient-stock': 'Not enough in stock for this quantity — lower it to place the order.' }],
  ] as const)('%s words the backend’s values, falls back to the backend’s own word, and shows a dash for nothing', (_name, label, known) => {
    for (const [word, text] of Object.entries(known)) expect(label(word)).toBe(text);
    expect(label('something-new-from-the-service')).toBe('something-new-from-the-service');
    expect(label(null)).toBe('—');
    expect(label(undefined)).toBe('—');
    expect(label('')).toBe('—');
  });

  it('no fulfilment label, transition button or history word says “paid”', () => {
    const words = ['placed', 'accepted', 'prepared', 'ready', 'collected', 'dispatched', 'delivered', 'cancelled', 'note'];
    for (const w of words) {
      expect(fulfilmentLabel(w)).not.toMatch(/\bpaid\b/i);
      expect(transitionAction(w)).not.toMatch(/\bpaid\b/i);
      expect(historyEventLabel(w)).not.toMatch(/\bpaid\b/i);
    }
  });
});

describe('offerTerms', () => {
  it('no offer → nothing', () => {
    expect(offerTerms(null, 'KES')).toBe('');
    expect(offerTerms(undefined, 'KES')).toBe('');
  });

  it('a percentage, as returned', () => {
    expect(offerTerms({ kind: 'offer', name: 'December 10%', percent_off: 10, amount_off_cents: null }, 'KES')).toBe('December 10% (10% off)');
  });

  it('an amount, as returned and in the item’s currency', () => {
    expect(offerTerms({ kind: 'offer', name: 'Opening week', percent_off: null, amount_off_cents: 5050 }, 'KES')).toBe('Opening week (KES 50.50 off)');
  });

  it('a flash sale is named as one', () => {
    expect(offerTerms({ kind: 'flash_sale', name: 'ignored', percent_off: 25, amount_off_cents: null }, 'KES')).toBe('Flash sale (25% off)');
  });

  it('terms without a value: only the name', () => {
    expect(offerTerms({ name: 'December 10%' }, 'KES')).toBe('December 10%');
    expect(offerTerms({ kind: 'offer', id: 'offer-1', name: 'December 10%' } as { name: string; kind: string }, 'KES')).toBe('December 10%');
  });
});

describe('parseAttributes / formatAttributes', () => {
  it('“name: value” pairs separated by commas', () => {
    expect(parseAttributes('size: M, colour: Blue')).toEqual({ size: 'M', colour: 'Blue' });
    expect(parseAttributes('  size :  M ,colour:Blue,  ')).toEqual({ size: 'M', colour: 'Blue' });
  });

  it('blank → no attributes', () => {
    expect(parseAttributes('')).toEqual({});
    expect(parseAttributes('   ')).toEqual({});
    expect(parseAttributes(' , ')).toEqual({});
  });

  it('a value may itself contain a colon', () => {
    expect(parseAttributes('slot: 10:30')).toEqual({ slot: '10:30' });
  });

  it.each(['size', ': M', 'size:', 'size: M, colour'])('“%s” is not name: value → null', (text) => {
    expect(parseAttributes(text)).toBeNull();
  });

  it('formatAttributes writes them back the same way', () => {
    expect(formatAttributes({ size: 'M', colour: 'Blue' })).toBe('size: M, colour: Blue');
    expect(parseAttributes(formatAttributes({ size: 'M', colour: 'Blue' }))).toEqual({ size: 'M', colour: 'Blue' });
    expect(formatAttributes({})).toBe('');
    expect(formatAttributes(null)).toBe('');
    expect(formatAttributes(undefined)).toBe('');
  });
});

describe('permits', () => {
  it('only “allowed” counts', () => {
    const mine = opsPermissions('manager', {
      'inventory.stock.read': 'allowed', 'inventory.stock.adjust': 'denied', 'sales.order.cancel': 'approval_required',
    });
    expect(permits(mine, 'inventory.stock.read')).toBe(true);
    expect(permits(mine, 'inventory.stock.adjust')).toBe(false);
    expect(permits(mine, 'sales.order.cancel')).toBe(false);
  });

  it('a key the answer does not carry is false', () => {
    const mine = opsPermissions('owner');
    delete mine.permissions['inventory.stock.read'];
    expect(permits(mine, 'inventory.stock.read')).toBe(false);
    expect(permits(mine, 'a.permission.nobody.defined')).toBe(false);
    expect(permits({ ...mine, permissions: {} }, 'inventory.stock.adjust')).toBe(false);
  });
});

describe('paymentNote', () => {
  it('financial_state “none”: says no payment was taken, and never “paid”', () => {
    const note = paymentNote({ financial_state: 'none' });
    expect(note).toContain('No payment has been taken or recorded for this order on Weespas.');
    expect(note).toContain('says nothing about money');
    expect(note).not.toMatch(/\bpaid\b/i);
  });

  it('another value is quoted verbatim and not turned into a claim', () => {
    const note = paymentNote({ financial_state: 'awaiting-settlement' });
    expect(note).toContain('Financial state reported by the service: “awaiting-settlement”.');
    expect(note).toContain('says nothing about money');
    expect(note).not.toMatch(/\bpaid\b/i);
  });

  it('even when the service’s word is “paid”, the only “paid” is the quoted word', () => {
    const note = paymentNote({ financial_state: 'paid' });
    expect(note).toContain('“paid”');
    expect(note.replace('“paid”', '')).not.toMatch(/\bpaid\b/i);
  });
});

describe('unitKey / unitName', () => {
  it('an item and each of its variants are different units', () => {
    expect(unitKey({ listing_id: 'item-1', variant_id: null })).toBe('item-1|');
    expect(unitKey({ listing_id: 'item-1', variant_id: 'var-1' })).toBe('item-1|var-1');
    expect(unitKey({ listing_id: 'item-1', variant_id: 'var-1' })).not.toBe(unitKey({ listing_id: 'item-1', variant_id: 'var-2' }));
  });

  it('the name carries the variant when there is one', () => {
    expect(unitName({ title: 'T-shirt', variant_name: null })).toBe('T-shirt');
    expect(unitName({ title: 'T-shirt', variant_name: 'M / Blue' })).toBe('T-shirt — M / Blue');
  });
});

// The codes of opsText's own table (docs/commerce/shop-operations.md). The table is not exported; a code
// added there without one here is simply not covered by the first test below.
const CODES = [
  'item-not-found', 'variant-not-found', 'offer-not-found', 'supplier-not-found', 'price-not-found', 'order-not-found',
  'basket-not-found', 'exception-not-found', 'shop-location-duplicate', 'fulfilment-method-required', 'timezone-invalid',
  'hours-overlap', 'exception-interval-required', 'shop-location-unmapped', 'category-unknown', 'item-removed',
  'pricing-mode-with-variants', 'already-published', 'not-published', 'variant-name-taken', 'item-not-variantable',
  'variant-limit', 'variant-archived', 'variant-has-stock', 'offer-value-invalid', 'offer-window-invalid', 'offer-limit',
  'offer-ended', 'idempotency-key-required', 'variant-required', 'reason-invalid', 'reason-sign-mismatch',
  'insufficient-stock', 'no-change', 'listing-has-variants', 'transfer-cross-business', 'transfer-same-shop',
  'supplier-name-taken', 'item-not-basketable', 'own-shop', 'basket-full', 'basket-empty', 'fulfilment-method-not-offered',
  'basket-unavailable', 'basket-not-active', 'state-unknown', 'use-cancel-route', 'order-changed', 'order-closed',
  // contract §12 (added after CONTRACT-READY)
  'supplier-not-applicable', 'offer-scope-invalid', 'basket-mixed-currency', 'time-invalid', 'hours-too-many-intervals',
  'weekday-invalid', 'status-unknown', 'cursor-invalid', 'attributes-invalid',
];

describe('opsRefusalMessage', () => {
  it.each(CODES)('%s has its own sentence, not the generic fallback', (code) => {
    const message = opsRefusalMessage(opsRefusal(409, code));
    expect(message).not.toBe(`The service refused this (409 ${code}).`);
    expect(message).not.toContain('The service refused this (');
    expect(message).not.toContain(code);
    expect(message.length).toBeGreaterThan(15);
    expect(message).not.toMatch(/\bpaid\b/i);
  });

  it('no two codes share a sentence', () => {
    const sentences = CODES.map((code) => opsRefusalMessage(opsRefusal(409, code)));
    expect(new Set(sentences).size).toBe(CODES.length);
  });

  it('the sentences a customer meets', () => {
    expect(opsRefusalMessage(opsRefusal(403, 'own-shop'))).toBe('You own this business, so you cannot order from its shops.');
    expect(opsRefusalMessage(opsRefusal(409, 'insufficient-stock'))).toBe('Not enough stock: the service refused, and nothing was changed.');
    expect(opsRefusalMessage(opsRefusal(409, 'basket-unavailable'))).toBe('Something in the basket is no longer available. Nothing was ordered.');
    expect(opsRefusalMessage(opsRefusal(409, 'fulfilment-method-not-offered'))).toBe('This shop does not offer that way of receiving the order.');
    expect(opsRefusalMessage(opsRefusal(409, 'variant-required'))).toBe('This item has variants: choose the variant.');
    expect(opsRefusalMessage(opsRefusal(404, 'order-not-found'))).toBe('That order does not exist here.');
    expect(opsRefusalMessage(opsRefusal(409, 'order-closed'))).toBe('This order is finished: nothing more can be added to it.');
  });

  it.each([
    ['price-required', 'This item cannot be published yet: it needs a price of at least 1.'],
    ['variant-required', 'This item cannot be published yet: it has variants but none is active.'],
    ['a-reason-added-later', 'This item cannot be published yet: a-reason-added-later.'],
  ])('not-publishable, reason %s', (reason, text) => {
    expect(opsRefusalMessage(opsRefusal(409, 'not-publishable', { reason }))).toBe(text);
  });

  it('not-publishable without a reason', () => {
    expect(opsRefusalMessage(opsRefusal(409, 'not-publishable'))).toBe('This item cannot be published yet.');
  });

  it('invalid-transition names the move and what the service accepts from here', () => {
    expect(opsRefusalMessage(opsRefusal(409, 'invalid-transition', { from: 'placed', to: 'ready', allowed: ['accepted', 'cancelled'] })))
      .toBe('The service refused that move (Placed → Ready). From here it accepts: Accepted, Cancelled.');
  });

  it('invalid-transition with nothing allowed, and without the move', () => {
    expect(opsRefusalMessage(opsRefusal(409, 'invalid-transition', { from: 'delivered', to: 'cancelled', allowed: [] })))
      .toBe('The service refused that move (Delivered → Cancelled). Nothing more can be done with this order.');
    expect(opsRefusalMessage(opsRefusal(409, 'invalid-transition')))
      .toBe('The service refused that move. Nothing more can be done with this order.');
  });

  it('validation names the fields the service named', () => {
    const err = new ShopOpsError(422, 'validation', null, null, {}, [
      { field: 'body.quantity', message: 'Input should be less than or equal to 999' },
      { field: 'body.reason', message: 'String should have at least 3 characters' },
    ]);
    expect(opsRefusalMessage(err)).toBe(
      'The service did not accept what was sent: quantity — Input should be less than or equal to 999; '
      + 'reason — String should have at least 3 characters.',
    );
  });

  it('validation without field errors falls through to the shared sentence', () => {
    expect(opsRefusalMessage(opsRefusal(422, 'validation'))).toBe('The service did not accept what was sent. Check the fields and try again.');
  });

  it('a legacy string detail is shown verbatim with its status', () => {
    const err = new ShopOpsError(403, 'unknown', null, null, {}, [], 'Missing scope: create:trades');
    expect(opsRefusalMessage(err)).toBe('The service refused this (403): Missing scope: create:trades');
  });

  it('permission-denied because the role covers one shop only (suppliers)', () => {
    const err = opsRefusal(403, 'permission-denied', { reason: 'business-wide-membership-required' }, 'inventory.supplier.read');
    expect(opsRefusalMessage(err)).toBe('Suppliers belong to the whole business. Your role covers one shop only, so the service refuses this.');
  });

  it('plain permission-denied and not-found fall through to the staff-and-roles wording', () => {
    expect(opsRefusalMessage(opsRefusal(403, 'permission-denied', {}, 'inventory.stock.adjust')))
      .toBe('Your role does not allow this (permission: inventory.stock.adjust).');
    expect(opsRefusalMessage(opsRefusal(403, 'permission-denied'))).toBe('Your role does not allow this.');
    expect(opsRefusalMessage(opsRefusal(403, 'permission-denied', { reason: 'some-other-reason' }))).toBe('Your role does not allow this.');
    expect(opsRefusalMessage(opsRefusal(404, 'not-found'))).toBe(NOT_FOUND_SENTENCE);
    expect(opsRefusalMessage(opsRefusal(503, 'unavailable'))).toBe('The service cannot confirm your session right now. Try again in a moment.');
  });

  it('an error that is no answer from the service: the connection sentence', () => {
    expect(opsRefusalMessage(new Error('Failed to fetch'))).toBe('Couldn’t reach the service. Check your connection and try again.');
    expect(opsRefusalMessage(new TypeError('NetworkError'))).toBe('Couldn’t reach the service. Check your connection and try again.');
    expect(opsRefusalMessage(undefined)).toBe('Couldn’t reach the service. Check your connection and try again.');
  });

  it('an expired downstream session: renew, not “connection”', () => {
    expect(opsRefusalMessage(new DownstreamAuthError('commerce'))).toBe('Your seller session needs to be renewed. Reload the page and try again.');
  });

  it('a governance refusal that is not a shop-operations one keeps its wording', () => {
    expect(opsRefusalMessage(new GovernanceApiError(404, 'not-found'))).toBe(NOT_FOUND_SENTENCE);
  });

  it('an unknown code is reported with its status and code, not guessed', () => {
    expect(opsRefusalMessage(opsRefusal(418, 'teapot-mode'))).toBe('The service refused this (418 teapot-mode).');
    expect(opsRefusalMessage(new ShopOpsError(500, 'unknown'))).toBe('The service refused this (500 unknown).');
  });
});
