# Architecture decision records

Each record has these sections:

- Problem
- Decision
- Alternatives considered
- Reasons for selection
- Trade-offs
- Dependencies
- Risks
- Evidence
- Status

Status vocabulary:

| Status | Meaning |
|---|---|
| **Agreed** | Settled |
| **Recommended — awaiting validation** | Proposed and justified; becomes agreed when its named benchmark or test passes |
| **OPEN** | Unresolved; must not be treated as settled |

| ADR | Title | Status |
|---|---|---|
| [ADR-0001](ADR-0001-postgis-operational-duckdb-analytical.md) | PostGIS for operational spatial data; DuckDB + GeoParquet for batch analytics | Recommended — awaiting validation (M2 benchmarks P-01–P-05) |
| [ADR-0002](ADR-0002-crs-and-spatial-indexing.md) | CRS roles and spatial indexing | Recommended — awaiting validation |
| [ADR-0003](ADR-0003-permanent-weespas-identity.md) | Permanent Weespas asset identity with external cross-references | Recommended — awaiting validation (M5) |
| [ADR-0004](ADR-0004-provenance-and-confidence-envelope.md) | Provenance, confidence and bi-temporal assertions | Recommended — awaiting validation |
| [ADR-0005](ADR-0005-object-storage-cog-stac.md) | S3-compatible object storage, COG rasters and a STAC catalogue | Recommended — provider open (Q-02) |
| [ADR-0006](ADR-0006-job-orchestration.md) | Retain Celery + Redis for pipeline orchestration | Recommended — awaiting validation (P-11) |
| [ADR-0007](ADR-0007-frontend-maplibre-deckgl-extend.md) | Extend the MapLibre GL + deck.gl client; defer CesiumJS to an M6 benchmark | Recommended — awaiting validation (M6 benchmark) |
| [ADR-0008](ADR-0008-licensing-strategy.md) | Licensing and share-alike strategy for open sources | OPEN — needs legal review (Q-08) |
| [ADR-0009](ADR-0009-coverage-state-model.md) | Explicit coverage states per layer, admin unit and dimension | Recommended — awaiting validation |
| [ADR-0010](ADR-0010-vector-tile-delivery.md) | MVT from PostGIS plus PMTiles for static layers | Recommended — server implementation open (Q-03) |
| [ADR-0011](ADR-0011-3d-tiles-citymodel.md) | OGC 3D Tiles 1.1 for delivery; CityJSON for exchange | **Approved by the Project Owner (2026-12-03)** for 3D data delivery (3D Tiles 1.1 + glTF / GLB); CityJSON exchange part unchanged (recommended); the renderer is ADR-0007's question |
| [ADR-0012](ADR-0012-authoritative-boundary-source.md) | County boundary source | OPEN — external dependency (Q-01, R-01) |
| [ADR-0013](ADR-0013-rainfall-providers-tamsat-imerg.md) | Rainfall providers: TAMSAT 3.1 and NASA GPM IMERG V07B (CHIRPS kept for M3 history only) | Agreed (owner, 2026-11-30) |
| [ADR-0014](ADR-0014-adaptive-data-contribution.md) | Weespas as an adaptive, multi-purpose geospatial data-contribution platform | Agreed (owner, 2026-11-30) as a principle — not implemented |
| [ADR-0015](ADR-0015-commerce-workstream-m7-m13.md) | Commerce as a first-class workstream distributed across M7 – M13 | Agreed (owner, 2026-12-04) as a milestone allocation — not implemented; detailed rules open (OD-27 … OD-39) |
| [ADR-0016](ADR-0016-programme-extension-m18-m23.md) | Programme extension: the product vision integrated as milestones M13 – M23 | Recorded at the Owner's instruction (2026-12-17) as the planning integration — M18 – M23 as governing scope **OPEN** (OD-46); not implemented |
| [ADR-0017](ADR-0017-two-data-pathways.md) | Two data pathways: development and production share one code path, switched by the environment setting | Owner direction (2026-12-17), implemented as engineering design; no signed Owner decision implied |

The **agreed** baseline from the Milestone 1 brief, §15, is that M1 is documentation-only and existing services, pipelines and frontends are retained. It is recorded here and is not a separate ADR.
