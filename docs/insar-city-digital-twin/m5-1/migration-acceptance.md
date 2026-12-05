# M5.1 — migration acceptance report

> **Reader's note, 2026-12-04.** This is a historical report and is left as written. Where it says that D-1 or D-2 are open, that no admission policy or validation row is installed, or that automatic matching does not exist: **D-1 — APPROVED, 4 December 2026**, **D-2 — APPROVED, 4 December 2026**, **D-3 — DEFERRED**; migration `0015` installs the policies, the authorisation and the automatic mode ([12 §14](../12-m5-2-identity-operations.md#14-owner-decisions-d-1-and-d-2-2026-12-04)).

> Assignment §12.1. Produced by `dev/m5/migration_acceptance.py`; evidence
> `~/.local/share/pe-m5-identity/b12d2391/evidence/migration-acceptance.json` (outside the repository).
> Each run used its **own disposable PostgreSQL 14.24 + PostGIS 3.2.0 cluster** (`initdb` into a new directory,
> a free loopback port, removed afterwards): six independent database instances, six different cluster system
> identifiers. Databases were provisioned and migrated exactly as production (`ops/db provision`,
> `PE.twin.migrate apply`, as `twin_migrator` acting as `twin_owner`).

## 1. Migrations

| Version | File | SHA-256 | Content |
|---|---|---|---|
| 0006 | `twin/migrations/0006_m5_identity_evidence.sql` | `e53bfa394d3d172c08db151d2a260b4653a11c03514a62614244b496e1ea8875` | evidence: 18 tables, 9 staging tables, 2 views, 1 function, 2 `data_source` rows |
| 0007 | `twin/migrations/0007_m5_identity_admission.sql` | `c2f2714c6f7f4b4f366d255bd8cfc54309153cd020bb3f3ba1a3cddcbd4dc52d` | identity: 8 tables, 3 views, 2 functions, 10 trigger functions; widening of `asset_lineage` |

Versions 0000–0005 are byte-identical to the baseline (the runner refuses a database whose applied migrations
differ from the files). The latest schema version is 7; a migrated database has 71 tables and views of its own.

## 2. Results

| Path | Instance | Applied | Schema versions | Privilege audit findings | Readiness findings (`twin_worker` / `twin_api`) | Probes passed | Status |
|---|---|---|---|---:|---|---:|---|
| Fresh install | 1 | 0 → 7 on an empty database | 0–7 | 0 | 0 / 0 | 21 / 21 | **PASS** |
| Fresh install | 2 | 0 → 7 | 0–7 | 0 | 0 / 0 | 21 / 21 | **PASS** |
| Fresh install | 3 | 0 → 7 | 0–7 | 0 | 0 / 0 | 21 / 21 | **PASS** |
| Upgrade from the M2 / M3 baseline | 1 | 0 → 5, seeded, then 6, 7 | 0–7 | 0 | 0 / 0 | 21 / 21 | **PASS** |
| Upgrade | 2 | 0 → 5, seeded, then 6, 7 | 0–7 | 0 | 0 / 0 | 21 / 21 | **PASS** |
| Upgrade | 3 | 0 → 5, seeded, then 6, 7 | 0–7 | 0 | 0 / 0 | 21 / 21 | **PASS** |

All six final schema catalogs are identical: one SHA-256
(`14378473c1731e8728b3a1010830e33efbb9c18f9929c5d3c3edb07cd4e404c4`) over every column (with type, nullability
and default), constraint, index, trigger (with its enabled state), function body, grant and owner of the schema.
A fresh install and an upgrade end in the same schema.

## 3. Upgrade: nothing of M2 / M3 was lost

Each upgrade instance was migrated to version 5, seeded as `twin_worker` (1 generation, 1 provenance, 200
observations, 150 simulated assets with 150 geometry versions), described line by line, upgraded, and described
again.

