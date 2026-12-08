// Shared helpers of the core-shop-operations specs (M9 / WP-C9): shop-operations.e2e.cjs (the seller side)
// and basket-orders.e2e.cjs (the customer side). Everything talks to the THROWAWAY stack of run-auth-e2e.sh
// with E2E_DOWNSTREAM=1 — the real Weespas API as the session authority and the real Commerce API as
// `commerce_app` on its provisioned role model. No identity is invented: every person signs up through
// Weespas and every Commerce token is the one Weespas mints for that person's session.
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const { expect, request } = require('@playwright/test');
const {
  newPerson, signUpViaApi, apiContext, storedToken, passwordLoginViaUi, PASSWORD, OUTPUT_ROOT,
} = require('./helpers.cjs');

const DOWNSTREAM = process.env.E2E_DOWNSTREAM === '1';
const COMMERCE = process.env.E2E_COMMERCE_URL;

/** A point of its own for one run of a spec (somewhere around Nairobi, far from every other run's): the
 *  shops of the run are placed there and the visiting customer's browser is given that location, so the
 *  proximity feed that browser loads holds this run's listings and nothing else. */
function newPoint() {
  const jitter = () => (crypto.randomInt(0, 600_000) - 300_000) / 1e6;       // ± 0.3° ≈ ± 33 km
  return { lat: Number((-1.2907 + jitter()).toFixed(5)), lng: Number((36.7895 + jitter()).toFixed(5)) };
}

/** Browser-context options that put a visitor at `point` (the trade page asks the browser where it is). */
const locatedAt = (point) => ({ geolocation: { latitude: point.lat, longitude: point.lng }, permissions: ['geolocation'] });

/** The Commerce token Weespas mints for this person's session — the same call the console makes. */
async function commerceToken(person) {
  const api = await apiContext(person.token);
  const res = await api.get('commerce/session-token');
  expect(res.status(), await res.text()).toBe(200);
  const body = await res.json();
  await api.dispose();
  return body.token;
}

/** A Commerce API client acting as `person` (their own Weespas-minted token). */
async function commerceApi(person) {
  return request.newContext({
    baseURL: `${COMMERCE}/api/v1/`,
    extraHTTPHeaders: { Authorization: `Bearer ${person.commerce}` },
  });
}

/** A real, verified person with their Commerce token and Weespas user id. */
async function makePerson(tag) {
  const person = await signUpViaApi(newPerson(tag));
  person.commerce = await commerceToken(person);
  const api = await commerceApi(person);
  const me = await api.get('me/memberships');
  expect(me.status(), await me.text()).toBe(200);
  person.uuid = (await me.json()).user_uuid;
  await api.dispose();
  return person;
}

/** [status, detail.code] of an answer. */
async function answer(res) {
  let code = null;
  try {
    const detail = (await res.json()).detail;
    code = detail && typeof detail === 'object' && !Array.isArray(detail) ? detail.code ?? null : null;
  } catch { /* no JSON body */ }
  return [res.status(), code];
}

const ok = async (res, status = 200) => {
  expect(res.status(), `${res.url()} ${await res.text()}`).toBe(status);
  return res.json();
};

/** A business of `person` with `count` mapped shop locations, through the real seller routes. */
async function createBusiness(person, label, count, point) {
  const api = await commerceApi(person);
  const trading = `E2E ${label} ${crypto.randomBytes(3).toString('hex')}`;
  const business = await ok(await api.post('businesses', { data: { trading_name: trading } }), 201);
  const shops = [];
  for (let i = 0; i < count; i += 1) {
    const name = `${trading} ${'ABCD'[i]}`;
    const shop = await ok(await api.post('shops', {
      data: { name, display_name: trading, business_id: business.business_id, lat: point.lat + i * 0.0004, lng: point.lng + i * 0.0004 },
    }), 201);
    shops.push({ id: String(shop.id), name, sellerId: String(shop.seller_id) });
  }
  await api.dispose();
  return { id: business.business_id, name: trading, shops };
}

async function signInViaUi(page, person) {
  await passwordLoginViaUi(page, person.email, PASSWORD);
  await expect.poll(() => storedToken(page)).not.toBeNull();
  await page.waitForURL((u) => !u.pathname.startsWith('/login'));
}

/** Every request a page makes to Commerce: method, path (+ query), status, whether it carried an
 *  Idempotency-Key (the key itself is a random per-action id, kept for the replay check) — never a token.
 *  With `bodies`, the JSON body of each answer is kept too (for the public-fields check); reading a body
 *  takes a moment, so a spec that looks at bodies first waits for `settled(log)`. */
