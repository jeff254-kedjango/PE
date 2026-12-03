# 14 — Milestone 6: 3D digital twin baseline

> **Status (2026-12-03): M6 IMPLEMENTATION CANDIDATE — READY FOR OWNER COMPARISON.** Not accepted, not complete.
> The software is implemented and verified on a bounded pilot of the **real** M4 inventory in all three counties.
> The full three-county build, the performance campaign on the reference profiles and the renderer decision are
> Stage 2 (§8) and have **not** been done. Baseline commit `7d9b91d`; the work is uncommitted.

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
| A `wsp_id` that several candidates resolve to is not exported to the identity map | awaiting D-2 (canonical geometry) |
| Vertical datum: orthometric elevations used as ellipsoidal heights (consistent between buildings and terrain; absolute offset = geoid undulation) | documented limitation |
| Buildings are not occluded by terrain in front of them | IMPROVEMENT OPPORTUNITY |
| Below map zoom 9 there is no terrain (the tiles start at zoom 8) and from far away no building tile is refined: the view says "No buildings in this view" | by design |
| `identity-map` command line (registry export) is exercised as a library call in tests, not through the CLI against a database | NOT VERIFIED (CLI wrapper only) |
| Rural stratum thin in the pilot (631 buildings) | covered by Stage 2 |
| Real-world matching accuracy | NOT VERIFIED — D-3, deferred by the owner until after engineering |

## 10. D-1 – D-4 as M6 leaves them

| | Proposed | Owner-approved | Implemented in M6 | Tested | Outstanding |
|---|---|---|---|---|---|
| **D-1** single-source admission | source-specific admission of unflagged single-source candidates (impact: 1,814,221 eligible, 1,997,135 flagged pending review — `m6-2026-12-03/d1/`) | **no** | nothing is admitted; every candidate, single-source or not, is drawn and selectable as a candidate | pilot: 250,420 single-source candidates drawn; `test_single_source_candidates_are_drawn_like_any_other` | owner decision on the admission policy |
| **D-2** matching and canonical geometry | Google > Microsoft > OSM as a starting preference; validation gate (precision ≥ 97 %, recall ≥ 90 %, ≥ 500 labelled pairs per county) | **no** | the M4 representative footprint is drawn unmodified; no merging; original polygons untouched | reconciliation: every building drawn from its representative footprint | owner decision; independent evidence |
| **D-3** independent quality evaluation | 1,500-pair reference design (design only, nothing labelled) | deferred by the owner | none — not an M6 prerequisite | — | after the engineering phase; accuracy stays NOT VERIFIED |
| **D-4** licensing and distribution | — | **no** clearance for any use beyond internal engineering | every tileset and the manifest say `internal_engineering_only`; delivery is authenticated only; a production API refuses to start with such an output; no bulk export, no public route | `test_configuration_refuses…in_production`, `test_3d_content_needs_a_weespas_session` | Google: licence alternative to be chosen by the owner, bucket LICENSE / README not retrieved; Microsoft: licence of the 12-Nov-2026 release not retrieved; OSM: ODbL obligations of a combined product to be assessed with legal review |
