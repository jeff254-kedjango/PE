// M11 / WP-C11 — the Twin discovery workbench. SYNTHETIC fixtures; component tests (not browser evidence).
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { DiscoveryWorkbench } from "./DiscoveryWorkbench";
import { parseCard, type DiscoveryCard, type ListAnswer, type ProductCard } from "../../lib/workspace/commerceDiscovery";

const W = "wsp:building:01J0C11TEST0000000000000A1";
const card = (id: string, wsp: string | null = null, extra: Record<string, unknown> = {}): DiscoveryCard => parseCard({
  shop_id: id, business_id: `biz-${id}`, trading_name: "Synthetic Traders", name: `Shop ${id}`, shop_category: "butchery", description: null,
  media: {}, location: { status: "mapped", lat: -1.29, lng: 36.78, basis: "shop_published_point" },
  building: wsp ? { wsp_id: wsp } : null, ...(wsp ? { building_identity: { state: "eligible", development_data: false } } : {}),
  provenance: { development_data: false, basis: "synthetic_provenance" }, neighbourhood: { slug: "kilimani", name: "Kilimani" },
  rating: { average: null, count: 0, available: true, basis: "verified_purchase", scope: "seller" }, ...extra,
})!;
const ok = <T,>(items: T[]): ListAnswer<T> => ({ items, state: "ok", reason: null, nextCursor: null });
const areas = async () => ({ items: [{ slug: "kilimani", name: "Kilimani" }], basis: "approximate", state: "ok" as const, reason: null,
  wards: { available: false, reason: "no admitted ward boundary" } });

function deps(over: Record<string, unknown> = {}) {
  return {
    shops: vi.fn(async () => ok([card("s1"), card("s2", W)])),
    products: vi.fn(async (): Promise<ListAnswer<ProductCard>> => ok([])),
    neighbourhoods: vi.fn(areas),
    detail: vi.fn(async (id: string) => ({ shop: { ...card(id), hours: { state: "open", open_now: true, next_change_at: null },
      fulfilment: { collection_offered: true, delivery_offered: false } }, state: "ok", reason: null })),
    compare: vi.fn(async (ids: readonly string[]) => ({ error: null, shops: ids.map((id) => ({ ...card(id), hours: { state: "unknown", open_now: null, next_change_at: null },
      fulfilment: { collection_offered: null, delivery_offered: null }, catalogue: { published_items: 1, product_categories: ["meat-fish"], price_range_cents: null, currency: null } })) })),
    ...over,
  };
}
const renderIt = (d = deps(), extra: Partial<Parameters<typeof DiscoveryWorkbench>[0]> = {}) =>
  render(<DiscoveryWorkbench onClose={() => undefined} buildingsInView={[]} onOpenBuilding={() => undefined} deps={d as never} {...extra} />);

describe("DiscoveryWorkbench", () => {
  it("the four filter kinds reach the contract ('butchers in Kilimani'); the ward filter is said to be unavailable", async () => {
    const d = deps();
    renderIt(d);
    await screen.findAllByTestId("discovery-result");
    expect(screen.getByTestId("discovery-ward-unavailable")).toHaveTextContent("filter unavailable");
    await userEvent.selectOptions(screen.getByTestId("discovery-filter-shop-category"), "butchery");
    await userEvent.selectOptions(screen.getByTestId("discovery-filter-neighbourhood"), "kilimani");
    await userEvent.selectOptions(screen.getByTestId("discovery-filter-product-category"), "meat-fish");
    await userEvent.type(screen.getByTestId("discovery-filter-q"), "steak");
    await userEvent.click(screen.getByTestId("discovery-search"));
    await waitFor(() => expect(d.shops).toHaveBeenLastCalledWith({ shop_category: "butchery", neighbourhood: "kilimani", product_category: "meat-fish", q: "steak" }, { limit: 20 }));
    const notes = screen.getAllByTestId("discovery-card-note").map((n) => n.textContent);
    expect(notes).toEqual(["Own published location — not linked to a building", "In a building (linked and confirmed by the twin)"]);
  });

  it("unavailable is shown as unavailable, never as 'no shops'; an empty answer is 'no match'", async () => {
    renderIt(deps({ shops: vi.fn(async () => ({ items: null, state: "unavailable", reason: "commerce-timeout", nextCursor: null })) }));
    expect(await screen.findByTestId("discovery-results-unavailable")).toHaveTextContent("unavailable right now (commerce-timeout)");
    expect(screen.queryByTestId("discovery-results-empty")).toBeNull();
  });

  it("only the latest search is shown: a slower, older answer never overwrites it", async () => {
    let releaseFirst: (v: ListAnswer<DiscoveryCard>) => void = () => undefined;
    const shops = vi.fn()
      .mockImplementationOnce(() => new Promise((r) => { releaseFirst = r; }))
      .mockImplementation(async () => ok([card("new")]));
    renderIt(deps({ shops }));
    await userEvent.type(screen.getByTestId("discovery-filter-q"), "x");
    await userEvent.click(screen.getByTestId("discovery-search"));
    await screen.findByText("Shop new");
    releaseFirst(ok([card("old")]));
    await new Promise((r) => setTimeout(r, 30));
    expect(screen.queryByText("Shop old")).toBeNull();
    expect(screen.getByText("Shop new")).toBeInTheDocument();
  });

  it("profile: opening status, fulfilment, the public catalogue and the way to the basket in Weespas", async () => {
    const d = deps({ products: vi.fn(async (f: { shop_id?: string }) => ok(f.shop_id ? [{ id: "i1", shop_id: "s1", business_id: "biz-s1", title: "Sirloin steak",
      description: null, media_urls: [], product_category: "meat-fish", currency: "KES", price_cents: 120000, effective_price_cents: 120000, in_stock: true, has_variants: false, shop: card("s1"), provenance: { development_data: false } }] : [])) });
    renderIt(d);
    await userEvent.click((await screen.findAllByTestId("discovery-open-profile"))[0]);
    const profile = await screen.findByTestId("discovery-profile");
    await waitFor(() => expect(within(profile).getByTestId("discovery-profile-hours")).toHaveTextContent("Open now"));
    expect(within(profile).getByTestId("discovery-profile-fulfilment")).toHaveTextContent("Collection: yes · Delivery: no");
    expect(await within(profile).findByTestId("discovery-catalogue-item")).toHaveTextContent("Sirloin steak");
    expect(within(profile).getByTestId("discovery-profile-order").getAttribute("href")).toMatch(/\/trade\/shops\/s1$/);
  });

  it("comparison of chosen shops, and the keyboard path to the buildings with shops in view", async () => {
    const d = deps();
    const onOpenBuilding = vi.fn();
    renderIt(d, { buildingsInView: [{ wspId: W, count: 3 }], onOpenBuilding });
    for (const t of await screen.findAllByTestId("discovery-compare-toggle")) await userEvent.click(t);
    await userEvent.click(screen.getByTestId("discovery-workbench-compare"));
    expect(d.compare).toHaveBeenCalledWith(["s1", "s2"]);
    expect(await screen.findByTestId("discovery-compare-table")).toBeInTheDocument();
    const b = screen.getByTestId("discovery-building-in-view");
    b.focus();
    await userEvent.keyboard("{Enter}");
    expect(onOpenBuilding).toHaveBeenCalledWith(W);
  });
});
