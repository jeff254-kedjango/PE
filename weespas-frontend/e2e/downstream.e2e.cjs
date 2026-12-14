// Commerce + InSAR from a signed-in browser, against the REAL services — commerce and the InSAR
// read API both check the shared account auth epoch on every request (run-auth-e2e.sh with
// E2E_DOWNSTREAM=1 starts them on this run's Redis):
//
//  * commerce works with the token the page minted; a credential change on THIS device makes the
//    page mint a fresh commerce token instead of reusing the revoked one (which the real commerce
//    refuses);
//  * commerce refusing a token (simulated expiry: requests carrying that one token are answered
//    401 in transit) → one re-mint, Weespas session kept; refusing every token → no retry loop;
//  * the Weespas session revoked on another device → a commerce page signs the browser out ONCE;
//    signing in again restores commerce with a fresh token;
//  * InSAR: a measured 0.0 mm/yr is shown as 0.0, an unmeasured building as "no data" (sidebar,
//    tooltip, CSV), a structural HIGH survives on an unmeasured building, and a token revoked
//    while the map is open ends the map and goes to sign-in once — sign-in brings the map back.
const fs = require('fs');
const { test, expect } = require('@playwright/test');
const {
  newPerson, signUpViaApi, apiContext, storedToken, passwordLoginViaUi, card, PASSWORD,
} = require('./helpers.cjs');

const DOWNSTREAM = process.env.E2E_DOWNSTREAM === '1';
const COMMERCE = process.env.E2E_COMMERCE_URL;
const INSAR_WEB = process.env.E2E_INSAR_WEB_URL;
const FIXTURE = DOWNSTREAM ? JSON.parse(process.env.E2E_INSAR_FIXTURE) : null;

test.skip(!DOWNSTREAM, 'needs commerce + InSAR: run with E2E_DOWNSTREAM=1 (see run-auth-e2e.sh)');

// ---- helpers ----------------------------------------------------------------------------

async function signInViaUi(page, email, password = PASSWORD) {
  await passwordLoginViaUi(page, email, password);
  await expect.poll(() => storedToken(page)).not.toBeNull();
  await page.waitForURL((u) => !u.pathname.startsWith('/login'));
  return storedToken(page);
}

/** Client-side navigation (no reload — the page keeps its in-memory caches). */
async function spaNavigate(page, path) {
  await page.evaluate((p) => {
    window.history.pushState({}, '', p);
    window.dispatchEvent(new PopStateEvent('popstate'));
  }, path);
}

/** Every commerce request (bearer + status) and every commerce-token mint the page makes. */
function recordCommerce(page) {
  const log = { calls: [], mints: [] };
  page.on('response', async (res) => {
    const req = res.request();
    const url = req.url();
    if (url.startsWith(COMMERCE)) {
      log.calls.push({ path: new URL(url).pathname, token: (req.headers().authorization || '').slice(7), status: res.status() });
    } else if (url.includes('/commerce/session-token')) {
      const body = res.ok() ? await res.json().catch(() => null) : null;
      log.mints.push({ weespas: (req.headers().authorization || '').slice(7), status: res.status(), token: body?.token ?? null });
    }
  });
  return log;
}

/** Real page loads of the Weespas sign-in page. */
function recordLoginLoads(page) {
  const loads = [];
  page.on('request', (r) => {
    if (r.isNavigationRequest() && r.frame() === page.mainFrame() && new URL(r.url()).pathname === '/login') loads.push(r.url());
  });
  return loads;
}

async function commerceStatusWith(token) {
  const api = await apiContext();
  const res = await api.get(`${COMMERCE}/api/v1/weesstock/markets`, { headers: { Authorization: `Bearer ${token}` } });
  const status = res.status();
  await api.dispose();
  return status;
}

async function changePasswordElsewhere(person, next) {
  const other = await apiContext(person.token);
  const res = await other.post('auth/change-password', { data: { old_password: PASSWORD, new_password: next } });
  expect(res.status(), await res.text()).toBe(200);
  await other.dispose();
}

async function openMarkets(page) {
  await page.goto('/markets');
  await expect(page.getByTestId('markets-empty').or(page.getByRole('table'))).toBeVisible();
}

// ---- commerce ---------------------------------------------------------------------------

