# 09 — Milestone 3: environmental and geographic foundation — quality assurance, integration and acceptance

> Assessment date: **2026-11-24**. The data assessed is the acquired M3 inventory under
> `$PE_M3_DATA_ROOT` (default `~/.local/share/pe-m3-inputs`); it was read-only throughout.
>
> - Tool: `dev/m3qa`. Integration: `twin/ingest_m3.py` with migration `0003`.
> - Machine-readable evidence: `dev/bench/results/m3/` (see §10).
> - Every number below comes from those outputs. Synthetic test results (§9) are kept separate from
>   real-data results.

## 1. Decision

**M3 is PARTIALLY ACCEPTED — not complete.**

The environmental and geographic foundation **is not yet ready** to support the building inventory
(M4) and real Sentinel-1 processing (M7). Six mandatory gates fail or are unverified. Each has a
measured blocker and a specific remediation (§8). Four of the six are fixable without acquiring new
data.

| Gate | Status | Blocker (measured) |
|---|---|---|
| Inventory and integrity | **FAIL** | (a) HydroBASINS / HydroRIVERS dataset records have **empty `items` lists** although their file records exist; (b) the OCHA archive is **not registered** in `manifest.json`; (c) the DEM records say "**10 arc-second**", the rasters are 1 arc-second. All 824 recorded files match their size and SHA-256 |
| Boundaries | PASS WITH LIMITATIONS | Both sources valid, 47/47; neither legally definitive (ADR-0012 OPEN); geoBoundaries has no ADM0 for its own containment/gap test |
| Copernicus DEM GLO-30 | **NOT VERIFIED** (data checks PASS) | Vertical accuracy: no benchmarks (R-03). NoData 0 %, coverage 100 %, grid aligned, labelled DSM |
| ESA WorldCover 2021 | PASS | — |
| SoilGrids 2.0 | **FAIL** | The WCS subsets are **resampled off the native 250 m lattice** (pixel sizes 249.77–250.31 m; origins off-lattice). The values are not native cells |
| CHIRPS v3 | PASS | — (third-party mirror retrieval documented) |
| HydroBASINS | PASS WITH LIMITATIONS | 801 invalid L12 geometries Africa-wide (repaired with buffer(0) before use); selection reproduced exactly |
| HydroRIVERS | PASS | — |
| Processing extents | **FAIL** | The "2 km" buffer is **1,733–2,307 m on the ground** (built in EPSG:6933, an equal-*area* projection) |
| Slope derivatives (07 M3 output) | **NOT VERIFIED** | Not produced; depends on the ADR-0005 storage decision |
| Database integration | PASS for accepted layers; incomplete overall | Accepted layers ingested and verified on a disposable database; failing layers withheld by design (§6) |

## 2. Inventory (measured)

| Dataset | Files | Bytes | Integrity |
|---|---|---|---|
| CHIRPS v3 monthly (M3-extent crops) | 550 | 19.6 MB | 550/550 size + SHA-256; 1981.01–2026.10 continuous, 0 missing, 0 duplicate |
| Copernicus DEM GLO-30 | 11 | — | 11/11 |
| ESA WorldCover 2021 v200 | 6 | — | 6/6 |
| SoilGrids 2.0 | 252 | — | 252/252; 3 × 7 × 6 × 2 combinations complete and unique |
| geoBoundaries KEN ADM1 | 2 (archive + metadata) | — | 2/2; 47 features |
| OCHA COD-AB Kenya | 1 archive + metadata | 6.96 MB | SHA-256 equals `source_metadata.json`; **no manifest record**; 47 ADM1 features |
| HydroBASINS v1c | 1 | 549 MB | SHA-256 ok; ZIP CRC ok; **dataset `items` empty** |
| HydroRIVERS v1.0 | 1 | 116 MB | SHA-256 ok; ZIP CRC ok; **dataset `items` empty** |
| Processing extents | 1 | 0.47 MB | SHA-256 ok |