| Check | Result (identical in the three instances) | Status |
|---|---|---|
| Catalog lines before / after | 716 / 1 668 | — |
| Lines present before and absent or different after | **1** | — |
| … explained | `asset_lineage_event_type_check`: the CHECK is re-created with the six existing event types plus `duplicate_correction`, `retirement`, `reinstatement` (a superset — every row that was valid stays valid) | PASS |
| … unexplained | **0** | **PASS** |
| Tables dropped or replaced | 0 | PASS |
| Constraints, indexes, triggers or grants of the baseline lost | 0 | PASS |
| Rows of `asset`, `asset_geometry_version`, `observation`, `provenance`, `dataset_generation`, `asset_xref`, `asset_lineage`, `attribute_assertion` | unchanged (150 / 150 / 200 / 1 / 1 / 0 / 0 / 0) | PASS |
| `wsp_id`, `asset_uid` and `status` of every seeded asset | unchanged (hash of the ordered list equal) | PASS |
| `data_source` rows | 18 → 20 (`footprints.microsoft_global_ml_buildings`, `m4.building_candidates`); existing rows untouched | PASS |
| Identities issued before the upgrade on the new ledger | 150 of 150 | PASS |

The catalog comparison covers every object of the baseline. Additions do not appear in "lost": the new column
`asset_lineage.change_class` and the new triggers on `asset` and `asset_lineage` are extra lines.

## 4. Behaviour demonstrated on every instance (21 probes, each refused or confirmed by the server)

| Requirement | Probe | Result |
|---|---|---|
| `asset_uid` UUID semantics preserved | column types of `asset.asset_uid` / `asset.wsp_id` | `uuid` / `text` |
| `wsp_id` format enforced by the database | insert `wsp:building:lowercase-not-ulid` | refused: `asset_wsp_id_check` |
| … kind bound to the identifier | insert a `wsp:building:…` id as kind `parcel` | refused: `asset_check` |
| No provisional lifecycle status | insert status `provisional` | refused: `asset_status_check` |
| `wsp_id` uniqueness enforced by the database | insert the same id twice | refused: `asset_wsp_id_key` |
| Identifier immutable | `UPDATE asset SET wsp_id` as `twin_worker` and as `twin_owner` | refused: only `status`, `valid_to` may change |
| Identity never silently deleted | `DELETE FROM asset` as `twin_worker` and as `twin_owner` | refused: rows are never deleted |
| A retired / removed identity cannot be reused | a superuser disables the guard and deletes the row; the same id is inserted again | refused: `wsp_identity_ledger_pkey` |
| The ledger cannot be edited | `DELETE FROM wsp_identity_ledger` as `twin_worker` / `twin_owner` | permission denied / append-only |
| A real building identity only through admission | insert an `external_reference` building directly | refused at COMMIT: no admission record |
| No policy is pre-approved | rows in `identity_policy` + `match_validation` | 0 |
| A runtime credential cannot approve a policy | `INSERT INTO identity_policy` as `twin_worker` | permission denied |
| Append-only lineage still enforced | `UPDATE` / `DELETE` on `asset_lineage` as `twin_worker`; `UPDATE` / `TRUNCATE` as `twin_owner` | permission denied / append-only |
| Candidate state separate from asset lifecycle | `m4_candidate` has no `wsp_id`, `asset_uid` or admission column; `asset_status_check` lists only `active`, `retired`, `demolished`, `merged`, `split` | confirmed |
| `twin_api` read-only | `INSERT INTO identity_decision` as `twin_api` | permission denied |

After the probes the privilege audit is still 0 findings on every instance (the guard that the superuser
switched off was switched on again by the probe).

Corrected identities — a duplicate correction, a retirement, a reinstatement, a demolition, a merge — keep
their identifier and stay on the ledger; that is exercised with admitted assets in
`twin/tests/test_identity_admission.py` (`test_the_identifier_is_unchanged_through_every_supported_lifecycle_operation`,
`test_a_duplicate_correction_is_an_administrative_correction_never_a_merge`), which run in the Twin suite.

## 5. Acceptance against §12.1

