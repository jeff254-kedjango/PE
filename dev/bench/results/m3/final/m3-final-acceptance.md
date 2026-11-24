# M3 final acceptance evidence (generated from run outputs)

**Technical decision: ACCEPTED_WITH_LIMITATIONS**

**External distribution: NOT_CLEARED — PENDING OWNER LEGAL REVIEW (no publication, customer export or commercial redistribution)**

Owner decisions applied: boundary_authority_adr0012, buffer_tolerance_1m, dem_vertical_accuracy_not_obtainable, hydrorivers_unattributed_catchments, internal_engineering_use_authorized, soilgrids_provider_mask_policy.

## Gates

| Gate | Status | Own | Depends on | Approvals / not passing |
|---|---|---|---|---|
| boundaries | **PASS_WITH_LIMITATIONS** | PASS_WITH_LIMITATIONS | — | boundary_authority_adr0012; internal_engineering_use_authorized |
| chirps_v3 | **PASS** | PASS | — | — |
| dem_glo30 | **PASS_WITH_LIMITATIONS** | PASS_WITH_LIMITATIONS | — | dem_vertical_accuracy_not_obtainable; internal_engineering_use_authorized |
| hydrobasins | **PASS_WITH_LIMITATIONS** | PASS_WITH_LIMITATIONS | — | internal_engineering_use_authorized |
| hydrorivers | **PASS_WITH_LIMITATIONS** | PASS_WITH_LIMITATIONS | hydrobasins: PASS_WITH_LIMITATIONS | hydrorivers_unattributed_catchments; internal_engineering_use_authorized |
| inventory_and_integrity | **PASS** | PASS | — | — |
| phases_ran | **PASS** | PASS | — | — |
| processing_extents | **PASS_WITH_LIMITATIONS** | PASS | boundaries: PASS_WITH_LIMITATIONS, hydrobasins: PASS_WITH_LIMITATIONS | — |
| slope_derivatives | **PASS_WITH_LIMITATIONS** | PASS | boundaries: PASS_WITH_LIMITATIONS, dem_glo30: PASS_WITH_LIMITATIONS, hydrobasins: PASS_WITH_LIMITATIONS, processing_extents: PASS | — |
| soilgrids_2 | **PASS** | PASS | — | — |
| worldcover_2021 | **PASS** | PASS | — | — |

Checks: {"BLOCKED": 0, "FAIL": 3, "INFORMATIONAL": 15, "NOT_VERIFIED": 0, "PASS": 236, "PASS_WITH_LIMITATIONS": 7}.

## Database (disposable)

- 5 independent databases, bundle `05efc86b07be4ac6…` (pe-m3-ingest-bundle/3): identical logical results **True**, verifier all zero **True**, re-ingest no-op **True**, schema + privileges clean **True**.
- Accepted layers: boundaries_geoboundaries, boundaries_ocha, chirps_v3_monthly, dem_glo30, hydrobasins_l12, hydrorivers, processing_extents, slope_dsm_glo30, soilgrids_2, worldcover_2021.

| Table | Rows (run 1) |
|---|---|
| admin_units | 48 |
| boundary_versions | 94 |
| boundary_versions_by_source | {"m3.geoboundaries_ken_adm1": 47, "m3.ocha_codab_ken": 47} |
| catchment_river_status | 5 |
| catchments | 183 |
| coverage_by_state | {"validated": 54, "validated_with_limitations": 24} |
| coverage_records | 78 |
| db_bytes | 26676571 |
| extents | 3 |
| generations | 1 |
| processing_inputs | 837 |
| provenance | 10 |
| provenance_by_review_state | {"auto_checked": 4, "reviewed": 6} |
| raster_assets | 825 |
| raster_assets_by_layer | {"chirps_v3_monthly": 550, "dem_glo30": 11, "slope_dsm_glo30": 6, "soilgrids_2": 252, "worldcover_2021": 6} |
| rivers | 1152 |
| source_codes | 94 |
| source_codes_by_source | {"m3.geoboundaries_ken_adm1": 47, "m3.ocha_codab_ken": 47} |

## Performance targets

