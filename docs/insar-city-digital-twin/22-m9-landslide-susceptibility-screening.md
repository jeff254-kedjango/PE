# 22 — M9 implementation record: landslide and slope-instability intelligence (CORE, workstream 1)

- **Date:** 2026-12-07 · **Base:** `fa1fc89` + uncommitted M9 work
- **Scope of this record:** the CORE part of milestone 9 ([07](07-milestone-dependencies-and-risk-register.md), M9 row).
  The Commerce work package WP-C9 is recorded elsewhere.
- **Status in one line:** a first landslide **terrain screening** capability is implemented and one real run exists
  for Nakuru, Mombasa and Nairobi (in that order). It is **REGIONAL, PROVISIONAL and UNVALIDATED**: susceptibility
  skill (ROC AUC, [05 §6.7](05-performance-and-quality-specification.md)) is **NOT VERIFIED — DATA-BLOCKED** because
  no landslide inventory exists on the host. Nothing is trained or calibrated. No hazard or risk classes, no
  probability, no thresholds are produced.

Nothing in this record is an Owner decision. Nothing was downloaded or acquired for it. Synthetic fixtures tested the
software; they establish no accuracy.

## 1. Data baseline — what is actually on disk (measured 2026-12-07, not taken from documentation)

Command: `cd dev && python3 -m landslide baseline …` (every file of the M3 source manifest re-hashed; the derived
products verified against `derived-manifest.json`; evidence `01-baseline.*`). M3 source manifest SHA-256
`43ee4c02…`, derived manifest `24df20dc…`. "Set digest" = SHA-256 of the sorted `sha256  path` lines of a dataset.

| Dataset | Source · version | Licence (as recorded at acquisition) | Dates | Files · checksum state · set digest | Coverage · resolution | Used by M9 1.0.0? |
|---|---|---|---|---|---|---|
| Surface model (DS-ENV-001) | Copernicus DEM GLO-30 Public, DSM, EGM2008 | Copernicus WorldDEM-30 licence (ESA custom) | acquired 2026-11-24; surface epoch 2011–2015 | 11 tiles, 11 / 11 match · `ec087cca1332` | the three processing extents · 1″ | **Yes** — through the M3 derived surface model |
| M3 surface model per county | `m3_dem_glo30_dsm_epsg32737_30m` (bilinear warp, EPSG:32737) | inherits DS-ENV-001 | built 2026-11-24 | 3 COGs, 3 / 3 match, registered, STAC items match · `d5b5ff67…` (Mombasa) `ba915d2a…` (Nairobi) `dfced402…` (Nakuru) | extent envelope + 3 cells · 30 m | **Yes** |
| M3 slope per county (DS-LS-003) | `m3_slope_dsm_glo30_epsg32737_30m` (Horn 1981, degree) | inherits DS-ENV-001 | built 2026-11-24 | 3 COGs, 3 / 3 match, registered, STAC items match · `ea252b41…` `704967f4…` `e9825663…` | same grid · 30 m | **Yes — reused as it is** |
| Processing extents | `m3_processing_extents_level12_geodesic2km_v2` (ADR-0012 union policy: county ∪ Level-12 upstream catchments + 2 km) | inherits HydroSHEDS / boundary sources | built 2026-11-24 | 1 file, match · `074f8602…` | 3 counties (33 / 42 / 108 basins) | **Yes** — the domain |
| Selected catchments | `m3_selected_catchments_level12_repaired` | HydroSHEDS licence | built 2026-11-24 | 1 file, match · `5b8a40ce…` | — | **Yes** — recorded input of the domain |
| County boundaries (DS-ADM-001) | geoBoundaries KEN ADM1 `32016919` | "Public Domain" as declared in its metadata | acquired 2026-11-24 | 2 files, match · `46b09710f7a5` | Kenya | **Only to count cells** inside / outside a county; never to clip |
| Land cover (DS-ENV-007) | ESA WorldCover 2021 v200 | CC BY 4.0 | 2021; acquired 2026-11-24 | 6 tiles, match · `1add7af7015a` | extents · 10 m | **No** — categorical; class weights need an inventory |
| Soil (DS-ENV-009) | SoilGrids 2.0, native 250 m IGH lattice | CC BY 4.0 | published 2020; acquired 2026-11-24 | 252 files, match · `14affb1a01a5` | extents · 250 m | **No** — texture predictions are not strength or depth |
| Hydrology (DS-ENV-005) | HydroBASINS Africa v1c; HydroRIVERS Africa v1.0 | HydroSHEDS v1 licence | acquired 2026-11-24 | 1 + 1 archives, match · `e356a37a938d`, `a8bf7b7d6569` | Africa | **No** as a factor (the extents derive from HydroBASINS) |
| Contributing area / TWI | M8 products `flood_terrain_upstream_area`, `flood_terrain_twi` (run `m8f-7043d899…`) | inherits DS-ENV-001 | 2026-12-06 | present | extents · 30 m | **No** — not duplicated; D8 routing on a surface model, sign and weight unsupported without an inventory |
| Rainfall TAMSAT 3.1 (DS-FLD-015) | monthly RFE v3.1 | CC BY 4.0 | **2020 only**: 12 monthly files (+ one download-test file of 2021) | 12 validated crops in `pe-rainfall-a41c504f` and `pe-rainfall-continuation-92c4be6`; the default `pe-rainfall` root holds only an empty `.part` file | Africa · ≈ 4 km | **No** — one year of monthly totals is neither a climatology nor a trigger |
| Rainfall IMERG V07B (DS-FLD-010) | — | licence text NOT VERIFIED | — | **not acquired**: only one CMR metadata record | — | **No** — never substituted |
| Rainfall CHIRPS v3 (DS-FLD-009) | M3 crops, 1981-01 … 2026-10 | CC BY 4.0 (CHC statement) | acquired 2026-11-24 | 550 crops, match · `eb0c20ed5f2a` | extents · 0.05° | **No** — historical M3 record (ADR-0013) |
| Geology (DS-ENV-010) | — | — | — | **not on disk** | — | **No** |
| LHASA v2 (DS-LS-001) | NASA | NOT VERIFIED | — | **not acquired** | — | **No** |
| GLC / COOLR (DS-LS-002) | NASA | NOT VERIFIED | — | **not acquired** | — | **No** |
| National / county inventory (DS-LS-004) | NDOC / county disaster units | — | — | **unavailable** | — | **No** |

**Slope product verification — PASS.** Registered in the derived manifest; every file present with its recorded size
and SHA-256; STAC items carry the same checksums; and during the run the M3 slope was compared with Horn's slope of
the M3 surface model on **every** cell: 34,564,060 (Nakuru), 11,980,745 (Mombasa), 8,091,720 (Nairobi) cells compared,
largest difference 3.8 × 10⁻⁶ °, no cell valid in one and missing in the other.

**Landslide inventory search.** Names matching `landslide | coolr | lhasa | ndoc | glc | global_landslide |
mass movement | slope failure | debris flow | rockfall` were searched under the home directory, `/tmp`, `/opt`,
`/srv`, `/var/tmp`, `/data` (94,386 files scanned). One match outside this work item's own artefacts: the directory
`~/.local/share/pe-evidence/m8close-m9-sfa1fc89/landslide` — inspected: run logs of another engineering trajectory's
landslide work, no observation. **No landslide inventory is on the host.**

## 2. Method

Module `dev/landslide` (system Python 3.10.12, GDAL 3.4.1, numpy 1.21.5, PROJ 8.2.1; no new dependency). Model
`pe-landslide-terrain-screening` **1.0.0**. Command `cd dev && /usr/bin/python3 -m landslide run …`
([README](../../dev/landslide/README.md)).

- **Grid.** EPSG:32737, 30 m, the M3 grid cell for cell — **no resampling**. CRS is verified before any pixel is read
  (`m3qa.geo.require_crs`): a missing, unreadable or different CRS stops the run. Surface model and slope must share
  geotransform and size.
- **Domain.** Valid surface cells whose centre lies in the M3 processing extent. The county boundary never clips.
- **NoData.** −9999 in every file. A cell whose window (3 × 3 for gradient and curvature, 11 × 11 for relief) leaves
  the raster or holds a missing height has no value. A cell whose gradient is exactly zero — the flattened water
  surfaces of the Copernicus DEM — has no slope direction: no aspect, no curvature, **no index**. Missing is never
  zero, never "stable", never "low".
