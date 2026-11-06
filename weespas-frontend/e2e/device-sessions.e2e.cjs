// Per-device sign-out through the real app, with THREE independent browser contexts — three
// separate "devices" of one account, each signed in through the actual sign-in page (no shared
// storage, no mocked authentication) — against the real Weespas, commerce and InSAR services
// (run-auth-e2e.sh with E2E_DOWNSTREAM=1). Commerce and InSAR ask the Weespas session authority
// on every request (SECURITY.md §11.12) — Redis has no part in any decision here.
//
// Device A signs device B out from Preferences → Active devices. Then, checked against the real
// services: B's Weespas token is refused (session_revoked); B's previously minted commerce and
// InSAR tokens are refused by commerce and InSAR themselves; B's browser is sent to sign-in once,
// at its next authenticated request; A and C stay signed in, downstream included; the account
// epoch does not move. Then the account-wide "Sign out of all other devices" keeps its own
// semantics, and finally a device signs ITSELF out.
const { test, expect } = require('@playwright/test');
const { newPerson, signUpViaApi, apiContext, storedToken, passwordLoginViaUi } = require('./helpers.cjs');

const DOWNSTREAM = process.env.E2E_DOWNSTREAM === '1';
const COMMERCE = process.env.E2E_COMMERCE_URL;
const INSAR_API = process.env.E2E_INSAR_API_URL;
const INSAR_WEB = process.env.E2E_INSAR_WEB_URL;

test.skip(!DOWNSTREAM, 'needs commerce + InSAR: run with E2E_DOWNSTREAM=1 (see run-auth-e2e.sh)');
// One journey across three browsers; the mobile project would only repeat it at another size.
test.skip(({ isMobile }) => isMobile, 'multi-device journey runs once, on the desktop project');

const AGENTS = {
  A: 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36',
  B: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:125.0) Gecko/20100101 Firefox/125.0',
  C: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 14_4) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Safari/605.1.15',
};
const LABEL = { A: 'Chrome on Linux', B: 'Firefox on Windows', C: 'Safari on macOS' };

const sidOf = (token) =>
  JSON.parse(Buffer.from(token.split('.')[1], 'base64url').toString('utf8')).sid;

async function status(url, token) {
  const api = await apiContext();
  const res = await api.get(url, { headers: { Authorization: `Bearer ${token}` } });
  const code = res.status();
  const body = await res.json().catch(() => ({}));
  await api.dispose();
  return { code, reason: body?.detail?.code ?? body?.detail ?? null };
}
const weespasMe = (t) => status(`${process.env.E2E_API_URL}/auth/me`, t);
const commerceSaves = (t) => status(`${COMMERCE}/api/v1/me/saves`, t);
const insarAois = (t) => status(`${INSAR_API}/aois`, t);

/** A new, isolated browser context = a separate device, signed in through the real UI. */
async function device(browser, name, person) {
  const context = await browser.newContext({ userAgent: AGENTS[name], viewport: { width: 1280, height: 800 } });
  const page = await context.newPage();
  await passwordLoginViaUi(page, person.email, person.password);
  await expect.poll(() => storedToken(page)).not.toBeNull();
  await page.waitForURL((u) => !u.pathname.startsWith('/login'));
  return { name, context, page, token: await storedToken(page) };
}

/** The commerce token this device's page minted (it opens the markets board).
 *
 * Each mint's body is read the moment its response arrives, and the LATEST one is returned once the
 * board is shown — the token the markets page holds. Waiting for "the next mint response" instead
 * could catch a mint fired by the page being LEFT (the home page mints too, right after sign-in),
 * whose body the navigation then discards: measured once in a full run ("Response body is not
 * available for a response that was navigated away from"). */
async function commerceTokenOf(d) {
  const tokens = [];
  const onResponse = async (r) => {
    if (!r.url().includes('/commerce/session-token') || !r.ok()) return;
    const body = await r.json().catch(() => null);   // a mint by the page being left may lose its body
    if (body?.token) tokens.push(body.token);
  };
  d.page.on('response', onResponse);
  try {
    await d.page.goto('/markets');
    await expect(d.page.getByTestId('markets-empty').or(d.page.getByRole('table'))).toBeVisible();
    await expect.poll(() => tokens.length, { message: 'the markets page minted a commerce token' }).toBeGreaterThan(0);
    return tokens.at(-1);
  } finally {
    d.page.off('response', onResponse);
  }
}

