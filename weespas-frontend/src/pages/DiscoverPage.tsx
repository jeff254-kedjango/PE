// /trade/discover — Social Commerce discovery of PE's OWN shops and products (M11 / WP-C11), on Commerce's public
// discovery contract `pe-commerce-discovery/1` (api/discovery.ts).
//
//   SEARCH     shops (by name / business), products (by title), shop category, product category, the Commerce
//              NEIGHBOURHOOD areas (development / reverse-geocode rectangles — never official wards). Official ward
//              filtering is shown as an unavailable control while no ward boundary is admitted. Street exploration
//              needs a map and lives in the 3D city (said here, with the way there).
//   BROWSE     results continue with "Show more" (the contract's cursor); only the latest search is ever shown.
//   PROFILE    a shop's profile (opening status, fulfilment, where it is) and its public catalogue, page by page —
//              then the EXISTING shop page (/trade/shops/:shopId: catalogue → basket → checkout → order).
//   COMPARE    up to four shops, or up to four products, side by side.
//   BUILDINGS  a card says the shop is in a building of the 3D city ONLY when Weespas confirmed that identity at the
//              Twin registry for this session (api/discovery.ts verifyBuildingIdentities — fail closed); then every
//              shop of that building can be listed, each separately. A withheld or unverifiable link is said so.
//
// Every card, product, profile, building list and comparison shows the synthetic-provenance label ("Development
// data" / "Provenance unavailable"). Published fields only; the rating is the existing verified-purchase rating. No
// third-party places (OD-39 A).
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router';
import type { CommerceSession } from '../api/commerce';
import {
  PRODUCT_COMPARE_MAX, discoveryApi, provenanceLabel, ratingText, verifyBuildingIdentities, type BuildingVerdict, type ComparedShop,
  type DiscoveryCard, type DiscoveryProduct, type Neighbourhoods, type Provenance, type ShopDetail, type ShopFilters,
} from '../api/discovery';
import { getCatalogueCategories, type ProductCategory } from '../api/shopOperations';
import TeamShell from '../components/trade/seller/team/TeamShell';
import { formatMoney } from '../components/trade/ops/opsText';
import { useAuth } from '../context/AuthContext';
import { CATEGORY_SLUGS } from '../utils/categories';
import '../components/trade/ops/ops.css';

const COMPARE_MAX = 4;
type Verdicts = ReadonlyMap<string, BuildingVerdict>;
export type VerifyBuildings = (wspIds: string[]) => Promise<Map<string, BuildingVerdict>>;
/** No way to ask (no session): every identity is unverified — nothing is shown as a building. */
const cannotVerify: VerifyBuildings = async (ids) => new Map(ids.map((w) => [w, { state: 'unverified', development: false, reason: 'not-asked' } as BuildingVerdict]));

/** Where the shop is — a building only for an identity Weespas confirmed at the Twin registry. */
export function where(c: DiscoveryCard, verdicts: Verdicts): string {
  if (c.building) {
    const v = verdicts.get(c.building.wsp_id);
    if (v?.state === 'eligible') {
      return [v.development ? 'In a building of the 3D city (development identity)' : 'In a building of the 3D city',
        c.building.floor ? `floor ${c.building.floor}` : null, c.building.unit ? `unit ${c.building.unit}` : null].filter(Boolean).join(' · ');
    }
    if (!v) return 'Checking the building link…';
    return v.state === 'unverified' ? 'Building link could not be checked — withheld' : 'Building link withheld (not confirmed by the 3D city)';
  }
  return c.location.status === 'mapped' ? 'Not linked to a building' : 'No published location';
}