- **Factors** (separate continuous layers):
  - slope — the M3 product (Horn 1981), reused; not published a second time;
  - aspect — direction of steepest descent from the same Horn derivatives, degrees clockwise from grid north;
  - profile and plan curvature — second derivative along / across the slope direction from the 3 × 3 derivatives of
    Zevenbergen & Thorne (1987), 1/m; positive = concave / convergent;
  - local relief — max − min of the surface in the 11 × 11 cell window (330 m).
- **Screening index** (unitless, [0, 1]):

  `index = 0.60·S + 0.25·R + 0.15·C` with `S = sin β` (β = M3 slope), `R = min(relief / 330 m, 1)`,
  `C = min(max(plan curvature × 30 m, 0), 1)`.

  `S` is the fraction of gravity acting along the slope; `R` is the mean gradient across the window (the height of
  slope a 3 × 3 kernel does not see); `C` is across-slope concavity, where water converges. **The weights are
  engineering assumptions** — fixed before any result was looked at, fitted to nothing, approved by nobody. The index
  is an ordering of cells by terrain geometry: not a probability, not a class. No threshold on it has an established
  meaning and none is supplied.
- **Not used, and why** — recorded per dataset in every manifest (`spec.INPUT_DECISIONS`), see the table in §1.
- **Reproducibility.** Run id = SHA-256 of model version, parameters and every input checksum. Manifest and bundle
  carry input checksums, software versions, parameters, per-county statistics and their own SHA-256. COGs are encoded
  single-threaded: the same inputs give byte-identical files.

### 2.1 Limitations (recorded in every product)

REGIONAL at 30 m, PROVISIONAL, UNVALIDATED · a Digital Surface Model: buildings, canopy, embankments are in it, and
every derivative carries that bias (strongest in built-up and forested areas); vertical accuracy unverified here ·
geometry only: no geology, soil strength or depth, groundwater, land cover or land-use change, road cuts, quarries,
rainfall or seismic trigger, past landslides · features smaller than a few cells are not resolved · UTM scale factor
(−0.04 % … +0.1 % in distance) · second derivatives amplify surface noise · internal engineering use only
(distribution of products derived from the Copernicus DEM and HydroSHEDS is not cleared).

## 3. Results of the real run

Run `m9l-411a46d3a3c5f7207fac` · `~/.local/share/pe-m9-landslide/runs/m9l-411a46d3a3c5f7207fac/` (601 MB; 15 COGs,
STAC catalogue, manifest `4ba64901…`, bundle `4ee130e8…`) · 191 s (Nakuru 113 s, Mombasa 45 s, Nairobi 30 s); about
2.4 GB peak resident memory was measured on an earlier trial of the same code (that log was not kept). Inputs: the 8 M3 rasters, the extents, the catchments and the geoBoundaries archive (cell counts only).

### 3.1 Extents and coverage

| County | Grid (cols × rows) | Raster cells | Cells in processing extent | Domain cells (valid surface) | Domain km² | Extent cells without surface | Raster cells outside the extent (NoData) | Zero-gradient cells in domain |
|---|---|---|---|---|---|---|---|---|
| Nakuru | 5542 × 6241 | 34,587,622 | 17,670,111 | 17,670,111 | 15,903.1 | 0 (0 %) | 16,917,511 (48.91 %) | 231,943 (1.313 %) |
| Mombasa | 4335 × 2767 | 11,994,945 | 6,708,026 | 6,708,026 | 6,037.2 | 0 (0 %) | 5,286,919 (44.08 %) | 142,993 (2.132 %) |
| Nairobi | 2662 × 3044 | 8,103,128 | 5,250,007 | 5,250,007 | 4,725.0 | 0 (0 %) | 2,853,121 (35.21 %) | 3,820 (0.073 %) |

The domain is larger than the county: of the domain cells, 8,288,067 (Nakuru), 251,488 (Mombasa) and 783,638
(Nairobi) lie inside the geoBoundaries county; the rest are upstream catchment and buffer. Nothing is clipped.

### 3.2 Layers — valid cells, NoData and statistics over the domain

| County | Layer [unit] | Valid cells | NoData in domain | NoData % | min | p05 | p50 | mean | p95 | p99 | max |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Nakuru | aspect [degree] | 17,438,168 | 231,943 | 1.3126 | 0 | — | — | — | — | — | < 360 |
| Nakuru | local relief [m] | 17,669,992 | 119 | 0.0007 | 0 | 4.438 | 32.73 | 41.81 | 113.8 | 171.2 | 403.6 |
| Nakuru | plan curvature [1/m] | 17,435,704 | 234,407 | 1.3266 | −0.03681 | −0.003162 | −2.57e-05 | −5.12e-05 | 0.002982 | 0.007208 | 0.04553 |
| Nakuru | profile curvature [1/m] | 17,435,704 | 234,407 | 1.3266 | −0.0504 | −0.003445 | 1.28e-05 | 4.99e-05 | 0.003743 | 0.008516 | 0.05795 |
| Nakuru | **screening index [1]** | 17,435,585 | 234,526 | 1.3272 | 0.0004 | 0.0117 | 0.0802 | 0.1080 | 0.3077 | 0.4404 | 0.8939 |
| Mombasa | aspect [degree] | 6,565,033 | 142,993 | 2.1317 | 0 | — | — | — | — | — | < 360 |
| Mombasa | local relief [m] | 6,707,734 | 292 | 0.0044 | 0 | 3.037 | 9.82 | 14.85 | 40.21 | 80.38 | 484.4 |
| Mombasa | plan curvature [1/m] | 6,562,664 | 145,362 | 2.1670 | −0.02816 | −0.001417 | −1.64e-05 | −3.01e-05 | 0.001277 | 0.00343 | 0.03955 |
| Mombasa | profile curvature [1/m] | 6,562,664 | 145,362 | 2.1670 | −0.03461 | −0.001366 | 1.36e-05 | 2.98e-05 | 0.001486 | 0.004009 | 0.03224 |
| Mombasa | **screening index [1]** | 6,562,451 | 145,575 | 2.1702 | 0.0007 | 0.0078 | 0.0253 | 0.0400 | 0.1198 | 0.2221 | 0.8374 |
| Nairobi | aspect [degree] | 5,246,187 | 3,820 | 0.0728 | 0 | — | — | — | — | — | < 360 |
| Nairobi | local relief [m] | 5,249,846 | 161 | 0.0031 | 0 | 2.248 | 11.58 | 18.27 | 53.53 | 99.45 | 341.0 |
| Nairobi | plan curvature [1/m] | 5,245,649 | 4,358 | 0.0830 | −0.02906 | −0.001438 | −1.83e-05 | −2.51e-05 | 0.001287 | 0.003381 | 0.03726 |
| Nairobi | profile curvature [1/m] | 5,245,649 | 4,358 | 0.0830 | −0.02804 | −0.001716 | −3.36e-06 | 2.35e-05 | 0.001707 | 0.00503 | 0.03195 |
| Nairobi | **screening index [1]** | 5,245,488 | 4,519 | 0.0861 | 0.0004 | 0.0052 | 0.0282 | 0.0476 | 0.1574 | 0.2677 | 0.7334 |

Where the NoData comes from: aspect and curvature have no value on zero-gradient cells (consistent with the
flattened water surfaces of the Copernicus DEM — lakes in the Nakuru extent, the ocean at Mombasa; not checked
against a water mask); relief has none where the 11 × 11 window leaves the raster; the index has none where any of its terms has none. Aspect is a direction: its statistics are counts per
45° sector (in the manifest), not a mean.

M3 slope over the domain (input; reporting bins are not classes):

| County | mean ° | p50 | p95 | p99 | max | ≥ 15° | ≥ 25° | ≥ 35° | ≥ 45° | Surface height m |
|---|---|---|---|---|---|---|---|---|---|---|
| Nakuru | 7.002 | 4.819 | 21.456 | 31.351 | 67.16 | 12.111 % (1,926.0 km²) | 2.956 % (470.1 km²) | 0.477 % (75.9 km²) | 0.039 % (6.2 km²) | 992.5 – 3,999.5 |
| Mombasa | 2.563 | 1.547 | 8.235 | 15.705 | 67.02 | 1.114 % (67.2 km²) | 0.311 % (18.8 km²) | 0.061 % (3.7 km²) | 0.009 % (0.5 km²) | 0.0 – 1,544.1 |
| Nairobi | 3.124 | 1.718 | 11.085 | 19.294 | 49.17 | 2.351 % (111.1 km²) | 0.328 % (15.5 km²) | 0.052 % (2.4 km²) | 0.001 % (0.1 km²) | 1,439.4 – 2,455.7 |