test.describe('commerce with an authenticated browser session', () => {
  test('a credential change on this device replaces the commerce token instead of reusing it', async ({ page }) => {
    const person = await signUpViaApi(newPerson('commerce'));
    const log = recordCommerce(page);
    const w1 = await signInViaUi(page, person.email);
    await openMarkets(page);
    const c1 = log.calls.find((c) => c.path.endsWith('/weesstock/markets'));
    expect(c1.status).toBe(200);
    expect(log.mints.at(-1).weespas).toBe(w1);

    // Change the password through the UI (this device adopts the fresh Weespas token).
    await spaNavigate(page, '/profile');
    await page.getByRole('button', { name: 'Edit Profile' }).click();
    const pw = page.getByRole('dialog', { name: 'Edit profile' }).locator('section.edit-section', { has: page.getByRole('heading', { name: 'Password', exact: true }) });
    await pw.getByRole('button', { name: 'Change' }).click();
    await pw.getByLabel('Current password').fill(PASSWORD);
    await pw.getByLabel('New password').fill('commerce-new-pass-1');
    await pw.getByRole('button', { name: 'Update password' }).click();
    await expect(pw.getByRole('status')).toContainText('Password updated');
    const w2 = await storedToken(page);
    expect(w2).not.toBe(w1);
    expect(await commerceStatusWith(c1.token)).toBe(401);   // the real commerce refuses the old token

    // Back to commerce WITHOUT a reload: a fresh commerce token, minted from the fresh Weespas one.
    const before = log.calls.length;
    await spaNavigate(page, '/markets/not-a-listed-seller');
    await expect.poll(() => log.calls.slice(before).length).toBeGreaterThan(0);
    const after = log.calls.slice(before);
    expect(after.every((c) => c.token !== c1.token)).toBe(true);
    expect(after.every((c) => c.status !== 401)).toBe(true);
    expect(log.mints.at(-1)).toMatchObject({ weespas: w2, status: 200 });
    expect(await commerceStatusWith(after[0].token)).toBe(200);
    expect(new URL(page.url()).pathname).toBe('/markets/not-a-listed-seller');
  });

  test('a refused commerce token is renewed once; the Weespas session is kept', async ({ page }) => {
    const person = await signUpViaApi(newPerson('renew'));
    const log = recordCommerce(page);
    const w1 = await signInViaUi(page, person.email);
    await openMarkets(page);
    const c1 = log.calls.at(-1).token;
    // JWTs carry a 1-second `iat` and RS256 is deterministic: a re-mint inside the same second
    // would be byte-identical to c1 (a real renewal follows an epoch change or an expiry, so it
    // always differs). Step past that second so the renewal is a different token.
    await page.waitForTimeout(1100);

    // Simulated expiry of exactly this commerce token: requests carrying it are answered 401.
    await page.route(`${COMMERCE}/**`, (route) => {
      const auth = route.request().headers().authorization || '';
      return auth === `Bearer ${c1}`
        ? route.fulfill({ status: 401, contentType: 'application/json', body: '{"detail":"Token expired"}' })
        : route.fallback();
    });
    const mintsBefore = log.mints.length;
    const before = log.calls.length;
    await spaNavigate(page, '/markets/seller-after-expiry');

    await expect.poll(() => log.calls.slice(before).some((c) => c.token !== c1 && c.status !== 401)).toBe(true);
    await page.waitForTimeout(1500);
    expect(log.mints.length - mintsBefore).toBe(1);              // exactly one renewal
    expect(log.mints.at(-1)).toMatchObject({ weespas: w1, status: 200 });
    expect(await storedToken(page)).toBe(w1);                    // Weespas session untouched
    expect(new URL(page.url()).pathname).toBe('/markets/seller-after-expiry');
  });

  test('commerce refusing every token does not loop and does not sign the user out', async ({ page }) => {
    const person = await signUpViaApi(newPerson('noloop'));
    const log = recordCommerce(page);
    const w1 = await signInViaUi(page, person.email);
    await page.waitForLoadState('networkidle');
    // The home page's own mint must be COUNTED before the baseline. `networkidle` alone did not
    // ensure it: the page can start that mint after the network went quiet, and the recorder pushes
    // a mint only once its body is read — measured 1 run in 10 counting it AFTER the baseline (3
    // mints instead of 2, from the trace: the home mint, then this load's mint + one renewal).
    await expect.poll(() => log.mints.length, { message: "the home page's own commerce-token mint" }).toBeGreaterThan(0);
    await page.route(`${COMMERCE}/**`, (route) => route.fulfill({ status: 401, contentType: 'application/json', body: '{"detail":"Session revoked"}' }));
    const loginLoads = recordLoginLoads(page);
    const mintsBefore = log.mints.length;
    const callsBefore = log.calls.length;
    await page.goto('/markets');
    await expect(page.getByRole('alert')).toContainText('Couldn’t load the market');
    await page.waitForTimeout(6000);
    // This page load's mint + ONE renewal; the commerce endpoint was asked a bounded number of times.
    expect(log.mints.length - mintsBefore).toBe(2);
    expect(log.calls.length - callsBefore).toBeLessThanOrEqual(4);
    expect(loginLoads).toEqual([]);
    expect(await storedToken(page)).toBe(w1);
  });

  test('a Weespas session revoked elsewhere signs the browser out once; signing in again restores commerce', async ({ page }) => {
    const person = await signUpViaApi(newPerson('wrevoked'));
    const log = recordCommerce(page);
    const w1 = await signInViaUi(page, person.email);
    await openMarkets(page);
    const c1 = log.calls.at(-1).token;

    await changePasswordElsewhere(person, 'elsewhere-pass-1');
    const loginLoads = recordLoginLoads(page);
    const sinceRevocation = log.calls.length;
    await spaNavigate(page, '/markets/seller-after-revocation');

    // Real commerce refuses c1 → re-mint with w1 → Weespas refuses w1 → signed out, once.
    await page.waitForURL('**/login');
    await page.waitForTimeout(2000);
    expect(loginLoads).toHaveLength(1);
    expect(await storedToken(page)).toBeNull();
    const refused = log.calls.slice(sinceRevocation).filter((c) => c.token === c1);
    expect(refused.length).toBeGreaterThan(0);
    expect(refused.every((c) => c.status === 401)).toBe(true);   // the REAL commerce refusing c1
    expect(log.mints.filter((m) => m.weespas === w1).at(-1).status).toBe(401);

    const redirects = loginLoads.length;        // the sign-in below loads /login itself
    const w2 = await signInViaUi(page, person.email, 'elsewhere-pass-1');
    const before = log.calls.length;
    await openMarkets(page);
    const fresh = log.calls.slice(before);
    expect(fresh.length).toBeGreaterThan(0);
    expect(fresh.every((c) => c.status === 200 && c.token !== c1)).toBe(true);
    expect(log.mints.at(-1)).toMatchObject({ weespas: w2, status: 200 });
    expect(loginLoads).toHaveLength(redirects + 1);  // + only the sign-in page we opened: no loop
  });
});

