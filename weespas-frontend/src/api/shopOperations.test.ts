// api/shopOperations.ts against a fake fetch: the method, path, query, body and headers of each of the 52
// WP-C9 routes (docs/commerce/shop-operations.md §3), the Idempotency-Key of the three routes that need
// one, and how each refusal shape becomes a ShopOpsError that keeps everything the backend said.
import { describe, it, expect, afterEach, vi } from 'vitest';
import { mockApi } from '../test-utils/authHarness';
import { DownstreamAuthError } from './config';
import { GovernanceApiError, isAuthorityRefusal } from './governance';
import * as ops from './shopOperations';
import { ShopOpsError, opsRequest, problemLines } from './shopOperations';

const SESSION = { token: 'commerce-token', commerce_url: 'http://commerce.test/' };
const ok = () => ({ body: { ok: true } });

afterEach(() => {
  vi.unstubAllGlobals();
});

/** Run one client call against a handler for exactly `key`; returns the recorded request. */
async function one(key: string, call: () => Promise<unknown>, reply: () => { status?: number; body?: unknown } = ok) {
  const api = mockApi({ [key]: reply });
  const result = await call();
  expect(api.calls).toHaveLength(1);
  return { call: api.calls[0], result };
}

async function refusedWith(status: number, body: unknown): Promise<ShopOpsError> {
  mockApi({ 'GET /x': () => ({ status, body }) });
  const err = await opsRequest(SESSION, '/x').catch((e) => e);
  expect(err).toBeInstanceOf(ShopOpsError);
  return err as ShopOpsError;
}

describe('transport', () => {
  it('sends the commerce bearer, no cookie, to the commerce origin under /api/v1', async () => {
    const api = mockApi({ 'GET /shops/s%201/branch': ok });
    await ops.getBranch(SESSION, 's 1');
    const [url, init] = api.fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe('http://commerce.test/api/v1/shops/s%201/branch');
    expect(init.credentials).toBe('omit');
    expect(init.headers).toEqual({ Authorization: 'Bearer commerce-token' });
    expect(init.body).toBeUndefined();
  });

  it('a 204 resolves to undefined', async () => {
    const { result } = await one('DELETE /shops/s/basket', () => ops.abandonBasket(SESSION, 's'), () => ({ status: 204 }));
    expect(result).toBeUndefined();
  });

  it('a commerce 401 is a refused commerce token (DownstreamAuthError), not a shop-operations refusal', async () => {
    mockApi({ 'GET /shops/s/branch': () => ({ status: 401, body: { detail: 'Token has been revoked' } }) });
    await expect(ops.getBranch(SESSION, 's')).rejects.toBeInstanceOf(DownstreamAuthError);
  });

  it('newIdempotencyKey: a fresh 1–128 character key each time', () => {
    const a = ops.newIdempotencyKey();
    const b = ops.newIdempotencyKey();
    expect(a).not.toBe(b);
    expect(a.length).toBeGreaterThan(0);
    expect(a.length).toBeLessThanOrEqual(128);
  });
});

