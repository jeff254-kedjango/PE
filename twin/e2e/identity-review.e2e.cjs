// The identity-review workbench in a real browser, against the real twin API, worker and database.
//
// SYNTHETIC fixture (twin/tests/operations_support.py); TEST authority (authority_stub.py). The assertions about
// what was persisted go through the twin API with the same session — and, for the audit trail, read what the API
// reports of the database rows.
const fs = require('fs');
const path = require('path');
const { test, expect, request: playwrightRequest } = require('@playwright/test');

const state = JSON.parse(fs.readFileSync(process.env.TWIN_E2E_STATE, 'utf8'));
const OUT = process.env.E2E_OUTPUT_DIR;

async function token(sub, role) {
  const ctx = await playwrightRequest.newContext();
  const r = await ctx.post(`${state.authority_url}/__test/token`, { data: { sub, role } });
  expect(r.ok()).toBeTruthy();
  const body = await r.json();
  await ctx.dispose();
  return body.token;
}

async function setAccount(sub, patch) {
  const ctx = await playwrightRequest.newContext();
  const r = await ctx.post(`${state.authority_url}/__test/account`, { data: { sub, ...patch } });
  expect(r.ok()).toBeTruthy();
  await ctx.dispose();
}

/** The twin API, called directly with a session's token (what the database holds, as the API reports it). */
async function api(tok, pathname, init = {}) {
  const ctx = await playwrightRequest.newContext({ extraHTTPHeaders: { Authorization: `Bearer ${tok}` } });
  const r = await ctx.fetch(`${state.api_url}${pathname}`, init);
  const body = await r.json().catch(() => null);
  await ctx.dispose();
  return { status: r.status(), body };
}

/** Console errors, page errors and failed requests of a page, attached to the test for the record. */
function capture(page, testInfo) {
  const log = { console_errors: [], page_errors: [], failed_requests: [] };
  page.on('console', (m) => { if (m.type() === 'error') log.console_errors.push(m.text()); });
  page.on('pageerror', (e) => log.page_errors.push(String(e)));
  page.on('requestfailed', (r) => log.failed_requests.push(`${r.method()} ${r.url()} ${r.failure()?.errorText}`));
  return async () => {
    await testInfo.attach('browser-log.json', { body: JSON.stringify(log, null, 1), contentType: 'application/json' });
    return log;
  };
}

async function open(page, tok, query = '') {
  await page.goto(`/?view=identity${query}&wt=${encodeURIComponent(tok)}`);
}

async function decide(page, label, reason) {
  await page.getByLabel(label).check();
  await page.getByTestId('decision-reason').fill(reason);
  await page.getByTestId('decision-review').click();
  await expect(page.getByTestId('decision-confirm')).toContainText('authoritative identity decision');
  await page.getByTestId('decision-confirm-button').click();
}

test.describe.configure({ mode: 'serial' });

test('a browser is driven end to end: launch, DOM, screenshot, trace', async ({ page, browserName }, testInfo) => {
  const done = capture(page, testInfo);
  const tok = await token('weespas-user-0042', 'staff');
  await open(page, tok);
  await expect(page.getByTestId('identity-workbench')).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Identity review' })).toBeVisible();
  // the token never stays in the address bar
  expect(page.url()).not.toContain('wt=');
  expect(page.url()).toContain('view=identity');
  const ua = await page.evaluate(() => navigator.userAgent);
  const webgl2 = await page.evaluate(() => !!document.createElement('canvas').getContext('webgl2'));
  expect(webgl2).toBeTruthy();
  const shot = path.join(OUT, 'workbench-open.png');
  await page.screenshot({ path: shot, fullPage: false });
  expect(fs.statSync(shot).size).toBeGreaterThan(10_000);
  await testInfo.attach('agent-control.json', { contentType: 'application/json',
    body: JSON.stringify({ browser: browserName, user_agent: ua, webgl2, url: page.url(), screenshot: shot, title: await page.title() }, null, 1) });
  const log = await done();
  expect(log.page_errors).toEqual([]);
});

