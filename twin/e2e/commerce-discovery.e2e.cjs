// M11 / WP-C11 — PE's own shops in the Twin City (MapLibre + deck.gl, the integrated renderer) in a REAL browser,
// against the REAL twin API, database and 3D tiles of this throwaway stack (python -m PE.twin.e2e.stack).
//
// What is real: the browser, the workspace, the renderer, the tiles (built by the real builder from the stack's
// SYNTHETIC M4 run, identity scope "test"), and the twin's answers about every identity (GET /v1/assets/{wsp_id}).
// What is STUBBED (this stack has no Weespas or Commerce): the Weespas discovery routes `/insar/discovery/*` are
// answered in the browser with SYNTHETIC cards of the contract `pe-commerce-discovery/1` (commerce/schemas/discovery.py
// shapes; the contract itself is tested in commerce/tests/test_discovery_*.py). In test 2 ONLY, the twin's identity
// answer is ALSO stubbed to "active, admitted, external_reference" — because the stack's registry is a test registry
// (simulated assets), and the marker rule rightly refuses those (test 1 proves that with the real twin answer).
// Nothing here is evidence about a real building, shop or rating.
const fs = require('fs');
const { test, expect, request: playwrightRequest } = require('@playwright/test');

const state = JSON.parse(fs.readFileSync(process.env.TWIN_E2E_STATE, 'utf8'));
const FIXTURE_VIEW = { center: [36.8135, -1.2885], zoom: 15.6, pitch: 55, bearing: -15 };
const FORMAT = 'pe-commerce-discovery/1';

async function token(sub, role) {
  const ctx = await playwrightRequest.newContext();
  const r = await ctx.post(`${state.authority_url}/__test/token`, { data: { sub, role } });
  expect(r.ok()).toBeTruthy();
  const body = await r.json();
  await ctx.dispose();
  return body.token;
}

const hook = (page, fn, ...args) => page.evaluate(([f, a]) => window.__twin3dE2E[f](...a), [fn, args]);

async function settle(page, view) {
  await page.waitForFunction(() => !!window.__twin3dE2E);
  if (view) await hook(page, 'jumpTo', view);
  await page.waitForFunction(() => {
    const s = window.__twin3dE2E.stats();
    return s.ready && s.settled && s.drawn > 0 && s.drawn === s.wanted && s.layers === s.drawn && s.mapLoaded;
  }, null, { timeout: 60_000 });
}

/** A SYNTHETIC card of the contract. */
function card(i, wsp, biz) {
  return { shop_id: `synthetic-shop-${i}`, business_id: `synthetic-business-${biz}`, trading_name: `Synthetic Business ${biz}`,
    name: `Synthetic Shop ${i}`, shop_category: i % 2 ? 'bakery' : 'butchery', description: 'SYNTHETIC TEST FIXTURE',
    media: { avatar_url: null, banner_url: null }, location: { status: 'mapped', lat: FIXTURE_VIEW.center[1], lng: FIXTURE_VIEW.center[0], basis: 'shop_published_point' },
    building: wsp ? { wsp_id: wsp, floor: String(i), unit: null, shop_number: null, entrance: null, wayfinding: null } : null,
    neighbourhood: null, rating: i === 0 ? { average: 4.5, count: 2, available: true, basis: 'verified_purchase', scope: 'seller' } : { average: null, count: 0, available: true, basis: 'verified_purchase', scope: 'seller' } };
}

/** Answer the Weespas discovery routes: N_i shops for the first identities asked (N = 8, 3, 1), none for the others. */
async function stubDiscovery(page, calls) {
  const counts = [8, 3, 1];
  const order = [];
  await page.route('**/insar/discovery/buildings?**', async (route) => {
    const asked = new URL(route.request().url()).searchParams.getAll('wsp_id');
    calls.buildings.push(asked);
    for (const w of asked) if (!order.includes(w) && order.length < counts.length) order.push(w);
    const buildings = order.filter((w) => asked.includes(w)).map((w) => {
      const n = counts[order.indexOf(w)];
      return { wsp_id: w, shops: Array.from({ length: n }, (_, i) => card(order.indexOf(w) * 10 + i, w, i % 2 ? 'B' : 'A')) };
    });
    await route.fulfill({ json: { format: FORMAT, buildings, truncated: false, building_rule: 'linked_by_twin_reference_only', partial: false } });
  });
  await page.route('**/insar/discovery/compare/**', async (route) => {
    const u = new URL(route.request().url());
    const ids = [decodeURIComponent(u.pathname.split('/').pop()), ...u.searchParams.getAll('with')];
    calls.compare.push(ids);
    await route.fulfill({ json: { format: FORMAT, shops: ids.map((id, i) => ({ ...card(i, null, 'A'), shop_id: id, name: `Compared ${id}`,
      hours: { state: 'unknown', open_now: false, next_change_at: null }, fulfilment: { collection_offered: true, delivery_offered: false },
      catalogue: { published_items: 2, product_categories: ['meat-fish'], price_range_cents: { min: 45000, max: 120000 }, currency: 'KES' } })) } });
  });
  await page.route('**/insar/discovery/street?**', async (route) => {
    calls.street.push(new URL(route.request().url()).searchParams.get('line'));
    await route.fulfill({ json: { format: FORMAT, truncated: false, street: { length_m: 120, width_m: 40, points: 2, basis: 'client_supplied_centreline' },
      shops: [{ ...card(90, null, 'C'), street: { along_m: 12, offset_m: 4 } }] } });
  });
  return order;
}

