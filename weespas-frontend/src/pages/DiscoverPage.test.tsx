// M11 / WP-C11 — the Discover page on Commerce's public discovery contract. SYNTHETIC cards; the contract client is
// handed in (component test — not a browser test).
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import type { CommerceSession } from '../api/commerce';
import type { ComparedShop, DiscoveryCard, discoveryApi } from '../api/discovery';
import { Discover } from './DiscoverPage';

const session: CommerceSession = { token: 't', commerce_url: 'http://commerce.test' };
const card = (id: string, biz: string, linked: boolean, rated = false): DiscoveryCard => ({
  shop_id: id, business_id: biz, trading_name: `Business ${biz}`, name: `Shop ${id}`, shop_category: 'butchery', description: null,
  media: { avatar_url: null, banner_url: null }, location: { status: 'mapped', lat: -1.29, lng: 36.785, basis: 'shop_published_point' },
  building: linked ? { wsp_id: 'wsp:building:01J0C11TEST0000000000000A1', floor: 'G', unit: '1', shop_number: null, entrance: null, wayfinding: null } : null,
  neighbourhood: { slug: 'kilimani', name: 'Kilimani' },
  rating: rated ? { average: 4.5, count: 2, available: true, basis: 'verified_purchase', scope: 'seller' } : { average: null, count: 0, available: true, basis: 'verified_purchase', scope: 'seller' },
});

function fakeApi() {
  const shops = vi.fn(async (_s: CommerceSession, f: Record<string, string | undefined>) => ({
    shops: f.neighbourhood === 'kilimani' && f.shop_category === 'butchery' ? [card('a', 'x', true, true), card('b', 'y', false)] : [card('c', 'z', false)],
    next_cursor: null,
  }));
  const compare = vi.fn(async (_s: CommerceSession, ids: string[]) => ({
    shops: ids.map((id) => ({ ...card(id, 'x', id === 'a', id === 'a'), hours: { state: 'open', open_now: true, next_change_at: null },
      fulfilment: { collection_offered: true, delivery_offered: false },
      catalogue: { published_items: 1, product_categories: ['meat-fish'], price_range_cents: { min: 12345, max: 12345 }, currency: 'KES' } }) as ComparedShop),
  }));
  return {
    neighbourhoods: vi.fn(async () => ({ neighbourhoods: [{ slug: 'kilimani', name: 'Kilimani' }], neighbourhood_basis: 'rectangle',
      wards: { available: false, reason: 'no admitted ward boundary' } })),
    shops, compare, products: vi.fn(async () => ({ products: [], next_cursor: null })),
  } as unknown as typeof discoveryApi & { shops: typeof shops; compare: typeof compare };
}

describe('Discover', () => {
  it('"butchers in Kilimani": filters, cards that enter the existing shop page, verified rating, compare', async () => {
    const api = fakeApi();
    render(<MemoryRouter><Discover session={session} api={api} categories={async () => ({ categories: [{ slug: 'meat-fish', name: 'Meat and fish', kind: 'product' }] })} /></MemoryRouter>);
    await screen.findAllByTestId('discover-shop');
    expect(screen.getByTestId('discover-area-note')).toHaveTextContent('not official wards');
    expect(screen.getByTestId('discover-area-note')).toHaveTextContent('Official ward filtering is unavailable');
    await screen.findByRole('option', { name: 'Kilimani' });
    await userEvent.selectOptions(screen.getByTestId('discover-shop-category'), 'butchery');
    await userEvent.selectOptions(screen.getByTestId('discover-neighbourhood'), 'kilimani');
    await userEvent.click(screen.getByTestId('discover-search'));
    await waitFor(() => expect(screen.getAllByTestId('discover-shop').map((e) => e.dataset.shop)).toEqual(['a', 'b']));
    expect(api.shops).toHaveBeenLastCalledWith(session, { shop_category: 'butchery', neighbourhood: 'kilimani' });
    const [a, b] = screen.getAllByTestId('discover-shop');
    expect(within(a).getByTestId('discover-rating')).toHaveTextContent('4.5 ★ · 2 verified purchases');
    expect(within(b).getByTestId('discover-rating')).toHaveTextContent('No verified ratings yet');
    expect(a).toHaveTextContent('In a building of the 3D city');
    expect(b).toHaveTextContent('Not linked to a building');
    expect(within(a).getByTestId('discover-open')).toHaveAttribute('href', '/trade/shops/a');
    await userEvent.click(within(a).getByTestId('discover-compare-toggle'));
    await userEvent.click(within(b).getByTestId('discover-compare-toggle'));
    await userEvent.click(screen.getByTestId('discover-compare-run'));
    const table = await screen.findByTestId('discover-compare-table');
    expect(api.compare).toHaveBeenCalledWith(session, ['a', 'b']);
    expect(table).toHaveTextContent('KES 123.45');
  });
});

describe('ratingText', () => {
  it('unavailable ratings are never shown as "none"', async () => {
    const { ratingText } = await import('../api/discovery');
    expect(ratingText({ average: null, count: null, available: false, basis: 'verified_purchase', scope: 'seller' })).toBe('Ratings unavailable');
    expect(ratingText({ average: null, count: 0, available: true, basis: 'verified_purchase', scope: 'seller' })).toBe('No verified ratings yet');
  });
});
