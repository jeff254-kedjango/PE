// Core shop operations (M9 / WP-C9) — the CUSTOMER side and fulfilment, from signed-in browsers against the
// REAL services (run-auth-e2e.sh with E2E_DOWNSTREAM=1: the built app, the real Weespas API as the session
// authority, the real Commerce API as `commerce_app` on its provisioned role model, disposable PostgreSQL).
// Nothing is mocked and no identity is invented (shop-ops-helpers.cjs).
//
// Contract: docs/commerce/shop-operations.md §8–§10. What this spec shows, in the screens AND at the API:
//   (d) a customer fills a basket with four lines (three variants of one item and a plain item), sees the
//       SERVER's prices, offers and totals, is refused when asking for more than there is (the backend's
//       answer, nothing ordered), then checks out into exactly ONE order — a repeat of the same request
//       returns the same order;
//   (e) the seller moves that order accepted → prepared → ready → collected, offered only the moves the
//       server lists; an invalid jump is refused; another order is cancelled with a reason, and the reason
//       and the person are shown; a delivery order goes dispatched → delivered; the customer sees every
//       state, the shop's people as "The shop", and NO claim that anything was paid — no payment exists in M9;
//   (g) the responses the browser of a visitor received carry no stock quantity, supplier or sales field.
// The seller-side journeys (a), (b), (c), (f) are shop-operations.e2e.cjs.
const crypto = require('crypto');
const { test, expect } = require('@playwright/test');
const {
  DOWNSTREAM, newPoint, locatedAt, commerceApi, makePerson, answer, ok, createBusiness, signInViaUi, recordCommerce,
  settled, memberCalls, expectClearOfNavbar, expectNoSidewaysScroll, clickAndWait, unitsIn, allKeys, PRIVATE_KEY, writeEvidence,
} = require('./shop-ops-helpers.cjs');

test.skip(!DOWNSTREAM, 'needs commerce: run with E2E_DOWNSTREAM=1 (see run-auth-e2e.sh)');
test.describe.configure({ mode: 'serial' });

const S = { calls: [] };   // shared state of the serial scenario
const PAID = /\b(un)?paid\b/i;
const idem = () => ({ 'Idempotency-Key': crypto.randomUUID() });

/** Stock of the shop by "title — variant" as the member route reports it (the seller's own view). */
async function stockOf(api, shopId) {
  const stock = await ok(await api.get(`shops/${shopId}/inventory`));
  return Object.fromEntries(stock.items.map((u) => [u.variant_name ?? u.title, u.stock_qty]));
}

/** The customer places an order through the API (their own token): basket lines, then checkout. */
async function placeOrder(api, shopId, lines, method) {
  for (const [listingId, variantId, quantity] of lines) {
    await ok(await api.put(`shops/${shopId}/basket/items`, { data: { listing_id: listingId, variant_id: variantId, quantity } }));
  }
  return ok(await api.post(`shops/${shopId}/basket/checkout`, { data: { fulfilment_method: method }, headers: idem() }), 201);
}

test.beforeAll(async () => {
  for (const tag of ['owner', 'customer', 'other']) S[tag] = await makePerson(`shop-${tag}`);
  S.point = newPoint();
  S.business = await createBusiness(S.owner, 'Soko', 1, S.point);
  S.shop = S.business.shops[0];
  const api = await commerceApi(S.owner);
  const s = `shops/${S.shop.id}`;
  // Collection and delivery, opening hours — through the real member routes.
  await ok(await api.patch(`${s}/settings`, { data: { delivery_offered: true, preparation_minutes: 15 } }));
  await ok(await api.put(`${s}/hours`, { data: { weekly: [0, 1, 2, 3, 4, 5, 6].map((weekday) => ({ weekday, opens: '06:00', closes: '22:00' })) } }));
  // A product with three variants (own price, own stock) and a plain product, both published.
  const id = crypto.randomBytes(3).toString('hex');
  S.kanga = { title: `E2E Kanga ${id}` };
  const kanga = await ok(await api.post(`${s}/catalogue/items`, { data: { title: S.kanga.title, price_cents: 120000 } }), 201);
  S.kanga.id = kanga.id;
  let withVariants;
  for (const [name, price, stock] of [['S', 120000, 5], ['M', 130000, 5], ['L', 140000, 1]]) {
    withVariants = await ok(await api.post(`${s}/catalogue/items/${kanga.id}/variants`, { data: { name, price_cents: price, stock_qty: stock } }), 201);
  }
  S.kanga.variants = Object.fromEntries(withVariants.variants.map((v) => [v.name, v.id]));
  await ok(await api.post(`${s}/catalogue/items/${kanga.id}/publish`, { data: {} }));
  S.mug = { title: `E2E Mug ${id}` };
  S.mug.id = (await ok(await api.post(`${s}/catalogue/items`, { data: { title: S.mug.title, price_cents: 50000, stock_qty: 10 } }), 201)).id;
  await ok(await api.post(`${s}/catalogue/items/${S.mug.id}/publish`, { data: {} }));
  // An offer on the mug: 10 % off — the price a customer sees is the server's.
  S.offer = await ok(await api.post(`${s}/offers`, {
    data: { name: `E2E ten percent ${id}`, kind: 'percent', percent_off: 10, listing_id: S.mug.id, ends_at: new Date(Date.now() + 86_400_000).toISOString() },
  }), 201);
  // Private records that must never reach a customer: a supplier and what it charges.
  const supplier = await ok(await api.post(`businesses/${S.business.id}/suppliers`, { data: { name: `Secret Supplier ${id}`, phone: '0700 999 999' } }), 201);
  await ok(await api.put(`businesses/${S.business.id}/suppliers/${supplier.id}/prices`, { data: { listing_id: S.mug.id, cost_cents: 12300 } }));
  S.supplierName = `Secret Supplier ${id}`;
  await api.dispose();
});

