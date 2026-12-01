# twin/identity — permanent asset identity (M5.1 foundation, M5.2 operations)

Persists the M4 inventory evidence in the twin database and admits candidates into the canonical asset registry
under an approved policy (M5.1). M5.2 Workstream 1 makes the registry operational: registration and reconciliation,
cross-source match proposals, reviewer adjudication, lifecycle, the property hierarchy — served by the twin API
(`twin/api/`, launched by `dev/twin-api.sh` on :8005, with the decision worker `dev/twin-adjudications.sh`) and the
identity-review workbench of the twin web client (`InSAR-Final-main/frontend`). Design, rules and limits of M5.2:
`docs/insar-city-digital-twin/12-m5-2-identity-operations.md`.

**Real-world matching accuracy and performance evaluation are deferred until completion of the software engineering
phase. They will require independently labelled reference data and approved performance targets.** For identity this means the matcher's precision and recall on real buildings and the identity-stability
checks across real releases. The synthetic evaluation below is engineering validation, not real-world accuracy. The
reference labels (`match_label_set`, `match_label`) are the first purpose of the planned data-contribution platform
(ADR-0014, ADC-08 … ADC-11).

Design, schema, rules and limits: `docs/insar-city-digital-twin/11-m5-1-identity-foundation.md`.
Schema: `twin/migrations/0006_m5_identity_evidence.sql`, `0007_m5_identity_admission.sql`,
`0008_m5_identity_hardening.sql` (M5.1b; verified in M5.1c: `docs/insar-city-digital-twin/m5-1/m5-1c-verification.md`).

**M5.1 is not signed off:** the full-scale real-data import has not completed (NOT VERIFIED). It is **deferred to
after the software engineering phase** (owner sequencing direction of 2026-12-01) and then run once, by the
procedure in `docs/insar-city-digital-twin/m5-1/full-scale-runbook.md`. The importer itself is verified now on the
representative 120k sample (`dev/m5/import_benchmark.py`; acceptance register §2.1).

| Module | Purpose |
|---|---|
| `keys.py` | identifier rules of the three levels (`source_record_key`, candidate id, `wsp_id`) and what each is stable across; canonical ULID encode / decode / validate |
| `datasets.py` | how each dataset of an M4 run (`pe-m4-inventory/2`) maps to its staging and final table; per-batch checks; read-back |
| `importer.py` | import / resume / replay of one M4 run, reconciliation, verification (`--deep`: every row read back) |
| `preflight.py` | what can be checked before an import writes a row: manifest, files, raw-input provenance, memory, disk, state |
| `sample.py` | a deterministic, stratified sample of a run as a run directory of its own |
| `admission.py` | `admit` (idempotent, one transaction), `decide` (reject / hold_unresolved / reopen), lookups |
| `lifecycle.py` | retire, reinstate, demolish, correct a duplicate, merge into a surviving asset; **M5.2**: refine geometry, extend, remove a source reference, split, merge into a new identity, replace — each with its lineage event |
| `measure.py` | match quality from stored labels; continuity and identity stability between two runs — measurements, NOT_VERIFIED without a reference |
| `registration.py` | **M5.2** `register_run`: create / reconcile / hold every candidate of a run, with the issuance guard; the registry's integrity counts |
| `matching.py` | **M5.2** persistent, version-bound match proposals (candidate ↔ asset, asset ↔ asset); the review-queue rate. Non-authoritative, uncalibrated |
| `adjudication.py` | **M5.2** `submit` (the reviewer credential files a request) and `apply` (the worker decides it): same / different / split / merge / not_a_building |
| `hierarchy.py` | **M5.2** parcels, building parts, restricted dwellings; bi-temporal relations; nothing legal or personal |
| `__main__.py` | the command line |

