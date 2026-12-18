// WP-C11 — the LIVE full-stack discovery journey (python -m PE.twin.e2e.discovery_fullstack). Headless Chromium against
// REAL processes: Weespas (session authority, discovery door, token minting), Commerce (commerce_app, provisioned role
// model), the twin API (TEST registry), the Twin web client and the Weespas web client — disposable databases.
//
// THE DEVELOPMENT TAP (2026-12-17). Every service runs its development / test environment setting. NOTHING of a
// service answer is rewritten in the browser except in the one test marked [BROWSER-FIXTURE] (a malformed twin answer).
//   * Shops: SYNTHETIC DEVELOPMENT shops created through the real APIs (live-state.json `seed`), each recorded in
//     synthetic_provenance — every card / product / popup shows "Development data".
//   * Building identities — DEVELOPMENT-class only (origin simulated, artificial_test_fixture admission; the real twin
//     answers discovery_eligibility.development_data = true):
//       (a) the TEST registry of twin/e2e/stack.py (synthetic footprints) whose roofs the run's 3D tiles draw — the
//           identities that carry MARKERS and POPUPS here;
//       (b) DEVELOPMENT identities for GENUINE M4 candidate footprints (PE.twin.identity.development — Kilimani and
//           Westlands) — exercised in the lists, profiles, the door's building answer and /trade/discover; no tileset
//           of this run draws those roofs, so NO MARKER over them is shown or claimed.
//   * Links: the REAL reference workflow (Commerce export → twin resolve → Commerce apply) for every shop.
// EVIDENCE CLASS: development / fixture. No genuine admitted real-data wsp_id exists anywhere reachable: nothing here is
// genuine linked-shop evidence, and it is never to be reported as such. The PRODUCTION tap (development identities and
// synthetic shops refused) is proven in the services' own suites — a production-configured stack is NOT run here.
const fs = require('fs');
const path = require('path');
const { test, expect, request: pwRequest } = require('@playwright/test');

const S = JSON.parse(fs.readFileSync(process.env.WPC11_LIVE_STATE, 'utf8'));
const U = S.urls;
const SEED = S.seed;
const A = S.twin.assets;
const DEV = SEED.development_identities.wsp_id;                 // { kilimani, westlands }: genuine M4 footprints
const ACC = SEED.accounts;
const KIL = SEED.points.kilimani;
const EV = { label: S.label, results: {} };
const JWT = /eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}/g;
const PRIVATE = ['seller_id', 'stock_qty', 'legal_name', 'registration_reference', 'owner_user_uuid', 'credit_limit', 'revenue_cents',
  'supplier', 'candidate_id', 'tile_ref', 'seed_run_id'];
const note = (k, v) => { EV.results[k] = v; };