// ---- InSAR ------------------------------------------------------------------------------

/** Open the risk map the way a person does — the Services menu — and return the token Weespas
 *  minted for the deep-link (read off the navigation, before InSAR strips it from the URL). */
async function openRiskMapViaUi(page, isMobile) {
  const nav = page.waitForRequest((r) => r.isNavigationRequest() && r.url().startsWith(INSAR_WEB));
  if (isMobile) {
    await page.getByRole('button', { name: 'Open menu' }).click();
    await page.locator('button.drawer__link--group', { hasText: 'Services' }).click();
    await page.locator('button.drawer__sublink', { hasText: 'InSAR' }).click();
  } else {
    // The Services menu opens on hover / focus (a click toggles it).
    await page.locator('button.navbar__help-trigger').hover();
    await page.getByRole('menuitem', { name: /InSAR/ }).click();
  }
  const wt = new URL((await nav).url()).searchParams.get('wt');
  expect(wt).toBeTruthy();
  await expect(page.getByRole('button', { name: /Download CSV/ })).toBeVisible({ timeout: 30_000 });
  return wt;
}

/** A Weespas-style deep-link to one building (same format Weespas builds: ?wt&aoi&building). */
async function focusBuilding(page, wt, buildingId) {
  await page.goto(`${INSAR_WEB}/?wt=${encodeURIComponent(wt)}&aoi=${FIXTURE.aoi}&building=${buildingId}`);
  // The city workspace: the building's readings are in the Details panel (a side panel on a wide screen, the
  // bottom sheet on a narrow one). `insar-building` is the selected study-area building's panel; the container
  // returned is the whole Details panel, because the block and study-area statements sit beside it.
  const building = page.getByTestId('insar-building');
  await expect(building).toBeVisible({ timeout: 30_000 });
  await expect(building.getByText(`Building #${buildingId}`).first()).toBeVisible();
  const side = page.locator('aside[aria-label="Details"], [data-testid="sheet"]').filter({ has: building }).first();
  return side;
}

const metric = (side, label) =>
  side.locator('div.p-3', { has: side.page().getByText(label, { exact: true }) }).locator('div.text-base');

/** Hover the map until the tooltip names `buildingId` (the deep-link flew it to the centre; on a
 *  small viewport a neighbour can sit under the exact centre pixel, so search outward a little). */
