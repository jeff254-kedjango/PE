# 14 — Milestone 6: 3D digital twin baseline

> **Status (2026-12-03, continuation — tree `45b19ef` + uncommitted changes): M6 implementation substantially
> complete, with specific outstanding engineering blockers.** Built, validated and integrated on the **full**
> three-county output (4,563,860 buildings); the elevation findings M6-E01 – E04 are corrected and tested. **Not
> accepted:** the owner-approved performance targets P-07 and P-08 are missed by a wide margin on the one LC-like
> machine available (§11.6), and the reference environment itself (SRV-REF, SC hardware) does not exist here.
> **§11 is the current state.** §1 – §10 below are the Stage 1 record of the same day (pilot, baseline `7d9b91d`),
> kept as written; where §11 supersedes a statement it says so.
>
> Status history: 2026-12-03 (Stage 1) "M6 IMPLEMENTATION CANDIDATE — READY FOR OWNER COMPARISON … verified on a
> bounded pilot … the full three-county build, the performance campaign on the reference profiles and the renderer
> decision … have not been done" · 2026-12-03 (continuation) as above.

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

