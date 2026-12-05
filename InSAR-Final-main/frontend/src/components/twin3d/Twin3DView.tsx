/**
 * The 3D city model of the twin client (?view=3d, M6): LoD1 buildings streamed as OGC 3D Tiles over the terrain.
 *
 * This component is the view's logic and layout — what is available, what is selected, what the user is told. The
 * WebGL scene itself is Twin3DMap (loaded on demand, replaced by a stub in unit tests). Selection is by the tile's
 * building reference and lives in the URL (`ref`), like the identity view's `wsp`.
 */
import { lazy, Suspense, useCallback, useEffect, useMemo, useState } from "react";
import { TwinApiError, twinApi, type Scene3D } from "../../lib/twinApi";
import { navigate, useView } from "../../lib/view";
import type { PickedBuilding } from "../../lib/twin3d/identity";
import type { StreamStats, TileSource } from "../../lib/twin3d/tileStream";
import { Chip, ErrorNote, Spinner } from "../identity/ui";
import { BuildingPanel } from "./BuildingPanel";
import { createSceneStream, warmStreamWorker } from "../../lib/twin3d/sceneStream";
import { clearPrefetched, prefetchTerrain } from "../../lib/twin3d/terrainPrefetch";
import { PLACES, initialView, type Place } from "./places";

// The worker the tile stream runs in is started as soon as this module runs (code only): it is running when the scene
// description arrives. It is asked for before the map's chunks, which are ~30 times its size (14 §15).
warmStreamWorker();
// The WebGL scene's chunk — and with it the map libraries, chunks of their own (vite.config.ts) — is requested now as
// well, while the scene description is being asked for, not when the scene is first rendered (05 P-07).
const mapChunk = import("./Twin3DMap");
/** The longest the map waits for a stream ON THIS THREAD to have asked for the first view's tiles (see `primed`
 *  below). A stream in a worker does not make the map wait at all. */
const PRIME_WAIT_MS = 2500;
const Twin3DMap = lazy(() => mapChunk.then((m) => ({ default: m.Twin3DMap })));

