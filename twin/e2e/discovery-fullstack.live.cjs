// WP-C11 — the LIVE full-stack discovery journey (python -m PE.twin.e2e.discovery_fullstack). Headless Chromium against
// REAL processes: Weespas (session authority, discovery door, token minting), Commerce (commerce_app, provisioned role
// model), the twin API (TEST registry), the Twin web client and the Weespas web client — disposable databases.
//
// REAL-INTEGRATION part (tests J01–J14, J17–J20 except where marked): nothing in the browser is intercepted. Data:
// SYNTHETIC DEVELOPMENT shops created through the real APIs (live-state.json `seed`); the Kilimani / Westlands butchers
// stand at genuine M4 candidate interior points. The twin is a TEST registry (simulated identities) — no genuine
// admitted wsp_id exists anywhere (brief fact 3), so a genuine linked-shop marker is DATA-BLOCKED and is NOT shown here.
//
// TEST-FIXTURE part (tests marked [TEST-FIXTURE]): the twin's answer for TEST-registry identities is rewritten in the
// browser to a non-simulated origin (everything else of the twin answer is the real one), so the positive marker /
// popup rendering can be exercised. That is NOT real-data acceptance.
const fs = require('fs');
const path = require('path');
const { test, expect, request: pwRequest } = require('@playwright/test');

const S = JSON.parse(fs.readFileSync(process.env.WPC11_LIVE_STATE, 'utf8'));
const U = S.urls;
const SEED = S.seed;
const A = S.twin.assets;
const ACC = SEED.accounts;
const KIL = SEED.points.kilimani;
const EV = { label: S.label, results: {} };
const JWT = /eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}/g;
const PRIVATE = ['seller_id', 'stock_qty', 'legal_name', 'registration_reference', 'owner_user_uuid', 'credit_limit', 'revenue_cents',
  'supplier', 'candidate_id', 'tile_ref', 'seed_run_id'];
const note = (k, v) => { EV.results[k] = v; };

test.describe.configure({ mode: 'serial' });
test.afterAll(() => fs.writeFileSync(path.join(process.env.E2E_OUTPUT_DIR, 'wpc11-live-evidence.json'), JSON.stringify(EV, null, 1)));

const control = async (what) => {
  const ctx = await pwRequest.newContext();
  const r = await ctx.post(`${U.control}/${what}`);
  const body = await r.json();
  await ctx.dispose();
  expect(body.ok, JSON.stringify(body)).toBe(true);
  return body;
};

/** A REAL Weespas session, signed in through the Weespas web client's own sign-in page. */
async function signIn(page, who) {
  await page.goto(`${U.weespas_web}/login`);
  const card = page.locator('.login-card, .register-card');
  await card.getByRole('button', { name: 'Email', exact: true }).click();
  await card.getByLabel('Email').fill(ACC[who].email);
  await card.getByLabel('Password', { exact: true }).fill(ACC[who].password);
  await card.getByRole('button', { name: 'Sign In', exact: true }).click();
  await expect.poll(() => page.evaluate(() => window.localStorage.getItem('weespas_token'))).not.toBeNull();
  return page.evaluate(() => window.localStorage.getItem('weespas_token'));
}

/** The telemetry token Weespas hands to the Twin client for this session (the existing "Risk Map" path). */
async function telemetryFor(weespasToken) {
  const ctx = await pwRequest.newContext({ extraHTTPHeaders: { Authorization: `Bearer ${weespasToken}` } });
  const r = await ctx.get(`${U.weespas_api}/insar/session-token`);
  expect(r.status()).toBe(200);
  const body = await r.json();
  await ctx.dispose();
  return body.token;
}

