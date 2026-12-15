// Staff and roles (M8 / WP-C8) from signed-in browsers, against the REAL services: the built seller console,
// the real Weespas API as the session authority, the real Commerce API on its provisioned role model
// (run-auth-e2e.sh with E2E_DOWNSTREAM=1). Nothing is mocked and no identity is invented: every person signs
// up through Weespas, every Commerce token is minted by Weespas for that person's session, and every answer
// asserted here is the Commerce backend's own.
//
// What it shows — the permitted path and the refused one, in the screens and at the API:
//   * signed out: the sign-in gate, and no request to Commerce;
//   * the Owner reaches "Manage people" from the console, invites a Staff member and a Manager through the
//     form; a second invitation of the same person is the backend's 409, shown in place;
//   * only the invited person can accept (another account and the Owner get the uniform 404); after
//     accepting, /me/memberships and …/permissions/mine say "Staff" and the screens show exactly that;
//   * a Staff member is refused the Owner's operations by the backend (403 permission-denied) and the screens
//     offer none of them — also after forging a role in localStorage and in the URL; a Manager (OD-30) is offered
//     and allowed Staff administration only — never a Manager appointment, never the activity log;
//   * another business's Owner gets the uniform 404 for every team route of this business, in the browser
//     (the refusal is the page; nothing of the business is rendered) and at the API;
//   * the Owner removes the Staff member; that person's NEXT request is refused while their Weespas session
//     is still valid, and their open page turns into the refusal;
//   * approvals: no production route is approval-required under the policy in force, so no request exists —
//     the list is empty and deciding / cancelling an unknown request is refused (404 / 403).
//
// OD-29 / OD-30 are decided (2026-12-08); the CONTENT of each duty profile is not: the spec asserts only what the
// backend enforces today (six empty bundles) and that the screens label it as awaiting the Project Owner.
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const { test, expect, request } = require('@playwright/test');
const {
  newPerson, signUpViaApi, apiContext, storedToken, passwordLoginViaUi, PASSWORD, OUTPUT_ROOT,
} = require('./helpers.cjs');

const DOWNSTREAM = process.env.E2E_DOWNSTREAM === '1';
const COMMERCE = process.env.E2E_COMMERCE_URL;

test.skip(!DOWNSTREAM, 'needs commerce: run with E2E_DOWNSTREAM=1 (see run-auth-e2e.sh)');
test.describe.configure({ mode: 'serial' });

// ---- helpers ----------------------------------------------------------------------------

/** The Commerce token Weespas mints for this person's session — the same call the console makes. */
async function commerceToken(person) {
  const api = await apiContext(person.token);
  const res = await api.get('commerce/session-token');
  expect(res.status(), await res.text()).toBe(200);
  const body = await res.json();
  await api.dispose();
  return body.token;
}

/** A Commerce API client acting as `person` (their own Weespas-minted token). */
async function commerceApi(person) {
  return request.newContext({
    baseURL: `${COMMERCE}/api/v1/`,
    extraHTTPHeaders: { Authorization: `Bearer ${person.commerce}` },
  });
}

/** [status, detail.code] of an answer. */
async function answer(res) {
  let code = null;
  try {
    const detail = (await res.json()).detail;
    code = detail && typeof detail === 'object' && !Array.isArray(detail) ? detail.code ?? null : null;
  } catch { /* no JSON body */ }
  return [res.status(), code];
}

async function signInViaUi(page, person) {
  await passwordLoginViaUi(page, person.email, PASSWORD);
  await expect.poll(() => storedToken(page)).not.toBeNull();
  await page.waitForURL((u) => !u.pathname.startsWith('/login'));
}

/** Every request a page makes to Commerce: method, path (+ query), status. No token is kept. */
function recordCommerce(page, who, log) {
  page.on('response', (res) => {
    const url = res.request().url();
    if (!url.startsWith(COMMERCE)) return;
    const u = new URL(url);
    log.push({ who, method: res.request().method(), path: u.pathname + u.search, status: res.status() });
  });
}

const governanceCalls = (log, who) => log.filter((c) => c.who === who
  && /\/api\/v1\/(businesses|shops|me\/(memberships|invitations)|permissions)\b/.test(c.path));

/** The element lies BELOW the fixed site navbar (not under it, where a pointer cannot reach it). */
async function expectClearOfNavbar(page, locator, what) {
  await expect(locator).toBeVisible();
  await page.evaluate(() => window.scrollTo(0, 0));
  const nav = await page.locator('nav.navbar').boundingBox();
  const box = await locator.boundingBox();
  expect(box.y, `${what} starts below the navbar`).toBeGreaterThanOrEqual(nav.y + nav.height);
}

