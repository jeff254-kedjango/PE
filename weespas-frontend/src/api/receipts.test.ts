// api/receipts.ts against a fake fetch: SELF routes only, the commerce bearer, a 404 is "no receipt" (null) and any
// other refusal is an error that keeps the backend's answer; a commission is shown only when explicitly assessed.
import { describe, it, expect, afterEach, vi } from 'vitest';
import { mockApi } from '../test-utils/authHarness';
import { ShopOpsError } from './shopOperations';
import { TAX_NOTICE, assessedCommission, getMyOrderReceipt, getMyReceipt, listMyReceipts } from './receipts';

const SESSION = { token: 'commerce-token', commerce_url: 'http://commerce.test/' };
const RECEIPT = { id: 'r-1', shop_order_id: 'o 1', tax_notice: 'NOT A TAX INVOICE', tax_invoice: false };

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('api/receipts', () => {
  it('the label is exactly “NOT A TAX INVOICE”', () => {
    expect(TAX_NOTICE).toBe('NOT A TAX INVOICE');
  });

  it('getMyOrderReceipt: GET /me/shop-orders/{id}/receipt with the commerce bearer, no cookie', async () => {
    const api = mockApi({ 'GET /me/shop-orders/o%201/receipt': () => ({ body: RECEIPT }) });
    await expect(getMyOrderReceipt(SESSION, 'o 1')).resolves.toEqual(RECEIPT);
    const [url, init] = api.fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe('http://commerce.test/api/v1/me/shop-orders/o%201/receipt');
    expect(init.credentials).toBe('omit');
    expect(init.headers).toEqual({ Authorization: 'Bearer commerce-token' });
    expect(api.calls).toHaveLength(1);
  });

  it('getMyOrderReceipt: the uniform 404 is “no receipt” (null), not an error', async () => {
    mockApi({ 'GET /me/shop-orders/o/receipt': () => ({ status: 404, body: { detail: { code: 'receipt-not-found' } } }) });
    await expect(getMyOrderReceipt(SESSION, 'o')).resolves.toBeNull();
  });

  it.each([403, 500, 503])('getMyOrderReceipt: a %i is an error carrying the status', async (status) => {
    mockApi({ 'GET /me/shop-orders/o/receipt': () => ({ status, body: { detail: { code: 'x' } } }) });
    const err = await getMyOrderReceipt(SESSION, 'o').catch((e) => e);
    expect(err).toBeInstanceOf(ShopOpsError);
    expect((err as ShopOpsError).status).toBe(status);
  });

  it('getMyReceipt and listMyReceipts: self routes only', async () => {
    const api = mockApi({
      'GET /me/shop-receipts/r%2F1': () => ({ body: RECEIPT }),
      'GET /me/shop-receipts?limit=5&cursor=c1': () => ({ body: { items: [RECEIPT], next_cursor: null } }),
    });
    await getMyReceipt(SESSION, 'r/1');
    await expect(listMyReceipts(SESSION, { limit: 5, cursor: 'c1' })).resolves.toEqual({ items: [RECEIPT], next_cursor: null });
    expect(api.calls.map((c) => `${c.method} ${c.path}`)).toEqual([
      'GET /me/shop-receipts/r%2F1', 'GET /me/shop-receipts?limit=5&cursor=c1']);
    expect(api.calls.every((c) => c.path.startsWith('/me/'))).toBe(true);
  });

  it('assessedCommission: only an explicitly assessed commission with an amount', () => {
    expect(assessedCommission({})).toBeNull();
    expect(assessedCommission({ commission_cents: 300 })).toBeNull();
    expect(assessedCommission({ commission_status: 'not_assessed', commission_cents: 0 })).toBeNull();
    expect(assessedCommission({ commission_status: 'not_assessed', commission_cents: 300 })).toBeNull();
    expect(assessedCommission({ commission_status: 'ASSESSED', commission_cents: 300 })).toBeNull();
    expect(assessedCommission({ commission_status: 'assessed', commission_cents: null })).toBeNull();
    expect(assessedCommission({ commission_status: 'assessed', commission_cents: 300 })).toBe(300);
  });
});
