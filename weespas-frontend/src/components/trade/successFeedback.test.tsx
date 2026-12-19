// Success feedback in the trade UI plays ONLY after the server has confirmed the action
// (data-feedback="success" — styles/interactions.css). Each test holds the request in flight and
// checks three moments: while pending (busy, no feedback), after it resolves (feedback), and after
// it fails (never any feedback).
import React from 'react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

vi.mock('../../api/commerce', async () => {
  const actual = await vi.importActual<typeof import('../../api/commerce')>('../../api/commerce');
  return {
    ...actual,
    openOrder: vi.fn(),
    toggleSave: vi.fn(),
    getPublicStorefront: vi.fn(),
    getPublicStorefrontByHandle: vi.fn(),
    getShopProfile: vi.fn(),
    toggleShopFollow: vi.fn(),
    getSellerReviews: vi.fn(),
  };
});

import {
  openOrder, toggleSave, getPublicStorefront, getShopProfile, toggleShopFollow, getSellerReviews,
  type CommerceSession, type FeedItem, type FlashSaleItem, type OrderOut, type QuickBuyItem,
} from '../../api/commerce';
import QuickBuyCard from './QuickBuyCard';
import FlashSaleCard from './FlashSaleCard';
import ProductCard from './ProductCard';
import Storefront from './Storefront';

const mockOpenOrder = vi.mocked(openOrder);
const mockToggleSave = vi.mocked(toggleSave);
const mockStorefront = vi.mocked(getPublicStorefront);
const mockProfile = vi.mocked(getShopProfile);
const mockToggleFollow = vi.mocked(toggleShopFollow);
const mockReviews = vi.mocked(getSellerReviews);

const SESSION: CommerceSession = { token: 'tok', commerce_url: 'http://c' };

function held<T>() {
  let resolve: (value: T) => void = () => undefined;
  let reject: (reason: unknown) => void = () => undefined;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

const order: OrderOut = {
  id: 'o1', listing_id: 'l1', status: 'PRICE_LOCKED', pricing_mode: 'fixed',
  reference_price_cents: 5000, locked_price_cents: 5000, current_offer_cents: null,
  created_at: '2026-07-01T00:00:00Z',
};

const quickBuy: QuickBuyItem = {
  id: 'l1', shop_id: 'sh1', seller_id: 'sel1', shop_name: 'Mama Mboga', shop_category: 'general',
  title: 'Fresh Sukuma', price_cents: 5000, currency: 'KES',
  thumbnail_url: '/uploads/trade/images/p.webp', distance_m: 800, pricing_mode: 'fixed', bucket: 'near',
};

const flashSale: FlashSaleItem = {
  id: 'l1', shop_id: 'sh1', seller_id: 'sel1', shop_name: 'Sneaker Hub', shop_category: 'shoes',
  title: 'Air Jordan', flash_price_cents: 10000, reference_cents: 100000, discount_percent: 90,
  currency: 'KES', thumbnail_url: '/uploads/trade/images/p.webp', expires_at: '2026-07-01T01:00:00Z',
  distance_m: 800, pricing_mode: 'fixed',
};

const feedItem: FeedItem = {
  id: 'l1', shop_id: 's1', seller_id: 'sel1', shop_name: 'Mama Njeri', shop_avatar_url: null, shop_category: null, property_uuid: null,
  title: 'Sukuma 1 bunch', description: null, price_cents: 2000, currency: 'KES', media_urls: [],
  distance_m: 320, score: 0.5, save_count: 0, saved_by_me: false, comment_count: 0, is_short_video: false, post_kind: 'product',
  seller_rating: null, seller_review_count: 0,
  is_promoted: false, is_sponsored: false, boost_tier: null,
  created_at: '2026-06-29T10:00:00Z',
};

const withQuery = (ui: React.ReactElement) => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
};

beforeEach(() => {
  vi.clearAllMocks();
});
afterEach(() => {
  vi.resetAllMocks();
});

describe.each([
  ['quick-buy cart', 'quick-buy-cart', () => <QuickBuyCard item={quickBuy} session={SESSION} onSelectSeller={vi.fn()} />],
  ['flash-sale buy', 'flash-sale-buy', () => <FlashSaleCard item={flashSale} session={SESSION} onSelectSeller={vi.fn()} />],
])('%s', (_name, testId, ui) => {
  it('is busy — not celebrating — while the order request is in flight', async () => {
    const request = held<OrderOut>();
    mockOpenOrder.mockReturnValue(request.promise);
    render(ui());
    const button = screen.getByTestId(testId);
    expect(button).not.toHaveAttribute('aria-busy');
    expect(button).not.toHaveAttribute('data-feedback');
    expect(button).toHaveAttribute('data-icon-motion', 'cart');

    fireEvent.click(button);
    await waitFor(() => expect(button).toHaveAttribute('aria-busy', 'true'));
    expect(button).toBeDisabled();
    expect(button).not.toHaveAttribute('data-feedback');

    await act(async () => {
      request.resolve(order);
    });
    await waitFor(() => expect(button).toHaveAttribute('data-feedback', 'success'));
    expect(button).not.toHaveAttribute('aria-busy');
    expect(button).toHaveAccessibleName(/Order placed/);
  });

  it('never celebrates a failed order', async () => {
    const request = held<OrderOut>();
    mockOpenOrder.mockReturnValue(request.promise);
    render(ui());
    const button = screen.getByTestId(testId);
    fireEvent.click(button);
    await waitFor(() => expect(button).toHaveAttribute('aria-busy', 'true'));
    await act(async () => {
      request.reject(new Error('declined'));
    });
    await waitFor(() => expect(button).toHaveTextContent('Try again'));
    expect(button).not.toHaveAttribute('data-feedback');
    expect(button).not.toHaveAttribute('aria-busy');
    expect(button).toBeEnabled();
  });
});

