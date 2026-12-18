// Shop-side finance (Commerce M10 / WP-C10) in a real browser against the THROWAWAY stack of run-auth-e2e.sh
// (E2E_DOWNSTREAM=1): the real Weespas API as the session authority, the real Commerce API as `commerce_app` on its
// provisioned PostgreSQL role model, the production build of this frontend.
//
//   1  DEFAULT DENY (the production default — no Owner-approved financial authority): the Manager's order "Money"
//      panel and the shop's Money tab say that recording payments is disabled, offer no action, and the browser
//      sends no financial write; the API refuses the Manager's payment (403).
//   2  A TEST-ONLY SYNTHETIC financial authority is recorded in the throwaway Commerce database by
//      finance_test_authority.py (a synthetic Project-Owner key registered in that disposable database only;
//      PostgreSQL verifies the signature — the mechanism of commerce/tests/owner_decision_support.py). It is not
//      policy and not an Owner decision.
//   3  The Manager records a cash payment in the browser (one Idempotency-Key), sees the service's answer and the
//      receipt (NOT A TAX INVOICE; commission not assessed), then a refund as a new linked record.
//   4  The customer sees the receipt on their own order page.
//   5  The Owner reads the order's records, the shop's financial records and receipts — and is offered no write.
//   6  The Manager lends "record a cash payment" to a Staff member in the browser; the Staff member sees what it
//      holds; a use of it (through the API: under the safe-minimum permission grid Staff cannot open the shop's
//      orders, so the order view is not reachable for Staff in the browser) appears on both sides; the Manager
//      revokes it and the Staff member's screen says so.
//   afterAll: the synthetic authority is withdrawn (default deny again).
//
// Every person signs up through Weespas; every Commerce token is the one Weespas minted for that session. No money
// moves anywhere: cash is a record, the rail is not used.
const crypto = require('crypto');
const path = require('path');
const { execFileSync } = require('child_process');
const { test, expect } = require('@playwright/test');
const {
  DOWNSTREAM, newPoint, commerceApi, makePerson, answer, ok, createBusiness, signInViaUi, recordCommerce, writeEvidence,
} = require('./shop-ops-helpers.cjs');

test.skip(!DOWNSTREAM, 'needs commerce: run with E2E_DOWNSTREAM=1 (see run-auth-e2e.sh)');
test.describe.configure({ mode: 'serial' });

const S = { calls: [] };
const idem = () => ({ 'Idempotency-Key': crypto.randomUUID() });
const FIN_WRITE = /\/(payments\/(cash|rail)|refunds|reversals|corrections|adjustments|chargebacks|financial-delegations(\/[^/]+\/revoke)?)$/;
const finWrites = (who) => S.calls.filter((c) => c.who === who && c.method === 'POST' && FIN_WRITE.test(c.path.split('?')[0]));

/** Record / withdraw the TEST-ONLY synthetic authority in the throwaway Commerce database. */
function testAuthority(action) {
  const python = process.env.COMMERCE_PYTHON;
  const port = process.env.E2E_PG_PORT;
  if (!python || !port) throw new Error('COMMERCE_PYTHON and E2E_PG_PORT must be exported to this run (see the launcher)');
  return execFileSync(python, [path.join(__dirname, 'finance_test_authority.py'), action, port, 'commerce_e2e'],
    { encoding: 'utf8', env: { ...process.env, COMMERCE_ENV: 'development' }, stdio: ['ignore', 'pipe', 'pipe'] });
}

async function placeOrder(person, shopId, listingId, quantity) {
  const api = await commerceApi(person);
  await ok(await api.put(`shops/${shopId}/basket/items`, { data: { listing_id: listingId, variant_id: null, quantity } }));
  const order = await ok(await api.post(`shops/${shopId}/basket/checkout`, { data: { fulfilment_method: 'collection' }, headers: idem() }), 201);
  await api.dispose();
  return order;
}

async function signedIn(browser, person, who) {
  const context = await browser.newContext();
  const page = await context.newPage();
  recordCommerce(page, who, S.calls);
  await signInViaUi(page, person);
  return { context, page };
}