### 3.3 Nakuru first — the escarpment-focused summary

Definition (from the data, stated in the manifest): the **steep-terrain portion** of a county is the set of domain
cells whose M3 slope is at or above the county's own 95th-percentile slope. It is a descriptive subset — not a mapped
escarpment, not a hazard zone, not a class. The same summary exists for the other two counties.

| | Nakuru | Mombasa | Nairobi |
|---|---|---|---|
| Slope threshold (own p95) | 21.456° | 8.235° | 11.085° |
| Cells · area | 883,507 · 795.2 km² | 335,402 · 301.9 km² | 262,501 · 236.3 km² |
| Bounding box (W, S, E, N) | 35.228, −1.239, 36.718, 0.443 | 38.622, −4.264, 39.779, −3.567 | 36.569, −1.844, 37.285, −1.028 |
| Slope: p50 · mean · p95 · max | 26.07° · 27.46° · 37.76° · 67.16° | 10.88° · 13.11° · 26.67° · 67.02° | 14.68° · 16.22° · 26.48° · 49.17° |
| Surface height: min · p50 · max | 994 · 2,335 · 3,987 m | 0 · 131 · 1,544 m | 1,448 · 1,909 · 2,453 m |
| Local relief (330 m): p50 · mean · p95 · max | 127.0 · 132.9 · 215.4 · 403.6 m | 46.2 · 59.8 · 148.6 · 484.4 m | 61.2 · 73.0 · 154.3 · 341.0 m |
| Plan curvature: p50 · p95 | −0.00037 · 0.00679 1/m | −0.00027 · 0.00411 1/m | −0.00021 · 0.00407 1/m |
| Screening index: min · p50 · mean · p95 · max | 0.241 · 0.367 · 0.383 · 0.524 · 0.894 | 0.094 · 0.153 · 0.184 · 0.381 · 0.837 | 0.128 · 0.203 · 0.226 · 0.384 · 0.733 |
| Cells without an index value | 23 | 0 | 36 |
| Facing (cells per sector N, NE, E, SE, S, SW, W, NW) | 81,740 · 76,553 · 99,448 · 76,571 · 85,037 · 127,329 · 193,070 · 143,759 | 35,903 · 36,251 · 50,321 · 52,734 · 35,206 · 33,995 · 45,384 · 45,608 | 35,265 · 38,156 · 27,250 · 25,659 · 37,495 · 36,994 · 40,219 · 21,463 |

What the numbers say, and no more: Nakuru's processing extent is by far the steepest of the three — 12.1 % of it is
at or above 15° against 1.1 % (Mombasa) and 2.4 % (Nairobi) — and its steepest twentieth has a median local relief
of 127 m in a 330 m window. Of that portion 52.5 % faces between south-west and north-west (464,158 of 883,507
cells), against 37.5 % if the eight sectors were equally frequent. Which of those slopes are escarpments, and which
have failed or may fail, the data cannot say: there is no inventory.

### 3.4 Determinism

| Check | Result |
|---|---|
| `python3 -m landslide verify <run dir>` | ok: 36 manifest files present with their size and SHA-256; manifest and bundle match their own hashes; no contract finding |
| Independent second run into a new root (`pe-m9-landslide-repro`) | same run id; the SHA-256 of all 38 files except `run-log.json` identical (`cmp` exit 0) |
| Third run into the same root | `reproduced (identical to the existing run directory; nothing replaced)` |

## 4. Training, calibration, validation — structure only

`dev/landslide/learning.py` keeps the three steps apart for the day an inventory exists, and is **not used by the
run**: `blocked_split` assigns square blocks (never single samples) to train / calibrate / validate by a hash of block
and seed, and drops samples within `buffer_m` of a block edge so that two samples of different folds are at least
`2 · buffer_m` apart — with a buffer of half the relief window (165 m) no feature of a validation sample is computed
from cells a training sample used; `assert_no_leakage` proves it on the data; `temporal_split` keeps landslides dated
before a cut-off for fitting and later ones for validation; `fit_logistic`, `fit_platt` and the held-out AUC each
see their own fold only. It was exercised on **synthetic fixtures only** — invented positions, factors and labels.
Those records say "SYNTHETIC … not accuracy"; nothing fitted on them is published or used.

## 5. Validation status

**ROC AUC against a held-out inventory (05 §6.7; target ≥ 0.75, provisional): NOT VERIFIED — DATA-BLOCKED.**
No independent, authorised inventory is on the host; no observation was invented; **no AUC was computed on real
data**. Record: `20-validation-status.stdout` (`python3 -m landslide validation-status`).

The harness (`dev/landslide/validation.py`):

- AUC by Mann–Whitney with midranks (ties count one half; a constant score gives exactly 0.5); a single class is
  **UNDEFINED**, never 0.5 or 1.0; samples without a score (NoData) or without a label are excluded and counted;
  sample size, class balance and spatial coverage are part of every result.
- A label raster must be on the product's grid, a sample file in its CRS — declared, readable, identical — or the
  comparison is refused. Nothing is resampled or reprojected by assumption.
- Evidence classes: `synthetic_fixture` → always NOT VERIFIED. `independent_real` → needs source, provider, licence,
  authorisation, event dates, geometry type, mapping method, completeness, positional uncertainty, the definition of
  the non-landslide samples and the checksum; the inventory must be neither an input nor a product of the run nor
  anything the scored quantity was fitted on.
- **Fail closed.** A result is formal only under a protocol registered in `validation.APPROVED_PROTOCOLS`, a constant
  in the source that ships **empty**. The command-line option `--protocol` only names a protocol; no argument, file or
  environment variable carries an approval. With nothing registered, a real comparison is EXPLORATORY / NOT VERIFIED.

### 5.1 What is required to move it — exact data requirements

1. An inventory of observed landslides inside the M3 processing extents, from a named source (DS-LS-004: National
   Disaster Operations Centre / county disaster units, or a published scientific inventory), under a recorded licence
   or data-sharing agreement **and** the Project Owner's authorisation.
2. Per landslide: geometry (point, or better the source-area polygon) with its CRS, the event date or date range,
   the mapping method, the positional uncertainty in metres.
3. A statement of completeness: the area and period actually surveyed. Report-based catalogues (NASA GLC / COOLR) are
   biased towards roads and settlements and sparse in Kenya.
