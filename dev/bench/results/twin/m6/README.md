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
