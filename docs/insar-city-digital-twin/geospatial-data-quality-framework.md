# Weespas Geospatial Data Quality Framework — initial edition (provisional)

> **Status: PROVISIONAL — first edition, 2026-11-24.** Written alongside the M3 acceptance work. It needs
> further study (see §10) before it is used as the basis of any customer-facing quality declaration.
>
> - **Owner:** project owner (Weespas).
> - **Applies to:** M3 environmental and geographic foundation.
> - **Next review:** before M4 product acceptance, or within 6 months, whichever is first.

## 1. Purpose and scope

The framework states how Weespas describes, measures, evidences and discloses the quality of the geospatial
data it acquires, derives and integrates. It has three aims:

- every quality claim can be traced to a measurement, its method and its evidence;
- every acceptance threshold has a named authority;
- known limitations and uncertainty are disclosed instead of hidden.

**Scope of this edition.** The M3 layers for Nairobi, Mombasa and Nakuru:

- county boundaries (geoBoundaries, OCHA COD-AB);
- HydroBASINS L12 catchments and HydroRIVERS reaches;
- corrected processing extents;
- the Copernicus GLO-30 DSM and its slope derivative;
- ESA WorldCover 2021;
- SoilGrids 2.0 native-grid layers;
- CHIRPS v3 monthly rainfall.

**Not in scope.** M4 and later products (building inventory, identity matching, InSAR, flood, landslide) need their
own product-specific requirements (§5.4). The M3 thresholds below are **not** inherited by them.

## 2. Standards used as references

| Reference | How it is used |
|---|---|
| **ISO 19157-1:2023** Geographic information — Data quality — Part 1: General requirements | Vocabulary and structure: data quality elements, quality measures, evaluation methods, and reporting of results and metaquality. ISO 19157-1 sets **no** universal minimum thresholds. Weespas defines thresholds per product and intended use. |
| **ISO 19131:2022** Geographic information — Data product specifications | A future reference for writing product specifications (§10). It is not applied in this edition. |

**No conformity claim.** Weespas does **not** claim ISO certification, accreditation, formal conformity or full
compliance with either standard. This framework is a Weespas-defined practice informed by them.

## 3. Quality dimensions

| Dimension | Weespas definition | ISO 19157-1 counterpart (informative) |
|---|---|---|
| Completeness | Presence and absence of the features, files, cells or periods a product requires (commission / omission) | completeness |
| Logical consistency | Adherence to the rules of the data structure: format, topology, identifiers, grid, CRS, references | logical consistency (conceptual, domain, format, topological) |
| Positional accuracy | Closeness of coordinates to accepted or true positions (absolute, relative, gridded) | positional accuracy |
| Thematic accuracy | Correctness of classes and quantitative attribute values | thematic accuracy |
| Temporal quality | Accuracy, consistency and validity of time references; continuity of time series | temporal quality |
| Spatial resolution | Declared versus actual cell size / scale; resampling disclosed | (resolution is reported as metadata) |
| Attribute quality | Units, scaling, NoData semantics and value domains of attributes | thematic accuracy / domain consistency |
| Provenance and lineage | Source identity, versions, checksums, retrieval path, processing steps and parameters | lineage (ISO 19115) |
| Uncertainty | Quantified or declared uncertainty of values, and the absence of independent validation | metaquality / uncertainty |
| Fitness for purpose | Whether the product is suitable for a stated use, given the measured quality and limitations | usability element |

## 4. Recording a quality measure

Every measure is recorded as a check in the machine-readable acceptance report: `acceptance.json`, written by
`dev/m3qa validate`. Each check carries these fields:

| Field | Content |
|---|---|
| Requirement identifier | The stable check id, for example `extents.buffer.nakuru` or `rasters.soilgrids_2_native.nodata` |
| Dataset and geographic scope | `dataset`, `scope` (county / zone / file set) |
| Measurement method | `method` (algorithm, CRS, inclusion rule) |
| Unit | in `threshold` / `measured` (m, %, cells, degrees …) |
| Acceptance target | `threshold` |
| Authority / rationale | `authority`: one of the four sources below |
| Measured result | `measured` |
| Evidence reference | `evidence` and `dev/bench/results/m3/remediation/` (each file with its SHA-256) |
| Known limitations | `note`; layer limitations in the ingestion bundle |
| Current status | `status`: PASS, PASS_WITH_LIMITATIONS, FAIL, NOT_VERIFIED, BLOCKED or INFORMATIONAL |
| Review date | report `generated_utc`; framework review date (header) |

**Source of a threshold.** Each threshold names exactly one source:

| Source | Meaning | Example |
|---|---|---|
| **Provider-defined** | Stated by the data provider's documentation | SoilGrids mapped units and conversion factors; HydroRIVERS extraction rule (> 10 km² or > 0.1 m³/s) |
| **Owner-approved** | Decided by the project owner, recorded in `dev/m3qa/owner-decisions.json` with a reference | ±1.0 m buffer tolerance; the SoilGrids provider-mask policy |
| **Weespas-defined, provisional** | Proposed by engineering where neither of the above exists; **not** an acceptance requirement until the owner approves it | numerical-identity tolerances such as 99.999 % footprint coverage |
| **Informational only** | Measured and reported; no pass/fail | inter-source boundary discrepancy (05 §6.4) |

