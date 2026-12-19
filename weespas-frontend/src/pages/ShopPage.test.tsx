// ShopPage routing tests — the /shop/:key single-slot route (§8) and the retired basket address:
//   * "@<handle>" → canonical handle page.
//   * bare sellerId → legacy page; canonicalizes (Navigate replace) to /shop/@<handle> when the
//     resolved storefront reports one, keeping `?branch=`.
//   * `?branch=<shop id>` → the branch handed to the Storefront; choosing a branch puts it in the URL.
//   * /trade/shops/:shopId (ShopByIdRedirect) → the shop's public profile names its seller, and the URL is
//     replaced by /shop/<sellerId>?branch=<shopId>; signed out → the sign-in gate; unknown → a refusal.
// The Storefront component is mocked to a marker so these tests focus on ROUTING; the storefront's own
// rendering is covered by Storefront.test.tsx. The network answers are mocked at api/commerce (NOT the hooks
// — the hooks are the code we want to exercise).
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Routes, Route, useLocation } from 'react-router';

vi.mock('../hooks/useCommerceSession', () => ({
  useCommerceSession: vi.fn(() => ({ session: { token: 'tok', commerce_url: 'http://c' }, isLoading: false, error: null })),
}));
vi.mock('../context/AuthContext', () => ({
  useAuth: vi.fn(() => ({ isAuthenticated: true, token: 't', user: { id: 'u-1' } })),
}));

vi.mock('../api/commerce', async () => {
  const actual = await vi.importActual<typeof import('../api/commerce')>('../api/commerce');
  return {
    ...actual,
    getPublicStorefront: vi.fn(),
    getPublicStorefrontByHandle: vi.fn(),
    getShopProfile: vi.fn(),
    getSellerReviews: vi.fn(),
  };
});

// Storefront is rendered on both branches; mock it to a marker that records what it received, with a button
// standing in for a branch chip.
vi.mock('../components/trade/Storefront', () => ({
  default: (props: { entry: { sellerId?: string; handle?: string }; branchId?: string | null; onBranchChange?: (id: string) => void }) => (
    <div
      data-testid="storefront-mock"
      data-entry={JSON.stringify(props.entry)}
      data-branch={props.branchId ?? ''}
    >
      <button type="button" data-testid="pick-branch" onClick={() => props.onBranchChange?.('shop2')}>pick</button>
    </div>
  ),
}));

import { getPublicStorefront, getPublicStorefrontByHandle, getShopProfile, type PublicStorefront, type ShopProfile } from '../api/commerce';
import { useAuth } from '../context/AuthContext';
import { useCommerceSession } from '../hooks/useCommerceSession';
import ShopPage, { ShopByIdRedirect } from './ShopPage';

const mockStorefront = vi.mocked(getPublicStorefront);
const mockByHandle = vi.mocked(getPublicStorefrontByHandle);
const mockProfile = vi.mocked(getShopProfile);
const SESSION = { token: 'tok', commerce_url: 'http://c' };

type ShopEntry = PublicStorefront['shops'][number];
const shopEntry = (id: string, name: string, handle: string | null = null): ShopEntry => ({
  shop: { id, seller_id: 'sel1', name, handle, property_uuid: null, lat: -1.29, lng: 36.82, created_at: '2026-06-29T00:00:00Z' },
  listings: [],
});

function storefront(over: Partial<PublicStorefront> = {}): PublicStorefront {
  return {
    seller_id: 'sel1', display_name: 'Njeri', rating: null, review_count: 0,
    shops: [shopEntry('shop1', 'Mama Njeri')],
    ...over,
  };
}

function profile(over: Partial<ShopProfile> = {}): ShopProfile {
  return {
    shop_id: 'shop1', seller_id: 'sel1', name: 'Mama Njeri', avatar_url: null, banner_url: null, hero_media: [],
    description: null, contact: null, category: null, property_uuid: null, follower_count: 0, following: false,
    rating: null, review_count: 0, ...over,
  };
}

function Where() {
  const l = useLocation();
  return <span data-testid="where">{l.pathname + l.search}</span>;
}

function renderAt(url: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[url]}>
        <Routes>
          <Route path="/shop/:key" element={<ShopPage />} />
          <Route path="/trade/shops/:shopId" element={<ShopByIdRedirect />} />
        </Routes>
        <Where />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const entry = () => JSON.parse(screen.getByTestId('storefront-mock').getAttribute('data-entry') ?? '{}');