describe('trade Save heart', () => {
  it('pops only once the server confirms the save, and exposes its state', async () => {
    const request = held<{ saved: boolean; save_count: number }>();
    mockToggleSave.mockReturnValue(request.promise as ReturnType<typeof toggleSave>);
    withQuery(<ProductCard item={feedItem} confirmed={false} session={SESSION} onSelect={vi.fn()} />);
    const button = screen.getByTestId('save-btn');
    expect(button).toHaveAttribute('aria-pressed', 'false');
    expect(button).toHaveAttribute('data-feedback-kind', 'heart');

    fireEvent.click(button);
    await waitFor(() => expect(button).toHaveAttribute('aria-busy', 'true'));
    // In flight: no pop on the gesture, state not flipped.
    expect(button).not.toHaveAttribute('data-feedback');
    expect(button.querySelector('.animate-heart')).toBeNull();
    expect(button).toHaveAttribute('aria-pressed', 'false');

    await act(async () => {
      request.resolve({ saved: true, save_count: 1 });
    });
    await waitFor(() => expect(button).toHaveAttribute('data-feedback', 'success'));
    expect(button.querySelector('.animate-heart')).not.toBeNull();
    expect(button).toHaveAttribute('aria-pressed', 'true');
    expect(button).not.toHaveAttribute('aria-busy');
  });

  it('does not pop when the save fails', async () => {
    const request = held<{ saved: boolean; save_count: number }>();
    mockToggleSave.mockReturnValue(request.promise as ReturnType<typeof toggleSave>);
    withQuery(<ProductCard item={feedItem} confirmed={false} session={SESSION} onSelect={vi.fn()} />);
    const button = screen.getByTestId('save-btn');
    fireEvent.click(button);
    await waitFor(() => expect(button).toHaveAttribute('aria-busy', 'true'));
    await act(async () => {
      request.reject(new Error('offline'));
    });
    await waitFor(() => expect(button).not.toHaveAttribute('aria-busy'));
    expect(button).not.toHaveAttribute('data-feedback');
    expect(button.querySelector('.animate-heart')).toBeNull();
    expect(button).toHaveAttribute('aria-pressed', 'false');
  });

  it('the share control carries the share motion hook', () => {
    withQuery(<ProductCard item={feedItem} confirmed={false} session={SESSION} onSelect={vi.fn()} />);
    expect(screen.getByTestId('share-btn')).toHaveAttribute('data-icon-motion', 'share');
  });
});

describe('storefront Follow', () => {
  beforeEach(() => {
    mockStorefront.mockResolvedValue({
      seller_id: 'sel1', display_name: 'Njeri', rating: 4.5, review_count: 12,
      shops: [{
        shop: { id: 'shop1', seller_id: 'sel1', name: 'Mama Njeri Groceries', handle: null, property_uuid: null, lat: -1.29, lng: 36.82, created_at: '2026-06-29T00:00:00Z' },
        listings: [],
      }],
    });
    mockProfile.mockResolvedValue({
      shop_id: 'shop1', seller_id: 'sel1', name: 'Mama Njeri Groceries', avatar_url: null, banner_url: null, hero_media: [],
      description: null, contact: null, category: 'greengrocer', property_uuid: null,
      follower_count: 4, following: false, rating: 4.5, review_count: 12,
    });
    mockReviews.mockResolvedValue({ summary: { average: 4.5, count: 12 }, items: [], next_cursor: null });
  });

  it('confirms with feedback only after the follow request resolves', async () => {
    const request = held<{ shop_id: string; following: boolean; follower_count: number }>();
    mockToggleFollow.mockReturnValue(request.promise);
    withQuery(<Storefront session={SESSION} entry={{ sellerId: 'sel1' }} />);
    const button = await screen.findByTestId('storefront-follow');
    expect(button).not.toHaveAttribute('data-feedback');

    fireEvent.click(button);
    await waitFor(() => expect(button).toHaveAttribute('aria-busy', 'true'));
    expect(button).not.toHaveAttribute('data-feedback');

    await act(async () => {
      request.resolve({ shop_id: 'shop1', following: true, follower_count: 5 });
    });
    await waitFor(() => expect(screen.getByTestId('storefront-follow')).toHaveAttribute('data-feedback', 'success'));
    expect(screen.getByTestId('storefront-follow')).toHaveAttribute('aria-pressed', 'true');
  });

  it('gives no feedback when the follow request fails', async () => {
    const request = held<{ shop_id: string; following: boolean; follower_count: number }>();
    mockToggleFollow.mockReturnValue(request.promise);
    withQuery(<Storefront session={SESSION} entry={{ sellerId: 'sel1' }} />);
    const button = await screen.findByTestId('storefront-follow');
    fireEvent.click(button);
    await waitFor(() => expect(button).toHaveAttribute('aria-busy', 'true'));
    await act(async () => {
      request.reject(new Error('offline'));
    });
    await waitFor(() => expect(screen.getByTestId('storefront-follow')).not.toHaveAttribute('aria-busy'));
    expect(screen.getByTestId('storefront-follow')).not.toHaveAttribute('data-feedback');
  });
});
