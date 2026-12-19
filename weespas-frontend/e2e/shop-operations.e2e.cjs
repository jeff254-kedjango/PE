// Core shop operations (M9 / WP-C9) — the SELLER side, from signed-in browsers against the REAL services:
// the built seller console, the real Weespas API as the session authority, the real Commerce API as
// `commerce_app` on its provisioned role model, a disposable PostgreSQL (run-auth-e2e.sh with
// E2E_DOWNSTREAM=1). Nothing is mocked and no identity is invented (shop-ops-helpers.cjs).
//
// Contract: docs/commerce/shop-operations.md. What this spec shows, in the screens AND at the API:
//   (a) an Owner with TWO branches of one business sets different hours and settings on each — a change to
//       branch A does not alter branch B; "open now" is the server's evaluation;
//   (b) a product with three variants is created as a DRAFT: a signed-out visitor and another customer do
//       not see it on the shop page, the public storefront, the feed or search → published → visible →
//       withdrawn → gone;
//   (c) a stock adjustment is in the ledger with its reason and the person; a transfer A→B shows two linked
//       ledger rows; a transfer to another business's shop is refused (404 without authority there, 409
//       transfer-cross-business with it);
//   (f) a Staff member (invited by the Owner, accepted by that person through the real governance flow) is
//       refused every M9 operation — the screens offer none and the API answers 403; a Manager works only
//       within the shop of their membership; another business's Owner gets the uniform 404; a signed-out
//       visitor gets the sign-in gate and no private Commerce call;
//   suppliers are business records: managed by the Owner, refused to a shop-limited Manager, to Staff, to
//       another business and to a customer.
// Journeys (d), (e) and (g) — basket, checkout, fulfilment, public fields — are basket-orders.e2e.cjs.
//
// The detailed permission grid (OD-29) and the governance details (OD-30) are NOT decided: the spec asserts
// what the backend enforces today (the safe minimum) and that the screens label it as provisional.
const crypto = require('crypto');
const { test, expect, request } = require('@playwright/test');
const {
  DOWNSTREAM, COMMERCE, newPoint, locatedAt, commerceApi, makePerson, answer, ok, createBusiness, signInViaUi, recordCommerce,
  settled, memberCalls, expectClearOfNavbar, expectNoSidewaysScroll, clickAndWait, writeEvidence, dateIn,
} = require('./shop-ops-helpers.cjs');

test.skip(!DOWNSTREAM, 'needs commerce: run with E2E_DOWNSTREAM=1 (see run-auth-e2e.sh)');
test.describe.configure({ mode: 'serial' });

const S = { calls: [] };   // shared state of the serial scenario
const opsUrl = (shopId, tab) => `/trade/sell/shops/${encodeURIComponent(shopId)}${tab ? `/${tab}` : ''}`;
const suppliersUrl = (businessId) => `/trade/sell/businesses/${encodeURIComponent(businessId)}/suppliers`;
// The workspace's sections are links in its rail (WorkspaceShell); `name` is the section's label.
const SECTION_IDS = { Orders: 'orders', Catalogue: 'catalogue', Offers: 'offers', Stock: 'stock', Transfers: 'transfers', Money: 'money', Branch: 'branch', Hours: 'hours' };
const tab = (page, name) => page.getByTestId(`ws-nav-${SECTION_IDS[name]}`);
const panel = (page) => page.locator('#ops-tabpanel');

/** Where a customer could meet an item: the shop's public items, the single public read, the feed, search
 *  and the seller's public storefront — as answered to `api`'s person. */
async function seenBy(api, { shopId, sellerId, itemId, token, point }) {
  const items = await ok(await api.get(`shops/${shopId}/items`));
  const single = (await api.get(`catalogue/items/${itemId}`)).status();
  const feed = await ok(await api.get('feed', { params: { lat: point.lat, lng: point.lng, limit: 50 } }));
  const search = await ok(await api.get('search', { params: { q: token, lat: point.lat, lng: point.lng } }));
  const storefront = await ok(await api.get(`sellers/${sellerId}/storefront`));
  return {
    items: items.items.some((i) => i.id === itemId),
    single,
    feed: feed.items.some((i) => i.id === itemId),
    search: search.results.some((r) => r.listing_id === itemId),
    storefront: storefront.shops.some((s) => s.listings.some((l) => l.id === itemId)),
  };
}

test.beforeAll(async () => {
  for (const tag of ['owner', 'manager', 'staff', 'rival', 'customer']) S[tag] = await makePerson(`ops-${tag}`);
  S.point = newPoint();
  S.business = await createBusiness(S.owner, 'Duka', 2, S.point);   // ONE business, TWO branches
  [S.A, S.B] = S.business.shops;
  S.rivalBusiness = await createBusiness(S.rival, 'Rival', 1, newPoint());
  S.rivalShop = S.rivalBusiness.shops[0];
});

test.afterAll(async ({}, testInfo) => {      // eslint-disable-line no-empty-pattern
  for (const key of ['ownerContext', 'customerContext']) await S[key]?.close();
  // Evidence: every Commerce request the pages themselves made (the real client in the real build).
  writeEvidence(`shop-operations-browser-calls-${testInfo.project.name}.json`, S.calls);
});

// ---- scenarios ------------------------------------------------------------------------------

test('signed out: the shop-operations pages show the sign-in gate and ask Commerce nothing', async ({ page }) => {
  const log = [];
  recordCommerce(page, 'anonymous', log);
  for (const url of [opsUrl(S.A.id), opsUrl(S.A.id, 'stock'), opsUrl(S.A.id, 'orders'), suppliersUrl(S.business.id)]) {
    await page.goto(url);
    await expectClearOfNavbar(page, page.locator('.seller-console--gate').getByRole('link', { name: 'Sign in' }), 'the sign-in link');
    await expect(page.getByRole('tablist')).toHaveCount(0);
    await expect(page.getByTestId('ops-refusal')).toHaveCount(0);
  }
  expect(log).toEqual([]);
  // The API itself: no token, no answer — member, public and self routes alike.
  const anonymous = await request.newContext({ baseURL: `${COMMERCE}/api/v1/` });
  for (const route of [`shops/${S.A.id}/branch`, `shops/${S.A.id}/catalogue`, `shops/${S.A.id}/inventory`,
    `shops/${S.A.id}/inventory/ledger`, `shops/${S.A.id}/shop-orders`, `businesses/${S.business.id}/suppliers`,
    `shops/${S.A.id}/hours`, `shops/${S.A.id}/items`, 'catalogue/categories', `shops/${S.A.id}/basket`, 'me/shop-orders']) {
    expect((await anonymous.get(route)).status(), route).toBe(401);
  }
  await anonymous.dispose();
});

