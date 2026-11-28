import { lazy, Suspense } from "react";
import { AccessGate } from "./components/AccessGate";
import { RiskMap } from "./components/RiskMap";
import { useView } from "./lib/view";

// The identity-review workbench of the twin client (?view=identity). Loaded on demand: the risk map's bundle does
// not grow, and a visitor who never opens the workbench never downloads it.
const IdentityWorkbench = lazy(() =>
  import("./components/identity/IdentityWorkbench").then((m) => ({ default: m.IdentityWorkbench })),
);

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
      ) : (
        <RiskMap />
      )}
    </AccessGate>
  );
}
