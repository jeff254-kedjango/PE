// useShopFloorPresence — heartbeat while a shop page is open, "I left" when it closes.
import React from 'react';
import { act, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useShopFloorPresence } from './useShopFloorPresence';
import { ShopFloorProvider } from '../components/shopfloor/ShopFloorContext';
import { customerSync, mockShopFloorApi, SHOP } from '../test-utils/shopFloorHarness';

const auth = vi.hoisted(() => ({ token: 'tok' as string | null }));
vi.mock('../context/AuthContext', () => ({ useAuth: () => ({ token: auth.token }) }));

const Page: React.FC<{ shopId: string | null }> = ({ shopId }) => {
  useShopFloorPresence(shopId);
  return null;
};

const flush = async (ms = 0) => {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
};

describe('useShopFloorPresence', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    auth.token = 'tok';
    sessionStorage.clear();
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  const handlers = () => ({
    'GET /me/sync': { body: customerSync() },
    'POST /shops/shop-1/presence/heartbeat': {
      body: { shop: SHOP, visible_to_shop: true, presence_visibility: 'pseudonymous', heartbeat_every_s: 5, expires_in_s: 15 },
    },
    'DELETE /shops/shop-1/presence/me': { status: 204 },
  });

  it('beats at once, then every heartbeat_every_s, and leaves on unmount', async () => {
    const api = mockShopFloorApi(handlers());
    const view = render(<ShopFloorProvider><Page shopId="shop-1" /></ShopFloorProvider>);
    await flush(0);
    expect(api.of('POST', '/shops/shop-1/presence/heartbeat')).toHaveLength(1);
    await flush(4999);
    expect(api.of('POST', '/shops/shop-1/presence/heartbeat')).toHaveLength(1);
    await flush(1);
    expect(api.of('POST', '/shops/shop-1/presence/heartbeat')).toHaveLength(2);
    expect(api.of('DELETE', '/shops/shop-1/presence/me')).toHaveLength(0);

    view.unmount();
    expect(api.of('DELETE', '/shops/shop-1/presence/me')).toHaveLength(1);
    const before = api.calls.length;
    await flush(20000);
    expect(api.calls.length).toBe(before);
  });

  it('an open shop page makes the customer sync poll every second; without one, every 15 s', async () => {
    const api = mockShopFloorApi(handlers());
    const view = render(<ShopFloorProvider><Page shopId="shop-1" /></ShopFloorProvider>);
    await flush(0);
    const start = api.of('GET', '/me/sync').length;
    await flush(3000);
    expect(api.of('GET', '/me/sync').length - start).toBe(3);

    view.rerender(<ShopFloorProvider><Page shopId={null} /></ShopFloorProvider>);
    await flush(0);
    const slowStart = api.of('GET', '/me/sync').length;
    await flush(14000);
    expect(api.of('GET', '/me/sync').length).toBe(slowStart);
    await flush(1000);
    expect(api.of('GET', '/me/sync').length).toBe(slowStart + 1);
  });

  it('leaves when the page is hidden for good (pagehide)', async () => {
    const api = mockShopFloorApi(handlers());
    render(<ShopFloorProvider><Page shopId="shop-1" /></ShopFloorProvider>);
    await flush(0);
    act(() => { window.dispatchEvent(new Event('pagehide')); });
    expect(api.of('DELETE', '/shops/shop-1/presence/me')).toHaveLength(1);
  });

  it('is silent when the heartbeat fails, and idle when signed out or outside the provider', async () => {
    const api = mockShopFloorApi({ 'GET /me/sync': { body: customerSync() } });   // heartbeat → 404
    const view = render(<ShopFloorProvider><Page shopId="shop-1" /></ShopFloorProvider>);
    await flush(0);
    expect(api.of('POST', '/shops/shop-1/presence/heartbeat')).toHaveLength(1);   // refused, nothing thrown
    view.unmount();

    auth.token = null;
    const signedOut = mockShopFloorApi({});
    render(<ShopFloorProvider><Page shopId="shop-1" /></ShopFloorProvider>);
    await flush(20000);
    expect(signedOut.calls).toHaveLength(0);

    auth.token = 'tok';
    const bare = mockShopFloorApi({});
    render(<Page shopId="shop-1" />);
    await flush(20000);
    expect(bare.calls).toHaveLength(0);
  });
});
