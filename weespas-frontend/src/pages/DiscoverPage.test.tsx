// M11 / WP-C11 — the Discover page on Commerce's public discovery contract. SYNTHETIC cards; the contract client is
// handed in (component test — not a browser test).
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import type { CommerceSession } from '../api/commerce';
import type { BuildingVerdict, ComparedShop, DiscoveryCard, DiscoveryProduct, ShopDetail, discoveryApi } from '../api/discovery';
import { Discover, type VerifyBuildings } from './DiscoverPage';

const session: CommerceSession = { token: 't', commerce_url: 'http://commerce.test' };
const card = (id: string, biz: string, linked: boolean, rated = false): DiscoveryCard => ({
  shop_id: id, business_id: biz, trading_name: `Business ${biz}`, name: `Shop ${id}`, shop_category: 'butchery', description: null,
  media: { avatar_url: null, banner_url: null }, location: { status: 'mapped', lat: -1.29, lng: 36.785, basis: 'shop_published_point' },
  building: linked ? { wsp_id: 'wsp:building:01J0C11TEST0000000000000A1', floor: 'G', unit: '1', shop_number: null, entrance: null, wayfinding: null } : null,
  neighbourhood: { slug: 'kilimani', name: 'Kilimani' },
  rating: rated ? { average: 4.5, count: 2, available: true, basis: 'verified_purchase', scope: 'seller' } : { average: null, count: 0, available: true, basis: 'verified_purchase', scope: 'seller' },
  provenance: { development_data: false },
});
const W = 'wsp:building:01J0C11TEST0000000000000A1';
/** The Weespas identity question, stood in: every asked identity is `state` (SYNTHETIC). */
const verdicts = (state: BuildingVerdict['state'], development = false): VerifyBuildings =>
  vi.fn(async (ids: string[]) => new Map(ids.map((w) => [w, { state, development, reason: state === 'eligible' ? 'confirmed' : 'inactive' }])));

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
    render(<MemoryRouter><Discover session={session} api={api} verifyBuildings={verdicts('eligible')} categories={async () => ({ categories: [{ slug: 'meat-fish', name: 'Meat and fish', kind: 'product' }] })} /></MemoryRouter>);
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
    await waitFor(() => expect(a).toHaveTextContent('In a building of the 3D city'));     // once Weespas confirmed the identity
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

// ----------------------------- WP-C11 (2026-12-17): the completed journey, the two taps, synthetic provenance -----------------------------
const dev = (c: DiscoveryCard, flag: boolean | null): DiscoveryCard => ({ ...c, provenance: { development_data: flag } });
const product = (id: string, shop: DiscoveryCard, flag: boolean | null, cents = 1000): DiscoveryProduct => ({
  id, shop_id: shop.shop_id, business_id: shop.business_id, title: `Item ${id}`, description: null, media_urls: [], product_category: 'meat-fish', currency: 'KES',
  pricing_mode: 'fixed', price_cents: cents, effective_price_cents: cents, in_stock: true, has_variants: false, shop, provenance: { development_data: flag } });
const detail = (c: DiscoveryCard): ShopDetail => ({ ...c, hours: { state: 'open', open_now: true, next_change_at: null }, fulfilment: { collection_offered: true, delivery_offered: false } });
const cats = async () => ({ categories: [] });

function journeyApi(over: Record<string, unknown> = {}) {
  return {
    neighbourhoods: vi.fn(async () => ({ neighbourhoods: [], neighbourhood_basis: 'rectangle', wards: { available: false, reason: 'none admitted' } })),
    shops: vi.fn(async () => ({ shops: [dev(card('a', 'x', true), true), dev(card('b', 'y', false), false), dev(card('u', 'z', false), null)], next_cursor: null })),
    products: vi.fn(async () => ({ products: [] as DiscoveryProduct[], next_cursor: null })),
    compare: vi.fn(), shop: vi.fn(async (_s: CommerceSession, id: string) => detail(dev(card(id, 'x', true), true))),
    catalogue: vi.fn(async () => ({ products: [] as DiscoveryProduct[], next_cursor: null })), productCompare: vi.fn(), buildings: vi.fn(), ...over,
  } as unknown as typeof discoveryApi & Record<string, ReturnType<typeof vi.fn>>;
}
const renderIt = (api: typeof discoveryApi, verify: VerifyBuildings = verdicts('eligible', true)) =>
  render(<MemoryRouter><Discover session={session} api={api} categories={cats} verifyBuildings={verify} /></MemoryRouter>);

