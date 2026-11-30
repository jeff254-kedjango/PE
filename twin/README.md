# twin — the digital-twin spatial core

A separate PostgreSQL / PostGIS database and its tooling (Milestone 2), the building inventory (M4), the permanent
identity registry (M5.1, M5.2) and — since M5.2 — **the twin API** (`api/`: `uvicorn PE.twin.api.app:app`). Tiles
and 3D come later (docs/insar-city-digital-twin/07).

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
| `migrations/0009_m5_2_identity_operations.sql`, `identity/registration.py`, `matching.py`, `adjudication.py`, `hierarchy.py` | **M5.2 Workstream 1**: registration and reconciliation of permanent identities, match proposals with their evidence, reviewer adjudication, lifecycle, the property hierarchy (docs/insar-city-digital-twin/12) |
| `migrations/0010_m5_2_identity_hardening.sql` | **M5.2 WS1.b**: hardening of the identity operations — version binding enforced when a decision is applied, row locks in the resolution and hierarchy rules, valid-time and one-building rules of the hierarchy, final states of units, lineage shapes, server-assigned audit columns. Forward-only; `0001`–`0009` untouched ([12 §12a](../docs/insar-city-digital-twin/12-m5-2-identity-operations.md)) |
| `../dev/m5/synthetic_pairs.py`, `synthetic_matching_eval.py`, `identity_db_acceptance.py`, `identity_ops_compare.py` | **M5.2 WS1.b acceptance tools**: a deterministic generator of SYNTHETIC labelled footprint pairs and the evaluation of the matcher on them (synthetic validation — never real-world accuracy); independent database acceptance runs on disposable clusters; a verified like-for-like performance comparison of revisions ([12 §12b, §12d](../docs/insar-city-digital-twin/12-m5-2-identity-operations.md)) |
| `api/audit.py`, `api/limits.py`; `tests/test_twin_api_residual_hardening.py`, `tests/test_database_privilege_boundary.py` | **M5.2 WS1 residual hardening**: structured audit events for every refusal and reviewer operation (never a credential; budgeted against flooding); per-process backstops (failed authentications per client address, decisions per reviewer — the shared limit belongs to the gateway) and trusted-proxy client addresses; tests of the API's security boundary (explicit environment, https to the session authority, no contract in production, `iss` / `aud`, explicit review grant, route inventory) and of the database boundary (role / privilege matrix, the pinned dwelling-privacy gap, a row-security prototype that is NOT shipped). See `../docs/insar-city-digital-twin/m5-2/ws1-residual-hardening-report.md`. |
| `api/` | **M5.2 the twin API** (FastAPI): identity and spatial lookup, references, lineage, proposals, the review queue, reviewer decisions. Reads as `twin_api` (SELECT only); files decisions as `twin_reviewer` (INSERT on two tables); authenticates with Weespas tokens and the Weespas session authority |
| `e2e/` | The identity-review workbench in a real browser against a throwaway stack (`ci/test-twin-e2e.sh`) |
| `crs_validation.py` | CRS accuracy at representative locations, against an independent geodesic reference |
| `tests/` | 105 tests on throwaway clusters: `ci/test-backend.sh twin` |

Operator procedures: `ops/README.md` (§1 credential map, §2.1 fresh install, §3 backup).
Design and evidence: `docs/insar-city-digital-twin/08-m2-spatial-foundation.md`.
