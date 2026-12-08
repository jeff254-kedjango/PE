// SellerDashboard, the M9 / WP-C9 additions: a draft / withdrawn item is said to be invisible to customers
// (the backend's catalogue status, shown — not decided here), and an item with variants links to the shop's
// Stock tab instead of offering the per-listing stepper the backend refuses for it (409 listing-has-variants).
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, within } from '@testing-library/react';

vi.mock('../../../api/commerce', async () => {
  const actual = await vi.importActual<typeof import('../../../api/commerce')>('../../../api/commerce');
  return {
    ...actual,
    getMyStorefront: vi.fn(),
    adjustStock: vi.fn(() => Promise.reject(new Error('unexpected call: adjustStock'))),
  };
});
const toast = { success: vi.fn(), error: vi.fn(), info: vi.fn() };
vi.mock('../../../context/ToastContext', () => ({ useToast: () => ({ toast }) }));

import { adjustStock, getMyStorefront, type ListingOut, type ShopOut, type StorefrontOut } from '../../../api/commerce';
import { SESSION, renderTeam } from '../../../test-utils/governanceHarness';
import SellerDashboard from './SellerDashboard';

const mockStorefront = vi.mocked(getMyStorefront);
const SHOP_ID = 'shop-1';

function listing(over: Partial<ListingOut> = {}): ListingOut {
  return {
    id: 'l1', shop_id: SHOP_ID, seller_id: 'sel1', property_uuid: null, title: 'T-shirt', description: null,
    price_cents: 120000, currency: 'KES', media_urls: [], intent_weight: 1, is_active: true,
    stock_qty: 9, low_stock_threshold: 2, pricing_mode: 'fixed', is_short_video: false, post_kind: 'product',
    is_out_of_stock: false, is_low_stock: false, promo_mode: null, promo_started_at: null,
    promo_expires_at: null, is_promoted: false,
    flash_price_cents: null, flash_started_at: null, flash_expires_at: null, flash_reference_cents: null, is_flash_active: false,
    created_at: '2026-06-29T00:00:00Z',
    ...over,
  };
}

function storefront(listings: ListingOut[], shopId = SHOP_ID): StorefrontOut {
  const shop: ShopOut = {
    id: shopId, seller_id: 'sel1', name: 'Mama Mboga Kiambu', avatar_url: null, banner_url: null, handle: null,
    property_uuid: null, lat: -1.29, lng: 36.82, created_at: '2026-06-29T00:00:00Z',
  };
  return { seller_id: 'sel1', display_name: 'Njeri', rating: null, review_count: 0, shops: [{ shop, listings }] };
}

function renderDashboard() {
  const noop = vi.fn();
  return renderTeam(
    <SellerDashboard session={SESSION} onCreateShop={noop} onCreateListing={noop} onPromote={noop} onBoost={noop}
                     onFlash={noop} onEdit={noop} onManageCap={noop} />,
    '/trade/sell',
  );
}

const rowOf = (title: string) => {
  const found = screen.getAllByTestId('dash-listing').find((r) => within(r).queryByText(title));
  if (!found) throw new Error(`no listing row “${title}”`);
  return found;
};

beforeEach(() => {
  vi.clearAllMocks();
});

