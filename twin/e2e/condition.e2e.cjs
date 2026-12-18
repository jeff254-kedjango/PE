// M12 — building condition and the owner's BIM model in the Twin workbench, in a real browser against the real twin API
// and a disposable PostgreSQL database (twin/e2e/stack.py).
//
// WHAT IS REAL: the twin API process, its database roles and audited owner functions, the IFC validation / conversion,
// the web client. WHAT IS NOT: the session authority is the TEST stand-in (authority_stub.py) — it also signs the
// ownership attestation that the Weespas API signs in a deployment, so this journey proves the TWIN side only (the
// Weespas ownership rule is proven in weespas/tests/test_property_condition.py). The building is a DEVELOPMENT (test)
// identity, the owner is a synthetic account, the IFC file is a SYNTHETIC fixture. Nothing here is real-data evidence.
const fs = require('fs');
const { test, expect, request: playwrightRequest } = require('@playwright/test');

const state = JSON.parse(fs.readFileSync(process.env.TWIN_E2E_STATE, 'utf8'));
const M = state.m12;
const [M_LON, M_LAT] = [M.lon, M.lat];
const OWNER = 'weespas-owner-e2e-0001';
const STRANGER = 'weespas-user-e2e-0002';

async function authority(path, data) {
  const ctx = await playwrightRequest.newContext();
  const r = await ctx.post(`${state.authority_url}${path}`, { data });
  expect(r.ok(), `${path} → ${r.status()}`).toBeTruthy();
  const body = await r.json();
  await ctx.dispose();
  return body;
}
const token = async (sub, role) => (await authority('/__test/token', { sub, role })).token;
const attestation = async (sub) => (await authority('/__test/ownership-attestation', { sub, wsp: M.wsp_id })).attestation;

async function open(page, tok) {
  await page.goto(`/?view=3d&ref=${encodeURIComponent(M.wsp_id)}&wt=${encodeURIComponent(tok)}`);
  // the deep link selects the building once its tile is in view: bring the camera to it (the e2e hooks of the dev client)
  await page.waitForFunction(() => !!window.__twin3dE2E, null, { timeout: 60_000 });
  await page.evaluate((v) => window.__twin3dE2E.jumpTo(v), { center: [M_LON, M_LAT], zoom: 16.5, pitch: 55, bearing: -15 });
  const panel = page.getByTestId('condition-panel');
  await expect(panel).toBeVisible({ timeout: 90_000 });
  await expect(panel).toHaveAttribute('data-wsp', M.wsp_id);
  return panel;
}

test.describe.configure({ mode: 'serial' });