export const ProvenanceBadge: React.FC<{ provenance: Provenance | null | undefined }> = ({ provenance }) => {
  const label = provenanceLabel(provenance);
  if (!label) return null;
  return (
    <span className="team__sub" data-testid="discover-provenance" data-development={provenance?.development_data === true ? 'yes' : 'unknown'}
          style={{ display: 'inline-block', border: '1px dashed currentColor', borderRadius: 4, padding: '0 6px', fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.04em' }}
          title={provenance?.development_data === true ? 'Generated development data — not a real business, shop or product' : 'The provenance of this record could not be read: it is not shown as genuine'}>
      {label}
    </span>
  );
};

export const ShopResult: React.FC<{
  card: DiscoveryCard; chosen: boolean; full: boolean; onToggle: (id: string) => void; verdicts?: Verdicts;
  onProfile?: (id: string) => void; onBuilding?: (wspId: string) => void;
}> = ({ card, chosen, full, onToggle, verdicts = new Map(), onProfile, onBuilding }) => {
  const confirmed = card.building ? verdicts.get(card.building.wsp_id)?.state === 'eligible' : false;
  return (
    <li className="ops__item" data-testid="discover-shop" data-shop={card.shop_id} data-business={card.business_id}
        data-building={card.building ? (confirmed ? 'confirmed' : verdicts.get(card.building.wsp_id)?.state ?? 'checking') : 'none'}>
      <h3>{card.name}</h3>
      <ProvenanceBadge provenance={card.provenance} />
      {card.trading_name && card.trading_name !== card.name && <p className="team__sub">by {card.trading_name}</p>}
      <p className="team__note" data-testid="discover-where">{[card.shop_category, card.neighbourhood ? `${card.neighbourhood.name} (neighbourhood area)` : null, where(card, verdicts)].filter(Boolean).join(' · ')}</p>
      {card.description && <p className="team__note">{card.description}</p>}
      <p className="team__sub" data-testid="discover-rating">{ratingText(card.rating)}</p>
      <div className="ops__inline">
        <Link to={`/trade/shops/${encodeURIComponent(card.shop_id)}`} className="seller-btn seller-btn--primary team__btn" data-testid="discover-open">
          Enter the shop<span className="team__sr">: {card.name}</span>
        </Link>
        {onProfile && (
          <button type="button" className="seller-btn seller-btn--ghost team__btn" onClick={() => onProfile(card.shop_id)} data-testid="discover-profile-open">
            Profile and catalogue<span className="team__sr">: {card.name}</span>
          </button>
        )}
        {onBuilding && confirmed && card.building && (
          <button type="button" className="seller-btn seller-btn--ghost team__btn" onClick={() => onBuilding(card.building!.wsp_id)} data-testid="discover-building-open">
            Shops in this building<span className="team__sr">: the building of {card.name}</span>
          </button>
        )}
        <label className="team__sub">
          <input type="checkbox" checked={chosen} disabled={!chosen && full} onChange={() => onToggle(card.shop_id)} data-testid="discover-compare-toggle" /> Compare
        </label>
      </div>
    </li>
  );
};

const ProductResult: React.FC<{ product: DiscoveryProduct; chosen: boolean; full: boolean; onToggle: (id: string) => void; onProfile: (shopId: string) => void }> = ({
  product, chosen, full, onToggle, onProfile,
}) => (
  <li className="ops__item" data-testid="discover-product" data-item-id={product.id} data-shop={product.shop_id}>
    <h3>{product.title}</h3>
    <ProvenanceBadge provenance={product.provenance} />
    <span className="ops__price"><strong>{formatMoney(product.effective_price_cents, product.currency)}</strong>
      {product.effective_price_cents !== product.price_cents && <> <s>{formatMoney(product.price_cents, product.currency)}</s></>}</span>
    <p className="team__note">{product.shop.name}{product.shop.neighbourhood ? ` · ${product.shop.neighbourhood.name} (neighbourhood area)` : ''} · {ratingText(product.shop.rating)}</p>
    <div className="ops__inline">
      <Link to={`/trade/shops/${encodeURIComponent(product.shop_id)}`} className="seller-btn seller-btn--primary team__btn" data-testid="discover-product-open">
        Buy in this shop<span className="team__sr">: {product.title}</span>
      </Link>
      <button type="button" className="seller-btn seller-btn--ghost team__btn" onClick={() => onProfile(product.shop_id)} data-testid="discover-product-profile">
        The shop's profile<span className="team__sr">: {product.shop.name}</span>
      </button>
      <label className="team__sub">
        <input type="checkbox" checked={chosen} disabled={!chosen && full} onChange={() => onToggle(product.id)} data-testid="discover-product-compare-toggle" /> Compare
      </label>
    </div>
  </li>
);

export const CompareTable: React.FC<{ shops: ComparedShop[]; verdicts?: Verdicts }> = ({ shops, verdicts = new Map() }) => {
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
    ['Where', (s) => where(s, verdicts)],
    ['Data', (s) => provenanceLabel(s.provenance) ?? 'not recorded as development data'],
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

export const ProductCompareTable: React.FC<{ products: DiscoveryProduct[] }> = ({ products }) => {
  const rows: [string, (p: DiscoveryProduct) => string][] = [
    ['Shop', (p) => p.shop.name],
    ['Business', (p) => p.shop.trading_name ?? '—'],
    ['Category', (p) => p.product_category ?? '—'],
    ['Price', (p) => formatMoney(p.effective_price_cents, p.currency)],
    ['Listed price', (p) => (p.effective_price_cents !== p.price_cents ? formatMoney(p.price_cents, p.currency) : '—')],
    ['Available', (p) => (p.in_stock ? 'in stock' : 'out of stock')],
    ['Area', (p) => p.shop.neighbourhood?.name ?? '—'],
    ["Shop's verified rating", (p) => ratingText(p.shop.rating)],
    ['Data', (p) => provenanceLabel(p.provenance) ?? 'not recorded as development data'],
  ];
  return (
    <div className="team__table-wrap">
      <table className="team__table" data-testid="discover-product-compare-table">
        <caption className="team__sr">The chosen products side by side</caption>
        <thead><tr><th scope="col"><span className="team__sr">Field</span></th>{products.map((p) => <th key={p.id} scope="col">{p.title}</th>)}</tr></thead>
        <tbody>{rows.map(([label, value]) => <tr key={label}><th scope="row">{label}</th>{products.map((p) => <td key={p.id}>{value(p)}</td>)}</tr>)}</tbody>
      </table>
    </div>
  );
};

type Api = typeof discoveryApi;

/** A shop's profile and public catalogue (page by page), and the way into the existing shop page. */
export const ShopProfile: React.FC<{ session: CommerceSession; shopId: string; api: Api; verdicts: Verdicts; onClose: () => void }> = ({ session, shopId, api, verdicts, onClose }) => {
  const [shop, setShop] = useState<ShopDetail | null>(null);
  const [items, setItems] = useState<DiscoveryProduct[] | null>(null);
  const [cursor, setCursor] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [moreError, setMoreError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const run = useRef(0);
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    const n = ++run.current;
    setShop(null); setItems(null); setCursor(null); setError(null); setMoreError(null);
    api.shop(session, shopId).then((s) => { if (n === run.current) setShop(s); })
      .catch((e: unknown) => { if (n === run.current) setError(e instanceof Error ? e.message : 'unavailable'); });
    api.catalogue(session, shopId).then((r) => { if (n === run.current) { setItems(r.products); setCursor(r.next_cursor); } })
      .catch((e: unknown) => { if (n === run.current) setError(e instanceof Error ? e.message : 'unavailable'); });
    heading.current?.focus();
  }, [session, shopId, api]);
  const more = () => {
    if (!cursor || busy) return;
    const n = run.current;
    setBusy(true); setMoreError(null);
    api.catalogue(session, shopId, cursor).then((r) => {
      if (n !== run.current) return;
      setItems((cur) => [...(cur ?? []), ...r.products.filter((p) => !(cur ?? []).some((x) => x.id === p.id))]);
      setCursor(r.next_cursor);
    }).catch((e: unknown) => { if (n === run.current) setMoreError(e instanceof Error ? e.message : 'unavailable'); })
      .finally(() => { if (n === run.current) setBusy(false); });
  };
  return (
    <section className="team__panel" aria-labelledby="discover-profile-h" data-testid="discover-profile" data-shop={shopId}>
      <div className="team__panel-head">
        <h2 id="discover-profile-h" tabIndex={-1} ref={heading}>{shop?.name ?? 'Shop profile'}</h2>
        <button type="button" className="seller-btn seller-btn--ghost team__btn" onClick={onClose} data-testid="discover-profile-close">Back to the results</button>
      </div>
      {error && <p className="team__state" role="alert" data-testid="discover-profile-error">The profile is unavailable right now ({error}).</p>}
      {!shop && !error && <p className="team__state" role="status" data-testid="discover-profile-loading">Loading the profile…</p>}
      {shop && (
        <>
          <ProvenanceBadge provenance={shop.provenance} />
          {shop.trading_name && <p className="team__sub">by {shop.trading_name}</p>}
          <p className="team__note" data-testid="discover-profile-where">{[shop.shop_category, shop.neighbourhood ? `${shop.neighbourhood.name} (neighbourhood area)` : null, where(shop, verdicts)].filter(Boolean).join(' · ')}</p>
          <p className="team__note" data-testid="discover-profile-hours">
            {shop.hours.state === 'unknown' ? 'Opening hours not published' : shop.hours.open_now ? 'Open now' : 'Closed now'}
            {' · '}Collection: {shop.fulfilment.collection_offered === null ? '—' : shop.fulfilment.collection_offered ? 'yes' : 'no'}
            {' · '}Delivery: {shop.fulfilment.delivery_offered === null ? '—' : shop.fulfilment.delivery_offered ? 'yes' : 'no'}
          </p>
          <p className="team__sub">{ratingText(shop.rating)}</p>
          {shop.description && <p className="team__note">{shop.description}</p>}
        </>
      )}
      <h3>Catalogue</h3>
      {items === null && !error && <p className="team__state" role="status" data-testid="discover-catalogue-loading">Loading the catalogue…</p>}
      {items && items.length === 0 && <p className="team__state" role="status" data-testid="discover-catalogue-empty">No published items in stock.</p>}
      {items && items.length > 0 && (
        <ul className="ops__items" data-testid="discover-catalogue">
          {items.map((p) => (
            <li key={p.id} className="ops__item" data-testid="discover-catalogue-item" data-item-id={p.id}>
              <strong>{p.title}</strong> <ProvenanceBadge provenance={p.provenance} />{' '}
              <span className="ops__price">{formatMoney(p.effective_price_cents, p.currency)}</span>
            </li>
          ))}
        </ul>
      )}
      {items && cursor && <button type="button" className="seller-btn seller-btn--ghost team__btn" onClick={more} disabled={busy} data-testid="discover-catalogue-more">{busy ? 'Loading…' : 'More items'}</button>}
      {moreError && <p className="team__state" role="alert" data-testid="discover-catalogue-more-error">More items are unavailable ({moreError}) — the list above is incomplete.</p>}
      <p>
        <Link to={`/trade/shops/${encodeURIComponent(shopId)}`} className="seller-btn seller-btn--primary team__btn" data-testid="discover-profile-enter">
          Enter the shop: catalogue, basket and checkout
        </Link>
      </p>
    </section>
  );
};

export const Discover: React.FC<{
  session: CommerceSession; api?: Api; categories?: typeof getCatalogueCategories;
  /** Ask Weespas whether building identities may carry shops now (default: nothing can be verified → withheld). */
  verifyBuildings?: VerifyBuildings;
}> = ({ session, api = discoveryApi, categories = getCatalogueCategories, verifyBuildings = cannotVerify }) => {
  const [mode, setMode] = useState<'shops' | 'products'>('shops');
  const [draft, setDraft] = useState<ShopFilters>({});
  const [applied, setApplied] = useState<ShopFilters>({});
  const [areas, setAreas] = useState<Neighbourhoods | null>(null);
  const [productCats, setProductCats] = useState<ProductCategory[]>([]);
  const [shops, setShops] = useState<DiscoveryCard[] | null>(null);
  const [products, setProducts] = useState<DiscoveryProduct[] | null>(null);
  const [cursor, setCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [moreBusy, setMoreBusy] = useState(false);
  const [moreError, setMoreError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [chosen, setChosen] = useState<string[]>([]);
  const [compared, setCompared] = useState<ComparedShop[] | null>(null);
  const [chosenProducts, setChosenProducts] = useState<string[]>([]);
  const [comparedProducts, setComparedProducts] = useState<DiscoveryProduct[] | null>(null);
  const [compareError, setCompareError] = useState<string | null>(null);
  const [verdicts, setVerdicts] = useState<Map<string, BuildingVerdict>>(new Map());
  const [profile, setProfile] = useState<string | null>(null);
  const [building, setBuilding] = useState<{ wspId: string; shops: DiscoveryCard[] | null; error: string | null } | null>(null);
  const seq = useRef(0);
  const asked = useRef(new Set<string>());
  const verdictsRef = useRef(verdicts);
  verdictsRef.current = verdicts;

  useEffect(() => {
    api.neighbourhoods(session).then(setAreas).catch(() => setAreas(null));
    categories(session).then((c) => setProductCats(c.categories)).catch(() => setProductCats([]));
  }, [session, api, categories]);

  // Every building a card names is put to Weespas once per page of results; until (and unless) it answers
  // "eligible" the card does not say the shop is in a building.
  const verify = useCallback((cards: DiscoveryCard[]) => {
    const ids = [...new Set(cards.map((c) => c.building?.wsp_id).filter((w): w is string => !!w))]
      .filter((w) => !asked.current.has(w) || verdictsRef.current.get(w)?.state === 'unverified');      // an unverified one is asked again
    if (ids.length === 0) return;
    ids.forEach((w) => asked.current.add(w));
    verifyBuildings(ids)
      .then((got) => setVerdicts((cur) => new Map([...cur, ...got])))
      .catch(() => setVerdicts((cur) => new Map([...cur, ...ids.map((w) => [w, { state: 'unverified', development: false, reason: 'error' }] as [string, BuildingVerdict])])));
  }, [verifyBuildings]);

  useEffect(() => {
    const n = ++seq.current;                    // only the LATEST search is shown: an older answer never overwrites it
    setError(null); setMoreError(null); setLoading(true);
    const run = mode === 'shops'
      ? api.shops(session, applied).then((r) => { if (n === seq.current) { setShops(r.shops); setCursor(r.next_cursor ?? null); verify(r.shops); } })
      : api.products(session, applied).then((r) => { if (n === seq.current) { setProducts(r.products); setCursor(r.next_cursor ?? null); } });
    run.catch((e: unknown) => { if (n === seq.current) setError(e instanceof Error ? e.message : 'unavailable'); })
      .finally(() => { if (n === seq.current) setLoading(false); });
  }, [session, api, applied, mode, verify]);

  const more = () => {
    if (!cursor || moreBusy || loading) return;
    const n = seq.current;                      // a page belongs to the search it continues
    setMoreBusy(true); setMoreError(null);
    const run = mode === 'shops'
      ? api.shops(session, applied, cursor).then((r) => {
          if (n !== seq.current) return;
          setShops((cur) => [...(cur ?? []), ...r.shops.filter((s) => !(cur ?? []).some((x) => x.shop_id === s.shop_id))]);
          setCursor(r.next_cursor ?? null); verify(r.shops);
        })
      : api.products(session, applied, cursor).then((r) => {
          if (n !== seq.current) return;
          setProducts((cur) => [...(cur ?? []), ...r.products.filter((p) => !(cur ?? []).some((x) => x.id === p.id))]);
          setCursor(r.next_cursor ?? null);
        });
    run.catch((e: unknown) => { if (n === seq.current) setMoreError(e instanceof Error ? e.message : 'unavailable'); })
      .finally(() => { if (n === seq.current) setMoreBusy(false); });
  };

  const toggle = (id: string) => { setCompared(null); setChosen((c) => (c.includes(id) ? c.filter((x) => x !== id) : c.length < COMPARE_MAX ? [...c, id] : c)); };
  const toggleProduct = (id: string) => { setComparedProducts(null); setChosenProducts((c) => (c.includes(id) ? c.filter((x) => x !== id) : c.length < PRODUCT_COMPARE_MAX ? [...c, id] : c)); };
  const set = (k: keyof ShopFilters) => (e: React.ChangeEvent<HTMLSelectElement | HTMLInputElement>) => setDraft((d) => ({ ...d, [k]: e.target.value || undefined }));
  const openBuilding = (wspId: string) => {
    if (verdicts.get(wspId)?.state !== 'eligible') return;          // never for an identity that is not confirmed
    setBuilding({ wspId, shops: null, error: null });
    api.buildings(session, [wspId])
      .then((r) => setBuilding((cur) => (cur?.wspId === wspId ? { wspId, shops: r.buildings.find((b) => b.wsp_id === wspId)?.shops ?? [], error: null } : cur)))
      .catch((e: unknown) => setBuilding((cur) => (cur?.wspId === wspId ? { wspId, shops: null, error: e instanceof Error ? e.message : 'unavailable' } : cur)));
  };
  const list = mode === 'shops' ? shops : products;
  const wardsAvailable = !!areas?.wards.available;

  return (
    <>
      <section className="team__panel" aria-labelledby="discover-filters-h" data-testid="discover-filters">
        <div className="team__panel-head"><h2 id="discover-filters-h">Find shops and products</h2></div>
        <form className="ops__inline" onSubmit={(e) => { e.preventDefault(); setProfile(null); setApplied(draft); }}>
          <div className="seller-field">
            <label htmlFor="d-mode">Show</label>
            <select id="d-mode" value={mode} onChange={(e) => { setProfile(null); setMode(e.target.value as 'shops' | 'products'); }} data-testid="discover-mode">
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
            <label htmlFor="d-ward">Official ward</label>
            <select id="d-ward" disabled={!wardsAvailable} value="" onChange={() => undefined} data-testid="discover-ward" aria-describedby="discover-area-note">
              <option value="">{areas === null ? 'Unknown' : wardsAvailable ? 'Any' : 'Unavailable'}</option>
            </select>
          </div>
          <div className="seller-field">
            <label htmlFor="d-q">{mode === 'shops' ? 'Shop or business name' : 'Product name'}</label>
            <input id="d-q" value={draft.q ?? ''} onChange={set('q')} maxLength={80} data-testid="discover-q" />
          </div>
          <button type="submit" className="seller-btn seller-btn--primary team__btn" data-testid="discover-search">Search</button>
        </form>
        <p className="team__note" id="discover-area-note" data-testid="discover-area-note">
          Neighbourhood areas are approximate Commerce areas, not official wards.{' '}
          {areas && !areas.wards.available && <>Official ward filtering is unavailable: no admitted ward boundaries yet.</>}
        </p>
        <p className="team__note" data-testid="discover-street-note">
          To find the shops along a street, open the 3D city map (Risk Map) and use “Shops along a street”: a street is traced on the map there.
        </p>
      </section>

      {profile && <ShopProfile session={session} shopId={profile} api={api} verdicts={verdicts} onClose={() => setProfile(null)} />}

      <section className="team__panel" aria-labelledby="discover-results-h" data-testid="discover-results" aria-busy={loading}>
        <div className="team__panel-head"><h2 id="discover-results-h">{mode === 'shops' ? 'Shops' : 'Products'}</h2></div>
        {loading && <p className="team__state" role="status" data-testid="discover-loading">Searching…</p>}
        {error && <p className="team__state" role="alert" data-testid="discover-error">Discovery is unavailable right now ({error}).</p>}
        {!loading && !error && mode === 'shops' && shops && shops.length === 0 && <p className="team__state" role="status" data-testid="discover-empty">No shop matches.</p>}
        {!loading && !error && mode === 'products' && products && products.length === 0 && <p className="team__state" role="status" data-testid="discover-empty">No product matches.</p>}
        {!error && mode === 'shops' && shops && shops.length > 0 && (
          <ul className="ops__items">{shops.map((s) => <ShopResult key={s.shop_id} card={s} chosen={chosen.includes(s.shop_id)} full={chosen.length >= COMPARE_MAX} onToggle={toggle}
            verdicts={verdicts} onProfile={setProfile} onBuilding={openBuilding} />)}</ul>
        )}
        {!error && mode === 'products' && products && products.length > 0 && (
          <ul className="ops__items">{products.map((p) => <ProductResult key={p.id} product={p} chosen={chosenProducts.includes(p.id)} full={chosenProducts.length >= PRODUCT_COMPARE_MAX}
            onToggle={toggleProduct} onProfile={setProfile} />)}</ul>
        )}
        {!error && list && list.length > 0 && (
          <p className="team__sub" role="status" data-testid="discover-count">{list.length} shown{cursor ? ' — more available' : ''}</p>
        )}
        {!error && list && cursor && (
          <button type="button" className="seller-btn seller-btn--ghost team__btn" onClick={more} disabled={moreBusy} data-testid="discover-more">{moreBusy ? 'Loading…' : `Show more ${mode}`}</button>
        )}
        {moreError && <p className="team__state" role="alert" data-testid="discover-more-error">More {mode} are unavailable ({moreError}) — the list above is incomplete.</p>}
      </section>

      {building && (
        <section className="team__panel" aria-labelledby="discover-building-h" data-testid="discover-building" data-wsp={building.wspId}>
          <div className="team__panel-head">
            <h2 id="discover-building-h">Shops in this building</h2>
            <button type="button" className="seller-btn seller-btn--ghost team__btn" onClick={() => setBuilding(null)} data-testid="discover-building-close">Close</button>
          </div>
          {verdicts.get(building.wspId)?.development && (
            <p className="team__note" data-testid="discover-building-development"><ProvenanceBadge provenance={{ development_data: true }} /> A development building identity of the 3D city — not a real-data admission.</p>
          )}
          {building.error && <p className="team__state" role="alert" data-testid="discover-building-error">The shops of this building are unavailable right now ({building.error}).</p>}
          {!building.shops && !building.error && <p className="team__state" role="status">Loading…</p>}
          {building.shops && (
            <>
              <p className="team__sub" data-testid="discover-building-summary">
                {building.shops.length} shop{building.shops.length === 1 ? '' : 's'} of {new Set(building.shops.map((s) => s.business_id)).size} business{new Set(building.shops.map((s) => s.business_id)).size === 1 ? '' : 'es'} — each listed separately
              </p>
              <ul className="ops__items">{building.shops.map((s) => <ShopResult key={s.shop_id} card={s} chosen={chosen.includes(s.shop_id)} full={chosen.length >= COMPARE_MAX} onToggle={toggle}
                verdicts={verdicts} onProfile={setProfile} />)}</ul>
            </>
          )}
        </section>
      )}

      {mode === 'shops' && chosen.length > 0 && (
        <section className="team__panel" aria-labelledby="discover-compare-h" data-testid="discover-compare">
          <div className="team__panel-head"><h2 id="discover-compare-h">Compare ({chosen.length} of up to {COMPARE_MAX})</h2></div>
          <button type="button" className="seller-btn seller-btn--ghost team__btn" disabled={chosen.length < 2} data-testid="discover-compare-run"
                  onClick={() => { setCompareError(null); api.compare(session, chosen).then((r) => { setCompared(r.shops); verify(r.shops); }).catch((e: unknown) => setCompareError(e instanceof Error ? e.message : 'unavailable')); }}>
            Compare the chosen shops
          </button>
          {compareError && <p className="team__state" role="alert" data-testid="discover-compare-error">The comparison is unavailable right now ({compareError}).</p>}
          {compared && <CompareTable shops={compared} verdicts={verdicts} />}
        </section>
      )}

      {mode === 'products' && chosenProducts.length > 0 && (
        <section className="team__panel" aria-labelledby="discover-pcompare-h" data-testid="discover-product-compare">
          <div className="team__panel-head"><h2 id="discover-pcompare-h">Compare products ({chosenProducts.length} of up to {PRODUCT_COMPARE_MAX})</h2></div>
          <button type="button" className="seller-btn seller-btn--ghost team__btn" disabled={chosenProducts.length < 2} data-testid="discover-product-compare-run"
                  onClick={() => { setCompareError(null); api.productCompare(session, chosenProducts).then((r) => setComparedProducts(r.products)).catch((e: unknown) => setCompareError(e instanceof Error ? e.message : 'unavailable')); }}>
            Compare the chosen products
          </button>
          {compareError && <p className="team__state" role="alert" data-testid="discover-compare-error">The comparison is unavailable right now ({compareError}).</p>}
          {comparedProducts && comparedProducts.length < chosenProducts.length && (
            <p className="team__state" role="status" data-testid="discover-product-compare-partial">{chosenProducts.length - comparedProducts.length} of the chosen products {chosenProducts.length - comparedProducts.length === 1 ? 'is' : 'are'} no longer on offer.</p>
          )}
          {comparedProducts && comparedProducts.length > 0 && <ProductCompareTable products={comparedProducts} />}
        </section>
      )}
    </>
  );
};

const DiscoverPage: React.FC = () => {
  const { token } = useAuth();
  const verifyBuildings = useCallback<VerifyBuildings>((ids) => verifyBuildingIdentities(token ?? null, ids), [token]);
  return (
    <TeamShell title="Discover shops" eyebrow="Trade" gateText="Sign in to discover shops and products." gateNext="trade/discover"
               nav={<nav className="team-nav" aria-label="Shopping"><Link to="/trade" className="seller-btn seller-btn--ghost">Back to Trade</Link></nav>}>
      {(session) => <Discover session={session} verifyBuildings={verifyBuildings} />}
    </TeamShell>
  );
};

export default DiscoverPage;
