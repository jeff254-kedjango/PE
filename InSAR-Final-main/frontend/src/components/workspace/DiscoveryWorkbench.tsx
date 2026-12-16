/**
 * The Twin discovery workbench (M11 / WP-C11): PE's own shops and products, searched with the contract's four filter
 * kinds — shop category, product category, NEIGHBOURHOOD (Commerce's approximate development areas, never official
 * wards: the official ward filter is shown as unavailable) and free text — a shop's profile (opening status,
 * fulfilment) and public catalogue, a side-by-side comparison of up to four shops, the buildings with confirmed shops
 * in view (the keyboard path to the building markers), and the way into the EXISTING Weespas shop page → basket →
 * checkout. Everything is asked through Weespas (lib/workspace/commerceDiscovery.ts); loading, empty, unavailable and
 * refused states are each shown as such — an unavailable answer is never shown as "no shops".
 */
import { useCallback, useEffect, useRef, useState } from "react";
import {
  PRODUCT_CATEGORIES, SHOP_CATEGORIES, fetchCompare, fetchNeighbourhoods, fetchProducts, fetchShopDetail, fetchShops,
  formatPrice, formatRating, shopPageUrl, type CompareAnswer, type DiscoveryCard, type ListAnswer, type Neighbourhoods,
  type ProductCard, type ShopDetail, type ShopFilters,
} from "../../lib/workspace/commerceDiscovery";
import { CompareTable, ShopCard } from "./DiscoveryPopup";

const COMPARE_MAX = 4;
type Mode = "shops" | "products";