const where = () => screen.getByTestId('where').textContent;

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(useAuth).mockReturnValue({ isAuthenticated: true, token: 't', user: { id: 'u-1' } } as ReturnType<typeof useAuth>);
  vi.mocked(useCommerceSession).mockReturnValue({ session: SESSION, isLoading: false, error: null });
});

describe('ShopPage — /shop/@<handle>', () => {
  it('mounts Storefront with the handle entry (stripped of the "@" prefix)', async () => {
    mockByHandle.mockResolvedValue(storefront());
    renderAt('/shop/@mama-mboga');
    await waitFor(() => expect(screen.getByTestId('storefront-mock')).toBeInTheDocument());
    expect(entry()).toEqual({ handle: 'mama-mboga' });
    expect(mockByHandle).toHaveBeenCalledWith(SESSION, 'mama-mboga');
  });

  it('a breadcrumb whose way back is a link to /trade (not history), naming the shop once resolved', async () => {
    mockByHandle.mockResolvedValue(storefront());
    renderAt('/shop/@mama-mboga');
    const back = await screen.findByTestId('shop-page-back');
    // A shared-URL arrival (no history) must still have a way HOME — <Link to="/trade"> not navigate(-1).
    expect(back.tagName).toBe('A');
    expect(back.getAttribute('href')).toBe('/trade');
    expect(back.textContent).toBe('Trade');
    const crumbs = screen.getByRole('navigation', { name: 'Breadcrumb' });
    await waitFor(() => expect(crumbs.querySelector('[aria-current="page"]')).toHaveTextContent('Mama Njeri'));
  });

  it('until the storefront has answered the breadcrumb says “Shop” — and the way back is there', () => {
    mockByHandle.mockReturnValue(new Promise(() => undefined));
    renderAt('/shop/@mama-mboga');
    expect(screen.getByTestId('shop-page-back')).toBeInTheDocument();
    expect(screen.getByRole('navigation', { name: 'Breadcrumb' }).querySelector('[aria-current="page"]')).toHaveTextContent(/^Shop$/);
    expect(screen.queryByTestId('shop-page-basket')).not.toBeInTheDocument();
  });

  it('no “Order from …” links any more: ordering happens on this page', async () => {
    mockByHandle.mockResolvedValue(storefront({ shops: [shopEntry('shop1', 'Mama Njeri', 'mama-mboga'), shopEntry('shop2', 'Westlands')] }));
    renderAt('/shop/@mama-mboga');
    await screen.findByTestId('storefront-mock');
    await waitFor(() => expect(mockByHandle).toHaveBeenCalled());
    expect(screen.queryByTestId('shop-page-basket')).not.toBeInTheDocument();
    expect(document.querySelector('a[href^="/trade/shops/"]')).toBeNull();
  });
});

describe('ShopPage — ?branch=', () => {
  const twoShops = (handle: string | null = null) => storefront({ shops: [shopEntry('shop1', 'Mama Njeri', handle), shopEntry('shop2', 'Mama Njeri Westlands')] });

  it('the branch in the URL is handed to the Storefront, and names the breadcrumb', async () => {
    mockByHandle.mockResolvedValue(twoShops('mama-mboga'));
    renderAt('/shop/@mama-mboga?branch=shop2');
    await waitFor(() => expect(screen.getByTestId('storefront-mock')).toHaveAttribute('data-branch', 'shop2'));
    await waitFor(() => expect(screen.getByRole('navigation', { name: 'Breadcrumb' }).querySelector('[aria-current="page"]'))
      .toHaveTextContent('Mama Njeri Westlands'));
  });

  it('no branch in the URL: none is handed on (the Storefront takes the first shop)', async () => {
    mockByHandle.mockResolvedValue(twoShops('mama-mboga'));
    renderAt('/shop/@mama-mboga');
    await waitFor(() => expect(screen.getByTestId('storefront-mock')).toHaveAttribute('data-branch', ''));
  });

  it('choosing a branch puts it in the URL (other parameters kept) and hands it on', async () => {
    mockByHandle.mockResolvedValue(twoShops('mama-mboga'));
    renderAt('/shop/@mama-mboga?ref=feed');
    fireEvent.click(await screen.findByTestId('pick-branch'));
    await waitFor(() => expect(where()).toBe('/shop/@mama-mboga?ref=feed&branch=shop2'));
    expect(screen.getByTestId('storefront-mock')).toHaveAttribute('data-branch', 'shop2');
  });
});