/** The InSAR token this device's page minted when opening the risk map from the menu. */
async function insarTokenOf(d) {
  await d.page.goto('/');
  const nav = d.page.waitForRequest((r) => r.isNavigationRequest() && r.url().startsWith(INSAR_WEB));
  await d.page.locator('button.navbar__help-trigger').hover();
  await d.page.getByRole('menuitem', { name: /InSAR/ }).click();
  const wt = new URL((await nav).url()).searchParams.get('wt');
  await expect(d.page.getByRole('button', { name: /Download CSV/ })).toBeVisible({ timeout: 30_000 });
  return wt;
}

async function openDevices(page) {
  await page.goto('/profile');
  await page.getByRole('button', { name: 'Preferences' }).click();
  const prefs = page.getByRole('dialog', { name: 'Preferences' });
  await expect(prefs.getByRole('heading', { name: 'Active devices' })).toBeVisible();
  return prefs;
}

const rowOf = (prefs, label) => prefs.locator('.prefs-session', { hasText: label });

test('one device signed out from another: genuinely revoked everywhere, the others keep working', async ({ browser }) => {
  test.setTimeout(240_000);
  const person = await signUpViaApi(newPerson('devices'));
  const A = await device(browser, 'A', person);
  const B = await device(browser, 'B', person);
  const C = await device(browser, 'C', person);
  expect(new Set([A, B, C].map((d) => sidOf(d.token))).size).toBe(3);

  // Downstream credentials each device holds BEFORE the sign-out.
  const bCommerce = await commerceTokenOf(B);
  const bInsar = await insarTokenOf(B);
  const cCommerce = await commerceTokenOf(C);
  const cInsar = await insarTokenOf(C);
  for (const t of [bCommerce, cCommerce]) expect((await commerceSaves(t)).code).toBe(200);
  for (const t of [bInsar, cInsar]) expect((await insarAois(t)).code).toBe(200);
  expect(sidOf(bCommerce)).toBe(sidOf(B.token));
  expect(sidOf(bInsar)).toBe(sidOf(B.token));

  // A sees all three devices, itself marked current.
  const prefs = await openDevices(A.page);
  for (const n of ['A', 'B', 'C']) await expect(rowOf(prefs, LABEL[n])).toBeVisible();
  await expect(rowOf(prefs, LABEL.A).getByText('Current', { exact: true })).toBeVisible();
  await expect(rowOf(prefs, LABEL.B).getByText('Current', { exact: true })).toHaveCount(0);

  // A signs B out. The row stays until the server confirms.
  const [revoke] = await Promise.all([
    A.page.waitForResponse((r) => r.url().endsWith(`/me/sessions/${sidOf(B.token)}`) && r.request().method() === 'DELETE'),
    rowOf(prefs, LABEL.B).getByRole('button', { name: `Sign out ${LABEL.B}` }).click(),
  ]);
  expect(revoke.status()).toBe(200);                                     // the backend confirmed…
  expect((await revoke.json()).propagation).toBe('complete');            // …on every service
  await expect(prefs.getByText(`Signed out ${LABEL.B} on every service.`)).toBeVisible();
  await expect(rowOf(prefs, LABEL.B)).toHaveCount(0);
  await expect(rowOf(prefs, LABEL.A)).toBeVisible();
  await expect(rowOf(prefs, LABEL.C)).toBeVisible();

  // B is revoked on every service — checked against the services, not the page.
  expect(await weespasMe(B.token)).toEqual({ code: 401, reason: 'session_revoked' });
  expect((await commerceSaves(bCommerce)).code).toBe(401);
  expect((await insarAois(bInsar)).code).toBe(401);
  expect((await status(`${process.env.E2E_API_URL}/insar/verify`, bInsar)).code).toBe(401);
  expect((await status(`${process.env.E2E_API_URL}/commerce/session-token`, B.token)).code).toBe(401);

  // B's browser: at its next authenticated request it is signed out and sent to sign-in, once.
  const loginLoads = [];
  B.page.on('request', (r) => {
    if (r.isNavigationRequest() && r.frame() === B.page.mainFrame() && new URL(r.url()).pathname === '/login') loginLoads.push(r.url());
  });
  await B.page.goto('/profile');
  await B.page.getByRole('button', { name: 'Preferences' }).click().catch(() => undefined);
  await B.page.waitForURL('**/login');
  await B.page.waitForTimeout(1500);
  expect(loginLoads).toHaveLength(1);
  expect(await storedToken(B.page)).toBeNull();
  await B.page.goto('/profile');
  await expect(B.page.getByRole('button', { name: 'Edit Profile' })).toHaveCount(0);
  // ...and the risk map in B's browser, with B's old InSAR token, does not open.
  await B.page.goto(`${INSAR_WEB}/?wt=${encodeURIComponent(bInsar)}`);
  await expect(B.page.getByRole('alert')).toBeVisible({ timeout: 30_000 });
  await expect(B.page.getByRole('button', { name: /Download CSV/ })).toHaveCount(0);

  // A and C keep working — Weespas and their own downstream credentials.
  expect((await weespasMe(A.token)).code).toBe(200);
  expect((await weespasMe(C.token)).code).toBe(200);
  expect((await commerceSaves(cCommerce)).code).toBe(200);
  expect((await insarAois(cInsar)).code).toBe(200);
  await A.page.reload();
  await expect(A.page.getByRole('button', { name: 'Preferences' })).toBeVisible();
  await C.page.goto('/profile');
  await expect(C.page.getByRole('button', { name: 'Edit Profile' })).toBeVisible();

  // ---- account-wide "Sign out of all other devices" keeps its established behaviour ----
  const prefsA = await openDevices(A.page);
  await prefsA.getByRole('button', { name: 'Sign out of all other devices' }).click();
  const [all] = await Promise.all([
    A.page.waitForResponse((r) => r.url().endsWith('/me/sessions') && r.request().method() === 'DELETE'),
    prefsA.getByRole('button', { name: 'Confirm' }).click(),
  ]);
  expect(all.status()).toBe(200);
  const fresh = (await all.json()).token;
  expect(sidOf(fresh)).toBe(sidOf(A.token));                     // this device: same session, new token
  await expect(prefsA.getByRole('status')).toHaveText('Signed out of every other device on every service. This device is still signed in.');
  expect(await storedToken(A.page)).toBe(fresh);
  expect((await weespasMe(fresh)).code).toBe(200);
  expect(await weespasMe(C.token)).toEqual({ code: 401, reason: 'session_revoked' });
  expect((await commerceSaves(cCommerce)).code).toBe(401);
  expect((await insarAois(cInsar)).code).toBe(401);
  await expect(rowOf(prefsA, LABEL.C)).toHaveCount(0);
  await C.page.goto('/profile');
  await C.page.waitForURL('**/login');

  // ---- a device signs ITSELF out from the list ----
  await expect(rowOf(prefsA, LABEL.A)).toBeVisible();
  const [self] = await Promise.all([
    A.page.waitForResponse((r) => r.url().endsWith(`/me/sessions/${sidOf(fresh)}`) && r.request().method() === 'DELETE'),
    rowOf(prefsA, LABEL.A).getByRole('button', { name: 'Sign out this device' }).click(),
  ]);
  expect(self.status()).toBe(200);
  await A.page.waitForURL('**/login');
  expect(await storedToken(A.page)).toBeNull();
  expect(await weespasMe(fresh)).toEqual({ code: 401, reason: 'session_revoked' });

  for (const d of [A, B, C]) await d.context.close();
});

