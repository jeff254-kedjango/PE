// M6 — the 3D city model (?view=3d) in a real browser, against the real twin API and database.
//
// SYNTHETIC fixture: the tiles are built by the real builder (PE/twin/tiles3d) from the synthetic M4 run of this
// stack, with the identities of its DISPOSABLE registry (identity scope "test"); the terrain is a synthetic level
// surface at state.twin3d.surface_m. Nothing here is evidence about a real building.
const fs = require('fs');
const { test, expect, request: playwrightRequest } = require('@playwright/test');

const state = JSON.parse(fs.readFileSync(process.env.TWIN_E2E_STATE, 'utf8'));
const T = state.twin3d;
const FIXTURE_VIEW = { center: [36.8135, -1.2885], zoom: 15.2, pitch: 55, bearing: -15 };   // the fixture's buildings

async function token(sub, role) {
  const ctx = await playwrightRequest.newContext();
  const r = await ctx.post(`${state.authority_url}/__test/token`, { data: { sub, role } });
  expect(r.ok()).toBeTruthy();
  const body = await r.json();
  await ctx.dispose();
  return body.token;
}

function capture(page, testInfo) {
  const log = { console_errors: [], page_errors: [], failed_requests: [], asset_lookups: [] };
  page.on('console', (m) => { if (m.type() === 'error') log.console_errors.push(m.text()); });
  page.on('pageerror', (e) => log.page_errors.push(String(e)));
  page.on('requestfailed', (r) => log.failed_requests.push(`${r.method()} ${r.url()} ${r.failure()?.errorText}`));
  page.on('request', (r) => { if (r.url().includes('/v1/assets/')) log.asset_lookups.push(decodeURIComponent(r.url().split('/v1/assets/')[1])); });
  return async () => {
    await testInfo.attach('browser-log.json', { body: JSON.stringify(log, null, 1), contentType: 'application/json' });
    return log;
  };
}

const hook = (page, fn, ...args) => page.evaluate(([f, a]) => window.__twin3dE2E[f](...a), [fn, args]);

/** Move the camera and wait until every tile the view needs is drawn. */
async function settle(page, view) {
  await page.waitForFunction(() => !!window.__twin3dE2E);
  if (view) await hook(page, 'jumpTo', view);
  await page.waitForFunction(() => {
    const s = window.__twin3dE2E.stats();
    return s.ready && s.settled && s.drawn > 0 && s.drawn === s.wanted && s.layers === s.drawn && s.mapLoaded && s.usableAt !== null;
  }, null, { timeout: 60_000 });
  await expect(page.getByTestId('twin3d-status')).toHaveAttribute('data-state', 'idle');
  return hook(page, 'stats');
}

/** Where a building's roof is on the page, after checking that a pick there really is that building. */
async function locate(page, ref) {
  const b = await hook(page, 'find', ref);
  expect(b, `building ${ref} is in a loaded tile`).not.toBeNull();
  const p = await hook(page, 'project', b.lon, b.lat, b.top);
  expect(await hook(page, 'pickAt', p.x, p.y)).toBe(ref);
  const box = await page.getByTestId('twin3d-map').boundingBox();
  return { building: b, x: box.x + p.x, y: box.y + p.y, clip: { x: box.x + p.x - 4, y: box.y + p.y - 4, width: 8, height: 8 } };
}

test.describe.configure({ mode: 'serial' });