test('the owner submits condition statements and an IFC file, then reviews them in the workbench', async ({ page }, testInfo) => {
  const tok = await token(OWNER, 'agent');
  const api = await playwrightRequest.newContext({ baseURL: state.api_url, extraHTTPHeaders: { Authorization: `Bearer ${tok}` } });
  const wsp = encodeURIComponent(M.wsp_id);

  // before anything is submitted: the public answer, labelled development data, with nothing recorded
  const before = await (await api.get(`/v1/assets/${wsp}/condition`)).json();
  expect(before.development_data).toBe(true);
  expect(before.attributes.map((a) => a.attribute)).toEqual(['insar_vertical_velocity']);

  // the submission (what the Weespas API sends for the verified owner): assertions with an evidence reference
  const submitted = await api.post(`/v1/assets/${wsp}/condition/submissions`, {
    headers: { 'X-Weespas-Ownership-Attestation': await attestation(OWNER) },
    data: { idempotency_key: 'e2e-condition-0001', basis: 'document', statement: 'synthetic e2e statement',
      assertions: [{ attribute: 'construction_year', value: 1998, unit: 'year' },
        { attribute: 'construction_material', value: 'reinforced_concrete', unit: '1' }],
      evidence: [{ ref: 'weespas:property_document:e2e-0001', sha256: 'a'.repeat(64), bytes: 2048, media_type: 'application/pdf', kind: 'condition_evidence' }] },
  });
  expect(submitted.status(), await submitted.text()).toBe(201);
  expect((await submitted.json()).evidence_state_label).toBe('Submitted — not verified');

  // the IFC file: validated, converted to 3D Tiles and recorded
  const ifc = fs.readFileSync(M.ifc_path);
  const declaration = Buffer.from(JSON.stringify({ wsp_id: M.wsp_id, original_ref: 'weespas:property_document:e2e-ifc-0001', filename: 'model.ifc' })).toString('base64url');
  const bim = await api.post('/v1/condition/bim', {
    headers: { 'X-Weespas-Ownership-Attestation': await attestation(OWNER), 'Content-Type': 'application/x-step', 'BIM-Declaration': declaration },
    data: ifc,
  });
  expect(bim.status(), await bim.text()).toBe(201);
  const product = await bim.json();
  expect(product.status).toBe('accepted');
  // an unsupported file is refused with reasons and changes nothing
  const junk = await api.post('/v1/condition/bim', {
    headers: { 'X-Weespas-Ownership-Attestation': await attestation(OWNER), 'Content-Type': 'application/x-step', 'BIM-Declaration': declaration },
    data: Buffer.from('this is not an IFC file'),
  });
  expect(junk.status()).toBe(422);
  expect((await junk.json()).error.details.bim.status).toBe('quarantined');

  // ---- the browser ----
  const panel = await open(page, tok);
  await expect(page.getByTestId('condition-disclaimer')).toContainText('not a professional certification');
  await expect(page.getByTestId('condition-development-data')).toBeVisible();
  // public scope: no owner record is shown until the owner asks for them
  await expect(panel).toHaveAttribute('data-scope', 'public');
  await expect(panel).not.toContainText('1998');
  await page.getByTestId('condition-owner-load').click();
  await expect(page.getByTestId('condition-owner-view')).toBeVisible({ timeout: 30_000 });
  const year = page.locator('[data-testid="condition-attribute"][data-attribute="construction_year"]');
  await expect(year).toContainText('1998');
  await expect(year).toContainText('Submitted — not verified');
  await expect(year.getByTestId('condition-confidence').first()).toContainText('unknown');
  await expect(year.getByTestId('condition-not-verified').first()).toBeVisible();
  await expect(page.locator('[data-testid="condition-attribute"][data-attribute="roof_material"]')).toHaveAttribute('data-state', 'not_recorded');
  await expect(page.getByTestId('condition-owner-audited')).toBeVisible();
  // the BIM record with provenance and limitations, then the model itself
  await expect(page.getByTestId('bim-current')).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId('bim-schema')).toContainText('IFC4');
  await expect(page.getByTestId('bim-limitations')).toContainText('not surveyed');
  await expect(page.getByTestId('bim-development-data')).toBeVisible();
  await expect(page.locator('[data-testid="bim-product"][data-status="quarantined"]')).toHaveCount(1);
  await page.getByTestId('bim-show-model').click();
  await expect(page.getByTestId('bim-preview-svg')).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId('bim-model-label')).toContainText('owner-only');
  const drawn = page.locator('[data-testid="bim-preview-svg"] [data-edges]');
  expect(await drawn.count()).toBeGreaterThan(0);                              // the shell (and the interior) are really drawn
  expect(Number(await drawn.first().getAttribute('data-edges'))).toBeGreaterThan(0);
  await testInfo.attach('owner-condition-and-bim.png', { body: await page.screenshot({ fullPage: true }), contentType: 'image/png' });
  await api.dispose();
});

test('another signed-in user sees the public answer only: no owner record, no BIM, no file', async ({ page }, testInfo) => {
  const tok = await token(STRANGER, 'staff');
  const panel = await open(page, tok);
  await expect(page.getByTestId('condition-disclaimer')).toBeVisible();
  await expect(panel).not.toContainText('1998');
  await page.getByTestId('condition-owner-load').click();
  await expect(page.getByTestId('condition-owner-forbidden')).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId('condition-owner-view')).toHaveCount(0);
  await expect(page.getByTestId('bim-block')).toHaveCount(0);
  await expect(panel).not.toContainText('1998');
  const api = await playwrightRequest.newContext({ baseURL: state.api_url, extraHTTPHeaders: { Authorization: `Bearer ${tok}` } });
  const wsp = encodeURIComponent(M.wsp_id);
  for (const path of [`/v1/assets/${wsp}/condition?scope=owner`, `/v1/assets/${wsp}/bim`, `/v1/assets/${wsp}/bim/tiles/tileset.json`, `/v1/assets/${wsp}/bim/tiles/shell.glb`]) {
    expect((await api.get(path)).status(), path).toBe(403);
  }
  // an attestation for the owner does not help another session
  const stolen = await api.post(`/v1/assets/${wsp}/condition/owner-link`, { headers: { 'X-Weespas-Ownership-Attestation': await attestation(OWNER) } });
  expect(stolen.status()).toBe(403);
  await testInfo.attach('stranger-condition.png', { body: await page.screenshot({ fullPage: true }), contentType: 'image/png' });
  await api.dispose();
});