Total hashed: **824 files, 1.80 GB**, all matching.

Other content, classified rather than judged:

- 3 logs;
- 2 lock files;
- the CHIRPS mirror-manifest provenance copy;
- the OCHA manual-download README;
- an **incomplete** Survey of Kenya/WWF `.part` file — **not an accepted source**;
- 3 empty directories: `licences/`, and the legacy `chirps-v3/monthly-africa` and
  `chirps_v3/monthly_africa`.

**CHIRPS provenance.** All 550 records identify the BaobabTech third-party mirror as the retrieval
provider and record the upstream CHC URL. None claims a locally verified full-source hash. Only
1981.01 has a separately downloaded, verified full source file (acquisition evidence).

## 3. Sources and licences (as recorded; not legal review)

| Source | Licence evidence found | Status |
|---|---|---|
| geoBoundaries KEN ADM1 (`KEN-ADM1-32016919`, source RCMRD) | "Public Domain" in the acquired metadata | recorded; legal review pending (ADR-0008) |
| OCHA COD-AB Kenya (geometry 2018-07-03, accuracy review 2025-01-28) | "CC BY-IGO" in `source_metadata.json` | recorded |
| ESA WorldCover 2021 v200 | "CC-BY 4.0" in every tile's metadata | recorded |
| CHIRPS v3 | CC BY 4.0 / public domain (CHC statement quoted by the mirror) | recorded |
| Copernicus DEM, SoilGrids 2.0, HydroBASINS, HydroRIVERS | no licence text acquired (`licences/` is empty) | **NOT VERIFIED** |

## 4. Coverage and quality (real data, county geometries)

**Method.**

- A pixel belongs to a zone when its **centre** lies inside the zone polygon (GDAL rasterisation,
  `ALL_TOUCHED=FALSE`), evaluated in the raster's own CRS.
- Geographic coverage is measured as area(zone ∩ raster footprint) / area(zone), in EPSG:6933.
- Zones per county: the geoBoundaries county (operational baseline), the OCHA county (sensitivity),
  and the county's processing extent (the 05 §6.5 NoData scope).
- All reads are bounded row blocks. Peak memory for the whole run was ≈ 409 MiB in the final runs (§7).

| Layer | Nairobi | Mombasa | Nakuru | Threshold (authority) |
|---|---|---|---|---|
| DEM NoData, all 3 zones | 0 % | 0 % | 0 % | ≤ 1 % (05 §6.5, APPROVED) — PASS |
| DEM coverage | 100 % | 100 % | 100 % | 100 % — PASS |
| DEM range in county, m | 1459–1954 | 0–120.5 | 1466–3082 | −50…5300 (PROPOSED) — PASS |
| WorldCover NoData, all 3 zones | 0 % | 0 % | 0 % | ≤ 5 % (05 §6.5, APPROVED) — PASS |
| WorldCover invalid classes | 0 | 0 | 0 | 0 (PRODUCT) — PASS |
| SoilGrids inferred NoData (processing extent, 0–5 cm) | 3.95 % | 4.05 % | 1.73 % | ≤ 10 % (**PROPOSED** — no approved threshold) |
| SoilGrids coverage, all 3 zones | 100 % | 100 % | 100 % | 100 % — PASS |
| CHIRPS cells in county / months with value | 23 / 550 | 8 / 550 | 237 / 550 | 550 months — PASS |
| CHIRPS county mean monthly rainfall (mean of 550 months), mm | 76.0 | 110.1 | 90.2 | informational |

**DEM (DSM).**

- No NoData value is declared in the files. Zero is **not** treated as NoData: it is sea level, and
  Mombasa has 5,172 zero-valued pixels in the county.
- The −32767 handbook fill value does not occur. The handbook text was not re-read in M3, so that
  value's documentation is NOT VERIFIED.
- The layer is labelled a Digital **Surface** Model.
- Tiles are point-registered (half-pixel origin) and abut without overlap. 0 misaligned tiles.

