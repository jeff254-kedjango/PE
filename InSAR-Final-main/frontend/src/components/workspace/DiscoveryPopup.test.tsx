// M11 / WP-C11 — the multi-shop popup of a Twin City building and the street exploration panel (component tests with
// SYNTHETIC cards; the network functions are handed in — these are NOT browser tests).
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { parseCard, type CompareAnswer, type DiscoveryCard, type StreetAnswer } from "../../lib/workspace/commerceDiscovery";
import { DiscoveryPopup } from "./DiscoveryPopup";
import { StreetExplorer, TRACE_LAYER, TRACE_SOURCE, type TraceMap } from "./StreetExplorer";

const W = "wsp:building:01J0C11TEST0000000000000C8";
const card = (i: number, biz: string, wsp: string | null = W): DiscoveryCard => parseCard({
  shop_id: `s${i}`, business_id: biz, trading_name: `Business ${biz}`, name: `Shop ${i}`, shop_category: "butchery", description: null,
  media: { avatar_url: null, banner_url: null }, location: { status: "mapped", lat: -1.29, lng: 36.82, basis: "shop_published_point" },
  building: wsp ? { wsp_id: wsp, floor: String(i), unit: null, shop_number: null, entrance: null, wayfinding: null } : null,
  ...(wsp ? { building_identity: { state: "eligible", development_data: false } } : {}), provenance: { development_data: false, basis: "synthetic_provenance" },
  neighbourhood: null, rating: { average: null, count: 0, available: true, basis: "verified_purchase", scope: "seller" },
})!;

describe("DiscoveryPopup", () => {
  it.each([1, 3, 8])("a building with %i eligible shops lists exactly that many separate cards", (n) => {
    const cards = Array.from({ length: n }, (_, i) => card(i, i % 2 ? "biz-b" : "biz-a"));
    render(<DiscoveryPopup wspId={W} cards={cards} onClose={() => undefined} />);
    const list = screen.getAllByTestId("discovery-card");
    expect(list).toHaveLength(n);
    expect(new Set(list.map((l) => l.dataset.shop)).size).toBe(n);
    expect(screen.getByTestId("discovery-popup-summary")).toHaveTextContent(`${n} shop${n === 1 ? "" : "s"} of ${n === 1 ? 1 : 2} business`);
    for (const a of screen.getAllByTestId("discovery-card-open")) expect(a.getAttribute("href")).toMatch(/\/trade\/shops\/s\d$/);
    // one shop: nothing to compare
    if (n === 1) expect(screen.queryByTestId("discovery-compare")).toBeNull();
  });

  it("compares up to four chosen shops through the contract", async () => {
    const cards = Array.from({ length: 6 }, (_, i) => card(i, `biz-${i}`));
    const answer: CompareAnswer = { error: null, shops: cards.slice(0, 2).map((c) => ({ ...c,
      hours: { state: "open", open_now: true, next_change_at: null }, fulfilment: { collection_offered: true, delivery_offered: false },
      catalogue: { published_items: 2, product_categories: ["meat-fish"], price_range_cents: { min: 45000, max: 120000 }, currency: "KES" } })) };
    const compare = vi.fn(async () => answer);
    render(<DiscoveryPopup wspId={W} cards={cards} onClose={() => undefined} compare={compare} />);
    const toggles = screen.getAllByTestId("discovery-compare-toggle");
    expect(screen.getByTestId("discovery-compare")).toBeDisabled();
    for (const t of toggles.slice(0, 4)) await userEvent.click(t);
    expect(toggles[4]).toBeDisabled();                                  // at most four
    await userEvent.click(toggles[2]); await userEvent.click(toggles[3]);
    await userEvent.click(screen.getByTestId("discovery-compare"));
    expect(compare).toHaveBeenCalledWith(["s0", "s1"]);
    const table = await screen.findByTestId("discovery-compare-table");
    expect(within(table).getAllByText("meat-fish")).toHaveLength(2);
    expect(table).toHaveTextContent("KES 450 – KES 1,200");
    expect(table).toHaveTextContent("No verified ratings yet");
  });

  it("closes on Escape", async () => {
    const onClose = vi.fn();
    render(<DiscoveryPopup wspId={W} cards={[card(1, "a")]} onClose={onClose} />);
    await userEvent.keyboard("{Escape}");
    expect(onClose).toHaveBeenCalled();
  });
});