test('Logout ends the device on the server, not only in the browser', async ({ browser }) => {
  const person = await signUpViaApi(newPerson('logout'));
  const A = await device(browser, 'A', person);
  const C = await device(browser, 'C', person);
  const revoked = A.page.waitForResponse((r) => r.url().endsWith(`/me/sessions/${sidOf(A.token)}`) && r.request().method() === 'DELETE');
  // Profile → Sign Out → confirm.
  await A.page.goto('/profile');
  await A.page.getByRole('button', { name: 'Sign Out', exact: true }).click();
  await A.page.locator('.profile-btn--danger', { hasText: 'Sign Out' }).click();
  expect((await revoked).status()).toBe(200);
  expect(await weespasMe(A.token)).toEqual({ code: 401, reason: 'session_revoked' });
  expect((await weespasMe(C.token)).code).toBe(200);
  for (const d of [A, C]) await d.context.close();
});


// ---- Redis has no say; an uncertain outcome is never shown as done ----

const { execFileSync } = require('child_process');
/** Make the real shared Redis unresponsive for `ms` (CLIENT PAUSE). */
const pauseRedis = (ms) => execFileSync('redis-cli', ['-p', String(process.env.E2E_REDIS_PORT), 'CLIENT', 'PAUSE', String(ms)]);

