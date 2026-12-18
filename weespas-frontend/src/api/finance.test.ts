// api/finance.ts against a fake fetch: the routes of commerce/routers/finance.py, the commerce bearer, the
// Idempotency-Key and approval headers exactly as the intent carries them, and refusals kept as answered.
import { describe, it, expect, afterEach, vi } from 'vitest';
import { mockApi } from '../test-utils/authHarness';
import { ShopOpsError } from './shopOperations';
import {
  getFinancialAuthority, getOrderFinancial, grantDelegation, listDelegations, listFinancialRecords, listShopReceipts,
  revokeDelegation, sendMoneyIntent, type MoneyAction,
} from './finance';

const SESSION = { token: 'commerce-token', commerce_url: 'http://commerce.test/' };
const ORDER = '/shops/s%201/shop-orders/o%2F1';

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('api/finance', () => {
  it.each<[MoneyAction, string]>([
    ['cash', 'payments/cash'], ['rail', 'payments/rail'], ['refund', 'refunds'], ['reversal', 'reversals'],
    ['correction', 'corrections'], ['adjustment', 'adjustments'], ['chargeback', 'chargebacks'],
  ])('sendMoneyIntent(%s): POST …/%s with the intent’s own key and body', async (action, path) => {
    const api = mockApi({ [`POST ${ORDER}/${path}`]: () => ({ status: 201, body: { replayed: false } }) });
    const body = { amount_cents: 1200, reason: 'because' };
    await expect(sendMoneyIntent(SESSION, 's 1', 'o/1', { action, body, idempotencyKey: 'key-1' })).resolves.toEqual({ replayed: false });
    expect(api.calls[0].body).toEqual(body);
    expect(api.calls[0].headers).toEqual({
      Authorization: 'Bearer commerce-token', 'Content-Type': 'application/json', 'Idempotency-Key': 'key-1',
    });
    const [, init] = api.fetchMock.mock.calls[0] as [string, RequestInit];
    expect(init.credentials).toBe('omit');
  });

  it('a repeat of the same intent sends the same key and the same bytes; an approval adds X-PE-Approval-Id only', async () => {
    const api = mockApi({ [`POST ${ORDER}/refunds`]: () => ({ status: 201, body: { replayed: true } }) });
    const intent = { action: 'refund' as const, body: { amount_cents: 500, reason: 'damaged' }, idempotencyKey: 'key-7' };
    await sendMoneyIntent(SESSION, 's 1', 'o/1', intent);
    await sendMoneyIntent(SESSION, 's 1', 'o/1', { ...intent, approvalId: 'ap-7' });
    const bodies = api.fetchMock.mock.calls.map(([, init]) => (init as RequestInit).body);
    expect(bodies[0]).toBe(bodies[1]);
    expect(api.calls[0].headers['Idempotency-Key']).toBe('key-7');
    expect(api.calls[1].headers['Idempotency-Key']).toBe('key-7');
    expect(api.calls[0].headers['X-PE-Approval-Id']).toBeUndefined();
    expect(api.calls[1].headers['X-PE-Approval-Id']).toBe('ap-7');
  });

  it.each([
    [409, 'idempotency-key-reused'], [409, 'idempotency-key-unverifiable'], [403, 'permission-denied'], [409, 'already-paid'],
  ])('a %i %s refusal is a ShopOpsError carrying the code and the rest of the answer', async (status, code) => {
    mockApi({ [`POST ${ORDER}/payments/cash`]: () => ({ status, body: { detail: { code, permission: 'payments.cash.record', financial_state: 'settled' } } }) });
    const err = await sendMoneyIntent(SESSION, 's 1', 'o/1', { action: 'cash', body: { amount_cents: 1 }, idempotencyKey: 'k' }).catch((e) => e);
    expect(err).toBeInstanceOf(ShopOpsError);
    expect([(err as ShopOpsError).status, (err as ShopOpsError).code]).toEqual([status, code]);
    expect((err as ShopOpsError).permission).toBe('payments.cash.record');
    expect((err as ShopOpsError).extra.financial_state).toBe('settled');
  });

  it('403 approval-required carries the request the attempt filed', async () => {
    mockApi({ [`POST ${ORDER}/refunds`]: () => ({ status: 403, body: { detail: { code: 'approval-required', permission: 'payments.refund.issue', approval_id: 'ap-9' } } }) });
    const err = await sendMoneyIntent(SESSION, 's 1', 'o/1', { action: 'refund', body: { amount_cents: 1, reason: 'abc' }, idempotencyKey: 'k' }).catch((e) => e);
    expect((err as ShopOpsError).approvalId).toBe('ap-9');
  });

  it('the reads: authority, an order’s financial state, records and receipts by cursor, delegations by state', async () => {
    const api = mockApi({
      'GET /shops/s%201/financial-authority': () => ({ body: { policy: 'default deny (no Owner-approved financial authority)' } }),
      [`GET ${ORDER}/financial`]: () => ({ body: { financial_state: 'none' } }),
      'GET /shops/s%201/financial-records?record_type=refund&limit=25&cursor=c1': () => ({ body: { items: [], next_cursor: null } }),
      'GET /shops/s%201/shop-receipts?limit=25': () => ({ body: { items: [], next_cursor: null } }),
      'GET /shops/s%201/financial-delegations?state=active': () => ({ body: { items: [] } }),
    });
    await expect(getFinancialAuthority(SESSION, 's 1')).resolves.toMatchObject({ policy: expect.stringMatching(/^default deny/) });
    await expect(getOrderFinancial(SESSION, 's 1', 'o/1')).resolves.toEqual({ financial_state: 'none' });
    await listFinancialRecords(SESSION, 's 1', { record_type: 'refund', limit: 25, cursor: 'c1' });
    await listShopReceipts(SESSION, 's 1', { limit: 25 });
    await listDelegations(SESSION, 's 1', 'active');
    expect(api.calls).toHaveLength(5);
    expect(api.calls.every((c) => c.method === 'GET' && c.headers['Idempotency-Key'] === undefined)).toBe(true);
  });

  it('delegations: grant posts the body as given; revoke posts the reason', async () => {
    const api = mockApi({
      'POST /shops/s%201/financial-delegations': () => ({ status: 201, body: { id: 'd1' } }),
      'POST /shops/s%201/financial-delegations/d%2F1/revoke': () => ({ body: { id: 'd/1', state: 'revoked' } }),
    });
    const body = { staff_user_uuid: 'u-1', actions: ['payments.cash.record'], expires_at: '2030-01-01T00:00:00.000Z', reason: 'shift' };
    await grantDelegation(SESSION, 's 1', body);
    await revokeDelegation(SESSION, 's 1', 'd/1', 'ended early');
    expect(api.calls[0].body).toEqual(body);
    expect(api.calls[1].body).toEqual({ reason: 'ended early' });
  });
});
