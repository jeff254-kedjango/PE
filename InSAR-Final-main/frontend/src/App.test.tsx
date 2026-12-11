import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

// Which view chunks a page load asks for (App.tsx, 14 §15). The views are replaced by stand-ins that record that their
// module was loaded; the access gate by one that grants at once (its own behaviour is tested with lib/access).
const loaded: string[] = [];
// Every test here evaluates the application's modules afresh (as a page load does): on a busy machine the first of
// them takes longer than the default five seconds. What is asserted is unchanged.
vi.setConfig({ testTimeout: 30000 });

/** A page load at `url`: the application's modules evaluated afresh, as a browser does (the stand-ins too). */
async function load(url: string) {
  window.history.replaceState({}, "", url);
  vi.resetModules();
  loaded.length = 0;
  vi.doMock("./components/AccessGate", () => ({ AccessGate: ({ children }: { children: React.ReactNode }) => <>{children}</> }));
  vi.doMock("./components/workspace/CityWorkspace", () => { loaded.push("workspace"); return { CityWorkspace: () => <div data-testid="city-workspace" /> }; });
  vi.doMock("./components/identity/IdentityWorkbench", () => { loaded.push("identity"); return { IdentityWorkbench: () => <div data-testid="identity-view" /> }; });
  return import("./App");
}

describe("the application shell loads only the view it is opened on", () => {
  beforeEach(() => window.history.replaceState({}, "", "/"));

  it("opened on the address of the 3D city model: the city workspace, and nothing else", async () => {
    const { App } = await load("/?view=3d&at=36.8219,-1.2864,15.78");
    render(<App />);
    expect(await screen.findByTestId("city-workspace")).toBeInTheDocument();
    expect(loaded).toEqual(["workspace"]);
  });

  it("opened with no view: the same city workspace — there is one geospatial screen, not two", async () => {
    const { App } = await load("/?utm=x");
    render(<App />);
    expect(await screen.findByTestId("city-workspace")).toBeInTheDocument();
    expect(loaded).toEqual(["workspace"]);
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
    expect(loaded).toEqual(["workspace"]);                   // no render has happened
  });

  it("shows the loading emblem, announced, while a view's chunk is on its way", async () => {
    const { App } = await load("/");
    render(<App />);
    expect(screen.getByTestId("view-loading")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Loading");
    await screen.findByTestId("city-workspace");
    expect(screen.queryByTestId("view-loading")).toBeNull();
  });

  it("moving between `/` and `?view=3d` keeps the one workspace mounted (its camera, layers and selection with it)", async () => {
    const { App } = await load("/?view=3d");
    const { navigate } = await import("./lib/view");
    render(<App />);
    const first = await screen.findByTestId("city-workspace");
    navigate({ view: "map" });
    expect(window.location.search).toBe("");
    expect(await screen.findByTestId("city-workspace")).toBe(first);
    expect(loaded).toEqual(["workspace"]);
  });

  it("switching to the identity review and back loads the review's chunk on demand", async () => {
    const { App } = await load("/");
    const { navigate } = await import("./lib/view");
    render(<App />);
    await screen.findByTestId("city-workspace");
    navigate({ view: "identity" });
    expect(await screen.findByTestId("identity-view")).toBeInTheDocument();
    navigate({ view: "3d" });
    expect(await screen.findByTestId("city-workspace")).toBeInTheDocument();
    expect(loaded).toEqual(["workspace", "identity"]);
  });
});