describe('refusals keep what the backend said', () => {
  it('403 permission-denied: the permission, and it is an authority refusal', async () => {
    const err = await refusedWith(403, { detail: { code: 'permission-denied', permission: 'inventory.stock.adjust' } });
    expect([err.status, err.code, err.permission]).toEqual([403, 'permission-denied', 'inventory.stock.adjust']);
    expect(err).toBeInstanceOf(GovernanceApiError);
    expect(isAuthorityRefusal(err)).toBe(true);
  });

  it('403 permission-denied with a reason (suppliers need a business-wide membership)', async () => {
    const err = await refusedWith(403, { detail: { code: 'permission-denied', reason: 'business-wide-membership-required' } });
    expect(err.reason).toBe('business-wide-membership-required');
  });

  it('the uniform 404 is an authority refusal; a 404 of a thing inside the shop is not', async () => {
    expect(isAuthorityRefusal(await refusedWith(404, { detail: { code: 'not-found' } }))).toBe(true);
    const item = await refusedWith(404, { detail: { code: 'item-not-found' } });
    expect([item.status, item.code]).toEqual([404, 'item-not-found']);
    expect(isAuthorityRefusal(item)).toBe(false);
  });

  it('403 approval-required keeps the approval id', async () => {
    const err = await refusedWith(403, { detail: { code: 'approval-required', permission: 'p', approval_id: 'ap-1' } });
    expect([err.code, err.approvalId]).toEqual(['approval-required', 'ap-1']);
  });

  it('409 insufficient-stock at checkout: the blocking lines', async () => {
    const lines = [{ line_id: 'l1', listing_id: 'i1', variant_id: 'v1', problem: 'insufficient-stock' }];
    const err = await refusedWith(409, { detail: { code: 'insufficient-stock', lines } });
    expect([err.status, err.code]).toEqual([409, 'insufficient-stock']);
    expect(problemLines(err)).toEqual(lines);
    expect(problemLines(new Error('x'))).toEqual([]);
  });

  it('409 invalid-transition: from, to and what the server would accept', async () => {
    const err = await refusedWith(409, { detail: { code: 'invalid-transition', from: 'placed', to: 'ready', allowed: ['accepted'] } });
    expect(err.extra).toEqual({ from: 'placed', to: 'ready', allowed: ['accepted'] });
  });

  it('409 not-publishable: the reason', async () => {
    expect((await refusedWith(409, { detail: { code: 'not-publishable', reason: 'variant-required' } })).reason).toBe('variant-required');
  });

  it('422 with a code (e.g. idempotency-key-required) keeps the code', async () => {
    expect((await refusedWith(422, { detail: { code: 'idempotency-key-required' } })).code).toBe('idempotency-key-required');
  });

  it('422 FastAPI validation: code "validation" and the fields it named', async () => {
    const err = await refusedWith(422, { detail: [{ loc: ['body', 'price_cents'], msg: 'Input should be greater than or equal to 1' }] });
    expect(err.code).toBe('validation');
    expect(err.fieldErrors).toEqual([{ field: 'body.price_cents', message: 'Input should be greater than or equal to 1' }]);
  });

  it('a legacy string detail (the token-scope 403) is kept verbatim, code "unknown"', async () => {
    const err = await refusedWith(403, { detail: 'Missing scope: create:trades' });
    expect([err.status, err.code, err.text]).toEqual([403, 'unknown', 'Missing scope: create:trades']);
    expect(isAuthorityRefusal(err)).toBe(false);
  });

  it('503 without a code is "unavailable"; a body that is not JSON is "unknown"', async () => {
    expect((await refusedWith(503, { detail: 'down' })).code).toBe('unavailable');
    vi.stubGlobal('fetch', vi.fn(async () => new Response('<html>', { status: 500 })));
    const err = await opsRequest(SESSION, '/x').catch((e) => e);
    expect([err.status, err.code]).toEqual([500, 'unknown']);
  });
});

describe('Idempotency-Key routes (§1): the key is sent, and a replay (200) is told from a first result (201)', () => {
  const cases: [string, string, (key: string) => Promise<ops.Idempotent<unknown>>, unknown][] = [
    ['adjustment', 'POST /shops/s1/inventory/adjustments',
      (k) => ops.adjustInventory(SESSION, 's1', { listing_id: 'i1', delta: -2, reason: 'damaged' }, k),
      { listing_id: 'i1', delta: -2, reason: 'damaged' }],
    ['transfer', 'POST /shops/s1/inventory/transfers',
      (k) => ops.createTransfer(SESSION, 's1', { from: { listing_id: 'i1', variant_id: null }, to: { shop_id: 's2', listing_id: 'i2', variant_id: null }, quantity: 5 }, k),
      { from: { listing_id: 'i1', variant_id: null }, to: { shop_id: 's2', listing_id: 'i2', variant_id: null }, quantity: 5 }],
    ['checkout', 'POST /shops/s1/basket/checkout',
      (k) => ops.checkoutBasket(SESSION, 's1', { fulfilment_method: 'collection' }, k),
      { fulfilment_method: 'collection' }],
  ];
  it.each(cases)('%s', async (_name, route, run, body) => {
    const first = await one(route, () => run('key-1'), () => ({ status: 201, body: { id: 'r1' } }));
    expect(first.call.headers[ops.IDEMPOTENCY_HEADER]).toBe('key-1');
    expect(first.call.body).toEqual(body);
    expect(first.result).toEqual({ result: { id: 'r1' }, replayed: false });
    const again = await one(route, () => run('key-1'), () => ({ status: 200, body: { id: 'r1' } }));
    expect(again.call.headers[ops.IDEMPOTENCY_HEADER]).toBe('key-1');
    expect(again.result).toEqual({ result: { id: 'r1' }, replayed: true });
  });

  it('no other route sends the header', async () => {
    const { call } = await one('PUT /shops/s1/basket/items', () => ops.setBasketItem(SESSION, 's1', { listing_id: 'i', variant_id: null, quantity: 1 }));
    expect(call.headers[ops.IDEMPOTENCY_HEADER]).toBeUndefined();
  });
});