test('an anonymous visitor reaches no identity data', async ({ page }, testInfo) => {
  const done = capture(page, testInfo);
  const twinCalls = [];
  page.on('request', (r) => { if (r.url().includes('/twin-api/')) twinCalls.push(r.url()); });
  await page.goto('/?view=identity');
  await expect(page.locator('[data-access-state="denied"]')).toBeVisible();
  await expect(page.getByTestId('identity-workbench')).toHaveCount(0);
  expect(twinCalls).toEqual([]);                                   // the workbench never mounted
  // and the API refuses without a session whatever the client does
  const ctx = await playwrightRequest.newContext();
  for (const p of ['/v1/review-queue', '/v1/assets?lon=36.8&lat=-1.29', `/v1/assets/${state.assets.FAR}`]) {
    expect((await ctx.get(`${state.api_url}${p}`)).status()).toBe(401);
  }
  await ctx.dispose();
  await done();
});

test('a signed-in user who is not a reviewer sees identities, not the review workbench', async ({ page }, testInfo) => {
  const done = capture(page, testInfo);
  const tok = await token('weespas-user-0007', 'user');
  const calls = [];
  page.on('request', (r) => { if (r.url().includes('/twin-api/')) calls.push(new URL(r.url()).pathname); });
  await open(page, tok, `&proposal=${state.proposals.SAME}&wsp=${encodeURIComponent(state.assets.FAR)}`);
  await expect(page.getByTestId('not-a-reviewer')).toContainText('Review is limited to Weespas staff');
  await expect(page.getByTestId('session')).toContainText('Read only');
  await expect(page.getByTestId('review-queue')).toHaveCount(0);
  await expect(page.getByTestId('tab-evidence')).toHaveCount(0);
  await expect(page.getByTestId('decision-form')).toHaveCount(0);
  // the identity of a building is available: by wsp_id
  await expect(page.getByTestId('asset-wsp-id')).toHaveText(state.assets.FAR);
  await expect(page.getByTestId('asset-status')).toHaveText('active');
  await expect(page.getByTestId('asset-decisions')).toHaveCount(0);
  // the public part is shown; restricted dwellings are not — and (WS1.b) a session that is not a reviewer is not even
  // told whether dwelling records exist: nothing on the page mentions them, and the API answers "not_disclosed"
  await expect(page.getByTestId('asset-hierarchy')).toContainText(state.units.part);
  await expect(page.getByTestId('asset-panel')).not.toContainText(state.units.dwelling);
  await expect(page.getByTestId('asset-panel')).not.toContainText('restricted');
  await expect(page.getByTestId('asset-panel')).not.toContainText('Dwelling');
  const hierarchy = await api(tok, `/v1/assets/${state.assets.FAR}/hierarchy`);
  expect(hierarchy.body.restricted_relations).toBe('not_disclosed');
  expect(JSON.stringify(hierarchy.body)).not.toContain(state.units.dwelling);
  // twin 0018 (2026-12-05): whether a building HAS dwelling records is itself restricted — the database no longer tells
  // the API's read credential either. A reviewer is told the same as everyone else, and learns it only by an audited
  // read with a stated reason (one audit row, in the same transaction as the read).
  const staffTok = await token('weespas-user-0042', 'staff');
  const asReviewer = await api(staffTok, `/v1/assets/${state.assets.FAR}/hierarchy`);
  expect(asReviewer.body.restricted_relations).toBe('not_disclosed');
  expect(JSON.stringify(asReviewer.body)).not.toContain(state.units.dwelling);
  const audited = await api(staffTok, `/v1/assets/${state.assets.FAR}/hierarchy?include_restricted=true`,
                            { headers: { 'X-Access-Reason': 'e2e: verifying the audited restricted read' } });
  expect(audited.status).toBe(200);
  expect(audited.body.restricted_relations).toBe('included');
  expect(JSON.stringify(audited.body)).toContain(state.units.dwelling);
  const noReason = await api(staffTok, `/v1/assets/${state.assets.FAR}/hierarchy?include_restricted=true`);
  expect(noReason.status).toBe(400);                                         // reading them needs a reason
  // nothing reviewer-only was even requested …
  expect(calls.filter((p) => /review-queue|match-proposals|adjudications|candidates/.test(p))).toEqual([]);
  // … and asking anyway is refused by the API
  for (const p of ['/v1/review-queue', `/v1/match-proposals/${state.proposals.SAME}`, `/v1/assets/${state.assets.FAR}/adjudications`]) {
    expect((await api(tok, p)).status).toBe(403);
  }
  const post = await api(tok, `/v1/match-proposals/${state.proposals.SAME}/adjudications`, { method: 'POST',
    headers: { 'Idempotency-Key': 'e2e-user-not-allowed', 'Content-Type': 'application/json' },
    data: { outcome: 'same', reason: 'let me in', evidence_fingerprint: 'a'.repeat(64), confirm: true } });
  expect(post.status).toBe(403);
  expect((await api(tok, `/v1/assets/${state.units.dwelling}`)).status).toBe(404);     // a dwelling is not disclosed
  const log = await done();
  expect(log.page_errors).toEqual([]);
});