test.afterAll(async ({}, testInfo) => {      // eslint-disable-line no-empty-pattern
  for (const key of ['customerContext', 'ownerContext']) await S[key]?.close();
  writeEvidence(`basket-orders-browser-calls-${testInfo.project.name}.json`, S.calls.map(({ body, ...rest }) => rest));
});

// ---- scenarios ------------------------------------------------------------------------------

test('signed out: the basket and order pages show the sign-in gate and ask Commerce nothing', async ({ page }) => {
  const log = [];
  recordCommerce(page, 'anonymous', log);
  for (const url of [`/trade/shops/${S.shop.id}`, '/trade/orders', `/trade/orders/${crypto.randomUUID()}`]) {
    await page.goto(url);
    const gate = url.startsWith('/trade/shops/') ? page.getByTestId('shop-redirect-gate') : page.locator('.seller-console--gate');
    await expectClearOfNavbar(page, gate.getByRole('link', { name: 'Sign in' }), 'the sign-in link');
    await expect(page.getByTestId('basket')).toHaveCount(0);
    await expect(page.getByTestId('ops-refusal')).toHaveCount(0);
  }
  expect(log).toEqual([]);
});

test('(d) a customer fills a basket with four lines incl. three variants; overselling is refused; checkout places exactly ONE order', async ({ browser }) => {
  S.customerContext = await browser.newContext(locatedAt(S.point));
  const page = S.customerPage = await S.customerContext.newPage();
  recordCommerce(page, 'customer', S.calls, { bodies: true });
  await signInViaUi(page, S.customer);
  const api = await commerceApi(S.customer);
  const owner = await commerceApi(S.owner);
  const s = `shops/${S.shop.id}`;

  // ONE storefront: the shop's page is where its items, the basket and the checkout are. The former basket
  // address resolves to it with this shop selected; there is no second page to go to.
  await page.goto(`/trade/shops/${S.shop.id}`);
  await expect(page).toHaveURL(new RegExp(`/shop/[^?]+\\?branch=${S.shop.id}$`));
  await expect(page.getByTestId('storefront')).toBeVisible();
  await expect(page.getByTestId('shop-page-basket')).toHaveCount(0);
  await expectClearOfNavbar(page, page.getByTestId('shop-page-back'), 'the breadcrumb');
  await expect(page.getByRole('heading', { level: 1, name: S.shop.name })).toBeVisible();
  const shopUrl = page.url();

  // The shop as any signed-in person sees it: open or closed as the SERVER says, what it offers, its items.
  const hours = await ok(await api.get(`${s}/hours`));
  await expect(page.getByTestId('open-status')).toHaveAttribute('data-state', hours.status.state);
  await expect(page.getByTestId('shop-fulfilment')).toContainText('Offers: collection and delivery.');
  await expect(page.getByTestId('shop-fulfilment')).toContainText('15 minutes');
  await expect(page.getByTestId('shop-item')).toHaveCount(2);
  await expect(page.getByTestId('basket-empty')).toBeVisible();
  const kanga = page.locator(`[data-testid="shop-item"][data-item-id="${S.kanga.id}"]`);
  const mug = page.locator(`[data-testid="shop-item"][data-item-id="${S.mug.id}"]`);
  // The mug's price is the server's: list 500, the offer's 450, named as returned.
  await expect(mug.getByTestId('item-price')).toHaveText('KES 450 KES 500');
  await expect(mug.getByTestId('item-offer')).toContainText(S.offer.name);
  await expect(mug.getByTestId('item-offer')).toContainText('10% off');
  // A variant must be chosen before anything can be added.
  await expect(kanga.getByTestId('item-add')).toBeDisabled();

  const variantChip = (card, variantId) => card.locator(`[data-testid="item-variant"][data-variant-id="${variantId}"]`);
  // One PUT per press — "Add" sends 1, every "+" the server line's quantity + 1. What the page sends is an
  // item and a quantity — never a price or a total.
  const press = async (locator, expected) => {
    const res = await clickAndWait(page, locator, 'PUT', /\/basket\/items$/);
    expect(res.status()).toBe(200);
    expect(Object.keys(res.request().postDataJSON()).sort()).toEqual(['listing_id', 'quantity', 'variant_id']);
    if (expected !== undefined) expect(res.request().postDataJSON().quantity).toBe(expected);
    return res;
  };
  const add = async (card, quantity, variantId) => {
    if (variantId) await variantChip(card, variantId).click();
    await press(card.getByTestId('item-add'), 1);
    for (let q = 2; q <= quantity; q += 1) {
      await expect(card.getByTestId('stepper-quantity')).toHaveText(String(q - 1));
      await press(card.getByTestId('stepper-more'), q);
    }
  };
  await add(kanga, 2, S.kanga.variants.S);
  await add(kanga, 1, S.kanga.variants.M);
  await add(mug, 3);
  await add(kanga, 1, S.kanga.variants.L);
  await expect(page.getByTestId('basket-line')).toHaveCount(4);

  // Lines and totals are the server's, shown as returned.
  const basket = await ok(await api.get(`${s}/basket`));
  expect(basket.lines.map((l) => [l.title, l.variant_name, l.quantity, l.list_price_cents, l.unit_price_cents, l.line_total_cents, l.offer?.name ?? null]).sort()).toEqual([
    [S.kanga.title, 'L', 1, 140000, 140000, 140000, null],
    [S.kanga.title, 'M', 1, 130000, 130000, 130000, null],
    [S.kanga.title, 'S', 2, 120000, 120000, 240000, null],
    [S.mug.title, null, 3, 50000, 45000, 135000, S.offer.name],
  ].sort());
  expect([basket.subtotal_cents, basket.discount_cents, basket.total_cents]).toEqual([660000, 15000, 645000]);
  expect(unitsIn(await page.getByTestId('basket-subtotal').innerText())).toBe(basket.subtotal_cents / 100);
  expect(unitsIn(await page.getByTestId('basket-discount').innerText())).toBe(-basket.discount_cents / 100);
  expect(unitsIn(await page.getByTestId('basket-total').innerText())).toBe(basket.total_cents / 100);
  // A basket line is named by its remove button ("Remove <title>[ — <variant>]").
  const line = (title, variant) => page.getByTestId('basket-line')
    .filter({ has: page.getByRole('button', { name: `Remove ${title}${variant ? ` — ${variant}` : ''}`, exact: true }) });
  const step = async (title, variant, dir, times = 1) => {
    for (let i = 0; i < times; i += 1) await press(line(title, variant).getByTestId(dir === '+' ? 'stepper-more' : 'stepper-less'));
  };
  await expect(line(S.mug.title).getByTestId('basket-line-offer')).toContainText(S.offer.name);
  await expect(line(S.mug.title).getByTestId('basket-line-total')).toHaveText('KES 1,350');
  await expectNoSidewaysScroll(page, 'The shop page with a basket');

  // Change a quantity, remove a line: the totals follow the server's answer.
  await step(S.mug.title, null, '-');
  await expect(line(S.mug.title).getByTestId('basket-line-total')).toHaveText('KES 900');
  await expect(page.getByTestId('basket-total')).toHaveText('KES 6,000');
  expect((await clickAndWait(page, line(S.kanga.title, 'M').getByTestId('basket-line-remove'), 'PUT', /\/basket\/items$/)).status()).toBe(200);
  await expect(page.getByTestId('basket-line')).toHaveCount(3);
  await add(kanga, 1, S.kanga.variants.M);
  await expect(page.getByTestId('basket-line')).toHaveCount(4);

  // More than there is of L (one in stock): a basket reserves nothing, so the line is accepted and marked —
  // without disclosing how many there are — and the checkout is refused by the backend. Nothing is ordered.
  const before = await stockOf(owner, S.shop.id);
  expect(before).toEqual({ S: 5, M: 5, L: 1, [S.mug.title]: 10 });
  await step(S.kanga.title, 'L', '+', 3);
  await expect(line(S.kanga.title, 'L')).toHaveAttribute('data-problem', 'insufficient-stock');
  await expect(line(S.kanga.title, 'L').getByTestId('basket-line-problem')).toContainText('Not enough in stock for this quantity');
  // Two ways of receiving the order are offered: one must be chosen.
  await expect(page.getByTestId('basket-checkout')).toBeDisabled();
  await page.getByRole('radio', { name: 'Collection' }).check();
  await expect(page.getByTestId('checkout-payment-note')).toContainText('takes no payment');
  const refused = await clickAndWait(page, page.getByTestId('basket-checkout'), 'POST', /\/basket\/checkout$/);
  expect(await answer(refused)).toEqual([409, 'insufficient-stock']);
  const detail = (await refused.json()).detail;
  expect(detail.lines.map((l) => [l.variant_id, l.problem])).toEqual([[S.kanga.variants.L, 'insufficient-stock']]);
  const refusal = page.getByTestId('checkout-form').getByTestId('ops-refusal');
  await expect(refusal).toHaveAttribute('data-code', 'insufficient-stock');
  await expect(refusal).toContainText('No order was placed.');
  await expect(refusal).toContainText('Not enough stock');
  await expect(page.getByTestId('checkout-problem-lines')).toContainText(`${S.kanga.title} — L`);
  await expect(page).toHaveURL(shopUrl);
  expect((await ok(await api.get('me/shop-orders'))).items).toEqual([]);
  expect(await stockOf(owner, S.shop.id)).toEqual(before);

  // Back to what there is, a note, and the order is placed: ONE order, confirmed in the shop, then opened.
  await step(S.kanga.title, 'L', '-', 3);
  await expect(line(S.kanga.title, 'L')).toHaveAttribute('data-problem', '');
  await page.locator('#checkout-note').fill('e2e: after 5 pm');
  await expect(page.getByRole('radio', { name: 'Collection' })).toBeChecked();
  const placed = await clickAndWait(page, page.getByTestId('basket-checkout'), 'POST', /\/basket\/checkout$/);
  expect(placed.status()).toBe(201);
  const sent = placed.request();
  expect(sent.postDataJSON()).toEqual({ fulfilment_method: 'collection', customer_note: 'e2e: after 5 pm' });   // no price, no total
  const key = sent.headers()['idempotency-key'];
  expect(key, 'the checkout carried an Idempotency-Key').toBeTruthy();
  expect(key).not.toBe(refused.request().headers()['idempotency-key']);   // the refused attempt was over: a new action, a new key
  const order = await placed.json();
  S.order = order.id;
  // The customer stays in the shop: the panel confirms the order (no payment taken) and links to it.
  await expect(page).toHaveURL(shopUrl);
  await expect(page.getByTestId('order-placed')).toContainText('No payment was taken');
  await page.getByTestId('order-placed-open').click();
  await expect(page).toHaveURL(new RegExp(`/trade/orders/${order.id}$`));
  await expect(page.getByTestId('order-status')).toHaveAttribute('data-status', 'placed');
  await expect(page.getByTestId('order-line')).toHaveCount(4);
  expect([order.fulfilment_status, order.fulfilment_method, order.line_count, order.financial_state, order.customer_note])
    .toEqual(['placed', 'collection', 4, 'none', 'e2e: after 5 pm']);
  expect([order.subtotal_cents, order.discount_cents, order.total_cents]).toEqual([610000, 10000, 600000]);
  expect(unitsIn(await page.getByTestId('order-total').innerText())).toBe(6000);

  // Exactly one: for the customer, for the shop — and the same request again returns the same order.
  expect((await ok(await api.get('me/shop-orders'))).items.map((o) => o.id)).toEqual([order.id]);
  expect((await ok(await owner.get(`${s}/shop-orders`))).items.map((o) => o.id)).toEqual([order.id]);
  const again = await api.post(`${s}/basket/checkout`, {
    data: { fulfilment_method: 'collection', customer_note: 'e2e: after 5 pm' }, headers: { 'Idempotency-Key': key } });
  expect(again.status()).toBe(200);
  expect((await again.json()).id).toBe(order.id);
  expect((await ok(await api.get('me/shop-orders'))).items).toHaveLength(1);
  expect(await answer(await api.post(`${s}/basket/checkout`, { data: { fulfilment_method: 'collection' } }))).toEqual([422, 'idempotency-key-required']);
  expect(await answer(await api.post(`${s}/basket/checkout`, { data: { fulfilment_method: 'collection' }, headers: idem() }))).toEqual([409, 'basket-empty']);
  // A client total is not accepted.
  expect((await api.post(`${s}/basket/checkout`, { data: { fulfilment_method: 'collection', total_cents: 1 }, headers: idem() })).status()).toBe(422);

  // The stock was taken once, at checkout: one `sale` row per line, written in the customer's name.
  expect(await stockOf(owner, S.shop.id)).toEqual({ S: 3, M: 4, L: 0, [S.mug.title]: 8 });
  const sales = (await ok(await owner.get(`${s}/inventory/ledger`, { params: { reason: 'sale' } }))).entries;
  expect(sales.map((e) => [e.delta, e.reference_type, e.reference_id, e.actor_kind, e.actor_user_uuid]).sort()).toEqual([
    [-1, 'shop_order', order.id, 'customer', S.customer.uuid], [-1, 'shop_order', order.id, 'customer', S.customer.uuid],
    [-2, 'shop_order', order.id, 'customer', S.customer.uuid], [-2, 'shop_order', order.id, 'customer', S.customer.uuid],
  ].sort());
  // The basket is spent.
  await page.goto(`/trade/shops/${S.shop.id}`);
  await expect(page.getByTestId('basket-empty')).toBeVisible();
  // L is sold out: the public answer says so as a boolean, the page offers it no longer.
  await expect(variantChip(kanga, S.kanga.variants.L)).toBeDisabled();
  await owner.dispose();
  await api.dispose();
});

