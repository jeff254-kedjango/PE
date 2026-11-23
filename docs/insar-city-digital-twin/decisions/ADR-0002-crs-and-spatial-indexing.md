# ADR-0002: CRS roles and spatial indexing

- **Decision ID:** ADR-0002
- **Status:** Recommended — awaiting validation
- **Date:** 2026-11-24 (Milestone 1)

## Problem
The current code mixes EPSG:4326 and EPSG:32737 (`clip_to_common_grid.py`, `reproject_hyp3.py`) and uses equirectangular approximations (`aois.py:301-309`, `fetch_env_context.py:204`). There is no spatial index beyond commerce GiST and a shapely STRtree.

## Decision
Store in EPSG:4326. Do planar measurement in EPSG:32737, falling back to geodesic `geography` where exactness matters. Western Nakuru (west of 36°E) lies outside zone 37, with an estimated scale error ≲0.2% (NOT MEASURED). Use EPSG:3857 for display only and EGM2008 for heights. Index with GiST everywhere and H3 at res 5 / 9 / 12 for partitioning, coverage and match candidates.

## Alternatives considered
(a) Arc 1960 / UTM 37S (EPSG:21037). (b) Per-zone UTM (36S/37S) split. (c) S2 cells instead of H3.

## Reasons for selection
EPSG:32737 matches the existing InSAR grids, which avoids datum transforms. Arc 1960 needs a datum shift with accuracy at the metre level (NOT VERIFIED). A per-zone split complicates cross-zone features. H3 has mature PostGIS and DuckDB extensions (NOT VERIFIED in M1) and gives uniform-area hexagons for coverage. Open Buildings uses S2 sharding, but that only affects ingest.

## Trade-offs
Planar error in western Nakuru; H3 is an extra dependency.

## Dependencies
PostGIS, PROJ; H3 extension availability on the chosen Postgres host.

## Risks
Survey-grade partner data may arrive in Arc 1960. The transform must then be documented per source.

## Evidence
01 §3.
