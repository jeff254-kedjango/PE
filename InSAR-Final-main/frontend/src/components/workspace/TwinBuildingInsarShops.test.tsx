// The 3D city's buildings with InSAR as an analysis and Weespas shops as markers — the workspace's use of
// lib/workspace/insarStatus and (M11 / WP-C11) lib/workspace/commerceDiscovery (the public discovery contract, markers only
// over identities the twin confirms active and admitted), with the twin's tile stream replaced by one holding the
// SYNTHETIC fixture tile (three buildings: 0 with a test wsp_id, 1 and 2 candidates). The WebGL scene is a stand-in
// with the map's contract (as in CityWorkspace.test.tsx); the cart button itself is rendered for real below.
import { act, configure, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mapProps: { current: Record<string, unknown> | null } = { current: null };
vi.mock("./WorkspaceMap", () => ({
  INITIAL_PITCH: 60, INITIAL_BEARING: -20,
  WorkspaceMap: (p: Record<string, unknown>) => {
    mapProps.current = p;
    const on = Object.entries(p.layerStates as Record<string, { on: boolean }>).filter(([, s]) => s.on).map(([k]) => k).join(",");
    return <div data-testid="scene-stub" data-on={on} />;
  },
}));
const insarInput: { current: Record<string, unknown> | null } = { current: null };
vi.mock("./useInsarLayers", () => ({
  useInsarLayers: (input: Record<string, unknown>) => {
    insarInput.current = input;
    return { overlay: null, getTooltip: () => null, watchOrder: [], focusBuilding: () => undefined, shops: { count: 0, partial: false } };
  },
}));
const api = { scene3d: vi.fn(), asset: vi.fn(), observations: vi.fn(), floodCoverage: vi.fn(), landslideCoverage: vi.fn(), assetsInBbox: vi.fn() };
vi.mock("../../lib/twinApi", async (orig) => {
  const actual = await orig<typeof import("../../lib/twinApi")>();
  return { ...actual, twinApi: new Proxy({}, { get: (_t, k: string) => (...a: unknown[]) => (api as Record<string, (...x: unknown[]) => unknown>)[k](...a) }) };
});
const insar: { aois: unknown; regErr: unknown; bundles: Record<string, unknown> } = { aois: [], regErr: null, bundles: {} };
vi.mock("../../lib/useAois", () => ({
  useAoiRegistry: () => ({ aois: insar.aois, error: insar.regErr }),
  useAoiBundle: (code: string | null) => ({ bundle: code ? insar.bundles[code] ?? null : null, error: null }),
}));
vi.mock("../../lib/workspace/basemap", async (orig) => {
  const actual = await orig<typeof import("../../lib/workspace/basemap")>();
  return { ...actual, probeBasemap: async () => actual.NO_BASEMAP };
});
// a signed-in Weespas session (the shop markers are for one only)
const session: { token: string | null } = { token: "t" };
vi.mock("../../lib/telemetry", async (orig) => {
  const actual = await orig<typeof import("../../lib/telemetry")>();
  return { ...actual, getTelemetryToken: () => session.token, authHeaders: () => (session.token ? { Authorization: `Bearer ${session.token}` } : {}) };
});
// the tile stream: the fixture tile, in view
const held: { tiles: { id: string; mesh: unknown; columns: unknown }[] } = { tiles: [] };
vi.mock("../../lib/twin3d/sceneStream", () => ({
  warmStreamWorker: () => undefined,
  createSceneStream: () => ({
    primed: Promise.resolve(), setOnChange: () => undefined, update: () => undefined, retry: () => undefined, dispose: () => undefined, settled: () => true,
    tiles: () => held.tiles, cached: () => held.tiles, tile: (id: string) => held.tiles.find((t) => t.id === id),
    stats: () => ({ ready: true, wanted: 1, drawn: 1, loading: 0, queued: 0, failed: 0, cached: 1, cachedBytes: 1, buildings: 3, requests: 1, error: null }),
  }),
}));

import type { Bundle } from "../../lib/bundle";
import { parseTile } from "../../lib/twin3d/glb";
import { readBuilding, type PickedBuilding } from "../../lib/twin3d/identity";
import { buildTileMesh } from "../../lib/twin3d/mesh";
import type { StreamStats } from "../../lib/twin3d/tileStream";
import type { AoiSummary } from "../../lib/useAois";
import { TILE_INFO, scene, tileBytes } from "../../test-utils/twin3dFixtures";
import { AOI_HURUMA, bundle } from "../../test-utils/workspaceFixtures";
import { ShopCartButton } from "./BuildingShops";
import { CityWorkspace } from "./CityWorkspace";

configure({ asyncUtilTimeout: 15000 });
vi.setConfig({ testTimeout: 60000 });

const parsed = parseTile(tileBytes());
const TILE = { id: "r", mesh: buildTileMesh(parsed, TILE_INFO.transform), columns: parsed.columns };
const WSP = TILE_INFO.wsp_id;
const AOI_TILE: AoiSummary = { ...AOI_HURUMA, aoi_code: "tile-area", name: "Tile study area", center_lon: 36.8003, center_lat: -1.2997,
                               footprint_source: "synthetic", bbox: [36.799, -1.301, 36.8007, -1.298] };
/** The study area's generation: SIMULATED, record #101 linked to the tile's building 0, record #102 to nothing. */
const generation = (linked: string | null = WSP): Bundle => ({
  ...bundle({ data_provenance: "synthetic", identity: { wsp_ids: linked ? [linked] : [], linked: linked ? 1 : 0, unresolved: 1, shared: 0, lifecycle_checked: false, note: null },
              dataset: { generation_id: "gen-sim-1", layers: {}, processing_mode: null, quality: { deformation_origin: "simulated", external_validation: "NOT VALIDATED" } } } as never, AOI_TILE),
  wspIndex: Int32Array.from(linked ? [0, -1] : [-1, -1]),
}) as Bundle;

const building = (k: number) => readBuilding("r", TILE.columns, k) as PickedBuilding;
const pick = (b: PickedBuilding | null) => act(() => (mapProps.current?.onPick as (b: PickedBuilding | null) => void)(b));
const report = () => act(() => (mapProps.current?.onStats as (s: StreamStats) => void)({ ready: true, wanted: 1, drawn: 1, loading: 0, queued: 0, failed: 0, cached: 1,
  cachedBytes: 1, buildings: 3, requests: 1, error: null }));
// the view the map reports (WP-C11: a marker is drawn only for an anchor inside the current view)
const reportView = () => act(() => (mapProps.current?.onView as ((v: unknown) => void) | undefined)?.({ center: [36.8, -1.3], zoom: 16, pitch: 0, bearing: 0,
  bbox: [36.0, -2.0, 37.5, -0.5], km2: 1 }));
const open = async () => { render(<CityWorkspace />); await screen.findByTestId("scene-stub"); report(); reportView(); };
const insarState = () => screen.getByTestId("twin-insar");

type ShopRow = { shop_id: string; name: string; category: string | null; wsp_id: string };
const SHOPS: ShopRow[] = [
  { shop_id: "shop-a", name: "Duka la Juma", category: "grocery", wsp_id: WSP },
  { shop_id: "shop-b", name: "Salon Pendo", category: null, wsp_id: WSP },
];
const shopCalls: string[][] = [];
/** A SYNTHETIC card of the discovery contract for a row (two businesses: shop-a's and shop-b's). */
const card = (r: ShopRow) => ({ shop_id: r.shop_id, business_id: `biz-${r.shop_id}`, trading_name: `${r.name} Ltd`, name: r.name, shop_category: r.category,
  description: null, media: { avatar_url: null, banner_url: null }, location: { status: "mapped", lat: -1.2997, lng: 36.8003, basis: "shop_published_point" },
  building: { wsp_id: r.wsp_id, floor: "G", unit: null, shop_number: null, entrance: null, wayfinding: null }, neighbourhood: null,
  // the Weespas door's server-side registry verdict on the card's building, and the card's synthetic provenance
  building_identity: { state: "eligible", development_data: false }, provenance: { development_data: false, basis: "synthetic_provenance" },
  rating: { average: r.shop_id === "shop-a" ? 4.5 : null, count: r.shop_id === "shop-a" ? 2 : 0, available: true, basis: "verified_purchase", scope: "seller" } });
/** The twin's answer for the fixture identity: an ACTIVE, ADMITTED, non-simulated building (the marker rule). */
const ADMITTED = { wsp_id: WSP, kind: "building", status: "active", origin_class: "external_reference",
  admission_record: { present: true, admitted_at: "2026-12-01T00:00:00Z" },
  identity: { wsp_id: WSP, status: "active", permanent: true, valid_from: null, valid_to: null, current: [WSP] },
  // the twin's server-side verdict for its environment (pe-twin-discovery-eligibility/1): a genuine real-data identity
  discovery_eligibility: { contract: "pe-twin-discovery-eligibility/1", environment: "production", eligible: true, development_data: false,
    origin_class: "external_reference", origin_allowlist: ["satellite_derived", "field_observation", "external_reference"], evidence_class: "real_data",
    permanent: true, valid_now: true, current_identities: 1, admission_present: true, reasons: [] } };
let shopAnswer: (asked: string[]) => Record<string, ShopRow[]> = (asked) => (asked.includes(WSP) ? { [WSP]: SHOPS } : {});

beforeEach(() => {
  shopCalls.length = 0;
  shopAnswer = (asked) => (asked.includes(WSP) ? { [WSP]: SHOPS } : {});
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    const u = new URL(String(url), "http://localhost");
    if (u.pathname.endsWith("/insar/discovery/buildings")) {
      // M11 / WP-C11: the public discovery contract through Weespas (SYNTHETIC cards)
      const asked = u.searchParams.getAll("wsp_id");
      shopCalls.push(asked);
      const answer = shopAnswer(asked);
      return { ok: true, status: 200, json: async () => ({ format: "pe-commerce-discovery/1", partial: false, truncated: false,
        building_rule: "linked_by_twin_reference_only",
        buildings: Object.entries(answer).map(([wsp, rows]) => ({ wsp_id: wsp, shops: rows.map((r) => card(r)),
          identity: { state: "eligible", development_data: false, origin_class: "external_reference" } })), withheld: [] }) } as Response;
    }
    if (u.pathname.includes("/v1/assets/")) {
      // the twin's identity answer (WP-C11: asked with a bounded fetch) — served from the api.asset fixture
      try {
        const body = await api.asset(decodeURIComponent(u.pathname.split("/").pop()!));
        return { ok: true, status: 200, json: async () => body } as Response;
      } catch (err) {
        const status = (err as { status?: number }).status ?? 503;
        return { ok: false, status, json: async () => ({ error: { code: "x" } }) } as Response;
      }
    }
    if (u.pathname.endsWith("/insar/shops/by-buildings")) {
      const asked = u.searchParams.getAll("wsp_id");
      shopCalls.push(asked);
      return { ok: true, status: 200, json: async () => ({ partial: false, buildings: shopAnswer(asked) }) } as Response;
    }
    throw new TypeError("no network in unit tests");
  }));
  for (const f of Object.values(api)) f.mockReset();
  api.scene3d.mockResolvedValue(scene({ identity_scope: "test" }));
  api.floodCoverage.mockRejectedValue(new Error("no"));
  api.landslideCoverage.mockRejectedValue(new Error("no"));
  api.assetsInBbox.mockResolvedValue({ features: [], count: 0, next_cursor: null });
  api.asset.mockReturnValue(new Promise(() => undefined));
  api.observations.mockResolvedValue({ wsp_id: WSP, observations: [], count: 0, truncated: false, note: "" });
  mapProps.current = null; insarInput.current = null;
  insar.aois = [AOI_TILE, AOI_HURUMA]; insar.regErr = null; insar.bundles = { "tile-area": generation() };
  held.tiles = [TILE];
  session.token = "t";
  window.history.replaceState({}, "", "/?view=3d");
});
afterEach(() => vi.unstubAllGlobals());