/** Every request of a Twin page: where it went, its status, and every JWT-looking string in discovery answers. */
function record(page) {
  const log = { requests: [], discovery: [], jwtsInAnswers: [], privateKeys: [] };
  page.on('request', (r) => log.requests.push(r.url()));
  page.on('response', async (res) => {
    const url = res.url();
    if (!url.includes('/insar/discovery/')) return;
    const text = await res.text().catch(() => '');
    log.discovery.push({ path: new URL(url).pathname, status: res.status() });
    for (const m of text.match(JWT) ?? []) log.jwtsInAnswers.push(m.slice(0, 12));
    for (const k of PRIVATE) if (text.includes(`"${k}"`)) log.privateKeys.push(k);
  });
  return log;
}

const hook = (page, fn, ...args) => page.evaluate(([f, a]) => window.__twin3dE2E[f](...a), [fn, args]);
async function settle(page, view) {
  await page.waitForFunction(() => !!window.__twin3dE2E, null, { timeout: 300_000 });
  if (view) await hook(page, 'jumpTo', view);
  await page.waitForFunction(() => { const s = window.__twin3dE2E.stats(); return s.ready && s.settled && s.mapLoaded; }, null, { timeout: 300_000 });
}
async function openTwin(page, telemetry, view) {
  await page.goto(`${U.web}/?view=3d&wt=${encodeURIComponent(telemetry)}`);
  await settle(page, view);
}
const KIL_VIEW = { center: [KIL.lng, KIL.lat], zoom: 16.2, pitch: 0, bearing: 0 };

let weespasToken = null;
let telemetry = null;

test('J01–J03 a real Weespas session reaches Commerce ONLY through the Weespas door; no Commerce token in the browser', async ({ browser }) => {
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  weespasToken = await signIn(page, 'customer');
  telemetry = await telemetryFor(weespasToken);
  const twin = await ctx.newPage();
  const log = record(twin);
  await openTwin(twin, telemetry, KIL_VIEW);
  await twin.getByTestId('discovery-workbench-open').click();
  await expect(twin.getByTestId('discovery-result').first()).toBeVisible();
  const names = await twin.getByTestId('discovery-card-name').allInnerTexts();
  expect(names).toEqual(expect.arrayContaining(['Synthetic Kilimani Butchery (DEV)', 'Synthetic Westlands Butchery (DEV)']));
  // the browser never called Commerce; every discovery request went to the Weespas door
  expect(log.requests.filter((u) => u.startsWith(U.commerce))).toEqual([]);
  expect(log.discovery.length).toBeGreaterThan(0);
  expect(log.discovery.every((d) => d.path.startsWith('/api/v1/insar/discovery/'))).toBe(true);
  // no JWT in any discovery answer, no private field, and no commerce-scoped token in the page's storage
  expect(log.jwtsInAnswers).toEqual([]);
  expect([...new Set(log.privateKeys)]).toEqual([]);
  const stored = await twin.evaluate(() => JSON.stringify({ ...window.localStorage, ...window.sessionStorage }));
  const scopes = (stored.match(JWT) ?? []).map((t) => JSON.parse(Buffer.from(t.split('.')[1], 'base64url').toString()).scope);
  expect(scopes).not.toContain('commerce_trade');
  note('J01-J03', { discovery_requests: log.discovery.length, commerce_requests_from_browser: 0, jwts_in_answers: 0, private_keys: 0 });
  await ctx.close();
});

async function workbench(browser) {
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  await openTwin(page, telemetry, KIL_VIEW);
  await page.getByTestId('discovery-workbench-open').click();
  await expect(page.getByTestId('discovery-results-state')).toHaveAttribute('data-state', 'ok');
  return { ctx, page };
}

