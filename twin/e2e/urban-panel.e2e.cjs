// M11 — the urban-planning analysis panel of the city workspace in a real browser, against the real twin API
// (/v1/urban/*) and database of this stack (CAP-063: the eight routes had no frontend caller).
//
// SYNTHETIC fixture: the twin database holds the stack's synthetic M4 run (`artificial_test_fixture`) and TEST
// identities; the M6 candidate tiles are built by the real builder from that same synthetic run. Everything asserted
// here is FIXTURE evidence — that the panel shows what the API answers, with its labels — and never evidence about a
// real building, a real boundary or a real measurement.
//
// What the journey checks: every label on screen is the one the API answered (the answers are read off the wire and
// compared), the legal note and the reasons are rendered, withheld / unavailable results show no value, candidates are
// labelled as candidates, a 413 is "narrow the area", and what the panel draws really is in the map — and is gone
// again when the analysis changes and when the panel closes.
const fs = require('fs');
const { test, expect, request: playwrightRequest } = require('@playwright/test');

const state = JSON.parse(fs.readFileSync(process.env.TWIN_E2E_STATE, 'utf8'));
const T = state.twin3d;
const FIXTURE_VIEW = { center: [36.8135, -1.2885], zoom: 15.2, pitch: 55, bearing: -15 };   // the fixture's buildings
const LABEL = { verified: 'Verified', indicative: 'Indicative', not_verified: 'Not verified', data_blocked: 'Data blocked — no value', unavailable: 'Unavailable — not zero' };
const SOURCES = ['m11-urban-shadows', 'm11-urban-separation', 'm11-urban-point', 'm11-urban-area'];
const LEGAL = 'not a statutory/legal determination';

async function token(sub, role) {
  const ctx = await playwrightRequest.newContext();
  const r = await ctx.post(`${state.authority_url}/__test/token`, { data: { sub, role } });
  expect(r.ok()).toBeTruthy();
  const body = await r.json();
  await ctx.dispose();
  return body.token;
}

function capture(page, testInfo) {
  const log = { console_errors: [], page_errors: [], urban_requests: [], http_errors: [] };
  page.on('console', (m) => { if (m.type() === 'error') log.console_errors.push(m.text()); });
  page.on('pageerror', (e) => log.page_errors.push(String(e)));
  page.on('response', (r) => { if (r.status() >= 400) log.http_errors.push(`${r.status()} ${new URL(r.url()).pathname}`); });
  page.on('response', (r) => { if (r.url().includes('/v1/urban/')) log.urban_requests.push(`${r.status()} ${decodeURIComponent(r.url().split('/v1/urban/')[1])}`); });
  return async () => {
    await testInfo.attach('browser-log.json', { body: JSON.stringify(log, null, 1), contentType: 'application/json' });
    return log;
  };
}

const hook = (page, fn, ...args) => page.evaluate(([f, a]) => window.__twin3dE2E[f](...a), [fn, args]);

async function settle(page, view) {
  await page.waitForFunction(() => !!window.__twin3dE2E);
  if (view) await hook(page, 'jumpTo', view);
  const ready = () => page.waitForFunction(() => {
    const s = window.__twin3dE2E.stats();
    return s.ready && s.settled && s.drawn > 0 && s.drawn === s.wanted && s.layers === s.drawn && s.mapLoaded && s.usableAt !== null;
  }, null, { timeout: 45_000 });
  // On a loaded host the TEST session authority can time out once and a building tile then fails to load: the
  // workspace offers "Try again" for exactly that, and the journey uses it as a user would (a bounded number of times).
  for (let attempt = 0; ; attempt++) {
    try { await ready(); break; } catch (err) {
      const retry = page.getByTestId('twin3d-tile-error').getByRole('button', { name: /try again/i });
      if (attempt >= 5 || !(await retry.isVisible().catch(() => false))) throw err;
      await retry.click();
    }
  }
  await expect(page.getByTestId('twin3d-status')).toHaveAttribute('data-state', 'idle');
}