test('map selection is by stable wsp_id — in the layer, in the list and in the URL', async ({ page }, testInfo) => {
  const done = capture(page, testInfo);
  const tok = await token('weespas-user-0042', 'staff');
  await open(page, tok, `&wsp=${encodeURIComponent(state.assets.FAR)}`);
  await expect(page.getByTestId('asset-wsp-id')).toHaveText(state.assets.FAR);
  // the buildings the map layer holds are permanent identities, and FAR is among them
  await expect.poll(async () => page.evaluate(() => window.__twinIdentityE2E?.rendered() ?? [])).toContain(state.assets.FAR);
  const rendered = await page.evaluate(() => window.__twinIdentityE2E.rendered());
  for (const id of rendered) expect(id).toMatch(/^wsp:building:[0-7][0-9A-HJKMNP-TV-Z]{25}$/);
  expect(new Set(rendered).size).toBe(rendered.length);
  // a pick on the painted layer at FAR's position resolves to FAR's wsp_id (WebGL picking, not a list index)
  const [lon, lat] = state.points.FAR;
  await expect.poll(async () => page.evaluate(([x, y]) => window.__twinIdentityE2E.pickAt(x, y), [lon, lat])).toBe(state.assets.FAR);
  expect(await page.evaluate(() => window.__twinIdentityE2E.selected())).toBe(state.assets.FAR);
  // the list of buildings in view is keyed by wsp_id and selecting there selects on the map too
  const buttons = page.getByTestId('buildings-in-view').getByTestId('building');
  await expect(buttons.first()).toBeVisible();
  const ids = await buttons.evaluateAll((els) => els.map((e) => e.getAttribute('data-wsp')));
  expect(ids).toEqual([...ids].sort());
  expect(ids).toContain(state.assets.FAR);
  await expect(page.locator(`[data-testid="building"][data-wsp="${state.assets.FAR}"]`)).toHaveAttribute('aria-pressed', 'true');
  // the same building asked for by position through the API gives the same identifier
  const hit = await api(tok, `/v1/assets?lon=${lon}&lat=${lat}&radius_m=3`);
  expect(hit.body.features.map((f) => f.wsp_id)).toEqual([state.assets.FAR]);
  expect(page.url()).toContain(encodeURIComponent(state.assets.FAR));
  await page.screenshot({ path: path.join(OUT, 'map-selection-by-wsp-id.png') });
  const log = await done();
  expect(log.page_errors).toEqual([]);
});