/** The page is no wider than the screen: nothing scrolls sideways and a dialog's buttons stay reachable. */
async function expectNoSidewaysScroll(page, where) {
  const { scrollWidth, clientWidth } = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth, clientWidth: document.documentElement.clientWidth,
  }));
  expect(scrollWidth, `${where}: the document is as wide as the screen`).toBeLessThanOrEqual(clientWidth);
}

const teamUrl = (kind, id) => `/trade/sell/team/${kind}/${encodeURIComponent(id)}`;

// ---- the people of this run ---------------------------------------------------------------

const S = { calls: [] };   // shared state of the serial scenario

test.beforeAll(async () => {
  for (const tag of ['owner', 'staff', 'manager', 'stranger', 'rival']) {
    const person = await signUpViaApi(newPerson(`team-${tag}`));
    person.commerce = await commerceToken(person);
    const api = await commerceApi(person);
    const me = await api.get('me/memberships');
    expect(me.status(), await me.text()).toBe(200);
    person.uuid = (await me.json()).user_uuid;
    await api.dispose();
    S[tag] = person;
  }
  // Two businesses of two unrelated Owners, each with one shop — through the real seller routes.
  for (const [tag, name] of [['owner', 'Duka'], ['rival', 'Rival']]) {
    const api = await commerceApi(S[tag]);
    const trading = `E2E ${name} ${crypto.randomBytes(3).toString('hex')}`;
    const business = await api.post('businesses', { data: { trading_name: trading } });
    expect(business.status(), await business.text()).toBe(201);
    const businessId = (await business.json()).business_id;
    const shop = await api.post('shops', { data: { name: `${trading} shop`, display_name: trading, business_id: businessId } });
    expect(shop.status(), await shop.text()).toBe(201);
    S[tag].business = { id: businessId, name: trading, shopId: String((await shop.json()).id), shopName: `${trading} shop` };
    await api.dispose();
  }
});

test.afterAll(async () => {
  for (const key of ['ownerContext', 'staffContext']) await S[key]?.close();
  // Evidence: every Commerce request the pages themselves made (the real client in the real build).
  fs.mkdirSync(OUTPUT_ROOT, { recursive: true });
  fs.writeFileSync(path.join(OUTPUT_ROOT, 'team-governance-browser-calls.json'), JSON.stringify(S.calls, null, 1));
});

// ---- scenarios ------------------------------------------------------------------------------

test('signed out: the team pages show the sign-in gate and ask Commerce nothing', async ({ page }) => {
  const log = [];
  recordCommerce(page, 'anonymous', log);
  for (const url of ['/trade/sell/team', teamUrl('businesses', S.owner.business.id), teamUrl('shops', S.owner.business.shopId)]) {
    await page.goto(url);
    await expectClearOfNavbar(page, page.locator('.seller-console--gate').getByRole('link', { name: 'Sign in' }), 'the sign-in link');
    await expect(page.getByRole('tablist')).toHaveCount(0);
    await expect(page.getByTestId('team-refusal')).toHaveCount(0);
  }
  expect(log).toEqual([]);
  // The API itself: no token, no answer.
  const anonymous = await request.newContext({ baseURL: `${COMMERCE}/api/v1/` });
  for (const route of ['me/memberships', 'me/invitations', 'permissions/catalogue',
    `businesses/${S.owner.business.id}/members`, `shops/${S.owner.business.shopId}/approvals`]) {
    expect((await anonymous.get(route)).status(), route).toBe(401);
  }
  await anonymous.dispose();
});

