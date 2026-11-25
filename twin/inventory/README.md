# twin/inventory — M4 county-wide building inventory

Batch pipeline (DuckDB over GeoParquet, ADR-0001) that turns the acquired footprint sources into a
traceable, multi-source **candidate** inventory for Nairobi, Nakuru and Mombasa counties, plus the
05 §6.1 quality assessor. It writes files only — no database server, no permanent identity (M5).

Design, schemas, contracts, evidence: `docs/insar-city-digital-twin/10-m4-building-inventory.md`.

| Module | Purpose |
|---|---|
| `config.py` | counties, source registry (source id, catalogue ref, licence record), parameters — all PROVISIONAL / PROPOSED |
| `raw.py` | read-only view of the acquisition: snapshot, manifest checksums, independent OSM / boundary evidence, PBF header, quadkeys |
| `ingest.py` | boundaries and processing extent (ADR-0012 union), per-source staging, geometry normalisation, county membership, accounting |
| `matching.py` | cross-source pairs and features (04 §3.3), rule-based confidence, duplicate / merge / conflict flags, run-scoped candidates, H3 frame |
| `reports.py` | accounting, coverage (three dimensions kept apart), geometry validation, matching diagnostics, licensing, performance |
| `quality.py` | reference-data contract `pe-m4-reference-sample/1`, the §6.1 metrics and statuses, the reviewers' sample design |
| `pipeline.py` | stages, resume, deterministic exports, run manifest, run comparison |

## Environment

The twin virtualenv (`ci/constraints/twin.txt`, which pins `duckdb`). DuckDB's `spatial` and `h3`
extensions are fetched from DuckDB's extension repository on first use and cached per user; their
versions are part of every run's identity.

```bash
source ci/lib.sh && pe_setup_venv twin        # once: creates .ci-work/venvs/twin from the lock
```

## Commands (from the repository root)

`PE` must be importable, as for every twin tool: `PYTHONPATH=..` works when the checkout directory is
named `PE`.

```bash
PY=.ci-work/venvs/twin/bin/python; export PYTHONPATH=..
OUT=~/.local/share/pe-m4-derived-<your-unique-suffix>        # never inside the raw acquisition

$PY -m PE.twin.inventory verify-sources [--gzip]              # recalculate and compare raw checksums (read-only)
$PY -m PE.twin.inventory run --out-root "$OUT"                # full three-county run → prints RUN_DIR=…
$PY -m PE.twin.inventory run --out-root "$OUT" --resume RUN_DIR   # continue a failed execution
$PY -m PE.twin.inventory summary RUN_DIR [--county nairobi | --report coverage]
$PY -m PE.twin.inventory sample-design RUN_DIR --seed SEED    # H3 res-9 cells for the reviewers
$PY -m PE.twin.inventory assess RUN_DIR [--reference REF_DIR] # 05 §6.1; without --reference → NOT_VERIFIED
$PY -m PE.twin.inventory compare RUN_DIR_A RUN_DIR_B          # reproducibility of two executions
```

Raw data: `$PE_M4_DATA_ROOT` or `~/.local/share/pe-m4-building-inventory` (never written to; a run
fails if any raw file differs after it). Cross-check boundary: the M3 OCHA COD-AB acquisition when
present (`--no-crosscheck-boundary` to run on geoBoundaries alone, recorded as a limitation).

## Rules the code enforces

- Every input record is `included`, `excluded` with a reason, outside the extent, or a counted exact
  duplicate; a run with one unaccounted record fails.
- A file whose SHA-256 differs from the acquisition manifest is never ingested.
- Source geometry is kept verbatim next to the normalised geometry; unknown values stay NULL.
- Nothing is merged: candidates are run-scoped groupings of source footprints, and anything short of
  an unambiguous one-per-source agreement is labelled for review.
- An execution never overwrites another; equal inputs + versions give the same `processing_run_id`
  and the same rows.
- Quality statuses are PASS / FAIL only on a sufficient, independent, approved reference sample.
  No reference → NOT_VERIFIED; contract violation → BLOCKED; artificial fixture → NOT_VERIFIED.

## Tests

```bash
ci/test-backend.sh twin                                    # the whole twin suite (PostgreSQL + PostGIS needed)
ci/test-backend.sh twin tests/test_inventory.py            # the M4 tests only (artificial fixtures, no real data)
```