test('(e) the seller moves the order accepted → prepared → ready → collected; an invalid jump is refused; another order is cancelled with a reason', async ({ browser }) => {
  S.ownerContext = await browser.newContext();
  const page = S.ownerPage = await S.ownerContext.newPage();
  recordCommerce(page, 'owner', S.calls);
  await signInViaUi(page, S.owner);
  const owner = await commerceApi(S.owner);
  const customer = await commerceApi(S.customer);
  const s = `shops/${S.shop.id}`;
  const o = `${s}/shop-orders/${S.order}`;

  await page.goto(`/trade/sell/shops/${S.shop.id}/orders`);
  await expect(page.getByTestId('shop-orders-money-note')).toContainText('says nothing about money');
  const row = page.locator(`[data-testid="shop-order-row"][data-order-id="${S.order}"]`);
  await expect(row).toHaveAttribute('data-status', 'placed');
  await expect(row).toContainText('KES 6,000');
  await row.getByTestId('shop-order-open').click();
  const detail = page.getByTestId('shop-order-detail');
  await expect(detail.getByTestId('order-buyer')).toContainText(S.customer.name);
  await expect(detail.getByTestId('order-line')).toHaveCount(4);
  await expect(detail.getByTestId('order-payment-note')).toHaveAttribute('data-financial-state', 'none');

  // An invalid jump (placed → ready) is refused by the backend, with what it would accept.
  const jump = await owner.post(`${o}/fulfilment`, { data: { to: 'ready' } });
  expect(jump.status()).toBe(409);
  expect((await jump.json()).detail).toMatchObject({ code: 'invalid-transition', from: 'placed', to: 'ready' });
  expect(await answer(await owner.post(`${o}/fulfilment`, { data: { to: 'cancelled' } }))).toEqual([409, 'use-cancel-route']);
  expect(await answer(await owner.post(`${o}/fulfilment`, { data: { to: 'refunded' } }))).toEqual([422, 'state-unknown']);

  // The screen offers exactly the moves the server lists for this order, one state at a time.
  const offered = () => detail.getByTestId('order-move').evaluateAll((bs) => bs.map((b) => b.getAttribute('data-to')));
  const allowed = async () => (await ok(await owner.get(o))).allowed_transitions;
  for (const to of ['accepted', 'prepared', 'ready', 'collected']) {
    const now = await allowed();
    expect(now).toContain(to);
    await expect.poll(offered).toEqual(now.filter((t) => t !== 'cancelled'));
    if (to === 'collected') {
      // A collection order cannot be dispatched or delivered — refused, and not offered.
      expect(await answer(await owner.post(`${o}/fulfilment`, { data: { to: 'dispatched' } }))).toEqual([409, 'invalid-transition']);
      expect(now).not.toContain('dispatched');
    }
    if (to === 'ready') await detail.locator('#order-note').fill('e2e: bag 3 at the counter');
    const moved = await clickAndWait(page, detail.locator(`[data-testid="order-move"][data-to="${to}"]`), 'POST', /\/fulfilment$/);
    expect(moved.status()).toBe(200);
    await expect(detail.getByTestId('order-status')).toHaveAttribute('data-status', to);
  }
  // Collected is the end: nothing more is offered, and nothing more is accepted.
  await expect(detail.getByTestId('order-no-moves')).toBeVisible();
  await expect(detail.getByTestId('order-move')).toHaveCount(0);
  await expect(detail.getByTestId('order-cancel-open')).toHaveCount(0);
  expect(await allowed()).toEqual([]);
  expect(await answer(await owner.post(`${o}/fulfilment`, { data: { to: 'accepted' } }))).toEqual([409, 'invalid-transition']);
  expect(await answer(await owner.post(`${o}/cancel`, { data: { reason: 'too late' } }))).toEqual([409, 'invalid-transition']);
  // The history names the acting member for the shop (the Owner, "you") at every step.
  const steps = await detail.getByTestId('order-event').evaluateAll((trs) => trs.map((tr) => [tr.getAttribute('data-to'), tr.children[2].textContent]));
  expect(steps.map(([to]) => to)).toEqual(['placed', 'accepted', 'prepared', 'ready', 'collected']);
  expect(steps[0][1]).toContain('Customer');
  for (const [, by] of steps.slice(1)) { expect(by).toContain('Owner'); expect(by).toContain('(you)'); }
  await expect(detail.getByTestId('order-event').filter({ hasText: 'e2e: bag 3 at the counter' })).toHaveAttribute('data-to', 'ready');
  // Collected is not paid: the seller's screen says no payment exists, and claims none.
  await expect(detail.getByTestId('order-payment-note')).toContainText('No payment has been taken or recorded');
  expect(await page.locator('.seller-console').innerText()).not.toMatch(PAID);
  await expectNoSidewaysScroll(page, 'The seller’s order detail');

  // Another order (two mugs, delivery) — accepted, then CANCELLED by the shop: a reason is required.
  const second = await placeOrder(customer, S.shop.id, [[S.mug.id, null, 2]], 'delivery');
  S.cancelled = second.id;
  expect(await stockOf(owner, S.shop.id)).toMatchObject({ [S.mug.title]: 6 });
  expect((await owner.post(`${s}/shop-orders/${second.id}/cancel`, { data: {} })).status()).toBe(422);          // no reason
  expect((await owner.post(`${s}/shop-orders/${second.id}/cancel`, { data: { reason: '  x ' } })).status()).toBe(422);
  await page.reload();
  await page.locator(`[data-testid="shop-order-row"][data-order-id="${second.id}"]`).getByTestId('shop-order-open').click();
  await expect(detail.getByTestId('order-status')).toHaveAttribute('data-status', 'placed');
  expect((await clickAndWait(page, detail.locator('[data-testid="order-move"][data-to="accepted"]'), 'POST', /\/fulfilment$/)).status()).toBe(200);
  await detail.getByTestId('order-cancel-open').click();
  await expect(detail.getByTestId('order-cancel-confirm')).toBeDisabled();                       // until a reason is given
  await detail.locator('#order-cancel-reason').fill('e2e: the mugs arrived cracked');
  const cancelled = await clickAndWait(page, detail.getByTestId('order-cancel-confirm'), 'POST', /\/cancel$/);
  expect(cancelled.status()).toBe(200);
  expect((await cancelled.json()).cancellation).toMatchObject({ reason: 'e2e: the mugs arrived cracked', by_role: 'owner', by_user_uuid: S.owner.uuid });
  await expect(detail.getByTestId('order-status')).toHaveAttribute('data-status', 'cancelled');
  const shown = detail.getByTestId('order-cancellation');
  await expect(shown.getByTestId('order-cancel-reason')).toHaveText('e2e: the mugs arrived cracked');   // the reason …
  await expect(shown).toContainText('Cancelled by Owner');                                                // … and the person
  await expect(shown).toContainText(S.owner.uuid);
  await expect(shown).toContainText('(you)');
  await expect(detail.getByTestId('order-no-moves')).toBeVisible();
  // Its stock came back, with a compensating ledger row.
  expect(await stockOf(owner, S.shop.id)).toMatchObject({ [S.mug.title]: 8 });
  const back = (await ok(await owner.get(`${s}/inventory/ledger`, { params: { reason: 'order_cancelled' } }))).entries;
  expect(back.map((e) => [e.delta, e.reference_type, e.reference_id])).toEqual([[2, 'shop_order', second.id]]);

  // A delivery order goes ready → dispatched → delivered (never "collected").
  const third = await placeOrder(customer, S.shop.id, [[S.kanga.id, S.kanga.variants.S, 1]], 'delivery');
  S.delivered = third.id;
  const t = `${s}/shop-orders/${third.id}`;
  for (const to of ['accepted', 'prepared', 'ready']) await ok(await owner.post(`${t}/fulfilment`, { data: { to } }));
  expect((await ok(await owner.get(t))).allowed_transitions.sort()).toEqual(['cancelled', 'dispatched']);
  expect(await answer(await owner.post(`${t}/fulfilment`, { data: { to: 'collected' } }))).toEqual([409, 'invalid-transition']);
  await page.reload();
  await page.locator(`[data-testid="shop-order-row"][data-order-id="${third.id}"]`).getByTestId('shop-order-open').click();
  for (const to of ['dispatched', 'delivered']) {
    await expect.poll(offered).toEqual([to]);
    expect((await clickAndWait(page, detail.locator(`[data-testid="order-move"][data-to="${to}"]`), 'POST', /\/fulfilment$/)).status()).toBe(200);
    await expect(detail.getByTestId('order-status')).toHaveAttribute('data-status', to);
  }
  await expect(detail.getByTestId('order-no-moves')).toBeVisible();
  expect(await page.locator('.seller-console').innerText()).not.toMatch(PAID);

  // The list, by state — the filter is the server's.
  await page.getByTestId('shop-orders-status').selectOption('cancelled');
  await expect(page.getByTestId('shop-order-row')).toHaveCount(1);
  await expect(page.getByTestId('shop-order-row')).toHaveAttribute('data-order-id', second.id);
  await customer.dispose();
  await owner.dispose();
});