async function openOrder(page, shopId, orderId) {
  await page.goto(`/trade/sell/shops/${shopId}/orders`);
  await page.locator(`[data-testid="shop-order-row"][data-order-id="${orderId}"]`).getByTestId('shop-order-open').click();
  const money = page.getByTestId('order-money');
  await expect(money).toBeVisible();
  return money;
}

test.beforeAll(async () => {
  for (const tag of ['owner', 'manager', 'staff', 'customer']) S[tag] = await makePerson(`fin-${tag}`);
  S.business = await createBusiness(S.owner, 'Fedha', 1, newPoint());
  S.shop = S.business.shops[0];
  const owner = await commerceApi(S.owner);
  const s = `shops/${S.shop.id}`;
  await ok(await owner.put(`${s}/hours`, { data: { weekly: [0, 1, 2, 3, 4, 5, 6].map((weekday) => ({ weekday, opens: '00:00', closes: '23:59' })) } }));
  const item = await ok(await owner.post(`${s}/catalogue/items`, { data: { title: `E2E Sufuria ${crypto.randomBytes(3).toString('hex')}`, price_cents: 150000, stock_qty: 20 } }), 201);
  await ok(await owner.post(`${s}/catalogue/items/${item.id}/publish`, { data: {} }));
  S.item = item.id;
  // The Owner appoints a Manager for the shop and a Staff member; each accepts with their own token.
  const profile = (await ok(await owner.get('permissions/catalogue'))).duty_profiles[0].key;
  const b = `businesses/${S.business.id}`;
  const m = await ok(await owner.post(`${b}/invitations`, { data: { invitee_user_uuid: S.manager.uuid, role: 'manager', shop_id: S.shop.id } }), 201);
  const st = await ok(await owner.post(`${b}/invitations`, { data: { invitee_user_uuid: S.staff.uuid, role: 'staff', duty_profile: profile, shop_id: S.shop.id } }), 201);
  await owner.dispose();
  for (const [person, invitation] of [[S.manager, m], [S.staff, st]]) {
    const api = await commerceApi(person);
    await ok(await api.post(`me/invitations/${invitation.invitation_id}/accept`), 201);
    await api.dispose();
  }
  // Two orders of the customer: one the Manager is paid for, one the Staff member records under a delegation.
  S.order = await placeOrder(S.customer, S.shop.id, S.item, 2);       // KES 3,000
  S.order2 = await placeOrder(S.customer, S.shop.id, S.item, 1);      // KES 1,500
});

test.afterAll(async ({}, testInfo) => {      // eslint-disable-line no-empty-pattern
  let withdrawn = 'not attempted (no authority was granted)';
  if (S.granted) {
    try { withdrawn = testAuthority('withdraw').trim(); } catch (err) { withdrawn = `FAILED: ${err.stderr || err.message}`; }
  }
  writeEvidence(`finance-browser-calls-${testInfo.project.name}.json`, {
    authority_granted: S.granted ?? null, authority_withdrawn: withdrawn,
    calls: S.calls.map(({ body, ...rest }) => rest),
  });
});

