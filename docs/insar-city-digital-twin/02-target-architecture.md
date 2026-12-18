# 02 — Target architecture and system boundaries

> Status: **PROPOSED**. This document describes architecture that does not exist yet. Existing
> components are referenced from the audit in [01](01-current-state-audit.md).
>
> **Principle: extend what works.** The InSAR pipeline, DuckDB/Parquet generations, the
> MapLibre + deck.gl client, Weespas identity, and the commerce PostGIS service are retained. The
> architecture adds:
>
> 1. a county-wide spatial foundation;
> 2. an identity registry;
> 3. object storage and a catalogue;
> 4. tile and 3D delivery.
>
> It does not replace any of the retained components.

Diagrams:

- [System context](diagrams/01-system-context.md)
- [Containers](diagrams/02-container-architecture.md)
- [Data lifecycle](diagrams/03-data-lifecycle.md)
- [Identity ERD](diagrams/04-asset-identity-erd.md)
- [Trust boundaries](diagrams/05-security-trust-boundaries.md)

## 1. Scope and non-goals

**In scope:** the complete administrative territories of Nairobi, Mombasa and Nakuru counties. For
hydrology, scope extends to the full upstream catchments that drain into them.

**Not in scope for the architecture:**

- Mobility dispatch. It stays as it is and is only a future consumer of the road network.
- The billing model, which `billing_architecture.md` already covers.
- A choice of commercial customer.

## 2. Container view (target)

| Container | Status | Responsibility | Technology | Builds on |
|---|---|---|---|---|
| **Spatial core DB** (`twin` database) | New (M2) | Admin boundaries, coverage registry, identity registry, asset geometry versions, xrefs, provenance, attribute assertions | PostgreSQL 14+ / PostGIS 3, `h3` extension optional | Same Postgres operational practices as Weespas/commerce (`ops/db/privileges.py`, `ops/backup/pg_backup.py`) |
| **Analytical lake** | Extend | County-wide bulk vectors and rasters, InSAR generations, model outputs | GeoParquet (partitioned by county + H3 res 5), COG, DuckDB for batch SQL | `InSAR-Final-main/backend/scripts/datasets.py` generation lifecycle |
| **Object storage** | New (M2) | Raw acquisitions, COGs, GeoParquet, tiles, 3D Tiles, evidence files | S3-compatible API (provider open, ADR-0005) | Replaces local `UPLOAD_DIR` for twin evidence only |
| **STAC catalogue** | New (M2) | Searchable index of rasters, scenes and generations, with provenance | STAC JSON (static catalogue first; API later if needed) | — |
| **Processing workers** | Extend | Ingest → validate → transform → publish jobs | Celery + Redis, as InSAR and Weespas already use (`pipeline/tasks.py`, `weespas/core/celery_app.py`); one queue per workload class | ADR-0006 |
| **Spatial API** | New (M2), a module set, not a fleet | Point identification, bbox/feature queries, coverage reports, asset lookup, provenance | FastAPI (house standard) over PostGIS | Pattern of the InSAR read API (`backend/app/main.py`) |
| **Tile service** | New (M2) | MVT vector tiles from PostGIS; static PMTiles for slow-changing layers; raster tiles from COG | Server choice open (ADR-0010) | `pmtiles` already in the InSAR frontend |
| **3D tile builder** | New (M6) | Builds OGC 3D Tiles 1.1 (glTF) for LoD1 county-wide and LoD2 where data exists | Batch job; tool choice open | ADR-0011 |
| **InSAR read API + control** | Retain | Existing bundle and building endpoints; later re-keyed to `wsp:` IDs | as-is | `InSAR-Final-main/backend/app/main.py` |
| **Weespas API + authority** | Retain | Identity provider, roles, listings, flags; becomes the authz source for twin access classes | as-is | `weespas/main.py`, `authority_app.py` |
| **Commerce API** | Retain | Shops become `business_location` xrefs | as-is | `commerce/main.py` |
| **Twin web client** | Extend | 2D/2.5D/3D/4D views | InSAR frontend (MapLibre ^4.5 + deck.gl ^9) | ADR-0007 |
| **Weespas frontend** | Retain | Embeds or deep-links twin views | Leaflet stays for low-end flows | — |

