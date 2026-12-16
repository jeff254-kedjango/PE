# 14 — Milestone 6: 3D digital twin baseline

> **Status (2026-12-04, vertical datum corrected — tree `4a6a926` + uncommitted changes): M6 implementation
> substantially complete, with specific outstanding engineering blockers.** The owner-approved vertical-datum
> correction is implemented and verified (§13): scene heights are WGS 84 ellipsoidal, h = H + N, for buildings and
> terrain alike, with the EGM2008 orthometric source values preserved; the full corrected output validates with 0
> findings and 0 standards errors. **Not accepted:** the approved targets P-07 and P-08 are still missed as measured on
> the one LC-like machine (§13.5: P75 6.9 s against 5 s; 15 FPS against 30), P-08 cannot be verified on that machine,
> and the reference environment (SRV-REF, SC hardware) does not exist here.
> **§13 is the current state of the vertical reference; §12 of everything else**; §11 and §1 – §10 are earlier records,
> kept as written.
>
> Status history: 2026-12-03 (Stage 1) "M6 IMPLEMENTATION CANDIDATE — READY FOR OWNER COMPARISON … verified on a
> bounded pilot … the full three-county build, the performance campaign on the reference profiles and the renderer
> decision … have not been done" · 2026-12-03 (continuation) "… Built, validated and integrated on the full three-county output …
> the elevation findings M6-E01 – E04 are corrected and tested. Not accepted: the owner-approved performance targets
> P-07 and P-08 are missed by a wide margin on the one LC-like machine available (§11.6) …" · 2026-12-04
> (hardening) "… the vertical-datum offset is measured (12 – 30 m) and awaits an owner decision …" · 2026-12-04
> (vertical datum corrected) as above.

> **Addition of 2026-12-04 (M7 engineering, §14 — tree `5310772` + uncommitted changes).** P-07 / P-08 carried
> forward: the delivery path and the client were changed (tile stream in a worker so that the map's set-up overlaps
> the network, tiles in an exactly reversible wire form — 42 % fewer tile bytes —, the root tileset with the scene
> description, the terrain mesh fitted to the elevation data); tile format `/4`, terrain `/2`, the EGM2008 correction,
> targets and sample sizes are unchanged. The statuses of P-07 and P-08 are those of §14.6; the reference environment
> is still **NOT VERIFIED**. Everything above this line is the earlier record, kept as written.

> **Addition of 2026-12-06 (M7 post-checkpoint, §16 — tree `85389df` + uncommitted changes).** A footprint withdrawn
> through the identity lifecycle (Owner decision D-1) now leaves the static 3D tiles: the registry export pairs only
> active identities, the builder (4.1.0, format `/4` unchanged) does not draw a candidate whose identity has ended, and
> the API compares the served output with the registry before every building response and does not serve one that
> draws an ended identity's footprint. No tileset was rebuilt; the accepted real output (no identity map, no identity
> in the registry) is unaffected. Everything above this line is the earlier record, kept as written.

Scope: M6 only — LoD1 buildings from the accepted M4 inventory, the M3 terrain, selection through the existing
identity model. No M7 processing, no new data acquisition, no change to M4 / M5 data.

## 1. Where M6 started

| Fact | Evidence |
|---|---|
| The first M6 implementation (two uncommitted workspaces) was never promoted and could not be recovered; nothing of it was read, compared or reused as code | owner's check; `~/.local/share/pe-evidence/m6-recovery-2026-12-03/README.md` |
| What survives is data: the accepted M4 run `m4run-315a9a014dfc261d` (manifest SHA-256 `5a05aad3…fdfc`, verified), the M3 GLO-30 inputs, the terrain output, partial tile outputs, console records | below |
| The terrain output is intact | `terrain-verify`: 11 / 11 inputs, 440 / 440 tiles, 3 grids, county extents covered — 0 findings |
| No earlier tile output can be adopted | table below |

**The earlier tile outputs, inspected read-only with the new validator** (`python -m PE.twin.tiles3d inspect … --deep`;
evidence `legacy-inspect/`). They are kept as history and were not modified.

| Output | Files | Finding | Classification |
|---|---:|---|---|
| `pe-m6-tiles/m4run-315a9a014dfc261d-lod1-v1` (interrupted second attempt; Mombasa + part of Nairobi, no Nakuru, no manifest) | 1,165 | 29 Nairobi tiles zero-filled or empty and a zero-byte `tileset.json`; **every** readable tile (1,136) carries a zero-length `bufferView` — invalid glTF 2.0; 41 tiles hold degenerate triangles; 8 tiles hold buildings that are not closed prisms | CONFIRMED DEFECTS of builder 1.0.0 output (the glTF one independently confirmed by the CesiumGS validator on `dev-nairobi-core`: 121 / 121 tiles in error) |
| `pe-m6-tiles/dev-nairobi-core` | 121 | the same zero-length `bufferView` in all; 11 tiles with degenerate triangles | same |
| `pe-m6/county/mombasa`, `pe-m6/try-cbd` (format `pe-m6-lod1/1`) | 276 | another format; not decodable by the canonical reader | not adoptable |
| First full output (2,712 tiles; 24 mis-wound triangles in `nakuru/tiles/r`, `r2`, `r3`) | 0 | the files no longer exist; only their metadata and the validation console do | BLOCKED / NOT VERIFIED on the original files — see §3 "winding" |

Consequence for Stage 2: **regenerate all three counties with one builder** (minutes of compute, §8) rather than
adopt old tiles. The old directories stay where they are.

## 2. What was built

| Requirement (02 §5, §7.2; ADR-0011; 05) | Implementation | Tests |
|---|---|---|
| LoD1 3D Tiles 1.1 from the M4 inventory, ≤ 5,000 buildings per tile, bounded and resumable batch | `twin/tiles3d` (`builder`, `inventory`, `quadtree`, `mesh`, `earcut`, `glb`, `tileset`, `durable`) — [README](../../twin/tiles3d/README.md) | `twin/tests/test_tiles3d.py` |
| Geometry and provenance preserved; no candidate left out | drawn geometry = the candidate's unmodified working geometry; `canonical_source` / `canonical_footprint_id` per building; undrawable footprints reported; `validate --inventory` | same; pilot reconciliation |
| Height rules: assertion or nominal, "height unknown", floors only when asserted | `heights.py`; `height_kind`, `levels` in the tile metadata; wording in the client | `test_height_rule`, `BuildingPanel.test.tsx`, `identity.test.ts` |
| Terrain: GLO-30 (a DSM), reused and verified | `terrain.py` (`terrain-verify`); MapLibre terrain over the API's Terrarium tiles | `test_terrain_*`; browser |
| Identity: `wsp_id` when admitted, candidate otherwise; nothing minted | `identity.py` (identity map, registry export); `building_ref` / `identity_kind` | `test_identity_*`, `test_twin_api_3d.py` round trip, browser |
| Validation of the output | `validate.py` (`validate`, `inspect`) + CesiumGS `3d-tiles-validator` | `test_validator_*`; standards run |
| Authenticated delivery; no public exposure (D-4) | `twin/api/tiles3d.py`: `/v1/3d`, `/v1/3d/tiles/…`, `/v1/3d/terrain/…` behind the existing session; only files named in the manifest; production refuses uncleared or test-identity content | `twin/tests/test_twin_api_3d.py` |
| 3D view that extends the 2D client | `InSAR-Final-main/frontend/src/lib/twin3d/*`, `components/twin3d/*`; `?view=3d`; entries in the risk map's top bar and the identity workbench | vitest (50 new), `twin/e2e/twin3d.e2e.cjs` |
| Selection: pick → identity → existing lookup → highlight → panel | deck.gl picking returns tile + building index → tile metadata → `twinApi.asset(wsp_id)` for an admitted building; a candidate is shown as a candidate and never looked up | browser tests 2 and 3 |
| deck.gl vs CesiumJS on the same workload | `dev/bench/twin/m6` (`bench.cjs`, `cesium.html`) | exploratory run, §6 |

Dependencies: the Twin lock gains `numpy==2.2.6` (the version the InSAR lock already carries). The web client gains
**no** dependency: tiles are parsed by a small reader and drawn with the deck.gl layers it already has. CesiumJS and
the validator live in `dev/bench/twin/m6` only.

Decisions made in implementation, for the owner's review:
- **Renderer path in the client.** deck.gl's `Tile3DLayer` was not used: it needs three more packages and returns the
  tile, not the building, on a pick. The view streams the tileset itself (`tileset.ts`, `tileStream.ts`) and draws
  each tile's own triangles with `SolidPolygonLayer` in binary mode, which gives per-building picking and highlight.
- **Tiles are `Cache-Control: no-store`**, like every response of the twin API; the client keeps them in memory.
  A warm browser cache is therefore not available to P-07; changing that is a security decision, not made here.
- **Buildings are drawn over the terrain, not depth-tested against it** (deck.gl overlay on MapLibre): a hill does
  not hide the buildings behind it. Recorded as a limitation (§9).

## 3. Defects of the earlier run, and what was done

| Earlier finding | Requirement | What the new implementation does | Regression test |
|---|---|---|---|
| 24 triangles winding against their normal (Nakuru `r`, `r2`, `r3`) | consistent face orientation | The originals are gone, so the cause cannot be proved on them. The mechanism is reproduced: far from a tile origin float32 steps by ~8 mm, and rounding turns a sub-millimetre sliver over (a naive mesher flips 12 of 40 placements). The builder merges / drops vertices within a tolerance that grows with the distance (4 float32 steps), re-measures every triangle on the stored values, removes slivers and refuses any building that still has a triangle against its normal. On the pilot 1,136 such slivers were removed from 292,276 buildings; the validator finds none | `test_historical_winding_mechanism…`, `test_regression_no_triangle_winds_against_its_normal_far_from_the_tile_origin` (5 cases × 40 placements), `test_regression_dense_far_tile…`, `test_validator_reports_a_triangle_winding_against_its_normal` |
| 29 zero-filled / empty tiles and a zero-byte tileset after an interruption, journalled as complete | an interrupted build never leaves a half-written file under a final name, and a journal line is never trusted without its file | temporary file → fsync → read-back hash → atomic rename → directory fsync → journal line; manifest last; resume re-hashes every kept tile | `test_resume_never_trusts_a_journal_line_whose_file_is_damaged` (5 kinds), three interruption tests, `test_publish_*` |
| Zero-length `bufferView` in every tile | valid glTF 2.0 | the optional `wsp_id` column is omitted when no building has one | `test_glb_round_trip…`, `test_a_zero_length_buffer_view_is_reported_as_invalid_gltf`; CesiumGS validator |

Whether the first full output's 24 triangles had exactly this cause stays **NOT VERIFIED**; that the class of defect
cannot occur in the new output is verified by the validator on every tile, in the builder before a tile is published.

## 4. The pilot — real inventory, bounded

Reproducible selection: candidates of the accepted run whose centroid lies in one of ten boxes (the `--bbox`
arguments in `pilot/build.command`; counts in `pilot/selection.txt`).

| County | Boxes | Candidates selected | of which single-source | Drawn | Tiles | GLB |
|---|---|---:|---:|---:|---:|---:|
| Nairobi (1,552,454 in the county) | CBD / Eastlands; south-west; one box outside the county (0) | 42,302 | 37,322 | 42,302 | 21 | 47.1 MB |
| Mombasa (481,293) | island; north-west; north | 84,138 | 76,668 | 84,138 | 51 | 86.8 MB |
| Nakuru (2,530,113) | Nakuru town; Naivasha; west of 36°E; across 36°E | 165,836 | 136,430 | 165,836 | 110 | 164.0 MB |
| **Total** | | **292,276** | **250,420** | **292,276** | **182** | **297.9 MB** |

- M4 strata of the selection: 266,561 urban, 25,084 peri-urban, 631 rural — rural is thinly represented; the full
  build covers it (Stage 2). 44,977 selected buildings lie west of 36°E (the UTM 36S / 37S boundary).
- Nothing was left undrawn (`not_extruded: 0`); no building lacked a surface value.
- Height: 292,206 nominal ("height unknown"), 70 source-reported (Nairobi 59, Mombasa 10, Nakuru 1); one Nairobi
  height statement was not interpretable and stayed nominal. Identity: 292,276 candidates, 0 `wsp_id`.
- Canonical source: Google 171,854, Microsoft 67,294, OSM 53,128.
- Build: 39 s with 2 workers (≈ 7,500 buildings / s), peak resident memory 0.8 GB; resume of the complete build:
  7 s, 182 kept, 0 built, byte-identical manifest.

## 5. Verification

Environment: Ubuntu 22.04 on WSL2, 8 logical CPUs, 7.6 GB RAM; Python 3.12.16 (Twin lock), Node 22.23.2, Chromium
headless with software WebGL (SwiftShader) for browser runs. Tested tree: `7d9b91d` + the uncommitted M6 changes.
Evidence root: `~/.local/share/pe-evidence/m6-rebuild-apKJgr/` (`E/` below).

| # | Check | Command | Result | Status | Evidence |
|---|---|---|---|---|---|
| V1 | Terrain output against its manifest and the GLO-30 inputs | `python -m PE.twin.tiles3d terrain-verify <terrain-v1> --inputs <glo30>` | 440 tiles, 11 / 11 inputs, 3 grids; 0 findings; exit 0 | PASS | `E/terrain-verify.json` |
| V2 | Pilot build on the real inventory | `E/pilot/build.command` | 292,276 buildings, 182 tiles; exit 0 | PASS | `E/pilot/build.first.console` |
| V3 | Pilot: deep validation + reconciliation with the M4 run | `… validate <pilot> --deep --inventory <M4_RUN>` | 0 findings; 292,276 candidate rows, 0 `wsp_id` rows; exit 0 | PASS | `E/pilot/validate-deep-inventory.*` |
| V4 | Pilot: resume of a complete build | the build command + `--resume` | 0 built, 182 kept; exit 0 | PASS | `E/pilot/build.resume.console` |
| V5 | Pilot: independent standards check | `npx --no-install 3d-tiles-validator --tilesetFile <pilot>/tileset.json` (0.6.1, glTF-Validator 2.0.0-dev.3.10) | 0 errors, 0 warnings (infos: the validator does not itself check the two metadata extensions) | PASS | `E/standards/` |
| V6 | Earlier outputs, read-only | `… inspect <dir> --deep` × 4 | findings as in §1; exit 1 (expected) | recorded | `E/legacy-inspect/` |
| V7 | Twin backend suite (CI script) | `ci/test-backend.sh twin` | see §5.1 | see §5.1 | `E/regression/` |
| V8 | Web client: unit tests + type check + production build | `ci/test-frontend.sh insar-frontend` | see §5.1 | see §5.1 | `E/regression/` |
| V9 | Browser suite (identity workbench + 3D view) | `ci/test-twin-e2e.sh` | see §5.1 | see §5.1 | `E/regression/` |
| V10 | Security and static gates | `ci/security.sh` | see §5.1 | see §5.1 | `E/regression/security.console` |
| V12 | Pilot rebuilt from scratch (4 workers) after the SQL correction | the build command, new directory | 32 s; manifest SHA-256 identical to V2's (`e7fd737d…681b`); the duplicate output was removed | PASS | `E/pilot/determinism.sha256` |
| V11 | 3D view on the real pilot tiles over the real terrain | `python -m PE.twin.e2e.stack --config playwright.pilot.config.cjs --tiles3d-root <pilot> --terrain-root <terrain-v1>` | see §5.2 | see §5.2 | `E/pilot-browser/` |

### 5.1 Suites

Run one at a time on an otherwise idle host (a first attempt at running them side by side is kept in the evidence
as what it was: host contention, see the note below the table).

| Suite | Command | Executed | Passed | Failed | Skipped | Exit | Status |
|---|---|---:|---:|---:|---:|---:|---|
| Twin backend (`twin/tests`, 29 files) + M3 validator, downloader and rainfall unit steps | `ci/test-backend.sh twin` | 761 | 761 | 0 | 0 | 0 | **PASS** (floor 761; 27 min 46 s; first attempt 759 / 761 — the two notes below) |
| Web client: unit tests, floor, `tsc -b`, production build | `ci/test-frontend.sh insar-frontend` | 99 | 99 | 0 | 0 | 0 | **PASS** (floor 99) |
| Browser: identity workbench (14) + 3D view (5), real twin API and database | `ci/test-twin-e2e.sh` | 19 | 19 | 0 | 0 | 0 | **PASS** (19 passed first time; gate and floor 19 pass) |
| Security and static gates: secrets (history + tree), dependency advisories, bandit and ruff ratchets, nosec audit, configuration, workflows | `ci/security.sh` | 24 steps | 23 | 1 (bandit ratchet) | — | 1 | **FAIL**, then corrected: `ci/security.sh sast secrets` rerun → 5 / 5 steps pass, exit 0 |