function capture(page) {
  const log = { console_errors: [], page_errors: [], asset_lookups: [] };
  page.on('console', (m) => { if (m.type() === 'error') log.console_errors.push(m.text()); });
  page.on('pageerror', (e) => log.page_errors.push(String(e)));
  page.on('request', (r) => { if (r.url().includes('/v1/assets/wsp')) log.asset_lookups.push(decodeURIComponent(r.url().split('/v1/assets/')[1])); });
  return log;
}

async function open(page) {
  const tok = await token('weespas-user-c11', 'user');
  await page.goto(`/?view=3d&wt=${encodeURIComponent(tok)}`);
  await settle(page, FIXTURE_VIEW);
}

test.describe.configure({ mode: 'serial' });

test('with the REAL twin answer (a test registry: simulated identities) no shop is drawn under a building, and the map says so', async ({ page }, testInfo) => {
  const calls = { buildings: [], compare: [], street: [] };
  const log = capture(page);
  const order = await stubDiscovery(page, calls);
  await open(page);
  await expect.poll(() => calls.buildings.length, { timeout: 20_000 }).toBeGreaterThan(0);
  // only permanent identities are asked about — never a candidate
  for (const asked of calls.buildings) for (const w of asked) expect(w).toMatch(/^wsp:building:/);
  await expect(page.getByTestId('twin-shops-withheld')).toBeVisible({ timeout: 20_000 });
  await expect(page.getByTestId('twin-shops-withheld')).toContainText('not confirmed by the twin: no marker');
  await expect(page.getByTestId('shop-cart')).toHaveCount(0);
  // the twin itself was asked about each building that has shops
  for (const w of order) expect(log.asset_lookups).toContain(w);
  await testInfo.attach('withheld.png', { body: await page.screenshot(), contentType: 'image/png' });
  expect(log.page_errors).toEqual([]);
});

test('an identity the twin confirms (stubbed): one marker per building, a popup with exactly N separate cards, compare, open the shop', async ({ page }, testInfo) => {
  const calls = { buildings: [], compare: [], street: [] };
  const log = capture(page);
  const order = await stubDiscovery(page, calls);
  await page.route('**/v1/assets/wsp*', async (route) => {
    const w = decodeURIComponent(new URL(route.request().url()).pathname.split('/v1/assets/')[1]);
    if (w.includes('/')) return route.continue();                              // xrefs, lineage … — the real twin
    if (!order.includes(w)) return route.continue();
    await route.fulfill({ json: { wsp_id: w, kind: 'building', status: 'active', origin_class: 'external_reference', geometry: null, admission_record: { present: true, admitted_at: '2026-12-01T00:00:00Z' },
      provenance: null, identity: { wsp_id: w, status: 'active', current: [w], successors: [] } } });
  });
  await open(page);
  await expect(page.getByTestId('shop-cart').first()).toBeVisible({ timeout: 30_000 });
  const carts = page.getByTestId('shop-cart');
  const n = await carts.count();
  expect(n).toBeGreaterThan(0);
  expect(n).toBeLessThanOrEqual(3);
  const seen = new Set();
  for (let i = 0; i < n; i++) seen.add(await carts.nth(i).getAttribute('data-wsp'));
  expect(seen.size).toBe(n);                                                   // one marker per building
  for (let i = 0; i < n; i++) {
    const c = carts.nth(i);
    const wsp = await c.getAttribute('data-wsp');
    const expected = [8, 3, 1][order.indexOf(wsp)];
    expect(Number(await c.getAttribute('data-count'))).toBe(expected);
    // markers of neighbouring buildings can overlap at this zoom (no clustering): each is reached by keyboard
    await c.focus();
    await c.press('Enter');
    const dialog = page.getByTestId('discovery-popup');
    await expect(dialog).toHaveAttribute('data-wsp', wsp);
    await expect(dialog.getByTestId('discovery-card')).toHaveCount(expected);   // exactly N separate cards
    const ids = await dialog.getByTestId('discovery-card').evaluateAll((els) => els.map((e) => e.dataset.shop));
    expect(new Set(ids).size).toBe(expected);
    const href = await dialog.getByTestId('discovery-card-open').first().getAttribute('href');
    expect(href).toMatch(/\/trade\/shops\/synthetic-shop-\d+$/);
    if (expected > 1) {
      await dialog.getByTestId('discovery-compare-toggle').nth(0).check();
      await dialog.getByTestId('discovery-compare-toggle').nth(1).check();
      await dialog.getByTestId('discovery-compare').click();
      await expect(dialog.getByTestId('discovery-compare-table')).toContainText('KES 450');
      await testInfo.attach(`popup-${expected}.png`, { body: await page.screenshot(), contentType: 'image/png' });
    }
    await page.getByTestId('discovery-popup-close').click();
  }
  expect(calls.compare.length).toBeGreaterThan(0);
  expect(log.page_errors).toEqual([]);
});