// One worker, file order (the two "demolish" steps come after the tests that need those identities). NOT serial: a
// failed test does not hide the ones after it — each is reported on its own (the session is made per worker below).
test.afterAll(() => {
  const file = path.join(process.env.E2E_OUTPUT_DIR, 'wpc11-live-evidence.json');
  let before = {};
  try { before = JSON.parse(fs.readFileSync(file, 'utf8')).results ?? {}; } catch { /* first worker */ }
  fs.writeFileSync(file, JSON.stringify({ label: EV.label, results: { ...before, ...EV.results } }, null, 1));
});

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
// the customer's real Weespas session and the telemetry token Weespas hands the Twin client for it — made through the
// real sign-in page once per worker (J01 signs in again itself and proves what the browser may and may not hold)
test.beforeAll(async ({ browser }) => {
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  weespasToken = await signIn(page, 'customer');
  telemetry = await telemetryFor(weespasToken);
  await ctx.close();
});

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
  // (the text filter matches the shop name OR its business's trading name — "Butchery (DEV)" names exactly the three
  // synthetic butchers; the unfiltered first page is already shown, so wait for the answer of THIS search)
  await twin.getByTestId('discovery-filter-q').fill('Butchery (DEV)');
  await twin.getByTestId('discovery-search').click();
  await expect.poll(async () => {
    const shown = await twin.getByTestId('discovery-card-name').allInnerTexts();
    return shown.length === 3 && shown.every((n) => n.includes('Butchery (DEV)'));
  }).toBe(true);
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
  await page.getByTestId('discovery-filter-q').fill('Butchery (DEV)');
  await page.getByTestId('discovery-filter-shop-category').selectOption('butchery');
  await page.getByTestId('discovery-search').click();
  // (wait for the answer of THIS search — the three synthetic butchers — before choosing from it)
  await expect.poll(async () => {
    const shown = await page.getByTestId('discovery-card-name').allInnerTexts();
    return shown.length === 3 && shown.every((n) => n.includes('Butchery (DEV)'));
  }).toBe(true);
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
  // linked by the reference workflow to the DEVELOPMENT identity of the genuine M4 footprint it stands in; confirmed
  // by the registry (through the Weespas door) — and labelled development data
  await expect(hit).toHaveAttribute('data-linked', 'yes');
  await expect(hit).toHaveAttribute('data-link-state', 'eligible');
  await expect(hit.getByTestId('discovery-card-note')).toContainText(`in building ${DEV.kilimani} (development identity)`);
  await expect(hit.getByTestId('provenance-label')).toHaveText('Development data');
  // (the bakery 160 m south of the trace is outside its 40 m width: not on this street)
  await expect(page.getByTestId('street-shop').filter({ hasText: 'Synthetic Kilimani Bakery (DEV)' })).toHaveCount(0);
  // street → profile: the entry point into the workbench
  await hit.getByTestId('discovery-card-profile').click();
  await expect(page.getByTestId('discovery-profile')).toHaveAttribute('data-shop', SEED.shops.kilimani_butcher.id);
  await expect(page.getByTestId('discovery-profile-where')).toContainText('development identity');
  await ctx.close();
});

test('J12 an unlinked shop with a published point is a standalone point (not a building marker); a simulated placement is labelled', async ({ browser }) => {
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  await openTwin(page, telemetry, { ...KIL_VIEW, zoom: 15.4 });
  const pt = page.locator(`[data-testid="shop-point"][data-shop="${SEED.shops.kilimani_bakery.id}"]`);
  await expect(pt).toBeVisible();
  await expect(pt).toHaveAttribute('data-provenance', 'development');          // the point itself says development data
  await expect(page.getByTestId('shop-cart')).toHaveCount(0);
  await pt.click();
  await expect(page.getByTestId('shop-point-popup')).toContainText('not linked to a building');
  await expect(page.getByTestId('shop-point-popup').getByTestId('provenance-label')).toHaveText('Development data');
  await page.getByTestId('shop-point-close').click();
  // a shop LINKED to a (development) building is never a standalone point — and its simulated placement is superseded
  await expect(page.locator(`[data-testid="shop-point"][data-shop="${SEED.shops.kilimani_butcher.id}"]`)).toHaveCount(0);
  await expect(page.locator(`[data-testid="simulated-placement"][data-shop="sim:${SEED.shops.kilimani_butcher.id}"]`)).toHaveCount(0);
  // development build + development-only routes: the simulated placement, labelled — never a cart, never a link
  const sim = page.locator(`[data-testid="simulated-placement"][data-shop="sim:${SEED.shops.simulated.id}"]`);
  await expect(sim).toBeVisible();
  await expect(page.getByTestId('simulated-placements-flag')).toContainText('simulated development placement');
  await sim.click();
  await expect(page.getByTestId('simulated-placement-label')).toHaveText(/simulated development placement/i);
  note('J12', { standalone: SEED.shops.kilimani_butcher.id, simulated: SEED.shops.simulated.id });
  await ctx.close();
});