test('a reviewer inspects the evidence and records "same": the identity, its lineage and the history follow', async ({ page }, testInfo) => {
  const done = capture(page, testInfo);
  const tok = await token('weespas-user-0042', 'staff');
  const before = await api(tok, `/v1/assets/${state.assets.SAME}`);
  expect(before.body.open_source_references).toBe(1);
  await open(page, tok);
  // 1 the queue
  await expect(page.getByTestId('session')).toContainText('Reviewer');
  await expect(page.getByRole('tab', { name: `To review (${state.counts.open_review_items})` })).toBeVisible();
  const item = page.locator(`[data-testid="queue-item"][data-proposal="${state.proposals.SAME}"]`);
  await expect(item).toContainText('Review band');
  await expect(item).toContainText(state.assets.SAME);
  await item.click();
  // 2–3 the records and their identity status: a candidate has none; the asset has a permanent one
  await expect(page.getByTestId('decision-status')).toContainText('PROPOSAL — not an identity decision');
  await expect(page.getByTestId('decision-status')).toHaveAttribute('data-state', 'open');
  await expect(page.getByTestId('subject-A')).toContainText('No permanent identity');
  await expect(page.getByTestId('subject-B-wsp')).toHaveText(state.assets.SAME);
  // 6 source and version provenance
  await expect(page.getByTestId('subject-A')).toContainText('footprints.microsoft_global_ml_buildings');
  await expect(page.getByTestId('subject-A')).toContainText('release');
  await expect(page.getByTestId('subject-B')).toContainText('footprints.google_open_buildings');
  await expect(page.getByTestId('subject-B')).toContainText('release v3');
  await expect(page.getByTestId('subject-B')).toContainText('geometry version 1');
  await expect(page.getByTestId('provenance')).toContainText('m5.2-identity-matcher/1');
  // 5 the evidence and the metrics behind it — the numbers of the fixture (two 20 × 10 m outlines 4 m apart)
  const metric = (k) => page.locator(`[data-testid="metrics"] [data-metric="${k}"]`);
  await expect(metric('iou')).toHaveText(/^0\.66\d$/);
  await expect(metric('overlap_of_smaller')).toHaveText(/^0\.80\d$/);
  await expect(metric('centroid_distance_m')).toHaveText(/^(3\.9\d|4(\.0\d)?) m$/);
  await expect(metric('hausdorff_m')).toHaveText(/^(3\.9\d|4(\.0\d)?) m$/);
  await expect(metric('height_agreement')).toHaveText('not available');
  await expect(page.getByTestId('score')).toHaveText('0.70');
  await expect(page.getByTestId('score-meaning')).toContainText('not a probability');
  // 4 the geometry and the spatial relationship: both subjects are drawn; the asset is pickable at its position
  await expect.poll(async () => page.evaluate(() => window.__twinIdentityE2E?.rendered() ?? [])).toContain(state.assets.SAME);
  const [lon, lat] = state.points.SAME;
  await expect.poll(async () => page.evaluate(([x, y]) => window.__twinIdentityE2E.pickAt(x, y), [lon, lat])).toBe(state.assets.SAME);
  await page.screenshot({ path: path.join(OUT, 'proposal-evidence.png') });
  // 8–10 outcome, reason, confirmation — nothing is sent before the confirmation
  const posts = [];
  page.on('request', (r) => { if (r.method() === 'POST' && r.url().includes('/adjudications')) posts.push(r); });
  await page.getByLabel('Same building').check();
  await page.getByTestId('decision-review').click();
  await expect(page.getByTestId('decision-problem')).toContainText('reason');
  await page.getByTestId('decision-reason').fill('e2e: the two outlines are one house');
  await page.getByTestId('decision-review').click();
  await expect(page.getByTestId('decision-confirm')).toContainText('Confirm: Same building');
  expect(posts.length).toBe(0);
  await page.getByTestId('decision-confirm-button').dblclick();          // an impatient double click files ONE decision
  // 11 the resulting identity status and lineage
  await expect(page.getByTestId('decision-status')).toContainText('DECIDED — Same building');
  await expect(page.getByTestId('decision-form')).toHaveCount(0);
  await expect(page.getByTestId('proposal-decisions')).toContainText('e2e: the two outlines are one house');
  await expect(page.getByRole('tab', { name: `To review (${state.counts.open_review_items - 1})` })).toBeVisible();
  await expect(item).toHaveCount(0);
  await page.locator(`[data-testid="open-identity"][data-wsp="${state.assets.SAME}"]`).click();
  await expect(page.getByTestId('asset-wsp-id')).toHaveText(state.assets.SAME);            // the SAME identifier as before
  await expect(page.getByTestId('asset-status')).toHaveText('active');
  await expect(page.locator('[data-testid="asset-xrefs"] li[data-open="true"]')).toHaveCount(2);
  await expect(page.getByTestId('asset-xrefs')).toContainText('footprints.microsoft_global_ml_buildings');
  await expect(page.getByTestId('asset-lineage')).toContainText('source reference added');
  await expect(page.getByTestId('asset-lineage')).toContainText('by weespas-user-0042');
  await expect(page.getByTestId('asset-decisions')).toContainText('Same building');
  await page.screenshot({ path: path.join(OUT, 'identity-after-decision.png') });
  // 12 the decision history can be revisited
  await page.getByRole('tab', { name: 'Decided' }).click();
  const decided = page.locator(`[data-testid="queue-item"][data-proposal="${state.proposals.SAME}"]`);
  await expect(decided).toContainText('Decided: Same building');
  await decided.click();
  await expect(page.getByTestId('decision-status')).toContainText('DECIDED — Same building');
  // what was persisted (through the API): one request, one applied decision, bound to the evidence, by this reviewer
  const hist = await api(tok, `/v1/assets/${state.assets.SAME}/adjudications`);
  expect(hist.body.decisions.map((d) => [d.outcome, d.status, d.reviewer_subject, d.reviewer_role])).toEqual(
    [['same', 'applied', 'weespas-user-0042', 'staff']]);
  const d = await api(tok, `/v1/adjudications/${hist.body.decisions[0].request_uid}`);
  expect(d.body.authorization_evidence.authority).toBe('weespas');
  expect(d.body.authorization_evidence.role_at_decision).toBe('staff');
  expect(d.body.evidence.bound_to.evidence_fingerprint).toBe(hist.body.decisions[0].evidence_fingerprint);
  expect(d.body.before_state.assets[0].open_source_references.length).toBe(1);
  expect(d.body.after_state.assets[0].open_source_references.length).toBe(2);
  const after = await api(tok, `/v1/assets/${state.assets.SAME}`);
  expect([after.body.wsp_id, after.body.status, after.body.open_source_references]).toEqual([state.assets.SAME, 'active', 2]);
  const cand = await api(tok, `/v1/candidates/${state.processing_run_id}/${state.candidates.SAME}`);
  expect([cand.body.wsp_id, cand.body.resolved_by]).toEqual([state.assets.SAME, 'adjudicated_same']);
  expect(posts.length).toBe(1);
  const log = await done();
  expect(log.page_errors).toEqual([]);
});

