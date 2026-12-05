# County Sentinel-1 frame plan `frame-plan-20261204-a0c3353b056b`

Format `pe-insar-frame-plan/1` · window 2024-12-01 … 2026-12-05 · catalogue: Alaska Satellite Facility (ASF DAAC) search API — Copernicus Sentinel-1 acquisition metadata (`https://api.daac.asf.alaska.edu/services/search/param`).

**Catalogue metadata only — nothing was ordered, downloaded or processed.** Every planned layer is `not_acquired` (ADR-0009). A covered ward is not a measured ward. Large-scale download, county-wide processing and real-data validation: NOT RUN — DEFERRED BY OWNER.

## Mombasa (`mombasa`)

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

## Nairobi (`nairobi`)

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

## Nakuru (`nakuru`)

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

## Limitations and assumptions

- catalogue metadata only: nothing was ordered, downloaded or processed; every planned layer is `not_acquired` (ADR-0009)
- coherence, measured-pixel fractions, closure and velocity uncertainty are properties of processed stacks and are NOT known from a catalogue — a covered ward is not a measured ward (R-08: vegetated rural wards may decorrelate)
- scene footprints are the catalogue's four-corner SLC outlines, not burst-level valid-data masks; burst-level coverage was not evaluated
- boundaries are the interim operational sources of ADR-0012 (geoBoundaries): not legally authoritative; the ward file is a third-party compilation, carries no county attribute, is not edge-matched to the county file, and its licence is NOT VERIFIED (03 DS-ADM-001)
- an 'epoch' is one pass (absolute orbit) of one track; its date is the UTC date of its first scene
- the window is the catalogue query's (2024-12-01 … 2026-12-05); availability outside it was not queried
- the catalogue lists what was acquired and archived at retrieval time; future acquisitions are not planned here
- GACOS grid coverage, HyP3 credit cost, storage and compute sizing are not part of this plan
- large-scale download, county-wide processing and real-data validation: NOT RUN — DEFERRED BY OWNER