| Target | Baseline | Current | Δ % | Like-for-like | Status | Note |
|---|---|---|---|---|---|---|
| full QA median < 220.08 s (38915db committed) | 220.080 | 121.480 | -44.8 | True | **MET** | this code validates a SUPERSET of the baseline workload (+550 re-cropped CHIRPS files hashed and validated, provider-mask verification, rivers export, raster register); the committed baseline is reported alongside the re-measured one |
| full QA median < re-measured 38915db median (same session, alternating) | 271.530 | 121.480 | -55.3 | True | **MET** | same inputs; the new code does strictly more work (see above) |
| full QA peak RSS ≤ 1410.8 MiB | 1410.800 | 940.400 | -33.3 | True | **MET** | maximum of the runs |
| processing-extents build median < 16.11 s (committed) | 16.110 | 11.420 | -29.1 | True | **MET** | outputs byte-identical to the baseline's |
| processing-extents build median < re-measured baseline | 13.560 | 11.420 | -15.8 | True | **MET** |  |
| slope generation median < 40.84 s (committed) | 40.840 | 27.180 | -33.4 | True | **MET** | outputs byte-identical to the baseline's |
| slope generation median < re-measured baseline | 32.670 | 27.180 | -16.8 | True | **MET** |  |
| fresh ingestion median < re-measured 38915db ingester (same format-2 bundle, 5 DBs per pair) | 3.449 | 1.904 | -44.8 | True | **MET** | identical logical rows (per-table fingerprints; provenance additionally records licensing states) |
| fresh ingestion median < 3.705 s (historical) | 3.705 | 1.992 | -46.2 | False | **NOT_VERIFIED** | the historical figure ingested a smaller record set (47 boundary versions, 72 coverage records, 825 inputs); reported, not claimed as like-for-like (the like-for-like comparison is the row above) |
| fresh ingestion of the FULL format-3 bundle < 3.705 s (historical) | 3.705 | 1.955 | -47.2 | False | **NOT_VERIFIED** | superset workload (adds 1,152 rivers, 825 raster assets); informational |
| repeat ingestion median < re-measured 38915db (true no-op) | 0.091 | 0.065 | -28.6 | True | **MET** | no-op verified by fingerprints in every database |
| repeat ingestion median < 0.135 s (historical) and a true no-op | 0.135 | 0.061 | -54.6 | False | **NOT_VERIFIED** | historical workload differs; informational (the no-op itself is verified in every database: True) |
| identify_county_point median < re-measured 38915db (same data, role, parameter stream; 600 samples after 20 warm-up) | 0.790 | 1.190 | 50.5 | True | **NOT_MET** | same SQL on both schemas |
| identify_county_point P95 ≤ re-measured 38915db | 1.254 | 1.917 | 52.8 | True | **NOT_MET** | same SQL on both schemas |
| identify_county_point median < 1.558 ms (historical) | 1.558 | 1.553 | -0.3 | False | **NOT_VERIFIED** | historical database held 47 boundary versions (now 94: both sources); informational |
| identify_county_point P95 ≤ 3.027 ms (historical) | 3.027 | 2.524 | -16.6 | False | **NOT_VERIFIED** | informational |
| county_area_geodesic median < re-measured 38915db (same data, role, parameter stream; 600 samples after 20 warm-up) | 6.678 | 0.661 | -90.1 | True | **MET** | new path county_area_geodesic_stored: same answer from the stored generated column (equality tested) |
| county_area_geodesic P95 ≤ re-measured 38915db | 13.710 | 1.251 | -90.9 | True | **MET** | new path county_area_geodesic_stored: same answer from the stored generated column (equality tested) |
| county_area_geodesic median < 4.507 ms (historical) | 4.507 | 0.633 | -86.0 | False | **NOT_VERIFIED** | historical database held 47 boundary versions (now 94: both sources); informational |
| county_area_geodesic P95 ≤ 9.224 ms (historical) | 9.224 | 0.961 | -89.6 | False | **NOT_VERIFIED** | informational |
| coverage_lookup median < re-measured 38915db (same data, role, parameter stream; 600 samples after 20 warm-up) | 0.541 | 0.687 | 26.9 | True | **NOT_MET** | same SQL on both schemas |
| coverage_lookup P95 ≤ re-measured 38915db | 1.182 | 0.967 | -18.2 | True | **NOT_MET** | same SQL on both schemas |
| coverage_lookup median < 1.197 ms (historical) | 1.197 | 0.700 | -41.5 | False | **NOT_VERIFIED** | historical database held 47 boundary versions (now 94: both sources); informational |
| coverage_lookup P95 ≤ 2.421 ms (historical) | 2.421 | 0.992 | -59.0 | False | **NOT_VERIFIED** | informational |

## Timed runs

