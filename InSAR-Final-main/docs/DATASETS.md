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
unknown classifications or layers, a `synthetic` layer that records no limitation (it must disclose
that it is generated), a `synthetic` or `unavailable` layer carrying measurement lineage (`inputs`,
`config_id` — only a measured layer may), and an AOI entry without the disclosure *"an absence of
concerning observations is not evidence that a building is safe"* (`provenance.NO_SAFETY_CLAIM`;
both producers write it).

The rows must then **agree** with the manifest — and contradict nothing it says
(`datasets._evidence_checks`, one set of grouped scans per relation, `_row_checks`):

| Evidence | Rejected |
|---|---|
| footprints | declared synthetic but a row says otherwise; external without the declared `source_code` or with a row lacking its source id |
| displacement time series | `unavailable` but any finite `displacement_mm` or `trend_displacement_mm`; declared (measured / synthetic) but no finite displacement at all |
| velocity | `unavailable` but any finite velocity, or any building with a velocity uncertainty (σ); declared but no finite value; an **unmeasured** building (σ NULL) carrying velocity values; a building with σ but no velocity value |
| horizontal drift | `unavailable` but any finite east-west value or any building with a drift σ; `measured` but no finite value; a building claiming `decomposed_2look` while drift is not `measured` |
| coherence (time series) | `unavailable` but any finite value; declared but no finite value; a finite value outside [0, 1]; measured velocity on a row without coherence (a velocity is only measured on a coherent pixel) |
| packed per-epoch coherence (`coh_series`) | NULL blob; blobs of different lengths; a length that is not whole float32 epochs; epochs ≠ the AOI's observation dates; Parquet metadata `n_epochs` ≠ the blobs; more than one series per building; a series for an unknown building; ±inf or a finite value outside [0, 1]; `coherence` `unavailable` but any sample > 0 (0 and NaN are the "no sample" sentinels the join writes) |
| grids and records | a duplicate (building, date) or (building, period); a time series that is not exactly one row per building per observation date (the bundle's dense matrix — checked per building by row count and the sum of 64-bit hashes of its dates against the AOI's date set: more rows, or as many with a different sum, repeat a date; fewer miss one); ±inf anywhere in the time series (a missing observation is NaN) |
| no measurement is no safety | an unmeasured building (σ NULL) classified STABLE |

**Partial observations are legitimate**: buildings without a coherent pixel — NaN series, NULL σ,
INDETERMINATE — are accepted in synthetic and in measured AOIs (`tests/test_evidence_validation.py`).
**Legacy exceptions**: none is needed for the rows — every generation the producers write passes.
The one documented legacy difference is filesystem protection (§11): generations finalized before
directories were sealed still validate, and activating one seals it.

## 2. Manifest (`generations/<id>/manifest.json`, schema_version 1)

```text
generation_id, created_at, finalized_at, producer {tool, …}, totals {buildings, time_series, environmental, coh_series}
artifacts[]   {path, sha256, bytes}   — every file of the generation except the manifest and the
                                        .candidate / .failed markers (hidden files and DuckDB WAL
                                        files included: anything a reader could load is listed)
validation    {parquet, database, provenance, evidence: passed; checksums: recorded}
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
  active.json          {generation_id, manifest_sha256, previous_generation_id, published_at, txn}
  publications.log     append-only audit: `commit` per activation / rollback, `aborted`, `rejected`
  .publication.intent  write-ahead record of the one publication in progress (§10)
  .dataset.lock        flock: one publisher / recoverer at a time (a second gets PublishConflict)
```

* **Candidate.** Writers (`seed_synthetic`, `join_insar`) write partitions into a new generation
  directory marked `.candidate`. Carried-over AOIs are copied byte for byte from the active one
  (and made writable: the copies, never the originals).
