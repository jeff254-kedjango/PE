"""M5.1 — permanent asset identity foundation: persistence of the M4 inventory evidence, and controlled
admission of candidates into the canonical asset registry.

    python -m PE.twin.identity --help

Three identity levels, never conflated (docs/insar-city-digital-twin/11-m5-1-identity-foundation.md):

    level 1  source record   `source_record_key` (srk1:…) — one occurrence of a record in a file of a source release
    level 2  candidate       (`processing_run_id`, `candidate_id`) — a run-scoped grouping made by M4
    level 3  canonical asset `wsp:<kind>:<ULID>` — created only by an admission decision under an approved policy

Importing evidence never creates an asset. Admission is refused without an approved policy; none is installed.
Schema: twin/migrations/0006_m5_identity_evidence.sql, 0007_m5_identity_admission.sql,
0008_m5_identity_hardening.sql.
"""

IMPORTER_NAME = "pe-m5-evidence-importer"
IMPORTER_VERSION = "1.1.0"                          # 1.1.0: M5.1b hardening (twin 0008)
SOURCE_SYSTEM = "m4_inventory"                      # dataset_generation.source_system of an imported M4 run manifest
SUPPORTED_OUTPUT_SCHEMAS = ("pe-m4-inventory/2",)   # the M4 export schema this importer reads
EVIDENCE_CLASSES = ("real_data", "real_data_sample", "artificial_test_fixture")
