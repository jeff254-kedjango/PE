// OD-30 (decided by the Project Owner on 2026-12-08) — who manages whom, from signed-in browsers against the REAL
// services (run-auth-e2e.sh with E2E_DOWNSTREAM=1: the built seller console, the real Weespas API as the session
// authority, the real Commerce API as `commerce_app` on its provisioned role model, disposable PostgreSQL). Nothing
// is mocked and no identity is invented: every person signs up through Weespas and every Commerce token is the one
// Weespas mints for that person's session (shop-ops-helpers.cjs). Every answer asserted is the backend's own.
//
// Contract: commerce/core/permissions.py (OD-30), commerce/services/memberships.py, commerce/tests/
// test_staff_management.py. What this spec shows, in the screens AND at the API:
//   * the Owner appoints a Manager of shop A through the form; only that person accepts;
//   * the Manager gets "Manage staff" (never "Manage people"); the invite form offers Staff only and its own shop
//     only; it invites a Staff member who accepts — attributed to the Manager; a second invitation of the same
//     person is the backend's 409, shown in place;
//   * the Manager sees only the Staff of its scope, deactivates / reactivates / removes its Staff in the browser,
//     and is refused the activity log;
//   * out of scope is refused: another shop of the business, the whole business, a Manager appointment, another
//     Manager, the Owner's own Staff of shop B, another business (uniform 404) — nothing changes;
//   * a Staff member with a duty profile holds no operation (every bundle is empty in production) and grants nothing;
//   * the Owner removes the Manager in the browser: the Manager is refused on the next request, its screen becomes
//     the refusal, and its unanswered invitation is withdrawn.
const crypto = require('crypto');
const { test, expect } = require('@playwright/test');
const {
  DOWNSTREAM, newPoint, commerceApi, makePerson, answer, ok, createBusiness, signInViaUi, recordCommerce,
  expectNoSidewaysScroll, clickAndWait, writeEvidence,
} = require('./shop-ops-helpers.cjs');

test.skip(!DOWNSTREAM, 'needs commerce: run with E2E_DOWNSTREAM=1 (see run-auth-e2e.sh)');
test.describe.configure({ mode: 'serial' });

const S = { calls: [] };   // shared state of the serial scenario
const teamUrl = (id) => `/trade/sell/team/businesses/${encodeURIComponent(id)}`;
const MEMBERS = /\/api\/v1\/businesses\/[^/]+\/members\/[^/]+\/(revoke|deactivate|reactivate)$/;

/** The membership of `person` in the Owner's business, as the Owner's API lists it. */
async function membershipOf(person, { includeEnded = false } = {}) {
  const api = await commerceApi(S.owner);
  const list = await ok(await api.get(`businesses/${S.business.id}/members`, { params: includeEnded ? { include_ended: true } : {} }));
  await api.dispose();
  return list.members.find((m) => m.user_uuid === person.uuid);
}

test.beforeAll(async () => {
  for (const tag of ['owner', 'manager', 'staffA', 'staffB', 'pending', 'outsider', 'rival']) {
    S[tag] = await makePerson(`od30-${tag}`);
  }
  S.business = await createBusiness(S.owner, 'Team', 2, newPoint());
  [S.shopA, S.shopB] = S.business.shops;
  S.rival.business = await createBusiness(S.rival, 'Rival', 1, newPoint());
  // The Owner's own Staff member of shop B (outside the coming Manager's scope) — through the real routes.
  const owner = await commerceApi(S.owner);
  const inv = await ok(await owner.post(`businesses/${S.business.id}/invitations`, {
    data: { invitee_user_uuid: S.staffB.uuid, role: 'staff', duty_profile: 'stock_assistant', shop_id: S.shopB.id } }), 201);
  await owner.dispose();
  const staffB = await commerceApi(S.staffB);
  S.staffBMembership = (await ok(await staffB.post(`me/invitations/${inv.invitation_id}/accept`), 201)).membership_id;
  await staffB.dispose();
});

test.afterAll(async () => {
  for (const key of ['ownerContext', 'managerContext']) await S[key]?.close();
  writeEvidence('team-od30-browser-calls.json', S.calls);
});

