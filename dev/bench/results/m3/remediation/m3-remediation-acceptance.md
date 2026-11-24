# M3 remediation — acceptance evidence (generated from the run outputs)

**Decision: INCOMPLETE** — owner approvals on record: none.

## Acceptance matrix

| Gate | Status | Own checks | Depends on | Checks not passing |
|---|---|---|---|---|
| boundaries | **NOT_VERIFIED** | NOT_VERIFIED | — | `boundaries.authority` NOT_VERIFIED; `licence.geoboundaries_ken_adm1` NOT_VERIFIED |
| chirps_v3 | **FAIL** | FAIL | — | `rasters.chirps_v3_monthly_m3_extent.coverage` FAIL |
| dem_glo30 | **NOT_VERIFIED** | NOT_VERIFIED | — | `licence.copernicus_dem_glo30_public` NOT_VERIFIED; `rasters.copernicus_dem_glo30_public.vertical_accuracy` NOT_VERIFIED |
| hydrobasins | **NOT_VERIFIED** | NOT_VERIFIED | — | `licence.hydrobasins_africa_v1c` NOT_VERIFIED |
| hydrorivers | **NOT_VERIFIED** | NOT_VERIFIED | hydrobasins: NOT_VERIFIED | `hydrology.hydrorivers.omissions.nakuru` NOT_VERIFIED; `licence.hydrorivers_africa_v10` NOT_VERIFIED |
| inventory_and_integrity | **PASS** | PASS | — | — |
| licensing_legal_review | **NOT_VERIFIED** | NOT_VERIFIED | — | `licensing.adr0008_legal_review` NOT_VERIFIED |
| phases_ran | **PASS** | PASS | — | — |
| processing_extents | **NOT_VERIFIED** | NOT_VERIFIED | boundaries: NOT_VERIFIED, hydrobasins: NOT_VERIFIED | `extents.buffer.mombasa` NOT_VERIFIED; `extents.buffer.nairobi` NOT_VERIFIED; `extents.buffer.nakuru` NOT_VERIFIED |
| slope_derivatives | **NOT_VERIFIED** | PASS | boundaries: NOT_VERIFIED, dem_glo30: NOT_VERIFIED, hydrobasins: NOT_VERIFIED, processing_extents: NOT_VERIFIED | — |
| soilgrids_2 | **NOT_VERIFIED** | NOT_VERIFIED | — | `rasters.soilgrids_2_native.nodata` NOT_VERIFIED |
| worldcover_2021 | **PASS** | PASS | — | — |

Checks: {"BLOCKED": 0, "FAIL": 4, "INFORMATIONAL": 14, "NOT_VERIFIED": 12, "PASS": 209, "PASS_WITH_LIMITATIONS": 0}.

## Tests

- **m3qa_offline_unittest**: {"tests": 49, "passed": 49, "failed": 0, "skipped": 0, "seconds": 87.5, "command": "cd dev && python3 -m unittest discover -s m3qa/tests -t ."}
- **ci_test_backend_twin**: {"tests": 120, "passed": 120, "failed": 0, "errors": 0, "skipped": 0, "pytest_seconds": 306, "wall": "6m45s", "floor": 120, "m3qa_step": "passed (97 s)", "command": "ci/test-backend.sh twin"}
- **baseline_before_changes**: {"twin": {"tests": 115, "passed": 115, "skipped": 0}, "m3qa_unittest": "21 tests passed", "wall": "4m11s"}
- **not_run**: ["real-data tests are the 3 validate runs + 3 disposable-DB runs recorded here; no other infrastructure needed", "cold-cache timing (needs root)"]

## Database (disposable)

- Bundle `b35e63a234e4ffd9…`; accepted layers: ['boundaries_ocha', 'worldcover_2021'].
- 3 independent databases: identical logical results **True**; all verifier counts zero **True**; re-ingest no-op **True**; schema + privileges clean **True**.
- Ingest s: 0.680, 1.055, 1.104; re-ingest s: 0.073, 0.118, 0.106.

| Run | Database | Counts |
|---|---|---|
| 1 | `twin_m3bench_1_9b61d7` | {"admin_units": 0, "boundary_versions": 0, "catchments": 0, "coverage_by_state": {}, "coverage_records": 0, "db_bytes": 19148123, "extents": 0, "generations": 1, "processing_inputs": 835, "provenance": 10, "provenance_by_review_state": {"auto_checked": 2, "unreviewed": 8}, "source_codes": 0} |
| 2 | `twin_m3bench_2_5f9407` | {"admin_units": 0, "boundary_versions": 0, "catchments": 0, "coverage_by_state": {}, "coverage_records": 0, "db_bytes": 19139931, "extents": 0, "generations": 1, "processing_inputs": 835, "provenance": 10, "provenance_by_review_state": {"auto_checked": 2, "unreviewed": 8}, "source_codes": 0} |
| 3 | `twin_m3bench_3_1ae5ec` | {"admin_units": 0, "boundary_versions": 0, "catchments": 0, "coverage_by_state": {}, "coverage_records": 0, "db_bytes": 19131739, "extents": 0, "generations": 1, "processing_inputs": 835, "provenance": 10, "provenance_by_review_state": {"auto_checked": 2, "unreviewed": 8}, "source_codes": 0} |

