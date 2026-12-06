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
validation    {parquet, database, provenance, evidence: passed; checksums: recorded;
               receipts: validation/receipts.json; incremental {mode, source_generation_id,
               checks_reused, checks_computed, policy_fingerprint}}   — receipts: §13
aois.<code>   aoi_code, generation_id, producer (seed_synthetic | join_insar | legacy-adopt), status,
              processing_mode {configured, processed: none|single_look|decomposition},
              flight_directions[], acquisition_range, reference {lon, lat, method, note},
              footprint_source_configured, counts {…}, limitations[], carried_from?,
              layers.<name> {classification, source, source_code?, source_id, method, config_id?,
                             inputs[] {path, sha256, bytes}, date_range?, quality?, record_count,
                             generation_id, limitations[]}
```

Since M7 (2026-12-04) every `measured` deformation layer's `quality` also records, per stack it came from,
`stacks[] {stack, orbit_direction, n_epochs, meets_min_epochs, first, last, max_interval_days, gaps_over_limit[],
gap_check}`, plus `min_epochs`, `max_gap_days`, `temporal_gap_check` and `external_validation` (§15). Validation
refuses a measured velocity that records no epoch count or fewer than 24 epochs for any stack.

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
python -m scripts.datasets validate <id>     # "…: valid (incremental: N checks reused, M scanned…)" or ERROR, exit 1
python -m scripts.datasets validate <id> --full   # no receipt reuse (§13)
python -m scripts.datasets receipts <id>     # why this generation's receipts would / would not be reused (§13.7)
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

python -m scripts.hyp3_pipeline process --aoi huruma --track ASCENDING/57 [--dry-run] [--from-stage verify]
                                             # clip → reproject → MintPy → pre-join gates → join: a validated candidate
                                             # (--track: required for a county tile; §16)
python -m scripts.quality report [--generation <id>] [--wards ADM3.zip::member] [--reference REF.json] --out q.json
python -m scripts.building_summaries export --out summaries.json     # keyed by wsp_id; unresolved / unobserved reported
python -m scripts.frame_plan fetch|plan|verify …                     # county frame plan (docs/COUNTY_FRAME_PLAN.md)
python -m scripts.county_pipeline init|status|run|join|retry …       # county stacks × tiles through the same chain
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
(checksums of every artifact, Parquet, database identity and rows, §1 evidence; per-AOI row
statistics reused from the generation's own pinned receipts where every input hashes to the bound
digest, §13) on its own
short-lived DuckDB instance, admitted within the memory budget (§12). By default the server waits
for it to finish — and for its memory to be gone — before it opens the generation's DuckDB
read-only, checks its identity (generation id, views over this generation's parquet/, registry = the
manifest's AOIs) and precomputes every bundle, returning freed heap to the OS after each AOI (Arrow
pool + glibc `malloc_trim`). The startup peak is thus the larger of validation and bundles, not their
sum (`INSAR_STARTUP_OVERLAP=1` overlaps them: faster, higher peak). **Nothing is served until the
validator reports success**; a failure, a crashed validator, a rejected admission or a timeout
(`INSAR_STARTUP_VALIDATION_TIMEOUT_S`, default 1800) refuses to start. Every byte of the validator is
inside the API's process tree, hence in every memory measurement of the API
(`INSAR_STARTUP_VALIDATION=inprocess` validates in the server process instead, where `fork` is
unavailable or unwanted). Bundles carry `dataset.generation_id` and layer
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

> **Correction, 2026-12-04 (M7).** The last sentence describes `check_coverage` only. A minimum
> acquisition count IS established and enforced elsewhere: **≥ 24 epochs per stack** (the join's
> existing floor, `scripts/_verify_prejoin.py`, now also `scripts/quality.py`, the manifest validator
> and the twin publication boundary — §15). The coherence floor (0.30) and the `trend_r2` / σ
> defensibility gate of the join (`scripts/postprocess.py`) are unchanged.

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

> **Corrections, 2026-12-04 (M7; audit items D1 and D2 — the text above is kept as the record of 2026-11).**
>
> * **D2 — the legacy sidecar.** `backend/data/provenance.json` labelled every AOI `partial` ("real
>   footprints, deformation not measured"). That was an overclaim for the data this repository holds:
>   its rows carry `footprint_source='synthetic'`, and the provenance contract (§1,
>   `provenance.derive_status`) derives `synthetic` for them. The sidecar now says `synthetic` for all
>   five AOIs — the status the layers support. It remains what it was: a legacy claim that only
>   `adopt-legacy` reads and never trusts (classification comes from the rows; a sidecar claiming
>   `insar` is refused). `partial` stays a valid derived status — external footprints with deformation
>   that is not measured — for a generation whose rows really are that.
>   `provenance_bak_20260605.json` is history and is unchanged.
> * **D1 — real versus synthetic.** "Real InSAR was once published … nothing is claimed" understates
>   one thing and must not be read as doubt about it: the real-data MVP WAS built and demonstrated
>   publicly (Kilimani, South C, Huruma, Kilindini Harbour), and `docs/Ref_One.md` records its
>   verification against the live database of that time. What cannot be done from this repository is
>   re-verify that generation's lineage, because its MintPy products and footprints are not committed.
>   So: the MVP capability is established; the dataset built here by default is synthetic and is
>   labelled synthetic; no synthetic generation is ever described as real; county-wide real processing
>   is NOT RUN — DEFERRED BY OWNER.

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
| `INSAR_VALIDATION_THREADS` | 2 | concurrent scans of a GROUPED validation plan (§12); per-AOI plans run one at a time |
| `INSAR_HASH_THREADS` | 2 | SHA-256 worker threads |
| `INSAR_VALIDATION_STREAM_ROWS` | 400,000 | above this many time-series rows, every scan runs per AOI (§12) |
| `INSAR_VALIDATION_GEOMETRY_BATCH` | 25,000 | footprints per shapely batch |
| `INSAR_MEMORY_BUDGET_MB` | detected | override the detected memory budget (§12) |
| `INSAR_MEMORY_RESERVE_FRACTION` | 0.20 | share of the budget never handed out (safety headroom) |
| `INSAR_MEMORY_RESERVE_MB` | 512 | absolute reserve for the API workers, the OS and unrelated work |
| `INSAR_ADMISSION_WAIT_S` | 300 | how long a validation waits for room before it is rejected |
| `INSAR_ADMISSION_DIR` | `$TMPDIR/insar-admission-<uid>` | host-wide reservation ledger |
| `INSAR_STARTUP_VALIDATION` | `fork` | `inprocess` validates inside the server process |
| `INSAR_STARTUP_VALIDATION_THREADS` | 2 | DuckDB + worker threads of the startup validator |
| `INSAR_STARTUP_VALIDATION_TIMEOUT_S` | 1800 | refuse to start when validation takes longer |
| `INSAR_BUNDLE_THREADS` | 1 | >1 builds AOI bundles concurrently (faster start, higher peak RSS) |
| `INSAR_STARTUP_OVERLAP` | 0 | 1 = build bundles while the validator runs (faster start, higher peak) |
| `INSAR_DUCKDB_THREADS` | 2 | DuckDB threads of the serving connection (0 = DuckDB default: one per hardware thread) |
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

## 12. Memory: validation plans, budget and admission

**Measured problem** (dev/bench/RESULTS.md, memory amendment): the first optimized implementation
(`aa139db`) ran every scan over the whole dataset, concurrently — its peak working memory grew with
the dataset (whole-workload PSS 1,053 MiB at 100× vs 348 MiB for `7d30e6f`).

**Validation plan** (`plan_validation`, from the Parquet footers, before any row is read). WHAT is
checked never changes; HOW:

| | grouped | per AOI |
|---|---|---|
| when | time series ≤ `INSAR_VALIDATION_STREAM_ROWS` | above it |
| each scan | one query over every AOI | the same SQL once per AOI (`WHERE aoi_code = $aoi`: DuckDB reads only that partition) |
| concurrency | ≤ `INSAR_VALIDATION_THREADS` scans | one scan at a time |
| memory follows | the dataset (small by definition) | the largest AOI |

Both plans: footprints in batches of `INSAR_VALIDATION_GEOMETRY_BATCH`, packed coherence 50,000 rows
at a time, ≤ 4 DuckDB threads, DuckDB's external file cache off (it kept every Parquet byte read in
memory), Arrow buffers returned between scans, the environmental and coherence orphan checks as
ANTI JOINs (a LEFT JOIN materialised every row first), `MemoryError` propagated as a resource failure
(never reported as a defect of the data). Identical results: `tests/test_memory_admission.py`
compares every statistic of both plans; every evidence and integrity test passes under either.

**Budget** (`memory_budget`): detected = `INSAR_MEMORY_BUDGET_MB`, else the cgroup v2 headroom
(memory.max − memory.current, capped by MemAvailable), else MemAvailable. Usable = detected ×
(1 − 0.20) − 512 MiB. The 20 % is never handed out (headroom during concurrent processing); the
512 MiB stands for the API's own workers (measured ~0.7 GiB for two 1× workers is ALREADY excluded
from MemAvailable while they run), the OS and unrelated workloads. Deployment assumption: one host
(or container) per data directory; on a shared host set `INSAR_MEMORY_BUDGET_MB` to the share.

**Admission** (`admitted`): every finalize and every validation (CLI, `activate`, API startup's
validator) reserves its plan's estimated working memory in a host-wide ledger (flock-ed JSON;
reservations of dead processes are pruned by pid + start time). Room → admitted. No room → it waits
(backpressure, `INSAR_ADMISSION_WAIT_S`), then `MemoryAdmissionRejected`: nothing is changed — a
rejected finalize leaves the candidate a CANDIDATE (retry later), a rejected `activate` keeps the
active generation, a rejected API start refuses to serve (fail closed) and an already running API
keeps serving. Running validations' memory is counted twice (MemAvailable and the ledger): the
policy errs towards waiting. The estimate = 96 MiB fixed + the largest single scan's working set
(bytes per row × the rows of one unit: time series 16, environment 72, footprints 384 per batch
row) × concurrent scans — calibrated in RESULTS.md against measured increments.

**Boundary of the guarantee**: admission bounds what InSAR validations start; it cannot stop other
processes from consuming memory meanwhile, and the estimate is a model checked against
measurements at 1×–100×, not a hard limit. DuckDB is not given a memory_limit: on the concurrent
plan at 50× a 256 / 512 MB limit left the peak unchanged, DuckDB's own memory accounting reports
~0 MB held after each scan, and lowering its allocator flush thresholds did not lower the per-AOI
peak at 100× — the retained memory is allocator retention, not DuckDB buffers.

## 13. Incremental validation: content-verified receipts

**Problem** (dev/bench/RESULTS.md, incremental milestone): the memory-bounded validator re-scans
every row of every partition on every finalize, stand-alone validation and API start — although a
new generation usually carries most partitions over byte for byte, and the API validates the same
generation again on every start. Profiled at 100×: the nine per-AOI row scans are ~97 % of
validation time (footprints 2.7 s, time-series values 1.6 s, time-series grid 1.5 s, environment
1.4 s, buildings 1.0 s, …); the generation-wide work (footers, AOI sets of the views, identity,
catalog, rules) is ~0.15 s; SHA-256 of every artifact ~1.1–1.8 s on two threads.

**Principle.** Nothing is checked less. What is reused is the exact *statistics* of a per-AOI check
— only when the bytes it would read are proven identical, in this run, to the bytes those
statistics were computed from, by a trusted generation, under the same validation policy. Every
rule (errors of the row checks, every evidence rule of §1, counts, totals) is re-evaluated from the
statistics on every validation, so a receipt is never a verdict.

### 13.1 Validation layers

| Layer | What | Every run? |
|---|---|---|
| 1 identity & integrity | size + SHA-256 of every artifact against the manifest (streamed, 1 MiB buffers, `INSAR_HASH_THREADS` threads, one job per file); the manifest against the pointer's pin (API, `status`) | **always** — receipts are consulted only after the current bytes are hashed |
| 2 per-AOI checks (receipt-able) | `buildings`, `geometry`, `ts_values`, `env`, `coh`, `packed` (artifact-local: one input file) and `ts`, `env_orphans`, `coh_orphans` (cross-artifact within ONE AOI: every input is bound) | scanned unless a receipt applies (13.3) |
| 3 generation-wide | manifest self-consistency (identity, artifact list, provenance entries, totals = Σ AOI counts); Parquet structure from footers (partitions = buildings partitions, one file each, schemas, `aoi_code` statistics = partition, rows > 0); `aoi_registry` ↔ partitions; DB identity (generation id, registry = AOIs) and catalog (views read this generation); AOI set of every view (a query over each view — implied,
and not repeated, only when every check scans every view over all AOIs at once, grouped, with
nothing reused: each such scan reports rows of AOIs outside the generation); DB counts ↔ Parquet footers; manifest counts ↔ DB; every evidence rule per AOI; provenance entries (finalize) | **always** |
| 4 publication & serving | pointer identity and pin, finalized state, audit / intent (§10), serving-connection identity | **always** (unchanged) |

**Why per-AOI statistics are an exact decomposition.** Each relation is hive-partitioned by
`aoi_code`; the partition value overrides the column (and Layer 3 checks that every file's own
`aoi_code` statistics equal its partition); `WHERE aoi_code = c` reads only partition `c`; every
join (time-series grid, orphans) is on `aoi_code` as well as `building_id`. So a check's statistics
for AOI `c` are a pure function of the bytes of its input partitions of `c`, the view SQL, the
check's SQL / code and the engine — no statistic pairs rows of two AOIs. The grouped plan and the
per-AOI plan already produce identical statistics (§12, tested); receipts add no new decomposition.
The generation-wide key is `(aoi_code, building_id)` (ids repeat across AOIs by design — the API
looks buildings up by both): per-partition uniqueness + one file per partition + partition = row
AOI ⇒ global uniqueness. Orphan checks are referential integrity *within* an AOI; there are no
cross-AOI references. Nothing approximate is used anywhere: every statistic is an exact count.

### 13.2 Receipts: schema and protection

`generations/<id>/validation/receipts.json` — an artifact like any other: listed in the manifest
with size and SHA-256, sealed 0444, verified by Layer 1, and therefore pinned through the manifest
by the pointer. Written by `finalize` (only for a passing candidate) BEFORE the manifest that lists
it.

```text
format "weespas-insar-validation-receipts", format_version 1, generation_id (THIS generation),
created_at, outcome "passed", policy {fingerprint, components}, accounting {…}, receipts[]:
  check, aoi, scope (artifact | aoi-cross-artifact), check_fingerprint,
  inputs[] {path (logical, relative to the generation), table, aoi, sha256, bytes, rows, schema_sha256},
  present (the scan returned a row for this AOI), stats {key: exact value}  — the check's statistics,
  origin {generation_id, computed_at}   where the statistics were computed (preserved on reuse),
  reused_from {generation_id, manifest_sha256} | null   the trusted generation they were taken from