test('(e) the customer sees every state, the shop as “The shop”, a cancellation’s reason — and no claim of payment', async ({ browser }) => {
  const page = S.customerPage;
  const api = await commerceApi(S.customer);

  // From the shop page to "My orders".
  await page.goto(`/trade/shops/${S.shop.id}`);
  await page.getByTestId('nav-my-orders').click();
  await expect(page).toHaveURL(/\/trade\/orders$/);
  await expectClearOfNavbar(page, page.getByRole('heading', { level: 1, name: 'My orders' }), 'the page heading');
  await expect(page.getByTestId('my-orders-money-note')).toContainText('says nothing about money');
  const states = await page.getByTestId('my-order-row').evaluateAll((trs) => Object.fromEntries(trs.map((tr) => [tr.getAttribute('data-order-id'), tr.getAttribute('data-status')])));
  expect(states).toEqual({ [S.order]: 'collected', [S.cancelled]: 'cancelled', [S.delivered]: 'delivered' });
  await expect(page.locator(`[data-testid="my-order-row"][data-order-id="${S.order}"]`)).toContainText('Collected');
  await expect(page.locator(`[data-testid="my-order-row"][data-order-id="${S.delivered}"]`)).toContainText('Delivered');
  expect(await page.locator('.seller-console').innerText()).not.toMatch(PAID);
  await expectNoSidewaysScroll(page, 'My orders');

  // The collected order: its fulfilment history, the shop's people shown as "The shop" — no member id.
  await page.locator(`[data-testid="my-order-row"][data-order-id="${S.order}"]`).getByTestId('my-order-link').click();
  await expect(page).toHaveURL(new RegExp(`/trade/orders/${S.order}$`));
  await expect(page.getByTestId('order-status')).toHaveAttribute('data-status', 'collected');
  await expect(page.getByTestId('order-status')).toContainText('Collected');
  const steps = await page.getByTestId('order-event').evaluateAll((trs) => trs.map((tr) => [tr.getAttribute('data-to'), tr.children[2].firstChild.textContent.trim()]));
  expect(steps).toEqual([['placed', 'Customer'], ['accepted', 'The shop'], ['prepared', 'The shop'], ['ready', 'The shop'], ['collected', 'The shop']]);
  await expect(page.getByTestId('order-event').filter({ hasText: 'The shop' }).locator('.team__id')).toHaveCount(0);   // no person behind "The shop"
  await expect(page.getByTestId('order-event').filter({ hasText: 'e2e: bag 3 at the counter' })).toHaveCount(1);
  const note = page.getByTestId('order-payment-note');
  await expect(note).toHaveAttribute('data-financial-state', 'none');
  await expect(note).toContainText('No payment has been taken or recorded for this order on Weespas');
  let text = await page.locator('.seller-console').innerText();
  expect(text).not.toMatch(PAID);
  expect(text).not.toContain(S.owner.uuid);
  // A finished order: nothing to cancel, nothing to add.
  await expect(page.getByTestId('my-order-cancel-open')).toHaveCount(0);
  await expect(page.getByTestId('my-order-note-form')).toHaveCount(0);
  await expectNoSidewaysScroll(page, 'An order');

  // The cancelled order: the reason, and who — "The shop", not a person.
  await page.goto(`/trade/orders/${S.cancelled}`);
  await expect(page.getByTestId('order-status')).toHaveAttribute('data-status', 'cancelled');
  await expect(page.getByTestId('order-cancel-reason')).toHaveText('e2e: the mugs arrived cracked');
  await expect(page.getByTestId('order-cancellation')).toContainText('Cancelled by The shop');
  text = await page.locator('.seller-console').innerText();
  expect(text).not.toContain(S.owner.uuid);
  expect(text).not.toMatch(PAID);
  // The delivered order: delivered is a fulfilment state — the page claims no payment.
  await page.goto(`/trade/orders/${S.delivered}`);
  await expect(page.getByTestId('order-status')).toContainText('Delivered');
  await expect(page.getByTestId('order-payment-note')).toHaveAttribute('data-financial-state', 'none');
  expect(await page.locator('.seller-console').innerText()).not.toMatch(PAID);

  // What the customer's API view carries: financial_state "none", the shop's people anonymous.
  for (const id of [S.order, S.cancelled, S.delivered]) {
    const order = await ok(await api.get(`me/shop-orders/${id}`));
    expect(order.financial_state, id).toBe('none');
    expect(order.history.filter((h) => h.actor_role !== 'customer').every((h) => h.actor_role === 'shop' && h.actor_user_uuid === null), id).toBe(true);
  }
  expect((await ok(await api.get(`me/shop-orders/${S.cancelled}`))).cancellation).toMatchObject({ by_role: 'shop', by_user_uuid: null });

  // The customer's own cancellation: only while the order is "placed" — through the page, with a reason.
  const fourth = await placeOrder(api, S.shop.id, [[S.mug.id, null, 1]], 'collection');
  await page.goto(`/trade/orders/${fourth.id}`);
  await expect(page.getByTestId('order-status')).toHaveAttribute('data-status', 'placed');
  await page.getByTestId('my-order-cancel-open').click();
  await expect(page.getByTestId('my-order-cancel-confirm')).toBeDisabled();
  await page.locator('#my-order-cancel-reason').fill('e2e: ordered by mistake');
  expect((await clickAndWait(page, page.getByTestId('my-order-cancel-confirm'), 'POST', /\/cancel$/)).status()).toBe(200);
  await expect(page.getByTestId('order-status')).toHaveAttribute('data-status', 'cancelled');
  await expect(page.getByTestId('order-cancellation')).toContainText('Cancelled by Customer');
  await expect(page.getByTestId('order-cancel-reason')).toHaveText('e2e: ordered by mistake');
  // After the shop accepted, the customer can no longer cancel — the page does not offer it, the API refuses.
  const fifth = await placeOrder(api, S.shop.id, [[S.mug.id, null, 1]], 'collection');
  const owner = await commerceApi(S.owner);
  await ok(await owner.post(`shops/${S.shop.id}/shop-orders/${fifth.id}/fulfilment`, { data: { to: 'accepted' } }));
  await owner.dispose();
  await page.goto(`/trade/orders/${fifth.id}`);
  await expect(page.getByTestId('order-status')).toHaveAttribute('data-status', 'accepted');
  await expect(page.getByTestId('my-order-cancel-open')).toHaveCount(0);
  await expect(page.getByTestId('my-order-no-cancel')).toBeVisible();
  expect(await answer(await api.post(`me/shop-orders/${fifth.id}/cancel`, { data: { reason: 'changed my mind' } }))).toEqual([409, 'invalid-transition']);
  // A note from the customer reaches the order's history.
  await page.locator('#my-order-note').fill('e2e: I will come at six');
  expect((await clickAndWait(page, page.getByTestId('my-order-note-add'), 'POST', /\/notes$/)).status()).toBe(200);
  await expect(page.getByTestId('order-event').filter({ hasText: 'e2e: I will come at six' })).toHaveAttribute('data-event', 'note');
  await api.dispose();

  // Another customer cannot see any of it: the page is the backend's refusal, the API the 404.
  const context = await browser.newContext();
  const stranger = await context.newPage();
  const log = [];
  recordCommerce(stranger, 'other', log);
  await signInViaUi(stranger, S.other);
  await stranger.goto(`/trade/orders/${S.order}`);
  await expect(stranger.getByTestId('ops-refusal')).toHaveAttribute('data-code', 'order-not-found');
  await expect(stranger.getByTestId('order-view')).toHaveCount(0);
  await stranger.goto('/trade/orders');
  await expect(stranger.getByTestId('my-orders-empty')).toBeVisible();
  const other = await commerceApi(S.other);
  expect(await answer(await other.get(`me/shop-orders/${S.order}`))).toEqual([404, 'order-not-found']);
  expect(await answer(await other.post(`me/shop-orders/${S.order}/cancel`, { data: { reason: 'not mine' } }))).toEqual([404, 'order-not-found']);
  expect(await answer(await other.get(`shops/${S.shop.id}/shop-orders`))).toEqual([404, 'not-found']);
  expect(await answer(await other.get(`shops/${S.shop.id}/baskets`))).toEqual([404, 'not-found']);
  await other.dispose();
  S.calls.push(...log);
  await context.close();
});

