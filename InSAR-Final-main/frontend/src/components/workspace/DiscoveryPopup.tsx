/**
 * The multi-shop popup of a Twin City building (M11 / WP-C11): every eligible shop the twin LINKED to the building's
 * permanent identity, each its OWN card (shop, business, category, floor / unit, the existing verified-purchase
 * rating), each opening the shop's page in the Weespas app (its catalogue → basket → order, the existing customer
 * path), and a side-by-side comparison of up to four of them. Published fields only — the cards are the contract's
 * (lib/workspace/commerceDiscovery.ts); nothing is joined by position.
 */
import { useEffect, useRef, useState } from "react";
import { CartIcon } from "./BuildingShops";
import { SHOP_CART_COLOUR } from "../../lib/workspace/twinShops";
import {
  fetchCompare, formatPrice, formatRating, shopPageUrl, type CompareAnswer, type DiscoveryCard,
} from "../../lib/workspace/commerceDiscovery";

const COMPARE_MAX = 4;

function where(c: DiscoveryCard): string {
  const b = c.building;
  if (!b) return "";
  return [b.floor ? `floor ${b.floor}` : null, b.unit ? `unit ${b.unit}` : null, b.shop_number ? `shop ${b.shop_number}` : null,
          b.entrance ? `entrance: ${b.entrance}` : null].filter(Boolean).join(" · ");
}

export function ShopCard({ card, selected, onToggle, compareFull, note, testId = "discovery-card" }: {
  card: DiscoveryCard; selected?: boolean; onToggle?: (shopId: string) => void; compareFull?: boolean; note?: string; testId?: string;
}) {
  const place = where(card);
  return (
    <li className="rounded border border-wire-700 px-2.5 py-2" data-testid={testId} data-shop={card.shop_id} data-business={card.business_id}
      data-linked={card.building ? "yes" : "no"}>
      {note && <div className="mb-0.5 text-[10px] text-slate-500" data-testid="discovery-card-note">{note}</div>}
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="font-semibold text-slate-100" data-testid="discovery-card-name">{card.name}</div>
          {card.trading_name && card.trading_name !== card.name && (
            <div className="text-[11px] text-slate-400" data-testid="discovery-card-business">by {card.trading_name}</div>
          )}
        </div>
        {onToggle && (
          <label className="flex shrink-0 items-center gap-1 text-[11px] text-slate-300">
            <input type="checkbox" checked={!!selected} disabled={!selected && compareFull} onChange={() => onToggle(card.shop_id)}
              data-testid="discovery-compare-toggle" aria-label={`Compare ${card.name}`} />
            Compare
          </label>
        )}
      </div>
      {(card.shop_category || place) && <div className="mt-0.5 text-[11px] text-slate-400">{[card.shop_category, place].filter(Boolean).join(" · ")}</div>}
      {card.building?.wayfinding && <div className="mt-0.5 text-[11px] text-slate-400">{card.building.wayfinding}</div>}
      <div className="mt-0.5 text-[11px] text-slate-300" data-testid="discovery-card-rating" title="The existing verified-purchase rating (a review per settled order), per seller">
        {formatRating(card.rating)}
      </div>
      <a href={shopPageUrl(card.shop_id)} target="_blank" rel="noopener noreferrer" data-testid="discovery-card-open"
        className="mt-2 inline-flex items-center gap-1 rounded px-2 py-1 text-xs font-semibold text-white hover:brightness-110 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-signal-cyan"
        style={{ background: SHOP_CART_COLOUR }}>
        Open the shop and its catalogue <span aria-hidden="true">↗</span>
      </a>
    </li>
  );
}