test('the Owner appoints the Manager of shop A through the form; only that person accepts', async ({ browser }) => {
  S.ownerContext = await browser.newContext();
  const page = S.ownerPage = await S.ownerContext.newPage();
  recordCommerce(page, 'owner', S.calls);
  await signInViaUi(page, S.owner);
  await page.goto(teamUrl(S.business.id));
  await expect(page.getByTestId('business-team-role')).toContainText('your role: Owner');
  await page.getByRole('tab', { name: 'Invitations' }).click();
  await page.locator('#invite-user').fill(S.manager.uuid);
  await page.getByRole('radio', { name: /Manager/ }).check();
  await page.locator('#invite-scope').selectOption({ label: `Shop: ${S.shopA.name}` });
  const res = await clickAndWait(page, page.getByTestId('invite-submit'), 'POST', /\/businesses\/[^/]+\/invitations$/);
  expect(res.status(), await res.text()).toBe(201);
  const invitation = await res.json();
  expect([invitation.role, invitation.shop_id, invitation.invited_by, invitation.state])
    .toEqual(['manager', S.shopA.id, S.owner.uuid, 'pending']);
  await expect(page.getByTestId('invitation-row').filter({ hasText: S.manager.uuid })).toHaveCount(1);

  // Another person cannot accept it (uniform 404); the invited Manager accepts in the browser.
  const outsider = await commerceApi(S.outsider);
  expect(await answer(await outsider.post(`me/invitations/${invitation.invitation_id}/accept`))).toEqual([404, 'not-found']);
  await outsider.dispose();

  S.managerContext = await browser.newContext();
  const manager = S.managerPage = await S.managerContext.newPage();
  recordCommerce(manager, 'manager', S.calls);
  await signInViaUi(manager, S.manager);
  await manager.goto('/trade/sell/team');
  const card = manager.getByTestId('my-invitation');
  await expect(card).toHaveCount(1);
  await expect(card).toContainText('Manager');
  const accepted = await clickAndWait(manager, manager.getByTestId('my-invitation-accept'), 'POST', /\/me\/invitations\/[^/]+\/accept$/);
  expect(accepted.status()).toBe(201);
  const membership = await accepted.json();
  expect([membership.role, membership.shop_id, membership.granted_by, membership.state])
    .toEqual(['manager', S.shopA.id, S.owner.uuid, 'active']);
  S.managerMembership = membership.membership_id;
  await expect(manager.getByTestId('my-role')).toHaveAttribute('data-role', 'manager');
});