A proposed threshold never becomes an accepted requirement without owner authorisation. A missing measurement is
never PASS.

## 5. Product-specific acceptance criteria

### 5.1 How criteria are defined

For each product, Weespas states five things:

1. the intended use;
2. the quality dimensions that matter for that use;
3. a measure and evaluation method for each;
4. a target, with its source (§4);
5. the evidence.

Criteria come from the approved specifications (05 §6, 07, ADRs) and owner decisions. Where they are silent, the
gap is reported as NOT_VERIFIED, or a provisional proposal is made for owner review.

### 5.2 M3 criteria and results (2026-11-24)

| Requirement id | Dataset / scope | Dimension | Method | Target (source) | Result | Status |
|---|---|---|---|---|---|---|
| `inventory.*` | all 15 registered datasets (1,647 file records) | completeness, lineage | manifest items ↔ records ↔ files; SHA-256 | 0 missing / mismatched (provider + manifest integrity) | 114 / 114 checks PASS | PASS |
| `extents.buffer.<county>` | corrected extents, 3 counties | positional accuracy | ground distance, AEQD centred on each sample, every 250 m along every ring, edges densified ≤ 0.0005° | \|d − 2000 m\| ≤ 1.0 m at every sample (**owner-approved**) | max \|error\| 0.057 / 0.055 / 0.111 m (Nairobi / Mombasa / Nakuru) | PASS |
| `rasters.chirps_v3_monthly_m3_extent.coverage` | CHIRPS v3, 550 months | completeness | crop footprint ∩ extent, EPSG:6933 | 100 % within the 99.999 % numerical tolerance (approved full coverage; tolerance Weespas-defined) | 100 % in all 9 zones; 0 uncovered | PASS |
| `rasters.soilgrids_2_native.nodata` | SoilGrids, 252 outputs | completeness, attribute quality | cell-for-cell comparison with the provider's source grid | 0 target NoData where the provider holds a value (**owner-approved policy**; no threshold) | 252 / 252 identical to the provider grid; 0 gaps (provider masking 1.71–3.93 %) | PASS |
| `rasters.soilgrids_2_native.texture_closure` | SoilGrids means | logical consistency | clay + sand + silt per cell | \|Σ − 1000\| ≤ 1 g/kg (**provider-defined** sum constraint + integer rounding) | max deviation 1 | PASS |
| `rasters.copernicus_dem_glo30_public.vertical_accuracy` | GLO-30 DSM | positional accuracy (vertical) | survey / GNSS benchmarks | reported where obtainable (05 §6.5) | **not measured** — no benchmarks; provider specification < 4 m LE90 (provider-reported) | PASS_WITH_LIMITATIONS (owner-approved) |
| `slope.*` | DSM slope, 3 counties | logical consistency, completeness | grid / encoding / value / coverage checks; analytic tests | EPSG:32737 30 m; 0 NoData in extent | 0 NoData in extent; gdaldem agreement ≤ 0.00074° | PASS |
| `hydrology.hydrorivers.omissions.nakuru` | HydroRIVERS / HydroBASINS L12 | completeness | HYBAS_L12 attribution join | explained by the provider rule, or **owner-approved** listed limitation | 4 catchments listed (no attributed reach) | PASS_WITH_LIMITATIONS (owner-approved) |

The complete list is in `dev/bench/results/m3/remediation/acceptance.json`: every check, its threshold, authority,
measurement and status.

### 5.3 Technical readiness versus legal redistribution clearance

**Two separate states.**

- **Technical readiness / internal ingestion eligibility.** The data passes its quality gates and the owner has
  authorised internal engineering use (`internal_engineering_use_authorized`).
- **External distribution clearance.** Publication, customer export or commercial redistribution. This is decided
  only by the owner-handled legal review (ADR-0008). Until then it is **PENDING LEGAL REVIEW** for every source and
  derivative.

**Where the states are recorded.** They live in separate fields:

- `data_source.internal_use`, `distribution_clearance` and `legal_review` (migration 0005);
- the `distribution` block of each layer in the ingestion bundle;
- `meta.external_distribution` in the acceptance report.

Technical acceptance never implies distribution clearance.

### 5.4 Suitability for downstream use

A downstream product (M4 onwards) may use an M3 layer only after its own specification has done three things:

1. stated the intended use and the quality it needs;
2. compared that need with the M3 measured quality and limitations (09 §F, the limitations below);
3. recorded the outcome as fit, fit with limitations, or not fit — with the owner's decision where a limitation
   is accepted.

M3 acceptance means the M3 layers are technically correct for **regional environmental and geographic context**.
It does not mean they are fit for every purpose.