describe('synthetic provenance is shown on every surface', () => {
  it('development, unknown (never shown as genuine) and genuine cards', async () => {
    renderIt(journeyApi());
    const [a, b, u] = await screen.findAllByTestId('discover-shop');
    expect(within(a).getByTestId('discover-provenance')).toHaveTextContent('Development data');
    expect(within(b).queryByTestId('discover-provenance')).toBeNull();
    expect(within(u).getByTestId('discover-provenance')).toHaveTextContent('Provenance unavailable');
  });

  it('the API client keeps the indicator from Commerce and treats an absent one as unknown', async () => {
    const { discoveryApi: real, provenanceLabel } = await import('../api/discovery');
    const body = { format: 'pe-commerce-discovery/1', next_cursor: 'c1', shops: [
      { ...card('a', 'x', false), provenance: { development_data: true, basis: 'synthetic_provenance' } },
      { ...card('b', 'y', false), provenance: undefined }, { ...card('c', 'z', false), provenance: { development_data: 'false' } }],
      products: [{ ...product('p1', card('a', 'x', false), false), shop: { ...card('a', 'x', false), provenance: { development_data: true } } },
                 { ...product('p2', card('b', 'y', false), true) }, { ...product('p3', card('b', 'y', false), null), provenance: undefined }] };
    const urls: string[] = [];
    vi.stubGlobal('fetch', vi.fn(async (url: string) => { urls.push(String(url)); return new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } }); }));
    try {
      const shops = await real.shops(session, { q: 'x' }, 'c0');
      expect(shops.shops.map((s) => s.provenance.development_data)).toEqual([true, null, null]);
      expect(shops.next_cursor).toBe('c1');
      expect(new URL(urls[0]).searchParams.toString()).toBe('q=x&limit=20&cursor=c0');
      const products = await real.products(session, {});
      // p1: a genuine listing in a DEVELOPMENT shop is development data
      expect(products.products.map((p) => p.provenance.development_data)).toEqual([true, true, null]);
      const cmp = await real.productCompare(session, ['p2', 'p1', 'p2', 'p9', 'p8', 'p7']);
      expect(new URL(urls[2]).searchParams.getAll('id')).toEqual(['p2', 'p1', 'p9', 'p8']);
      expect(cmp.products.map((p) => p.id)).toEqual(['p2', 'p1']);           // the chosen order; never a product that was not chosen
      await real.catalogue(session, 'a', 'k1');
      expect(new URL(urls[3]).searchParams.toString()).toBe('shop_id=a&limit=20&cursor=k1');
      expect([provenanceLabel({ development_data: true }), provenanceLabel({ development_data: null }), provenanceLabel(undefined), provenanceLabel({ development_data: false })])
        .toEqual(['Development data', 'Provenance unavailable', 'Provenance unavailable', null]);
    } finally { vi.unstubAllGlobals(); }
  });
});