test('the Manager: "Manage staff" → invites a Staff member into its own shop; Staff only, its shop only; a repeat is the backend’s 409', async () => {
  const page = S.managerPage;
  // The backend's introspection: OD-30 — Staff administration within scope; never a Manager, never the log.
  const api = await commerceApi(S.manager);
  const mine = await ok(await api.get(`businesses/${S.business.id}/permissions/mine`));
  expect(mine.role).toBe('manager');
  for (const p of ['staff.member.read', 'staff.invitation.read', 'staff.invitation.create', 'staff.invitation.revoke',
    'staff.member.remove', 'staff.member.deactivate', 'staff.staff.assign', 'staff.staff.remove']) {
    expect(mine.permissions[p], p).toBe('allowed');
  }
  for (const p of ['staff.manager.appoint', 'staff.manager.remove', 'staff.audit.read']) {
    expect(mine.permissions[p], p).toBe('denied');
  }
  // staff.permission.change is PLANNED (OD-29 open question): not offered at all — absent from the introspection.
  expect(mine.permissions['staff.permission.change']).toBeUndefined();

  await page.goto('/trade/sell');
  await expect(page.getByTestId('team-nav-manage-staff')).toBeVisible();
  await expect(page.getByTestId('team-nav-manage')).toHaveCount(0);
  await page.getByTestId('team-nav-manage-staff').click();
  await expect(page).toHaveURL(new RegExp(`/trade/sell/team/businesses/${S.business.id}$`));
  await expect(page.getByTestId('business-team-role')).toContainText('your role: Manager');

  await page.getByRole('tab', { name: 'Invitations' }).click();
  await expect(page.getByTestId('invite-staff-only')).toBeVisible();
  await expect(page.getByRole('radio', { name: /Manager/ })).toHaveCount(0);
  // The scope offered is the Manager's shop and nothing else (no "Whole business", no shop B).
  const scopes = await page.locator('#invite-scope option').allTextContents();
  expect(scopes).toEqual([`Shop: ${S.shopA.name}`]);
  await expectNoSidewaysScroll(page, 'the Manager’s invitation form');

  const invite = async (uuid) => {
    await page.locator('#invite-user').fill(uuid);
    await page.locator('#invite-profile').selectOption('fulfilment_assistant');
    return clickAndWait(page, page.getByTestId('invite-submit'), 'POST', /\/businesses\/[^/]+\/invitations$/);
  };
  const sent = await invite(S.staffA.uuid);
  expect(sent.status(), await sent.text()).toBe(201);
  const inv = await sent.json();
  expect([inv.role, inv.duty_profile, inv.shop_id, inv.invited_by]).toEqual(['staff', 'fulfilment_assistant', S.shopA.id, S.manager.uuid]);
  await expect(page.getByTestId('invitation-row').filter({ hasText: S.staffA.uuid })).toHaveCount(1);

  // A second, unanswered invitation (withdrawn later, when the Owner removes this Manager).
  const pending = await invite(S.pending.uuid);
  expect(pending.status()).toBe(201);
  S.pendingInvitation = (await pending.json()).invitation_id;

  // The same person again: the backend's 409 invitation-pending, said in place; nothing shown as sent.
  const again = await invite(S.staffA.uuid);
  expect(await answer(again)).toEqual([409, 'invitation-pending']);
  const refusal = page.getByTestId('invite-form').getByTestId('team-refusal');
  await expect(refusal).toHaveAttribute('data-code', 'invitation-pending');
  await expect(refusal).toContainText('Not invited.');
  await expect(page.getByTestId('invitation-row').filter({ hasText: S.staffA.uuid })).toHaveCount(1);

  const staff = await commerceApi(S.staffA);
  const member = await ok(await staff.post(`me/invitations/${inv.invitation_id}/accept`), 201);
  expect([member.role, member.duty_profile, member.shop_id, member.granted_by]).toEqual(['staff', 'fulfilment_assistant', S.shopA.id, S.manager.uuid]);
  S.staffAMembership = member.membership_id;
  await staff.dispose();
  await api.dispose();
});

test('the Manager sees only the Staff of its scope; deactivates, reactivates and removes its Staff in the browser; no activity log', async () => {
  const page = S.managerPage;
  await page.goto(teamUrl(S.business.id));
  const rows = page.getByTestId('member-row');
  // Its scope: the Staff member it appointed — not the Owner, not itself, not shop B's Staff.
  await expect(rows).toHaveCount(1);
  await expect(rows).toContainText(S.staffA.uuid);
  await expect(rows).toHaveAttribute('data-role', 'staff');
  const text = await page.getByTestId('members-table').innerText();
  for (const other of [S.owner.uuid, S.staffB.uuid]) expect(text).not.toContain(other);

  const staffA = await commerceApi(S.staffA);
  const deactivated = await clickAndWait(page, rows.getByTestId('member-deactivate'), 'POST', MEMBERS);
  expect(deactivated.status(), await deactivated.text()).toBe(200);
  expect([(await deactivated.json()).state, (await deactivated.json()).deactivated_by]).toEqual(['deactivated', S.manager.uuid]);
  await expect(rows.getByTestId('member-deactivated-note')).toContainText('refused until reactivated');
  expect(await answer(await staffA.get(`shops/${S.shopA.id}/permissions/mine`))).toEqual([404, 'not-found']);

  const reactivated = await clickAndWait(page, rows.getByTestId('member-reactivate'), 'POST', MEMBERS);
  expect(reactivated.status()).toBe(200);
  expect((await reactivated.json()).state).toBe('active');
  expect((await staffA.get(`shops/${S.shopA.id}/permissions/mine`)).status()).toBe(200);

  // A Staff member with a duty profile holds NO operation while every bundle is empty (the production safe
  // minimum) — and grants nothing.
  for (const route of [`shops/${S.shopA.id}/shop-orders`, `shops/${S.shopA.id}/inventory`, `shops/${S.shopA.id}/catalogue`]) {
    const [status, code] = await answer(await staffA.get(route));
    expect([status, code], route).toEqual([403, 'permission-denied']);
  }
  expect(await answer(await staffA.post(`businesses/${S.business.id}/invitations`, {
    data: { invitee_user_uuid: S.outsider.uuid, role: 'staff', duty_profile: 'cashier', shop_id: S.shopA.id } })))
    .toEqual([403, 'permission-denied']);

  // The activity log stays the Owner's.
  await page.getByRole('tab', { name: 'Activity log' }).click();
  await expect(page.getByTestId('team-not-allowed')).toHaveAttribute('data-permission', 'staff.audit.read');
  await expect(page.getByTestId('log-table')).toHaveCount(0);

  // Remove (reason, confirmation) — refused on the person's next request.
  await page.getByRole('tab', { name: 'Members' }).click();
  await rows.getByTestId('member-remove').click();
  await page.locator('#member-remove-reason').fill('e2e: OD-30 removal by the Manager');
  const removed = await clickAndWait(page, page.getByTestId('member-remove-confirm'), 'POST', MEMBERS);
  expect(removed.status()).toBe(200);
  expect([(await removed.json()).state, (await removed.json()).revoked_by]).toEqual(['revoked', S.manager.uuid]);
  await expect(page.getByTestId('member-row')).toHaveCount(0);
  await expect(page.getByTestId('members-empty')).toContainText('scope you manage');
  expect(await answer(await staffA.get(`shops/${S.shopA.id}/permissions/mine`))).toEqual([404, 'not-found']);
  await staffA.dispose();
});