**No new microservices are introduced in M1.** Spatial API and tile service are proposed as one
deployable (`twin-api`) in M2. They should be split only if load tests in
[05](05-performance-and-quality-specification.md) show that is necessary.

## 3. Data store roles (ADR-0001)

| Workload | Store | Why |
|---|---|---|
| Transactional asset identity, xrefs, review queues, coverage state | PostGIS | Concurrent writes, constraints, GiST, row-level security, existing ops tooling |
| Interactive bounded queries (≤ 5,000 features per response) | PostGIS | Indexed latency targets in 05 §3 |
| County-wide batch analytics (matching ~10⁶–10⁷ footprints, zonal stats, InSAR joins) | DuckDB over GeoParquet | Already the InSAR engine; columnar scans; no server load on the operational DB |
| Rasters (DEM, land cover, flood depth, InSAR velocity) | COG in object storage, indexed in STAC | Range reads; no raster-in-DB bloat |
| Large immutable vector releases | GeoParquet in object storage | Reproducible generations; checksummed |
| Visual delivery | MVT / PMTiles / 3D Tiles | Client never receives whole datasets (contrast: today's whole-AOI bundle, `main.py:78`) |

The InSAR DuckDB generations are **not migrated** into PostGIS. Only the per-building summary
attributes needed for interactive queries are published into PostGIS, as attribute assertions with
provenance, at M7.

## 4. Geographic architecture

### 4.1 County boundaries

- **Target:** 100% of the administrative area of each of the three counties.
- **Interim source (M2):** geoBoundaries KEN ADM1 (DS-ADM-001), cross-checked against OCHA COD-AB
  (DS-ADM-002). This is subject to the licence verification in
  [03 §4](03-data-source-catalogue.md#4-verification-backlog-blocking-items).
- **Authoritative source:** Survey of Kenya / county government (DS-ADM-006). This is
  partner-dependent (R-01).
- Every boundary row stores `source_id`, `source_version`, `legal_status` and `valid_from`.
- When sources disagree, keep both. Report the symmetric-difference area per county. Treat the
  **union** as the processing extent, so no part of the county is excluded. Use the selected
  source's polygon for the reporting denominator.

### 4.2 Hierarchy

The hierarchy is `country → county (3) → sub_county → ward → locality`.

- Wards come from geoBoundaries ADM3 (third-party derived, 2020) until an IEBC/Survey of Kenya
  source is obtained.
- Sub-counties come from COD-AB ADM2.
- Nesting is validated: each child is ≥ 99.5% inside its parent (provisional). Slivers are
  reported, not silently clipped.

### 4.3 CRS, transformation and indexing (ADR-0002)

**CRS roles:**

| Role | CRS | Used for |
|---|---|---|
| Storage and exchange | EPSG:4326 | GeoParquet, PostGIS `geometry(…,4326)` |
| Planar metric | EPSG:32737 | Area, buffers, matching, InSAR grids |
| Web display | EPSG:3857 | Tiles only; never stored or analysed |
| Heights | EGM2008 orthometric | Copernicus DEM vertical datum; ellipsoidal heights converted on ingest. **Stored and shown** heights stay orthometric |
| 3D scene positions | WGS 84 ellipsoidal (EPSG:4979) | OGC 3D Tiles regions, transforms and vertices, and the 3D terrain tiles: h = H + N, N the EGM2008 geoid undulation at the position (2.5′ grid, bilinear) — owner approval 2026-12-04; the orthometric source value is kept beside it ([14 §13](14-m6-3d-twin-baseline.md)) |

**Zone-edge caveat:** western Nakuru County lies west of 36°E, outside UTM zone 37. Planar
measurements there carry a scale error. It is estimated at ≲0.2% in linear terms, but that is NOT
MEASURED. Where exact lengths or areas matter, use geodesic `geography` functions.

**Transformation rules:**

- Reproject on ingest, once, with PROJ.
- Record the source CRS and transform pipeline in provenance.
- Never resample rasters twice.
- Analysis grids snap to the source raster grid. InSAR keeps its native grid (current practice,
  `clip_to_common_grid.py`).

**Spatial indexing:**

- GiST on all geometries.
- H3 cell columns at:
  - res 5 for partitioning,
  - res 9 for coverage and aggregation,
  - res 12 for match candidate generation.
- These resolutions are proposed. H3 is absent today.
- Bounded queries always carry a bbox and a maximum feature count.

### 4.4 Coverage model

A coverage record is kept per **(layer, admin unit, dimension)**.

The admin unit is a county, sub-county or ward. The dimension is one of:

| Dimension | Measures |
|---|---|
| `geographic` | Fraction of the unit's area inside the layer's acquired extent |
| `inventory` | Fraction of expected assets present, estimated from the independent reference sample (05 §6) |
| `analytical` | Fraction of the area or assets with a computed result |
| `quality` | Fraction validated against reference data |
| `freshness` | Age of the newest observation compared with the layer's freshness SLA |

The coverage state is one of:

1. `not_acquired`
2. `acquisition_requested`
3. `acquired`
4. `processing`
5. `processed_awaiting_qc`
6. `validated`
7. `validated_with_limitations`
8. `outdated`
9. `restricted`
10. `unavailable`

Each record also stores the numeric fraction, the date evaluated, the evidence reference and the
limitations text.

**Rules:**

- A basemap or boundary layer covering an area **does not** change any analytical layer's state.
- A query for a location whose analytical state is not `validated*` returns the coverage state
  instead of a value. It must never return "low risk" or "safe".
- A UI legend always distinguishes `not observed` from low values. The Weespas resolver already
  follows this precedent (`weespas/services/insar_verify_tasks.py` never treats `unavailable` as
  safe).

### 4.5 Natural systems across boundaries

- Catchments come from HydroBASINS (DS-ENV-005), cut at the level needed. Watercourses come from
  HydroRIVERS / OSM.
- The **processing extent** for any hydrological or landslide model is the union of:
  - the county,
  - every upstream catchment intersecting the county,
  - a 2 km terrain buffer (provisional), to remove edge artefacts in slope and flow computation.
- Results are **reported** clipped to the county. The full processing extent is retained in
  provenance.
- `natural_unit ↔ admin unit` relations store intersection area fractions (see
  [04 §2](04-spatial-asset-data-model.md#2-entity-catalogue)).

### 4.6 Reconciling heterogeneous datasets

- Each layer records its native CRS, resolution or scale, and extent.
- Vectors at different scales are not merged geometrically. They are conflated through the
  identity registry, with match confidence.
- Rasters stay at native resolution. Derived products declare their output resolution and
  resampling method.
- Combining a coarse layer with a fine one propagates the **coarser** resolution into the result's
  provenance.

## 5. Formats and delivery

| Format / standard | Use | Not used for |
|---|---|---|
| GeoParquet 1.x | Bulk vector releases, analytical inputs and outputs, InSAR generations (current) | Interactive editing |
| COG | All rasters | Vector data |
| STAC 1.x | Catalogue of rasters, scenes, generations | Asset identity |
| MVT (Mapbox Vector Tiles) / PMTiles | 2D vector delivery; PMTiles for static releases (already in the client) | Authoritative data exchange |
| Raster tiles (PNG/WebP from COG) | Hazard, terrain hillshade, InSAR velocity rasters | Analysis |
| OGC API – Features | Public machine-readable feature access, bounded (M2+) | Bulk download |
| OGC 3D Tiles 1.1 (glTF) | County-wide LoD1, LoD2 where available | 2D |
| CityJSON | Exchange and archival of LoD1/LoD2 models (smaller than CityGML) | Rendering |
| CityGML | Only if a partner requires it | Default |
| IFC | Ingest of owner-provided BIM (M12), converted to 3D Tiles | Rendering directly |

## 6. Frontend and visualisation (ADR-0007)

**Current capabilities:**

- The InSAR client already provides MapLibre GL ^4.5 + deck.gl ^9 (`MapboxOverlay`, extruded
  `PolygonLayer`/`SolidPolygonLayer`), a time slider, and a PMTiles basemap
  (`InSAR-Final-main/frontend/src/components/RiskMap.tsx`).
- It loads one whole-AOI bundle (`src/lib/bundle.ts:240`). That does not scale to a county.

**Recommendation:** extend this client. Do not adopt CesiumJS now.

| Need | MapLibre GL + deck.gl (existing) | CesiumJS | Assessment |
|---|---|---|---|
| 2D vector/raster | Native MVT, PMTiles | Supported, less idiomatic | MapLibre |
| 2.5D extrusion | Native fill-extrusion / deck extruded layers (in use) | Supported | MapLibre |
| Terrain | MapLibre `raster-dem` terrain (v3+) | Native, mature | Both workable; MapLibre sufficient for 30 m DEM |
| County-wide 3D buildings | deck.gl `Tile3DLayer` streams OGC 3D Tiles | Native 3D Tiles, mature streaming and screen-space-error LOD | **Evidence gap**: no benchmark exists for either at county scale. M6 spike decides. |
| Globe / ellipsoid precision, underground | Limited | Strong | Not a requirement |
| Bundle size and weight on the low-end profile | Already shipped | Additional large dependency (NOT MEASURED) | MapLibre favoured |
| Team familiarity | Existing code | None in repository | MapLibre |
| Licence | BSD-3 (MapLibre), MIT (deck.gl) per their repositories (NOT VERIFIED in M1) | Apache 2.0 per its repository (NOT VERIFIED in M1) | Both permissive, subject to confirmation |

> *2026-12-16:* the production renderer is decided — **MapLibre + deck.gl** (Owner direction; register
> "Update — 2026-12-16"). CesiumJS remains a benchmark/comparison path only. The rule below is kept as the history of
> how the question was framed; P-07 / P-08 acceptance is still open.

**Decision rule for M6:** benchmark deck.gl `Tile3DLayer` against CesiumJS on the same LoD1
tileset, using the representative 3D workload ([05 §4](05-performance-and-quality-specification.md)).

- If deck.gl meets the FPS, frame-time and memory budgets on the lower-capability profile, it stays.
- Otherwise CesiumJS is introduced **as a separate 3D view only**. It shares the spatial API and
  the identity model, and the 2D client is not rewritten.

**Scaling changes the client needs** (M2/M6):

- Replace the whole-AOI bundle with tiles plus point queries.
- Use feature-state for selection by `wsp_id`.
- Keep the time slider bound to the bi-temporal API (§7.3).

## 7. 2D, 3D and 4D engineering specification

### 7.1 2D

| Aspect | Specification |
|---|---|
| Layers | Basemap (PMTiles); admin boundaries; coverage overlay (states from §4.4); buildings; infrastructure; hazard rasters; InSAR building summaries; services |
| Coordinates | Display 3857; all API I/O in 4326 lon/lat order; 7 decimal places max |
| Vector delivery | MVT z0–z16 from PostGIS; overzoom beyond z16; per-tile size ≤ 500 KB compressed (provisional) |
| Raster delivery | 256/512 px tiles from COG; nodata transparent and **legend-marked "no data"** |
| Selection | Click → `GET /identify?lon&lat&layers` returns `wsp_id`s, coverage state and provenance summary; box select ≤ 5,000 features |
| Temporal controls | Time slider uses `valid_at` and optional `known_at` (bi-temporal); layers declare temporal granularity |

### 7.2 3D

| Aspect | Specification |
|---|---|
| Terrain | Copernicus GLO-30 (a **DSM**) as the display surface, as `raster-dem`/quantized-mesh. Labelled as a surface model. Not used to derive building heights without a DTM. |
| Building geometry | LoD0 footprint → LoD1 prism (flat roof, single height) county-wide → LoD2 (roof shapes, parts) only where measured sources exist (LiDAR, photogrammetry, BIM) |
| Height | Each prism uses the current `height_m` assertion with `height_kind` and σ. **If there is no height assertion, render a fixed nominal prism styled "height unknown". Never imply a measured value.** |
| Floors | Shown only from an assertion (OSM `building:levels`, survey, professional). Never derived as height ÷ storey height and displayed as fact |
| LoD switching | 3D Tiles geometric error; LoD1 tiles of ≤ 5,000 buildings each (provisional) |
| Vegetation | Phase 1: land-cover raster draped (WorldCover). Phase 2: instanced tree symbols only where a canopy-height source is validated |
| Streaming / visibility | Screen-space error budget, frustum culling, max concurrent tile requests 6–8 (provisional) |
| Selection | glTF feature metadata carries `wsp_id`; picking resolves through the same identify API as 2D |

### 7.3 4D

4D is the **bi-temporal record of real changes**, not animation. It covers:

- geometry versions;
- attribute assertions;
- lineage events (split, merge, demolish, replace);
- satellite observations (InSAR epochs; `subsidence_time_series` already exists per building);
- hazard events;
- inspections and verifications;
- reviews, disputes and responses.

**API pattern:** `GET /assets/{wsp_id}/history?from&to`, `GET /layers/{id}/state?valid_at=…&known_at=…`.

**Comparison:** side-by-side or swipe between two `valid_at` instants. The difference is computed
from versions; it is not a visual interpolation.

Animation is allowed only as playback of recorded epochs. Interpolated frames are labelled as such.

### 7.4 Sunlight, shadow, separation and privacy analysis

| Analysis | Required data | Minimum quality |
|---|---|---|
| Sunlight and shadow | LoD1+ heights with σ, terrain DTM, roof geometry for LoD2 accuracy, sun ephemeris | Height σ ≤ 1.5 m (provisional) or result flagged indicative |
| Building separation | Footprints with positional accuracy known (05 §6), parcel boundaries for setbacks | Positional RMSE ≤ 1 m for metre-level claims (provisional) |
| Privacy / overlooking | Window and opening positions, floor levels — **not available from any public source** | Field or BIM data only |

All outputs are **geometric measurements**. Compliance with planning regulations (setbacks,
plot ratio, right-to-light) is a legal determination. It is out of scope for automated output and
is labelled accordingly.

## 8. Cross-cutting

- **Security:** see [06](06-security-privacy-governance.md). The twin API trusts Weespas tokens
  through the existing RS256 + introspection pattern (`SECURITY.md` §1, §11.12).
  *Pointer, 2026-12-17:* the platform control plane and feature states, the data and action classification
  matrix, sensitive-action reauthentication and the encryption / key-management architecture are planned as M18
  ([product roadmap](../product/roadmap-m13-m23.md#m18)); the rule for which data an environment may hold is
  [the two data pathways](../product/two-tap-data-pathways.md) (ADR-0017). Neither exists in this architecture's
  container view yet.
- **Operations:** extend `ops/backup` to object storage and analytical stores, which have no DuckDB
  backup today. Extend `ops/monitoring/probe.py` with pipeline and tile probes.
- **CI:** add Markdown, link and Mermaid checks in M2 as a documented tooling addition. None exist
  today ([01 §2.5](01-current-state-audit.md#25-deployment-infrastructure-and-operations)).