describe('a shop is said to be in a building only when Weespas confirmed the identity at the Twin registry', () => {
  it.each([
    ['eligible', false, 'In a building of the 3D city · floor G', 'confirmed'],
    ['eligible', true, 'In a building of the 3D city (development identity)', 'confirmed'],
    ['ineligible', false, 'Building link withheld (not confirmed by the 3D city)', 'ineligible'],
    ['unverified', false, 'Building link could not be checked — withheld', 'unverified'],
  ] as const)('verdict %s (development %s) → "%s"', async (state, development, text, attr) => {
    const verify = verdicts(state, development);
    renderIt(journeyApi(), verify);
    const [a] = await screen.findAllByTestId('discover-shop');
    await waitFor(() => expect(within(a).getByTestId('discover-where')).toHaveTextContent(text));
    expect(a).toHaveAttribute('data-building', attr);
    expect(verify).toHaveBeenCalledWith([W]);
    // "Shops in this building" exists only for a confirmed identity
    expect(within(a).queryByTestId('discover-building-open') !== null).toBe(state === 'eligible');
  });

  it('without a way to ask, and when the question fails, nothing is shown as a building (fail closed)', async () => {
    const { unmount } = render(<MemoryRouter><Discover session={session} api={journeyApi()} categories={cats} /></MemoryRouter>);
    const [a] = await screen.findAllByTestId('discover-shop');
    await waitFor(() => expect(within(a).getByTestId('discover-where')).toHaveTextContent('could not be checked'));
    unmount();
    renderIt(journeyApi(), vi.fn(async () => { throw new Error('down'); }));
    const [again] = await screen.findAllByTestId('discover-shop');
    await waitFor(() => expect(within(again).getByTestId('discover-where')).toHaveTextContent('could not be checked'));
    expect(again).not.toHaveTextContent('In a building of the 3D city');
  });

  it('verifyBuildingIdentities: only an exact positive answer is eligible; every failure is unverified; a candidate id is never asked', async () => {
    const { verifyBuildingIdentities } = await import('../api/discovery');
    const W2 = 'wsp:building:01J0C11TEST0000000000000B3', W3 = 'wsp:building:01J0C11TEST0000000000000C8', CAND = 'm4cand:9a014dfc261d:c97031fbfb0c2bced71c';
    const answer = (body: unknown, status = 200) => vi.fn(async () => new Response(JSON.stringify(body), { status }));
    const good = answer({ format: 'pe-twin-identity-verdicts/1', environment: 'development', identities: [
      { wsp_id: W, state: 'eligible', reason: 'confirmed', development_data: true },
      { wsp_id: W2, state: 'ineligible', reason: 'expired', development_data: null },
      { wsp_id: W3, state: 'eligible', reason: 'confirmed' },                                   // no boolean flag: not a yes
      { wsp_id: 'wsp:building:01J0C11TEST0000000000000ZZ', state: 'eligible', reason: 'x', development_data: false }] });   // not asked
    const got = await verifyBuildingIdentities('weespas-token', [W, W2, W3, CAND, W], good as never);
    expect(Object.fromEntries(got)).toEqual({
      [W]: { state: 'eligible', development: true, reason: 'confirmed' }, [W2]: { state: 'ineligible', development: false, reason: 'expired' },
      [W3]: { state: 'unverified', development: false, reason: 'confirmed' }, [CAND]: { state: 'ineligible', development: false, reason: 'not-canonical' } });
    const [url, init] = good.mock.calls[0] as unknown as [string, RequestInit];
    expect(new URL(url, 'http://w').pathname).toMatch(/\/trade\/discovery\/identities$/);
    expect(new URL(url, 'http://w').searchParams.getAll('wsp_id')).toEqual([W, W2, W3]);
    expect((init.headers as Record<string, string>).Authorization).toBe('Bearer weespas-token');
    for (const bad of [answer({ detail: 'x' }, 503), answer({ format: 'other/1', identities: [] }), answer('text'), vi.fn(async () => { throw new TypeError('net'); })]) {
      expect((await verifyBuildingIdentities('t', [W], bad as never)).get(W)!.state).toBe('unverified');
    }
    expect((await verifyBuildingIdentities(null, [W], good as never)).get(W)!.state).toBe('unverified');       // signed out: not asked
  });

  it('a confirmed building lists every shop separately (several businesses), labelled when it is a development identity', async () => {
    const eight = Array.from({ length: 8 }, (_, i) => dev(card(`e${i}`, `biz-${i % 3}`, true), true));
    const api = journeyApi({ buildings: vi.fn(async () => ({ buildings: [{ wsp_id: W, shops: eight }] })) });
    renderIt(api);
    const [a] = await screen.findAllByTestId('discover-shop');
    await userEvent.click(await within(a).findByTestId('discover-building-open'));
    const panel = await screen.findByTestId('discover-building');
    await waitFor(() => expect(within(panel).getAllByTestId('discover-shop')).toHaveLength(8));
    expect(within(panel).getByTestId('discover-building-summary')).toHaveTextContent('8 shops of 3 businesses — each listed separately');
    expect(within(panel).getByTestId('discover-building-development')).toHaveTextContent('Development data');
    expect(new Set(within(panel).getAllByTestId('discover-shop').map((e) => e.dataset.shop)).size).toBe(8);
    expect(api.buildings).toHaveBeenCalledWith(session, [W]);
  });
});