test('3D opens from the 2D client, streams buildings over terrain, navigates, and 2D still works', async ({ page }, testInfo) => {
  const done = capture(page, testInfo);
  const tok = await token('weespas-user-0042', 'staff');
  await page.goto(`/?view=identity&wt=${encodeURIComponent(tok)}`);
  await expect(page.getByTestId('identity-workbench')).toBeVisible();
  await page.getByTestId('open-3d-view').click();                                  // 2D -> 3D, in place
  await expect(page.getByTestId('twin3d-view')).toBeVisible();
  await expect(page.getByRole('heading', { name: '3D city model' })).toBeVisible();
  expect(page.url()).toContain('view=3d');
  expect(page.url()).not.toContain('wt=');

  const stats = await settle(page, FIXTURE_VIEW);
  expect(stats.terrain).toBe(true);                                                // MapLibre terrain is on
  expect(stats.buildings).toBeGreaterThan(5);
  expect(stats.failed).toBe(0);
  expect(stats.usableAt).not.toBeNull();                                           // P-07's "twin:3d-usable" mark was set
  expect(await page.evaluate(() => performance.getEntriesByName('twin:3d-usable').length)).toBe(1);
  await expect(page.getByTestId('twin3d-status')).toContainText('buildings in view');
  await expect(page.getByTestId('twin3d-notices')).toContainText('not bare earth');
  await expect(page.getByTestId('twin3d-notices')).toContainText('TEST identities');
  await expect(page.getByTestId('twin3d-legend')).toContainText('Height unknown');

  // terrain and buildings are one scene: a building stands on the terrain surface the map reports under it
  const some = await hook(page, 'buildings', 3);
  for (const b of some.slice(0, 6)) {
    const ground = await hook(page, 'terrainElevation', b.lon, b.lat);
    expect(Math.abs(ground - T.surface_m)).toBeLessThan(1.5);
    expect(Math.abs(b.baseElevationM - ground)).toBeLessThan(1.5);
    expect(b.top - b.baseElevationM).toBeCloseTo(b.heightM, 1);                    // the prism is as tall as its metadata
  }

  // camera navigation: rotate, tilt, zoom — through the map's own controls and through input
  await expect(page.locator('.maplibregl-ctrl-compass')).toBeVisible();
  const before = await hook(page, 'camera');
  await page.locator('.maplibregl-ctrl-zoom-in').click();
  await page.waitForFunction((z) => window.__twin3dE2E.camera().zoom > z + 0.5, before.zoom);
  const box = await page.getByTestId('twin3d-map').boundingBox();
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.keyboard.down('Control');
  await page.mouse.down();
  await page.mouse.move(box.x + box.width / 2 + 160, box.y + box.height / 2 - 60, { steps: 8 });
  await page.mouse.up();
  await page.keyboard.up('Control');
  await page.waitForFunction((b0) => Math.abs(window.__twin3dE2E.camera().bearing - b0) > 5, before.bearing);
  await hook(page, 'flyTo', { ...FIXTURE_VIEW, zoom: 16.5, duration: 600 });
  await page.waitForFunction(() => Math.abs(window.__twin3dE2E.camera().zoom - 16.5) < 0.01);
  await settle(page);
  await testInfo.attach('3d-scene.png', { body: await page.screenshot(), contentType: 'image/png' });

  // 3D -> 2D and back: the 2D application is intact and the session survived both switches
  await page.getByTestId('open-identity-view').click();
  await expect(page.getByTestId('identity-workbench')).toBeVisible();
  await expect(page.getByTestId('identity-map')).toBeVisible();
  await page.goBack();
  await expect(page.getByTestId('twin3d-view')).toBeVisible();
  await settle(page, FIXTURE_VIEW);

  const log = await done();
  expect(log.page_errors).toEqual([]);
  expect(log.console_errors).toEqual([]);
});

test('an admitted building: pick -> highlight -> identity lookup -> panel -> its 2D identity record', async ({ page }, testInfo) => {
  const done = capture(page, testInfo);
  const tok = await token('weespas-user-0007', 'user');                           // not a reviewer: assets:read only
  await page.goto(`/?view=3d&wt=${encodeURIComponent(tok)}`);
  await settle(page, FIXTURE_VIEW);
  await expect(page.getByTestId('building-none')).toBeVisible();
  const wsp = T.admitted.wsp_id;
  const at = await locate(page, wsp);
  expect(at.building.kind).toBe('wsp');
  const plain = await page.screenshot({ clip: at.clip });

  const lookup = page.waitForResponse((r) => r.url().includes(`/v1/assets/${encodeURIComponent(wsp)}`) && r.request().method() === 'GET');
  await page.mouse.click(at.x, at.y);
  expect((await lookup).status()).toBe(200);                                       // the existing lookup by permanent identity

  const panel = page.getByTestId('building-panel');
  await expect(panel).toHaveAttribute('data-kind', 'wsp');
  await expect(panel).toHaveAttribute('data-ref', wsp);
  await expect(page.getByTestId('building-wsp-id')).toHaveText(wsp);
  await expect(page.getByTestId('building-asset')).toHaveAttribute('data-wsp', wsp);
  await expect(page.getByTestId('building-asset-status')).toHaveText('active');
  await expect(panel).toContainText('Permanent identity');
  await expect(panel).toContainText('Test identity');
  await expect(page.getByTestId('building-height')).toHaveAttribute('data-unknown', 'true');
  await expect(page.getByTestId('building-height')).toContainText('Height unknown');
  await expect(page.getByTestId('building-levels')).toHaveText('not stated');
  expect(decodeURIComponent(page.url())).toContain(`ref=${wsp}`);
  expect(await hook(page, 'selected')).toBe(wsp);
  await settle(page);
  expect((await page.screenshot({ clip: at.clip })).equals(plain)).toBe(false);    // the building is drawn highlighted
  await testInfo.attach('3d-selected-admitted.png', { body: await page.screenshot(), contentType: 'image/png' });

  // deselect, then the 2D identity record of the same building
  await page.getByTestId('building-panel-close').click();
  await expect(page.getByTestId('building-none')).toBeVisible();
  expect(page.url()).not.toContain('ref=');
  await settle(page);
  expect((await page.screenshot({ clip: at.clip })).equals(plain)).toBe(true);     // … and plain again
  await page.mouse.click(at.x, at.y);
  await page.getByTestId('open-identity-record').click();
  await expect(page.getByTestId('identity-workbench')).toBeVisible();
  await expect(page.getByTestId('asset-panel')).toHaveAttribute('data-wsp', wsp);

  const log = await done();
  expect(log.page_errors).toEqual([]);
  expect(log.console_errors).toEqual([]);
});