## 6. Disclosing uncertainty and limitations

These limitations must accompany any use of the layers:

| Layer | Disclosed limitation |
|---|---|
| Copernicus GLO-30 | **Digital Surface Model** (buildings, canopy), not bare earth. Vertical accuracy is **not independently verified** in the three counties; only the provider specification is available (< 4 m absolute LE90, < 6 m horizontal CE90 — provider-reported). Not validated for cadastral survey, engineering design or precise site-level flood depth. |
| Slope | **Surface-model slope**, not terrain slope. Inherits the DEM limitations. The UTM 37S scale factor (−0.04 % … +0.1 %) is carried into tan(slope). |
| SoilGrids 2.0 | Modelled 250 m global predictions, not field measurements. ISRIC advises against local or farm-level use. Provider masking (built-up land, water) leaves 1.7–3.9 % NoData in the extents. Uncertainty is a prediction-interval ratio, not a standard deviation. |
| CHIRPS v3 | 0.05° cells (≈ 5.5 km): coarse for urban rainfall (Mombasa county holds only 8 cell centres). Retrieved from a third-party mirror of the CHC files. |
| HydroBASINS | 15-arc-second-derived catchments; coarse for urban drainage. |
| HydroRIVERS | Only streams with upstream area > 10 km² or discharge > 0.1 m³/s. **Not a complete inventory of physical streams.** Four Nakuru catchments (1120044500, 1120047610, 1122079580, 1122080990) have no reach attributed in the acquired version; this does not show that no watercourse exists. |
| Boundaries | geoBoundaries is the operational baseline and OCHA COD-AB the cross-check. **Neither is the legally authoritative** surveyed or cadastral boundary. The sources differ by 2.45–9.93 % (symmetric difference) in the study counties. |

## 7. Reviewing and updating thresholds

- **Changing a threshold.** A threshold changes only through an owner decision recorded in
  `dev/m3qa/owner-decisions.json`, with an identifier, the approver, a date and a reference. The validator reads that
  register; tooling never writes approvals.
- **Proposed thresholds.** They remain labelled PROPOSED or provisional until they are approved.
- **Review cadence.** Thresholds are reviewed at each milestone acceptance and whenever a source version, method or
  intended use changes. The review date is recorded in this document's header and in the acceptance report.

## 8. Recording evidence

Evidence must be reproducible.

- **Data and outputs:** input checksums (`manifest.json`, `derived-manifest.json`) and the commands and their
  versions (09 §F reproduction).
- **Reports:** the machine-readable report, plus a human-readable rendering.
- **Retention:** evidence files are kept with their SHA-256 in `dev/bench/results/m3/remediation/`. The manifest
  history (`manifest-history/`) keeps every previous manifest byte-for-byte, with an exact change record.

## 9. Responsibilities

| Party | Responsibility |
|---|---|
| Engineering | Measure, record, disclose and propose |
| Project owner | Approves thresholds and limitations; handles legal review |
| Downstream product owners | Define product-specific fitness criteria (§5.4) |

## 10. Future research and improvement register

| # | Item | Why | Status |
|---|---|---|---|
| F-01 | Deeper study of ISO 19157-1:2023: quality measures catalogue, evaluation procedures, metaquality, reporting | This edition uses only its structure and vocabulary | OPEN |
| F-02 | Product data specifications informed by ISO 19131:2022, for each Weespas product (M4 building inventory first) | Fitness criteria must be product-specific | OPEN |
| F-03 | Independent geographic reference data (surveyed boundaries, high-accuracy imagery, control features) | No independent positional validation exists | OPEN |
| F-04 | Survey / GNSS control points in Nairobi, Mombasa and Nakuru | DEM vertical accuracy is unverified (R-03) | OPEN |
| F-05 | Validation of SoilGrids estimates against field soil observations (e.g. KALRO, WoSIS profiles in Kenya) | SoilGrids values are modelled | OPEN |
| F-06 | Temporal accuracy and update-frequency requirements (rainfall latency, land-cover epoch, boundary versions) | Temporal quality is checked only for continuity | OPEN |
| F-07 | Positional-accuracy requirements for the building inventory and other downstream products | M3 tolerances do not transfer | OPEN |
| F-08 | Commercial customer data-quality declarations (what is promised, with which evidence) | Needs F-02, legal review and owner policy | OPEN |
| F-09 | Fitness-for-purpose criteria for banking, insurance, urban planning and other intended applications | Each use has different tolerances | OPEN |
| F-10 | Authoritative boundary source (Survey of Kenya / county agreements) — ADR-0012 | Interim sources are not legally authoritative | OPEN |
| F-11 | HydroRIVERS completeness: a local stream network (field mapping or high-resolution DEM extraction) for urban drainage | HydroRIVERS omits small and intermittent streams | OPEN |
| F-12 | Owner review of the Weespas-defined provisional tolerances (99.999 % footprint coverage, < 0.001 km² containment, < 0.001 m round trip) | They are engineering tolerances, not approved thresholds | OPEN |
