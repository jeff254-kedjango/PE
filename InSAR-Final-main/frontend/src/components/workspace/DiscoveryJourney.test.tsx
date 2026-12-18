// WP-C11 (2026-12-17) — the completed discovery experience of the Twin workbench: continued browsing, area scope,
// map ↔ list selection, product discovery and comparison, the journey discovery → profile → catalogue → the Weespas
// shop page, and the "Development data" label on every surface. SYNTHETIC fixtures; jsdom component tests — NOT browser
// evidence (the real journey: twin/e2e/discovery-fullstack.live.cjs).
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { parseCard, parseProduct, type DiscoveryCard, type ListAnswer, type ProductCard } from "../../lib/workspace/commerceDiscovery";
import { ShopCartButton } from "./BuildingShops";
import { CompareTable, DiscoveryPopup, ProductCompareTable, ShopCard } from "./DiscoveryPopup";
import { DiscoveryWorkbench } from "./DiscoveryWorkbench";
import { StreetExplorer } from "./StreetExplorer";

const W = "wsp:building:01J0C11TEST0000000000000A1";
type Dev = boolean | null;
const rawCard = (id: string, dev: Dev = true, extra: Record<string, unknown> = {}) => ({
  shop_id: id, business_id: `biz-${id}`, trading_name: `Business ${id}`, name: `Shop ${id}`, shop_category: "butchery", description: null,
  media: {}, location: { status: "mapped", lat: -1.29, lng: 36.78, basis: "shop_published_point" }, building: null,
  neighbourhood: { slug: "kilimani", name: "Kilimani" }, rating: { average: null, count: 0, available: true, basis: "verified_purchase", scope: "seller" },
  provenance: dev === null ? undefined : { development_data: dev, basis: "synthetic_provenance" }, ...extra,
});
const card = (id: string, dev: Dev = true, extra: Record<string, unknown> = {}): DiscoveryCard => parseCard(rawCard(id, dev, extra))!;
const linked = (id: string, biz: string, dev = true) => card(id, dev, { business_id: biz, building: { wsp_id: W, floor: "1" }, building_identity: { state: "eligible", development_data: dev } });
const product = (id: string, shop: string, dev: Dev = true, cents = 1000): ProductCard => parseProduct({
  id, shop_id: shop, business_id: `biz-${shop}`, title: `Item ${id}`, media_urls: [], product_category: "meat-fish", currency: "KES", price_cents: cents,
  effective_price_cents: cents, in_stock: true, has_variants: false, shop: rawCard(shop, dev === true), provenance: dev === null ? undefined : { development_data: dev } })!;
const page = <T,>(items: T[], nextCursor: string | null = null): ListAnswer<T> => ({ items, state: "ok", reason: null, nextCursor });
const down = <T,>(reason: string): ListAnswer<T> => ({ items: null, state: "unavailable", reason, nextCursor: null });
const areas = async () => ({ items: [{ slug: "kilimani", name: "Kilimani" }], basis: "approximate", state: "ok" as const, reason: null,
  wards: { available: false, reason: "no admitted ward boundary" } });
const detail = async (id: string) => ({ shop: { ...card(id), hours: { state: "open", open_now: true, next_change_at: null },
  fulfilment: { collection_offered: true, delivery_offered: true } }, state: "ok", reason: null });

function deps(over: Record<string, unknown> = {}) {
  return { shops: vi.fn(async () => page([card("s1"), card("s2", false)])), products: vi.fn(async () => page<ProductCard>([])), neighbourhoods: vi.fn(areas),
    detail: vi.fn(detail), compare: vi.fn(), productCompare: vi.fn(), ...over };
}
const renderIt = (d = deps(), extra: Partial<Parameters<typeof DiscoveryWorkbench>[0]> = {}) =>
  render(<DiscoveryWorkbench onClose={() => undefined} buildingsInView={[]} onOpenBuilding={() => undefined} deps={d as never} {...extra} />);
const names = () => screen.getAllByTestId("discovery-card-name").map((n) => n.textContent);