const READS = new WeakMap();      // log → the body reads still in flight
function recordCommerce(page, who, log, { bodies = false } = {}) {
  page.on('response', (res) => {
    const req = res.request();
    const url = req.url();
    if (!url.startsWith(COMMERCE)) return;
    const u = new URL(url);
    const entry = { who, method: req.method(), path: u.pathname + u.search, status: res.status() };
    const key = req.headers()['idempotency-key'];
    if (key) entry.idempotencyKey = key;
    log.push(entry);
    if (bodies && req.method() === 'GET') {
      const read = res.json().then((body) => { entry.body = body; }, () => { /* no JSON body (a navigation away) */ });
      READS.set(log, [...(READS.get(log) ?? []), read]);
    }
  });
}

/** Every answer the page has received so far is recorded WITH its body: the page is idle and no body read
 *  is in flight. (Needed before concluding that something is ABSENT from what the browser received.) */
async function settled(page, log) {
  await page.waitForLoadState('networkidle');
  for (;;) {
    const reads = READS.get(log) ?? [];
    await Promise.all(reads);
    if ((READS.get(log) ?? []).length === reads.length) return;
  }
}

/** The WP-C9 MEMBER routes (private: need authority in the shop / business). `GET /shops/{id}/hours`,
 *  `/items` and the caller's own `/basket` are not among them. */
const MEMBER_ROUTE = new RegExp('/api/v1/(shops/[^/]+/(branch|settings|hours/exceptions|catalogue|offers|inventory|baskets|shop-orders)\\b'
  + '|businesses/[^/]+/suppliers\\b)');
const memberCalls = (log, who) => log.filter((c) => c.who === who && c.method !== 'OPTIONS'
  && (MEMBER_ROUTE.test(c.path) || (/\/api\/v1\/shops\/[^/]+\/hours$/.test(c.path.split('?')[0]) && c.method === 'PUT')));

/** The element lies BELOW the fixed site navbar (not under it, where a pointer cannot reach it). */
async function expectClearOfNavbar(page, locator, what) {
  await expect(locator).toBeVisible();
  await page.evaluate(() => window.scrollTo(0, 0));
  const nav = await page.locator('nav.navbar').boundingBox();
  const box = await locator.boundingBox();
  expect(box.y, `${what} starts below the navbar`).toBeGreaterThanOrEqual(nav.y + nav.height);
}

/** The page is no wider than the screen: nothing scrolls sideways. */
async function expectNoSidewaysScroll(page, where) {
  const { scrollWidth, clientWidth } = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth, clientWidth: document.documentElement.clientWidth,
  }));
  expect(scrollWidth, `${where}: the document is as wide as the screen`).toBeLessThanOrEqual(clientWidth);
}

/** Click something that sends one Commerce request; returns that response. */
async function clickAndWait(page, locator, method, pathPattern) {
  const [res] = await Promise.all([
    page.waitForResponse((r) => r.request().method() === method && pathPattern.test(new URL(r.url()).pathname)),
    locator.click(),
  ]);
  return res;
}

/** Whole currency units shown in a money text ("KES 1,200" → 1200). The specs use whole-unit prices. */
const unitsIn = (text) => Number(text.replace(/[^0-9.−-]/g, '').replace('−', '-'));

/** Every key (at any depth) of a JSON value. */
function allKeys(value, out = new Set()) {
  if (Array.isArray(value)) value.forEach((v) => allKeys(v, out));
  else if (value && typeof value === 'object') {
    for (const [k, v] of Object.entries(value)) { out.add(k); allKeys(v, out); }
  }
  return out;
}

/** Field names that must never be in a public / discovery / customer response (contract §10): stock
 *  quantities and thresholds, SKU, the ledger, supplier data, sales figures, offer authorship. (Member
 *  identities are checked by VALUE — a person's id must not occur — since a customer's own records name
 *  the customer.) */
const PRIVATE_KEY = /^(stock_qty|low_stock_threshold|is_low_stock|sku|balance_after|ledger|cost_cents|supplier(_.*)?|suppliers|sales(_.*)?|.*_sold|sold_.*|revenue(_.*)?|order_count|orders_count|created_by|ended_by)$/;

function writeEvidence(name, value) {
  fs.mkdirSync(OUTPUT_ROOT, { recursive: true });
  fs.writeFileSync(path.join(OUTPUT_ROOT, name), JSON.stringify(value, null, 1));
}

/** ISO date `days` from now (a shop-local date for an hours exception). */
const dateIn = (days) => new Date(Date.now() + days * 86_400_000).toISOString().slice(0, 10);

module.exports = {
  DOWNSTREAM, COMMERCE, newPoint, locatedAt,
  commerceToken, commerceApi, makePerson, answer, ok, createBusiness, signInViaUi, recordCommerce, settled, memberCalls,
  expectClearOfNavbar, expectNoSidewaysScroll, clickAndWait, unitsIn, allKeys, PRIVATE_KEY, writeEvidence, dateIn,
};
