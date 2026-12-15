import { act, configure, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// The WebGL scene cannot run in jsdom: it is replaced by a stand-in with exactly its contract. The real scene is
// exercised in a browser (twin/e2e/twin3d.e2e.cjs, and the workspace's browser checks).
const mapProps: { current: Record<string, unknown> | null } = { current: null };
vi.mock("./WorkspaceMap", () => ({
  INITIAL_PITCH: 60, INITIAL_BEARING: -20,
  WorkspaceMap: (p: Record<string, unknown>) => {
    mapProps.current = p;
    const go = p.goTo as { key: string; n: number } | null;
    const on = Object.entries(p.layerStates as Record<string, { on: boolean }>).filter(([, s]) => s.on).map(([k]) => k).join(",");
    const ids = p.identities as { features: { properties: { wsp_id: string; selected?: boolean } }[] } | null;
    return <div data-testid="scene-stub" data-selected={(p.selectedRef as string | null) ?? ""} data-place={go ? `${go.key}:${go.n}` : ""} data-retry={String(p.retry)}
      data-identities={ids ? ids.features.map((f) => f.properties.wsp_id + (f.properties.selected ? "*" : "")).join(",") : "off"}
      data-dimension={String(p.dimension)} data-theme={String(p.theme)} data-clip={(p.clip as { key: string } | null)?.key ?? ""} data-on={on}
      data-carts={((p.shopMarkers as { wspId: string; count: number }[] | null) ?? []).map((m) => `${m.wspId}:${m.count}`).join(",")}
      data-terrain={String(!!(p.scene as { terrain?: { available?: boolean } } | null)?.terrain?.available)} />;
  },
}));

// The InSAR layers are deck.gl objects (tested in useInsarLayers.test.ts); here the workspace's use of them is.
const insarInput: { current: Record<string, unknown> | null } = { current: null };
vi.mock("./useInsarLayers", () => ({
  useInsarLayers: (input: Record<string, unknown>) => {
    insarInput.current = input;
    return { overlay: null, getTooltip: () => null, watchOrder: [], focusBuilding: () => undefined, shops: { count: 0, partial: false } };
  },
}));

const api = { scene3d: vi.fn(), asset: vi.fn(), observations: vi.fn(), floodCoverage: vi.fn(), landslideCoverage: vi.fn(), assetsInBbox: vi.fn(),
              xrefs: vi.fn(), lineage: vi.fn(), geometryVersions: vi.fn(), hierarchy: vi.fn(),
              infrastructureCoverage: vi.fn(), infrastructureAssets: vi.fn(), infrastructureAsset: vi.fn(), infrastructureExport: vi.fn(), infrastructureQuality: vi.fn() };
/** Every twin API function the workspace asked for (to show that no other route — e.g. a restricted read — is called). */
const asked = new Set<string>();
vi.mock("../../lib/twinApi", async (orig) => {
  const actual = await orig<typeof import("../../lib/twinApi")>();
  return { ...actual, twinApi: new Proxy({}, { get: (_t, k: string) => (...a: unknown[]) => { asked.add(k); return (api as Record<string, (...x: unknown[]) => unknown>)[k](...a); } }) };
});

// The InSAR service and the basemap archive, as the test sets them.
const insar: { aois: unknown; regErr: unknown; bundles: Record<string, unknown>; bundleErr: unknown } = { aois: [], regErr: null, bundles: {}, bundleErr: null };
vi.mock("../../lib/useAois", () => ({
  useAoiRegistry: () => ({ aois: insar.aois, error: insar.regErr }),
  useAoiBundle: (code: string | null) => ({ bundle: code ? insar.bundles[code] ?? null : null, error: insar.bundleErr }),
}));
const archive: { current: unknown } = { current: null };
vi.mock("../../lib/workspace/basemap", async (orig) => {
  const actual = await orig<typeof import("../../lib/workspace/basemap")>();
  return { ...actual, probeBasemap: async () => archive.current ?? actual.NO_BASEMAP };
});

import { TwinApiError } from "../../lib/twinApi";
import { parseTile } from "../../lib/twin3d/glb";
import { readBuilding, type PickedBuilding } from "../../lib/twin3d/identity";
import type { StreamStats } from "../../lib/twin3d/tileStream";
import { WSP_A, WSP_B, asset, feature } from "../../test-utils/identityFixtures";
import { TILE_INFO, countyTileset, rootTileset, scene, tileBytes } from "../../test-utils/twin3dFixtures";
import { AOIS, AOI_HURUMA, AOI_MOMBASA, basemap, bundle } from "../../test-utils/workspaceFixtures";
import { C0_BRIDGES, C4_BRIDGE, FORBIDDEN, assetsPage, coverageAnswer, exportAnswer } from "../../test-utils/infrastructureFixtures";
import { CityWorkspace } from "./CityWorkspace";

// The workspace opens its map once the twin, the InSAR registry and the tile stream have answered — several lazily
// loaded modules and promise turns. On a machine that is busy with the rest of the suite that can take longer than
// the library's default wait of one second; what is waited FOR is unchanged.
configure({ asyncUtilTimeout: 15000 });
vi.setConfig({ testTimeout: 60000 });

const columns = parseTile(tileBytes()).columns;
const building = (k: number) => readBuilding("tile", columns, k) as PickedBuilding;
const stats = (over: Partial<StreamStats> = {}): StreamStats => ({ ready: true, wanted: 4, drawn: 4, loading: 0, queued: 0, failed: 0, cached: 4,
  cachedBytes: 1000, buildings: 3210, requests: 5, error: null, ...over });
const report = (s: StreamStats) => act(() => (mapProps.current?.onStats as (s: StreamStats) => void)(s));
const pick = (b: PickedBuilding | null) => act(() => (mapProps.current?.onPick as (b: PickedBuilding | null) => void)(b));
const resolved = (b: PickedBuilding | null) => act(() => (mapProps.current?.onResolved as (b: PickedBuilding | null) => void)(b));
const selectInsar = (row: number) => act(() => (insarInput.current?.onSelect as (row: number) => void)(row));
const open = async () => { const view = render(<CityWorkspace />); await screen.findByTestId("scene-stub"); return view; };
const stub = () => screen.getByTestId("scene-stub");
const layersOn = () => (stub().getAttribute("data-on") ?? "").split(",").filter(Boolean);
/** Switch to the standalone study-area view (the study area's own footprints in place of the 3D city's buildings). */
const studyAreaView = async () => {
  await waitFor(() => expect(screen.getByTestId("layer-switch-insarBuildings")).not.toBeDisabled());
  await userEvent.click(screen.getByTestId("layer-switch-insarBuildings"));
  await waitFor(() => expect(layersOn()).toContain("insarBuildings"));
};
/** Put the client at a URL the way a page load or the back button does (the view state follows popstate). */
const goto = (url: string) => { window.history.replaceState({}, "", url); window.dispatchEvent(new PopStateEvent("popstate")); };
const allCounties = { nairobi: { buildings: 1000, tiles: 3 }, mombasa: { buildings: 234, tiles: 1 }, nakuru: { buildings: 500, tiles: 2 } };
const allTerrain = { counties: { nairobi: { extent: [36.64, -1.46, 37.13, -1.13] }, mombasa: { extent: [39.54, -4.18, 39.79, -3.89] }, nakuru: { extent: [35.39, -1.17, 36.62, 0.26] } } } as never;

beforeEach(() => {
  // No network in a unit test: the tile stream's own requests fail at once (as they would against a closed port —
  // but without depending on how fast this machine refuses a connection).
  vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new TypeError("no network in unit tests"))));
  for (const f of Object.values(api)) f.mockReset();
  mapProps.current = null; insarInput.current = null;
  insar.aois = []; insar.regErr = null; insar.bundles = {}; insar.bundleErr = null;
  archive.current = null;
  goto("/?view=3d");
  api.scene3d.mockResolvedValue(scene());
  api.floodCoverage.mockRejectedValue(new TwinApiError(503, "database_unavailable", "The twin database is not available"));
  api.landslideCoverage.mockRejectedValue(new TwinApiError(503, "database_unavailable", "The twin database is not available"));
  api.assetsInBbox.mockResolvedValue({ features: [], count: 0, next_cursor: null });
  api.infrastructureCoverage.mockRejectedValue(new TwinApiError(503, "database_unavailable", "The twin database is not available"));
  api.infrastructureAssets.mockResolvedValue({ features: [], count: 0, next_cursor: null });
  asked.clear();
  api.observations.mockResolvedValue({ wsp_id: "", observations: [], count: 0, truncated: false, note: "" });
});