**WorldCover.**

- NoData is 0, as declared.
- The legend is present.
- 6 tiles on the 1/12000° grid, with no overlap.
- Example class shares (Nakuru processing extent): tree 29.9 %, grassland 25.6 %, cropland 22.7 %,
  shrub 18.0 %, water 1.7 %, built-up 1.6 %.
- Example class share (Nairobi county): built-up 31.4 %.

**SoilGrids.**

- CRS: native WGS84 Interrupted Goode Homolosine, custom WKT. It is accepted without an EPSG code;
  for transformations PROJ uses the equivalent `+proj=igh`.
- All 84 files per county share one grid, and mean and uncertainty layers are aligned.
- No NoData is declared. Fill is **inferred** from cells where pH = 0 and bulk density = 0 (physically
  impossible). Those cells are 0 in every mean layer, and 32767 in uncertainty layers except SOC (0).
- Texture closure: clay + sand + silt = 999–1001 g/kg in every non-fill cell.
- 0 implausible values.
- Units and scaling, and the uncertainty semantics ((Q95 − Q05) / Q50 ×10), are recorded per
  property. They come from product documentation that was not re-read in M3.
- **FAIL:** the declared 250 m is not the actual resolution, and the grid is not on the native
  lattice. The WCS resampled each subset; the method is NOT VERIFIED.

**CHIRPS.**

- 550 identical 92 × 95 EPSG:4326 Float32 grids at the stored float32 0.05° cell size.
- NoData −9999.
- 0 negative or non-finite values.
- At 0.05° (about 5.5 km), Mombasa county holds only 8 cell centres, so county statistics there are
  coarse.

## 5. Boundaries, hydrology and processing extents

### 5.1 Boundaries

- **Validity.** Both sources: 47 features, 0 null / empty / invalid / non-polygon geometries, 47
  unique codes, EPSG:4326.
- **Crosswalk.** A spatial crosswalk matches all 47 counties one-to-one, with a minimum IoU of 0.827.
  Names differ only for Tharaka ↔ Tharaka-Nithi.
- **Codes are not interchangeable.** Only **2 of 47** matched counties have equal code digits. For
  example, OCHA KE030 is Baringo, while geoBoundaries KE-30 is Nairobi. The database keeps both code
  systems side by side (`admin_unit_source_code`).
- **Discrepancy.** National area-weighted IoU is **98.21 %**. Symmetric difference as a share of the
  union:

  | County | Symmetric difference | geoBoundaries area | OCHA area |
  |---|---|---|---|
  | Nairobi | **6.67 %** | 704.9 km² | 707.5 km² |
  | Mombasa | **9.93 %** | 226.5 km² | 233.6 km² |
  | Nakuru | **2.45 %** | 7,445.6 km² | 7,487.1 km² |

  The database's geodesic areas agree to 0.01 km².
- **05 §6.4, OCHA.** Containment in its own ADM0 is 100 %; sibling overlaps 0 %; gaps 0 %. PASS.
- **05 §6.4, geoBoundaries.** Overlaps are 0 %. Against the *OCHA* national outline, 4 counties are
  below 99.5 % containment and there is 1,256 km² (0.21 %) of gap. This is informational only,
  because no geoBoundaries ADM0 was acquired.

**Operational consequences.**

- All three OCHA target counties lie entirely inside the geoBoundaries-based extents (0 km² outside).
- Using OCHA to seed the catchment selection would drop one Mombasa basin and add one Nakuru basin
  (138.9 km²).
- County-level raster statistics differ only marginally between the two sources; per-zone values are
  in `acceptance.json`.
- The **boundary-authority decision is unresolved** (ADR-0012 OPEN). geoBoundaries remains the
  operational baseline, not a legal boundary.

### 5.2 Hydrology

**HydroBASINS v1c.**

