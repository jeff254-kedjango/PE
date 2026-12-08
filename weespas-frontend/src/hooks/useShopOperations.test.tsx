// useShopOperations: when a failed request may be repeated under the same Idempotency-Key, the life of that
// key across one user action, and that an authority refusal on a member read re-asks the introspection.
import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

vi.mock('../api/governance', async (importOriginal) => {
  const { mockGovernanceApi } = await import('../test-utils/governanceMock');
  return mockGovernanceApi(await importOriginal<typeof import('../api/governance')>());
});
vi.mock('../api/shopOperations', async (importOriginal) => {
  const { mockShopOpsApi } = await import('../test-utils/shopOpsMock');
  return mockShopOpsApi(await importOriginal<typeof import('../api/shopOperations')>());
});

import * as gov from '../api/governance';
import * as ops from '../api/shopOperations';
import { DownstreamAuthError } from '../api/config';
import { SESSION, SHOP, permissionsMine, refusal } from '../test-utils/governanceHarness';
import { branch, opsPermissions, opsRefusal } from '../test-utils/shopOpsHarness';
import { useMyShopPermissions } from './useGovernance';
import { outcomeUnknown, useBranch, useIdempotencyKey } from './useShopOperations';

beforeEach(() => {
  vi.resetAllMocks();
});

describe('outcomeUnknown', () => {
  it('no answer at all (a network fault) → unknown', () => {
    expect(outcomeUnknown(new Error('Failed to fetch'))).toBe(true);
    expect(outcomeUnknown(new TypeError('NetworkError when attempting to fetch resource.'))).toBe(true);
  });

  it('the downstream session was refused before the request was answered → unknown', () => {
    expect(outcomeUnknown(new DownstreamAuthError('commerce'))).toBe(true);
  });

  it.each([400, 403, 404, 409, 422])('a %i refusal is an answer → not unknown', (status) => {
    expect(outcomeUnknown(opsRefusal(status, 'insufficient-stock'))).toBe(false);
  });

  it.each([500, 502, 503])('a %i server fault → unknown', (status) => {
    expect(outcomeUnknown(opsRefusal(status, 'unavailable'))).toBe(true);
  });

  it('a governance refusal is judged the same way', () => {
    expect(outcomeUnknown(refusal(404, 'not-found'))).toBe(false);
    expect(outcomeUnknown(refusal(503, 'unavailable'))).toBe(true);
  });
});

describe('useIdempotencyKey', () => {
  it('gives the same non-empty key for the action in progress, across renders', () => {
    const { result, rerender } = renderHook(() => useIdempotencyKey());
    const first = result.current.current();
    expect(typeof first).toBe('string');
    expect(first.length).toBeGreaterThanOrEqual(16);
    expect(result.current.current()).toBe(first);
    rerender();
    expect(result.current.current()).toBe(first);
  });

  it('settle() after success ends the action: the next one gets a new key', () => {
    const { result } = renderHook(() => useIdempotencyKey());
    const first = result.current.current();
    act(() => result.current.settle());
    const second = result.current.current();
    expect(second).not.toBe(first);
    expect(result.current.current()).toBe(second);
  });

  it('settle(undefined) and settle(null) end the action', () => {
    const { result } = renderHook(() => useIdempotencyKey());
    const first = result.current.current();
    act(() => result.current.settle(undefined));
    const second = result.current.current();
    expect(second).not.toBe(first);
    act(() => result.current.settle(null));
    expect(result.current.current()).not.toBe(second);
  });

  it.each([
    [409, 'insufficient-stock'],
    [403, 'own-shop'],
    [422, 'validation'],
    [404, 'not-found'],
  ])('settle(%i %s): a refusal is an answer — the action is over, new key', (status, code) => {
    const { result } = renderHook(() => useIdempotencyKey());
    const first = result.current.current();
    act(() => result.current.settle(opsRefusal(status, code)));
    expect(result.current.current()).not.toBe(first);
  });

  it('settle(network Error) keeps the key: the retry is the same action', () => {
    const { result } = renderHook(() => useIdempotencyKey());
    const first = result.current.current();
    act(() => result.current.settle(new Error('Failed to fetch')));
    expect(result.current.current()).toBe(first);
    act(() => result.current.settle(new TypeError('NetworkError')));
    expect(result.current.current()).toBe(first);
  });

  it('settle(503) and settle(expired downstream session) keep the key', () => {
    const { result } = renderHook(() => useIdempotencyKey());
    const first = result.current.current();
    act(() => result.current.settle(opsRefusal(503, 'unavailable')));
    expect(result.current.current()).toBe(first);
    act(() => result.current.settle(new DownstreamAuthError('commerce')));
    expect(result.current.current()).toBe(first);
  });

  it('a kept key is still replaced once the retried action settles', () => {
    const { result } = renderHook(() => useIdempotencyKey());
    const first = result.current.current();
    act(() => result.current.settle(new Error('Failed to fetch')));
    expect(result.current.current()).toBe(first);
    act(() => result.current.settle());
    expect(result.current.current()).not.toBe(first);
  });

  it('two mounted actions do not share a key', () => {
    const a = renderHook(() => useIdempotencyKey());
    const b = renderHook(() => useIdempotencyKey());
    expect(a.result.current.current()).not.toBe(b.result.current.current());
  });
});