test('1 default deny: the Manager’s Money panel and Money tab say recording payments is disabled; nothing is offered or sent', async ({ browser }) => {
  const { context, page } = await signedIn(browser, S.manager, 'manager-deny');
  const money = await openOrder(page, S.shop.id, S.order.id);
  await expect(money.getByTestId('finance-default-deny')).toContainText('No financial authority is in force — recording payments is disabled.');
  await expect(money.getByTestId('finance-policy-label')).toContainText('default deny');
  await expect(money.getByTestId('money-open')).toHaveCount(0);
  await expect(money.getByTestId('money-none-offered')).toContainText('The service allows you no financial action on this order.');
  await expect(money.getByTestId('money-denied-row')).toHaveCount(7);
  await expect(money.getByTestId('finance-state-word')).toHaveAttribute('data-financial-state', 'none');
  await expect(page.getByTestId('shop-receipt')).toHaveCount(0);

  // The Money tab: the same statement first, every permission "Not allowed" with the reason, nothing hidden.
  await page.getByRole('tab', { name: 'Money' }).click();
  await expect(page).toHaveURL(new RegExp(`/trade/sell/shops/${S.shop.id}/money$`));
  await expect(page.getByTestId('finance-authority-panel').getByTestId('finance-default-deny')).toBeVisible();
  const rows = page.getByTestId('finance-authority-row');
  await expect(rows).toHaveCount(10);
  expect(new Set(await rows.evaluateAll((trs) => trs.map((tr) => tr.getAttribute('data-outcome'))))).toEqual(new Set(['denied']));
  await expect(page.getByTestId('finance-records-denied')).toContainText('Nothing was requested.');
  await expect(page.getByTestId('shop-receipts-denied')).toContainText('Nothing was requested.');
  await expect(page.getByTestId('delegation-grant-denied')).toContainText('no financial authority is in force');
  await expect(page.getByTestId('delegation-grant-form')).toHaveCount(0);
  await page.waitForLoadState('networkidle');

  // The browser sent no financial write and asked for none of the Owner-only reads.
  expect(finWrites('manager-deny')).toEqual([]);
  expect(S.calls.filter((c) => c.who === 'manager-deny' && /\/(financial-records|shop-receipts|financial-delegations|financial)(\?|$)/.test(c.path))).toEqual([]);
  // And the service itself refuses the Manager: default deny is the server's, not the screen's.
  const api = await commerceApi(S.manager);
  expect(await answer(await api.post(`shops/${S.shop.id}/shop-orders/${S.order.id}/payments/cash`, { data: { amount_cents: S.order.total_cents }, headers: idem() })))
    .toEqual([403, 'permission-denied']);
  await api.dispose();
  const owner = await commerceApi(S.owner);
  const fin = await ok(await owner.get(`shops/${S.shop.id}/shop-orders/${S.order.id}/financial`));
  expect([fin.financial_state, fin.records.length]).toEqual(['none', 0]);
  await owner.dispose();
  await context.close();
});

