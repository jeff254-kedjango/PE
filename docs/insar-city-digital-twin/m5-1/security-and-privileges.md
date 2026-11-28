# M5.1 — security and privilege impact

> What M5.1 changes in the security posture of the Twin database, and what it leaves exactly as M2 defined it
> (08 §4–§5, 06). Each statement names the test or probe that exercises it. Tests run on throwaway PostgreSQL
> clusters with trust authentication on the loopback only; no credential exists in any new file.

## 1. Summary

| Requirement (assignment §10) | State | Evidence |
|---|---|---|
| `twin_api` stays read-only | PASS | `test_api_role_stays_read_only_and_can_read_the_identity_evidence`; migration acceptance probe |
| `twin_api` not broadened | PASS — SELECT only on every new table and view (default privileges of the model) | privilege audit = 0 findings on 6 acceptance instances and in `test_privilege_model_is_clean_after_an_import` |
| Imports and identity writes use `twin_worker` | PASS — no new role, no new grant mechanism | `python -m PE.twin.identity` connects through `db.runtime_engine()` |
| Schema changes only under the migration credential | PASS — migrations `0006`, `0007` applied by `PE.twin.migrate`; `twin_worker` cannot create an index, a table, a function, or disable a trigger | `test_worker_cannot_rewrite_evidence_or_approve_its_own_policy`; the existing M2 matrix in `test_privileges.py` |
| Append-only `asset_lineage` preserved | PASS — the M2 trigger and revoke are untouched; a validation trigger is added | `test_a_status_change_needs_its_lineage_event_and_lineage_is_append_only`; acceptance probes (worker and owner) |
| Fail-closed connection and readiness | PASS — the readiness gate now also requires the 35 new tables, the candidate GiST index and the 11 new guards | `schema_check.ready()` = 0 findings as `twin_worker` and `twin_api`; `test_batched_readiness_checks_…` (existing) |
| No fallback to Weespas / Commerce URLs | PASS | `test_command_line_import_status_verify_and_inspection` (with only `DATABASE_URL` set the command exits 2) |
| No credentials in logs, docs or test output | PASS by construction — the URL is read from the environment and never printed; the importer logs paths and counts only | code: `twin/identity/__main__.py`; `ci/security.sh` (gitleaks, bandit) was **not run** in this environment: NOT VERIFIED |
| Disposable databases and scoped credentials in tests | PASS | `twin/tests/conftest.py` clusters; `dev/m5/common.py: BenchCluster` |
| No bypass of row-level, source-level or ownership protections | PASS — no `SECURITY DEFINER` function, no ownership change, no RLS change | `test_privilege_model_is_clean_after_an_import` (0 `prosecdef` functions); audit |
| No privileged shortcut for M5.2 to depend on | PASS — every write path is an ordinary `twin_worker` statement checked by triggers; policies are out of the runtime's reach | §3 |

## 2. Privileges on the new objects

| Object group | `twin_worker` | `twin_api` | `twin_backup` | `twin_owner` (migrations) |
|---|---|---|---|---|
| Evidence tables (17): `m4_run`, `m4_import_dataset`, `m4_import_batch`, `m4_import_event`, `source_release`, `source_file`, `source_record`, `m4_source_occurrence`, `m4_source_footprint`, `m4_footprint_key`, `m4_rejected_record`, `m4_candidate`, `m4_candidate_member`, `m4_match_pair`, `m4_shared_origin_pair`, `m4_coverage_flag`, `m4_diagnostic_record` | SELECT, INSERT | SELECT | SELECT | owner; UPDATE / DELETE / TRUNCATE refused by trigger |
| `m4_import` | SELECT, INSERT, UPDATE (guard: close once), DELETE granted but refused by the guard | SELECT | SELECT | guard binds it too |
| Staging `m4_stage_*` (9, UNLOGGED) | SELECT, INSERT, UPDATE, DELETE (no TRUNCATE) | SELECT | SELECT | owner |
| Identity tables (6): `wsp_identity_ledger`, `identity_decision`, `identity_admission`, `identity_admission_member`, `match_label_set`, `match_label` | SELECT, INSERT (ledger: only through an `asset` insert) | SELECT | SELECT | owner; append-only by trigger |
| `identity_policy`, `match_validation` | SELECT | SELECT | SELECT | **the only writer** |
| Views `v_source_record`, `v_m4_import_status`, `v_candidate_identity`, `v_identity_admission`, `v_match_label_measure` | SELECT | SELECT | SELECT | owner |
| Functions `twin_source_record_key`, `twin_mint_wsp_id`, `twin_candidate_state`, trigger functions | EXECUTE (PostgreSQL default); all run with the caller's rights | same | — | owner |