test('the Owner: console → Manage people; invites through the form; the backend’s 409 is shown in place', async ({ browser }) => {
  S.ownerContext = await browser.newContext();
  const page = S.ownerPage = await S.ownerContext.newPage();
  recordCommerce(page, 'owner', S.calls);
  await signInViaUi(page, S.owner);

  await page.goto('/trade/sell');
  await expectClearOfNavbar(page, page.getByTestId('team-nav-manage'), 'the "Manage people" entry');
  await page.getByTestId('team-nav-manage').click();
  await expect(page).toHaveURL(new RegExp(`/trade/sell/team/businesses/${S.owner.business.id}$`));
  await expectClearOfNavbar(page, page.getByRole('heading', { level: 1, name: 'Manage people' }), 'the page heading');
  await expect(page.getByTestId('business-team-role')).toContainText(`${S.owner.business.name} · your role: Owner`);
  // Members: the Owner (marked "you") and nobody else yet.
  await expect(page.getByTestId('member-row')).toHaveCount(1);
  await expect(page.getByTestId('member-row')).toContainText('(you)');
  await expect(page.getByTestId('members-empty')).toBeVisible();
  await expectNoSidewaysScroll(page, 'Members');

  // Permissions: the backend's policy label, and the grid marked as awaiting the Project Owner.
  await page.getByRole('tab', { name: 'Permissions' }).click();
  await expect(page.getByTestId('catalogue-policy')).toContainText('safe-minimum');
  await expect(page.getByTestId('catalogue-awaiting')).toContainText('awaiting the Project Owner’s decision');
  expect(await page.getByTestId('catalogue-permission').count()).toBeGreaterThan(20);
  await expectNoSidewaysScroll(page, 'Permissions');

  // Invite the Staff member — duty profiles are the backend's.
  await page.getByRole('tab', { name: 'Invitations' }).click();
  await expect(page.getByTestId('invitations-empty')).toBeVisible();
  const invite = async (uuid, role) => {
    await page.locator('#invite-user').fill(uuid);
    if (role === 'manager') {
      await page.getByRole('radio', { name: /Manager/ }).check();
      await expect(page.getByTestId('invite-manager-provisional')).toContainText('awaiting the Project Owner’s decision');
    } else {
      await page.getByRole('radio', { name: /Staff/ }).check();
      await expect(page.locator('#invite-profile')).toBeEnabled();
      await page.locator('#invite-profile').selectOption({ index: 1 });
    }
    const [res] = await Promise.all([
      page.waitForResponse((r) => r.url().endsWith(`/businesses/${S.owner.business.id}/invitations`) && r.request().method() === 'POST'),
      page.getByTestId('invite-submit').click(),
    ]);
    return res;
  };
  expect((await invite(S.staff.uuid, 'staff')).status()).toBe(201);
  await expect(page.getByTestId('invitation-row')).toHaveCount(1);
  await expect(page.getByTestId('invitation-row')).toContainText(S.staff.uuid);

  // The same person again: 409 invitation-pending — said in plain words, nothing shown as sent.
  const again = await invite(S.staff.uuid, 'staff');
  expect(await answer(again)).toEqual([409, 'invitation-pending']);
  await expect(page.getByTestId('invite-form').getByTestId('team-refusal')).toHaveAttribute('data-code', 'invitation-pending');
  await expect(page.getByTestId('invite-form').getByTestId('team-refusal')).toContainText('Not invited.');
  await expect(page.getByTestId('invitation-row')).toHaveCount(1);

  // The Owner cannot invite themselves: 422 invitee-is-owner.
  expect(await answer(await invite(S.owner.uuid, 'staff'))).toEqual([422, 'invitee-is-owner']);
  await expect(page.getByTestId('invite-form').getByTestId('team-refusal')).toHaveAttribute('data-code', 'invitee-is-owner');

  // The Manager (the Owner appoints the Manager — the settled part of OD-30).
  expect((await invite(S.manager.uuid, 'manager')).status()).toBe(201);
  await expect(page.getByTestId('invitation-row')).toHaveCount(2);
  await expectNoSidewaysScroll(page, 'Invitations (form and rows)');

  const api = await commerceApi(S.owner);
  const listed = await (await api.get(`businesses/${S.owner.business.id}/invitations`, { params: { state: 'pending' } })).json();
  S.staffInvitation = listed.invitations.find((i) => i.invitee_user_uuid === S.staff.uuid).invitation_id;
  S.managerInvitation = listed.invitations.find((i) => i.invitee_user_uuid === S.manager.uuid).invitation_id;
  // The Owner is not the invited person: accepting is refused with the uniform 404.
  expect(await answer(await api.post(`me/invitations/${S.staffInvitation}/accept`))).toEqual([404, 'not-found']);
  await api.dispose();
});