describe('ShopPage — /shop/<sellerId> canonical redirect', () => {
  it('renders in place when the resolved shop has NO handle (legacy shareable path)', async () => {
    mockStorefront.mockResolvedValue(storefront()); // handle: null
    renderAt('/shop/sel1');
    await waitFor(() => expect(screen.getByTestId('storefront-mock')).toBeInTheDocument());
    expect(entry()).toEqual({ sellerId: 'sel1' });
    expect(mockStorefront).toHaveBeenCalledWith(SESSION, 'sel1');
    // Legacy-URL viewers still need the escape hatch to /trade.
    expect(screen.getByTestId('shop-page-back').getAttribute('href')).toBe('/trade');
    expect(where()).toBe('/shop/sel1');
  });

  it('redirects to /shop/@<handle> once the storefront resolves with a handle', async () => {
    mockStorefront.mockResolvedValue(storefront({ shops: [shopEntry('shop1', 'Mama Njeri', 'mama-mboga')] }));
    mockByHandle.mockResolvedValue(storefront({ shops: [shopEntry('shop1', 'Mama Njeri', 'mama-mboga')] }));
    renderAt('/shop/sel1');
    await waitFor(() => expect(entry()).toEqual({ handle: 'mama-mboga' }));
    expect(where()).toBe('/shop/@mama-mboga');
  });

  it('the redirect keeps ?branch=', async () => {
    const shops = [shopEntry('shop1', 'Mama Njeri', 'mama-mboga'), shopEntry('shop2', 'Mama Njeri Westlands')];
    mockStorefront.mockResolvedValue(storefront({ shops }));
    mockByHandle.mockResolvedValue(storefront({ shops }));
    renderAt('/shop/sel1?branch=shop2');
    await waitFor(() => expect(where()).toBe('/shop/@mama-mboga?branch=shop2'));
    expect(entry()).toEqual({ handle: 'mama-mboga' });
    expect(screen.getByTestId('storefront-mock')).toHaveAttribute('data-branch', 'shop2');
  });
});

describe('ShopByIdRedirect — the retired /trade/shops/:shopId address', () => {
  it('asks the shop’s public profile and replaces the URL with its storefront, that shop selected', async () => {
    mockProfile.mockResolvedValue(profile({ shop_id: 'shop 2/b', seller_id: 'sel1' }));
    mockStorefront.mockResolvedValue(storefront({ shops: [shopEntry('shop1', 'Mama Njeri'), shopEntry('shop 2/b', 'Westlands')] }));
    renderAt('/trade/shops/shop%202%2Fb');
    await waitFor(() => expect(where()).toBe('/shop/sel1?branch=shop%202%2Fb'));
    expect(mockProfile).toHaveBeenCalledWith(SESSION, 'shop 2/b');
    expect(await screen.findByTestId('storefront-mock')).toHaveAttribute('data-branch', 'shop 2/b');
    expect(entry()).toEqual({ sellerId: 'sel1' });
  });

  it('while the profile is being read: “Opening the shop…”', () => {
    mockProfile.mockReturnValue(new Promise(() => undefined));
    renderAt('/trade/shops/shop1');
    expect(screen.getByRole('status')).toHaveTextContent('Opening the shop…');
    expect(where()).toBe('/trade/shops/shop1');
  });

  it('signed out: the sign-in gate and no request to Commerce', () => {
    vi.mocked(useAuth).mockReturnValue({ isAuthenticated: false, token: null, user: null } as ReturnType<typeof useAuth>);
    vi.mocked(useCommerceSession).mockReturnValue({ session: null, isLoading: false, error: null });
    renderAt('/trade/shops/shop1');
    const gate = screen.getByTestId('shop-redirect-gate');
    expect(gate).toHaveTextContent('Sign in to see this shop’s items and order from it.');
    expect(screen.getByRole('link', { name: 'Sign in' })).toHaveAttribute('href', '/login?next=trade');
    expect(mockProfile).not.toHaveBeenCalled();
    expect(mockStorefront).not.toHaveBeenCalled();
    expect(where()).toBe('/trade/shops/shop1');
  });

  it('an unknown shop: the refusal is the page, with the way back to Trade — no redirect', async () => {
    mockProfile.mockRejectedValue(new Error('404'));
    renderAt('/trade/shops/no-such-shop');
    const alert = await screen.findByTestId('shop-redirect-error', {}, { timeout: 3000 });
    expect(alert).toHaveAttribute('role', 'alert');
    expect(alert).toHaveTextContent('This shop cannot be shown');
    expect(screen.getByRole('link', { name: 'Back to Trade' })).toHaveAttribute('href', '/trade');
    expect(mockProfile).toHaveBeenCalledWith(SESSION, 'no-such-shop');
    expect(where()).toBe('/trade/shops/no-such-shop');
    expect(screen.queryByTestId('storefront-mock')).not.toBeInTheDocument();
  });
});
