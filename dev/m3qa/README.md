# dev/m3qa — M3 environmental and geographic foundation: validation, remediation and acceptance

`dev/m3qa` validates the acquired M3 inputs and the products derived from them, and writes the structured
acceptance results and the database ingestion bundle.

> Rainfall after M3: the M3 acceptance validated the CHIRPS crops, and they remain part of that accepted generation.
> The supported rainfall providers are now TAMSAT 3.1 and NASA GPM IMERG V07B (ADR-0013). They are validated and
> ingested by [`../rainfall/`](../rainfall/README.md), in their own data root, not by `m3qa`.

- Results and decision: `docs/insar-city-digital-twin/09-m3-environmental-acceptance.md`.
- Evidence: `dev/bench/results/m3/` (original acceptance run) and `dev/bench/results/m3/remediation/` (remediation).

## Three areas, three rules

| Area | Default | Written by | Rule |
|---|---|---|---|
| Acquired inputs (data root) | `$PE_M3_DATA_ROOT` or `~/.local/share/pe-m3-inputs` | the acquisition tooling; `fetch-licences`, `acquire-soilgrids`, `verify-soilgrids`, `recrop-chirps`, `remediate-manifest` | originals are never modified; new inputs go to NEW paths (`soil/soilgrids_2_native/`, `rainfall/chirps_v3/monthly_m3_extent_v2/`, `licences/`); manifest changes keep every previous manifest byte-for-byte and an exact change record (`manifest-history/`) |
| Derived products | `$PE_M3_DERIVED_ROOT` or `~/.local/share/pe-m3-derived` | `build-extents`, `build-slope` | every product registered with checksums, inputs, parameters and software in `derived-manifest.json` |
| Validation output (`--out`) | anywhere outside the data root | `validate` | read-only against both areas above |

## Environment

| Need | Version used | Notes |
|---|---|---|
| System Python with the GDAL bindings (`python3-gdal`) and numpy | Python 3.10.12, GDAL 3.4.1, PROJ 8.2.1, GEOS 3.10.2, numpy 1.21.5 | no virtualenv, no new dependency |
| Network | only for `fetch-licences` and `acquire-soilgrids` | ISRIC files.isric.org, provider licence pages |
| For database integration | the twin virtualenv (`ci/constraints/twin.txt`) and a twin database migrated to the current release (migrations 0001–0010; the M3 tables come from 0003–0005) — the readiness gate refuses any other version set | `python -m PE.twin.migrate apply` |

## Commands

```bash
cd dev        # (or PYTHONPATH=dev from the repository root)

# remediation (each writes only to its own area and records what it did; --evidence FILE keeps a JSON record)
python3 -m m3qa build-extents      [--evidence F]   # corrected extents + repaired catchments → derived area
python3 -m m3qa fetch-licences     [--evidence F]   # provider licence / documentation evidence → data root licences/
python3 -m m3qa acquire-soilgrids  [--evidence F]   # SoilGrids native-lattice windows → data root soil/soilgrids_2_native/ (resumable)
python3 -m m3qa verify-soilgrids   [--evidence F]   # independent provider-mask pass: every output vs a fresh read of its ISRIC grid (resumable)
python3 -m m3qa recrop-chirps      [--evidence F]   # CHIRPS re-crop of all 550 months for the corrected extents (same mirror URLs; resumable)
python3 -m m3qa remediate-manifest [--evidence F]   # reviewed manifest corrections (original preserved; change record)
python3 -m m3qa build-slope        [--evidence F]   # metric DEM + slope COGs + static STAC → derived area

# validation (read-only)
python3 -m m3qa validate --out /path/outside/the/data/root/m3-qa-YYYYMMDD [--skip-hashes]
#    exit 0 = ACCEPTED (every gate PASS or owner-approved), 1 = INCOMPLETE, 2 = usage
#    owner approvals are read from dev/m3qa/owner-decisions.json (or $PE_M3_OWNER_DECISIONS)

# database integration (runtime credential; a twin database at the current release)
export TWIN_DATABASE_URL=postgresql+psycopg2://twin_worker@db:5432/twin
python -m PE.twin.ingest_m3 /path/.../ingest-bundle.json
python -m PE.twin.ingest_m3 /path/.../ingest-bundle.json --verify-only

# 3 independent disposable databases (throwaway cluster; never a live database)
.ci-work/venvs/twin/bin/python dev/bench/m3_ingest_bench.py /path/.../ingest-bundle.json --out RESULT.json --runs 5
#   --compat-v2: the same bundle as format 2 (like-for-like with the 38915db ingester)

# tests (offline, synthetic fixtures)
cd dev && python3 -m unittest discover -s m3qa/tests -t .
ci/test-backend.sh twin            # the m3qa tests, the M3 input downloader's network-policy tests, then the twin suite incl. the M3 ingestion tests
```