test('only the invited person accepts; then the backend says Staff and the screens show exactly that', async ({ browser }) => {
  // Another signed-in account: sees no invitation, and cannot accept or decline this one.
  const stranger = await commerceApi(S.stranger);
  expect((await (await stranger.get('me/invitations')).json()).invitations).toEqual([]);
  expect(await answer(await stranger.post(`me/invitations/${S.staffInvitation}/accept`))).toEqual([404, 'not-found']);
  expect(await answer(await stranger.post(`me/invitations/${S.staffInvitation}/decline`))).toEqual([404, 'not-found']);
  await stranger.dispose();

  S.staffContext = await browser.newContext();
  const page = S.staffPage = await S.staffContext.newPage();
  recordCommerce(page, 'staff', S.calls);
  await signInViaUi(page, S.staff);

  // Before accepting: no role — the shop's page is the backend's uniform refusal.
  await page.goto(teamUrl('shops', S.owner.business.shopId));
  await expect(page.getByTestId('team-refusal')).toHaveAttribute('data-code', 'not-found');

  await page.goto('/trade/sell/team');
  await expect(page.getByTestId('my-user-id')).toHaveText(S.staff.uuid);
  await expect(page.getByTestId('my-roles-empty')).toBeVisible();
  const card = page.getByTestId('my-invitation');
  await expect(card).toHaveCount(1);
  await expect(card).toContainText(S.owner.business.name);
  await expect(card).toContainText('Staff');
  const [accepted] = await Promise.all([
    page.waitForResponse((r) => r.url().endsWith(`/me/invitations/${S.staffInvitation}/accept`)),
    page.getByTestId('my-invitation-accept').click(),
  ]);
  expect(accepted.status()).toBe(201);
  const role = page.getByTestId('my-role');
  await expect(role).toHaveCount(1);
  await expect(role).toHaveAttribute('data-role', 'staff');
  await expect(role).toContainText(S.owner.business.name);
  await expect(page.getByTestId('my-role-manage')).toHaveCount(0);           // not an Owner: no management entry
  await expect(page.getByTestId('my-invitations-empty')).toBeVisible();
  await expectNoSidewaysScroll(page, 'My roles');

  // The backend's introspection for this person, now.
  const api = await commerceApi(S.staff);
  const mine = await (await api.get('me/memberships')).json();
  expect(mine.authorities.map((a) => [a.business_id, a.role, a.shop_id])).toEqual([[S.owner.business.id, 'staff', null]]);
  const shopMine = await (await api.get(`shops/${S.owner.business.shopId}/permissions/mine`)).json();
  expect([shopMine.role, shopMine.business_id, shopMine.shop_id]).toEqual(['staff', S.owner.business.id, S.owner.business.shopId]);
  expect(shopMine.permissions['staff.approval.decide']).toBe('denied');
  expect(shopMine.permissions['staff.member.read']).toBe('denied');
  expect(shopMine.permissions['staff.membership.read_own']).toBe('allowed');
  // Accepting twice: 409 invitation-not-pending.
  expect(await answer(await api.post(`me/invitations/${S.staffInvitation}/accept`))).toEqual([409, 'invitation-not-pending']);

  // The shop page (from "My roles"): the role and outcomes as the backend returned them; no request waits.
  await page.getByTestId('my-role-shop-link').click();
  await expect(page).toHaveURL(new RegExp(`/trade/sell/team/shops/${S.owner.business.shopId}$`));
  await expect(page.getByTestId('my-permissions-role')).toContainText('Your role: Staff');
  await expect(page.getByTestId('my-permissions-role')).toContainText('safe-minimum');
  await expect(page.getByTestId('approvals-empty')).toBeVisible();
  const shown = await page.getByTestId('my-permission').evaluateAll((rows) => Object.fromEntries(
    rows.map((r) => [r.querySelector('code')?.textContent ?? r.querySelector('th').textContent.trim(), r.getAttribute('data-outcome')])));
  expect(shown).toEqual(shopMine.permissions);
  await expectNoSidewaysScroll(page, 'Shop permissions and approvals');

  // The Owner's management page, by typing its address: the backend says Staff → every management section
  // says so and none is requested. Forging a role in localStorage and in the URL changes nothing.
  const before = governanceCalls(S.calls, 'staff').length;
  for (const forge of [false, true]) {
    if (forge) {
      await page.evaluate(() => {
        const user = JSON.parse(window.localStorage.getItem('weespas_user') || '{}');
        window.localStorage.setItem('weespas_user', JSON.stringify({ ...user, role: 'admin', business_role: 'owner' }));
        window.localStorage.setItem('role', 'owner');
      });
    }
    await page.goto(`${teamUrl('businesses', S.owner.business.id)}${forge ? '?role=owner&as=owner' : ''}`);
    await expect(page.getByTestId('business-team-role')).toContainText('your role: Staff');
    await expect(page.getByTestId('team-not-allowed')).toHaveAttribute('data-permission', 'staff.member.read');
    await expect(page.getByTestId('members-table')).toHaveCount(0);
    await page.getByRole('tab', { name: 'Invitations' }).click();
    await expect(page.getByTestId('team-not-allowed')).toHaveCount(2);
    await expect(page.getByTestId('invite-form')).toHaveCount(0);
    await page.getByRole('tab', { name: 'Activity log' }).click();
    await expect(page.getByTestId('team-not-allowed')).toHaveAttribute('data-permission', 'staff.audit.read');
  }
  const asked = governanceCalls(S.calls, 'staff').slice(before).map((c) => c.path);
  expect(asked.filter((p) => /\/(members|invitations|permission-decisions)\b/.test(p) && p.includes('/businesses/'))).toEqual([]);

  // And the backend itself refuses those operations to a Staff member (403 permission-denied).
  const b = `businesses/${S.owner.business.id}`;
  const unknown = crypto.randomUUID();
  expect(await answer(await api.get(`${b}/members`))).toEqual([403, 'permission-denied']);
  expect(await answer(await api.get(`${b}/invitations`))).toEqual([403, 'permission-denied']);
  expect(await answer(await api.get(`${b}/permission-decisions`))).toEqual([403, 'permission-denied']);
  expect(await answer(await api.post(`${b}/invitations`, { data: { invitee_user_uuid: S.stranger.uuid, role: 'staff', duty_profile: shopMine.duty_profile } })))
    .toEqual([403, 'permission-denied']);
  expect(await answer(await api.post(`${b}/invitations/${S.managerInvitation}/revoke`, { data: {} }))).toEqual([403, 'permission-denied']);
  expect(await answer(await api.post(`${b}/members/${shopMine.membership_id}/revoke`, { data: {} }))).toEqual([403, 'permission-denied']);
  // Approvals: a Staff member reads their own requests (none), never decides.
  const s = `shops/${S.owner.business.shopId}`;
  expect((await (await api.get(`${s}/approvals`)).json()).approvals).toEqual([]);
  expect(await answer(await api.get(`${s}/approvals/${unknown}`))).toEqual([404, 'not-found']);
  expect(await answer(await api.post(`${s}/approvals/${unknown}/decide`, { data: { decision: 'approve' } }))).toEqual([403, 'permission-denied']);
  expect(await answer(await api.post(`${s}/approvals/${unknown}/cancel`))).toEqual([404, 'not-found']);
  await api.dispose();
});

