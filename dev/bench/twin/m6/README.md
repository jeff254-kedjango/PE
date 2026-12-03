# M6 performance campaign, renderer comparison and standards check (`dev/bench/twin/m6`)

Tools kept out of every application's dependencies (their own `package.json` / `package-lock.json`):

- **`bench.cjs` + `run-profile.sh`** — 05 P-07, P-08, P-09 (owner-approved initial M6 acceptance targets) and P-10
  (exploratory) on the twin client's 3D view, and the same procedures on CesiumJS for the renderer comparison.
- **CesiumJS 1.148.1** — the comparison renderer of ADR-0007 (`cesium.html`, `cesium-bench.js`); never an app dependency.
- **CesiumGS `3d-tiles-validator` 0.6.1** (with the Khronos glTF-Validator it bundles) — an independent check of
  the tile output against OGC 3D Tiles 1.1 and glTF 2.0. `sharp` (a native image library the validator loads at
  start-up) is overridden by a local stand-in (`sharp-stub/`): the M6 tiles contain no image, the real package has
  an install script and known advisories, and a lock file with advisories would fail the dependency gate.

```bash
cd dev/bench/twin/m6 && npm ci

# standards check of a tile output
npx --no-install 3d-tiles-validator --tilesetFile <OUTPUT>/tileset.json --reportFile <report.json>

# the campaign on one client profile: P-07 (100 observations), P-08 + P-09 (20 runs), P-10 (200 clicks) on the
# twin client, then CesiumJS on the same path
./run-profile.sh LC <TILES_OUTPUT> <TERRAIN_OUTPUT> <RESULTS_DIR>
./run-profile.sh LC <TILES_OUTPUT> <TERRAIN_OUTPUT> <RESULTS_DIR> p08-deck        # one step
```

## What `run-profile.sh` sets up

| Element of the profile (05 §1.1) | How it is provided | What it is not |
|---|---|---|
| Network (LC: 10 / 2 Mbps, 100 ms RTT, 1% loss; SC: 50 / 10 Mbps, 40 ms, 0%) | `tc netem` on loopback inside a private network namespace (`unshare -rn`, no root), per direction, on the browser's connections to the web client and to the Cesium page only | not applied between the API and its database or the session authority (they are one deployment) |
| Browser, GPU | headed Chromium of the locked Playwright on the machine's display, so that WebGL runs on the **real GPU**. Headless Chromium here only gets software rendering (SwiftShader), which measures the rasteriser, not the client (`PE_BENCH_GL=swiftshader` exists for CI-like smoke runs only) | on WSL the GPU is reached through WSLg (OpenGL translated to D3D12): slower than a native browser on the same GPU, by an unmeasured amount |
| Viewport | 1366 × 768 (LC) / 1920 × 1080 (SC), device pixel ratio 1 | — |
| CPU, memory | whatever the machine has; recorded in every result | the script cannot make a machine into the profile, and Chromium CPU throttling is not used (05 §1.1) |
| Web client | a **production build** served by `vite preview` (`twin/e2e/stack.py --web-build`), built with `VITE_TWIN_E2E_HOOKS=1` so the 3D view's test hook exists — the bundle as shipped, plus that hook | not the dev server |
| Server | the throwaway twin stack on the same machine (real twin API, PostgreSQL, session authority stub) | not SRV-REF (05 §1.2): server and client share the CPU |
| Cache | a fresh browser context per observation / run; the API sends `no-store` | — |

## What is measured

| ID | Procedure in `bench.cjs` | Output |
|---|---|---|
| P-07 | open `?view=3d&at=<location>` in a fresh context; time from navigation start to the `twin:3d-usable` mark (the view's terrain and building tiles are drawn and a pick answers). Locations cycle over the nine of `locations.json` (three per county: dense core, peri-urban, rural) | per observation: ms, tiles, buildings in view, bytes transferred; nearest-rank P50 / P75 / P95 / P99, bootstrap CI |
| P-08 | the scripted 60 s camera path (`pathAt`: orbit, two fly-tos, zoom) at the Nairobi core, one camera update per animation frame; frame times from `requestAnimationFrame`; first 5 s excluded | per run and pooled: median, P95, P99 frame time; raw frame times |
| P-09 | in the same runs: resident memory of the tab's renderer process, sampled every second through the path and 5 selections (and the GPU process beside it); `performance.measureUserAgentSpecificMemory()` at the end | max per run; P95 of the run maxima |
| P-10 (exploratory) | 200 clicks on random visible buildings: pointer down → the panel shows that building and two frames have passed | nearest-rank percentiles |

CesiumJS draws the same tileset URL and terrain tiles through the same API and session, with the same error budget
(16 px), field of view, start camera and camera path, and sets the same `twin:3d-usable` mark. It is the comparison
renderer: its sample sizes are its own and are recorded with the result.

`bench.cjs` measures; it does not judge. A result is acceptance evidence only for the environment it records.
Results are committed under `dev/bench/results/twin/m6/`.