```

A new generation always gets its own receipts, bound to the digests hashed in ITS finalize; reuse
copies statistics and origin, never finalization or publication (its manifest, `finalized_at`,
publication records are its own). Receipts hold no lineage chain (`origin` + `reused_from` only):
the store has one entry per (check, AOI) and stays the same size across generations.

**Policy fingerprint** (`validation_policy()`, cached per process, ~3–5 ms). Per check: SHA-256
over the check's SQL text (or the code digest of its Python implementation — bytecode, constants,
names and defaults, recursively, with the Python version; comments and formatting do not count, any
behavioural edit does), the code digests of the shared runner and normalisation code, the view SQL (`init_db.sql` minus INSTALL/LOAD), the expected Arrow schemas of
its input tables (`scripts/schemas.py`), the receipt format, `VALIDATION_RULES_VERSION`, the dataset
schema version, the nullable-statistics set, the toolchain that defines the statistics (DuckDB,
pyarrow, numpy, shapely, GEOS versions) and the operator epoch `INSAR_VALIDATION_RECEIPT_EPOCH`. The
plan (grouped / per AOI, batch sizes, threads) is not part of it: it never changes a statistic.
Where the view SQL cannot be read the policy has no fingerprint and nothing is reused.

### 13.3 Trust and reuse rules

A **receipt source** is trusted only when ALL hold (`load_receipt_source`): its manifest's SHA-256 is
the pin we were given — the active pointer's (API: the pointer it read; CLI: the pointer now), or,
for a candidate, the base's pin read from the pointer when the candidate was created; it has no
`.candidate` / `.failed` marker and its manifest records parquet / database / provenance / evidence
`passed`; that exact `(generation_id, manifest_sha256)` has a `commit` in `publications.log`; the
receipts file is listed in that manifest and its size and SHA-256 match; format, version and
generation id are the expected ones. Then each receipt on its own: well-formed, complete (exactly
the check's statistic keys, or none with `present: false`), current check fingerprint, input tables
in the check's order, and input digests equal to the SOURCE manifest's entries.

| Operation | Source |
|---|---|
| `finalize` of a candidate | the base generation (created with `base="active"`), else the active generation |
| `validate_generation` of the ACTIVE generation (API start, `status`, `validate` of it) | its own receipts (pinned by the pointer) |
| `validate_generation` of any other generation (`activate` before publishing, `validate <id>`) | the ACTIVE generation's receipts — never its own (they are not pinned) |

A (check, AOI) **reuses** a receipt only if: the receipt exists in the trusted source; each input's
logical path is the receipt's (identical bytes under another name are NOT reused); size, rows and
schema digest match (when validating a finalized generation, also its manifest digest) — used only
to schedule work early, never as proof; and **the SHA-256 of each input's current bytes, computed in
this run, equals the receipt's**. Otherwise it is scanned. Checks that cannot apply start at once,
concurrently with hashing; the rest wait for exactly their inputs' digests, then reuse or scan.

**Never used as evidence:** modification times, path equality alone, size alone, in-memory
"validated" flags, unpinned or unpublished generations' files.

**Full-validation fallback** is automatic for: no trusted source (and why: `no-active-generation`,
`source-manifest-not-pinned`, `source-not-published`, `source-not-finalized`, `source-not-validated`,
`source-has-no-receipts`, `source-receipts-checksum-mismatch`, `receipt-format-unsupported`, …), and
per check: `no-receipt`, `input-changed`, `input-identity-differs`, `input-schema-differs`,
`input-not-hashed`, `validation-policy-changed`, `receipt-incomplete`, `receipt-malformed`,
`receipt-inputs-differ`, `receipt-contradicts-source-manifest`, `receipt-duplicated`. Forced:
`validate <id> --full`, `validate_generation(receipts=False)`, `Candidate.receipts = False`, or
`INSAR_VALIDATION_RECEIPTS=off` (everywhere: CLI, finalize, API start). Receipts are still written.

**Invalidation.** Automatic when anything in the fingerprint changes (a validator code / SQL change,
a schema change, a DuckDB / pyarrow / numpy / shapely / GEOS / Python upgrade — only the affected checks
when the change is check-specific). `VALIDATION_RULES_VERSION` (code) invalidates every receipt for
semantic changes the fingerprint could not see. `INSAR_VALIDATION_RECEIPT_EPOCH` (deployment) does
the same without a code change (e.g. after a suspected compromise); new receipts are then bound to
the new epoch. Sealed receipts are never edited or deleted: an obsolete receipt simply no longer
applies, and the next finalize writes current ones.

**Migration.** Generations finalized before receipts (no `validation/receipts.json`) are valid and
are validated in full; the first candidate finalized after the upgrade computes receipts for every
check and becomes a source once published. Older validators (`aa139db`, `7d30e6f`) accept
generations that carry receipts (an extra listed, checksummed artifact).

**Trust boundary — what changes.** Receipts are protected by exactly the §11 boundary. One thing is
new and is accepted deliberately: someone who can rewrite the pointer AND a generation's manifest
AND its receipts (i.e. the data directory's owner) could previously publish only data that passes a
full scan; with receipts they could also publish data whose receipts lie. Such an actor can already
publish arbitrary well-formed but false data, so this does not lower the bar against data-directory
writers, but it does remove the scan as a second line against them. Mitigations: run with
`INSAR_VALIDATION_RECEIPTS=off` where that second line is wanted; the §11 recommendations (an
external trust anchor) would cover receipts too. No signing key was introduced.

### 13.4 Interaction with memory admission and concurrency

The plan and its admission reservation are those of the FULL validation (§12) — a receipt that turns
out not to apply is scanned under a reservation that already covers it; reuse never borrows memory.
Hash jobs: `INSAR_HASH_THREADS` (default 2) threads, one 1 MiB buffer each; the receipt store is
read once per validation (tens of KiB) and nothing is cached across validations (no growth). Scans
that do run follow the plan unchanged (grouped / per AOI, workers, batches).

### 13.5 Recovery

Receipts are written into the candidate before its manifest. A crash, a failed write or a failed
fsync there leaves an unfinished (or `.failed`) candidate without a manifest: never a source, never
publishable; the active generation is untouched; the next candidate reuses from the active
generation as before. Receipts take no part in publication (§10): pointer, intent and audit log are
unchanged, so rollback (`rollback` re-activates the previous generation, validated against the
current active generation's receipts, or in full) and `recover` behave exactly as before.

### 13.6 API startup sequence

1. read `active.json` once; manifest bytes ↔ its pin; 2. fork the validator with that pin —
`validate_generation(trusted_manifest_sha256=…)`: Layer 1 hashes every artifact, Layer 3 runs, Layer
2 reuses the generation's own receipts where every input hashes to its bound digest; 3. wait for
it (default: no overlap with bundle building, so the startup peak is the larger of the two); 4.
open the DuckDB read-only, load `spatial`, check its identity; 5. build every bundle; 6. `finish`:
the validator's verdict (a failure discards every bundle and refuses to start), serving identity,
audit. Nothing is served before step 6. `scripts.postprocess` no longer imports statsmodels at
module level (the API imports it for three numpy helpers): ~0.7 s and the pandas / scipy import
less per process.

### 13.7 Observability and operations

* `GET /health/dataset` → `startup_validation.receipts`: mode (incremental | full), source relation
  and trust (with the rejection reason), checks reused / computed (artifact-local vs cross-artifact),
  rejections by reason, artifacts (total, unchanged vs source, eligible, reused, fully validated),
  bytes hashed / semantically processed, timings (hash wall / busy, receipt load / match / wait,
  semantic wall / busy, generation-wide scan); `startup_validation.ms` and `validator_peak_rss_mib`;
  `startup_ms`: resolve, validation, connect, load_spatial, bundles, finish, lifespan_to_ready.
* `Candidate.validation_report` (and the finalize log line: "checks reused N / computed M"),
  `validate_generation(report=…)["receipts"]`, `status` → `validation`, the manifest's
  `validation.incremental` summary. All labels are bounded enumerations; no data values, no paths
  outside the generation.

| Task | Procedure |
|---|---|
| Why was a receipt rejected? | `python -m scripts.datasets receipts <id>`: pin, published, source trust and reason, per-check valid / rejected-by-reason, policy match, where statistics were computed. `validate <id>` prints the rejections of an actual run; `/health/dataset` those of the API's start. |
| Force full validation | `python -m scripts.datasets validate <id> --full`; for every operation and the API: `INSAR_VALIDATION_RECEIPTS=off` |
| Invalidate obsolete receipts | set `INSAR_VALIDATION_RECEIPT_EPOCH` to a new value (all processes), or bump `VALIDATION_RULES_VERSION` in code; the next finalize writes receipts under the new policy |
| Interrupted receipt generation | nothing to repair: the candidate is unfinished / failed; `list` shows it; create a new candidate (its finalize reuses from the active generation) |
| Roll back | `python -m scripts.datasets rollback` (validates the previous generation — incrementally against the active one's receipts, or in full), restart the API |
| Is the API serving a fully verified generation? | `GET /health/dataset`: `data_ready`, `serving_active_generation`, `manifest_valid`, `startup_validation.receipts.bytes.hashed ≥ …data_artifacts` (every artifact hashed), `checks.computed + checks.reused = checks.total`, `source_trusted` |

## 14. Simulated data identity and the twin publication boundary (M2)

The two producers share ONE downstream path: `scripts/seed_synthetic.py` (simulated) and
`scripts/join_insar.py` (Sentinel-1 via HyP3 + MintPy) both write a `datasets.Candidate`, are
validated by the same `Candidate.finalize` / `provenance.validate_aoi_entry`, published by the same
`activate`, served by the same API. Which source an AOI's deformation came from is read from the layer
classifications of the validated manifest (§1), never from configuration. Switching source is
running the other producer: a NEW generation; the previous one stays on disk (`rollback`).

Since M2, every AOI entry the seeder writes also carries a `simulation` block (additive; validation
ignores unknown keys, so older generations stay valid):

| Key | Meaning |
|---|---|
| `classification` | always `simulated` |
| `generator`, `generator_version` | `scripts.seed_synthetic`; SHA-256 over `seed_synthetic.py`, `phenomena.py`, `aois.py`, `postprocess.py`, `schemas.py` (`generator_version()`) |
| `random_seed`, `seed_derivation` | `zlib.crc32(aoi_code)`; both `random.Random` and numpy's `default_rng` are seeded with it |
| `scenario`, `parameters` | the AOI's phenomenon; months, start date, epochs, building count, tile size, centre, footprint input |
| `crs`, `units`, `coverage_bbox` | `EPSG:4326`; per-column units; the AOI's display box |

Same `generator_version` + seed + parameters ⇒ byte-identical Parquet (tests/test_source_switching.py).
Generations written before M2 (and `adopt-legacy` ones) have no `simulation` block: the twin records
their simulation identity as explicitly missing, never invented.

A real join whose inputs are absent FAILS (exit 1, candidate marked `.failed`, active generation
unchanged) — it never falls back to synthetic data (tests/test_source_switching.py). A flag-triggered
rebuild of an AOI whose active entry records measured layers but no longer validates is refused
(`scripts/pipeline/tasks.rebuild_aoi`) instead of being routed to the seeder, which would skip it.

Generations reach the operational twin database only through `twin/publish_insar.py`, which re-checks
the manifest pin and the Parquet checksums, re-runs `validate_aoi_entry`, and requires the operator to
state the expected deformation origin (`--expect-origin simulated | satellite_derived`); a mismatch
refuses the run. See docs/insar-city-digital-twin/08-m2-spatial-foundation.md.

## 15. M7: quality gates, freshness, building summaries, county partitions (2026-12-04)

Code: `backend/scripts/quality.py` (thresholds, checks, report), `scripts/building_summaries.py`,
`scripts/frame_plan.py`, `scripts/counties.py`, `scripts/county_pipeline.py`; reference:
docs/insar-city-digital-twin/05 §6.6.

| Check | Where it is applied | Behaviour |
|---|---|---|
| **≥ 24 epochs per stack** | `_verify_prejoin` (gate), `join_insar.run_join` (before anything is written, every stack), `provenance.validate_aoi_entry` (finalize, validate, activate, API start, twin publication) | hard gate: a short ascending stack stops the join; a short DESCENDING stack is not used at all (the AOI is processed single-look, east-west drift `unavailable`); a manifest claiming measured velocity from fewer epochs, or recording no epoch count, never validates |
| **≤ 36 days between epochs** (provisional) | `quality.temporal_check` → the layer's `quality.stacks[].gaps_over_limit`, the entry's `limitations`, `datasets status`, `GET /health/dataset`, the bundle header, the sidebar | FLAGGED, never a refusal and never concealed |
| **Measured-pixel fraction per ward** | `python -m scripts.quality report --wards …` | buildings with a coherent pixel ÷ buildings, per ward; buildings in no ward and wards without buildings are reported, not dropped; also the share passing the existing defensibility gate |
| **Velocity σ** | `velocity_sigma_mm_yr` per building (unchanged), summarised in the report and exposed by `GET /buildings/summaries` | NULL exactly for unmeasured buildings — never 0 |
| **Closure residual** | `closure_rms_rad` per building (unchanged), summarised in the report | **no threshold is set.** The MintPy network of the MVP is a sequential chain without triplets, so no real closure value exists to justify one. `INSAR_CLOSURE_RMS_MAX_RAD` configures a threshold (exceedances are then counted and labelled an operator setting); final threshold validation is deferred to the real-data phase |
| **External validation** | `quality.external_validation`, `--reference REF.json --radius-m … [--tolerance-mm-yr …]` | compares measured buildings with GNSS / levelling points of a `pe-insar-validation-reference/1` file. Without reference data — the situation today — the status is exactly `NOT VALIDATED`. A synthetic reference, or a dataset without measured deformation, also stays `NOT VALIDATED`. Radius and tolerance have no defaults |
| **Freshness: 90 days** (provisional) | `datasets status` (`stale_aois`), `GET /health/dataset`, bundle header + sidebar ("stale", not "live"), building summaries (`outdated`), the twin publication | a measured stack whose newest acquisition is older is `stale`. In the InSAR store this is reported, not refused (rollback must stay possible). The twin refuses to ACTIVATE a stale satellite-derived AOI without `--allow-stale` |
| **Coherence + `trend_r2` defensibility** | `scripts/postprocess.py`, `join_insar.py` | unchanged |
| **East-west drift** | `provenance.validate_aoi_entry`, `quality.aoi_quality`, building summaries | reported only where the AOI's drift layer is `measured` (validated ascending + descending decomposition, both stacks ≥ 24 epochs) and the building's pixel was decomposed; a single-look result has none |

**Coverage states (ADR-0009) of a building's deformation**, as building summaries report them:
`unavailable` — no valid measured pixel (unobserved: never stable, never safe); `not_acquired` —
simulated data (no satellite observation was acquired); `processed_awaiting_qc` — measured, not
externally validated; `outdated` — measured and stale.

**Building summaries by `wsp_id`.** `python -m scripts.building_summaries export` and
`GET /buildings/summaries` return one summary per building of the generation. `wsp_id` comes only
from the identity map of that generation (`scripts/building_references.py` → the twin's `asset_xref`
registry); it is never derived from `building_id`. An unlinked building has `wsp_id: null`,
`identity.state: "unresolved"`. Native ids (`building_id`, `insar:<aoi>:building:<id>`), source
footprint ids, the footprint geometry hash, the generation, stacks, acquisition range, configuration
id and hashed raster / footprint inputs are kept beside it. The twin has the same view from its own
registry: `PE.twin.publish_insar.building_summaries` / `--summaries`.

**County partitions.** A county is processed as stacks (`<county>_<DIRECTION>_<path>`) × tiles
(`<county>_tRR_CC`, a fixed provisional 5 km grid). A tile is an AOI-shaped unit: its raster work
directories, MintPy run directories and analytical partitions (`parquet/<table>/aoi=<tile>/`) use the
existing layout. `aois.by_code` resolves a tile for the pipeline scripts; tiles are never in
`aois.REGISTRY` (the seeder, the beat schedule and the default AOI list are unchanged).
`join_insar.join_many` joins several tiles into ONE candidate generation; a tile that fails its
gates is left out and reported — in the return value and in the candidate's manifest
(`producer.failed_units`, with the reason). A failed unit whose AOI the ACTIVE generation serves is
not dropped: its active partitions and entry are carried over unchanged (`kept_from_active`), so
activating the candidate never takes a served AOI out of service because its re-join failed. A join
that places no footprint on the stack's grid is a failed join (single-AOI `join_insar` exits 1 and
publishes nothing). Nothing county-scale was processed: NOT RUN — DEFERRED BY OWNER.

All of the above was verified with synthetic rasters and contract fixtures. That shows the
mechanisms work; it is not evidence of real-world county-scale quality.


## 16. M7 hardening (2026-12-05): gates on every route, tracks, no tier without a measurement, identity, slice mosaics

**Pre-join gates on every route.** The gates of `scripts/_verify_prejoin.py` — GACOS troposphere, EPSG:4326,
velocity not no-data (all NaN) / degenerate (all zero) / implausible, ≥ 24 epochs, MintPy products complete —
ran only as the `verify` stage of `hyp3_pipeline process`. A manual or resumed `join_insar`, the Celery `join`,
`rebuild_from_sbas` and the flag-triggered rebuild, and `county_pipeline`'s `join_many` joined whatever the MintPy
directory held. Now:

| Route | What applies the gates |
|---|---|
| `join_insar` (manual, `--from-stage join`, Celery `join` / `rebuild_from_sbas` / `rebuild_aoi`, `join_many`) | `join_insar.run_join` → `stack_gates` on the main stack (failure: the join exits, the candidate is marked failed) and on a sibling descending stack (failure: not used, single-look) |
| every finalize, `validate`, `activate`, `rollback`, API start, twin publication | `provenance.validate_aoi_entry` → `quality.entry_gate_errors`: a measured entry must record a PASSING `quality.prejoin_gates` record per stack |

A measured generation joined before 2026-12-05 records no gate result and no longer validates: it must be joined
again (its gates cannot be shown to have passed). No such generation exists in this repository's data directory.

**No Celery task activates.** The flag-triggered re-join of a measured AOI used to pass `--publish`; every task now
leaves a validated candidate, activated only by `python -m scripts.datasets activate <id>` (`tasks.join` refuses
`publish=True`). The re-join uses the track the ACTIVE generation recorded for the AOI (`tasks.recorded_track`);
an explicit, different track is refused. The flag reconciliation compares the ACTIVE generation's database (it read
the legacy `data/demo.duckdb`) over every AOI that database holds. Re-joined candidates are not de-duplicated: a
reconciliation at each control-API start while an operator has not activated the previous candidate creates
another one.

**Tracks.** No entry point defaults to `ASCENDING/57` any more (`aois.resolve_track`): a demonstrated AOI defaults
to its one configured ascending track (Mombasa `ASCENDING/159`), a county tile always needs `--track`
(`join_insar`, `mintpy_run`, `_verify_prejoin` exit 2 / with an error; the Celery tasks raise `StageError`).

**No tier without a measurement.** The join writes `danger_level = NULL` for a building without a coherent pixel
unless an UNSAFE / AUTH_UNSAFE structural flag gives it a tier (it wrote 0 = STABLE). Consumers: the API bundle
serves `DANGER_NO_DATA = 255` for a NULL tier and for a legacy 0 on an unmeasured, unflagged building; building
summaries say `NO_DATA`; the frontend labels, exports and badges it "No data"; the Weespas resolver's
`CASE WHEN velocity_sigma_mm_yr IS NULL AND danger_level = 0 THEN NULL ELSE danger_level END` yields NULL for both.

**Building identity in the risk map.** The bundle carries `wsp_index` (per building, into the header's
`identity.wsp_ids`; −1 = unresolved) from the identity map of the served generation. Several InSAR records linked
to ONE `wsp_id` (overlapping AOIs or tiles, two source footprints of one building) stay separate records, each with
its own measurement and lineage; the bundle counts them (`identity.shared`), building summaries say
`identity.records_for_wsp_id`. Nothing merges or averages them: an aggregate per identity needs an Owner rule. The
InSAR service does not see the twin's lifecycle: a `wsp_id` retired or withdrawn after the map was applied stays
listed until the map is applied again (`lifecycle_checked: false`; the frontend shows "as linked, status not
checked"). A twin result entry with `asset_status` other than `active` is not linked (the twin does not send that
field yet).

**Slice mosaics** (`scripts/mosaic_slices.py`, format `pe-insar-slice-mosaic/3`). Currentness is by content: the
size and SHA-256 of every file of every slice directory, in order (rasters, the metadata sidecar, and GDAL sidecars
such as `<raster>.aux.xml`, whose georeferencing GDAL reads in preference to the TIFF's own), and of every output; the
format, thresholds and method; and a digest of the record itself (an edited or truncated `mosaic.json` is not
current). Measured cost of SHA-256 on this machine: ~270 MB/s (300 MB synthetic file, warm cache; blake2b ~480 MB/s, md5
~520 MB/s) — negligible for clipped slices (a 5 km tile is well under 1 MB per raster), ~1.6 s for a full
unclipped 43 MB × 10 raster pair. One build per product at a time (flock on `.<name>.lock`, released by the kernel
when the holder dies; a second build waits, then finds the product current). A product is built in a hidden sibling
directory, read back and compared, then swapped in by two renames on one filesystem; a failure keeps the previous
product (stale, never current) and leaves nothing partial; `recover` (under the lock) completes an interrupted swap;
the reproject stage skips hidden directories. A destination that is a symbolic link, a file, or a directory without a
mosaic record is refused and left untouched. NaN / ±inf never reach a product (no-data 0). With GDAL, every raster of
every slice must be on one grid (size, geotransform, CRS), have one band and the same pixel type per raster, with
no-data 0. The clip stage records what each clipped pair was made from (`.pe-clip-source.json`: size, mtime, ctime,
inode and SHA-256 of every source file), so a slice re-delivered with its old size and mtime is clipped again before
it is mosaicked. The production GDAL path is tested on synthetic GeoTIFFs (`tests/test_mosaic_gdal.py`,
`tests/test_mosaic_hardening_gdal.py` — real processes killed with SIGKILL, concurrent builds, kernel-refused writes
and renames; a Python with GDAL in a subprocess: `INSAR_GDAL_PYTHON`, default `/usr/bin/python3`). Real-data checks:
docs/REAL_DATA_CHECKS.md.
