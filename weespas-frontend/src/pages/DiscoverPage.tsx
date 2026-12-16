// /trade/discover — Social Commerce discovery of PE's OWN shops and products (M11 / WP-C11), on Commerce's public
// discovery contract `pe-commerce-discovery/1` (api/discovery.ts). Filters: shop category, product category, the
// Commerce NEIGHBOURHOOD areas (development / reverse-geocode rectangles — never official wards; official ward filtering
// is shown as unavailable) and a text search. Each card opens the existing shop page (/trade/shops/:shopId: its
// published catalogue, the basket, the order — the existing customer path). Up to four shops can be compared.
// Published fields only; the rating is the existing verified-purchase rating. No third-party places (OD-39 A).
import React, { useEffect, useState } from 'react';
import { Link } from 'react-router';
import type { CommerceSession } from '../api/commerce';
import { discoveryApi, ratingText, type ComparedShop, type DiscoveryCard, type DiscoveryProduct, type Neighbourhoods, type ShopFilters } from '../api/discovery';
import { getCatalogueCategories, type ProductCategory } from '../api/shopOperations';
import TeamShell from '../components/trade/seller/team/TeamShell';
import { formatMoney } from '../components/trade/ops/opsText';
import { CATEGORY_SLUGS } from '../utils/categories';
import '../components/trade/ops/ops.css';

const COMPARE_MAX = 4;

function where(c: DiscoveryCard): string {
  if (c.building) return ['In a building of the 3D city', c.building.floor ? `floor ${c.building.floor}` : null, c.building.unit ? `unit ${c.building.unit}` : null].filter(Boolean).join(' · ');
  return c.location.status === 'mapped' ? 'Not linked to a building' : 'No published location';
}

export const ShopResult: React.FC<{ card: DiscoveryCard; chosen: boolean; full: boolean; onToggle: (id: string) => void }> = ({ card, chosen, full, onToggle }) => (
  <li className="ops__item" data-testid="discover-shop" data-shop={card.shop_id} data-business={card.business_id}>
    <h3>{card.name}</h3>
    {card.trading_name && card.trading_name !== card.name && <p className="team__sub">by {card.trading_name}</p>}
    <p className="team__note">{[card.shop_category, card.neighbourhood ? `${card.neighbourhood.name} (neighbourhood area)` : null, where(card)].filter(Boolean).join(' · ')}</p>
    {card.description && <p className="team__note">{card.description}</p>}
    <p className="team__sub" data-testid="discover-rating">{ratingText(card.rating)}</p>
    <div className="ops__inline">
      <Link to={`/trade/shops/${encodeURIComponent(card.shop_id)}`} className="seller-btn seller-btn--primary team__btn" data-testid="discover-open">
        Enter the shop<span className="team__sr">: {card.name}</span>
      </Link>
      <label className="team__sub">
        <input type="checkbox" checked={chosen} disabled={!chosen && full} onChange={() => onToggle(card.shop_id)} data-testid="discover-compare-toggle" /> Compare
      </label>
    </div>
  </li>
);

const ProductResult: React.FC<{ product: DiscoveryProduct }> = ({ product }) => (
  <li className="ops__item" data-testid="discover-product" data-item-id={product.id}>
    <h3>{product.title}</h3>
    <span className="ops__price"><strong>{formatMoney(product.effective_price_cents, product.currency)}</strong>
      {product.effective_price_cents !== product.price_cents && <> <s>{formatMoney(product.price_cents, product.currency)}</s></>}</span>
    <p className="team__note">{product.shop.name}{product.shop.neighbourhood ? ` · ${product.shop.neighbourhood.name} (neighbourhood area)` : ''} · {ratingText(product.shop.rating)}</p>
    <Link to={`/trade/shops/${encodeURIComponent(product.shop_id)}`} className="seller-btn seller-btn--primary team__btn" data-testid="discover-product-open">
      Buy in this shop<span className="team__sr">: {product.title}</span>
    </Link>
  </li>
);

