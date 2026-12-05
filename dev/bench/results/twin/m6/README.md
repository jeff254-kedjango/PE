# M6 measurements (`dev/bench/results/twin/m6`)

**Everything here is EXPLORATORY.** It was measured on a developer machine (Intel i7-8665U, 8 logical CPUs, 7.6 GB,
WSL2) in headless Chromium with **software WebGL** (SwiftShader — the host's GPU is not exposed to the browser
there), over loopback, on the bounded pilot output (292,276 real buildings, tree `7d9b91d` + the uncommitted M6
changes). None of it is evidence for P-07 – P-10 or for the renderer decision: those are defined on the LC and SC
reference profiles (05 §1) and remain NOT RUN.

| File | What | Made with |
|---|---|---|
| `exploratory-dev-swiftshader-nairobi-2026-12-03.json` | deck.gl (the twin client) and CesiumJS 1.148.1 on the same tiles, terrain and 30 s camera path, one cold run each, 1366 × 768 | `dev/bench/twin/m6/bench.cjs --renderer both --county nairobi --seconds 30 --runs 1 --gl swiftshader` |
| `exploratory-dev-swiftshader-pilot-browser-2026-12-03.json` | the twin client's 3D view in the three counties: tiles and buildings in view, pick checks, building base vs terrain, navigation → usable (Nairobi, cold), a short orbit, JS heap | `python -m PE.twin.e2e.stack --config playwright.pilot.config.cjs --tiles3d-root <pilot> --terrain-root <terrain>` |

What they do show: both renderers load and draw the same 3D Tiles output and return the building's metadata on a
pick; with software rendering both draw tens of thousands of buildings at about one frame per second, so frame times
here say nothing about either renderer on a GPU.

## `lc-2026-12-03/` — the campaign on an LC-like machine (tree `45b19ef` + uncommitted changes)

Measured with `dev/bench/twin/m6/run-profile.sh LC` on the full three-county output
(`m4run-315a9a014dfc261d-lod1-v2`, 4,563,860 buildings) over the real terrain tiles: Intel i7-8665U (4 cores /
8 threads), 7.6 GB, Intel UHD 620 through WSLg (headed Chromium 156), 1366 × 768, LC network by `tc netem`, the
production build of the client. **Not the reference environment** (the server is the same laptop; the GPU is
reached through a translation layer; SC cannot be reproduced): see 14 §11.6 for what each result can and cannot
support.