* **Finalize** (`Candidate.finalize_timed`). Registry (its `footprint_source` = what the rows are) →
  Parquet validation (footers only: schemas, types, exactly one non-empty data file and nothing else
  per table and AOI, rows of the partition's own AOI, registry ↔ partitions) → Parquet sealed and
  hashed (SHA-256, worker threads, while →) DuckDB build (views over THIS generation's parquet +
  table `dataset_generation`) → database and evidence validation on a **fresh read-only attachment
  of the persisted file**: identity, view catalog, registry, per-AOI counts (cross-checked against
  the Parquet footers), unique ids, valid non-empty footprints, no orphan rows, §1 evidence →
  provenance entries → manifest (fsynced) → **verification from disk**: the manifest as written,
  every artifact re-hashed against it (the database checks ran between the two hashes, so on
  exactly these bytes), the artifact listing, the Parquet footers → sealed, marker removed.
  Any failure marks the directory `.failed`; it can never be activated.
* **Immutable.** A finalized generation is never modified or moved (its DuckDB embeds absolute
  paths); its files are 0444 and its directories 0555 (§11), and `Candidate` refuses to write into
  or mark anything that is not a candidate. Generations are never deleted automatically: the
  current and every previous one stay available (retention is a manual operator decision; delete
  only generations that are neither active nor `previous_generation_id`).
* **Activate** — the one publication boundary, a recoverable protocol (§10). Under the lock:
  recover any interrupted publication, validate (unless just validated), seal, write the intent,
  replace the pointer atomically, commit the audit record, clear the intent. Readers resolve exactly
  one generation from `active.json`, and it pins the manifest's SHA-256. Activating the active
  generation is a no-op.
* **Rollback** re-activates `previous_generation_id` through the same protocol (validated again,
  nothing rebuilt).

Platform notes: atomicity relies on POSIX `rename(2)`; durability on `fsync` of the file and the
directory (best effort where a filesystem refuses directory fsync, e.g. some network mounts). The
lock is advisory `flock` (local filesystems; not reliable over NFS). Measured on WSL2 ext4.

## 4. Commands

```bash
cd InSAR-Final-main/backend
python -m scripts.datasets status            # active generation, full validation, audit, protection; exit 1 if invalid
python -m scripts.datasets list              # every generation: finalized / candidate / failed, active, previous
python -m scripts.datasets validate <id>     # "…: valid" or ERROR + every problem, exit 1
python -m scripts.datasets activate <id>     # "[datasets] ACTIVE generation: <id> (previous: …)"
python -m scripts.datasets rollback
python -m scripts.datasets recover           # resolve an interrupted publication (idempotent; §10)
python -m scripts.datasets audit             # pointer ↔ publications.log consistency; exit 1 if not
python -m scripts.datasets seal <id>         # tighten permissions of a generation finalized before sealing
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

At startup `app/main.py` reads the pointer once and checks the manifest bytes against the pointer's
SHA-256. It then **forks a validator** — `validate_generation` of that generation from disk
(checksums of every artifact, Parquet, database identity and rows, §1 evidence) on its own
short-lived DuckDB instance — while the server process opens the generation's DuckDB read-only,
checks its identity (generation id, views over this generation's parquet/, registry = the manifest's
AOIs) and precomputes every bundle. **Nothing is served until the validator reports success**; a
failure, a crashed validator or a timeout (`INSAR_STARTUP_VALIDATION_TIMEOUT_S`, default 1800) refuses
to start, and the bundles built meanwhile are discarded. The validator's memory dies with it, so the
serving process holds none of it (`INSAR_STARTUP_VALIDATION=inprocess` validates in-process instead,
where `fork` is unavailable or unwanted). Bundles carry `dataset.generation_id` and layer
classifications in their header and `X-Dataset-Generation` in the response; ETags therefore change
with the generation. An invalid active generation is a startup failure (fail closed); production
refuses to start without one.

`GET /health/dataset` (and `dataset` in `GET /health`): `loaded_generation_id`,
`database_generation_id`, `manifest_generation_id`, `cache_generation_id`, `manifest_valid`,
`active_generation_id` (read now), `serving_active_generation`, `restart_required`, `data_ready`,
per-AOI provenance, `publication_pending` (an interrupted publication awaits `recover`; checked on
each call) and `audit_at_startup` (§10 audit verification, reported, not enforced: the pointer is
atomic and the generation it names was just validated). 200 when serving a validated generation (also when stale: it keeps serving, and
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

## 9. Performance architecture (dev/bench/RESULTS.md, InSAR dataset milestone)

* **No DuckDB extension to build or validate.** Since DuckDB 1.5, `GEOMETRY`, `ST_GeomFromWKB` and
  `ST_AsWKB` are core: the views bind without `spatial`, and footprint validity is checked with
  shapely (GEOS — the library DuckDB's spatial uses) on the WKB the `buildings` view yields; one
  implementation for every path. Loading `spatial` costs ~130 ms per DuckDB instance — the original
  `build_duckdb`'s main cost, and three times per finalize before this milestone. Only the API's
  serving connection loads it (ST_AsGeoJSON, ST_Intersects). Bundles built from a database created
  with or without the extension are byte-identical (checked). DuckDB < 1.5 falls back to loading it.
* **One engine per finalize**: an in-memory DuckDB attaches the generation's file read-write to
  build it and read-only to validate it — the validation still reads the persisted file.
* **Each check runs once, concurrently**: per relation one grouped scan (buildings, time-series grid,
  time-series values, environment, coherence), plus the footprint and packed-coherence passes, on
  cursors of one database (DuckDB releases the GIL). Before: every database check twice per
  finalize (manifest stage + full re-validation). Hashing overlaps the build and the checks.
* **Measured at scale** (dev/bench/RESULTS.md): the footprint validity pass is the longest check
  from ~50× up (creating shapely geometries holds the GIL, so it does not parallelize; ~0.8 s per
  310 k footprints). It runs concurrently with the other checks. Next step: validate only partitions
  whose checksums differ from an already validated generation (carried-over AOIs are byte-identical).
* **API**: validation in a forked child (§5); bundles built column-wise (Arrow → numpy, rings from WKB
  with shapely) instead of a Python loop per building — byte-identical to the previous builder
  (`tests/test_bundle_equivalence.py`, which keeps that builder as the reference).

| Setting | Default | Effect |
|---|---|---|
| `INSAR_VALIDATION_THREADS` | min(8, CPUs) | worker threads of finalize / stand-alone validation |
| `INSAR_STARTUP_VALIDATION` | `fork` | `inprocess` validates inside the server process |
| `INSAR_STARTUP_VALIDATION_THREADS` | 2 | DuckDB + worker threads of the startup validator |
| `INSAR_STARTUP_VALIDATION_TIMEOUT_S` | 1800 | refuse to start when validation takes longer |
| `INSAR_BUNDLE_THREADS` | 1 | >1 builds AOI bundles concurrently (faster start, higher peak RSS) |
| `INSAR_DUCKDB_THREADS` | DuckDB default | threads per query of the serving connection |
| `INSAR_DUCKDB_TEMP_DIR` | `$TMPDIR/insar-duckdb-<uid>` | DuckDB spill directory — never inside a (read-only) generation |

## 10. Publication state machine and recovery

`activate` (also behind `rollback`, `seed_synthetic --publish`, `join_insar --publish`), under the
exclusive lock:

```text
 IDLE ──recover──▶ (no intent) ──validate──▶ seal ──▶ INTENT ──▶ POINTER ──▶ COMMITTED ──▶ IDLE
                                    │ fails           durable      replaced     log line     intent
                                    ▼                 .publication  (os.replace, fsynced     removed
                               `rejected` record       .intent       dir fsync)
```

1. **intent** — `.publication.intent` {txn, action, target, manifest SHA-256, previous pointer},
   created exclusively, written, fsynced, directory fsynced. Fails → nothing changed, no intent.
2. **pointer** — `active.json.tmp-<pid>` (now carrying `txn`) fsynced, `os.replace`d over
   `active.json`, directory fsynced. Fails before the replace → `aborted` record, intent cleared,
   previous generation active. The replace done but the directory sync failing → the previous pointer
   is restored and the abort recorded; if even that fails, the intent stays (`PublicationIncomplete`).
3. **commit** — `{…pointer, event: "commit", action}` appended to `publications.log` and fsynced.
   Fails before the line reached the log (ENOSPC, EIO) → the previous pointer is restored, the abort
   recorded (or left to recovery if the log is still unwritable), `PublicationFailed`: **an active
   generation never lacks its audit record**. The line written but its fsync failed → durability
   unknown: the new pointer and the intent stay (`PublicationIncomplete`); recovery finds or writes
   the commit — never a second one.
4. **clear** — intent removed. Fails → harmless: recovery removes it without writing anything.

**Recovery** (`recover`; first step of every activation; `python -m scripts.datasets recover`) reads
the intent and lets the POINTER decide: it names the intent's txn → the publication happened → a
`commit` (`recovered: true`) is appended unless the log already holds one; otherwise it did not
happen or was undone → an `aborted` record, unless one exists. Then the intent is removed. A torn
intent (crash while writing it, before its fsync) was never acted on → aborted. A torn last log line
(crash mid-append) is ignored by readers and terminated before the next append. Recovery is
idempotent: re-running it, or crashing inside it and running it again, writes at most one resolution
per txn. `verify_audit` (status, audit, API startup) checks that every txn has at most one
resolution and that the pointer equals the last commit (or is the pending intent's).

Guarantees and their limits: the pointer replacement is atomic (POSIX `rename`); the pointer and the
audit log are two files, so they are **not** one transaction — the intent makes their combination
recoverable to exactly one of {previous generation, no record of the attempt beyond `aborted`} or
{new generation, exactly one `commit`}. Durability assumes `fsync` (file and directory) is honest;
filesystems that refuse directory fsync (some network mounts) are best effort. Failure injection at
every stage: `tests/test_publication_recovery.py` (crash = process death, and handled I/O errors).
Pointers and log lines written before this protocol (no `txn`, no `event`) are read as committed.

## 11. Protection of finalized generations — the boundary

| Mechanism | Protects against | Does NOT protect against |
|---|---|---|
| Permissions: files 0444, directories 0555 (set by finalize; by activate / `seal` for older generations) | accidental writes, renames, deletions, additions by non-root processes and by ordinary write paths (`Candidate` also refuses non-candidates explicitly) | root (permissions do not apply); the owner, who can chmod back |
| SHA-256 of every artifact in the manifest, verified by finalize, activate (unless just finalized), `status`, `validate` and every API start | any modification of an artifact's bytes, added / removed / renamed files (hidden and WAL files included), a database copied from another generation | someone who can ALSO rewrite the manifest |
| Pointer pins the manifest's SHA-256; the audit log records it per publication | a rewritten manifest of the active generation (refused at API start, `status`) | someone who can also rewrite `active.json` (and the log): the same OS user can |

So this is **accidental-modification protection plus tamper DETECTION against anyone who cannot
write the data directory's pointer** — not strong immutability. Strong guarantees need a trust
anchor outside the writable data directory, e.g. signed manifests with a key the serving host does
not hold, append-only / object-lock storage (WORM), or `chattr +i` (root), plus shipping
`publications.log` off-host. None of these exists here (recommended next step).