These follow from `ops/db/privileges.py`: the 23 append-only tables are added to `TWIN.append_only`, the two
policy tables to `TWIN.migration_only`, and 11 guards to `TWIN.guards`. `apply_grants`, `audit`,
`runtime_self_check` and `backup_self_check` are unchanged code; they now cover the new objects.

`DELETE` on `m4_import` and the four DML privileges on the staging tables are what the model grants every
mutable table. The guard refuses the delete of an import; the staging tables hold nothing between transactions.

## 3. What a runtime credential cannot do (new in M5.1)

| Attempt as `twin_worker` | Refused by |
|---|---|
| Rewrite or delete evidence (candidates, members, pairs, source records, runs, checkpoints) | no UPDATE / DELETE privilege; the owner role is stopped by `twin_append_only` |
| Reopen or delete a completed import, or change its manifest hash | `trg_m4_import_guard` |
| Insert, change or withdraw an admission policy or a validation approval | no INSERT / UPDATE / DELETE privilege (`migration_only`) |
| Admit without a policy, outside a policy, from an incomplete import, a rejected or unresolved candidate, a cross-source group without validation, a sample or fixture under a production policy | `trg_identity_decision_check` |
| Create a non-simulated building without an admission | `trg_asset_admission_required` (COMMIT) |
| Commit an admit decision without its asset, or an admission without members, geometry and references | deferred `…_complete` triggers |
| Issue an identifier a second time, edit or delete the ledger, or write the ledger directly | ledger primary key; no UPDATE / DELETE; `trg_wsp_identity_ledger_guard` |
| Change `wsp_id`, `asset_uid`, `kind`; delete an asset | M2 `trg_asset_guard` (unchanged) |
| Revive or re-date an admitted asset in a final state; change a status without its lineage event | `trg_asset_lifecycle_check`, `trg_asset_status_lineage` |
| Change or delete a lineage event; record one naming an asset that does not exist | M2 append-only; `trg_asset_lineage_check` |
| Disable any of these triggers, create an index, truncate a table | not the owner (M2 model) |

A superuser can disable a trigger. Even then an issued identifier cannot be issued again while the ledger row
exists (`test_an_issued_identifier_is_never_available_again_even_after_physical_deletion`).

## 4. Transaction and concurrency controls

- One advisory **transaction** lock per candidate serialises decisions; taken by the service and again by the
  decision trigger, so a caller that bypasses the service is serialised too. 25 concurrent attempts create one
  asset (`test_25_concurrent_attempts_create_exactly_one_identity`, both with one key and with 25 keys).
- One advisory **session** lock per run stops a second importer of the same run
  (`test_a_concurrent_import_of_the_same_run_is_refused`).
- Uniqueness is in the database: `asset.wsp_id`, the ledger, `identity_admission (run_no, candidate_id)`,
  `idempotency_key`, `decision_uid`, `identity_admission_member.source_record_key`.
- The importer sets `statement_timeout` (default 900 s) and `work_mem` (256 MB) for its own transactions with
  `SET LOCAL`; the lock and idle-in-transaction limits of `twin/db.py` apply unchanged. It also sets two
  transaction-local custom settings (`twin.m4_import_uid`, `twin.m4_batch_no`) that only supply defaults for the
  staging tables' bookkeeping columns.

## 5. Residual risks (not removed by M5.1)

| Risk | Why it remains | Recommendation |
|---|---|---|
| `actor` of a decision and of a lifecycle change is text supplied by the caller; the database records the role (`recorded_by`), not a person | There is no authenticated subject before the M5.2 API | M5.2: pass the introspected Weespas subject; owner decision D-8 |
| One writer role (`twin_worker`) for publication, ingestion, evidence import and identity decisions | The M2 model (08 D-M2-1) | Split per process kind in M5.2 (D-8) |
| A holder of `twin_worker` can insert evidence rows of an invented run labelled `real_data` | INSERT on evidence tables is what an importer needs; the database cannot tell a real run from a fabricated one | Admission still needs a migration-written policy; keep the credential scoped to the import host; D-8 |
| A holder of `twin_worker` can insert `asset_xref` rows for an existing asset directly | M2 grant, unchanged | Integrity is checked (`verify`, the orphan queries of `test_no_orphans_…`), not enforced; consider a guard when M5.2 defines other reference kinds |
| Simulated assets and asset kinds other than `building` can be inserted without an admission | The admission rule covers what M5.1 governs | Extend per kind when its admission basis exists |
| Licences of the footprint sources are not verified; no internal-use authorisation is recorded | ADR-0008 open | Owner decision D-4 |
| `ci/security.sh` (gitleaks, bandit, dependency audit) was not executed here | The tools virtualenv is not present in this environment | Run it in the promotion workflow; statements built from constants are annotated `# nosec B608` |
| Evidence of an abandoned, incomplete import stays in the database | Append-only evidence has no delete path | Finish the import; it is unusable until then |