Notes, in the order things happened:
- **Bandit ratchet (corrected).** The first security run failed one step: 7 new B608 findings (SQL built as text) in
  `twin/tiles3d/inventory.py` and `validate.py`. The DuckDB statements were rewritten as constants with bound
  parameters and registered tables; `bandit -r twin/tiles3d twin/api/tiles3d.py` now reports no issue, the pilot was
  rebuilt from scratch and its manifest is byte-identical (`E/pilot/determinism.sha256`). The static-analysis and
  secrets groups were rerun after the correction and pass (bandit: no file gained a finding); the dependency,
  configuration and workflow groups had passed in the first run and were not rerun (nothing they read changed).
  The lock of the bench tooling (`dev/bench/twin/m6/package-lock.json`, not yet tracked, so not in that run) was
  scanned separately with the same scanner: no advisory.
- **Route inventory (extended, not weakened).** `test_twin_api_residual_hardening.py` pins the exact set of API
  routes and requires a session dependency on every data route. The three M6 routes were added to its "any session"
  set (21 → 24 routes) and to the method sweep; the guard itself is unchanged.
- **A workspace artefact.** `test_identity_hardening.py::test_importer_process_killed_with_sigkill…` failed once
  because this workspace had a `PE` symlink beside the clone (the test forbids exactly that). The symlink was
  removed; the test passes.
- **Host contention.** While the backend suite, a security scan and a software-rendered browser run shared the
  machine, four web-client unit tests timed out (three of them existing identity-workbench tests) and the pilot
  browser run exceeded its time limit. Rerun alone, all pass. The consoles of those attempts are kept
  (`*.under-host-load.FAILED.console`, `pilot-browser-attempt*`).
- **A race in a new browser test (corrected).** The first CI run of the browser suite failed the first 3D test:
  it read the `twin:3d-usable` mark one animation frame before the view set it. The tests now wait for the mark.
- The frontend production build keeps the 3D view in two on-demand chunks (15 kB and 16 kB); the test hooks
  (`__twin3dE2E`) are absent from the production bundle.

### 5.2 Browser on the real pilot

`twin3d.pilot.cjs`, 4 of 4 passed (exit 0), 1366 × 768, headless Chromium with software WebGL, the host otherwise
idle. Screenshots: `E/pilot-browser/pilot-<county>.png`.

| County (view) | Tiles drawn | Buildings in view | Picks that return a building at that place | Building base vs terrain under it (m): P50 / P95 / max | Errors |
|---|---:|---:|---:|---|---:|
| Nairobi (CBD) | 11 | 18,536 | 40 / 41 | 1.25 / 4.00 / 4.61 | 0 |
| Mombasa (island) | 25 | 48,642 | 40 / 41 | 0.79 / 3.46 / 5.05 | 0 |
| Nakuru (town) | 21 | 38,023 | 40 / 41 | 0.97 / 3.39 / 3.98 | 0 |

- A building picked with the mouse fills the panel as a **candidate** (no real building has an identity), with its
  sources and "Height unknown" or the source's statement; no identity lookup is made.
- Buildings stand on the terrain the map draws within a few metres: both come from the same GLO-30 surface (the
  per-county grid for the building, the zoom-12 terrain tile for the map).
- Of the roof centres tried, 6–13 of 41 resolved to that very building; the others resolved to another building at
  the same spot — the inventory holds overlapping candidates of one physical building (unmatched single-source
  records, D-2), and nearer buildings hide farther ones.
- Exploratory figures of that run (software WebGL; not P-07 / P-08 / P-10): navigation → usable 4.4 s (Nairobi,
  cold); click → panel 0.9 – 2.1 s; an orbit ran at roughly one frame per second; JS heap 139 – 225 MB.

## 6. Renderer: deck.gl or CesiumJS — status

> **Decided 2026-12-16 (Project Owner direction in the assignment of that date; register "Update — 2026-12-16").**
> MapLibre + deck.gl is the **production renderer**. CesiumJS stays a comparison / benchmark path only
> (`dev/bench/twin/m6`), not a second production renderer. The text below is the status as written before that
> direction and is kept as history. The direction does **not** settle performance: P-07 / P-08 acceptance on the
> reference profiles remains unresolved (§5–§6 and document 05).

**Not decided.** The decision rule (keep deck.gl if it meets the lower-capability profile; consider CesiumJS only
if deck.gl fails and CesiumJS measurably does better) needs measurements on the LC profile, which this phase does
not have. What exists:

- Both renderers draw the **same** tiles and terrain through the same API and session, with the same error budget
  and the same scripted camera path (`dev/bench/twin/m6`, comparability table in its README).
- CesiumJS reads the tiles' metadata natively (styling by `height_kind`, `building_ref` on a pick) — an independent
  confirmation that the output is standard 3D Tiles 1.1, not only something our own reader understands.
- The integrated client is the deck.gl one. Adopting CesiumJS would mean a second renderer beside MapLibre for the
  3D view (the 2D application would stay as it is), about 6 MB more script (1.8 MB gzipped), and re-implementing selection and the
  panel wiring against Cesium's API.

Exploratory run (`dev/bench/results/twin/m6/exploratory-dev-swiftshader-nairobi-2026-12-03.json`): one cold run
each, Nairobi CBD, 1366 × 768, 30 s path, **software WebGL** — the host's GPU is not available to headless Chromium
here (asking for hardware rendering still yields SwiftShader).

| | deck.gl (twin client) | CesiumJS 1.148.1 |
|---|---:|---:|
| Navigation → scene ready | 3.4 s | 45.5 s |
| Buildings in view at the end of the path | 26,011 | 26,811 |
| Frames after the first 5 s | 10 | 22 |
| Median frame time | 1,883 ms | 1,033 ms |
| P95 frame time | 10,783 ms | 1,867 ms |
| Picks that returned a building reference | 7 / 12 | 7 / 12 |
| JS heap | 121 MB | 57 MB |
| Errors | 0 | 0 |

What this is evidence of: the harness works, both renderers draw the same real tiles, and both return a building's
reference from the tile metadata. What it is **not** evidence of: either renderer's speed. At one or two seconds per
frame the software rasteriser is what is being measured; the two columns cannot be ranked from it, and the slower
start of the Cesium page is largely its terrain adapter decoding PNG tiles in the page. The comparison that decides
has to be run on LC hardware (§8 step 4).

## 7. Performance P-07 – P-10

No threshold was changed. All four remain **PROPOSED**; none can be passed or failed here.

| ID | Target (05) | Status | Why |
|---|---|---|---|
| P-07 initial useful 3D scene | P75 ≤ 5 s, P95 ≤ 8 s; ≥ 100 observations on LC and SC | **NOT RUN** | no LC / SC reference hardware or network profile in this phase; the client sets the `twin:3d-usable` mark the procedure needs |
| P-08 3D rendering | median ≥ 30 FPS and P95 frame ≤ 33.3 ms; ≥ 20 runs / 30,000 frames | **NOT RUN** | same; `bench.cjs` implements the 60 s path and the 5 s exclusion |
| P-09 browser memory | P95 of run peaks ≤ 1.5 GB; ≥ 20 runs, LC | **NOT RUN** | same |
| P-10 selection response | P95 ≤ 500 ms; ≥ 200 clicks, LC — proposed, not owner-approved | **NOT RUN** (exploratory figures only) | same |

Exploratory DEV-machine figures (software WebGL, loopback network; **not** acceptance evidence, 05 §1.2) are in
§5.2 and §6. They show that the pipeline works end to end and give Stage 2 its order of magnitude; they say nothing
about an integrated GPU.

## 8. Stage 2 — what the selected implementation still has to do

1. **Full build** in a new versioned directory: `dev/m6/full-build.sh <OUTPUT> [<EVIDENCE>]` (terrain verification →
   build → deep validation with reconciliation against all 4,563,860 candidates). Extrapolated from the pilot:
   ≈ 10 minutes with 2–4 workers, ≈ 4.7 GB of tiles, ≈ 0.5 GB temporary staging per county (removed when the county
   is done), peak memory of the order of 1.5 GB for Nakuru's planning step (**estimate, not measured**). The script
   refuses to start below 15 GB free on the output filesystem or on Windows C:.
2. Standards check of the full output with the CesiumGS validator.
3. Browser check on the full output (`twin3d.pilot.cjs`, all three counties).
4. P-07 – P-10 on LC and SC hardware, and the renderer decision from those runs (`bench.cjs --profile LC --gl hardware --runs 20`).
5. Results under `dev/bench/results/twin/m6/`; ADR-0011 and this document updated; the acceptance register rows closed.

The earlier outputs are not needed by any step and are not modified by any step.

## 9. Limitations and open items

| Item | Classification |
|---|---|
| Full three-county output does not exist yet | NOT RUN (Stage 2) |
| P-07 – P-10; renderer decision | NOT RUN (no reference profile) |
| No real building has a `wsp_id`; the admitted path is proven only with test identities | awaiting owner decisions D-1, D-2 |
| *↳ 2026-12-04* | D-1 and D-2 are approved (4 December 2026); what is awaited now is the post-engineering full-scale registration, then a rebuild of the tilesets with a `registry` identity map |
| A `wsp_id` that several candidates resolve to is not exported to the identity map | awaiting D-2 (canonical geometry) |
| Vertical datum: orthometric elevations used as ellipsoidal heights (consistent between buildings and terrain; absolute offset = geoid undulation) | documented limitation |
| Buildings are not occluded by terrain in front of them | IMPROVEMENT OPPORTUNITY |
| Below map zoom 9 there is no terrain (the tiles start at zoom 8) and from far away no building tile is refined: the view says "No buildings in this view" | by design |
| `identity-map` command line (registry export) is exercised as a library call in tests, not through the CLI against a database | NOT VERIFIED (CLI wrapper only) |
| Rural stratum thin in the pilot (631 buildings) | covered by Stage 2 |
| Real-world matching accuracy | NOT VERIFIED — D-3, deferred by the owner until after engineering |

## 10. D-1 – D-4 as M6 leaves them

