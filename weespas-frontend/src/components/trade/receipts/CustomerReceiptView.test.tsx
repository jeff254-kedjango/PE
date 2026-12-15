// The customer's receipt as shown: NOT A TAX INVOICE first and last, verbatim; the lines and totals as returned; no
// commission unless the payload says it is ASSESSED; nothing of the shop's side or the notice delivery, even if a
// payload carried it.
import { describe, it, expect } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import type { CustomerReceipt } from '../../../api/receipts';
import CustomerReceiptView from './CustomerReceiptView';

function customerReceipt(over: Partial<CustomerReceipt> = {}): CustomerReceipt {
  return {
    id: 'rcpt-1', shop_order_id: 'order-1', shop_id: 'shop-1', shop_name: 'Mama Mboga Kiambu', currency: 'KES',
    lines: [
      { title: 'T-shirt', variant_name: 'M / Blue', quantity: 2, list_price_cents: 120000, unit_price_cents: 108000, line_total_cents: 216000 },
      { title: 'Socks', variant_name: null, quantity: 1, list_price_cents: 25000, unit_price_cents: 25000, line_total_cents: 25000 },
    ],
    line_count: 2, subtotal_cents: 265000, discount_cents: 24000, total_paid_cents: 241000, payment_method: 'cash',
    issued_at: '2026-12-15T09:30:00Z', chain_tip_hash: 'c'.repeat(64), receipt_hash: 'a'.repeat(64),
    financial_state: 'settled', returned_cents: 0, document_type: 'customer_receipt', tax_invoice: false,
    tax_notice: 'NOT A TAX INVOICE', statutory_invoice: null, ...over,
  };
}

const show = (r: CustomerReceipt) => render(<MemoryRouter><CustomerReceiptView receipt={r} /></MemoryRouter>);
const text = () => screen.getByTestId('customer-receipt').textContent ?? '';

describe('CustomerReceiptView', () => {
  it('states NOT A TAX INVOICE first and last, exactly, and never claims to be a tax invoice', () => {
    show(customerReceipt());
    const receipt = screen.getByTestId('customer-receipt');
    expect(screen.getByTestId('receipt-tax-notice-top').textContent).toBe('NOT A TAX INVOICE');
    expect(screen.getByTestId('receipt-tax-notice-bottom').textContent).toBe('NOT A TAX INVOICE');
    expect(receipt.firstElementChild).toBe(screen.getByTestId('receipt-tax-notice-top'));
    expect(receipt.lastElementChild).toBe(screen.getByTestId('receipt-tax-notice-bottom'));
    expect(screen.getByTestId('receipt-not-invoice-note')).toHaveTextContent('This customer receipt is not a tax invoice.');
    expect(text().replace(/NOT A TAX INVOICE|not a tax invoice/g, '')).not.toMatch(/tax invoice/i);
  });

  it('the label is the constant even if a payload said something else', () => {
    show(customerReceipt({ tax_notice: 'TAX INVOICE', tax_invoice: true } as Partial<CustomerReceipt>));
    expect(screen.getByTestId('receipt-tax-notice-top').textContent).toBe('NOT A TAX INVOICE');
    expect(text().replace(/NOT A TAX INVOICE/g, '')).not.toMatch(/TAX INVOICE/);
  });

  it('shows the shop, the lines and the totals as returned', () => {
    show(customerReceipt());
    expect(screen.getByRole('heading', { name: 'Receipt from Mama Mboga Kiambu' })).toBeInTheDocument();
    const rows = within(screen.getByTestId('receipt-lines')).getAllByTestId('receipt-line');
    expect(rows.map((r) => r.textContent)).toEqual([
      'T-shirt — M / Blue2KES 1,080KES 2,160', 'Socks1KES 250KES 250']);
    expect(screen.getByTestId('receipt-subtotal')).toHaveTextContent('KES 2,650');
    expect(screen.getByTestId('receipt-discount')).toHaveTextContent('KES 240');
    expect(screen.getByTestId('receipt-total')).toHaveTextContent('KES 2,410');
    expect(screen.getByText('Total paid (Cash)')).toBeInTheDocument();
    expect(screen.getByTestId('receipt-financial-state')).toHaveTextContent('“settled”');
    expect(screen.getByTestId('receipt-hash')).toHaveTextContent('a'.repeat(64));
    expect(screen.queryByTestId('receipt-returned')).not.toBeInTheDocument();
    expect(screen.queryByTestId('receipt-statutory')).not.toBeInTheDocument();
  });

  it('a refund since: what was returned and the state now, beside the unchanged receipt', () => {
    show(customerReceipt({ returned_cents: 25000, financial_state: 'partially_refunded' }));
    expect(screen.getByTestId('receipt-returned')).toHaveTextContent('KES 250');
    expect(screen.getByTestId('receipt-financial-state')).toHaveTextContent('“partially_refunded”');
    expect(screen.getByTestId('receipt-total')).toHaveTextContent('KES 2,410');
  });

  it('a linked statutory invoice reference is shown as linked — the label stays', () => {
    show(customerReceipt({ statutory_invoice: { scheme: 'synthetic-scheme', reference: 'REF-1', recorded_at: '2026-12-15T10:00:00Z' } }));
    expect(screen.getByTestId('receipt-statutory')).toHaveTextContent('Statutory invoice reference (synthetic-scheme): REF-1');
    expect(screen.getByTestId('receipt-tax-notice-top').textContent).toBe('NOT A TAX INVOICE');
  });

  it.each([
    ['no status (the customer payload today)', {}],
    ['not_assessed', { commission_status: 'not_assessed', commission_cents: 0 }],
    ['not_assessed with a number', { commission_status: 'not_assessed', commission_cents: 7230 }],
    ['a number without a status', { commission_cents: 7230 }],
  ])('no commission is claimed: %s', (_name, over) => {
    show(customerReceipt(over as Partial<CustomerReceipt>));
    expect(screen.queryByTestId('receipt-commission')).not.toBeInTheDocument();
    expect(text()).not.toMatch(/commission/i);
    expect(text()).not.toContain('72.30');
  });

  it('an explicitly ASSESSED commission is shown as assessed', () => {
    show(customerReceipt({ commission_status: 'assessed', commission_cents: 7230 }));
    expect(screen.getByTestId('receipt-commission')).toHaveTextContent('KES 72.30');
    expect(screen.getByText('Commission (assessed)')).toBeInTheDocument();
  });

  it('nothing of the shop’s side or the notice delivery is shown, even if a payload carried it', () => {
    const leaky = { ...customerReceipt(), buyer_uuid: 'user-customer-secret', issued_by: 'user-cashier-secret',
      net_to_shop_cents: 9999900, rail_ref: 'rail-secret', delivery: { state: 'delivered', attempts: 3 } };
    show(leaky as CustomerReceipt);
    for (const s of ['user-customer-secret', 'user-cashier-secret', '99,999', 'rail-secret', 'delivered', 'attempt']) {
      expect(text()).not.toContain(s);
    }
  });
});
