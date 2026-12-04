import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

// The WebGL scene cannot run in jsdom: it is replaced by a stand-in with exactly its contract. The real scene is
// exercised in a browser (twin/e2e/twin3d.e2e.cjs).
const mapProps: { current: Record<string, unknown> | null } = { current: null };
vi.mock("./Twin3DMap", () => ({
  Twin3DMap: (p: Record<string, unknown>) => {
    mapProps.current = p;
    const place = p.place as { place: { key: string }; n: number } | null;
    return <div data-testid="scene-stub" data-selected={(p.selectedRef as string | null) ?? ""} data-place={place ? `${place.place.key}:${place.n}` : ""} data-retry={String(p.retry)} />;
  },
}));

const api = { scene3d: vi.fn(), asset: vi.fn() };
vi.mock("../../lib/twinApi", async (orig) => {
  const actual = await orig<typeof import("../../lib/twinApi")>();
  return { ...actual, twinApi: new Proxy({}, { get: (_t, k: string) => (...a: unknown[]) => (api as Record<string, (...x: unknown[]) => unknown>)[k](...a) }) };
});

import { act } from "react";
import { TwinApiError } from "../../lib/twinApi";
import { parseTile } from "../../lib/twin3d/glb";
import { readBuilding, type PickedBuilding } from "../../lib/twin3d/identity";
import type { StreamStats } from "../../lib/twin3d/tileStream";
import { asset } from "../../test-utils/identityFixtures";
import { TILE_INFO, countyTileset, rootTileset, scene, tileBytes } from "../../test-utils/twin3dFixtures";
import { Twin3DView } from "./Twin3DView";

const columns = parseTile(tileBytes()).columns;
const building = (k: number) => readBuilding("tile", columns, k) as PickedBuilding;
const stats = (over: Partial<StreamStats> = {}): StreamStats => ({ ready: true, wanted: 4, drawn: 4, loading: 0, queued: 0, failed: 0, cached: 4,
  cachedBytes: 1000, buildings: 3210, requests: 5, error: null, ...over });
const report = (s: StreamStats) => act(() => (mapProps.current?.onStats as (s: StreamStats) => void)(s));
const pick = (b: PickedBuilding | null) => act(() => (mapProps.current?.onPick as (b: PickedBuilding | null) => void)(b));
const resolved = (b: PickedBuilding | null) => act(() => (mapProps.current?.onResolved as (b: PickedBuilding | null) => void)(b));
const open = async () => { render(<Twin3DView />); await screen.findByTestId("scene-stub"); };
/** Put the client at a URL the way a page load or the back button does (the view state follows popstate). */
const goto = (url: string) => { window.history.replaceState({}, "", url); window.dispatchEvent(new PopStateEvent("popstate")); };

