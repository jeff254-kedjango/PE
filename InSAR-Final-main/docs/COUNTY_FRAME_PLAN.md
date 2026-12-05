# County Sentinel-1 frame and coverage plan — Nairobi, Mombasa, Nakuru (M7)

**Plan `frame-plan-20261204-a0c3353b056b`** — built 2026-12-04 by `backend/scripts/frame_plan.py` from real ASF catalogue metadata and the
county / ward boundaries below. The versioned plan is `docs/frame-plans/frame-plan-20261204-a0c3353b056b/` (`frame-plan.json`,
`frame-plan.md`, `wards.csv`, `MANIFEST.json`); this document is its summary and how to use it.

> **Catalogue metadata only.** Nothing was ordered, downloaded or processed. Every planned layer is `not_acquired`
> (ADR-0009). A ward a track covers is not a measured ward: coherence and measured-pixel fractions exist only after
> processing. County-wide acquisition, processing and real-data validation: **NOT RUN — DEFERRED BY OWNER**.

## 1. What the plan says

These are the three counties from their real boundaries — not the five 2 km areas of the MVP renamed. Per direction,
the `required` stacks are the tracks that together see every ward whole on at least 24 epochs.

| County | Area, wards | Ascending stacks | Descending stacks | Finding |
|---|---|---|---|---|
| **Nairobi** | 704.9 km², 85 wards | **57** (91.4 % of the county, 61 epochs, 2024-12-03 … 2026-11-30) **and 130** (87.3 %, 59 epochs, 2024-12-08 … 2026-11-23) | **79** (100 %, 54 epochs, 2025-04-10 … 2026-11-26) | No single ascending track covers the county: path 57 — the track of the five demonstrated areas — does not see four wards whole, and path 130 does not see two; together they see all 85. Two ascending stacks with different look geometry are needed |
| **Mombasa** | 226.5 km², 29 wards | **159** (100 %, 61 epochs, 2024-12-10 … 2026-11-25) | **6** (100 %, 51 epochs, 2025-04-17 … 2026-12-03) | Path 159 — the MVP's Mombasa track — covers the whole county. Ascending 57 reaches only 43.6 % (optional, adds no ward) |
| **Nakuru** (new: no earlier area of interest) | 7 445.7 km², 56 wards | **130** (100 %, 59 regular epochs, 2024-12-08 … 2026-11-23) — **two along-track scenes per epoch** | **152** (100 %, 52 regular epochs, 2025-05-09 … 2026-12-01) | Justified by source metadata: both directions have ≥ 24 epochs over every ward. The ascending stack needs two slices per epoch (58 of 59 regular epochs), which are ordered per slice (§2; synthetic-verified only). Descending 79 reaches 9.6 % (optional) |

* **Temporal coverage.** Median revisit 12 days on every required stack; **no gap above 36 days** in the window
  2024-12-01 … 2026-12-04; the longest interval is 24 days (a missed pass). Every required stack has ≥ 24 epochs.
  Descending records begin in April – May 2025: the catalogue holds no earlier descending acquisition over these
  counties in the window, so the two directions overlap from 2025-04-10 (Nairobi), 2025-04-17 (Mombasa) and
  2025-05-09 (Nakuru).
* **Decomposition (ascending + descending).** Plannable for all 85 + 29 + 56 wards. It is a plan: east-west drift may
  be reported for a building only after both stacks pass the pre-join gates and the join decomposes its pixel. With
  the shorter descending record the two velocities are estimated over different windows unless the ascending stack
  is cut to the common window.
