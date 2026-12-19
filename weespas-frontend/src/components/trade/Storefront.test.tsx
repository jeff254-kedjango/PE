// Storefront — THE shop page: entry resolution, the hero (advert slides / banner fallback) with the identity
// over it, follow (optimistic + rollback), branch chips, the Shop tab (ShopFacts + ShopOrdering, mounted only
// once the shop's public hours have answered) and the lazily-read Reviews tab. The buying behaviour itself is
// covered by storefront/ShopOrdering.test.tsx.
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';

vi.mock('../../api/commerce', async () => {
  const actual = await vi.importActual<typeof import('../../api/commerce')>('../../api/commerce');
  return {
    ...actual,
    getPublicStorefront: vi.fn(),
    getPublicStorefrontByHandle: vi.fn(),
    getShopProfile: vi.fn(),
    toggleShopFollow: vi.fn(),
    getSellerReviews: vi.fn(),
    postShopHeartbeat: vi.fn(),
  };
});
vi.mock('../../api/shopOperations', async (importOriginal) => {
  const { mockShopOpsApi } = await import('../../test-utils/shopOpsMock');
  return mockShopOpsApi(await importOriginal<typeof import('../../api/shopOperations')>());
});
const toast = { success: vi.fn(), error: vi.fn(), info: vi.fn() };
vi.mock('../../context/ToastContext', () => ({ useToast: () => ({ toast }) }));

import {
  getPublicStorefront, getPublicStorefrontByHandle, getShopProfile,
  toggleShopFollow, getSellerReviews, postShopHeartbeat,
  type CommerceSession, type PublicStorefront, type ShopProfile,
  type SellerReviewsPage,
} from '../../api/commerce';
import * as ops from '../../api/shopOperations';
import { basket, opsRefusal, page, publicHours, publicItem } from '../../test-utils/shopOpsHarness';
import Storefront from './Storefront';

const mockStorefront = vi.mocked(getPublicStorefront);
const mockStorefrontByHandle = vi.mocked(getPublicStorefrontByHandle);
const mockProfile = vi.mocked(getShopProfile);
const mockToggleFollow = vi.mocked(toggleShopFollow);
const mockReviews = vi.mocked(getSellerReviews);
const mockHours = vi.mocked(ops.getPublicHours);
const mockItems = vi.mocked(ops.listPublicItems);
const mockBasket = vi.mocked(ops.getBasket);

const SESSION: CommerceSession = { token: 'tok', commerce_url: 'http://c' };

type ShopEntry = PublicStorefront['shops'][number];

function shopEntry(id: string, name: string): ShopEntry {
  return {
    shop: {
      id, seller_id: 'sel1', name, handle: null,
      property_uuid: null, lat: -1.29, lng: 36.82, created_at: '2026-06-29T00:00:00Z',
    },
    listings: [],
  };
}

function storefront(over: Partial<PublicStorefront> = {}): PublicStorefront {
  return {
    seller_id: 'sel1',
    display_name: 'Njeri',
    rating: 4.5,
    review_count: 12,
    shops: [shopEntry('shop1', 'Mama Njeri Groceries')],
    ...over,
  };
}

function profile(over: Partial<ShopProfile> = {}): ShopProfile {
  return {
    shop_id: 'shop1', seller_id: 'sel1', name: 'Mama Njeri Groceries',
    avatar_url: null, banner_url: null, hero_media: [], description: null, contact: null,
    category: 'greengrocer', property_uuid: null,
    follower_count: 4, following: false, rating: 4.5, review_count: 12,
    ...over,
  };
}

function reviewsPage(over: Partial<SellerReviewsPage> = {}): SellerReviewsPage {
  return {
    summary: { average: 4.5, count: 12 },
    items: [
      { id: 'r1', order_id: 'o1', seller_id: 'sel1', listing_id: 'l1',
        reviewer_uuid: 'u1', rating: 5, body: 'Great produce', created_at: '2026-06-28T00:00:00Z' },
      { id: 'r2', order_id: 'o2', seller_id: 'sel1', listing_id: 'l2',
        reviewer_uuid: 'u2', rating: 4, body: null, created_at: '2026-06-27T00:00:00Z' },
    ],
    next_cursor: null,
    ...over,
  };
}