export const CompareTable: React.FC<{ shops: ComparedShop[] }> = ({ shops }) => {
  const rows: [string, (s: ComparedShop) => string][] = [
    ['Business', (s) => s.trading_name ?? '—'],
    ['Category', (s) => s.shop_category ?? '—'],
    ['Open now', (s) => (s.hours.state === 'unknown' ? 'hours not published' : s.hours.open_now ? 'open' : 'closed')],
    ['Collection / delivery', (s) => `${s.fulfilment.collection_offered ? 'collection' : '—'} / ${s.fulfilment.delivery_offered ? 'delivery' : '—'}`],
    ['Items on offer', (s) => String(s.catalogue.published_items)],
    ['Product categories', (s) => s.catalogue.product_categories.join(', ') || '—'],
    ['Prices', (s) => (s.catalogue.price_range_cents && s.catalogue.currency
      ? `${formatMoney(s.catalogue.price_range_cents.min, s.catalogue.currency)} – ${formatMoney(s.catalogue.price_range_cents.max, s.catalogue.currency)}` : '—')],
    ['Verified rating', (s) => ratingText(s.rating)],
    ['Where', (s) => where(s)],
  ];
  return (
    <div className="team__table-wrap">
      <table className="team__table" data-testid="discover-compare-table">
        <caption className="team__sr">The chosen shops side by side</caption>
        <thead><tr><th scope="col"><span className="team__sr">Field</span></th>{shops.map((s) => <th key={s.shop_id} scope="col">{s.name}</th>)}</tr></thead>
        <tbody>{rows.map(([label, value]) => <tr key={label}><th scope="row">{label}</th>{shops.map((s) => <td key={s.shop_id}>{value(s)}</td>)}</tr>)}</tbody>
      </table>
    </div>
  );
};