* **Overlaps.** Nairobi ascending 57 ∩ 130: 78.7 % of the county — two look geometries over the same ground there;
  a tile is assigned to ONE ascending stack (the orchestrator's choice is recorded per tile).
* **Spatial gaps.** None at ward level: no ward lacks a 24-epoch stack in either direction. Per stack, the wards a
  track sees only partly are listed in `wards.csv` (`partial_footprint_only`).
* **Irregular epochs.** A few passes were sliced at another along-track position or cover the county differently;
  they are listed per track and left out of that stack's footprint and temporal statistics.
* **Platforms.** Stacks mix Sentinel-1A / 1C / 1D acquisitions as the catalogue lists them. The existing pairing
  chains acquisitions by track only; cross-platform pairs are an assumption that is NOT VERIFIED for this project.
* **Boundaries.** Counties: geoBoundaries ADM1 `KEN-ADM1-32016919` — the accepted M3 operational baseline (ADR-0012).
  Wards: geoBoundaries ADM3 `KEN-ADM3-90231094` (1 452 units, represents 2020) — ADR-0012's interim ward source
  (03 DS-ADM-001). The ward file is a third-party compilation, has no county attribute, is not edge-matched to the
  county file and is **not ingested into the twin**; its licence is NOT VERIFIED (declared CC BY 4.0 by the publisher
  and the upstream authors, chain of title unclear — `WARD_BOUNDARY_LICENCE.md`; attribution of the published plan
  files: `frame-plans/ATTRIBUTION.md`). Wards are assigned to the county
  holding more than half of their area (85 / 29 / 56); wards with a 1 – 50 % share are listed in the plan, not assigned
  (21 / 7 / 9). Neither source is legally authoritative.

## 2. What the existing chain needs before a county can be processed

| Requirement | State |
|---|---|
| Order per stack and tile (`hyp3_pipeline submit --aoi <tile> --track <track> --start <plan window start> --end <plan window end>`) | implemented; needs an Earthdata login; **not run** |
| **Two scenes per epoch (Nakuru ascending 130)** | **implemented 2026-12-05, verified with synthetic fixtures only; not run on real data.** A county tile is ordered slice-aware (`hyp3_pipeline.plan_slice_pairs`): passes are grouped by absolute orbit, pairs are formed per slice, and a tile gets one InSAR_GAMMA job per slice it needs (one inside a slice, two on the seam). The job key is `<direction><path>-<reference date><baseline days>-<reference frame>` — unique per track, epoch pair and slice (Nairobi and Nakuru share ascending 130 on different frames). What was planned is recorded in `data/hyp3_work/<tile>/acquisition-<D><path>.json`; `submit --watch` exits 1 while a planned slice has no product (a failed job is ordered again by the next run, a finished one is not); the clip stage refuses an epoch pair with a missing slice and mosaics the slices of a pair (`scripts/mosaic_slices.py`: median phase offset over the shared strip, refused when the strip is too small or the slices disagree); an epoch pair that fails on every attempt can be left out as a whole, with a reason (`hyp3_pipeline waive`). A pass whose scenes do not hold a tile is left out and listed. **Open on real data:** whether a constant phase offset over the seam strip is adequate, the width and coherence of that strip, HyP3's behaviour on partly overlapping granules, and the HyP3 job-name limit the key was sized for (20 characters). The requirement lines of §4 below are the plan's verbatim text of 2026-12-04 and predate this |
| Tiles (provisional 5 km grid, `scripts/counties.py`) | implemented: 47 / 21 / 382 tiles meet the three county outlines. The size, the per-tile reference point and GACOS grid extents are real-data decisions |
| Clip → reproject → MintPy → pre-join gates per tile and stack | the existing scripts, driven by `scripts/county_pipeline.py` (dry run, resumable); needs the MintPy conda env or OpenSARLab |
| Join of the ready tiles into one candidate generation | implemented (`join_insar.join_many`); tested with synthetic rasters |
| Footprints per tile (`data/footprints/<tile>.parquet`) | **not produced**: the county building inventory is in the twin (M4 / M5); cutting it per tile is part of the real-data phase |
| GACOS coverage, HyP3 credits, storage, compute | not part of this plan |

## 3. Reproduce

```bash
cd InSAR-Final-main/backend
ADM1=…/geoBoundaries-KEN-ADM1-all.zip::geoBoundaries-KEN-ADM1.geojson      # M3 input (pe-m3-inputs/boundaries/geoboundaries)
ADM3=…/geoBoundaries-KEN-ADM3-all.zip::geoBoundaries-KEN-ADM3.geojson
python -m scripts.frame_plan fetch --county-boundaries $ADM1 --start 2024-12-01 --end 2026-12-05 --out SNAPSHOT   # ~1.6 MB of metadata
python -m scripts.frame_plan plan  --catalogue SNAPSHOT --county-boundaries $ADM1 --ward-boundaries $ADM3 --out PLAN   # offline
python -m scripts.frame_plan verify PLAN
python -m scripts.county_pipeline init --frame-plan PLAN --county-boundaries $ADM1 --county nairobi --run-dir RUN
python -m scripts.county_pipeline run --run-dir RUN --dry-run
```

The same snapshot and boundaries give byte-identical `frame-plan.json` (the plan id is derived from its content).

| Plan file | Bytes | SHA-256 |
|---|---|---|
| `frame-plan.json` | 414,315 | `92cd8d6c6afd88e6845d9ee1eb767aad4b3aeec20069621cf01dcdb99f98ac76` |
| `frame-plan.md` | 13,500 | `80c6bcbe6c86a52da39a699152a07067db1ca3696af1e469fd15d2cbea5b4c8b` |
| `wards.csv` | 64,069 | `50be3e5303dcdb6d6731be7bcd31de4b05ecf804e31512b826eb77d24bda0875` |

| Catalogue file (snapshot, not in the repository) | Scenes | Retrieved (UTC) | SHA-256 |
|---|---|---|---|
| mombasa | 221 | 2026-12-04T20:18:32Z | `a60919440d460d186772ccae9fc023d727eb8c9c5fa79114f96ec6d2f6fe79a0` |
| nairobi | 175 | 2026-12-04T20:18:36Z | `edd553386fe48fcda4e36faeac6dea13c4a514922be160e4791e6688fea12c26` |
| nakuru | 280 | 2026-12-04T20:18:42Z | `476327f86480ce93792b584efbe76d7e36729f41624d7d5c1f2e9d3fa8ab478a` |

Endpoint `https://api.daac.asf.alaska.edu/services/search/param` (anonymous metadata queries; `platform=Sentinel-1`, `processingLevel=SLC`,
`beamMode=IW`, the county's buffered convex hull as `intersectsWith` — a superset of the county). County boundaries
`geoBoundaries-KEN-ADM1-all.zip` SHA-256 `61801055936be31ac8655631f998c8b468a9202045466ef0d86e72ebd91edce2`; ward boundaries
`geoBoundaries-KEN-ADM3-all.zip` SHA-256 `2cfeddd5dca7800b214a8c67b401b10030ed015954eb6345738c707a6755d4c4`. Planner code hashes are in
`MANIFEST.json`.

### Planner code fingerprints (reconciliation, 2026-12-05)

`MANIFEST.json` → `planner.code_sha256` records the planner modules the plan was built with. They are **not** the
current files. The committed plan remains the original artefact: `MANIFEST.json` was not rewritten and the three plan
files keep the SHA-256s in the table above.

| Module (`backend/scripts/`) | Recorded in `MANIFEST.json` | Matches | Current (`f5f7030` = working tree) | Difference recorded → current |
|---|---|---|---|---|
| `frame_plan.py` | `332b270c6c4831295189098896acfc8a317c9df9247fdd3bafd4645f43462a56` | blob in `3a43f04` | `5e8f97ede61561a276fb0cf562d565378496dc15c2ce1ba76e4ea927239cc148` | **executable (an output string)** |
| `counties.py` | `24f940ef86160d8a2b5c4f0a441ca2e655d8706d92d36be6ca3b97318a7eff98` | blob in `3a43f04` | `346fdbc27d2a05ec373caa289a1ac62e0bd63dcf0b078d4f6b663bebfab59b8c` | comments only |
| `quality.py` | `1d2eeeca95dfabb6d490efa0042dcb44ea0edaffddf6b552eeb795cd48651757` | blob in `3a43f04` | `83b331c7cf68dc2643c1cc8f2a076692038eec4cd0136521b2e52d30449a332c` | executable, not used by the planner |

* **Which revision.** All three recorded hashes equal the blobs of commit `3a43f04` and no other revision: the files
  do not exist in `5310772` / `3a43f04^`, and all three changed in `f5f7030` (no later change; the working tree equals
  `f5f7030`). The plan (`generated_utc` 2026-12-04T20:59:08Z) predates the commit (2026-12-05T01:01Z): it was built from
  working-tree code that was then committed unchanged in `3a43f04`.
* **What changed (`3a43f04` → `f5f7030`).** Compared both as text and as Python AST (`ast.dump`, attributes
  off, module / class / function docstrings removed; comments do not exist in the AST):
  * `counties.py` — AST identical. Two comments changed (the `scenes_per_epoch` comment and the Nakuru ascending 130
    line now say the stack is ordered per slice). No effect on any output.
  * `frame_plan.py` — AST differs only in `_track_plan`: the text of the "more than one along-track scene"
    processing requirement. It used to end "… scripts/hyp3_pipeline.py orders single-scene InSAR_GAMMA pairs and its job key
    (<direction><path>-<dates>) has no slice component — multi-slice ordering is NOT implemented". It now says per-slice
    InSAR_GAMMA jobs (`<direction><path>-<reference date><baseline days>-<reference frame>`) and `scripts/mosaic_slices.py`
    mosaicking, "verified with synthetic scenes and rasters only; a real multi-slice order and mosaic were NOT RUN". A
    `# nosec B310` comment was also added. **This changes plan output.** The string goes into `frame-plan.json`
    (`processing_requirements` of Nairobi ASCENDING/130 and Nakuru ASCENDING/130) and `frame-plan.md`. Because the
    plan id is derived from the content, the id changes too. No constant, threshold, geometry or selection logic
    changed: tracks, epochs, roles, coverage fractions and ward states are the same.
  * `quality.py` — AST differs in `entry_temporal_errors` (a non-dict `stacks` entry is now reported as `stack #N`, not
    skipped) and `entry_freshness` (an AOI is as fresh as its oldest stack's `last` date). The planner uses only
    `quality.MIN_EPOCHS` and `quality.MAX_GAP_DAYS`, which are unchanged. These changes cannot affect the plan.
* **Regeneration check (not a replacement).** Every input exists locally with its recorded SHA-256: the catalogue
  snapshot (all three GeoJSON files and `catalogue.json` `cf10c5b5…`), the ADM1 zip and the ADM3 zip, including their
  member SHA-256s. The plan was rebuilt offline with `frame_plan plan` into a scratch directory outside the repository,
  twice:
  * with the `3a43f04` planner modules: `frame-plan.json`, `frame-plan.md` and `wards.csv` are **byte-identical** to the
    committed files, and the plan id is again `frame-plan-20261204-a0c3353b056b`. The manifest differs only in
    `generated_utc`.
  * with the current modules: `wards.csv` is identical. `frame-plan.json` differs only in the two
    `processing_requirements` strings above and `plan_id` (`frame-plan-20261204-0ac85ae1f0d3`). `frame-plan.md`
    differs in its title line and those two lines.

  Neither rebuild is committed. The plan of record stays `frame-plan-20261204-a0c3353b056b`. Its two requirement lines
  about multi-slice ordering are the 2026-12-04 wording; §2 gives the current state.
* **What `verify` checks.** `python -m scripts.frame_plan verify ../docs/frame-plans/frame-plan-20261204-a0c3353b056b`
  (run from `backend/` with the insar venv) prints `…: frame plan verified` and exits 0. It checks the manifest
  format, the file list, each file's SHA-256 and size, and the plan id against the content. It does **not** compare
  `planner.code_sha256` with the current code, so a passing `verify` says nothing about the planner version. Use the
  table above for that. "Byte-identical" in the paragraph above this one holds for the `3a43f04` planner. With the
  current planner, the same inputs give a different plan id.

## 4. The generated plan summary (`frame-plan.md`, verbatim)

Format `pe-insar-frame-plan/1` · window 2024-12-01 … 2026-12-05 · catalogue: Alaska Satellite Facility (ASF DAAC) search API — Copernicus Sentinel-1 acquisition metadata (`https://api.daac.asf.alaska.edu/services/search/param`).

**Catalogue metadata only — nothing was ordered, downloaded or processed.** Every planned layer is `not_acquired` (ADR-0009). A covered ward is not a measured ward. Large-scale download, county-wide processing and real-data validation: NOT RUN — DEFERRED BY OWNER.

### Mombasa (`mombasa`)

Boundary feature `32016919B10079274489584` (KE-28), 226.5 km²; 29 wards assigned (22 straddle the county outline; assigned wards hold 91.87 % of the county area). Catalogue: 221 scenes, retrieved 2026-12-04T20:18:32Z, SHA-256 `a60919440d460d18…`.

| Track | Scenes | Epochs (all / regular) | First – last | Median / max interval (d) | Gaps > 36 d | ≥ 24 epochs | Stack footprint (% of county) | Scenes needed per epoch | Wards whole on ≥ 24 epochs | Role |
|---|---|---|---|---|---|---|---|---|---|---|
| ASCENDING/57 | 61 | 61 / 59 | 2024-12-03 – 2026-11-30 | 12.0 / 24 | 0 | yes | 43.62 | 1 | 9 / 29 | optional |
| ASCENDING/159 | 108 | 61 / 61 | 2024-12-10 – 2026-11-25 | 12.0 / 12 | 0 | yes | 100.00 | 1 | 29 / 29 | required |
| DESCENDING/6 | 52 | 51 / 51 | 2025-04-17 – 2026-12-03 | 12.0 / 24 | 0 | yes | 100.00 | 1 | 29 / 29 | required |

Ascending + descending decomposition plannable: **yes** — 29 of 29 wards are seen whole by an eligible stack in both directions; 100.00 % of the county lies inside required stacks of both directions; common window 2025-04-17 … 2026-11-25. planning only: east-west drift may be reported for a building only after BOTH stacks pass the pre-join gates and the join decomposes its pixel (scripts/join_insar.py, scripts/provenance.py); the descending record starts later than the ascending one, so the two velocities are estimated over different windows unless the ascending stack is cut to the common window.

- overlap ASCENDING/57 ∩ ASCENDING/159 (same direction (ascending)): 43.62 % of the county (98.8 km²)
- overlap ASCENDING/57 ∩ DESCENDING/6 (ascending+descending): 43.62 % of the county (98.8 km²)
- overlap ASCENDING/159 ∩ DESCENDING/6 (ascending+descending): 100.00 % of the county (226.5 km²)

Spatial gaps: 0.00 % of the county lies outside the required ascending stacks, 0.00 % outside the required descending stacks, 0.00 % outside both. Wards without a 24-epoch stack: none; ascending only: none; descending only: none.

Ward planning states: ascending+descending 29.

**ASCENDING/57** — platforms {'Sentinel-1A': 47, 'Sentinel-1D': 14}; slices a (frame 1163, 1 epochs), b (frame 1166, 60 epochs).
  - the stack's footprint holds 43.6 % of the county: the rest needs another track of the same direction (a separate stack with its own look geometry)
  - 2 irregular epoch(s) (coverage 43.1 – 43.4 % of the county against a median of 44.5 %): left out of the stack's footprint and temporal statistics
  - 1 epoch(s) were sliced off the nominal frame position (2024-12-27): pairs with them overlap only partly — review before ordering
  - epochs come from more than one Sentinel-1 unit: cross-platform pairs are assumed by the existing pairing (by track only) — NOT VERIFIED for this project
**ASCENDING/159** — platforms {'Sentinel-1A': 95, 'Sentinel-1D': 13}; slices a (frame 1163, 61 epochs), b (frame 1169, 47 epochs).
  - epochs come from more than one Sentinel-1 unit: cross-platform pairs are assumed by the existing pairing (by track only) — NOT VERIFIED for this project
**DESCENDING/6** — platforms {'Sentinel-1C': 47, 'Sentinel-1D': 5}; slices a (frame 605, 51 epochs).
  - epochs come from more than one Sentinel-1 unit: cross-platform pairs are assumed by the existing pairing (by track only) — NOT VERIFIED for this project

### Nairobi (`nairobi`)

Boundary feature `32016919B57908315498598` (KE-30), 704.9 km²; 85 wards assigned (14 straddle the county outline; assigned wards hold 95.65 % of the county area). Catalogue: 175 scenes, retrieved 2026-12-04T20:18:36Z, SHA-256 `edd553386fe48fcd…`.

| Track | Scenes | Epochs (all / regular) | First – last | Median / max interval (d) | Gaps > 36 d | ≥ 24 epochs | Stack footprint (% of county) | Scenes needed per epoch | Wards whole on ≥ 24 epochs | Role |
|---|---|---|---|---|---|---|---|---|---|---|
| ASCENDING/57 | 61 | 61 / 61 | 2024-12-03 – 2026-11-30 | 12.0 / 24 | 0 | yes | 91.37 | 1 | 81 / 85 | required |
| ASCENDING/130 | 60 | 59 / 59 | 2024-12-08 – 2026-11-23 | 12.0 / 24 | 0 | yes | 87.33 | 1 | 83 / 85 | required |
| DESCENDING/79 | 54 | 54 / 54 | 2025-04-10 – 2026-11-26 | 12 / 24 | 0 | yes | 100.00 | 1 | 85 / 85 | required |

Ascending + descending decomposition plannable: **yes** — 85 of 85 wards are seen whole by an eligible stack in both directions; 100.00 % of the county lies inside required stacks of both directions; common window 2025-04-10 … 2026-11-23. planning only: east-west drift may be reported for a building only after BOTH stacks pass the pre-join gates and the join decomposes its pixel (scripts/join_insar.py, scripts/provenance.py); the descending record starts later than the ascending one, so the two velocities are estimated over different windows unless the ascending stack is cut to the common window.

- overlap ASCENDING/57 ∩ ASCENDING/130 (same direction (ascending)): 78.71 % of the county (554.8 km²)
- overlap ASCENDING/57 ∩ DESCENDING/79 (ascending+descending): 91.37 % of the county (644.1 km²)
- overlap ASCENDING/130 ∩ DESCENDING/79 (ascending+descending): 87.33 % of the county (615.6 km²)

Spatial gaps: 0.00 % of the county lies outside the required ascending stacks, 0.00 % outside the required descending stacks, 0.00 % outside both. Wards without a 24-epoch stack: none; ascending only: none; descending only: none.

Ward planning states: ascending+descending 85.

**ASCENDING/57** — platforms {'Sentinel-1A': 47, 'Sentinel-1D': 14}; slices a (frame 1173, 1 epochs), b (frame 1176, 60 epochs).
  - the stack's footprint holds 91.4 % of the county: the rest needs another track of the same direction (a separate stack with its own look geometry)
  - 1 epoch(s) were sliced off the nominal frame position (2024-12-27): pairs with them overlap only partly — review before ordering
  - epochs come from more than one Sentinel-1 unit: cross-platform pairs are assumed by the existing pairing (by track only) — NOT VERIFIED for this project
**ASCENDING/130** — platforms {'Sentinel-1A': 47, 'Sentinel-1D': 13}; slices a (frame 1173, 59 epochs), b (frame 1176, 1 epochs).
  - the stack's footprint holds 87.3 % of the county: the rest needs another track of the same direction (a separate stack with its own look geometry)
  - 1 of 59 regular epochs need more than one along-track scene to cover the stack's footprint: per-slice interferograms must be mosaicked before clipping, or burst-based products ordered. scripts/hyp3_pipeline.py orders single-scene InSAR_GAMMA pairs and its job key (<direction><path>-<dates>) has no slice component — multi-slice ordering is NOT implemented
  - 1 epoch(s) were sliced off the nominal frame position (2024-12-20): pairs with them overlap only partly — review before ordering
  - epochs come from more than one Sentinel-1 unit: cross-platform pairs are assumed by the existing pairing (by track only) — NOT VERIFIED for this project
**DESCENDING/79** — platforms {'Sentinel-1C': 48, 'Sentinel-1D': 6}; slices a (frame 594, 53 epochs), b (frame 597, 1 epochs).
  - 1 epoch(s) were sliced off the nominal frame position (2025-04-10): pairs with them overlap only partly — review before ordering
  - epochs come from more than one Sentinel-1 unit: cross-platform pairs are assumed by the existing pairing (by track only) — NOT VERIFIED for this project

### Nakuru (`nakuru`)

Boundary feature `32016919B58088177642376` (KE-31), 7445.7 km²; 56 wards assigned (25 straddle the county outline; assigned wards hold 99.02 % of the county area). Catalogue: 280 scenes, retrieved 2026-12-04T20:18:42Z, SHA-256 `476327f86480ce93…`.

| Track | Scenes | Epochs (all / regular) | First – last | Median / max interval (d) | Gaps > 36 d | ≥ 24 epochs | Stack footprint (% of county) | Scenes needed per epoch | Wards whole on ≥ 24 epochs | Role |
|---|---|---|---|---|---|---|---|---|---|---|
| ASCENDING/130 | 119 | 60 / 59 | 2024-12-08 – 2026-11-23 | 12.0 / 24 | 0 | yes | 100.00 | 2 | 56 / 56 | required |
| DESCENDING/79 | 54 | 54 / 54 | 2025-04-10 – 2026-11-26 | 12 / 24 | 0 | yes | 9.62 | 1 | 2 / 56 | optional |
| DESCENDING/152 | 107 | 54 / 52 | 2025-05-09 – 2026-12-01 | 12 / 13 | 0 | yes | 100.00 | 1 | 56 / 56 | required |

Ascending + descending decomposition plannable: **yes** — 56 of 56 wards are seen whole by an eligible stack in both directions; 100.00 % of the county lies inside required stacks of both directions; common window 2025-05-09 … 2026-11-23. planning only: east-west drift may be reported for a building only after BOTH stacks pass the pre-join gates and the join decomposes its pixel (scripts/join_insar.py, scripts/provenance.py); the descending record starts later than the ascending one, so the two velocities are estimated over different windows unless the ascending stack is cut to the common window.

- overlap ASCENDING/130 ∩ DESCENDING/79 (ascending+descending): 9.62 % of the county (716.1 km²)
- overlap ASCENDING/130 ∩ DESCENDING/152 (ascending+descending): 100.00 % of the county (7445.7 km²)
- overlap DESCENDING/79 ∩ DESCENDING/152 (same direction (descending)): 9.62 % of the county (716.1 km²)

Spatial gaps: 0.00 % of the county lies outside the required ascending stacks, 0.00 % outside the required descending stacks, 0.00 % outside both. Wards without a 24-epoch stack: none; ascending only: none; descending only: none.

Ward planning states: ascending+descending 56.

**ASCENDING/130** — platforms {'Sentinel-1A': 93, 'Sentinel-1D': 26}; slices a (frame 1173, 58 epochs), b (frame 1178, 60 epochs), c (frame 1181, 1 epochs).
  - 58 of 59 regular epochs need more than one along-track scene to cover the stack's footprint: per-slice interferograms must be mosaicked before clipping, or burst-based products ordered. scripts/hyp3_pipeline.py orders single-scene InSAR_GAMMA pairs and its job key (<direction><path>-<dates>) has no slice component — multi-slice ordering is NOT implemented
  - 1 irregular epoch(s) (coverage 88.2 – 88.2 % of the county against a median of 100.0 %): left out of the stack's footprint and temporal statistics
  - 1 epoch(s) were sliced off the nominal frame position (2024-12-20): pairs with them overlap only partly — review before ordering
  - epochs come from more than one Sentinel-1 unit: cross-platform pairs are assumed by the existing pairing (by track only) — NOT VERIFIED for this project
**DESCENDING/79** — platforms {'Sentinel-1C': 48, 'Sentinel-1D': 6}; slices a (frame 594, 53 epochs), b (frame 597, 1 epochs).
  - the stack's footprint holds 9.6 % of the county: the rest needs another track of the same direction (a separate stack with its own look geometry)
  - 1 epoch(s) were sliced off the nominal frame position (2025-04-10): pairs with them overlap only partly — review before ordering
  - epochs come from more than one Sentinel-1 unit: cross-platform pairs are assumed by the existing pairing (by track only) — NOT VERIFIED for this project
**DESCENDING/152** — platforms {'Sentinel-1C': 97, 'Sentinel-1D': 10}; slices a (frame 588, 52 epochs), b (frame 593, 52 epochs), c (frame 597, 2 epochs).
  - 2 irregular epoch(s) (coverage 0.4 – 0.4 % of the county against a median of 100.0 %): left out of the stack's footprint and temporal statistics
  - 2 epoch(s) were sliced off the nominal frame position (2025-04-15, 2025-04-27): pairs with them overlap only partly — review before ordering
  - epochs come from more than one Sentinel-1 unit: cross-platform pairs are assumed by the existing pairing (by track only) — NOT VERIFIED for this project

### Limitations and assumptions

- catalogue metadata only: nothing was ordered, downloaded or processed; every planned layer is `not_acquired` (ADR-0009)
- coherence, measured-pixel fractions, closure and velocity uncertainty are properties of processed stacks and are NOT known from a catalogue — a covered ward is not a measured ward (R-08: vegetated rural wards may decorrelate)
- scene footprints are the catalogue's four-corner SLC outlines, not burst-level valid-data masks; burst-level coverage was not evaluated
- boundaries are the interim operational sources of ADR-0012 (geoBoundaries): not legally authoritative; the ward file is a third-party compilation, carries no county attribute, is not edge-matched to the county file, and its licence is NOT VERIFIED (03 DS-ADM-001)
- an 'epoch' is one pass (absolute orbit) of one track; its date is the UTC date of its first scene
- the window is the catalogue query's (2024-12-01 … 2026-12-05); availability outside it was not queried
- the catalogue lists what was acquired and archived at retrieval time; future acquisitions are not planned here
- GACOS grid coverage, HyP3 credit cost, storage and compute sizing are not part of this plan
- large-scale download, county-wide processing and real-data validation: NOT RUN — DEFERRED BY OWNER