| # | Criterion | Status |
|---|---|---|
| 1 | Migrations validated on a fresh database and on a database at the current baseline | **PASS** |
| 2 | Three independent disposable instances per path | **PASS** (3 + 3 clusters) |
| 3a | Zero destructive replacement of M2 tables | **PASS** |
| 3b | Zero unexplained loss of constraints, indexes, triggers or privileges | **PASS** (1 change, explained: a widened CHECK) |
| 3c | `asset_uid` UUID semantics preserved | **PASS** |
| 3d | `wsp_id` format and uniqueness enforced by the database | **PASS** |
| 3e | Candidate state separate from asset lifecycle state | **PASS** |
| 3f | Append-only lineage still enforced | **PASS** |
| 4 | Retired or corrected identities cannot be reused or silently deleted | **PASS** |

## 6. Reproduce

```bash
PY=.ci-work/venvs/twin/bin/python; export PYTHONPATH=..
$PY dev/m5/migration_acceptance.py --out ~/somewhere-outside-the-repository     # ≈ 1 minute; exit status 0 = PASS
```

The same properties are asserted in the test suite (`twin/tests/test_identity_evidence.py`:
`test_upgrade_from_the_m2_m3_baseline_keeps_every_object_and_row`,
`test_fresh_install_and_upgrade_give_the_same_schema`; and the existing `twin/tests/test_provisioning.py`, which
provisions three identical fresh databases at the latest version).

## 7. M5.1b: migration `0008` (2026-11-28)

`dev/m5/migration_acceptance.py`, extended to the latest version; evidence
`.ci-work/m5-1b/evidence/migration-acceptance.json` / `.md` (ignored by Git). Six independent disposable
PostgreSQL 14 + PostGIS clusters, as in §2.

| Version | File | SHA-256 | Content |
|---|---|---|---|
| 0006 | `0006_m5_identity_evidence.sql` | `e53bfa39…a8875` — **unchanged** (checked by the script) | as §1 |
| 0007 | `0007_m5_identity_admission.sql` | `c2f2714c…c52d` — **unchanged** (checked by the script) | as §1 |
| 0008 | `0008_m5_identity_hardening.sql` | recorded in the evidence file | additive: 3 trigger functions, 6 triggers, 1 partial unique index, 1 CHECK (`NOT VALID`), 1 view |

| Path | Instances | Applied | Audit findings | Readiness findings (`twin_worker` / `twin_api`) | Probes passed | Status |
|---|---:|---|---:|---|---:|---|
| Fresh install | 3 | 0 → 8 on an empty database | 0 | 0 / 0 | 26 / 26 each | **PASS** |
| Upgrade from a populated schema at 0005 | 3 | 0 → 5, seeded (1 generation, 1 provenance, 200 observations, 150 simulated assets with geometry), then 6, 7, 8 | 0 | 0 / 0 | 26 / 26 each | **PASS** |

- 6 / 6 runs passed; 156 / 156 probes; 72 tables and views per final catalogue (71 + `v_m4_import_accounting`).
- One final catalogue hash across all six: `6859c3278d43f782202475c6db2d1dcafadb995e0f102634e2ae215fbf27a16c`
  (it differs from the M5.1a hash because `0008` adds objects).
- Upgrade: 1 catalogue line changed — the same explained widening of `asset_lineage_event_type_check` as in §3 —
  and **0 unexplained**; `0008` itself changes or removes no existing line. Rows, identifiers and the ledger of
  the seeded assets are preserved (150 of 150).
- The five probes added for `0008`: a non-canonical identifier for an asset that is not simulated is refused; a
  checkpoint for an import that does not exist is refused; a forged source-record cross-reference is refused;
  `twin_worker` cannot disable a seal trigger; `v_m4_import_accounting` exists.

A third path is covered by the test suite rather than by this script — an **M5.1a database (version 7) that
already holds evidence**: `test_an_m5_1a_database_with_evidence_an_admission_and_an_interrupted_import_upgrades_and_resumes`
imports a run and admits a candidate at version 7, interrupts a second import, applies `0008`, and requires:
no row moved or changed, the schema of a fresh install, a clean audit and readiness, the admission intact, and the
interrupted import resumed to completion by importer 1.1.0.

Limit: `asset_wsp_id_canonical_ulid` is `NOT VALID` — existing rows are not re-read by the upgrade. A database
that already held a non-simulated asset with a non-canonical identifier would keep it (none can exist through
an admission: `twin_mint_wsp_id` has always produced canonical ULIDs).