describe("3D city model view", () => {
  beforeEach(() => {
    api.scene3d.mockReset(); api.asset.mockReset(); mapProps.current = null;
    goto("/?view=3d");
    api.scene3d.mockResolvedValue(scene());
  });

  it("opens the scene for what the instance serves and says what is drawn and how certain it is", async () => {
    render(<Twin3DView />);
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
    expect(screen.getByTestId("building-none")).toHaveTextContent("1,234 buildings");
    expect(screen.getByTestId("twin3d-status")).toHaveAttribute("data-state", "starting");
  });

  // 05 P-07: the tile requests of the first view go out BEFORE the map is set up (setting it up keeps the main thread
  // busy, and a tileset arriving meanwhile could not ask for what it points at)
  it("asks for the first view's tilesets and tiles first, and sets the map up once they are asked for", async () => {
    const pending: { url: string; answer: (r: Response) => void }[] = [];
    vi.stubGlobal("fetch", vi.fn((url: string) => new Promise<Response>((answer) => pending.push({ url: String(url), answer }))));
    try {
      render(<Twin3DView />);
      await screen.findByTestId("twin3d-priming");
      expect(screen.queryByTestId("scene-stub")).toBeNull();                      // no map yet …
      await waitFor(() => expect(pending.some((p) => p.url.endsWith("/v1/3d/tiles/tileset.json"))).toBe(true));   // … and the root tileset is asked for
      const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
      pending.find((p) => p.url.endsWith("/v1/3d/tiles/tileset.json"))?.answer(json(rootTileset()));
      await waitFor(() => expect(pending.some((p) => p.url.endsWith("/nairobi/tileset.json"))).toBe(true));
      expect(screen.queryByTestId("scene-stub")).toBeNull();                      // the county tileset is still on its way
      pending.find((p) => p.url.endsWith("/nairobi/tileset.json"))?.answer(json(countyTileset(TILE_INFO.transform, "REPLACE")));
      await screen.findByTestId("scene-stub");                                    // every tileset of the view is read: the map
      expect(pending.filter((p) => p.url.endsWith(".glb")).length).toBeGreaterThan(0);          // its tiles were asked for first
      expect((mapProps.current?.stream as { stats: () => StreamStats }).stats().ready).toBe(true);   // the map is given THAT stream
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
    expect(screen.getByTestId("scene-stub")).toHaveAttribute("data-retry", "0");
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(screen.getByTestId("scene-stub")).toHaveAttribute("data-retry", "1");
    report(stats({ ready: false, drawn: 0, wanted: 0, error: "The 3D content could not be reached" }));
    expect(screen.getByTestId("twin3d-tile-error")).toHaveTextContent("The building tiles could not be loaded");
  });

  it("selects a picked candidate: panel, URL and highlight target — without any identity lookup", async () => {
    await open();
    pick(building(1));
    expect(screen.getByTestId("building-panel")).toHaveAttribute("data-kind", "candidate");
    expect(window.location.search).toBe(`?view=3d&ref=${encodeURIComponent(TILE_INFO.candidates[1])}`);
    expect(screen.getByTestId("scene-stub")).toHaveAttribute("data-selected", TILE_INFO.candidates[1]);
    expect(api.asset).not.toHaveBeenCalled();
    pick(null);                                                                   // a click on the ground
    expect(screen.getByTestId("building-none")).toBeInTheDocument();
    expect(window.location.search).toBe("?view=3d");
    expect(screen.getByTestId("scene-stub")).toHaveAttribute("data-selected", "");
  });

  it("selects a picked admitted building and reads its identity record", async () => {
    api.scene3d.mockResolvedValue(scene({ identity_scope: "test" }));
    api.asset.mockResolvedValue(asset(TILE_INFO.wsp_id));
    await open();
    expect(screen.getByTestId("twin3d-notices")).toHaveTextContent("identities are TEST identities");
    pick(building(0));
    await waitFor(() => expect(screen.getByTestId("building-asset")).toHaveAttribute("data-wsp", TILE_INFO.wsp_id));
    expect(api.asset).toHaveBeenCalledWith(TILE_INFO.wsp_id);
    expect(window.location.search).toBe(`?view=3d&ref=${encodeURIComponent(TILE_INFO.wsp_id)}`);
    await userEvent.click(screen.getByTestId("building-panel-close"));
    expect(screen.getByTestId("building-none")).toBeInTheDocument();
    expect(window.location.search).toBe("?view=3d");
  });

  it("waits for a deep-linked building until the scene has found it in a loaded tile", async () => {
    goto(`/?view=3d&ref=${encodeURIComponent(TILE_INFO.candidates[2])}`);
    await open();
    expect(screen.getByTestId("scene-stub")).toHaveAttribute("data-selected", TILE_INFO.candidates[2]);
    expect(screen.getByTestId("building-pending")).toHaveTextContent("Looking for the selected building");
    resolved(building(2));
    expect(screen.getByTestId("building-panel")).toHaveAttribute("data-ref", TILE_INFO.candidates[2]);
    expect(window.location.search).toBe(`?view=3d&ref=${encodeURIComponent(TILE_INFO.candidates[2])}`);
  });

  it("ignores a selection in the URL that is neither an identity nor a candidate reference", async () => {
    goto("/?view=3d&ref=17");
    await open();
    expect(screen.getByTestId("scene-stub")).toHaveAttribute("data-selected", "");
    expect(screen.getByTestId("building-none")).toBeInTheDocument();
  });

  it("flies to a county that has tiles and disables one that has none", async () => {
    await open();
    expect(screen.getByTestId("goto-nakuru")).toBeDisabled();
    expect(screen.getByTestId("goto-nakuru")).toHaveAttribute("title", "No tiles for this county on this instance");
    await userEvent.click(screen.getByTestId("goto-mombasa"));
    expect(screen.getByTestId("scene-stub")).toHaveAttribute("data-place", "mombasa:1");
    await userEvent.click(screen.getByTestId("goto-mombasa"));                    // again: a new request, not a no-op
    expect(screen.getByTestId("scene-stub")).toHaveAttribute("data-place", "mombasa:2");
  });

  it("says when there is no terrain and when the instance serves no 3D tiles", async () => {
    api.scene3d.mockResolvedValue(scene({}, { available: false, tiles: undefined }));
    const first = render(<Twin3DView />);
    await screen.findByTestId("scene-stub");
    expect(screen.getByTestId("twin3d-notices")).toHaveTextContent("No terrain is available: buildings stand on a flat drawing plane; their place above it says nothing about their elevation");
    first.unmount();
    api.scene3d.mockResolvedValue({ buildings: { available: false }, terrain: { available: false }, note: "" });
    render(<Twin3DView />);
    expect(await screen.findByTestId("twin3d-not-configured")).toHaveTextContent("No 3D building tiles are available here");
    expect(screen.getByTestId("twin3d-not-configured")).toHaveTextContent("The 2D views are not affected");
    expect(screen.queryByTestId("scene-stub")).toBeNull();
  });

  it("says how many buildings have no surface elevation, and what heights are measured from", async () => {
    await open();
    expect(screen.getByTestId("twin3d-notices").textContent).not.toContain("no surface elevation");
    expect(screen.getByTestId("twin3d-notices")).toHaveAttribute("title", expect.stringContaining("WITHOUT a geoid correction"));
    api.scene3d.mockResolvedValue(scene({ elevation: { no_data: -9999, buildings_without_surface_elevation: 1234, vertical_reference: "…" } }));
    const again = render(<Twin3DView />);
    await waitFor(() => expect(again.getAllByTestId("twin3d-notices").some((n) => n.textContent?.includes("1,234 buildings have no surface elevation (unknown)"))).toBe(true));
  });

  it("shows why the view could not be opened and retries; a refused account is not offered a retry", async () => {
    api.scene3d.mockRejectedValueOnce(new TwinApiError(503, "authorization_unavailable", "The session could not be verified", "req-3"));
    render(<Twin3DView />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("The 3D city model could not be opened");
    expect(alert).toHaveTextContent("reference req-3");
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    await screen.findByTestId("scene-stub");
    expect(api.scene3d).toHaveBeenCalledTimes(2);
  });

  it("does not offer a retry to an account that may not open it, and leads back to the 2D views", async () => {
    api.scene3d.mockRejectedValueOnce(new TwinApiError(403, "forbidden", "This account cannot read the 3D content"));
    render(<Twin3DView />);
    expect(await screen.findByRole("alert")).toHaveTextContent("This account cannot open the 3D city model");
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    await userEvent.click(screen.getByTestId("open-identity-view"));
    expect(window.location.search).toBe("?view=identity");
    goto("/?view=3d&ref=" + encodeURIComponent(TILE_INFO.wsp_id));
    await userEvent.click(screen.getByTestId("back-to-map"));
    expect(window.location.search).toBe("");
  });
});
