import { lazy, Suspense } from "react";
import { AccessGate } from "./components/AccessGate";
import { useView, viewOf } from "./lib/view";

// Every view is its own chunk, and so are the map libraries (MapLibre, deck.gl, luma.gl — vite.config.ts,
// lib/chunks.ts): the application's entry is the shell (the access gate, the view switch; React beside it) and nothing
// else. Before 2026-12-05 the risk map was imported here directly, which put the map libraries (≈ 85 % of 2.0 MB) into
// the entry: the 3D view could not ask for its scene, nor start its tile-stream worker, until all of it had downloaded
// and run (14 §15).

// The subsidence risk map (the default view).
const riskMapChunk = () => import("./components/RiskMap");
// The identity-review workbench of the twin client (?view=identity). A visitor who never opens it never downloads it.
const identityChunk = () => import("./components/identity/IdentityWorkbench");
// The 3D city model (?view=3d, M6): LoD1 buildings over the terrain.
const twin3dChunk = () => import("./components/twin3d/Twin3DView");

/** The chunk of the view a page is opened on (a link, a reload) is requested at once — while the access gate checks
 *  the session, instead of after it. Only code is fetched early: no data leaves before the gate has granted access.
 *  (A module is fetched and evaluated once, however often it is asked for.) */
export function startViewChunk(search: string): Promise<unknown> {
  const view = viewOf(search);
  return view === "3d" ? twin3dChunk() : view === "identity" ? identityChunk() : riskMapChunk();
}
// a failure is reported where the view is rendered: lazy() below asks again and React shows it
if (typeof window !== "undefined") void startViewChunk(window.location.search).catch(() => undefined);

const RiskMap = lazy(() => riskMapChunk().then((m) => ({ default: m.RiskMap })));
const IdentityWorkbench = lazy(() => identityChunk().then((m) => ({ default: m.IdentityWorkbench })));
const Twin3DView = lazy(() => twin3dChunk().then((m) => ({ default: m.Twin3DView })));

/** What shows while a view's chunk is still on its way: the page's own background, as before. */
const blank = <div className="h-screen w-screen bg-ink-950" />;

export function App() {
  // InSAR is free but login-required: the gate verifies the Weespas-minted token before
  // the map mounts, and bounces anonymous visitors to the Weespas login (see lib/access.ts).
  // Both views sit behind the same gate and share its session; what the session may do in the
  // identity view is decided by the twin API (lib/twinApi.ts), not here.
  const { view } = useView();
  return (
    <AccessGate>
      <Suspense fallback={blank}>
        {view === "identity" ? <IdentityWorkbench /> : view === "3d" ? <Twin3DView /> : <RiskMap />}
      </Suspense>
    </AccessGate>
  );
}