function renderIt(props: Partial<React.ComponentProps<typeof Storefront>> = {}) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <Storefront
          session={SESSION}
          entry={{ sellerId: 'sel1' }}
          {...props}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  mockStorefront.mockResolvedValue(storefront());
  mockStorefrontByHandle.mockResolvedValue(storefront());
  mockProfile.mockResolvedValue(profile());
  mockReviews.mockResolvedValue(reviewsPage());
  vi.mocked(postShopHeartbeat).mockResolvedValue(undefined as never);
  mockHours.mockImplementation(async (_s, shopId) => publicHours({ shop_id: shopId }));
  mockItems.mockImplementation(async (_s, shopId) => ({ shop_id: shopId, ...page('items', [publicItem({ shop_id: shopId })]) }));
  mockBasket.mockImplementation(async (_s, shopId) => basket([], { shop_id: shopId }));
  vi.mocked(ops.getCatalogueCategories).mockResolvedValue({ categories: [] });
});

describe('Storefront — resolution & entry', () => {
  it('by-sellerId entry: calls getPublicStorefront (not the handle variant)', async () => {
    renderIt({ entry: { sellerId: 'sel1' } });
    await waitFor(() => expect(mockStorefront).toHaveBeenCalledWith(SESSION, 'sel1'));
    expect(mockStorefrontByHandle).not.toHaveBeenCalled();
  });

  it('by-handle entry: calls getPublicStorefrontByHandle with a lowercased handle', async () => {
    renderIt({ entry: { handle: 'Mama-Njeri' } });
    // The hook lowers the key so mixed-case URLs share cache; the query fn receives the same.
    await waitFor(() => expect(mockStorefrontByHandle).toHaveBeenCalledWith(SESSION, 'mama-njeri'));
    expect(mockStorefront).not.toHaveBeenCalled();
  });

  it('renders the loading skeleton before data resolves', () => {
    // A promise that never resolves so we can inspect the pending state.
    mockStorefront.mockReturnValue(new Promise(() => {}));
    renderIt();
    expect(screen.getByTestId('storefront-loading')).toBeInTheDocument();
  });

  it('renders an error state when the fetch fails', async () => {
    // useStorefront sets retry: 1 (hook-level, wins over the client default), so a persistent
    // failure needs both attempts to reject before React Query surfaces `isError`.
    mockStorefront.mockRejectedValue(new Error('boom'));
    renderIt();
    await waitFor(
      () => expect(screen.getByTestId('storefront-error')).toBeInTheDocument(),
      { timeout: 3000 },
    );
    expect(mockStorefront).toHaveBeenCalledTimes(2);
  });
});

describe('Storefront — identity header', () => {
  it('shows the shop name, category badge, rating and follower count once profile lands', async () => {
    renderIt();
    await waitFor(() => expect(screen.getByTestId('storefront-name')).toHaveTextContent('Mama Njeri Groceries'));
    // Rating aggregate from the storefront DTO.
    expect(screen.getByTestId('storefront-rating').textContent).toMatch(/4\.5.*12 reviews/);
    // Category + followers wait on the lazy profile fetch.
    await waitFor(() => expect(screen.getByTestId('storefront-category')).toHaveTextContent(/greengrocer/i));
    await waitFor(() => expect(screen.getByTestId('storefront-followers').textContent).toMatch(/4 followers/));
    // The identity is laid over the hero.
    expect(within(screen.getByTestId('storefront-hero')).getByTestId('storefront-header')).toBeInTheDocument();
  });

  it('shows "No ratings yet" when the seller is unrated', async () => {
    mockStorefront.mockResolvedValue(storefront({ rating: null, review_count: 0 }));
    renderIt();
    await waitFor(() => expect(screen.getByTestId('storefront-rating')).toHaveTextContent(/No ratings yet/));
  });

  it('one review / one follower: singular labels', async () => {
    mockStorefront.mockResolvedValue(storefront({ rating: 5, review_count: 1 }));
    mockProfile.mockResolvedValue(profile({ follower_count: 1 }));
    renderIt();
    await waitFor(() => expect(screen.getByTestId('storefront-rating')).toHaveTextContent(/5\.0 · 1 review$/));
    await waitFor(() => expect(screen.getByTestId('storefront-followers')).toHaveTextContent(/^1 follower$/));
  });

  it('the open-now pill is the public hours’ answer', async () => {
    renderIt();
    expect(await screen.findByTestId('storefront-open')).toHaveTextContent('Open now');
  });

  it('the profile description is shown when published', async () => {
    mockProfile.mockResolvedValue(profile({ description: 'Fresh from Kiambu every morning.' }));
    renderIt();
    expect(await screen.findByTestId('storefront-description')).toHaveTextContent('Fresh from Kiambu every morning.');
  });
});