test('a split recorded in the interface ends the parent and shows the new identities', async ({ page }, testInfo) => {
  const done = capture(page, testInfo);
  const tok = await token('weespas-user-0042', 'staff');
  await open(page, tok, `&proposal=${state.proposals.SPLIT_1}`);
  await expect(page.getByTestId('evidence-panel')).toContainText('many to one');
  await page.getByLabel('Split into several buildings').check();
  const boxes = page.getByTestId('decision-form').getByRole('checkbox');
  await expect(boxes).toHaveCount(2);
  for (let i = 0; i < 2; i++) await boxes.nth(i).check();
  await page.getByTestId('decision-reason').fill('e2e: one outline over two separate houses');
  await page.getByTestId('decision-review').click();
  await page.getByTestId('decision-confirm-button').click();
  await expect(page.getByTestId('decision-status')).toContainText('DECIDED — Split into several buildings');
  await page.locator(`[data-testid="open-identity"][data-wsp="${state.assets.SPLIT}"]`).click();
  await expect(page.getByTestId('asset-status')).toHaveText('split');
  const succ = page.getByTestId('asset-successors');
  await expect(succ).toContainText('has ended and is never reused');
  await expect(succ.getByRole('button')).toHaveCount(2);
  const children = await succ.getByRole('button').allInnerTexts();
  for (const c of children) expect(c).toMatch(/^wsp:building:/);
  expect(children).not.toContain(state.assets.SPLIT);
  await succ.getByRole('button').first().click();                           // follow the lineage by wsp_id
  await expect(page.getByTestId('asset-wsp-id')).toHaveText(children[0]);
  await expect(page.getByTestId('asset-status')).toHaveText('active');
  await expect(page.getByTestId('asset-lineage')).toContainText('split');
  const parent = await api(tok, `/v1/assets/${state.assets.SPLIT}`);
  expect(parent.body.identity.status).toBe('split');
  expect(parent.body.identity.current.sort()).toEqual([...children].sort());
  expect(parent.body.open_source_references).toBe(1);                       // the parent's own record stays on file
  const log = await done();
  expect(log.page_errors).toEqual([]);
});