async function tooltipFor(page, buildingId) {
  await page.waitForTimeout(1500);               // the deep-link fly-to (900 ms) settles
  // On a narrow screen the sidebar sits under the map and the deep-link scrolls the analysis
  // into view, which can push the map's centre off-screen: bring the map back first.
  const canvas = page.locator('canvas.maplibregl-canvas');
  // (Not scrollIntoViewIfNeeded: it waits for a "stable" element, and the map animates.)
  await page.evaluate(() => window.scrollTo(0, 0));
  const box = await canvas.boundingBox();
  const tip = page.locator('.deck-tooltip');
  const seen = [];
  for (let r = 0; r <= 40; r += 8) {
    const steps = r === 0 ? 1 : 8;
    for (let a = 0; a < steps; a++) {
      const t = (a / steps) * 2 * Math.PI;
      await page.mouse.move(box.x + box.width / 2 + r * Math.cos(t), box.y + box.height / 2 + r * Math.sin(t));
      await page.waitForTimeout(60);
      if (!(await tip.isVisible().catch(() => false))) continue;
      const text = (await tip.innerText()).trim();
      if (text.startsWith(`building #${buildingId}\n`)) return text;
      seen.push(text.split('\n')[0]);
    }
  }
  throw new Error(`no tooltip for building #${buildingId} near the map centre (saw: ${[...new Set(seen)].join(', ') || 'none'})`);
}

test.describe('InSAR presentation of measured zero vs. no data', () => {
  test('sidebar, tooltip and CSV keep 0.0 and "no data" apart; HIGH survives', async ({ page, isMobile }) => {
    test.setTimeout(240_000);   // three deep-links, hover searches and a download
    const person = await signUpViaApi(newPerson('insar'));
    await signInViaUi(page, person.email);
    const wt = await openRiskMapViaUi(page, isMobile);
    // Map tooltips are a hover affordance; a touch screen has no hover. Checked on desktop only
    // (recorded, not silently dropped); every sidebar / CSV check below runs on both projects.
    const hoverTooltips = !isMobile;
    if (!hoverTooltips) {
      test.info().annotations.push({ type: 'not-applicable', description: 'map hover tooltip: no hover on a touch device' });
    }

    // Measured zero: a number, 0.0 — not "no data", not hidden.
    let side = await focusBuilding(page, wt, FIXTURE.zero);
    await expect(metric(side, 'Subsidence V')).toContainText('0.0');
    await expect(side.getByText('No data · ground movement not measured')).toHaveCount(0);
    // The word in brackets is the data's ORIGIN (lib/bundle.ts deformationWord): "measured" for satellite-derived data,
    // "simulated" for generated demonstration data — the fixture is a copy of whichever generation is active. What this
    // test is about is that a measured zero reads 0.0 and never "no data".
    if (hoverTooltips) expect(await tooltipFor(page, FIXTURE.zero)).toMatch(/velocity: 0\.0 mm\/yr \((measured|simulated)\)/);

    // Unmeasured: explicitly no data — no reading, no collapse score, no ranks, not "stable".
    side = await focusBuilding(page, wt, FIXTURE.dead);
    await expect(side.getByText('No data · ground movement not measured')).toBeVisible();
    await expect(side.getByText(/Ground stable/)).toHaveCount(0);
    await expect(metric(side, 'Subsidence V')).toHaveText('—mm/yr');
    await expect(side.getByText('Collapse score', { exact: true }).locator('..')).toHaveText(/Collapse score\s*No data/i);
    await expect(side.getByText('this building not measured')).toBeVisible();
    await expect(side.getByText(/pct in block/)).toHaveCount(0);
    if (hoverTooltips) {
      const deadTip = await tooltipFor(page, FIXTURE.dead);
      expect(deadTip).toContain('velocity: no data');
      expect(deadTip).toContain('NO DATA (not stable)');
      expect(deadTip).not.toMatch(/STABLE\b(?! \))|0\.0 mm/);
    }

    // Unmeasured but structurally flagged: the HIGH tier is preserved.
    side = await focusBuilding(page, wt, FIXTURE.flagged);
    await expect(side.getByText(/Act soon/)).toBeVisible();
    if (hoverTooltips) expect(await tooltipFor(page, FIXTURE.flagged)).toContain('tier: HIGH');

    // CSV export: empty numeric fields + NO_DATA for the unmeasured one, 0.000 for the zero,
    // HIGH kept, and never "NaN" anywhere.
    const [download] = await Promise.all([
      page.waitForEvent('download'),
      page.getByRole('button', { name: /Download CSV/ }).click(),
    ]);
    const csv = fs.readFileSync(await download.path(), 'utf8');
    const lines = csv.split('\n').filter((l) => l && !l.startsWith('#'));
    const badCells = lines.flatMap((l) => l.split(',')).filter((c) => /^[-+]?(nan|inf(inity)?|undefined|null)$/i.test(c));
    expect(badCells).toEqual([]);
    const cols = lines[0].split(',');
    const row = (id) => {
      const cells = lines.find((l) => l.startsWith(`${id},`)).split(',');
      return Object.fromEntries(cols.map((c, i) => [c, cells[i]]));
    };
    const dead = row(FIXTURE.dead);
    expect(dead).toMatchObject({
      danger_tier: 'NO_DATA', insar_measured: 'no', collapse_score: '', velocity_mm_yr: '',
      velocity_sigma_mm_yr: '', ew_drift_mm_yr: '', coherence_end: '',
    });
    expect(row(FIXTURE.zero)).toMatchObject({ insar_measured: 'yes', velocity_mm_yr: '0.000' });
    expect(row(FIXTURE.flagged)).toMatchObject({ danger_tier: 'HIGH', insar_measured: 'no', velocity_mm_yr: '' });
    expect(Number(row(FIXTURE.flagged).collapse_score)).toBeGreaterThan(0);
  });
});