describe('Storefront — hero', () => {
  it('no hero media and no banner: a plain tinted band', async () => {
    renderIt();
    await screen.findByTestId('storefront-category');
    const hero = screen.getByTestId('storefront-hero');
    expect(hero).toHaveClass('st-hero--plain');
    expect(within(hero).queryAllByTestId('storefront-hero-slide')).toHaveLength(0);
  });

  it('no hero media: the banner is the single slide', async () => {
    mockProfile.mockResolvedValue(profile({ banner_url: '/uploads/trade/images/banner.jpg', hero_media: [] }));
    renderIt();
    await waitFor(() => expect(screen.getAllByTestId('storefront-hero-slide')).toHaveLength(1));
    const slide = screen.getByTestId('storefront-hero-slide');
    expect(slide).toHaveAttribute('data-kind', 'image');
    expect(slide.querySelector('img')?.getAttribute('src')).toContain('/uploads/trade/images/banner.jpg');
    expect(screen.queryByTestId('storefront-hero-pause')).not.toBeInTheDocument();
  });

  it('an older profile answer without hero_media still falls back to the banner', async () => {
    const old = profile({ banner_url: '/uploads/trade/images/banner.jpg' }) as Partial<ShopProfile>;
    delete old.hero_media;
    mockProfile.mockResolvedValue(old as ShopProfile);
    renderIt();
    await waitFor(() => expect(screen.getAllByTestId('storefront-hero-slide')).toHaveLength(1));
    expect(screen.getByTestId('storefront-hero-slide').querySelector('img')?.getAttribute('src')).toContain('banner.jpg');
  });

  it('hero_media slides (an image and a video) replace the banner, in order, with carousel controls', async () => {
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockImplementation(() => Promise.resolve());
    vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => undefined);
    mockProfile.mockResolvedValue(profile({
      banner_url: '/uploads/trade/images/banner.jpg',
      hero_media: [
        { kind: 'image', url: '/uploads/trade/images/mangoes.jpg', alt: 'Mangoes' },
        { kind: 'video', url: '/uploads/trade/videos/stall.mp4', alt: 'The stall' },
      ],
    }));
    renderIt();
    await waitFor(() => expect(screen.getAllByTestId('storefront-hero-slide')).toHaveLength(2));
    const slides = screen.getAllByTestId('storefront-hero-slide');
    expect(slides.map((s) => s.getAttribute('data-kind'))).toEqual(['image', 'video']);
    expect(slides[0]).toHaveAttribute('data-active', 'true');
    expect(slides[1].querySelector('video')?.getAttribute('src')).toContain('/uploads/trade/videos/stall.mp4');
    expect(document.body.innerHTML).not.toContain('banner.jpg');
    expect(screen.getAllByTestId('storefront-hero-dot')).toHaveLength(2);
    expect(screen.getByTestId('storefront-hero-pause')).toBeInTheDocument();
    vi.restoreAllMocks();
  });
});

