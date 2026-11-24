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
| `crs_validation.py` | CRS accuracy at representative locations, against an independent geodesic reference |
| `tests/` | 105 tests on throwaway clusters: `ci/test-backend.sh twin` |

Operator procedures: `ops/README.md` (§1 credential map, §2.1 fresh install, §3 backup).
Design and evidence: `docs/insar-city-digital-twin/08-m2-spatial-foundation.md`.