describe("continued browsing (pagination)", () => {
  it("'Load more' continues with the contract's cursor and appends; the count says more are available", async () => {
    const shops = vi.fn()
      .mockResolvedValueOnce(page([card("s1"), card("s2")], "c1"))
      .mockResolvedValueOnce(page([card("s2"), card("s3")], "c2"))                      // an overlapping page never duplicates a card
      .mockResolvedValueOnce(page([card("s4")], null));
    renderIt(deps({ shops }));
    await screen.findAllByTestId("discovery-result");
    expect(screen.getByTestId("discovery-results-count")).toHaveTextContent("2 shown — more available");
    await userEvent.click(screen.getByTestId("discovery-load-more"));
    await waitFor(() => expect(names()).toEqual(["Shop s1", "Shop s2", "Shop s3"]));
    expect(shops.mock.calls[1]).toEqual([{}, { limit: 20, cursor: "c1" }]);
    await userEvent.click(screen.getByTestId("discovery-load-more"));
    await waitFor(() => expect(names()).toEqual(["Shop s1", "Shop s2", "Shop s3", "Shop s4"]));
    expect(shops.mock.calls[2]).toEqual([{}, { limit: 20, cursor: "c2" }]);
    expect(screen.queryByTestId("discovery-load-more")).toBeNull();                     // the last page: nothing more to load
    expect(screen.getByTestId("discovery-results-count")).toHaveTextContent("4 shown");
  });

  it("a page that cannot be loaded keeps what is shown and says the list is incomplete — never 'that is all'", async () => {
    const shops = vi.fn().mockResolvedValueOnce(page([card("s1")], "c1")).mockResolvedValueOnce(down("commerce-timeout"));
    renderIt(deps({ shops }));
    await screen.findAllByTestId("discovery-result");
    await userEvent.click(screen.getByTestId("discovery-load-more"));
    expect(await screen.findByTestId("discovery-load-more-error")).toHaveTextContent("unavailable (commerce-timeout) — the list above is incomplete");
    expect(names()).toEqual(["Shop s1"]);
    expect(screen.getByTestId("discovery-load-more")).toBeInTheDocument();              // it can be asked again
  });

  it("a page of an abandoned search never lands in the newer one (no stale result overwrites a newer one)", async () => {
    let releaseOldPage: (v: ListAnswer<DiscoveryCard>) => void = () => undefined;
    const shops = vi.fn()
      .mockResolvedValueOnce(page([card("old1")], "c1"))
      .mockImplementationOnce(() => new Promise((r) => { releaseOldPage = r; }))        // page 2 of the OLD search: slow
      .mockResolvedValueOnce(page([card("new1")], null));
    renderIt(deps({ shops }));
    await screen.findByText("Shop old1");
    await userEvent.click(screen.getByTestId("discovery-load-more"));
    await userEvent.type(screen.getByTestId("discovery-filter-q"), "n");
    await userEvent.click(screen.getByTestId("discovery-search"));
    await screen.findByText("Shop new1");
    releaseOldPage(page([card("old2")], null));
    await new Promise((r) => setTimeout(r, 30));
    expect(names()).toEqual(["Shop new1"]);
  });

  it("a shop's catalogue is browsed page by page", async () => {
    const products = vi.fn(async (f: { shop_id?: string }, o: { cursor?: string }) =>
      (!f.shop_id ? page<ProductCard>([]) : o.cursor ? page([product("i3", "s1")], null) : page([product("i1", "s1"), product("i2", "s1")], "k1")));
    renderIt(deps({ products }));
    await userEvent.click((await screen.findAllByTestId("discovery-open-profile"))[0]);
    await waitFor(() => expect(screen.getAllByTestId("discovery-catalogue-item")).toHaveLength(2));
    await userEvent.click(screen.getByTestId("discovery-catalogue-more"));
    await waitFor(() => expect(screen.getAllByTestId("discovery-catalogue-item")).toHaveLength(3));
    expect(products).toHaveBeenLastCalledWith({ shop_id: "s1" }, { limit: 20, cursor: "k1" });
    expect(screen.queryByTestId("discovery-catalogue-more")).toBeNull();
  });
});