Order for a fresh remediation: `build-extents` → `fetch-licences` → `acquire-soilgrids` → `verify-soilgrids` →
`recrop-chirps` → `remediate-manifest` → `build-slope` → `validate` → ingestion. Every command is idempotent or
resumable; network commands keep incremental records and skip what is already recorded with a matching SHA-256.

## Acceptance rules applied (owner decisions, M3 final remediation brief §3–§4)

| Topic | Rule | Where |
|---|---|---|
| Boundaries | geoBoundaries operational baseline + identifiers; OCHA COD-AB cross-check; both kept; ADR-0012 union policy for extents; no legal-authority claim | `boundaries.authority` (approved limitation `boundary_authority_adr0012`) |
| Buffer | \|ground distance − 2000 m\| ≤ 1.0 m at every sample (250 m spacing, every ring, 8 directions, edges densified ≤ 0.0005°, exact per-sample geodesic) | `extents.buffer.*` (threshold `buffer_tolerance_1m`) |
| SoilGrids NoData | no threshold; the provider's mask is the reference: a target NoData cell must be NoData in the provider grid (else FAIL); unverifiable output → NOT_VERIFIED; zeros are values | `rasters.soilgrids_2_native.nodata` + `verify-soilgrids` record; per-layer shares and missing-cell regions in `sections.rasters.soilgrids_2.nodata_breakdown` |
| DEM | GLO-30 DSM for regional use; provider accuracy reported as provider-reported; vertical accuracy NOT independently verified (approved limitation) | `rasters.copernicus_dem_glo30_public.*` |
| CHIRPS | re-cropped (94 × 98 cells) so all three corrected extents are covered 100 %; overlap with the original crops bit-identical; 550 continuous months | `rasters.chirps_v3_monthly_m3_extent.*`, `inventory.chirps_v3_monthly_m3_extent_v2.*` |
| HydroRIVERS | attribution never reassigned; catchments 1120044500, 1120047610, 1122079580, 1122080990 have no attributed reach (approved limitation); crossings by other basins' reaches recorded separately | `hydrology.hydrorivers.omissions.*`; DB `hydro_catchment_river_status` |
| Licences | INTERNAL readiness = provider terms documented + owner's internal-engineering authorisation; EXTERNAL distribution is always PENDING LEGAL REVIEW and never part of the technical decision | `licence.*`; `sections.distribution_clearance`; `meta.external_distribution` |

The technical decision is `ACCEPTED` (every gate PASS), `ACCEPTED_WITH_LIMITATIONS` (only owner-approved
limitations) or `INCOMPLETE`.

## Database integration (twin schema 5)

Migration `0005_m3_integration.sql` adds, all append-only and guarded, written by `twin_worker` and read by
`twin_api`:

- `hydro_river`;
- `hydro_catchment_river_status`;
- `raster_asset`;
- the stored `admin_boundary_version.geodesic_area_m2`;
- the licensing states on `data_source`.

`twin/ingest_m3.py` accepts format-3 bundles (format 2 still accepted with the same rules). It writes in
**set-based batches** inside one transaction, after the readiness gate. Verification checks (`VERIFY`) include:

- no accepted record from an unaccepted layer;
- no limitation accepted without owner approval;
- no "unattributed" status for a catchment that has an attributed reach;
- every raster asset in the hashed inputs.

## Outputs of `validate` (`--out`)

| File | Content |
|---|---|
| `acceptance.json` | `meta` (decision, gates with dependencies and approvals, versions, methods), `summary`, `checks[]`, `sections` (per-dataset and per-county measurements, the SoilGrids completeness matrix, catchment associations, slope per county), `errors` |
| `acceptance.md` | the same, human-readable |
| `ingest-bundle.json` | input of `twin.ingest_m3` (format `pe-m3-ingest-bundle/3`; format 2 is still accepted): boundaries (both sources), crosswalk, corrected extents, union-policy catchments, layer gates (inventory + technical + licence + dependencies) with approval references, hashed files (inputs and derived products), coverage; authenticated by its own SHA-256 |
| `stac/` | static STAC 1.0 catalogue of the acquired rasters (the derived rasters have theirs in the derived area) |
| `performance.json` | per-phase seconds and peak RSS, per-dataset bytes read, hashing throughput, environment |

## Reading a check

Each check records `id`, `requirement`, `threshold`, **`authority`** (`APPROVED` — 05 / 07 / ADRs / M3 brief;
`PRODUCT` — a documented property of the source; `PROPOSED` — the specification is silent, **not** approved;
`INFORMATIONAL` — measured, no pass/fail), `measured`, `status`, `scope`, `method`, and for limitations
`approval_id` / `approval_ref`.