describe('SellerDashboard — catalogue status (M9)', () => {
  it.each([
    ['draft', 'Draft — not visible to customers'],
    ['withdrawn', 'Withdrawn — not visible to customers'],
  ] as const)('a %s listing says it is not visible to customers', async (status, text) => {
    mockStorefront.mockResolvedValue(storefront([listing({ catalogue_status: status })]));
    renderDashboard();
    const row = await screen.findByTestId('dash-listing');
    const note = within(row).getByTestId('dash-catalogue-status');
    expect(note).toHaveTextContent(text);
    expect(note).toHaveTextContent('not visible to customers');
  });

  it('a removed listing is not called a draft or withdrawn', async () => {
    mockStorefront.mockResolvedValue(storefront([listing({ catalogue_status: 'removed' })]));
    renderDashboard();
    const row = await screen.findByTestId('dash-listing');
    expect(within(row).queryByTestId('dash-catalogue-status')).not.toBeInTheDocument();
  });

  it('a published listing carries no such note', async () => {
    mockStorefront.mockResolvedValue(storefront([listing({ catalogue_status: 'published' })]));
    renderDashboard();
    const row = await screen.findByTestId('dash-listing');
    expect(within(row).queryByTestId('dash-catalogue-status')).not.toBeInTheDocument();
    expect(row).not.toHaveTextContent('not visible to customers');
  });

  it('an answer of an older service (no catalogue_status) carries no note either', async () => {
    mockStorefront.mockResolvedValue(storefront([listing()]));
    renderDashboard();
    const row = await screen.findByTestId('dash-listing');
    expect(within(row).queryByTestId('dash-catalogue-status')).not.toBeInTheDocument();
  });

  it('the note is per listing: only the rows the backend marks get it', async () => {
    mockStorefront.mockResolvedValue(storefront([
      listing({ id: 'l1', title: 'T-shirt', catalogue_status: 'published' }),
      listing({ id: 'l2', title: 'Kanga', catalogue_status: 'draft' }),
      listing({ id: 'l3', title: 'Sukuma', catalogue_status: 'withdrawn' }),
    ]));
    renderDashboard();
    await screen.findAllByTestId('dash-listing');
    expect(screen.getAllByTestId('dash-catalogue-status')).toHaveLength(2);
    expect(within(rowOf('T-shirt')).queryByTestId('dash-catalogue-status')).not.toBeInTheDocument();
    expect(within(rowOf('Kanga')).getByTestId('dash-catalogue-status')).toHaveTextContent('Draft — not visible to customers');
    expect(within(rowOf('Sukuma')).getByTestId('dash-catalogue-status')).toHaveTextContent('Withdrawn — not visible to customers');
  });
});

describe('SellerDashboard — stock of an item with variants (M9)', () => {
  it('a listing with variants links to the shop’s Stock tab instead of the stock stepper', async () => {
    mockStorefront.mockResolvedValue(storefront([listing({ has_variants: true, catalogue_status: 'published' })]));
    renderDashboard();
    const row = await screen.findByTestId('dash-listing');
    const link = within(row).getByTestId('dash-variant-stock');
    expect(link.tagName).toBe('A');
    expect(link).toHaveAttribute('href', `/trade/sell/shops/${SHOP_ID}/stock`);
    expect(link).toHaveTextContent('Stock per variant');
    expect(within(row).queryByTestId('stock-control')).not.toBeInTheDocument();
    expect(within(row).queryByTestId('stock-plus')).not.toBeInTheDocument();
    expect(within(row).queryByTestId('stock-minus')).not.toBeInTheDocument();
    expect(within(row).queryByTestId('stock-set')).not.toBeInTheDocument();
    expect(adjustStock).not.toHaveBeenCalled();
  });

  it('the link goes to the listing’s own shop', async () => {
    mockStorefront.mockResolvedValue(storefront([listing({ shop_id: 'shop 7/x', has_variants: true })], 'shop 7/x'));
    renderDashboard();
    expect(await screen.findByTestId('dash-variant-stock')).toHaveAttribute('href', '/trade/sell/shops/shop%207%2Fx/stock');
  });

  it.each([
    ['without variants', { has_variants: false }],
    ['from an older service (no has_variants)', {}],
  ] as const)('a listing %s keeps the stepper and has no such link', async (_name, over) => {
    mockStorefront.mockResolvedValue(storefront([listing({ ...over })]));
    renderDashboard();
    const row = await screen.findByTestId('dash-listing');
    expect(within(row).getByTestId('stock-control')).toBeInTheDocument();
    expect(within(row).getByTestId('stock-plus')).toBeEnabled();
    expect(within(row).queryByTestId('dash-variant-stock')).not.toBeInTheDocument();
  });

  it('side by side: the stepper only on the row without variants', async () => {
    mockStorefront.mockResolvedValue(storefront([
      listing({ id: 'l1', title: 'T-shirt', has_variants: true }),
      listing({ id: 'l2', title: 'Sukuma', has_variants: false }),
    ]));
    renderDashboard();
    await screen.findAllByTestId('dash-listing');
    expect(screen.getAllByTestId('dash-variant-stock')).toHaveLength(1);
    expect(screen.getAllByTestId('stock-control')).toHaveLength(1);
    expect(within(rowOf('T-shirt')).getByTestId('dash-variant-stock')).toBeInTheDocument();
    expect(within(rowOf('Sukuma')).getByTestId('stock-control')).toBeInTheDocument();
  });
});