describe("search: everywhere or in the map view; wards honestly unavailable; the street entry point", () => {
  it("'only in the map view' sends the view's bounding box; without a usable view the option is disabled", async () => {
    const d = deps();
    const { unmount } = renderIt(d, { viewBbox: "36.780000,-1.300000,36.800000,-1.280000" });
    await screen.findAllByTestId("discovery-result");
    expect(screen.getByTestId("discovery-results-state")).toHaveAttribute("data-scope", "everywhere");
    await userEvent.click(screen.getByTestId("discovery-scope-map"));
    await userEvent.click(screen.getByTestId("discovery-search"));
    await waitFor(() => expect(d.shops).toHaveBeenLastCalledWith({}, { limit: 20, bbox: "36.780000,-1.300000,36.800000,-1.280000" }));
    await waitFor(() => expect(screen.getByTestId("discovery-results-state")).toHaveAttribute("data-scope", "map"));
    unmount();
    renderIt(deps(), { viewBbox: null });
    await screen.findAllByTestId("discovery-result");
    expect(screen.getByTestId("discovery-scope-map")).toBeDisabled();
  });

  it("the official ward filter is a disabled, labelled control (unavailable is not zero); the street search is one click away", async () => {
    const onExploreStreet = vi.fn();
    renderIt(deps(), { onExploreStreet });
    await screen.findAllByTestId("discovery-result");
    const ward = screen.getByTestId("discovery-filter-ward");
    expect(ward).toBeDisabled();
    expect(ward).toHaveTextContent("unavailable");
    expect(screen.getByTestId("discovery-ward-unavailable")).toHaveTextContent("filter unavailable — no admitted ward boundaries");
    await userEvent.click(screen.getByTestId("discovery-explore-street"));
    expect(onExploreStreet).toHaveBeenCalledTimes(1);
  });

  it("an empty map-view search says so plainly; a refused ward filter is reported as unavailable, not as no shops", async () => {
    const shops = vi.fn().mockResolvedValueOnce(page<DiscoveryCard>([])).mockResolvedValueOnce({ items: null, state: "refused", reason: "ward-boundaries-unavailable", nextCursor: null });
    renderIt(deps({ shops }));
    expect(await screen.findByTestId("discovery-results-empty")).toHaveTextContent("No shops match these filters.");
    await userEvent.click(screen.getByTestId("discovery-search"));
    expect(await screen.findByTestId("discovery-results-unavailable")).toHaveTextContent("Official ward filtering is unavailable");
    expect(screen.queryByTestId("discovery-results-empty")).toBeNull();
  });
});

describe("map ↔ list selection", () => {
  it("the shop selected on the map is highlighted in the list; 'Show on map' selects from the list", async () => {
    const onShowShop = vi.fn();
    const d = deps();
    const { rerender } = renderIt(d, { onShowShop, selectedShopId: null });
    const cards = await screen.findAllByTestId("discovery-result");
    expect(cards.map((c) => c.dataset.current)).toEqual(["no", "no"]);
    await userEvent.click(screen.getAllByTestId("discovery-show-on-map")[1]);
    expect(onShowShop).toHaveBeenCalledWith(expect.objectContaining({ shop_id: "s2" }));
    rerender(<DiscoveryWorkbench onClose={() => undefined} buildingsInView={[]} onOpenBuilding={() => undefined} deps={d as never} onShowShop={onShowShop} selectedShopId="s2" />);
    await waitFor(() => expect(screen.getAllByTestId("discovery-result").map((c) => c.dataset.current)).toEqual(["no", "yes"]));
    expect(screen.getAllByTestId("discovery-result")[1]).toHaveAttribute("aria-current", "true");
    expect(screen.getAllByTestId("discovery-show-on-map")[1]).toHaveAttribute("aria-pressed", "true");
  });

  it("the map asks for a shop's profile (a building popup, a shop point, the street list) and the workbench opens it", async () => {
    const d = deps();
    const { rerender } = renderIt(d);
    await screen.findAllByTestId("discovery-result");
    rerender(<DiscoveryWorkbench onClose={() => undefined} buildingsInView={[]} onOpenBuilding={() => undefined} deps={d as never} profileRequest={{ shopId: "s9", n: 1 }} />);
    const profile = await screen.findByTestId("discovery-profile");
    expect(profile).toHaveAttribute("data-shop", "s9");
    expect(d.detail).toHaveBeenCalledWith("s9");
  });

  it("the marker of the selected shop's building and a development identity are both said on the marker", () => {
    render(<><ShopCartButton wspId={W} count={3} onOpen={() => undefined} development selected /><ShopCartButton wspId={`${W}X`} count={1} onOpen={() => undefined} /></>);
    const [dev, plain] = screen.getAllByTestId("shop-cart");
    expect(dev).toHaveAttribute("data-development", "yes");
    expect(dev).toHaveAttribute("data-selected", "yes");
    expect(dev).toHaveAccessibleName(/3 shops in this building \(development data\)/);
    expect(within(dev).getByTestId("shop-cart-development")).toHaveTextContent("Dev");
    expect(plain).toHaveAttribute("data-development", "no");
    expect(within(plain).queryByTestId("shop-cart-development")).toBeNull();
  });
});

