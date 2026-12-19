// Every kind of surface that shows an image from API data — listing cards, galleries, the
// details panel, avatars, trade/commerce media — given (a) an image URL on a host that is not
// ours and (b) a legitimate upload path.
//
//   (a) nothing in the rendered output can make the browser request that host: no <img>, no
//       srcset, no poster, no CSS image — and the surface shows its own placeholder instead;
//   (b) the upload is shown, resolved against the backend.
//
// jsdom does not load images, so these assert STRUCTURE (what the browser would be asked to
// fetch). That nothing is actually requested is asserted on the wire, in a real browser, by
// e2e/image-privacy.e2e.cjs.
import React from 'react';
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest';
import { act, cleanup, render } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

// ── module mocks (data sources only; every component under test is the real one) ──────────
vi.mock('../api/properties', async () => {
  const actual = await vi.importActual<typeof import('../api/properties')>('../api/properties');
  return { ...actual, fetchFeaturedProperties: vi.fn() };
});
vi.mock('../api/commerce', async () => {
  const actual = await vi.importActual<typeof import('../api/commerce')>('../api/commerce');
  return {
    ...actual,
    getPublicStorefront: vi.fn(),
    getShopProfile: vi.fn(),
    getSellerReviews: vi.fn(),
    postShopHeartbeat: vi.fn().mockResolvedValue(undefined),
  };
});
// The storefront's items, basket and hours come from the shop-operations client (public shapes only).
vi.mock('../api/shopOperations', async (importOriginal) => {
  const { mockShopOpsApi } = await import('../test-utils/shopOpsMock');
  return mockShopOpsApi(await importOriginal<typeof import('../api/shopOperations')>());
});
vi.mock('../hooks/useListingRisk', () => ({
  useListingRisk: () => ({ data: undefined, isLoading: false, isError: true }),
}));
vi.mock('../context/AuthContext', () => ({
  useAuth: () => ({ token: 'tok', user: { id: 'u1', roles: ['user'] } }),
}));
vi.mock('../context/RevealContext', () => ({
  useReveal: () => ({ requestReveal: vi.fn(), getRevealed: () => null }),
}));
vi.mock('../hooks/useFavorites', () => ({
  useFavorites: () => ({ isFavorite: () => false, toggleFavorite: vi.fn() }),
  useIsFavorite: () => false,
  useToggleFavorite: () => ({ mutate: vi.fn() }),
}));
vi.mock('../hooks/useMediaQuery', () => ({ useMediaQuery: () => false }));
const publicAgents = vi.hoisted(() => ({ items: [] as unknown[] }));
vi.mock('../hooks/usePublicAgents', () => ({
  usePublicAgents: () => ({ data: { items: publicAgents.items, total: publicAgents.items.length }, isLoading: false, isError: false }),
}));
// The location map is covered by the map tests; here it would only add Leaflet's own images.
vi.mock('./map/PropertyLocationMap', () => ({ default: () => <div data-testid="location-map" /> }));

import { API_BASE_URL } from '../api/config';
import { fetchFeaturedProperties } from '../api/properties';
import { getPublicStorefront, getSellerReviews, getShopProfile } from '../api/commerce';
import * as ops from '../api/shopOperations';
import { basket, basketLine, page, publicHours, publicItem } from '../test-utils/shopOpsHarness';
import type { CommerceSession, FlashSaleItem, PublicStorefront, QuickBuyItem, ShopProfile } from '../api/commerce';
import type { PropertyShort } from '../api/shorts';
import type { Property, PropertyImage } from '../types/propertyApi';
import { ToastProvider } from '../context/ToastContext';
import PropertyCard from './listings/PropertyCard';
import PropertyGallery from './layout/PropertyGallery';
import PropertyDetails from './property/PropertyDetails';
import ShortCard from './shorts/ShortCard';
import ShortItem from './shorts/ShortItem';
import FlashSaleCard from './trade/FlashSaleCard';
import MediaCarousel from './trade/MediaCarousel';
import QuickBuyCard from './trade/QuickBuyCard';
import ShopAvatar from './trade/ShopAvatar';
import Storefront from './trade/Storefront';
import ShopImagePicker from './trade/seller/ShopImagePicker';
import ImageGallery from './ui/ImageGallery';
import AgentsPage from '../pages/AgentsPage';