## 6. Privacy

M5.1 stores source footprints and their open-data attributes, run metadata, and decisions. It stores no owner,
occupant, contact, dwelling or interior data, and creates no link between a building and a listing, a shop or a
person. The DPIA gate of 06 for dwellings is not triggered.

## 7. M5.1b: security and privilege acceptance (2026-11-28)

`dev/m5/security_acceptance.py` — one disposable cluster, a database provisioned and migrated as production
(schema version 8), an artificial M4 run imported as `twin_worker`, one candidate admitted under an explicit
TEST policy; evidence `.ci-work/m5-1b/evidence/security-acceptance.json` / `.md`. **Status: PASS.**

| Check | Result |
|---|---|
| Privilege audit (`ops/db audit`) before / after the probes | 0 / 0 findings |
| Readiness as `twin_worker` / `twin_api` | 0 / 0 findings |
| Effective privileges (`has_table_privilege`, 5 privileges) | 45 objects × 4 roles = 180 cells; 0 differ from the role model |
| Probes executed against the server | 131 (owner 19, `twin_worker` 50, `twin_api` 31, `twin_backup` 31); 0 failed |
| Default privileges on a table created by a future migration | `twin_worker` SELECT / INSERT / UPDATE / DELETE; `twin_api` and `twin_backup` SELECT only — PASS |
| `SECURITY DEFINER` functions of the schema | 0 |
| Secrets scan (private keys, credentials in URLs, quoted secrets) of the M5 sources, documents and the evidence directory | 79 files, 0 hits. `ci/security.sh` (gitleaks, bandit, dependency audit) was still **not run** — its tools environment is absent here: **NOT VERIFIED** |

What the probes establish, per role:

- **`twin_api`, `twin_backup`** read every identity table and view and can write nothing: DELETE and TRUNCATE on
  twelve tables, a policy, a decision, an asset, a checkpoint, a table — all refused.
- **`twin_worker`** cannot write, change or withdraw a policy or a validation approval; cannot create a real
  building without an admission, commit an admit decision without its admission, or admit under a policy that
  does not exist; cannot write the ledger; cannot update or delete evidence, decisions, admissions or lineage;
  cannot reopen or delete an import; cannot change or delete an identifier or change a status without its lineage
  event; and — new in `0008` — cannot add a checkpoint to a completed import, add a candidate or pair to a
  completed run, forge a source-record cross-reference, or issue a non-canonical identifier. It cannot disable,
  drop or replace any of these rules, create an index or a table, truncate, or become the owner role.
- **The owner role** (what a migration runs as) holds every privilege and is still bound by the guards: it cannot
  delete or truncate the append-only tables, delete an asset or an import, or add to sealed evidence. It is the
  only role that can write a policy.

Two residual risks of §5 are closed by `0008`:

| Residual risk of M5.1a | Now |
|---|---|
| A holder of `twin_worker` can insert `asset_xref` rows for an existing asset directly | For source records (`srk1:` keys): refused unless the asset's own admission rested on the record, or a duplicate correction carries it; one open reference per record. Other reference kinds are still an ordinary insert (M5.2 defines them) |
| A holder of `twin_worker` can insert evidence rows … | Still true for an **invented run** (a new `processing_run_id`) and for an import that is open. No longer true for a run whose import is complete: its candidates, members, footprint keys and pairs are sealed. Admission still needs a migration-written policy |

Found and left as it is (documented, not changed): the role model grants a **view** what it grants a mutable
table, so `twin_worker` holds INSERT / UPDATE / DELETE on the six identity views. None of them is updatable (each
is a join or an aggregate; the acceptance script checks `is_updatable` and tries a DELETE through each). A future
single-table view would be writable through its owner's rights: such a view must be listed as append-only in the
role model when it is added.

Concurrency controls added: a second importer can wait for the run's lock (`--wait-for-lock-s`) instead of being
refused at once — after a killed importer its server backend holds the lock until it has rolled back.
