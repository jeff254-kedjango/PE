/**
 * The Twin discovery workbench (M11 / WP-C11): PE's own shops and products.
 *
 *   SEARCH      by shop (name / business), by product (title / description), by shop category, by product category, by
 *               AREA — the Commerce NEIGHBOURHOOD areas (approximate development areas, never official wards) or "only
 *               in the current map view" (the view's bounding box) — everywhere otherwise; the official WARD filter is
 *               shown as unavailable while no ward boundary is admitted; by STREET through the street exploration
 *               (its entry point is here).
 *   BROWSE      pages continue with "Load more" (the contract's cursor); only the LATEST search is ever shown — an
 *               older answer never overwrites a newer one, and a page of an abandoned search is dropped.
 *   SELECT      the list and the map share one selection: a card selected here is shown on the map, a shop point or
 *               building chosen on the map is highlighted (and scrolled to) here.
 *   OPEN        a shop's profile (opening status, fulfilment, where it is) and its public catalogue, page by page, and
 *               from there the EXISTING Weespas shop page → basket → checkout → order.
 *   COMPARE     up to four shops, or up to four products, side by side (published fields only).
 *
 * Every card, product, profile and comparison shows the synthetic-provenance label ("Development data" / "Provenance
 * unavailable") of the contract. A shop is said to be in a building only when the registry confirmed the identity
 * (lib/workspace/commerceDiscovery.ts whereNote); a withheld or unverified link is said so. Everything is asked through
 * Weespas; loading, empty, unavailable, refused, withheld and unverified states are each shown as such — an unavailable
 * answer is never shown as "no shops".
 */
import { useCallback, useEffect, useRef, useState } from "react";
import {
  PRODUCT_CATEGORIES, PRODUCT_COMPARE_MAX, SHOP_CATEGORIES, fetchCompare, fetchNeighbourhoods, fetchProductCompare, fetchProducts,
  fetchShopDetail, fetchShops, formatPrice, formatRating, shopPageUrl, whereNote, type CompareAnswer, type DiscoveryCard,
  type ListAnswer, type Neighbourhoods, type ProductCard, type ShopDetail, type ShopFilters,
} from "../../lib/workspace/commerceDiscovery";
import { CompareTable, ProductCompareTable, ProvenanceBadge, ShopCard } from "./DiscoveryPopup";

const COMPARE_MAX = 4;
const PAGE = 20;
const CATALOGUE_PAGE = 20;
type Mode = "shops" | "products";
type Scope = "everywhere" | "map";

export interface WorkbenchDeps {
  shops?: typeof fetchShops; products?: typeof fetchProducts; neighbourhoods?: typeof fetchNeighbourhoods;
  detail?: typeof fetchShopDetail; compare?: typeof fetchCompare; productCompare?: typeof fetchProductCompare;
}

function stateNote(a: ListAnswer<unknown> | null, what: string): string | null {
  if (!a) return null;
  if (a.state === "unavailable") return `${what} unavailable right now (${a.reason ?? "unavailable"}) — this is not "no ${what.toLowerCase()}".`;
  if (a.state === "refused") return a.reason === "ward-boundaries-unavailable"
    ? "Official ward filtering is unavailable: no ward boundary is admitted (unavailable is not zero)."
    : `Refused: ${a.reason ?? "refused"}.`;
  if (a.state === "signed-out") return "Sign in to Weespas to discover shops.";
  return null;
}

/** Append a page to what is shown (no duplicate ids); a failed page keeps what is shown and says so. */
function merged<T>(shown: ListAnswer<T> | null, page: ListAnswer<T>, id: (x: T) => string): { list: ListAnswer<T>; moreError: string | null } {
  if (!shown?.items) return { list: page, moreError: null };
  if (!page.items) return { list: shown, moreError: page.reason ?? page.state };
  const seen = new Set(shown.items.map(id));
  return { list: { ...page, items: [...shown.items, ...page.items.filter((x) => !seen.has(id(x)))] }, moreError: null };
}