test('(a) the Owner sets different hours and settings on two branches; a change to branch A does not alter branch B', async ({ browser }) => {
  S.ownerContext = await browser.newContext();
  const page = S.ownerPage = await S.ownerContext.newPage();
  recordCommerce(page, 'owner', S.calls);
  await signInViaUi(page, S.owner);
  const api = await commerceApi(S.owner);

  // From the console: one entry per branch the backend lists for the Owner.
  await page.goto('/trade/sell');
  await expect(page.getByTestId('ops-nav-shop')).toHaveCount(2);
  const entry = page.locator(`[data-testid="ops-nav-shop"][data-shop-id="${S.A.id}"]`);
  await expectClearOfNavbar(page, entry, 'the "Run <shop>" entry');
  await entry.click();
  await expect(page).toHaveURL(new RegExp(`/trade/sell/shops/${S.A.id}$`));
  // The workspace opens on its Orders section; the rail names the shop and the role the backend returned.
  await expectClearOfNavbar(page, page.getByRole('heading', { level: 1, name: 'Orders' }), 'the page heading');
  await expect(page.getByTestId('shop-ops-role')).toContainText(`${S.A.name} · your role: Owner`);
  await expect(page.getByTestId('ops-provisional')).toHaveCount(0);
  await tab(page, 'Branch').click();
  await expect(page).toHaveURL(new RegExp(`/trade/sell/shops/${S.A.id}/branch$`));

  // Branch A — nothing configured yet: the server reports "unknown", which the screen does not call closed.
  await expect(page.getByTestId('open-status')).toHaveAttribute('data-state', 'unknown');
  await expect(page.getByTestId('open-status')).toContainText('Opening hours not set');
  await expect(page.getByTestId('open-status')).not.toContainText('Closed');

  // Profile and location details of A.
  await page.locator('#branch-contact').fill('0700 111 222');
  expect((await clickAndWait(page, page.getByTestId('branch-profile-save'), 'PATCH', /\/branch\/profile$/)).status()).toBe(200);
  await page.locator('#branch-floor').fill('1');
  await page.locator('#branch-unit').fill('A1');
  expect((await clickAndWait(page, page.getByTestId('branch-location-save'), 'PATCH', /\/branch\/location$/)).status()).toBe(200);

  // Settings of A: delivery on, 25 minutes.
  await page.locator('#branch-preparation').fill('25');
  await page.getByTestId('branch-delivery').check();
  expect((await clickAndWait(page, page.getByTestId('branch-settings-save'), 'PATCH', /\/settings$/)).status()).toBe(200);
  await expect(page.locator('#branch-preparation')).toHaveValue('25');
  // The backend's rule, shown in place: at least one way of receiving an order must stay offered.
  await page.getByTestId('branch-delivery').uncheck();
  await page.getByTestId('branch-collection').uncheck();
  const refused = await clickAndWait(page, page.getByTestId('branch-settings-save'), 'PATCH', /\/settings$/);
  expect(await answer(refused)).toEqual([409, 'fulfilment-method-required']);
  await expect(page.getByTestId('branch-settings-form').getByTestId('ops-refusal')).toHaveAttribute('data-code', 'fulfilment-method-required');
  await expect(page.getByTestId('branch-settings-form').getByTestId('ops-refusal')).toContainText('Not saved.');
  await expectNoSidewaysScroll(page, 'Branch');

  // Hours of A: Monday 09:00–17:00 and a Friday interval that runs past midnight; one closed date.
  await tab(page, 'Hours').click();
  await expect(page.getByTestId('hours-empty')).toBeVisible();
  const day = (d) => page.locator(`[data-testid="hours-edit-day"][data-weekday="${d}"]`);
  await day(0).getByTestId('hours-add').click();
  await page.locator('#hours-0-0-opens').fill('09:00');
  await page.locator('#hours-0-0-closes').fill('17:00');
  await day(4).getByTestId('hours-add').click();
  await page.locator('#hours-4-0-opens').fill('20:00');
  await page.locator('#hours-4-0-closes').fill('02:00');
  expect((await clickAndWait(page, page.getByTestId('hours-weekly-save'), 'PUT', /\/hours$/)).status()).toBe(200);
  const inForce = (d) => page.locator(`[data-testid="hours-day"][data-weekday="${d}"]`);
  await expect(inForce(0)).toContainText('09:00–17:00');
  await expect(inForce(4)).toContainText('20:00–02:00 (overnight, ends the next day)');   // the server's flag
  await expect(inForce(1)).toContainText('No hours');
  const holiday = dateIn(40);
  await page.locator('#exception-date').fill(holiday);
  await page.locator('#exception-note').fill('e2e holiday');
  expect((await clickAndWait(page, page.getByTestId('exception-save'), 'PUT', /\/hours\/exceptions\//)).status()).toBe(200);
  await expect(page.locator(`[data-testid="exception-row"][data-date="${holiday}"]`)).toContainText('Closed');
  // An overlap is the backend's 422, shown in place — and nothing changed.
  await day(0).getByTestId('hours-add').click();
  await page.locator('#hours-0-1-opens').fill('16:00');
  await page.locator('#hours-0-1-closes').fill('19:00');
  expect(await answer(await clickAndWait(page, page.getByTestId('hours-weekly-save'), 'PUT', /\/hours$/))).toEqual([422, 'hours-overlap']);
  await expect(page.getByTestId('hours-weekly-form').getByTestId('ops-refusal')).toHaveAttribute('data-code', 'hours-overlap');
  await expect(inForce(0)).toHaveText(/09:00–17:00$/);
  await expectNoSidewaysScroll(page, 'Hours');

  // "Open now" on the screen is the server's evaluation — whatever it is at this moment.
  const a1 = await ok(await api.get(`shops/${S.A.id}/branch`));
  expect(['open', 'closed']).toContain(a1.status.state);
  await page.reload();
  await expect(page.getByTestId('open-status')).toHaveAttribute('data-state', (await ok(await api.get(`shops/${S.A.id}/branch`))).status.state);

  // Branch B is untouched by all of that …
  const b0 = await ok(await api.get(`shops/${S.B.id}/branch`));
  expect(b0.hours).toEqual({ weekly: [], exceptions: [] });
  expect(b0.status.state).toBe('unknown');
  expect([b0.settings.collection_offered, b0.settings.delivery_offered, b0.settings.preparation_minutes]).toEqual([true, false, null]);
  expect([b0.profile.contact, b0.location.floor, b0.location.unit]).toEqual([null, null, null]);
  await page.goto(opsUrl(S.B.id, 'hours'));
  await expect(page.getByTestId('shop-ops-role')).toContainText(`${S.B.name} · your role: Owner`);
  await expect(page.getByTestId('hours-empty')).toBeVisible();
  await expect(page.getByTestId('open-status')).toHaveAttribute('data-state', 'unknown');
  await expect(page.getByTestId('exceptions-empty')).toBeVisible();

  // … and gets its own: Tuesday 10:00–14:00, 5 minutes, collection only.
  await day(1).getByTestId('hours-add').click();
  await page.locator('#hours-1-0-opens').fill('10:00');
  await page.locator('#hours-1-0-closes').fill('14:00');
  expect((await clickAndWait(page, page.getByTestId('hours-weekly-save'), 'PUT', /\/hours$/)).status()).toBe(200);
  await tab(page, 'Branch').click();
  await page.locator('#branch-preparation').fill('5');
  expect((await clickAndWait(page, page.getByTestId('branch-settings-save'), 'PATCH', /\/settings$/)).status()).toBe(200);

  // Each branch holds exactly what was set on it.
  const a = await ok(await api.get(`shops/${S.A.id}/branch`));
  const b = await ok(await api.get(`shops/${S.B.id}/branch`));
  expect(a.hours.weekly).toEqual([
    { weekday: 0, opens: '09:00', closes: '17:00', overnight: false },
    { weekday: 4, opens: '20:00', closes: '02:00', overnight: true },
  ]);
  expect(a.hours.exceptions.map((x) => [x.date, x.closed, x.note])).toEqual([[holiday, true, 'e2e holiday']]);
  expect([a.settings.collection_offered, a.settings.delivery_offered, a.settings.preparation_minutes]).toEqual([true, true, 25]);
  expect([a.profile.contact, a.location.floor, a.location.unit]).toEqual(['0700 111 222', '1', 'A1']);
  expect(b.hours.weekly).toEqual([{ weekday: 1, opens: '10:00', closes: '14:00', overnight: false }]);
  expect(b.hours.exceptions).toEqual([]);
  expect([b.settings.collection_offered, b.settings.delivery_offered, b.settings.preparation_minutes]).toEqual([true, false, 5]);
  expect([b.profile.contact, b.location.floor, b.location.unit]).toEqual([null, null, null]);
  expect([a.business_id, b.business_id]).toEqual([S.business.id, S.business.id]);

  // What any signed-in person may read of a branch: its hours, status and fulfilment — as the member view has them.
  const customer = await commerceApi(S.customer);
  const pub = await ok(await customer.get(`shops/${S.A.id}/hours`));
  expect(pub.weekly).toEqual(a.hours.weekly);
  expect(pub.fulfilment).toEqual({ collection_offered: true, delivery_offered: true, preparation_minutes: 25 });
  expect(Object.keys(pub).sort()).toEqual(['exceptions', 'fulfilment', 'shop_id', 'status', 'timezone', 'weekly']);
  await customer.dispose();
  await api.dispose();
});

test('(b) a draft with three variants is invisible to a visitor and to another customer; published → visible; withdrawn → gone', async ({ browser, page: visitor }) => {
  const page = S.ownerPage;
  const token = `kanga${crypto.randomBytes(4).toString('hex')}`;
  const title = `E2E ${token}`;
  S.title = title;

  // The Owner creates a DRAFT through the catalogue form.
  await page.goto(opsUrl(S.A.id, 'catalogue'));
  await expect(page.getByTestId('catalogue-empty')).toBeVisible();
  await page.locator('#new-item-title').fill(title);
  await page.locator('#new-item-price').fill('1200');
  await expect(page.locator('#new-item-category option').nth(1)).toBeAttached();   // the backend's category list
  await page.locator('#new-item-category').selectOption({ index: 1 });
  const created = await clickAndWait(page, page.getByTestId('catalogue-create'), 'POST', /\/catalogue\/items$/);
  expect(created.status()).toBe(201);
  const item = await created.json();
  S.item = item.id;
  expect([item.status, item.is_public, item.shop_id]).toEqual(['draft', false, S.A.id]);
  const detail = page.getByTestId('item-detail');
  await expect(detail.getByTestId('item-status')).toHaveAttribute('data-status', 'draft');
  await expect(detail.getByTestId('item-visibility')).toHaveAttribute('data-public', 'false');

  // Three variants, each with its own price and stock.
  const variants = [['S', '1200', '5'], ['M', '1300', '5'], ['L', '1400', '2']];
  for (const [name, price, stock] of variants) {
    await page.locator('#variant-name').fill(name);
    await page.locator('#variant-price').fill(price);
    await page.locator('#variant-stock').fill(stock);
    await page.locator('#variant-attributes').fill(`size: ${name}`);
    expect((await clickAndWait(page, page.getByTestId('variant-add'), 'POST', /\/variants$/)).status()).toBe(201);
    await expect(detail.getByTestId('variant-row').filter({ hasText: `size: ${name}` })).toHaveCount(1);
  }
  await expect(detail.getByTestId('variant-row')).toHaveCount(3);
  const rows = await detail.getByTestId('variant-row').evaluateAll((trs) => trs.map((tr) => [
    tr.querySelector('th').firstChild.textContent, tr.querySelector('[data-testid="variant-price"]').textContent,
    tr.querySelector('[data-testid="variant-stock"]').textContent]));
  expect(rows).toEqual([['S', 'KES 1,200', '5'], ['M', 'KES 1,300', '5'], ['L', 'KES 1,400', '2']]);
  // A second variant of the same name is the backend's 409, shown in place.
  await page.locator('#variant-name').fill('S');
  await page.locator('#variant-price').fill('1');
  expect(await answer(await clickAndWait(page, page.getByTestId('variant-add'), 'POST', /\/variants$/))).toEqual([409, 'variant-name-taken']);
  await expect(detail.getByTestId('ops-refusal')).toHaveAttribute('data-code', 'variant-name-taken');
  await expectNoSidewaysScroll(page, 'Catalogue (item with variants)');

  const where = { shopId: S.A.id, sellerId: S.A.sellerId, itemId: S.item, token, point: S.point };
  const customerApi = await commerceApi(S.customer);
  const HIDDEN = { items: false, single: 404, feed: false, search: false, storefront: false };
  const SHOWN = { items: true, single: 200, feed: true, search: true, storefront: true };

  // ---- DRAFT: not in any answer to another customer …
  expect(await seenBy(customerApi, where)).toEqual(HIDDEN);
  expect(await answer(await customerApi.put(`shops/${S.A.id}/basket/items`, { data: { listing_id: S.item, variant_id: null, quantity: 1 } })))
    .toEqual([404, 'item-not-found']);
  // … nor on that customer's screens (the shop page, the public storefront, the feed their browser loads).
  S.customerContext = await browser.newContext(locatedAt(S.point));
  const shopper = S.customerPage = await S.customerContext.newPage();
  const shopperLog = [];
  recordCommerce(shopper, 'customer', shopperLog, { bodies: true });
  await signInViaUi(shopper, S.customer);
  const looks = async () => {
    shopperLog.length = 0;
    await shopper.goto(`/trade/shops/${S.A.id}`);
    await expect(shopper.getByTestId('shop-hours')).toBeVisible();
    await expect(shopper.getByTestId('shop-item').or(shopper.getByTestId('shop-items-empty')).first()).toBeVisible();
    const onShopPage = await shopper.getByTestId('shop-item').filter({ hasText: title }).count();
    await shopper.goto(`/shop/${S.A.sellerId}`);
    await expect(shopper.getByTestId('storefront')).toBeVisible();
    // The storefront by the seller's address: the same ONE page as the shop's own address.
    // (A business with nothing on sale anywhere shows its "no shop open to customers" state there.)
    await expect(shopper.getByTestId('shop-item').or(shopper.getByTestId('shop-items-empty'))
      .or(shopper.getByTestId('storefront-catalogue-empty')).first()).toBeVisible();
    const onStorefront = await shopper.getByTestId('shop-item').filter({ hasText: title }).count();
    await shopper.goto('/trade');
    // The feed the browser asks for at ITS location (this run's point), once the location is known.
    const here = (c) => /\/api\/v1\/feed\?/.test(c.path) && c.path.includes(`lat=${S.point.lat}`) && c.status === 200;
    await expect.poll(() => shopperLog.some(here)).toBe(true);
    await settled(shopper, shopperLog);          // every feed answer of this visit, with its body
    expect(shopperLog.filter(here).every((c) => c.body && Array.isArray(c.body.items))).toBe(true);
    const inFeedAnswer = shopperLog.filter(here).some((c) => c.body.items.some((i) => i.id === S.item));
    const onFeed = await shopper.getByTestId('product-card').filter({ hasText: title }).count();
    return { onShopPage, onStorefront, inFeedAnswer, onFeed: onFeed > 0 };
  };
  expect(await looks()).toEqual({ onShopPage: 0, onStorefront: 0, inFeedAnswer: false, onFeed: false });
  // A signed-out visitor: the public storefront address makes no successful Commerce call and shows nothing of it;
  // the shop page is the sign-in gate.
  const visitorLog = [];
  recordCommerce(visitor, 'visitor', visitorLog);
  await visitor.goto(`/shop/${S.A.sellerId}`);
  await expect(visitor.getByTestId('shop-page')).toBeVisible();
  await visitor.goto(`/trade/shops/${S.A.id}`);
  await expect(visitor.getByTestId('shop-redirect-gate').getByRole('link', { name: 'Sign in' })).toBeVisible();
  expect(await visitor.locator('body').innerText()).not.toContain(title);
  expect(visitorLog.filter((c) => c.status < 400 && c.method !== 'OPTIONS')).toEqual([]);

  // ---- PUBLISH (the Owner names the action; the status is the server's) → visible everywhere.
  const published = await clickAndWait(page, detail.getByTestId('item-publish'), 'POST', /\/publish$/);
  expect(published.status()).toBe(200);
  expect((await published.json()).status).toBe('published');
  await expect(detail.getByTestId('item-status')).toHaveAttribute('data-status', 'published');
  await expect(detail.getByTestId('item-visibility')).toHaveAttribute('data-public', 'true');
  await expect(detail.getByTestId('item-publish')).toHaveCount(0);
  expect(await seenBy(customerApi, where)).toEqual(SHOWN);
  expect(await looks()).toEqual({ onShopPage: 1, onStorefront: 1, inFeedAnswer: true, onFeed: true });
  // The customer's shop page offers the three variants, each with its own price — and no quantity.
  await shopper.goto(`/trade/shops/${S.A.id}`);
  const card = shopper.getByTestId('shop-item').filter({ hasText: title });
  // One chip per variant; choosing one shows that variant's own price.
  await expect(card.getByTestId('item-variant')).toHaveText(['S', 'M', 'L']);
  for (const [v, price] of [['S', 'KES 1,200'], ['M', 'KES 1,300'], ['L', 'KES 1,400']]) {
    await card.getByTestId('item-variant').filter({ hasText: new RegExp(`^${v}$`) }).click();
    await expect(card.getByTestId('item-price')).toHaveText(price);
  }
  await expectNoSidewaysScroll(shopper, 'The customer’s shop page');

  // ---- WITHDRAW (with a reason) → gone again; nothing is deleted.
  await detail.locator('#item-withdraw-reason').fill('e2e: end of season');
  // Withdrawing asks once (ConfirmAction, since the 10b4fa9 hardening): the first press sends nothing.
  await detail.getByTestId('item-withdraw').click();
  const withdrawn = await clickAndWait(page, detail.getByTestId('item-withdraw-confirm'), 'POST', /\/withdraw$/);
  expect(withdrawn.status()).toBe(200);
  await expect(detail.getByTestId('item-status')).toHaveAttribute('data-status', 'withdrawn');
  await expect(detail.getByTestId('item-visibility')).toHaveAttribute('data-public', 'false');
  expect(await seenBy(customerApi, where)).toEqual(HIDDEN);
  expect(await looks()).toEqual({ onShopPage: 0, onStorefront: 0, inFeedAnswer: false, onFeed: false });
  // Withdrawing twice is the backend's 409.
  const ownerApi = await commerceApi(S.owner);
  expect(await answer(await ownerApi.post(`shops/${S.A.id}/catalogue/items/${S.item}/withdraw`, { data: {} }))).toEqual([409, 'not-published']);

  // The history names who did what (the Owner, "you"), with the reason.
  const events = detail.getByTestId('item-event');
  await expect.poll(() => events.evaluateAll((trs) => trs.map((tr) => tr.getAttribute('data-event')))).toEqual(
    expect.arrayContaining(['created', 'published', 'withdrawn']));
  await expect(events.filter({ hasText: 'e2e: end of season' })).toContainText('(you)');
  await expect(events.filter({ hasText: 'e2e: end of season' })).toContainText(S.owner.uuid);

  // Published again for the journeys that follow.
  expect((await clickAndWait(page, detail.getByTestId('item-publish'), 'POST', /\/publish$/)).status()).toBe(200);
  await expect(detail.getByTestId('item-status')).toHaveAttribute('data-status', 'published');
  const full = await ok(await ownerApi.get(`shops/${S.A.id}/catalogue/items/${S.item}`));
  S.variants = Object.fromEntries(full.variants.map((v) => [v.name, v.id]));
  expect(full.stock_qty).toBe(12);                       // the sum of its active variants, kept by the server
  S.calls.push(...shopperLog.map(({ body, ...rest }) => rest));
  await ownerApi.dispose();
  await customerApi.dispose();
});

test('(c) an adjustment is in the ledger with its reason and person; a transfer A→B shows two linked rows; another business is refused', async () => {
  const page = S.ownerPage;
  const api = await commerceApi(S.owner);
  const unit = (name) => `${S.item}|${S.variants[name]}`;
  const stockRow = (name) => page.locator(`[data-testid="inventory-row"][data-unit="${unit(name)}"]`);

  // Stock of branch A: one row per variant.
  await page.goto(opsUrl(S.A.id, 'stock'));
  await expect(page.getByTestId('inventory-row')).toHaveCount(3);
  await expect(stockRow('S').getByTestId('inventory-qty')).toHaveText('5');

  // Two units of S were damaged.
  await page.locator('#adjust-unit').selectOption(unit('S'));
  await page.locator('#adjust-reason').selectOption('damaged');
  await page.locator('#adjust-amount').fill('-2');
  await page.locator('#adjust-note').fill('e2e: crate fell');
  const adjusted = await clickAndWait(page, page.getByTestId('adjust-submit'), 'POST', /\/inventory\/adjustments$/);
  expect(adjusted.status()).toBe(201);
  const key = adjusted.request().headers()['idempotency-key'];
  expect(key, 'the page sent an Idempotency-Key').toBeTruthy();
  const { entry } = await adjusted.json();
  expect([entry.delta, entry.balance_after, entry.reason, entry.actor_user_uuid, entry.actor_kind]).toEqual([-2, 3, 'damaged', S.owner.uuid, 'owner']);
  await expect(stockRow('S').getByTestId('inventory-qty')).toHaveText('3');
  const row = page.locator(`[data-testid="ledger-row"][data-entry-id="${entry.id}"]`);
  await expect(row).toHaveAttribute('data-reason', 'damaged');
  await expect(row).toContainText('Damaged');                         // the reason
  await expect(row.getByTestId('ledger-actor')).toContainText('Owner'); // the person …
  await expect(row.getByTestId('ledger-actor')).toContainText(S.owner.uuid);
  await expect(row.getByTestId('ledger-actor')).toContainText('(you)');
  await expect(row.getByTestId('ledger-delta')).toHaveText('-2');
  await expect(row.getByTestId('ledger-balance')).toHaveText('3');
  await expect(row).toContainText('e2e: crate fell');
  await expect(row.locator('td').first()).not.toHaveText('—');          // … and the time
  // The same key again writes nothing (the first result is returned); no key is refused.
  const body = { listing_id: S.item, variant_id: S.variants.S, delta: -2, reason: 'damaged', note: 'e2e: crate fell' };
  const replay = await api.post(`shops/${S.A.id}/inventory/adjustments`, { data: body, headers: { 'Idempotency-Key': key } });
  expect(replay.status()).toBe(200);
  expect((await replay.json()).entry.id).toBe(entry.id);
  expect(await answer(await api.post(`shops/${S.A.id}/inventory/adjustments`, { data: body }))).toEqual([422, 'idempotency-key-required']);

  // Taking out more than there is: refused with the backend's answer, nothing written.
  await page.locator('#adjust-unit').selectOption(unit('S'));
  await page.locator('#adjust-reason').selectOption('lost');
  await page.locator('#adjust-amount').fill('-99');
  expect(await answer(await clickAndWait(page, page.getByTestId('adjust-submit'), 'POST', /\/inventory\/adjustments$/))).toEqual([409, 'insufficient-stock']);
  await expect(page.getByTestId('adjust-form').getByTestId('ops-refusal')).toHaveAttribute('data-code', 'insufficient-stock');
  await expect(page.getByTestId('adjust-form').getByTestId('ops-refusal')).toContainText('Not recorded.');
  await expect(stockRow('S').getByTestId('inventory-qty')).toHaveText('3');
  const ledgerS = await ok(await api.get(`shops/${S.A.id}/inventory/ledger`, { params: { variant_id: S.variants.S, listing_id: S.item } }));
  expect(ledgerS.entries.map((e) => [e.reason, e.delta, e.balance_after])).toEqual([['damaged', -2, 3], ['opening_balance', 5, 5]]);
  await expectNoSidewaysScroll(page, 'Stock and ledger');

  // Branch B has its own catalogue row to receive stock (a draft there is enough).
  const there = await ok(await api.post(`shops/${S.B.id}/catalogue/items`, { data: { title: `${S.title} (B)`, price_cents: 120000, stock_qty: 0 } }), 201);
  // And the other business has an item too — it must never be reachable from here.
  const rivalApi = await commerceApi(S.rival);
  const foreign = await ok(await rivalApi.post(`shops/${S.rivalShop.id}/catalogue/items`, { data: { title: 'Rival item', price_cents: 5000, stock_qty: 0 } }), 201);

  // Transfer two M from A to B.
  await tab(page, 'Transfers').click();
  await expect(page.getByTestId('transfers-empty')).toBeVisible();
  // The destination list is the same business's other branch — nothing else.
  await expect(page.locator('#transfer-shop option')).toHaveText(['Choose…', S.B.name]);
  await page.locator('#transfer-from').selectOption(unit('M'));
  await page.locator('#transfer-shop').selectOption(S.B.id);
  await expect(page.locator('#transfer-to option')).toHaveCount(2);
  await page.locator('#transfer-to').selectOption(`${there.id}|`);
  await page.locator('#transfer-quantity').fill('2');
  await page.locator('#transfer-note').fill('e2e: restock B');
  const moved = await clickAndWait(page, page.getByTestId('transfer-submit'), 'POST', /\/inventory\/transfers$/);
  expect(moved.status()).toBe(201);
  expect(moved.request().headers()['idempotency-key']).toBeTruthy();
  const transfer = await moved.json();
  expect([transfer.from_shop_id, transfer.to_shop_id, transfer.quantity, transfer.actor_user_uuid]).toEqual([S.A.id, S.B.id, 2, S.owner.uuid]);

  // Both ledger sides, as the backend returned them: linked by the transfer id, the same person.
  const shown = page.locator(`[data-testid="transfer-row"][data-transfer-id="${transfer.id}"]`);
  await expect(shown).toHaveAttribute('data-direction', 'out');
  await expect(shown).toContainText(`${S.A.name} → ${S.B.name}`);
  await expect(shown).toContainText('(you)');
  await expect(shown).toContainText('e2e: restock B');
  const sides = await shown.getByTestId('transfer-entry').evaluateAll((lis) => lis.map((li) => [
    li.getAttribute('data-reason'), li.getAttribute('data-shop'), li.getAttribute('data-reference'), li.textContent.replace(/\s+/g, ' ').trim()]));
  expect(sides).toEqual([
    ['transfer_out', S.A.id, transfer.id, `Transfer out · ${S.A.name} · -2 → balance 3`],
    ['transfer_in', S.B.id, transfer.id, `Transfer in · ${S.B.name} · +2 → balance 2`],
  ]);
  expect(transfer.entries.map((e) => [e.reason, e.shop_id, e.delta, e.balance_after, e.reference_type, e.reference_id, e.actor_user_uuid])).toEqual([
    ['transfer_out', S.A.id, -2, 3, 'transfer', transfer.id, S.owner.uuid],
    ['transfer_in', S.B.id, 2, 2, 'transfer', transfer.id, S.owner.uuid],
  ]);
  await expectNoSidewaysScroll(page, 'Transfers');
  // The destination branch shows the same transfer coming in, and its ledger has the `transfer_in` row.
  await page.goto(opsUrl(S.B.id, 'transfers'));
  await expect(page.locator(`[data-testid="transfer-row"][data-transfer-id="${transfer.id}"]`)).toHaveAttribute('data-direction', 'in');
  await expect(page.locator(`[data-testid="transfer-row"][data-transfer-id="${transfer.id}"]`).getByTestId('transfer-entry')).toHaveCount(2);
  await tab(page, 'Stock').click();
  const incoming = page.getByTestId('ledger-row').filter({ hasText: transfer.id });
  await expect(incoming).toHaveAttribute('data-reason', 'transfer_in');
  await expect(incoming.getByTestId('ledger-delta')).toHaveText('+2');

  // Another business's shop: refused. Without authority there it is the uniform 404 …
  const cross = {
    from: { listing_id: S.item, variant_id: S.variants.M },
    to: { shop_id: S.rivalShop.id, listing_id: foreign.id, variant_id: null }, quantity: 1,
  };
  const idem = () => ({ 'Idempotency-Key': crypto.randomUUID() });
  expect(await answer(await api.post(`shops/${S.A.id}/inventory/transfers`, { data: cross, headers: idem() }))).toEqual([404, 'not-found']);
  // … and WITH authority in both businesses (the rival's Owner makes this person their Manager) it is still
  // refused: stock never crosses a business.
  const invited = await ok(await rivalApi.post(`businesses/${S.rivalBusiness.id}/invitations`, { data: { invitee_user_uuid: S.owner.uuid, role: 'manager' } }), 201);
  const membership = await ok(await api.post(`me/invitations/${invited.invitation_id}/accept`), 201);
  expect((await ok(await api.get(`shops/${S.rivalShop.id}/permissions/mine`))).permissions['inventory.transfer.manage']).toBe('allowed');
  expect(await answer(await api.post(`shops/${S.A.id}/inventory/transfers`, { data: cross, headers: idem() }))).toEqual([409, 'transfer-cross-business']);
  await ok(await rivalApi.post(`businesses/${S.rivalBusiness.id}/members/${membership.membership_id}/revoke`, { data: { reason: 'e2e: check done' } }));
  // The same shop, and more than there is: refused too. Nothing moved in any of these.
  expect(await answer(await api.post(`shops/${S.A.id}/inventory/transfers`, {
    data: { ...cross, to: { shop_id: S.A.id, listing_id: S.item, variant_id: S.variants.L } }, headers: idem() }))).toEqual([409, 'transfer-same-shop']);
  expect(await answer(await api.post(`shops/${S.A.id}/inventory/transfers`, {
    data: { ...cross, to: { shop_id: S.B.id, listing_id: there.id, variant_id: null }, quantity: 50 }, headers: idem() }))).toEqual([409, 'insufficient-stock']);
  const stock = await ok(await api.get(`shops/${S.A.id}/inventory`));
  expect(Object.fromEntries(stock.items.map((u) => [u.variant_name, u.stock_qty]))).toEqual({ S: 3, M: 3, L: 2 });
  expect((await ok(await rivalApi.get(`shops/${S.rivalShop.id}/inventory/ledger`))).entries.filter((e) => e.reason.startsWith('transfer'))).toEqual([]);
  S.thereItem = there.id;
  await rivalApi.dispose();
  await api.dispose();
});

test('suppliers are business records: the Owner manages them; they are refused to a customer and to another business', async () => {
  const page = S.ownerPage;
  await page.goto('/trade/sell');
  await page.getByTestId('ops-nav-suppliers').first().click();
  await expect(page).toHaveURL(new RegExp(`/trade/sell/businesses/${S.business.id}/suppliers$`));
  await expectClearOfNavbar(page, page.getByRole('heading', { level: 1, name: 'Suppliers' }), 'the page heading');
  await expect(page.getByTestId('suppliers-role')).toContainText(`${S.business.name} · your role: Owner`);
  await expect(page.getByTestId('suppliers-empty')).toBeVisible();

  const name = `Fresh Farms ${crypto.randomBytes(2).toString('hex')}`;
  await page.locator('#supplier-name').fill(name);
  await page.locator('#supplier-phone').fill('0711 000 111');
  const created = await clickAndWait(page, page.getByTestId('supplier-create'), 'POST', /\/suppliers$/);
  expect(created.status()).toBe(201);
  const supplier = await created.json();
  await expect(page.getByTestId('supplier-row')).toHaveCount(1);
  // The same name again (case-insensitive) is the backend's 409, shown in place.
  await page.locator('#supplier-name').fill(name.toUpperCase());
  expect(await answer(await clickAndWait(page, page.getByTestId('supplier-create'), 'POST', /\/suppliers$/))).toEqual([409, 'supplier-name-taken']);
  await expect(page.getByTestId('supplier-form').getByTestId('ops-refusal')).toHaveAttribute('data-code', 'supplier-name-taken');
  await expect(page.getByTestId('supplier-row')).toHaveCount(1);

  // What the supplier charges for one variant.
  await page.getByTestId('supplier-open').click();
  await expect(page.getByTestId('supplier-prices-empty')).toBeVisible();
  await page.locator('#supplier-price-shop').selectOption(S.A.id);
  await expect(page.locator('#supplier-price-unit option')).toHaveCount(4);
  await page.locator('#supplier-price-unit').selectOption(`${S.item}|${S.variants.L}`);
  await page.locator('#supplier-price-cost').fill('350');
  expect((await clickAndWait(page, page.getByTestId('supplier-price-save'), 'PUT', /\/prices$/)).status()).toBe(200);
  await expect(page.getByTestId('supplier-price-row')).toHaveCount(1);
  await expect(page.getByTestId('supplier-price-row')).toContainText('KES 350');
  await expectNoSidewaysScroll(page, 'Suppliers');

  // Goods received from that supplier: the Stock form offers the business's suppliers to its Owner.
  await page.goto(opsUrl(S.A.id, 'stock'));
  await page.locator('#adjust-unit').selectOption(`${S.item}|${S.variants.L}`);
  await page.locator('#adjust-reason').selectOption('received');
  await page.locator('#adjust-supplier').selectOption(supplier.id);
  await page.locator('#adjust-amount').fill('3');
  const received = await clickAndWait(page, page.getByTestId('adjust-submit'), 'POST', /\/inventory\/adjustments$/);
  expect(received.status()).toBe(201);
  expect(received.request().postDataJSON()).toMatchObject({ reason: 'received', delta: 3, supplier_id: supplier.id });
  expect((await received.json()).stock_qty).toBe(5);

  // Private to the business: a customer and another business's Owner get the uniform 404.
  const s = `businesses/${S.business.id}/suppliers`;
  for (const who of ['customer', 'rival']) {
    const api = await commerceApi(S[who]);
    expect(await answer(await api.get(s)), `${who} list`).toEqual([404, 'not-found']);
    expect(await answer(await api.get(`${s}/${supplier.id}`)), `${who} read`).toEqual([404, 'not-found']);
    expect(await answer(await api.post(s, { data: { name: 'x' } })), `${who} create`).toEqual([404, 'not-found']);
    await api.dispose();
  }
  S.supplier = supplier.id;
});

test('offers: the Owner creates one through the form; the customer’s price is the server’s; ending it restores the list price', async () => {
  const page = S.ownerPage;
  const customer = await commerceApi(S.customer);
  const priceOfS = async () => {
    const items = await ok(await customer.get(`shops/${S.A.id}/items`));
    const v = items.items.find((i) => i.id === S.item).variants.find((x) => x.name === 'S');
    return [v.price_cents, v.effective_price_cents, v.offer?.name ?? null, v.offer?.percent_off ?? null];
  };
  expect(await priceOfS()).toEqual([120000, 120000, null, null]);

  await page.goto(opsUrl(S.A.id, 'offers'));
  await expect(page.getByTestId('offers-empty')).toBeVisible();
  const name = `E2E ten percent ${crypto.randomBytes(2).toString('hex')}`;
  await page.locator('#offer-name').fill(name);
  await page.locator('#offer-value').fill('10');
  await page.locator('#offer-scope').selectOption(`${S.item}|${S.variants.S}`);       // one variant
  await page.locator('#offer-ends').fill(`${dateIn(2)}T12:00`);
  const created = await clickAndWait(page, page.getByTestId('offer-create'), 'POST', /\/offers$/);
  expect(created.status()).toBe(201);
  const offer = await created.json();
  expect([offer.kind, offer.percent_off, offer.scope, offer.listing_id, offer.variant_id, offer.state, offer.created_by])
    .toEqual(['percent', 10, 'variant', S.item, S.variants.S, 'active', S.owner.uuid]);
  const row = page.getByTestId('offer-row');
  await expect(row).toHaveCount(1);
  await expect(row).toHaveAttribute('data-state', 'active');                            // the server's state
  await expect(row).toContainText(name);
  await expect(row).toContainText('10% off');
  await expect(row).toContainText(`${S.title} — S`);
  await expect(row).toContainText('(you)');
  await expectNoSidewaysScroll(page, 'Offers');

  // The customer's price of that variant is the server's computation — and only that variant's.
  expect(await priceOfS()).toEqual([120000, 108000, name, 10]);
  const shopper = S.customerPage;
  await shopper.goto(`/trade/shops/${S.A.id}`);
  const card = shopper.getByTestId('shop-item').filter({ hasText: S.title });
  await expect(card.getByTestId('item-variant')).toHaveText(['S', 'M', 'L']);
  await card.locator(`[data-testid="item-variant"][data-variant-id="${S.variants.M}"]`).click();
  await expect(card.getByTestId('item-price')).toHaveText('KES 1,300');
  await card.locator(`[data-testid="item-variant"][data-variant-id="${S.variants.S}"]`).click();
  await expect(card.getByTestId('item-price')).toHaveText('KES 1,080 KES 1,200');
  await expect(card.getByTestId('item-offer')).toContainText(name);

  // Ended by the Owner: the state is the server's, and the list price is back.
  await row.getByTestId('offer-end').click();                                 // ConfirmAction: asks once first
  expect((await clickAndWait(page, row.getByTestId('offer-end-confirm'), 'POST', /\/offers\/[^/]+\/end$/)).status()).toBe(200);
  await expect(row).toHaveAttribute('data-state', 'ended');
  await expect(row.getByTestId('offer-end')).toHaveCount(0);
  expect(await priceOfS()).toEqual([120000, 120000, null, null]);
  await customer.dispose();
});

test('(f) Staff are refused every M9 operation — the screens offer none, the API answers 403', async ({ browser }) => {
  // The Owner invites through the real governance routes; only the invited person can accept — in their browser.
  const owner = await commerceApi(S.owner);
  const profile = (await ok(await owner.get('permissions/catalogue'))).duty_profiles[0].key;
  const b = `businesses/${S.business.id}`;
  await ok(await owner.post(`${b}/invitations`, { data: { invitee_user_uuid: S.staff.uuid, role: 'staff', duty_profile: profile } }), 201);
  S.managerInvitation = (await ok(await owner.post(`${b}/invitations`, { data: { invitee_user_uuid: S.manager.uuid, role: 'manager', shop_id: S.A.id } }), 201)).invitation_id;
  await owner.dispose();

  const context = await browser.newContext();
  const page = await context.newPage();
  const log = [];
  recordCommerce(page, 'staff', log);
  await signInViaUi(page, S.staff);
  await page.goto('/trade/sell/team');
  const [accepted] = await Promise.all([
    page.waitForResponse((r) => /\/me\/invitations\/[^/]+\/accept$/.test(r.url())),
    page.getByTestId('my-invitation-accept').click(),
  ]);
  expect(accepted.status()).toBe(201);
  await expect(page.getByTestId('my-role')).toHaveAttribute('data-role', 'staff');

  // The backend's introspection for this person, now: Staff, every M9 permission denied (the safe minimum).
  const api = await commerceApi(S.staff);
  const mine = await ok(await api.get(`shops/${S.A.id}/permissions/mine`));
  expect(mine.role).toBe('staff');
  expect(mine.policy).toMatch(/^safe-minimum/);
  const M9 = ['shop_profile.storefront.read', 'shop_profile.profile.update', 'shop_profile.location.update', 'shop_profile.settings.manage',
    'shop_profile.hours.manage', 'catalogue.listing.create', 'catalogue.listing.update', 'catalogue.publish', 'catalogue.variant.manage',
    'catalogue.discount.manage', 'inventory.stock.read', 'inventory.stock.adjust', 'inventory.transfer.manage', 'inventory.supplier.manage',
    'sales.basket.manage', 'sales.order.read', 'sales.fulfilment.update', 'sales.order.cancel'];
  for (const p of M9) expect(mine.permissions[p], p).toBe('denied');

  // The screens: reachable from the console (the backend lists the shops), and on every tab the service's
  // answer is shown — no form, no button, no field — and NO member route is asked. Forging a role in
  // localStorage and in the address changes nothing.
  await page.goto('/trade/sell');
  await expect(page.getByTestId('ops-nav-shop')).toHaveCount(2);
  await page.locator(`[data-testid="ops-nav-shop"][data-shop-id="${S.A.id}"]`).click();
  await expect(page.getByTestId('shop-ops-role')).toContainText('your role: Staff');
  for (const forge of [false, true]) {
    if (forge) {
      await page.evaluate(() => {
        const user = JSON.parse(window.localStorage.getItem('weespas_user') || '{}');
        window.localStorage.setItem('weespas_user', JSON.stringify({ ...user, role: 'admin', business_role: 'owner' }));
        window.localStorage.setItem('role', 'owner');
      });
    }
    for (const name of ['branch', 'hours', 'catalogue', 'offers', 'stock', 'transfers', 'orders']) {
      await page.goto(`${opsUrl(S.A.id, name)}${forge ? '?role=owner&as=owner' : ''}`);
      await expect(page.getByTestId('shop-ops-role')).toContainText('your role: Staff');
      // Provisional, said as such — not as policy.
      await expect(page.getByTestId('ops-provisional')).toContainText('has not been decided yet (awaiting the Project Owner’s decision)');
      await expect(page.getByTestId('ops-provisional')).toContainText('the service currently refuses shop operations to Staff');
      await expect(panel(page).getByTestId('ops-not-allowed').first()).toContainText('your role here (Staff) does not include');
      await expect(panel(page).locator('form, button, input, select, textarea, table')).toHaveCount(0);
    }
    await page.goto(`${suppliersUrl(S.business.id)}${forge ? '?role=owner' : ''}`);
    await expect(page.getByTestId('ops-not-allowed')).toHaveAttribute('data-permission', 'inventory.supplier.manage');
    await expect(page.getByTestId('suppliers-panel')).toHaveCount(0);
  }
  await expectNoSidewaysScroll(page, 'A Staff member’s shop page');
  expect(memberCalls(log, 'staff')).toEqual([]);

  // And the backend itself refuses each operation to a Staff member: 403 permission-denied.
  const s = `shops/${S.A.id}`;
  const i = `${s}/catalogue/items/${S.item}`;
  const o = `${s}/shop-orders/${crypto.randomUUID()}`;
  const idem = { 'Idempotency-Key': crypto.randomUUID() };
  const offerBody = { name: 'x', kind: 'percent', percent_off: 5, ends_at: new Date(Date.now() + 3_600_000).toISOString() };
  const refused = [
    ['GET', `${s}/branch`], ['PATCH', `${s}/branch/profile`, { contact: 'x' }], ['PATCH', `${s}/branch/location`, { floor: '9' }],
    ['PATCH', `${s}/settings`, { preparation_minutes: 1 }], ['PUT', `${s}/hours`, { weekly: [] }],
    ['PUT', `${s}/hours/exceptions/${dateIn(50)}`, { closed: true }], ['DELETE', `${s}/hours/exceptions/${dateIn(40)}`],
    ['GET', `${s}/catalogue`], ['POST', `${s}/catalogue/items`, { title: 'x', price_cents: 100 }], ['GET', i],
    ['PATCH', i, { title: 'y' }], ['POST', `${i}/publish`, {}], ['POST', `${i}/withdraw`, {}],
    ['POST', `${i}/variants`, { name: 'XL', price_cents: 100 }], ['PATCH', `${i}/variants/${S.variants.S}`, { price_cents: 1 }],
    ['DELETE', `${i}/variants/${S.variants.S}`],
    ['GET', `${s}/offers`], ['POST', `${s}/offers`, offerBody],
    ['GET', `${s}/inventory`], ['GET', `${s}/inventory/ledger`],
    ['POST', `${s}/inventory/adjustments`, { listing_id: S.item, variant_id: S.variants.S, delta: 1, reason: 'found' }, idem],
    ['GET', `${s}/inventory/transfers`],
    ['POST', `${s}/inventory/transfers`, { from: { listing_id: S.item, variant_id: S.variants.S }, to: { shop_id: S.B.id, listing_id: S.thereItem, variant_id: null }, quantity: 1 }, idem],
    ['GET', `${b}/suppliers`], ['POST', `${b}/suppliers`, { name: 'x' }], ['GET', `${b}/suppliers/${S.supplier}`],
    ['PATCH', `${b}/suppliers/${S.supplier}`, { notes: 'x' }],
    ['GET', `${s}/baskets`], ['GET', `${s}/shop-orders`], ['GET', o],
    ['POST', `${o}/fulfilment`, { to: 'accepted' }], ['POST', `${o}/cancel`, { reason: 'because' }], ['POST', `${o}/notes`, { note: 'x' }],
  ];
  const answers = [];
  for (const [method, route, data, headers] of refused) {
    const res = await api.fetch(route, { method, ...(data !== undefined ? { data } : {}), ...(headers ? { headers } : {}) });
    answers.push([`${method} ${route.replace(/[0-9a-f-]{20,}/g, '<id>')}`, ...(await answer(res))]);
  }
  expect(answers.filter(([, status, code]) => status !== 403 || code !== 'permission-denied')).toEqual([]);
  expect(answers).toHaveLength(refused.length);
  // Nothing of that happened: the stock and the item are as they were.
  const ownerApi = await commerceApi(S.owner);
  const stock = await ok(await ownerApi.get(`${s}/inventory`));
  expect(Object.fromEntries(stock.items.map((u) => [u.variant_name, u.stock_qty]))).toEqual({ S: 3, M: 3, L: 5 });
  // What a Staff member may still read is what any signed-in person may: the public hours and items.
  expect((await api.get(`${s}/hours`)).status()).toBe(200);
  expect((await api.get(`${s}/items`)).status()).toBe(200);
  await ownerApi.dispose();
  await api.dispose();
  writeEvidence(`shop-operations-staff-refusals-${test.info().project.name}.json`, answers);
  S.calls.push(...log);
  await context.close();
});

test('(f) a Manager works only within the shop of their membership', async ({ browser }) => {
  const api = await commerceApi(S.manager);
  const membership = await ok(await api.post(`me/invitations/${S.managerInvitation}/accept`), 201);
  expect([membership.role, membership.shop_id, membership.state]).toEqual(['manager', S.A.id, 'active']);

  const context = await browser.newContext();
  const page = await context.newPage();
  const log = [];
  recordCommerce(page, 'manager', log);
  await signInViaUi(page, S.manager);

  // The console lists the one shop of the membership; suppliers (business records) are not offered.
  await page.goto('/trade/sell');
  await expect(page.getByTestId('ops-nav-shop')).toHaveCount(1);
  await expect(page.getByTestId('ops-nav-shop')).toHaveAttribute('data-shop-id', S.A.id);
  await expect(page.getByTestId('ops-nav-suppliers')).toHaveCount(0);
  await page.getByTestId('ops-nav-shop').click();
  await expect(page.getByTestId('shop-ops-role')).toContainText(`${S.A.name} · your role: Manager`);
  await expect(page.getByTestId('ops-provisional')).toContainText('awaiting the Project Owner’s decision');
  await expect(page.getByTestId('ops-provisional')).not.toContainText('refuses shop operations to Staff');

  // Within the shop: a real operation, recorded under the Manager's own name.
  await tab(page, 'Stock').click();
  await page.locator('#adjust-unit').selectOption(`${S.item}|${S.variants.S}`);
  await page.locator('#adjust-reason').selectOption('found');
  await page.locator('#adjust-amount').fill('1');
  await expect(page.locator('#adjust-supplier')).toHaveCount(0);
  const found = await clickAndWait(page, page.getByTestId('adjust-submit'), 'POST', /\/inventory\/adjustments$/);
  expect(found.status()).toBe(201);
  const { entry } = await found.json();
  expect([entry.actor_user_uuid, entry.actor_kind, entry.balance_after]).toEqual([S.manager.uuid, 'manager', 4]);
  const row = page.locator(`[data-testid="ledger-row"][data-entry-id="${entry.id}"]`);
  await expect(row.getByTestId('ledger-actor')).toContainText('Manager');
  await expect(row.getByTestId('ledger-actor')).toContainText('(you)');
  // Hours of their shop: allowed.
  await tab(page, 'Hours').click();
  await expect(page.getByTestId('hours-weekly-form')).toBeVisible();
  // No other branch is listed for them, so there is nowhere to transfer to.
  await tab(page, 'Transfers').click();
  await expect(page.getByTestId('transfer-no-destination')).toBeVisible();
  await expect(page.getByTestId('transfer-form')).toHaveCount(0);

  // Outside the scope — the other branch of the SAME business: the uniform 404 is the page.
  for (const name of [undefined, 'stock', 'orders']) {
    await page.goto(opsUrl(S.B.id, name));
    await expect(page.getByTestId('ops-refusal')).toHaveAttribute('data-code', 'not-found');
    await expect(page.getByTestId('ops-refusal')).toContainText('This page cannot be shown.');
    await expect(page.getByRole('tablist')).toHaveCount(0);
    expect(await page.locator('body').innerText()).not.toContain(S.B.name);
  }
  const forB = log.filter((c) => c.path.includes(`/shops/${S.B.id}/`));
  expect(forB.length).toBeGreaterThan(0);
  expect(forB.every((c) => c.status === 404 && c.path.endsWith('/permissions/mine'))).toBe(true);
  // Suppliers by typing the address: refused — nothing of them is shown.
  await page.goto(suppliersUrl(S.business.id));
  await expect(page.getByRole('alert').first()).toBeVisible();
  await expect(page.getByTestId('suppliers-table')).toHaveCount(0);
  await expect(page.getByTestId('supplier-form')).toHaveCount(0);
  expect(log.filter((c) => /\/suppliers\b/.test(c.path) && c.status < 400)).toEqual([]);

  // The backend, directly.
  const sB = `shops/${S.B.id}`;
  for (const route of [`${sB}/branch`, `${sB}/catalogue`, `${sB}/inventory`, `${sB}/inventory/ledger`, `${sB}/shop-orders`, `${sB}/permissions/mine`]) {
    expect(await answer(await api.get(route)), route).toEqual([404, 'not-found']);
  }
  expect(await answer(await api.patch(`${sB}/settings`, { data: { preparation_minutes: 99 } }))).toEqual([404, 'not-found']);
  // A transfer needs authority in the destination too.
  expect(await answer(await api.post(`shops/${S.A.id}/inventory/transfers`, {
    data: { from: { listing_id: S.item, variant_id: S.variants.S }, to: { shop_id: S.B.id, listing_id: S.thereItem, variant_id: null }, quantity: 1 },
    headers: { 'Idempotency-Key': crypto.randomUUID() } }))).toEqual([404, 'not-found']);
  // Suppliers need a business-wide membership.
  const suppliers = await api.get(`businesses/${S.business.id}/suppliers`);
  expect(suppliers.status()).toBe(403);
  expect((await suppliers.json()).detail).toMatchObject({ code: 'permission-denied', reason: 'business-wide-membership-required' });
  // Branch B's settings are as the Owner left them.
  const owner = await commerceApi(S.owner);
  expect((await ok(await owner.get(`${sB}/branch`))).settings.preparation_minutes).toBe(5);
  await owner.dispose();
  await api.dispose();
  S.calls.push(...log);
  await context.close();
});

test('(f) another business’s Owner: the uniform 404 for every M9 route — in the browser and at the API', async ({ browser }) => {
  const context = await browser.newContext();
  const page = await context.newPage();
  const log = [];
  recordCommerce(page, 'rival', log);
  await signInViaUi(page, S.rival);

  // Their own shop works (they ARE an Owner) …
  await page.goto(opsUrl(S.rivalShop.id));
  await expect(page.getByTestId('shop-ops-role')).toContainText('your role: Owner');
  await expect(page.getByTestId('ops-section-orders')).toBeVisible();          // the workspace opens on Orders

  // … and the other tenant's addresses are the backend's refusal: no tabs, no rows, no names, no ids.
  for (const url of [opsUrl(S.A.id), opsUrl(S.A.id, 'catalogue'), opsUrl(S.A.id, 'stock'), opsUrl(S.A.id, 'transfers'),
    opsUrl(S.A.id, 'orders'), opsUrl(S.B.id, 'hours'), suppliersUrl(S.business.id)]) {
    await page.goto(url);
    const refusal = page.getByTestId('ops-refusal');
    await expect(refusal).toHaveAttribute('data-code', 'not-found');
    await expect(refusal).toContainText('This page cannot be shown.');
    await expect(page.getByRole('tablist')).toHaveCount(0);
    await expect(page.locator('.team table, .team form')).toHaveCount(0);
    const text = await page.locator('body').innerText();
    for (const secret of [S.business.name, S.title, S.owner.uuid, S.manager.uuid]) expect(text, url).not.toContain(secret);
  }
  // The pages asked only for the introspection of that tenant, and were refused.
  const foreign = log.filter((c) => c.path.includes(S.business.id) || c.path.includes(`/shops/${S.A.id}/`) || c.path.includes(`/shops/${S.B.id}/`));
  expect(foreign.length).toBeGreaterThan(0);
  expect(foreign.every((c) => c.status === 404 && c.path.endsWith('/permissions/mine'))).toBe(true);
  S.calls.push(...log);
  await context.close();

  const api = await commerceApi(S.rival);
  const s = `shops/${S.A.id}`;
  const i = `${s}/catalogue/items/${S.item}`;
  const b = `businesses/${S.business.id}`;
  const o = `${s}/shop-orders/${crypto.randomUUID()}`;
  const idem = { 'Idempotency-Key': crypto.randomUUID() };
  const refused = [
    ['GET', `${s}/branch`], ['PATCH', `${s}/branch/profile`, { contact: 'x' }], ['PATCH', `${s}/settings`, { preparation_minutes: 1 }],
    ['PUT', `${s}/hours`, { weekly: [] }], ['GET', `${s}/catalogue`], ['POST', `${s}/catalogue/items`, { title: 'x', price_cents: 100 }],
    ['GET', i], ['PATCH', i, { title: 'y' }], ['POST', `${i}/publish`, {}], ['POST', `${i}/withdraw`, {}],
    ['POST', `${i}/variants`, { name: 'XL', price_cents: 100 }], ['GET', `${s}/offers`], ['GET', `${s}/inventory`], ['GET', `${s}/inventory/ledger`],
    ['POST', `${s}/inventory/adjustments`, { listing_id: S.item, variant_id: S.variants.S, delta: 1, reason: 'found' }, idem],
    ['GET', `${s}/inventory/transfers`], ['GET', `${b}/suppliers`], ['POST', `${b}/suppliers`, { name: 'x' }],
    ['GET', `${s}/baskets`], ['GET', `${s}/shop-orders`], ['GET', o], ['POST', `${o}/fulfilment`, { to: 'accepted' }],
    ['POST', `${o}/cancel`, { reason: 'because' }],
  ];
  for (const [method, route, data, headers] of refused) {
    const res = await api.fetch(route, { method, ...(data !== undefined ? { data } : {}), ...(headers ? { headers } : {}) });
    expect(await answer(res), `${method} ${route}`).toEqual([404, 'not-found']);
  }
  // A tenant named in the BODY is not trusted either: their own shop as the source, the other business's
  // item as the thing to move or to price.
  expect(await answer(await api.post(`shops/${S.rivalShop.id}/inventory/adjustments`,
    { data: { listing_id: S.item, variant_id: S.variants.S, delta: -1, reason: 'lost' }, headers: { 'Idempotency-Key': crypto.randomUUID() } })))
    .toEqual([404, 'item-not-found']);
  expect(await answer(await api.post(`shops/${S.rivalShop.id}/offers`,
    { data: { name: 'x', kind: 'percent', percent_off: 90, listing_id: S.item, ends_at: new Date(Date.now() + 3_600_000).toISOString() } })))
    .toEqual([404, 'item-not-found']);
  await api.dispose();
});

test('the Owner’s screens made no refused request beyond the refusals asserted above', async () => {
  // Every WP-C9 request the Owner's pages made was answered 2xx, except the five refusals each scenario
  // asserted where it happened (settings, hours overlap, variant name, oversell, supplier name).
  const refused = S.calls.filter((c) => c.who === 'owner' && c.status >= 400).map((c) => `${c.method} ${c.status} ${c.path.replace(/[0-9a-f-]{20,}/g, '<id>')}`);
  expect(refused.sort()).toEqual([
    'PATCH 409 /api/v1/shops/<id>/settings',
    'POST 409 /api/v1/businesses/<id>/suppliers',
    'POST 409 /api/v1/shops/<id>/catalogue/items/<id>/variants',
    'POST 409 /api/v1/shops/<id>/inventory/adjustments',
    'PUT 422 /api/v1/shops/<id>/hours',
  ]);
  // Every stock-moving request of the pages carried an Idempotency-Key.
  const moving = S.calls.filter((c) => c.method === 'POST' && /\/inventory\/(adjustments|transfers)$/.test(c.path));
  expect(moving.length).toBeGreaterThanOrEqual(5);
  expect(moving.every((c) => !!c.idempotencyKey)).toBe(true);
});