```bash
PY=.ci-work/venvs/twin/bin/python
export PYTHONPATH=..          # when the checkout directory is called PE; otherwise a temporary alias:
                              #   ALIAS=$(mktemp -d); ln -s "$PWD" "$ALIAS/PE"; export PYTHONPATH=$ALIAS
export TWIN_DATABASE_URL=postgresql+psycopg2://twin_worker@db:5432/twin     # password: PGPASSFILE

$PY -m PE.twin.identity import RUN_DIR --evidence-class real_data     # import; the same command resumes an interrupted import
$PY -m PE.twin.identity preflight RUN_DIR --evidence-class real_data --data-dir PGDATA   # before a long import; writes nothing
$PY -m PE.twin.identity status [--datasets]                           # complete / incomplete (per dataset: expected, checkpointed, outstanding)
$PY -m PE.twin.identity verify RUN_ID --run-dir RUN_DIR --deep        # re-hash, reconcile, read every row back
$PY -m PE.twin.identity import RUN_DIR --evidence-class real_data --replay    # a re-load must store nothing
$PY -m PE.twin.identity outcomes                                      # candidates by identity state
$PY -m PE.twin.identity show --run RUN_ID --candidate CANDIDATE_ID    # candidate, members, decisions, admission
$PY -m PE.twin.identity show --wsp-id wsp:building:…                  # admission record, cross-references, lineage
$PY -m PE.twin.identity register --run RUN_ID --policy POLICY/VERSION --actor WHO   # M5.2: create / reconcile / hold
$PY -m PE.twin.identity match --run RUN_ID                             # M5.2: store match proposals (a repeat stores nothing)
$PY -m PE.twin.identity queue-rate --run RUN_ID                        # review-queue rate with numerator and denominator
$PY -m PE.twin.identity adjudications --watch                          # the worker that applies reviewers' decisions
$PY -m PE.twin.identity integrity                                      # the registry's invariants, counted
$PY -m PE.twin.identity --help
# also: sample (a deterministic sample of a run as a run directory; no database), admit (one candidate under an
# approved policy), decide (reject, hold as unresolved, or reopen a candidate), continuity (what two imported runs
# have in common, level by level), identity (status, validity, history and successors of a permanent identity)
```

Rules the code and the database enforce:

- Importing never creates an asset, a `wsp:` identifier or a cross-reference.
- A file that differs from the run manifest is never read; an unknown dataset is refused, not skipped; a batch
  that fails a check is rolled back and reported with the number of offending rows.
- An import is usable only when it is complete: every dataset, table and integrity count reconciles.
- A batch is stored with its checkpoint or not at all; a checkpoint must continue its dataset's chain (the
  database refuses any other); a row already stored under a batch's key fails the batch.
- The evidence of a completed import is sealed: no candidate, member, footprint key or pair can be added to it.
- A cross-reference to a source record exists only through the admission that rested on it or a duplicate
  correction; a source record has one open cross-reference at most.
- Admission needs an approved policy (`identity_policy`, written by a migration). **None is installed.**
- Automatic cross-source merging needs approved validation evidence (`match_validation`). **None exists.**
- A rejected or unresolved candidate cannot be admitted and stays addressable at candidate level.
- A `wsp_id` is issued once, never changed and never reused; a status change of an admitted asset needs its
  lineage event; a duplicate correction is never a merge.

M5.2 adds, enforced the same way: a match proposal is never an identity decision and its score never a
probability; every proposed match is reviewed (no automatic matching: no validation evidence is approved); a
decision is bound to the evidence it was made on and equals the request an authenticated reviewer filed; one
decision applies per state of the evidence; a candidate resolved to an asset cannot be admitted as another; a
parcel, part or dwelling exists only with its provenance and a dwelling is restricted.

M5.2 WS1.b adds (migration 0010 and the worker): a decision is refused when an asset of its proposal has another
current geometry than the proposal was computed from, whether or not the matcher has run since; a request that
cannot be executed is refused and recorded, never left to block the queue; the assets of a decision are locked for
its duration; a physical merge ends only structures its successor covers; a corrected duplicate is not reinstated
and its units move to the surviving identity; hierarchy relations of one kind do not overlap in valid time and a
dwelling is in one building; an identifier has one spelling and nothing after it. `integrity` counts nine
invariants (three of the hierarchy).

Validation of matching uses SYNTHETIC labelled pairs (`dev/m5/synthetic_pairs.py`, evaluated by
`dev/m5/synthetic_matching_eval.py`): controlled ground truth, reproducible, and not real-world accuracy —
operational matching quality stays NOT VERIFIED until an approved, independently labelled real reference sample
exists (12 §12b). A staff-operated reference-data upload and calibration workflow is planned and not implemented
(12 §12c).

Tests: `twin/tests/test_identity_evidence.py`, `test_identity_admission.py`, `test_identity_hardening.py`, and for
M5.2 `test_identity_registry_ops.py`, `test_identity_matching.py`, `test_identity_adjudication.py`,
`test_property_hierarchy.py`, `test_twin_api.py`, `test_identity_ws1b_hardening.py`, `test_twin_api_hardening.py`,
`test_identity_m5_2_migration.py`, `test_synthetic_pairs.py`, and for the M5.2 WS1 hardening
`test_identity_import_injection.py`, `test_twin_api_residual_hardening.py`, `test_twin_api_rate_limit_atomicity.py`,
`test_database_privilege_boundary.py` (run by `ci/test-backend.sh twin`); the browser suite `twin/e2e/`
(`ci/test-twin-e2e.sh`). Acceptance and benchmark scripts: `dev/m5/` (disposable clusters; evidence written
outside the repository or under its ignored `.ci-work/`).
