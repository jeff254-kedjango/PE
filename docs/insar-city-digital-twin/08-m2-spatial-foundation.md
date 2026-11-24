# 08 — Milestone 2: geospatial infrastructure and the data-source-neutral foundation

> Milestone 2 baseline commit: `1b7b347` (the M1 architecture package).
>
> This document records what M2 **implemented and verified**, and with what evidence. Anything not
> backed by a test or a measurement in this repository is marked **NOT VERIFIED**.
>
> - Real-data integration: **NOT VERIFIED**. There is no authorised real dataset in the repository.
> - Field validation: **NOT VERIFIED**. No field data exists.

## 1. What M2 delivers

| Area | Delivered | Location |
|---|---|---|
| Dedicated spatial database | A `twin` PostgreSQL/PostGIS database with its own role set, lifecycle, credentials and connection policy | `ops/db/privileges.py` (`TWIN`), `twin/db.py`, `deploy/twin.env.prod.example` |
| Versioned schema | Checksummed SQL migrations 0000–0002, a migration runner with target-safety gates, a readiness check | `twin/migrate.py`, `twin/migrations/`, `twin/schema_check.py` |
| Foundational schema | Provenance and lineage, simulation and satellite-product records, observations (incl. the field-observation foundation), asset identity, geometry versions, cross-references, attribute assertions, admin-boundary and coverage structures | `twin/migrations/0001_foundation.sql`, `0002_assets_observations.sql` |
| Publication boundary | Reads validated InSAR generations (simulated or satellite-derived) into the twin database through one path | `twin/publish_insar.py` |
| InSAR source-switching improvements | Simulation identity in the manifest; a guard against misrouted rebuilds; tests that a real-source failure never falls back to synthetic data | `InSAR-Final-main/backend/scripts/seed_synthetic.py`, `scripts/pipeline/tasks.py`, `tests/test_source_switching.py`, `tests/test_pipeline_tasks.py` |
| CRS validation | Measured at 7 locations, against an independent geodesic reference | `twin/crs_validation.py`, `dev/bench/results/twin-m2/crs-validation.json` |
| Operations | `pg_backup` / `pg_restore_drill` support for `--service twin`; restore readiness check; runbook | `ops/backup/*.py`, `ops/README.md` |
| Tests and CI | 105 tests on throwaway clusters; a `twin` CI job; a test floor; config and SAST coverage | `twin/tests/`, `ci/test-backend.sh twin`, `.github/workflows/_pipeline.yml` |
| Benchmarks | Database-layer benchmarks on deterministic simulated data | `dev/bench/twin_spatial_bench.py`, `dev/bench/results/twin-m2/` |

**Not delivered, by design (later milestones):**

| Item | Milestone |
|---|---|
| A twin HTTP API, tiles, 3D | M2+ / M6 |
| Real county boundaries | Licence verification pending, M1 03 §4 |
| Building inventory | M4 |
| Matching and the identity registry logic | M5 |
| Real Sentinel-1 data | M7 |
| The field-inspection application | M13 |
| Object storage | ADR-0005; the provider is not approved |

## 2. Existing infrastructure findings (M2 investigation)

| Finding | Evidence |
|---|---|
| The privilege model is reusable as-is for a third database: owner (NOLOGIN), migrator (NOINHERIT, SET ROLE), runtime roles, backup role (BYPASSRLS, SELECT only); `provision` / `audit` / `apply_grants` / `confirm_target` | `ops/db/privileges.py` |
| It had no notion of tables a runtime may read but never write. `audit` required INSERT / UPDATE / DELETE for every table, so schema-version and catalogue tables would have been writable. **Added** `RoleModel.migration_only` (defaults empty: Weespas and commerce unchanged) | `ops/db/privileges.py` (`migration_only`, `_table_privilege_findings(select_only=…)`) |
| Throwaway-cluster testing pattern (initdb, loopback, shared host-wide lock) | `weespas/tests/postgres/conftest.py`, `ops/backup/benchmarks/bench_lock.py` |
| The backup tooling was hard-wired to `weespas` / `commerce` (`--service` choices, `MEDIA_REQUIRED`, `app_check`) | `ops/backup/pg_backup.py:871`, `pg_restore_drill.py:74`, `app_check.py` main |
| Local environment: PostgreSQL 14.24, PostGIS 3.2.0, GEOS 3.10.2, PROJ 8.2.1 (Ubuntu packages, WSL2). **H3 is not installed** (no `h3` extension or Python package) | `schema_check.postgis_facts`; `ls /usr/share/postgresql/14/extension` |
| A WSL system cluster exists (`14/main`, down). It was **not touched**. No Windows PostgreSQL was administered | `pg_lsclusters` |

