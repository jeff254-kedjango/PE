// M6 pilot browser check — REAL M4-derived tiles (a bounded pilot output) over the REAL terrain tiles.
// Proves, per county, that the real tiles stream, draw over the terrain, and are pickable, and records exploratory
// DEV-machine measurements (software WebGL; NOT the LC/SC reference profiles, NOT acceptance evidence).
const fs = require('fs');
const path = require('path');
const { test, expect, request: playwrightRequest } = require('@playwright/test');

const state = JSON.parse(fs.readFileSync(process.env.TWIN_E2E_STATE, 'utf8'));
const OUT = process.env.E2E_OUTPUT_DIR;
const P = state.twin3d_pilot;

async function token(sub, role) {
  const ctx = await playwrightRequest.newContext();
  const r = await ctx.post(`${state.authority_url}/__test/token`, { data: { sub, role } });
  const body = await r.json();
  await ctx.dispose();
  return body.token;
}
const hook = (page, fn, ...args) => page.evaluate(([f, a]) => window.__twin3dE2E[f](...a), [fn, args]);
async function settle(page) {
  await page.waitForFunction(() => {
    const s = window.__twin3dE2E && window.__twin3dE2E.stats();
    return s && s.ready && s.settled && s.drawn > 0 && s.drawn === s.wanted && s.layers === s.drawn && s.mapLoaded && s.usableAt !== null;
  }, null, { timeout: 240_000 });
  return hook(page, 'stats');
}
const pct = (xs, p) => { const s = [...xs].sort((a, b) => a - b); return s.length ? s[Math.min(s.length - 1, Math.ceil(p * s.length) - 1)] : null; };

test.describe.configure({ mode: 'serial' });
const results = { label: 'EXPLORATORY — DEV machine, headless Chromium with software WebGL (SwiftShader); not LC/SC; not acceptance evidence',
                  dataset: P, viewport: '1366x768 DPR 1', counties: {} };

test('the pilot output is the real inventory, served with a session', async () => {
  expect(P, 'run the stack with --tiles3d-root').toBeTruthy();
  expect(P.processing_run_id).toBe('m4run-315a9a014dfc261d');
  expect(P.identity_scope).toBe('none');
});