test('J04–J07 shop and product discovery; the four filter kinds; "butchers in Kilimani"; ward filter unavailable', async ({ browser }) => {
  const { ctx, page } = await workbench(browser);
  await expect(page.getByTestId('discovery-ward-unavailable')).toContainText('filter unavailable');
  // "butchers in Kilimani": shop category + neighbourhood
  await page.getByTestId('discovery-filter-shop-category').selectOption('butchery');
  await page.getByTestId('discovery-filter-neighbourhood').selectOption('kilimani');
  await page.getByTestId('discovery-search').click();
  await expect(page.getByTestId('discovery-results-state')).toHaveAttribute('data-state', 'ok');
  const kil = await page.getByTestId('discovery-card-name').allInnerTexts();
  expect(kil).toContain('Synthetic Kilimani Butchery (DEV)');
  expect(kil).not.toContain('Synthetic Westlands Butchery (DEV)');
  expect(kil).not.toContain('Synthetic Kilimani Bakery (DEV)');
  // + product category + text
  await page.getByTestId('discovery-filter-product-category').selectOption('meat-fish');
  await page.getByTestId('discovery-filter-q').fill('Kilimani');
  await page.getByTestId('discovery-search').click();
  await expect(page.getByTestId('discovery-results-state')).toHaveAttribute('data-state', 'ok');
  expect(await page.getByTestId('discovery-card-name').allInnerTexts()).toEqual(['Synthetic Kilimani Butchery (DEV)']);
  // product discovery
  await page.getByTestId('discovery-filter-shop-category').selectOption('');
  await page.getByTestId('discovery-filter-neighbourhood').selectOption('');
  await page.getByTestId('discovery-filter-product-category').selectOption('');
  await page.getByTestId('discovery-filter-q').fill('steak');
  await page.getByTestId('discovery-mode-products').click();
  await page.getByTestId('discovery-search').click();
  await expect(page.getByTestId('discovery-product')).toHaveCount(1);
  await expect(page.getByTestId('discovery-product')).toContainText('Synthetic sirloin steak (DEV)');
  note('J04-J07', { butchers_in_kilimani: kil });
  await ctx.close();
});

test('J08 a card opens the profile (hours, fulfilment) and the public catalogue, and leads into the Weespas shop page', async ({ browser }) => {
  const { ctx, page } = await workbench(browser);
  await page.getByTestId('discovery-filter-q').fill('Kilimani Butchery');
  await page.getByTestId('discovery-search').click();
  await expect(page.getByTestId('discovery-result')).toHaveCount(1);
  await page.getByTestId('discovery-open-profile').click();
  const profile = page.getByTestId('discovery-profile');
  await expect(profile.getByTestId('discovery-profile-hours')).toContainText('Open now');
  await expect(profile.getByTestId('discovery-profile-fulfilment')).toContainText('Delivery: yes');
  await expect(profile.getByTestId('discovery-catalogue-item')).toContainText('Synthetic sirloin steak (DEV)');
  const href = await profile.getByTestId('discovery-profile-order').getAttribute('href');
  expect(href).toBe(`${U.weespas_web}/trade/shops/${SEED.shops.kilimani_butcher.id}`);
  note('J08', { order_link: href });
  await ctx.close();
});

test('J09 Weespas /trade/discover (same contract) → shop page → catalogue → basket → checkout → one order', async ({ browser }) => {
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  await signIn(page, 'customer');
  await page.goto(`${U.weespas_web}/trade/discover`);
  // (labels / ids: the page's own form controls)
  await page.locator('#d-shop-cat').selectOption('butchery');
  await page.locator('#d-area').selectOption('kilimani');
  await page.getByRole('button', { name: 'Search', exact: true }).click();
  const cards = page.locator('li').filter({ has: page.getByRole('link', { name: 'Enter the shop' }) });
  const card = cards.filter({ hasText: 'Synthetic Kilimani Butchery (DEV)' });
  await expect(card).toHaveCount(1);
  await expect(cards.filter({ hasText: 'Westlands' })).toHaveCount(0);
  await expect(cards.filter({ hasText: 'Bakery' })).toHaveCount(0);
  await card.getByRole('link', { name: 'Enter the shop' }).click();
  await page.waitForURL(`**/trade/shops/${SEED.shops.kilimani_butcher.id}`);
  const item = page.getByTestId('shop-item').filter({ hasText: 'Synthetic sirloin steak (DEV)' });
  await expect(item).toHaveCount(1);
  await item.getByLabel('Quantity', { exact: true }).fill('2');
  await item.getByTestId('item-add').click();
  await expect(page.getByTestId('basket-line')).toHaveCount(1);
  await page.getByRole('radio', { name: 'Collection' }).check();
  await expect(page.getByTestId('checkout-payment-note')).toContainText('takes no payment');
  const [res] = await Promise.all([
    page.waitForResponse((r) => r.request().method() === 'POST' && /\/basket\/checkout$/.test(r.url())),
    page.getByTestId('basket-checkout').click(),
  ]);
  expect(res.status()).toBe(201);
  const order = await res.json();
  expect(order.fulfilment_method).toBe('collection');
  await page.waitForURL((u) => !u.pathname.endsWith(`/trade/shops/${SEED.shops.kilimani_butcher.id}`));
  note('J09', { checkout_status: res.status(), order_state: order.fulfilment_status, financial_state: order.financial_state ?? null });
  await ctx.close();
});

