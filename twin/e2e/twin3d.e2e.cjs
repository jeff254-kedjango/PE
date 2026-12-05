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
  // (M6-E04, terrain present) — and the base elevation is in the drawn scene exactly once: the point deck.gl draws
  // at (lon, lat, drawn base) is the point MapLibre itself puts that ground position at, on the terrain surface.
  // 14 §13: scene heights are WGS 84 ellipsoidal, h = H + N. The terrain (converted per pixel) and the buildings
  // (converted per building) both carry N; the panel's numbers (drawnBaseM, baseElevationM) stay orthometric.
  let placed = 0;
  for (const b of some.slice(0, 8)) {
    const ground = await hook(page, 'terrainElevation', b.lon, b.lat);
    expect(b.geoidUndulationM).toBeLessThan(-10);                                  // the SYNTHETIC geoid: −16 m here
    expect(Math.abs(ground - (T.surface_m + b.geoidUndulationM))).toBeLessThan(1.5);   // the terrain is ellipsoidal
    expect(Math.abs(ground - T.surface_m)).toBeGreaterThan(10);                    // … not the orthometric surface
    const baseH = b.drawnBaseM + b.geoidUndulationM;                               // where the prism stands
    expect(Math.abs(baseH - ground)).toBeLessThan(1.5);
    if (b.baseElevationM !== null) expect(b.baseElevationM).toBe(b.drawnBaseM);    // known: drawn from it
    expect(b.top - baseH).toBeCloseTo(b.heightM, 1);                               // the prism is as tall as its metadata
    expect(baseH - b.foot).toBeCloseTo(3, 1);                                      // … and starts 3 m (the skirt) below
    const drawn = await hook(page, 'project', b.lon, b.lat, baseH);
    const onGround = await hook(page, 'groundPoint', b.lon, b.lat);
    const off = Math.hypot(drawn.x - onGround.x, drawn.y - onGround.y);
    expect(off).toBeLessThan(3);
    const twice = await hook(page, 'project', b.lon, b.lat, 2 * baseH);            // what a double application would draw
    expect(Math.hypot(twice.x - onGround.x, twice.y - onGround.y)).toBeGreaterThan(200);
    const orthometric = await hook(page, 'project', b.lon, b.lat, b.drawnBaseM);   // H used as h: 16 m too high
    expect(Math.hypot(orthometric.x - onGround.x, orthometric.y - onGround.y)).toBeGreaterThan(off + 4);
    placed++;
  }
  expect(placed).toBeGreaterThan(3);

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