- 12 levels with the documented attributes, EPSG:4326, polygons.
- HYBAS_ID unique; 0 dangling NEXT_DOWN at any level.
- A full validity scan of Level 12 found **801 invalid geometries Africa-wide**. Levels 1–11 have
  ≤ 3 each within the study region. They are repaired before use.
- **The upstream selection was reproduced independently and exactly**, with the documented method
  (exact county intersection, then recursive NEXT_DOWN tracing):

  | County | Seeds | Closure |
  |---|---|---|
  | Nairobi | 16 | 33 |
  | Mombasa | 10 | 42 |
  | Nakuru | 94 | 107 |

  Each selection is identical to the recorded one, and upstream-closed (0 inflows).

**HydroRIVERS v1.0.**

- 1,527,551 reaches, unique IDs, 0 dangling NEXT_DOWN.
- 11,570 study-region reaches, all valid.
- 100 % of the length of reaches in the selected basins lies inside the extents.
- 0 reaches from outside drain into a selection.
- Selected basins with no mapped river: 1 in Mombasa and 4 in Nakuru. That is expected: HydroRIVERS
  only maps upland ≥ 10 km².

### 5.3 Processing extents

The artifact passes on identity, validity and containment:

- 3 features with geoBoundaries ISO codes KE-30, KE-28 and KE-31, with 33, 42 and 107 basins,
  Level 12, 2 km.
- Valid geometries.
- Each extent contains its county and every selected catchment (0 km² outside).

**It fails the 2 km buffer.** Sampled ground distance from county ∪ catchments to the extent
boundary, in a local azimuthal-equidistant CRS:

| County | Min | Median | Max |
|---|---|---|---|
| Nairobi | 1,733 m | 2,047 m | 2,307 m |
| Mombasa | 1,736 m | 1,886 m | 2,303 m |
| Nakuru | 1,734 m | 2,118 m | 2,308 m |

**Cause.** The extent was built with `Buffer(2000)` in **EPSG:6933**, a cylindrical **equal-area**
projection with a standard parallel at 30°. Near the equator, 2,000 projected metres are about
2.31 km east–west and 1.73 km north–south on the ground.

**Correction.** It is not applied; the original is preserved. A **candidate** geodesic extent was
built: 2 km in a local AEQD CRS per county. Its measured ground buffer is
1,998.7–2,000.0 m in every direction; the 1.3 m shortfall is the chord sag of 32 segments per
quadrant. It changes the areas by:

| County | Added | Removed |
|---|---|---|
| Nairobi | +25.5 km² | −34.5 km² |
| Mombasa | +44.4 km² | −29.0 km² |
| Nakuru | +52.0 km² | −124.6 km² |

Coverage of the candidate extents by the acquired rasters:

- DEM and WorldCover: 100 %.
- CHIRPS: 100 %, except Nakuru at 99.9989 %.
- SoilGrids: 99.968–99.994 %.

So adopting the candidate would need small SoilGrids and CHIRPS re-extractions. The candidate is
written by the validator to `OUT/candidate_…geojson`. It is not committed, because it contains
HydroBASINS geometry under an unverified redistribution licence.

The acquisition script's comment ("EPSG:6933 … suitable for the specified 2 km buffer",
`dev/scripts/download_m3_environmental.py` `load_gis_inputs`) is the documented source of this
discrepancy. The script was not changed in this milestone.

## 6. Integration into the M2 spatial core

**What exists.** Migration `0003_environmental_foundation.sql` (twin schema version 3) adds:

- 9 M3 `data_source` rows, with licences as recorded (`licence_verified = false`);
- `admin_unit_source_code`, a per-source code crosswalk;
- `hydro_catchment`;
- `processing_extent`, which records its construction, measured ground buffer and QA gate;
- `v_admin_boundary_by_source`.

The new tables are append-only with guards, and are registered in `ops/db/privileges.py` `TWIN`.
Everything else reuses M2:

- `admin_unit` and `admin_boundary_version` for boundaries;
- `coverage_record` for coverage (ADR-0009);
- `dataset_generation` / `processing_run` / `processing_input` / `provenance` for lineage.