`status` is `PASS`, `PASS_WITH_LIMITATIONS`, `FAIL`, `NOT_VERIFIED` or `BLOCKED`. **A `PASS_WITH_LIMITATIONS`
stands only with an explicit owner approval** (`owner-decisions.json`); without it the check is reported
`NOT_VERIFIED` ("AWAITING OWNER APPROVAL"). The committed register holds the owner's six approvals of 2026-11-24
(`boundary_authority_adr0012`, `buffer_tolerance_1m`, `soilgrids_provider_mask_policy`,
`dem_vertical_accuracy_not_obtainable`, `hydrorivers_unattributed_catchments`, `internal_engineering_use_authorized`),
transcribed from the owner's decisions; the tooling only reads the register and never adds an approval.

A **gate** takes the worst status of its own checks and of the gates it depends on (extents depend on boundaries
and hydrobasins; slope on the DEM and the extents). The **decision** is `ACCEPTED` only when every gate is PASS or
an owner-approved PASS_WITH_LIMITATIONS; otherwise `INCOMPLETE`. A missing piece of evidence is never PASS.

**Failures and the decision (`meta.check_accounting`).** `summary` counts every check by status, whether or not a gate
reads it, so an accepted run can still show `FAIL: n`. The relation is stated explicitly, by check id, in
`meta.check_accounting`, in `acceptance.md` and on the console line `not passing, by relation to the decision`:

- **gating** — read by a mandatory gate: any FAIL / NOT_VERIFIED / BLOCKED here makes its gate, and the decision, fail;
- **non-gating** — only `historical.rasters.soilgrids_2.*`: the superseded WCS SoilGrids subsets, measured so their
  defect stays on record (09 §F.1: "recorded but gate nothing"). Their status is never changed — a FAIL stays a FAIL;
- **uncovered** — under no gate and not in that documented namespace. An uncovered check that does not pass makes the
  decision `INCOMPLETE`: the gate table can never conceal a failure. A new exemption is an owner decision, not a code default.

**CRS.** The CRS of every raster is read from the file and verified; zone geometries are laid on a raster only with
both CRSs stated and equal (`geo.mask_for_window(..., geom_srs=…)`), after an explicit transformation where they
differ. A raster or boundary layer with no CRS, an unreadable CRS or an unexpected CRS raises `geo.CRSError` (the
phase is `BLOCKED`) or fails its grid check — a CRS is never assumed.

## Methods

- **Pixels in a zone.** Pixel centre inside the polygon (GDAL rasterisation `ALL_TOUCHED=FALSE`, raster CRS). Zones:
  each target county per boundary source, and its **corrected** processing extent.
- **Coverage.** area(zone ∩ footprint) / area(zone) in EPSG:6933.
- **Ground distance.** Each sample's distance is measured in an azimuthal-equidistant CRS centred on that sample, so
  the radial distance is the geodesic distance (agrees with Vincenty to < 0.1 mm); boundary edges are densified in
  lon/lat first. EPSG:6933 is never used for distances.
- **Processing extents.** ADR-0012 union policy: geoBoundaries ∪ OCHA county ∪ the Level-12 upstream closure of the
  basins intersecting either; buffered 2 km in a local AEQD CRS (128 segments / quadrant).
- **SoilGrids.** Native IGH lattice windows copied with integer source windows from ISRIC's VRTs (no resampling),
  verified cell-for-cell; NoData, data type and version as declared by each source VRT; units and the uncertainty
  definition from the ISRIC FAQ (stored as evidence).
- **Slope.** Copernicus DSM mosaic → EPSG:32737 30 m (bilinear, exact transform) → Horn (1981) degrees; edge and
  NoData-neighbour cells NoData; labelled as a surface-model slope.
- **DEM.** Zero is valid elevation, never NoData.

## Limitations and recovery

- **Interrupted run.** `acquire-soilgrids` resumes from its acquisition record; the others are rerun.
- **A source becomes unavailable.** Its phase is `BLOCKED` and the decision `INCOMPLETE`.
- **Performance figures** depend on the page cache and on concurrent load (record `/proc/loadavg`).
- **Not checked:** DEM vertical accuracy (no benchmarks — owner-approved limitation).
- **Concurrency:** `validate` runs its independent phase chains (inventory, rasters, hydrology → extents, slope) in
  threads of one process; PROJ objects are per thread; checks are sorted by id, so the report does not depend on
  scheduling. `build-slope` writes uncompressed intermediates (the final COGs are encoded from pixel values, so they
  are byte-identical); counties run sequentially by default (`PE_M3_SLOPE_WORKERS` > 1 measured slower).