// Regression of the selection finding of the 2026-12-03 campaign (P-10: 12 of 200 scripted selections "failed").
// Every one of the twelve was a click on a pixel BESIDE a building: the script had chosen its target with a pick that
// tolerates a one-pixel miss, and then clicked a pixel that holds no building. The client was right each time. What
// is fixed here as a contract: a click selects exactly what is under the pointer — the building at that pixel, or
// nothing — and what the test hook predicts for a pixel (radius 0) is what a click there does.
test('selection: a click selects exactly what is under the pointer — a building, or nothing beside it', async ({ page }, testInfo) => {
  const done = capture(page, testInfo);
  const tok = await token('weespas-user-0007', 'user');
  await page.goto(`/?view=3d&wt=${encodeURIComponent(tok)}`);
  await settle(page, FIXTURE_VIEW);
  const box = await page.getByTestId('twin3d-map').boundingBox();
  const ref = T.candidate.candidate_id;
  const at = await locate(page, ref);
  const px = Math.round(at.x - box.x), py = Math.round(at.y - box.y);
  expect(await hook(page, 'pickAt', px, py, 0)).toBe(ref);                         // the exact pixel holds the building

  // walk off the building along the row: the first pixel that holds NO building while a one-pixel-tolerant pick
  // there still names one — the pixel the old harness clicked
  let beside = null;
  for (let x = px + 1; x < px + 160 && !beside; x++) {
    const exact = await hook(page, 'pickAt', x, py, 0);
    if (exact === null) { const near = await hook(page, 'pickAt', x, py, 1); if (near !== null) beside = { x, near }; else break; }
  }
  expect(beside, 'a pixel just beside a building exists in this view').not.toBeNull();

  // 1. the pixel beside the building: nothing is selected (and nothing is looked up)
  await page.mouse.click(box.x + beside.x, box.y + py);
  await page.waitForTimeout(400);
  await expect(page.getByTestId('building-none')).toBeVisible();
  expect(await hook(page, 'selected')).toBeNull();
  expect(page.url()).not.toContain('ref=');

  // 2. the building's own pixel: that building
  await page.mouse.click(box.x + px, box.y + py);
  await expect(page.getByTestId('building-panel')).toHaveAttribute('data-ref', ref);
  expect(await hook(page, 'selected')).toBe(ref);

  // 3. the pixel beside it again: the selection is released — a click on no building is "no building"
  await page.mouse.click(box.x + beside.x, box.y + py);
  await expect(page.getByTestId('building-none')).toBeVisible();
  expect(await hook(page, 'selected')).toBeNull();

  // 4. forty seeded positions over the scene: what the exact pixel holds is what the click selects, every time
  let seed = 20261203;
  const rnd = () => { seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0; return seed / 4294967296; };
  const outcomes = { building: 0, nothing: 0, mismatch: [] };
  for (let k = 0; k < 40; k++) {
    // every second attempt aims at a building in view (its roof centre), the others anywhere in the scene
    let x = Math.round(box.width * (0.08 + 0.84 * rnd())), y = Math.round(box.height * (0.2 + 0.7 * rnd()));
    if (k % 2 === 0) {
      const some = await hook(page, 'buildings', 12);
      const b = some[Math.floor(rnd() * some.length)];
      const p = await hook(page, 'project', b.lon, b.lat, b.top);
      if (p && p.x > 4 && p.y > 4 && p.x < box.width - 4 && p.y < box.height - 4) { x = Math.round(p.x); y = Math.round(p.y); }
    }
    const over = await page.evaluate(([cx, cy]) => { const e = document.elementFromPoint(cx, cy); return !!e && !!e.closest('[data-testid="twin3d-map"]') && !e.closest('button, a, .maplibregl-ctrl'); }, [box.x + x, box.y + y]);
    if (!over) continue;                                                           // a control lies there: not a click on the scene
    const expected = await hook(page, 'pickAt', x, y, 0);
    await page.mouse.click(box.x + x, box.y + y);
    await page.waitForFunction((want) => window.__twin3dE2E.selected() === want, expected, { timeout: 5000 }).catch(() => {});
    const got = await hook(page, 'selected');
    if (got !== expected) outcomes.mismatch.push({ k, x, y, expected, got });
    else if (expected) outcomes.building++; else outcomes.nothing++;
    if (expected) await expect(page.getByTestId('building-panel')).toHaveAttribute('data-ref', expected);
    else await expect(page.getByTestId('building-none')).toBeVisible();
  }
  await testInfo.attach('selection-outcomes.json', { body: JSON.stringify(outcomes, null, 1), contentType: 'application/json' });
  expect(outcomes.mismatch).toEqual([]);
  expect(outcomes.building).toBeGreaterThanOrEqual(8);                             // buildings were really selected …
  expect(outcomes.nothing).toBeGreaterThanOrEqual(3);                              // … and empty ground really was not

  const log = await done();
  expect(log.page_errors).toEqual([]);
  expect(log.console_errors).toEqual([]);
});