## Performance

```json
{
 "full_real_data_qa": {
  "baseline": {
   "wall_s": [
    94.99000000000001,
    93.4,
    96.94
   ],
   "median_s": 94.99000000000001,
   "peak_rss_mib": [
    409.390625,
    409.0625,
    409.46875
   ],
   "source": "dev/bench/results/m3/performance-runs.json"
  },
  "current": {
   "wall_s": [
    220.54,
    220.08,
    212.95
   ],
   "median_s": 220.08,
   "peak_rss_mib": [
    1410.8,
    1410.8,
    1409.9
   ]
  },
  "delta_median_s": 125.09,
  "delta_median_pct": 131.68754605747972,
  "delta_peak_rss_mib": 1001.33125,
  "delta_peak_rss_pct": 244.5439975578112,
  "comparable": false,
  "why_not_like_for_like": "the remediated QA validates a larger workload: 252 native SoilGrids files (plus the 252 historical WCS files), 16 licence-evidence files, corrected-extent ground-distance measurement (~5,300 exact per-sample distances), union-policy selection, catchment associations and slope validation (54.7 M slope pixels read and re-derived with gdaldem)"
 },
 "database_ingestion": {
  "baseline": {
   "ingest_s": [
    3.70476810701075,
    3.8270657190005295,
    3.660526805993868
   ],
   "reingest_s": [
    0.13459171101567335,
    0.12302150999312289,
    0.13480261201038957
   ],
   "source": "dev/bench/results/m3/real-ingestion.json"
  },
  "current": {
   "ingest_s": [
    0.6804195049917325,
    1.0553079079836607,
    1.1042206070269458
   ],
   "reingest_s": [
    0.07283930099220015,
    0.11840880100498907,
    0.10600039997370914
   ]
  },
  "delta_median_ingest_s": -2.6494601990270894,
  "delta_median_ingest_pct": -71.5148727936132,
  "delta_median_reingest_s": -0.028591311041964218,
  "comparable": false,
  "why_not_like_for_like": "baseline ingested accepted boundaries, crosswalk and 72 coverage records; the remediated gates accept no operational boundary without owner approvals, so far fewer rows are written"
 },
 "spatial_queries": {
  "baseline": {
   "identify_county_point": {
    "n": 600,
    "median_ms": 1.5577999874949455,
    "p95_ms": 3.0266009853221476,
    "max_ms": 5.606699996860698
   },
   "county_area_geodesic": {
    "n": 600,
    "median_ms": 4.506501005380414,
    "p95_ms": 9.223500004736707,
    "max_ms": 14.703100983751938
   },
   "coverage_lookup": {
    "n": 600,
    "median_ms": 1.197150515508838,
    "p95_ms": 2.421199984382838,
    "max_ms": 4.210499988403171
   }
  },
  "current_real": {
   "reason": "no accepted boundary records: the gates withheld them (no owner approvals)",
   "status": "NOT_VERIFIED"
  },
  "current_synthetic": {
   "county_area_geodesic": {
    "max_ms": 1.8084000039380044,
    "median_ms": 0.7476999890059233,
    "n": 600,
    "p95_ms": 1.1676999856717885
   },
   "coverage_lookup": {
    "max_ms": 3.770199982682243,
    "median_ms": 0.724049998098053,
    "n": 600,
    "p95_ms": 1.1882999970111996
   },
   "identify_county_point": {
    "max_ms": 3.431499993894249,
    "median_ms": 0.861399996210821,
    "n": 600,
    "p95_ms": 1.4785999956075102
   },
   "status": "MEASURED"
  },
  "status": "NOT_VERIFIED",
  "reason": "no accepted boundary records: the gates withheld them (no owner approvals)"
 },
 "extent_buffer_measurement_in_validate_s": 34.58505242501269,
 "extents_and_hydrology_build": {
  "features": {
   "extents": 3,
   "level12_africa": 230028,
   "selected_catchments": 183
  },
  "geometry_ops": "3 unions (county pair + catchments), 3 AEQD buffers (128 seg/quadrant), 183 validity tests + 1 rounding repair",
  "level12_features_scanned": null,
  "median_s": 16.11,
  "outputs_identical_across_runs": true,
  "runs": [
   {
    "peak_rss_mib": 167.3,
    "wall_s": 15.68
   },
   {
    "peak_rss_mib": 167.5,
    "wall_s": 16.37
   },
   {
    "peak_rss_mib": 167.4,
    "wall_s": 16.11
   }
  ]
 },
 "slope_generation": {
  "input": "11 DEM tiles (3600x3600) via VRT",
  "median_s": 40.84,
  "output_pixels": 54685695,
  "outputs_identical_across_runs": true,
  "per_county": {
   "Mombasa": {
    "bounds_epsg32737": [
     457170.0,
     9528120.0,
     587220.0,
     9611130.0
    ],
    "pixels": 11994945,
    "seconds": {
     "cog": 3.3842664120020345,
     "slope": 1.625911303999601,
     "total": 8.202390420017764,
     "warp": 3.164374004001729
    },
    "size": [
     4335,
     2767
    ],
    "slope_mpix_per_s": 7.377367369605878
   },
   "Nairobi": {
    "bounds_epsg32737": [
     229410.0,
     9795120.0,
     309270.0,
     9886440.0
    ],
    "pixels": 8103128,
    "seconds": {
     "cog": 2.3371721019793767,
     "slope": 1.1305600010091439,
     "total": 5.551553805009462,
     "warp": 2.069803402002435
    },
    "size": [
     2662,
     3044
    ],
    "slope_mpix_per_s": 7.167357763203284
   },
   "Nakuru": {
    "bounds_epsg32737": [
     79860.0,
     9862830.0,
     246120.0,
     10050060.0
    ],
    "pixels": 34587622,
    "seconds": {
     "cog": 10.053388011001516,
     "slope": 4.884145387011813,
     "total": 24.061237277986947,
     "warp": 9.061181981000118
    },
    "size": [
     5542,
     6241
    ],
    "slope_mpix_per_s": 7.081611880755496
   }
  },
  "runs": [
   {
    "peak_rss_mib": 1001.8,
    "wall_s": 41.29
   },
   {
    "peak_rss_mib": 996.3,
    "wall_s": 40.45
   },
   {
    "peak_rss_mib": 996.6,
    "wall_s": 40.84
   }
  ],
  "throughput_mpix_per_s": 1.3390228942213516
 },
 "soilgrids_acquisition": {
  "host_network_rx_bytes": 1899201244,
  "output_bytes": 41937095,
  "outputs": 252,
  "peak_rss_mib": 738.2,
  "repeat": "NOT_VERIFIED \u2014 a single run (77 min, provider-limited \u224890\u2013580 KB/s); repeating re-downloads \u22481.9 GB from ISRIC. A first attempt was stopped and restarted after a VRT double-download defect was fixed",
  "runs": 1,
  "throughput_outputs_per_min": 3.277679120395129,
  "vrt_bytes": 444939718,
  "wall_s": 4613.020202593005
 }
}
```

