# ADR-0005: S3-compatible object storage, COG rasters and a STAC catalogue

- **Decision ID:** ADR-0005
- **Status:** Recommended — provider open (Q-02)
- **Date:** 2026-11-24 (Milestone 1)

## Problem
No object storage exists. Media sits on local disk (`weespas/main.py:218-220`). HyP3 products expire after 14 days (DS-RS-002), and rasters and generations are gitignored local files.

## Decision
S3-compatible object storage for raw data, COG, GeoParquet, tiles, 3D Tiles and evidence. A static STAC catalogue indexes the rasters and generations. Server-side encryption. Backups extended from `ops/backup`.

## Alternatives considered
(a) Local or NFS disks. (b) Rasters in PostGIS. (c) A STAC API server from day one.

## Reasons for selection
(a) has no durability or range-read delivery. (b) bloats the DB. (c) is premature; a static catalogue is enough until search load exists.

## Trade-offs
Provider and data-residency choice is open (counsel).

## Dependencies
ADR-0001; 06 §1.

## Risks
Cross-border transfer rules.

## Evidence
01 §2.3.

**M2 (2026-11-24):** no object-storage provider was introduced (not approved; Q-02 open). The twin
database stores no files; evidence files arrive with M13.

**M3 remediation (2026-11-24):** the slope derivatives and the metric DEM they are computed from are COGs
indexed by a static STAC 1.0 catalogue, as decided here. Because no object-storage provider is approved (Q-02
still open), the assets stay in the M3 derived-products area with local `file://` hrefs — the convention the M3
source-raster catalogue already used; no storage was introduced. Moving them is a re-href once a provider exists.

**M3 final integration (2026-11-24) — clarification.** Migration 0005 adds `raster_asset`, a **register** of each
integrated raster file:

- storage area and relative path (it cannot be absolute and cannot contain `..`);
- SHA-256, size, CRS, a WGS84 footprint, the period covered and provenance.

Pixels are still not stored in the database (ADR-0001). The register is the database-side link to the COG / static
STAC assets, so that queries can answer which files cover a place and time. Storage stays the M3 data and derived
areas until an object-storage provider is approved (Q-02 open); re-homing the assets later changes only the
storage-area mapping.
