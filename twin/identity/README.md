# twin/identity — M5.1 permanent asset identity foundation

Persists the M4 inventory evidence in the twin database and admits candidates into the canonical asset registry
under an approved policy. Backend only: no API, no frontend (M5.2 / M5.3).

Design, schema, rules and limits: `docs/insar-city-digital-twin/11-m5-1-identity-foundation.md`.
Schema: `twin/migrations/0006_m5_identity_evidence.sql`, `0007_m5_identity_admission.sql`,
`0008_m5_identity_hardening.sql` (M5.1b; verified in M5.1c: `docs/insar-city-digital-twin/m5-1/m5-1c-verification.md`).

**M5.1 is not signed off:** the full-scale real-data import has not completed (NOT VERIFIED). It is run once, by
the procedure in `docs/insar-city-digital-twin/m5-1/full-scale-runbook.md`.

| Module | Purpose |
|---|---|
| `keys.py` | identifier rules of the three levels (`source_record_key`, candidate id, `wsp_id`) and what each is stable across; canonical ULID encode / decode / validate |
| `datasets.py` | how each dataset of an M4 run (`pe-m4-inventory/2`) maps to its staging and final table; per-batch checks; read-back |
| `importer.py` | import / resume / replay of one M4 run, reconciliation, verification (`--deep`: every row read back) |
| `preflight.py` | what can be checked before an import writes a row: manifest, files, raw-input provenance, memory, disk, state |
| `sample.py` | a deterministic, stratified sample of a run as a run directory of its own |
| `admission.py` | `admit` (idempotent, one transaction), `decide` (reject / hold_unresolved / reopen), lookups |
| `lifecycle.py` | retire, reinstate, demolish, correct a duplicate, merge into a surviving asset — each with its lineage event |
| `measure.py` | match quality from stored labels; continuity between two runs — measurements, NOT_VERIFIED without a reference |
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
$PY -m PE.twin.identity --help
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

Tests: `twin/tests/test_identity_evidence.py`, `test_identity_admission.py`, `test_identity_hardening.py` (run by
`ci/test-backend.sh twin`). Acceptance and benchmark scripts: `dev/m5/` (disposable clusters; evidence written
outside the repository or under its ignored `.ci-work/`).