for (const county of ['nairobi', 'mombasa', 'nakuru']) {
  test(`${county}: real tiles stream over real terrain, are pickable, and a selection fills the panel`, async ({ page }, testInfo) => {
    const errors = [];
    page.on('pageerror', (e) => errors.push(String(e)));
    page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()); });
    const tok = await token('weespas-user-0007', 'user');
    const t0 = Date.now();
    await page.goto(`/?view=3d&wt=${encodeURIComponent(tok)}`);
    await page.waitForFunction(() => !!window.__twin3dE2E);
    // the county button flies there; in software WebGL the page is busy for a while, so the click does not wait
    if (county !== 'nairobi') await page.getByTestId(`goto-${county}`).click({ noWaitAfter: true });
    else await settle(page);
    // the fly-to has to finish before the scene is judged
    await page.waitForFunction((c) => { const m = window.__twin3dE2E.camera(); return Math.abs(m.center[0] - c[0]) < 1e-4 && Math.abs(m.center[1] - c[1]) < 1e-4; },
      { nairobi: [36.8219, -1.2864], mombasa: [39.6682, -4.0547], nakuru: [36.0722, -0.2876] }[county], { timeout: 400_000 });
    const stats = await settle(page);
    const usableMs = county === 'nairobi' ? await page.evaluate(() => { const e = performance.getEntriesByName('twin:3d-usable')[0]; return e ? e.startTime : null; }) : null;
    expect(stats.terrain).toBe(true);
    expect(stats.failed).toBe(0);
    expect(stats.buildings).toBeGreaterThan(1000);

    // pick: find visible buildings whose roof centre, picked, is that very building; click one; panel shows it
    const box = await page.getByTestId('twin3d-map').boundingBox();
    const sample = await hook(page, 'buildings', 40);
    let hits = 0, there = 0, tried = 0, chosen = null, ground = [];
    for (const b of sample) {
      const p = await hook(page, 'project', b.lon, b.lat, b.top);
      if (!p || p.x < 20 || p.y < 60 || p.x > box.width - 20 || p.y > box.height - 120) continue;
      if (++tried > 40) break;                                   // each pick is a render pass: slow in software WebGL
      const got = await hook(page, 'pickAt', p.x, p.y);
      if (got === b.ref) { hits++; if (!chosen) chosen = { b, p }; }
      // whatever was picked must be a building that really is at that place: its footprint box holds the point
      // (the inventory has overlapping candidates of one physical building, and nearer buildings hide farther ones)
      const at = got ? await hook(page, 'find', got) : null;
      if (at && at.bbox[0] <= b.lon && b.lon <= at.bbox[2] && at.bbox[1] <= b.lat && b.lat <= at.bbox[3]) there++;
      else if (at) { const q = await hook(page, 'project', at.lon, at.lat, at.top); if (q && Math.hypot(q.x - p.x, q.y - p.y) < 60) there++; }
      const g = await hook(page, 'terrainElevation', b.lon, b.lat);
      if (g !== null) ground.push(Math.abs(g - b.baseElevationM));
    }
    expect(tried).toBeGreaterThan(15);
    expect(hits).toBeGreaterThan(3);                           // roof centres that resolve to their own building
    expect(there / tried).toBeGreaterThan(0.85);               // … and every pick is a building at that spot on screen
    expect(chosen).not.toBeNull();
    const c0 = Date.now();
    await page.mouse.click(box.x + chosen.p.x, box.y + chosen.p.y);
    const panel = page.getByTestId('building-panel');
    await expect(panel).toHaveAttribute('data-ref', chosen.b.ref);
    const clickMs = Date.now() - c0;
    await expect(panel).toHaveAttribute('data-kind', 'candidate');      // the accepted inventory has no admitted identity
    await expect(page.getByTestId('building-height')).toBeVisible();
    // buildings stand on the terrain the map draws (same DSM; bilinear grid vs zoom-12 terrain tiles)
    expect(ground.length).toBeGreaterThan(10);
    expect(pct(ground, 0.5)).toBeLessThan(6);

    // exploratory frame times over a short scripted orbit (requestAnimationFrame deltas)
    const frames = await page.evaluate(async () => {
      const m = window.__twin3dE2E, start = m.camera().bearing, deltas = [];
      let last = performance.now();
      const t0 = last;
      await new Promise((done) => {
        const step = (now) => {
          deltas.push(now - last); last = now;
          m.jumpTo({ bearing: start + ((now - t0) / 6000) * 90 });
          if (now - t0 < 6000) requestAnimationFrame(step); else done();
        };
        requestAnimationFrame(step);
      });
      return deltas.slice(1);
    });
    await settle(page);
    results.counties[county] = {
      tiles_drawn: stats.drawn, buildings_in_view: stats.buildings, tile_requests: stats.requests, cached_mb: +(stats.cachedBytes / 1e6).toFixed(1),
      pick_checks: { tried, roof_centre_resolves_to_itself: hits, pick_is_a_building_at_that_place: there }, selection_click_to_panel_ms: clickMs,
      terrain_vs_building_base_m: { n: ground.length, p50: +pct(ground, 0.5).toFixed(2), p95: +pct(ground, 0.95).toFixed(2), max: +Math.max(...ground).toFixed(2) },
      navigation_to_usable_ms: usableMs === null ? null : Math.round(usableMs), wall_ms_to_settled: Date.now() - t0,
      orbit_frames: { n: frames.length, median_ms: +pct(frames, 0.5).toFixed(1), p95_ms: +pct(frames, 0.95).toFixed(1), median_fps: +(1000 / pct(frames, 0.5)).toFixed(1) },
      js_heap_mb: await page.evaluate(() => (performance.memory ? +(performance.memory.usedJSHeapSize / 1e6).toFixed(1) : null)),
      console_or_page_errors: errors,
    };
    fs.writeFileSync(path.join(OUT, 'pilot-browser-results.json'), JSON.stringify(results, null, 1) + '\n');
    // a software-rendered frame of tens of thousands of buildings is slow: the screenshot gets its own time
    const shot = await page.screenshot({ timeout: 120_000 });
    fs.writeFileSync(path.join(OUT, `pilot-${county}.png`), shot);
    await testInfo.attach(`pilot-${county}.png`, { body: shot, contentType: 'image/png' });
    expect(errors).toEqual([]);
  });
}