test('(g) the responses a visitor’s browser received carry no stock quantity, supplier or sales field', async ({ browser }) => {
  // A signed-in person with no role anywhere and no basket: every screen a visitor meets a shop on.
  const context = await browser.newContext(locatedAt(S.point));
  const page = await context.newPage();
  const log = [];
  recordCommerce(page, 'visitor', log, { bodies: true });
  await signInViaUi(page, S.other);
  const here = (c) => /\/api\/v1\/feed\?/.test(c.path) && c.path.includes(`lat=${S.point.lat}`) && c.status === 200;
  await page.goto('/trade');
  await expect.poll(() => log.some(here)).toBe(true);
  await expect(page.getByTestId('product-card').filter({ hasText: S.mug.title }).first()).toBeVisible();
  await settled(page, log);
  await page.goto(`/shop/${S.shop.sellerId}`);
  await expect(page.getByTestId('shop-item').filter({ hasText: S.mug.title })).toHaveCount(1);
  await expect(page.getByTestId('shop-item')).toHaveCount(2);
  await expect(page.getByTestId('basket-empty')).toBeVisible();
  await settled(page, log);
  // The page shows availability, never a number in stock.
  const shopText = await page.getByTestId('storefront').innerText();
  expect(shopText).not.toMatch(/\d+\s+(in stock|left|available)/i);
  expect(shopText).not.toContain(S.supplierName);
  await page.goto('/trade/orders');
  await expect(page.getByTestId('my-orders-empty')).toBeVisible();
  await settled(page, log);
  // Every successful answer the browser received was read (none slipped past the check below).
  expect(log.filter((c) => c.method === 'GET' && c.status === 200 && c.body === undefined).map((c) => c.path)).toEqual([]);

  // The visitor's pages asked no member route at all …
  expect(memberCalls(log, 'visitor')).toEqual([]);
  // … and what they did receive — this shop's public hours and items, the storefront, the shop profile, the
  // feed and the other discovery lanes, their own (empty) basket and orders — names no private field.
  const inspected = log.filter((c) => c.body && c.status === 200 && !/\/api\/v1\/weesstock\//.test(c.path));
  const paths = [...new Set(inspected.map((c) => c.path.split('?')[0].replace(/[0-9a-f-]{20,}/g, '<id>')))].sort();
  for (const needed of ['/api/v1/feed', '/api/v1/shops/<id>/hours', '/api/v1/shops/<id>/items', '/api/v1/shops/<id>/basket',
    '/api/v1/sellers/<id>/storefront', '/api/v1/me/shop-orders']) {
    expect(paths, `the browser received ${needed}`).toContain(needed);
  }
  const leaks = [];
  for (const c of inspected) {
    for (const k of allKeys(c.body)) if (PRIVATE_KEY.test(k)) leaks.push(`${c.path.split('?')[0].replace(/[0-9a-f-]{20,}/g, '<id>')}: ${k}`);
    const text = JSON.stringify(c.body);
    for (const secret of [S.supplierName, S.owner.uuid]) if (text.includes(secret)) leaks.push(`${c.path}: contains a private value`);
  }
  expect([...new Set(leaks)]).toEqual([]);
  // The items answer in particular: the public shape of contract §5.8, exactly.
  const items = inspected.filter((c) => /\/shops\/[^/]+\/items$/.test(c.path.split('?')[0])).pop().body;
  const kanga = items.items.find((i) => i.id === S.kanga.id);
  expect(Object.keys(kanga).sort()).toEqual(['business_id', 'currency', 'description', 'effective_price_cents', 'has_variants', 'id', 'in_stock',
    'item_kind', 'media_urls', 'offer', 'price_cents', 'pricing_mode', 'product_category', 'shop_id', 'title', 'variants']);
  expect(Object.keys(kanga.variants[0]).sort()).toEqual(['attributes', 'effective_price_cents', 'id', 'in_stock', 'name', 'offer', 'price_cents']);
  expect(kanga.variants.map((v) => [v.name, v.in_stock])).toEqual([['S', true], ['M', true], ['L', false]]);   // L is sold out: a boolean, no count
  const mug = items.items.find((i) => i.id === S.mug.id);
  expect(Object.keys(mug.offer).sort()).toEqual(['amount_off_cents', 'ends_at', 'kind', 'name', 'percent_off']);

  // The same at the API for the routes a browser page does not load on its own.
  const api = await commerceApi(S.other);
  const direct = {};
  for (const route of [`catalogue/items/${S.kanga.id}`, `catalogue/items/${S.mug.id}`, 'catalogue/categories', `shops/${S.shop.id}/profile`,
    'me/baskets', 'me/saves', `shops/${S.shop.id}/items?category=none`]) {
    const res = await api.get(route);
    if (res.status() !== 200) { direct[route] = [`status ${res.status()}`]; continue; }
    direct[route] = [...allKeys(await res.json())].filter((k) => PRIVATE_KEY.test(k));
  }
  expect(Object.entries(direct).filter(([, found]) => found.length)).toEqual([]);
  await api.dispose();
  writeEvidence(`basket-orders-public-fields-${test.info().project.name}.json`, {
    inspectedPaths: paths, excluded: ['/api/v1/weesstock/* (the consented investor market: pre-existing, outside WP-C9)'],
    keysByPath: Object.fromEntries(paths.map((p) => [p, [...new Set(inspected.filter((c) => c.path.split('?')[0].replace(/[0-9a-f-]{20,}/g, '<id>') === p)
      .flatMap((c) => [...allKeys(c.body)]))].sort()])),
    directApiPrivateKeys: direct,
  });
  S.calls.push(...log);
  await context.close();
});
