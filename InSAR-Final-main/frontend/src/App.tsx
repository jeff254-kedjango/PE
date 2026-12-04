import { lazy, Suspense } from "react";
import { AccessGate } from "./components/AccessGate";
import { RiskMap } from "./components/RiskMap";
import { useView } from "./lib/view";

// The identity-review workbench of the twin client (?view=identity). Loaded on demand: the risk map's bundle does
// not grow, and a visitor who never opens the workbench never downloads it.
const IdentityWorkbench = lazy(() =>
  import("./components/identity/IdentityWorkbench").then((m) => ({ default: m.IdentityWorkbench })),
);

// The 3D city model (?view=3d, M6): LoD1 buildings over the terrain. Also loaded on demand.
const twin3dChunk = () => import("./components/twin3d/Twin3DView");
// Opened directly on the 3D view (a link, a reload): its chunk is requested now, alongside the session check of the
// access gate, instead of after it. Only code is fetched early — no data leaves before the gate has granted access.
if (typeof window !== "undefined" && new URLSearchParams(window.location.search).get("view") === "3d") void twin3dChunk();
const Twin3DView = lazy(() => twin3dChunk().then((m) => ({ default: m.Twin3DView })));

export function App() {
  // InSAR is free but login-required: the gate verifies the Weespas-minted token before
  // the map mounts, and bounces anonymous visitors to the Weespas login (see lib/access.ts).
  // Both views sit behind the same gate and share its session; what the session may do in the
  // identity view is decided by the twin API (lib/twinApi.ts), not here.
  const { view } = useView();
  return (
    <AccessGate>
      {view === "identity" ? (
        <Suspense fallback={<div className="h-screen w-screen bg-ink-950" />}>
          <IdentityWorkbench />
        </Suspense>
      ) : view === "3d" ? (
        <Suspense fallback={<div className="h-screen w-screen bg-ink-950" />}>
          <Twin3DView />
        </Suspense>
      ) : (
        <RiskMap />
      )}
    </AccessGate>
  );
}