test('a duplicate correction keeps the earlier identity; the interface offers no choice of survivor', async ({ page }, testInfo) => {
  const done = capture(page, testInfo);
  const tok = await token('weespas-admin-0001', 'admin');
  await open(page, tok, `&proposal=${state.proposals.DUP}`);
  await expect(page.getByTestId('subject-A')).toContainText('Permanent identity');
  await expect(page.getByTestId('subject-B')).toContainText('Permanent identity');
  const radios = await page.getByTestId('decision-form').getByRole('radio').evaluateAll((els) => els.map((e) => e.value));
  expect(radios).toEqual(['merge:duplicate_correction', 'merge:physical_merge', 'different', 'not_a_building']);     // no 'same' for two identities
  await decide(page, 'Duplicate identity (correction)', 'e2e: one unchanged house registered twice');
  await expect(page.getByTestId('decision-status')).toContainText('DECIDED — Merge');
  const a = await api(tok, `/v1/assets/${state.assets.DUP}`), b = await api(tok, `/v1/assets/${state.assets.DUP_M}`);
  expect([a.body.status, b.body.status]).toEqual(['active', 'retired']);                 // DUP was created first: it is kept
  expect(b.body.identity.current).toEqual([state.assets.DUP]);
  expect(a.body.open_source_references).toBe(2);
  const hist = await api(tok, `/v1/assets/${state.assets.DUP_M}/adjudications`);
  expect(hist.body.decisions[0].reviewer_role).toBe('admin');
  const lin = await api(tok, `/v1/assets/${state.assets.DUP_M}/lineage`);
  expect(lin.body.events.map((e) => [e.event_type, e.change_class])).toEqual([['duplicate_correction', 'administrative_correction']]);
  const log = await done();
  expect(log.page_errors).toEqual([]);
});

test('errors are shown as errors and can be retried', async ({ page }, testInfo) => {
  const done = capture(page, testInfo);
  const tok = await token('weespas-user-0042', 'staff');
  let fail = true;
  await page.route('**/twin-api/v1/review-queue*', async (route) => {
    if (!fail) return route.continue();
    await route.fulfill({ status: 503, contentType: 'application/json',
      body: JSON.stringify({ error: { code: 'database_unavailable', message: 'The twin database is not available', request_id: 'e2e-503' } }) });
  });
  await open(page, tok);
  await expect(page.getByText('The review queue could not be loaded')).toBeVisible();
  await expect(page.getByRole('alert').first()).toContainText('e2e-503');
  await expect(page.getByTestId('queue-item')).toHaveCount(0);
  fail = false;
  await page.getByRole('button', { name: 'Try again' }).click();
  await expect(page.getByTestId('queue-item').first()).toBeVisible();
  // a proposal that does not exist
  await page.goto(`/?view=identity&proposal=00000000-0000-4000-8000-000000000000&wt=${encodeURIComponent(tok)}`);
  await expect(page.getByText('This proposal does not exist')).toBeVisible();
  await done();
});

test('a role withdrawn mid-session stops the next decision; nothing is recorded', async ({ page }, testInfo) => {
  const done = capture(page, testInfo);
  const sub = 'weespas-user-0100';
  const tok = await token(sub, 'staff');
  await open(page, tok, `&proposal=${state.proposals.MERGE_A}`);
  await expect(page.getByTestId('decision-form')).toBeVisible();
  await setAccount(sub, { role: 'user' });                                  // Weespas withdraws the staff role; the token is unchanged
  await decide(page, 'Different buildings', 'e2e: should not be recorded');
  await expect(page.getByRole('alert').filter({ hasText: 'You are not allowed to record this decision' })).toBeVisible();
  await expect(page.getByTestId('decision-success')).toHaveCount(0);
  const reviewer = await token('weespas-user-0042', 'staff');
  const p = await api(reviewer, `/v1/match-proposals/${state.proposals.MERGE_A}`);
  expect([p.body.state, p.body.decisions.length]).toEqual(['open', 0]);
  await done();
});

test('"different" recorded in the interface changes no identity and releases the candidate', async ({ page }, testInfo) => {
  const done = capture(page, testInfo);
  const tok = await token('weespas-user-0042', 'staff');
  const before = await api(tok, `/v1/assets/${state.assets.E2E_DIFFERENT}`);
  await open(page, tok, `&proposal=${state.proposals.E2E_DIFFERENT}`);
  await expect(page.getByTestId('evidence-panel')).toBeVisible();
  await decide(page, 'Different buildings', 'e2e: two separate houses side by side');
  await expect(page.getByTestId('decision-status')).toContainText('DECIDED — Different buildings');
  const p = await api(tok, `/v1/match-proposals/${state.proposals.E2E_DIFFERENT}`);
  expect([p.body.state, p.body.decisions.length, p.body.decisions[0].outcome, p.body.decisions[0].status]).toEqual(
    ['adjudicated', 1, 'different', 'applied']);
  const after = await api(tok, `/v1/assets/${state.assets.E2E_DIFFERENT}`);
  expect([after.body.status, after.body.open_source_references]).toEqual([before.body.status, before.body.open_source_references]);
  const lin = await api(tok, `/v1/assets/${state.assets.E2E_DIFFERENT}/lineage`);
  expect(lin.body.events).toEqual([]);                                       // 'different' is a decision, not a lifecycle event
  const cand = await api(tok, `/v1/candidates/${state.processing_run_id}/${state.candidates.E2E_DIFFERENT}`);
  expect(cand.status).toBe(200);
  expect(cand.body.wsp_id ?? null).toBeNull();                              // not attached to the asset: it is another building
  const log = await done();
  expect(log.page_errors).toEqual([]);
});