| Workload | Impl | Runs (s) | Median s | Peak RSS max MiB |
|---|---|---|---|---|
| full real-data QA (validate) | base | 230.04, 282.66, 271.53 | 271.53 | 1415.5 |
| full real-data QA (validate) | new | 110.36, 149.82, 121.48 | 121.48 | 940.4 |
| processing-extents + catchments build | base | 12.37, 14.64, 13.56 | 13.56 | 167.3 |
| processing-extents + catchments build | new | 12.54, 11.42, 10.25 | 11.42 | 168.2 |
| slope generation (adopted: sequential counties, uncompressed intermediates) | base | 34.47, 32.67, 30.57 | 32.67 | 824.9 |
| slope generation (adopted: sequential counties, uncompressed intermediates) | new | 27.18, 26.18, 27.55 | 27.18 | 939.0 |

## Tests

- **m3qa_offline_unittest**: {"command": "cd dev && python3 -m unittest discover -s m3qa/tests -t .", "tests": 58, "passed": 58, "failed": 0, "errors": 0, "skipped": 0, "seconds": 78.2, "floor_at_baseline_38915db": 49, "new_tests": 9, "categories": "inventory/provenance/licensing; SoilGrids native grid and provider mask; CHIRPS re-crop; extents and hydrology; slope (analytic, streamed validation); end-to-end decision and determinism"}
- **ci_test_backend_twin**: {"command": "ci/test-backend.sh twin", "tests": 126, "passed": 126, "failed": 0, "errors": 0, "skipped": 0, "pytest_seconds": 219, "wall": "4m58.8s", "floor_before": 120, "floor_now": 126, "includes": "provisioning, privileges (incl. new batched-readiness regression test), migrations 0000-0005, PostGIS, CRS, InSAR publication, backup/restore, M3 ingestion (20 tests)", "host_load_at_start": "0.63"}
- **baseline_before_this_task**: {"note": "38915db as committed: twin 120 tests, m3qa 49 tests (per the brief); the pre-38915db run in this session's first turn was twin 115 + m3qa 21 in 4m10.7s"}
- **real_data_acceptance_runs**: {"validate": "3 timed runs of the final code on the final inputs (perf-final.json): reports identical, bundles byte-identical", "database": "5 + 5 independent disposable databases (format-2 like-for-like) and 5 (format-3 full bundle); see db-*.json"}
- **not_run**: ["cold-cache timings (needs root to drop the page cache)", "any live or user-managed database (never touched)"]

## Evidence files

| File | SHA-256 |
|---|---|
| `acceptance.json` | `8c4af9ebc961d2f74931af379ec5c0dc5072899c867c75d373bc67ea7b80b9af` |
| `acceptance.md` | `78c6fbeda867d9c3c90a5109c60408b32ad545344ab2bc3c1d3f6e8f486355df` |
| `db-base-compat-repeat.json` | `fb715ae617c9c23d0cd46e2936c9a8efac6de04ce81642ed539278a54ab14c4f` |
| `db-base-compat.json` | `e259f50793bac1b59dced3e0a6b9240305517d8118f31c97a19f947fb1883dc4` |
| `db-new-compat-repeat.json` | `cee17b346827f5c3180db68f959deaafa886e0bb75ba6d792730043c21411559` |
| `db-new-compat.json` | `8c37e045223a818f687f1ca9bf23ef19e8ea0846f7d670cb00e84c0c077dfa70` |
| `db-new-full.json` | `5c5f3bb06fcc8dd0ac6315aa99cbc1f97f8d421373a76f52a6e2c7adb55bd9bf` |
| `perf-final.json` | `e0b4585e7d2418f6f67f304f379cc3fbae37d5e5efaf18d73ef35c023bf257aa` |
| `performance.json` | `ab25aeebb50db5bf94c0f124188afef340d3868d9a8446fbf771154ffd2d6c87` |
| `records/chirps-recrop-record.json` | `0ffb4a3a855ce3e4c5e589e805a2d4f2d39b564683c2aa9baedcdb3952a73f17` |
| `records/manifest-change-2026-11-24T173531Z-summary.json` | `c8966324a3df98e1e092fbf1a7cbb135075cea34920c4524a19800bf87b59ed2` |
| `records/manifest-change-2026-11-24T185618Z.json` | `b52039c98bce71b5905f515bcbf0769cbdbc5fb72ccc48903a95c2a9c73e3610` |
| `records/owner-decisions.json` | `6253b1ecea64fce12d0298134761df32798c8d1a5e418861593733140a0b769d` |
| `records/soilgrids-provider-mask-verification.json` | `2e8168063c3756fb130a00ee4a26881bec53d8154ad9644a8b336c1f5f814c20` |
| `tests.json` | `3ec5fbb3410e311fedebda7f38762aaa8d31570215619611097af44cccba2e87` |