export const Discover: React.FC<{ session: CommerceSession; api?: typeof discoveryApi; categories?: typeof getCatalogueCategories }> = ({
  session, api = discoveryApi, categories = getCatalogueCategories,
}) => {
  const [mode, setMode] = useState<'shops' | 'products'>('shops');
  const [draft, setDraft] = useState<ShopFilters>({});
  const [applied, setApplied] = useState<ShopFilters>({});
  const [areas, setAreas] = useState<Neighbourhoods | null>(null);
  const [productCats, setProductCats] = useState<ProductCategory[]>([]);
  const [shops, setShops] = useState<DiscoveryCard[] | null>(null);
  const [products, setProducts] = useState<DiscoveryProduct[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [chosen, setChosen] = useState<string[]>([]);
  const [compared, setCompared] = useState<ComparedShop[] | null>(null);

  useEffect(() => {
    api.neighbourhoods(session).then(setAreas).catch(() => setAreas(null));
    categories(session).then((c) => setProductCats(c.categories)).catch(() => setProductCats([]));
  }, [session, api, categories]);

  useEffect(() => {
    let alive = true;
    setError(null);
    const run = mode === 'shops'
      ? api.shops(session, applied).then((r) => { if (alive) setShops(r.shops); })
      : api.products(session, applied).then((r) => { if (alive) setProducts(r.products); });
    run.catch((e: unknown) => { if (alive) setError(e instanceof Error ? e.message : 'unavailable'); });
    return () => { alive = false; };
  }, [session, api, applied, mode]);

  const toggle = (id: string) => { setCompared(null); setChosen((c) => (c.includes(id) ? c.filter((x) => x !== id) : c.length < COMPARE_MAX ? [...c, id] : c)); };
  const set = (k: keyof ShopFilters) => (e: React.ChangeEvent<HTMLSelectElement | HTMLInputElement>) => setDraft((d) => ({ ...d, [k]: e.target.value || undefined }));

  return (
    <>
      <section className="team__panel" aria-labelledby="discover-filters-h" data-testid="discover-filters">
        <div className="team__panel-head"><h2 id="discover-filters-h">Find shops and products</h2></div>
        <form className="ops__inline" onSubmit={(e) => { e.preventDefault(); setApplied(draft); }}>
          <div className="seller-field">
            <label htmlFor="d-mode">Show</label>
            <select id="d-mode" value={mode} onChange={(e) => setMode(e.target.value as 'shops' | 'products')} data-testid="discover-mode">
              <option value="shops">Shops</option><option value="products">Products</option>
            </select>
          </div>
          <div className="seller-field">
            <label htmlFor="d-shop-cat">Shop category</label>
            <select id="d-shop-cat" value={draft.shop_category ?? ''} onChange={set('shop_category')} data-testid="discover-shop-category">
              <option value="">Any</option>{CATEGORY_SLUGS.map((c) => <option key={c} value={c}>{c}</option>)}
            </select>
          </div>
          <div className="seller-field">
            <label htmlFor="d-prod-cat">Product category</label>
            <select id="d-prod-cat" value={draft.product_category ?? ''} onChange={set('product_category')} data-testid="discover-product-category">
              <option value="">Any</option>{productCats.map((c) => <option key={c.slug} value={c.slug}>{c.name}</option>)}
            </select>
          </div>
          <div className="seller-field">
            <label htmlFor="d-area">Neighbourhood area</label>
            <select id="d-area" value={draft.neighbourhood ?? ''} onChange={set('neighbourhood')} data-testid="discover-neighbourhood">
              <option value="">Anywhere</option>{(areas?.neighbourhoods ?? []).map((a) => <option key={a.slug} value={a.slug}>{a.name}</option>)}
            </select>
          </div>
          <div className="seller-field">
            <label htmlFor="d-q">Name</label>
            <input id="d-q" value={draft.q ?? ''} onChange={set('q')} maxLength={80} data-testid="discover-q" />
          </div>
          <button type="submit" className="seller-btn seller-btn--primary team__btn" data-testid="discover-search">Search</button>
        </form>
        <p className="team__note" data-testid="discover-area-note">
          Neighbourhood areas are approximate Commerce areas, not official wards.{' '}
          {areas && !areas.wards.available && <>Official ward filtering is unavailable: no admitted ward boundaries yet.</>}
        </p>
      </section>

      <section className="team__panel" aria-labelledby="discover-results-h" data-testid="discover-results">
        <div className="team__panel-head"><h2 id="discover-results-h">{mode === 'shops' ? 'Shops' : 'Products'}</h2></div>
        {error && <p className="team__state" role="alert" data-testid="discover-error">Discovery is unavailable right now ({error}).</p>}
        {mode === 'shops' && shops && shops.length === 0 && <p className="team__state" role="status" data-testid="discover-empty">No shop matches.</p>}
        {mode === 'products' && products && products.length === 0 && <p className="team__state" role="status" data-testid="discover-empty">No product matches.</p>}
        {mode === 'shops' && shops && shops.length > 0 && (
          <ul className="ops__items">{shops.map((s) => <ShopResult key={s.shop_id} card={s} chosen={chosen.includes(s.shop_id)} full={chosen.length >= COMPARE_MAX} onToggle={toggle} />)}</ul>
        )}
        {mode === 'products' && products && products.length > 0 && (
          <ul className="ops__items">{products.map((p) => <ProductResult key={p.id} product={p} />)}</ul>
        )}
      </section>

      {chosen.length > 0 && (
        <section className="team__panel" aria-labelledby="discover-compare-h" data-testid="discover-compare">
          <div className="team__panel-head"><h2 id="discover-compare-h">Compare ({chosen.length} of up to {COMPARE_MAX})</h2></div>
          <button type="button" className="seller-btn seller-btn--ghost team__btn" disabled={chosen.length < 2} data-testid="discover-compare-run"
                  onClick={() => { api.compare(session, chosen).then((r) => setCompared(r.shops)).catch((e: unknown) => setError(e instanceof Error ? e.message : 'unavailable')); }}>
            Compare the chosen shops
          </button>
          {compared && <CompareTable shops={compared} />}
        </section>
      )}
    </>
  );
};

const DiscoverPage: React.FC = () => (
  <TeamShell title="Discover shops" eyebrow="Trade" gateText="Sign in to discover shops and products." gateNext="trade/discover"
             nav={<nav className="team-nav" aria-label="Shopping"><Link to="/trade" className="seller-btn seller-btn--ghost">Back to Trade</Link></nav>}>
    {(session) => <Discover session={session} />}
  </TeamShell>
);

export default DiscoverPage;