afterEach(() => vi.unstubAllGlobals());

// ---- the 3D city model, as the workspace's scene (the contract of the former 3D view) --------------------------------
describe("the 3D city model in the workspace", () => {
  it("opens the scene for what the instance serves and says what is drawn and how certain it is", async () => {
    render(<CityWorkspace />);
    expect(screen.getByTestId("twin3d-loading")).toBeInTheDocument();
    await screen.findByTestId("scene-stub");
    expect(api.scene3d).toHaveBeenCalledTimes(1);
    expect((mapProps.current?.scene as { buildings: { tileset: string } }).buildings.tileset).toBe("/v1/3d/tiles/tileset.json");
    expect(screen.getByRole("heading", { name: "3D city model" })).toBeInTheDocument();
    expect(screen.getByTestId("twin3d-legend")).toHaveTextContent("Height unknown — drawn at a nominal 3 m");
    expect(screen.getByTestId("twin3d-legend")).toHaveTextContent("Height stated by a source (unverified)");
    const notices = screen.getByTestId("twin3d-notices");
    expect(notices).toHaveTextContent("surface model (includes buildings and vegetation; not bare earth)");
    expect(notices).toHaveTextContent("none has a permanent identity yet (candidates)");
    expect(notices).toHaveTextContent("Internal engineering use only — not for publication");
    expect(screen.getByTestId("map-attribution")).toHaveTextContent("Internal engineering use only");      // … and where it is always seen
    expect(screen.getByTestId("building-none")).toHaveTextContent("1,234 buildings");
    expect(screen.getByTestId("twin3d-status")).toHaveAttribute("data-state", "starting");
  });

  // 05 P-07: the tile requests of the first view go out BEFORE the map is set up (setting it up keeps the main thread
  // busy, and a tileset arriving meanwhile could not ask for what it points at)
  it("asks for the first view's tilesets and tiles first, and sets the map up once they are asked for", async () => {
    const pending: { url: string; answer: (r: Response) => void }[] = [];
    vi.stubGlobal("fetch", vi.fn((url: string) => new Promise<Response>((answer) => pending.push({ url: String(url), answer }))));
    try {
      render(<CityWorkspace />);
      await screen.findByTestId("twin3d-priming");
      expect(screen.queryByTestId("scene-stub")).toBeNull();                      // no map yet …
      await waitFor(() => expect(pending.some((p) => p.url.endsWith("/v1/3d/tiles/tileset.json"))).toBe(true));   // … and the root tileset is asked for
      const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
      pending.find((p) => p.url.endsWith("/v1/3d/tiles/tileset.json"))?.answer(json(rootTileset()));
      await waitFor(() => expect(pending.some((p) => p.url.endsWith("/nairobi/tileset.json"))).toBe(true));
      expect(screen.queryByTestId("scene-stub")).toBeNull();                      // the county tileset is still on its way
      pending.find((p) => p.url.endsWith("/nairobi/tileset.json"))?.answer(json(countyTileset(TILE_INFO.transform, "REPLACE")));
      await screen.findByTestId("scene-stub");                                    // the tiles are asked for: the map is set up
      expect(pending.some((p) => p.url.includes("/nairobi/tiles/"))).toBe(true);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("reports loading, idle and empty views", async () => {
    await open();
    report(stats({ loading: 2, queued: 3, drawn: 1, wanted: 6 }));
    expect(screen.getByTestId("twin3d-status")).toHaveAttribute("data-state", "loading");
    expect(screen.getByTestId("twin3d-status")).toHaveTextContent("Loading buildings… 1 of 6 tiles");
    report(stats());
    expect(screen.getByTestId("twin3d-status")).toHaveAttribute("data-state", "idle");
    expect(screen.getByTestId("twin3d-status")).toHaveTextContent("3,210 buildings in view");
    report(stats({ wanted: 0, drawn: 0, buildings: 0 }));
    expect(screen.getByTestId("twin3d-status")).toHaveTextContent("No buildings in this view");
    expect(screen.queryByTestId("twin3d-tile-error")).toBeNull();
  });

  it("shows tiles that failed and lets the user ask again", async () => {
    await open();
    report(stats({ failed: 2, drawn: 2, error: "The tile is listed but not present on this server" }));
    const err = screen.getByTestId("twin3d-tile-error");
    expect(err).toHaveTextContent("2 building tiles could not be loaded");
    expect(err).toHaveTextContent("listed but not present");
    expect(stub()).toHaveAttribute("data-retry", "0");
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(stub()).toHaveAttribute("data-retry", "1");
    report(stats({ ready: false, drawn: 0, wanted: 0, error: "The 3D content could not be reached" }));
    expect(screen.getByTestId("twin3d-tile-error")).toHaveTextContent("The building tiles could not be loaded");
  });

  it("selects a picked candidate: panel, URL and highlight target — without any identity lookup", async () => {
    await open();
    pick(building(1));
    expect(screen.getByTestId("building-panel")).toHaveAttribute("data-kind", "candidate");
    expect(window.location.search).toBe(`?view=3d&ref=${encodeURIComponent(TILE_INFO.candidates[1])}`);
    expect(stub()).toHaveAttribute("data-selected", TILE_INFO.candidates[1]);
    expect(api.asset).not.toHaveBeenCalled();
    expect(api.observations).not.toHaveBeenCalled();                              // a candidate is never looked up — not for readings either
    expect(screen.getByTestId("twin-candidate-insar")).toHaveTextContent("never by position");
    pick(null);                                                                   // a click on the ground
    expect(screen.getByTestId("building-none")).toBeInTheDocument();
    expect(window.location.search).toBe("?view=3d");
    expect(stub()).toHaveAttribute("data-selected", "");
  });

  it("selects a picked admitted building and reads its identity record and the observations the twin links to it", async () => {
    api.scene3d.mockResolvedValue(scene({ identity_scope: "test" }));
    api.asset.mockResolvedValue(asset(TILE_INFO.wsp_id));
    api.observations.mockResolvedValue({ wsp_id: TILE_INFO.wsp_id, count: 1, truncated: false, note: "observations reach a building only through an open reference",
      observations: [{ observation_uid: "o1", subject_ref: "huruma:101", generation_id: "gen-test", quantity: "vertical_velocity", value: -4.2, value_text: null, unit: "mm/yr",
                       uncertainty: 0.8, uncertainty_kind: "sigma", observed_at: null, observed_from: "2025-01-01T00:00:00Z", observed_to: "2025-03-01T00:00:00Z",
                       origin_class: "satellite_derived", method: "sbas", provenance_uid: "p1", reference_match_method: "x", reference_review_state: "y" }] });
    await open();
    expect(screen.getByTestId("twin3d-notices")).toHaveTextContent("identities are TEST identities");
    pick(building(0));
    await waitFor(() => expect(screen.getByTestId("building-asset")).toHaveAttribute("data-wsp", TILE_INFO.wsp_id));
    expect(api.asset).toHaveBeenCalledWith(TILE_INFO.wsp_id);
    expect(api.observations).toHaveBeenCalledWith(TILE_INFO.wsp_id);
    const obs = await screen.findByTestId("twin-observations");
    expect(obs).toHaveTextContent("vertical velocity");
    expect(obs).toHaveTextContent("-4.2 mm/yr ± 0.8");                             // the value with its unit and uncertainty, as stored
    expect(obs).toHaveTextContent("2025-01-01 00:00 UTC → 2025-03-01 00:00 UTC");
    expect(window.location.search).toBe(`?view=3d&ref=${encodeURIComponent(TILE_INFO.wsp_id)}`);
    await userEvent.click(screen.getByTestId("building-panel-close"));
    expect(screen.getByTestId("building-none")).toBeInTheDocument();
    expect(window.location.search).toBe("?view=3d");
  });

  it("says that an identity without a linked observation has no measurement — not no movement", async () => {
    api.asset.mockResolvedValue(asset(TILE_INFO.wsp_id));
    await open();
    pick(building(0));
    expect(await screen.findByTestId("twin-observations-none")).toHaveTextContent("the absence of a measurement — not a measurement of no movement");
  });

  it("waits for a deep-linked building until the scene has found it in a loaded tile", async () => {
    goto(`/?view=3d&ref=${encodeURIComponent(TILE_INFO.candidates[2])}`);
    await open();
    expect(stub()).toHaveAttribute("data-selected", TILE_INFO.candidates[2]);
    expect(screen.getByTestId("building-pending")).toHaveTextContent("Looking for the selected building");
    resolved(building(2));
    expect(screen.getByTestId("building-panel")).toHaveAttribute("data-ref", TILE_INFO.candidates[2]);
    expect(window.location.search).toBe(`?view=3d&ref=${encodeURIComponent(TILE_INFO.candidates[2])}`);
  });

  it("ignores a selection in the URL that is neither an identity nor a candidate reference", async () => {
    goto("/?view=3d&ref=17");
    await open();
    expect(stub()).toHaveAttribute("data-selected", "");
    expect(screen.getByTestId("building-none")).toBeInTheDocument();
  });

  it("flies to a city that has something and disables one that has nothing at all", async () => {
    await open();
    expect(screen.getByTestId("goto-nakuru")).toBeDisabled();
    expect(screen.getByTestId("goto-nakuru")).toHaveAttribute("title", "No tiles for this county on this instance");
    await userEvent.click(screen.getByTestId("goto-mombasa"));
    expect(stub()).toHaveAttribute("data-place", "mombasa:1");
    await userEvent.click(screen.getByTestId("goto-mombasa"));                    // again: a new request, not a no-op
    expect(stub()).toHaveAttribute("data-place", "mombasa:2");
    expect(screen.getByTestId("goto-mombasa")).toHaveAttribute("aria-current", "true");
  });

  it("says when there is no terrain", async () => {
    api.scene3d.mockResolvedValue(scene({}, { available: false, tiles: undefined }));
    await open();
    expect(screen.getByTestId("twin3d-notices")).toHaveTextContent("No terrain is available: buildings stand on a flat drawing plane; their place above it says nothing about their elevation");
    expect(within(screen.getByTestId("layer-relief")).getByTestId("layer-switch-relief")).toBeDisabled();
    expect(screen.getByTestId("layer-relief")).toHaveAttribute("data-availability", "unavailable");
  });

  it("keeps the map when the instance serves no 3D tiles: it says so, and the flat footprints stand in", async () => {
    archive.current = basemap();
    api.scene3d.mockResolvedValue({ buildings: { available: false }, terrain: { available: false }, note: "" });
    await open();
    expect(screen.getByTestId("twin3d-not-configured")).toHaveTextContent("No 3D building tiles are available here");
    expect(screen.getByTestId("twin3d-not-configured")).toHaveTextContent("The 2D views are not affected");
    await waitFor(() => expect(layersOn()).toContain("footprints"));
    expect(layersOn()).not.toContain("twinBuildings");
    expect(screen.queryByTestId("twin3d-status")).toBeNull();                      // there is no tile stream to report on
  });

  it("says how many buildings have no surface elevation, and what heights are measured from", async () => {
    const first = await open();
    expect(screen.getByTestId("twin3d-notices").textContent).not.toContain("no surface elevation");
    expect(screen.getByTestId("twin3d-notices")).toHaveAttribute("title", expect.stringContaining("WITHOUT a geoid correction"));
    first.unmount();
    api.scene3d.mockResolvedValue(scene({ elevation: { no_data: -9999, buildings_without_surface_elevation: 1234, vertical_reference: "…" } }));
    await open();
    expect(screen.getByTestId("twin3d-notices")).toHaveTextContent("1,234 buildings have no surface elevation (unknown)");
  });

  it("says why the 3D city model could not be opened and retries — and the map is there meanwhile", async () => {
    api.scene3d.mockRejectedValueOnce(new TwinApiError(503, "authorization_unavailable", "The session could not be verified", "req-3"));
    render(<CityWorkspace />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("The 3D city model could not be opened");
    expect(alert).toHaveTextContent("reference req-3");
    await screen.findByTestId("scene-stub");                                       // the workspace opens without the twin
    expect(stub()).toHaveAttribute("data-terrain", "false");
    expect(layersOn()).not.toContain("twinBuildings");
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(stub()).toHaveAttribute("data-terrain", "true"));
    expect(api.scene3d).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("does not offer a retry to an account that may not open it, and leads to the identity review", async () => {
    api.scene3d.mockRejectedValueOnce(new TwinApiError(403, "forbidden", "This account cannot read the 3D content"));
    render(<CityWorkspace />);
    expect(await screen.findByRole("alert")).toHaveTextContent("This account cannot open the 3D city model");
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    await userEvent.click(screen.getByTestId("open-identity-view"));
    expect(window.location.search).toBe("?view=identity");
  });
});

// ---- one workspace: the InSAR study areas in the city -----------------------------------------------------------------
describe("the InSAR study areas in the city workspace", () => {
  beforeEach(() => {
    insar.aois = AOIS;
    insar.bundles = { huruma: bundle(), mombasa: bundle({}, AOI_MOMBASA) };
    archive.current = basemap();
    api.scene3d.mockResolvedValue(scene({ counties: allCounties }, allTerrain));
  });

  it("opens on the city's first study area in the 3D city: InSAR is read per building, not drawn as a second set of buildings", async () => {
    await open();
    expect(insarInput.current?.activeCode).toBe("huruma");
    expect((mapProps.current?.start as { center: number[] }).center).toEqual([AOI_HURUMA.center_lon, AOI_HURUMA.center_lat]);
    await waitFor(() => expect(layersOn()).toEqual(expect.arrayContaining(["relief", "twinBuildings", "roads", "waterBodies", "waterways", "treeCover", "greenSpace"])));
    expect(layersOn()).not.toContain("insarBuildings");
    const show = () => insarInput.current?.show as { buildings: boolean; watch: boolean; shops: boolean };
    expect([show().buildings, show().watch, show().shops]).toEqual([false, false, false]);   // no study-area footprints over the twin
    expect(screen.getByTestId("layer-insarBuildings")).toHaveAttribute("data-availability", "limited");
    // the study area itself — its narrative, its export — is still there
    expect(screen.getByTestId("card-area")).toHaveTextContent("Huruma, Nairobi");
    expect(screen.getByTestId("card-area")).toHaveTextContent("Download CSV (2 buildings)");
    expect(screen.queryByTestId("key-insar")).toBeNull();
    expect(screen.queryByTestId("time-bar")).toBeNull();
  });

  it("keeps the standalone study-area view: its own footprints in place of the 3D buildings, its key, time series and export", async () => {
    await open();
    await studyAreaView();
    expect(layersOn()).not.toContain("twinBuildings");                             // one building layer at a time
    expect((insarInput.current?.show as { buildings: boolean }).buildings).toBe(true);
    expect(screen.getByTestId("key-insar")).toHaveTextContent("screening rank within this area");
    expect(screen.getByTestId("time-bar")).toBeInTheDocument();
    expect(screen.getByTestId("card-area")).toHaveTextContent("Download CSV (2 buildings)");
    expect(screen.getByTestId("risk-disclaimer")).toHaveTextContent("not validated");
    // … and back to the 3D city
    await userEvent.click(screen.getByTestId("layer-switch-twinBuildings"));
    await waitFor(() => expect(layersOn()).toContain("twinBuildings"));
    expect(layersOn()).not.toContain("insarBuildings");
    expect((insarInput.current?.show as { buildings: boolean }).buildings).toBe(false);
  });

  it("never clips the twin's buildings, and flags simulated data in the study-area view", async () => {
    await open();
    await studyAreaView();
    expect(mapProps.current).not.toHaveProperty("clip");                         // the map is never told to leave buildings out
    expect(screen.queryByTestId("simulated-flag")).toBeNull();
    insar.bundles = { huruma: bundle({ data_provenance: "synthetic", dataset: { generation_id: "gen-s", layers: {}, processing_mode: null,
      quality: { deformation_origin: "simulated", external_validation: "NOT VALIDATED" } } } as never) };
    await userEvent.selectOptions(screen.getByTestId("aoi-select"), "kilimani");   // (no bundle: nothing to draw)
    await userEvent.selectOptions(screen.getByTestId("aoi-select"), "huruma");
    expect(await screen.findByTestId("simulated-flag")).toHaveTextContent("Simulated study-area data · synthetic footprints");
    expect(stub()).toHaveAttribute("data-clip", "");
  });

  it("switches city: the study areas, the camera and the availability follow; Nakuru has no study area and says so", async () => {
    await open();
    await userEvent.click(screen.getByTestId("goto-mombasa"));
    expect(insarInput.current?.activeCode).toBe("mombasa");
    expect(stub()).toHaveAttribute("data-place", "mombasa:1");
    expect(screen.getByTestId("card-area")).toHaveTextContent("Mombasa Old Town / Kilindini");
    expect(screen.getByTestId("layer-roads")).toHaveAttribute("data-availability", "available");

    await userEvent.click(screen.getByTestId("goto-nakuru"));
    expect(screen.getByTestId("goto-nakuru")).not.toBeDisabled();
    expect(insarInput.current?.activeCode).toBeNull();
    expect(screen.getByTestId("aoi-none")).toHaveTextContent("No InSAR study area in Nakuru");
    expect(screen.getByTestId("area-none")).toHaveTextContent("No InSAR study area has been processed for Nakuru");
    expect(screen.getByTestId("layer-insarBuildings")).toHaveAttribute("data-availability", "unavailable");
    expect(screen.getByTestId("layer-switch-insarBuildings")).toBeDisabled();
    // the installed basemap archive does not reach Nakuru: its layers are off, whatever their switches say
    expect(screen.getByTestId("layer-roads")).toHaveAttribute("data-availability", "unavailable");
    expect(layersOn()).not.toContain("roads");
    expect(layersOn()).not.toContain("insarBuildings");
    expect(layersOn()).toEqual(expect.arrayContaining(["relief", "twinBuildings"]));
    expect(screen.queryByTestId("time-bar")).toBeNull();
  });

  it("follows the camera: a map moved into another city shows that city's study area and availability, not the one left", async () => {
    await open();
    expect(screen.getByTestId("goto-nairobi")).toHaveAttribute("aria-current", "true");
    const move = (center: [number, number]) => act(() => (mapProps.current?.onView as (v: unknown) => void)({ center, zoom: 13, pitch: 60, bearing: 0, bbox: [center[0] - 0.02, center[1] - 0.02, center[0] + 0.02, center[1] + 0.02], km2: 20 }));
    move([39.668, -4.05]);                                                         // dragged to Mombasa — no button pressed
    expect(screen.getByTestId("goto-mombasa")).toHaveAttribute("aria-current", "true");
    expect(screen.getByTestId("goto-nairobi")).not.toHaveAttribute("aria-current");
    expect(insarInput.current?.activeCode).toBe("mombasa");
    expect(stub()).toHaveAttribute("data-place", "");                              // the camera is the user's: no fly-to is asked for
    move([36.07, -0.3]);                                                           // on to Nakuru: no study area — said, not Mombasa's kept
    expect(insarInput.current?.activeCode).toBeNull();
    expect(screen.getByTestId("layer-insarBuildings")).toHaveAttribute("data-availability", "unavailable");
    expect(screen.getByTestId("layer-roads")).toHaveAttribute("data-availability", "unavailable");
    move([36.874, -1.251]);                                                        // and back to Nairobi
    expect(insarInput.current?.activeCode).toBe("huruma");
    expect(screen.getByTestId("layer-roads")).toHaveAttribute("data-availability", "available");
    move([38.0, -2.6]);                                                            // open country between the cities: nothing changes
    expect(screen.getByTestId("goto-nairobi")).toHaveAttribute("aria-current", "true");
    expect(insarInput.current?.activeCode).toBe("huruma");
  });

  it("switches layers on and off on the same map, and shows a layer's legend, source and limits", async () => {
    await open();
    const before = stub();
    await waitFor(() => expect(layersOn()).toContain("roads"));
    await userEvent.click(screen.getByTestId("layer-switch-roads"));
    expect(layersOn()).not.toContain("roads");
    expect(screen.getByTestId("layer-roads")).toHaveAttribute("data-on", "false");
    await userEvent.click(screen.getByTestId("layer-switch-waterPoints"));
    expect(layersOn()).toContain("waterPoints");
    expect(screen.getByTestId("layer-waterPoints")).toHaveAttribute("data-on", "true");
    expect(stub()).toBe(before);                                                   // the same map: nothing was navigated or remounted

    await userEvent.click(screen.getByTestId("layer-details-waterways"));
    const detail = screen.getByTestId("layer-detail-waterways");
    for (const label of ["River", "Stream", "Canal", "Open drain or ditch (where mapped)"]) expect(detail).toHaveTextContent(label);
    expect(detail).toHaveTextContent("OpenStreetMap contributors");
    expect(detail).toHaveTextContent("not an engineered drainage network");
    expect(within(detail).getByTestId("layer-opacity-waterways")).toHaveValue("100");
    // the key lists what is on — and only that
    expect(screen.getByTestId("map-key")).toHaveTextContent("Water points");
    expect(screen.queryByTestId("key-roads")).toBeNull();
  });

  it("lists the datasets PE does not have with what is missing — and never as a switch", async () => {
    await open();
    for (const id of ["drainageNetwork", "waterDistribution", "groundwater", "canopyRaster"]) {
      expect(screen.getByTestId(`layer-${id}`)).toHaveAttribute("data-availability", "missing");
      expect(screen.queryByTestId(`layer-switch-${id}`)).toBeNull();
    }
    await userEvent.click(screen.getByTestId("layer-details-groundwater"));
    expect(screen.getByTestId("layer-detail-groundwater")).toHaveTextContent("no endpoint returns it");
    expect(screen.getByTestId("layer-detail-groundwater")).toHaveTextContent("Needs:");
    expect(layersOn()).not.toContain("groundwater");
  });

  it("shows hazard screening as the twin's coverage states — a status, not a layer", async () => {
    api.floodCoverage.mockResolvedValue({ statement: "Regional SCREENING information. Not a validated hydraulic model.", coverage: [
      { layer: "flood_terrain_hand", title: "Height above nearest drainage", state: "processed_awaiting_qc", products: 1, county: "KE-30" },
      { layer: "flood_coastal_inundation", title: "Coastal inundation", state: "unavailable", products: 0, county: "KE-30" },
      { layer: "flood_terrain_hand", title: "Height above nearest drainage", state: "processed_awaiting_qc", products: 1, county: "KE-28" }] });
    await open();
    await waitFor(() => expect(screen.getByTestId("layer-floodScreening")).toHaveAttribute("data-availability", "status_only"));
    expect(api.floodCoverage).toHaveBeenCalledWith("KE-30");
    expect(screen.queryByTestId("layer-switch-floodScreening")).toBeNull();
    await userEvent.click(screen.getByTestId("layer-details-floodScreening"));
    const detail = screen.getByTestId("layer-detail-floodScreening");
    expect(detail).toHaveTextContent("Not a validated hydraulic model");
    expect(within(detail).getByTestId("hazard-coverage")).toHaveTextContent("Height above nearest drainage");
    expect(within(detail).getByTestId("hazard-coverage")).toHaveTextContent("processed awaiting qc");
    expect(within(detail).getByTestId("hazard-coverage").querySelectorAll("li")).toHaveLength(2);      // this county's only
    // the landslide service did not answer: nothing is known — said as such
    expect(screen.getByTestId("layer-landslideScreening")).toHaveAttribute("data-availability", "unavailable");
  });

  it("shows a selected study-area building's readings with their units, period, source and validation status", async () => {
    await open();
    selectInsar(0);
    const panel = screen.getByTestId("insar-building");
    expect(panel).toHaveAttribute("data-building", "101");
    expect(panel).toHaveTextContent("Building #101");
    expect(panel).toHaveTextContent("No permanent identity linked (unresolved)");
    expect(screen.getByTestId("insar-period")).toHaveTextContent("2025-01-01 → 2025-03-01 (3 epochs)");
    expect(screen.getByTestId("insar-origin")).toHaveTextContent("Measured (Sentinel-1 InSAR)");
    expect(screen.getByTestId("insar-validation")).toHaveTextContent("NOT VALIDATED");
    expect(screen.getByTestId("insar-context")).toHaveTextContent("velocity mm/yr · displacement mm · coherence 0–1");
    expect(panel).toHaveTextContent("Screening indicator — not a safety certification");
    expect(insarInput.current?.selectedRow).toBe(0);
    expect(screen.getByTestId("card-building")).toHaveTextContent("InSAR building #101");

    // an unmeasured building: no reading is invented
    selectInsar(1);
    expect(screen.getByTestId("insar-building")).toHaveTextContent("No displacement series — this building was not measured by InSAR");

    // one building at a time, of one kind: picking a twin building replaces the InSAR selection, and the reverse
    pick(building(1));
    expect(screen.queryByTestId("insar-building")).toBeNull();
    expect(screen.getByTestId("building-panel")).toHaveAttribute("data-kind", "candidate");
    selectInsar(0);
    expect(screen.queryByTestId("building-panel")).toBeNull();
    expect(stub()).toHaveAttribute("data-selected", "");
    await userEvent.click(screen.getByTestId("insar-building-clear"));
    expect(screen.getByTestId("building-none")).toBeInTheDocument();
  });

  it("says that simulated values are simulated, in the building's panel as on the map", async () => {
    insar.bundles = { huruma: bundle({ data_provenance: "synthetic", dataset: { generation_id: "gen-s", layers: {}, processing_mode: null,
      quality: { deformation_origin: "simulated", external_validation: "NOT VALIDATED" } } } as never) };
    await open();
    selectInsar(0);
    expect(screen.getByTestId("insar-origin")).toHaveTextContent("Simulated — generated demonstration data, not a satellite observation");
  });

  it("colours the study area by the reading chosen; playing the time series shows the measured movement", async () => {
    await open();
    await studyAreaView();
    expect(insarInput.current?.metric).toBe("rank");
    await userEvent.click(screen.getByTestId("metric-subsidence"));
    expect(insarInput.current?.metric).toBe("subsidence");
    expect(screen.getByTestId("key-insar")).toHaveTextContent("vertical velocity");
    await userEvent.click(screen.getByTestId("metric-rank"));
    expect(insarInput.current?.metric).toBe("rank");
    await userEvent.click(screen.getByTestId("time-play"));
    expect(insarInput.current?.metric).toBe("subsidence");
    expect(screen.getByTestId("time-play")).toHaveTextContent("Pause");
    expect(screen.getByTestId("time-date")).toHaveTextContent(/2025-0[123]-01/);
  });

  it("shows registered identities as a layer of the same map (what the 2D identity page's map did) and opens one's record", async () => {
    const view = (km2: number) => act(() => (mapProps.current?.onView as (v: unknown) => void)({ center: [36.81, -1.29], zoom: 17, pitch: 60, bearing: 0, bbox: [36.809, -1.291, 36.811, -1.289], km2 }));
    api.assetsInBbox.mockResolvedValue({ features: [feature(WSP_A), feature(WSP_B, 0.001, "retired")], count: 2, next_cursor: null });
    api.asset.mockResolvedValue(asset(WSP_A));
    api.xrefs.mockResolvedValue({ items: [], next_cursor: null });
    api.lineage.mockResolvedValue({ events: [], successors: [] });
    api.geometryVersions.mockResolvedValue({ versions: [] });
    api.hierarchy.mockRejectedValue(new TwinApiError(404, "not_found", "none"));
    await open();
    expect(stub()).toHaveAttribute("data-identities", "off");                      // off by default: nothing is asked for
    expect(api.assetsInBbox).not.toHaveBeenCalled();
    view(6);                                                                       // a wide view: more than the registry answers for
    await userEvent.click(screen.getByTestId("layer-switch-identities"));
    expect(screen.getByTestId("layer-identities")).toHaveAttribute("data-availability", "limited");
    expect(api.assetsInBbox).not.toHaveBeenCalled();
    expect(stub()).toHaveAttribute("data-identities", "");
    view(0.05);                                                                    // zoomed in: the footprints in view are read
    await waitFor(() => expect(stub()).toHaveAttribute("data-identities", `${WSP_A},${WSP_B}`));
    expect(api.assetsInBbox).toHaveBeenCalledWith([36.809, -1.291, 36.811, -1.289]);
    expect(screen.getByTestId("layer-identities")).toHaveAttribute("data-availability", "available");
    // a click on a footprint: the identity's record, by its wsp_id — and the observations the twin links to it
    act(() => (mapProps.current?.onIdentity as (id: string) => void)(WSP_A));
    expect(screen.getByTestId("identity-building")).toHaveAttribute("data-wsp", WSP_A);
    await waitFor(() => expect(screen.getByTestId("asset-panel")).toHaveAttribute("data-wsp", WSP_A));
    expect(api.observations).toHaveBeenCalledWith(WSP_A);
    expect(stub()).toHaveAttribute("data-identities", `${WSP_A}*,${WSP_B}`);       // the selected footprint is marked on the map
    await userEvent.click(screen.getByTestId("identity-building-clear"));
    expect(screen.getByTestId("building-none")).toBeInTheDocument();
  });

  it("says so when the identity registry does not answer, instead of showing an empty layer", async () => {
    api.assetsInBbox.mockRejectedValue(new TwinApiError(503, "database_unavailable", "The twin database is not available"));
    await open();
    await userEvent.click(screen.getByTestId("layer-switch-identities"));
    act(() => (mapProps.current?.onView as (v: unknown) => void)({ center: [36.81, -1.29], zoom: 17, pitch: 60, bearing: 0, bbox: [36.809, -1.291, 36.811, -1.289], km2: 0.05 }));
    expect(await screen.findByTestId("identities-unavailable")).toHaveTextContent("Identities unavailable");
    await userEvent.click(screen.getByTestId("layer-details-identities"));
    expect(screen.getByTestId("layer-detail-identities")).toHaveTextContent("The identity registry did not answer (The twin database is not available)");
    expect(stub()).toHaveAttribute("data-identities", "");
  });

  it("keeps working without the InSAR service: the city is there, and the gap is named", async () => {
    insar.aois = null; insar.regErr = { kind: "network", message: "refused", cause: new Error("refused") }; insar.bundles = {};
    await open();
    expect(layersOn()).toEqual(expect.arrayContaining(["twinBuildings", "roads"]));
    expect(screen.getByTestId("insar-unavailable")).toHaveTextContent("The InSAR service is not answering (unreachable)");
    expect(screen.getByTestId("layer-insarBuildings")).toHaveAttribute("data-availability", "unavailable");
  });
});

// ---- managing the screen ------------------------------------------------------------------------------------------------
describe("the workspace's panels, modes and fullscreen", () => {
  beforeEach(() => {
    insar.aois = AOIS;
    insar.bundles = { huruma: bundle(), mombasa: bundle({}, AOI_MOMBASA) };
    archive.current = basemap();
    api.scene3d.mockResolvedValue(scene({ counties: allCounties }, allTerrain));
  });

  it("collapses a card to its title and expands it again — collapsed is not closed", async () => {
    await open();
    const card = screen.getByTestId("card-area");
    const toggle = screen.getByTestId("card-area-toggle");
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(within(card).getByRole("button", { name: /Download CSV/ })).toBeVisible();
    await userEvent.click(toggle);
    expect(card).toHaveAttribute("data-collapsed", "true");
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(card).toBeInTheDocument();                                              // it keeps its place …
    expect(toggle).toHaveTextContent("Study area");                                // … its title …
    expect(toggle).toHaveTextContent("Huruma, Nairobi");                           // … and says what it holds
    expect(within(card).getByText(/Download CSV/)).not.toBeVisible();              // its content is hidden, not removed
    await userEvent.click(toggle);
    expect(card).toHaveAttribute("data-collapsed", "false");
    expect(within(card).getByRole("button", { name: /Download CSV/ })).toBeVisible();
    // the other cards were not touched
    expect(screen.getByTestId("card-building")).toHaveAttribute("data-collapsed", "false");
    expect(screen.getByTestId("card-data")).toHaveAttribute("data-collapsed", "true");     // collapsed from the start: still there
  });

  it("keeps a collapsed card's content: a selection made before is still there after", async () => {
    await open();
    selectInsar(0);
    await userEvent.click(screen.getByTestId("card-building-toggle"));
    expect(screen.getByTestId("card-building-toggle")).toHaveTextContent("InSAR building #101");
    expect(screen.getByTestId("insar-building")).not.toBeVisible();
    await userEvent.click(screen.getByTestId("card-building-toggle"));
    expect(screen.getByTestId("insar-building")).toBeVisible();
    expect(insarInput.current?.selectedRow).toBe(0);
  });

  it("collapses the layer and details panels to give the map the room, and brings them back", async () => {
    await open();
    expect(screen.getByTestId("layer-panel")).toBeVisible();
    await userEvent.click(screen.getByTestId("layers-collapse"));
    expect(screen.getByTestId("layer-panel")).not.toBeVisible();
    await userEvent.click(screen.getByTestId("details-collapse"));
    expect(screen.getByTestId("details-panel")).not.toBeVisible();
    await userEvent.click(screen.getByTestId("layers-open"));
    await userEvent.click(screen.getByTestId("details-open"));
    expect(screen.getByTestId("layer-panel")).toBeVisible();
    expect(screen.getByTestId("details-panel")).toBeVisible();
  });

  it("switches between the 3D and the 2D view of the same scene", async () => {
    await open();
    const before = stub();
    expect(stub()).toHaveAttribute("data-dimension", "3d");
    expect(screen.getByTestId("mode-3d")).toHaveAttribute("aria-pressed", "true");
    await userEvent.click(screen.getByTestId("mode-2d"));
    expect(stub()).toHaveAttribute("data-dimension", "2d");
    expect(screen.getByRole("heading", { name: "2D city map" })).toBeInTheDocument();
    expect(stub()).toBe(before);                                                   // not another page, not another map
    expect(window.location.search).toBe("?view=3d");
    await userEvent.click(screen.getByTestId("mode-3d"));
    expect(screen.getByRole("heading", { name: "3D city model" })).toBeInTheDocument();
  });

  it("gives the map the whole screen and comes back with the city, the layers, the mode and the selection intact", async () => {
    await open();
    await userEvent.click(screen.getByTestId("goto-mombasa"));
    await userEvent.click(screen.getByTestId("layer-switch-roads"));
    await userEvent.click(screen.getByTestId("theme-dark"));
    await userEvent.click(screen.getByTestId("mode-2d"));
    selectInsar(1);
    const before = stub();
    const view = screen.getByTestId("twin3d-view");

    await userEvent.click(screen.getByTestId("fullscreen-toggle"));
    expect(view).toHaveAttribute("data-fullscreen", "true");
    expect(screen.getByTestId("goto-mombasa")).not.toBeVisible();                  // the top bar and the panels step aside
    expect(screen.getByTestId("layer-panel")).not.toBeVisible();
    expect(screen.getByTestId("details-panel")).not.toBeVisible();
    expect(stub()).toBe(before);                                                   // the same map, still mounted
    expect(screen.getByTestId("fullscreen-toggle")).toHaveAccessibleName("Leave fullscreen");
    // layers stay reachable from the map itself
    await userEvent.click(screen.getByTestId("layers-open"));
    expect(screen.getByTestId("layer-panel")).toBeVisible();

    await userEvent.keyboard("{Escape}");                                          // Escape leaves fullscreen
    expect(view).toHaveAttribute("data-fullscreen", "false");
    expect(stub()).toBe(before);
    expect(screen.getByTestId("goto-mombasa")).toHaveAttribute("aria-current", "true");
    expect(insarInput.current?.activeCode).toBe("mombasa");
    expect(layersOn()).not.toContain("roads");
    expect(stub()).toHaveAttribute("data-theme", "dark");
    expect(stub()).toHaveAttribute("data-dimension", "2d");
    expect(insarInput.current?.selectedRow).toBe(1);
    expect(screen.getByTestId("insar-building")).toBeVisible();
  });

  it("offers every control to the keyboard, with a name", async () => {
    await open();
    await studyAreaView();
    const user = userEvent.setup();
    screen.getByTestId("mode-2d").focus();
    await user.keyboard("{Enter}");
    expect(stub()).toHaveAttribute("data-dimension", "2d");
    screen.getByTestId("layer-switch-treeCover").focus();
    await user.keyboard(" ");
    expect(layersOn()).not.toContain("treeCover");
    screen.getByTestId("card-key-toggle").focus();
    await user.keyboard("{Enter}");
    expect(screen.getByTestId("card-key")).toHaveAttribute("data-collapsed", "true");
    expect(screen.getByTestId("layer-switch-treeCover")).toHaveAccessibleName("Woodland & forest (mapped): off");
    expect(screen.getByTestId("fullscreen-toggle")).toHaveAccessibleName("Fullscreen map");
    expect(screen.getByTestId("time-slider")).toHaveAccessibleName("Observation date");
    for (const b of screen.getAllByRole("button")) expect(b, b.outerHTML.slice(0, 120)).toHaveAccessibleName();
  });
});

// ---- small screens ------------------------------------------------------------------------------------------------------
describe("the workspace on a small screen", () => {
  beforeEach(() => {
    insar.aois = AOIS;
    insar.bundles = { huruma: bundle() };
    archive.current = basemap();
    api.scene3d.mockResolvedValue(scene({ counties: allCounties }, allTerrain));
    vi.stubGlobal("matchMedia", (query: string) => ({ matches: false, media: query, addEventListener: () => undefined, removeEventListener: () => undefined }));
    return () => vi.unstubAllGlobals();
  });

  it("gives the screen to the map: layers and details are one sheet, collapsed to its tab bar", async () => {
    await open();
    expect(screen.getByTestId("twin3d-view")).toHaveAttribute("data-layout", "compact");
    const sheet = screen.getByTestId("sheet");
    expect(sheet).toHaveAttribute("data-size", "peek");
    expect(screen.getByTestId("layer-panel")).not.toBeVisible();
    expect(screen.getByTestId("card-building")).not.toBeVisible();
    for (const tab of ["layers", "building", "area"]) expect(screen.getByTestId(`sheet-tab-${tab}`)).toBeVisible();      // collapsed, not gone
    expect(screen.queryByTestId("layers-collapse")).toBeNull();                    // no side columns on a small screen
  });

  it("opens a tab, switches tabs, and collapses again without losing what was set", async () => {
    await open();
    const sheet = screen.getByTestId("sheet");
    await userEvent.click(screen.getByTestId("sheet-tab-layers"));
    expect(sheet).toHaveAttribute("data-size", "half");
    expect(screen.getByTestId("layer-panel")).toBeVisible();
    expect(screen.getByTestId("sheet-tab-layers")).toHaveAttribute("aria-selected", "true");
    await userEvent.click(screen.getByTestId("layer-switch-roads"));
    await userEvent.click(screen.getByTestId("sheet-tab-area"));
    expect(screen.getByTestId("layer-panel")).not.toBeVisible();
    expect(screen.getByTestId("card-area")).toBeVisible();
    await userEvent.click(screen.getByTestId("sheet-tab-area"));                   // the open tab again: collapse
    expect(sheet).toHaveAttribute("data-size", "peek");
    expect(screen.getByTestId("card-area")).not.toBeVisible();
    await userEvent.click(screen.getByTestId("sheet-size"));                       // the handle: expand, taller, collapse
    expect(sheet).toHaveAttribute("data-size", "half");
    await userEvent.click(screen.getByTestId("sheet-size"));
    expect(sheet).toHaveAttribute("data-size", "full");
    await userEvent.click(screen.getByTestId("sheet-size"));
    expect(sheet).toHaveAttribute("data-size", "peek");
    expect(layersOn()).not.toContain("roads");                                     // what was switched off is still off
    await userEvent.click(screen.getByTestId("sheet-tab-layers"));
    expect(screen.getByTestId("layer-roads")).toHaveAttribute("data-on", "false");
  });

  it("brings a selected building's readings up, and marks the tab when the sheet is collapsed again", async () => {
    await open();
    selectInsar(0);
    expect(screen.getByTestId("sheet")).toHaveAttribute("data-size", "half");
    expect(screen.getByTestId("sheet-tab-building")).toHaveAttribute("aria-selected", "true");
    expect(screen.getByTestId("insar-building")).toBeVisible();
    await userEvent.click(screen.getByTestId("sheet-tab-building"));
    expect(screen.getByTestId("sheet")).toHaveAttribute("data-size", "peek");
    expect(within(screen.getByTestId("sheet-tab-building")).getByLabelText("a building is selected")).toBeInTheDocument();
    expect(insarInput.current?.selectedRow).toBe(0);
  });

  it("goes fullscreen and back on a small screen, with the sheet reachable from the map", async () => {
    await open();
    await userEvent.click(screen.getByTestId("sheet-tab-layers"));
    const before = stub();
    await userEvent.click(screen.getByTestId("fullscreen-toggle"));
    expect(screen.getByTestId("sheet")).not.toBeVisible();
    expect(screen.getByTestId("goto-nairobi")).not.toBeVisible();
    await userEvent.click(screen.getByTestId("fs-sheet-toggle"));
    expect(screen.getByTestId("sheet")).toBeVisible();
    await userEvent.click(screen.getByTestId("fullscreen-toggle"));
    expect(screen.getByTestId("twin3d-view")).toHaveAttribute("data-fullscreen", "false");
    expect(screen.getByTestId("sheet")).toHaveAttribute("data-size", "half");      // as it was left
    expect(stub()).toBe(before);
  });
});

// ---- M10 critical infrastructure (SYNTHETIC answers of the twin's infrastructure routes; mocked twin, no browser) ----
describe("critical infrastructure in the workspace (M10)", () => {
  const RECORDS = { synthetic: { "bridge|KE-30": 6, "road|KE-30": 1, "dam_reservoir|KE-30": 1, "facility|KE-30": 1 } };
  const smallView = () => act(() => (mapProps.current?.onView as (v: unknown) => void)({ center: [36.81, -1.29], zoom: 17, pitch: 60, bearing: 0,
    bbox: [36.809, -1.291, 36.811, -1.289], km2: 0.05 }));
  const drawn = () => (mapProps.current?.infrastructure as { features: { properties: { wsp_id: string; family: string; kind: string } }[] }).features;
  const pickInfra = (wsp: string) => act(() => (mapProps.current?.onInfrastructure as (w: string) => void)(wsp));
  const noForbidden = (text: string) => { for (const f of FORBIDDEN) expect(text, f).not.toContain(f); };

  it("draws the bridges from admitted public records only: C4 is not in the map's data, cannot be selected, and is not exported", async () => {
    api.infrastructureCoverage.mockResolvedValue(coverageAnswer(RECORDS));
    api.infrastructureAssets.mockResolvedValue(assetsPage({ extra: true, cells: true }));
    api.infrastructureAsset.mockImplementation(async (w: string) => C0_BRIDGES.find((b) => b.wsp_id === w));
    api.infrastructureExport.mockResolvedValue(exportAnswer());
    await open();
    await waitFor(() => expect(screen.getByTestId("layer-infraBridges")).toHaveAttribute("data-availability", "limited"));
    expect(layersOn()).toContain("infraBridges");                                   // first-class, on by default
    smallView();
    await waitFor(() => expect(drawn()).toHaveLength(9));
    expect(api.infrastructureAssets).toHaveBeenCalledWith([36.809, -1.291, 36.811, -1.289]);
    expect(drawn().filter((f) => f.properties.family === "bridge").map((f) => f.properties.kind)).toEqual(["road", "railway", "railway", "pedestrian", "pedestrian", "culvert"]);
    noForbidden(JSON.stringify(mapProps.current?.infrastructure));

    // a query on a C4 identifier selects nothing; a public bridge opens its record
    pickInfra(C4_BRIDGE.wsp_id);
    expect(screen.queryByTestId("infra-info")).toBeNull();
    pickInfra(C0_BRIDGES[1].wsp_id);
    const info = await screen.findByTestId("infra-info");
    expect(screen.getByTestId("infra-info-type")).toHaveTextContent("Railway bridge");
    expect(info).toHaveTextContent("SYNTHETIC — SYNTHETIC TEST FIXTURE");
    expect(info).toHaveTextContent("m10.synthetic_fixture");
    expect(info).toHaveTextContent("synthetic_no_licence");
    expect(screen.getByTestId("infra-info-accuracy")).toHaveTextContent("NOT VERIFIED");
    expect(screen.getByTestId("infra-info-missing")).toHaveTextContent("Not supplied by the source: owner operator — missing, not a value");
    await waitFor(() => expect(api.infrastructureAsset).toHaveBeenCalledWith(C0_BRIDGES[1].wsp_id));
    await waitFor(() => expect(drawn().find((f) => f.properties.wsp_id === C0_BRIDGES[1].wsp_id)).toMatchObject({ properties: { selected: true } }));

    // the C4 status row: withheld, the generalised cells named but not drawn, the dropped records counted — nothing of them shown
    await userEvent.click(screen.getByTestId("layer-details-infraRestricted"));
    expect(screen.getByTestId("layer-detail-infraRestricted")).toHaveTextContent("8 records that this client may not show reached it and were dropped unseen");

    // export: the API's file, re-checked — the C4 and the unclassified record are left out
    await userEvent.click(screen.getByTestId("infra-export"));
    await waitFor(() => expect(screen.getByTestId("infra-export-result")).toHaveTextContent("9 public records exported (9 SYNTHETIC)"));
    expect(screen.getByTestId("infra-export-result")).toHaveTextContent("2 records were not public and left out");
    expect(api.infrastructureExport).toHaveBeenCalledWith([36.809, -1.291, 36.811, -1.289]);

    noForbidden(document.body.textContent ?? "");
    noForbidden(document.body.innerHTML);
    expect([...asked].filter((k) => k.startsWith("infrastructure")).sort()).toEqual(["infrastructureAsset", "infrastructureAssets", "infrastructureCoverage", "infrastructureExport"]);
  });

  it("a record the twin answers for as class C4 is dropped from the map and the panel at once", async () => {
    api.infrastructureCoverage.mockResolvedValue(coverageAnswer(RECORDS));
    api.infrastructureAssets.mockResolvedValue(assetsPage());
    api.infrastructureAsset.mockResolvedValue({ ...C0_BRIDGES[0], sensitivity_class: "C4", attributes: { owner_operator: "FORBIDDEN-OPERATOR-1" } });
    await open();
    smallView();
    await waitFor(() => expect(drawn()).toHaveLength(9));
    pickInfra(C0_BRIDGES[0].wsp_id);
    await waitFor(() => expect(drawn().map((f) => f.properties.wsp_id)).not.toContain(C0_BRIDGES[0].wsp_id));
    expect(screen.queryByTestId("infra-info")).toBeNull();
    noForbidden(document.body.innerHTML);
  });

  it("data unavailable / not acquired is said as such for every family and county — never as 'no infrastructure'", async () => {
    api.infrastructureCoverage.mockResolvedValue(coverageAnswer());
    await open();
    await waitFor(() => expect(screen.getByTestId("layer-infraBridges")).toHaveAttribute("data-availability", "unavailable"));
    expect(screen.getByTestId("layer-switch-infraBridges")).toBeDisabled();
    expect(layersOn()).not.toContain("infraBridges");
    await userEvent.click(screen.getByTestId("layer-details-infraBridges"));
    expect(screen.getByTestId("layer-detail-infraBridges")).toHaveTextContent("Nairobi: Data unavailable. No public record is registered for this family.");
    expect(screen.getByTestId("layer-detail-infraBridges")).toHaveTextContent("not ‘no infrastructure’");
    expect(screen.getByTestId("layer-infraUtilities")).toHaveAttribute("data-availability", "status_only");
    expect(screen.queryByTestId("layer-switch-infraUtilities")).toBeNull();
    expect(screen.getAllByTestId("infra-coverage-cell")).toHaveLength(5);                    // this county's families
    await userEvent.click(screen.getByTestId("infra-coverage-all"));
    const cells = screen.getAllByTestId("infra-coverage-cell");
    expect(cells).toHaveLength(15);                                                          // every family × county
    expect(cells.map((c) => c.getAttribute("data-category")).sort()).toEqual([...Array(12).fill("not_acquired"), ...Array(3).fill("unavailable")]);
    for (const c of cells) expect(c.textContent?.replace(/‘no infrastructure’/g, "")).not.toMatch(/no infrastructure/i);
    smallView();
    expect(api.infrastructureAssets).not.toHaveBeenCalled();                                 // nothing to ask for: no request
    expect(screen.getByTestId("infra-export")).toBeDisabled();
  });

  it("when the twin's coverage cannot be read, nothing is known — and the layers cannot be switched on", async () => {
    await open();
    await waitFor(() => expect(screen.getByTestId("layer-infraBridges")).toHaveAttribute("data-availability", "unavailable"));
    expect(screen.getByTestId("infra-coverage-error")).toHaveTextContent("Infrastructure coverage could not be read (The twin database is not available)");
    expect(screen.getByTestId("infra-coverage-error")).toHaveTextContent("this is not ‘no infrastructure’");
  });

  it("the quality report is the reviewers': a 403 says so; a report shows its statuses, no percentage", async () => {
    api.infrastructureCoverage.mockResolvedValue(coverageAnswer());
    api.infrastructureQuality.mockRejectedValueOnce(new TwinApiError(403, "forbidden", "Reviewer role required"));
    await open();
    await userEvent.click(screen.getByTestId("infra-quality"));
    expect(await screen.findByTestId("infra-quality-error")).toHaveTextContent("The quality report is for reviewers.");
    api.infrastructureQuality.mockResolvedValueOnce({ scope: "class C0 records only", summary: { real_records: 0, synthetic_records: 108,
      attribute_completeness: "NOT RUN", sensitivity_assignment: "NOT RUN", positional_accuracy: "NOT VERIFIED", freshness: "NOT VERIFIED" } });
    await userEvent.click(screen.getByTestId("infra-quality"));
    const rep = await screen.findByTestId("infra-quality-report");
    expect(rep).toHaveTextContent("Attribute completeness: NOT RUN");
    expect(rep.textContent).not.toMatch(/%/);
  });
});