describe("product discovery and comparison", () => {
  it("products are found, lead to their shop's profile, and up to four are compared side by side", async () => {
    const items = [product("p1", "s1", true, 1000), product("p2", "s2", false, 2500), product("p3", "s1", null, 900)];
    const productCompare = vi.fn(async (ids: readonly string[]) => page(items.filter((p) => ids.includes(p.id))));
    const d = deps({ products: vi.fn(async () => page(items)), productCompare });
    renderIt(d);
    await userEvent.click(screen.getByTestId("discovery-mode-products"));
    const rows = await screen.findAllByTestId("discovery-product");
    expect(rows.map((r) => r.dataset.development)).toEqual(["yes", "no", "unknown"]);
    const toggles = screen.getAllByTestId("discovery-product-compare-toggle");
    await userEvent.click(toggles[0]);
    expect(screen.getByTestId("discovery-product-compare")).toBeDisabled();             // a comparison needs two
    await userEvent.click(toggles[1]);
    await userEvent.click(screen.getByTestId("discovery-product-compare"));
    expect(productCompare).toHaveBeenCalledWith(["p1", "p2"]);
    const table = await screen.findByTestId("discovery-product-compare-table");
    expect(within(table).getAllByRole("columnheader").filter((h) => h.dataset.item).map((h) => h.textContent)).toEqual(["Item p1", "Item p2"]);
    expect(within(table).getByRole("row", { name: /^Price/ })).toHaveTextContent("KES 10");
    expect(within(table).getByRole("row", { name: /^Data/ })).toHaveTextContent("Development data");
    expect(within(table).getByRole("row", { name: /^Data/ })).toHaveTextContent("not recorded as development data");
    // discovery → the shop's profile
    await userEvent.click(screen.getAllByTestId("discovery-product-open-profile")[1]);
    expect(await screen.findByTestId("discovery-profile")).toHaveAttribute("data-shop", "s2");
  });

  it("a chosen product that is no longer on offer is said so; an unavailable comparison is not an empty one", async () => {
    const items = [product("p1", "s1"), product("p2", "s2")];
    const productCompare = vi.fn().mockResolvedValueOnce(page([items[0]])).mockResolvedValueOnce(down<ProductCard>("commerce-timeout"));
    renderIt(deps({ products: vi.fn(async () => page(items)), productCompare }));
    await userEvent.click(screen.getByTestId("discovery-mode-products"));
    for (const t of await screen.findAllByTestId("discovery-product-compare-toggle")) await userEvent.click(t);
    await userEvent.click(screen.getByTestId("discovery-product-compare"));
    expect(await screen.findByTestId("discovery-product-compare-partial")).toHaveTextContent("1 of the chosen products is no longer on offer");
    await userEvent.click(screen.getByTestId("discovery-product-compare"));
    expect(await screen.findByTestId("discovery-product-compare-error")).toHaveTextContent("unavailable (commerce-timeout)");
    expect(screen.queryByTestId("discovery-product-compare-table")).toBeNull();
  });
});