describe("InSAR, read per building of the 3D city", () => {
  it("draws no study-area footprints over the twin, and counts every building in view by its status", async () => {
    await open();
    expect((insarInput.current?.show as { buildings: boolean }).buildings).toBe(false);
    const summary = await screen.findByTestId("insar-status-summary");
    expect([summary.dataset.analysed, summary.dataset.awaiting, summary.dataset.outside, summary.dataset.unavailable]).toEqual(["1", "1", "1", "0"]);
    expect(summary).toHaveTextContent("covered by simulated, unvalidated data");
  });

  it("ANALYSED: a building whose identity the generation links shows the linked readings, with their trace and provenance", async () => {
    await open();
    pick(building(0));
    expect(insarState()).toHaveAttribute("data-state", "analysed");
    expect(insarState()).toHaveAttribute("data-simulated", "true");
    expect(screen.getByTestId("twin-insar-state")).toHaveTextContent("InSAR analysed (verified identity link)");
    expect(screen.getAllByTestId("twin-insar-record")[0]).toHaveTextContent("#101 of tile-area · generation gen-sim-1 · simulated (synthetic)");
    const result = screen.getByTestId("twin-insar-result");
    expect(result).toHaveAttribute("data-building", "101");
    expect(within(result).getByTestId("insar-origin")).toHaveTextContent("Simulated");
    expect(within(result).getByTestId("insar-validation")).toHaveTextContent("NOT VALIDATED");
    expect(within(result).getByTestId("insar-period")).toHaveTextContent("2025-01-01 → 2025-03-01");
    expect(screen.getByTestId("twin-insar-footprint")).toHaveTextContent(/36\.800\d+, -1\.299\d+ · extent \d+ m × \d+ m/);
    // … and the twin's own observations panel is still there
    expect(await screen.findByTestId("twin-observations-none")).toBeInTheDocument();
  });

  it("IN COVERAGE, AWAITING: a building inside the study area with no verified link — and no readings, though a record lies on it", async () => {
    await open();
    pick(building(1));
    expect(insarState()).toHaveAttribute("data-state", "awaiting");
    expect(insarState()).toHaveAttribute("data-simulated", "true");
    expect(screen.queryByTestId("twin-insar-result")).toBeNull();
    expect(insarState()).toHaveTextContent("A missing analysis is not a low risk");
  });

  it("OUTSIDE COVERAGE: a building outside every study area", async () => {
    await open();
    pick(building(2));
    expect(insarState()).toHaveAttribute("data-state", "outside");
    expect(insarState()).toHaveAttribute("data-simulated", "false");
    expect(screen.getByTestId("twin-insar-aoi")).toHaveTextContent("none");
  });

  it("UNAVAILABLE: the InSAR service did not answer — not a statement about the building", async () => {
    insar.aois = null; insar.regErr = { kind: "network", message: "down", cause: new Error("down") };
    await open();
    pick(building(1));
    expect(insarState()).toHaveAttribute("data-state", "unavailable");
    expect(screen.getByTestId("twin-insar-reason")).toHaveTextContent("The InSAR service did not answer (unreachable)");
  });

  it("the study-area view is unchanged: its own footprints, their selection, their export — and no cart markers", async () => {
    await open();
    pick(building(0));
    expect(screen.getByTestId("building-panel")).toBeInTheDocument();
    await userEvent.click(screen.getByTestId("layer-switch-insarBuildings"));
    await waitFor(() => expect((insarInput.current?.show as { buildings: boolean }).buildings).toBe(true));
    expect((mapProps.current?.layerStates as Record<string, { on: boolean }>).twinBuildings.on).toBe(false);
    expect(screen.queryByTestId("building-panel")).toBeNull();                    // the 3D city's selection is left with it
    act(() => (insarInput.current?.onSelect as (row: number) => void)(0));
    expect(screen.getByTestId("insar-building")).toHaveAttribute("data-building", "101");
    expect(screen.getByTestId("card-area")).toHaveTextContent("Download CSV (2 buildings)");
    expect(mapProps.current?.shopMarkers).toBeNull();                             // no cart markers in the study-area view
  });
});