## Evidence files

| File | SHA-256 |
|---|---|
| `acceptance.json` | `07fe9e57258c5ec978abf89f1220413b2e366012b9cc4be7737fe1a70dad8641` |
| `acceptance.md` | `80106b2cd51dd9642ee7c7449291d82fad9b02537e945fd3ce31b8c73d055811` |
| `db-ingestion-synthetic.json` | `49f2022d07bef7040d8e4aca250d1daf0bd9c1dc98e6a8598d9d6754c7bd64b8` |
| `db-ingestion.json` | `391983ffabdaf0b3cd167da6e18c5d8dfa5f67a8f2a48b2bd949bf89e132faf9` |
| `performance-runs.json` | `766ca5c3a635dd2df2bbc338c69fdbbcb54b12857bfff7ce56b7656bec0a733f` |
| `performance.json` | `51012911a010f40ddbb0c68e8dd04a3db58e6b556b35b4b05edf26fbb8e7713e` |
| `remediation/acquire-soilgrids.json` | `bed4ea7b46853ee0f6b6b8d4811b77e32bb66a4158b8fdca764a6e6105d8739b` |
| `remediation/build-extents.json` | `c5c182244ead969b002ef85b0b34d547c77f9556a3df9183ca996c16575900ef` |
| `remediation/build-slope.json` | `96f733ad07632e714d9d12460a92cd194d833e80c86aef443047d74410ca9c52` |
| `remediation/derived-manifest.json` | `24df20dc674cfa7e17f7ff10751501fe2ff472809f28cb0330d75f0f7d6d5dab` |
| `remediation/fetch-licences.json` | `425e499fbf381b596647f254cad6e60b1fccd1484a4efb5cc11fb45e2c5d3771` |
| `remediation/licence-evidence-index.json` | `fdb9a433dfc226501c95a4f46763d879203a28aac7c2f3a2c2757c2e4aa83bd7` |
| `remediation/manifest-change-record.json` | `ec5842b5cbba4fd1cb4b57622cb5d6d5c23a3d0bae97f37467a46485a10baf48` |
| `remediation/remediate-manifest.json` | `7b437e398ec79dd1d0b3531ccfab4bb29b609b19fcf9e7513627df18b8eecb2a` |
| `remediation/soilgrids-native-acquisition-record.json` | `dd17b0604b6e3fab146cf8013621b052ce57e4a1e027a6640fb895a4882006fd` |
| `tests.json` | `15a6ffcad7695b43d9d78b65ac9895142049d8b22cd6613de8e34b522a3aa012` |
