// Responsiveness of the identity workbench, MEASURED and recorded — not gated on a target.
//
// DEV class (05 §1.2): a developer machine, software WebGL, a Vite DEV server (unminified modules), a SYNTHETIC
// fixture of a few dozen buildings. The numbers say how the interaction behaves here; the client budgets of 05 §3
// (P-06, P-10: selection response P95 ≤ 500 ms on the LC profile) are NOT VERIFIED by this.
// The only assertion is a sanity bound that would catch a hang.
const fs = require('fs');
const path = require('path');
const { test, expect, request: playwrightRequest } = require('@playwright/test');

const state = JSON.parse(fs.readFileSync(process.env.TWIN_E2E_STATE, 'utf8'));
const OUT = process.env.E2E_OUTPUT_DIR;
const SANITY_MS = 10_000;

function stats(ms) {
  const s = [...ms].sort((a, b) => a - b);
  const rank = (p) => s[Math.min(s.length - 1, Math.max(0, Math.ceil((p / 100) * s.length) - 1))];
  return { n: s.length, p50_ms: Math.round(rank(50)), p95_ms: Math.round(rank(95)), min_ms: Math.round(s[0]), max_ms: Math.round(s[s.length - 1]) };
}

test('interaction responsiveness is measured (DEV, synthetic, not a target)', async ({ page }) => {
  test.setTimeout(240_000);
  const ctx = await playwrightRequest.newContext();
  const tok = (await (await ctx.post(`${state.authority_url}/__test/token`, { data: { sub: 'weespas-user-0042', role: 'staff' } })).json()).token;
  await ctx.dispose();
  const out = { label: 'DEV · SYNTHETIC · Vite dev server · software WebGL — not acceptance evidence', measurements: {} };

  // 1 cold open: navigation → the queue's first item is visible (5 fresh loads; the first is the warm-up and is dropped)
  const open = [];
  for (let i = 0; i < 6; i++) {
    const t0 = Date.now();
    await page.goto(`/?view=identity&wt=${encodeURIComponent(tok)}`);
    await expect(page.getByTestId('queue-item').first()).toBeVisible();
    if (i > 0) open.push(Date.now() - t0);
  }
  out.measurements.open_workbench_to_queue_visible = stats(open);

  // 2 select a queue item → its evidence is shown (alternating between two items so that each click loads a proposal)
  const items = page.getByTestId('queue-item');
  const n = Math.min(await items.count(), 4);
  expect(n).toBeGreaterThanOrEqual(2);
  const select = [];
  for (let i = 0; i < 12; i++) {
    const item = items.nth(i % n);
    const uid = await item.getAttribute('data-proposal');
    const t0 = Date.now();
    await item.click();
    await expect(page.locator(`[data-testid="queue-item"][data-proposal="${uid}"][aria-current="true"]`)).toBeVisible();
    await expect(page.getByTestId('decision-status')).toBeVisible();
    await expect(page.getByTestId('metrics')).toBeVisible();
    if (i >= 2) select.push(Date.now() - t0);
  }
  out.measurements.select_queue_item_to_evidence_visible = stats(select);

  // 3 select a building by wsp_id → its identity panel shows that identifier
  const buildings = page.getByTestId('buildings-in-view').getByTestId('building');
  await expect(buildings.first()).toBeVisible();
  const m = Math.min(await buildings.count(), 6);
  const pick = [];
  for (let i = 0; i < 12; i++) {
    const b = buildings.nth(i % m);
    const wsp = await b.getAttribute('data-wsp');
    const t0 = Date.now();
    await b.click();
    await expect(page.getByTestId('asset-wsp-id')).toHaveText(wsp);
    await expect(page.getByTestId('asset-xrefs')).toBeVisible();
    if (i >= 2) pick.push(Date.now() - t0);
  }
  out.measurements.select_building_to_identity_visible = stats(pick);

  // 4 a pick on the WebGL layer (deck.gl picking pass only; no network)
  const [lon, lat] = state.points.MERGE_A;
  await page.goto(`/?view=identity&wsp=${encodeURIComponent(state.assets.MERGE_A)}&wt=${encodeURIComponent(tok)}`);
  await expect.poll(async () => page.evaluate(([x, y]) => window.__twinIdentityE2E?.pickAt(x, y) ?? null, [lon, lat])).toBe(state.assets.MERGE_A);
  const gl = await page.evaluate(([x, y]) => {
    const t = [];
    for (let i = 0; i < 30; i++) { const t0 = performance.now(); window.__twinIdentityE2E.pickAt(x, y); t.push(performance.now() - t0); }
    return t.slice(5);
  }, [lon, lat]);
  out.measurements.webgl_pick_by_position = stats(gl);

  fs.writeFileSync(path.join(OUT, 'responsiveness.json'), JSON.stringify(out, null, 1) + '\n');
  for (const [name, s] of Object.entries(out.measurements)) expect(s.max_ms, name).toBeLessThan(SANITY_MS);
});