## 3. The existing InSAR simulation and real-data pipeline (investigation)

### 3.1 How simulated data is generated

- `scripts/seed_synthetic.py` `seed()` creates a `datasets.Candidate`. For each AOI it calls
  `_seed_one_aoi`, which seeds `random.Random` and `numpy.default_rng` with `zlib.crc32(aoi_code)`
  (`seed_synthetic.py` `_seed_one_aoi`).
- `phenomena.generate_aoi_dataset` uses real footprints from `data/footprints/<aoi>.parquet` when they
  exist (`phenomena._real_buildings`). Otherwise it generates synthetic ones. Deformation is
  synthetic either way.
- Each AOI's manifest entry is `datasets.seeded_entry`: every deformation layer is `synthetic`, with
  the limitation "generated demonstration data … NOT a satellite measurement".
- **Measured in M2:** two independent runs produce byte-identical Parquet for all partitions
  (`tests/test_source_switching.py::test_simulated_generation_records_its_generator_and_reproduces_byte_for_byte`).

### 3.2 How real data entered the system

The real path is:

1. `hyp3_pipeline.py` (asf_search + HyP3 ordering) and `osl_fetch_hyp3.py`.
2. `clip_to_common_grid.py` and `reproject_hyp3.py` (EPSG:32737 → 4326).
3. `fetch_gacos.py`.
4. `mintpy_run.py` (SBAS).
5. `join_insar.py` `run_join`, which takes the MintPy run directory and footprints, aggregates per
   building, and emits Parquet into a Candidate.
6. `measured_entry`: every MintPy product and the footprint file are SHA-256-hashed into the
   manifest, along with the config id, date range and quality.

`hyp3_pipeline.run_mintpy` and `join_to_footprints` are `NotImplementedError` stubs (M1 01 §6 D4);
`mintpy_run.py` and `join_insar.py` are the working path.

There are no MintPy products or footprints in the repository: the earlier real run's outputs are not
retained (`docs/DATASETS.md` §8). The real path therefore **cannot be re-run here**.

### 3.3 How switching works, and what is source-independent

| Question | Answer (evidence) |
|---|---|
| Mechanism | Which producer runs: `seed_synthetic` or `join_insar`. Both write a `Candidate` with the same Arrow schemas (`scripts/schemas.py`), are validated by the same `finalize`, and are published by the same `activate` (`scripts/datasets.py`). The source is recorded per layer in the manifest; status is **derived** from the layers (`scripts/provenance.derive_status`) |
| Source-independent stages | Candidate / validation / publication / rollback (`datasets.py`), scoring (`postprocess.py`), the serving API and bundle (`app/main.py`), the frontend. A synthetic generation and a measured one differ only in values and manifest classification |
| Same downstream schema? | **Yes**: one set of Arrow schemas for both (`schemas.py`). The twin contract test proves both satisfy the same observation / provenance contract (`twin/tests/test_insar_publication.py::test_measured_shape_generation_satisfies_the_same_contract`) |
| Configuration or code change to switch? | **Neither.** The operator runs the other producer (`join_insar --aoi X --rebuild-db --publish`). The AOI registry declares the authoritative footprint source and processing mode (`scripts/aois.py`); what a generation actually processed is recorded, not inferred |
| Safeguards against synthetic-as-real (existing) | `validate_aoi_entry`: measured needs hashed inputs, a config id and a date range; status must match the layers; a synthetic layer must disclose it; the no-safety disclosure is required. The seeder never replaces a measured AOI without `--replace-measured` (`seed_synthetic._measured_aois`). The API derives the provenance badge from the validated manifest (`app/main.py`, `data_provenance`) |
| Real-source failure → synthetic fallback? | **No.** A missing MintPy run or missing footprints exits 1, marks the candidate `.failed`, and leaves the active pointer byte-identical. **This had no test; M2 adds one** (`tests/test_source_switching.py::test_real_source_failure_is_reported_and_never_falls_back_to_synthetic`) |

### 3.4 Gaps found and the minimum changes made