> **Correction, 2026-12-04 (identity workstream, M7).** **D-1 — APPROVED, 4 December 2026**; **D-2 — APPROVED, 4 December 2026**; **D-3 — DEFERRED**. The "approved?" column of the table below is the record of M6: D-1 and D-2 are no longer "no". Migration `0015` installs the admission policies and the matching authorisation ([12 §14](12-m5-2-identity-operations.md#14-owner-decisions-d-1-and-d-2-2026-12-04)). No real building has a `wsp_id` yet because the full-scale registration is post-engineering data population, not because a decision is missing; M6-ID-02 is therefore no longer blocked on an owner decision. D-2 as approved authorises matching — it does not choose a canonical footprint for a building several candidates resolve to, so the identity-map export rule (such a `wsp_id` is not exported) is unchanged. No tileset was rebuilt.


| | Proposed | Owner-approved | Implemented in M6 | Tested | Outstanding |
|---|---|---|---|---|---|
| **D-1** single-source admission | source-specific admission of unflagged single-source candidates (impact: 1,814,221 eligible, 1,997,135 flagged pending review — `m6-2026-12-03/d1/`) | **no** | nothing is admitted; every candidate, single-source or not, is drawn and selectable as a candidate | pilot: 250,420 single-source candidates drawn; `test_single_source_candidates_are_drawn_like_any_other` | owner decision on the admission policy |
| **D-2** matching and canonical geometry | Google > Microsoft > OSM as a starting preference; validation gate (precision ≥ 97 %, recall ≥ 90 %, ≥ 500 labelled pairs per county) | **no** | the M4 representative footprint is drawn unmodified; no merging; original polygons untouched | reconciliation: every building drawn from its representative footprint | owner decision; independent evidence |
| **D-3** independent quality evaluation | 1,500-pair reference design (design only, nothing labelled) | deferred by the owner | none — not an M6 prerequisite | — | after the engineering phase; accuracy stays NOT VERIFIED |
| **D-4** licensing and distribution | — | **no** clearance for any use beyond internal engineering | every tileset and the manifest say `internal_engineering_only`; delivery is authenticated only; a production API refuses to start with such an output; no bulk export, no public route | `test_configuration_refuses…in_production`, `test_3d_content_needs_a_weespas_session` | Google: licence alternative to be chosen by the owner, bucket LICENSE / README not retrieved; Microsoft: licence of the 12-Nov-2026 release not retrieved; OSM: ODbL obligations of a combined product to be assessed with legal review |

## 11. Continuation of 2026-12-03 — full output, elevation findings, performance campaign

Starting point: `main` at `45b19ef` (the Stage 1 implementation, committed by the owner), equal to `origin/main`,
clean. Work was done in the authoritative checkout; nothing was staged, committed or pushed. Evidence root:
`~/.local/share/pe-evidence/m6-continuation-2026-12-03/` (`C/` below); measurements under
`dev/bench/results/twin/m6/lc-2026-12-03/`.

### 11.1 Owner decisions recorded (not reopened)

| Decision | Recorded in | State |
|---|---|---|
| OGC 3D Tiles 1.1 with glTF / GLB is the 3D data-delivery architecture | ADR-0011 (status, scope table, validation record) | **APPROVED** by the Project Owner; conformance and integration demonstrated in §11.3 – §11.5 |
| Frontend renderer | ADR-0007 (evaluation record) | technical evaluation; **not decided** (§11.7) |
| P-07, P-08, P-09 | 05 (header note, Status column) | **APPROVED** initial M6 acceptance targets; thresholds, profiles and sample sizes unchanged |
| P-10 | 05 | exploratory, **not** an acceptance gate |
| D-1 – D-4 | §10 | unchanged; implemented as §10 describes |

### 11.2 Elevation findings M6-E01 – E04, and the vertical reference

| ID | Initial observation | Classification | Reproduction | Root cause | Correction | Regression tests | After |
|---|---|---|---|---|---|---|---|
| **M6-E01** missing-elevation test coverage | the one sampling test covered interpolation and an out-of-grid point, not NoData cells | **CONFIRMED** (coverage gap); and a defect behind it: a missing sample was returned as `0.0` | `C/elevation/repro-before-fix-45b19ef.txt`: sample over a hole → `0.0`, the same number as over a real 0 m | `Grid.sample` returned 0 for "no value" and let a NaN cell with weight 0 poison a valid sample | missing is NaN; a value exists only when every *contributing* cell has one; nothing is filled in from neighbours | `test_e01_*` (7): NoData cell; NoData neighbour; zero-weight cell; zeros; partly / entirely outside; grid with no value | pass |
| **M6-E02** buildings without a sampled surface elevation | builder behaviour not verified | **CONFIRMED DEFECT** | same file: 3 buildings over a hole got `base_elevation_m = 0.0` and were drawn at 0 m (under the terrain) | the builder used the sampler's 0 as an elevation | geometry is still emitted; `base_elevation_m` = noData (−9999); the prism is drawn at the nearest surface value of the grid (else 0) and that level is its own property, `drawn_base_m`, described as a drawing fallback; counted per county (`no_surface`) and recounted by the validator | `test_e02_*` (5), validator tests | pass; `C/elevation/repro-after-fix.txt` |
| **M6-E03** missing vs genuine zero | must survive the whole data path | **CONFIRMED DEFECT** (7 buildings with `0.0`: 3 unknown + 4 at a real 0 m, indistinguishable) | same file | one number for two facts | format `pe-m6-lod1-tileset/2`: noData in the tile schema (a standard reader reports "no value"); manifest and API state the noData value and the count; the client reads unknown as `null`, shows "Unknown" with no number, and 0 m as "0 m"; /1 outputs are refused by validator, API and client | backend `test_e03_*` (4), API (2), client unit (identity, glb, panel), browser test "M6-E03" | pass |
| **M6-E04** terrain-present / terrain-absent placement | both paths unverified; is `base_elevation_m` applied exactly once? | **VERIFIED WORKING** with terrain (no double application found); **CONFIRMED DEFECT** without terrain for unknown elevations (the client subtracted `base_elevation_m`, i.e. 0, leaving those buildings at their absolute level) | browser and unit tests | the flattening used the *known* elevation, not the level the prism was drawn from | without terrain the client subtracts `drawn_base_m`, once; the validator checks foot = `drawn_base_m` − skirt for every building | backend `test_e04_*` (2); client `mesh.test.ts` (3); browser test "M6-E04" (terrain absent) and the placement block of the first 3D test (terrain present: the drawn base coincides on screen with MapLibre's ground point within 3 px; a doubled base would be > 200 px away) | pass |

In the full real output no building lacks a surface elevation (the three county grids have no NoData cell and
cover every candidate): the defects were latent there, and real for any grid with a gap.

**Vertical reference — bounded, not corrected.** GLO-30 elevations are EGM2008 orthometric. 3D Tiles heights are
above the WGS 84 ellipsoid. No EGM2008 geoid model is available to the build (the only grid on the system is
EGM96 — another model — and it is not used), so no transformation is applied. Consequences, stated in the manifest,
the API's scene description and the client: buildings and terrain share one convention and agree with each other
(measured in the browser, §5.2, §11.5); an absolute ellipsoidal height is off by the local geoid undulation, which
is not computed here. Combining these tiles with data in true ellipsoidal heights would need that correction.
Classification: documented limitation; a geoid grid is a data acquisition for the owner to authorise.

### 11.3 Full three-county build (supersedes §8 steps 1 – 2 and the "NOT RUN" rows of §9)

`dev/m6/full-build.sh ~/.local/share/pe-m6-tiles/m4run-315a9a014dfc261d-lod1-v2 C/full-build` — exit 0.

| | Mombasa | Nairobi | Nakuru | Total |
|---|---:|---:|---:|---:|
| Candidates in the accepted M4 run | 481,293 | 1,552,454 | 2,530,113 | 4,563,860 |
| Drawn (not drawn: 0) | 481,293 | 1,552,454 | 2,530,113 | **4,563,860** |
| Tiles (largest tile ≤ 5,000 buildings) | 297 | 868 | 1,547 | **2,712** |
| GLB bytes | 475,095,764 | 1,612,939,140 | 2,413,274,192 | 4,501,309,096 |
| Triangles | 5,663,405 | 19,719,050 | 28,350,481 | 53,732,936 |
| Canonical source: Google / Microsoft / OSM | 300,554 / 140,345 / 40,394 | 841,426 / 267,442 / 443,586 | 1,323,323 / 572,298 / 634,492 | |
| Single-source record (unflagged) / matched across sources / under review / ambiguous | 170,454 / 43,748 / 265,385 / 1,706 | 469,197 / 77,215 / 987,255 / 18,787 | 1,174,570 / 280,592 / 1,044,570 / 30,381 | |
| Height: source-reported / nominal ("unknown") | 20 / 481,273 | 984 / 1,551,470 | 14 / 2,530,099 | 1,018 / 4,562,842 |
| Source height statements not used (unparsed / out of range) | 0 | 3 / 1 | 1 / 1 | |
| Without a surface elevation | 0 | 0 | 0 | 0 |
| Sliver triangles removed / vertices merged for drawing | 1,209 / 2,546 | 6,406 / 17,508 | 5,581 / 5,986 | |
| Identity | candidates only | candidates only | candidates only | 0 `wsp_id` |

Build 5 min 44 s (4 workers), peak resident memory 2.6 GB; output 4.3 GB. County, tile and building counts equal
the first (lost) full build's console record (2,712 tiles; 481,293 / 1,552,454 / 2,530,113).

| Earlier report (7.1) | On the current output | Classification |
|---|---|---|
| 24 triangles winding against their normal in `nakuru/tiles/r`, `r2`, `r3` | 0 in all 1,547 Nakuru tiles, those three included (deep validation); 5,581 slivers were removed before publication | not reproducible on the original files (gone); **not present** in the current output; mechanism covered by regression tests (§3) |
| Nairobi `tileset.json` zero bytes | 862,741 bytes, 868 references, all present; no zero-byte file anywhere in the output | **not present**; the old interrupted directory is preserved, unserved |
| `identity_scope: none`, `wsp_id_rows: 0` | the same: 4,563,860 candidate rows, 0 `wsp_id` rows | **VERIFIED WORKING** — consistent with the identity contract: nothing has been admitted (D-1 / D-2) |
| Was the build complete, stale or partial? Do manifests describe the files? | every listed tile exists with its recorded size and SHA-256; nothing unlisted; manifest written last | **VERIFIED** |

### 11.4 Validation, API and terrain

| Check | Command | Result | Status |
|---|---|---|---|
| Terrain output vs its manifest and the GLO-30 inputs | `terrain-verify` (first step of the build script) | 11 / 11 inputs, 440 / 440 tiles (256 × 256 Terrarium PNG, XYZ, EPSG:3857, zoom 8 – 12), 3 grids, county extents covered, 0 NoData cells; 0 findings | **PASS** |
| Deep validation + reconciliation with the M4 run | `validate <out> --deep --inventory <run>` | 0 findings; 4,563,860 candidate rows; 3 min 47 s | **PASS** |
| OGC 3D Tiles 1.1 / glTF 2.0, independent | CesiumGS `3d-tiles-validator` 0.6.1 on the root tileset (all 2,712 tiles) | 0 errors, 0 warnings | **PASS** — `C/standards/` |
| API delivery | `twin/tests/test_twin_api_3d.py` | 29 tests | §11.8 |

New in the API since Stage 1: tiles and tilesets are sent **gzip-compressed** to a client that accepts it (a
bounded cache of compressed bodies; the files on disk stay as validated; weak ETag); the scene description states
the elevation rules and the vertical reference; an output of another format version is refused at start-up.

### 11.5 Client

Since Stage 1: unknown elevation and exact-once placement (§11.2); tiles are culled against the ground the camera
really sees, not its bounding box; the view is not re-rendered by React while the camera moves within one set of
tiles; a start-place link (`?view=3d&at=lon,lat[,zoom]`); a production build can keep the test hook
(`VITE_TWIN_E2E_HOOKS=1`) for the campaign. The 2D views are untouched (identity workbench browser tests: §11.8).

On the full output, in a headed browser on the machine's GPU, through the real API and session: the nine campaign
locations in all three counties load, draw over the real terrain and answer a pick (100 / 100 observations), and
188 of 200 scripted clicks selected the building under the pointer and filled the panel (§11.6).

### 11.6 Performance against the approved targets

**Environment — what it is and is not.** One machine: Intel i7-8665U (4 cores / 8 threads), 7.6 GB visible to
WSL2, Intel UHD Graphics 620 (integrated), Chromium 156 (Playwright build), 1366 × 768, device pixel ratio 1.
Network: LC profile by `tc netem` (10 / 2 Mbps, 100 ms RTT, 1% loss) on the browser's connections. Web client: the
production build. That is the **LC client profile in its listed characteristics** — with three departures from
the reference environment of 05 §1, which is why nothing below is a formal acceptance:
(1) the server is the same laptop (DEV, not SRV-REF), so client and server share the CPU;
(2) the GPU is reached through WSLg (OpenGL translated to Direct3D 12), slower than a native browser on the same
GPU by an unmeasured amount — this bears on P-08, hardly on P-07;
(3) the **SC profile** (6 cores, 16 GB, 1920 × 1080) cannot be reproduced on this machine: **BLOCKED**.
Tree: `45b19ef` + the uncommitted changes of this continuation.

**P-07 — initial useful 3D scene (twin client, LC network, real integrated GPU).** 100 observations, 0 failed; cold cache; nine locations in rotation.

| | P50 | P75 | P95 | P99 | min | max |
|---|---:|---:|---:|---:|---:|---:|
| Navigation → `twin:3d-usable` (s) | 10.7 | **16.8** | **21.8** | 22.8 | 6.1 | 36.2 |
| Approved target | | ≤ 5 | ≤ 8 | | | |

95% bootstrap CI: P75 14.2–19.9 s, P95 20.9–22.5 s.

| Location | n | P50 (s) | min–max (s) | Buildings in view | Tiles | Transferred (MB) |
|---|---:|---:|---|---:|---:|---:|
| nairobi-core | 12 | 21.4 | 20.5–22.5 | 48,961 | 28 | 22.0 |
| mombasa-core | 11 | 19.9 | 19.1–22.8 | 49,116 | 34 | 19.8 |
| nakuru-core | 11 | 15.9 | 14.6–36.2 | 34,177 | 21 | 14.6 |
| nairobi-periurban | 11 | 13.2 | 12.8–14.5 | 24,468 | 15 | 11.8 |
| mombasa-periurban | 11 | 9.3 | 8.4–10.7 | 13,857 | 7 | 6.5 |
| nakuru-periurban | 11 | 10.4 | 9.4–10.9 | 16,329 | 10 | 7.9 |
| nairobi-rural | 11 | 7.7 | 7.3–11.7 | 7,700 | 5 | 5.1 |
| mombasa-rural | 11 | 6.5 | 6.1–7.0 | 5,421 | 5 | 3.8 |
| nakuru-rural | 11 | 9.2 | 8.2–10.1 | 12,176 | 8 | 6.5 |

**P-08 — rendering, and P-09 — memory (60 s scripted path at the Nairobi core, first 5 s excluded; LC network, real integrated GPU).**

| Renderer | Runs | Frames | Median frame | P95 frame | P99 frame | Worst run (median / P95) | Buildings in view at the end | P-09: P95 of run peaks, tab process | … tab + GPU process | Failed runs |
|---|---:|---:|---|---|---|---|---|---|---|---:|
| deck.gl — the twin client | 20 | 8,504 | 116.7 ms = **8.6 FPS** | **233.5 ms** | 383.5 ms | 8.6 FPS / 266.81 ms | 46,697–46,697 | **856 MB** (max 857) | 1345 MB | 0 |
| CesiumJS 1.148.1 (comparison) | 5 | 5,824 | 50 ms = **20 FPS** | **66.7 ms** | 83.3 ms | 20 FPS / 66.7 ms | 10,497–10,497 | **680 MB** (max 680) | 961 MB | 0 |
| Approved target (the client) | ≥ 20 | ≥ 30,000 | ≥ 30 FPS | ≤ 33.3 ms | | | | ≤ 1,500 MB | | |

`performance.measureUserAgentSpecificMemory()` at the end of each client run: P50 277.1 MB, max 283.8 MB (n = 20).

**P-10 — selection response (exploratory; not an acceptance gate).** 188 clicks on random visible buildings at the Nairobi core, 12 failed: P50 163 ms, P75 192 ms, **P95 225 ms** (95% CI 219–233), P99 268 ms, max 356 ms. Exploratory target: P95 ≤ 500 ms.

**CesiumJS, initial scene (comparison only, 9 observations, one per location):** P50 15.6 s, P75 19.6 s, max 28.9 s.

| Location | deck.gl client: buildings / MB / P50 s | CesiumJS: buildings / MB / s |
|---|---|---|
| nairobi-core | 48,961 / 22.0 / 21.4 | 20,831 / 19.2 / 19.7 |
| mombasa-core | 49,116 / 19.8 / 19.9 | 59,926 / 29.3 / 28.9 |
| nakuru-core | 34,177 / 14.6 / 15.9 | 22,627 / 17.9 / 19.6 |
| nairobi-periurban | 24,468 / 11.8 / 13.2 | 15,528 / 15.7 / 15.6 |
| mombasa-periurban | 13,857 / 6.5 / 9.3 | 17,352 / 14.1 / 14.3 |
| nakuru-periurban | 16,329 / 7.9 / 10.4 | 19,595 / 16.1 / 18.1 |
| nairobi-rural | 7,700 / 5.1 / 7.7 | 7,503 / 11.8 / 13.7 |
| mombasa-rural | 5,421 / 3.8 / 6.5 | 5,421 / 10.1 / 12.2 |
| nakuru-rural | 12,176 / 6.5 / 9.2 | 13,913 / 13.6 / 15.3 |


| Measure | Approved target | Result (LC-like, as above) | Sample | Status |
|---|---|---|---|---|
| **P-07** | P75 ≤ 5 s; P95 ≤ 8 s; both profiles | P75 **16.8 s**; P95 **21.8 s**; best single observation 6.1 s | 100 (≥ 100 required), 0 failed | **FAIL** on LC as measured — the miss is 3×, network-bound and outside anything departures (1) – (2) could explain. SC: **BLOCKED**. Formal acceptance on the reference environment: **NOT VERIFIED** |
| **P-08** | median ≥ 30 FPS and P95 frame ≤ 33.3 ms on LC | median **8.6 FPS**; P95 **233.5 ms** | 20 runs (≥ 20 required); **8,504 frames — fewer than the 30,000 required**, because at 8.6 FPS a 55 s window holds about 425 | **FAIL** as measured, with departure (2) as a stated confound: a native browser would be faster, but a 3.5× shortfall with 47,000 buildings in view is not a translation-layer effect alone. Formal: **NOT VERIFIED** |
| **P-09** | P95 of run peaks ≤ 1.5 GB (LC) | tab (renderer process) **856 MB**; with the GPU process 1,345 MB; `measureUserAgentSpecificMemory` ≤ 284 MB | 20 runs | within the target as measured (**PASS-level result**); formal acceptance **NOT VERIFIED** (not the reference environment) |
| P-10 (exploratory, not a gate) | P95 ≤ 500 ms | P95 **225 ms** | 188 valid of 200 clicks; 12 did not produce a selection within 10 s (not diagnosed) | exploratory; the 6% of clicks without a selection make its reliability an open question |

Two runs of the first P-08 step failed for a harness reason (the benchmark's own session token, valid 30 minutes,
expired in a 36-minute step). The harness now takes a token per run; the two runs were repeated
(`p08-deck-rerun-of-runs-19-20/`); the failed originals stay in `LC-p08-deck.json`.

**Why P-07 and P-08 miss — measured causes, in order.**
1. **Bytes.** Time to usable follows megabytes transferred (≈ 0.8 s per MB at 10 Mbps, on top of ≈ 3 – 4 s for the
   application, the session check, the tilesets and the terrain). A tile costs about 1 kB per building on disk and
   about 0.43 kB on the wire with gzip (added in this continuation; without it the dense views would transfer about
   50 MB). 5 s at 10 Mbps leaves room for roughly 2 – 3 MB of tiles.
2. **Buildings pulled into a view.** The representative dense workload is 20,000 prisms (05 §4); the client draws
   34,000 – 49,000 at the three cores. Leaf tiles hold up to 5,000 buildings and a tile that only clips the view
   loads whole; every ancestor tile (1,000 buildings each) is drawn as well (additive refinement).
3. **Frame cost scales with those buildings**: about 1 million vertices in 28 draw calls, over MapLibre's terrain
   pass, on an integrated GPU.

**What would close the gap (engineering options, none applied — each changes the tile format or the tiling and
needs a rebuild and re-validation):** smaller leaf tiles and fewer buildings kept per parent; a compact tile
payload (no per-vertex normals, shared vertices, quantised positions, identifiers fetched on selection instead of
shipped with every tile); a coarser screen-space error for the first frame with refinement afterwards. The targets
were not changed.

### 11.7 Renderer evaluation — status: not decided

Same tiles, terrain tiles, API, session, network profile, viewport, field of view, start camera and camera path;
CesiumJS 1.148.1 with `maximumScreenSpaceError: 16`, the client with a 16 px budget (tables above).

- **Rendering.** CesiumJS ran the path at 20 FPS (P95 66.7 ms) against the client's 8.6 FPS — but it was drawing
  about 10,500 buildings where the client drew about 46,700 for the same camera (Cesium's own level-of-detail
  policies: dynamic and foveated screen-space error). Per building drawn the two are of the same order. Neither
  reaches 30 FPS here. 5 Cesium runs (5,824 frames), a comparison sample, not an acceptance sample.
- **Initial scene.** CesiumJS was not faster: P50 15.6 s over the nine locations (one observation each), and
  slower than the client where the client's view is small, because the engine itself is a 1.8 MB (gzip) download.
- **Memory.** Both well under 1.5 GB.
- **Integration cost** of CesiumJS is unchanged from §6: a second engine beside MapLibre for the 3D view.

Reading against the decision rule (keep deck.gl if it meets the LC budgets; consider CesiumJS only if it fails and
CesiumJS measurably does better): deck.gl **fails** the LC budgets as measured; CesiumJS **also fails** them, and
its frame-rate lead comes from drawing a quarter of the buildings, which the client can also be made to do. The
evidence therefore does not support adopting CesiumJS, and does not yet clear deck.gl. Recommendation (engineering,
not a decision): keep the integrated MapLibre + deck.gl client, fix the data-side causes of §11.6, and re-run this
comparison. A permanent renderer choice remains with the Project Owner.

### 11.8 Verification of the continuation

Tree: `45b19ef` + the uncommitted changes of this continuation (the list and a hash of the diff are in
`C/regression/tested-tree.txt`). After the campaign, on the otherwise idle machine, one job at a time:

| Requirement | Status | Command | Executed / passed / failed / skipped | Exit | Evidence |
|---|---|---|---|---:|---|
| Twin backend: tile builder, validator, elevation (E01 – E04), durable / resumable output, API delivery and access, identity contracts, PostgreSQL identity suites (M5 regression) | **PASS** | `ci/test-backend.sh twin` | 782 / 782 / 0 / 0 (floor 782); the M3 validator, downloader and rainfall unit steps before it pass | 0 | `C/regression/test-backend-twin.console` |
| Web client: unit tests, TypeScript build, production build | **PASS** | `ci/test-frontend.sh insar-frontend` | 110 / 110 / 0 / 0 (floor 110) | 0 | `C/regression/test-frontend-insar.console` |
| Browser, real twin API and database: the 2D identity workbench (14 tests — the 2D regression) and the 3D view (7 tests, incl. M6-E03 and M6-E04) | **PASS** | `ci/test-twin-e2e.sh` | 21 / 21 / 0 / 0, all first time (floor 21) | 0 | `C/regression/test-twin-e2e.console` |
| Security and static gates: secrets, dependency advisories (10 locks, 0 advisories), bandit and ruff ratchets (no file gained a finding), nosec audit, configuration, workflows | **PASS** | `ci/security.sh` | 24 steps, all pass | 0 | `C/regression/security.console` |
| Elevation defects reproduced before, absent after | **PASS** | `C/elevation/repro-*.txt` | — | — | `C/elevation/` |
| Full build, deep validation, M4 reconciliation | **PASS** | `dev/m6/full-build.sh` | 0 findings | 0 | `C/full-build/` |
| Independent standards validation of the full output | **PASS** | `npx 3d-tiles-validator` | 0 errors, 0 warnings | 0 | `C/standards/` |
| Performance campaign | measured | `dev/bench/twin/m6/run-profile.sh LC …` | §11.6 | 0 | `dev/bench/results/twin/m6/lc-2026-12-03/` |

Not run in this continuation: the Weespas, Commerce, InSAR-backend and mobility suites, the Weespas frontend, the
cross-service tier and `e2e-pr` (no file of theirs was changed); `twin3d.pilot.cjs` on the full output (the
campaign exercised the same view on the full output with the real GPU instead); the SC profile (BLOCKED).

First attempts that failed, kept in the evidence: the first focused run of the 3D browser spec
(`C/e2e-3d-focused.attempt1-fallback-at-zero-buried/`) — a building with no surface value in a tile where no
building had one was drawn at 0 m, under the terrain; the drawing fallback was changed to the nearest surface value
of the grid. Runs 19 – 20 of the first P-08 step (the bench's token; §11.6).

### 11.9 What changed in the items of §9

| Item of §9 | Now |
|---|---|
| Full three-county output does not exist yet | **exists and is validated** (§11.3 – §11.4) |
| P-07 – P-10; renderer decision — NOT RUN | **measured** on an LC-like machine (§11.6); SC BLOCKED; renderer not decided (§11.7) |
| Vertical datum | unchanged; now stated in manifest, API and client (§11.2) |
| `identity-map` command line | unchanged: NOT VERIFIED (CLI wrapper only) |
| Rural stratum thin in the pilot | covered by the full output; three rural locations measured |
| Buildings not occluded by terrain; nothing below map zoom 9 | unchanged |
| No real building has a `wsp_id` | unchanged — owner decisions D-1 / D-2 |

New open items: P-07 and P-08 miss their approved targets (§11.6) — the outstanding engineering blocker of M6;
12 of 200 scripted clicks produced no selection (not diagnosed); the benchmark shows a browser window on the
desktop (only a headed browser reaches the GPU under WSL).

## 12. Hardening and acceptance closure of 2026-12-03 / 04 — selection, vertical datum, performance

Start: `main` = `origin/main` = `33784ba834937d866d374f1d0fcd5cff8e35bab6`, clean. Everything below is in the working
tree, **unstaged and uncommitted**; no Git history was changed. This section is the current state of the items it
names; §11 is kept as written and is the record of the state before. Evidence: `H` =
`~/.local/share/pe-evidence/m6-hardening-2026-12-03/` (outside the repository), `R` =
[`dev/bench/results/twin/m6/hardening-2026-12-03/`](../../dev/bench/results/twin/m6/hardening-2026-12-03/).

Not changed, and not reopened: D-1 – D-4 (D-3 deferred), ADR-0011, the M4 / M5.1 import and its evidence and
databases, identity and licensing policy, the P-07 – P-09 targets, P-10's exploratory status, the open renderer
question. No identity was assigned.

### 12.1 Workstream A — the 12 of 200 scripted selections that failed

| | |
|---|---|
| Initial observation | §11.6: "12 of the 200 clicks produced no selection … not diagnosed" (`lc-2026-12-03/LC-p10-deck.json`) |
| Reproduction | the same tree, tiles, seed and procedure, with every attempt recorded (`R/baseline-33784ba-xvfb/LC-clicks-deck.json`): **200 attempts, 188 selected, 12 failed** — the same count |
| What the 12 have in common | the pick at the **exact pixel** that was then clicked returned **no building** (12 of 12); the panel stayed "no building" (12 of 12); the element under the pointer was the map canvas (12 of 12) — no control, no overlay in the way. Of the 188 that succeeded, 188 had a building at the exact pixel. No failure has a building under the pointer; no success lacks one |
| Root cause | **the harness.** It chose a target with a pick that tolerates a one-pixel miss (`pickObject` radius 1) and then clicked that pixel. On the edge of a building the tolerant pick names the building next to the pixel; the click, which picks the exact pixel, correctly finds none there. Not a race, not a tile-loading or camera-motion state, not terrain occlusion, not a dropped pointer event: each of those would leave a building under the pointer |
| Classification | application selection: **VERIFIED WORKING**. Harness (`dev/bench/twin/m6/bench.cjs`, P-10 target choice): **CONFIRMED DEFECT**, corrected |
| Correction | P-10 targets are pixels whose exact pick (radius 0 — what a click does) is a building; `--pick-radius 1` reproduces the earlier behaviour. The client was not changed for this |
| Regression test | browser test "selection: a click selects exactly what is under the pointer — a building, or nothing beside it" (`twin/e2e/twin3d.e2e.cjs`): finds the pixel beside a building that the old harness would have clicked, shows that a click there selects nothing and releases a selection, that the building's own pixel selects it, and that at 40 seeded positions what the exact pixel holds is what the click selects — every time, both ways |
| After | corrected harness, same tiles as the baseline: 60 of 60 (smoke). Full output, format /3: **200 selected of 200 attempts, 0 failed** (P-10 step), and 200 of 200 in the diagnostic repeat (§12.5). No threshold was introduced: P-10 stays exploratory |

A second harness property found on the way, of the same kind: the 3D browser tests located a building by the mean of
its vertices, which can lie outside an L-shaped footprint or in a courtyard, and picked "the" candidate among
fixture footprints that overlap one another. The hook now reports a point on the building's largest roof triangle,
and the test stack chooses a candidate whose footprint touches no other.

### 12.2 Workstream B — vertical datum: measured, assessed, not converted

**What is measured.** The EGM2008 geoid height N (height of the geoid above the WGS 84 ellipsoid; `h = H + N`) from
the NGA 2.5′ grid as distributed by PROJ (`us_nga_egm08_25.tif`, public domain), read over HTTP range requests for
the Kenya window only; bilinear at the places, grid statistics over each county extent (`H/vertical-datum/`: source
metadata, the extracted window with its SHA-256, the script, `geoid-separation.json`). Cross-check: EGM96 15′.

| | N (EGM2008) | within the county | largest gradient | EGM2008 − EGM96 |
|---|---:|---|---:|---|
| Nairobi CBD | **−16.05 m** | −16.20 … −15.34 m (0.85 m) | 0.035 m / km | −0.27 … +0.69 m |
| Mombasa Island | **−29.20 m** | −30.39 … −27.78 m (2.61 m) | 0.083 m / km | −0.34 … +0.29 m |
| Nakuru town | **−14.02 m** | −15.65 … −12.30 m (3.34 m) | 0.071 m / km | −0.35 … +0.76 m |

So: every height in the tiles and the terrain is **12.3 – 30.4 m above** the true WGS 84 ellipsoidal height (N is
negative here: the geoid lies below the ellipsoid, and the orthometric number is written where the ellipsoidal one
belongs). The offset differs by 18.1 m between the counties, by up to 3.3 m inside one, and by at most 0.17 m across
a 2 km tile. One constant for all counties would be wrong by up to 9 m; one constant per county by 0.7 – 1.7 m; a
value per building (bilinear in the grid) is exact to the grid's own accuracy and no harder to compute.

**What it affects.** Nothing inside this client: buildings and terrain carry the same convention and agree with each
other (measured: §5.2, §11.5), and the panel shows the surface elevation as the orthometric number it is. It
affects **combining** this output with anything in true ellipsoidal heights — a global terrain or imagery globe
(CesiumJS world terrain), GNSS positions, other 3D Tiles datasets, geocoded InSAR heights: the twin's buildings would
stand 12 – 30 m above them.

**What a correction would take** (not done):

| Item | Change | Cost |
|---|---|---|
| Geoid grid | a new build input: the Kenya window of EGM2008 2.5′ (a few kB; public domain) — a data acquisition, to be entered in the source catalogue (03) with its checksum | small |
| Building tiles | vertex heights and tile regions `+ N` at each building (one value per building, so prisms stay level); `base_elevation_m` stays the **orthometric** surface value as sampled — never discarded — and the separation applied is recorded (per building or per tile) and stated in the manifest; format version raised | builder + validator + tests; rebuild 8 min, validate 4 min |
| Terrain | the Terrarium pyramid must carry the same heights as the buildings, so it has to be re-encoded with `+ N`. Its **generator's source was lost on 2026-12-03** (only the verifier exists): it has to be rewritten and the new pyramid verified against GLO-30 | the largest item: about a day |
| Elevation grids of the builder | unchanged (orthometric); N is applied on top | none |
| API, client | the scene description's `vertical_reference`; the client keeps showing orthometric elevation in the panel; no rendering change | small |
| Verification | browser tests of building-on-terrain agreement again; both renderer paths; CesiumGS validator | half a day |

**What the requirements say.** 02 §6 fixes the project's height convention as "EGM2008 orthometric … ellipsoidal
heights converted on ingest"; 02's renderer table lists "globe / ellipsoid precision" as "not a requirement"; the
owner's approval of ADR-0011 asks for terrain "keeping its source and vertical reference". OGC 3D Tiles defines
heights above the WGS 84 ellipsoid. No owner-approved requirement mandates the conversion, and one of them reads
against it — so **nothing was converted**, the vertical-reference policy is unchanged, and every original
orthometric value is where it was.

**Technical recommendation.** Convert at build time, per building, from a pinned EGM2008 grid, keeping the
orthometric value as the stated elevation and recording the separation — but only when the twin is first combined
with ellipsoidal data; until then the present, documented convention is consistent and costs nothing.

> **Decision requested from the Project Owner (M6-VD-1).** Should the M6 3D output be converted from EGM2008
> orthometric heights to WGS 84 ellipsoidal heights (a 12 – 30 m shift, building tiles and terrain together, with
> the EGM2008 grid acquired as a catalogued input and the terrain generator rewritten), or does it stay in the
> project's orthometric convention with the limitation stated as it is now? Until decided: unchanged.

### 12.3 Workstream C — why P-07 and P-08 failed, and what was changed

All measurements of this section were taken with the browser on a **virtual display** (§12.6): no window.
Baseline on that rig, tree `33784ba`, format /2 (`R/baseline-33784ba-xvfb/`): P-07 P75 15.8 s, P95 22.0 s (18
observations); P-08 10 FPS median, P95 216.7 ms (3 runs) — the same as §11.6 measured on the desktop display.

**P-07, diagnosed** (request timeline of a first load of the Nairobi core, LC link, `R/…/LC-timeline-deck.json`):

| Finding | Measured | Classification |
|---|---|---|
| Building tiles are the load: 28 requests, 20.5 MB compressed, occupying 4.6 s → 21.7 s on a link that gives ~1.2 MB/s | 310 – 446 B per building compressed | CONFIRMED |
| About half of those tiles are **ancestors**: with additive refinement a view loads every tile above the ones it shows, 1,000 buildings each, most of them outside the view | 14 of 28 tiles | CONFIRMED DEFECT of the tiling for this target |
| The tiles' geometric error overstated what a tile leaves out (ground diagonal ÷ 20, a number unrelated to what is left out; the largest building a tile of the last inner level of Nairobi leaves out is 17 – 40 m across), so a view was refined to full detail to its far edge | on the same format /3 tiles: 32 tiles / 4.8 MB with the old error, 18 tiles / 2.8 MB with the corrected one | CONFIRMED DEFECT |
| The first tile request went out 4.6 s after navigation: the chain root tileset → county tileset (189 kB) → tiles only started after the map and its WebGL contexts were set up (1.3 – 1.6 s of main-thread work during which an arrived tileset could not ask for the next thing) | 4.6 s | CONFIRMED DEFECT of the client |
| Terrain is requested only by the finished map; at a place with few buildings it is the last thing to arrive | rural: tiles done at 2.5 s, terrain at 4.1 s | CONFIRMED |
| Geometry dominates a tile's bytes (positions 55%, indices 30%), metadata is 40 B per building | per-column breakdown | measured |

**P-08, diagnosed** (`fpsprobe`, `cpuprofile`, `gputrace`, `layercost` diagnostics in `R/diagnostics/`):

| Finding | Measured | Classification |
|---|---|---|
| The frame cost is the **terrain**, not the buildings: with terrain off the same buildings draw at 30 FPS; with terrain on, 10 FPS; a terrain mesh of 32 × 32 instead of MapLibre's 128 × 128 per tile gives 20 FPS | fpsprobe | CONFIRMED — a property of MapLibre's terrain on this GPU path |
| The client read the GPU back every frame: `map.unproject` × 4 and `getBounds` (the view's corners) are a pixel read-back each when terrain is on | 22 s of a 30 s path blocked in `readPixels` when put back for the test | CONFIRMED DEFECT |
| A tile that left the selection and came back (every turn of an orbit) had its GPU buffers destroyed and uploaded again | 12 buffer creations per layer; a new layer costs the GPU process 0.3 – 0.5 s here | CONFIRMED DEFECT |
| On this rig the browser's GPU process is CPU-bound (≈ 2 cores busy; `MakeCurrent` — finishing the previous context's work — is 80% of its main thread); an **empty** MapLibre map reaches 30 FPS / P95 66.7 ms | gputrace, fpsprobe | **environment limit**: P-08's 30 FPS / 33.3 ms cannot be reached here by any client |

**Changes** (all preserve OGC 3D Tiles 1.1 / glTF 2.0, the identity and API contracts, geometry, the elevation
semantics of §11.2, access control, and both renderer paths):

| Change | Where | Effect |
|---|---|---|
| Format `pe-m6-lod1-tileset/3`: refinement by **replacement** (leaves hold every building once; an inner tile shows the 500 largest of its area and is replaced by its children), leaves of ≤ 1,500 | `twin/tiles3d` (`quadtree.py`, `tileset.py`, `builder.py`) | a view loads what it shows, no ancestors |
| Geometric error = the size of the largest building a tile leaves out (3D Tiles' own definition of the error of drawing a tile instead of its children) | `tileset.py` | the far part of a view stays at the level the screen can show: 18 tiles instead of 32 for the Nairobi core |
| Shared vertices (two per footprint corner), no stored normals — a flat face is lit from its winding, as glTF defines | `mesh.py`, `glb.py`; client `mesh.ts`; validator: orientation from the mesh itself | 2.78 GB instead of 4.50 GB for the same 4,563,860 buildings |
| County tree cut into external subtree tilesets (≤ 150 tiles each) | `tileset.py`, API route, client | 11 kB + the 1 – 5 subtrees of the view (12 – 23 kB each) instead of 189 kB |
| The tile stream starts with the scene description, before the map exists, from a camera computed from the view's own numbers; the map is set up once the first view's tiles are asked for (2.5 s at most) | `sceneStream.ts`, `tileStream.ts` (`primed`), `Twin3DView.tsx` | first tile request at 2.1 s instead of 4.6 s |
| The three terrain tiles the first view is certain to need are requested with the scene and handed to the map when it asks | `terrainPrefetch.ts` | terrain no longer waits for the map |
| Camera and visible ground from pure geometry (`viewGeometry`), no GPU read-back | `geodesy.ts`, `Twin3DMap.tsx` | no `readPixels` per frame |
| A layer per tile **held**, switched on and off; a loaded parent stays on screen until the tiles that replace it have arrived | `Twin3DMap.tsx`, `tileStream.ts` | no re-upload in an orbit; zooming in does not blank the scene |
| The 3D view's chunk is requested while the session is verified | `App.tsx` | one round trip less |

What was deliberately **not** done: thresholds, sample sizes and the definition of "usable" are unchanged; terrain was
not simplified or removed (it is part of P-07's "terrain + buildings" and of the approved architecture); no
renderer was selected or favoured; `error_scale` stays 1 (a larger value would hide more buildings in the distance
to gain load time — a product decision, not an optimisation).

### 12.4 The full output in format /3

`~/.local/share/pe-m6-tiles/m4run-315a9a014dfc261d-lod1-v3-format3` (new directory; `…-lod1-v2` is kept as history).

| | Format /2 (2026-12-03) | Format /3 (2026-12-04) |
|---|---:|---:|
| Buildings (each exactly once) | 4,563,860 | 4,563,860 — 481,293 / 1,552,454 / 2,530,113 (Mombasa / Nairobi / Nakuru) |
| Tiles | 2,712 | 9,831: 7,326 leaves + 2,505 inner (which repeat 1,252,500 of the buildings) |
| Tileset files | 4 | 166 (root, 3 counties, 162 subtrees) |
| Bytes | 4,501,309,096 | 2,779,535,380 |
| Largest tile | ≤ 5,000 buildings | ≤ 1,500 buildings |
| Not extruded / without surface elevation | 0 / 0 | 0 / 0 |
| Build (4 workers) / peak RSS | — | 7 min 34 s / 3.3 GB |
| Project validator, `--deep --inventory` | 0 findings | **0 findings** (3 min 33 s) |
| CesiumGS `3d-tiles-validator` 0.6.1 | 0 errors, 0 warnings | **0 errors, 0 warnings** (informational notes only: the two metadata extensions are not checked by that validator; "object may be unused") |

Manifest SHA-256 `8d114dc033985bef419af0c65ef1bdddc49b4e75f8934265884a06325b60976a`; evidence `H/full-build-format3/`.
Identity scope `none` (every building a candidate), distribution `internal_engineering_only`: unchanged.

### 12.5 Results against the approved targets

Environment: as §11.6 (one i7-8665U laptop, WSL2, Intel UHD 620 through Mesa's D3D12 translation, Chromium 156,
1366 × 768, LC network by `tc netem`, production build, server on the same machine) — with the browser on a virtual
display. It is **not** the reference environment: SRV-REF does not exist here, the SC profile is **BLOCKED**, and
the GPU path is a stated confound for P-08. Tree `33784ba` + the uncommitted changes of this section; output of
§12.4; thresholds, sample sizes and procedures unchanged. Results: `R/lc-format3/`.

**P-07 — initial useful 3D scene (twin client).** 100 observations, 0 failed, cold cache, nine locations in rotation.

| | P50 | P75 | P95 | P99 | min | max |
|---|---:|---:|---:|---:|---:|---:|
| Target (approved) | | **≤ 5 s** | **≤ 8 s** | | | |
| Before — §11.6, format /2, n = 100 | 10.7 s | 16.8 s | 21.8 s | 22.8 s | 6.1 s | 36.2 s |
| Baseline re-measured for this work — tree `33784ba`, format /2, virtual display, n = 18 | 10.0 s | 15.8 s | 22.0 s | | 6.7 s | 22.0 s |
| **After — format /3, n = 100** | **5.8 s** | **6.6 s** (95% CI 6.2 – 7.1) | **8.8 s** (95% CI 8.0 – 9.0) | 9.3 s | 3.7 s | 10.4 s |

| Median by location (before → after) | dense core | peri-urban | rural |
|---|---:|---:|---:|
| Nairobi | 21.4 → **8.3 s** | 13.2 → **6.3 s** | 7.7 → **4.8 s** |
| Mombasa | 19.9 → **6.2 s** | 9.3 → **4.8 s** | 6.5 → **4.4 s** |
| Nakuru | 15.9 → **6.2 s** | 10.4 → **5.9 s** | 9.2 → **5.2 s** |

Transferred for the Nairobi core: 22.0 MB → **4.2 MB** (28 → 18 tiles; 48,961 → 9,730 buildings drawn — the view's
far field is now at the level of detail its distance allows); median over all locations 7.9 → 2.2 MB.
**Status: FAIL as measured on LC** — P75 6.6 s against 5 s, P95 8.8 s against 8 s — improved 2.5-fold. What is left
is the link: after the first second (the application bundle) a dense view still needs 2.8 MB of tiles and 0.7 MB of
terrain over a link that delivers ~0.7 – 1.0 MB/s with its 1% loss, and the first tile request cannot go out before
~2.1 s (bundle, session check, scene description, three tileset files). SC: **BLOCKED**. Reference environment:
**NOT VERIFIED**. The rig's CPU probe during the step: median 1.8 × the fastest sample, 39% of samples 2 × slower —
the machine was loaded (by the measurement itself and by what else ran on it); the same view measured 7.4 – 8.0 s on
the calmer machine an hour earlier and 8.3 s here.

**P-08 — 3D rendering, and P-09 — browser memory (twin client).** 20 runs of the scripted 60 s path at the Nairobi
core, 0 failed.

| | Median | P95 frame | P99 frame | Frames | Tab memory, P95 of run peaks |
|---|---:|---:|---:|---:|---:|
| Target (approved) | **≥ 30 FPS** | **≤ 33.3 ms** | | ≥ 30,000 | **≤ 1,500 MB** |
| Before — §11.6, format /2, 20 runs | 8.6 FPS (116.7 ms) | 233.5 ms | 383.5 ms | 8,504 | 856 MB (1,345 MB with the GPU process) |
| Baseline re-measured — `33784ba`, virtual display, 3 runs | 10 FPS (100 ms) | 216.7 ms | 383.3 ms | 1,385 | 844 MB |
| **After — format /3, 20 runs** | **15 FPS (66.7 ms)** | **116.7 ms** | 200 ms | 15,125 | **426 MB** (802 MB with the GPU process) |

Every one of the 20 runs: 15 FPS median, P95 100 – 117 ms; 6 frames of 15,125 longer than 400 ms.
**P-08 status: FAIL as measured on LC** (15 FPS against 30; 116.7 ms against 33.3 ms; 15,125 frames, short of the
30,000 the procedure asks for because the frame rate is half the target) — 1.7 × the frame rate and half the P95
frame time of before. **On this rig the target cannot be verified for any client:** an empty MapLibre map reaches
30 FPS with P95 66.7 ms, and the scene without terrain 30 FPS with P95 33 – 50 ms; with MapLibre's terrain on, the
frame cost is the terrain (a 32 × 32 terrain mesh instead of 128 × 128 gives 30 FPS / 50 ms on the same scene:
`R/lc-format3/LC-fpsprobe-deck.json`). The CPU probe during the step (median 2.7 × the fastest sample) shows a
saturated machine — the browser's GPU process alone keeps two cores busy. Reference environment: **NOT VERIFIED**.
**P-09 status: within target as measured** (426 MB against 1,500 MB); reference environment **NOT VERIFIED**.

**P-10 — selection response (exploratory; no threshold).** 200 clicks: **200 selected, 0 failed** (before: 188 of
200, §12.1). P50 103 ms, P75 122 ms, P95 144 ms, P99 167 ms (before: P95 225 ms). The diagnostic repeat with every
attempt recorded: 200 of 200 (`LC-clicks-deck.json`).

**CesiumJS 1.148.1 on the same tiles, terrain, network and path** (comparison renderer; its own sample sizes; not a
selection and not a recommendation): it reads format /3 — replacement refinement, external subtree tilesets, no
normals, the optional `building_ref` — without any change beyond the bench page's property fallback.

| | Before (format /2) | After (format /3) |
|---|---|---|
| P-07 | n = 9: P75 19.6 s, P95 28.9 s | n = 27: P50 13.7 s, P75 15.7 s, P95 19.9 s |
| P-08 | 5 runs: 20 FPS, P95 66.7 ms | 5 runs, 7,840 frames: 30 FPS, P95 50.0 ms |
| Tab memory, P95 of run peaks | 680 MB | 634 MB |

Neither renderer meets both approved targets on this machine. The renderer question stays as §11.7 leaves it.

### 12.6 The benchmark rig: no window, and how steady it is

- **No browser window.** Every measurement of this section ran a headed Chromium on a virtual display (`xvfb-run`,
  one display per step). WebGL reports the real GPU (`ANGLE … D3D12 … Intel UHD Graphics 620`), nothing is drawn on
  the desktop, and the browser, its temporary profile and the display end with the step. The browser tests of the
  CI suites run headless as before. The desktop display is now an opt-in (`PE_BENCH_DISPLAY=desktop`).
- **The window left by the previous campaign** (§11.9) could not be closed from here: this session runs in its own
  process namespace, sees no browser process and no X client other than the compositor, and cannot run Windows
  commands. If that window is still on the desktop it has to be closed by hand, once; no process of this work
  created one.
- **Steadiness.** This laptop's CPU speed is not constant: a fixed loop took 0.9 s and 9 s within one minute at
  idle on 2026-12-03 (thermal throttling, and other work on the machine — a second process wrote a 4.3 GB tile
  output `…-lod1-v3` between 23:12 and 23:32 while this work was measuring). Frame-time runs taken then showed 4 – 12 s
  stalls that a rerun on the calm machine did not have; an hour of diagnosis went into them before the cause was
  seen. Every result now records `environment.rig_cpu_steadiness` (a fixed CPU loop timed twice a second during the
  measurement), and the tables of §12.5 quote it.

### 12.7 Verification

Tree: `33784ba` + the uncommitted changes of this section (list and hash: `H/regression/tested-tree.txt`). Run one
job at a time, after the campaign. Browser tests headless; the campaign on the virtual display; no browser, display
or stack process was left running after any of them (checked after each).

| Requirement | Status | Command | Executed / passed / failed / skipped | Exit | Evidence |
|---|---|---|---|---:|---|
| Twin backend: tile builder and validator in format /3 (replacement tiling, geometric error, subtree tilesets, shared-vertex mesh, orientation without normals), elevation E01 – E04, durable / resumable output, API delivery and access incl. subtree tilesets, identity contracts, PostgreSQL identity suites (M5 regression) | **PASS** | `ci/test-backend.sh twin` | 787 / 787 / 0 / 0 (floor was 782, raised to 787); the M3 validator, downloader and rainfall unit steps before it pass | 0 | `H/regression/test-backend-twin.console` |
| Web client: unit tests, TypeScript build, production build | **PASS** | `ci/test-frontend.sh insar-frontend` | 130 / 130 / 0 / 0 (floor was 110, raised to 130) | 0 | `H/regression/test-frontend-insar.console` |
| Browser, real twin API and database, headless: the 2D identity workbench (14 tests — the 2D regression) and the 3D view (8 tests: the 7 of §11.8 on format /3, and the selection regression of §12.1) | **PASS** | `ci/test-twin-e2e.sh` | 22 / 22 / 0 / 0, all first time (floor was 21, raised to 22) | 0 | `H/regression/test-twin-e2e.console` |
| Security and static gates: secrets (history and working tree), dependency advisories (10 locks, 0 advisories), bandit and ruff ratchets (no file gained a finding), nosec audit, configuration, workflows | **PASS** | `ci/security.sh` | 24 steps, all pass | 0 | `H/regression/security.console` |
| Full build in format /3, deep validation, M4 reconciliation | **PASS** | `dev/m6/full-build.sh` | 4,563,860 / 4,563,860 drawn; 0 findings | 0 | `H/full-build-format3/` |
| Independent standards validation of the full output | **PASS** | `npx 3d-tiles-validator` | 0 errors, 0 warnings | 0 | `H/full-build-format3/3d-tiles-validator-report.json` |
| Selection reliability (Workstream A) | **PASS** (finding closed: harness) | baseline `clicks`; campaign `p10-deck`, `clicks-deck`; browser regression test | 188 / 200 reproduced before; 200 / 200 and 200 / 200 after; 40 / 40 in the browser test | 0 | `R/baseline-33784ba-xvfb/`, `R/lc-format3/` |
| Vertical datum (Workstream B) | **measured; owner decision M6-VD-1** | `H/vertical-datum/measure_geoid.py` | — | — | `H/vertical-datum/` |
| P-07 | **FAIL** as measured on LC (P75 6.6 s, P95 8.8 s); SC **BLOCKED**; reference environment **NOT VERIFIED** | `run-profile.sh LC … p07-deck` | 100 / 100 observations | 0 | `R/lc-format3/LC-p07-deck.json` |
| P-08 | **FAIL** as measured on LC (15 FPS, P95 116.7 ms); not verifiable on this rig; reference environment **NOT VERIFIED** | `… p08-deck` | 20 / 20 runs | 0 | `R/lc-format3/LC-p08-deck.json` |
| P-09 | within target as measured (426 MB); reference environment **NOT VERIFIED** | same runs | 20 / 20 | 0 | same |
| P-10 (exploratory) | measured: 200 / 200, P95 144 ms | `… p10-deck` | 200 clicks | 0 | `R/lc-format3/LC-p10-deck.json` |
| Both renderer paths preserved | **PASS** (CesiumJS reads and draws format /3; measured, not selected) | `… p07-cesium p08-cesium` | 27 observations, 5 runs | 0 | `R/lc-format3/LC-p0{7,8}-cesium.json` |

**NOT RUN** in this work: the Weespas, Commerce, InSAR-backend and mobility suites, the Weespas frontend, the
cross-service tier and `e2e-pr` (no file of theirs was changed); `twin3d.pilot.cjs` (the campaign exercised the
same view on the full output); the SC profile (**BLOCKED**); the M4 / M5.1 full-scale import (completed earlier; not
repeated, its evidence and databases untouched).

Attempts that failed on the way, and why (kept where they produced evidence): the first benchmark of format /3
stopped at the client build (a test still used the removed normals); frame-time runs on a throttled machine
(`R/diagnostics/10-*`); the first browser run on format /3 saw 3 buildings where it expected more — the fixture's
far tiles were, correctly, not refined at that distance (the test stack now refines them); a candidate picked by a
test was under another building's roof (overlapping fixture footprints; the stack now chooses one that stands
alone); the terrain prefetch was cleared before use by an effect cleanup (found in the request timeline: 9 terrain
requests instead of 6; corrected).

### 12.8 Open items after this section

| Item | State |
|---|---|
| P-07, P-08 on the reference environment (SRV-REF, LC and SC hardware, native GPU) | **NOT VERIFIED** — the environment does not exist here; SC **BLOCKED** as before |
| Vertical datum | **owner decision M6-VD-1** (§12.2); unchanged meanwhile |
| Renderer (ADR-0007) | not decided, not favoured; CesiumJS reads format /3 unchanged (§12.5) |
| Further load-time gains, measured but not built — each changes the tile format again | `KHR_mesh_quantization` (16-bit positions: positions are 55% of a tile; estimated −25 … −30% of the bytes), 16-bit indices where a tile has < 65,536 vertices (−8 … −10%); a coarser far field (`error_scale`) is a product decision. **IMPROVEMENT OPPORTUNITY** |
| Terrain frame cost in MapLibre (128 × 128 mesh per terrain tile, three passes per frame) | the dominant frame cost with terrain on; MapLibre exposes no setting for it. **IMPROVEMENT OPPORTUNITY** — belongs to the renderer evaluation |
| The terrain pyramid's generator | still lost (only the verifier exists); needed only if terrain is regenerated (M6-VD-1) |
| `identity-map` command line | unchanged: NOT VERIFIED (CLI wrapper only) |
| No real building has a `wsp_id` | unchanged — owner decisions D-1 / D-2 |

## 13. Vertical datum corrected (2026-12-04) — format /4, terrain /2

Start: `main` = `origin/main` = `4a6a926` (the owner's commit of the §12 work, subject "Harden 4 M6 digital twin and
correct vertical datum" — that commit *measured* the datum offset; it did not correct it), clean working tree. All of
this section is in the working tree, **unstaged and uncommitted**. §12 and earlier sections are kept as written; this
section is the current state of the vertical reference. Evidence: `V` =
`~/.local/share/pe-evidence/m6-vertical-datum-2026-12-04-s804e651c/` (outside the repository).

**Owner approval (2026-12-04), as given:** keep the EGM2008 orthometric source elevations and their provenance;
convert every exported scene position that requires an ellipsoidal height, h = H + N, with N evaluated at the
position (never one constant). This answers M6-VD-1 (§12.2).

### 13.1 Root cause, confirmed in the code

The M3 Copernicus GLO-30 DSM gives EGM2008 orthometric heights (its manifest and every elevation grid say so:
`"vertical_datum": "EGM2008 orthometric height, metres (as delivered)"`). The builder sampled them and passed them,
unchanged, to `geodesy.geodetic_to_ecef` (vertices), `enu_to_ecef_matrix` (tile origins) and `geodesy.region`
(bounding heights) — all of which take a height above the WGS 84 ellipsoid. The terrain tiles carried the same
orthometric values, which MapLibre and CesiumJS draw as ellipsoidal heights. Result (§12.2): the whole scene 12.3 –
30.4 m too high, consistently, so buildings and terrain agreed with each other but not with the ellipsoid. Every call
site was audited: the four places above, the client's flattening (`mesh.ts`: removes the drawn base when there is no
terrain), the test hook's ground comparison, and the validator's foot rule. Nothing else turns a source height into a
scene position.

**The terrain generator.** §12.2 said the program that made `terrain-v1` was lost. Checked again: it is in no file of
the repository, in none of its 91 revisions, in none of the earlier M6 workspaces (`~/.local/share/pe-m6/*`, the
rebuild workspace) and in no evidence directory; what exists is its output, whose manifest records its inputs' hashes
and method ("bilinear from the 1 arc-second grid", GDAL 3.4.1), and the verifier. Confirmed: lost. The correction
therefore converts the verified `terrain-v1` tiles pixel by pixel instead of regenerating them (13.3).

### 13.2 The geoid model and the service

| | |
|---|---|
| Model | EGM2008, 2.5′ grid `us_nga_egm08_25.tif` (PROJ-data; NGA EGM2008 gridded by GeographicLib); 8 640 × 4 321 nodes, node-registered (`AREA_OR_POINT=Point`), Float32, metres; "WGS 84 (EPSG:4979) to EGM2008 height (EPSG:3855)" |
| Source verified | downloaded from `https://cdn.proj.org/us_nga_egm08_25.tif` to `~/.local/share/pe-m6-geoid/egm2008-25-v1/source/`; SHA-256 `4191d471eefebf24091b56dbc604353cb3b8cf8cc70e448bb9ae56a272bef17a` = PROJ CDN `files.geojson` (kept beside it) |
| Licence | **Public Domain** — PROJ-data `us_nga/us_nga_README.txt` (kept beside it) |
| What the build reads | a window 33 – 43° E, 6° S – 3° N (241 × 217 nodes; covers every county and every terrain tile), extracted node-for-node by `python -m PE.twin.tiles3d geoid-prepare` (GDAL `gdal_translate -srcwin`, no resampling) into `…/egm2008-25-v1/window/egm2008.{npy,json}`; array SHA-256 `1812c91965c7af8796881c3e232c1b641e3d682a289fa366a260ec3fd12f4b0e`, recorded with the source hash, licence and window in every manifest it is used for. Offline and deterministic. Not in Git (a generated asset) |
| Interpolation | bilinear between the four surrounding nodes — PROJ `vgridshift`'s method for this grid; a node of zero weight does not contribute (a point on a node or an edge does not need its missing neighbours) |
| Refusals | a point outside the window, a non-finite coordinate, a non-finite node with positive weight, a grid whose hash, shape, model or values (outside −110 … +90 m) are wrong: each an error, **never N = 0** |
| Independent check | PROJ 8.2.1's own EPSG operation EGM2008 height → WGS 84 (EPSG:9518 → EPSG:4979, "Inverse of WGS 84 to EGM2008 height (1)" = `vgridshift +multiplier=1` on the same grid) at 24 337 points (20 000 random, every 7th node, edge midpoints, cell centres) over the window: largest difference **5.0 × 10⁻⁷ m** (`dev/m6/geoid-proj-comparison.py`; `V/geoid/proj-comparison.json`). Sign: H = 1 000 m at Nairobi CBD → h = 983.951 m |
| Values | N = −16.05 m Nairobi CBD, −29.20 m Mombasa Island, −14.02 m Nakuru town (as measured in §12.2) |

### 13.3 What changed

| Part | Change | Where |
|---|---|---|
| Geoid service | new: load / verify the window, `undulation(lon, lat)`, `ellipsoidal(H, lon, lat)`, provenance | `twin/tiles3d/geoid.py` |
| Buildings | N evaluated **per building** at its centroid; foot = drawn base + N − skirt, roof = drawn base + N + height (N added once, height unchanged); tile origin height = mean of (drawn base + N); bounding `z` from the same ellipsoidal values; `geoid_undulation_m` written per building; `base_elevation_m` / `drawn_base_m` unchanged (orthometric) | `builder.py`, `glb.py` (schema `pe_m6_lod1_building_4`) |
| Double conversion | the builder refuses elevation grids whose `vertical_datum` is not exactly the orthometric statement; the converter refuses terrain that is not `pe-m6-terrain/1` orthometric; the validator names "N applied twice" and "no N applied" | `builder.py`, `terrain_datum.py`, `validate.py` |
| Terrain | every Terrarium pixel: decode H, add N at the pixel's own centre, re-encode (1/256 m); source tiles untouched and listed by hash; county elevation grids copied unchanged (orthometric, the builder's input); new format `pe-m6-terrain/2`, manifest states both references, the model and its hash | `terrain_datum.py`, `png.py` (PNG codec, no image library needed), `terrain.py` |
| Validator | foot = drawn_base_m + geoid_undulation_m − skirt; with `--geoid`, every building's N against the model at the building (≤ 0.05 m) and the model's hash against the manifest | `validate.py` |
| API | serves only `pe-m6-terrain/2`; refuses to start when tiles and terrain were converted with different geoid models; the scene description states scene heights (ellipsoidal), source heights (orthometric), relation, model and hash | `twin/api/tiles3d.py`, `config.py` |
| Web client | reads format /4 only; without terrain removes drawn base + N exactly once; the panel keeps showing the orthometric elevation ("height above mean sea level"); the test hook reports N | `glb.ts`, `mesh.ts`, `identity.ts`, `Twin3DMap.tsx` |
| CesiumJS bench page | unchanged: it draws the tiles in ECEF and the API's terrain as heightmaps, both now ellipsoidal | — |
| Command line, script | `geoid-prepare`, `terrain-ellipsoidal`; `build --geoid` (required), `validate --geoid`; `dev/m6/full-build.sh` requires `PE_M6_GEOID` and `PE_M6_TERRAIN` (ellipsoidal) | `__main__.py`, `dev/m6/full-build.sh` |
| Fixtures | client fixtures regenerated in /4 with a SYNTHETIC geoid; a 4.8 kB excerpt of real EGM2008 nodes with PROJ's results for the tests | `dev/m6/make-frontend-tile-fixture.py`, `twin/tests/fixtures/egm2008-excerpt.json` |

ECEF / ENU / 3D Tiles: the conversion functions keep their contract (`geodetic_to_ecef(lon, lat, h)` with h
ellipsoidal); what changed is that every caller now passes an ellipsoidal h. Horizontal positions, the tile hierarchy,
refinement, geometric errors and tile membership are unchanged (the plan depends only on centroids and areas).

### 13.4 The corrected outputs

New directories; nothing earlier was changed (the format /2 and /3 outputs, `terrain-v1` and all their evidence are
kept as history). Names carry this session's suffix because a second process on this machine wrote outputs under the
generic names at the same time (`V/NOTE-shared-machine.md`); this session did not touch them.

| | Value |
|---|---|
| Terrain | `~/.local/share/pe-m6-tiles/terrain-v2-ellipsoidal-s804e651c` — `pe-m6-terrain/2`, 440 tiles (53.2 MB) converted from `terrain-v1` (its manifest SHA-256 `b8b70294…bb47c5`, verified against the 11 GLO-30 inputs first); N over all pixels −33.17 … −11.74 m; `terrain-verify --inputs`: 0 findings, 11 / 11 inputs; 13 min 24 s |
| Buildings | `~/.local/share/pe-m6-tiles/m4run-315a9a014dfc261d-lod1-v4-ellipsoidal-s804e651c` — `pe-m6-lod1-tileset/4`, builder 4.0.0: 4 563 860 buildings (481 293 / 1 552 454 / 2 530 113), 7 326 leaf tiles, 9 831 tiles, 166 tileset files, 2.81 GB; 11 min 46 s (4 workers, machine shared); manifest SHA-256 `ddeffce9…9d0ecd` |
| Same as /3 | buildings, tiles, tile membership, refinement, geometric errors, tileset structure, horizontal positions. Triangles 75 135 099 (+11 of 75.1 million): the tile origins are lower, so float32 rounding gives the mesh cleaning marginally different near-collinear vertices |
| Heights | county bounding heights lowered by the local N: Nairobi 1 459.08 → 1 442.92 m (−16.2), Nakuru 1 477.78 → 1 463.49 m (−14.3), Mombasa −3.00 → −32.70 m (−29.7) at the lowest foot |
| Project validator `--deep --inventory --geoid` | **0 findings**; every candidate reconciled with the M4 run; every building's N checked against the model; 7 min 49 s |
| CesiumGS `3d-tiles-validator` 0.6.1 | **0 errors, 0 warnings** (informational notes only: the two metadata extensions are not checked by that validator; "object may be unused") |
| Building ↔ terrain on real data (893 sampled buildings, three counties) | base − terrain under it: unchanged by the correction to ≤ 0.004 m per building (median 0.05 / 0.03 / 0.08 m, P95 |Δ| 2.2 / 2.8 / 1.5 m — the 1″ building grid against the zoom-12 terrain pixel, as before). Mixing the new buildings with the OLD terrain would put them N below the ground (median −16.06 / −29.04 / −13.81 m) — which the API now refuses (`V/full-build/alignment-real-data.json`) |

Evidence: `V/full-build/` (consoles with timings, `terrain-verify.json`, `validate-deep-inventory-geoid.json`,
`3d-tiles-validator-report.json`, manifests, `SHA256SUMS`), `V/geoid/proj-comparison.json`.

### 13.5 Verification

Tree: `4a6a926` + the uncommitted changes of this section. Browser tests headless; the benchmark on the virtual
display (no window); no browser, display or stack process was left running after any run (checked after each).

| Requirement | Status | Command | Executed / passed / failed / skipped | Exit | Evidence |
|---|---|---|---|---:|---|
| Geoid service equals an independent PROJ implementation of the same model | **PASS** | `dev/m6/geoid-proj-comparison.py` | 24 337 points, largest difference 5.0 × 10⁻⁷ m | 0 | `V/geoid/proj-comparison.json` |
| Twin backend: geoid service (vs PROJ on real nodes, sign, interpolation, refusals, model files), building conversion, double-conversion refusals, ellipsoidal frames and regions, validator diagnosis, terrain conversion and continuity, building ↔ terrain alignment, API terrain / geoid gates; every earlier M6 and M5 test | **PASS** | `ci/test-backend.sh twin` | 801 / 801 / 0 / 0 (floor 787 → 801) | 0 | `V/regression/test-backend-twin.console` |
| Web client: unit tests, TypeScript build, production build | **PASS** | `ci/test-frontend.sh insar-frontend` | 130 / 130 / 0 / 0 | 0 | `V/regression/test-frontend-insar.console` |
| Browser, real twin API and database, headless: 2D identity workbench (14) and 3D view (8, incl. ellipsoidal terrain and base) | **PASS** | `ci/test-twin-e2e.sh` | 22 / 22 / 0 / 0, all first time | 0 | `V/regression/test-twin-e2e.console` |
| Security and static gates | **PASS** (second run) | `ci/security.sh` | 24 steps; 0 advisories; bandit 198 (baseline 199), no pair worse; nosec audit passes | 0 | `V/regression/security.console` |
| Terrain: source verified, converted, converted output verified | **PASS** | `terrain-verify`, `terrain-ellipsoidal`, `terrain-verify` | 0 findings; 11 / 11 inputs | 0 | `V/full-build/terrain-*.console` |
| Full build, deep validation, M4 reconciliation, geoid check | **PASS** | `build --geoid`, `validate --deep --inventory --geoid` | 4 563 860 buildings; 0 findings | 0 | `V/full-build/` |
| Independent standards validation | **PASS** | `npx 3d-tiles-validator` | 0 errors, 0 warnings | 0 | `V/full-build/3d-tiles-validator-report.json` |
| Real-data building ↔ terrain alignment | **PASS** | `V/full-build/align.py` | 893 buildings; Δ ≤ 0.004 m | 0 | `V/full-build/alignment-real-data.json` |
| Both renderer paths on the corrected output | **PASS** | campaign `p07/p08-deck`, `p07/p08-cesium` | deck: 100 + 100 scenes usable and pickable, 20 runs; CesiumJS: 27 scenes, 5 runs; 0 failed | 0 | `dev/bench/results/twin/m6/vertical-datum-2026-12-04/` |

**Performance (P-07 – P-10), re-run because the terrain tiles and the tile bytes changed** (same machine, network
profile, procedure, sample sizes and thresholds as §12.5; results `dev/bench/results/twin/m6/vertical-datum-2026-12-04/`):

| | Target | §12.5 (format /3) | Format /4 — campaign | Format /4 — P-07 repeated | Status |
|---|---|---|---|---|---|
| P-07 P75 / P95 (n = 100) | ≤ 5 s / ≤ 8 s | 6.6 s / 8.8 s | 8.5 s / 13.7 s (P99 40.5 s) — **machine disturbed**: 13.6 % of CPU-probe samples > 4 × the fastest, one 5.9 s stall | **6.9 s / 8.7 s** (CI 6.6 – 7.4 / 8.2 – 10.4); probe: 4.1 % > 4 × | **FAIL** as measured on LC (unchanged from /3); SC **BLOCKED**; reference **NOT VERIFIED** |
| P-08 median / P95 (20 runs) | ≥ 30 FPS / ≤ 33.3 ms | 15 FPS / 116.7 ms | 15 FPS / 100 ms, 16 326 frames (< 30 000), probe 8.2 % > 4 × | — | **FAIL** as measured; not verifiable on this rig (§12.5); reference **NOT VERIFIED** |
| P-09 tab memory, P95 of run peaks | ≤ 1 500 MB | 426 MB | 411 MB (779 MB with the GPU process) | — | within target as measured; reference **NOT VERIFIED** |
| P-10 (exploratory) | none | 200 / 200, P95 144 ms | 200 / 200, P95 132 ms; clicks diagnostic 200 / 200 | — | exploratory |
| Transferred per first load (median) | — | 2.23 MB | 2.25 MB | — | unchanged |
| CesiumJS (comparison) | — | P-07 P75 15.7 s; P-08 30 FPS / 50 ms | P-07 P75 15.3 s; P-08 30 FPS / 50 ms | — | comparison only; no renderer selected |

The correction does not change what is loaded or drawn (same tiles, +4 bytes per building of metadata before
compression); the differences between the two P-07 runs of the same code are the machine's (the CPU probe), which is
why the step was repeated rather than reported from the disturbed run alone. Both runs are kept.

Attempts that failed on the way, kept where they left evidence: a terrain conversion stopped by this session because
its tile-list hash did not match what `terrain-verify` recomputes (defect found by the new test, fixed; its partial
output — written by this session minutes earlier — was removed, its empty console kept); a first run of the 3D browser
tests that timed out waiting for the test hook while the other process's full build loaded the machine (the rerun on
the calmer machine passed 8 / 8, and the full suite later 22 / 22); a first `ci/security.sh` that found six new
low-severity bandit pairs (`subprocess` in `geoid.prepare()` and the PROJ comparison script) — fixed by resolving the
tools to absolute paths and recording reasoned suppressions (`ci/security/nosec-inventory.json`), not by raising the
baseline.

### 13.6 Status after this section

| Item | Status |
|---|---|
| M6-VD-1 vertical datum | **corrected** (owner-approved) — buildings, terrain, frames, regions; source values preserved — see 13.5 |
| P-07, P-08 on the reference environment | unchanged: **NOT VERIFIED** (no reference environment); SC **BLOCKED**; as measured here, P-07 6.9 s / 8.7 s and P-08 15 FPS / 100 ms — both FAIL against the approved targets, unchanged by the correction |
| M6 acceptance as a whole | **not accepted** — P-07 / P-08 remain open |
| Renderer | not selected |
| The terrain generator | confirmed lost; not needed while terrain is converted from the verified `terrain-v1` |

## 14. P-07 / P-08 carry-forward (2026-12-04, M7 engineering) — delivery path, tile stream, terrain mesh

Start: `main` = `5310772` (the owner's commit of §13), clean tree. Everything of this section is in the working tree,
**unstaged and uncommitted**. §1 – §13 are kept as written. Targets, sample sizes, the benchmark profile, the
definition of "usable", the tile format (`pe-m6-lod1-tileset/4`), the terrain (`pe-m6-terrain/2`), the EGM2008
correction and both renderer paths are **unchanged**; no tileset was rebuilt; no renderer was selected. Evidence:
`P` = `~/.local/share/pe-evidence/m7-eng-2026-12-04-s0bde277a/m6perf/` (outside the repository).

### 14.1 The baseline, checked against the committed results

| | Committed result (read from the JSON, not from the text) | Environment it records |
|---|---|---|
| P-07, twin client | n = 100, 0 failed: P50 5.946 s, **P75 6.893 s, P95 8.747 s** (CI 6.6 – 7.4 / 8.2 – 10.4) — `vertical-datum-2026-12-04/lc-format4-p07-repeat/LC-p07-deck.json` | i7-8665U (4 cores / 8 threads), 7.6 GB, WSL2; headed Chromium 156 on a virtual display (Xvfb — no window), WebGL `ANGLE … D3D12 (Intel UHD Graphics 620)`; 1366 × 768; LC network by `tc netem` (10 / 2 Mbps, 100 ms RTT, 1 % loss); production build; server on the same machine (**DEV, not SRV-REF**); cold cache; output `…-lod1-v4-ellipsoidal-s804e651c` (4 563 860 buildings), terrain `terrain-v2-ellipsoidal-s804e651c`; tree `4a6a926` + uncommitted; CPU probe 4.1 % of samples > 4 × the fastest |
| P-08, twin client | 20 runs, 0 failed: **15 FPS median, P95 100 ms**, 16 326 frames (< 30 000) — `…/lc-format4/LC-p08-deck.json` | as above; probe 8.2 % > 4 × |
| P-08, CesiumJS (comparison) | 5 runs, 8 388 frames: 30 FPS, P95 50 ms | as above |

Median by location in that P-07 run: cores 8.4 / 6.7 / 6.9 s (Nairobi / Mombasa / Nakuru), peri-urban 6.5 / 4.3 /
5.7 s, rural 4.8 / 4.3 / 5.3 s. P75 of the nine locations in rotation is therefore decided by the cores **and** by
how close the six light locations are to 5 s — a place with two tiles took 4.3 – 5.3 s.

### 14.2 Findings (from the committed timelines and probes, the code, and offline measurement of the real output)

| # | Finding | Evidence | Classification |
|---|---|---|---|
| F1 | **At a light location nothing is downloading for the last 1.7 – 2.7 s before "usable".** Rural Mombasa: terrain complete at 2.4 s, the two tiles at 3.4 s, usable at 5.2 s. The map (MapLibre, deck.gl, two WebGL contexts, terrain shaders, first frame) is set up only after the tile stream has issued the first view's requests (`primed`, §12.3) — because both ran on one thread and the tileset chain could not advance while the map was being created. The map's own set-up is then the critical path of every light view | `lc-format4/LC-timeline-deck.json` (all nine locations) | CONFIRMED DEFECT of the client for this target |
| F2 | **The map asks for part of its terrain late, in a second wave** (the neighbour tile and the lower levels of the far field, known to MapLibre only once the first terrain has been decoded): 1.0 – 2.7 s after its first request, with an idle link in between at light locations (rural Nairobi: tiles done at 2.7 s, terrain requests at 5.1 s; rural Nakuru: 3.8 s and 6.5 s). It follows from F1: the later the map starts, the later the wave | same | CONFIRMED |
| F3 | **Connection slots idle while the page's thread is busy.** Nairobi core: the first six tiles ended at 2.8 – 3.2 s, the next requests went out at 3.27 s (the queue is pumped on the thread that was creating the map). On this link a TCP connection is loss-limited (1 % loss, 100 ms RTT: ~180 kB/s each), so six busy connections are what fills 10 Mbps — an idle slot is lost bandwidth | same | CONFIRMED DEFECT |
| F4 | **Three round trips before the first tile request**: scene description → root tileset (2 kB, 0.36 s with its connection) → county tileset → subtrees | same | IMPROVEMENT OPPORTUNITY (taken: root tileset) |
| F5 | **Two thirds of a compressed tile are bytes gzip cannot see**: 32-bit positions and indices whose neighbours are close but not equal. Stored as differences, byte plane by byte plane, the SAME tiles are 42 % smaller on the wire (Nairobi core first view: 2 822 → 1 634 kB; the triangle indices alone 794 → 93 kB), exactly reversible | `P/offline/wire*.py` on the real `/4` tiles | IMPROVEMENT OPPORTUNITY (taken) |
| F6 | Terrain is 0.3 – 1.3 MB of a first view (17 – 60 % of its bytes; ~120 kB a tile at every level: the Terrarium low byte is noise to PNG's per-byte filters). A lossless predictor on the 24-bit value would save 24 % (971 → 742 kB over eight real tiles) | `P/offline/terr.py` | IMPROVEMENT OPPORTUNITY — **not taken** (14.4) |
| F7 | **P-08: the frame cost is the terrain mesh — not the buildings.** Same scene, format /4: as shipped 15 – 20 FPS; without any building layer 15 FPS; terrain off 60 FPS (P95 33.3 ms); a 32-cell mesh 30 FPS (P95 50 ms) | `lc-format4/LC-fpsprobe-deck.json` | CONFIRMED (as §12.3) |
| F8 | **MapLibre's mesh oversamples the elevation data.** One 128 × 128 mesh for every terrain tile, drawn three times a frame while the camera moves. The elevation tiles end at z 12 (256 px, ~38 m a pixel): a map tile at z 15 — the first view — spans 32 elevation pixels, so its mesh has four cells a pixel (z 16: eight). Most vertices interpolate between the same two pixels | MapLibre 5.24 `Terrain` / `TerrainTileManager` (read); unit test pins it | CONFIRMED |
| F9 | **How coarse the mesh may be — measured, and the earlier estimate corrected.** Against the 128-cell mesh on five real elevation tiles: two cells a pixel changes the surface by 0.01 – 0.09 m at P95 and 0.4 – 1.3 m at the worst point; ONE cell a pixel by 0.2 – 1.1 m at P95 and up to 8.7 m (it smooths the model). An earlier offline analysis (`pe-evidence/m7-2026-12-04/m6perf/offline-analysis/terrain-mesh-fidelity`) reported 0.36 m / 1.4 m for one cell a pixel, at building positions only: not confirmed for the surface as a whole | `P/offline/terrain-mesh-fit.json`, `meshfid.py` | measured |
| F10 | The API compresses once per file and caches (verified); every 3D response is `no-store` by design (D-4: no copy in a browser); HTTP/1.1 through the web server's proxy gives six connections — better than one multiplexed connection on a lossy link (F3) | code; timeline | VERIFIED WORKING |
| F11 | On this rig an empty MapLibre map reaches 30 FPS / P95 66.7 ms (§12.3) and the reference environment does not exist here | §12.5 | environment limit — unchanged |

### 14.3 Changes

| Change | Where | What it does |
|---|---|---|
| **The tile stream runs in a worker**: tileset chain, downloads, GLB parsing and the vertex conversion run beside the map's set-up; finished arrays are transferred, not copied. The map is set up as soon as the scene is known — it no longer waits for the stream, and the stream no longer waits for the map (F1 – F3). The same `TileStream` (selection, concurrency 6, cache budget) runs in it; the view reads a mirror (`RemoteTileStream`) through the interface `TileSource`. A state is "settled" only when it answers the view's latest camera, so "usable" is never marked on a stale state. Without a worker, or when it fails, the stream runs on the page's thread exactly as before (and the map waits for `primed` as before). The worker holds no session: it is given the request headers, and a 401 ends the session as for every request | `lib/twin3d/streamProtocol.ts`, `stream.worker.ts`, `remoteStream.ts`, `sceneStream.ts`, `tileStream.ts` (`TileSource`), `Twin3DView.tsx`, `Twin3DMap.tsx` | the map's set-up overlaps the network instead of following it |
| The worker's script is requested when the 3D view's chunk runs (code only — as before, no data request leaves before the access gate has granted the session) | `Twin3DView.tsx`, `sceneStream.ts` | no extra round trip for the worker |
| **Wire form of a tile** — the same bytes, mesh arrays as zig-zag coded differences in byte planes; sent only to a client that names `model/vnd.pe-m6-glb-delta1` in `Accept` and accepts gzip; decoded in place to the stored GLB, byte for byte. Stored tiles, manifest, hashes, ETag, validator: untouched. CesiumJS and any other client get the GLB as before | `twin/tiles3d/wire.py`, `twin/api/tiles3d.py`, `lib/twin3d/wire.ts` | −42 % tile bytes on the wire (F5) |
| The scene description carries the root tileset (`buildings.tileset_document`); the client does not fetch it | `twin/api/tiles3d.py`, `tileStream.ts` (`rootDoc`) | one round trip less (F4) |
| **Terrain mesh fitted to the elevation data**: two mesh cells per elevation pixel, never fewer, never more than MapLibre's 128 — z ≤ 14: 128 (unchanged), z 15: 64, z 16: 32, z 17: 16, deeper: 8. A vertex on every pixel centre and every pixel edge; no elevation value changes, no building moves. Touches two internals of the pinned MapLibre 5.24 (`Terrain.meshSize`, its mesh cache), checks them, and leaves the terrain alone if they are not what it expects (a unit test pins them against the installed MapLibre) | `lib/twin3d/terrainMesh.ts`, `Twin3DMap.tsx` | 4 × fewer terrain triangles at the first view's zoom, 16 × one level deeper (F7 – F9) |
| Bench: the path before and after by ONE build (`PE_BENCH_CLIENT=baseline` switches the four measures off in the bench build only — a normal production build has no switch); requests of the worker are counted (Playwright `requestfinished` instead of a CDP session of the page); `fpsprobe` measures the mesh as fitted and at 128 / 64 / 32 | `lib/twin3d/options.ts`, `dev/bench/twin/m6/bench.cjs`, its README | a comparable baseline on a rig whose speed is not constant (§12.6) |

### 14.4 Not done, and why

| Item | Why not |
|---|---|
| One mesh cell per elevation pixel (30 FPS in the probe of §13.5) | it smooths the surface model by up to 8.7 m at a point (F9): a fidelity decision, not an optimisation. **IMPROVEMENT OPPORTUNITY — needs an owner decision on terrain fidelity** |
| Lossless re-coding of terrain tiles on the wire (F6, −24 %) | the decoded pixels would have to reach MapLibre as an image without any colour or alpha processing, or elevation is silently corrupted; not verifiable without the GPU rig. **IMPROVEMENT OPPORTUNITY** |
| Quantised positions / 16-bit indices in the tile (§12.8) | a format change (and a rebuild); the wire form gets more (−42 % against −30 %) with the stored tiles untouched |
| Asking for the scene description before the access gate has granted the session (~0.2 s) | the client deliberately sends no data request before the gate (`App.tsx`); kept |
| Predicting the map's second terrain wave (F2) | it would mean re-implementing MapLibre's tile cover; the wave now starts about a second earlier because the map does |
| Splitting the application bundle (574 kB gzip, 0.5 s of the link) | outside this workstream's files (shared 2D client); **IMPROVEMENT OPPORTUNITY** |
| `error_scale`, fewer buildings, no terrain, a selected renderer | product / owner decisions (unchanged from §12.3) |

### 14.5 A first look in a browser (diagnostic — not acceptance evidence)

One headless run of the request timeline over the nine locations, the shipped path, production build, the real `/4`
output, LC network by `tc netem` — with **software WebGL (SwiftShader)** and on a machine that four other jobs were
using (CPU probe: 24.9 % of samples > 4 × the fastest). It shows that the path works end to end and what travels;
its times are **not comparable** with §13.5 (another WebGL path, a loaded machine) and are not a P-07 result.
`P/diag-phase1/LC-timeline-deck.json`.

| | Committed timeline (§13.5 code, hardware WebGL on Xvfb) | This diagnostic (shipped path, software WebGL) |
|---|---|---|
| Tile bytes of the first view, Nairobi / Mombasa / Nakuru core | 2 830 / 2 456 / 1 660 kB | **1 642 / 1 371 / 1 026 kB** (every tile `model/vnd.pe-m6-glb-delta1`, gzip) |
| All bytes of the first view, Nairobi core | 4 257 kB | 3 072 kB |
| Root tileset | fetched (0.36 s) | not fetched |
| Requests of the worker | — | seen and counted (18 tiles, 6 tilesets at the Nairobi core) |
| The map's later terrain requests, Nairobi core | 3.19 s and 5.06 s after navigation | 2.08 s and 2.32 s |
| Last tile byte, Nairobi core | 5.91 s | 4.43 s |
| "Usable", nine locations (one load each) | 4.9 – 7.9 s | 2.7 – 5.5 s (**not comparable**: see above) |

### 14.6 Verification and status

Tree: `5310772` + the uncommitted changes of this section (and, in the same checkout, the uncommitted work of four
other M7 workstreams). Browser tests headless; nothing was left running after any run (checked).

| Requirement | Status | Command | Executed / passed / failed / skipped | Exit | Evidence |
|---|---|---|---|---:|---|
| Wire form exact and reversible on every tile of the fixture outputs; refusals; modulo-2³² differences; API negotiation (`Accept`, gzip, weak ETag, `Vary`, 304, no session → 401, a file without a wire form sent as it is); the root tileset in the scene description | **PASS** | `ci/test-backend.sh twin tests/test_tiles3d.py tests/test_twin_api_3d.py` (the runner executed the whole twin suite) | `test_tiles3d.py` 174 / 174 / 0 / 0 (+7), `test_twin_api_3d.py` 35 / 35 / 0 / 0 (+3) | — | `P/tests/iter5-twin-3d-files.console`, `iter5-twin.junit.xml` |
| Twin backend suite as a whole, in the shared checkout | **FAIL — not in this workstream's files**: 928 / 922 / 6 / 0; the six failures are identity-migration and inventory tests against the other workstreams' uncommitted migrations 0015 / 0016 and inventory release (`test_identity_evidence`, `_hardening`, `_m5_2_migration` × 2, `_registry_ops`, `test_inventory`) | same run | 928 / 922 / 6 / 0 | 1 | same |
| Web client: unit tests (wire decoder against fixtures written by the real encoder, worker protocol and mirror incl. stale-state and fallback, scene stream, terrain mesh incl. the pin on MapLibre 5.24), TypeScript build, production build (the worker is its own chunk, 16.9 kB) | **PASS** | `PE_SKIP_NPM_CI=1 ci/test-frontend.sh insar-frontend` | 176 / 176 / 0 / 0 (+30 of this section; the floor is 130) | 0 | `P/tests/iter1-frontend-insar.console` |
| Browser, real twin API and database, headless: the 3D view — the eight tests of §13.5 through the new path, and the delivery test (worker, wire form, no root-tileset request, fitted mesh) | **PASS** | `PE_SKIP_NPM_CI=1 ci/test-twin-e2e.sh twin3d.e2e.cjs` | 9 / 9 / 0 / 0, all first time (+1) | 0 | `P/tests/iter5-twin-e2e-3d.console` |
| — the three runs before it, kept | 1 timed out in the first test with the machine at load 18 (as the same test nearly did before this work); 2 failed on `net::ERR_NETWORK_CHANGED` (the host's network changed under the browser: every connection being opened at that instant failed) — one in a console check after the scenario had passed, one as four tiles "could not be reached" | same | — | 1 | `P/tests/iter{1,2,3}-twin-e2e-3d.console` |
| The shipped path end to end on the real output, production build, LC network (diagnostic, software WebGL) | ran, 9 / 9 locations usable, exit 0 — **diagnostic only** (14.5) | `PE_BENCH_GL=swiftshader dev/bench/twin/m6/run-profile.sh LC <tiles /4> <terrain /2> P/diag-phase1 timeline-deck` | 9 loads | 0 | `P/diag-phase1/` |
| **P-07** (P75 ≤ 5 s, P95 ≤ 8 s, n ≥ 100, LC) | **NOT VERIFIED** after these changes — the campaign has not been run yet (it needs the machine to itself). Last measured: **FAIL** as measured on LC, P75 6.9 s / P95 8.7 s (§13.5). SC **BLOCKED**; reference environment **NOT VERIFIED** | — | — | — | — |
| **P-08** (≥ 30 FPS median, P95 ≤ 33.3 ms, ≥ 20 runs, ≥ 30 000 frames, LC) | **NOT VERIFIED** after these changes — not run yet. Last measured: **FAIL**, 15 FPS / 100 ms / 16 326 frames (§13.5); not verifiable on this rig for any client (§12.5). Reference environment **NOT VERIFIED** | — | — | — | — |
| P-09 | not reopened (no new failure evidence) | — | — | — | — |

Not run in this work: the Weespas, Commerce, InSAR-backend and mobility suites, the 2D identity browser tests, the
security gates (the coordinator's final gates); `3d-tiles-validator` and the project validator (no tile was built
or changed).


## 15. Application bundle split (2026-12-05, M7 engineering hardening) — and P-07 / P-08 re-measured on a disturbed rig

Start: `main` = `f5f7030` with the uncommitted work of the other workstreams; everything of this section is in the
working tree, **unstaged and uncommitted**. Targets, percentiles, sample sizes, the definition of "usable", the
camera path, `error_scale`, terrain fidelity (cells per elevation pixel), the building set, the outputs (format /4,
terrain /2) and both renderer paths are **unchanged**; nothing was rebuilt; no renderer was selected; no dependency
was added or upgraded. Results: `R` = `dev/bench/results/twin/m6/m7-engineering-hardening-2026-12-05/`.

### 15.1 Finding (verified)

The production entry `assets/index-*.js` was 2,028 kB raw / 575.7 kB gzip and the only script `index.html` loaded;
`App.tsx` imported the risk map statically, and with it MapLibre, deck.gl and luma.gl (≈ 85 % of the entry by source
map). On the 3D route nothing could start before all of it had arrived and run. Request timeline of a first load, nine
locations, the build before the change (`R/diagnostics/01-timeline-before/`, loaded machine — order of events, not
times, is the finding): entry complete at 1.16 s (median; 576.6 kB on one connection in ~0.65 s), then ~0.35 – 0.45 s
of parsing before the 3D view's chunk was requested (1.61 s), the worker script at 1.76 s, the scene description at
1.77 s, the first tileset at 2.05 s and the first tile at 2.63 s. **CONFIRMED DEFECT** of the client for P-07
(14 §14.4 had listed it as an IMPROVEMENT OPPORTUNITY).

### 15.2 Changes

| Change | Where | What it does |
|---|---|---|
| Every view is a chunk loaded on demand, the risk map included; the chunk of the view a page is opened on is requested when the entry runs, while the access gate checks the session (code only — as before, no data request leaves before the gate has granted the session). One `Suspense` with the same dark background as before | `src/App.tsx` (`startViewChunk`), `src/lib/view.ts` (`viewOf`) | the entry is the shell: 7.8 kB raw / 3.3 kB gzip |
| The map libraries are files of their own: `maplibre` (285.6 kB gz), `deck` (deck.gl, math.gl, loaders.gl, mjolnir, gl-matrix, earcut: 111.4 kB gz), `luma` (luma.gl with probe.gl and math.gl core/types, so that deck → luma is one-way: 98.5 kB gz); React and the bundler's helpers (CommonJS interop, the dynamic-import preloader) in `react` (46.4 kB gz), preloaded by `index.html` beside the entry — without that rule the bundler put the helpers into MapLibre's file and the entry imported it | `vite.config.ts` (`manualChunks`), `src/lib/chunks.ts` | the 3D view's chunk (14.1 kB gz) and the stream worker start before the map libraries have arrived; the libraries come over three parallel connections while the tileset requests travel |
| The tile-stream worker is created before the map chunk is imported (it is ~1/30 of the size) | `src/components/twin3d/Twin3DView.tsx` | the worker script is first in the queue |
| Bench: `constrained` diagnostic mode (CPU throttling 4× / 6× and a phone-sized viewport, 412 × 915 at DPR 2.625, mobile; time to usable, long tasks, JS heap, tab memory) — clearly a diagnostic, never acceptance | `dev/bench/twin/m6/bench.cjs`, `run-profile.sh`, README | — |

Bytes on the 3D route are unchanged in sum (JS 596 → 566 kB gzip; CSS 15.9 → 6.0 + 10.1 kB); on the 2D route the
same 575 kB arrive as the entry, React, the risk map's chunk and the three library files. The maplibre CSS now comes
with the map's chunk and is inserted after the application's CSS, the order it had inside the single file before; the
2D map renders the same (its tests pass; the identity view's map is unchanged).

Considered and **not** done: a second early script (or an inline script in `index.html`) that asks for the 3D chunk
before React has arrived — Vite merges the module scripts of `index.html` into one entry, and an inline script would
be the first one in a client that has none (a future Content-Security-Policy would have to allow it); estimated gain
0.1 – 0.2 s. Deferring the map libraries until the scene description has arrived (the libraries share the downlink with
the scene and the first tilesets: the scene's first byte now takes ~0.35 s instead of ~0.2 s) — it would move the
map's set-up, the critical path at light locations (F1), later; not measured on a steady rig, so not done.

### 15.3 Diagnostics (not acceptance)

Timelines before / after, nine locations each, same harness, outputs and network, 7 minutes apart, both on a loaded
machine (`R/diagnostics/01-*`, `02-*`; medians, ms): entry complete 1,160 → 525; 3D chunk requested 1,613 → 681;
worker 1,757 → 897; scene requested / received 1,773 / 2,019 → 946 / 1,330; first tileset 2,050 → 1,417; first tile
2,625 → 1,947; last tile 3,435 → 2,427; map libraries complete 1,160 (in the entry) → 1,609. "Usable" in those two
runs (8.97 s → 8.53 s median) is dominated by the busy CPU (probe 2.1 % / 9.9 % of samples > 4 × the fastest) and is
not a finding.

**Constrained devices — NOT MEASURED.** The `constrained` mode was written and wired into `run-profile.sh`, but its
two attempts on the loaded machine failed at stack start-up (the 300 s limit) and the planned runs after the campaign
were cancelled at the lead engineer's request so that the integrated suites could run. Nothing is claimed about CPU
throttling, phone viewports, long tasks or memory on constrained devices. What the split does change for such a
client, by construction: the 3D route no longer parses ~2 MB of JavaScript before it can ask for its scene; the map
libraries are still parsed before the map is created. A laptop with Chromium CPU throttling would in any case not be a
phone (GPU, memory limit, thermal behaviour and browser differ), and 05 §1.1 does not use CPU throttling for acceptance.

### 15.4 Acceptance measurement — DISTURBED RIG

`./run-profile.sh LC <tiles /4> <terrain /2> R/lc-format4 p07-deck p08-deck`, default sample sizes, final code of
this section. The campaign was to start once the 1-minute load average stayed below 1.5 for 5 minutes; within the
3-hour limit it never did (360 checks, load 2.2 – 40.8; ~9 – 13 in the last hour, partly from outside this session),
so it ran at the limit and is labelled DISTURBED-RIG. Environment recorded in the result: i7-8665U (4 cores /
8 threads), 7.6 GB, WSL2; headed Chromium 156 on Xvfb (no window), WebGL `ANGLE … D3D12 (Intel UHD Graphics 620)`;
1366 × 768, DPR 1; LC network by `tc netem` (10 / 2 Mbps, 100 ms RTT, 1 % loss); production build; server on the same
machine (DEV, not SRV-REF); cold cache.

| Requirement (05, unchanged) | Measured | Status on this LC-like rig | CPU probe |
|---|---|---|---|
| P-07: P75 ≤ 5 s and P95 ≤ 8 s, n ≥ 100 | n = 100, 0 failed: P50 8.3 s, **P75 10.6 s** (CI 9.9 – 12.4), **P95 15.9 s** (CI 14.6 – 18.7); median by location: cores 12.4 / 11.4 / 10.2 s, peri-urban 9.0 / 6.4 / 8.0 s, rural 5.5 / 5.1 / 6.5 s (Nairobi / Mombasa / Nakuru) | **FAIL** (disturbed rig) | median 3.6 × the fastest; 86.9 % of samples > 2 ×, 43.3 % > 4 × |
| P-08: median ≥ 30 FPS and P95 ≤ 33.3 ms, ≥ 20 runs, ≥ 30,000 frames | 20 runs, 0 failed, **16,358 frames (fewer than 30,000; procedure not changed)**: **20 FPS**, **P95 133.3 ms**, P99 266.7 ms; worst run 10 FPS / 283.3 ms | **FAIL** (and not reachable on this rig by any client, §12.5) | 72.8 % > 2 ×, 16.5 % > 4 ×, one 5.8 s stall |
| P-09: ≤ 1,500 MB | P95 of 20 run peaks, tab 442.9 MB (max 448.4; tab + GPU process 735 MB; `measureUserAgentSpecificMemory` median 183 MB) | **PASS** as measured | — |

These numbers are worse than those of `m7-hardening-2026-12-05/` (P75 5.4 s / P95 6.6 s; 20 FPS / P95 66.7 ms) measured
on a steadier machine (1.4 % of samples > 4 ×). On a rig whose CPU was this disturbed that difference is a measurement
of the machine; it is neither evidence that the split made P-07 worse nor that it made it better.

**Same-hour comparison: not obtained.** A P-07 of the pre-change build (scratch copy of the frontend as it was, same
harness, outputs and network) was started right after the campaign; it overlapped the other workstreams' final
integrated suites, which the formal campaign had not, and was stopped by hand after 21 observations
(`R/diagnostics/03-p07-before-STOPPED-DISTURBED/`, no result file). It is a DISTURBED diagnostic, not comparable with
the formal campaign; no improvement or regression is claimed from it.

Reference environment: **NOT VERIFIED**. SC: **BLOCKED**. A laptop result is not a phone result.

### 15.5 Verification

| Requirement | Status | Command | Executed / passed / failed |
|---|---|---|---|
| New loading logic: which chunk a page load asks for (3D never loads the risk map's chunk; risk map and identity only their own; requested before render; a view switched to in place on demand), manual-chunk rules (each library its own file, no deck ↔ luma cycle, helpers out of the libraries' files), `viewOf` | PASS | `npx vitest run src/App.test.tsx src/lib/chunks.test.ts src/lib/view.test.ts src/components/twin3d` | 31 / 31 / 0 (10 new) |
| Web client unit suite as a whole | **not established while the machine was loaded**: one full run at load ≈ 20 had 229 / 230 (the first test of `Twin3DView.test.tsx` did not find its stub within the default 1 s); that file passes on its own (27 / 27 with `DecisionForm.test.tsx`); earlier runs at load 35 failed in the identity tests by worker start-up timeouts. To be confirmed by `ci/test-frontend.sh insar-frontend` (locked `npm ci`, floor, production build), which the lead engineer runs with the final integrated suites | `npx vitest run` | 230 / 229 / 1 |
| TypeScript build | PASS | `npx tsc -b` | — |
| Production build: entry 3.3 kB gz, no static import of `maplibre` / `deck` / `luma` from the entry, no chunk cycle | PASS (checked on the built files) | `vite build` | — |
| Browser suite (`ci/test-twin-e2e.sh`) | **NOT RUN by this work** — the lead engineer runs it with the final integrated suites | — | — |
| Twin backend tests | not applicable: no twin file was changed | — | — |


## 16. A withdrawn footprint and the static tiles (2026-12-06, M7 post-checkpoint)

Start: `main` = `85389df`, clean. Everything of this section is in the working tree, **unstaged and uncommitted**.
§1 – §15 are kept as written. The tile format (`pe-m6-lod1-tileset/4`), tiles, tilesets, the terrain, the identity
lifecycle and its rules, and every database object are **unchanged** (no migration); no tileset was rebuilt and no
real data was read. Evidence: `W` = `~/.local/share/pe-evidence/m7-post-checkpoint-2026-12-06/twin-3d-privacy/`.

### 16.1 The path of a withdrawal, as traced on the checkpoint

| Step | Where | On `85389df` |
|---|---|---|
| An incorrect footprint is withdrawn (D-1) | `twin/identity/lifecycle.py` `withdraw_incorrect_footprint` → `retire_tx`: `asset.status = 'retired'`, `valid_to`, one `retirement` lineage event with actor / reason / kind (and `replaced_by` when a replacement is named), in one transaction; `reinstate` undoes it with the same identifier | correct; covered by `test_identity_owner_decisions.py` |
| 2D / API default answers | `twin/api/queries.py` (`status = 'active'` by default), `twin/identity/references.py` `_target` (active only) | correct |
| Registry → identity map | `twin/tiles3d/identity.py` `export_from_registry`: `v_candidate_resolution … WHERE wsp_id IS NOT NULL` | **DEFECT**: the view carries `asset_status`, the export did not read it — a retired identity was exported as a current pair |
| What the builder draws | `twin/tiles3d/builder.py` `build`: every candidate of the M4 run, `wsp_id` from the map (`identity.IdentityMap.resolve`) | **DEFECT** (follows): the rebuilt tiles drew the withdrawn footprint under its `wsp_id`; and with the pair merely removed it would still have been drawn, as a candidate |
| Manifest, generation | `tileset-manifest.json` written last; an output is a directory, never overwritten (`--resume` needs identical inputs incl. the map's hash); "current" = the directory named by `TWIN_TILES3D_ROOT` when the API starts | no record of the registry state an output was built from |
| What the API serves | `twin/api/tiles3d.py` `_load_tiles` (manifest index at start-up), `_serve` (ETag = the manifest's SHA-256 of the file, 304, gzip / wire form), `Cache-Control: no-store` on every response (`app.py`) | **GAP**: nothing compared a served output with the registry — an output built before a withdrawal was served as current indefinitely, 304 included |

### 16.2 What changed

| Part | Change | Where |
|---|---|---|
| Export | only an **active** identity is a pair; a candidate whose identity has ended (`retired`, `demolished`, `merged`, `split`) is listed under `ended` with its `wsp_id` and status; the lineage position read before the pairs is recorded (`registry_state`). The map format stays `pe-m6-identity-map/1` (both keys optional) | `identity.py` `export_from_registry`, `load` |
| Build | a candidate listed as ended is not planned, staged or drawn — under no name; the manifest lists them (`identity.ended`, `counties.<c>.ended_not_drawn`) and the registry state (`identity.registry_state`). Builder 4.1.0; format `/4` (how a tile or a tileset is written is untouched; the manifest gains keys, and a 4.0.0 manifest without them reads as "nothing was left out") | `builder.py`, `__init__.py` |
| Validator | an ended candidate or its `wsp_id` in any tile is a finding; `--inventory` accounts for every left-out candidate by name and refuses a list that hides one | `validate.py` |
| Currency | `registry_currency(cursor, manifest)`: the identities of the run that have ended in the registry NOW against what the manifest says was left out — by state, not by time. `ended_in_tileset` (drawn although ended) / `reinstated_missing` (left out, active again) | `identity.py`; `python -m PE.twin.tiles3d currency <OUTPUT>` (exit 1: stale) |
| API | before every building response (scene description, tileset, tile, 304) one read of the lineage position (`max(event_seq)`, `count(*)` of `asset_lineage` — lifecycle events only); the comparison runs when it has moved or after 60 s. An output that draws an ended identity's footprint is **not served**: `/v1/3d` → `buildings.available: false`, `unavailable_reason: stale_identity_registry`, no tileset; every tile and tileset → 503 `content_stale`, before the validators (never 304). An output that only lacks a reinstated building is served, `currency.status: stale`. Registry unreadable → 503 `database_unavailable`. `/v1/3d` states `currency` and `generation` (manifest, root tileset and identity-map hashes, registry state at build). Terrain is not gated (no identity) | `twin/api/tiles3d.py` `_Currency`, `register` |
| Setting | `TWIN_TILES3D_SERVE_STALE=true`: serve a stale output marked as such (`currency.served_although_stale`). A start-up error in production. Used by the browser-test stack, whose fixture tiles are built once while its identity tests retire an identity | `twin/api/config.py`, `twin/e2e/stack.py` |

**Refresh after a withdrawal — the normal mechanism, unchanged in kind:** `identity-map` (export) → `build` into a new
directory → `validate --deep --inventory` → `TWIN_TILES3D_ROOT` → restart. Nothing is edited in place; the old
directory stays as history.

**HTTP caching.** Every twin API response is `no-store`; the ETag of a file is its content hash, so a tile whose
content changed has another validator; the stale gate runs before `If-None-Match` is looked at. Tile paths are not
generation-scoped (and need not be while nothing may be stored): if a later decision allows browser or CDN caching of
tiles (§2, a security decision), paths must carry the generation first.

### 16.3 Rules chosen here, for the Owner's review

- **Every ended identity is left out, not only a D-1 withdrawal.** A corrected duplicate, a demolished, a merged and
  a split identity are not current buildings either; drawing their candidate footprint anonymously would show what
  the registry says has ended. For a corrected duplicate this removes the duplicate's outline and keeps the
  survivor's.
- **A stale output is refused, not patched.** One withdrawal anywhere in a run takes the building layer of that
  instance offline (terrain stays) until the output is rebuilt (the three-county build and validation: about
  20 minutes, §13.4). The alternatives — serving it marked stale, or hiding single features at request time — are
  an availability-against-strictness choice; the first is available as a development setting only.
- A build limited to a bbox or to some counties is judged by the whole run (the safe side).

### 16.4 Verification

Tree: `85389df` + the uncommitted changes of this section (and, in the same checkout, the uncommitted work of two
other workstreams). Synthetic fixtures in disposable databases only. Focused files, not the whole twin tier (the lead
engineer runs that).

| Requirement | Status | Test (`twin/tests/`) | Evidence (`W/`) |
|---|---|---|---|
| The defect and the gap, on the checkpoint code | reproduced: 6 of 6 tests then written fail (first: the re-exported map still pairs the withdrawn candidate with its `wsp_id`) | `test_tiles3d_withdrawal.py` | `02-…-EXPECTED-FAIL.log` |
| Build with a test identity → withdraw (actor, reason, kind, time, replacement on the lineage event) → export, rebuild, validate → the footprint is in no served tile (leaf, inner, GLB, wire form), no `wsp_id` column, no pick reference, no tileset, not in the scene description; default spatial answers, GeoJSON search and point resolution do not return it; the lookup of the identifier answers `retired` and leads to the replacement; asset row, ledger, admission, geometry, source reference and lineage intact; the identifier is not issued again | **PASS** | `test_a_withdrawn_footprint_is_absent_from_the_rebuilt_tileset_and_default_api_results_and_its_history_stays` | `07-final-e2-e1-focused.log` |
| An output built before the withdrawal is recognised as stale by the running API, by a newly started one and by the status check; no tile or tileset in any representation, no 304 for a kept validator; it cannot be refreshed in place; the new output is another generation by manifest and map hash | **PASS** | `test_an_output_built_before_a_withdrawal_is_recognised_as_stale_and_is_not_served_as_current` | same |
| An output without an identity map (the real output's state) is checked all the same | **PASS** | `test_an_output_without_an_identity_map_is_checked_against_the_registry_all_the_same` | same |
| Reinstatement: same identifier; an output without it is flagged and served; a rebuild draws it again | **PASS** | `test_a_reinstated_identity_returns_with_the_same_identifier_and_an_output_without_it_is_flagged` | same |
| The stale-serving setting: marked, development only, refused in production | **PASS** | `test_serving_a_stale_output_flagged_is_an_explicit_development_setting_never_a_production_one` | same |
| Every ended status leaves export and drawing; identity-map contract; validator findings | **PASS** | `test_every_ended_identity_leaves_the_export_and_the_drawing_and_the_map_contract_is_enforced` | same |
| `identity-map` and `currency` through the command line's entry point and a runtime credential (closes the "CLI wrapper only" item of §9 for `identity-map`) | **PASS** | `test_the_operator_commands_export_only_active_identities_and_report_a_stale_output` | same |
| Registry unreadable → nothing served | **PASS** | `test_when_the_registry_cannot_be_read_no_building_content_is_served` | same |
| Project-held source privacy, extended to the identity map, the 3D output built with identities, that output as served by the API (GLB and wire form, tilesets, scene description, headers), GeoJSON search, reference resolution, match proposals, review queue | **PASS** (the reader allow-list is unchanged; it also passed on the checkpoint: `01-…`) | `test_project_source_privacy.py` | same |
| Existing 3D builder / validator / API / D-1 – D-2 tests | **PASS** | `test_tiles3d.py` (174), `test_twin_api_3d.py` (35), `test_identity_owner_decisions.py` (18) | same: 236 / 236 / 0 failed, exit 0; selection in `08-…` |
| ruff (E9, F63, F7, F82) and bandit on the changed files | **PASS** (0 findings; the ratchet is the lead's `ci/security.sh`) | — | `06-…` |
| Browser suite with the stack's new setting (`ci/test-twin-e2e.sh`) | **NOT RUN** | — | — |
| The API's per-response registry read under the P-07 / P-08 procedure; `registry_currency` on a full-scale registry (4.5 million candidates) | **NOT VERIFIED** (no full-scale registration exists) | — | — |

In a wider focused run (`05-…`) three tests of `test_twin_api_hardening.py` / `test_twin_api_residual_hardening.py`
failed on restricted-read audit counts and role grants (`restricted_read_request`) — objects of another workstream's
uncommitted changes in `twin/api/app.py`, `ops/db/privileges.py` and `twin/schema_check.py`; no file of this section
is involved.

### 16.5 Limitations

- The web client shows a refused output as "No 3D building tiles are available here"; it does not show the reason
  the API gives (`unavailable_reason`, `currency`). The client was not changed.
- A client that already holds tiles in memory keeps them until it reloads; the API cannot recall them.
- The 60 s bound applies only to changes that write no lineage event (a reversed resolution); every lifecycle event
  is seen by the next request.