test('J13–J14 (real twin answers, nothing rewritten) DEVELOPMENT identities carry markers labelled "Development data"; an ambiguous point and an unapplied building claim never do', async ({ browser }) => {
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  const asked = [];
  const door = [];
  page.on('response', async (r) => {
    if (/\/v1\/assets\/wsp(%3A|:)/.test(r.url())) {
      const body = await r.json().catch(() => ({}));
      asked.push({ wsp: decodeURIComponent(r.url().split('/').pop()), status: r.status(), origin: body.origin_class, eligibility: body.discovery_eligibility });
    }
    if (r.url().includes('/insar/discovery/buildings')) door.push(await r.json().catch(() => ({})));
  });
  await openTwin(page, telemetry, S.fixture_view);
  const carts = page.getByTestId('shop-cart');
  await expect(carts.first()).toBeVisible({ timeout: 45_000 });
  const expected = [A.FAR, A.SAME, A.E2E_DIFFERENT, A.MERGE_A, A.SPLIT].sort();
  await expect.poll(async () => (await carts.evaluateAll((els) => els.map((e) => e.dataset.wsp))).sort(), { timeout: 45_000 }).toEqual(expected);
  // every marker is a development identity and says so — on the marker, in its accessible name, and in the banner
  expect(await carts.evaluateAll((els) => els.map((e) => e.dataset.development))).toEqual(expected.map(() => 'yes'));
  await expect(carts.first().getByTestId('shop-cart-development')).toHaveText(/dev/i);
  await expect(carts.first()).toHaveAccessibleName(/development data/);
  await expect(page.getByTestId('twin-shops-development')).toContainText(`Development data: ${expected.length} building markers on development identities`);
  // the REAL twin said so (TWIN_ENV=development): origin simulated, its own verdict eligible + development_data
  expect(asked.length).toBeGreaterThan(0);
  for (const a of asked) {
    expect(a.status).toBe(200);
    expect(a.origin).toBe('simulated');
    expect(a.eligibility).toMatchObject({ contract: 'pe-twin-discovery-eligibility/1', environment: 'development', eligible: true, development_data: true, current_identities: 1 });
    expect(a.eligibility.origin_allowlist).toContain('simulated');
  }
  // … and so did the Weespas door, server-side, for every building it passed on (identity + the per-card verdict)
  const passed = door.flatMap((d) => d.buildings ?? []);
  expect(passed.length).toBeGreaterThan(0);
  for (const b of passed) {
    expect(b.identity).toEqual({ state: 'eligible', development_data: true, origin_class: 'simulated' });
    for (const c of b.shops) {
      expect(c.building_identity).toEqual({ state: 'eligible', development_data: true });
      expect(c.provenance).toEqual({ development_data: true, basis: 'synthetic_provenance' });
    }
  }
  expect(door.every((d) => d.environment === 'development')).toBe(true);
  // the DUP footprint holds TWO identities: the twin answered the shop's point "ambiguous" → no link, no marker
  expect(SEED.reference_workflow.outcomes.fx_dup.status).toBe('ambiguous');
  expect(await carts.evaluateAll((els) => els.map((e) => e.dataset.wsp))).not.toContain(A.DUP);
  // the shop that only CLAIMS a building (floor / unit / wayfinding, no applied reference) is an ordinary unlinked shop
  await page.getByTestId('discovery-workbench-open').click();
  await page.getByTestId('discovery-filter-q').fill('Unreferenced');
  await page.getByTestId('discovery-search').click();
  await expect(page.getByTestId('discovery-result')).toHaveCount(1);
  await expect(page.getByTestId('discovery-result')).toHaveAttribute('data-linked', 'no');
  note('J13-J14', { label: 'DEVELOPMENT identities of the TEST registry (synthetic footprints), real twin answers — development / fixture evidence, not genuine linked-shop evidence',
    markers: expected.length, twin_answers: asked.map((a) => [a.wsp, a.origin, a.eligibility?.eligible, a.eligibility?.development_data]), ambiguous: SEED.reference_workflow.outcomes.fx_dup });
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
  await expect(page.getByTestId('shop-cart').first()).toBeVisible({ timeout: 45_000 });
  await control('pause/twin-api');
  try {
    // neither the Weespas door's server-side check nor the client's own can reach the registry: unverified → no marker
    await expect(page.getByTestId('twin-shops-withheld')).toContainText('could not be checked', { timeout: 60_000 });
    await expect(page.getByTestId('shop-cart')).toHaveCount(0, { timeout: 60_000 });
  } finally {
    await control('resume/twin-api');
  }
  // the registry answers again: the markers come back on their own (unverified is never cached)
  await expect(page.getByTestId('shop-cart').first()).toBeVisible({ timeout: 60_000 });
  await ctx.close();
});