describe('the routes of §3', () => {
  type Row = [string, () => Promise<unknown>, unknown?];
  const rows: Row[] = [
    // §4
    ['GET /shops/s1/branch', () => ops.getBranch(SESSION, 's1')],
    ['PATCH /shops/s1/branch/profile', () => ops.updateBranchProfile(SESSION, 's1', { name: 'N', contact: null }), { name: 'N', contact: null }],
    ['PATCH /shops/s1/branch/location', () => ops.updateBranchLocation(SESSION, 's1', { floor: '1', unit: '' }), { floor: '1', unit: '' }],
    ['PATCH /shops/s1/settings', () => ops.updateShopSettings(SESSION, 's1', { delivery_offered: true, preparation_minutes: null }), { delivery_offered: true, preparation_minutes: null }],
    ['PUT /shops/s1/hours', () => ops.replaceWeeklyHours(SESSION, 's1', [{ weekday: 0, opens: '08:00', closes: '18:00' }]), { weekly: [{ weekday: 0, opens: '08:00', closes: '18:00' }] }],
    ['PUT /shops/s1/hours/exceptions/2026-12-25', () => ops.putHoursException(SESSION, 's1', '2026-12-25', { closed: true, note: 'Christmas' }), { closed: true, note: 'Christmas' }],
    ['GET /shops/s1/hours', () => ops.getPublicHours(SESSION, 's1')],
    ['GET /shops/s1/hours?at=2026-12-07T19%3A00%3A00Z', () => ops.getPublicHours(SESSION, 's1', '2026-12-07T19:00:00Z')],
    // §5
    ['GET /catalogue/categories', () => ops.getCatalogueCategories(SESSION)],
    ['GET /shops/s1/catalogue', () => ops.listCatalogue(SESSION, 's1')],
    ['GET /shops/s1/catalogue?status=draft&limit=50&cursor=c1', () => ops.listCatalogue(SESSION, 's1', { status: 'draft', limit: 50, cursor: 'c1' })],
    ['POST /shops/s1/catalogue/items', () => ops.createCatalogueItem(SESSION, 's1', { title: 'T', price_cents: 100 }), { title: 'T', price_cents: 100 }],
    ['GET /shops/s1/catalogue/items/i1', () => ops.getCatalogueItem(SESSION, 's1', 'i1')],
    ['PATCH /shops/s1/catalogue/items/i1', () => ops.updateCatalogueItem(SESSION, 's1', 'i1', { price_cents: 200 }), { price_cents: 200 }],
    ['POST /shops/s1/catalogue/items/i1/publish', () => ops.publishCatalogueItem(SESSION, 's1', 'i1'), {}],
    ['POST /shops/s1/catalogue/items/i1/withdraw', () => ops.withdrawCatalogueItem(SESSION, 's1', 'i1', 'season over'), { reason: 'season over' }],
    ['POST /shops/s1/catalogue/items/i1/variants', () => ops.addVariant(SESSION, 's1', 'i1', { name: 'M', price_cents: 100, stock_qty: 4 }), { name: 'M', price_cents: 100, stock_qty: 4 }],
    ['PATCH /shops/s1/catalogue/items/i1/variants/v1', () => ops.updateVariant(SESSION, 's1', 'i1', 'v1', { price_cents: 90 }), { price_cents: 90 }],
    ['DELETE /shops/s1/catalogue/items/i1/variants/v1', () => ops.archiveVariant(SESSION, 's1', 'i1', 'v1')],
    ['GET /shops/s1/items', () => ops.listPublicItems(SESSION, 's1')],
    ['GET /shops/s1/items?category=clothing', () => ops.listPublicItems(SESSION, 's1', { category: 'clothing' })],
    ['GET /catalogue/items/i1', () => ops.getPublicItem(SESSION, 'i1')],
    // §6
    ['GET /shops/s1/offers', () => ops.listOffers(SESSION, 's1')],
    ['GET /shops/s1/offers?state=active', () => ops.listOffers(SESSION, 's1', 'active')],
    ['POST /shops/s1/offers', () => ops.createOffer(SESSION, 's1', { name: 'O', kind: 'percent', percent_off: 10, ends_at: '2026-12-31T00:00:00Z' }), { name: 'O', kind: 'percent', percent_off: 10, ends_at: '2026-12-31T00:00:00Z' }],
    ['PATCH /shops/s1/offers/o1', () => ops.updateOffer(SESSION, 's1', 'o1', { name: 'P' }), { name: 'P' }],
    ['POST /shops/s1/offers/o1/end', () => ops.endOffer(SESSION, 's1', 'o1'), {}],
    // §7
    ['GET /shops/s1/inventory', () => ops.getInventory(SESSION, 's1')],
    ['GET /shops/s1/inventory?low=true&limit=100', () => ops.getInventory(SESSION, 's1', { low: true, limit: 100 })],
    ['GET /shops/s1/inventory/ledger', () => ops.getLedger(SESSION, 's1')],
    ['GET /shops/s1/inventory/ledger?listing_id=i1&variant_id=v1&reason=sale&limit=200', () => ops.getLedger(SESSION, 's1', { listing_id: 'i1', variant_id: 'v1', reason: 'sale', limit: 200 })],
    ['GET /shops/s1/inventory/transfers', () => ops.listTransfers(SESSION, 's1')],
    ['GET /businesses/b1/suppliers', () => ops.listSuppliers(SESSION, 'b1')],
    ['GET /businesses/b1/suppliers?include_inactive=true', () => ops.listSuppliers(SESSION, 'b1', true)],
    ['POST /businesses/b1/suppliers', () => ops.createSupplier(SESSION, 'b1', { name: 'Fresh Farms' }), { name: 'Fresh Farms' }],
    ['GET /businesses/b1/suppliers/su1', () => ops.getSupplier(SESSION, 'b1', 'su1')],
    ['PATCH /businesses/b1/suppliers/su1', () => ops.updateSupplier(SESSION, 'b1', 'su1', { is_active: false }), { is_active: false }],
    ['PUT /businesses/b1/suppliers/su1/prices', () => ops.putSupplierPrice(SESSION, 'b1', 'su1', { listing_id: 'i1', cost_cents: 3500 }), { listing_id: 'i1', cost_cents: 3500 }],
    // §8
    ['GET /shops/s1/basket', () => ops.getBasket(SESSION, 's1')],
    ['GET /me/baskets', () => ops.listMyBaskets(SESSION)],
    ['PUT /shops/s1/basket/items', () => ops.setBasketItem(SESSION, 's1', { listing_id: 'i1', variant_id: 'v1', quantity: 2 }), { listing_id: 'i1', variant_id: 'v1', quantity: 2 }],
    ['GET /shops/s1/baskets', () => ops.listShopBaskets(SESSION, 's1')],
    ['GET /shops/s1/baskets/b9', () => ops.getShopBasket(SESSION, 's1', 'b9')],
    ['PUT /shops/s1/baskets/b9/items', () => ops.setShopBasketItem(SESSION, 's1', 'b9', { listing_id: 'i1', variant_id: null, quantity: 0 }), { listing_id: 'i1', variant_id: null, quantity: 0 }],
    // §9
    ['GET /me/shop-orders', () => ops.listMyShopOrders(SESSION)],
    ['GET /me/shop-orders?status=placed&limit=10', () => ops.listMyShopOrders(SESSION, { status: 'placed', limit: 10 })],
    ['GET /me/shop-orders/o1', () => ops.getMyShopOrder(SESSION, 'o1')],
    ['POST /me/shop-orders/o1/cancel', () => ops.cancelMyShopOrder(SESSION, 'o1', 'changed my mind'), { reason: 'changed my mind' }],
    ['POST /me/shop-orders/o1/notes', () => ops.addMyShopOrderNote(SESSION, 'o1', 'after 5 pm'), { note: 'after 5 pm' }],
    ['GET /shops/s1/shop-orders', () => ops.listShopOrders(SESSION, 's1')],
    ['GET /shops/s1/shop-orders?status=ready&cursor=c2', () => ops.listShopOrders(SESSION, 's1', { status: 'ready', cursor: 'c2' })],
    ['GET /shops/s1/shop-orders/o1', () => ops.getShopOrder(SESSION, 's1', 'o1')],
    ['POST /shops/s1/shop-orders/o1/fulfilment', () => ops.moveShopOrder(SESSION, 's1', 'o1', 'accepted'), { to: 'accepted' }],
    ['POST /shops/s1/shop-orders/o1/cancel', () => ops.cancelShopOrder(SESSION, 's1', 'o1', 'out of stock'), { reason: 'out of stock' }],
    ['POST /shops/s1/shop-orders/o1/notes', () => ops.addShopOrderNote(SESSION, 's1', 'o1', 'ready at 5'), { note: 'ready at 5' }],
  ];

  it.each(rows)('%s', async (key, run, body) => {
    const { call, result } = await one(key, run);
    expect(result).toEqual({ ok: true });
    expect(call.body).toEqual(body);
    expect(call.headers.Authorization).toBe('Bearer commerce-token');
  });

  it.each([
    ['DELETE /shops/s1/hours/exceptions/2026-12-25', () => ops.deleteHoursException(SESSION, 's1', '2026-12-25')],
    ['DELETE /businesses/b1/suppliers/su1/prices/p1', () => ops.deleteSupplierPrice(SESSION, 'b1', 'su1', 'p1')],
    ['DELETE /shops/s1/basket', () => ops.abandonBasket(SESSION, 's1')],
  ] as [string, () => Promise<void>][])('%s → 204', async (key, run) => {
    const { result } = await one(key, run, () => ({ status: 204 }));
    expect(result).toBeUndefined();
  });

  it('optional words are sent only when given (publish note, fulfilment note)', async () => {
    expect((await one('POST /shops/s1/catalogue/items/i1/publish', () => ops.publishCatalogueItem(SESSION, 's1', 'i1', 'ok'))).call.body).toEqual({ note: 'ok' });
    expect((await one('POST /shops/s1/catalogue/items/i1/withdraw', () => ops.withdrawCatalogueItem(SESSION, 's1', 'i1'))).call.body).toEqual({});
    expect((await one('POST /shops/s1/shop-orders/o1/fulfilment', () => ops.moveShopOrder(SESSION, 's1', 'o1', 'ready', 'bag 3'))).call.body).toEqual({ to: 'ready', note: 'bag 3' });
  });

  it('every permission key the screens look up is one the contract names', () => {
    expect(Object.values(ops.OPS_PERMISSION).sort()).toEqual([
      'catalogue.discount.manage', 'catalogue.listing.create', 'catalogue.listing.update', 'catalogue.publish',
      'catalogue.variant.manage', 'inventory.stock.adjust', 'inventory.stock.read', 'inventory.supplier.manage',
      'inventory.transfer.manage', 'sales.basket.manage', 'sales.fulfilment.update', 'sales.order.cancel',
      'sales.order.read', 'shop_profile.hours.manage', 'shop_profile.location.update', 'shop_profile.profile.update',
      'shop_profile.settings.manage', 'shop_profile.storefront.read',
    ]);
  });
});