export function CompareTable({ answer }: { answer: CompareAnswer }) {
  if (answer.error) return <p className="m-0 text-[11px] text-amber-300" data-testid="discovery-compare-error">The comparison is unavailable ({answer.error}).</p>;
  const rows: [string, (s: CompareAnswer["shops"][number]) => string][] = [
    ["Business", (s) => s.trading_name ?? "—"],
    ["Category", (s) => s.shop_category ?? "—"],
    ["Open now", (s) => (s.hours.state === "unknown" ? "hours not published" : s.hours.open_now ? "open" : "closed")],
    ["Collection / delivery", (s) => `${s.fulfilment.collection_offered ? "collection" : "—"} / ${s.fulfilment.delivery_offered ? "delivery" : "—"}`],
    ["Published items", (s) => String(s.catalogue.published_items)],
    ["Product categories", (s) => s.catalogue.product_categories.join(", ") || "—"],
    ["Price range", (s) => (s.catalogue.price_range_cents ? `${formatPrice(s.catalogue.price_range_cents.min, s.catalogue.currency)} – ${formatPrice(s.catalogue.price_range_cents.max, s.catalogue.currency)}` : "—")],
    ["Verified rating", (s) => formatRating(s.rating)],
    ["Building", (s) => (s.building ? s.building.wsp_id : "not linked to a building")],
  ];
  return (
    <div className="overflow-x-auto" data-testid="discovery-compare-table">
      <table className="w-full border-collapse text-[11px]">
        <thead><tr><th className="p-1 text-left text-slate-400" />{answer.shops.map((s) => <th key={s.shop_id} className="p-1 text-left text-slate-100" data-shop={s.shop_id}>{s.name}</th>)}</tr></thead>
        <tbody>
          {rows.map(([label, value]) => (
            <tr key={label} className="border-t border-wire-800">
              <th scope="row" className="p-1 text-left font-normal text-slate-400">{label}</th>
              {answer.shops.map((s) => <td key={s.shop_id} className="break-all p-1 text-slate-200">{value(s)}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** The popup over a building: its shops (the contract's cards), a comparison of chosen ones. */
export function DiscoveryPopup({ wspId, cards, onClose, onSelectBuilding, compare = fetchCompare }: {
  wspId: string; cards: readonly DiscoveryCard[]; onClose: () => void; onSelectBuilding?: (wspId: string) => void;
  compare?: typeof fetchCompare;
}) {
  const closeRef = useRef<HTMLButtonElement>(null);
  const [chosen, setChosen] = useState<string[]>([]);
  const [answer, setAnswer] = useState<CompareAnswer | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    closeRef.current?.focus();
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);
  const toggle = (id: string) => { setAnswer(null); setChosen((c) => (c.includes(id) ? c.filter((x) => x !== id) : c.length < COMPARE_MAX ? [...c, id] : c)); };
  const businesses = new Set(cards.map((c) => c.business_id)).size;
  return (
    <div className="absolute inset-0 z-40 flex items-center justify-center bg-black/40 p-3" onClick={onClose} data-testid="discovery-popup-backdrop">
      <div role="dialog" aria-modal="true" aria-labelledby="discovery-popup-title" data-testid="discovery-popup" data-wsp={wspId}
        onClick={(e) => e.stopPropagation()}
        className="flex max-h-[85%] w-full max-w-md flex-col overflow-hidden rounded-lg border border-wire-600 bg-ink-900 text-sm text-slate-200 shadow-2xl shadow-black/60">
        <div className="flex items-start justify-between gap-2 border-b border-wire-800 px-3 py-2.5">
          <div className="min-w-0">
            <div className="flex items-center gap-1.5 text-[11px] uppercase tracking-[0.2em] text-slate-400">
              <span style={{ color: SHOP_CART_COLOUR }}><CartIcon size={14} /></span>Shops in this building
            </div>
            <h2 id="discovery-popup-title" className="m-0 mt-1 break-all text-sm font-semibold text-slate-100" data-testid="discovery-popup-building">Building {wspId}</h2>
            <p className="m-0 mt-0.5 text-[11px] text-slate-400" data-testid="discovery-popup-summary">
              {cards.length} shop{cards.length === 1 ? "" : "s"} of {businesses} business{businesses === 1 ? "" : "es"} · linked to this permanent building identity by the twin; identity confirmed active and admitted
            </p>
          </div>
          <button ref={closeRef} type="button" onClick={onClose} aria-label="Close the list of shops" data-testid="discovery-popup-close"
            className="shrink-0 rounded border border-wire-600 px-2 py-0.5 text-xs text-slate-300 hover:border-signal-cyan focus-visible:outline focus-visible:outline-2 focus-visible:outline-signal-cyan">
            Close
          </button>
        </div>
        <ul className="m-0 flex min-h-0 list-none flex-col gap-2 overflow-y-auto p-3" data-testid="discovery-popup-list">
          {cards.map((c) => <ShopCard key={c.shop_id} card={c} selected={chosen.includes(c.shop_id)} onToggle={cards.length > 1 ? toggle : undefined} compareFull={chosen.length >= COMPARE_MAX} />)}
        </ul>
        {cards.length > 1 && (
          <div className="border-t border-wire-800 px-3 py-2">
            <button type="button" disabled={chosen.length < 2 || busy} data-testid="discovery-compare"
              onClick={() => { setBusy(true); void compare(chosen).then((a) => { setAnswer(a); setBusy(false); }); }}
              className="rounded border border-wire-600 px-2 py-0.5 text-xs text-slate-200 enabled:hover:border-signal-cyan disabled:opacity-50">
              {busy ? "Comparing…" : `Compare ${chosen.length >= 2 ? chosen.length : ""} shops`.replace("  ", " ")}
            </button>
            {answer && <div className="mt-2"><CompareTable answer={answer} /></div>}
          </div>
        )}
        {onSelectBuilding && (
          <div className="border-t border-wire-800 px-3 py-2">
            <button type="button" onClick={() => onSelectBuilding(wspId)} data-testid="discovery-popup-select"
              className="text-xs text-signal-cyan hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-signal-cyan">
              Select this building (its identity and InSAR status)
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