describe("Weespas shops on the 3D city's buildings", () => {
  beforeEach(() => { api.asset.mockResolvedValue(ADMITTED); });

  it("marks only the buildings commerce links shops to (by identity), in one batched request for the view", async () => {
    await open();
    await waitFor(() => expect((mapProps.current?.shopMarkers as unknown[] | null)?.length).toBe(1));
    const [m] = mapProps.current?.shopMarkers as { wspId: string; count: number; lon: number; lat: number; top: number }[];
    expect([m.wspId, m.count]).toEqual([WSP, 2]);
    expect(m.lon).toBeCloseTo(TILE_INFO.centres[0][0], 4);
    expect(shopCalls).toEqual([[WSP]]);                                            // the candidates are never asked about
    // the view reports again and again (every frame the stream changes): nothing more is asked
    for (let i = 0; i < 5; i++) report();
    await new Promise((r) => setTimeout(r, 400));
    expect(shopCalls).toEqual([[WSP]]);
  });

  it("opens a popup naming the building and listing all its shops as separate cards, each with a link to its page", async () => {
    await open();
    await waitFor(() => expect((mapProps.current?.shopMarkers as unknown[] | null)?.length).toBe(1));
    act(() => (mapProps.current?.onShopMarker as (w: string) => void)(WSP));
    const dialog = screen.getByRole("dialog");
    expect(screen.getByTestId("discovery-popup-building")).toHaveTextContent(`Building ${WSP}`);
    expect(screen.getByTestId("discovery-popup-summary")).toHaveTextContent("2 shops of 2 businesses");
    const shops = within(dialog).getAllByTestId("discovery-card");
    expect(shops.map((s) => s.dataset.shop)).toEqual(["shop-a", "shop-b"]);
    expect(within(shops[0]).getByTestId("discovery-card-rating")).toHaveTextContent("4.5 ★ · 2 verified purchases");
    expect(within(shops[1]).getByTestId("discovery-card-rating")).toHaveTextContent("No verified ratings yet");
    const links = within(dialog).getAllByTestId("discovery-card-open");
    expect(links.map((a) => a.getAttribute("href"))).toEqual(["http://localhost:5174/trade/shops/shop-a", "http://localhost:5174/trade/shops/shop-b"]);
    expect(links.every((a) => a.getAttribute("rel")?.includes("noopener"))).toBe(true);
    // the marker is not a building click: nothing is selected until the user asks for it
    expect(screen.queryByTestId("building-panel")).toBeNull();
    await userEvent.click(screen.getByTestId("discovery-popup-select"));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(window.location.search).toContain(`ref=${encodeURIComponent(WSP)}`);
  });

  it("marks nothing where no shop is linked, without a session, or when the shops layer is off", async () => {
    shopAnswer = () => ({});
    await open();
    await waitFor(() => expect(shopCalls).toHaveLength(1));
    expect(mapProps.current?.shopMarkers ?? null).toBeNull();
  });

  it("asks nothing without a signed-in session", async () => {
    session.token = null;
    await open();
    await new Promise((r) => setTimeout(r, 450));
    expect(shopCalls).toEqual([]);
    expect(mapProps.current?.shopMarkers).toBeNull();
    expect(screen.getByTestId("layer-shops")).toHaveAttribute("data-availability", "unavailable");
  });

  it("is never placed by proximity: shops listed under another building are not put on this one", async () => {
    shopAnswer = () => ({ "wsp:building:01M8HR6FWN0000000000000099": [{ shop_id: "x", name: "Next door", category: null, wsp_id: "wsp:building:01M8HR6FWN0000000000000099" }] });
    await open();
    await waitFor(() => expect(shopCalls).toHaveLength(1));
    expect(mapProps.current?.shopMarkers ?? null).toBeNull();
  });

  it.each([
    ["a SIMULATED identity (a test registry)", { ...ADMITTED, origin_class: "simulated" }],
    ["a RETIRED identity", { ...ADMITTED, status: "retired", identity: { current: [] } }],
    ["not a building", { ...ADMITTED, kind: "dwelling" }],
  ])("draws no marker over %s — the shops stay out of the map, the withheld building is said", async (_label, asset) => {
    api.asset.mockResolvedValue(asset);
    await open();
    await waitFor(() => expect(screen.getByTestId("twin-shops-withheld")).toHaveTextContent("1 building with shops not confirmed by the twin: no marker"));
    expect(mapProps.current?.shopMarkers ?? null).toBeNull();
  });

  it("draws no marker when the twin cannot confirm the identity (unknown or unreachable)", async () => {
    api.asset.mockRejectedValue(Object.assign(new Error("down"), { status: 503 }));
    await open();
    await waitFor(() => expect(screen.getByTestId("twin-shops-withheld")).toBeInTheDocument());
    expect(mapProps.current?.shopMarkers ?? null).toBeNull();
  });

  it("draws the cart in #C1121F, with the number of shops, as a named button", async () => {
    const onOpen = vi.fn();
    render(<ShopCartButton wspId={WSP} count={2} onOpen={onOpen} />);
    const button = screen.getByTestId("shop-cart");
    expect(getComputedStyle(button).color).toBe("rgb(193, 18, 31)");
    expect(button).toHaveAccessibleName("2 shops in this building — list them");
    expect(screen.getByTestId("shop-cart-count")).toHaveTextContent("2");
    await userEvent.click(button);
    expect(onOpen).toHaveBeenCalledWith(WSP);
  });
});