// Reconciled 2026-12-15 with OD-30 (decided by the Project Owner on 2026-12-08): until then this scenario asserted
// that a Manager is refused every Staff-management operation. Since the decision a Manager manages the STAFF of its
// scope (commerce/core/permissions.py STAFF_MANAGEMENT) and is still refused the Owner's: appointing or removing a
// Manager, the activity log. The Manager's own Staff administration — invite, deactivate, reactivate, remove, and
// the refusals outside its scope — is team-od30.e2e.cjs.
test('a Manager is refused the Owner’s operations (OD-30: Staff administration only) — the screen offers exactly that', async ({ browser }) => {
  const api = await commerceApi(S.manager);
  const accepted = await api.post(`me/invitations/${S.managerInvitation}/accept`);
  expect(accepted.status(), await accepted.text()).toBe(201);
  const membership = await accepted.json();
  expect([membership.role, membership.state, membership.user_uuid]).toEqual(['manager', 'active', S.manager.uuid]);

  const b = `businesses/${S.owner.business.id}`;
  const s = `shops/${S.owner.business.shopId}`;
  const mine = await (await api.get(`${b}/permissions/mine`)).json();
  expect(mine.role).toBe('manager');
  for (const p of ['staff.invitation.create', 'staff.member.read', 'staff.member.remove', 'staff.member.deactivate']) {
    expect(mine.permissions[p], p).toBe('allowed');
  }
  for (const p of ['staff.manager.appoint', 'staff.manager.remove', 'staff.audit.read']) {
    expect(mine.permissions[p], p).toBe('denied');
  }
  expect(mine.permissions['staff.approval.decide']).toBe('allowed');
  // The Owner's operations stay refused: a Manager appointment, the activity log, its own membership (404).
  expect(await answer(await api.post(`${b}/invitations`, { data: { invitee_user_uuid: S.stranger.uuid, role: 'manager' } })))
    .toEqual([403, 'permission-denied']);
  expect(await answer(await api.get(`${b}/permission-decisions`))).toEqual([403, 'permission-denied']);
  expect(await answer(await api.post(`${b}/members/${membership.membership_id}/revoke`, { data: {} }))).toEqual([404, 'not-found']);
  // The members it may read are the Staff of its scope — the Staff member, never the Owner or itself.
  const listed = await (await api.get(`${b}/members`)).json();
  expect(listed.members.map((m) => [m.user_uuid, m.role])).toEqual([[S.staff.uuid, 'staff']]);
  // Deciding is a Manager's permission — but there is no request to decide: the unknown id is the uniform 404.
  const unknown = crypto.randomUUID();
  expect((await (await api.get(`${s}/approvals`)).json()).approvals).toEqual([]);
  expect(await answer(await api.post(`${s}/approvals/${unknown}/decide`, { data: { decision: 'reject' } }))).toEqual([404, 'not-found']);
  await api.dispose();

  // The Owner cannot appoint a second Manager for the same scope while one is in force: 409 manager-exists.
  const owner = await commerceApi(S.owner);
  expect(await answer(await owner.post(`${b}/invitations`, { data: { invitee_user_uuid: S.stranger.uuid, role: 'manager' } })))
    .toEqual([409, 'manager-exists']);
  await owner.dispose();

  const context = await browser.newContext();
  const page = await context.newPage();
  const log = [];
  recordCommerce(page, 'manager', log);
  await signInViaUi(page, S.manager);
  await page.goto(teamUrl('businesses', S.owner.business.id));
  await expect(page.getByTestId('business-team-role')).toContainText('your role: Manager');
  await expect(page.getByTestId('member-row')).toHaveCount(1);
  await page.getByRole('tab', { name: 'Invitations' }).click();
  await expect(page.getByTestId('invite-form')).toBeVisible();
  await expect(page.getByTestId('invite-staff-only')).toBeVisible();          // never a Manager
  await expect(page.getByRole('radio', { name: /Manager/ })).toHaveCount(0);
  await page.getByRole('tab', { name: 'Activity log' }).click();
  await expect(page.getByTestId('team-not-allowed')).toHaveAttribute('data-permission', 'staff.audit.read');
  expect(log.filter((c) => /\/businesses\/[^/]+\/permission-decisions/.test(c.path))).toEqual([]);
  // The shop page: deciding is offered by the backend's introspection; nothing waits.
  await page.goto(teamUrl('shops', S.owner.business.shopId));
  await expect(page.getByTestId('my-permissions-role')).toContainText('Your role: Manager');
  await expect(page.getByTestId('approvals-empty')).toBeVisible();
  S.calls.push(...log);
  await context.close();
});