describe('Storefront — follow toggle', () => {
  it('renders the Follow button once profile loads (with a session)', async () => {
    renderIt();
    await waitFor(() => expect(screen.getByTestId('storefront-follow')).toHaveTextContent(/Follow/));
    // Not yet "Following".
    expect(screen.getByTestId('storefront-follow').getAttribute('aria-pressed')).toBe('false');
  });

  it('does NOT render the Follow button when there is no session (anonymous view)', async () => {
    renderIt({ session: null });
    // Storefront fetch is gated on session too — without it nothing is asked. Verify no follow button leaked.
    expect(screen.queryByTestId('storefront-follow')).toBeNull();
    expect(mockStorefront).not.toHaveBeenCalled();
    expect(mockHours).not.toHaveBeenCalled();
  });

  it('optimistically flips to Following + bumps count before the server responds', async () => {
    // The mutation is held pending so we can observe the OPTIMISTIC state.
    let resolveToggle!: (v: { shop_id: string; following: boolean; follower_count: number }) => void;
    mockToggleFollow.mockReturnValue(new Promise((r) => { resolveToggle = r; }));

    renderIt();
    await waitFor(() => expect(screen.getByTestId('storefront-follow')).toBeInTheDocument());
    // Baseline: 4 followers, not following.
    expect(screen.getByTestId('storefront-followers').textContent).toMatch(/4 followers/);

    fireEvent.click(screen.getByTestId('storefront-follow'));
    // Optimistic: 5 followers + label flips before the promise resolves.
    await waitFor(() => expect(screen.getByTestId('storefront-followers').textContent).toMatch(/5 followers/));
    expect(screen.getByTestId('storefront-follow')).toHaveTextContent(/Following/);

    // Server confirms with its own numbers (which may differ — here 6 to prove server wins).
    resolveToggle({ shop_id: 'shop1', following: true, follower_count: 6 });
    await waitFor(() => expect(screen.getByTestId('storefront-followers').textContent).toMatch(/6 followers/));
  });

  it('rolls back the optimistic flip on server error', async () => {
    mockToggleFollow.mockRejectedValue(new Error('nope'));
    renderIt();
    await waitFor(() => expect(screen.getByTestId('storefront-follow')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('storefront-follow'));
    // After the rejection settles, the count is back to 4 and the label is Follow again.
    await waitFor(() => expect(screen.getByTestId('storefront-follow')).toHaveTextContent(/Follow$/));
    expect(screen.getByTestId('storefront-followers').textContent).toMatch(/4 followers/);
  });
});

describe('Storefront — the Shop tab', () => {
  it('the shop’s items and basket are not asked for until its public hours have answered', async () => {
    mockHours.mockReturnValue(new Promise(() => undefined));
    renderIt();
    await waitFor(() => expect(mockHours).toHaveBeenCalledWith(SESSION, 'shop1'));
    expect(screen.getByRole('tabpanel')).toHaveTextContent('Loading the shop…');
    expect(screen.queryByTestId('shop-ordering')).not.toBeInTheDocument();
    expect(mockItems).not.toHaveBeenCalled();
    expect(mockBasket).not.toHaveBeenCalled();
  });

  it('then: the shop’s facts, its items and the “Your order” panel of THAT shop', async () => {
    renderIt();
    expect(await screen.findByTestId('shop-ordering')).toBeInTheDocument();
    expect(screen.getByTestId('shop-hours')).toBeInTheDocument();
    expect(await screen.findByTestId('shop-item')).toHaveTextContent('T-shirt');
    expect(await screen.findByTestId('basket-empty')).toBeInTheDocument();
    expect(mockItems).toHaveBeenCalledWith(SESSION, 'shop1', { category: undefined, limit: 50, cursor: undefined });
    expect(mockBasket).toHaveBeenCalledWith(SESSION, 'shop1');
    expect(screen.getByTestId('storefront-tab-shop')).toHaveAttribute('aria-selected', 'true');
  });

  it('an unknown shop (404 not-found on the hours): the refusal in place — neither the items nor a basket are asked for', async () => {
    mockHours.mockRejectedValue(opsRefusal(404, 'not-found'));
    renderIt();
    const alert = await screen.findByTestId('ops-refusal');
    expect(alert).toHaveAttribute('data-code', 'not-found');
    expect(alert).toHaveTextContent('This shop’s items cannot be shown.');
    expect(alert).toHaveTextContent('Nothing to show here.');
    expect(screen.queryByTestId('shop-hours')).not.toBeInTheDocument();
    expect(screen.queryByTestId('shop-items')).not.toBeInTheDocument();
    expect(screen.queryByTestId('basket')).not.toBeInTheDocument();
    expect(mockItems).not.toHaveBeenCalled();
    expect(mockBasket).not.toHaveBeenCalled();
  });

  it('a business with no shop open to customers says so, and asks for nothing of a shop', async () => {
    mockStorefront.mockResolvedValue(storefront({ shops: [] }));
    renderIt();
    expect(await screen.findByTestId('storefront-catalogue-empty')).toHaveTextContent('This business has no shop open to customers.');
    expect(screen.getByTestId('storefront-name')).toHaveTextContent('Njeri');
    expect(mockProfile).not.toHaveBeenCalled();
    expect(mockHours).not.toHaveBeenCalled();
    expect(mockItems).not.toHaveBeenCalled();
  });

  it('§8.4: no likes, comments or shares on the storefront', async () => {
    renderIt();
    await screen.findByTestId('shop-item');
    expect(screen.queryByRole('button', { name: /like|comment|share/i })).toBeNull();
  });
});

describe('Storefront — branches', () => {
  const twoShops = () => storefront({ shops: [shopEntry('shop1', 'Mama Njeri Groceries'), shopEntry('shop2', 'Mama Njeri Westlands')] });

  it('one shop: no branch chips', async () => {
    renderIt();
    await screen.findByTestId('shop-ordering');
    expect(screen.queryByTestId('storefront-branches')).not.toBeInTheDocument();
  });

  it('several shops: one chip per shop, the first chosen by default, a click asks the page to change branch', async () => {
    mockStorefront.mockResolvedValue(twoShops());
    const onBranchChange = vi.fn();
    renderIt({ onBranchChange });
    const chips = await within(await screen.findByTestId('storefront-branches')).findAllByTestId('storefront-branch');
    expect(chips.map((c) => c.textContent)).toEqual(['Mama Njeri Groceries', 'Mama Njeri Westlands']);
    expect(chips.map((c) => c.getAttribute('aria-pressed'))).toEqual(['true', 'false']);
    await waitFor(() => expect(mockHours).toHaveBeenCalledWith(SESSION, 'shop1'));
    fireEvent.click(chips[1]);
    expect(onBranchChange).toHaveBeenCalledWith('shop2');
  });

  it('branchId selects that shop: its name, its profile, its hours, its items and basket', async () => {
    mockStorefront.mockResolvedValue(twoShops());
    renderIt({ branchId: 'shop2' });
    await waitFor(() => expect(screen.getByTestId('storefront-name')).toHaveTextContent('Mama Njeri Westlands'));
    const chips = screen.getAllByTestId('storefront-branch');
    expect(chips.map((c) => c.getAttribute('aria-pressed'))).toEqual(['false', 'true']);
    await screen.findByTestId('shop-item');
    expect(mockProfile).toHaveBeenCalledWith(SESSION, 'shop2');
    expect(mockHours).toHaveBeenCalledWith(SESSION, 'shop2');
    expect(mockItems).toHaveBeenCalledWith(SESSION, 'shop2', { category: undefined, limit: 50, cursor: undefined });
    expect(mockBasket).toHaveBeenCalledWith(SESSION, 'shop2');
    expect(mockHours).not.toHaveBeenCalledWith(SESSION, 'shop1');
    expect(mockBasket).not.toHaveBeenCalledWith(SESSION, 'shop1');
  });

  it('an unknown branchId falls back to the first shop', async () => {
    mockStorefront.mockResolvedValue(twoShops());
    mockProfile.mockImplementation(async (_s, id) => {
      if (id === 'no-such-shop') throw new Error('404 Shop not found');
      return profile({ shop_id: id });
    });
    renderIt({ branchId: 'no-such-shop' });
    // The unknown shop's profile is asked once more (useShopProfile retries once) before the page falls back.
    await waitFor(() => expect(screen.getByTestId('storefront-name')).toHaveTextContent('Mama Njeri Groceries'), { timeout: 5000 });
    await waitFor(() => expect(mockHours).toHaveBeenCalledWith(SESSION, 'shop1'));
    expect(screen.getAllByTestId('storefront-branch').map((c) => c.getAttribute('aria-pressed'))).toEqual(['true', 'false']);
  });
});

describe('Storefront — a branch the storefront answer does not list (nothing on sale yet)', () => {
  it("this seller's shop with an empty catalogue is still the page's shop: its hours, items and basket", async () => {
    mockStorefront.mockResolvedValue(storefront());                       // lists shop1 only
    mockProfile.mockImplementation(async (_s, id) => profile({ shop_id: id, seller_id: 'sel1', name: id === 'shop9' ? 'Mama Njeri Kilimani' : 'Mama Njeri Groceries' }));
    renderIt({ branchId: 'shop9' });
    await waitFor(() => expect(screen.getByTestId('storefront-name')).toHaveTextContent('Mama Njeri Kilimani'));
    await waitFor(() => expect(mockHours).toHaveBeenCalledWith(SESSION, 'shop9'));
    await waitFor(() => expect(mockBasket).toHaveBeenCalledWith(SESSION, 'shop9'));
    expect(mockHours).not.toHaveBeenCalledWith(SESSION, 'shop1');
  });

  it("another seller's shop named in ?branch= is never shown under this storefront: the first shop is", async () => {
    mockStorefront.mockResolvedValue(storefront());
    mockProfile.mockImplementation(async (_s, id) => profile({ shop_id: id, seller_id: id === 'foreign' ? 'someone-else' : 'sel1', name: id === 'foreign' ? 'Not This Seller' : 'Mama Njeri Groceries' }));
    renderIt({ branchId: 'foreign' });
    await waitFor(() => expect(mockHours).toHaveBeenCalledWith(SESSION, 'shop1'));
    expect(screen.getByTestId('storefront-name')).toHaveTextContent('Mama Njeri Groceries');
    expect(mockHours).not.toHaveBeenCalledWith(SESSION, 'foreign');
    expect(mockBasket).not.toHaveBeenCalledWith(SESSION, 'foreign');
    expect(document.body.textContent).not.toContain('Not This Seller');
  });
});

describe('Storefront — reviews tab', () => {
  it('does NOT fetch reviews until the buyer switches to the reviews tab', async () => {
    renderIt();
    await screen.findByTestId('shop-item');
    expect(mockReviews).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId('storefront-tab-reviews'));
    await waitFor(() => expect(mockReviews).toHaveBeenCalledTimes(1));
    expect(mockReviews.mock.calls[0][1]).toBe('sel1'); // keyed by seller_id, not shop_id
    expect(screen.getByTestId('storefront-tab-reviews')).toHaveAttribute('aria-selected', 'true');
    expect(screen.queryByTestId('shop-ordering')).not.toBeInTheDocument();
  });

  it('the Reviews tab carries the review count', async () => {
    renderIt();
    expect(await screen.findByTestId('storefront-tab-reviews')).toHaveTextContent(/^Reviews12$/);
  });

  it('renders review rows with stars + body', async () => {
    renderIt();
    await waitFor(() => expect(screen.getByTestId('storefront-tab-reviews')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('storefront-tab-reviews'));
    await waitFor(() => expect(screen.getByTestId('storefront-reviews')).toBeInTheDocument());
    const rows = screen.getAllByTestId('storefront-review');
    expect(rows).toHaveLength(2);
    expect(rows[0].textContent).toMatch(/Great produce/);
    // Star row is filled to the rating; screen-reader label carries the numeric.
    expect(rows[0].querySelector('.st-review__stars')?.getAttribute('aria-label')).toMatch(/5 out of 5/);
    // Second review has no body — rendered as stars-only.
    expect(rows[1].querySelector('.st-review__stars')?.getAttribute('aria-label')).toMatch(/4 out of 5/);
    expect(rows[1].querySelector('.st-review__body')).toBeNull();
  });

  it('shows the empty state when the seller has no reviews', async () => {
    mockReviews.mockResolvedValue({
      summary: { average: null, count: 0 }, items: [], next_cursor: null,
    });
    renderIt();
    await waitFor(() => expect(screen.getByTestId('storefront-tab-reviews')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('storefront-tab-reviews'));
    await waitFor(() => expect(screen.getByTestId('storefront-reviews-empty')).toBeInTheDocument());
  });
});

describe('Storefront — page-only', () => {
  // The Storefront always renders as a page, and there is no in-component close button — navigation is
  // handled by the parent (ShopPage's breadcrumb back to /trade, or the browser back button).
  it('does NOT render an in-component close button', async () => {
    renderIt();
    await waitFor(() => expect(screen.getByTestId('storefront')).toBeInTheDocument());
    expect(screen.queryByLabelText('Close')).toBeNull();
  });
});
