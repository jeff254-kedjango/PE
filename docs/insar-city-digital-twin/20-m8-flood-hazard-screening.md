# 20 — M8 implementation record: flood and water-related hazard intelligence (CORE)

- **Date:** 2026-12-06 · **Base:** `7b1ace5` + uncommitted M8 work
- **Scope of this record:** the CORE part of milestone 8 ([07](07-milestone-dependencies-and-risk-register.md), M8 row;
  risk R-02). The Commerce work package WP-C8 is recorded elsewhere.
- **Status in one line:** a first flood-hazard **regional screening** capability is implemented and one real regional
  run exists for Nairobi, Mombasa and Nakuru. It is **not validated**: flood-extent skill (CSI, [05 §6.7](05-performance-and-quality-specification.md))
  is **NOT VERIFIED — DATA-BLOCKED** because no independently mapped event extent is acquired. Coastal inundation, scenario hazard with
  return periods, IMERG-forced products and drainage networks are **not produced**; each has an explicit coverage state.

Nothing in this record is an Owner decision. Nothing was downloaded or acquired for it.

> **Documentation note, 2026-12-07 (M8 follow-up hardening; no result was added or changed).** The M8 work described
> here as "uncommitted" was committed as `6934d44`; the evidence cited below is that of 2026-12-06 and was not re-run
> for this note. One wording is now used wherever this project states the real-world validation of the flood
> products: **NOT VERIFIED — DATA-BLOCKED**. The acceptance summary is three separate lines
> ([§1.11](#111-acceptance-summary--three-separate-lines)); what an observation must bring before the third line can
> move is listed in [§1.7.1](#171-what-is-required-to-move-real-world-validation-forward). CSI ≥ 0.5 stays a
> **provisional** target (05 §6.7; Project Owner's assignment of 2026-12-06, §4.5) and was not changed.

## 1. Flood section

### 1.1 What the local data supports

Inspected on the build host on 2026-12-06 (`~/.local/share/`; manifests and checksums read, files re-hashed by the run):

| Input | Source id (twin) · catalogue | What is on disk | Grid / extent | Licence state |
|---|---|---|---|---|
| Surface model | `m3.copernicus_dem_glo30` · DS-ENV-001 | accepted M3 derivative `m3_dem_glo30_dsm_epsg32737_30m`: one COG per county | EPSG:32737, 30 m, Float32, NoData −9999, heights EGM2008 (m); covers each county's processing extent | Copernicus WorldDEM-30 licence (custom ESA); internal engineering use authorised; distribution pending legal review |
| Slope | `m3.slope_dsm_glo30` · DS-ENV-001 | accepted M3 derivative `m3_slope_dsm_glo30_epsg32737_30m` (Horn 1981) | same grid | inherits the DEM licence |
| Processing extents | `m3.processing_extents` · DS-ADM-001/002, DS-ENV-005 | `m3_processing_extents_level12_geodesic2km_v2`: county ∪ Level-12 **upstream catchment closure** + 2 km (Nairobi 33, Mombasa 42, Nakuru 108 basins) | EPSG:4326 polygons | derived; HydroSHEDS licence (no stand-alone redistribution) |
| Catchments | `m3.hydrobasins_v1c` · DS-ENV-005 | `m3_selected_catchments_level12_repaired` | EPSG:4326 | HydroSHEDS licence |
| Rainfall — TAMSAT 3.1 | `rain.tamsat_v3_1` · DS-FLD-015 | **2020 only**: 12 monthly crops, validation PASS, bundle `rainfall-bundle-7158ebc37352.json` (`pe-rainfall-continuation-92c4be6`, tool `dev/rainfall 1.2.0`) | EPSG:4326, 0.0375° (≈ 4 km), monthly total in mm | CC BY 4.0 (verified, stored); internal use; distribution pending legal review |
| Rainfall — IMERG V07B | `rain.gpm_imerg_v07b` · DS-FLD-010 | **no granule** (only the CMR metadata record of 2020-01) | — | NASA guidance, licence text NOT VERIFIED |
| CHIRPS | `m3.chirps_v3_mirror` · DS-FLD-009 | the M3 crops (historical record) | — | **not used** (ADR-0013) |
| County boundaries | `m3.geoboundaries_ken_adm1` · DS-ADM-001 | geoBoundaries ADM1 archive | EPSG:4326 | used ONLY to measure upstream context, never to clip |

Not on disk (see [03 §E.1](03-data-source-catalogue.md)): any flood hazard map (DS-FLD-001 … 008), any coastal
inundation layer (DS-FLD-013), any drainage network (DS-FLD-014), any dam register, and **any independently mapped flood
event extent**.

What this supports, honestly: indices of **where the terrain collects and concentrates water**, on a 30 m surface model,
with the full upstream catchments; and, per rainfall provider, **how much rain fell upstream** in one acquired month.
It does not support a water depth, a flood extent for an event, a return period, or anything coastal.

### 1.2 Method

Module `dev/flood` (system Python 3.10 + GDAL 3.4.1 + numpy 1.21.5, as `dev/m3qa` and `dev/rainfall`; no new
dependency). Model `pe-flood-terrain-screening` **1.0.0**. Command: `cd dev && /usr/bin/python3 -m flood run …`.

Per county:

1. **Domain.** Cells of the accepted 30 m surface model whose centre lies in the M3 processing extent and that have a
   height. The extent contains the county's Level-12 upstream catchment closure, so the computation sees the whole
   catchment of every county cell that HydroBASINS attributes to it. **The county boundary never clips the
   computation.** Everything outside the domain is "outside": water leaves there.
2. **Depression filling.** Priority-Flood (Barnes, Lehman & Mulla 2014), seeded from every domain cell that touches the
   outside. The filled surface is never lower than the surface.
3. **Flow direction.** D8 steepest descent on the filled surface (O'Callaghan & Mark 1984; drop ÷ distance, diagonals at
   √2; fixed neighbour order E, SE, S, SW, W, NW, N, NE; the first neighbour wins a tie). On flats and in filled
   depressions a cell drains to the neighbour the flood reached it from, which always leads out.
4. **Products** (all Float32 COG, EPSG:32737, the surface model's own grid, NoData −9999, unit in the band):

| Layer | Unit | Definition |
|---|---|---|
| `flood_terrain_sink_depth` | m | filled surface − surface: depth below the spill level of the enclosing depression. A geometric property — **not a water depth** |
| `flood_terrain_upstream_area` | km² | D8 contributing area, the cell included (cells × 900 m²) |
| `flood_terrain_hand` | m | Height Above the Nearest Drainage (Rennó et al. 2008): filled height − filled height of the first **modelled** drainage cell on the flow path. Drainage = contributing area ≥ 1 km² (a parameter). A cell whose path leaves the domain without meeting one has **NoData** |
| `flood_terrain_twi` | ln(m) | ln(a / tan β) (Beven & Kirkby 1979): a = contributing area per unit contour width, β = the accepted M3 slope; tan β floored at 0.001 |
| `flood_rainfall_upstream_volume_tamsat_v3_1` | m³ | Σ (monthly rainfall total × cell area) over the cell and everything upstream — rainfall **input**, not runoff or discharge. Rainfall value of a 30 m cell = the TAMSAT cell containing its centre (no interpolation). A cell with any upstream cell lacking a rainfall value is **NoData** |
| `flood_rainfall_upstream_volume_imerg_v07b` | m³ | the same from IMERG (mean rate × hours of the month). **Implemented and tested on synthetic crops; not produced** — no granule is acquired |

5. **Scenario month.** Per provider and county: the acquired month with the highest mean over the provider cells in the
   processing extent (or `--rain-month`). With the data on disk that is one of the 12 months of 2020.
6. **Rainfall providers are separate.** A provider's layer accepts only that provider's source id and unit from a bundle
   whose validation gate is PASS; a crop of another source under that layer refuses the run. Nothing is blended,
   averaged or substituted; CHIRPS is not a provider of this module.

**Determinism.** One thread, fixed tie-breaking, no wall-clock value in any product, manifest or bundle. The run id is
the SHA-256 of the model version, the parameters and the checksum of every input (`m8f-…`). The same inputs give
byte-identical COGs, STAC files, manifest and bundle; an existing run directory is verified against a new result and
never replaced by something else. Only `run-log.json` (times) differs between two runs.

**Inputs are verified before use.** Every M3 file must equal its SHA-256 in `derived-manifest.json`; the rainfall
bundle must match its own declared hash and every crop its recorded hash. The grids must be EPSG:32737, square, with
a declared NoData value, and the slope must be on the surface model's grid. Otherwise the run stops and publishes
nothing. The output root may not lie inside the M3 derived area or the rainfall root.

### 1.3 Assumptions and limitations (recorded in every product)

- **Regional screening on a 30 m grid** — [05 §6.7](05-performance-and-quality-specification.md) labels ≥ 30 m "regional"; ≤ 10 m is preferred for urban pluvial work and is not available.
- **Not a hydraulic model.** No routing in time, no hydraulics, no infiltration, no losses, no drainage network, no structures. No product is a water depth or an event extent.
- **Return period: not established.** No frequency analysis and no design storm exist. The TAMSAT month is a historical month, not a climatology.
- **Digital SURFACE model.** Buildings, canopy, bridges and embankments are in the surface; culverts, drains and channels narrower than a cell are not. False depressions upstream of embankments and false barriers in dense building fabric are expected. Vertical accuracy is unverified here.
- **Open water is not masked.** Values on the sea (Mombasa) and on lakes (Nakuru, Naivasha, Elementaita) have no meaning. Flow paths across flat water are arbitrary, so contributing area there is too.
- **Closed (endorheic) basins.** Filling assumes every depression spills. The Rift Valley lake basins do not: their depth below the modelled spill level is large by construction (Nakuru county: see the results).
- **Modelled drainage is not a mapped watercourse.** HAND NoData means "no modelled drainage on the path inside the extent" — not "no watercourse", and not "no hazard".
- **Edges.** Every cell on the domain edge is an outlet. Divides that differ between the DEM and HydroBASINS, and flow across the extent edge, are not represented.
- **D8** sends all flow to one neighbour: no dispersion, no split flow.
- **Planar grid.** EPSG:32737 cell areas differ from ground areas by the UTM scale factor (within about 0.2 %).
- **Rainfall.** A satellite estimate at ≈ 4 km, sampled without interpolation; a monthly total says nothing about storm intensity. TAMSAT is acquired for 2020 only.
- **Internal engineering use only.** Distribution of products derived from the Copernicus DEM and HydroSHEDS is not cleared.

### 1.4 Outputs of the real run

Run `m8f-7043d89926e0bfe32f07` — `~/.local/share/pe-m8-flood/runs/m8f-7043d89926e0bfe32f07/` (a new directory; the M3 and rainfall areas were only read).

- Manifest SHA-256 `505fe90cdf6eae6abcac6065fd65d1bd12141d5b66be55960dd81ad50efae203` · bundle SHA-256 `69c6c517723a26a01c3624c4361c39f36e6f4d60f259b61a6128aadffa4a73be` · 36 files (15 COGs, 21 STAC documents), 424 MB.
- Inputs: 22 files recorded with SHA-256 (M3 derived manifest SHA-256 `24df20dc674cfa7e17f7ff10751501fe2ff472809f28cb0330d75f0f7d6d5dab`; rainfall bundle SHA-256 `7158ebc3735230dc2515e8dfdff4f0ea0872c65a624573a47638548c5b898fb6`).
- Software: Python 3.10.12, GDAL 3.4.1, numpy 1.21.5, PROJ 8.2.1.
- Every product: EPSG:32737, 30 m, **regional**, Float32, NoData −9999, return period **not established**, validation **NOT VERIFIED**, coverage state `processed_awaiting_qc`.

| County | Grid (cols × rows) | Domain cells (≈ km²) | Cells in county | Domain cells outside the county (upstream context) | County cells receiving flow from outside the county | Largest upstream area from outside the county (km²) | TAMSAT scenario month |
|---|---|---|---|---|---|---|---|
| Mombasa (KE-28) | 4335 × 2767 | 6,708,026 (6,037) | 251,488 | 6,456,538 | 10,520 | 4,070.0 | 2020-04 |
| Nairobi (KE-30) | 2662 × 3044 | 5,250,007 (4,725) | 783,638 | 4,466,369 | 20,492 | 2,774.9 | 2020-04 |
| Nakuru (KE-31) | 5542 × 6241 | 17,670,111 (15,903) | 8,288,067 | 9,382,044 | 115,505 | 2,303.0 | 2020-04 |

| County | Layer | Scenario · date | Valid cells (share of domain) | min | mean | max | Bytes | SHA-256 |
|---|---|---|---|---|---|---|---|---|
| Mombasa | `flood_rainfall_upstream_volume_tamsat_v3_1` (m3) | `tamsat_v3_1-monthly-2020-04` · 2020-04-01 … 2020-05-01 | 6,668,854 (99.42 %) | 148.6 | 7.48e+05 | 1.719e+09 | 22,110,428 | `32547dcc7ba6fc6bd3d76d8cdc87d81dab1938ed10d2b05f6ed415315eb2839f` |
| Mombasa | `flood_terrain_hand` (m) | `static-terrain-no-rainfall` · 2011-01-01 … 2016-01-01 | 6,547,490 (97.61 %) | 0 | 16.9 | 780.5 | 24,839,960 | `ac502b1613088ac52ddb980f203fa40b4353dfbf40b79d4800207d52c7c91edb` |
| Mombasa | `flood_terrain_sink_depth` (m) | `static-terrain-no-rainfall` · 2011-01-01 … 2016-01-01 | 6,708,026 (100.00 %) | 0 | 0.01848 | 15.14 | 2,312,940 | `25b330c5f7e61a5f5e48a40e1109d183df157255240e12725e57880ff5cf9de6` |
| Mombasa | `flood_terrain_twi` (ln(m)) | `static-terrain-no-rainfall` · 2011-01-01 … 2016-01-01 | 6,708,026 (100.00 %) | 2.663 | 8.609 | 25.9 | 29,128,366 | `83f844c7ff4f0979a45ec597fa308cefde2b746893080ca8e813eda9a7b1bebc` |
| Mombasa | `flood_terrain_upstream_area` (km2) | `static-terrain-no-rainfall` · 2011-01-01 … 2016-01-01 | 6,708,026 (100.00 %) | 0.0009 | 2.625 | 5,292 | 20,566,936 | `37bd520f80e68d1d41a81dac724dac85c6b4224c8bc3eb2f09aa0be59bb16318` |
| Nairobi | `flood_rainfall_upstream_volume_tamsat_v3_1` (m3) | `tamsat_v3_1-monthly-2020-04` · 2020-04-01 … 2020-05-01 | 5,250,007 (100.00 %) | 328.8 | 6.656e+05 | 1.348e+09 | 17,664,121 | `3df41ce4749a2419b565cac577e21444d7628675585887227f44f91fc963f99f` |
| Nairobi | `flood_terrain_hand` (m) | `static-terrain-no-rainfall` · 2011-01-01 … 2016-01-01 | 5,130,883 (97.73 %) | 0 | 22.3 | 564.5 | 16,998,689 | `b075169cad38c5e09e26fe893c603a0218688e44159bb78c41b20a06451d9870` |
| Nairobi | `flood_terrain_sink_depth` (m) | `static-terrain-no-rainfall` · 2011-01-01 … 2016-01-01 | 5,250,007 (100.00 %) | 0 | 0.03621 | 30.27 | 1,685,154 | `cb0682033c92263895ca18e42873774fc0a8561906327927b9f785e978ea8b36` |
| Nairobi | `flood_terrain_twi` (ln(m)) | `static-terrain-no-rainfall` · 2011-01-01 … 2016-01-01 | 5,250,007 (100.00 %) | 3.255 | 8.531 | 25.29 | 22,679,123 | `b3d64af7211ff75518e2bef25030bd9789b92e2f5e98e015ce0224b72e0f79d4` |
| Nairobi | `flood_terrain_upstream_area` (km2) | `static-terrain-no-rainfall` · 2011-01-01 … 2016-01-01 | 5,250,007 (100.00 %) | 0.0009 | 1.485 | 3,074 | 16,376,164 | `008274955fd207d9d533eb27f70cb1b2a02a2050c90c14bf02c43c716e531525` |
| Nakuru | `flood_rainfall_upstream_volume_tamsat_v3_1` (m3) | `tamsat_v3_1-monthly-2020-04` · 2020-04-01 … 2020-05-01 | 17,670,111 (100.00 %) | 121.6 | 6.213e+05 | 2.201e+09 | 56,511,480 | `4a65b4c66e665fb4e86aa7e5870f395aaa04b5f0ad04012a745ec7f607746d14` |
| Nakuru | `flood_terrain_hand` (m) | `static-terrain-no-rainfall` · 2011-01-01 … 2016-01-01 | 17,367,915 (98.29 %) | 0 | 51.01 | 1,011 | 56,487,782 | `ad05dbf4507062d75ca4ab0faba3495c27ddbf31366af4941ac0dc435fab5426` |
| Nakuru | `flood_terrain_sink_depth` (m) | `static-terrain-no-rainfall` · 2011-01-01 … 2016-01-01 | 17,670,111 (100.00 %) | 0 | 6.226 | 189.4 | 8,146,110 | `608eb2ea0ae2ad34ec0fc8d2012ecf2481c17e71d73fb269d2aa43c6fe8f39cd` |
| Nakuru | `flood_terrain_twi` (ln(m)) | `static-terrain-no-rainfall` · 2011-01-01 … 2016-01-01 | 17,670,111 (100.00 %) | 2.599 | 7.952 | 25.78 | 75,576,017 | `6c8fa5750fb9add3d42aec65e6f121e3a53316a3aa5ca523819ef5b4d8048916` |
| Nakuru | `flood_terrain_upstream_area` (km2) | `static-terrain-no-rainfall` · 2011-01-01 … 2016-01-01 | 17,670,111 (100.00 %) | 0.0009 | 1.643 | 4,733 | 52,615,250 | `2db12f36881616c8cf9997012ca84f947ddf289a421b85c604b8527337a30eb1` |

Not produced: `flood_rainfall_upstream_volume_imerg_v07b` (Mombasa); `flood_rainfall_upstream_volume_imerg_v07b` (Nairobi); `flood_rainfall_upstream_volume_imerg_v07b` (Nakuru) — no validated IMERG crop exists.

Reading the numbers:

- **Upstream context is real, not nominal.** In every county most of the processed domain lies outside the county
  boundary, and thousands of county cells receive flow that originates outside it. A computation clipped at the county
  boundary would have lost up to the upstream areas in the table.
- **Nakuru sink depth** (mean 6.2 m, maximum 189 m) is the closed-basin limitation of §1.3, not a flood depth: the
  deepest cell is in the Lake Nakuru basin (≈ 36.07°E, 0.35°S, surface 1,761 m), and the 7.9 % of domain cells deeper
  than 10 m carry 99 % of the summed depth (measured on the product). The median depth is 0.
- **The largest contributing area in the Mombasa domain** (5,292 km²) is on a sea cell (surface 0.0 m): open water is
  not masked and flow paths across it are arbitrary. On cells above 2 m the largest is 3,784 km².
- **HAND has no value** on 1.7–2.4 % of the domain (flow paths that leave the extent before reaching modelled
  drainage) and the **TAMSAT product** on 0.58 % of the Mombasa domain (cells downstream of ocean cells where TAMSAT
  has no value). These are NoData, not zero.
- The scenario month is **2020-04** in all three counties (the wettest of the 12 acquired months by extent mean).

Reproduction: the same command into a second, empty output root — see §1.10 for the result.

The output root `~/.local/share/pe-m8-flood/` also holds directories named `m8flood-…` that were written by another
process during the same hours. They are not outputs of this module and were neither read nor changed.

Storage follows ADR-0001 / ADR-0005: rasters are COG files in their own area (`PE_M8_FLOOD_ROOT`), indexed by a static
STAC 1.0 catalogue with relative hrefs (no object-storage provider is approved — Q-02 open — so the files are local, as
for M3). Each run directory holds `flood-manifest.json` (every file with size and SHA-256, inputs, parameters,
software), `flood-bundle.json` (`pe-flood-bundle/1`) and `run-log.json`.

### 1.5 Scenario contract

Every product records, in the bundle, the STAC item, the COG tags and — once ingested — the database:

| Field | Value in this run |
|---|---|
| Source ids, versions, checksums | every input with path, SHA-256, size, role, M3 product id, twin source id and catalogue reference |
| Run id · model | `m8f-…` (bound to inputs and parameters) · `pe-flood-terrain-screening 1.0.0` |
| County · catchments · processing extent | county and ISO code; the extent product, its basin count, `clipped_at_county_boundary: false` |
| CRS · resolution · units · NoData | EPSG:32737 · 30 m · per layer · −9999 |
| Product class · resolution label | `regional_screening` · `regional` |
| Scenario · scenario date | terrain: `static-terrain-no-rainfall`, 2011-01-01 … 2016-01-01 (the epoch of the surface model); rainfall: `tamsat_v3_1-monthly-YYYY-MM` and that month |
| Return period | `not established` (a number of years is accepted only with the basis that establishes it) |
| Validation | method: CSI against independently mapped event extents; status **NOT VERIFIED**; no score |
| Statements | not a validated hydraulic model · not a site-level depth · not an authoritative warning |
| Limitations | §1.3, plus the layer's own |
| Coverage state | `processed_awaiting_qc` |

The contract is enforced three times: by `dev/flood` when it writes a product, by `twin/flood_contract.py` when a bundle
is ingested (one product that breaks it refuses the whole bundle), and by the **database** (`flood_product`,
migration 0023): no other product class can be stored; a grid of 30 m or coarser must be labelled `regional`; scenario
and date are mandatory; a return period needs its basis; validation is `NOT VERIFIED` unless a CSI is `MEASURED` with
evidence class `independent_real` and its record — a synthetic fixture cannot be stored as validation; at least one
limitation is required; rows are append-only.

### 1.6 Coverage states (ADR-0009)

Recorded per layer × county × dimension (`geographic`, `analytical`, `quality`) in `coverage_record` when a bundle is
ingested, or by `python -m PE.twin.ingest_flood --coverage-only`. A layer × county that has no record is answered from
the contract with the same state. **No state below is a statement of low or no hazard.**

| Layer | Nairobi (KE-30) | Mombasa (KE-28) | Nakuru (KE-31) | Why · external dependency |
|---|---|---|---|---|
| `flood_terrain_sink_depth`, `_hand`, `_upstream_area`, `_twi` | `processed_awaiting_qc` | `processed_awaiting_qc` | `processed_awaiting_qc` | produced; unvalidated. (`acquired` while no run is registered in a database) |
| `flood_rainfall_upstream_volume_tamsat_v3_1` | `processed_awaiting_qc` | `processed_awaiting_qc` | `processed_awaiting_qc` | produced for one month of 2020; TAMSAT acquired for 2020 only |
| `flood_rainfall_upstream_volume_imerg_v07b` | `not_acquired` | `not_acquired` | `not_acquired` | DS-FLD-010: NASA Earthdata Login credentials. Never substituted by TAMSAT or CHIRPS |
| `flood_coastal_inundation` | `unavailable` (inland: does not apply) | `not_acquired` | `unavailable` (inland: does not apply) | DS-FLD-001 / DS-FLD-013 not acquired, licence NOT VERIFIED; no coastal model in-house; none derived |
| `flood_hazard_scenario_depth` | `unavailable` | `not_acquired` | `unavailable` | R-02: no county flood GIS for Nairobi (DS-FLD-005 unknown, DS-FLD-004 report) or Nakuru (DS-FLD-003 report); Mombasa SFRA not acquired. Needs county GIS or a calibrated hydraulic model with drainage data |
| `flood_fluvial_global_jrc` | `not_acquired` | `not_acquired` | `not_acquired` | DS-FLD-006; licence NOT VERIFIED; ≈ 90 m fluvial only — not an urban pluvial substitute |
| `flood_river_discharge_glofas` | `not_acquired` | `not_acquired` | `not_acquired` | DS-FLD-007: EWDS account, terms NOT VERIFIED |
| `flood_urban_drainage_network` | `unavailable` | `unavailable` | `unavailable` | DS-FLD-014: no source known; partner-dependent. Absence of data is not absence of drains or watercourses |
| `flood_event_observed_extent` | `not_acquired` | `not_acquired` | `not_acquired` | no independently mapped, authorised event extent — blocks CSI validation |

Transitions. Records are append-only; the newest evaluation is current (`v_coverage_current`). `acquired` →
`processed_awaiting_qc` when a run is registered. → `validated_with_limitations` only for a product with a CSI
**measured** against independent real evidence at or above 0.5; never plain `validated` (it stays a regional screening
product). A recorded default never replaces an existing record.

### 1.7 Validation

- **Implemented:** `dev/flood/validation.py` — contingency counts and CSI = hits / (hits + misses + false alarms);
  cells without a value in either raster are excluded and counted; no event cell at all gives **UNDEFINED**, never 1 or
  0. Two rasters must be on the same grid (CRS, geotransform, size) or the score is **refused**; `to_grid` aligns an
  observed extent explicitly (nearest neighbour) and records it. A validation record states its evidence class.
- **Evidence classes:** `synthetic_fixture` — tests the software; acceptance is always NOT VERIFIED. `independent_real`
  — needs source id, event, date, mapping method, licence and authorisation, and the bundle of the scored run; it is
  refused when the observation is an input or a product of that run (a model is not scored against itself or its own
  construction data).
- **Real-world result:** **NOT VERIFIED — DATA-BLOCKED.** No independently mapped, authorised flood event extent is
  on disk. No CSI was computed against any real observation. The threshold of 0.5 is provisional (05 §6.7).
- **Synthetic result:** the harness is exercised on synthetic rasters only (§1.10). That is **synthetic engineering
  verification** of the software — arithmetic, NoData handling, grid refusal, evidence-class rules. No synthetic score
  is a measure of the skill of any flood product, and none is reported as one.

#### 1.7.1 What is required to move real-world validation forward

This is an **Owner / external-data dependency**. Engineering cannot satisfy it from the data on disk, and nothing
below is claimed to exist or to be available. An observation that could support a CSI needs **all** of:

1. **An independently mapped flood-event extent for a documented event inside the processed counties** (Nairobi,
   Mombasa or Nakuru processing extents) — independent of this model's inputs, of its outputs and of any data used
   to calibrate or tune it.
2. **Source and mapping method** — e.g. a satellite-derived flood map or a surveyed extent — with who produced it.
3. **The event's date / time window**, and the acquisition time of the observation within it.
4. **Geometry in a stated CRS**, with its spatial resolution or minimum mapping unit.
5. **The coverage footprint of the observation**, so that "not flooded" can be told from "not observed".
6. **Licence, and the Project Owner's authorisation for this use.**
7. **Provenance and a checksum** of the file as received.
8. **Known limitations** — e.g. cloud, urban layover / shadow in radar, the permanent-water mask that was applied.

And, separately from the observation:

9. **An Owner-approved rule for deriving a binary flooded / not-flooded extent from a screening index.** The products
   of this run are terrain indices and an upstream rainfall volume — **not flood extents**. A CSI compares two binary
   extents, so a threshold on a named index (which layer, which value, which direction) has to be chosen. That rule
   must be **fixed and recorded before the observation is looked at**; a threshold chosen after seeing the
   observation would be a fit, not a validation. No such rule is approved, and engineering has not proposed a value.

Until 1 – 9 exist the status stays **NOT VERIFIED — DATA-BLOCKED**; the harness refuses to record an
`independent_real` validation without source, event, date, method, licence / authorisation and the scored run's
bundle, and refuses an observation that is an input or a product of that run.

#### 1.7.2 Data-readiness inspection of 2026-12-07 and the procedure for when data is supplied

*Added by the M8 hardening completion work (2026-12-07; record:
`21-m8-hardening-completion-2026-12-07.md`). Status unchanged: **NOT VERIFIED — DATA-BLOCKED**.*

**What was inspected (local storage only; nothing was downloaded).** The data roots under `~/.local/share/`
(`pe-m3-inputs`, `pe-m3-derived`, `pe-m8-flood`, `pe-rainfall*`, `pe-m7-insar`, `pe-s2`, `pe-m6-inputs`) and a search of
the home directory for files named like an observed flood or water extent. Result:

| What is on disk | Is it a reference extent for a CSI? |
|---|---|
| The outputs of the flood runs themselves (`pe-m8-flood/…`: HAND, sink depth, upstream area, TWI, rainfall volume, classes) | **No** — the model's own products; the harness refuses a product of the scored run as the observation |
| Copernicus DEM GLO-30 and the layers derived from it | **No** — the model's input |
| ESA WorldCover 2021 (includes a permanent-water class) | **No** — land cover, not an event; permanent water is not a flood extent; it is at most a mask an observation would name |
| TAMSAT 3.1 rainfall (2020), CHIRPS crops (M3 record) | **No** — rainfall, an input / context layer, not an observed extent |
| HydroBASINS / HydroRIVERS, county boundaries | **No** — reference geometry |
| The Sentinel-1 frame plan (`pe-m7-insar`: catalogue metadata only) | **No** — no imagery, and no flood map was derived or supplied; deriving one here would not be an *independently mapped* extent |
| DS-FLD-001 … 008, 013 (03 §E) | **Not acquired**; licences NOT VERIFIED; scenario hazard maps would in any case be models, not event observations |

No independently mapped, authorised extent of a real flood event exists locally. No real-world CSI was computed —
not exploratory either — and no synthetic reference was produced in its place.

**Harness change (fail closed).** `flood.validation.record` now separates an *exploratory* real comparison from a
*formal* one. Without the Project Owner's recorded approval of the binary-extent rule (`--rule-approval`: decision id,
approver, date, and the rule itself, which must equal the rule scored) a comparison with a real observation is
recorded with `result_class: "exploratory"`, acceptance **NOT VERIFIED** and `real_world_validation: false`; the counts
and the CSI are still reported. Before this change the harness would have written **PASS** for any engineer-chosen
rule that scored ≥ 0.5. The threshold stays recorded as provisional in every record.

**Procedure once items 1 – 9 of §1.7.1 are supplied** (each step is recorded; nothing here has been run on real data):

1. Place the observation as received in a new directory outside the checkout; record its SHA-256, source, licence
   and the Owner's authorisation in an `observed-source.json` (`source_id`, `event`, `event_date`, `mapping_method`,
   `licence`, `authorisation`).
2. Record the Owner-approved binary-extent rule **before opening the observation**: `rule-approval.json`
   (`decision_id`, `approved_by`, `approved_on`, `rule: {op, value}`), naming the index layer it applies to.
3. Rasterise / align the observation on the scored product's grid explicitly — `flood.validation.to_grid(observed,
   like=<product>, out)` (nearest neighbour; the alignment is returned for the record). Cells the observation did not
   cover must be NoData, not 0, so that "not observed" is excluded and counted rather than scored as "not flooded".
4. Score and record:
   `PYTHONPATH=dev python3 -m flood csi --predicted <product.tif> --observed <aligned.tif> --op '<op>' --value <x>
   --evidence independent_real --observed-source observed-source.json --run-bundle <run>/flood-bundle.json
   --rule-approval rule-approval.json`.
   The record states hits, misses, false alarms, correct negatives, compared and excluded cells, CSI = hits / (hits +
   misses + false alarms), the rule, both file checksums, the run id and the evidence class.
5. Report the result with its comparison area, the event, and the observation's stated limitations. A formal PASS /
   FAIL is against a threshold that is still provisional; acceptance is the Project Owner's.

### 1.8 Twin integration

- **Migration `0023_m8_flood_screening.sql`** (forward-only): one `data_source` row (`m8.flood_terrain_screening`) and
  the append-only table `flood_product`. The source row keeps the schema defaults for its licensing states
  (`internal_use = not_authorized`, distribution pending legal review): the inputs carry the Owner's authorisation for
  internal engineering, but no decision is recorded for the derived flood products and the migration records none. A migration is needed because `provenance.source_id` references `data_source`,
  which only a migration writes, and because the products live in their own storage area; a table of their own avoids
  re-creating the `raster_asset.storage_area` constraint a second time and lets the database hold the scenario
  contract. `twin/schema_check.py` and the TWIN role model in `ops/db/privileges.py` list the table.
- **`twin/ingest_flood.py`** — one transaction: generation, one derivation run per county with every hashed input and
  product, provenance per layer × county, `flood_product`, coverage records. Idempotent by bundle hash. Refuses a bundle
  when the counties' administrative units do not exist (a flood bundle never creates geography). Earlier generations
  and records are not touched: every table written is append-only.
- **API** (`twin/api/flood.py`, session required, read credential): `GET /v1/flood/coverage`, `GET /v1/flood/products`,
  `GET /v1/flood/at?lon=&lat=`. They return coverage states, reasons, external dependencies and scenario metadata —
  **never a hazard value**; product files are not served. A `validated` coverage record without a measured product
  behind it is answered as `inconsistent_validation_record`. A point outside the counties is answered
  `no_coverage_record`.
- **No job orchestration was added:** the run is a batch command like the M3 and rainfall tools (ADR-0006 workers are
  not needed for it).

### 1.9 What is blocked, and by what

| Item | Blocked by |
|---|---|
| CSI acceptance (05 §6.7) — **NOT VERIFIED — DATA-BLOCKED** | an independently mapped, authorised event extent (e.g. a Sentinel-1 flood map of a documented event) with licence and method, **and** an Owner-approved rule for deriving a binary extent from a screening index — the full list is §1.7.1. An Owner / external-data dependency |
| Coastal inundation, Mombasa (07 M8 row) | DS-FLD-001 / DS-FLD-013: licence verification and acquisition (World Bank SFRA); tide / surge / sea-level scenario definitions |
| Scenario hazard with return periods | county flood GIS (R-02) or a calibrated hydraulic model; drainage data (DS-FLD-014, partner-dependent); a frequency analysis |
| IMERG-forced product | NASA Earthdata Login credentials (DS-FLD-010) |
| TAMSAT beyond 2020 | acquisition of more months (public; slow server) — an operator run |
| Urban pluvial resolution (≤ 10 m) | a finer bare-earth terrain model; none is available for commercial use (03 §3) |
| Water masking | not blocked by data (ESA WorldCover class 80 is an accepted M3 input) — not implemented in 1.0.0 |
| Registration of the real run in a persistent twin database | no persistent twin database exists; the real M3 generation would have to be ingested first |
| Distribution of any flood product | legal review (ADR-0008); Copernicus DEM and HydroSHEDS licence terms |
| `internal_use` of the source `m8.flood_terrain_screening` | an Owner decision: whether the internal-engineering authorisation of the M3 and rainfall inputs extends to the derived flood products (today: schema default, not recorded as authorised) |

### 1.10 Tests and evidence

Executed on 2026-12-06 on `7b1ace5` + the uncommitted M8 work. Logs (exact command, working directory, exit code,
counts): `~/.local/share/pe-evidence/m8-s7b1ace5/flood/`.

| What | Result | Log |
|---|---|---|
| `dev/flood/tests` (system Python + GDAL; synthetic rasters): terrain indices against hand-computed values, NoData, missing-contribution propagation, determinism, the run (byte-identical repeats, grid / CRS / units / NoData, upstream catchment across a county boundary, scenario contract 100 %, provider separation, input provenance, refusals, accepted inputs never written), CSI and the validation harness — **synthetic engineering verification**; the 9 CSI / harness tests (`CsiTests`) prove the software's arithmetic and refusal rules, not the skill of any product | 33 tests, all pass | `dev-flood-unittest.log` |
| `twin/tests/test_ingest_flood.py` (migration 0023, database-level contract, ingestion, lineage, coverage states and transitions, refusals, preservation of M3 records) and `twin/tests/test_twin_api_flood.py` (state disclosure, scenario metadata, fail-closed) | 77 tests, all pass (68 + 9) | `twin-flood-tests.log` |
| 14 existing twin test files that migration 0023 or the new routes touch (route inventory, upgrade tests, privileges, provisioning, M3 and rainfall ingestion, backup, API) | 234 tests: 232 pass after one count was corrected and re-run; **2 fail** in `tests/test_twin_api.py` — they fail on `7b1ace5` itself, independently of M8 (the session-authority answer and the restricted-read audit rows of migration 0021) | `twin-neighbour-tests.log`, `twin-neighbour-rerun-identity-evidence.log` |
| Real run, three counties | exit 0; 15 COGs + 21 STAC documents; `flood verify`: 36 files intact | `real-run.log`, `real-run-verify.log` |
| Real run reproduced into a second, empty output root | **byte-identical**: 38 of 38 files (run-log excluded) | `real-run-reproduction.log`, `real-run-reproducibility.log` |
| Real bundle against the twin's flood contract, every product re-hashed (no database) | passes; 15 products `processed_awaiting_qc`, `NOT VERIFIED`, `not established`, `regional` | `real-bundle-twin-contract-check.log` |
| Accepted M3 derived area and rainfall root after the run | every registered file equals its recorded SHA-256; nothing modified since 2026-11-24 / 2026-12-01 | `m3-inputs-unchanged.log` |

Not run:

- **Ingestion of the real bundle into a twin database** — NOT RUN. No persistent twin database exists, and a disposable
  one would first need the real M3 generation, whose ingestion bundle is not on disk (re-running the M3 validation was
  out of scope). The ingestion path is tested with the bundle the real pipeline writes on synthetic terrain.
- **CSI against a real event** — NOT VERIFIED — DATA-BLOCKED (§1.7, §1.7.1).
- **IMERG on a real granule** — NOT RUN (no granule; synthetic crops only).

Synthetic fixtures test the software. They are not observations and not validation of any flood product.

### 1.11 Acceptance summary — three separate lines

Added 2026-12-07 from the evidence of 2026-12-06 above (nothing re-run; no number is new). The three lines answer
three different questions and are never merged: a PASS on line 1 or 2 says nothing about line 3.

| # | Line | Status | Basis |
|---|---|---|---|
| 1 | **Processing / software tests** — does the software do what its specification says? | **PASS** | `dev/flood/tests` 33 of 33; `twin/tests/test_ingest_flood.py` + `test_twin_api_flood.py` 77 of 77 (68 + 9); the real three-county run exit 0, 36 files verified against the manifest, 38 of 38 files byte-identical when reproduced; the real bundle passes the twin's flood contract (§1.10). Of the 234 tests in the 14 neighbouring twin files, 2 in `tests/test_twin_api.py` failed — they are not flood tests and failed on `7b1ace5` itself (§1.10) |
| 2 | **Synthetic scenario evaluation** — does the CSI harness compute and classify correctly on constructed rasters? | **Software verification only — not accuracy** (its tests are inside line 1's 33: the 9 `CsiTests`) | evidence class `synthetic_fixture`; the harness records acceptance **NOT VERIFIED** for a synthetic fixture whatever it scores (`test_a_synthetic_fixture_is_never_validation_whatever_it_scores`); the database refuses to store a synthetic fixture as validation (§1.5). No synthetic score is reported anywhere as flood-extent skill |
| 3 | **Independent real-world validation** — flood-extent CSI ≥ 0.5 (provisional, 05 §6.7) against an independently mapped event extent | **NOT VERIFIED — DATA-BLOCKED** | no independently mapped, authorised event extent exists on disk; no CSI was computed against a real observation; no binary-extent rule is approved. Requirements: §1.7.1. Owner / external-data dependency |

---

## 2. M8 closure — twin flood validation fails closed (added 2026-12-07)

This section is an addition. It supersedes the statements of §1.5 ("validation is `NOT VERIFIED` unless a CSI is
`MEASURED` with evidence class `independent_real` and its record"), §1.7.2 ("Harness change": the `--rule-approval`
option) and §1.8 where they describe how a product reaches a validated state; those paragraphs remain as the record of
their date. **Nothing here changes line 3 of §1.11: real-world flood CSI is NOT VERIFIED — DATA-BLOCKED.** Hardening
the software does not produce an observation, an approved threshold or an approved rule.

### 2.1 The defect (verified on `fa1fc89`)

- `twin/flood_contract.py` `coverage_state_for` returned `validated_with_limitations` for a product whose bundle said
  `validation.status = MEASURED`, `evidence_class = independent_real` and a `csi` ≥ the hard-coded `CSI_THRESHOLD = 0.5`.
  `check_product` / `check_bundle` asked for nothing more than a non-empty `evidence_ref` string. Ingestion wrote the
  coverage records in that state, and `twin/api/flood.py` believed a `validated` coverage record whenever a
  `flood_product` row with those three column values existed in the same generation. All four values are the
  writer's own declaration: a re-signed bundle, or a row typed into the database, was enough.
- `dev/flood/validation.py` `record(..., rule_approval=…, threshold=0.5)` turned a real comparison into a FORMAL
  PASS / FAIL when the caller passed an object with a decision id, an approver and a date. Those are self-asserted
  strings. The threshold 0.5 is provisional (05 §6.7) and has no Project Owner approval; no binary-extent rule has one.
- Reproduced before the fix by `twin/tests/test_flood_forged_validation.py` (2 of 2 FAILED on `fa1fc89`: a re-signed
  bundle claiming CSI 0.71 was served as `validated_with_limitations`; a hand-inserted MEASURED product with hand-inserted
  coverage records was served as `validated_with_limitations`).

### 2.2 The rule

A flood product — and the coverage of its layer × county — is `validated_with_limitations` only when a **formal PASS
is verified**. Where each condition is enforced (H = `dev/flood` harness, C = `twin/flood_contract.py`, I =
`twin/ingest_flood.py register_validation`, D = database, migration 0024, A = `twin/api/flood.py`):

| # | Condition | Enforced by |
|---|---|---|
| 1 | the evidence is of the exact product validated | H (the prediction must be exactly one product of the run's bundle) · C · I (the one `flood_product` row with the record's generation, checksum, run, model, layer, county, scenario) · D (`twin_flood_evidence_refusal`) |
| 2 | checksum, run identity, model version and provenance match | I · D (product checksum, run id, generation = the run's bundle SHA-256, model id / version) |
| 3 | the observation is independently mapped, authorised, of a documented event | H · C · D (source, event, date, mapping method, licence, authorisation all recorded; a synthetic fixture cannot be stored). **What this proves is that the record documents them — not that the documentation is true** (§2.5) |
| 4 | the observation is neither an input nor an output of the run | H (against the run's bundle) · I · D (against every file the generation recorded: `processing_input`, `flood_product`) |
| 5 | the record is complete and its integrity hash is correct | C (`check_validation_record`) · D (the row stores the exact hashed text; the database re-hashes it and compares every column with it) |
| 6 | the result is FORMAL, not EXPLORATORY | H · C · D (an exploratory row carries no acceptance, threshold or approval; it is never upgraded) |
| 7 | the Owner approved the exact CSI threshold | H (`dev/flood/owner-approvals.json`) · I · D (`flood_validation_approval`, kind `csi_threshold`) |
| 8 | the Owner approved the exact binary-extent rule | H · I · D (kind `binary_extent_rule`: index layer, operator, value) |
| 9 | both approvals are verifiable against an Owner-controlled record, not strings in the record | D: the approvals are **rows of `flood_validation_approval`**, a table no runtime credential can write; approval text inside a record is ignored everywhere in the twin |
| 10 | the approved rule is the rule actually scored | H · C · D (layer, operator and value equal; the record's rule must equal the scored rule) |
| 11 | the threshold is the approved value of the approved metric | I · D (`metric = 'csi'`, threshold equal to the approval row's) |
| 12 | the formal result passes the approved threshold | C · D (`acceptance = PASS` ⇔ CSI ≥ approved threshold; `v_flood_formal_validation.elevates` = at least one verified formal PASS **and no** verified formal FAIL) · A |

Every path applies it:

- `coverage_state_for(product)` returns `processed_awaiting_qc` whatever the product declares; only an assessment of
  a formal PASS matched against registry rows (`assess_validation`) for exactly that checksum and run lifts it.
- `check_product` / `check_bundle` / bundle ingestion: **a bundle cannot declare its own validation** — status
  `MEASURED` or a validated coverage state in a bundle refuses the whole bundle. A validation record is made after
  the run, against the registered product, and registered separately.
- `register_validation` (`python -m PE.twin.ingest_flood --validation-record RECORD.json [--owner-path]`): an
  exploratory record is stored as such and changes no state; a formal record is refused unless both approvals are in
  force in the registry, and is accepted only through the owner path (the migration credential) — the runtime
  credentials never register an acceptance. A verified formal PASS appends the `validated_with_limitations` coverage
  records of that layer × county × generation; a formal FAIL never lifts a state and takes back one that was lifted.
- Database: a `coverage_record` of a flood layer in state `validated_with_limitations` is refused unless a product of
  that layer, county and generation elevates; plain `validated` is refused for flood layers.
- API (`/v1/flood/coverage`, `/products`, `/at`): the state is `validated_with_limitations` only when every
  dimension's record is of a generation with an elevating product, evaluated at request time; otherwise
  `inconsistent_validation_record`, value withheld. A product is reported `NOT VERIFIED` unless it has a verified
  formal result; a declared score without one is not repeated (`declared_unverified`); an exploratory comparison is
  labelled as one. No route returns a hazard value, a product file or a validation record.
- `python -m PE.twin.ingest_flood --verify-only` reports validated flood coverage without formal proof, products that
  declare a measured validation without it, and evidence rows that do not verify.

### 2.3 Migration `0024_m8_flood_formal_validation.sql`

Forward-only; 0001 – 0023 untouched; no grant, no `SECURITY DEFINER`, no row written.

| Object | What it is |
|---|---|
| `flood_validation_approval` (table, **empty**) | the Project Owner's approvals: `approve` rows of kind `csi_threshold` (metric `csi`, threshold) or `binary_extent_rule` (index layer, operator, value), with approver, decision reference, decision date; `withdraw` rows naming the approval they end. Database-stamped `recorded_at` / `recorded_by` |
| `flood_validation_evidence` (table, empty) | one validation record of one product: the exact hashed text, its hash, product / generation / run / model / checksum, evidence class (`independent_real` only), result class (`exploratory` \| `formal`), acceptance, rule, threshold, counts, CSI, observation source + checksum, the two approval rows |
| `twin_flood_trusted_writer(role)` | whether a role is a member of the owner of the approval registry (the owner role, the migration credential, a superuser) — no runtime role is |
| `twin_flood_approval_in_force(uid, kind)` | an `approve` row of that kind, recorded by a trusted writer, not withdrawn |
| `twin_flood_evidence_refusal(row)` | why an evidence row does not verify (NULL: it does) — conditions 1 – 12 above. Used when the row is written and every time it is read |
| triggers | `trg_flood_validation_approval_check` (only a trusted writer; a withdrawal names an approval of its kind) · `trg_flood_validation_evidence_check` (the row must verify; a FORMAL row only from a trusted writer) · append-only guards on both tables · `trg_coverage_record_flood_validated` on `coverage_record` |
| `v_flood_formal_validation` (view) | per product: verified formal PASS / FAIL counts and `elevates` |

Privileges (applied by the role model, `ops/db/privileges.py` `TWIN`; audited by `P.audit`): `flood_validation_approval`
is **migration-only and append-only** — `twin_worker`, `twin_api`, `twin_reviewer` hold SELECT only, `twin_contributor`
nothing; nobody, the owner included, can UPDATE / DELETE / TRUNCATE. `flood_validation_evidence` is append-only —
`twin_worker` SELECT + INSERT (exploratory rows only: the trigger refuses a formal row from it), `twin_api` and
`twin_reviewer` SELECT, `twin_contributor` nothing. `flood_product` is unchanged: its `validation_status = 'MEASURED'`
remains storable and is a declaration nothing derives a state from. Existing rows keep their truthful state; nothing
in any database is formally validated by this migration.

### 2.4 The harness (`dev/flood`)

`record()` has no approval argument and no threshold argument; `python3 -m flood csi` has no `--rule-approval`. A real
comparison is FORMAL only when `dev/flood/owner-approvals.json` — read from that path only, **shipped empty** — lists
exactly one approved CSI threshold and an approval of exactly the rule scored. Otherwise: synthetic fixture → NOT
VERIFIED; real independent comparison → EXPLORATORY, NOT VERIFIED, counts and CSI reported, the provisional 0.5 named
and not applied. Records are `pe-flood-validation/2` (they name the product, the run's bundle, the model and the rule's
index layer).

Procedure of §1.7.2 as it stands now (steps 1 and 3 unchanged; nothing here has been run on real data):

- step 2 — there is no `rule-approval.json`. The Owner's two decisions (threshold; rule per index layer) are recorded,
  before the observation is opened, (a) as entries of `dev/flood/owner-approvals.json` committed through review, and
  (b) as rows of `flood_validation_approval` in the twin database, written through the owner role;
- step 4 — `PYTHONPATH=dev python3 -m flood csi --predicted <product.tif> --observed <aligned.tif> --op '<op>' --value <x>
  --evidence independent_real --observed-source observed-source.json --run-bundle <run>/flood-bundle.json` (no approval
  option exists);
- step 5 — after review of the record and of the observation: `python -m PE.twin.ingest_flood --validation-record
  <record.json> --owner-path` (a formal record), or without `--owner-path` (an exploratory one). Then
  `python -m PE.twin.ingest_flood --verify-only`.

### 2.5 What "independently verifiable" rests on — and what it does not

- **It rests on access control, not on a signature.** An approval is believed because it is a row of a table that only
  the owner role can write (through a reviewed migration or the migration credential), that nobody can rewrite, and
  whose writer the database itself stamps. It is not a cryptographic signature of the Project Owner. Whoever holds
  the migration credential — or a PostgreSQL superuser — can record a row that says the Owner approved something.
  Keeping that credential with the Owner / the release process is an operational control outside the software.
  If the requirement is proof that survives a compromised migration credential, the Owner would need to supply a
  signing key held outside the deployment (and the public key pinned in the repository), and sign each approval
  (kind, exact values, decision reference, date); the registry row would then carry the signature and the database or
  the API would verify it. That is not built.
- **The harness file is weaker than the registry.** `dev/flood/owner-approvals.json` proves only that the entry is in
  the working tree the harness ran in; anyone who can edit that tree can add one. A FORMAL record of the harness is
  therefore a classification, not proof — which is why the twin ignores the approvals a record quotes and uses its
  own registry.
- **The measurement itself is trusted to whoever registers it.** The database verifies that a record is intact, bound
  to the exact product and consistent (CSI = counts' CSI; PASS ⇔ CSI ≥ approved threshold). It cannot recompute the
  counts: the rasters are files outside the database. A formal row is therefore accepted only from the owner path;
  an operator who registers a record with invented counts under genuine approvals would not be detected by the
  software. Likewise the observation's source, licence and authorisation are checked for presence, not for truth.
  Review of the record and of the observation before the operator step remains a human control.
- **A superuser who disables triggers** can store rows the guards refuse. Such rows are not believed: the view and the
  API verify again at read time (tests 5 and 11).
- After a restore under different role names, `recorded_by` no longer names a member of the registry's owner and the
  approvals stop counting (fail closed) until re-recorded.

### 2.6 What the Project Owner must supply or decide (unchanged, restated)

1. An independently mapped, authorised extent of a documented flood event, with its licence and mapping method
   (§1.7.1) — **none exists on disk**.
2. The CSI threshold for formal acceptance (0.5 is provisional), as a recorded decision.
3. The binary-extent rule per index layer (operator and value), as a recorded decision, before the observation is opened.
4. Who records approvals in the registry and who holds the migration credential; whether access control suffices as
   proof of approval or a signature is required (§2.5).
5. Whether one formal FAIL should bar a product permanently (the rule implemented: any verified formal FAIL bars
   elevation) or a later PASS on another event may supersede it.

Until 1 – 3 exist the registry and the approvals file stay empty and every flood product is NOT VERIFIED.

### 2.7 Tests and evidence (2026-12-07)

Evidence directory: `~/.local/share/pe-evidence/m9-sfa1fc89/m8-flood/` (each log: command, working directory, exit
code, counts). Everything is synthetic: the run, the "observations" (derived from the synthetic products), and the
approvals of the positive path (TEST-ONLY rows in disposable databases, TEST-ONLY temporary files for the harness).

| Run | Result |
|---|---|
| Before the fix — `tests/test_flood_forged_validation.py` on a `git archive` of `fa1fc89` | 2 executed, **2 FAILED** (the forged claims were served as `validated_with_limitations`) — the defect |
| After — `dev/flood/tests` (system Python) | 39 executed, 39 passed |
| After — `tests/test_flood_formal_validation.py` (19: the fifteen cases, the empty registry / approvals file, runtime roles cannot write the registry, migration 0024 forward-only and row-preserving, evidence append-only) · `test_flood_forged_validation.py` (2) · `test_twin_api_flood.py` (9) · `test_ingest_flood.py` (71) | 101 executed, 101 passed |
| After — files that pin the migration list, catalogues, role privileges and coverage records (`test_contribution_credential_least_privilege`, `test_verified_reviewer_identity`, `test_identity_m5_2_migration`, `test_database_privilege_boundary`, `test_privileges`, `test_provisioning`, `test_dwelling_row_security`, `test_identity_evidence`, `test_ingest_m3`, `test_twin_api`, one test of `test_contributions`) | 186 executed, 186 passed on the final state (a first run of the first six: 103 of 105 — the two failures named only the M9 landslide guard, whose pin was added afterwards; rerun 9 of 9) |

The full twin tier was not run by this work item. Status, in the vocabulary of §1.11: **hardened software contract —
PASS** (focused suites above); **real-world flood CSI — NOT VERIFIED — DATA-BLOCKED** (unchanged: no observation, no
approved threshold, no approved rule).