test('out of scope is refused: another shop, the whole business, a Manager, the Owner’s Staff, another business — nothing changes', async () => {
  const api = await commerceApi(S.manager);
  const b = `businesses/${S.business.id}`;
  const staff = (extra) => ({ data: { invitee_user_uuid: S.outsider.uuid, role: 'staff', duty_profile: 'cashier', ...extra } });
  expect(await answer(await api.post(`${b}/invitations`, staff({ shop_id: S.shopB.id })))).toEqual([403, 'outside-scope']);
  expect(await answer(await api.post(`${b}/invitations`, staff({})))).toEqual([403, 'outside-scope']);
  expect(await answer(await api.post(`${b}/invitations`, staff({ shop_id: S.rival.business.shops[0].id })))).toEqual([403, 'outside-scope']);
  for (const scope of [S.shopA.id, undefined]) {
    expect(await answer(await api.post(`${b}/invitations`, { data: { invitee_user_uuid: S.outsider.uuid, role: 'manager', ...(scope ? { shop_id: scope } : {}) } })))
      .toEqual([403, 'permission-denied']);
  }
  // The Owner's Staff of shop B, and the Manager's own membership: the uniform 404 for every action.
  for (const target of [S.staffBMembership, S.managerMembership]) {
    for (const action of ['revoke', 'deactivate', 'reactivate']) {
      expect(await answer(await api.post(`${b}/members/${target}/${action}`, { data: {} })), `${target} ${action}`).toEqual([404, 'not-found']);
    }
  }
  // Another business: the uniform 404 of a stranger.
  const x = `businesses/${S.rival.business.id}`;
  expect(await answer(await api.get(`${x}/members`))).toEqual([404, 'not-found']);
  expect(await answer(await api.post(`${x}/invitations`, staff({ shop_id: S.rival.business.shops[0].id })))).toEqual([404, 'not-found']);
  expect(await answer(await api.get(`${b}/permission-decisions`))).toEqual([403, 'permission-denied']);
  await api.dispose();

  // Nothing changed: shop B's Staff member is active; the outsider has no invitation.
  expect((await membershipOf(S.staffB)).state).toBe('active');
  const outsider = await commerceApi(S.outsider);
  expect((await ok(await outsider.get('me/invitations'))).invitations).toEqual([]);
  await outsider.dispose();

  // In the browser: the Manager types the address of the rival business — the backend's refusal is the page.
  const page = S.managerPage;
  await page.goto(teamUrl(S.rival.business.id));
  await expect(page.getByTestId('team-refusal')).toHaveAttribute('data-code', 'not-found');
  await expect(page.getByRole('tablist')).toHaveCount(0);
  expect(await page.locator('body').innerText()).not.toContain(S.rival.business.name);
});