function fakeMap() {
  const handlers: ((e: { lngLat: { lng: number; lat: number } }) => void)[] = [];
  const sources = new Map<string, { data: unknown; setData(d: unknown): void }>();
  const layers = new Set<string>();
  const map: TraceMap & { click(lng: number, lat: number): void; sources: typeof sources; layers: typeof layers } = {
    on: (_t, fn) => { handlers.push(fn); },
    off: (_t, fn) => { const i = handlers.indexOf(fn); if (i >= 0) handlers.splice(i, 1); },
    getSource: (id) => sources.get(id),
    addSource: (id, s) => { const src = { data: (s as { data: unknown }).data, setData(d: unknown) { src.data = d; } }; sources.set(id, src); },
    getLayer: (id) => (layers.has(id) ? {} : undefined),
    addLayer: (l) => { layers.add((l as { id: string }).id); },
    removeLayer: (id) => { layers.delete(id); },
    removeSource: (id) => { sources.delete(id); },
    click: (lng, lat) => act(() => { for (const h of [...handlers]) h({ lngLat: { lng, lat } }); }),
    sources, layers,
  };
  return map;
}

describe("StreetExplorer", () => {
  it("traces a street on the map, draws it, and lists the shops along it in order — linked and unlinked", async () => {
    const map = fakeMap();
    const answer: StreetAnswer = { error: null, partial: false, truncated: false, lengthM: 1650,
      shops: [{ ...card(1, "a"), street: { along_m: 12, offset_m: 3 } }, { ...card(2, "b", null), street: { along_m: 480, offset_m: 9 } }] };
    const street = vi.fn(async () => answer);
    render(<StreetExplorer getMap={() => map} onClose={() => undefined} street={street} />);
    expect(screen.getByTestId("street-search")).toBeDisabled();
    await userEvent.click(screen.getByTestId("street-trace"));
    map.click(36.78, -1.2925);
    map.click(36.795, -1.2925);
    expect(map.layers.has(TRACE_LAYER)).toBe(true);
    expect((map.sources.get(TRACE_SOURCE)!.data as { features: { geometry: { coordinates: unknown } }[] }).features[0].geometry.coordinates)
      .toEqual([[36.78, -1.2925], [36.795, -1.2925]]);
    await userEvent.click(screen.getByTestId("street-search"));
    expect(street).toHaveBeenCalledWith([[36.78, -1.2925], [36.795, -1.2925]], 40);
    const items = await screen.findAllByTestId("street-shop");
    expect(items.map((i) => [i.dataset.shop, i.dataset.linked])).toEqual([["s1", "yes"], ["s2", "no"]]);
    expect(items[1]).toHaveTextContent("not linked to a building (its own published point)");
    // tracing stopped: further clicks add nothing
    map.click(36.80, -1.29);
    await userEvent.click(screen.getByTestId("street-clear"));
    expect(map.layers.has(TRACE_LAYER)).toBe(false);
  });

  it("says 'incomplete', never 'no shops', when the answer is partial; and says an empty street plainly", async () => {
    const map = fakeMap();
    let answer: StreetAnswer = { error: null, partial: true, truncated: false, lengthM: null, shops: [] };
    render(<StreetExplorer getMap={() => map} onClose={() => undefined} street={async () => answer} />);
    await userEvent.click(screen.getByTestId("street-trace"));
    map.click(36.78, -1.29); map.click(36.79, -1.29);
    await userEvent.click(screen.getByTestId("street-search"));
    expect(await screen.findByTestId("street-partial")).toHaveTextContent("incomplete");
    answer = { ...answer, partial: false };
    await userEvent.click(screen.getByTestId("street-search"));
    await waitFor(() => expect(screen.getByTestId("street-empty")).toBeInTheDocument());
  });
});