test('another business’s Owner: the uniform 404 for every team route — in the browser and at the API', async ({ browser }) => {
  const context = await browser.newContext();
  const page = await context.newPage();
  const log = [];
  recordCommerce(page, 'rival', log);
  await signInViaUi(page, S.rival);

  // Their own business works (they ARE an Owner) …
  await page.goto(teamUrl('businesses', S.rival.business.id));
  await expect(page.getByTestId('business-team-role')).toContainText('your role: Owner');

  // … and the other tenant's addresses are the backend's refusal: no tabs, no rows, no names, no ids.
  for (const url of [teamUrl('businesses', S.owner.business.id), teamUrl('shops', S.owner.business.shopId)]) {
    await page.goto(url);
    const refusal = page.getByTestId('team-refusal');
    await expect(refusal).toHaveAttribute('data-code', 'not-found');
    await expect(refusal).toContainText('This page cannot be shown.');
    await expect(page.getByRole('tablist')).toHaveCount(0);
    for (const id of ['members-table', 'invite-form', 'invitations-table', 'log-table', 'approvals-table', 'my-permissions-table']) {
      await expect(page.getByTestId(id), id).toHaveCount(0);
    }
    const text = await page.locator('body').innerText();
    for (const secret of [S.owner.business.name, S.owner.uuid, S.staff.uuid, S.manager.uuid]) expect(text).not.toContain(secret);
  }
  // The pages asked only for the introspection of that tenant, and were refused.
  const foreign = log.filter((c) => c.path.includes(S.owner.business.id) || c.path.includes(`/shops/${S.owner.business.shopId}/`));
  expect(foreign.length).toBeGreaterThan(0);
  expect(foreign.every((c) => c.status === 404 && c.path.endsWith('/permissions/mine'))).toBe(true);
  S.calls.push(...log);
  await context.close();

  const api = await commerceApi(S.rival);
  const b = `businesses/${S.owner.business.id}`;
  const s = `shops/${S.owner.business.shopId}`;
  const unknown = crypto.randomUUID();
  const refused = [
    ['GET', `${b}/permissions/mine`], ['GET', `${s}/permissions/mine`],
    ['GET', `${b}/members`], ['GET', `${b}/members?include_ended=true`],
    ['GET', `${b}/invitations`], ['GET', `${b}/permission-decisions`],
    ['POST', `${b}/invitations`, { invitee_user_uuid: S.stranger.uuid, role: 'manager' }],
    ['POST', `${b}/invitations/${S.staffInvitation}/revoke`, {}],
    ['POST', `${b}/members/${unknown}/revoke`, {}],
    ['GET', `${s}/approvals`], ['GET', `${s}/approvals/${unknown}`],
    ['POST', `${s}/approvals/${unknown}/decide`, { decision: 'approve' }],
    ['POST', `${s}/approvals/${unknown}/cancel`],
  ];
  for (const [method, route, data] of refused) {
    const res = method === 'GET' ? await api.get(route) : await api.post(route, data === undefined ? {} : { data });
    expect(await answer(res), `${method} ${route}`).toEqual([404, 'not-found']);
  }
  // A tenant named in the BODY is not trusted either: another business's shop as the scope of an invitation.
  expect(await answer(await api.post(`businesses/${S.rival.business.id}/invitations`,
    { data: { invitee_user_uuid: S.stranger.uuid, role: 'manager', shop_id: S.owner.business.shopId } })))
    .toEqual([422, 'shop-not-in-business']);
  // Their own memberships list only their own business.
  expect((await (await api.get('me/memberships')).json()).authorities.map((a) => a.business_id)).toEqual([S.rival.business.id]);
  await api.dispose();
});