test('with Redis not answering, a sign-out is complete at once and enforced by every service', async ({ browser }) => {
  test.setTimeout(120_000);
  const person = await signUpViaApi(newPerson('redis-paused'));
  const A = await device(browser, 'A', person);
  const B = await device(browser, 'B', person);
  const bCommerce = await commerceTokenOf(B);
  const bInsar = await insarTokenOf(B);
  expect((await commerceSaves(bCommerce)).code).toBe(200);
  const prefs = await openDevices(A.page);
  await expect(rowOf(prefs, LABEL.B)).toBeVisible();

  pauseRedis(6000);
  const pausedAt = Date.now();
  const [revoke] = await Promise.all([
    A.page.waitForResponse((r) => r.url().endsWith(`/me/sessions/${sidOf(B.token)}`) && r.request().method() === 'DELETE'),
    rowOf(prefs, LABEL.B).getByRole('button', { name: `Sign out ${LABEL.B}` }).click(),
  ]);
  expect(revoke.status()).toBe(200);                                      // no 202 / pending state
  expect((await revoke.json()).status).toBe('revoked');
  await expect(prefs.getByText(`Signed out ${LABEL.B} on every service.`)).toBeVisible();
  await expect(rowOf(prefs, LABEL.B)).toHaveCount(0);
  // Still inside the Redis pause: refused by Weespas, commerce and InSAR — immediately.
  expect(await weespasMe(B.token)).toEqual({ code: 401, reason: 'session_revoked' });
  expect((await commerceSaves(bCommerce)).code).toBe(401);
  expect((await insarAois(bInsar)).code).toBe(401);
  expect((await weespasMe(A.token)).code).toBe(200);
  // Let the pause run out (no CLIENT UNPAUSE before Redis 6.2): the next spec signs up, and
  // one-time codes live in Redis.
  await new Promise((r) => setTimeout(r, Math.max(0, 6000 - (Date.now() - pausedAt)) + 500));
  for (const d of [A, B]) await d.context.close();
});

test('a sign-out whose outcome the server could not confirm is not shown as done; the retry is', async ({ browser }) => {
  const person = await signUpViaApi(newPerson('uncertain'));
  const A = await device(browser, 'A', person);
  const B = await device(browser, 'B', person);
  const prefs = await openDevices(A.page);
  await expect(rowOf(prefs, LABEL.B)).toBeVisible();
  // The network answers the DELETE with "outcome unknown" (as after a lost commit
  // acknowledgement); the page re-reads the REAL state, which says B is still active.
  const url = `**/me/sessions/${sidOf(B.token)}`;
  await A.page.route(url, (route) => route.request().method() === 'DELETE'
    ? route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ detail: {
        code: 'revocation_outcome_unknown',
        message: "We couldn't confirm that went through. Please try again — repeating it is safe." } }) })
    : route.continue());
  await rowOf(prefs, LABEL.B).getByRole('button', { name: `Sign out ${LABEL.B}` }).click();
  await expect(prefs.getByRole('alert')).toContainText('repeating it is safe');
  await expect(prefs.getByText(/on every service/)).toHaveCount(0);
  await expect(rowOf(prefs, LABEL.B)).toBeVisible();
  expect((await weespasMe(B.token)).code).toBe(200);                     // truthfully: still signed in
  await A.page.unroute(url);
  await rowOf(prefs, LABEL.B).getByRole('button', { name: `Sign out ${LABEL.B}` }).click();
  await expect(prefs.getByText(`Signed out ${LABEL.B} on every service.`)).toBeVisible();
  expect(await weespasMe(B.token)).toEqual({ code: 401, reason: 'session_revoked' });
  for (const d of [A, B]) await d.context.close();
});