test('"not a building" recorded in the interface rejects the candidate and leaves the identity alone', async ({ page }, testInfo) => {
  const done = capture(page, testInfo);
  const tok = await token('weespas-admin-0001', 'admin');
  await open(page, tok, `&proposal=${state.proposals.E2E_NOT_A_BUILDING}`);
  await page.getByRole('radio', { name: /^Not a building/ }).check();
  await expect(page.getByLabel('What is not a building')).toHaveValue('candidate');
  await page.getByTestId('decision-reason').fill('e2e: the outline is a shipping container');
  await page.getByTestId('decision-review').click();
  await page.getByTestId('decision-confirm-button').click();
  await expect(page.getByTestId('decision-status')).toContainText('DECIDED — Not a building');
  const p = await api(tok, `/v1/match-proposals/${state.proposals.E2E_NOT_A_BUILDING}`);
  expect([p.body.state, p.body.decisions[0].outcome, p.body.decisions[0].status, p.body.decisions[0].reviewer_role]).toEqual(
    ['adjudicated', 'not_a_building', 'applied', 'admin']);
  const asset = await api(tok, `/v1/assets/${state.assets.E2E_NOT_A_BUILDING}`);
  expect(asset.body.status).toBe('active');                                  // the candidate was rejected, not the building
  const cand = await api(tok, `/v1/candidates/${state.processing_run_id}/${state.candidates.E2E_NOT_A_BUILDING}`);
  expect(JSON.stringify(cand.body)).toContain('rejected');
  const log = await done();
  expect(log.page_errors).toEqual([]);
});

test('a physical merge recorded in the interface ends both identities and creates one new identity', async ({ page }, testInfo) => {
  const done = capture(page, testInfo);
  const tok = await token('weespas-user-0042', 'staff');
  await open(page, tok, `&proposal=${state.proposals.MERGE_A}`);
  await expect(page.getByTestId('evidence-panel')).toContainText('one to many');
  await page.getByRole('radio', { name: /^Physically merged into one new building/ }).check();
  const boxes = page.getByTestId('decision-form').getByRole('checkbox');
  await expect(boxes).toHaveCount(2);                                        // the two identities the candidate covers — nothing else is offered
  for (let i = 0; i < 2; i++) await boxes.nth(i).check();
  await page.getByTestId('decision-reason').fill('e2e: two houses were joined into one building');
  await page.getByTestId('decision-review').click();
  await expect(page.getByRole('alert').filter({ hasText: 'date of the change' })).toBeVisible();     // a physical change has a date
  await page.getByLabel('Date of the change').fill('2026-09-01');
  await page.getByTestId('decision-review').click();
  await page.getByTestId('decision-confirm-button').click();
  await expect(page.getByTestId('decision-status')).toContainText('DECIDED — Merge');
  const a = await api(tok, `/v1/assets/${state.assets.MERGE_A}`), b = await api(tok, `/v1/assets/${state.assets.MERGE_B}`);
  expect([a.body.status, b.body.status]).toEqual(['merged', 'merged']);
  expect(a.body.identity.current).toEqual(b.body.identity.current);
  const successor = a.body.identity.current[0];
  expect(successor).toMatch(/^wsp:building:/);
  expect([state.assets.MERGE_A, state.assets.MERGE_B]).not.toContain(successor);      // a NEW identity, not one of the old ones
  const lin = await api(tok, `/v1/assets/${successor}/lineage`);
  expect(lin.body.events.map((e) => [e.event_type, e.change_class])).toEqual([['merge', 'physical_change']]);
  expect(a.body.open_source_references).toBe(1);                             // not a duplicate correction: references stay where they were
  await page.locator(`[data-testid="open-identity"][data-wsp="${state.assets.MERGE_A}"]`).click();
  await expect(page.getByTestId('asset-status')).toHaveText('merged');
  await expect(page.getByTestId('asset-successors').getByRole('button')).toHaveText([successor]);
  const log = await done();
  expect(log.page_errors).toEqual([]);
});