test('J10 comparison of shops side by side (published fields only)', async ({ browser }) => {
  const { ctx, page } = await workbench(browser);
  await page.getByTestId('discovery-filter-q').fill('Synthetic');
  await page.getByTestId('discovery-filter-shop-category').selectOption('butchery');
  await page.getByTestId('discovery-search').click();
  const toggles = page.getByTestId('discovery-compare-toggle');
  await expect(toggles.first()).toBeVisible();
  await toggles.nth(0).check();
  await toggles.nth(1).check();
  await page.getByTestId('discovery-workbench-compare').click();
  const table = page.getByTestId('discovery-compare-table');
  await expect(table).toContainText('Published items');
  await expect(table.locator('thead th[data-shop]')).toHaveCount(2);
  await ctx.close();
});

async function mapPoint(page, lng, lat) {
  const box = await page.getByTestId('twin3d-map').boundingBox();
  const p = await page.evaluate(([x, y]) => window.__twin3dE2E.map().project([x, y]), [lng, lat]);
  return { x: box.x + p.x, y: box.y + p.y };
}

test('J11 street exploration along a traced centreline through the Kilimani butcher', async ({ browser }) => {
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  await openTwin(page, telemetry, KIL_VIEW);
  await page.getByTestId('street-explorer-open').click();
  await page.getByTestId('street-trace').click();
  for (const dx of [-0.0012, 0.0012]) {
    const p = await mapPoint(page, KIL.lng + dx, KIL.lat);
    await page.mouse.click(p.x, p.y);
  }
  await page.getByTestId('street-search').click();
  const hit = page.getByTestId('street-shop').filter({ hasText: 'Synthetic Kilimani Butchery (DEV)' });
  await expect(hit).toHaveCount(1);
  await expect(hit).toHaveAttribute('data-linked', 'no');
  await ctx.close();
});

test('J12 an unlinked shop with a published point is a standalone point (not a building marker); a simulated placement is labelled', async ({ browser }) => {
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  await openTwin(page, telemetry, { ...KIL_VIEW, zoom: 15.4 });
  const pt = page.locator(`[data-testid="shop-point"][data-shop="${SEED.shops.kilimani_butcher.id}"]`);
  await expect(pt).toBeVisible();
  await expect(page.getByTestId('shop-cart')).toHaveCount(0);
  await pt.click();
  await expect(page.getByTestId('shop-point-popup')).toContainText('not linked to a building');
  await page.getByTestId('shop-point-close').click();
  // development build + development-only routes: the simulated placement, labelled — never a cart, never a link
  const sim = page.locator(`[data-testid="simulated-placement"][data-shop="sim:${SEED.shops.simulated.id}"]`);
  await expect(sim).toBeVisible();
  await expect(page.getByTestId('simulated-placements-flag')).toContainText('simulated development placement');
  await sim.click();
  await expect(page.getByTestId('simulated-placement-label')).toHaveText(/simulated development placement/i);
  note('J12', { standalone: SEED.shops.kilimani_butcher.id, simulated: SEED.shops.simulated.id });
  await ctx.close();
});

