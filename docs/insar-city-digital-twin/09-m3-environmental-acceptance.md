# 09 — Milestone 3: environmental and geographic foundation — quality assurance, integration and acceptance

> **Current status (2026-11-24, final remediation): technical ACCEPTED WITH LIMITATIONS; external distribution NOT CLEARED (legal review pending) — see §F.** §R is the first remediation, §1–§10 the original assessment.

> Assessment date: **2026-11-24**. The data assessed is the acquired M3 inventory under
> `$PE_M3_DATA_ROOT` (default `~/.local/share/pe-m3-inputs`); it was read-only throughout.
>
> - Tool: `dev/m3qa`. Integration: `twin/ingest_m3.py` with migration `0003`.
> - Machine-readable evidence: `dev/bench/results/m3/` (see §10).
> - Every number below comes from those outputs. Synthetic test results (§9) are kept separate from
>   real-data results.

## F. Final remediation and integration (2026-11-24) — current status

> This section supersedes §R and §1. §R (first remediation) and §1–§10 (original assessment) are kept unchanged as history.
> Evidence: `dev/bench/results/m3/final/` — `m3-final-acceptance.json` / `.md` (every file with its SHA-256).
> Owner decisions applied: the M3 final remediation brief (§3–§4), transcribed into `dev/m3qa/owner-decisions.json` with citations.

### F.1 Decision: technical **ACCEPTED WITH LIMITATIONS** — external distribution **NOT CLEARED (legal review pending)**

**Technical status.** Every mandatory technical gate is PASS, or PASS WITH LIMITATIONS backed by a recorded owner decision.

**Distribution.** M3 technical acceptance is **not** approval to publish, export to customers, or commercially redistribute third-party source data or derivatives. The owner-handled legal review (ADR-0008) is **PENDING** for every source.

| Gate | Status | Basis |
|---|---|---|
| boundaries | **PASS WITH LIMITATIONS** | boundary_authority_adr0012; internal_engineering_use_authorized |
| chirps_v3 | **PASS** | all checks PASS |
| dem_glo30 | **PASS WITH LIMITATIONS** | dem_vertical_accuracy_not_obtainable; internal_engineering_use_authorized |
| hydrobasins | **PASS WITH LIMITATIONS** | internal_engineering_use_authorized |
| hydrorivers | **PASS WITH LIMITATIONS** | hydrorivers_unattributed_catchments; internal_engineering_use_authorized |
| inventory_and_integrity | **PASS** | all checks PASS |
| phases_ran | **PASS** | all checks PASS |
| processing_extents | **PASS WITH LIMITATIONS** | own checks all PASS; limitations inherited from boundaries, hydrobasins |
| slope_derivatives | **PASS WITH LIMITATIONS** | own checks all PASS; limitations inherited from boundaries, dem_glo30, hydrobasins |
| soilgrids_2 | **PASS** | all checks PASS |
| worldcover_2021 | **PASS** | all checks PASS |

Check totals: {"BLOCKED": 0, "FAIL": 3, "INFORMATIONAL": 15, "NOT_VERIFIED": 0, "PASS": 236, "PASS_WITH_LIMITATIONS": 7}. `historical.*` checks (superseded WCS SoilGrids) are recorded but gate nothing.

### F.2 Technical remediation and verification

**CHIRPS (owner decision: correct the gap).**

