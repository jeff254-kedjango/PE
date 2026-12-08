// OrderView: one shop order as returned. The member view names the buyer and the acting member; the customer
// view has neither. A fulfilment state is never worded as a payment.
import { describe, it, expect } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import { MANAGER } from '../../../test-utils/governanceHarness';
import { CUSTOMER, ORDER, shopOrder } from '../../../test-utils/shopOpsHarness';
import OrderView from './OrderView';

const PLACED_EVENT = { seq: 0, event: 'placed', from_status: null, to_status: 'placed', actor_role: 'customer',
  actor_user_uuid: CUSTOMER, note: null, at: '2026-12-07T09:00:00Z' };
const SHOP_EVENT = { seq: 1, event: 'accepted', from_status: 'placed', to_status: 'accepted', actor_role: 'shop',
  actor_user_uuid: null, note: 'see you at 5', at: '2026-12-07T09:10:00Z' };
const MEMBER_EVENT = { ...SHOP_EVENT, actor_role: 'manager', actor_user_uuid: MANAGER };

describe('OrderView', () => {
  it('shows the shop, the method, the order id and the fulfilment state as returned', () => {
    render(<OrderView order={shopOrder({}, 'customer')} />);
    const view = screen.getByTestId('order-view');
    expect(view).toHaveAttribute('data-order-id', ORDER);
    expect(view).toHaveTextContent('Mama Mboga Kiambu');
    expect(view).toHaveTextContent('Collection');
    expect(view).toHaveTextContent(`order ${ORDER}`);
    const status = screen.getByTestId('order-status');
    expect(status).toHaveAttribute('data-status', 'placed');
    expect(status).toHaveTextContent('Fulfilment: Placed');
  });

  it('member view: the buyer’s name, and person ids with “(you)” on the viewer’s own', () => {
    render(<OrderView order={shopOrder({ history: [PLACED_EVENT, MEMBER_EVENT] })} me={MANAGER} />);
    expect(screen.getByTestId('order-buyer')).toHaveTextContent('for Amina');
    const [placed, accepted] = screen.getAllByTestId('order-event');
    expect(placed).toHaveTextContent('Customer');
    expect(placed).toHaveTextContent(CUSTOMER);
    expect(placed).not.toHaveTextContent('(you)');
    expect(accepted).toHaveTextContent('Manager');
    expect(accepted).toHaveTextContent(MANAGER);
    expect(accepted).toHaveTextContent('(you)');
    expect(accepted).toHaveTextContent('see you at 5');
  });

  it('member view without a buyer name: “a customer”', () => {
    render(<OrderView order={shopOrder({ buyer_name: null })} />);
    expect(screen.getByTestId('order-buyer')).toHaveTextContent('for a customer');
  });

  it('member view: a cancellation names the role and the person', () => {
    render(<OrderView me={MANAGER} order={shopOrder({ fulfilment_status: 'cancelled', allowed_transitions: [],
      cancellation: { reason: 'out of sukuma today', by_role: 'manager', by_user_uuid: MANAGER, at: '2026-12-07T09:20:00Z' } })} />);
    const cancellation = screen.getByTestId('order-cancellation');
    expect(cancellation).toHaveTextContent('Cancelled by Manager');
    expect(cancellation).toHaveTextContent(MANAGER);
    expect(cancellation).toHaveTextContent('(you)');
    expect(screen.getByTestId('order-cancel-reason')).toHaveTextContent('out of sukuma today');
  });

  it('customer view: no buyer, the shop’s people are “The shop” with no person id, and never “(you)”', () => {
    render(<OrderView order={shopOrder({ history: [
      { ...PLACED_EVENT, actor_user_uuid: null }, SHOP_EVENT,
    ] }, 'customer')} me={CUSTOMER} />);
    expect(screen.queryByTestId('order-buyer')).not.toBeInTheDocument();
    const [placed, accepted] = screen.getAllByTestId('order-event');
    expect(placed).toHaveTextContent('Customer');
    expect(accepted).toHaveTextContent('The shop');
    expect(accepted).toHaveAttribute('data-to', 'accepted');
    expect(accepted.querySelector('code')).toBeNull();
    expect(screen.getByTestId('order-view').querySelector('code')).toBeNull();
    expect(screen.getByTestId('order-view')).not.toHaveTextContent('(you)');
  });

  it('customer view: a cancellation by the shop says “The shop” and names nobody', () => {
    render(<OrderView order={shopOrder({ fulfilment_status: 'cancelled', allowed_transitions: [],
      cancellation: { reason: 'closed for a funeral', by_role: 'shop', by_user_uuid: null, at: '2026-12-07T09:20:00Z' } }, 'customer')} />);
    const cancellation = screen.getByTestId('order-cancellation');
    expect(cancellation).toHaveTextContent('Cancelled by The shop');
    expect(cancellation).toHaveTextContent('Reason: closed for a funeral');
    expect(cancellation.querySelector('code')).toBeNull();
  });

  it('no cancellation → no cancellation paragraph', () => {
    render(<OrderView order={shopOrder({}, 'customer')} />);
    expect(screen.queryByTestId('order-cancellation')).not.toBeInTheDocument();
  });

  it('financial_state “none”: the no-payment note', () => {
    render(<OrderView order={shopOrder({}, 'customer')} />);
    const note = screen.getByTestId('order-payment-note');
    expect(note).toHaveAttribute('data-financial-state', 'none');
    expect(note).toHaveTextContent('No payment has been taken or recorded for this order on Weespas.');
  });

  it('another financial_state is quoted verbatim, not translated into a claim', () => {
    render(<OrderView order={shopOrder({ financial_state: 'awaiting-settlement', fulfilment_status: 'delivered', allowed_transitions: [] }, 'customer')} />);
    const note = screen.getByTestId('order-payment-note');
    expect(note).toHaveAttribute('data-financial-state', 'awaiting-settlement');
    expect(note).toHaveTextContent('Financial state reported by the service: “awaiting-settlement”.');
    expect(note).toHaveTextContent('says nothing about money');
    expect(screen.getByTestId('order-view').textContent).not.toMatch(/\bpaid\b/i);
  });

  it.each(['delivered', 'collected'])('a %s order is not worded as paid', (state) => {
    render(<OrderView order={shopOrder({ fulfilment_status: state, allowed_transitions: [], history: [
      PLACED_EVENT,
      { ...MEMBER_EVENT, seq: 1, event: state, from_status: 'ready', to_status: state },
    ] })} />);
    expect(screen.getByTestId('order-status')).toHaveAttribute('data-status', state);
    expect(screen.getByTestId('order-payment-note')).toHaveAttribute('data-financial-state', 'none');
    expect(screen.getByTestId('order-view').textContent).not.toMatch(/\bpaid\b/i);
    expect(screen.getByTestId('order-view').textContent).not.toMatch(/\b(settled|receipt)\b/i);
  });

  it('a line with an offer: the price fixed at checkout, the list price struck, the offer by name', () => {
    render(<OrderView order={shopOrder({}, 'customer')} />);
    const line = screen.getByTestId('order-line');
    expect(line).toHaveTextContent('T-shirt — M / Blue');
    expect(line).toHaveTextContent('December 10%: KES 120 off each');
    const cells = within(line).getAllByRole('cell');
    expect(cells[0]).toHaveTextContent('2');
    expect(cells[1]).toHaveTextContent('KES 1,080');
    expect(cells[1].querySelector('s')).toHaveTextContent('KES 1,200');
    expect(cells[2]).toHaveTextContent('KES 2,160');
  });

  it('a line without an offer: one price, nothing struck', () => {
    render(<OrderView order={shopOrder({ lines: [{ line_id: 'ol-2', listing_id: 'item-2', variant_id: null, title: 'Sukuma',
      variant_name: null, quantity: 3, list_price_cents: 5000, unit_price_cents: 5000, offer: null, discount_cents: 0,
      line_total_cents: 15000 }] }, 'customer')} />);
    const line = screen.getByTestId('order-line');
    expect(within(line).getByRole('rowheader')).toHaveTextContent(/^Sukuma$/);
    expect(line.querySelector('s')).toBeNull();
    expect(line).not.toHaveTextContent('off each');
    expect(line).toHaveTextContent('KES 150');
  });

  it('the totals are the order’s own figures, not a sum of the lines', () => {
    render(<OrderView order={shopOrder({ subtotal_cents: 999900, discount_cents: 12345, total_cents: 777750 }, 'customer')} />);
    const totals = screen.getByTestId('order-totals');
    expect(totals).toHaveTextContent('SubtotalKES 9,999');
    expect(totals).toHaveTextContent('Offers−KES 123.45');
    expect(screen.getByTestId('order-total')).toHaveTextContent(/^KES 7,777\.50$/);
    expect(totals).toHaveTextContent('Customer’s noteafter 5 pm');
  });

  it('no discount → a dash; no customer note → no note row', () => {
    render(<OrderView order={shopOrder({ discount_cents: 0, customer_note: null }, 'customer')} />);
    const totals = screen.getByTestId('order-totals');
    expect(totals).toHaveTextContent('Offers—');
    expect(totals).not.toHaveTextContent('Customer’s note');
  });

  it('history: a state change shows the new state, a note shows “Note”, an unknown event the backend’s word', () => {
    render(<OrderView order={shopOrder({ history: [
      { ...PLACED_EVENT, actor_user_uuid: null },
      SHOP_EVENT,
      { seq: 2, event: 'note', from_status: 'accepted', to_status: 'accepted', actor_role: 'customer', actor_user_uuid: null,
        note: 'ring the bell', at: '2026-12-07T09:15:00Z' },
      { seq: 3, event: 'reviewed-by-robot', from_status: null, to_status: null, actor_role: 'system', actor_user_uuid: null,
        note: null, at: '2026-12-07T09:16:00Z' },
    ] }, 'customer')} />);
    const rows = screen.getAllByTestId('order-event');
    expect(rows.map((r) => within(r).getAllByRole('cell')[1].textContent)).toEqual(['Placed', 'Accepted', 'Note', 'reviewed-by-robot']);
    expect(rows.map((r) => r.getAttribute('data-event'))).toEqual(['placed', 'accepted', 'note', 'reviewed-by-robot']);
    expect(rows[2]).toHaveTextContent('ring the bell');
    expect(rows[3]).toHaveTextContent('System');
    expect(within(rows[3]).getAllByRole('cell')[3]).toHaveTextContent('—');
  });

  it('a list row (lines null, history null) renders without the tables', () => {
    render(<OrderView order={shopOrder({ lines: null, history: null }, 'customer')} />);
    expect(screen.queryByTestId('order-lines')).not.toBeInTheDocument();
    expect(screen.queryByTestId('order-history')).not.toBeInTheDocument();
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
    expect(screen.getByTestId('order-status')).toHaveTextContent('Placed');
    expect(screen.getByTestId('order-total')).toHaveTextContent('KES 2,160');
  });
});
