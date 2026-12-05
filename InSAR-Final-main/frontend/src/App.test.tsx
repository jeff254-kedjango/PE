import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

// Which view chunks a page load asks for (App.tsx, 14 §15). The views are replaced by stand-ins that record that their
// module was loaded; the access gate by one that grants at once (its own behaviour is tested with lib/access).
const loaded: string[] = [];

/** A page load at `url`: the application's modules evaluated afresh, as a browser does (the stand-ins too). */
async function load(url: string) {
  window.history.replaceState({}, "", url);
  vi.resetModules();
  loaded.length = 0;
  vi.doMock("./components/AccessGate", () => ({ AccessGate: ({ children }: { children: React.ReactNode }) => <>{children}</> }));
  vi.doMock("./components/RiskMap", () => { loaded.push("map"); return { RiskMap: () => <div data-testid="risk-map" /> }; });
  vi.doMock("./components/identity/IdentityWorkbench", () => { loaded.push("identity"); return { IdentityWorkbench: () => <div data-testid="identity-view" /> }; });
  vi.doMock("./components/twin3d/Twin3DView", () => { loaded.push("3d"); return { Twin3DView: () => <div data-testid="twin3d-view" /> }; });
  return import("./App");
}

describe("the application shell loads only the view it is opened on", () => {
  beforeEach(() => window.history.replaceState({}, "", "/"));

  it("opened on the 3D view: asks for the 3D view's chunk at once and never for the risk map's (the map libraries)", async () => {
    const { App } = await load("/?view=3d&at=36.8219,-1.2864,15.78");
    render(<App />);
    expect(await screen.findByTestId("twin3d-view")).toBeInTheDocument();
    expect(loaded).toEqual(["3d"]);
  });

  it("opened on the risk map (no view): the risk map renders as before, and nothing else is loaded", async () => {
    const { App } = await load("/?utm=x");
    render(<App />);
    expect(await screen.findByTestId("risk-map")).toBeInTheDocument();
    expect(loaded).toEqual(["map"]);
  });

  it("opened on the identity workbench: only its chunk", async () => {
    const { App } = await load("/?view=identity");
    render(<App />);
    expect(await screen.findByTestId("identity-view")).toBeInTheDocument();
    expect(loaded).toEqual(["identity"]);
  });

  it("the chunk of a view is requested before the view is rendered (at module evaluation, while the gate checks)", async () => {
    await load("/?view=3d");
    await vi.dynamicImportSettled();
    expect(loaded).toEqual(["3d"]);                          // no render has happened
  });

  it("switching view in place loads the next view's chunk on demand", async () => {
    const { App } = await load("/?view=3d");
    const { navigate } = await import("./lib/view");
    render(<App />);
    await screen.findByTestId("twin3d-view");
    navigate({ view: "map" });
    expect(await screen.findByTestId("risk-map")).toBeInTheDocument();
    expect(loaded).toEqual(["3d", "map"]);
  });
});