test('M6-E03: an unknown surface elevation is shown as unknown — not 0, not the level it is drawn at', async ({ page }, testInfo) => {
  const done = capture(page, testInfo);
  expect(T.unknown_elevation, 'the synthetic grid has a hole').toBeTruthy();
  expect(T.no_surface).toBeGreaterThan(0);
  const tok = await token('weespas-user-0007', 'user');
  await page.goto(`/?view=3d&ref=${encodeURIComponent(T.unknown_elevation)}&wt=${encodeURIComponent(tok)}`);
  await settle(page, FIXTURE_VIEW);
  await expect(page.getByTestId('twin3d-notices')).toContainText(`${T.no_surface} buildings have no surface elevation (unknown)`);
  const panel = page.getByTestId('building-panel');
  await expect(panel).toHaveAttribute('data-ref', T.unknown_elevation);
  const el = page.getByTestId('building-elevation');
  await expect(el).toHaveAttribute('data-unknown', 'true');
  await expect(el).toHaveText('Unknown — the surface model has no value here');
  await expect(page.getByTestId('building-elevation-note')).toContainText('that is not its elevation');
  expect(await panel.textContent()).not.toContain('1500');                         // the drawing level is not shown
  expect(await panel.textContent()).not.toContain('9999');                         // nor the noData value
  // it is still drawn, at the terrain like its neighbours, and can be picked
  const b = await hook(page, 'find', T.unknown_elevation);
  expect(b.baseElevationM).toBeNull();
  expect(b.drawnBaseM).toBe(T.surface_m);                                          // orthometric, as the data says
  expect(b.foot).toBeCloseTo(T.surface_m + b.geoidUndulationM - 3, 1);             // drawn ellipsoidal (h = H + N)
  await page.getByTestId('building-panel-close').click();
  const at = await locate(page, T.unknown_elevation);
  await page.mouse.click(at.x, at.y);
  await expect(panel).toHaveAttribute('data-ref', T.unknown_elevation);
  // a building with a surface value says so, with the value
  await page.goto(`/?view=3d&ref=${encodeURIComponent(T.known_elevation)}&wt=${encodeURIComponent(await token('weespas-user-0007', 'user'))}`);
  await settle(page, FIXTURE_VIEW);
  await expect(page.getByTestId('building-elevation')).toHaveAttribute('data-unknown', 'false');
  await expect(page.getByTestId('building-elevation')).toHaveText('1500 m (surface model, not bare earth)');
  const log = await done();
  expect(log.page_errors).toEqual([]);
  expect(log.console_errors).toEqual([]);
});

test('M6-E04: without terrain every building stands on the drawing plane, its base removed exactly once', async ({ page }, testInfo) => {
  const done = capture(page, testInfo);
  const tok = await token('weespas-user-0007', 'user');
  // this instance serves no terrain: the scene description says so (everything else is the real answer)
  await page.route('**/v1/3d', async (route) => {
    const res = await route.fetch();
    const body = await res.json();
    await route.fulfill({ response: res, json: { ...body, terrain: { available: false } } });
  });
  let terrainRequests = 0;
  page.on('request', (r) => { if (r.url().includes('/v1/3d/terrain/')) terrainRequests++; });
  await page.goto(`/?view=3d&wt=${encodeURIComponent(tok)}`);
  const stats = await settle(page, FIXTURE_VIEW);
  expect(stats.terrain).toBe(false);
  expect(stats.failed).toBe(0);
  expect(terrainRequests).toBe(0);
  await expect(page.getByTestId('twin3d-notices')).toContainText('No terrain is available: buildings stand on a flat drawing plane; their place above it says nothing about their elevation');
  const some = await hook(page, 'buildings', 3);
  let unknown = 0;
  for (const b of some) {
    expect(b.foot).toBeCloseTo(-3, 1);                                             // the skirt, below the plane
    expect(b.top).toBeCloseTo(b.heightM, 1);                                       // not height + base (1500): once
    if (b.baseElevationM === null) unknown++; else expect(b.baseElevationM).toBe(T.surface_m);   // what is KNOWN is untouched
  }
  expect(unknown).toBeGreaterThan(0);                                              // unknown ones are placed the same way
  for (const b of some.slice(0, 6)) {
    const drawn = await hook(page, 'project', b.lon, b.lat, 0);
    const onGround = await hook(page, 'groundPoint', b.lon, b.lat);
    expect(Math.hypot(drawn.x - onGround.x, drawn.y - onGround.y)).toBeLessThan(3);
    expect(await hook(page, 'terrainElevation', b.lon, b.lat)).toBeNull();         // the map claims no elevation
  }
  // picking and the panel work as with terrain; the panel still states the elevation the DATA has, not the plane
  const at = await locate(page, T.known_elevation);
  await page.mouse.click(at.x, at.y);
  await expect(page.getByTestId('building-panel')).toHaveAttribute('data-ref', T.known_elevation);
  await expect(page.getByTestId('building-elevation')).toHaveText('1500 m (surface model, not bare earth)');
  await testInfo.attach('3d-no-terrain.png', { body: await page.screenshot(), contentType: 'image/png' });
  const log = await done();
  expect(log.page_errors).toEqual([]);
  expect(log.console_errors).toEqual([]);
});

