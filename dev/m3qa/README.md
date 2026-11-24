# dev/m3qa — M3 environmental and geographic foundation: validation and acceptance

`dev/m3qa` validates the acquired M3 inputs. It reads the data root and the work root and **never
modifies either**. It writes structured acceptance results and the inputs for database integration.

- Results and decision: `docs/insar-city-digital-twin/09-m3-environmental-acceptance.md`.
- Evidence: `dev/bench/results/m3/`.

## Environment

| Need | Version used | Notes |
|---|---|---|
| System Python with the GDAL bindings (`python3-gdal`) and numpy | Python 3.10.12, GDAL 3.4.1, PROJ 8.2.1, numpy 1.21.5 | No virtualenv and no new dependency. `ci/install-system-deps.sh` checks and installs `python3-gdal` |
| Disk | ~15 MB output | Archives are read through `/vsizip/`; nothing is extracted |
| Memory | peak ≈ 409 MiB measured (full real run) | Rasters are read in bounded row blocks |
| For database integration | the twin virtualenv (`ci/constraints/twin.txt`) and a twin database at schema version 3 | `python -m PE.twin.migrate apply` |

## Commands

```bash
# 1. validate (read-only; data root defaults to $PE_M3_DATA_ROOT or ~/.local/share/pe-m3-inputs,
#    work root to $PE_M3_WORK_ROOT or ~/.local/share/pe-m3-work)
PYTHONPATH=dev python3 -m m3qa validate --out /path/outside/the/data/root/m3-qa-YYYYMMDD
#    --skip-hashes   skip SHA-256 recomputation (those checks then report NOT_VERIFIED, never PASS)
#    exit status 0 = every mandatory gate passes (ACCEPTED), 1 = otherwise, 2 = usage

# 2. integrate into the twin database (runtime credential; schema version 3)
export TWIN_DATABASE_URL=postgresql+psycopg2://twin_worker@db:5432/twin
python -m PE.twin.ingest_m3 /path/.../m3-qa-YYYYMMDD/ingest-bundle.json
python -m PE.twin.ingest_m3 /path/.../ingest-bundle.json --verify-only

# 3. tests (offline, synthetic fixtures)
cd dev && python3 -m unittest discover -s m3qa/tests -t .
ci/test-backend.sh twin            # includes the m3qa tests and the twin M3 ingestion tests
```

## Outputs (`--out`)

| File | Content |
|---|---|
| `acceptance.json` | `meta` (decision, gates, versions, methods), `summary`, `checks[]`, `sections` (per-dataset and per-county measurements), `errors` |
| `acceptance.md` | the same, human-readable |
| `ingest-bundle.json` | input of `twin.ingest_m3`: boundaries (both sources), crosswalk, extents, selected catchments, layer provenance and gates, hashed files, coverage; authenticated by its own SHA-256 |
| `stac/` | static STAC 1.0 catalogue: one collection per raster dataset, one item per file (`file:checksum`, `proj:*`, `raster:bands`); hrefs are local `file://` URIs |
| `candidate_m3_processing_extents_level12_geodesic2km.geojson` | **proposed** corrected extents (geodesic 2 km), for review — not accepted |
| `performance.json` | per-phase seconds and peak RSS, per-dataset bytes read, hashing throughput, environment |

Running twice on the same data gives identical `acceptance.json` (apart from `generated_utc`) and an
identical `ingest-bundle.json`.

## Reading a check

Each check records:

- `id`, `requirement` and `threshold`;
- **`authority`**, one of:
  - `APPROVED` — 05 §6.4 / §6.5, 07, or the M3 brief;
  - `PRODUCT` — a documented property of the source;
  - `PROPOSED` — the specification is silent, and the target is **not** approved;
  - `INFORMATIONAL` — measured, no pass/fail;
- `measured`, `status`, `scope` and `method`.

`status` is one of `PASS`, `PASS_WITH_LIMITATIONS`, `FAIL`, `NOT_VERIFIED` or `BLOCKED` (a phase
could not run).

A **gate** takes the worst status of its checks; informational checks don't count. The **decision**
is:

| Decision | When |
|---|---|
| `ACCEPTED` | every gate PASS |
| `ACCEPTED_WITH_LIMITATIONS` | every gate PASS or PASS_WITH_LIMITATIONS |
| `BLOCKED` | any gate BLOCKED |
| `PARTIALLY_ACCEPTED` | otherwise, when some gates pass |
| `INCOMPLETE` | otherwise |

A missing piece of evidence is never PASS.

## Methods

- **Pixels in a zone.** A pixel belongs to a zone when its centre lies inside the polygon (GDAL
  rasterisation `ALL_TOUCHED=FALSE`, in the raster CRS). Zones are each target county per boundary
  source, plus its processing extent.
- **Coverage.** area(zone ∩ footprint) / area(zone) in EPSG:6933. Areas use EPSG:6933; distances use
  a local azimuthal-equidistant CRS. EPSG:6933 is never used for distances.
- **SoilGrids.** The custom IGH WKT is accepted without an EPSG code. Transformations use the
  equivalent `+proj=igh`, because PROJ 8 via GDAL 3.4 cannot instantiate the WKT1 form. Fill is
  inferred (pH 0 and bulk density 0) because the files declare no NoData.
- **DEM.** Zero is valid elevation, never NoData. Only non-finite values and the documented fill
  value count as NoData.
- **HydroBASINS.** The selection is reproduced independently: exact county intersection with
  area > 0, then recursive NEXT_DOWN reversal over the full Level-12 graph.

## Limitations and recovery

- **Read-only.** A failing check never repairs data or the manifest. Corrections go through the
  acquisition tooling, or a reviewed manifest annotation, and are then re-validated.
- **Interrupted run.** Nothing to recover: rerun into a new `--out`.
- **A source becomes unavailable.** Its phase is `BLOCKED` and the decision is `BLOCKED`. Restore the
  file, verified against its manifest SHA-256, and rerun.
- **Performance figures** in `performance.json` depend on the page cache; the first run after boot is
  slower.
- **Not checked:**
  - DEM vertical accuracy (no benchmarks).
  - Licence texts, which were not acquired.
  - Whether the WCS resampling of SoilGrids was nearest-neighbour or another method.
