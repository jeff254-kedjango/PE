# Datasets: provenance, generations, activation, readiness

The single reference for what the InSAR app serves and how a dataset becomes served. Code:
`backend/scripts/provenance.py` (model), `backend/scripts/datasets.py` (lifecycle + CLI),
`backend/scripts/check_coverage.py` (readiness), `backend/app/main.py` (loading).

> An InSAR observation is not a structural-safety certificate, and an absence of concerning
> deformation observations is not proof that a building is safe. Every manifest says so.

## 1. Provenance model

Each AOI of a generation classifies **every layer**:

| Layer | Allowed classifications |
|---|---|
| `footprints` (geometry) | `external` (Google Open Buildings / OpenStreetMap, with `source_code` + ids in every row), `synthetic` |
| `building_heights` | `external`, `derived` (floor count × 3 m, imputed), `synthetic`, `unavailable` |
| `environment_static` (soil, riparian / shoreline distance) | `external`, `derived`, `synthetic`, `unavailable` |
| `environmental_index` (per-period anomalies, composite risk) | `external`, `derived`, `synthetic`, `unavailable` |
| `velocity`, `displacement_time_series`, `coherence` | `measured` (hashed MintPy inputs, config id, acquisition range), `synthetic`, `unavailable` — all three together |
| `horizontal_drift` (east-west) | `measured` only for a validated ASC+DESC decomposition; **`unavailable` for single-look** (never filled in); `synthetic` in demo data |
| `derived_indicators` (risk scores, blocks) | `derived` |

The AOI status — the `insar` / `partial` / `synthetic` interface the bundle header
(`data_provenance`) and the sidebar have always used — is **derived**, never written by a tool:

* `insar`: footprints `external` AND velocity, displacement and coherence `measured`;
* `partial`: footprints `external`, deformation not measured;
* `synthetic`: anything else, including missing, unreadable or contradictory provenance.

Validation refuses an entry whose status contradicts its layers, a `measured` layer without hashed
input lineage, mixed measured / synthetic deformation, measured deformation on non-external
footprints, measured drift without both flight directions, any drift value on a single-look stack,
unknown classifications or layers. The database rows must then **agree**: declared synthetic
footprints are `footprint_source='synthetic'` in every row; external ones carry the declared source
and a non-null id in every row; `unavailable` drift means no finite `velocity_horizontal_ew_mm_yr`.

## 2. Manifest (`generations/<id>/manifest.json`, schema_version 1)

```text
generation_id, created_at, finalized_at, producer {tool, …}, totals {buildings, time_series, environmental, coh_series}
artifacts[]   {path, sha256, bytes}   — every file of the generation except the manifest
validation    {parquet, database, provenance: passed; checksums: recorded}
aois.<code>   aoi_code, generation_id, producer (seed_synthetic | join_insar | legacy-adopt), status,
              processing_mode {configured, processed: none|single_look|decomposition},
              flight_directions[], acquisition_range, reference {lon, lat, method, note},
              footprint_source_configured, counts {…}, limitations[], carried_from?,
              layers.<name> {classification, source, source_code?, source_id, method, config_id?,
                             inputs[] {path, sha256, bytes}, date_range?, quality?, record_count,
                             generation_id, limitations[]}
```

The publication timestamp lives in the pointer (`active.json` → `published_at`) and in
`publications.log`, because a manifest is immutable once written and one generation can be
published more than once (rollback).

## 3. Generations and activation

```text
backend/data/
  generations/<gen-YYYYMMDDTHHMMSSffffffZ-xxxxxx>/   parquet/  demo.duckdb  manifest.json
  active.json         {generation_id, manifest_sha256, previous_generation_id, published_at}
  publications.log    append-only, one JSON line per activation / rollback
  .dataset.lock       flock: one publisher at a time (a second gets PublishConflict)
```

* **Candidate.** Writers (`seed_synthetic`, `join_insar`) write partitions into a new generation
  directory marked `.candidate`. Carried-over AOIs are copied byte for byte from the active one.
