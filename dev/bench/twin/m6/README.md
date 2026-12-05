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

# diagnostics (they explain a result; they are not acceptance measurements)
./run-profile.sh LC <TILES> <TERRAIN> <RESULTS> timeline-deck fpsprobe-deck clicks-deck cpuprofile-deck layercost-deck gputrace-deck

# constrained-client diagnostic (2026-12-05): CPU throttling and a phone-sized viewport — never acceptance
PE_BENCH_LOCATIONS=nairobi-core,mombasa-rural,nakuru-periurban PE_BENCH_N_CONSTRAINED=2 \
  ./run-profile.sh LC <TILES> <TERRAIN> <RESULTS> constrained-deck
```

**No browser window appears.** The measurements need the GPU, and only a headed Chromium reaches it here — so the
browser runs on a **virtual display** (`xvfb-run`, one per step): it is a headed browser as far as WebGL is concerned
(`ANGLE … D3D12 … Intel UHD 620`, not SwiftShader), and nothing is ever drawn on the desktop. The display, the
browser and its temporary profile end with the step; `run-profile.sh` ends the stack on exit. `PE_BENCH_DISPLAY=desktop`
uses the real display instead (a window appears — for looking at a run, never needed for measuring). If a step has to
be stopped by hand, stop `node …/bench.cjs` of that run and then its `Xvfb` — never browsers by name.

## What `run-profile.sh` sets up

| Element of the profile (05 §1.1) | How it is provided | What it is not |
|---|---|---|
| Network (LC: 10 / 2 Mbps, 100 ms RTT, 1% loss; SC: 50 / 10 Mbps, 40 ms, 0%) | `tc netem` on loopback inside a private network namespace (`unshare -rn`, no root), per direction, on the browser's connections to the web client and to the Cesium page only | not applied between the API and its database or the session authority (they are one deployment) |
| Browser, GPU | headed Chromium of the locked Playwright on a virtual display (Xvfb — no window on the desktop), so that WebGL runs on the **real GPU**. Headless Chromium here only gets software rendering (SwiftShader), which measures the rasteriser, not the client (`PE_BENCH_GL=swiftshader` exists for CI-like smoke runs only) | on WSL the GPU is reached through Mesa's D3D12 translation: the browser's GPU process is CPU-bound (it runs at about two cores during the camera path), an empty MapLibre map reaches 30 FPS and one with terrain 10 – 20 FPS, whatever is drawn on it. P-08's 30 FPS / 33.3 ms cannot be reached on this rig by any client |
| The rig's own steadiness | every result records `environment.rig_cpu_steadiness`: a fixed CPU loop timed twice a second for as long as the measurement runs. This laptop's CPU speed is not constant (thermal throttling; other work on the host): measured on 2026-12-03, the same loop took 0.9 s and 9 s within one minute at idle, and frame-time runs taken in such a period showed multi-second stalls that a rerun on the cooled machine did not have | a run whose probe shows many samples 2× slower than its fastest is a measurement of the machine. It is kept, and labelled; it is not evidence about the client |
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
| P-10 (exploratory) | 200 clicks on random visible buildings: pointer down → the panel shows that building and two frames have passed. A target is a pixel whose **exact** pick (radius 0 — what a click does) is a building; `--pick-radius 1` reproduces the earlier harness, which chose targets with a one-pixel-tolerant pick and then clicked beside 6% of them | nearest-rank percentiles; attempts, selected, failed |

Diagnostic modes (deck only unless noted): `timeline` — every request of a first load, by kind, with start / end and
bytes; `fpsprobe` — an orbit with parts of the scene taken away (hillshade, terrain mesh density, terrain), beside
the empty page's own frame cadence; `clicks` — the P-10 clicks with what was under the pointer and what the client
showed recorded per attempt; `cpuprofile` — where the page's main thread spends the camera path, which WebGL calls
block, and the frames with and without tiles loading; `layercost` — what a new layer costs the GPU (one triangle
against a full tile) and whether downloads alone slow the frames; `gputrace` — the GPU process's longest tasks.
`constrained` (2026-12-05) — the first 3D load on an **emulated** constrained client: the LC viewport as it is and
with Chromium's CPU throttling at 4× and 6× (CDP `Emulation.setCPUThrottlingRate`, which slows the page's renderer;
Chromium does not document whether dedicated workers are slowed too), and a phone-sized viewport (412 × 915 CSS px,
device pixel ratio 2.625, mobile, touch) at 4×; per load time to `twin:3d-usable`, the main thread's long tasks before
it, the JS heap at usable and the tab's resident memory (peak during the load, and at usable). `PE_BENCH_CONSTRAINED`
(JSON) replaces the profiles. 05 §1.1 does not use CPU throttling: this is a diagnostic of how the client behaves when
the CPU is the limit, **not** a phone measurement (a phone's GPU, memory limit, thermal behaviour and browser differ)
and never acceptance evidence. `PE_BENCH_LOCATIONS=a,b` narrows P-07 / timeline / constrained to some locations for a diagnostic on a partial output (an
acceptance run uses all nine).

**The path before and the path after a change, by one build (2026-12-04, 14 §14).** `PE_BENCH_CLIENT=baseline`
makes the bench build run the client as it was before the delivery measures of 14 §14 — the tile stream on the
page's thread with the map waiting for it, GLB tiles as stored, the root tileset fetched, MapLibre's own 128 × 128
terrain mesh (`lib/twin3d/options.ts`; a normal production build has no such switch). A JSON object switches single
measures (`PE_BENCH_CLIENT='{"worker":false}'`). The result records which path it measured
(`environment.client_path`). On a rig whose speed is not constant this — the same build, machine, network and hour —
is the comparison that means something; a committed number of another day is context.

**Network accounting.** The tile stream runs in a worker, whose requests a CDP session of the page does not see:
requests, bytes and the timeline are taken from Playwright's `requestfinished` events (page and workers; bytes =
response headers + encoded body, what `encodedDataLength` was). Subtree tilesets are counted as `tileset json` (they
were `api json` in results before 2026-12-04). `fpsprobe` measures the terrain mesh as fitted, and at 128 / 64 / 32
cells for every tile; `layercost`'s network-only part needs `PE_BENCH_CLIENT='{"worker":false}'` (it replays the
page's own tile requests).

CesiumJS draws the same tileset URL and terrain tiles through the same API and session, with the same error budget
(16 px), field of view, start camera and camera path, and sets the same `twin:3d-usable` mark. It is the comparison
renderer: its sample sizes are its own and are recorded with the result.

`bench.cjs` measures; it does not judge. A result is acceptance evidence only for the environment it records.
Results are committed under `dev/bench/results/twin/m6/`.