- **Method.** All 550 months were re-cut from the same CHIRPS v3.0 release and the same mirror URLs (each month's manifest record), using the original method: GDAL `/vsicurl/` range reads, `gdal_translate -srcwin` over whole source pixels, Float32, NoData −9999.
- **Grid.** The new window is 94 × 98 cells (srcwin 4303 1189 94 98) on the same 0.05° lattice.
- **Verification.** Every month passed three checks: its remote size equals the mirror-published size; its geotransform lies on the lattice; and **its overlap with the original 92 × 95 crop is bit-identical**. No value was interpolated or synthesised.
- **Coverage.** All three corrected extents are covered: {"Mombasa": {"county_geoboundaries": 100.0, "county_ocha": 100.0, "processing_extent": 100.0}, "Nairobi": {"county_geoboundaries": 100.0, "county_ocha": 100.0, "processing_extent": 100.0}, "Nakuru": {"county_geoboundaries": 100.0, "county_ocha": 100.0, "processing_extent": 100.0}}. Uncovered area: none.
- **Periods.** 1981.01–2026.10, continuous (PASS).
- **History.** The original crops are unchanged and registered as superseded history.

**SoilGrids (owner decision: provider mask is the reference).**

- **Provider-mask check.** 252 of 252 outputs were re-read against a fresh download of the provider's source grid. Cell-for-cell differences: 0. Target NoData where the provider holds a value: **0**. Target value where the provider has NoData: 0. Valid zero cells in the outputs: 0 (none occur in these windows; zero is never treated as NoData — only the provider-declared NoData value is).
- **Spatial distribution.** NoData is provider masking only (non-soil cells such as built-up land and water). Its regions inside each extent are:
  - Mombasa: 23 regions; largest 3591 cells (94.3 % of missing cells); 8 isolated cells; per-layer NoData 3.91–3.91 %; 0 layers whose mask differs from the first layer's.
  - Nairobi: 95 regions; largest 2074 cells (69.4 % of missing cells); 27 isolated cells; per-layer NoData 3.93–3.93 %; 0 layers whose mask differs from the first layer's.
  - Nakuru: 70 regions; largest 2187 cells (49.9 % of missing cells); 20 isolated cells; per-layer NoData 1.71–1.71 %; 0 layers whose mask differs from the first layer's.
- **Detail.** Per county / property / depth / statistic shares are in `acceptance.json` `sections.rasters.soilgrids_2.nodata_breakdown`.
- **Other checks.** Grid, CRS, lattice, NoData declaration, units, physical bounds, texture closure and mean vs uncertainty: lattice PASS, crs PASS, nodata_declaration PASS, scale PASS, physical_bounds PASS, texture_closure PASS, mean_vs_uncertainty PASS, coverage PASS.

**Processing extents (owner-approved ±1.0 m).** Ground distance was measured exactly (AEQD centred on each sample) every 250 m along every ring, in 8 directions, with edges densified to ≤ 0.0005°.

| County | Samples | Min m | Max m | Mean m | Max \|error\| m | Status |
|---|---|---|---|---|---|---|
| Nairobi | 1,021 | 1,999.943 | 2,000.004 | 1,999.995 | 0.057 | PASS |
| Mombasa | 1,321 | 1,999.945 | 2,000.032 | 1,999.992 | 0.055 | PASS |
| Nakuru | 3,004 | 1,999.889 | 2,000.002 | 1,999.976 | 0.111 | PASS |

**HydroRIVERS (owner-approved limitation).**

- Nakuru catchments with no attributed reach: [1120044500, 1120047610, 1122079580, 1122080990].
- Geometric crossings by other basins' reaches: {"1120044500": 3, "1120047610": 4, "1122079580": 1, "1122080990": 1}. They are recorded separately; no attribution was changed and no geometry was invented.
- Mombasa: 1 catchment without a reach is explained by the product rule (UP_AREA < 10 km²).
- An absent attributed reach does not prove the absence of a watercourse. HydroRIVERS is not a complete stream inventory.

**DEM / slope (owner-approved limitation).**

- Provider specification (provider-reported, global): {"absolute_horizontal": "Absolute horizontal accuracy < 6m (90% circular error)", "absolute_vertical": "Absolute vertical accuracy < 4m (90% linear error)", "relative_vertical": "Relative vertical accuracy < 2m for slopes below or equal 20%; < 4m for slopes above 20%"}.
- Local vertical accuracy is **not independently verified**. The DEM is a DSM; slope is surface-model slope.
- Slope checks: grid PASS, encoding PASS, values PASS, coverage PASS, edges PASS, surface_label PASS, catalogue PASS, provenance PASS.

**Licences.** Internal readiness is recorded per source; external distribution is PENDING LEGAL REVIEW for all (03 §M3).

### F.3 Database (disposable; migrations 0000–0005)

- **Runs.** 5 independent databases on a throwaway cluster (14.24 (Ubuntu 14.24-0ubuntu0.22.04.1), POSTGIS="3.2.0), each with migrations [0, 1, 2, 3, 4, 5], ingesting the same bundle `05efc86b07be4ac6…` (pe-m3-ingest-bundle/3).
- **Results.** Identical logical results across all databases: **True**. Verifier: all 13 counts zero **True**. Repeat ingestion a no-op: **True**. Schema and privilege audits clean: **True**.
- **Accepted layers.** boundaries_geoboundaries, boundaries_ocha, chirps_v3_monthly, dem_glo30, hydrobasins_l12, hydrorivers, processing_extents, slope_dsm_glo30, soilgrids_2, worldcover_2021.

| Table / measure | Rows (each run) |
|---|---|
| admin_units | 48 |
| boundary_versions | 94 |
| boundary_versions_by_source | {"m3.geoboundaries_ken_adm1": 47, "m3.ocha_codab_ken": 47} |
| catchment_river_status | 5 |
| catchments | 183 |
| coverage_by_state | {"validated": 54, "validated_with_limitations": 24} |
| coverage_records | 78 |
| db_bytes | 26,676,571 |
| extents | 3 |
| generations | 1 |
| processing_inputs | 837 |
| provenance | 10 |
| provenance_by_review_state | {"auto_checked": 4, "reviewed": 6} |
| raster_assets | 825 |
| raster_assets_by_layer | {"chirps_v3_monthly": 550, "dem_glo30": 11, "slope_dsm_glo30": 6, "soilgrids_2": 252, "worldcover_2021": 6} |
| rivers | 1,152 |
| source_codes | 94 |
| source_codes_by_source | {"m3.geoboundaries_ken_adm1": 47, "m3.ocha_codab_ken": 47} |

### F.4 Performance (same machine; alternating baseline / new runs; warm cache)

| Target | Baseline | Current | Δ % | Like-for-like | Status |
|---|---|---|---|---|---|
| full QA median < 220.08 s (38915db committed) | 220.080 | 121.480 | -44.8 | True | **MET** |
| full QA median < re-measured 38915db median (same session, alternating) | 271.530 | 121.480 | -55.3 | True | **MET** |
| full QA peak RSS ≤ 1410.8 MiB | 1,410.800 | 940.400 | -33.3 | True | **MET** |
| processing-extents build median < 16.11 s (committed) | 16.110 | 11.420 | -29.1 | True | **MET** |
| processing-extents build median < re-measured baseline | 13.560 | 11.420 | -15.8 | True | **MET** |
| slope generation median < 40.84 s (committed) | 40.840 | 27.180 | -33.4 | True | **MET** |
| slope generation median < re-measured baseline | 32.670 | 27.180 | -16.8 | True | **MET** |
| fresh ingestion median < re-measured 38915db ingester (same format-2 bundle, 5 DBs per pair) | 3.449 | 1.904 | -44.8 | True | **MET** |
| fresh ingestion median < 3.705 s (historical) | 3.705 | 1.992 | -46.2 | False | **NOT_VERIFIED** |
| fresh ingestion of the FULL format-3 bundle < 3.705 s (historical) | 3.705 | 1.955 | -47.2 | False | **NOT_VERIFIED** |
| repeat ingestion median < re-measured 38915db (true no-op) | 0.091 | 0.065 | -28.6 | True | **MET** |
| repeat ingestion median < 0.135 s (historical) and a true no-op | 0.135 | 0.061 | -54.6 | False | **NOT_VERIFIED** |
| identify_county_point median < re-measured 38915db (same data, role, parameter stream; 600 samples after 20 warm-up) | 0.790 | 1.190 | 50.5 | True | **NOT_MET** |
| identify_county_point P95 ≤ re-measured 38915db | 1.254 | 1.917 | 52.8 | True | **NOT_MET** |
| identify_county_point median < 1.558 ms (historical) | 1.558 | 1.553 | -0.3 | False | **NOT_VERIFIED** |
| identify_county_point P95 ≤ 3.027 ms (historical) | 3.027 | 2.524 | -16.6 | False | **NOT_VERIFIED** |
| county_area_geodesic median < re-measured 38915db (same data, role, parameter stream; 600 samples after 20 warm-up) | 6.678 | 0.661 | -90.1 | True | **MET** |
| county_area_geodesic P95 ≤ re-measured 38915db | 13.710 | 1.251 | -90.9 | True | **MET** |
| county_area_geodesic median < 4.507 ms (historical) | 4.507 | 0.633 | -86.0 | False | **NOT_VERIFIED** |
| county_area_geodesic P95 ≤ 9.224 ms (historical) | 9.224 | 0.961 | -89.6 | False | **NOT_VERIFIED** |
| coverage_lookup median < re-measured 38915db (same data, role, parameter stream; 600 samples after 20 warm-up) | 0.541 | 0.687 | 26.9 | True | **NOT_MET** |
| coverage_lookup P95 ≤ re-measured 38915db | 1.182 | 0.967 | -18.2 | True | **NOT_MET** |
| coverage_lookup median < 1.197 ms (historical) | 1.197 | 0.700 | -41.5 | False | **NOT_VERIFIED** |
| coverage_lookup P95 ≤ 2.421 ms (historical) | 2.421 | 0.992 | -59.0 | False | **NOT_VERIFIED** |

Notes on each comparison are in `m3-final-acceptance.json` → `performance_targets[].note`.

**Measurement conditions — read before using these numbers.**

- **Shared host.** Another session ran its own benchmarks and test suites on this host during the measurement window. Every timed run first waited for the 1-minute load to fall below 1.2 (up to 30 minutes) and recorded the load.
- **Per-run times (seconds @ 1-min load at start).** processing-extents + catchments build: base 12.4s@1.09, 14.6s@1.06, 13.6s@1.12 / new 12.5s@1.08, 11.4s@1.05, 10.2s@1.12; slope generation (adopted: sequential counties, uncompressed intermediates): base 34.5s@1.09, 32.7s@1.09, 30.6s@0.97 / new 27.2s@1.10, 26.2s@1.18, 27.6s@1.03; full real-data QA (validate): base 230.0s@1.19, 282.7s@1.14, 271.5s@5.09 / new 110.4s@1.15, 149.8s@1.16, 121.5s@1.15.
- **One contaminated baseline run.** Baseline QA run 3 started after the 30-minute idle wait expired (load 5.09), so its time is inflated. The new code is also faster than the 38915db committed 220.08 s and than each baseline run taken alone.
- **Workloads.** The QA comparison is conservative: the new code validates a superset of the baseline workload (re-cropped CHIRPS, provider-mask record, river and raster-register export).
- **Query latencies.** These are dominated by client–server round trips, and their run-to-run spread is about ±30 %. Point identify and coverage lookup are **not** improved: they are reported NOT_MET, not hidden.
- **Measures tried and rejected.** These were removed rather than presented as improvements:
  - threads in the QA hydrology chain (GIL-bound, about 2× slower);
  - threaded per-sample buffer measurement (PROJ locks, about 12× slower);
  - concurrent counties in the slope build (no gain, more memory);
  - ST_Subdivide point-lookup tables (no query gain, +1.1 s ingest).

### F.5 Tests

- **baseline_before_this_task**: {"note": "38915db as committed: twin 120 tests, m3qa 49 tests (per the brief); the pre-38915db run in this session's first turn was twin 115 + m3qa 21 in 4m10.7s"}
- **ci_test_backend_twin**: {"command": "ci/test-backend.sh twin", "errors": 0, "failed": 0, "floor_before": 120, "floor_now": 126, "host_load_at_start": "0.63", "includes": "provisioning, privileges (incl. new batched-readiness regression test), migrations 0000-0005, PostGIS, CRS, InSAR publication, backup/restore, M3 ingestion (20 tests)", "passed": 126, "pytest_seconds": 219, "skipped": 0, "tests": 126, "wall": "4m58.8s"}
- **m3qa_offline_unittest**: {"categories": "inventory/provenance/licensing; SoilGrids native grid and provider mask; CHIRPS re-crop; extents and hydrology; slope (analytic, streamed validation); end-to-end decision and determinism", "command": "cd dev && python3 -m unittest discover -s m3qa/tests -t .", "errors": 0, "failed": 0, "floor_at_baseline_38915db": 49, "new_tests": 9, "passed": 58, "seconds": 78.2, "skipped": 0, "tests": 58}
- **not_run**: ["cold-cache timings (needs root to drop the page cache)", "any live or user-managed database (never touched)"]
- **real_data_acceptance_runs**: {"database": "5 + 5 independent disposable databases (format-2 like-for-like) and 5 (format-3 full bundle); see db-*.json", "validate": "3 timed runs of the final code on the final inputs (perf-final.json): reports identical, bundles byte-identical"}

### F.6 Outstanding (owner / legal)

- **Legal review (ADR-0008)** for every source; external distribution not cleared.
- **Copernicus licence identification.** The licence names 'WorldDEM-30', not GLO-30 Public.
- **HydroSHEDS terms.** Clause 2.1.1 (internal integration) and 2.1.2 (no stand-alone redistribution).
- **geoBoundaries licence.** Known only from the aggregator; RCMRD's own terms were not obtained.
- **Authoritative boundary source.** Survey of Kenya (ADR-0012, F-10).
- **DEM vertical accuracy.** Benchmarks are needed (F-04).
- **Framework register.** The rest of `geospatial-data-quality-framework.md` §10.

### F.7 Reproduce

```bash
cd dev
python3 -m m3qa build-extents && python3 -m m3qa fetch-licences && python3 -m m3qa acquire-soilgrids
python3 -m m3qa verify-soilgrids && python3 -m m3qa recrop-chirps && python3 -m m3qa remediate-manifest && python3 -m m3qa build-slope
/usr/bin/time -v python3 -m m3qa validate --out /tmp/m3-final     # exit 0 = ACCEPTED / ACCEPTED_WITH_LIMITATIONS
cd .. && .ci-work/venvs/twin/bin/python dev/bench/m3_ingest_bench.py /tmp/m3-final/ingest-bundle.json --out /tmp/db.json --runs 5
(cd dev && python3 -m unittest discover -s m3qa/tests -t .) && ci/test-backend.sh twin
python3 dev/bench/m3_final_report.py dev/bench/results/m3/final <perf-scratch-dir>
```

## R. Remediation (2026-11-24) — final disposition

> This section supersedes the decision in §1. §1–§10 below are the **original** assessment, kept unchanged as the
> historical record. Remediation evidence: `dev/bench/results/m3/remediation/` (machine-readable
> `m3-remediation-acceptance.json`, human-readable `m3-remediation-acceptance.md`, every file with its SHA-256).

### R.1 Decision: **M3 is INCOMPLETE**

All technical defects found in the original assessment are fixed and verified on the real data. M3 is still
incomplete because of the following:

- **Seven owner decisions are outstanding.** They are listed in `dev/m3qa/owner-decisions.json` and in R.9; none
  has been approved, and the tooling never records an approval.
- **One coverage failure remains (CHIRPS, Nakuru).** The existing CHIRPS crop does not cover a 0.167 km² sliver
  on the northern edge of Nakuru's corrected extent.
- **The SoilGrids NoData threshold is undefined.** No NoData threshold has been set, so that check cannot pass.

| Gate | Status | Blocker |
|---|---|---|
| inventory_and_integrity | **PASS** | — (all datasets registered, related, hashed; dataset provenance complete) |
| worldcover_2021 | **PASS** | — |
| chirps_v3 | **FAIL** | Nakuru corrected extent covered 99.998947 %: 0.167 km² sliver at lat 0.44999911–0.45142°, lon 35.984–35.999° beyond the crop's north edge; **0 CHIRPS cell centres** fall in it |
| soilgrids_2 (native) | NOT_VERIFIED | every grid / value check PASS; NoData inside extents 1.71–3.93 % but **no approved threshold** (`soilgrids_nodata_threshold`) |
| dem_glo30 | NOT_VERIFIED | licence needs owner approval; vertical accuracy unverifiable without benchmarks (R-03) |
| boundaries | NOT_VERIFIED | ADR-0012 authority (`boundary_authority_adr0012`); geoBoundaries licence is an aggregator claim only |
| hydrobasins / hydrorivers | NOT_VERIFIED | HydroSHEDS licence restrictions need approval; 4 Nakuru catchments listed for review (below) |
| processing_extents | NOT_VERIFIED | buffer measured 1,999.889–2,000.032 m; the ±1 m tolerance is PROPOSED (`buffer_tolerance_1m`); inherits boundaries / hydrobasins |
| slope_derivatives | NOT_VERIFIED | own checks all PASS; inherits DEM and extent decisions |
| licensing_legal_review | NOT_VERIFIED | ADR-0008 legal review (Q-08) |

**PASS_WITH_LIMITATIONS rule.** A limitation stands only when the project owner has explicitly approved it in
`dev/m3qa/owner-decisions.json`. Without an approval, the check reports NOT_VERIFIED ("AWAITING OWNER APPROVAL"),
and ingestion treats the layer as not accepted.

### R.2 Original findings and their disposition

| Finding (§1) | Remediation | Result (real data) |
|---|---|---|
| HydroBASINS / HydroRIVERS `items` empty | `remediate-manifest` (hash-verified first) | relationships PASS |
| OCHA unregistered | registered as `ocha_codab_ken` (SHA-256 = its acquisition record; ZIP CRC ok); role: ADR-0012 cross-check + extent union | PASS |
| DEM label "10 arc-second" | label → "1 arc-second" (raster pixel 1/3600°; CDSE: "GLO-30: 1.0″"); previous value kept in `source_version_correction`; rasters untouched | PASS |
| Licence evidence missing | 15 provider documents + index in `licences/`; every cited clause re-found by the validator | see R.4 |
| SoilGrids resampled | 252 new native-lattice outputs (`soil/soilgrids_2_native/`); the 252 WCS files are kept unchanged and are reported as `historical.*` | PASS (except the threshold gap) |
| Extents 1,733–2,307 m | new derived extents (local AEQD, 128 segments/quadrant, ADR-0012 union) | 1,999.889–2,000.032 m |
| Slope not produced | DSM slope COGs + STAC | own checks PASS |
| DEM vertical accuracy | none possible (no benchmarks) | NOT_VERIFIED → owner decision |
| Boundary authority | none possible | owner decision |

The manifest is preserved as `manifest-history/manifest.bf85d989….json` (byte-for-byte, SHA-256
`bf85d989cbfdd6662f5f048f21c5a3e7e79ca775b7a37239f291408f7a50c73e`). The change record holds 313 JSON-pointer
operations, each with its old and new value. The new manifest SHA-256 is `7c5e9887…c542bd`. A second run applies
0 operations.

The CHIRPS 550 files and every other original input are unchanged; their hashes are re-verified each run.

### R.3 Inventory

The manifest now has 14 registered datasets. All counts, relationships, sizes, SHA-256 and dataset-level provenance
checks are PASS.

New since the original assessment:

- `ocha_codab_ken`: 2 files.
- `soilgrids_2_native`: 252 files, plus its acquisition record.
- `licence_evidence`: 16 files.

The superseded `soilgrids_2` and the EPSG:6933 extent artifact stay registered and are marked superseded.

### R.4 Licences (source terms recorded — no legal conclusion)

| Source | Licensor / evidence | Status |
|---|---|---|
| SoilGrids 2.0 | ISRIC; CC-BY 4.0 (README, its SHA-256 equals ISRIC's published checksum) | PASS |
| CHIRPS v3 | CHC page: public domain / CC BY 4.0 (retrieval via third-party mirror) | PASS |
| OCHA COD-AB | HDX metadata: CC BY-IGO 3.0, source IEBC | PASS |
| WorldCover | tile metadata "CC-BY 4.0 - https://creativecommons.org/licenses/by/4.0/" | PASS |
| Copernicus DEM GLO-30 | ESA "Copernicus WorldDEM-30" general-public licence (custom): reproduce / distribute / modify; mandatory notices; indemnity. The licence names WorldDEM-30, not GLO-30 Public; the old spacedata.copernicus.eu page timed out | owner approval |
| HydroBASINS, HydroRIVERS | WWF HydroSHEDS v1 License Agreement: no stand-alone redistribution; distribution only within derivative works under an EULA; indemnity; termination at WWF's discretion | owner approval |
| geoBoundaries | only the aggregator's "Public Domain" declaration (RCMRD terms not obtained) | owner approval / RCMRD terms |

### R.5 SoilGrids native grid

**Method.** For each county, the corrected extent is projected into the native IGH, its envelope is widened by
one cell, and it is snapped outward to the source lattice. An integer `srcWin` copy is then taken from ISRIC's
global VRTs at `files.isric.org`, so no resampling occurs.

**Per-output verification.** Every output was compared cell-for-cell with a second read of the source window. Its
geotransform, the provider NoData (Int16 −32768 / UInt16 65535) and the data type were checked against the VRT.
The record also keeps the VRT's SHA-256, ETag / Last-Modified and Outputs_version.

**Real results:**

- **Completeness:** 252 / 0 missing / 0 duplicate / 0 unexpected.
- **Lattice, CRS, NoData declaration, scale, version, stat source:** PASS for all 252 files.
- **Coverage:** 100 % for both county geometries and the corrected extents.
- **Physical bounds:** 0 violations.
- **Texture closure:** |Σ−1000| ≤ 1 g/kg in every cell.
- **Mean vs uncertainty:** distinct in every pair.
- **NoData inside extents:** worst 3.93 % (Nairobi), 3.91 % (Mombasa), 1.71 % (Nakuru).

The thresholds come from ISRIC documentation (mapped units, conversion factors, uncertainty =
(Q0.95−Q0.05)/Q0.50 × 10) or from the definition of the quantity. None is invented.

The historical WCS subsets still fail the native-lattice and resolution checks (`historical.*`).

### R.6 Processing extents and hydrology

**Corrected extents (derived area).** Each extent is built as:

- geoBoundaries county ∪ OCHA county ∪ the Level-12 upstream closure of the basins intersecting either county;
- buffered 2 km in a local AEQD CRS.

Resulting closures: Nairobi 33 (17 seeds), Mombasa 42 (10), Nakuru 108 (95). That is +1 basin for Nakuru compared
with geoBoundaries only. The extents are reproducible byte-for-byte.

**Buffer measurement.** The ground distance from every ring, sampled every 250 m, was measured exactly: each
sample uses an AEQD centred on that sample, which agrees with Vincenty to < 0.1 mm.

| County | Samples | Min (m) | Median (m) | Max (m) | Directions |
|---|---|---|---|---|---|
| Nairobi | 1,021 | 1,999.943 | 1,999.997 | 2,000.004 | 8/8 |
| Mombasa | 1,321 | 1,999.945 | 1,999.996 | 2,000.032 | 8/8 |
| Nakuru | 3,004 | 1,999.889 | 1,999.980 | 2,000.002 | 8/8 |

The original artifact, measured against the same core, gives 1,733.8–2,307.0 m. In Nakuru it gives a 0 m minimum,
because it misses the OCHA-only area.

**Proposed tolerance: ±1 m.** It is derived from chord sag (0.04 m), AEQD scale error (≤ 0.2 m) and rounding. It
needs owner approval.

**Other extent and hydrology checks:**

- Containment of the core: 0 km² outside.
- In-memory rebuild: symmetric difference ≤ 2×10⁻⁵ km².
- Catchment ↔ county area fractions are recorded per basin.
- HydroBASINS: 0 of the 183 selected source polygons are invalid. One polygon (1121141580) needed a recorded
  repair after 9-decimal rounding. The 801 invalid polygons Africa-wide are reported only; the source archive is
  unchanged.
- HydroRIVERS: no unexplained inflows. Nakuru has 4 catchments with UP_AREA 386–3,253 km² and no reach attributed
  to them. All 4 are crossed by reaches attributed to neighbouring catchments, which is consistent with attribution
  by location. They are listed for analyst review rather than auto-explained.

**Raster coverage on the corrected extents:**

- DEM, WorldCover and SoilGrids native: 100 %.
- CHIRPS: Nakuru 99.998947 % (the sliver above).

**CHIRPS remedy (owner decision).** Either a supplementary crop of the missing northern edge row for 550 months
from the third-party mirror, or acceptance of a shortfall that contains no CHIRPS cell centre.

### R.7 Slope derivatives (derived area, ADR-0002 / ADR-0005)

**Method:**

- the 11 GLO-30 DSM tiles mosaicked as a VRT, so there are no tile seams;
- warped to EPSG:32737 at 30 m, target-aligned, bilinear, exact transform, NoData −9999;
- slope by Horn (1981) in degrees, computed in row blocks with a halo;
- output as Float32 COGs plus a static STAC (local hrefs, because no storage provider is approved, Q-02);
- named `m3_slope_dsm_glo30_<county>_epsg32737_30m.tif` and labelled as the slope of a **surface model**, not
  bare earth.

| County | Pixels | Extent pixels | NoData in extent | Range (°) | gdaldem max diff (°) |
|---|---|---|---|---|---|
| Nairobi | 8,103,128 | 5,250,007 | 0 | 0–50.86 | 0.00052 |
| Mombasa | 11,994,945 | 6,708,026 | 0 | 0–75.67 | 0.00024 |
| Nakuru | 34,587,622 | 17,670,111 | 0 | 0–69.45 | 0.00074 |

**Analytic tests** cover a flat surface, inclined planes (within 1e-4°), NoData neighbourhoods, edges, exact block
seams, geographic → metric conversion and non-finite input.

**Known limitation.** The UTM scale factor (−0.04 % … +0.1 %) is carried into tan(slope); this is the planar error
ADR-0002 accepts.

### R.8 Database (disposable throwaway cluster; PostgreSQL 14 / PostGIS 3.2; migrations 0000–0004)

**Migration `0004_m3_remediation.sql`** is reference data only:

- 2 new data sources;
- licence text updated from the stored evidence;
- `licence_verified` stays false.

**Ingestion now re-derives acceptance from the bundle.** A layer is accepted when its gate is PASS, or
PASS_WITH_LIMITATIONS with recorded owner approvals, and every layer it depends on is also accepted.
Consequences:

- Without the operational boundary layer, nothing geographic is written.
- An extent needs both boundary sources and HydroBASINS to be accepted.
- Coverage is never marked `validated` unless its gate is accepted.
- Failed or unapproved layers keep their provenance with review state `unreviewed`.

**Real bundle, 3 independent databases:**

- Logical results: identical (per-table fingerprints).
- Verifier: all 9 counts 0, both after ingestion and after re-ingestion.
- Re-ingestion: no-op, 0.07–0.12 s.
- Schema and privilege audits: clean.
- Ingestion time: 0.68 / 1.06 / 1.10 s.
- Accepted layers: `boundaries_ocha` and `worldcover_2021` only, which yields **0 admin units, boundaries,
  catchments, extents and coverage records**.
- Records written: 10 provenance records (2 auto_checked, 8 unreviewed) and 835 hashed inputs.

**Synthetic approve-all bundle (test evidence only).** It ingests all 10 layers: 48 admin units, 94 boundary
versions, 94 codes, 39 catchments, 3 extents and 78 coverage records. The verifier counts are 0, and the 3 runs are
identical.

### R.9 Owner decisions required

1. `boundary_authority_adr0012` — accept the interim boundary policy as a limitation.
2. `licence:geoboundaries_ken_adm1` — accept the aggregator licence, or supply RCMRD's terms.
3. `licence:copernicus_dem_glo30_public` — accept the custom ESA licence, including the naming identification.
4. `licence:hydrosheds_v1` — accept the WWF licence restrictions.
5. `dem_vertical_accuracy_not_obtainable` — accept the limitation, or supply benchmarks.
6. `buffer_tolerance_1m` — approve the extent tolerance.
7. `soilgrids_nodata_threshold` — set the threshold (measured worst 3.93 %).
8. `adr0008_legal_review` — legal review.

**Not an approval item: CHIRPS remedy choice (R.6).** The Nakuru coverage shortfall needs either a re-crop or an
acceptance decision.

### R.10 Tests and performance

**Tests:**

- m3qa offline: **49 tests, 49 passed** (87 s), up from 21. They cover inventory/licensing, SoilGrids,
  extents/hydrology, slope, and end-to-end runs.
- `ci/test-backend.sh twin`: **120 passed, 0 failed, 0 skipped** (floor raised 115 → 120); the m3qa step passed.
- Baseline before the changes: 115/115.

**Performance:** same host (i7-8665U, 8 CPUs, 7.6 GiB, WSL2), warm cache.

| Workload | Baseline (committed) | Remediated | Change |
|---|---|---|---|
| Full real-data QA, 3 runs | 93.4 / 95.0 / 96.9 s; 409 MiB | 220.5 / 220.1 / 213.0 s; 1,411 MiB | +131.7 % median, +1,001 MiB — **not like-for-like** (R.10 note) |
| DB ingestion, 3 DBs | 3.66 / 3.70 / 3.83 s | 0.68 / 1.06 / 1.10 s | −71.5 % — not like-for-like (far fewer accepted rows) |
| Re-ingestion | 0.12–0.13 s | 0.07–0.12 s | — |
| Spatial queries (600 each) | identify 1.56/3.03 ms; area 4.51/9.22 ms; coverage 1.20/2.42 ms (median/P95) | **NOT VERIFIED** on real data (no accepted boundaries); synthetic: 0.86/1.48, 0.75/1.17, 0.72/1.19 ms | not comparable |
| SoilGrids acquisition | — | 1 run: 76.9 min, 252 outputs (41.9 MB), 445 MB VRT XML, 1.90 GB host rx, 738 MiB | repeat NOT VERIFIED (provider-limited) |
| Extents + catchments build, 3 runs | — | 15.7 / 16.4 / 16.1 s, 167 MiB; byte-identical | new |
| Slope, 3 runs | — | 41.3 / 40.5 / 40.8 s; 54.7 Mpx (1.34 Mpx/s); ~1,000 MiB; byte-identical | new |

**Why the QA comparison is not like-for-like.** The added work, measured per phase, is:

- slope validation: 38 s;
- exact buffer measurement: 35 s;
- extra hydrology: 54 + 31 s;
- the 252 native SoilGrids files;
- licence evidence.

Peak RSS comes from the full-array slope reads (Nakuru: 34.6 Mpx).

**Approved performance targets.** None exist. The proposed targets in §7 (≤ 10 min, ≤ 1.5 GiB) are still met but
are not approved.

**Concurrency caveat.** Another session ran tests on this host during part of the work. All timed runs waited for
the shared benchmark lock, and the load average was recorded.

**Baseline figures.** The brief quoted 205/229 s and 619/653 MB. The committed evidence says 93.4–96.9 s and
409 MiB, and the committed values are used here.

### R.11 Reproduce

```bash
cd dev
python3 -m m3qa build-extents      --evidence /tmp/be.json   # derived extents + catchments (byte-identical rebuild)
python3 -m m3qa fetch-licences                               # keeps existing evidence
python3 -m m3qa acquire-soilgrids                            # resumes; already-recorded outputs are skipped
python3 -m m3qa remediate-manifest                           # idempotent (0 operations now)
python3 -m m3qa build-slope                                  # byte-identical rebuild
/usr/bin/time -v python3 -m m3qa validate --out /tmp/m3-qa   # QA + bundle (exit 1 = INCOMPLETE)
cd .. && .ci-work/venvs/twin/bin/python dev/bench/m3_ingest_bench.py /tmp/m3-qa/ingest-bundle.json --out /tmp/db.json --runs 3
python -m PE.twin.ingest_m3 /tmp/m3-qa/ingest-bundle.json --verify-only   # against a disposable DB only
(cd dev && python3 -m unittest discover -s m3qa/tests -t .); ci/test-backend.sh twin
python3 dev/bench/m3_remediation_report.py dev/bench/results/m3/remediation
```

The bundle, derived geometries and STAC are not committed, because the HydroSHEDS redistribution terms apply.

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