* **Finalize.** Registry (its `footprint_source` = what the rows are) → Parquet validation (schemas,
  types, one non-empty file per table and AOI, registry ↔ partitions) → DuckDB build (views over
  THIS generation's parquet + table `dataset_generation`) → database validation (views, per-AOI
  counts, unique ids, valid non-empty geometries, no orphan rows) → manifest with SHA-256 of every
  artifact (fsynced) → files made read-only → marker removed → **full re-validation from disk**.
  Any failure marks the directory `.failed`; it can never be activated.
* **Immutable.** A finalized generation is never modified or moved (its DuckDB embeds absolute
  paths). Generations are never deleted automatically: the current and every previous one stay
  available (retention is a manual operator decision; delete only generations that are neither
  active nor `previous_generation_id`).
* **Activate** — the one atomic boundary. Under the lock: validate (unless just validated), write
  `active.json.tmp-<pid>`, fsync, `os.replace` over `active.json`, fsync the directory, log. Readers
  resolve exactly one generation from that file, and it pins the manifest's SHA-256. Activating the
  active generation is a no-op. A crash before the rename leaves the old pointer intact (a stale
  `.tmp-*` is ignored and removed by the next publication).
* **Rollback** re-activates `previous_generation_id` (validated again, nothing rebuilt).

Platform notes: atomicity relies on POSIX `rename(2)`; durability on `fsync` of the file and the
directory (best effort where a filesystem refuses directory fsync, e.g. some network mounts). The
lock is advisory `flock` (local filesystems; not reliable over NFS). Measured on WSL2 ext4.

## 4. Commands

```bash
cd InSAR-Final-main/backend
python -m scripts.datasets status            # active generation, full validation, per-AOI layers; exit 1 if invalid
python -m scripts.datasets list              # every generation: finalized / candidate / failed, active, previous
python -m scripts.datasets validate <id>     # "…: valid" or ERROR + every problem, exit 1
python -m scripts.datasets activate <id>     # "[datasets] ACTIVE generation: <id> (previous: …)"
python -m scripts.datasets rollback
python -m scripts.datasets adopt-legacy --activate   # one time: wrap unversioned data/parquet (read only)

python -m scripts.seed_synthetic [--aoi X …]          # candidate only; prints how to activate it
python -m scripts.seed_synthetic --publish            # candidate, validated, activated
python -m scripts.seed_synthetic --aoi huruma --replace-measured --publish   # explicit, logged override

python -m scripts.join_insar --aoi huruma --track ASCENDING/57                         # partitions only: never publishable
python -m scripts.join_insar --aoi huruma --track ASCENDING/57 --rebuild-db            # validated candidate, NOT active
python -m scripts.join_insar --aoi huruma --track ASCENDING/57 --rebuild-db --publish  # …and activated

python -m scripts.check_coverage --aoi huruma --aoi mombasa --require ready-for-mintpy
```

Every failure exits nonzero with the reason (e.g. `ERROR: generation gen-… invalid: checksum
mismatch: parquet/subsidence/aoi=huruma/data.parquet`) and leaves `active.json` unchanged.

**Synthetic seeding** never replaces an AOI whose active data contain a `measured` layer: that AOI
is carried over unchanged (`SKIP: … holds MEASURED InSAR …`). `--replace-measured` (alias `--force`)
does it explicitly, logs a WARNING naming the AOIs and the generation, and records it in the
manifest; rollback restores the measured generation. There is no fallback from missing real data
to synthetic values.

**Pipeline.** `insar.refresh_aoi` / `insar.rebuild_from_sbas` end in a validated candidate (new
satellite data is reviewed and activated by an operator). The flag-triggered rebuild
(`insar.rebuild_aoi`) publishes, after validation, because it re-scores data already published.

## 5. The API and restarts

At startup `app/main.py` reads the pointer once, validates that generation (manifest, checksums,
database ↔ manifest ↔ pointer ids, row evidence), opens its DuckDB read-only and precomputes every
bundle from it. Bundles carry `dataset.generation_id` and layer classifications in their header and
`X-Dataset-Generation` in the response; ETags therefore change with the generation. An invalid
active generation is a startup failure (fail closed); production refuses to start without one.