test('a session that ends while the workbench is open is told so and sees no more data', async ({ page }, testInfo) => {
  const done = capture(page, testInfo);
  const sub = 'weespas-user-0200';
  const tok = await token(sub, 'staff');
  // What the visitor is TOLD is read as ONE snapshot, inside the page, at the first moment the session-ended state is
  // rendered — before the gate's 1.6 s redirect to sign-in can replace the page. (Acceptance history: the earlier
  // version read it with separate assertions after clicking a tab with a 5 s timeout; when the 401 arrived first the
  // tab was already gone, the click waited, the redirect fired and every check looked at another page — 2 failures in
  // 5 runs of the WS1.b closure. A follow-up that held the sign-in request and asserted the old page was still shown
  // afterwards asserted something that is not required — after the redirect the sign-in page is what the visitor
  // should see — and failed once. Both are kept in .ci-work/m5-2/ws1b-closure/evidence/twin-e2e-attempts/.)
  const loginAttempts = [];
  await page.route(`${state.authority_url}/login*`, async (route) => {
    loginAttempts.push(route.request().url());
    await route.fulfill({ status: 200, contentType: 'text/html', body: '<!doctype html><title>sign in</title><p data-testid="weespas-sign-in">Weespas sign-in (test)</p>' });
  });
  await open(page, tok);
  await expect(page.getByTestId('queue-item').first()).toBeVisible();
  // The snapshot is handed to this process BY VALUE at the moment it is taken (an exposed function called from a
  // MutationObserver), so it survives the redirect that follows. (History: it used to be a JSHandle from
  // waitForFunction, read with jsonValue() after the tab click below. When that click waited — the tab is gone once
  // the session-ended screen is shown — the 1.6 s redirect destroyed the page's execution context first and
  // jsonValue() failed: 2 failures in 3 runs of the M5.2 residual hardening, evidence twin-e2e-run2 / run3 there.
  // Every assertion below is unchanged.)
  let deliver;
  const told = new Promise((resolve, reject) => {
    deliver = resolve;
    setTimeout(() => reject(new Error('the session-ended state was not rendered within 30 s')), 30_000);
  });
  await page.exposeFunction('__sessionEndedSnapshot', (snap) => deliver(snap));
  await page.evaluate(() => {
    const take = () => {
      if (!document.querySelector('[data-access-state="revoked"]')) return false;
      window.__sessionEndedSnapshot({ text: document.body.innerText, workbench: document.querySelectorAll('[data-testid="identity-workbench"]').length,
                                      queueItems: document.querySelectorAll('[data-testid="queue-item"]').length, url: location.href });
      return true;
    };
    if (!take()) {
      const observer = new MutationObserver(() => { if (take()) observer.disconnect(); });
      observer.observe(document.documentElement, { subtree: true, childList: true, attributes: true });
    }
  });
  await setAccount(sub, { active: false });                                 // signed out in Weespas; the token is unchanged
  // the next request of the workbench is refused with 401 (whichever it is: the click below, or the map loading).
  // The click may wait — for actionability, or for a tab the session-ended screen has already removed: the snapshot
  // above is taken in the page meanwhile and already delivered, so neither the wait nor the redirect can lose it.
  // (A 300 ms timeout here gave up before the tab was clickable, so no request was made at all — final run 1 of the
  // gap closure.)
  await page.getByRole('tab', { name: 'Decided' }).click({ timeout: 5_000 }).catch(() => undefined);
  const snapshot = await told;
  expect(snapshot.text).toContain('Your session has ended');
  expect(snapshot.workbench).toBe(0);                                       // nothing keeps showing identity data
  expect(snapshot.queueItems).toBe(0);
  expect(snapshot.text).not.toContain(state.assets.SAME);
  // … and the visitor is then sent to sign in, once
  await expect.poll(() => loginAttempts.length, { timeout: 15_000 }).toBeGreaterThan(0);
  expect(loginAttempts[0]).toContain('/login?next=insar');
  await expect(page.getByTestId('weespas-sign-in')).toBeVisible();
  // the token is refused by the API itself, whatever the page shows
  expect((await api(tok, '/v1/review-queue')).status).toBe(401);
  expect((await api(tok, `/v1/assets/${state.assets.FAR}`)).status).toBe(401);
  await done();
});
