// M12 — the property OWNER's building-condition and BIM journey, in a real browser, across REAL Weespas and twin
// processes (run-auth-e2e.sh with E2E_TWIN=1; criterion M12-COND-7).
//
// WHAT IS REAL: the Weespas API (role-separated PostgreSQL, real sessions, its ownership rule, its private document
// store, the malware-scanning boundary), the twin API and database (migration 0028, the audited owner functions), the
// HTTP hop between them — Weespas signs the session token and the ownership attestation with its own key and answers
// the twin's introspection; no authority stub — and the production build of the web client in Chromium.
// WHAT IS NOT REAL-WORLD DATA: the owners are throwaway accounts; the building identity is a DEVELOPMENT identity issued
// for a genuine M4 candidate footprint (origin simulated — every screen says "Development data"); the listing is linked
// to it by the existing reference workflow (Weespas export → twin resolve → Weespas apply), nothing hand-written; the
// IFC files are SYNTHETIC fixtures; the scanner is the EICAR-only development engine. Nothing here is real-data evidence.
const fs = require('fs');
const os = require('os');
const path = require('path');
const { execFileSync } = require('child_process');
const { test, expect } = require('@playwright/test');
const h = require('./helpers.cjs');

const TWIN = process.env.E2E_TWIN === '1';
test.skip(!TWIN, 'needs the twin beside Weespas: run with E2E_TWIN=1 E2E_TWIN_POINTS=… (see run-auth-e2e.sh)');

const STATE = TWIN ? JSON.parse(fs.readFileSync(process.env.E2E_TWIN_STATE, 'utf8')) : {};
const RUN_DIR = path.dirname(process.env.E2E_OUTBOX || os.tmpdir());
const PDF = Buffer.from('%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\n%%EOF synthetic e2e evidence');
// the EICAR standard anti-malware test string behind a PNG signature (assembled so this file is not itself flagged)
const EICAR_PNG = Buffer.concat([Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
  Buffer.from('X5O!P%@AP[4\\PZX54(P^)7CC)7}$' + 'EICAR-STANDARD-ANTIVIRUS-TEST-FILE!' + '$H+H*')]);

function twinSide(args) {
  return execFileSync(process.env.E2E_TWIN_PYTHON, ['-m', 'PE.twin.e2e.m12_twin_side', ...args],
    { encoding: 'utf8', env: process.env, stdio: ['ignore', 'pipe', 'pipe'] });
}
const twinRows = (sql, params = {}) => JSON.parse(twinSide(['query', '--state', process.env.E2E_TWIN_STATE, sql, '--params', JSON.stringify(params)]));

async function agent(tag) {
  const person = await h.signUpViaApi(h.newPerson(tag));
  const admin = await h.adminApi();
  const grant = await admin.patch(`admin/users/${person.id}/roles`, { data: { roles: ['user', 'agent'] } });
  expect(grant.status(), await grant.text()).toBe(200);
  await admin.dispose();
  return person;
}

/** A listing of `owner` at the genuine candidate's interior point, linked to the building by the REAL reference workflow. */
async function linkedListing(owner, tag) {
  const seeded = h.runPython(['-m', 'PE.weespas.e2e.seed_listing_e2e', 'category', 'apartment']);
  expect(seeded.status, seeded.stderr).toBe(0);
  const api = await h.apiContext(owner.token);
  const created = await api.post('properties', { data: {
    title: `M12 e2e flat ${tag}`, description: 'Synthetic listing for the building-condition journey.', price: 52000, currency: 'KES',
    listing_type: 'rent', category: 'apartment', location_name: 'Kilimani',
    latitude: STATE.listing_point.lat, longitude: STATE.listing_point.lon } });
  expect(created.status(), await created.text()).toBe(201);
  const listing = await created.json();
  // before the workflow ran: not linked — and nothing is guessed
  const before = await (await api.get(`properties/${listing.id}/condition`)).json();
  expect(before.linked).toBe(false);
  const bundle = path.join(RUN_DIR, `m12-refs-${tag}.json`);
  const result = path.join(RUN_DIR, `m12-refs-${tag}.result.json`);
  const exported = h.runPython(['-m', 'PE.weespas.scripts.building_references', 'export', '--out', bundle]);
  expect(exported.status, exported.stderr).toBe(0);
  twinSide(['link', '--state', process.env.E2E_TWIN_STATE, bundle, '--out', result]);
  const applied = h.runPython(['-m', 'PE.weespas.scripts.building_references', 'apply', result]);
  expect(applied.status, applied.stderr).toBe(0);
  const identity = await (await api.get(`properties/${listing.id}/building-identity`)).json();
  expect(identity.status).toBe('linked');
  expect(identity.wsp_id).toBe(STATE.wsp_id);
  await api.dispose();
  return listing;
}