test('the Owner removes the Staff member: refused on the next request while the Weespas session stays valid', async () => {
  const owner = S.ownerPage;
  const staff = S.staffPage;

  // The Staff member has the shop page open (drawn from the backend's earlier answer).
  await staff.goto(teamUrl('shops', S.owner.business.shopId));
  await expect(staff.getByTestId('my-permissions-role')).toContainText('Your role: Staff');
  await expect(staff.getByTestId('approvals-empty')).toBeVisible();

  // The Owner: Members → Remove (reason, confirmation).
  await owner.goto(teamUrl('businesses', S.owner.business.id));
  await expect(owner.getByTestId('member-row')).toHaveCount(3);
  await expectNoSidewaysScroll(owner, 'Members (with rows and their Remove controls)');
  const row = owner.getByTestId('member-row').filter({ hasText: S.staff.uuid });
  await expect(row).toHaveAttribute('data-role', 'staff');
  await row.getByTestId('member-remove').click();
  await owner.locator('#member-remove-reason').fill('e2e: shift ended');
  // The dialog and its confirmation lie inside the screen.
  const confirm = await owner.getByTestId('member-remove-confirm').boundingBox();
  expect(confirm.x + confirm.width).toBeLessThanOrEqual(owner.viewportSize().width);
  const [revoked] = await Promise.all([
    owner.waitForResponse((r) => /\/members\/[^/]+\/revoke$/.test(r.url())),
    owner.getByTestId('member-remove-confirm').click(),
  ]);
  expect(revoked.status()).toBe(200);
  expect((await revoked.json()).state).toBe('revoked');
  await expect(owner.getByTestId('member-row')).toHaveCount(2);
  await owner.getByTestId('members-include-ended').check();
  const ended = owner.getByTestId('member-row').filter({ hasText: S.staff.uuid });
  await expect(ended).toContainText('Removed');
  await expect(ended).toContainText('e2e: shift ended');
  await expect(ended.getByTestId('member-remove')).toHaveCount(0);

  // The removed person's open page: the next request (a filter change) is refused, the page asks the backend
  // who they are now, and becomes the refusal — no role, no permissions, no requests.
  await staff.getByTestId('approvals-state').selectOption('approved');
  const refusal = staff.getByTestId('team-refusal');
  await expect(staff.getByTestId('my-permissions-role')).toHaveCount(0);
  await expect(refusal).toHaveCount(1);
  await expect(refusal).toHaveAttribute('data-code', 'not-found');
  await expect(staff.getByTestId('my-permissions-table')).toHaveCount(0);
  await expect(staff.getByTestId('approvals-table')).toHaveCount(0);
  // "My roles" now lists none.
  await staff.goto('/trade/sell/team');
  await expect(staff.getByTestId('my-roles-empty')).toBeVisible();

  // Same person, same tokens: Weespas still honours the session; Commerce still honours the token for the
  // person's own records — and refuses the shop and the business.
  const weespas = await apiContext(await storedToken(staff));
  expect((await weespas.get('auth/me')).status()).toBe(200);
  await weespas.dispose();
  const api = await commerceApi(S.staff);          // the token minted BEFORE the removal
  const me = await api.get('me/memberships');
  expect(me.status()).toBe(200);
  expect((await me.json()).authorities).toEqual([]);
  expect(await answer(await api.get(`shops/${S.owner.business.shopId}/permissions/mine`))).toEqual([404, 'not-found']);
  expect(await answer(await api.get(`businesses/${S.owner.business.id}/permissions/mine`))).toEqual([404, 'not-found']);
  expect(await answer(await api.get(`shops/${S.owner.business.shopId}/approvals`))).toEqual([404, 'not-found']);
  await api.dispose();

  // Removing again: 409 membership-not-active (the Owner's API), and the history is kept.
  const ownerApi = await commerceApi(S.owner);
  const members = await (await ownerApi.get(`businesses/${S.owner.business.id}/members`, { params: { include_ended: true } })).json();
  const gone = members.members.find((m) => m.user_uuid === S.staff.uuid);
  expect([gone.state, gone.revocation_reason, gone.revoked_by]).toEqual(['revoked', 'e2e: shift ended', S.owner.uuid]);
  expect(await answer(await ownerApi.post(`businesses/${S.owner.business.id}/members/${gone.membership_id}/revoke`, { data: {} })))
    .toEqual([409, 'membership-not-active']);
  await ownerApi.dispose();
});

