import { lazy, Suspense } from "react";
import { AccessGate } from "./components/AccessGate";
import RadarLoader from "./components/ui/RadarLoader";
import { useView, viewOf } from "./lib/view";

// Every view is its own chunk, and so are the map libraries (MapLibre, deck.gl, luma.gl — vite.config.ts,
// lib/chunks.ts): the application's entry is the shell (the access gate, the view switch; React beside it) and nothing
// else, so a view asks for its data, and starts its tile-stream worker, without waiting for the map code (14 §15).

// The city workspace: the one geospatial screen — the 3D city (twin) with the InSAR study areas and every other layer
// on it. It is what opens by default, and what `?view=3d` (the address the 3D city model had) opens.
const workspaceChunk = () => import("./components/workspace/CityWorkspace");
// The identity-review workbench of the twin client (?view=identity): a staff tool. A visitor who never opens it never
// downloads it.
const identityChunk = () => import("./components/identity/IdentityWorkbench");

/** The chunk of the view a page is opened on (a link, a reload) is requested at once — while the access gate checks
 *  the session, instead of after it. Only code is fetched early: no data leaves before the gate has granted access.
 *  (A module is fetched and evaluated once, however often it is asked for.) */
export function startViewChunk(search: string): Promise<unknown> {
  return viewOf(search) === "identity" ? identityChunk() : workspaceChunk();
}
// a failure is reported where the view is rendered: lazy() below asks again and React shows it
if (typeof window !== "undefined") void startViewChunk(window.location.search).catch(() => undefined);

const CityWorkspace = lazy(() => workspaceChunk().then((m) => ({ default: m.CityWorkspace })));
const IdentityWorkbench = lazy(() => identityChunk().then((m) => ({ default: m.IdentityWorkbench })));

/** What shows while a view's chunk is still on its way: the page's own background, with the loading emblem. */
const blank = (
  <div className="grid h-screen w-screen place-items-center bg-ink-950" data-testid="view-loading">
    <RadarLoader size="lg" label="Loading" />
  </div>
);

export function App() {
  // InSAR is free but login-required: the gate verifies the Weespas-minted token before
  // the map mounts, and bounces anonymous visitors to the Weespas login (see lib/access.ts).
  // Both views sit behind the same gate and share its session; what the session may do in the
  // identity view is decided by the twin API (lib/twinApi.ts), not here. The workspace is keyed by nothing: switching
  // between `/` and `?view=3d` keeps the same mounted workspace, its camera, layers and selection.
  const { view } = useView();
  return (
    <AccessGate>
      <Suspense fallback={blank}>
        {view === "identity" ? <IdentityWorkbench /> : <CityWorkspace />}
      </Suspense>
    </AccessGate>
  );
}