export function ShopProfile({ shopId, onClose, onShowShop, deps = {} }: {
  shopId: string; onClose: () => void; onShowShop?: (card: DiscoveryCard) => void; deps?: WorkbenchDeps;
}) {
  const [detail, setDetail] = useState<{ shop: ShopDetail | null; state: string; reason: string | null } | null>(null);
  const [items, setItems] = useState<ListAnswer<ProductCard> | null>(null);
  const [more, setMore] = useState<{ busy: boolean; error: string | null }>({ busy: false, error: null });
  const alive = useRef(0);
  useEffect(() => {
    const n = ++alive.current;
    setDetail(null); setItems(null); setMore({ busy: false, error: null });
    void (deps.detail ?? fetchShopDetail)(shopId).then((d) => { if (n === alive.current) setDetail(d); });
    void (deps.products ?? fetchProducts)({ shop_id: shopId }, { limit: CATALOGUE_PAGE }).then((p) => { if (n === alive.current) setItems(p); });
  }, [shopId, deps.detail, deps.products]);
  const loadMore = () => {
    if (!items?.nextCursor || more.busy) return;
    const n = alive.current;
    setMore({ busy: true, error: null });
    void (deps.products ?? fetchProducts)({ shop_id: shopId }, { limit: CATALOGUE_PAGE, cursor: items.nextCursor }).then((p) => {
      if (n !== alive.current) return;                     // another shop was opened meanwhile: this page is not its
      const m = merged(items, p, (x) => x.id);
      setItems(m.list); setMore({ busy: false, error: m.moreError });
    });
  };
  const s = detail?.shop;
  return (
    <section className="rounded border border-wire-700 p-2" data-testid="discovery-profile" data-shop={shopId} aria-label="Shop profile">
      <div className="flex items-start justify-between gap-2">
        <h3 className="m-0 text-sm font-semibold text-slate-100" data-testid="discovery-profile-name">{s?.name ?? "Shop"}</h3>
        <button type="button" onClick={onClose} className="rounded border border-wire-600 px-1.5 text-[11px] text-slate-300" data-testid="discovery-profile-close">Back</button>
      </div>
      {!detail && <p className="m-0 text-[11px] text-slate-400" role="status" data-testid="discovery-profile-loading">Loading the profile…</p>}
      {detail && !s && <p className="m-0 text-[11px] text-amber-300" role="alert" data-testid="discovery-profile-error">The profile is unavailable ({detail.reason ?? detail.state}).</p>}
      {s && (
        <div className="mt-1 text-[11px] text-slate-300">
          <ProvenanceBadge provenance={s.provenance} testId="discovery-profile-provenance" />
          {s.trading_name && <div>by {s.trading_name}</div>}
          <div>{[s.shop_category, s.neighbourhood?.name ? `${s.neighbourhood.name} (neighbourhood, approximate)` : null].filter(Boolean).join(" · ")}</div>
          <div data-testid="discovery-profile-hours">
            {s.hours.state === "unknown" ? "Opening hours not published" : s.hours.open_now ? "Open now" : "Closed now"}
            {s.hours.next_change_at ? ` · changes at ${new Date(s.hours.next_change_at).toLocaleString()}` : ""}
          </div>
          <div data-testid="discovery-profile-fulfilment">
            Collection: {s.fulfilment.collection_offered === null ? "—" : s.fulfilment.collection_offered ? "yes" : "no"} · Delivery: {s.fulfilment.delivery_offered === null ? "—" : s.fulfilment.delivery_offered ? "yes" : "no"}
          </div>
          <div data-testid="discovery-profile-where" data-link-state={s.link?.state ?? "none"}>{s.building ? `In building ${s.building.wsp_id}${s.link?.development ? " (development identity)" : ""}` : whereNote(s)}</div>
          <div>{formatRating(s.rating)}</div>
          {s.description && <p className="m-0 mt-1 text-slate-400">{s.description}</p>}
          {onShowShop && s.location.status === "mapped" && (
            <button type="button" className="mt-1 text-signal-cyan hover:underline" onClick={() => onShowShop(s)} data-testid="discovery-profile-show-on-map">Show on map</button>
          )}
        </div>
      )}
      <h4 className="m-0 mt-2 text-[11px] uppercase tracking-wider text-slate-400">Catalogue</h4>
      {!items && <p className="m-0 text-[11px] text-slate-400" role="status" data-testid="discovery-catalogue-loading">Loading the catalogue…</p>}
      {items && items.items === null && <p className="m-0 text-[11px] text-amber-300" role="alert" data-testid="discovery-catalogue-error">{stateNote(items, "Catalogue")}</p>}
      {items?.items && items.items.length === 0 && <p className="m-0 text-[11px] text-slate-400" data-testid="discovery-catalogue-empty">No published items in stock.</p>}
      {items?.items && items.items.length > 0 && (
        <ul className="m-0 mt-1 flex list-none flex-col gap-1 p-0" data-testid="discovery-catalogue">
          {items.items.map((p) => (
            <li key={p.id} className="flex items-baseline justify-between gap-2 text-[11px] text-slate-200" data-testid="discovery-catalogue-item" data-item={p.id}>
              <span>{p.title} <ProvenanceBadge provenance={p.provenance} testId="discovery-catalogue-provenance" /></span>
              <span className="tabular-nums">{formatPrice(p.effective_price_cents, p.currency)}</span>
            </li>
          ))}
        </ul>
      )}
      {items?.items && items.nextCursor && (
        <button type="button" onClick={loadMore} disabled={more.busy} data-testid="discovery-catalogue-more"
          className="mt-1 rounded border border-wire-600 px-2 py-0.5 text-[11px] disabled:opacity-50">{more.busy ? "Loading…" : "More items"}</button>
      )}
      {more.error && <p className="m-0 text-[11px] text-amber-300" role="alert" data-testid="discovery-catalogue-more-error">More items are unavailable ({more.error}) — the list above is incomplete.</p>}
      <a href={shopPageUrl(shopId)} target="_blank" rel="noopener noreferrer" data-testid="discovery-profile-order"
        className="mt-2 inline-block rounded bg-signal-cyan/20 px-2 py-1 text-xs font-semibold text-signal-cyan hover:underline">
        Order: open the shop in Weespas (catalogue → basket → checkout) ↗
      </a>
    </section>
  );
}