/** What the MAP holds for one of the panel's sources: null when the source does not exist, else its feature count. */
const drawn = (page, id) => page.evaluate(async (sid) => {
  const src = window.__twin3dE2E.map().getSource(sid);
  if (!src) return null;
  const data = await src.getData();
  return (data.features || []).length;
}, id);

/** Press "Run" and read the twin's answer off the wire. */
async function run(page, route) {
  const answered = page.waitForResponse((r) => r.url().includes(`/v1/urban/${route}`) && r.request().method() === 'GET');
  await page.getByTestId('urban-run').click();
  const r = await answered;
  return { status: r.status(), url: decodeURIComponent(r.url()), body: await r.json().catch(() => null) };
}

async function chooseSource(page, source) {
  const answered = page.waitForResponse((r) => r.url().includes('/v1/urban/status') && r.url().includes(`source=${source}`));
  await page.getByTestId(`urban-source-${source}`).check();
  const body = await (await answered).json();
  await expect(page.getByTestId('urban-status')).toHaveAttribute('data-source', source);
  return body;
}

/** The envelope every result is shown in: the API's overall quality in words, the legal note, the reasons. */
async function expectEnvelope(page, body) {
  const result = page.getByTestId('urban-result');
  await expect(result).toBeVisible();
  await expect(result).toHaveAttribute('data-quality', body.quality);
  await expect(result.getByTestId('urban-result-quality')).toHaveText(new RegExp(LABEL[body.quality]));
  const legal = result.getByTestId('urban-legal-note');
  await expect(legal).toBeVisible();
  await expect(legal).toContainText(LEGAL);
  await expect(legal).toContainText(body.legal_note);
  expect(body.legal_status).toBe(LEGAL);
  if (body.quality_reasons.length > 0) await expect(result.getByTestId('urban-reasons').last()).toContainText(body.quality_reasons[0]);
  if (body.value_withheld) await expect(result.getByTestId('urban-value-withheld')).toBeVisible();
  return result;
}