// ----------------------------- markers and popups on DEVELOPMENT identities (development / fixture evidence) ------------
async function fixtureRoutes(page) {
  // [BROWSER-FIXTURE] ONE twin answer is made malformed in the browser (SPLIT: identity.current is not an array) and
  // one is answered 404 (E2E_NOT_A_BUILDING is not linked anyway) — to show the CLIENT's own check failing closed even
  // after the Weespas door passed the building on. Every other answer is the real twin's, untouched.
  await page.route('**/twin-api/v1/assets/*', async (route) => {
    const w = decodeURIComponent(new URL(route.request().url()).pathname.split('/').pop());
    const res = await route.fetch();
    const body = await res.json();
    if (w === A.SPLIT) body.identity = { ...body.identity, current: 'not-an-array' };
    return route.fulfill({ response: res, json: body });
  });
}

test('J15–J16 [development identities; BROWSER-FIXTURE for one malformed answer] one marker per eligible building; popups with 8 / 3 / 1 separate cards of several businesses, labelled; retired / malformed → none', async ({ browser }) => {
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
  // the popup, and every card in it, says development data
  await expect(dialog).toHaveAttribute('data-development', 'yes');
  await expect(dialog.getByTestId('discovery-popup-development')).toContainText('Development data');
  await expect(dialog.getByTestId('provenance-label')).toHaveCount(8);
  // popup → the shop's profile and catalogue in the workbench (discovery → profile → catalogue)
  await dialog.getByTestId('discovery-card-profile').first().click();
  await expect(page.getByTestId('discovery-popup')).toHaveCount(0);
  await expect(page.getByTestId('discovery-profile')).toBeVisible();
  await expect(page.getByTestId('discovery-profile-where')).toContainText(`In building ${A.FAR} (development identity)`);
  await page.getByTestId('discovery-profile-close').click();
  await page.getByTestId('discovery-workbench-close').click();
  // keyboard: the 3-shop building
  await page.locator(`[data-testid="shop-cart"][data-wsp="${A.E2E_DIFFERENT}"]`).focus();
  await page.keyboard.press('Enter');
  dialog = page.getByTestId('discovery-popup');
  await expect(dialog.getByTestId('discovery-card')).toHaveCount(3);
  await page.keyboard.press('Escape');
  note('J15-J16', { label: 'DEVELOPMENT identities of the TEST registry (synthetic footprints), workflow-linked synthetic shops; one twin answer made malformed in the browser — development / fixture evidence, not real-data acceptance', markers: counts });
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

test('J17 [development identity, real answers] an identity withdrawn at the twin while the page is open stops being a marker (no stale cache)', async ({ browser }) => {
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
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
  // the lists follow within the door's 30 s session cache: the shop is still discoverable, its building link withheld
  await page.getByTestId('discovery-workbench-open').click();
  await page.getByTestId('discovery-filter-q').fill('fx_far_1');
  await expect.poll(async () => {
    await page.getByTestId('discovery-search').click();
    await expect(page.getByTestId('discovery-results-state')).toHaveAttribute('data-state', 'ok');
    return page.getByTestId('discovery-result').first().getAttribute('data-link-state');
  }, { timeout: 60_000, intervals: [3000] }).toBe('ineligible');
  await expect(page.getByTestId('discovery-result').first().getByTestId('discovery-card-note')).toContainText('Building link withheld');
  await ctx.close();
});

// ----------------------------- DEVELOPMENT identities for GENUINE M4 footprints, the real reference workflow -----------
test('J21 a shop linked by the workflow to a DEVELOPMENT identity (genuine M4 footprint): confirmed by the registry through the door, labelled everywhere; no marker without a drawn roof', async ({ browser }) => {
  expect(SEED.reference_workflow.outcomes.kilimani_butcher).toEqual({ status: 'linked', wsp_id: DEV.kilimani });
  expect(SEED.reference_workflow.outcomes.kilimani_grocer).toEqual({ status: 'linked', wsp_id: DEV.kilimani });
  expect(SEED.reference_workflow.outcomes.westlands_butcher).toEqual({ status: 'linked', wsp_id: DEV.westlands });
  expect(SEED.reference_workflow.outcomes.kilimani_bakery.status).toBe('unresolved');     // its point is in no footprint
  // the registry's own answer and the Weespas door's building answer, asked with the session's telemetry token
  const api = await pwRequest.newContext({ extraHTTPHeaders: { Authorization: `Bearer ${telemetry}` } });
  const asset = await (await api.get(`${U.twin}/v1/assets/${encodeURIComponent(DEV.kilimani)}`)).json();
  expect(asset.origin_class).toBe('simulated');
  expect(asset.admission_record.present).toBe(true);
  expect(asset.discovery_eligibility).toMatchObject({ environment: 'development', eligible: true, development_data: true, evidence_class: 'artificial_test_fixture', permanent: true, valid_now: true, current_identities: 1 });
  expect(asset.wsp_id).toBe(DEV.kilimani);                                             // the identity is the wsp_id …
  expect(asset.wsp_id).toMatch(/^wsp:building:[0-7][0-9A-HJKMNP-TV-Z]{25}$/);          // … never the candidate id
  const door = await (await api.get(`${U.weespas_api}/insar/discovery/buildings?wsp_id=${encodeURIComponent(DEV.kilimani)}&wsp_id=${encodeURIComponent(DEV.westlands)}`)).json();
  expect(door.environment).toBe('development');
  expect(door.withheld).toEqual([]);
  const byWsp = Object.fromEntries(door.buildings.map((b) => [b.wsp_id, b]));
  expect(byWsp[DEV.kilimani].identity).toEqual({ state: 'eligible', development_data: true, origin_class: 'simulated' });
  expect(byWsp[DEV.kilimani].shops.map((c) => c.shop_id).sort()).toEqual([SEED.shops.kilimani_butcher.id, SEED.shops.kilimani_grocer.id].sort());
  expect(new Set(byWsp[DEV.kilimani].shops.map((c) => c.business_id)).size).toBe(2);   // two businesses, one building, two cards
  expect(byWsp[DEV.westlands].shops.map((c) => c.shop_id)).toEqual([SEED.shops.westlands_butcher.id]);
  // a candidate id presented as a building identity is refused by the door before anything is asked
  expect((await api.get(`${U.weespas_api}/insar/discovery/buildings?wsp_id=${encodeURIComponent(KIL.candidate_id)}`)).status()).toBe(422);
  await api.dispose();
  // in the workbench: linked, confirmed, labelled; the profile names the building; no marker (no roof is drawn for it)
  const { ctx, page } = await workbench(browser);
  await page.getByTestId('discovery-filter-q').fill('Kilimani Butchery');
  await page.getByTestId('discovery-search').click();
  const cardEl = page.getByTestId('discovery-result');
  await expect(cardEl).toHaveCount(1);
  await expect(cardEl).toHaveAttribute('data-linked', 'yes');
  await expect(cardEl).toHaveAttribute('data-development', 'yes');
  await expect(cardEl.getByTestId('discovery-card-note')).toHaveText('In a building (development identity, confirmed by the twin)');
  await expect(cardEl.getByTestId('provenance-label')).toHaveText('Development data');
  await page.getByTestId('discovery-open-profile').click();
  await expect(page.getByTestId('discovery-profile-where')).toHaveText(`In building ${DEV.kilimani} (development identity)`);
  await expect(page.getByTestId('discovery-profile-provenance')).toHaveText('Development data');
  await expect(page.getByTestId('discovery-catalogue-provenance')).toHaveText('Development data');
  await expect(page.getByTestId('shop-cart')).toHaveCount(0);
  note('J21', { label: 'DEVELOPMENT identity for a genuine M4 candidate footprint, linked by the real reference workflow — development evidence, not genuine linked-shop evidence',
    wsp_id: DEV, eligibility: asset.discovery_eligibility, marker: 'NOT SHOWN — no tileset of this run draws the genuine footprint' });
  await ctx.close();
});

test('J22 Weespas /trade/discover: the building is named only once Weespas confirmed the identity; every shop of it listed separately; labelled', async ({ browser }) => {
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  await signIn(page, 'customer');
  const verdicts = [];
  page.on('response', async (r) => { if (r.url().includes('/trade/discovery/identities')) verdicts.push(await r.json().catch(() => ({}))); });
  await page.goto(`${U.weespas_web}/trade/discover`);
  await page.locator('#d-q').fill('Kilimani');
  await page.getByRole('button', { name: 'Search', exact: true }).click();
  const results = page.getByTestId('discover-results');
  const butcher = results.getByTestId('discover-shop').filter({ hasText: 'Synthetic Kilimani Butchery (DEV)' });
  await expect(butcher).toHaveCount(1);
  await expect(butcher.getByTestId('discover-where')).toContainText('In a building of the 3D city (development identity)', { timeout: 30_000 });
  await expect(butcher).toHaveAttribute('data-building', 'confirmed');
  await expect(butcher.getByTestId('discover-provenance')).toHaveText('Development data');
  const bakery = results.getByTestId('discover-shop').filter({ hasText: 'Synthetic Kilimani Bakery (DEV)' });
  await expect(bakery.getByTestId('discover-where')).toContainText('Not linked to a building');
  expect(verdicts.length).toBeGreaterThan(0);
  expect(verdicts[0]).toMatchObject({ format: 'pe-twin-identity-verdicts/1', environment: 'development' });
  expect(verdicts[0].identities).toContainEqual({ wsp_id: DEV.kilimani, state: 'eligible', reason: 'confirmed', development_data: true });
  await expect(page.getByTestId('discover-ward')).toBeDisabled();
  // building → every shop of it, each its own card
  await butcher.getByTestId('discover-building-open').click();
  const panel = page.getByTestId('discover-building');
  await expect(panel.getByTestId('discover-shop')).toHaveCount(2);
  await expect(panel.getByTestId('discover-building-summary')).toContainText('2 shops of 2 businesses');
  await expect(panel.getByTestId('discover-building-development')).toContainText('Development data');
  // discovery → profile → catalogue → the existing shop page
  await butcher.getByTestId('discover-profile-open').click();
  const profile = page.getByTestId('discover-profile');
  await expect(profile.getByTestId('discover-profile-hours')).toContainText('Open now');
  await expect(profile.getByTestId('discover-catalogue-item')).toContainText('Synthetic sirloin steak (DEV)');
  await profile.getByTestId('discover-profile-enter').click();
  await page.waitForURL(`**/trade/shops/${SEED.shops.kilimani_butcher.id}`);
  await expect(page.getByTestId('shop-item').filter({ hasText: 'Synthetic sirloin steak (DEV)' })).toHaveCount(1);
  // product discovery and comparison
  await page.goto(`${U.weespas_web}/trade/discover`);
  await page.locator('#d-mode').selectOption('products');
  await expect(page.getByTestId('discover-product').first()).toBeVisible();
  await expect(page.getByTestId('discover-product').first().getByTestId('discover-provenance')).toHaveText('Development data');
  const toggles = page.getByTestId('discover-product-compare-toggle');
  await toggles.nth(0).check();
  await toggles.nth(1).check();
  await page.getByTestId('discover-product-compare-run').click();
  await expect(page.getByTestId('discover-product-compare-table')).toContainText('Development data');
  note('J22', { label: 'development evidence', verdict: verdicts[0].identities.find((i) => i.wsp_id === DEV.kilimani) });
  await ctx.close();
});

test('J23 the workbench: continued browsing, search in the map view, product comparison, map ↔ list selection, the street entry point', async ({ browser }) => {
  const { ctx, page } = await workbench(browser);
  // continued browsing: more shops than one page
  const total = Object.keys(SEED.shops).length;
  expect(total).toBeGreaterThan(20);
  await expect(page.getByTestId('discovery-results-count')).toContainText('20 shown — more available');
  await page.getByTestId('discovery-load-more').click();
  await expect(page.getByTestId('discovery-result')).toHaveCount(total);
  await expect(page.getByTestId('discovery-load-more')).toHaveCount(0);
  const ids = await page.getByTestId('discovery-result').evaluateAll((els) => els.map((e) => e.dataset.shop));
  expect(new Set(ids).size).toBe(total);
  // everywhere vs. the map view (the Kilimani view): the fixture shops 2.5 km east are not in it
  await page.getByTestId('discovery-scope-map').check();
  await page.getByTestId('discovery-search').click();
  await expect(page.getByTestId('discovery-results-state')).toHaveAttribute('data-scope', 'map');
  await expect(page.getByTestId('discovery-results-state')).toHaveAttribute('data-state', 'ok');
  const inView = await page.getByTestId('discovery-card-name').allInnerTexts();
  expect(inView).toContain('Synthetic Kilimani Bakery (DEV)');
  expect(inView.some((n) => n.startsWith('TEST-FIXTURE'))).toBe(false);
  expect(inView).not.toContain('Synthetic Westlands Butchery (DEV)');
  // list → map: the selected shop's point is highlighted; map → list: a point chosen on the map highlights its card
  const bakery = page.getByTestId('discovery-result').filter({ hasText: 'Synthetic Kilimani Bakery (DEV)' });
  await bakery.locator('xpath=..').getByTestId('discovery-show-on-map').click();
  const bakeryPoint = page.locator(`[data-testid="shop-point"][data-shop="${SEED.shops.kilimani_bakery.id}"]`);
  await expect(bakeryPoint).toHaveAttribute('data-selected', 'yes', { timeout: 30_000 });
  await expect(bakery).toHaveAttribute('data-current', 'yes');
  const other = page.locator(`[data-testid="shop-point"][data-shop="${SEED.shops.unapplied.id}"]`);
  await expect(other).toBeVisible({ timeout: 30_000 });
  await other.dispatchEvent('click');                 // (the open workbench may overlap the point: the point's own handler)
  await page.getByTestId('shop-point-close').click();
  await expect(page.getByTestId('discovery-result').filter({ hasText: 'Synthetic Unreferenced Butchery (DEV)' })).toHaveAttribute('data-current', 'yes');
  await expect(bakery).toHaveAttribute('data-current', 'no');
  await expect(bakeryPoint).toHaveAttribute('data-selected', 'no');
  // product discovery and comparison (published fields, labelled)
  await page.getByTestId('discovery-scope-everywhere').check();
  await page.getByTestId('discovery-mode-products').click();
  await page.getByTestId('discovery-search').click();
  await expect(page.getByTestId('discovery-product')).toHaveCount(3);
  await expect(page.getByTestId('discovery-product').first().getByTestId('provenance-label')).toHaveText('Development data');
  const toggles = page.getByTestId('discovery-product-compare-toggle');
  for (let i = 0; i < 3; i++) await toggles.nth(i).check();
  await page.getByTestId('discovery-product-compare').click();
  const table = page.getByTestId('discovery-product-compare-table');
  await expect(table.locator('thead th[data-item]')).toHaveCount(3);
  await expect(table).toContainText('Development data');
  // the official ward filter is an honest, disabled control; the street search is one click away
  await expect(page.getByTestId('discovery-filter-ward')).toBeDisabled();
  await page.getByTestId('discovery-explore-street').click();
  await expect(page.getByTestId('street-explorer')).toBeVisible();
  note('J23', { shops: total, pages: 2, in_map_view: inView.length });
  await ctx.close();
});