test('a candidate is selectable, is shown as a candidate, and is never sent to the identity lookup', async ({ page }, testInfo) => {
  const done = capture(page, testInfo);
  const tok = await token('weespas-user-0007', 'user');
  const cand = T.candidate.candidate_id;
  await page.goto(`/?view=3d&ref=${encodeURIComponent(cand)}&wt=${encodeURIComponent(tok)}`);      // a deep link
  await expect(page.getByTestId('twin3d-view')).toBeVisible();
  await settle(page, FIXTURE_VIEW);
  // the deep-linked building is found once its tile has loaded
  const panel = page.getByTestId('building-panel');
  await expect(panel).toHaveAttribute('data-kind', 'candidate');
  await expect(panel).toHaveAttribute('data-ref', cand);
  await expect(panel).toContainText('Candidate — no permanent identity');
  await expect(page.getByTestId('building-candidate-note')).toContainText('No permanent Weespas identity has been issued');
  await expect(page.getByTestId('building-candidate-id')).toHaveAttribute('title', cand);
  await expect(page.getByTestId('building-wsp-id')).toHaveCount(0);
  await expect(page.getByTestId('open-identity-record')).toHaveCount(0);
  await expect(page.getByTestId('building-evidence')).not.toBeEmpty();
  await expect(page.getByTestId('building-sources')).toContainText('of 3 footprint sources');
  // picked with the mouse as well: the same candidate
  await page.getByTestId('building-panel-close').click();
  const at = await locate(page, cand);
  expect(at.building.kind).toBe('candidate');
  await page.mouse.click(at.x, at.y);
  await expect(panel).toHaveAttribute('data-ref', cand);
  // clicking the empty ground deselects
  const box = await page.getByTestId('twin3d-map').boundingBox();
  let empty = null;
  for (const [fx, fy] of [[0.5, 0.97], [0.03, 0.97], [0.97, 0.97], [0.03, 0.6], [0.97, 0.6]]) {
    if ((await hook(page, 'pickAt', box.width * fx, box.height * fy)) === null) { empty = [box.x + box.width * fx, box.y + box.height * fy]; break; }
  }
  expect(empty).not.toBeNull();
  await page.mouse.click(empty[0], empty[1]);
  await expect(page.getByTestId('building-none')).toBeVisible();

  const log = await done();
  expect(log.asset_lookups.filter((a) => a.startsWith('m4cand'))).toEqual([]);     // a candidate is not an identity
  expect(log.asset_lookups).toEqual([]);
  expect(log.page_errors).toEqual([]);
  expect(log.console_errors).toEqual([]);
});

test('tiles that fail to load are reported and can be retried; nothing is drawn half-loaded', async ({ page }, testInfo) => {
  const done = capture(page, testInfo);
  const tok = await token('weespas-user-0042', 'staff');
  let failing = true;
  await page.route('**/v1/3d/tiles/**/tiles/*.glb', (route) => (failing
    ? route.fulfill({ status: 503, contentType: 'application/json',
                      body: JSON.stringify({ error: { code: 'content_unavailable', message: 'The tile is listed but not present on this server', request_id: 'e2e-3d' } }) })
    : route.continue()));
  await page.goto(`/?view=3d&wt=${encodeURIComponent(tok)}`);
  await page.waitForFunction(() => !!window.__twin3dE2E);
  await hook(page, 'jumpTo', FIXTURE_VIEW);
  const error = page.getByTestId('twin3d-tile-error');
  await expect(error).toBeVisible();
  await expect(error).toContainText('could not be loaded');
  await expect(error).toContainText('listed but not present');
  expect((await hook(page, 'stats')).drawn).toBe(0);
  failing = false;
  await error.getByRole('button', { name: 'Try again' }).click();
  const stats = await settle(page);
  expect(stats.failed).toBe(0);
  await expect(error).toHaveCount(0);
  const log = await done();
  expect(log.page_errors).toEqual([]);
});

test('the 3D content is refused without a session, in the browser as at the API', async ({ page }) => {
  const ctx = await playwrightRequest.newContext();
  for (const p of ['/v1/3d', '/v1/3d/tiles/tileset.json', '/v1/3d/terrain/12/2466/2062.png']) {
    expect((await ctx.get(`${state.api_url}${p}`)).status()).toBe(401);
  }
  await ctx.dispose();
  await page.goto('/?view=3d');                                                    // no token: the access gate, not the scene
  await expect(page.getByTestId('twin3d-view')).toHaveCount(0);
});