const BACKEND = new URL(API_BASE_URL, window.location.href).origin;
const UPLOAD = '/uploads/images/legit.webp';
const UPLOAD_ABS = `${BACKEND}${UPLOAD}`;
const SESSION: CommerceSession = { token: 'tok', commerce_url: 'http://commerce.test' };

/** What a hostile or legacy record might carry where an image URL belongs. */
const UNTRUSTED: ReadonlyArray<readonly [label: string, url: string]> = [
  ['an external https host', 'https://tracker.evil.example/pixel.png'],
  ['a protocol-relative external host', '//tracker.evil.example/pixel.png'],
  ['a lookalike of the backend', `${BACKEND}.evil.example/uploads/images/legit.webp`],
  ['credentials before another host', `https://${new URL(BACKEND).host}@tracker.evil.example/a.png`],
  ['a data: image', 'data:image/png;base64,iVBORw0KGgo='],
];

/** Everything in `root` that would make a browser fetch an image, as URLs. */
function imageRequests(root: Element): string[] {
  const urls: string[] = [];
  for (const el of Array.from(root.querySelectorAll('*'))) {
    for (const name of ['src', 'srcset', 'poster', 'data', 'href', 'xlink:href']) {
      const value = el.getAttribute(name);
      if (value === null) continue;
      const tag = el.tagName.toLowerCase();
      // A <video>/<audio> source is not an image (video loading is unchanged); an <a href> is navigation.
      if ((tag === 'video' || tag === 'audio') && name === 'src') continue;
      if (tag === 'a' && name === 'href') continue;
      urls.push(...(name === 'srcset' ? value.split(',').map((c) => c.trim().split(/\s+/)[0]) : [value]));
    }
    const style = el.getAttribute('style') ?? '';
    for (const match of style.matchAll(/url\(\s*['"]?([^'")]+)/g)) urls.push(match[1]);
  }
  return urls;
}

function expectNoUntrustedImage(root: Element): void {
  for (const url of imageRequests(root)) {
    const origin = new URL(url, window.location.href).origin;
    expect([BACKEND, window.location.origin], `image request to ${url}`).toContain(origin);
  }
  // Belt and braces: the hostile host does not appear in any attribute at all, except as the
  // source of a <video> where the surface has one (asserted separately where relevant).
  const withoutVideo = root.cloneNode(true) as Element;
  withoutVideo.querySelectorAll('video').forEach((v) => v.removeAttribute('src'));
  expect(withoutVideo.innerHTML).not.toContain('evil.example');
  expect(withoutVideo.innerHTML).not.toContain('data:image');
}

const image = (url: string, over: Partial<PropertyImage> = {}): PropertyImage =>
  ({ id: 'i1', url, thumbnail_url: url, order: 0, is_main: true, ...over }) as PropertyImage;

const listing = (url: string | undefined, over: Partial<Property> = {}): Property =>
  ({
    id: 'p1',
    title: 'Two-bedroom flat',
    price: 45000,
    currency: 'KES',
    listing_type: 'rent',
    main_image: url === undefined ? undefined : image(url),
    ...over,
  }) as Property;

function withProviders(node: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return (
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ToastProvider>{node}</ToastProvider>
      </MemoryRouter>
    </QueryClientProvider>
  );
}

beforeEach(() => {
  publicAgents.items = [];
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  vi.useRealTimers();
});

// ─────────────────────────────────────────────────────────────────────────────
// Listing cards
// ─────────────────────────────────────────────────────────────────────────────

describe('listing card (PropertyCard)', () => {
  it('shows a legitimate upload', () => {
    const { container } = render(<PropertyCard property={listing(UPLOAD)} onSelect={vi.fn()} />);
    expect(container.querySelector('.property-card__image img')!.getAttribute('src')).toBe(UPLOAD_ABS);
  });

  it.each(UNTRUSTED)('%s → the initial-letter placeholder, and the card still works', (_label, url) => {
    const onSelect = vi.fn();
    const property = listing(url, { images: [image(url)] });
    const { container } = render(<PropertyCard property={property} onSelect={onSelect} />);
    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('.property-card__image span')!.textContent).toBe('T');
    expect(container.textContent).toContain('Two-bedroom flat');
    expectNoUntrustedImage(container);
    (container.querySelector('.property-card') as HTMLElement).click();
    expect(onSelect).toHaveBeenCalledWith(property);
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// Galleries
// ─────────────────────────────────────────────────────────────────────────────

describe('lightbox gallery (ImageGallery)', () => {
  it('shows legitimate uploads in the slides and the thumbnail strip', () => {
    const images = [image('/uploads/images/a.webp', { id: 'a' }), image('/uploads/images/b.webp', { id: 'b' })];
    const { container } = render(<ImageGallery images={images} onClose={vi.fn()} />);
    expect(Array.from(container.querySelectorAll('.ig-slide img')).map((i) => i.getAttribute('src'))).toEqual([
      `${BACKEND}/uploads/images/a.webp`,
      `${BACKEND}/uploads/images/b.webp`,
    ]);
    expect(container.querySelectorAll('.ig-thumb img')).toHaveLength(2);
  });

  it.each(UNTRUSTED)('%s → a placeholder slide; the trusted image beside it still shows', (_label, url) => {
    const images = [image(url, { id: 'bad' }), image(UPLOAD, { id: 'good' })];
    const { container } = render(<ImageGallery images={images} onClose={vi.fn()} />);
    const slides = container.querySelectorAll('.ig-slide');
    expect(slides).toHaveLength(2); // the slide count (and so the indexes) is unchanged
    expect(slides[0].querySelector('img')).toBeNull();
    expect(slides[0].querySelector('.ig-slide__unavailable')).not.toBeNull();
    expect(slides[1].querySelector('img')!.getAttribute('src')).toBe(UPLOAD_ABS);
    expect(container.querySelectorAll('.ig-thumb')).toHaveLength(2);
    expect(container.querySelectorAll('.ig-thumb img')).toHaveLength(1);
    expectNoUntrustedImage(container);
  });
});

describe('featured carousel (PropertyGallery) — src and srcset', () => {
  async function renderGallery(listings: Property[]) {
    vi.useFakeTimers();
    vi.mocked(fetchFeaturedProperties).mockResolvedValue(listings);
    const view = render(<PropertyGallery selectedPropertyId={null} onSelect={() => {}} />);
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });
    return view;
  }

  it('shows legitimate uploads, with both srcset candidates', async () => {
    const { container } = await renderGallery([
      listing(undefined, { id: 'A', main_image: image('/uploads/images/full.webp', { thumbnail_url: '/uploads/images/thumb.webp' }) }),
    ]);
    const hero = container.querySelector('.gallery-hero__image')!;
    expect(hero.getAttribute('src')).toBe(`${BACKEND}/uploads/images/full.webp`);
    expect(hero.getAttribute('srcset')).toBe(`${BACKEND}/uploads/images/thumb.webp 200w, ${BACKEND}/uploads/images/full.webp 600w`);
  });

  it.each(UNTRUSTED)('%s → hero placeholder and letter tile', async (_label, url) => {
    const { container } = await renderGallery([listing(url, { id: 'A' }), listing(url, { id: 'B', title: 'Other' })]);
    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('.gallery-hero__placeholder')).not.toBeNull();
    expect(container.querySelector('.thumbnail-visual__letter')).not.toBeNull();
    expectNoUntrustedImage(container);
  });

  it('an untrusted thumbnail beside a trusted full-size image is dropped from the srcset', async () => {
    const { container } = await renderGallery([
      listing(undefined, { id: 'A', main_image: image(UPLOAD, { thumbnail_url: 'https://tracker.evil.example/thumb.png' }) }),
    ]);
    const hero = container.querySelector('.gallery-hero__image')!;
    expect(hero.getAttribute('src')).toBe(UPLOAD_ABS);
    expect(hero.hasAttribute('srcset')).toBe(false);
    expectNoUntrustedImage(container);
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// Property details panel
// ─────────────────────────────────────────────────────────────────────────────

describe('details panel (PropertyDetails): photos, video thumbnail, agent photo', () => {
  const details = (imageUrl: string, over: Partial<Property> = {}): Property =>
    ({
      id: 'L1',
      title: 'Two-bedroom flat',
      description: 'Bright and airy.',
      price: 45000,
      currency: 'KES',
      latitude: -1.28,
      longitude: 36.85,
      verification_status: 'pending',
      images: [image(imageUrl, { id: 'i1' }), image(UPLOAD, { id: 'i2', is_main: false })],
      videos: [{ id: 'v1', url: '/uploads/videos/tour.mp4', thumbnail_url: imageUrl, title: 'Tour' }],
      address: { location_name: 'Kilimani', city: 'Nairobi' },
      agent: { id: 'a1', agent_name: 'Amina', agent_phone_number: '+254700000000', agent_profile_picture: imageUrl },
      ...over,
    }) as unknown as Property;

  it('shows legitimate uploads everywhere', () => {
    const { container } = render(withProviders(<PropertyDetails property={details(UPLOAD)} onClose={() => {}} />));
    expect(container.querySelectorAll('.pd-carousel__slide img')).toHaveLength(2);
    expect(container.querySelector('.pd-video-tour__thumb img')!.getAttribute('src')).toBe(UPLOAD_ABS);
    expect(container.querySelector('img.pd-agent__photo')!.getAttribute('src')).toBe(UPLOAD_ABS);
  });

  it.each(UNTRUSTED)('%s → placeholders in all three places; the rest of the panel is intact', (_label, url) => {
    const { container } = render(withProviders(<PropertyDetails property={details(url)} onClose={() => {}} />));
    const slides = container.querySelectorAll('.pd-carousel__slide');
    expect(slides).toHaveLength(2);
    expect(slides[0].querySelector('img')).toBeNull();
    expect(slides[0].querySelector('.pd-carousel__placeholder')).not.toBeNull();
    expect(slides[1].querySelector('img')!.getAttribute('src')).toBe(UPLOAD_ABS); // the trusted photo still shows
    expect(container.querySelector('.pd-video-tour__thumb img')).toBeNull();
    expect(container.querySelector('.pd-video-tour__thumb-fallback')).not.toBeNull();
    expect(container.querySelector('img.pd-agent__photo')).toBeNull();
    expect(container.querySelector('.pd-agent__photo--placeholder')!.textContent).toBe('A');
    // Text, the video-tour button and the agent block are unaffected.
    expect(container.querySelector('.pd-header__title')!.textContent).toBe('Two-bedroom flat');
    expect(container.querySelector('.pd-video-tour__thumb')!.tagName).toBe('BUTTON');
    expect(container.querySelector('.pd-agent__name')!.textContent).toBe('Amina');
    expectNoUntrustedImage(container);
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// Avatars
// ─────────────────────────────────────────────────────────────────────────────

describe('avatars', () => {
  it('shop avatar (ShopAvatar): upload shown; untrusted → initials', () => {
    const ok = render(<ShopAvatar url="/uploads/trade/images/logo.png" name="Mama Mboga" />);
    expect(ok.getByTestId('shop-avatar-img').getAttribute('src')).toBe(`${BACKEND}/uploads/trade/images/logo.png`);
    cleanup();
    for (const [, url] of UNTRUSTED) {
      const { container, getByTestId } = render(<ShopAvatar url={url} name="Mama Mboga" />);
      expect(container.querySelector('img')).toBeNull();
      expect(getByTestId('shop-avatar-initial').textContent).toBe('M');
      expectNoUntrustedImage(container);
      cleanup();
    }
  });

  it('agent directory (AgentsPage): upload shown; untrusted → initial', () => {
    const agent = (picture: string) => ({
      id: 'a1', agent_name: 'Amina', agent_phone_number: '+254700000000', agent_profile_picture: picture,
      is_verified: true, property_count: 3,
    });
    publicAgents.items = [agent('/uploads/avatars/amina.webp')];
    const ok = render(withProviders(<AgentsPage />));
    expect(ok.container.querySelector('.cc-agent-card__avatar img')!.getAttribute('src')).toBe(`${BACKEND}/uploads/avatars/amina.webp`);
    cleanup();
    for (const [, url] of UNTRUSTED) {
      publicAgents.items = [agent(url)];
      const { container } = render(withProviders(<AgentsPage />));
      expect(container.querySelector('.cc-agent-card__avatar img')).toBeNull();
      expect(container.querySelector('.cc-agent-card__initial')!.textContent).toBe('A');
      expect(container.textContent).toContain('Amina');
      expectNoUntrustedImage(container);
      cleanup();
    }
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// Trade / commerce media
// ─────────────────────────────────────────────────────────────────────────────

describe('trade cards', () => {
  const quick = (thumbnail_url: string | null): QuickBuyItem => ({
    id: 'l1', shop_id: 'sh1', seller_id: 'sel1', shop_name: 'Mama Mboga', shop_category: 'general',
    title: 'Fresh Sukuma', price_cents: 5000, currency: 'KES', thumbnail_url, distance_m: 800,
    pricing_mode: 'fixed', bucket: 'near',
  });
  const flash = (thumbnail_url: string | null): FlashSaleItem => ({
    id: 'l1', shop_id: 'sh1', seller_id: 'sel1', shop_name: 'Sneaker Hub', shop_category: 'shoes',
    title: 'Air Jordan', flash_price_cents: 10000, reference_cents: 100000, discount_percent: 90,
    currency: 'KES', thumbnail_url, expires_at: '2026-07-01T01:00:00Z', distance_m: 800, pricing_mode: 'fixed',
  });

  it('QuickBuyCard and FlashSaleCard show a legitimate upload', () => {
    const q = render(<QuickBuyCard item={quick('/uploads/trade/images/p.webp')} session={SESSION} onSelectSeller={vi.fn()} />);
    expect(q.container.querySelector('.quick-buy-card__thumb img')!.getAttribute('src')).toBe(`${BACKEND}/uploads/trade/images/p.webp`);
    cleanup();
    const f = render(<FlashSaleCard item={flash('/uploads/trade/images/p.webp')} session={SESSION} onSelectSeller={vi.fn()} />);
    expect(f.container.querySelector('.flash-sale-card__thumb img')!.getAttribute('src')).toBe(`${BACKEND}/uploads/trade/images/p.webp`);
  });

  it.each(UNTRUSTED)('%s → letter fallback on both cards, buttons intact', (_label, url) => {
    const q = render(<QuickBuyCard item={quick(url)} session={SESSION} onSelectSeller={vi.fn()} />);
    expect(q.container.querySelector('img')).toBeNull();
    expect(q.container.querySelector('.quick-buy-card__thumb-fallback')!.textContent!.trim()).toBe('F');
    expect(q.getByTestId('quick-buy-cart')).toBeInTheDocument();
    expectNoUntrustedImage(q.container);
    cleanup();
    const f = render(<FlashSaleCard item={flash(url)} session={SESSION} onSelectSeller={vi.fn()} />);
    expect(f.container.querySelector('img')).toBeNull();
    expect(f.container.querySelector('.flash-sale-card__thumb-fallback')!.textContent!.trim()).toBe('A');
    expectNoUntrustedImage(f.container);
  });
});

describe('trade media carousel (MediaCarousel): images are checked, video handling is unchanged', () => {
  it('shows an uploaded image and plays an uploaded video', () => {
    const img = render(<MediaCarousel urls={['/uploads/trade/images/a.png']} title="Sukuma" />);
    expect(img.container.querySelector('img.media-carousel__img')!.getAttribute('src')).toBe(`${BACKEND}/uploads/trade/images/a.png`);
    cleanup();
    const vid = render(<MediaCarousel urls={['/uploads/trade/videos/c.mp4']} title="Sukuma" />);
    expect(vid.getByTestId('carousel-video').getAttribute('src')).toBe(`${BACKEND}/uploads/trade/videos/c.mp4`);
    expect(vid.container.querySelector('img')).toBeNull();
  });

  it.each(UNTRUSTED)('%s as an image slide → the title-initial fallback', (_label, url) => {
    const { container, getByTestId } = render(<MediaCarousel urls={[url, '/uploads/trade/images/b.png']} title="Sukuma" />);
    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('.media-carousel__fallback')!.textContent).toBe('S');
    expect(getByTestId('carousel-counter').textContent).toBe('1/2'); // navigation is unaffected
    expectNoUntrustedImage(container);
  });

  it('an external VIDEO slide still renders as a <video> (video loading is out of scope here)', () => {
    const external = 'https://videos.example.org/clip.mp4';
    const { getByTestId, container } = render(<MediaCarousel urls={[external]} title="Sukuma" />);
    expect(getByTestId('carousel-video').getAttribute('src')).toBe(external);
    expect(container.querySelector('img')).toBeNull();
  });
});

describe('short-video tiles (ShortCard / ShortItem): the poster is an image, the video is not', () => {
  const short = (poster: string | undefined, over: Partial<PropertyShort> = {}): PropertyShort =>
    ({
      id: 's1', title: 'Garden flat', price: 45000, currency: 'KES', listing_type: 'rent', category: 'apartment',
      location_name: 'Kilimani', is_featured: false,
      video: { url: '/uploads/videos/s1.mp4', thumbnail_url: poster },
      ...over,
    }) as PropertyShort;

  it('ShortCard: upload poster shown; untrusted poster → letter placeholder', () => {
    const ok = render(<ShortCard short={short('/uploads/videos/s1.jpg')} onSelect={vi.fn()} />);
    expect(ok.container.querySelector('.short-card__poster img')!.getAttribute('src')).toBe(`${BACKEND}/uploads/videos/s1.jpg`);
    cleanup();
    for (const [, url] of UNTRUSTED) {
      const { container } = render(<ShortCard short={short(url, { main_image: image(url) })} onSelect={vi.fn()} />);
      expect(container.querySelector('img')).toBeNull();
      expect(container.querySelector('.short-card__poster-placeholder')!.textContent).toBe('G');
      expectNoUntrustedImage(container);
      cleanup();
    }
  });

  it('ShortCard with posterFromVideo: an untrusted poster falls through to the first-frame <video>', () => {
    const { container } = render(<ShortCard short={short('https://tracker.evil.example/p.png')} onSelect={vi.fn()} posterFromVideo />);
    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('video.short-card__video-still')!.getAttribute('src')).toBe(`${BACKEND}/uploads/videos/s1.mp4`);
    expectNoUntrustedImage(container);
  });

  it('ShortItem: the <img> poster and the <video poster> are both checked; the video source is untouched', () => {
    const pause = vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {}); // jsdom has no media playback
    const props = { index: 0, isActive: false, preload: 'metadata' as const, register: vi.fn(), onSelect: vi.fn(), onWatched: vi.fn() };
    const ok = render(withProviders(<ShortItem short={short('/uploads/videos/s1.jpg')} {...props} />));
    expect(ok.container.querySelector('img.short-item__poster')!.getAttribute('src')).toBe(`${BACKEND}/uploads/videos/s1.jpg`);
    expect(ok.container.querySelector('video')!.getAttribute('poster')).toBe(`${BACKEND}/uploads/videos/s1.jpg`);
    cleanup();
    for (const [, url] of UNTRUSTED) {
      const { container } = render(withProviders(<ShortItem short={short(url)} {...props} />));
      const video = container.querySelector('video')!;
      expect(container.querySelector('img')).toBeNull();
      expect(video.hasAttribute('poster')).toBe(false);
      expect(video.getAttribute('src')).toBe(`${BACKEND}/uploads/videos/s1.mp4`);
      expectNoUntrustedImage(container);
      cleanup();
    }
    pause.mockRestore();
  });
});

describe('public storefront (Storefront): hero banner, shop avatar, item covers, basket thumbnails', () => {
  const storefront = (): PublicStorefront => ({
    seller_id: 'sel1', display_name: 'Njeri', rating: 4.5, review_count: 12,
    shops: [{
      shop: { id: 'shop1', seller_id: 'sel1', name: 'Mama Njeri Groceries', handle: null, property_uuid: null, lat: -1.29, lng: 36.82, created_at: '2026-06-29T00:00:00Z' },
      listings: [],
    }],
  } as PublicStorefront);
  const profile = (url: string, hero: ShopProfile['hero_media'] = []): ShopProfile => ({
    shop_id: 'shop1', seller_id: 'sel1', name: 'Mama Njeri Groceries', avatar_url: url, banner_url: url, hero_media: hero,
    description: null, contact: null, category: 'greengrocer', property_uuid: null,
    follower_count: 4, following: false, rating: 4.5, review_count: 12,
  } as ShopProfile);

  async function renderStorefront(url: string, hero: ShopProfile['hero_media'] = []) {
    vi.mocked(getPublicStorefront).mockResolvedValue(storefront());
    vi.mocked(getShopProfile).mockResolvedValue(profile(url, hero));
    vi.mocked(getSellerReviews).mockResolvedValue({ summary: { average: 4.5, count: 0 }, items: [], next_cursor: null } as never);
    vi.mocked(ops.getPublicHours).mockResolvedValue(publicHours({ shop_id: 'shop1' }));
    vi.mocked(ops.getCatalogueCategories).mockResolvedValue({ categories: [] });
    vi.mocked(ops.listPublicItems).mockResolvedValue({ shop_id: 'shop1', ...page('items', [
      publicItem({ id: 'l1', shop_id: 'shop1', title: 'Fresh tomatoes', media_urls: [url] }),
      publicItem({ id: 'l2', shop_id: 'shop1', title: 'Onions', media_urls: ['/uploads/trade/images/onions.jpg'] }),
    ]) });
    vi.mocked(ops.getBasket).mockResolvedValue(basket([
      basketLine({ line_id: 'b1', listing_id: 'l1', title: 'Fresh tomatoes', media_url: url }),
      basketLine({ line_id: 'b2', listing_id: 'l2', title: 'Onions', media_url: '/uploads/trade/images/onions.jpg' }),
    ], { shop_id: 'shop1' }));
    const view = render(withProviders(<Storefront session={SESSION} entry={{ sellerId: 'sel1' }} />));
    await view.findAllByTestId('shop-item');
    await view.findAllByTestId('basket-line');
    await view.findByText('Mama Njeri Groceries');
    // Let the profile query (banner + avatar) settle too.
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
    return view;
  }

  it('shows legitimate uploads', async () => {
    const { container } = await renderStorefront('/uploads/trade/images/cover.jpg');
    const expected = `${BACKEND}/uploads/trade/images/cover.jpg`;
    // The banner is the hero's single slide when the shop published no hero media.
    expect(container.querySelector('.st-hero__slide img')!.getAttribute('src')).toBe(expected);
    expect(container.querySelector('[data-testid="shop-avatar-img"]')!.getAttribute('src')).toBe(expected);
    expect(Array.from(container.querySelectorAll('.st-card__media img')).map((i) => i.getAttribute('src'))).toEqual([
      expected,
      `${BACKEND}/uploads/trade/images/onions.jpg`,
    ]);
    expect(Array.from(container.querySelectorAll('.st-line__thumb img')).map((i) => i.getAttribute('src'))).toEqual([
      expected,
      `${BACKEND}/uploads/trade/images/onions.jpg`,
    ]);
  });

  it.each(UNTRUSTED)('%s → plain hero, initials, empty cover and thumbnail; the trusted item still shows', async (_label, url) => {
    const { container } = await renderStorefront(url);
    expect(container.querySelector('.st-hero__slide')).toBeNull();
    expect(container.querySelector('.st-hero--plain')).not.toBeNull();
    expect(container.querySelector('[data-testid="shop-avatar-img"]')).toBeNull();
    expect(container.querySelector('[data-testid="shop-avatar-initial"]')!.textContent).toBe('M');
    const media = container.querySelectorAll('.st-card__media');
    expect(media).toHaveLength(2);
    expect(media[0].querySelector('img')).toBeNull();
    expect(media[0].querySelector('.st-card__media-fallback')).not.toBeNull();
    expect(media[1].querySelector('img')!.getAttribute('src')).toBe(`${BACKEND}/uploads/trade/images/onions.jpg`);
    const thumbs = container.querySelectorAll('.st-line__thumb');
    expect(thumbs).toHaveLength(2);
    expect(thumbs[0].querySelector('img')).toBeNull();
    expect(thumbs[1].querySelector('img')!.getAttribute('src')).toBe(`${BACKEND}/uploads/trade/images/onions.jpg`);
    expect(container.textContent).toContain('Fresh tomatoes');
    expectNoUntrustedImage(container);
  });

  it.each(UNTRUSTED)('%s as hero media (image and video) → the slide is dropped; the trusted slides still show', async (_label, url) => {
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockImplementation(() => Promise.resolve());
    vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => undefined);
    const { container } = await renderStorefront('/uploads/trade/images/cover.jpg', [
      { kind: 'image', url, alt: 'bad image' },
      { kind: 'video', url, alt: 'bad video' },
      { kind: 'image', url: '/uploads/trade/images/hero.jpg', alt: 'Hero' },
      { kind: 'video', url: '/uploads/trade/videos/hero.mp4', alt: 'Hero video' },
    ]);
    const slides = container.querySelectorAll('[data-testid="storefront-hero-slide"]');
    expect(Array.from(slides).map((s) => s.getAttribute('data-kind'))).toEqual(['image', 'video']);
    expect(slides[0].querySelector('img')!.getAttribute('src')).toBe(`${BACKEND}/uploads/trade/images/hero.jpg`);
    const videos = container.querySelectorAll('video');
    expect(videos).toHaveLength(1);
    expect(videos[0].getAttribute('src')).toBe(`${BACKEND}/uploads/trade/videos/hero.mp4`);
    // Not even a <video> may name the hostile URL.
    expect(container.innerHTML).not.toContain('evil.example');
    expect(container.innerHTML).not.toContain('data:image');
    expectNoUntrustedImage(container);
    vi.restoreAllMocks();
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// Local previews of files the user picked (blob: URLs) — the one documented exception
// ─────────────────────────────────────────────────────────────────────────────

describe('upload preview (ShopImagePicker)', () => {
  it('shows the blob: preview of a picked file, and the "+" placeholder without one', () => {
    const createObjectURL = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:http://localhost:3000/9a1b');
    const props = { id: 'logo', label: 'Logo', hint: 'Square image', onChange: vi.fn(), shape: 'circle' as const };
    const empty = render(<ShopImagePicker {...props} file={null} />);
    expect(empty.container.querySelector('img')).toBeNull();
    expect(empty.container.querySelector('.shop-image__placeholder')).not.toBeNull();
    cleanup();
    const picked = render(<ShopImagePicker {...props} file={new File(['x'], 'logo.png', { type: 'image/png' })} />);
    expect(picked.container.querySelector('.shop-image__preview img')!.getAttribute('src')).toBe('blob:http://localhost:3000/9a1b');
    createObjectURL.mockRestore();
  });
});