test('the Owner removes the Manager in the browser: refused on the next request; its unanswered invitation is withdrawn', async () => {
  const owner = S.ownerPage;
  await owner.goto(teamUrl(S.business.id));
  const row = owner.getByTestId('member-row').filter({ hasText: S.manager.uuid });
  await expect(row).toHaveAttribute('data-role', 'manager');
  await expect(row.getByTestId('member-deactivate')).toHaveCount(0);                 // a Manager is not deactivated
  await row.getByTestId('member-remove').click();
  await owner.locator('#member-remove-reason').fill('e2e: Manager replaced');
  const removed = await clickAndWait(owner, owner.getByTestId('member-remove-confirm'), 'POST', MEMBERS);
  expect(removed.status(), await removed.text()).toBe(200);
  expect([(await removed.json()).state, (await removed.json()).revoked_by]).toEqual(['revoked', S.owner.uuid]);
  await expect(owner.getByTestId('member-row').filter({ hasText: S.manager.uuid })).toHaveCount(0);

  // The removed Manager: the same Commerce token, refused everywhere on the next request.
  const api = await commerceApi(S.manager);
  const b = `businesses/${S.business.id}`;
  expect(await answer(await api.get(`${b}/members`))).toEqual([404, 'not-found']);
  expect(await answer(await api.post(`${b}/invitations`, { data: { invitee_user_uuid: S.outsider.uuid, role: 'staff', duty_profile: 'cashier', shop_id: S.shopA.id } })))
    .toEqual([404, 'not-found']);
  expect(await answer(await api.post(`${b}/members/${S.staffBMembership}/deactivate`, { data: {} }))).toEqual([404, 'not-found']);
  expect((await ok(await api.get('me/memberships'))).authorities).toEqual([]);
  await api.dispose();

  // Its open page: the next request turns it into the refusal; no "Manage staff" entry is left.
  const page = S.managerPage;
  await page.goto(teamUrl(S.business.id));
  await expect(page.getByTestId('team-refusal')).toHaveAttribute('data-code', 'not-found');
  await page.goto('/trade/sell');
  await expect(page.getByTestId('team-nav-manage-staff')).toHaveCount(0);

  // Its unanswered invitation was withdrawn by the Owner's act and cannot be accepted.
  const ownerApi = await commerceApi(S.owner);
  const all = await ok(await ownerApi.get(`${b}/invitations`));
  const withdrawn = all.invitations.find((i) => i.invitation_id === S.pendingInvitation);
  expect([withdrawn.state, withdrawn.revoked_by]).toEqual(['revoked', S.owner.uuid]);
  const pending = await commerceApi(S.pending);
  expect(await answer(await pending.post(`me/invitations/${S.pendingInvitation}/accept`))).toEqual([409, 'invitation-not-pending']);
  await pending.dispose();

  // The Owner's log names each act of the Manager and each refusal.
  const log = await ok(await ownerApi.get(`${b}/permission-decisions`, { params: { limit: 500 } }));
  const byManager = log.decisions.filter((d) => d.actor_user_uuid === S.manager.uuid);
  const performed = byManager.filter((d) => d.effect === 'performed').map((d) => d.permission);
  for (const p of ['staff.staff.assign', 'staff.staff.deactivate', 'staff.staff.reactivate', 'staff.staff.remove']) {
    expect(performed, p).toContain(p);
  }
  const reasons = new Set(byManager.filter((d) => d.effect === 'refused').map((d) => d.reason));
  expect([...reasons].sort()).toEqual(expect.arrayContaining(['outside-scope', 'permission-denied']));
  await ownerApi.dispose();

  // Every refusal the Owner's and the Manager's browsers met was one asserted above.
  const refused = S.calls.filter((c) => c.status >= 400 && c.method !== 'OPTIONS').map((c) => `${c.who} ${c.method} ${c.status}`);
  expect(refused.filter((r) => r.startsWith('owner'))).toEqual([]);
  expect(refused.filter((r) => r.startsWith('manager')).every((r) => /^manager (GET 404|POST 409)$/.test(r))).toBe(true);
});