test('J13–J14 (real twin answers) linked shops of TEST-registry identities are WITHHELD; an unapplied building claim never makes a marker', async ({ browser }) => {
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  const asked = [];
  page.on('response', async (r) => { if (/\/v1\/assets\/wsp%3A/.test(r.url()) || /\/v1\/assets\/wsp:/.test(r.url())) asked.push([decodeURIComponent(r.url().split('/').pop()), r.status(), (await r.json().catch(() => ({}))).origin_class]); });
  await openTwin(page, telemetry, S.fixture_view);
  await expect(page.getByTestId('twin-shops-withheld')).toBeVisible({ timeout: 45_000 });
  await expect(page.getByTestId('twin-shops-withheld')).toContainText('not confirmed by the twin: no marker');
  await expect(page.getByTestId('shop-cart')).toHaveCount(0);
  expect(asked.length).toBeGreaterThan(0);
  expect(asked.every(([, , origin]) => origin === 'simulated' || origin === undefined)).toBe(true);
  // the shop that only CLAIMS a building (floor / unit / wayfinding, no applied reference) is an ordinary unlinked shop
  await page.getByTestId('discovery-workbench-open').click();
  await page.getByTestId('discovery-filter-q').fill('Unreferenced');
  await page.getByTestId('discovery-search').click();
  await expect(page.getByTestId('discovery-result')).toHaveCount(1);
  await expect(page.getByTestId('discovery-result')).toHaveAttribute('data-linked', 'no');
  note('J13-J14', { twin_answers: asked });
  await ctx.close();
});

test('J19 Commerce timeout → the honest unavailable state (never "no shops")', async ({ browser }) => {
  const { ctx, page } = await workbench(browser);
  await control('pause/commerce');
  try {
    await page.getByTestId('discovery-filter-q').fill('steak');
    await page.getByTestId('discovery-search').click();
    await expect(page.getByTestId('discovery-results-unavailable')).toContainText('commerce-timeout', { timeout: 30_000 });
    await expect(page.getByTestId('discovery-results-empty')).toHaveCount(0);
  } finally {
    await control('resume/commerce');
  }
  await page.getByTestId('discovery-search').click();
  await expect(page.getByTestId('discovery-results-state')).toHaveAttribute('data-state', 'ok', { timeout: 30_000 });
  await ctx.close();
});

test('J18 Twin timeout → identities unverified, no marker, said so', async ({ browser }) => {
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  await openTwin(page, telemetry, S.fixture_view);
  await expect(page.getByTestId('twin-shops-withheld')).toBeVisible({ timeout: 45_000 });
  await control('pause/twin-api');
  try {
    await expect(page.getByTestId('twin-shops-withheld')).toContainText('could not be checked', { timeout: 45_000 });
    await expect(page.getByTestId('shop-cart')).toHaveCount(0);
  } finally {
    await control('resume/twin-api');
  }
  await ctx.close();
});

// ----------------------------- TEST-FIXTURE: positive rendering (not real-data acceptance) -----------------------------
const ELIGIBLE = new Set([A.FAR, A.SAME, A.E2E_DIFFERENT, A.MERGE_A]);
async function fixtureRoutes(page) {
  // [TEST-FIXTURE] the twin's REAL answer, with origin_class rewritten for TEST-registry identities; DUP answered 404
  // (unresolved), SPLIT with a malformed identity.current. Status, admission record and identity are the twin's own.
  await page.route('**/twin-api/v1/assets/*', async (route) => {
    const w = decodeURIComponent(new URL(route.request().url()).pathname.split('/').pop());
    if (w === A.DUP) return route.fulfill({ status: 404, json: { error: { code: 'not_found', message: 'TEST FIXTURE: unresolved' } } });
    const res = await route.fetch();
    const body = await res.json();
    if (ELIGIBLE.has(w)) body.origin_class = 'external_reference';
    if (w === A.SPLIT) { body.origin_class = 'external_reference'; body.identity = { ...body.identity, current: 'not-an-array' }; }
    return route.fulfill({ response: res, json: body });
  });
}