`GET /health/dataset` (and `dataset` in `GET /health`): `loaded_generation_id`,
`database_generation_id`, `manifest_generation_id`, `cache_generation_id`, `manifest_valid`,
`active_generation_id` (read now), `serving_active_generation`, `restart_required`, `data_ready`,
per-AOI provenance. 200 when serving a validated generation (also when stale: it keeps serving, and
reports, what it loaded); 503 in unversioned mode. **After every activation, restart the API**;
until then `restart_required` is true. Unversioned mode (a legacy `data/demo.duckdb` with no
pointer, or an explicit `DB_PATH` in fixtures) labels every AOI synthetic and is never "ready".

## 6. Processing modes and readiness

| AOI | Configured mode | Tracks |
|---|---|---|
| huruma | single_look | ASCENDING 57 |
| mombasa | single_look | ASCENDING 159 |
| kileleshwa, kilimani | decomposition | ASCENDING 57 + DESCENDING 79 |
| south_c | single_look | ASCENDING 57 |

Evidence: `hyp3_pipeline.DEFAULT_TRACKS`, `mintpy_run.py` ("kileleshwa/kilimani carry both A57 and
D79"), `join_insar._find_desc_run_dir` ("ascending-only (huruma, south_c, mombasa)"), PLAN.md phase 4
(ascending-only Huruma). The mode a generation actually processed is recorded in its manifest; a
decomposition AOI joined from one track is published `single_look` with that limitation.

`check_coverage` stages: not-downloaded → downloaded-incomplete → ready-for-mintpy →
mintpy-outputs-available → ready-for-join → joined-not-published → published-verified /
published-with-limitations; failed-validation for any existing but unusable artifact. Each stage
needs every required track's artifacts (pairs with all five GeoTIFF products, a connected network;
canonical MintPy run dirs with velocity / timeseries / coherence / geometry as valid HDF5; a
footprint input with rows, valid geometries and source ids). GACOS grids are reported for every
AOI and required only where `gacos_required=True` (none today: `mintpy_run` excludes dates without
a grid). Without `h5py` (not in the locked environment) only the HDF5 signature of MintPy products
is verified — reported as NOT VERIFIED. Minimum acquisition counts, coherence and σ thresholds are
not established for this project: measured values are reported, not gated.

## 7. Footprint sources (decision record)

| AOI | Authoritative source | Status |
|---|---|---|
| all five | Google Open Buildings (`open_buildings`) | configured, NOT VERIFIED (no footprint inputs in the repository) |

PLAN.md (the first roadmap) chose OpenStreetMap for Mombasa. The implementation that followed chose
Open Buildings for every AOI, consistently: the registry, Mombasa's narrative ("Footprints are
ML-derived (Google Open Buildings) for dense, uniform coverage"), `phenomena._real_buildings` which
refuses an open_buildings AOI without `open_buildings_id`, and `open_buildings_footprints.py` as the
production ingester. Git history holds one import commit, so no later evidence reverses it. The
registry is therefore kept; `osm_footprints.py` remains a fallback ingester. PLAN.md is annotated.

## 8. Current state and limitations

* The active generation (adopted from the legacy files) is **synthetic for all five AOIs**: every
  building row has `footprint_source='synthetic'` and no source id, and no `data/footprints/` exist —
  the legacy sidecar's `partial` (real footprints) was an overclaim, now recorded in each manifest.
  The sidebar consequently shows the synthetic-data notice.
* Real InSAR was once published (docs/Ref_One.md; `provenance_bak_20260605.json` says huruma
  `insar`), but its MintPy products and footprints are not in this repository: its lineage cannot be
  verified here, so nothing is claimed.
* Not verified here: `h5py`-level MintPy content checks; footprint sources; external
  environmental sources; MintPy reference-point attributes; behaviour on network filesystems.