| Gap | Change (M2) | Evidence |
|---|---|---|
| A simulated generation did not record its generator version, scenario parameters, CRS or units | `seed_synthetic.simulation_record()` adds a `simulation` block to each seeded AOI entry. It is additive, so older generations stay valid | `tests/test_source_switching.py` (2 tests); `docs/DATASETS.md` §14 |
| `rebuild_aoi` routed on validated status only. A measured AOI whose entry no longer validates (stricter rules) went to the seeder, which skipped it while the task reported success | `scripts/pipeline/tasks.rebuild_aoi` now raises for an AOI whose active entry records measured layers | `tests/test_pipeline_tasks.py::test_rebuild_aoi_refuses_measured_aoi_whose_provenance_does_not_validate` |
| No path from generations into an operational database, and no explicit statement of the expected source | `twin/publish_insar.py` with a mandatory `--expect-origin` | §6 |

**For a later milestone (recorded, not changed):**

- `join_insar.measured_entry` does not record per-product platform, SLC ids, polarisation,
  acquisition times per stack, software versions or licence. The twin lists them in
  `satellite_product.missing_metadata` (§6.3). Enriching the manifest is **M7**.
- The remaining stubs in `hyp3_pipeline.py` (D4) are also **M7**.

### 3.5 What must change when real data becomes available (M7)

1. Obtain authorised Sentinel-1 products and run the existing chain (§3.2) for an AOI. Per M1
   ADR-0005, archive HyP3 products on receipt (they expire after 14 days).
2. `join_insar --rebuild-db --publish` produces a measured generation. **No code change** is needed
   to switch.
3. `python -m PE.twin.publish_insar --expect-origin satellite_derived --aoi X`.
4. Recommended: enrich `measured_entry` with per-product metadata, reducing `missing_metadata`.
5. Re-run `dev/bench/twin_spatial_bench.py` and the CRS validation on the real extents.

## 4. Database architecture

| Property | Implementation |
|---|---|
| Identity | Separate database (`twin`). A `twin_database_identity` marker row holds an instance UUID and `purpose = 'weespas-twin-spatial-core'`, written by the bootstrap migration |
| Ownership | Database, schema and every object are owned by `twin_owner` (NOLOGIN) |
| Roles | `twin_migrator` (NOINHERIT; SET ROLE owner); `twin_worker` (readwrite, append-only lineage); `twin_api` (read-only); `twin_backup` (SELECT + BYPASSRLS, member of nothing) |
| Credentials | Own variables (`TWIN_DATABASE_URL`, `TWIN_MIGRATION_DATABASE_URL`). **No fallback to `DATABASE_URL`**. Passwords only as client-computed SCRAM verifiers (`provision --passwords-from-env`) or via PGPASSFILE |
| Connection safety | `twin/db.py`: connect timeout (default 5 s); server-side `statement_timeout` / `lock_timeout` / `idle_in_transaction_session_timeout`; production off-host links require `sslmode=verify-full` + a CA (`ops/db/connection_security.link_policy`) |
| Fail-closed readiness | `schema_check.ready()` checks: schema versions and checksums, PostGIS ≥ 3, PROJ, required SRIDs, GiST indexes, a transformation round trip, and `runtime_self_check` (no excess privilege). `db.runtime_engine()` and `publish_insar` refuse on any finding |
| Analytical coexistence | DuckDB / GeoParquet generations stay the InSAR analytical store. Only building-level summaries enter PostGIS, through the publication boundary (ADR-0001). Time series stay in the lake |

## 5. Roles and privileges (verified)

These rows are proven by `twin/tests/test_privileges.py` (54 tests) and `test_provisioning.py`.

| Credential | Can | Cannot (refused by the server) |
|---|---|---|
| `twin_worker` | SELECT / INSERT on everything except migration-only tables; UPDATE of `active_publication`; guarded UPDATE of identity rows (status, closing validity) | CREATE / ALTER / DROP / TRUNCATE / INDEX / FUNCTION / TEMP / SCHEMA; DISABLE TRIGGER; CREATE EXTENSION; SET ROLE `twin_owner`; CREATE ROLE / ALTER ROLE; write `twin_schema_migrations`, `twin_database_identity` or `data_source`; UPDATE / DELETE any lineage row (observation, provenance, generation, runs); grant onwards (effective: none) |
| `twin_api` | SELECT | Every write and every item in the row above |
| `twin_backup` | SELECT on everything (complete dumps) | Any write; `pg_backup` refuses any credential that could write (`test_backup_refuses_a_credential_that_could_write`) |
| `twin_migrator` without SET ROLE | Nothing (no USAGE on the schema) | — |
| Guards | — | They bind the owner role too: append-only triggers raise `23001`; identity rows are never deleted and only closed once |