test('urban analysis: status, shadows, separation, wards, setbacks and the privacy gate — as the twin answers them, drawn on the map', async ({ page }, testInfo) => {
  test.setTimeout(540_000);
  const done = capture(page, testInfo);
  const tok = await token('weespas-user-0007', 'user');                            // an ordinary signed-in user
  await page.goto(`/?view=3d&wt=${encodeURIComponent(tok)}`);
  await expect(page.getByTestId('twin3d-view')).toBeVisible();
  await settle(page, FIXTURE_VIEW);

  // a building of the synthetic inventory whose tile row carries a source-reported height (it can cast a shadow)
  const all = await hook(page, 'buildings', 500);
  const tall = all.find((b) => b.heightKind === 'source_reported');
  expect(tall, 'the synthetic M6 tiles hold a building with a source-reported height').toBeTruthy();
  await settle(page, { center: [tall.lon, tall.lat], zoom: 17.2, pitch: 0, bearing: 0 });

  // ---- open the panel with the keyboard; what each analysis can deliver from the twin database -------------------
  const opener = page.getByTestId('urban-panel-open');
  await expect(opener).toHaveAttribute('aria-expanded', 'false');
  const firstStatus = page.waitForResponse((r) => r.url().includes('/v1/urban/status') && r.url().includes('source=twin'));
  await opener.focus();
  await page.keyboard.press('Enter');
  const panel = page.getByTestId('urban-panel');
  await expect(panel).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Urban analysis' })).toBeFocused();
  await expect(panel.getByTestId('urban-legal-standing')).toContainText(LEGAL);
  const twinStatus = await (await firstStatus).json();
  expect(twinStatus.contract).toBe('pe-m11-urban/1');
  await expect(page.getByTestId('urban-status')).toHaveAttribute('data-source', 'twin');
  for (const [id, a] of Object.entries(twinStatus.analyses)) {
    const item = page.locator(`[data-testid="urban-status-item"][data-analysis="${id}"]`);
    await expect(item).toHaveAttribute('data-quality', a.best_possible_quality);
    await expect(item.getByTestId('urban-status-quality')).toHaveText(new RegExp(LABEL[a.best_possible_quality]));
    if (a.reason) await expect(item.getByTestId('urban-status-reason')).toContainText(a.reason);
  }
  await expect(page.getByTestId('urban-idle')).toBeVisible();
  expect(await drawn(page, 'm11-urban-shadows')).toBeNull();

  // ---- the M6 candidate source: its provenance is shown, and it is labelled the synthetic fixture it is ----------
  const m6Status = await chooseSource(page, 'm6_candidates');
  expect(m6Status.input_source.source).toBe('m6_candidates');
  expect(m6Status.input_source.evidence_class).toBe('artificial_test_fixture');     // this stack: SYNTHETIC
  const statusSource = page.getByTestId('urban-status').getByTestId('urban-input-source');
  await expect(statusSource).toHaveAttribute('data-source', 'm6_candidates');
  await expect(statusSource.getByTestId('urban-source-synthetic')).toContainText('synthetic test fixture (artificial_test_fixture). Never real-data evidence.');
  await expect(statusSource.getByTestId('urban-source-manifest')).toHaveText(m6Status.input_source.tileset_manifest_sha256);
  await expect(statusSource.getByTestId('urban-source-execution')).toContainText(String(m6Status.input_source.m4_execution_id));
  await expect(statusSource.getByTestId('urban-source-d4')).toContainText('D-4');
  expect(m6Status.inputs.source_reported_heights).toBeGreaterThan(0);

  // ---- shadows of the candidate footprints around the map centre ---------------------------------------------------
  await page.getByTestId('urban-analysis').selectOption('shadow');
  await page.getByTestId('urban-area-side').selectOption('250');
  await page.getByTestId('urban-at').fill('2026-06-21T10:00');
  expect(await drawn(page, 'm11-urban-area')).toBe(1);                              // the box to be analysed is outlined
  const shadow = await run(page, 'shadow');
  expect(shadow.status).toBe(200);
  expect(shadow.url).toContain('source=m6_candidates');
  expect(shadow.url).toContain('at=2026-06-21T10:00:00+03:00');
  let result = await expectEnvelope(page, shadow.body);
  expect(shadow.body.input_source.source).toBe('m6_candidates');
  const withShadow = shadow.body.features.filter((f) => f.shadow_geometry);
  const blocked = shadow.body.features.filter((f) => f.quality === 'data_blocked');
  expect(withShadow.length).toBeGreaterThan(0);                                     // the tall building casts one
  expect(shadow.body.features.every((f) => f.id_kind === 'candidate_id')).toBe(true);
  // per building: the API's quality, in words, in the API's order (the first page of the list)
  const items = result.getByTestId('urban-shadow-item');
  const shownN = Math.min(25, shadow.body.features.length);
  await expect(items).toHaveCount(shownN);
  for (let i = 0; i < shownN; i++) {
    const f = shadow.body.features[i];
    await expect(items.nth(i)).toHaveAttribute('data-quality', f.quality);
    await expect(items.nth(i).getByTestId('urban-quality')).toHaveText(new RegExp(LABEL[f.quality]));
    await expect(items.nth(i).getByTestId('urban-candidate')).toContainText(`Candidate footprint ${f.id} — not a building identity`);
    await expect(items.nth(i).getByTestId('urban-reasons')).toContainText(f.quality_reasons[0]);
    if (f.shadow_geometry) await expect(items.nth(i).getByTestId('urban-shadow-length')).toContainText('Shadow length');
    else await expect(items.nth(i).getByTestId('urban-shadow-withheld')).toHaveText('No shadow value for this building.');
  }
  await expect(result.getByTestId('urban-asset')).toHaveCount(0);                   // no candidate is shown as an identity
  await expect(result).not.toContainText('wsp:');
  if (blocked.length > 0) expect(blocked[0].shadow_geometry).toBeNull();
  // quality by input of a building with a shadow: its height is at best indicative (a source statement, no σ)
  const first = shadow.body.features.findIndex((f) => f.shadow_geometry);
  if (first < shownN) await expect(items.nth(first).locator('[data-testid="urban-by-input"] [data-input="height"]')).toContainText(LABEL[shadow.body.features[first].quality_by_input.height]);
  const resultSource = result.getByTestId('urban-input-source');
  await expect(resultSource).toHaveAttribute('data-source', 'm6_candidates');
  await expect(resultSource.getByTestId('urban-source-synthetic')).toBeVisible();
  await expect(resultSource.getByTestId('urban-source-manifest')).toHaveText(shadow.body.input_source.tileset_manifest_sha256);
  // the map: exactly the outlines the API returned, and they are rendered in the view
  expect(await drawn(page, 'm11-urban-shadows')).toBe(withShadow.length);
  await expect(result.getByTestId('urban-shadow-drawn')).toHaveAttribute('data-drawn', String(withShadow.length));
  await page.waitForFunction(() => window.__twin3dE2E.rendered('m11-urban-shadows-fill') > 0, null, { timeout: 20_000 });
  expect(await hook(page, 'rendered', 'm11-urban-shadows-outline')).toBeGreaterThan(0);
  await testInfo.attach('urban-shadows-m6.png', { body: await page.screenshot(), contentType: 'image/png' });

  // ---- back to the twin database: the result and its outlines are gone ---------------------------------------------
  await chooseSource(page, 'twin');
  await expect(page.getByTestId('urban-result')).toHaveCount(0);
  expect(await drawn(page, 'm11-urban-shadows')).toBeNull();

  // ---- separation between the twin's (synthetic, TEST-identity) building assets ------------------------------------
  const [mlon, mlat] = state.points.MERGE_A;                                        // two fixture squares 2 m apart
  await settle(page, { center: [mlon, mlat], zoom: 17.2, pitch: 0, bearing: 0 });
  await page.getByTestId('urban-analysis').selectOption('separation');
  await page.getByTestId('urban-area-side').selectOption('250');
  await page.getByTestId('urban-max-distance').fill('30');
  await expect.poll(async () => Math.abs(Number(await page.getByTestId('urban-area-note').getAttribute('data-km2')) - 0.0625)).toBeLessThan(0.01);
  const footprints = page.waitForResponse((r) => r.url().includes('/v1/assets?') && r.url().includes('bbox='));
  const sep = await run(page, 'separation');
  expect(sep.status).toBe(200);
  expect(sep.url).toContain('source=twin');
  expect(sep.url).toContain('max_distance_m=30');
  result = await expectEnvelope(page, sep.body);
  expect(sep.body.pairs.length).toBeGreaterThan(0);
  const pairs = result.getByTestId('urban-pair-item');
  const pairN = Math.min(25, sep.body.pairs.length);
  await expect(pairs).toHaveCount(pairN);
  for (let i = 0; i < pairN; i++) {
    const p = sep.body.pairs[i];
    await expect(pairs.nth(i)).toHaveAttribute('data-quality', p.quality);
    await expect(pairs.nth(i).getByTestId('urban-quality')).toHaveText(new RegExp(LABEL[p.quality]));
    await expect(pairs.nth(i).getByTestId('urban-pair-distance')).toHaveText(`${p.distance_m.toLocaleString('en-GB', { maximumFractionDigits: 1 })} m`);
    await expect(pairs.nth(i).locator(`[data-testid="urban-asset"][data-id="${p.a}"]`)).toBeVisible();
    await expect(pairs.nth(i).getByTestId('urban-reasons')).toContainText(p.quality_reasons[0]);
  }
  // the fixture's assets are synthetic: the API says so per input, and the panel shows it on the pair
  expect(sep.body.pairs[0].inputs[0].synthetic).toBe(true);
  await expect(pairs.first().getByTestId('urban-input-marks').first()).toContainText('synthetic / test-fixture input');
  await expect(pairs.first().locator('[data-testid="urban-by-input"] [data-input="identity"]')).toContainText(LABEL[sep.body.pairs[0].quality_by_input.identity]);
  expect((await footprints).status()).toBe(200);
  await expect(result.getByTestId('urban-separation-lines')).toContainText(/\d+ of \d+ pair lines? drawn on the map/);
  const lines = await drawn(page, 'm11-urban-separation');
  expect(lines).toBeGreaterThan(0);
  expect(lines).toBeLessThanOrEqual(sep.body.pairs.length);
  await page.waitForFunction(() => window.__twin3dE2E.rendered('m11-urban-separation-line') > 0, null, { timeout: 20_000 });
  await testInfo.attach('urban-separation-twin.png', { body: await page.screenshot(), contentType: 'image/png' });

  // ---- wards: this database holds no admitted boundary — unavailable, with the reason, never zero ------------------
  await page.getByTestId('urban-analysis').selectOption('wards');
  await expect(page.getByTestId('urban-result')).toHaveCount(0);
  expect(await drawn(page, 'm11-urban-separation')).toBeNull();                     // the lines went with their analysis
  const wards = await run(page, 'wards');
  expect(wards.status).toBe(200);
  result = await expectEnvelope(page, wards.body);
  if (wards.body.units.length === 0) {
    expect(wards.body.quality).toBe('unavailable');
    await expect(result.getByTestId('urban-wards-unavailable')).toHaveText('Ward / county indicators: unavailable — not zero.');
    await expect(result.getByTestId('urban-ward-list')).toHaveCount(0);
    await expect(result.getByTestId('urban-ward-indicators')).toHaveCount(0);
  } else {
    const units = result.getByTestId('urban-ward-unit');
    await expect(units).toHaveCount(wards.body.units.length);
    for (let i = 0; i < wards.body.units.length; i++) {
      const u = wards.body.units[i];
      await expect(units.nth(i)).toHaveAttribute('data-quality', u.quality);
      if (u.indicators === null) await expect(units.nth(i).getByTestId('urban-ward-unavailable')).toContainText('unknown, not zero');
    }
  }

  // ---- setbacks: no genuine, authorised parcel — data-blocked with the API's reason ---------------------------------
  await page.getByTestId('urban-analysis').selectOption('setbacks');
  const setbacks = await run(page, 'setbacks');
  expect(setbacks.status).toBe(200);
  expect(setbacks.body.quality).toBe('data_blocked');
  result = await expectEnvelope(page, setbacks.body);
  await expect(result.getByTestId('urban-setbacks-withheld')).toHaveText('No building-to-parcel-boundary distance is given.');
  await expect(result.getByTestId('urban-setback-item')).toHaveCount(0);

  // ---- privacy: an admitted (TEST) identity without field / BIM evidence — data-blocked ---------------------------
  await page.getByTestId('urban-analysis').selectOption('privacy');
  await page.getByTestId('urban-ref').fill(T.admitted.wsp_id);
  const privacy = await run(page, 'privacy');
  expect(privacy.status).toBe(200);
  expect(privacy.url).toContain(`wsp_id=${T.admitted.wsp_id}`);
  expect(privacy.body.quality).toBe('data_blocked');
  result = await expectEnvelope(page, privacy.body);
  await expect(result.getByTestId('urban-privacy-blocked')).toHaveText('data blocked — no overlooking value');
  await expect(result.getByTestId('urban-privacy-overlooking')).toHaveText('no value is computed');
  // … and a candidate is asked for, and shown, as a candidate
  await chooseSource(page, 'm6_candidates');
  await page.getByTestId('urban-ref').fill(T.candidate.candidate_id);
  const privacyC = await run(page, 'privacy');
  expect(privacyC.status).toBe(200);
  expect(privacyC.url).toContain(`candidate_id=${T.candidate.candidate_id}`);
  expect(privacyC.url).not.toContain('wsp_id=');
  result = await expectEnvelope(page, privacyC.body);
  await expect(result.getByTestId('urban-candidate')).toContainText(`Candidate footprint ${T.candidate.candidate_id} — not a building identity`);

  // ---- sunlight at the map centre: a value, or a withheld value with its bounds — never a made-up 0 ---------------
  await chooseSource(page, 'twin');
  await page.getByTestId('urban-analysis').selectOption('sunlight');
  await page.getByTestId('urban-point-centre').click();
  await page.getByTestId('urban-lon').fill((mlon + 0.0003).toFixed(6));               // ≈ 33 m east: open ground between fixture squares
  await page.getByTestId('urban-date').fill('2026-06-21');
  expect(await drawn(page, 'm11-urban-point')).toBe(1);
  const sunlight = await run(page, 'sunlight');
  expect(sunlight.status).toBe(200);
  result = await expectEnvelope(page, sunlight.body);
  if (sunlight.body.direct_sun_hours === null) {
    await expect(result.getByTestId('urban-sunlight-withheld')).toHaveText('withheld — no value is given');
    await expect(result.getByTestId('urban-sunlight-value')).toHaveCount(0);
    if (sunlight.body.direct_sun_hours_bounds) await expect(result.getByTestId('urban-sunlight-bounds')).toContainText(`between ${sunlight.body.direct_sun_hours_bounds.min.toLocaleString('en-GB', { maximumFractionDigits: 2 })} h`);
  } else {
    await expect(result.getByTestId('urban-sunlight-value')).toHaveText(`${sunlight.body.direct_sun_hours.toLocaleString('en-GB', { maximumFractionDigits: 2 })} h`);
  }
  await testInfo.attach('urban-sunlight.json', { body: JSON.stringify({ quality: sunlight.body.quality, direct_sun_hours: sunlight.body.direct_sun_hours, bounds: sunlight.body.direct_sun_hours_bounds ?? null, reasons: sunlight.body.quality_reasons }, null, 1), contentType: 'application/json' });

  // ---- an area larger than the API's limit: a refusal in plain words, no partial answer -----------------------------
  await settle(page, { center: [mlon, mlat], zoom: 13.5, pitch: 0, bearing: 0 });
  await page.getByTestId('urban-analysis').selectOption('shadow');
  await page.getByTestId('urban-area-view').check();
  await expect(page.getByTestId('urban-area-too-large')).toBeVisible();
  const refused = await run(page, 'shadow');
  expect(refused.status).toBe(413);
  expect(refused.body.error.code).toBe('query_too_large');
  const err = page.getByTestId('urban-error');
  await expect(err).toHaveAttribute('data-kind', 'too_large');
  await expect(err).toContainText('Narrow the area');
  await expect(err.getByTestId('urban-error-limit')).toContainText(`${refused.body.error.details.max_km2} km²`);
  await expect(page.getByTestId('urban-result')).toHaveCount(0);
  expect(await drawn(page, 'm11-urban-shadows')).toBeNull();

  // ---- close with Escape: everything the panel drew is removed, the focus is back on its button -------------------
  await page.getByTestId('urban-analysis').focus();
  await page.keyboard.press('Escape');
  await expect(panel).toHaveCount(0);
  await expect(opener).toBeFocused();
  await expect(opener).toHaveAttribute('aria-expanded', 'false');
  for (const id of SOURCES) expect(await drawn(page, id), `${id} is removed with the panel`).toBeNull();

  const log = await done();
  expect(log.page_errors).toEqual([]);
  // Every urban request succeeded except the ONE deliberate refusal (413). Chromium writes a "Failed to load
  // resource" console line for every failed HTTP request: the 413, and the 404s of what this stack does not serve
  // (it runs no Commerce and no InSAR study areas — the workspace says "Shops unavailable"). Those are listed in
  // browser-log.json (http_errors); none may be an urban route, and no other console error is tolerated.
  expect(log.urban_requests.filter((r) => !r.startsWith('200'))).toHaveLength(1);
  expect(log.urban_requests.filter((r) => r.startsWith('413'))).toHaveLength(1);
  expect(log.http_errors.filter((r) => r.includes('/v1/urban/') && !r.startsWith('413'))).toEqual([]);
  expect(log.console_errors.filter((t) => !/^Failed to load resource: the server responded with a status of (404|413)/.test(t))).toEqual([]);
  expect(log.console_errors.filter((t) => /status of (404|413)/.test(t)).length).toBe(log.http_errors.filter((r) => /^(404|413) /.test(r)).length);
});