test('J15–J16 [TEST-FIXTURE] one marker per eligible building; popups with 8 / 3 / 1 separate cards of several businesses; retired / unresolved / malformed → none', async ({ browser }) => {
  await control('demolish/MERGE_A');                     // a retired identity (real lifecycle path), linked shop and all
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  await fixtureRoutes(page);
  await openTwin(page, telemetry, S.fixture_view);
  const carts = page.getByTestId('shop-cart');
  await expect(carts.first()).toBeVisible({ timeout: 45_000 });
  await expect.poll(async () => (await carts.evaluateAll((els) => els.map((e) => e.dataset.wsp))).sort()).toEqual([A.FAR, A.SAME, A.E2E_DIFFERENT].sort());
  const counts = Object.fromEntries(await carts.evaluateAll((els) => els.map((e) => [e.dataset.wsp, Number(e.dataset.count)])));
  expect(counts).toEqual({ [A.FAR]: 8, [A.E2E_DIFFERENT]: 3, [A.SAME]: 1 });
  // usable neighbours: no two marker buttons overlap
  const boxes = await carts.evaluateAll((els) => els.map((e) => { const r = e.getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; }));
  for (let i = 0; i < boxes.length; i++) for (let j = i + 1; j < boxes.length; j++) {
    const [a, b] = [boxes[i], boxes[j]];
    expect(a[0] + a[2] <= b[0] || b[0] + b[2] <= a[0] || a[1] + a[3] <= b[1] || b[1] + b[3] <= a[1]).toBe(true);
  }
  // pointer: the 8-shop building
  await page.locator(`[data-testid="shop-cart"][data-wsp="${A.FAR}"]`).click();
  let dialog = page.getByTestId('discovery-popup');
  await expect(dialog.getByTestId('discovery-card')).toHaveCount(8);
  const biz = new Set(await dialog.getByTestId('discovery-card').evaluateAll((els) => els.map((e) => e.dataset.business)));
  expect(biz.size).toBe(2);
  await page.keyboard.press('Escape');
  // keyboard: the 3-shop building
  await page.locator(`[data-testid="shop-cart"][data-wsp="${A.E2E_DIFFERENT}"]`).focus();
  await page.keyboard.press('Enter');
  dialog = page.getByTestId('discovery-popup');
  await expect(dialog.getByTestId('discovery-card')).toHaveCount(3);
  await page.keyboard.press('Escape');
  note('J15-J16', { label: 'TEST-FIXTURE (test registry, origin rewritten in the browser) — not real-data acceptance', markers: counts });
  await ctx.close();
  // touch: the 1-shop building, tapped
  const touch = await browser.newContext({ hasTouch: true, isMobile: true, viewport: { width: 900, height: 900 } });
  const tp = await touch.newPage();
  await fixtureRoutes(tp);
  await openTwin(tp, telemetry, S.fixture_view);
  const one = tp.locator(`[data-testid="shop-cart"][data-wsp="${A.SAME}"]`);
  await expect(one).toBeVisible({ timeout: 45_000 });
  await one.tap();
  await expect(tp.getByTestId('discovery-popup').getByTestId('discovery-card')).toHaveCount(1);
  note('J20', { pointer: true, keyboard: true, touch: true });
  await touch.close();
});

test('J17 [TEST-FIXTURE] an identity withdrawn at the twin while the page is open stops being a marker (no stale cache)', async ({ browser }) => {
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  await fixtureRoutes(page);
  await openTwin(page, telemetry, S.fixture_view);
  const far = page.locator(`[data-testid="shop-cart"][data-wsp="${A.FAR}"]`);
  await expect(far).toBeVisible({ timeout: 45_000 });
  await far.click();
  await expect(page.getByTestId('discovery-popup')).toBeVisible();
  const t0 = Date.now();
  await control('demolish/FAR');                         // the twin ends the identity (real lifecycle path)
  await expect(far).toHaveCount(0, { timeout: 30_000 });
  await expect(page.getByTestId('discovery-popup')).toHaveCount(0);
  note('J17', { removed_after_ms: Date.now() - t0, revalidate_ms: 4000 });
  await ctx.close();
});