export function DiscoveryWorkbench({ onClose, buildingsInView, onOpenBuilding, onShowShop, selectedShopId = null, viewBbox = null, onExploreStreet,
  profileRequest = null, deps = {} }: {
  onClose: () => void;
  /** Buildings with confirmed shops drawn now (the keyboard path to their markers). */
  buildingsInView: readonly { wspId: string; count: number; development?: boolean }[];
  onOpenBuilding: (wspId: string) => void;
  /** Select a shop on the map: fly to its own published point (or its confirmed building) and highlight it. */
  onShowShop?: (card: DiscoveryCard) => void;
  /** The shop selected on the map / in the list — highlighted here. */
  selectedShopId?: string | null;
  /** The current map view as the contract's bbox (null: the view is too wide, or unknown). */
  viewBbox?: string | null;
  /** Open the street exploration (search along a street). */
  onExploreStreet?: () => void;
  /** Open this shop's profile (asked from the map: a building popup or a shop point). `n` distinguishes repeats. */
  profileRequest?: { shopId: string; n: number } | null;
  deps?: WorkbenchDeps;
}) {
  const [mode, setMode] = useState<Mode>("shops");
  const [draft, setDraft] = useState<ShopFilters>({});
  const [scope, setScope] = useState<Scope>("everywhere");
  const [applied, setApplied] = useState<{ filters: ShopFilters; bbox: string | null }>({ filters: {}, bbox: null });
  const [areas, setAreas] = useState<Neighbourhoods | null>(null);
  const [shops, setShops] = useState<ListAnswer<DiscoveryCard> | null>(null);
  const [products, setProducts] = useState<ListAnswer<ProductCard> | null>(null);
  const [busy, setBusy] = useState(false);
  const [more, setMore] = useState<{ busy: boolean; error: string | null }>({ busy: false, error: null });
  const [profile, setProfile] = useState<string | null>(null);
  const [chosen, setChosen] = useState<string[]>([]);
  const [compared, setCompared] = useState<CompareAnswer | null>(null);
  const [chosenProducts, setChosenProducts] = useState<string[]>([]);
  const [comparedProducts, setComparedProducts] = useState<ListAnswer<ProductCard> | null>(null);
  const seq = useRef(0);
  const closeRef = useRef<HTMLButtonElement>(null);
  const listRef = useRef<HTMLDivElement>(null);

  useEffect(() => { closeRef.current?.focus(); }, []);
  useEffect(() => { void (deps.neighbourhoods ?? fetchNeighbourhoods)().then(setAreas); }, [deps.neighbourhoods]);
  useEffect(() => { if (profileRequest) setProfile(profileRequest.shopId); }, [profileRequest]);
  useEffect(() => {
    const n = ++seq.current;                      // only the LATEST search is shown: an older answer never overwrites it
    setBusy(true); setMore({ busy: false, error: null });
    const done = () => { if (n === seq.current) setBusy(false); };
    const opts = { limit: PAGE, ...(applied.bbox ? { bbox: applied.bbox } : {}) };
    if (mode === "shops") void (deps.shops ?? fetchShops)(applied.filters, opts).then((a) => { if (n === seq.current) setShops(a); }).finally(done);
    else void (deps.products ?? fetchProducts)(applied.filters, opts).then((a) => { if (n === seq.current) setProducts(a); }).finally(done);
  }, [mode, applied, deps.shops, deps.products]);
  const list = mode === "shops" ? shops : products;
  const loadMore = () => {
    const cursor = list?.nextCursor;
    if (!cursor || more.busy || busy) return;
    const n = seq.current;                        // a page belongs to the search it continues — dropped if that changed
    setMore({ busy: true, error: null });
    const opts = { limit: PAGE, cursor, ...(applied.bbox ? { bbox: applied.bbox } : {}) };
    if (mode === "shops") void (deps.shops ?? fetchShops)(applied.filters, opts).then((a) => {
      if (n !== seq.current) return;
      const m = merged(shops, a, (c) => c.shop_id);
      setShops(m.list); setMore({ busy: false, error: m.moreError });
    });
    else void (deps.products ?? fetchProducts)(applied.filters, opts).then((a) => {
      if (n !== seq.current) return;
      const m = merged(products, a, (p) => p.id);
      setProducts(m.list); setMore({ busy: false, error: m.moreError });
    });
  };
  const toggle = useCallback((id: string) => {
    setCompared(null);
    setChosen((c) => (c.includes(id) ? c.filter((x) => x !== id) : c.length < COMPARE_MAX ? [...c, id] : c));
  }, []);
  const toggleProduct = (id: string) => {
    setComparedProducts(null);
    setChosenProducts((c) => (c.includes(id) ? c.filter((x) => x !== id) : c.length < PRODUCT_COMPARE_MAX ? [...c, id] : c));
  };
  const set = (k: keyof ShopFilters) => (e: { target: { value: string } }) => setDraft((d) => ({ ...d, [k]: e.target.value || undefined }));
  const search = () => setApplied({ filters: { ...draft }, bbox: scope === "map" ? viewBbox : null });
  // map → list: the shop selected on the map is brought into view here
  useEffect(() => {
    if (!selectedShopId || !listRef.current) return;
    const node = [...listRef.current.querySelectorAll<HTMLElement>("[data-shop]")].find((el) => el.dataset.shop === selectedShopId);
    node?.scrollIntoView?.({ block: "nearest" });
  }, [selectedShopId, shops, products]);
  const wardsUnavailable = !!areas?.wards && !areas.wards.available;

  return (
    <aside role="dialog" aria-label="Discover shops" data-testid="discovery-workbench"
      className="pointer-events-auto flex max-h-[70vh] w-80 max-w-[90vw] flex-col overflow-hidden rounded-lg border border-wire-600 bg-ink-900/95 text-xs text-slate-200 shadow-xl shadow-black/50">
      <div className="flex items-center justify-between border-b border-wire-800 px-2.5 py-2">
        <h2 className="m-0 text-sm font-semibold">Discover shops</h2>
        <button ref={closeRef} type="button" onClick={onClose} data-testid="discovery-workbench-close" className="rounded border border-wire-600 px-1.5 text-[11px]">Close</button>
      </div>
      <div className="min-h-0 overflow-y-auto p-2.5" ref={listRef}>
        {buildingsInView.length > 0 && (
          <section aria-label="Buildings with shops in view" className="mb-2">
            <h3 className="m-0 text-[11px] uppercase tracking-wider text-slate-400">Buildings with shops in view</h3>
            <ul className="m-0 mt-1 flex list-none flex-col gap-1 p-0">
              {buildingsInView.map((b) => (
                <li key={b.wspId}><button type="button" onClick={() => onOpenBuilding(b.wspId)} data-testid="discovery-building-in-view" data-wsp={b.wspId} data-development={b.development ? "yes" : "no"}
                  className="w-full truncate rounded border border-wire-700 px-1.5 py-1 text-left hover:border-signal-cyan">{b.count} shop{b.count === 1 ? "" : "s"}{b.development ? " · Development data" : ""} · {b.wspId}</button></li>
              ))}
            </ul>
          </section>
        )}
        {profile ? <ShopProfile shopId={profile} onClose={() => setProfile(null)} onShowShop={onShowShop} deps={deps} /> : (
          <>
            <div role="tablist" aria-label="What to find" className="mb-2 flex gap-1">
              {(["shops", "products"] as const).map((m) => (
                <button key={m} role="tab" type="button" aria-selected={mode === m} onClick={() => setMode(m)} data-testid={`discovery-mode-${m}`}
                  className={`rounded px-2 py-0.5 ${mode === m ? "bg-signal-cyan/20 text-signal-cyan" : "text-slate-300"}`}>{m === "shops" ? "Shops" : "Products"}</button>
              ))}
            </div>
            <form className="grid grid-cols-2 gap-1.5" data-testid="discovery-filters" onSubmit={(e) => { e.preventDefault(); search(); }}>
              <label className="col-span-2 flex flex-col gap-0.5">{mode === "shops" ? "Shop or business name" : "Product"}
                <input value={draft.q ?? ""} onChange={set("q")} maxLength={80} data-testid="discovery-filter-q" placeholder={mode === "shops" ? "e.g. Kilimani Butchery" : "e.g. steak"}
                  className="rounded border border-wire-600 bg-ink-950 px-1.5 py-1" /></label>
              <label className="flex flex-col gap-0.5">Shop category
                <select value={draft.shop_category ?? ""} onChange={set("shop_category")} data-testid="discovery-filter-shop-category" className="rounded border border-wire-600 bg-ink-950 px-1 py-1">
                  <option value="">any</option>{SHOP_CATEGORIES.map((c) => <option key={c} value={c}>{c}</option>)}
                </select></label>
              <label className="flex flex-col gap-0.5">Product category
                <select value={draft.product_category ?? ""} onChange={set("product_category")} data-testid="discovery-filter-product-category" className="rounded border border-wire-600 bg-ink-950 px-1 py-1">
                  <option value="">any</option>{PRODUCT_CATEGORIES.map(([slug, name]) => <option key={slug} value={slug}>{name}</option>)}
                </select></label>
              <label className="col-span-2 flex flex-col gap-0.5" title={areas?.basis ?? undefined}>Neighbourhood (approximate area — not an official ward)
                <select value={draft.neighbourhood ?? ""} onChange={set("neighbourhood")} data-testid="discovery-filter-neighbourhood" className="rounded border border-wire-600 bg-ink-950 px-1 py-1"
                  disabled={!areas?.items}>
                  <option value="">{areas === null ? "loading…" : areas.items ? "any" : "unavailable"}</option>
                  {areas?.items?.map((a) => <option key={a.slug} value={a.slug}>{a.name}</option>)}
                </select></label>
              <label className="col-span-2 flex flex-col gap-0.5">Official ward
                {areas?.wards?.available
                  ? <input value={draft.ward ?? ""} onChange={set("ward")} maxLength={80} data-testid="discovery-filter-ward" className="rounded border border-wire-600 bg-ink-950 px-1.5 py-1" />
                  : <select disabled value="" data-testid="discovery-filter-ward" aria-describedby="discovery-ward-note" className="rounded border border-wire-600 bg-ink-950 px-1 py-1 opacity-60">
                      <option value="">{areas === null ? "loading…" : "unavailable"}</option>
                    </select>}
              </label>
              <p id="discovery-ward-note" className="col-span-2 m-0 text-[10px] text-slate-400" data-testid="discovery-ward-unavailable">
                Official ward: {wardsUnavailable ? "filter unavailable — no admitted ward boundaries" : areas?.wards?.available ? "available" : "unknown"}
              </p>
              <fieldset className="col-span-2 m-0 flex flex-wrap items-center gap-x-3 gap-y-1 border-0 p-0" data-testid="discovery-scope">
                <legend className="mb-0.5 p-0">Where</legend>
                <label className="flex items-center gap-1"><input type="radio" name="discovery-scope" checked={scope === "everywhere"} onChange={() => setScope("everywhere")} data-testid="discovery-scope-everywhere" /> Everywhere</label>
                <label className="flex items-center gap-1" title={viewBbox ? undefined : "Zoom in: the map view is too wide to search as an area"}>
                  <input type="radio" name="discovery-scope" checked={scope === "map"} disabled={!viewBbox} onChange={() => setScope("map")} data-testid="discovery-scope-map" /> Only in the map view{viewBbox ? "" : " (zoom in)"}
                </label>
              </fieldset>
              <button type="submit" className="col-span-2 rounded border border-signal-cyan px-2 py-1 text-signal-cyan" data-testid="discovery-search">Search</button>
              {onExploreStreet && (
                <button type="button" onClick={onExploreStreet} data-testid="discovery-explore-street"
                  className="col-span-2 rounded border border-wire-600 px-2 py-1 text-slate-200 hover:border-signal-cyan">Search along a street (trace it on the map)</button>
              )}
            </form>
            <div className="mt-2" aria-live="polite" data-testid="discovery-results-state" data-state={busy ? "loading" : list?.state ?? "idle"} data-scope={applied.bbox ? "map" : "everywhere"}>
              {busy && <p className="m-0 text-[11px] text-slate-400">Searching…</p>}
              {!busy && stateNote(list, mode === "shops" ? "Shops" : "Products") && (
                <p className="m-0 text-[11px] text-amber-300" data-testid="discovery-results-unavailable">{stateNote(list, mode === "shops" ? "Shops" : "Products")}</p>
              )}
              {!busy && list?.items && list.items.length === 0 && <p className="m-0 text-[11px] text-slate-400" data-testid="discovery-results-empty">No {mode} match these filters{applied.bbox ? " in the map view" : ""}.</p>}
              {!busy && list?.items && list.items.length > 0 && (
                <p className="m-0 text-[10px] text-slate-500" data-testid="discovery-results-count">{list.items.length} shown{list.nextCursor ? " — more available" : ""}{applied.bbox ? " · in the map view" : ""}</p>
              )}
            </div>
            {mode === "shops" && shops?.items && shops.items.length > 0 && (
              <ul className="m-0 mt-1 flex list-none flex-col gap-2 p-0" data-testid="discovery-results">
                {shops.items.map((c) => (
                  <div key={c.shop_id}>
                    <ShopCard card={c} selected={chosen.includes(c.shop_id)} onToggle={toggle} compareFull={chosen.length >= COMPARE_MAX} testId="discovery-result"
                      current={selectedShopId === c.shop_id} note={whereNote(c)} />
                    <div className="mt-0.5 flex gap-2 text-[11px]">
                      <button type="button" className="text-signal-cyan hover:underline" onClick={() => setProfile(c.shop_id)} data-testid="discovery-open-profile">Profile and catalogue</button>
                      {onShowShop && c.location.status === "mapped" && <button type="button" className="text-signal-cyan hover:underline" onClick={() => onShowShop(c)} data-testid="discovery-show-on-map" aria-pressed={selectedShopId === c.shop_id}>Show on map</button>}
                    </div>
                  </div>
                ))}
              </ul>
            )}
            {mode === "products" && products?.items && products.items.length > 0 && (
              <ul className="m-0 mt-1 flex list-none flex-col gap-1.5 p-0" data-testid="discovery-product-results">
                {products.items.map((p) => (
                  <li key={p.id} className={`rounded border px-2 py-1.5 ${selectedShopId === p.shop_id ? "border-signal-cyan bg-signal-cyan/10" : "border-wire-700"}`} data-testid="discovery-product" data-shop={p.shop_id} data-item={p.id}
                    data-development={p.provenance.development_data === true ? "yes" : p.provenance.development_data === false ? "no" : "unknown"}>
                    <ProvenanceBadge provenance={p.provenance} />
                    <div className="flex justify-between gap-2"><span className="font-semibold">{p.title}</span><span className="tabular-nums">{formatPrice(p.effective_price_cents, p.currency)}</span></div>
                    <div className="text-[11px] text-slate-400">{p.shop.name}{p.shop.neighbourhood ? ` · ${p.shop.neighbourhood.name}` : ""}</div>
                    <div className="mt-0.5 flex flex-wrap items-center gap-2 text-[11px]">
                      <button type="button" className="text-signal-cyan hover:underline" onClick={() => setProfile(p.shop_id)} data-testid="discovery-product-open-profile">The shop's profile and catalogue</button>
                      {onShowShop && p.shop.location.status === "mapped" && <button type="button" className="text-signal-cyan hover:underline" onClick={() => onShowShop(p.shop)} data-testid="discovery-product-show-on-map">Show the shop on the map</button>}
                      <label className="flex items-center gap-1 text-slate-300">
                        <input type="checkbox" checked={chosenProducts.includes(p.id)} disabled={!chosenProducts.includes(p.id) && chosenProducts.length >= PRODUCT_COMPARE_MAX}
                          onChange={() => toggleProduct(p.id)} data-testid="discovery-product-compare-toggle" aria-label={`Compare ${p.title}`} /> Compare
                      </label>
                    </div>
                  </li>
                ))}
              </ul>
            )}
            {!busy && list?.items && list.nextCursor && (
              <button type="button" onClick={loadMore} disabled={more.busy} data-testid="discovery-load-more"
                className="mt-2 w-full rounded border border-wire-600 px-2 py-1 disabled:opacity-50">{more.busy ? "Loading…" : `Load more ${mode}`}</button>
            )}
            {more.error && <p className="m-0 mt-1 text-[11px] text-amber-300" role="alert" data-testid="discovery-load-more-error">More {mode} are unavailable ({more.error}) — the list above is incomplete, not complete.</p>}
            {mode === "shops" && chosen.length > 0 && (
              <div className="mt-2 border-t border-wire-800 pt-2">
                <button type="button" disabled={chosen.length < 2} data-testid="discovery-workbench-compare"
                  onClick={() => { void (deps.compare ?? fetchCompare)(chosen).then(setCompared); }}
                  className="rounded border border-wire-600 px-2 py-0.5 disabled:opacity-50">Compare {chosen.length} shop{chosen.length === 1 ? "" : "s"}</button>
                {compared && <div className="mt-2"><CompareTable answer={compared} /></div>}
              </div>
            )}
            {mode === "products" && chosenProducts.length > 0 && (
              <div className="mt-2 border-t border-wire-800 pt-2">
                <button type="button" disabled={chosenProducts.length < 2} data-testid="discovery-product-compare"
                  onClick={() => { void (deps.productCompare ?? fetchProductCompare)(chosenProducts).then(setComparedProducts); }}
                  className="rounded border border-wire-600 px-2 py-0.5 disabled:opacity-50">Compare {chosenProducts.length} product{chosenProducts.length === 1 ? "" : "s"}</button>
                {comparedProducts && (comparedProducts.items
                  ? comparedProducts.items.length < chosenProducts.length
                    ? <p className="m-0 mt-1 text-[11px] text-amber-300" data-testid="discovery-product-compare-partial">{chosenProducts.length - comparedProducts.items.length} of the chosen products {chosenProducts.length - comparedProducts.items.length === 1 ? "is" : "are"} no longer on offer.</p>
                    : null
                  : <p className="m-0 mt-1 text-[11px] text-amber-300" role="alert" data-testid="discovery-product-compare-error">The comparison is unavailable ({comparedProducts.reason ?? comparedProducts.state}).</p>)}
                {comparedProducts?.items && comparedProducts.items.length > 0 && <div className="mt-2"><ProductCompareTable products={comparedProducts.items} /></div>}
              </div>
            )}
          </>
        )}
      </div>
    </aside>
  );
}