describe('an authority refusal on a member read re-asks the introspection', () => {
  const mockMine = vi.mocked(gov.getMyShopPermissions);
  const mockBranch = vi.mocked(ops.getBranch);
  const MINE_KEY = ['commerce', 'governance', SESSION.commerce_url, 'shop', SHOP, 'permissions-mine'];

  function setup() {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    const wrapper: React.FC<{ children: React.ReactNode }> = ({ children }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );
    // The page's shape: the introspection first, the member read only once it has answered.
    const hook = renderHook(() => {
      const mine = useMyShopPermissions(SESSION, SHOP);
      const read = useBranch(SESSION, SHOP, !!mine.data);
      return { mine, read };
    }, { wrapper });
    return { client, hook };
  }

  it('the uniform 404 not-found: the cached `permissions-mine` answer is invalidated and asked for again', async () => {
    mockMine.mockResolvedValueOnce(opsPermissions('manager'));
    mockMine.mockRejectedValue(refusal(404, 'not-found'));
    mockBranch.mockRejectedValue(opsRefusal(404, 'not-found'));
    const { client, hook } = setup();
    await waitFor(() => expect(hook.result.current.read.isError).toBe(true));
    expect(mockBranch).toHaveBeenCalledTimes(1);
    expect(mockBranch).toHaveBeenCalledWith(SESSION, SHOP);
    await waitFor(() => expect(mockMine).toHaveBeenCalledTimes(2));
    expect(mockMine).toHaveBeenLastCalledWith(SESSION, SHOP);
    // What the backend says NOW replaces the earlier answer.
    await waitFor(() => expect(hook.result.current.mine.isError).toBe(true));
    expect(client.getQueryState(MINE_KEY)?.status).toBe('error');
  });

  it('403 permission-denied does the same', async () => {
    mockMine.mockResolvedValueOnce(opsPermissions('manager'));
    mockMine.mockResolvedValue(opsPermissions('staff'));
    mockBranch.mockRejectedValue(opsRefusal(403, 'permission-denied', {}, 'shop_profile.storefront.read'));
    const { hook } = setup();
    await waitFor(() => expect(hook.result.current.read.isError).toBe(true));
    await waitFor(() => expect(mockMine).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(hook.result.current.mine.data?.role).toBe('staff'));
  });

  it.each([
    ['a 409', () => opsRefusal(409, 'order-changed')],
    ['a 404 that is not the uniform one (order-not-found)', () => opsRefusal(404, 'order-not-found')],
    ['a 503', () => opsRefusal(503, 'unavailable')],
  ])('%s does not: the introspection answer stays as it was', async (_name, error) => {
    mockMine.mockResolvedValue(opsPermissions('manager'));
    mockBranch.mockRejectedValue(error());
    const { client, hook } = setup();
    await waitFor(() => expect(hook.result.current.read.isError).toBe(true));
    // Give an (unwanted) invalidation the chance to run before counting.
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });
    expect(mockMine).toHaveBeenCalledTimes(1);
    expect(client.getQueryState(MINE_KEY)?.isInvalidated).toBe(false);
    expect(client.isFetching({ queryKey: MINE_KEY })).toBe(0);
    expect(hook.result.current.mine.data?.role).toBe('manager');
  });

  it('a member read that succeeds leaves the introspection alone', async () => {
    mockMine.mockResolvedValue(permissionsMine('owner', { shop_id: SHOP }));
    mockBranch.mockResolvedValue(branch());
    const { client, hook } = setup();
    await waitFor(() => expect(hook.result.current.read.data?.shop_id).toBe(SHOP));
    expect(mockMine).toHaveBeenCalledTimes(1);
    expect(client.getQueryState(MINE_KEY)?.isInvalidated).toBe(false);
  });
});