4. The definition of non-landslide samples (surveyed area minus mapped landslides plus a buffer — never "everywhere
   nothing was reported"), fixed before any score is computed.
5. Independence from the run and from any fitting data; the file's SHA-256 and its catalogue entry (03 §F).
6. An Owner-approved validation protocol: metric, acceptance threshold (0.75 is provisional), minimum numbers of
   landslide and non-landslide samples, the spatial / temporal hold-out rule.
7. Enough events for the AUC's uncertainty to allow a decision.

### 5.2 Procedure when data is supplied

1. Register the inventory (catalogue row, licence / authorisation evidence, SHA-256) before any use.
2. Reproject it explicitly to EPSG:32737 from its declared CRS; write the sample file
   `{crs, samples: [{x, y, label, event_date}]}` or a 0 / 1 / NoData label raster on the product grid.
3. Split spatially and temporally before looking at any score (`learning.blocked_split`, `learning.temporal_split`);
   keep the split record.
4. If a model is to be fitted: training fold only, calibration fold only (`learning.fit_calibrate_validate`). The
   index of version 1.0.0 needs no fitting.
5. Score the held-out fold only: `python3 -m landslide auc --index … --samples … --evidence independent_real
   --inventory-source … --run-bundle …`.
6. The record is EXPLORATORY until the Owner approves a protocol and it is added to `APPROVED_PROTOCOLS` by a
   reviewed change; only then is PASS / FAIL formal.
7. Only after a formal result may a later twin contract and migration let a coverage state rise above
   `processed_awaiting_qc`. Version 1 has no such path.

## 6. Twin integration

Same pattern as M8 ([20 §1.8](20-m8-flood-hazard-screening.md#18-twin-integration)); no second registry.

| Part | What |
|---|---|
| Migration `0025_m9_landslide_screening.sql` (forward-only; no grant, no SECURITY DEFINER) | data source `m9.landslide_terrain_screening` (schema-default licensing states: no authorisation recorded on the Owner's behalf); table `landslide_product` (append-only); trigger `trg_coverage_record_landslide_validated` on `coverage_record` |
| `twin/landslide_contract.py` | 10 layers × 3 counties: 5 produced, 5 not (susceptibility model — unavailable; national inventory — unavailable; GLC / COOLR — not acquired; LHASA — not acquired; rainfall trigger — unavailable), each with reason and external dependency; `check_product` |
| `twin/ingest_landslide.py` | one transaction as `twin_worker`: generation, one derivation run per county with every hashed input and product, provenance, products, coverage records per layer × county × dimension; idempotent by bundle hash; never creates geography |
| `twin/api/landslide.py` | `GET /v1/landslide/coverage`, `/v1/landslide/products`, `/v1/landslide/at` — session required; state and metadata only |
| Role model (`ops/db/privileges.py`) | `landslide_product` append-only: `twin_worker` SELECT + INSERT, `twin_api` SELECT, contribution credential nothing; the coverage guard registered so that its absence is an audit finding |

**No path to a validated state.** In this version nothing elevates a landslide layer:

| Layer of defence | What it refuses |
|---|---|
| Contract | a validation status other than NOT VERIFIED (there is no MEASURED), a score, an evidence class, an evidence reference, an approval, a coverage state other than `processed_awaiting_qc`, classes, thresholds, a probability, labels other than REGIONAL / PROVISIONAL / UNVALIDATED; `coverage_state_for` ignores its argument |
| Ingestion | a re-signed bundle making any such claim, or recording training or calibration — the whole bundle, nothing written |
| Database | `landslide_product`: `validation_status = 'NOT VERIFIED'`, `validation_evidence_class = 'none'`, `auc IS NULL`, exact labels, `surface_model = 'digital_surface_model'` — for every writer, superuser included; `coverage_record`: a landslide layer cannot be inserted as `validated` or `validated_with_limitations` |
| API | a coverage record that says validated (possible only with the guard disabled) is not believed: state `inconsistent_validation_record`, value withheld |

The API never returns a factor or index value, a statistic of the values, a class or a file: products show labels,
scenario, epoch, validation gate, CRS, resolution, NoData, checksum, method, inputs, limitations and the valid /
NoData cell counts. A point outside the three counties answers `no_coverage_record`, with the statement that this is
not low susceptibility. The real run was **not** ingested into any standing database (tests use throwaway clusters
and a synthetic run). *[Corrected 2026-12-15: this sentence originally said that no standing database exists. That
is not the case — a standing development twin database exists (since 2026-12-12) at schema version 25 with
`0025_m9_landslide_screening` applied and holds no M9 record; see §10.3 and §11.3.]*

## 7. Tests and evidence

Evidence: `~/.local/share/pe-evidence/m9-sfa1fc89/m9-landslide/` (each step with command, cwd, exit code).

| Suite | Executed | Passed | Failed | Skipped | Exit | Evidence |
|---|---|---|---|---|---|---|
| `dev/landslide/tests` — system Python 3.10 + GDAL; synthetic fixtures with explicit CRS | 62 | 62 | 0 | 0 | 0 | `40-dev-landslide-unittest.*` |
| `twin/tests/test_ingest_landslide.py` + `twin/tests/test_twin_api_landslide.py` — PostgreSQL 14 + PostGIS, throwaway clusters, synthetic run | 115 | 115 | 0 | 0 | 0 | `30-twin-landslide.*` |
| Existing twin files whose pins changed: `test_verified_reviewer_identity`, `test_contribution_credential_least_privilege`, `test_identity_m5_2_migration`, `test_twin_api_residual_hardening`, `test_privileges`, `test_database_privilege_boundary`, `test_provisioning`, `test_postgis` | 139 | 139 | 0 | 0 | 0 | `31-twin-pins.*` |
| Upgrade / migration tests of `test_identity_evidence`, `test_ingest_flood`, `test_flood_formal_validation` (`-k "upgrade or migration_00 or fresh_install"`) | 6 | 6 | 0 | 0 | 0 | `32-twin-upgrade.*` |
| bandit on `dev/landslide`, `twin/landslide_contract.py`, `twin/ingest_landslide.py`, `twin/api/landslide.py` (2,306 lines) | — | no issue; no `# nosec` | | | 0 | `50-static-bandit.*` |
| ruff `--select E9,F63,F7,F82` on the same files and the three twin test files | — | clean | | | 0 | `51-static-ruff.*` |

What the tests cover: factor math on a plane, a cone and a parabolic ridge (closed-form values); the gradient equal to
the M3 slope function; NoData propagation through every factor and the index; a level surface has no index; CRS
refusal (missing, unreadable, incompatible) and grid mismatch for the run and for the AUC harness; a slope that is not
the slope of its surface; block-size independence; byte-identical reproduction; verify and tamper detection, including
a re-signed bundle that claims validation; AUC against exhaustive pair counting, ties, single class, NoData; evidence
classes, the empty protocol registry and the absence of any approval argument; blocked split without spatial leakage
(brute-force distance check) and detection of a leaked sample; temporal split; twin ingestion, idempotence, refusal of
59 contract-breaking and 6 validation-claiming bundles, 22 database refusals as worker and as superuser, the coverage
guard for three writers, coverage states including no-product and outside-coverage, API non-disclosure, privileges.

Not run by this work item: the full twin tier (run once by the lead), `dev/m3qa/tests` and `dev/flood/tests`
(`dev/m3qa` and `dev/flood` were not modified; `dev/landslide` imports `flood.pipeline.load_m3` and `m3qa.geo`).

## 8. Acceptance summary — separate lines

| Line | Status |
|---|---|
| Engineering: pipeline, real run for three counties, determinism, NoData / CRS rules, twin integration, focused tests | **PASS** for what §7 lists as executed; the full twin tier is the lead's run |
| Scientific: susceptibility skill, ROC AUC vs held-out inventory (05 §6.7, provisional ≥ 0.75) | **NOT VERIFIED — DATA-BLOCKED** |
| Owner acceptance of M9 | not requested by this record |

## 9. For the Project Owner

1. **DS-LS-004** — a data-sharing agreement with NDOC / the county disaster units (Nakuru first) is the dependency
   of every validation and of any fitted model. Without it M9 stays a terrain screening.
2. **Validation protocol and threshold** — AUC ≥ 0.75 is provisional; the non-landslide sampling rule, minimum sample
   and hold-out rule are undecided. None is registered.
3. **Index weights** (0.60 / 0.25 / 0.15) are engineering assumptions of version 1.0.0.
4. **DS-LS-002 (COOLR) / DS-LS-001 (LHASA)** — whether to verify their licences and acquire them, knowing their
   limits (reporting bias, ≈ 1 km).
5. **Authorisation of the derived products** — the data source row records none; distribution stays pending legal
   review, as for M8.

## 10. Re-verification 2026-12-15

- **Date:** 2026-12-15 · **Base:** `10b4fa9` + uncommitted work of this date · **Kind:** engineering verification of
  what exists on this host today. The counties were **not** processed again; the analytical model
  (`pe-landslide-terrain-screening` 1.0.0, §2) is unchanged; nothing was downloaded; no real database was written.
- Sections 1 – 9 above are the record of 2026-12-07 and are left as written. Where this section differs, this
  section is the current statement. Nothing here is an Owner decision or an Owner acceptance.
- **Status in one line:** the run `m9l-411a46d3a3c5f7207fac` is intact, reproducible and unchanged; it is **not
  registered in the real twin database**, which therefore answers "inputs acquired — no screening run registered" and
  never `processed_awaiting_qc`; statistical validation remains **NOT VERIFIED — DATA-BLOCKED**.

Evidence: `~/.local/share/pe-evidence/2026-12-15-m9-m10/m9-landslide/` (file names below are in that directory).

### 10.1 Which run is the record

The shared output root `~/.local/share/pe-m9-landslide/runs/` holds **two** run directories.

| Run directory | What it is | State today |
|---|---|---|
| `m9l-411a46d3a3c5f7207fac` (601 MB, 39 files) | the run of this record (§3), written by `dev/landslide` of this repository on 2026-12-07 15:38 UTC | **the current valid record** — every check of §10.2 passes |
| `m9l-942e33755e7e7d3e6dcc` (345 MB, 25 files) | written 2026-12-07 15:53 UTC by **another landslide implementation that is not in this repository** (see the `NOTICE-runs-removed-2026-12-07.txt` in the root): 3 layers per county (Laplacian curvature, 7-cell local relief, a mid-rank percentile index of slope and relief with weights 0.5 / 0.5) | **not a record of M9.** Its files match its own manifest, but it declares the same model id and version (`pe-landslide-terrain-screening` 1.0.0) and tool name (`dev/landslide 1.0.0`) for a different method; `python3 -m landslide verify` reports 29 contract findings and `twin/ingest_landslide.check_bundle` refuses it (`bundle lacks 'validation'`; its products carry `classes` / `thresholds` keys and no labels). It cannot be registered. It was not modified or removed (`22-other-run-m9l-942e-refused.log`) |

Three further directories hold byte-identical reproductions of `m9l-411a…` made on 2026-12-07 and 2026-12-08:
`~/.local/share/pe-m9-landslide-repro`, `…-A-verify.2Cermk`, `…-verify-m10-s8dbe3a0`.

A run id alone does not identify the method: the id is a hash of model id, version, parameters and inputs, and both
directories carry the same model id and version. The record is identified by run id **and** manifest SHA-256
`4ba64901…0f61` / bundle SHA-256 `4ee130e8…a5e9`.

### 10.2 What was re-checked, and how

All read-only against the data roots. Script and output: `20-verify-run-readonly.*`, `21-window-recompute.*`.

| Check | Method | Result |
|---|---|---|
| Manifest and bundle integrity | `landslide.pipeline.verify`: 36 manifest files re-hashed (size + SHA-256), manifest and bundle against their own SHA-256, bundle against manifest, contract findings; no file on disk outside the manifest | ok, no finding |
| Inputs against the manifest | all 9 hashed inputs (3 surface models, 3 slope rasters, extents, catchments, the geoBoundaries archive) re-hashed on disk today | 9 / 9 identical; M3 derived manifest still `24df20dc…` |
| Source and run identity | run id recomputed from the manifest (model, parameters, input checksums) and, separately, from the parameters of the code in the working tree | both give `m9l-411a46d3a3c5f7207fac`: the code that would run today is the code that produced the record; recorded software = installed software (Python 3.10.12, GDAL 3.4.1, numpy 1.21.5, PROJ 8.2.1) |
| County coverage | products per county in the bundle | 3 / 3 counties, 5 layers each, 15 COGs |
| CRS, geometry, resolution | each COG opened: CRS equal to EPSG:32737; geotransform and size equal to the M3 surface model of the county; north-up, 30 m square cells; COG layout with overviews; unit of the band equal to the bundle's | 15 / 15 |
| NoData | declared −9999 in every file, Float32, no non-finite cell; valid-cell count, minimum and maximum of every layer equal to the manifest (146,608,518 valid cells in total); index within [0, 1], aspect within [0, 360); tags state `REGIONAL, PROVISIONAL, UNVALIDATED`, the surface model and "no value — NOT stable ground, NOT low susceptibility" | 15 / 15 |
| Reproducibility — stored reproductions | the 38 hashed files of each of the three reproduction directories compared with the record | 38 / 38 identical in each (only `run-log.json`, the wall-clock times, differs — by design) |
| Reproducibility — partial recomputation | per county three row bands (first 96 rows, 192 rows around the row with most domain cells, last 96 rows; full width, halo of 5 rows) recomputed from the M3 surface model and slope with the working-tree `terrain.*` and compared with the stored COGs **bit for bit**, values and NoData mask, 5 layers | 45 / 45 comparisons identical (24,074,880 cells compared); M3 slope vs Horn's slope of the surface model ≤ 1.9 × 10⁻⁶ ° in every band |
| Reproducibility — software test | `dev/landslide/tests` `RunTests.test_same_inputs_give_the_same_run_and_identical_files` (synthetic surface) | pass (§10.6) |

What this does **not** establish: a full recomputation of the three counties was not made today (not required, and
the host is shared); the last full reproductions are those of 2026-12-08.

**Processing resources — as recorded at run time, not re-measured.** The record's own `run-log.json`: 191.1 s
(Nakuru 113.3, Mombasa 44.6, Nairobi 30.3). Peak resident memory of the record run itself was not captured (§3).
Three later full runs of the same code on the same inputs, each byte-identical to the record, were measured with
`/usr/bin/time -v` on 2026-12-08 (`…/pe-evidence/m10-s8dbe3a0/m9-landslide/05-`, `06-`, `07-run-new-root-*.stderr`):
peak resident set 2,310,504 / 2,360,700 / 2,371,720 kB (≈ 2.3 GB), wall clock 3:59.77 / 2:54.86 / 5:11.60 on a loaded
host, 0 swaps. This replaces "about 2.4 GB … that log was not kept" of §3 with a kept measurement. Today's read-only
checks: 31 s / 603 MB and 11 s / 495 MB peak.

### 10.3 Registration in the twin — the real database, read-only

Read as `twin_api` in a read-only session (`SELECT` only; `10-real-twin-db-readonly.log`,
`11-real-twin-db-population-readonly.log`). §6 said "none exists"; a standing development twin database exists since
2026-12-12 (PostgreSQL 14, 127.0.0.1:5433, database `twin`).

| Fact read from the real twin database on 2026-12-15 | Value |
|---|---|
| Schema version | 25 (26 rows, versions 0 – 25); `0025_m9_landslide_screening` applied 2026-12-12, recorded SHA-256 `5644f54b…` = the file in the repository |
| `landslide_product` rows | **0** |
| `coverage_record` rows of a landslide layer (all history) / current | **0 / 0**; none `validated` |
| `dataset_generation`, `processing_run`, `provenance`, `publication_event` of the landslide source | **0** |
| `admin_unit`, `admin_boundary_version` | **0** — the M3 geography is not ingested either; the database holds reference rows only (28 data sources, migrations, policies) |
| Data source `m9.landslide_terrain_screening` | present: derived, `DS-LS-003`, `licence_verified` false, `internal_use` `not_authorized`, `distribution_clearance` `pending_legal_review`, `legal_review` `pending` |
| Guards | `trg_landslide_product_append_only`, `trg_coverage_record_landslide_validated`, `trg_coverage_record_append_only` present and enabled; all `landslide_product` check constraints present; `twin_api` holds `SELECT` only |

So the coverage state in the real twin database is **not** `processed_awaiting_qc`: there is no record at all, and
the API answers from the contract — the five screening layers `acquired` ("the inputs are acquired but no screening
run is registered in this twin database for the county: no product exists"), the other five `unavailable` /
`not_acquired`, every value withheld; `/v1/landslide/at` answers `no_coverage_record` for every point because no
county boundary is ingested. No validated state exists, and none is reachable (§6, re-tested in §10.6).

Registering the run there was **not done**: it is a write to the real database, it needs the M3 geography first
(a landslide bundle never creates geography), and neither is authorised by this verification.

**Registration and idempotency on disposable PostgreSQL.** The existing tests (synthetic run) were re-run (§10.6).
In addition the **real bundle** of `m9l-411a…` — every product file re-hashed — was ingested by the working-tree code
into a throwaway database of the twin suite's harness, with the suite's *synthetic* county geography
(`45-real-bundle-rehearsal-disposable.*`): 15 products registered, each NOT VERIFIED / no score / exact labels /
digital surface model / checksum of the bundle; 90 coverage records (45 `processed_awaiting_qc` for the five produced
layers × 3 counties × 3 dimensions, 45 `unavailable` / `not_acquired` for the layers without a product); a second
ingestion returned `already ingested` and changed no row count; `verify` six counts 0. That database no longer exists.

### 10.4 Defect found and corrected: a hashed input missing from the lineage

`twin/ingest_landslide.py` recorded, per county run, only the inputs a product names. The real bundle has **9** hashed
inputs; the ninth — `m3-inputs:boundaries/geoboundaries/geoBoundaries-KEN-ADM1-all.zip`, used only to count cells
inside / outside the county — is named by no product, so its checksum was written **nowhere** in the database,
although the run id and the manifest's county counts depend on it. §6 ("every hashed input") was therefore not true
for a real run; the synthetic test bundle has no such input, which is why the tests did not show it. The defect was
found on the real bundle on 2026-12-08 by an earlier verification
(`…/pe-evidence/m9h-m10-s8dbe3a0-A.KC1MEj/m9-landslide/90-landslide-fix.diff`); that change was never committed.

Correction (minimal, this date): such inputs are recorded on every county run with role `run_level:<role>`.
Regression test `test_a_hashed_input_no_product_names_is_recorded_on_every_county_run`
(`twin/tests/test_ingest_landslide.py`); on the real bundle the rehearsal of §10.3 finds all 9 inputs in the lineage
(30 `processing_input` rows: per county 4 named inputs + 1 run-level input + 5 product files). Nothing in the real
database needed repair: nothing was ever ingested there. Products, coverage, contract, migration and the analytical
model are untouched.

Also changed in the same test file because twin migration `0026` (M10) now exists:
`test_upgrade_from_24_adds_only_the_landslide_register_and_ends_as_a_fresh_install` applied "every pending
migration" and expected `[25]`; it now applies 0025 alone, checks it as before, then continues to the release — the
pattern of the M8 flood upgrade test. No assertion was removed.

### 10.5 API and Twin presentation — the states

Read in `twin/api/landslide.py`, `twin/landslide_contract.py`, `InSAR-Final-main/frontend/src/lib/workspace/layers.ts`,
`components/workspace/LayerPanel.tsx`, `CityWorkspace.tsx`; tests in §10.6.

| Situation | Twin API (`/v1/landslide/*`) | Workspace (layer panel row "Landslide screening") |
|---|---|---|
| Processed, awaiting QC | `state: processed_awaiting_qc`, `state_source: coverage_record`, `validation: NOT VERIFIED — DATA-BLOCKED`, value withheld | status row: "*n* of 10 landslide layers have a produced product … no value, class or raster is served, so nothing is drawn"; each layer listed with its state ("processed awaiting qc") |
| Inputs present, no run registered (the real database today) | `state: acquired`, `state_source: landslide_contract_default`, reason given, value withheld | "0 of 10 landslide layers have a produced product …"; each layer listed with its state |
| Source data unavailable / not acquired | `unavailable` / `not_acquired` with reason, acquisition status, external dependency and catalogue reference | listed per layer with that state |
| Outside coverage | `/v1/landslide/at`: `coverage_state: no_coverage_record`, "nothing is known here, which is not a statement of low or no landslide susceptibility" | the workspace asks per county of one of the three cities only; a point query is not offered |
| Invalid product record | `inconsistent_validation_record` (`coverage_record_refused` / `product_record_refused`), value withheld | listed with that state; the row stays a status |
| Unvalidated | every product: `validation.status: NOT VERIFIED`, labels `REGIONAL, PROVISIONAL, UNVALIDATED`, the 0.75 target marked provisional | the API statement ("REGIONAL, PROVISIONAL, UNVALIDATED … Absence of a value … is not absence of landslide hazard") is shown above the list |
| Service not answering | error envelope | "The twin's landslide coverage could not be read (…). Nothing is known here — which is not a statement of low or no hazard." |
| Formally validated | **unreachable**: `DISCLOSABLE_STATES` is empty; the contract, ingestion, the database and the API each refuse it (§6) | never drawn: the row has kind `status`, no legend, and cannot be switched on in any state |

No route returns a factor value, an index value, a statistic of values, a class or a file. No text of the API or of the
workspace turns a missing result into "low" or "no" risk.

**Limitations of the Twin presentation (recorded, not changed here).** The workspace shows a layer's state as the
API's state word with underscores removed; it does not show the reason, the external dependency or the validation gate
of a single layer, and gives an invalid record no emphasis of its own. Nothing of M9 is drawn on the map — by design,
since no value is served. Until 2026-12-15 no frontend test exercised the landslide row in its answered states (only
"service not answering"); `src/lib/workspace/landslideScreening.test.ts` was added (mocked frontend, synthetic answers).

### 10.6 Tests run on 2026-12-15

One process at a time, targeted files only; the full suites are the lead's run. Disposable PostgreSQL = throwaway
clusters of `twin/tests/conftest.py`, with the CI no-skip guard. The host ran at a load of about 20 throughout.

| Step | Evidence kind | Executed | Passed | Failed / error | Evidence |
|---|---|---|---|---|---|
| `dev/landslide/tests` (`unittest discover`, system Python + GDAL) | synthetic fixtures | 62 | 62 | 0 | `30-dev-landslide-unittest.*` (log; stdlib unittest writes no JUnit) |
| `twin/tests/test_ingest_landslide.py`, first attempt | disposable PostgreSQL, synthetic run | 104 | 84 | 1 + 19 — every one "twin database not ready": the M10 workstream's migration 0026 and schema check changed in the shared checkout during the run | `40-…attempt1-concurrent-m10-half-done.*` |
| `twin/tests/test_ingest_landslide.py`, second attempt | disposable PostgreSQL, synthetic run | 104 | 103 (the new regression test included) | 1 — the upgrade test's pin, `[25, 26] == [25]` (§10.4) | `41-twin-ingest-landslide.*` |
| `twin/tests/test_twin_api_landslide.py` | disposable PostgreSQL, synthetic run | 12 | 11 | 1 error in a fixture — migration 0026 edited between that test's migrate and ingest steps | `42-twin-api-landslide.*` |
| Real bundle of `m9l-411a…` ingested twice | disposable PostgreSQL, real bundle, synthetic geography | 1 | 1 | 0 | `45-real-bundle-rehearsal-disposable.*` |
| Validation gate through the command line: synthetic index and labels | synthetic fixtures | 6 cases | 6 as required | 0 | `50-validation-gate-synthetic.*`, `51-validation-status.json` |
| `landslideScreening.test.ts`, `layers.test.ts` (vitest) | mocked frontend | 21 | 21 | 0 | `60-frontend-landslide-vitest.*` |

A failure caused by another workstream's unfinished change is reported as it happened; it is not counted as a pass.

#### 10.6.1 Re-run of the two disturbed tests

| Step | Evidence kind | Executed | Passed | Failed / error | Evidence |
|---|---|---|---|---|---|
| `test_ingest_landslide.py::test_upgrade_from_24_…` (re-pinned, §10.4) and `test_twin_api_landslide.py::test_products_carry_the_complete_contract_and_no_value_statistic_or_file`, with migration 0026 as it stood at 01:37 EAT | disposable PostgreSQL, synthetic run | 2 | 2 | 0 | `43-twin-landslide-rerun-of-two.*` (18 waits for the host-wide test lock) |

Taken together every one of the 104 ingestion tests and of the 12 API tests has passed once on 2026-12-15 —
**in two runs each, not in one uninterrupted run of the final tree**, while migration 0026 was still being changed.
The lead's sequential run of the full twin tier is the run that counts for the release.

### 10.7 The validation gate

Unchanged and re-tested (`50-validation-gate-synthetic.json`): `validation.APPROVED_PROTOCOLS` is empty, assigned
once and otherwise only read; `validation.py` reads no environment variable and the command line has no argument that
carries an approval. A synthetic fixture is always `NOT VERIFIED` / `software_test`, whatever protocol is named. An
`independent_real` comparison is **refused, with no number**, without the inventory record, without its licence and
authorisation, without the run bundle, or when a CRS is missing. `python3 -m landslide validation-status` for the
record: `NOT VERIFIED — DATA-BLOCKED`, AUC none, 0 approved protocols (`51-validation-status.json`).

One property to be known (not changed here; it is the design of §5): when every field of the inventory record is
filled in and the run bundle is given, the harness **computes and prints an AUC labelled EXPLORATORY**, with
acceptance `NOT VERIFIED`, although no protocol is approved. The `licence` and `authorisation` fields are text the
caller declares — the harness cannot check them against an Owner decision. The guarantee that no real-data AUC is
computed from unauthorised labels therefore rests today on there being no inventory on the host, and afterwards on
the procedure of §5.2 (step 1), not on the code. Whether an exploratory AUC may be computed at all before a protocol
is approved is an Owner decision (§10.9).

No AUC was computed on real data today or at any earlier time. The real index rasters were never opened by the
validation harness.

### 10.8 Status per requirement — M9 Core

| Requirement | Status | Evidence kind | Note |
|---|---|---|---|
| Processing (3 counties, 30 m, DSM-based factors and index, NoData, CRS) | **PASS** | real source data, read-only re-check; partial recomputation | not re-run; integrity, grid and bitwise window checks |
| Provenance (input checksums, manifest, bundle, lineage in the twin) | **PASS WITH LIMITATIONS** | real source data (files); disposable PostgreSQL (lineage) | files: pass. Lineage: one hashed input was dropped at ingestion — corrected today (§10.4), uncommitted. No lineage exists in the real database |
| Reproducibility | **PASS** | real source data: hash comparison of 3 stored reproductions; partial recomputation; synthetic software test | a full recomputation was not repeated today |
| Processing resource consumption | **PASS WITH LIMITATIONS** | recorded at run time (run log; `/usr/bin/time` of 2026-12-08) | time of the record run recorded; memory measured on three identical later runs, not on the record run; no budget is defined to judge it against |
| Registration / ingestion idempotency | disposable PostgreSQL: **PASS** · real twin database: **NOT RUN** | disposable PostgreSQL (synthetic run; real bundle with synthetic geography); real database read-only | the real database holds no landslide product, coverage record or generation, and no county geography |
| API | **PASS WITH LIMITATIONS** | disposable PostgreSQL, synthetic run | 12 of 12 tests passed, across two runs (§10.6, §10.6.1); not exercised against the real database (the API was not started) |
| Coverage (states, never a value; missing ≠ low) | **PASS** (software) · real database: state is "no record", **not** `processed_awaiting_qc` | disposable PostgreSQL; real database read-only | |
| Twin representation | **PASS WITH LIMITATIONS** | mocked frontend; code reading | status only, by design; limitations in §10.5; not viewed in a browser against the real services |
| Statistical validation (ROC AUC, 05 §6.7) | **BLOCKED** — NOT VERIFIED, DATA-BLOCKED | none exists | §10.9 |

Synthetic and mocked passes are software verification only. None of this is an accuracy claim, and none is Owner
acceptance of M9.

### 10.9 What is missing for validation — exactly

Nothing below exists on this host, in the catalogue as acquired, or as a recorded Owner decision:

1. **A named independent inventory** of observed landslides inside the M3 processing extents of Nakuru, Mombasa and /
   or Nairobi. DS-LS-004 (National Disaster Operations Centre / county disaster units) is `UNAVAILABLE` — no source,
   no contact and no agreement is recorded; DS-LS-002 (NASA GLC / COOLR) and DS-LS-001 (LHASA v2) are `NOT ACQUIRED`.
2. **Its licence or data-sharing agreement, and the Project Owner's authorisation** to use it. The licences of
   DS-LS-001 / DS-LS-002 are `NOT VERIFIED`; no authorisation is recorded for any of the three.
3. **Event dates** — per landslide, a date or date range.
4. **Geometry and CRS** — per landslide a point or, better, the source-area polygon, in a declared CRS.
5. **Mapping method and positional uncertainty** — field survey, image interpretation or report geocoding, with the
   uncertainty in metres (a geocoded report can be wrong by more than several 30 m cells).
6. **Completeness** — the area and the period that were actually surveyed, and what was not.
7. **Non-landslide sample areas** — defined from the surveyed area (minus mapped landslides plus a buffer), fixed
   before any score is computed; never "everywhere nothing was reported".
8. **Independent spatial and temporal hold-outs** — blocks, not single samples, with a buffer of at least half the
   330 m relief window; landslides after a cut-off date kept apart; independence from the run and from any fitting
   data (version 1.0.0 is fitted to nothing).
9. **An Owner-approved protocol** — metric, acceptance threshold (ROC AUC ≥ 0.75 of 05 §6.7 is a **provisional
   target, not evidence and not an approved threshold**), minimum numbers of landslide and non-landslide samples, the
   hold-out rule, and whether an exploratory AUC may be computed before approval (§10.7). None is registered.
10. Enough events for the uncertainty of an AUC to allow a decision.

Until then the products stay REGIONAL, PROVISIONAL AND UNVALIDATED, `processed_awaiting_qc` is the highest state a
registered product can have, and the twin has no path above it (twin schema 25, migration
`0025_m9_landslide_screening.sql`, `landslide_product` — all retained unchanged).

### 10.10 Open items for the Project Owner and the lead

1. **Registration of `m9l-411a…` in the real twin database** — not done. It needs the M3 geography ingested first and
   a decision to write to that database.
2. **The second run directory `m9l-942e…`** — keep, move out of the shared root, or remove: it carries the record's
   model id and version for a different method. Nothing was done to it.
3. **§10.4 is uncommitted** working-tree change (`twin/ingest_landslide.py`, `twin/tests/test_ingest_landslide.py`).
4. Items 1 – 5 of §9 are unchanged.

## 11. Reconciliation 2026-12-15 — current published commit `e2b7e038`

- **Date:** 2026-12-15 (afternoon, EAT) · **Kind:** engineering re-verification, read-only. The counties were **not**
  processed again; no M9 product was registered and no geography was created in any database; nothing was downloaded.
- **Current published commit:** `e2b7e038a0cc725afc9b583ec6e19679a10f7b8f` ("Advance M9, M10 and Commerce C9/C10
  implementation"). §10 was written on base `10b4fa9` plus then-uncommitted work; that work — including the lineage
  correction of §10.4 (`twin/ingest_landslide.py`, `twin/tests/test_ingest_landslide.py`) and
  `landslideScreening.test.ts` — is now **published in `e2b7e038`**, so §10.10 item 3 ("uncommitted") is superseded.
- Sections 1 – 10 are historical records and are left as written (apart from the marked correction of the stale
  "no standing database" sentence in §6). Where this section differs, this section is the current statement.
- **Engineering verification is not Owner acceptance.** Nothing here accepts M9 or takes an Owner decision.

Evidence directory: `~/.local/share/pe-evidence/2026-12-15-m9-m10/m9-landslide/`. Files `10-` … `70-` are the
**historical** evidence of the morning (base `10b4fa9`); files prefixed **`r2-`** are this afternoon's.

### 11.1 Re-verified today (exact) versus carried from history

| Item | Re-verified today on `e2b7e038` | Result | Evidence (`r2-…`) |
|---|---|---|---|
| Run bundle located | yes | `~/.local/share/pe-m9-landslide/runs/m9l-411a46d3a3c5f7207fac` (39 files, 601 MB) | `r2-20-…`, `r2-21-…` |
| Project verify (`landslide.pipeline.verify`) | yes — the same read-only script as `20-verify-run-readonly.py`, byte-identical copy | ok; **36 / 36** manifest files re-hashed; manifest and bundle self-hashes ok; bundle agrees with manifest; 0 contract findings; 0 files outside the manifest | `r2-20-verify-run-readonly.{py,json,meta,time}` (exit 0, 47 s, 602 MB peak) |
| Identity hashes | yes | manifest SHA-256 `4ba649015d1231802c76089f072735cf18433bd540ae413bc4e6df68c36b0f61`; bundle SHA-256 (declared, re-computed) `4ee130e8cf7b1a8921b059abd80ed58912a5888d8855b2345ac050c5b92fa5e9`; bundle file SHA-256 `33ce3e88c6dbc8bed0a9f4d4992194e1d3d7aa5db56926eed7fc4cffb6dfe9c7` | `r2-20-…json` |
| Complete run directory | yes — every one of the 39 files streamed through SHA-256 | 36 manifest files identical; 3 files not in the manifest by design (`landslide-manifest.json`, `landslide-bundle.json`, `run-log.json`); tree digest `05c2cedd4be044bbe079e2d65e61d1201f596328fd51e8f0ed46aac6f6d60921` (SHA-256 over sorted `sha256  path` lines) | `r2-21-verify-supplement-readonly.{py,json,meta,time}` (exit 0) |
| Product files | yes | **15 / 15** COGs hash-identical to the bundle's product records | `r2-21-…` |
| Declared inputs | yes — re-hashed on disk | **9 / 9** identical; M3 derived manifest still `24df20dc…`; bundle inputs = manifest inputs | `r2-20-…` |
| Run id | yes — recomputed from manifest and from working-tree parameters | `m9l-411a46d3a3c5f7207fac` both ways | `r2-20-…` |
| Counties and per-county runs | yes — lineage plan derived offline from the bundle with the rule of `twin/ingest_landslide.ingest` (no database) | **3 / 3** counties: Nakuru `KE-31`, Mombasa `KE-28`, Nairobi `KE-30`; one processing run per county, 5 products each; each county run's lineage = 4 product inputs + 1 run-level input = 5; all 9 inputs covered; the county-boundary archive `m3-inputs:boundaries/geoboundaries/geoBoundaries-KEN-ADM1-all.zip` (role `run_level:county_boundary_for_cell_counts_only`) is in the lineage of **every** county run | `r2-21-…` (`H_*`) |
| Twin ingestion contract | yes — `twin/ingest_landslide.check_bundle(doc, run_dir)`, no database | ACCEPTED | `r2-21-…` (`G_*`) |
| COG properties | yes, each file opened | **15 / 15**: EPSG:32737, grid equal to the county's M3 surface model, 30 m north-up, Float32, NoData −9999, no non-finite cell, COG layout, valid cells / min / max equal to the manifest; index in [0, 1], aspect in [0, 360) | `r2-20-…` (`D_*`) |
| Labelling | yes | **15 / 15** products and the bundle labelled `REGIONAL, PROVISIONAL, UNVALIDATED` (file tags and bundle records); product class `regional_screening`; resolution label `regional` | `r2-20-…`, `r2-21-…` |
| No probability / class / threshold / validation claim | yes — scan of 23 JSON files (bundle, manifest, 21 STAC) for `probability`, `classes`, `class_breaks`, `thresholds`, `risk_class`, `hazard_class(es)`, `susceptibility_class(es)`, `auc_threshold` | **0** hits; **0** non-null AUC; 15 / 15 products validation `NOT VERIFIED`, evidence class `none`; all 9 statement flags false on 15 / 15 (incl. `probability_of_occurrence`, `hazard_classification`, `risk_classes`, `validated`); training and calibration `performed: false` | `r2-21-…` (`I_*`) |
| DSM versus bare earth | yes | 15 / 15: "Digital SURFACE Model (Copernicus DEM GLO-30) — not bare earth", `bare_earth_terrain: false`, file tag names the surface model | `r2-20-…`, `r2-21-…` |
| Stored reproductions | yes | 38 / 38 files identical in each of the 3 reproduction directories | `r2-20-…` (`E_*`) |
| Comparison with the morning | yes | `r2-20-…json` equals `20-verify-run-readonly.json` in every key except `C_software_today` (environment report) | — |
| Partial bitwise recomputation (`21-window-recompute`) | **no — carried from history** | 45 / 45 identical (morning) | `21-window-recompute.*` |
| Real bundle ingested into disposable PostgreSQL | **no — carried from history** (not repeated: this task registers nothing in any database) | 15 products, 30 `processing_input`, 90 coverage records, idempotent (morning) | `45-real-bundle-rehearsal-disposable.*` |
| Validation gate CLI | **no — carried from history** | `50-…`, `51-…` | — |
| Full recomputation of the three counties | **not run** (not required; host shared) | last full reproductions 2026-12-07 / 08 | — |

### 11.2 Tests run today

One process at a time under the host-wide test lock; the CI no-skip guard (`pytest_pe_guard`) on the twin suites.
Disposable PostgreSQL = throwaway clusters of `twin/tests/conftest.py`, PostgreSQL 14.24 (Ubuntu) + PostGIS 3.2,
`TWIN_REQUIRE_PG_TESTS=1` (a missing server fails instead of skipping).

| Suite | Tree tested | Executed | Passed | Failed | Errors | Skipped | Exit | Duration | Evidence |
|---|---|---|---|---|---|---|---|---|---|
| `dev/landslide/tests` (`unittest discover`, system Python 3.10 + GDAL, synthetic fixtures) | shared checkout; `dev/landslide` identical to `e2b7e038` | 62 | 62 | 0 | 0 | 0 | 0 | 4.8 s | `r2-30-dev-landslide-unittest.*` |
| `twin/tests/test_ingest_landslide.py` | shared checkout while another workstream added uncommitted migration `0027_m10_infrastructure_reconciliation.sql` (15:02) | 104 | 71 | 0 | 33 | 0 | 1 | 1,212 s | `r2-43-…`, `r2-45-clean-tree.NOTE.txt` |
| `twin/tests/test_twin_api_landslide.py` | same | 12 | 0 | 0 | 12 | 0 | 1 | 66 s | `r2-44-…` |
| `twin/tests/test_ingest_landslide.py` | **published `e2b7e038`**, exported with `git archive` | **104** | **104** | 0 | 0 | 0 | 0 | 277.6 s | `r2-46-twin-ingest-landslide-published-tree.*` |
| `twin/tests/test_twin_api_landslide.py` | **published `e2b7e038`**, exported | **12** | **12** | 0 | 0 | 0 | 0 | 126.1 s | `r2-47-twin-api-landslide-published-tree.*` |
| `landslideScreening.test.ts` + `layers.test.ts` (vitest, mocked frontend) | shared checkout (others' uncommitted `layers.ts`) | 21 | 21 | 0 | 0 | 0 | 0 | 4.3 s | `r2-60-frontend-landslide-vitest.*` |
| same | **published `e2b7e038`**, exported | **21** (6 landslide + 15 layers) | **21** | 0 | 0 | 0 | 0 | 2.9 s | `r2-61-frontend-landslide-vitest-published-tree.*` |

Every one of the 45 errors of `r2-43` / `r2-44` is in fixture set-up, in `db.migrate()` applying the uncommitted
`0027` (`operator does not exist: text = text[]` in `CREATE POLICY infrastructure_public_generalised_public`); no
landslide assertion failed. They are reported as they happened and are **not** counted as passes. `r2-41` / `r2-42`
are an invocation error of the test wrapper (exit 127, pytest never started; NOTE files). Note also that in the shared
checkout `twin/tests/test_ingest_landslide.py` has been edited by the M10 workstream (uncommitted) to pin
`0027`; the published file pins `0026` only.

The evidence directory also holds `r2-` files written by a **parallel verification session** of the same afternoon
(`r2-10-standing-twin-db-readonly.log`, `r2-25-…`, `r2-26-…`, `r2-35b-…`, `r2-45b-…`, `r2-46b-…`, `r2-65b-…`). They are
not part of the table above; their recorded outcomes are consistent with it (standing cluster not running; verify
exit 0; 62 / 62; 104 / 104 and 12 / 12 on the shared checkout; vitest exit 0).

### 11.3 Standing Twin database — boundary

A standing development twin database **exists** (PostgreSQL 14, `127.0.0.1:5433`, database `twin`, since
2026-12-12). As last read-only observed (`10-real-twin-db-readonly.log`, `11-real-twin-db-population-readonly.log`,
2026-12-15 00:57 EAT, role `twin_api`, `read_only = on`):

| Fact | Value |
|---|---|
| Schema version | **25** (versions 0 – 25); `0025_m9_landslide_screening` applied 2026-12-12 |
| Registered M9 `landslide_product` records | **0** |
| Landslide coverage records | **0** |
| Landslide dataset generations | **0** (and 0 processing runs, provenance rows, publication events) |
| Required county geography (`admin_unit`, `admin_boundary_version`) | **absent** (0 / 0) |

Not re-read this afternoon: the cluster was down after a host restart and was deliberately not started
(`r2-10-standing-db-readonly-attempt.log`). Registration of `m9l-411a…` there requires the M3 county geography first
(a landslide bundle never creates geography) and **explicit Project Owner authorisation**; neither exists, and
nothing was written.

Validation stays **NOT VERIFIED — DATA-BLOCKED**: no independent, licensed and authorised landslide inventory is
available (§10.9). ROC AUC ≥ 0.75 (05 §6.7) is a **provisional target, not an approved acceptance criterion**.

### 11.4 Outstanding Owner decisions

1. **M9 registration** — whether and when `m9l-411a…` is registered in the standing twin database (after the M3
   geography is ingested).
2. **Independent validation protocol** — the inventory source and its licence / authorisation (DS-LS-004, or
   DS-LS-001 / DS-LS-002), the metric and acceptance threshold, sampling and hold-out rules, and whether an
   exploratory AUC may be computed before approval (§10.7, §10.9).
3. **Geography** — authorisation to ingest the M3 county boundaries (Nakuru, Mombasa, Nairobi) into the standing
   twin database, the prerequisite of registration and of `/v1/landslide/at`.
4. Unchanged from §9 / §10.10: index weights, the second run directory `m9l-942e…`, authorisation of the derived
   products (data source `m9.landslide_terrain_screening`: licence not verified, internal use not authorised).
