"""M4 — county-wide building inventory (batch; DuckDB over GeoParquet, ADR-0001).

    python -m PE.twin.inventory --help

Design, contracts and evidence: docs/insar-city-digital-twin/10-m4-building-inventory.md.
Nothing here mints a permanent identity (`wsp:` IDs belong to M5) or writes to a database server.
"""

PIPELINE_NAME = "pe-m4-building-inventory"
PIPELINE_VERSION = "1.1.0"                    # 1.1.0: M4 remediation R1 (occurrences, OSM roles, shared origin)
OUTPUT_SCHEMA = "pe-m4-inventory/2"           # /2: source_occurrences, variant bucket, OSM relation + shared-origin diagnostics
MATCH_RULESET = "m4-rule-baseline/1"          # PROVISIONAL, uncalibrated (04 §3.3)
REFERENCE_CONTRACT = "pe-m4-reference-sample/1"
ASSESSMENT_SCHEMA = "pe-m4-quality-assessment/2"   # /2: one-to-one matching, reference-aware duplicates, conventional median