Cross-database isolation (`test_isolation_from_other_service_databases`):

- No twin credential can connect to a provisioned Weespas database, and no Weespas credential can
  connect to the twin database.
- `dblink` and `postgres_fdw` are absent and cannot be created by a runtime role.
- **Unintended cross-database writes: 0.**

## 6. Schema, migrations and the source-neutral contract

### 6.1 Migrations

| Version | Content |
|---|---|
| 0000 bootstrap | `twin_database_identity`, `twin_schema_migrations`, their append-only guards |
| 0001 foundation | Preconditions: PG ≥ 14, PostGIS ≥ 3, SRIDs 4326/3857/32736/32737/4210/21037. Vocabularies: `data_origin`, `coverage_state` (10 states), `coverage_dimension` (5). Guard functions. `data_source` (7 curated sources, licences **NOT VERIFIED** where M1 found no evidence). `dataset_generation`, `publication_event`, `active_publication`, `processing_run`, `processing_input`, `simulation_run`, `satellite_product`, `provenance` (with deferred lineage check), `admin_unit`, `admin_boundary_version`, `coverage_record`, `v_coverage_current` |
| 0002 assets / observations | `asset` (`wsp:<kind>:<ULID>`, 16 kinds), `asset_geometry_version`, `asset_xref`, `asset_lineage`, `attribute_assertion`, `observation`, `field_observation_detail`, `observation_review`, `v_observation_evidence` |

The runner applies each migration in its own transaction, under an advisory lock, after these gates:

- target confirmation (`--database`, optional `--system-identifier`);
- the session acts as `twin_owner`;
- the database is a twin database or empty with PostGIS;
- applied checksums match the files.

Verified:

- fresh initialisation;
- stepwise upgrade 1 → 2 with data preserved;
- idempotent re-apply;
- refusal of an edited applied migration;
- refusal of a populated foreign database with its catalog unchanged (catalog fingerprint
  before = after);
- refusal of a wrong name, a system database, a database without PostGIS, a runtime credential, and
  an instance-pin mismatch;
- **three consecutive isolated provisionings with byte-identical catalog fingerprints**.

### 6.2 Data origin classes and how the database keeps them apart

`data_origin` takes these values:

- `simulated`
- `satellite_derived`
- `field_observation`
- `external_reference`
- `derived`
- `unavailable`

| Rule | Enforcement |
|---|---|
| An observation's origin equals its provenance's origin | Composite FK `(provenance_uid, origin_class)` |
| Simulated provenance comes from a simulation run; satellite from satellite processing; field from field collection | CHECK on `origin_class` ↔ `run_kind` + composite FK `(run_uid, run_kind)` |
| Simulated provenance has a `simulation_run`; satellite provenance has hashed inputs, a product record and a date range | Deferred constraint trigger `trg_provenance_lineage` (checked at COMMIT) |
| A derived layer states what it rests on | `basis_origins` (derived: non-empty, no derived / unavailable); generated `rests_on_simulation` |
| No origin is ever changed after writing | Append-only triggers + no UPDATE grant on lineage tables |
| Simulated data cannot make an area "validated" | CHECK on `coverage_record` |
| Missing metadata is explicit | CHECK per nullable field: `(field IS NULL) = ('field' = ANY(missing_metadata))` on `simulation_run`, `satellite_product`, `field_observation_detail`, `processing_run` |
| A field value never overwrites a satellite (or simulated) value | Corrections are new rows; `supersedes_observation_uid` has a composite FK with the **same** `origin_class` |
| A field observation has observer / method / equipment / calibration detail | Composite FK (detail only on field rows) + deferred trigger (every field row has detail) |
| A field observation is not automatically authoritative | `observation_review` history; initial state `submitted` |

Each rule is exercised by a test that attempts the violation. See
`test_database_refuses_to_promote_simulated_records`,
`test_satellite_provenance_without_lineage_fails_at_commit` and
`test_field_contract_violations_are_refused`.