export function Twin3DView() {
  const { ref: selectedRef } = useView();
  const [scene, setScene] = useState<Scene3D | null>(null);
  const [fatal, setFatal] = useState<TwinApiError | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [picked, setPicked] = useState<PickedBuilding | null>(null);
  const [stats, setStats] = useState<StreamStats | null>(null);
  const [place, setPlace] = useState<{ place: Place; n: number } | null>(null);
  const [retry, setRetry] = useState(0);

  useEffect(() => {
    let alive = true;
    setFatal(null);
    twinApi.scene3d().then((s) => { if (alive) setScene(s); }).catch((err) => {
      if (alive) setFatal(err instanceof TwinApiError ? err : new TwinApiError(0, "error", "The 3D content service could not be reached"));
    });
    return () => { alive = false; };
  }, [attempt]);

  // The tile stream starts with the scene, before the map exists: the first view's tilesets and tiles are on their
  // way while the map chunk loads and the map sets up its WebGL contexts (lib/twin3d/sceneStream.ts).
  const stream = useMemo(() => {
    if (!scene?.buildings.available || !scene.buildings.tileset) return null;
    const wide = window.innerWidth >= 1024;                  // the layout below: the panel is beside the scene
    const view = initialView(scene);
    prefetchTerrain(scene.terrain, view.center, view.zoom);  // the terrain tiles the first view is certain to need
    return createSceneStream(scene, { ...view, width: Math.max(320, window.innerWidth - (wide ? 384 : 0)),
                                      height: Math.max(240, Math.round((window.innerHeight - 49) * (wide ? 1 : 0.55))) });
  }, [scene]);
  useEffect(() => () => { if (stream) { stream.dispose(); clearPrefetched(); } }, [stream]);   // only what this stream's view asked for
  // The map is set up once the stream says it may be (TileSource.primed): at once when the stream runs in a worker,
  // and for a stream on this thread once it has asked for the first view's tiles — or after PRIME_WAIT_MS at the
  // latest, so that a slow or failing tileset never keeps the map (terrain, navigation) from appearing.
  const [primed, setPrimed] = useState<TileSource | null>(null);
  useEffect(() => {
    if (!stream) return;
    let alive = true;
    const go = () => { if (alive) setPrimed(stream); };
    const timer = window.setTimeout(go, PRIME_WAIT_MS);
    void stream.primed.then(go);
    return () => { alive = false; window.clearTimeout(timer); };
  }, [stream]);

  // the map reports the building it picked, or the one it found for a deep-linked `ref` once its tile has loaded
  const onPick = useCallback((b: PickedBuilding | null) => {
    setPicked(b);
    navigate({ ref: b ? b.properties.buildingRef : null }, true);
  }, []);
  const onResolved = useCallback((b: PickedBuilding | null) => setPicked(b), []);
  useEffect(() => { if (!selectedRef) setPicked(null); }, [selectedRef]);

  if (fatal) {
    return (
      <Shell>
        <div className="mx-auto mt-16 max-w-md px-4" data-testid="twin3d-unavailable">
          <ErrorNote title={fatal.forbidden ? "This account cannot open the 3D city model" : "The 3D city model could not be opened"}
            message={fatal.message} requestId={fatal.requestId} onRetry={fatal.forbidden ? undefined : () => setAttempt((n) => n + 1)} />
        </div>
      </Shell>
    );
  }
  if (!scene) {
    return <Shell><div className="grid h-full place-items-center" data-testid="twin3d-loading"><Spinner label="Opening the 3D city model…" /></div></Shell>;
  }
  if (!stream || !scene.buildings.available || !scene.buildings.tileset) {
    return (
      <Shell>
        <div className="mx-auto mt-16 max-w-md px-4 text-sm" role="note" data-testid="twin3d-not-configured">
          <div className="font-semibold text-slate-100">No 3D building tiles are available here</div>
          <p className="mt-2 leading-relaxed text-slate-400">This instance does not serve the 3D building tiles. The 2D views are not affected.</p>
        </div>
      </Shell>
    );
  }

  const b = scene.buildings;
  const working = !!stats && (stats.loading > 0 || stats.queued > 0);
  return (
    <Shell>
      <div className="grid h-full min-h-0 grid-cols-1 lg:grid-cols-[minmax(0,1fr),24rem]">
        <main className="relative min-h-[18rem]">
          <Suspense fallback={<div className="grid h-full place-items-center"><Spinner label="Loading the 3D scene…" /></div>}>
            {primed === stream
              ? <Twin3DMap scene={scene} stream={stream} selectedRef={selectedRef} place={place} retry={retry} onPick={onPick} onResolved={onResolved} onStats={setStats} />
              : <div className="grid h-full place-items-center" data-testid="twin3d-priming"><Spinner label="Loading the 3D scene…" /></div>}
          </Suspense>

          {/* above the map's own canvases and controls (MapLibre gives its control container z-index 2) */}
          <div className="pointer-events-none absolute left-3 top-3 z-10 flex max-w-[22rem] flex-col gap-2">
            <div className="pointer-events-auto flex flex-wrap gap-1" role="group" aria-label="Go to a county">
              {PLACES.map((pl) => (
                <button key={pl.key} type="button" data-testid={`goto-${pl.key}`} disabled={!b.counties?.[pl.key]}
                  title={b.counties?.[pl.key] ? `${b.counties[pl.key].buildings.toLocaleString()} buildings` : "No tiles for this county on this instance"}
                  onClick={() => setPlace((cur) => ({ place: pl, n: (cur?.n ?? 0) + 1 }))}
                  className="rounded border border-wire-600 bg-ink-950/90 px-2 py-1 text-xs text-slate-200 hover:border-[#22d3ee] disabled:cursor-not-allowed disabled:opacity-40">
                  {pl.label}
                </button>
              ))}
            </div>
            <div className="rounded bg-ink-950/85 p-2 text-[10px] leading-relaxed text-slate-300" data-testid="twin3d-legend">
              <div><span className="mr-1 inline-block h-2 w-3 align-middle" style={{ background: "rgb(120,134,150)" }} />Height unknown — drawn at a nominal {b.height?.nominal_height_m ?? 3} m</div>
              <div><span className="mr-1 inline-block h-2 w-3 align-middle" style={{ background: "rgb(214,170,96)" }} />Height stated by a source (unverified)</div>
              <div><span className="mr-1 inline-block h-2 w-3 align-middle" style={{ background: "rgb(34,211,238)" }} />Selected</div>
            </div>
          </div>

          <div className="pointer-events-none absolute bottom-3 left-3 right-3 z-10 flex flex-col gap-1">
            {stats?.error && (
              <div className="pointer-events-auto max-w-md" data-testid="twin3d-tile-error">
                <ErrorNote title={stats.ready ? `${stats.failed} building tile${stats.failed === 1 ? "" : "s"} could not be loaded` : "The building tiles could not be loaded"}
                  message={stats.error} onRetry={() => setRetry((n) => n + 1)} />
              </div>
            )}
            <div className="w-fit rounded bg-ink-950/90 px-2 py-1 text-xs text-slate-300" role="status" aria-live="polite" data-testid="twin3d-status"
              data-state={!stats || !stats.ready ? "starting" : working ? "loading" : "idle"}>
              {!stats || !stats.ready ? "Reading the tileset…"
                : working ? `Loading buildings… ${stats.drawn} of ${stats.wanted} tiles`
                : stats.wanted === 0 ? "No buildings in this view — zoom in or move to a county"
                : `${stats.buildings.toLocaleString()} buildings in view`}
            </div>
            <div className="w-fit max-w-full rounded bg-ink-950/85 px-2 py-1 text-[10px] leading-relaxed text-slate-400" data-testid="twin3d-notices" title={b.elevation?.vertical_reference}>
              {scene.terrain.available
                ? "Terrain: Copernicus GLO-30 surface model (includes buildings and vegetation; not bare earth)."
                : "No terrain is available: buildings stand on a flat drawing plane; their place above it says nothing about their elevation."}
              {(b.elevation?.buildings_without_surface_elevation ?? 0) > 0
                ? ` ${b.elevation?.buildings_without_surface_elevation.toLocaleString()} buildings have no surface elevation (unknown): they are drawn at a nearby level.` : ""}
              {" "}Buildings: LoD1 prisms from the building inventory
              {b.identity_scope === "none" ? "; none has a permanent identity yet (candidates)." : b.identity_scope === "test" ? "; identities are TEST identities." : "."}
              {b.distribution?.startsWith("internal_engineering_only") ? " Internal engineering use only — not for publication." : ""}
            </div>
          </div>
        </main>

        <aside className="min-h-0 border-l border-wire-800 bg-ink-900 max-lg:max-h-[45vh]" aria-label="Selected building">
          {picked ? (
            <BuildingPanel building={picked} identityScope={b.identity_scope} onClose={() => onPick(null)} />
          ) : selectedRef ? (
            <div className="p-4" data-testid="building-pending"><Spinner label="Looking for the selected building in the tiles in view…" /></div>
          ) : (
            <div className="p-4 text-sm text-slate-400" data-testid="building-none">
              <div className="font-semibold text-slate-100">No building selected</div>
              <p className="mt-2 leading-relaxed">Select a building in the scene to see its identity, its sources and what is known about its height.</p>
              <div className="mt-3 flex flex-wrap gap-1">
                <Chip>{(b.buildings ?? 0).toLocaleString()} buildings</Chip>
                {Object.entries(b.counties ?? {}).map(([k, c]) => <Chip key={k}>{k}: {c.buildings.toLocaleString()}</Chip>)}
              </div>
            </div>
          )}
        </aside>
      </div>
    </Shell>
  );
}

function Shell({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex h-screen w-screen flex-col bg-ink-950 font-mono text-slate-200" data-testid="twin3d-view">
      <header className="flex items-center gap-3 border-b border-wire-800 px-4 py-2">
        <button type="button" onClick={() => navigate({ view: "map" })} className="text-xs text-slate-400 hover:text-white" data-testid="back-to-map">
          ← Risk map
        </button>
        <div>
          <div className="text-[10px] uppercase tracking-[0.3em] text-slate-500">digital twin / 3D baseline</div>
          <h1 className="text-sm font-semibold tracking-tight text-slate-100">3D city model</h1>
        </div>
        <button type="button" onClick={() => navigate({ view: "identity" })} className="ml-auto text-xs text-slate-400 hover:text-white" data-testid="open-identity-view">
          Building identities (2D) →
        </button>
      </header>
      <div className="min-h-0 flex-1">{children}</div>
    </div>
  );
}