**Rasters are not stored in PostGIS** (ADR-0001). They are indexed by a **static STAC 1.0
catalogue** written by the validator: 819 items with checksums, grid and NoData (ADR-0005: static
first). The asset hrefs are local `file://` URIs, because no object-storage provider is approved.

**`python -m PE.twin.ingest_m3 BUNDLE` behaviour:**

- It authenticates the bundle by its SHA-256. A gate edited after validation is refused.
- It ingests **only layers whose gate is PASS / PASS WITH LIMITATIONS**.
- Every layer, accepted or not, gets a provenance record (`review_state`, gate, failing checks as
  limitations) and its hashed inputs.
- It writes coverage as `validated` / `validated_with_limitations` for accepted layers, and
  `processed_awaiting_qc` otherwise.
- It runs in one transaction, as the runtime role, after the readiness gate.
- Re-ingesting the same bundle is a no-op. A new bundle is a new generation; earlier versions remain.

**Real-data result** (disposable throwaway cluster, PostgreSQL 14.24 / PostGIS 3.2.0; 3 fresh
databases, identical results):

| Ingested | Count |
|---|---|
| Kenya + 47 counties | 48 admin units |
| geoBoundaries boundary versions | 47 |
| Crosswalk codes (geoBoundaries + OCHA) | 94 |
| Coverage records | 72 |
| Provenance records | 9 |
| Hashed input files | 825 |
| **Withheld by their gates** | OCHA geometries (unregistered), catchments (manifest `items`), processing extents (buffer), SoilGrids (resampled) and DEM (label) coverage as `processed_awaiting_qc` |

All 5 post-ingestion verification counts are 0:

- boundary rows without source and version;
- catchments without provenance;
- extents not containing their catchments;
- layers without hashed inputs;
- validated coverage without an accepted gate.

05 §6.4 "source traceability 100 %": **PASS** for every ingested boundary row.

## 7. Performance (measured; no approved budget exists for bulk validation — proposed targets marked)

**Environment.** WSL2, 8 logical CPUs, 7.6 GiB RAM, GDAL 3.4.1, PROJ 8.2.1, Python 3.10.12. The data
was on local disk, and the page cache was **warm** (files read by earlier runs), so cold-cache
throughput is NOT MEASURED.

| Measurement | Result |
|---|---|
| Full validation, real inventory (3 runs) | 93.4 / 95.0 / 96.9 s wall (median 95.0 s); peak RSS ≈ 409 MiB each; outputs byte-identical across runs |
| SHA-256 of 824 files / 1.80 GB | ~250 MB/s (warm cache) |
| WorldCover window reads (3 counties × 3 zones) | 574 MB decoded in ≈ 14.5 s |
| DEM window reads | 207 MB in ≈ 4.1 s |
| HydroBASINS full L12 scan + L01–11 + selection | ≈ 41–48 s (the largest phase) |
| HydroRIVERS full scan (1.53 M reaches) | ≈ 23–28 s |
| Temporary extraction | 0 B (archives read through `/vsizip/`) |
| Output size | 13 MB (STAC 819 items, reports, bundle) |
| Real-bundle ingestion (3 fresh DBs) | 3.66 / 3.70 / 3.83 s; re-ingest no-op 0.12–0.14 s; 22 MB database |
| Spatial queries as `twin_api` (600 each, after 20 warm-up) | county point identify median 1.56 ms, P95 3.03 ms; geodesic county area median 4.51 ms, P95 9.22 ms; coverage lookup median 1.20 ms, P95 2.42 ms |

**Proposed targets (not approved).**

- Full validation ≤ 10 min on this reference machine.
- Peak RSS ≤ 1.5 GiB.
- Ingestion ≤ 60 s.

All are met as measured. There is no earlier implementation to compare against, so before/after
comparison is NOT APPLICABLE.