### 6.3 The InSAR publication boundary

`python -m PE.twin.publish_insar --data-dir D --expect-origin simulated|satellite_derived [--generation G] [--aoi A] [--activate]`.

It reads only finalized generations and verifies all of the following before writing anything:

- the pointer's manifest SHA-256;
- the Parquet SHA-256 against the manifest;
- `validate_aoi_entry` (the InSAR system's own validator);
- the expected origin;
- twin readiness;
- immutability of an already registered generation.

It then writes one transaction:

1. the generation, with the manifest kept verbatim;
2. per AOI, the run and simulation or satellite records with hashed inputs;
3. 9 provenance records;
4. building-level `vertical_velocity` (with its 1σ) and `coherence_mean` observations.

Unmeasured buildings get no observation; their fraction is recorded. Refusals are recorded as
`publication_event` rows. Re-publishing is idempotent.

| Verified | Test |
|---|---|
| 100% of the synthetic generation's records labelled simulated or derived-from-simulated | `test_synthetic_generation_publishes_with_its_source_identity` |
| Simulation identity complete (generator, version, seed, scenario, CRS, units; `missing_metadata = {}`); pre-M2 entries: all six listed as missing | `test_simulation_identity_is_recorded_completely`, `test_satellite_lineage_and_missing_metadata_are_explicit` |
| 100% of observations traceable to provenance → run → simulation / inputs → generation → manifest whose SHA-256 is the file's | `test_every_observation_is_traceable_to_its_inputs`, `test_satellite_lineage_and_missing_metadata_are_explicit` |
| Simulated and measured-shape generations: identical quantities, units, geometry type, SRID and layer set | `test_measured_shape_generation_satisfies_the_same_contract` |
| Expected satellite but simulated → refused, 0 rows written, refusal recorded (and the reverse) | `test_expecting_real_data_from_a_simulated_generation_is_refused_without_fallback`, `…_from_a_measured_aoi_is_refused` |
| Forged real claims, tampered manifest / Parquet, failed or unfinished generation, unready DB → refused | 5 tests |
| Two generations: both kept, the first unchanged (content hash), pointer moved, events recorded; re-registration with different content refused | `test_switching_generations_keeps_every_generation_and_is_traceable`, `test_a_registered_generation_cannot_be_replaced_by_different_content` |

**About the "measured" fixture.** It is built by the InSAR test helper
`make_measured_generation`: a real `join_insar.measured_entry` over **fake, hashed** MintPy files,
with the synthetic template's values. It proves contract compatibility only. **It is not real-data
verification.**

## 7. Spatial capability and indexing (verified)

PostgreSQL 14.24, PostGIS 3.2.0 (GEOS 3.10.2, PROJ 8.2.1). Verified by `twin/tests/test_postgis.py`
on 20,000 points and 5,000 footprints:

- geometry and geography;
- all required SRIDs, with round trips < 1 mm;
- invalid (self-intersecting) and wrong-SRID geometry rejected;
- bounding-box (`&&`) results equal a brute-force scan;
- point identification and polygon intersection;
- `ST_DWithin` geography plus KNN `<->`.

`EXPLAIN` shows the planner using the GiST indexes `ix_observation_geom` and
`ix_asset_geometry_geom` for the bbox, intersection and distance queries, with no planner settings
forced.

**H3:** not available in this environment (no extension package). It is **not** a dependency. GiST
is the spatial index foundation (ADR-0002). Adding H3 requires installing `h3-pg` on the database
server and is deferred until a coverage aggregation actually needs it.

## 8. CRS validation (measured)

`python -m PE.twin.crs_validation`, 7 locations, 1 km east-west and north-south baselines, ~1 km²
cells. The geodesic reference is PostGIS geography **and** an independent Vincenty implementation,
which agree to ≤ 0.0002 mm. Full report: `dev/bench/results/twin-m2/crs-validation.json`.

| Location (test coordinate) | UTM zone | EPSG:32737 distance error | 32737 area error | EPSG:32736 distance error |
|---|---|---|---|---|
| Nairobi CBD (36.82°E) | 37 | +0.32 m/km | +0.065% | +1.85 m/km |
| Western Nairobi (36.71°E) | 37 | +0.40 m/km | +0.081% | +1.71 m/km |
| Mombasa Island (39.67°E) | 37 | −0.33 m/km | −0.066% | +6.43 m/km |
| Naivasha (36.43°E) | 37 | +0.61 m/km | +0.122% | +1.41 m/km |
| Nakuru town (36.08°E) | 37 | +0.90 m/km | +0.181% | +1.06 m/km |
| Zone boundary (36.00°E) | 36/37 | +0.98 m/km | +0.196% | +0.99 m/km |
| **Western Nakuru (35.55°E)** | **36** | **+1.42 m/km** | **+0.285%** | +0.60 m/km |

Other results:

- transformation failures **0**;
- max round-trip error 0.70 mm (Arc 1960 datum path; all UTM / 3857 round trips 0);
- drift after 1,000 round trips < 1 nm;
- 80 m InSAR cell corners 32737 → 4326 → 32737 < 2 nm.

**Datum finding:** coordinates in Arc 1960 (EPSG:4210 / 21037) mistaken for WGS 84 are displaced
**276–310 m**.

**Conclusions** (ADR-0002 updated):

1. EPSG:4326 storage is unaffected.
2. EPSG:32737 is suitable for InSAR grid alignment, footprint matching and buffers. The worst case
   in the three counties is 1.4 mm per metre, so a 3 m matching tolerance carries 4 mm of error.
3. It is **not** suitable as the source of user-facing lengths or areas in Nakuru: 0.29% area error
   in the west.
4. Report lengths and areas from `geography` (geodesic) everywhere.
5. No single UTM zone is best for all three counties. 36S is better in western Nakuru and much worse
   at the coast.
6. Every partner dataset must declare its datum. Arc 1960 is transformed on ingest, never assumed.
7. Field GNSS measurements are stored as WGS 84 (EPSG:4326) coordinates with their stated accuracy
   (`position_accuracy_m`) and method. Ellipsoidal vs orthometric heights and the ITRF epoch must be
   recorded in the detail by M13. PostGIS has no vertical CRS.

Not validated:

- a project-specific transverse Mercator, if one is ever needed;
- the vertical datum (EGM2008) handling;
- the real western boundary of Nakuru County. 35.55°E is a representative test point, not a
  boundary vertex; boundaries are not loaded.

## 9. Security, isolation and backup (verified)

- `pg_backup --service twin`, run as `twin_backup`, writes an encrypted, verified set. It refuses
  `twin_worker`.
- `pg_restore_drill --service twin` into a **second** cluster passes all six phases: artifacts,
  provision, restore, model audit (0 findings), data counts, and app. The app phase is the twin's
  runtime readiness gate plus 4 lineage-integrity counts, all 0.
- The restored database's tables, observation content hash and instance UUID equal the source's.
- The drill refuses the source cluster. (`twin/tests/test_backup_restore.py`)
- No secrets: no credential in any new file. URLs carry no passwords, and test passwords are
  generated per run. Gitleaks result: §11.

## 10. Performance (measured, database layer, simulated data)

BENCHMARK-RESULTS-PLACEHOLDER

## 11. Validation commands and results

VALIDATION-PLACEHOLDER

## 12. Acceptance checklist

ACCEPTANCE-PLACEHOLDER

## 13. Remaining risks and decisions

| ID | Item | Status |
|---|---|---|
| R-M2-1 | Real Sentinel-1 data not available. The real path cannot be re-run here, and the satellite contract is proven only with a shape fixture | NOT VERIFIED; M7 |
| R-M2-2 | `join_insar` manifests lack per-product metadata (platform, polarisation, software versions, licence) | Recorded as `missing_metadata`; M7 |
| R-M2-3 | County boundaries not loaded (licence verification outstanding, M1 03 §4); coverage records therefore have no admin units yet | M2 follow-up / M3 |
| R-M2-4 | Object storage provider not approved (ADR-0005). HyP3 products expire after 14 days | Open (Q-02) |
| R-M2-5 | H3 unavailable; coverage aggregation by GiST + admin polygons only | Deferred; revisit at M3 |
| R-M2-6 | Benchmarks ran on a single WSL2 developer machine with the client co-located, against simulated data. Not the SRV-REF environment of 05 §1.2 | Indicative only |
| R-M2-7 | Licences of every curated `data_source` except in-house ones are **NOT VERIFIED** (`licence_verified = false`) | M1 backlog |
| D-M2-1 | `twin_worker` is one credential for publication and future ingestion; split per process kind when a second writer exists | Recommended |
