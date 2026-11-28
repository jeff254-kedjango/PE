# twin — the digital-twin spatial core (Milestone 2)

A separate PostgreSQL / PostGIS database and its tooling. **No server lives here:** the twin API,
tiles and 3D come later (docs/insar-city-digital-twin/07).

| File | Purpose |
|---|---|
| `migrations/0001_foundation.sql`, `0002_assets_observations.sql` | The schema: provenance and lineage, simulation and satellite-product records, observations (incl. field-observation foundation), asset identity, boundaries and coverage (structure only) |
| `migrate.py` | `python -m PE.twin.migrate apply --database twin`: checksummed, versioned migrations behind target-safety gates |
| `schema_check.py` | Readiness (versions, PostGIS, SRIDs, GiST indexes, privileges); every twin process passes it before its first statement |
| `db.py` | Engines for the runtime and migration credentials (timeouts, TLS policy; never `DATABASE_URL`) |
| `publish_insar.py` | The publication boundary: a validated InSAR generation → the twin, with a mandatory `--expect-origin` |
| `ingest_m3.py` | M3 integration: ingests the validator's bundle (`dev/m3qa`) — boundaries of both sources with a code crosswalk, catchments, processing extents, coverage, lineage — only for layers whose QA gate passed |
| `inventory/` | **M4 county-wide building inventory** (batch; DuckDB over GeoParquet, no database server): source ingestion with full accounting, cross-source match / duplicate / merge diagnostics, run-scoped candidates, the 05 §6.1 quality assessor and its reference-data contract — `inventory/README.md`, `docs/insar-city-digital-twin/10-m4-building-inventory.md` |
| `migrations/0006_m5_identity_evidence.sql`, `0007_m5_identity_admission.sql` | **M5.1**: the M4 evidence (source records with deterministic occurrence keys, candidates, members, every evaluated pair, run provenance), the identifier ledger, admission policies and decisions, lifecycle and lineage safeguards |
| `identity/` | **M5.1 permanent asset identity foundation**: resumable, verifiable import of an M4 run (`python -m PE.twin.identity import`), controlled and idempotent admission of a candidate into `asset` under an approved policy, lifecycle operations. No policy is installed: nothing is admitted until the owner approves one. See `identity/README.md` and `docs/insar-city-digital-twin/11-m5-1-identity-foundation.md` |
| `crs_validation.py` | CRS accuracy at representative locations, against an independent geodesic reference |
| `tests/` | 105 tests on throwaway clusters: `ci/test-backend.sh twin` |

Operator procedures: `ops/README.md` (§1 credential map, §2.1 fresh install, §3 backup).
Design and evidence: `docs/insar-city-digital-twin/08-m2-spatial-foundation.md`.