test.describe('InSAR with a revoked Weespas session', () => {
  test('the map ends, sign-in happens once, and signing in again brings the map back', async ({ page, isMobile }) => {
    const person = await signUpViaApi(newPerson('insarrev'));
    await signInViaUi(page, person.email);
    const wt = await openRiskMapViaUi(page, isMobile);
    const insarApi = await apiContext();
    expect((await insarApi.get(`${process.env.E2E_INSAR_API_URL}/aois`, { headers: { Authorization: `Bearer ${wt}` } })).status()).toBe(200);

    await changePasswordElsewhere(person, 'insar-elsewhere-1');
    expect((await insarApi.get(`${process.env.E2E_INSAR_API_URL}/aois`, { headers: { Authorization: `Bearer ${wt}` } })).status()).toBe(401);
    await insarApi.dispose();

    // Switch area: the next data request is refused → the map is replaced by "session ended".
    const dataWithRevoked = [];
    page.on('request', (r) => {
      if (r.url().startsWith(`${INSAR_WEB}/api/`) && r.headers().authorization === `Bearer ${wt}`) dataWithRevoked.push(r.url());
    });
    const loginLoads = recordLoginLoads(page);
    await page.getByRole('button', { name: /Download CSV/ }).waitFor();
    // the area picker: now the study-area <select> of the workspace's layer panel (opened first when collapsed)
    const picker = page.getByTestId('aoi-select');
    if (!(await picker.isVisible())) {
      const open = page.getByTestId('layers-open').or(page.getByTestId('sheet-tab-layers')).first();
      await open.click();
    }
    const other = await picker.locator('option').evaluateAll(
      (options, current) => options.map((o) => o.value).find((v) => v && v !== current), await picker.inputValue());
    expect(other, 'a second study area to switch to').toBeTruthy();
    await picker.selectOption(other);
    await expect(page.getByRole('alert')).toContainText('Your session has ended');
    await expect(page.getByRole('button', { name: /Download CSV/ })).toHaveCount(0);

    await page.waitForURL((u) => u.pathname === '/login' && u.searchParams.get('next') === 'insar');
    await page.waitForTimeout(1500);
    expect(loginLoads).toHaveLength(1);
    expect(dataWithRevoked).toHaveLength(1);          // the refused request — never re-sent

    // Sign in again → Weespas mints a fresh token → straight back onto the map.
    const back = page.waitForRequest((r) => r.isNavigationRequest() && r.url().startsWith(INSAR_WEB));
    // On the sign-in page the redirect landed on (it carries ?next=insar — no fresh page.goto).
    const c = card(page);
    await c.getByRole('button', { name: 'Email', exact: true }).click();
    await c.getByLabel('Email').fill(person.email);
    await c.getByLabel('Password', { exact: true }).fill('insar-elsewhere-1');
    await c.getByRole('button', { name: 'Sign In', exact: true }).click();
    const freshWt = new URL((await back).url()).searchParams.get('wt');
    expect(freshWt).not.toBe(wt);
    await expect(page.getByRole('button', { name: /Download CSV/ })).toBeVisible({ timeout: 30_000 });
    await page.waitForTimeout(2000);
    await expect(page.getByRole('button', { name: /Download CSV/ })).toBeVisible();
    expect(loginLoads).toHaveLength(1);
  });
});