describe('continued browsing, profile → catalogue → the shop page, product comparison', () => {
  it('"Show more" continues with the cursor, appends without duplicates, and an abandoned search never lands', async () => {
    const shops = vi.fn()
      .mockResolvedValueOnce({ shops: [card('a', 'x', false), card('b', 'y', false)], next_cursor: 'c1' })
      .mockResolvedValueOnce({ shops: [card('b', 'y', false), card('c', 'z', false)], next_cursor: null });
    renderIt(journeyApi({ shops }));
    await screen.findAllByTestId('discover-shop');
    expect(screen.getByTestId('discover-count')).toHaveTextContent('2 shown — more available');
    await userEvent.click(screen.getByTestId('discover-more'));
    await waitFor(() => expect(screen.getAllByTestId('discover-shop').map((e) => e.dataset.shop)).toEqual(['a', 'b', 'c']));
    expect(shops).toHaveBeenLastCalledWith(session, {}, 'c1');
    expect(screen.queryByTestId('discover-more')).toBeNull();
  });

  it('a page that fails keeps the list and says it is incomplete', async () => {
    const shops = vi.fn().mockResolvedValueOnce({ shops: [card('a', 'x', false)], next_cursor: 'c1' }).mockRejectedValueOnce(new Error('Discovery answered 503'));
    renderIt(journeyApi({ shops }));
    await screen.findAllByTestId('discover-shop');
    await userEvent.click(screen.getByTestId('discover-more'));
    expect(await screen.findByTestId('discover-more-error')).toHaveTextContent('the list above is incomplete');
    expect(screen.getAllByTestId('discover-shop')).toHaveLength(1);
  });

  it('a card opens the profile (hours, fulfilment, provenance) and the catalogue page by page, then the existing shop page', async () => {
    const shopA = dev(card('a', 'x', true), true);
    const catalogue = vi.fn()
      .mockResolvedValueOnce({ products: [product('i1', shopA, true), product('i2', shopA, true)], next_cursor: 'k1' })
      .mockResolvedValueOnce({ products: [product('i3', shopA, true)], next_cursor: null });
    const api = journeyApi({ catalogue });
    renderIt(api);
    const [a] = await screen.findAllByTestId('discover-shop');
    await userEvent.click(within(a).getByTestId('discover-profile-open'));
    const profile = await screen.findByTestId('discover-profile');
    await waitFor(() => expect(within(profile).getByTestId('discover-profile-hours')).toHaveTextContent('Open now · Collection: yes · Delivery: no'));
    expect(within(profile).getAllByTestId('discover-provenance')[0]).toHaveTextContent('Development data');
    await waitFor(() => expect(within(profile).getAllByTestId('discover-catalogue-item')).toHaveLength(2));
    await userEvent.click(within(profile).getByTestId('discover-catalogue-more'));
    await waitFor(() => expect(within(profile).getAllByTestId('discover-catalogue-item')).toHaveLength(3));
    expect(catalogue).toHaveBeenLastCalledWith(session, 'a', 'k1');
    expect(within(profile).getByTestId('discover-profile-enter')).toHaveAttribute('href', '/trade/shops/a');   // → catalogue, basket, checkout
    await userEvent.click(within(profile).getByTestId('discover-profile-close'));
    expect(screen.queryByTestId('discover-profile')).toBeNull();
  });

  it('products are found and up to four compared side by side; one no longer on offer is said so', async () => {
    const s1 = dev(card('a', 'x', false), true), s2 = dev(card('b', 'y', false), false);
    const items = [product('p1', s1, true, 1000), product('p2', s2, false, 2500)];
    const productCompare = vi.fn().mockResolvedValueOnce({ products: items }).mockResolvedValueOnce({ products: [items[0]] });
    renderIt(journeyApi({ products: vi.fn(async () => ({ products: items, next_cursor: null })), productCompare }));
    await userEvent.selectOptions(screen.getByTestId('discover-mode'), 'products');
    const rows = await screen.findAllByTestId('discover-product');
    expect(within(rows[0]).getByTestId('discover-provenance')).toHaveTextContent('Development data');
    expect(within(rows[1]).queryByTestId('discover-provenance')).toBeNull();
    for (const t of screen.getAllByTestId('discover-product-compare-toggle')) await userEvent.click(t);
    await userEvent.click(screen.getByTestId('discover-product-compare-run'));
    expect(productCompare).toHaveBeenCalledWith(session, ['p1', 'p2']);
    const table = await screen.findByTestId('discover-product-compare-table');
    expect(within(table).getByRole('row', { name: /^Price/ })).toHaveTextContent('KES 10');
    expect(within(table).getByRole('row', { name: /^Data/ })).toHaveTextContent('Development data');
    await userEvent.click(screen.getByTestId('discover-product-compare-run'));
    expect(await screen.findByTestId('discover-product-compare-partial')).toHaveTextContent('1 of the chosen products is no longer on offer');
    // a product leads to its shop's profile
    await userEvent.click(within(rows[1]).getByTestId('discover-product-profile'));
    expect(await screen.findByTestId('discover-profile')).toHaveAttribute('data-shop', 'b');
  });

  it('the ward filter is an honest disabled control; street exploration points to the map; loading and unavailable are said', async () => {
    let release: (v: unknown) => void = () => undefined;
    const shops = vi.fn().mockImplementationOnce(() => new Promise((r) => { release = r; })).mockRejectedValueOnce(new Error('Discovery answered 503'));
    renderIt(journeyApi({ shops }));
    expect(await screen.findByTestId('discover-loading')).toHaveTextContent('Searching');
    await waitFor(() => expect(screen.getByTestId('discover-ward')).toHaveTextContent('Unavailable'));
    expect(screen.getByTestId('discover-ward')).toBeDisabled();
    expect(screen.getByTestId('discover-street-note')).toHaveTextContent('Shops along a street');
    release({ shops: [], next_cursor: null });
    expect(await screen.findByTestId('discover-empty')).toHaveTextContent('No shop matches');
    await userEvent.click(screen.getByTestId('discover-search'));
    expect(await screen.findByTestId('discover-error')).toHaveTextContent('unavailable right now');
    expect(screen.queryByTestId('discover-empty')).toBeNull();
  });
});