async function signIn(page, person) {
  await h.passwordLoginViaUi(page, person.email, person.password);
  await expect.poll(() => h.storedToken(page), { timeout: 20_000 }).toBeTruthy();
}

test.describe.configure({ mode: 'serial' });

test('the owner submits and reviews condition statements and a BIM model; a stranger learns nothing', async ({ page, browser }, testInfo) => {
  test.setTimeout(420_000);
  const tag = `${testInfo.project.name}-${Date.now().toString(36)}`;
  const year = testInfo.project.name === 'desktop' ? 1998 : 2003;
  const owner = await agent('m12owner');
  const stranger = await agent('m12stranger');
  const listing = await linkedListing(owner, tag);

  // ---- the owner: dashboard → Building condition & BIM ----
  await signIn(page, owner);
  await page.goto('/stats');
  const link = page.locator(`[data-testid="condition-link-${listing.id}"], [data-testid="condition-link-card-${listing.id}"]`).locator('visible=true').first();
  await expect(link).toBeVisible({ timeout: 30_000 });
  await link.click();
  await expect(page).toHaveURL(new RegExp(`/properties/${listing.id}/condition`));
  await expect(page.getByTestId('condition-disclaimer')).toContainText('not a professional certification');
  await expect(page.getByTestId('condition-disclaimer')).toContainText('not a safety guarantee');
  await expect(page.getByTestId('development-data-badge')).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId('development-data-badge')).toContainText('Development data');
  await expect(page.getByTestId('professional-verification-notice')).toBeVisible();
  await expect(page.getByTestId('insar-detail')).toContainText('not observed');          // no InSAR is linked: never "stable"
  await expect(page.getByTestId('condition-row-roof_material')).toContainText('Not recorded');

  // ---- a statement with an evidence file ----
  await page.getByTestId('condition-form-attribute').selectOption('construction_year');
  await page.getByTestId('condition-form-value').fill(String(year));
  await page.getByTestId('condition-form-basis').selectOption('document');
  await page.getByTestId('condition-form-statement').fill('synthetic e2e statement');
  await page.getByTestId('condition-form-files').setInputFiles({ name: 'completion-certificate.pdf', mimeType: 'application/pdf', buffer: PDF });
  await page.getByTestId('condition-submit').click();
  await expect(page.getByTestId('condition-submit-result')).toContainText('Submitted — not verified', { timeout: 30_000 });
  const row = page.getByTestId('condition-row-construction_year');
  await expect(row).toContainText(String(year), { timeout: 30_000 });
  await expect(page.getByTestId('condition-construction_year-evidence')).toContainText('Submitted — not verified');
  await expect(page.getByTestId('condition-construction_year-confidence')).toContainText('unknown');
  await expect(page.getByTestId('condition-construction_year-verified')).toContainText('Not verified');
  await expect(row.getByTestId('provenance-line').first()).toContainText('owner.property_condition');
  await expect(row.getByTestId('provenance-missing')).toHaveCount(0);
  await page.getByTestId('condition-history-toggle-construction_year').click();
  await expect(page.getByTestId('history-entry-construction_year-0')).toContainText(String(year));
  await expect(page.getByTestId('condition-submissions')).toContainText('synthetic e2e statement');
  await expect(page.getByTestId('condition-submissions')).toContainText(/PDF · \d+ B · sha256 [0-9a-f]{12}/);   // the evidence file, by hash

  // ---- an evidence file the scanner flags is refused; nothing is recorded ----
  await page.getByTestId('condition-form-attribute').selectOption('roof_material');
  await page.getByTestId('condition-form-value').selectOption('iron_sheet');
  await page.getByTestId('condition-form-basis').selectOption('photograph');
  await page.getByTestId('condition-form-files').setInputFiles({ name: 'roof.png', mimeType: 'image/png', buffer: EICAR_PNG });
  await page.getByTestId('condition-submit').click();
  const refused = page.getByTestId('condition-form-error');
  await expect(refused).toBeVisible({ timeout: 30_000 });
  await expect(refused).toHaveAttribute('data-code', 'malware_detected');
  await expect(page.getByTestId('condition-row-roof_material')).toContainText('Not recorded');

  // ---- BIM: an unsupported IFC is rejected with its reason; the synthetic IFC is accepted; then withdrawn ----
  await page.getByTestId('bim-upload-input').setInputFiles(STATE.unsupported_ifc_path);
  await page.getByTestId('bim-upload-submit').click();
  const outcome = page.getByTestId('bim-outcome');
  await expect(outcome).toHaveAttribute('data-status', 'rejected', { timeout: 120_000 });
  await expect(page.getByTestId('bim-reason').first()).toHaveAttribute('data-code', 'bim.unsupported_schema');
  await expect(page.getByTestId('bim-reason').first()).toContainText('IFC');
  await page.getByTestId('bim-upload-input').setInputFiles(STATE.ifc_path);
  await page.getByTestId('bim-upload-submit').click();
  await expect(outcome).toHaveAttribute('data-status', 'accepted', { timeout: 120_000 });
  const product = page.getByTestId('bim-current-product');
  await expect(product).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId('bim-fact-schema')).toContainText('IFC4');
  await expect(page.getByTestId('bim-private-note')).toBeVisible();
  await expect(page.getByTestId('bim-limitations')).toContainText('not surveyed');
  await testInfo.attach('owner-condition-and-bim.png', { body: await page.screenshot({ fullPage: true }), contentType: 'image/png' });

  // ---- the twin database: the assertion with its provenance, the evidence reference, the product ----
  const rows = twinRows(`SELECT x.value, x.unit, x.evidence_state, x.confidence, p.source_id, p.access_class, s.subject,
                                jsonb_array_length(s.evidence), s.development_data
                           FROM attribute_assertion x JOIN asset a USING (asset_uid) JOIN provenance p USING (provenance_uid)
                           JOIN condition_submission s USING (provenance_uid)
                          WHERE a.wsp_id = :w AND x.attribute = 'construction_year' AND s.subject = :o`, { w: STATE.wsp_id, o: owner.id });
  expect(rows).toEqual([[year, 'year', 'submitted', null, 'owner.property_condition', 'owner', owner.id, 1, true]]);
  expect(twinRows(`SELECT count(*) FROM attribute_assertion x JOIN asset a USING (asset_uid)
                    WHERE a.wsp_id = :w AND x.attribute = 'roof_material'`, { w: STATE.wsp_id })).toEqual([[0]]);
  const products = twinRows(`SELECT b.status, b.provenance_uid IS NOT NULL FROM bim_product b JOIN asset a USING (asset_uid)
                              WHERE a.wsp_id = :w AND b.subject = :o ORDER BY b.recorded_at`, { w: STATE.wsp_id, o: owner.id });
  expect(products).toEqual([['rejected', false], ['accepted', true]]);

  // ---- a second signed-in agent who does not own the property: the refusal, and no hint that records exist ----
  const other = await browser.newContext();
  const visitor = await other.newPage();
  await signIn(visitor, stranger);
  await visitor.goto(`/properties/${listing.id}/condition`);
  await expect(visitor.getByTestId('condition-refusal')).toBeVisible({ timeout: 30_000 });
  await expect(visitor.getByTestId('condition-disclaimer')).toContainText('not a professional certification');
  await expect(visitor.locator('body')).not.toContainText(String(year));
  await expect(visitor.getByTestId('condition-current')).toHaveCount(0);
  await expect(visitor.getByTestId('bim-section')).toHaveCount(0);
  const sapi = await h.apiContext(await h.storedToken(visitor));
  for (const p of [`properties/${listing.id}/condition`, `properties/${listing.id}/bim`]) {
    const r = await sapi.get(p);
    expect(r.status(), p).toBe(403);
    expect(await r.text()).not.toContain(String(year));
    expect(await r.text()).not.toContain('wsp:');
  }
  expect((await sapi.post(`properties/${listing.id}/condition/owner-link`)).status()).toBe(403);
  await sapi.dispose();
  await testInfo.attach('stranger-refusal.png', { body: await visitor.screenshot({ fullPage: true }), contentType: 'image/png' });
  await other.close();
  // the stranger's attempts left nothing in the twin: no link, no audit row, no read
  expect(twinRows(`SELECT (SELECT count(*) FROM property_owner_link WHERE subject = :s),
                          (SELECT count(*) FROM restricted_access_audit WHERE subject = :s),
                          (SELECT count(*) FROM condition_submission WHERE subject = :s)`, { s: stranger.id })).toEqual([[0, 0, 0]]);
  expect(twinRows(`SELECT count(*) > 0 FROM restricted_access_audit r JOIN asset a USING (asset_uid)
                    WHERE a.wsp_id = :w AND r.subject = :o AND r.action = 'condition.condition.read_owner'`, { w: STATE.wsp_id, o: owner.id })).toEqual([[true]]);

  // ---- the owner withdraws the model ----
  await page.getByTestId('bim-withdraw').click();
  await page.getByTestId('bim-withdraw-reason').fill('e2e: withdrawn by the owner');
  await page.getByTestId('bim-withdraw-confirm-button').click();
  await expect(page.getByTestId('bim-current-product')).toHaveCount(0, { timeout: 30_000 });
  expect(twinRows(`SELECT b.status FROM bim_product b JOIN asset a USING (asset_uid)
                    WHERE a.wsp_id = :w AND b.subject = :o ORDER BY b.recorded_at DESC LIMIT 1`, { w: STATE.wsp_id, o: owner.id })).toEqual([['withdrawn']]);
});