**Bottleneck.** The HydroBASINS full Level-12 geometry scan, which is required for the full validity
count.

## 8. Path to acceptance (measurable)

| # | Blocker | Remediation | Done when |
|---|---|---|---|
| 1 | HydroBASINS / HydroRIVERS `items` empty | Re-register both datasets with the acquisition tooling's `add_record` (no download) | `inventory.hydro*.relationships` PASS |
| 2 | OCHA unregistered | Register the existing archive and metadata in `manifest.json` through the acquisition tooling | `inventory.ocha_codab_ken.manifest_record` PASS; OCHA boundaries ingest (tested: `test_both_boundary_sources_are_versioned_side_by_side_when_accepted`) |
| 3 | DEM label "10 arc-second" | Reviewed manifest annotation correcting `source_version` to 1 arc-second | `inventory.copernicus_dem_glo30_public.metadata.resolution_label` PASS |
| 4 | Processing-extent buffer | Review and adopt the geodesic candidate as a **new versioned artifact** (keep the original); re-crop CHIRPS for Nakuru (+0.001 %) | `extents.buffer.*` min ≥ 1,995 m |
| 5 | SoilGrids resampled | Re-acquire native-lattice windows (for example `/vsicurl/` reads of the ISRIC SoilGrids 2.0 VRT / COGs for the candidate extents), as was done for CHIRPS | `rasters.soilgrids_2.resolution` and `.native_lattice` PASS |
| 6 | Slope derivatives | Decide ADR-0005 storage; compute slope from the DSM per extent in a metric CRS (documented DSM caveat), publish as COG + STAC item | `outputs.slope_derivatives` PASS |
| 7 | DEM vertical accuracy | Obtain surveyed / GNSS benchmarks (R-03) | report the RMSE; until then NOT VERIFIED |
| 8 | Licences (DEM, SoilGrids, HydroSHEDS) | Acquire the licence texts into `licences/`; legal review (ADR-0008) | `licence_verified = true` per source |

Items 1–3 need no new data. Items 4–5 need small, targeted re-extraction. Items 6–8 are external
decisions or data.

## 9. Test evidence (separated)

**Synthetic, offline.**

- `dev/m3qa/tests`: 21 tests, all passing. They cover manifest and hash errors, duplicate and
  missing periods, raster CRS / alignment / NoData / invalid values, boundary validity and
  crosswalk, SoilGrids completeness and native CRS, HydroBASINS selection and closure, HydroRIVERS
  topology, buffer construction (geodesic passes, EPSG:6933 fails), determinism, and failure
  handling (missing source → BLOCKED).
- `twin/tests/test_ingest_m3.py`: 10 tests on throwaway clusters with a synthetic bundle. They cover
  ingestion, the boundary crosswalk, gating, idempotency, history, atomic rollback, tamper refusal,
  append-only and role limits, GiST use, and refusal of an unready database.

**Real data.**

- Full validation of the acquired inventory, three runs.
- Ingestion of the real bundle into three disposable databases (§6–§7).

**Not executed.**

- Cold-cache performance (it needs a cache drop with root).
- Validation on a second machine.
- Any live or production database: none was touched.

## 10. Evidence files

| File | Content |
|---|---|
| `dev/bench/results/m3/acceptance.json` | every check: requirement, threshold, authority, measured, status, evidence (real run) |
| `dev/bench/results/m3/acceptance.md` | the same, rendered |
| `dev/bench/results/m3/performance.json` | phases, throughput, peak RSS, environment (real run) |
| `dev/bench/results/m3/performance-runs.json` | three full real runs: wall time, peak RSS, determinism |
| `dev/bench/results/m3/real-ingestion.json` | real-bundle ingestion into 3 disposable databases, verification, spatial-query timings |

The ingest bundle and the candidate extents are **not** committed: they contain boundary and
HydroBASINS geometries whose redistribution terms are NOT VERIFIED. Regenerate them with
`dev/m3qa/README.md`.
