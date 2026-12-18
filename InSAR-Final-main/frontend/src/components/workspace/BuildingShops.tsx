/**
 * The shops of one building of the 3D city: the cart icon drawn over a building that holds shops, and the dialog its
 * click opens — the building, and every shop commerce links to the building's permanent identity, each with a link to
 * the shop's page in the Weespas app. Nothing here is joined by position.
 */
import { useEffect, useRef } from "react";
import { SHOP_CART_COLOUR, shopProfileUrl, type BuildingShop } from "../../lib/workspace/twinShops";

/** A shopping cart (24 × 24), drawn in the current colour. */
export function CartIcon({ size = 18 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth={2.2} strokeLinecap="round" strokeLinejoin="round"
      data-testid="shop-cart-icon">
      <circle cx="9" cy="20" r="1.4" fill="currentColor" />
      <circle cx="18" cy="20" r="1.4" fill="currentColor" />
      <path d="M2.5 3h3l2.6 11.4a1.6 1.6 0 0 0 1.6 1.2h8.1a1.6 1.6 0 0 0 1.6-1.2L21 7H6.4" />
    </svg>
  );
}

/** The marker button over a building with shops (positioned by the map; see WorkspaceMap). */
export function ShopCartButton({ wspId, count, onOpen, development = false, selected = false }: {
  wspId: string; count: number; onOpen: (wspId: string) => void;
  /** A DEVELOPMENT building identity (development tap): the marker says so, visibly and to assistive technology. */
  development?: boolean;
  /** The building of the shop selected in the list (map ↔ list selection). */
  selected?: boolean;
}) {
  return (
    <button type="button" data-testid="shop-cart" data-wsp={wspId} data-count={count} data-development={development ? "yes" : "no"}
      data-selected={selected ? "yes" : "no"} aria-current={selected ? "true" : undefined}
      aria-label={`${count} shop${count === 1 ? "" : "s"} in this building${development ? " (development data)" : ""} — list ${count === 1 ? "it" : "them"}`}
      title={`${count} shop${count === 1 ? "" : "s"} in this building${development ? " — DEVELOPMENT DATA (a development building identity)" : ""}`}
      onClick={(e) => { e.stopPropagation(); onOpen(wspId); }}
      onPointerDown={(e) => e.stopPropagation()}
      className={`pointer-events-auto relative flex h-8 w-8 [@media(pointer:coarse)]:h-11 [@media(pointer:coarse)]:w-11 items-center justify-center rounded-full border-2 bg-white shadow-lg shadow-black/50 transition-transform duration-150 hover:scale-110 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-signal-cyan motion-reduce:transition-none ${development ? "border-dashed border-fuchsia-500" : "border-white"} ${selected ? "ring-4 ring-signal-cyan" : ""}`}
      style={{ color: SHOP_CART_COLOUR }}>
      <CartIcon />
      {development && (
        <span className="absolute -bottom-2 left-1/2 -translate-x-1/2 rounded bg-fuchsia-700 px-1 text-[8px] font-bold uppercase leading-[0.8rem] tracking-wider text-white"
          data-testid="shop-cart-development">Dev</span>
      )}
      {count > 1 && (
        <span className="absolute -right-1.5 -top-1.5 min-w-[1.1rem] rounded-full px-1 text-[10px] font-bold leading-[1.1rem] text-white" style={{ background: SHOP_CART_COLOUR }}
          data-testid="shop-cart-count">{count}</span>
      )}
      {/* the stem: the marker floats over the roof it belongs to */}
      <span aria-hidden="true" className="absolute left-1/2 top-full h-2.5 w-0.5 -translate-x-1/2" style={{ background: SHOP_CART_COLOUR }} />
    </button>
  );
}

/** The dialog: the building, and its shops. */
export function BuildingShopsDialog({ wspId, shops, onClose, onSelectBuilding }: {
  wspId: string; shops: readonly BuildingShop[]; onClose: () => void; onSelectBuilding?: (wspId: string) => void;
}) {
  const closeRef = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    closeRef.current?.focus();
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);
  const where = (s: BuildingShop) => [s.floor ? `floor ${s.floor}` : null, s.unit ? `unit ${s.unit}` : null, s.shop_number ? `shop ${s.shop_number}` : null,
                                      s.entrance ? `entrance: ${s.entrance}` : null].filter(Boolean).join(" · ");
  return (
    <div className="absolute inset-0 z-40 flex items-center justify-center bg-black/40 p-3" onClick={onClose} data-testid="shops-dialog-backdrop">
      <div role="dialog" aria-modal="true" aria-labelledby="shops-dialog-title" data-testid="shops-dialog" data-wsp={wspId}
        onClick={(e) => e.stopPropagation()}
        className="flex max-h-[80%] w-full max-w-sm flex-col overflow-hidden rounded-lg border border-wire-600 bg-ink-900 text-sm text-slate-200 shadow-2xl shadow-black/60">
        <div className="flex items-start justify-between gap-2 border-b border-wire-800 px-3 py-2.5">
          <div className="min-w-0">
            <div className="flex items-center gap-1.5 text-[11px] uppercase tracking-[0.2em] text-slate-400">
              <span style={{ color: SHOP_CART_COLOUR }}><CartIcon size={14} /></span>Shops in this building
            </div>
            <h2 id="shops-dialog-title" className="m-0 mt-1 break-all text-sm font-semibold text-slate-100" data-testid="shops-dialog-building">Building {wspId}</h2>
            <p className="m-0 mt-0.5 text-[11px] text-slate-400">Permanent building identity · {shops.length} shop{shops.length === 1 ? "" : "s"} linked to it by Weespas commerce</p>
          </div>
          <button ref={closeRef} type="button" onClick={onClose} aria-label="Close the list of shops" data-testid="shops-dialog-close"
            className="shrink-0 rounded border border-wire-600 px-2 py-0.5 text-xs text-slate-300 hover:border-signal-cyan focus-visible:outline focus-visible:outline-2 focus-visible:outline-signal-cyan">
            Close
          </button>
        </div>
        <ul className="m-0 flex min-h-0 list-none flex-col gap-2 overflow-y-auto p-3" data-testid="shops-dialog-list">
          {shops.map((s) => (
            <li key={s.shop_id} className="rounded border border-wire-700 px-2.5 py-2" data-testid="shops-dialog-shop" data-shop={s.shop_id}>
              <div className="font-semibold text-slate-100">{s.name}</div>
              {(s.category || where(s)) && <div className="mt-0.5 text-[11px] text-slate-400">{[s.category, where(s)].filter(Boolean).join(" · ")}</div>}
              {s.wayfinding && <div className="mt-0.5 text-[11px] text-slate-400">{s.wayfinding}</div>}
              <a href={shopProfileUrl(s.shop_id)} target="_blank" rel="noopener noreferrer" data-testid="shops-dialog-link"
                className="mt-2 inline-flex items-center gap-1 rounded px-2 py-1 text-xs font-semibold text-white hover:brightness-110 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-signal-cyan"
                style={{ background: SHOP_CART_COLOUR }}>
                Open the shop <span aria-hidden="true">↗</span>
              </a>
            </li>
          ))}
        </ul>
        {onSelectBuilding && (
          <div className="border-t border-wire-800 px-3 py-2">
            <button type="button" onClick={() => onSelectBuilding(wspId)} data-testid="shops-dialog-select"
              className="text-xs text-signal-cyan hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-signal-cyan">
              Select this building (its identity and InSAR status)
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