// 14 §14 (2026-12-04): how a first view is delivered. Every other test of this file runs through the same path; this
// one says what the path is, in a real browser: a worker, a root tileset that is not fetched, tiles in their wire
// form decoded to what is drawn, the terrain mesh fitted to the elevation data.
test('delivery: the tile stream runs in a worker, tiles arrive in their wire form, the root tileset comes with the scene', async ({ page }, testInfo) => {
  const done = capture(page, testInfo);
  const tok = await token('weespas-user-0042', 'staff');
  const WIRE = 'model/vnd.pe-m6-glb-delta1';
  const tiles = [];
  const tilesets = [];
  page.on('response', (r) => {
    const url = r.url();
    if (!url.includes('/v1/3d/tiles/')) return;
    if (url.endsWith('.glb')) tiles.push({ url, type: r.headers()['content-type'] || '', encoding: r.headers()['content-encoding'] || null, accept: r.request().headers()['accept'] || '', status: r.status() });
    else tilesets.push(url);
  });
  await page.goto(`/?view=3d&wt=${encodeURIComponent(tok)}`);
  const stats = await settle(page, FIXTURE_VIEW);
  expect(stats.failed).toBe(0);
  expect(stats.buildings).toBeGreaterThan(5);
  // the stream's own worker exists (MapLibre's workers are blob: URLs)
  expect(page.workers().map((w) => w.url()).filter((u) => /stream\.worker/.test(u)).length).toBeGreaterThan(0);
  // the root tileset was in the scene description: only the tilesets below it are fetched
  expect(tilesets.length).toBeGreaterThan(0);
  expect(tilesets.filter((u) => u.endsWith('/v1/3d/tiles/tileset.json'))).toEqual([]);
  // every tile is asked for in its wire form; one large enough to be compressed arrives in it, a smaller one as the
  // GLB itself — and all of them are drawn
  expect(tiles.length).toBeGreaterThan(0);
  expect(tiles.every((t) => t.status === 200 && t.accept.startsWith(WIRE))).toBe(true);
  expect(tiles.filter((t) => t.type === WIRE).length).toBeGreaterThan(0);
  expect(tiles.every((t) => (t.type === WIRE && t.encoding === 'gzip') || t.type === 'model/gltf-binary')).toBe(true);
  expect(stats.drawn).toBe(stats.wanted);
  // what was decoded is the tile: a building's rows and its place are what the scene reports for it
  const some = await hook(page, 'buildings', 2);
  expect(some.length).toBeGreaterThan(0);
  for (const b of some) {
    expect(typeof b.ref).toBe('string');
    expect(Number.isFinite(b.lon) && Number.isFinite(b.lat) && b.top > b.foot).toBe(true);
    expect(b.lon).toBeGreaterThan(36.7); expect(b.lon).toBeLessThan(36.9);
  }
  expect(stats.terrain).toBe(true);
  expect(stats.terrainMeshFitted).toBe(true);
  const mesh = await page.evaluate(() => { const t = window.__twin3dE2E.map().terrain; return { size: t.meshSize, zooms: t.tileManager.getRenderableTiles().map((x) => x.tileID.overscaledZ) }; });
  expect(mesh.zooms.length).toBeGreaterThan(0);
  expect(mesh.size).toBeLessThanOrEqual(128);
  const log = await done();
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