describe("the 'Development data' label on every surface", () => {
  it("cards: development, unknown provenance (never shown as genuine), and a genuine card without a label", () => {
    render(<ul><ShopCard card={card("d", true)} /><ShopCard card={card("u", null)} /><ShopCard card={card("g", false)} /></ul>);
    const [d, u, g] = screen.getAllByTestId("discovery-card");
    expect(within(d).getByTestId("provenance-label")).toHaveTextContent("Development data");
    expect(within(u).getByTestId("provenance-label")).toHaveTextContent("Provenance unavailable");
    expect(within(g).queryByTestId("provenance-label")).toBeNull();
    expect([d, u, g].map((n) => n.dataset.development)).toEqual(["yes", "unknown", "no"]);
  });

  it("the building popup of a development identity says so, lists every shop separately, and leads to each profile", async () => {
    const cards = [...Array.from({ length: 8 }, (_, i) => linked(`s${i}`, `biz-${i % 3}`))];
    const onProfile = vi.fn();
    const onClose = vi.fn();
    render(<DiscoveryPopup wspId={W} cards={cards} onClose={onClose} development onProfile={onProfile} />);
    const popup = screen.getByTestId("discovery-popup");
    expect(popup).toHaveAttribute("data-development", "yes");
    expect(screen.getByTestId("discovery-popup-development")).toHaveTextContent("Development data — a development building identity, not a real-data admission");
    expect(screen.getByTestId("discovery-popup-summary")).toHaveTextContent("8 shops of 3 businesses");
    const listed = within(popup).getAllByTestId("discovery-card");
    expect(listed).toHaveLength(8);                                                    // never merged by building or business
    expect(new Set(listed.map((c) => c.dataset.shop)).size).toBe(8);
    expect(within(popup).getAllByTestId("provenance-label")).toHaveLength(8);
    await userEvent.click(within(listed[2]).getByTestId("discovery-card-profile"));
    expect(onProfile).toHaveBeenCalledWith("s2");
    expect(onClose).toHaveBeenCalled();
  });

  it.each([1, 3])("a genuine building with %i shop(s) carries no development label", (n) => {
    render(<DiscoveryPopup wspId={W} cards={Array.from({ length: n }, (_, i) => linked(`g${i}`, "biz-a", false))} onClose={() => undefined} />);
    expect(screen.getByTestId("discovery-popup")).toHaveAttribute("data-development", "no");
    expect(screen.queryByTestId("discovery-popup-development")).toBeNull();
    expect(screen.queryAllByTestId("provenance-label")).toHaveLength(0);
    expect(screen.getAllByTestId("discovery-card")).toHaveLength(n);
  });

  it("profile, catalogue, shop comparison and product comparison all carry it", async () => {
    const products = vi.fn(async (f: { shop_id?: string }) => (f.shop_id ? page([product("i1", "s1", true), product("i2", "s1", false)]) : page<ProductCard>([])));
    renderIt(deps({ products }));
    await userEvent.click((await screen.findAllByTestId("discovery-open-profile"))[0]);
    const profile = await screen.findByTestId("discovery-profile");
    expect(await within(profile).findByTestId("discovery-profile-provenance")).toHaveTextContent("Development data");
    await waitFor(() => expect(within(profile).getAllByTestId("discovery-catalogue-item")).toHaveLength(2));
    // i1 is a development item; i2 (a listing and a shop not recorded as development data) carries no label
    expect(within(profile).getAllByTestId("discovery-catalogue-item").map((li) => within(li).queryByTestId("discovery-catalogue-provenance")?.textContent ?? null))
      .toEqual(["Development data", null]);
    expect(within(profile).getByTestId("discovery-profile-order").getAttribute("href")).toMatch(/\/trade\/shops\/s1$/);
    const row = (c: DiscoveryCard) => ({ ...c, hours: { state: "unknown", open_now: null, next_change_at: null }, fulfilment: { collection_offered: null, delivery_offered: null },
      catalogue: { published_items: 1, product_categories: [], price_range_cents: null, currency: null } });
    const { container } = render(<CompareTable answer={{ error: null, shops: [row(card("d", true)), row(card("g", false)), row(card("u", null))] }} />);
    const data = within(container).getByRole("row", { name: /^Data/ });
    expect(within(data).getAllByRole("cell").map((c) => c.textContent)).toEqual(["Development data", "not recorded as development data", "Provenance unavailable"]);
    const pc = render(<ProductCompareTable products={[product("p1", "s1", true), product("p2", "s2", false)]} />);
    expect(within(pc.container).getByRole("row", { name: /^Data/ })).toHaveTextContent("Development data");
  });
});