test('the Owner: the activity log names who did and who was refused what; approvals have nothing to decide', async () => {
  const page = S.ownerPage;
  await page.goto(teamUrl('businesses', S.owner.business.id));
  await page.getByRole('tab', { name: 'Activity log' }).click();
  await expect(page.getByTestId('log-table')).toBeVisible();
  await expectNoSidewaysScroll(page, 'Activity log');
  const rows = page.getByTestId('log-row');
  // Performed by the Owner: the removal. Refused: the Staff member's and the Manager's attempts.
  await expect(rows.filter({ hasText: /staff\.(member|staff)\.remove/ }).filter({ hasText: 'Done' }).first()).toContainText('(you)');
  await expect(rows.filter({ hasText: 'Refused' }).filter({ hasText: S.staff.uuid }).first()).toBeVisible();
  await expect(rows.filter({ hasText: 'Refused' }).filter({ hasText: S.manager.uuid }).first()).toBeVisible();

  // Invitations, any state: the accepted ones are history, none can be withdrawn; withdrawing an answered
  // invitation is the backend's 409.
  await page.getByRole('tab', { name: 'Invitations' }).click();
  await page.getByTestId('invitations-state').selectOption('');
  await expect(page.getByTestId('invitation-row')).toHaveCount(2);
  await expect(page.getByTestId('invitation-withdraw')).toHaveCount(0);
  const api = await commerceApi(S.owner);
  expect(await answer(await api.post(`businesses/${S.owner.business.id}/invitations/${S.staffInvitation}/revoke`, { data: { reason: 'late' } })))
    .toEqual([409, 'invitation-not-pending']);

  // Approvals: under the policy in force no production route is approval-required, so no request exists in
  // any state; an unknown request cannot be read, decided or cancelled.
  const s = `shops/${S.owner.business.shopId}`;
  const unknown = crypto.randomUUID();
  for (const state of [undefined, 'pending', 'approved', 'rejected', 'cancelled', 'voided', 'expired', 'used']) {
    const res = await api.get(`${s}/approvals`, { params: state ? { state } : {} });
    expect(res.status(), String(state)).toBe(200);
    expect((await res.json()).approvals, String(state)).toEqual([]);
  }
  expect(await answer(await api.get(`${s}/approvals/${unknown}`))).toEqual([404, 'not-found']);
  expect(await answer(await api.post(`${s}/approvals/${unknown}/decide`, { data: { decision: 'approve' } }))).toEqual([404, 'not-found']);
  expect(await answer(await api.post(`${s}/approvals/${unknown}/cancel`))).toEqual([404, 'not-found']);
  expect((await api.post(`${s}/approvals/${unknown}/decide`, { data: { decision: 'maybe' } })).status()).toBe(422);
  await api.dispose();

  await page.goto(teamUrl('shops', S.owner.business.shopId));
  await expect(page.getByTestId('shop-team-name')).toContainText(S.owner.business.shopName);
  await expect(page.getByTestId('my-permissions-role')).toContainText('Your role: Owner');
  await expect(page.getByTestId('approvals-empty')).toContainText('No request is waiting for a decision.');

  // Every governance request the Owner's pages made was answered 2xx except the two refusals asserted above.
  const refusedInBrowser = governanceCalls(S.calls, 'owner').filter((c) => c.status >= 400).map((c) => `${c.method} ${c.status}`);
  expect(refusedInBrowser.sort()).toEqual(['POST 409', 'POST 422']);
});
