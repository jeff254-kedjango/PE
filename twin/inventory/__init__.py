"""M4 — county-wide building inventory (batch; DuckDB over GeoParquet, ADR-0001).

    python -m PE.twin.inventory --help

Design, contracts and evidence: twin/inventory/README.md (the planned 10-m4-building-inventory.md was never written).
Nothing here mints a permanent identity (`wsp:` IDs belong to M5) or writes to a database server.
"""

PIPELINE_NAME = "pe-m4-building-inventory"
PIPELINE_VERSION = "1.3.1"                    # 1.3.1: the project-held reader keeps only the contracted properties
                                              # (ingest.PROJECT_RETAINED_PROPERTIES; privacy) — project rows only.
                                              # 1.3.0: optional fourth source `project` (project-held footprints, D-1); rows of a
                                              # run that does not select it are unchanged. 1.2.2: R2 follow-up; 1.2.1: R2 hardening
RUN_IDENTITY = "pe-m4-run-identity/2"         # what processing_run_id hashes (pipeline.run_identity): /2 the MAJOR version
                                              # only — MINOR/PATCH releases keep the id; /1 hashed the version and the code
OUTPUT_SCHEMA = "pe-m4-inventory/2"           # /2: source_occurrences, variant bucket, OSM relation + shared-origin diagnostics
MATCH_RULESET = "m4-rule-baseline/1"          # PROVISIONAL, uncalibrated (04 §3.3)
REFERENCE_CONTRACT = "pe-m4-reference-sample/1"
ASSESSMENT_SCHEMA = "pe-m4-quality-assessment/3"   # /3: exact maximum-cardinality assignment (R2); /2: one-to-one, greedy