test('2 a TEST-ONLY synthetic financial authority is recorded in the throwaway database (PostgreSQL verifies it)', async () => {
  S.granted = testAuthority('grant').trim();
  expect(S.granted).toMatch(/^grant: owner decision #\d+ recorded in commerce_e2e \(SYNTHETIC test Owner key /);
  const api = await commerceApi(S.manager);
  const authority = await ok(await api.get(`shops/${S.shop.id}/financial-authority`));
  expect(authority.policy).toMatch(/^approved financial authority \(owner decision #\d+ \(database-verified\)\)$/);
  expect(authority.permissions['payments.cash.record']).toBe('allowed');
  await api.dispose();
});

test('3 the Manager records a cash payment in the browser, sees the receipt, then refunds part of it', async ({ browser }) => {
  const { context, page } = await signedIn(browser, S.manager, 'manager');
  const money = await openOrder(page, S.shop.id, S.order.id);
  await expect(money.getByTestId('finance-default-deny')).toHaveCount(0);
  await expect(money.getByTestId('finance-policy-label')).toContainText('approved financial authority');
  await money.locator('[data-testid="money-open"][data-action="cash"]').click();
  await expect(money.getByTestId('money-amount-fixed')).toContainText('KES 3,000');

  const [paid] = await Promise.all([
    page.waitForResponse((r) => r.request().method() === 'POST' && /\/payments\/cash$/.test(new URL(r.url()).pathname)),
    money.getByTestId('money-submit').click(),
  ]);
  expect(paid.status()).toBe(201);
  expect(paid.request().headers()['idempotency-key']).toMatch(/^[0-9a-f-]{32,36}$/);
  const written = await paid.json();
  expect([written.replayed, written.record.record_type, written.record.method, written.record.amount_cents, written.financial.financial_state])
    .toEqual([false, 'payment', 'cash', 300000, 'settled']);
  expect(written.settlement.commission_status).toBe('not_assessed');

  // What the Manager sees: the service's answer and the receipt.
  await expect(money.getByTestId('finance-state')).toContainText('Paid and settled');
  await expect(money.getByTestId('finance-net')).toContainText('KES 3,000');
  await expect(money.getByTestId('finance-chain')).toHaveAttribute('data-verified', 'true');
  await expect(money.getByTestId('finance-reconciles')).toHaveAttribute('data-reconciles', 'true');
  expect(await money.getByTestId('finance-record').evaluateAll((trs) => trs.map((tr) => tr.getAttribute('data-record-type')))).toEqual(['payment', 'settlement']);
  const receipt = money.getByTestId('shop-receipt');
  await expect(receipt).toBeVisible();
  await expect(receipt.getByTestId('shop-receipt-tax-notice-top')).toHaveText('NOT A TAX INVOICE');
  await expect(receipt.getByTestId('shop-receipt-tax-notice-bottom')).toHaveText('NOT A TAX INVOICE');
  await expect(receipt.getByTestId('shop-receipt-total')).toContainText('KES 3,000');
  await expect(receipt.getByTestId('commission-status')).toHaveAttribute('data-status', 'not_assessed');
  S.receiptId = await receipt.getAttribute('data-receipt-id');
  expect(S.receiptId).toBe(written.receipt.id);
  expect(finWrites('manager').filter((c) => /payments\/cash$/.test(c.path))).toHaveLength(1);       // exactly one write

  // Now the order is paid: a second payment is not offered; a refund is. A refund is a new linked record.
  await expect(money.locator('[data-testid="money-open"][data-action="cash"]')).toHaveCount(0);
  await money.locator('[data-testid="money-open"][data-action="refund"]').click();
  await money.getByTestId('money-amount').fill('500');
  await money.getByTestId('money-reason').fill('one pot returned damaged');
  const [refunded] = await Promise.all([
    page.waitForResponse((r) => r.request().method() === 'POST' && /\/refunds$/.test(new URL(r.url()).pathname)),
    money.getByTestId('money-submit').click(),
  ]);
  expect(refunded.status()).toBe(201);
  expect(refunded.request().headers()['idempotency-key']).not.toBe(paid.request().headers()['idempotency-key']);
  await expect(money.getByTestId('finance-state')).toContainText('Partially refunded');
  await expect(money.getByTestId('finance-net')).toContainText('KES 2,500');
  await expect(money.getByTestId('finance-record')).toHaveCount(1);                 // the refund: a NEW record, linked
  await expect(money.getByTestId('finance-record')).toHaveAttribute('data-record-type', 'refund');
  await expect(money.getByTestId('finance-record')).toContainText('one pot returned damaged');

  // After a reload the order itself carries the state word (the Manager still cannot read the Owner-only records).
  const reopened = await openOrder(page, S.shop.id, S.order.id);
  await expect(reopened.getByTestId('finance-state-word')).toHaveAttribute('data-financial-state', 'partially_refunded');
  await expect(page.getByTestId('order-payment-note')).toHaveAttribute('data-financial-state', 'partially_refunded');
  await expect(reopened.locator('[data-testid="money-open"][data-action="cash"]')).toHaveCount(0);
  await context.close();
});

test('4 the customer sees the receipt on their own order page — NOT A TAX INVOICE, nothing of the shop’s side', async ({ browser }) => {
  const { context, page } = await signedIn(browser, S.customer, 'customer');
  await page.goto(`/trade/orders/${S.order.id}`);
  const receipt = page.getByTestId('customer-receipt');
  await expect(receipt).toBeVisible();
  await expect(receipt).toHaveAttribute('data-receipt-id', S.receiptId);
  await expect(receipt.getByTestId('receipt-tax-notice-top')).toHaveText('NOT A TAX INVOICE');
  await expect(receipt.getByTestId('receipt-tax-notice-bottom')).toHaveText('NOT A TAX INVOICE');
  await expect(receipt.getByTestId('receipt-total')).toContainText('KES 3,000');
  await expect(receipt.getByTestId('receipt-returned')).toContainText('KES 500');
  await expect(receipt.getByTestId('receipt-commission')).toHaveCount(0);
  await expect(receipt).not.toContainText(S.manager.uuid);
  await context.close();
});

test('5 the Owner reads the order’s records, the shop’s financial records and receipts — read-only', async ({ browser }) => {
  const { context, page } = await signedIn(browser, S.owner, 'owner');
  const money = await openOrder(page, S.shop.id, S.order.id);
  await expect(money.getByTestId('finance-state')).toContainText('Partially refunded');
  await expect(money.getByTestId('finance-record')).toHaveCount(3);
  await expect(money.getByTestId('finance-chain')).toHaveAttribute('data-verified', 'true');
  await expect(money.getByTestId('money-open')).toHaveCount(0);
  await expect(money.getByTestId('money-denied-row').first()).toContainText('the Owner reads the financial records and never writes them');

  await page.getByRole('tab', { name: 'Money' }).click();
  const records = page.getByTestId('finance-records-panel');
  await expect(records.getByTestId('finance-record')).toHaveCount(3);
  expect(new Set(await records.getByTestId('finance-record').evaluateAll((trs) => trs.map((tr) => tr.getAttribute('data-record-type')))))
    .toEqual(new Set(['payment', 'settlement', 'refund']));
  await records.getByTestId('finance-records-type').selectOption('refund');
  await expect(records.getByTestId('finance-record')).toHaveCount(1);
  await expect(records.getByTestId('finance-record')).toContainText('one pot returned damaged');
  await expect(records.getByTestId('commission-status')).toHaveCount(0);
  await records.getByTestId('finance-records-type').selectOption('settlement');
  await expect(records.getByTestId('commission-status')).toHaveAttribute('data-status', 'not_assessed');

  const receipts = page.getByTestId('shop-receipts-panel');
  const row = receipts.locator(`[data-testid="shop-receipt-row"][data-receipt-id="${S.receiptId}"]`);
  await expect(row).toBeVisible();
  S.deliveryState = await row.getByTestId('receipt-delivery').getAttribute('data-state');
  expect(['pending', 'delivered', 'failed']).toContain(S.deliveryState);       // the state the service recorded, as recorded
  await row.getByTestId('shop-receipt-open').click();
  const receipt = receipts.getByTestId('shop-receipt');
  await expect(receipt.getByTestId('shop-receipt-tax-notice-top')).toHaveText('NOT A TAX INVOICE');
  await expect(receipt.getByTestId('shop-receipt-tax-notice-bottom')).toHaveText('NOT A TAX INVOICE');
  await page.waitForLoadState('networkidle');
  expect(finWrites('owner')).toEqual([]);                                       // the Owner's screens write nothing
  await context.close();
});

test('6 the Manager lends cash to a Staff member; the Staff member sees it; a use shows on both sides; the Manager revokes it', async ({ browser }) => {
  const manager = await signedIn(browser, S.manager, 'manager');
  await manager.page.goto(`/trade/sell/shops/${S.shop.id}/money`);
  const form = manager.page.getByTestId('delegation-grant-form');
  await expect(form).toBeVisible();
  // exactly the actions the service lists as lendable (the synthetic authority lends all seven payment actions)
  const lendable = (await ok(await (await commerceApi(S.manager)).get(`shops/${S.shop.id}/financial-authority`))).delegable;
  expect(await form.getByTestId('delegation-action').evaluateAll((els) => els.map((el) => el.getAttribute('data-action')))).toEqual(lendable);
  await form.getByTestId('delegation-staff').selectOption(S.staff.uuid);
  await form.locator('[data-testid="delegation-action"][data-action="payments.cash.record"]').check();
  const expires = new Date(Date.now() + 2 * 3600_000);
  const local = new Date(expires.getTime() - expires.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
  await form.getByTestId('delegation-expires').fill(local);
  await form.getByTestId('delegation-reason').fill('e2e evening shift');
  const [granted] = await Promise.all([
    manager.page.waitForResponse((r) => r.request().method() === 'POST' && /\/financial-delegations$/.test(new URL(r.url()).pathname)),
    form.getByTestId('delegation-grant').click(),
  ]);
  expect(granted.status()).toBe(201);
  const delegationId = (await granted.json()).id;
  const row = manager.page.locator(`[data-testid="delegation-row"][data-delegation-id="${delegationId}"]`);
  await expect(row).toHaveAttribute('data-state', 'active');

  // The Staff member: what it holds and what it may do now — in the browser.
  const staff = await signedIn(browser, S.staff, 'staff');
  await staff.page.goto(`/trade/sell/shops/${S.shop.id}/money`);
  const held = staff.page.locator(`[data-testid="delegation-held"][data-delegation-id="${delegationId}"]`);
  await expect(held).toHaveAttribute('data-state', 'active');
  await expect(held.getByTestId('delegation-actions')).toContainText('Record a cash payment');
  const cashRow = staff.page.locator('[data-testid="finance-authority-row"][data-permission="payments.cash.record"]');
  await expect(cashRow).toHaveAttribute('data-outcome', 'allowed');
  await expect(staff.page.locator('[data-testid="finance-authority-row"][data-permission="payments.refund.issue"]')).toHaveAttribute('data-outcome', 'denied');
  await expect(staff.page.getByTestId('delegation-grant-form')).toHaveCount(0);

  // A use of the delegation. (Through the API as the Staff member: the safe-minimum grid gives Staff no
  // `sales.order.read`, so the shop's order view — where the Money panel is — is refused to Staff in the browser.)
  await staff.page.goto(`/trade/sell/shops/${S.shop.id}/orders`);
  await expect(staff.page.getByTestId('ops-not-allowed')).toBeVisible();
  const staffApi = await commerceApi(S.staff);
  const use = await ok(await staffApi.post(`shops/${S.shop.id}/shop-orders/${S.order2.id}/payments/cash`, { data: { amount_cents: S.order2.total_cents }, headers: idem() }), 201);
  expect([use.record.actor_role, use.record.delegation_id]).toEqual(['staff', delegationId]);
  await staff.page.goto(`/trade/sell/shops/${S.shop.id}/money`);
  await expect(staff.page.locator(`[data-testid="delegation-held"][data-delegation-id="${delegationId}"]`).getByTestId('delegation-use')).toHaveCount(2);   // every record written under it: the payment and its settlement

  // The Manager sees the use, then revokes with a reason.
  await manager.page.reload();
  await manager.page.locator(`[data-testid="delegation-row"][data-delegation-id="${delegationId}"]`).getByTestId('delegation-open').click();
  const detail = manager.page.getByTestId('delegation-detail');
  await expect(detail.getByTestId('delegation-use')).toHaveCount(2);
  await detail.getByTestId('delegation-revoke-open').click();
  await detail.getByTestId('delegation-revoke-reason').fill('e2e shift over');
  const [revoked] = await Promise.all([
    manager.page.waitForResponse((r) => r.request().method() === 'POST' && /\/revoke$/.test(new URL(r.url()).pathname)),
    detail.getByTestId('delegation-revoke-confirm').click(),
  ]);
  expect(revoked.status()).toBe(200);
  await expect(detail.getByTestId('delegation-detail-state')).toHaveAttribute('data-state', 'revoked');

  // The Staff member's screen now says so, and the service refuses a further use.
  await staff.page.reload();
  await expect(staff.page.locator(`[data-testid="delegation-held"][data-delegation-id="${delegationId}"]`)).toHaveAttribute('data-state', 'revoked');
  await expect(staff.page.locator('[data-testid="finance-authority-row"][data-permission="payments.cash.record"]')).toHaveAttribute('data-outcome', 'denied');
  await expect(staff.page.locator('[data-testid="finance-authority-row"][data-permission="payments.cash.record"]')).toContainText('was revoked');
  expect(await answer(await staffApi.post(`shops/${S.shop.id}/shop-orders/${S.order.id}/refunds`, { data: { amount_cents: 100, reason: 'not allowed' }, headers: idem() })))
    .toEqual([403, 'delegation-required']);
  await staffApi.dispose();
  await manager.context.close();
  await staff.context.close();
});
