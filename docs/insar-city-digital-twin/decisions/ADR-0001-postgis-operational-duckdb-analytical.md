# ADR-0001: PostGIS for operational spatial data; DuckDB + GeoParquet for batch analytics

- **Decision ID:** ADR-0001
- **Status:** Recommended — awaiting validation (M2 benchmarks P-01–P-05)
- **Date:** 2026-11-24 (Milestone 1)

## Problem
The twin needs concurrent, constrained, indexed spatial reads and writes for identity, coverage and review queues. It also needs county-wide batch analytics. Today PostGIS exists only in commerce (`commerce/models/geo.py`). Weespas has no PostGIS (`weespas/models/property.py:111-112`). InSAR analytics run in DuckDB over Parquet (`InSAR-Final-main/backend/scripts/init_db.sql`).

## Decision
Add a new `twin` PostgreSQL/PostGIS database for operational spatial data and identity. Keep DuckDB over GeoParquet for batch analytics and InSAR generations. Publish only the summary attributes that interactive queries need into PostGIS.

## Alternatives considered
(a) Move everything, InSAR included, into PostGIS. (b) DuckDB only, serving interactively. (c) A cloud data warehouse. (d) Add PostGIS tables to the existing Weespas or commerce DB.

## Reasons for selection
PostGIS gives GiST, RLS, constraints and the existing ops tooling (`ops/db/privileges.py`, `ops/backup/pg_backup.py`). DuckDB is already proven in the InSAR pipeline and is good at columnar batch work. (a) would rewrite a working pipeline without justification. (b) lacks concurrent writes and RLS. (c) adds cost and vendor dependency. (d) couples twin data to the marketplace and commerce lifecycles.

## Trade-offs
Two stores means a publication step and a consistency window. One more database to operate.

## Dependencies
ADR-0005 (object storage holds the GeoParquet); ops role and backup extension.

## Risks
Publication lag between the lake and PostGIS; schema drift (the existing drift between `init_db_expanded.sql` and `init_db.sql` is a warning).

## Evidence
01 §2.3; `dev/bench/RESULTS.md:692` (AOI-scale InSAR geospatial P95 150 ms; not county evidence).

**M2 (2026-11-24):** implemented as a separate `twin` database (PostgreSQL 14.24 / PostGIS 3.2.0) with
its own role model and versioned migrations; the publication boundary (`twin/publish_insar.py`)
moves only building-level summaries from the DuckDB / Parquet generations, which remain the analytical
store. Database-layer benchmarks on simulated data: [08 §10](../08-m2-spatial-foundation.md#10-performance-measured-database-layer-simulated-data).
The API-level targets (P-01…P-05) are not yet measurable (no API).