describe("withheld and unverified building links are said, never drawn as a building", () => {
  it("list cards: a confirmed link, a withheld one, one that could not be checked, an unlinked shop", async () => {
    const shops = vi.fn(async () => page([linked("ok", "biz-a"), card("held", true, { building_identity: { state: "ineligible", reason: "inactive" } }),
      card("unv", true, { building_identity: { state: "unverified", reason: "twin-timeout" } }), card("free", true)]));
    renderIt(deps({ shops }));
    const cards = await screen.findAllByTestId("discovery-result");
    expect(cards.map((c) => [c.dataset.linked, c.dataset.linkState])).toEqual([["yes", "eligible"], ["no", "ineligible"], ["no", "unverified"], ["no", "none"]]);
    expect(screen.getAllByTestId("discovery-card-note").map((n) => n.textContent)).toEqual([
      "In a building (development identity, confirmed by the twin)",
      "Building link withheld — the twin did not confirm the identity",
      "Building link could not be checked (the twin did not answer) — withheld",
      "Own published location — not linked to a building"]);
  });

  it("the street list leads on to the profile and the map, and says a withheld link", async () => {
    const onProfile = vi.fn();
    const onShowShop = vi.fn();
    const street = vi.fn(async () => ({ shops: [{ ...card("a", true, { building_identity: { state: "ineligible", reason: "expired" } }), street: { along_m: 12, offset_m: 3 } },
      { ...linked("b", "biz-b"), street: { along_m: 40, offset_m: 1 } }], truncated: false, partial: false, lengthM: 120, error: null }));
    let click: (e: { lngLat: { lng: number; lat: number } }) => void = () => undefined;
    const map = { on: (_t: string, fn: (e: { lngLat: { lng: number; lat: number } }) => void) => { click = fn; },
      off: () => undefined, getSource: () => undefined, addSource: () => undefined, getLayer: () => undefined, addLayer: () => undefined, removeLayer: () => undefined, removeSource: () => undefined };
    render(<StreetExplorer getMap={() => map} onClose={() => undefined} street={street as never} onProfile={onProfile} onShowShop={onShowShop} selectedShopId="b" />);
    await userEvent.click(screen.getByTestId("street-trace"));
    act(() => click({ lngLat: { lng: 36.78, lat: -1.29 } }));
    act(() => click({ lngLat: { lng: 36.79, lat: -1.29 } }));
    await userEvent.click(screen.getByTestId("street-search"));
    const rows = await screen.findAllByTestId("street-shop");
    expect(within(rows[0]).getByTestId("discovery-card-note")).toHaveTextContent("12 m along · Building link withheld");
    expect(within(rows[1]).getByTestId("discovery-card-note")).toHaveTextContent(`in building ${W} (development identity)`);
    expect(rows.map((r) => r.dataset.current)).toEqual(["no", "yes"]);
    await userEvent.click(within(rows[0]).getByTestId("discovery-card-profile"));
    expect(onProfile).toHaveBeenCalledWith("a");
    await userEvent.click(within(rows[1]).getByTestId("discovery-card-show"));
    expect(onShowShop).toHaveBeenCalledWith(expect.objectContaining({ shop_id: "b" }));
  });
});
