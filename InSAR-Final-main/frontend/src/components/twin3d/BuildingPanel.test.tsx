import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

const api = { asset: vi.fn() };
vi.mock("../../lib/twinApi", async (orig) => {
  const actual = await orig<typeof import("../../lib/twinApi")>();
  return { ...actual, twinApi: new Proxy({}, { get: (_t, k: string) => (...a: unknown[]) => (api as Record<string, (...x: unknown[]) => unknown>)[k](...a) }) };
});

import { TwinApiError } from "../../lib/twinApi";
import { parseTile } from "../../lib/twin3d/glb";
import { readBuilding, type PickedBuilding } from "../../lib/twin3d/identity";
import { asset } from "../../test-utils/identityFixtures";
import { TILE_INFO, tileBytes } from "../../test-utils/twin3dFixtures";
import { BuildingPanel } from "./BuildingPanel";

const columns = parseTile(tileBytes()).columns;
const building = (k: number) => readBuilding("tile", columns, k) as PickedBuilding;

describe("3D building panel", () => {
  beforeEach(() => { api.asset.mockReset(); window.history.replaceState({}, "", "/?view=3d"); });

  it("reads an admitted building's record through the lookup by permanent identity", async () => {
    api.asset.mockResolvedValue(asset(TILE_INFO.wsp_id));
    render(<BuildingPanel building={building(0)} identityScope="registry" onClose={() => {}} />);
    const panel = screen.getByTestId("building-panel");
    expect(panel).toHaveAttribute("data-kind", "wsp");
    expect(panel).toHaveAttribute("data-ref", TILE_INFO.wsp_id);
    expect(screen.getByTestId("building-wsp-id")).toHaveTextContent(TILE_INFO.wsp_id);
    expect(screen.getByText("Permanent identity")).toBeInTheDocument();
    expect(screen.queryByText("Test identity")).toBeNull();
    await waitFor(() => expect(screen.getByTestId("building-asset")).toHaveAttribute("data-wsp", TILE_INFO.wsp_id));
    expect(api.asset).toHaveBeenCalledTimes(1);
    expect(api.asset).toHaveBeenCalledWith(TILE_INFO.wsp_id);
    expect(screen.getByTestId("building-asset-status")).toHaveTextContent("active");
    // what the tile states is shown with its uncertainty
    expect(screen.getByTestId("building-height")).toHaveAttribute("data-unknown", "true");
    expect(screen.getByTestId("building-height")).toHaveTextContent("Height unknown");
    expect(screen.getByTestId("building-levels")).toHaveTextContent("not stated");
    expect(screen.getByTestId("building-evidence")).toHaveTextContent("Matched across sources");
    expect(screen.getByTestId("building-sources")).toHaveTextContent("3 of 3 footprint sources");
    expect(screen.getByTestId("building-elevation")).toHaveAttribute("data-unknown", "false");
    expect(screen.getByTestId("building-elevation")).toHaveTextContent("1600 m (surface model, not bare earth)");
    expect(screen.queryByTestId("building-elevation-note")).toBeNull();
    await userEvent.click(screen.getByTestId("open-identity-record"));
    expect(window.location.search).toBe(`?view=identity&wsp=${encodeURIComponent(TILE_INFO.wsp_id)}`);
  });

  it("marks identities of a test registry as test identities", async () => {
    api.asset.mockResolvedValue(asset(TILE_INFO.wsp_id));
    render(<BuildingPanel building={building(0)} identityScope="test" onClose={() => {}} />);
    expect(screen.getByText("Test identity")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId("building-asset")).toBeInTheDocument());
  });

  it("shows a candidate as a candidate and looks nothing up for it", () => {
    render(<BuildingPanel building={building(1)} identityScope="none" onClose={() => {}} />);
    const panel = screen.getByTestId("building-panel");
    expect(panel).toHaveAttribute("data-kind", "candidate");
    expect(panel).toHaveAttribute("data-ref", TILE_INFO.candidates[1]);
    expect(screen.getByText("Candidate — no permanent identity")).toBeInTheDocument();
    expect(screen.getByTestId("building-candidate-note")).toHaveTextContent("No permanent Weespas identity has been issued");
    expect(screen.getByTestId("building-candidate-id")).toHaveAttribute("title", TILE_INFO.candidates[1]);
    expect(screen.queryByTestId("building-wsp-id")).toBeNull();
    expect(screen.queryByTestId("open-identity-record")).toBeNull();
    expect(screen.queryByText("Permanent identity")).toBeNull();
    expect(panel.textContent).not.toMatch(/wsp:/);
    expect(api.asset).not.toHaveBeenCalled();
    // a height a source states: the number, labelled unverified; floors because a source asserts them
    expect(screen.getByTestId("building-height")).toHaveAttribute("data-unknown", "false");
    expect(screen.getByTestId("building-height")).toHaveTextContent("12 m");
    expect(screen.getByTestId("building-height")).toHaveTextContent("unverified");
    expect(screen.getByTestId("building-levels")).toHaveTextContent("4 (stated by OpenStreetMap, unverified)");
    expect(screen.getByTestId("building-evidence")).toHaveTextContent("Single-source record");
    expect(screen.getByTestId("building-sources")).toHaveTextContent("1 of 3 footprint sources");
  });

  it("says so when the identity record cannot be read, and retries; an unknown identity is not retried", async () => {
    api.asset.mockRejectedValueOnce(new TwinApiError(503, "database_unavailable", "The identity service is temporarily unavailable", "req-9"));
    api.asset.mockResolvedValueOnce(asset(TILE_INFO.wsp_id));
    const { unmount } = render(<BuildingPanel building={building(0)} identityScope="registry" onClose={() => {}} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("The identity record could not be loaded");
    expect(screen.getByRole("alert")).toHaveTextContent("reference req-9");
    expect(screen.getByTestId("building-height")).toBeInTheDocument();           // the tile's own facts stay visible
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(screen.getByTestId("building-asset")).toBeInTheDocument());
    unmount();
    api.asset.mockRejectedValueOnce(new TwinApiError(404, "not_found", "No such asset"));
    render(<BuildingPanel building={building(0)} identityScope="registry" onClose={() => {}} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("This identity is not in the registry");
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  });

  // M6-E03 at the panel: a real 0 m is shown as 0 m; no surface value is shown as unknown, never as a number
  it("shows a genuine 0 m elevation as 0 m and an unknown elevation as unknown", () => {
    const zero = render(<BuildingPanel building={building(1)} identityScope="none" onClose={() => {}} />);
    expect(screen.getByTestId("building-elevation")).toHaveAttribute("data-unknown", "false");
    expect(screen.getByTestId("building-elevation")).toHaveTextContent("0 m (surface model, not bare earth)");
    zero.unmount();
    render(<BuildingPanel building={building(2)} identityScope="none" onClose={() => {}} />);
    const el = screen.getByTestId("building-elevation");
    expect(el).toHaveAttribute("data-unknown", "true");
    expect(el).toHaveTextContent("Unknown — the surface model has no value here");
    expect(el.textContent).not.toMatch(/\d/);                                     // no number: not 0, not the drawing level
    expect(screen.getByTestId("building-elevation-note")).toHaveTextContent("that is not its elevation");
    expect(screen.getByTestId("building-panel").textContent).not.toContain("1600");
    expect(screen.getByTestId("building-panel").textContent).not.toContain("9999");
  });

  it("closes on request", async () => {
    const onClose = vi.fn();
    render(<BuildingPanel building={building(2)} identityScope="none" onClose={onClose} />);
    await userEvent.click(screen.getByTestId("building-panel-close"));
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});