export interface WorkbenchDeps {
  shops?: typeof fetchShops; products?: typeof fetchProducts; neighbourhoods?: typeof fetchNeighbourhoods;
  detail?: typeof fetchShopDetail; compare?: typeof fetchCompare;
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

export function ShopProfile({ shopId, onClose, deps = {} }: { shopId: string; onClose: () => void; deps?: WorkbenchDeps }) {
  const [detail, setDetail] = useState<{ shop: ShopDetail | null; state: string; reason: string | null } | null>(null);
  const [items, setItems] = useState<ListAnswer<ProductCard> | null>(null);
  useEffect(() => {
    let alive = true;
    setDetail(null); setItems(null);
    void (deps.detail ?? fetchShopDetail)(shopId).then((d) => { if (alive) setDetail(d); });
    void (deps.products ?? fetchProducts)({ shop_id: shopId }, { limit: 50 }).then((p) => { if (alive) setItems(p); });
    return () => { alive = false; };
  }, [shopId, deps.detail, deps.products]);
  const s = detail?.shop;
  return (
    <section className="rounded border border-wire-700 p-2" data-testid="discovery-profile" data-shop={shopId} aria-label="Shop profile">
      <div className="flex items-start justify-between gap-2">
        <h3 className="m-0 text-sm font-semibold text-slate-100" data-testid="discovery-profile-name">{s?.name ?? "Shop"}</h3>
        <button type="button" onClick={onClose} className="rounded border border-wire-600 px-1.5 text-[11px] text-slate-300" data-testid="discovery-profile-close">Back</button>
      </div>
      {!detail && <p className="m-0 text-[11px] text-slate-400" data-testid="discovery-profile-loading">Loading the profile…</p>}
      {detail && !s && <p className="m-0 text-[11px] text-amber-300" data-testid="discovery-profile-error">The profile is unavailable ({detail.reason ?? detail.state}).</p>}
      {s && (
        <div className="mt-1 text-[11px] text-slate-300">
          {s.trading_name && <div>by {s.trading_name}</div>}
          <div>{[s.shop_category, s.neighbourhood?.name ? `${s.neighbourhood.name} (neighbourhood, approximate)` : null].filter(Boolean).join(" · ")}</div>
          <div data-testid="discovery-profile-hours">
            {s.hours.state === "unknown" ? "Opening hours not published" : s.hours.open_now ? "Open now" : "Closed now"}
            {s.hours.next_change_at ? ` · changes at ${new Date(s.hours.next_change_at).toLocaleString()}` : ""}
          </div>
          <div data-testid="discovery-profile-fulfilment">
            Collection: {s.fulfilment.collection_offered === null ? "—" : s.fulfilment.collection_offered ? "yes" : "no"} · Delivery: {s.fulfilment.delivery_offered === null ? "—" : s.fulfilment.delivery_offered ? "yes" : "no"}
          </div>
          <div>{s.building ? `In building ${s.building.wsp_id}` : s.location.status === "mapped" ? "Own published location (not linked to a building)" : "No published location"}</div>
          <div>{formatRating(s.rating)}</div>
          {s.description && <p className="m-0 mt-1 text-slate-400">{s.description}</p>}
        </div>
      )}
      <h4 className="m-0 mt-2 text-[11px] uppercase tracking-wider text-slate-400">Catalogue</h4>
      {!items && <p className="m-0 text-[11px] text-slate-400" data-testid="discovery-catalogue-loading">Loading the catalogue…</p>}
      {items && items.items === null && <p className="m-0 text-[11px] text-amber-300" data-testid="discovery-catalogue-error">{stateNote(items, "Catalogue")}</p>}
      {items?.items && items.items.length === 0 && <p className="m-0 text-[11px] text-slate-400" data-testid="discovery-catalogue-empty">No published items in stock.</p>}
      {items?.items && items.items.length > 0 && (
        <ul className="m-0 mt-1 flex list-none flex-col gap-1 p-0" data-testid="discovery-catalogue">
          {items.items.map((p) => (
            <li key={p.id} className="flex justify-between gap-2 text-[11px] text-slate-200" data-testid="discovery-catalogue-item" data-item={p.id}>
              <span>{p.title}</span><span className="tabular-nums">{formatPrice(p.effective_price_cents, p.currency)}</span>
            </li>
          ))}
        </ul>
      )}
      <a href={shopPageUrl(shopId)} target="_blank" rel="noopener noreferrer" data-testid="discovery-profile-order"
        className="mt-2 inline-block rounded bg-signal-cyan/20 px-2 py-1 text-xs font-semibold text-signal-cyan hover:underline">
        Order: open the shop in Weespas (catalogue → basket → checkout) ↗
      </a>
    </section>
  );
}

export function DiscoveryWorkbench({ onClose, buildingsInView, onOpenBuilding, onShowShop, deps = {} }: {
  onClose: () => void;
  /** Buildings with confirmed shops drawn now (the keyboard path to their markers). */
  buildingsInView: readonly { wspId: string; count: number }[];
  onOpenBuilding: (wspId: string) => void;
  /** Fly to a shop's own published point. */
  onShowShop?: (card: DiscoveryCard) => void;
  deps?: WorkbenchDeps;
}) {
  const [mode, setMode] = useState<Mode>("shops");
  const [draft, setDraft] = useState<ShopFilters>({});
  const [applied, setApplied] = useState<ShopFilters>({});
  const [areas, setAreas] = useState<Neighbourhoods | null>(null);
  const [shops, setShops] = useState<ListAnswer<DiscoveryCard> | null>(null);
  const [products, setProducts] = useState<ListAnswer<ProductCard> | null>(null);
  const [busy, setBusy] = useState(false);
  const [profile, setProfile] = useState<string | null>(null);
  const [chosen, setChosen] = useState<string[]>([]);
  const [compared, setCompared] = useState<CompareAnswer | null>(null);
  const seq = useRef(0);
  const closeRef = useRef<HTMLButtonElement>(null);

  useEffect(() => { closeRef.current?.focus(); }, []);
  useEffect(() => { void (deps.neighbourhoods ?? fetchNeighbourhoods)().then(setAreas); }, [deps.neighbourhoods]);
  useEffect(() => {
    const n = ++seq.current;                      // only the LATEST search is shown: an older answer never overwrites it
    setBusy(true);
    const done = () => { if (n === seq.current) setBusy(false); };
    if (mode === "shops") void (deps.shops ?? fetchShops)(applied).then((a) => { if (n === seq.current) setShops(a); }).finally(done);
    else void (deps.products ?? fetchProducts)(applied).then((a) => { if (n === seq.current) setProducts(a); }).finally(done);
  }, [mode, applied, deps.shops, deps.products]);
  const toggle = useCallback((id: string) => {
    setCompared(null);
    setChosen((c) => (c.includes(id) ? c.filter((x) => x !== id) : c.length < COMPARE_MAX ? [...c, id] : c));
  }, []);
  const set = (k: keyof ShopFilters) => (e: { target: { value: string } }) => setDraft((d) => ({ ...d, [k]: e.target.value || undefined }));
  const list = mode === "shops" ? shops : products;

  return (
    <aside role="dialog" aria-label="Discover shops" data-testid="discovery-workbench"
      className="pointer-events-auto flex max-h-[70vh] w-80 max-w-[90vw] flex-col overflow-hidden rounded-lg border border-wire-600 bg-ink-900/95 text-xs text-slate-200 shadow-xl shadow-black/50">
      <div className="flex items-center justify-between border-b border-wire-800 px-2.5 py-2">
        <h2 className="m-0 text-sm font-semibold">Discover shops</h2>
        <button ref={closeRef} type="button" onClick={onClose} data-testid="discovery-workbench-close" className="rounded border border-wire-600 px-1.5 text-[11px]">Close</button>
      </div>
      <div className="min-h-0 overflow-y-auto p-2.5">
        {buildingsInView.length > 0 && (
          <section aria-label="Buildings with shops in view" className="mb-2">
            <h3 className="m-0 text-[11px] uppercase tracking-wider text-slate-400">Buildings with shops in view</h3>
            <ul className="m-0 mt-1 flex list-none flex-col gap-1 p-0">
              {buildingsInView.map((b) => (
                <li key={b.wspId}><button type="button" onClick={() => onOpenBuilding(b.wspId)} data-testid="discovery-building-in-view" data-wsp={b.wspId}
                  className="w-full truncate rounded border border-wire-700 px-1.5 py-1 text-left hover:border-signal-cyan">{b.count} shop{b.count === 1 ? "" : "s"} · {b.wspId}</button></li>
              ))}
            </ul>
          </section>
        )}
        {profile ? <ShopProfile shopId={profile} onClose={() => setProfile(null)} deps={deps} /> : (
          <>
            <div role="tablist" aria-label="What to find" className="mb-2 flex gap-1">
              {(["shops", "products"] as const).map((m) => (
                <button key={m} role="tab" type="button" aria-selected={mode === m} onClick={() => setMode(m)} data-testid={`discovery-mode-${m}`}
                  className={`rounded px-2 py-0.5 ${mode === m ? "bg-signal-cyan/20 text-signal-cyan" : "text-slate-300"}`}>{m === "shops" ? "Shops" : "Products"}</button>
              ))}
            </div>
            <form className="grid grid-cols-2 gap-1.5" data-testid="discovery-filters" onSubmit={(e) => { e.preventDefault(); setApplied({ ...draft }); }}>
              <label className="col-span-2 flex flex-col gap-0.5">Text
                <input value={draft.q ?? ""} onChange={set("q")} maxLength={80} data-testid="discovery-filter-q" placeholder="e.g. steak, butcher"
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
              <p className="col-span-2 m-0 text-[10px] text-slate-400" data-testid="discovery-ward-unavailable">
                Official ward: {areas?.wards && !areas.wards.available ? "filter unavailable — no admitted ward boundaries" : areas?.wards?.available ? "available" : "unknown"}
              </p>
              <button type="submit" className="col-span-2 rounded border border-signal-cyan px-2 py-1 text-signal-cyan" data-testid="discovery-search">Search</button>
            </form>
            <div className="mt-2" aria-live="polite" data-testid="discovery-results-state" data-state={busy ? "loading" : list?.state ?? "idle"}>
              {busy && <p className="m-0 text-[11px] text-slate-400">Searching…</p>}
              {!busy && stateNote(list, mode === "shops" ? "Shops" : "Products") && (
                <p className="m-0 text-[11px] text-amber-300" data-testid="discovery-results-unavailable">{stateNote(list, mode === "shops" ? "Shops" : "Products")}</p>
              )}
              {!busy && list?.items && list.items.length === 0 && <p className="m-0 text-[11px] text-slate-400" data-testid="discovery-results-empty">No {mode} match these filters.</p>}
            </div>
            {mode === "shops" && shops?.items && shops.items.length > 0 && (
              <ul className="m-0 mt-1 flex list-none flex-col gap-2 p-0" data-testid="discovery-results">
                {shops.items.map((c) => (
                  <div key={c.shop_id}>
                    <ShopCard card={c} selected={chosen.includes(c.shop_id)} onToggle={toggle} compareFull={chosen.length >= COMPARE_MAX} testId="discovery-result"
                      note={c.building ? "In a building (linked by the twin)" : c.location.status === "mapped" ? "Own published location — not linked to a building" : "No published location"} />
                    <div className="mt-0.5 flex gap-2 text-[11px]">
                      <button type="button" className="text-signal-cyan hover:underline" onClick={() => setProfile(c.shop_id)} data-testid="discovery-open-profile">Profile and catalogue</button>
                      {onShowShop && c.location.status === "mapped" && <button type="button" className="text-signal-cyan hover:underline" onClick={() => onShowShop(c)} data-testid="discovery-show-on-map">Show on map</button>}
                    </div>
                  </div>
                ))}
              </ul>
            )}
            {mode === "products" && products?.items && products.items.length > 0 && (
              <ul className="m-0 mt-1 flex list-none flex-col gap-1.5 p-0" data-testid="discovery-product-results">
                {products.items.map((p) => (
                  <li key={p.id} className="rounded border border-wire-700 px-2 py-1.5" data-testid="discovery-product" data-shop={p.shop_id}>
                    <div className="flex justify-between gap-2"><span className="font-semibold">{p.title}</span><span className="tabular-nums">{formatPrice(p.effective_price_cents, p.currency)}</span></div>
                    <div className="text-[11px] text-slate-400">{p.shop.name}{p.shop.neighbourhood ? ` · ${p.shop.neighbourhood.name}` : ""}</div>
                    <button type="button" className="text-[11px] text-signal-cyan hover:underline" onClick={() => setProfile(p.shop_id)} data-testid="discovery-product-open-profile">The shop's profile and catalogue</button>
                  </li>
                ))}
              </ul>
            )}
            {mode === "shops" && chosen.length > 0 && (
              <div className="mt-2 border-t border-wire-800 pt-2">
                <button type="button" disabled={chosen.length < 2} data-testid="discovery-workbench-compare"
                  onClick={() => { void (deps.compare ?? fetchCompare)(chosen).then(setCompared); }}
                  className="rounded border border-wire-600 px-2 py-0.5 disabled:opacity-50">Compare {chosen.length} shop{chosen.length === 1 ? "" : "s"}</button>
                {compared && <div className="mt-2"><CompareTable answer={compared} /></div>}
              </div>
            )}
          </>
        )}
      </div>
    </aside>
  );
}