| File | What |
|---|---|
| `LC-p07-deck.json` | P-07, twin client: 100 observations over nine locations — P75 16.8 s, P95 21.8 s (target 5 s / 8 s) |
| `LC-p08-deck.json` | P-08 + P-09, twin client, the step as it ran: runs 1 – 18 valid, runs 19 – 20 failed (the bench's own 30-minute session token expired) |
| `p08-deck-rerun-of-runs-19-20/` | the two runs repeated after the harness was fixed |
| `LC-p08-deck.20-runs.json` | the 20 valid runs together: 8.6 FPS median, P95 frame 233.5 ms (target 30 FPS / 33.3 ms), 8,504 frames; tab memory P95 856 MB (target ≤ 1,500 MB) |
| `LC-p10-deck.json` | P-10 (exploratory): 188 valid of 200 clicks, P95 225 ms |
| `LC-p08-cesium.json`, `LC-p07-cesium.json` | CesiumJS 1.148.1 on the same workload (comparison samples: 5 runs, 9 observations) |
| `network.LC.txt`, `*.console`, `campaign.console`, `stack.LC.console` | the netem configuration as applied, and the consoles |

The files above this section (`exploratory-dev-swiftshader-*`) are the earlier software-rendering runs on the pilot.

## `hardening-2026-12-03/` — diagnosis, format /3 and the repeated campaign (tree `33784ba` + uncommitted changes)

Record: 14 §12. All of it measured with the browser on a **virtual display** (no window on the desktop; WebGL on the
real GPU), on the same machine and network profile as `lc-2026-12-03/`. Results from the `rig_cpu_steadiness` probe
onwards say how steady the machine's CPU was while they were taken. Nothing in `lc-2026-12-03/` was changed.

| Directory | What | Tiles |
|---|---|---|
| `baseline-33784ba-xvfb/` | the committed tree re-measured before any change: P-07 (18 observations: P75 15.8 s, P95 22.0 s), P-08 (3 runs: 10 FPS, P95 216.7 ms), the request timeline of a first load, the frame-cost probe, and the 200 scripted clicks with every attempt recorded (188 selected, 12 failed — all 12 on a pixel that holds no building) | `…-lod1-v2`, format /2 |
| `diagnostics/` | the measurements the findings of 14 §12.3 rest on, numbered in the order they were taken: main-thread profiles and the WebGL calls that block, what a new layer costs the GPU and whether downloads alone slow the frames, the GPU process's tasks, the load timeline at each step of the client changes. `10-*.DISTURBED-RIG.*` were taken while the machine's CPU was throttled (2 – 5 FPS, multi-second stalls); `11-*` is the same code and tiles on the calm machine (20 FPS, no stall) — kept together because the difference is the finding | scratch build of Nairobi county, format /3 |
| `lc-format3/` | **the campaign after the changes**, on the full output in format /3: P-07 n = 100 (P75 6.6 s, P95 8.8 s), P-08 + P-09 20 runs (15 FPS, P95 116.7 ms; tab memory 426 MB), P-10 200 clicks (200 selected), the diagnostic repeat of the clicks, timeline at all nine locations, frame-cost probe, and CesiumJS on the same workload (P-07 n = 27, P-08 5 runs) | `…-lod1-v3-format3`, 4,563,860 buildings |

Targets (05): P-07 P75 ≤ 5 s and P95 ≤ 8 s; P-08 ≥ 30 FPS median and P95 ≤ 33.3 ms; P-09 ≤ 1,500 MB. P-07 and P-08
are still missed as measured here; what that does and does not show is in 14 §12.5.

## `vertical-datum-2026-12-04/` — the campaign on the corrected output (tile format /4, terrain /2)

Same machine, network profile, procedure, sample sizes and thresholds as `hardening-2026-12-03/lc-format3/`; outputs
`…-lod1-v4-ellipsoidal-s804e651c` and `terrain-v2-ellipsoidal-s804e651c`. Record: 14 §13.5.

| Directory | What |
|---|---|
| `lc-format4/` | P-07 n = 100 (P75 8.5 s, P95 13.7 s — the CPU probe shows a **disturbed machine**: 13.6 % of samples > 4 × the fastest, one 5.9 s stall), P-08 + P-09 20 runs (15 FPS, P95 100 ms; tab 411 MB), P-10 200 clicks (200 selected, P95 132 ms), clicks diagnostic, timeline, frame-cost probe, CesiumJS (P-07 n = 27, P-08 5 runs) |
| `lc-format4-p07-repeat/` | P-07 n = 100 repeated on a steadier machine (probe 4.1 % > 4 ×): P75 6.9 s, P95 8.7 s |

Both P-07 runs are kept: the code and tiles are the same; the difference is the machine.

## `m7-hardening-2026-12-05/` — P-07 and P-08 re-measured on the M7 tree (`3a43f04` + the uncommitted M7 hardening)

Same machine, network profile, procedure, sample sizes, thresholds and outputs as `vertical-datum-2026-12-04/`
(`…-lod1-v4-ellipsoidal-s804e651c`, 4,563,860 buildings, 9,831 tiles; `terrain-v2-ellipsoidal-s804e651c`); nothing
was rebuilt. Command: `./run-profile.sh LC <tiles> <terrain> <results> p07-deck p08-deck` — headed Chromium 156 on a
virtual display (Xvfb, no desktop window), WebGL `ANGLE … D3D12 (Intel UHD Graphics 620)`, 1366 × 768, LC network by
`tc netem` (10 / 2 Mbps, 100 ms RTT, 1 % loss), production build of the client, client path "as shipped". The
machine ran nothing else. P-10, the diagnostics and the CesiumJS comparison were not repeated.

| File (`lc-format4/`) | What |
|---|---|
| `LC-p07-deck.json` | P-07, n = 100, 0 failed: P50 4.6 s, **P75 5.4 s** (95 % CI 4.9 – 5.8), **P95 6.6 s** (CI 6.2 – 6.9), max 7.2 s. Target P75 ≤ 5 s and P95 ≤ 8 s: P95 is inside the target as measured, P75 is not. CPU probe: median 1.6 × the fastest sample, 29.6 % of samples > 2 ×, 1.4 % > 4 × — by the probe's own reading the rig was not steady |
| `LC-p08-deck.json` | P-08 + P-09, 20 runs, 0 failed, 24,704 frames (fewer than the 30,000 the procedure asks for: at 20 FPS a 55 s window yields about 1,235 frames per run): median frame 50 ms (**20 FPS**), **P95 66.7 ms**, P99 116.7 ms; worst run 20 FPS / 83.3 ms. Target ≥ 30 FPS and P95 ≤ 33.3 ms: not met. Tab memory: P95 of the run peaks 460 MB (target ≤ 1,500 MB). CPU probe during the path: 62.9 % of samples > 2 × the fastest (the browser's GPU process is CPU-bound on this rig while the path runs) |
| `network.LC.txt`, `campaign.console`, `stack.LC.console`, `*.console` | the netem configuration as applied, and the consoles |

Reading: an LC-like developer laptop, not the reference environment (the server shares the CPU; the GPU is reached
through WSL's D3D12 translation; SC cannot be reproduced). Compared with the run of 2026-12-04 on the same outputs
(P-07 6.9 / 8.7 s on the steadier of two runs; P-08 15 FPS, P95 100 ms) both are better — on a rig whose speed is not
constant that difference is context, not a finding about the code. Neither target is weakened, and neither result is
acceptance evidence for the reference profiles.