test('street exploration: trace a street on the map and list the shops along it (an unlinked shop with its own point)', async ({ page }, testInfo) => {
  const calls = { buildings: [], compare: [], street: [] };
  const log = capture(page);
  await stubDiscovery(page, calls);
  await open(page);
  await page.getByTestId('street-explorer-open').click();
  await page.getByTestId('street-trace').click();
  const box = await page.getByTestId('twin3d-map').boundingBox().catch(() => null) ?? await page.locator('.maplibregl-canvas').boundingBox();
  await page.mouse.click(box.x + box.width * 0.4, box.y + box.height * 0.75);
  await page.mouse.click(box.x + box.width * 0.6, box.y + box.height * 0.75);
  await page.getByTestId('street-search').click();
  await expect(page.getByTestId('street-shop')).toHaveCount(1);
  await expect(page.getByTestId('street-shop')).toHaveAttribute('data-linked', 'no');
  await expect(page.getByTestId('street-shop')).toContainText('not linked to a building');
  expect(calls.street).toHaveLength(1);
  expect(calls.street[0].split(';')).toHaveLength(2);
  const drawn = await page.evaluate(() => !!window.__twin3dE2E.map().getLayer('wpc11-street-trace-line'));
  expect(drawn).toBe(true);
  await testInfo.attach('street.png', { body: await page.screenshot(), contentType: 'image/png' });
  expect(log.page_errors).toEqual([]);
});

test('EXPLORATORY frame timing with and without markers (software WebGL — NOT P-07 / P-08)', async ({ page }, testInfo) => {
  const calls = { buildings: [], compare: [], street: [] };
  const order = await stubDiscovery(page, calls);
  const measure = async () => page.evaluate(async () => {
    const m = window.__twin3dE2E.map();
    const frames = [];
    let last = performance.now();
    let stop = false;
    const tick = (t) => { frames.push(t - last); last = t; if (!stop) requestAnimationFrame(tick); };
    requestAnimationFrame(tick);
    const b0 = m.getBearing();
    m.easeTo({ bearing: b0 + 90, duration: 5000, easing: (x) => x });
    await new Promise((r) => setTimeout(r, 5200));
    stop = true;
    m.jumpTo({ bearing: b0 });
    const f = frames.slice(5).sort((a, b) => a - b);
    const q = (p) => f[Math.min(f.length - 1, Math.floor(p * f.length))];
    return { frames: f.length, median_ms: q(0.5), p95_ms: q(0.95), median_fps: 1000 / q(0.5) };
  });
  // without markers: the real twin answer (simulated identities) — the discovery cards arrive, no marker is drawn
  await open(page);
  await expect.poll(() => calls.buildings.length, { timeout: 20_000 }).toBeGreaterThan(0);
  await page.waitForTimeout(2000);
  await expect(page.getByTestId('shop-cart')).toHaveCount(0);
  const without = await measure();
  // with markers: the identity answer of the buildings with shops is stubbed "admitted" (as in test 2)
  await page.route('**/v1/assets/wsp*', async (route) => {
    const w = decodeURIComponent(new URL(route.request().url()).pathname.split('/v1/assets/')[1]);
    if (w.includes('/') || !order.includes(w)) return route.continue();
    await route.fulfill({ json: { wsp_id: w, kind: 'building', status: 'active', origin_class: 'external_reference', geometry: null, provenance: null, admission_record: { present: true, admitted_at: '2026-12-01T00:00:00Z' },
      identity: { wsp_id: w, status: 'active', current: [w], successors: [] } } });
  });
  await open(page);                                    // a fresh load (the session token lives in memory only)
  await expect(page.getByTestId('shop-cart').first()).toBeVisible({ timeout: 30_000 });
  const markers = await page.getByTestId('shop-cart').count();
  const withMarkers = await measure();
  const result = { note: 'EXPLORATORY: headless Chromium, SwiftShader software WebGL, a shared 8-CPU host under load; not the reference hardware or procedure of P-07 / P-08', markers, without, with: withMarkers };
  await testInfo.attach('frame-timing.json', { body: JSON.stringify(result, null, 1), contentType: 'application/json' });
  if (process.env.E2E_OUTPUT_DIR) fs.writeFileSync(require('path').join(process.env.E2E_OUTPUT_DIR, 'wpc11-frame-timing.json'), JSON.stringify(result, null, 1));
  expect(without.frames).toBeGreaterThan(10);
  expect(withMarkers.frames).toBeGreaterThan(10);
});
