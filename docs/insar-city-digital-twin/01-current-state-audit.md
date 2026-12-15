# 01 — Current-state audit of the PE repository

> Audit date: **2026-11-24**. Baseline commit: `694fd0e` (branch `hfi/…/oak`, clean tree).
> Method: read-only inspection of source code, configuration, migrations, tests and committed data.
> Where a document and the code disagree, the code is treated as the source of truth, and the
> disagreement is recorded in [§6](#6-documentation-vs-code-inconsistencies).
> No services were started and no benchmarks were re-run for this audit. The measured numbers
> quoted in §5 come from existing committed evidence (`dev/bench/RESULTS.md`).

> **Reading note, 2026-12-15.** This audit describes the repository on 2026-11-24 and is kept as written. Much of
> what it lists as absent has since been built (the twin database, county boundaries, hazard screenings, Commerce
> governance and operations). The current state of each milestone is
> [07 §2.1](07-milestone-dependencies-and-risk-register.md#21-current-development-status-reconciled-2026-12-15).

## 1. Summary of findings

1. **The data is neighbourhood-scale, not county-wide.** InSAR covers five AOIs. Each is a 2 km
   square defined in code (`InSAR-Final-main/backend/scripts/aois.py:67,97,130,176,222`): Huruma,
   Kileleshwa, Kilimani, South C (Nairobi) and Mombasa Old Town/Kilindini. **There is no AOI in
   Nakuru, and no county, sub-county or ward boundary data anywhere in the repository.**
2. **No measured InSAR data is committed.** `InSAR-Final-main/backend/data/` contains only
   `init_db_expanded.sql`, `provenance.json` and `provenance_bak_20260605.json`.
   `InSAR-Final-main/docs/DATASETS.md` §8 states that the active generation is **synthetic for all
   five AOIs**. The data is produced by `scripts/seed_synthetic.py` and `scripts/phenomena.py`.
3. **PostGIS is used only by commerce.** These are point `Geography(POINT, 4326)` columns with GiST
   indexes (`commerce/models/listing.py:138,145`, `commerce/models/seller.py:93,102`,
   `commerce/models/boost.py:90,109`). Weespas stores lat/lon as `Numeric(9,6)`
   (`weespas/models/property.py:111-112`) and runs its building lookups against InSAR's DuckDB file
   (`weespas/services/insar_resolver.py`).
4. **Two map stacks exist.**
   - The InSAR frontend uses MapLibre GL ^4.5 + deck.gl ^9 + PMTiles
     (`InSAR-Final-main/frontend/package.json`). It draws extruded buildings at pitch 55, with no
     terrain (`frontend/src/components/RiskMap.tsx:378-399,822-871`).
   - The Weespas frontend uses Leaflet ^1.9 with OSM raster tiles (`weespas-frontend/package.json`;
     `src/components/map/PropertyMap.tsx:50`). It draws SVG "2.5D" prisms
     (`BuildingConfirmMap.tsx:10-18`).
5. **The security posture is mature for the current scope.**
   - Weespas is the single identity provider. It issues RS256 bridge tokens and runs fail-closed
     session introspection (`SECURITY.md` §1, §2, §11.12; `weespas/services/session_authority.py`).
   - **There are gaps:**
     - No general audit log.
     - No engineer-credential verification (`weespas/models/role_application.py:33-34` only
       allows `agent`/`staff`).
     - No retention policy.
     - Per-AOI/per-tier data authorization is future work (`SECURITY.md` §2).
6. **No containers or object storage exist.**
   - There is no Dockerfile, compose, k8s or Helm file.
   - Media is stored on local disk (`UPLOAD_DIR`, `weespas/main.py:218-220`).
   - Deployment is per-service shell launchers (`dev/*.sh`). The nginx gateway is "reference
     material, not wired" (`deploy/insar-gateway.conf`).

## 2. Component inventory

Status vocabulary:

- **Implemented** — working code with tests.
- **Partial** — some paths stubbed.
- **Experimental** — exploratory or a "slice".
- **Synthetic** — runs on generated data.
- **Absent** — not in the repository.

Recommendation vocabulary: Retain / Extend / Integrate / Refactor / Replace.

### 2.1 Backend services

| Component | Repository location | Current responsibility | Technology | Data ownership | Status | Limitations | Recommendation | Future milestone |
|---|---|---|---|---|---|---|---|---|
| InSAR read API | `InSAR-Final-main/backend/app/main.py:842` (routes :953–:1227) | `GET /health*`, `/aoi/{code}/bundle`, `/aois`, `/buildings` (bbox `ST_Intersects` :1118), `/buildings/at-date`, `/buildings/{id}/timeseries`, `/risk-summary` | FastAPI, uvicorn, DuckDB + spatial ext (`backend/requirements.txt`) | Reads published generations (read-only) | Implemented (serves synthetic data) | Per-AOI in-RAM bundle; no tiles; no spatial index other than scan; AOI-scoped | **Retain**; extend with tile/feature endpoints fed from county-wide stores | M2, M7 |
| InSAR control plane | `InSAR-Final-main/backend/scripts/pipeline/control_api.py:68-107`, `pipeline/celery_app.py`, `pipeline/tasks.py` | `/admin/refresh`, `/admin/request-rebuild`; debounced rebuild via Celery | FastAPI, Celery, Redis db 2 | Rebuild jobs | Implemented | Shared `X-Admin-Token`; beat schedule off by default (`pipeline/schedule.py`) | **Retain**; integrate into the shared job orchestration (ADR-0006) | M2, M7 |
| InSAR pipeline (acquisition) | `backend/scripts/hyp3_pipeline.py`, `osl_fetch_hyp3.py`, `verify_credentials.py`, `fetch_gacos.py` | Search S1 SLC (asf_search), order HyP3 `InSAR_GAMMA` pairs (window 2024-06-01→2026-05-31, :42-43), GACOS delays | asf_search, hyp3_sdk, HTTP | Raw interferograms (gitignored) | **Partial**: `run_mintpy` (:566) and `join_to_footprints` (:579) raise `NotImplementedError`; `load_into_duckdb` (:596) inserts into views (broken legacy) | AOI-scoped tracks; GACOS manual submissions (`gacos_manual_submissions.txt`) | **Refactor** (remove dead stubs; county-scale track/frame planning) | M7 |
| InSAR pipeline (processing) | `mintpy_run.py`, `mintpy_config.tmpl`, `clip_to_common_grid.py`, `reproject_hyp3.py`, `decompose.py`, `_verify_prejoin.py` | MintPy SBAS inversion, grid alignment (EPSG:32737→4326), ASC/DESC decomposition, pre-join QC (≥24 epochs) | MintPy (conda), rasterio/pyproj | Velocity/time-series rasters (gitignored) | Implemented, no committed outputs | Run per AOI on one machine | **Retain/Extend** to frame-level processing | M7 |
| InSAR join + scoring | `join_insar.py` (centroid pixel `rasterize_footprints` :392; gate :915-919), `postprocess.py` (`composite_risk` :307, `danger_level` :497, flag fusion :255-277) | Map pixels to footprints; collapse score; danger tier; WATCH cohort; structural-flag floors | numpy, pandas, statsmodels STL, pyarrow | `buildings`, `subsidence_time_series`, `coh_series`, `environmental_index` Parquet | Implemented (synthetic in active generation) | Centroid-pixel join; no Weespas permanent ID; score is screening only | **Retain**; integrate with the identity registry (attach to `wsp:building` IDs) | M5, M7 |
| InSAR dataset lifecycle | `backend/scripts/datasets.py` (manifest :991-996, :1342, :2127-2134, :2524, :2562), `provenance.py`, `check_coverage.py` | Candidate → validate → publish → rollback generations, checksums, limitations | Python, DuckDB | `data/generations/<id>/`, `data/active.json` | Implemented | Source *versions* for Open Buildings, SoilGrids, CHIRPS and GRACE not recorded | **Extend** into the platform-wide provenance model (ADR-0004) | M2, M7 |
| Synthetic data generators | `seed_synthetic.py`, `phenomena.py`, `reseed_one.py` | Generate plausible synthetic AOI data | Python | Synthetic generations | Synthetic (by design) | Must never be confused with observations | **Retain** for tests only; label as `synthetic` at all layers | M2 |
| Environmental context fetcher | `backend/scripts/fetch_env_context.py` (SoilGrids WRB, Overpass rivers/shoreline STRtree :211-226, CHIRPS COG :418, GRACE RL06.1 :531, NDVI via Planetary Computer STAC :632) | Per-building soil, riparian and shoreline context | requests, shapely, rasterio | `environmental_index` | Implemented; no committed outputs | Equirectangular metres approximation (:204); AOI-only | **Refactor** into county-wide environmental layers | M3 |
| Footprint ingesters | `open_buildings_footprints.py` (Earth Engine `GOOGLE/Research/open-buildings/v3/polygons` + temporal heights), `osm_footprints.py` (Overpass) | Building polygons → GeoParquet | Earth Engine API, Overpass | `data/footprints/` (absent) | Implemented, **not run in repository** (DATASETS.md §7 "NOT VERIFIED") | AOI-only; single source per AOI | **Replace** with a multi-source county inventory (M4) and keep as reference code | M4 |
| Weespas API | `weespas/main.py:54`; 24 routers under `/api/v1` (`main.py:171-194`) | Identity, roles, listings, favourites, billing/metering, structural flags, InSAR bridge, notifications, media, admin | FastAPI, SQLAlchemy, Postgres 14, Redis, Celery | Users, sessions, properties, addresses, building links, flags, billing | Implemented | No PostGIS; nearby search = bbox + Python haversine (`services/property_service.py:75,259`) | **Retain**; add PostGIS for asset links (do not migrate in M1) | M2, M5 |
| Weespas session authority | `weespas/authority_app.py`, `routers/internal_auth.py`, `services/session_authority.py` | `POST /internal/auth/introspect` for commerce and InSAR; fail-closed | FastAPI, Postgres primary | `auth_sessions`, `users.auth_epoch` | Implemented | — | **Retain** | M16 |
| Weespas InSAR bridge | `weespas/routers/insar.py`, `services/insar_resolver.py`, `services/insar_verify_tasks.py:129`, `models/insar_link.py` | Resolve a listing point to InSAR building candidates (15 m buffer, ≤64 rows); confidence; agent confirmation | DuckDB read-only on InSAR file | `building_links`, `building_link_candidates` | Implemented | Cross-process file coupling to DuckDB; IDs are InSAR `building_id` (BigInt, AOI-scoped) | **Refactor** to call the identity registry or spatial API instead of opening the file | M5 |
| Structural flags | `weespas/services/structural_flag_service.py`, `structural_flag_export.py`, `models/flag_review.py`; InSAR `scripts/structural_flags.py` | Certifier records `CLEARED/UNSAFE/AUTH_UNSAFE`; exported as JSON per AOI; InSAR rebuild ping | Postgres, file export, urllib | `structural_flags` (append-only) | Implemented | Shared filesystem; "certifier" role is admin-granted, no credential evidence | **Extend** into the inspection/verification model (M12/M13) | M12, M13 |
| Commerce API | `commerce/main.py:185-197` (13 routers) | Shops, listings, proximity feed, orders, receipts, reviews, trending, flash sales | FastAPI, Postgres + PostGIS | Shops, listings, boosts (Geography points) | Implemented | Points only; neighbourhoods deliberately not polygons (`models/neighbourhood.py:10`); no Alembic (`scripts/db_migrate.py`) | **Retain**; integrate `shops` as xref to `business_location` | M14 |
| Mobility API | `mobility/main.py` (port 8004), `services/geo.py:63` (Redis GEOADD/GEOSEARCH) | Ride dispatch slice | FastAPI, Redis | Ephemeral driver positions | Experimental ("slice") | No durable store | **Retain** (out of scope for the twin; road network may later be shared) | — (M10 consumer only) |

### 2.2 Frontend applications

| Component | Repository location | Current responsibility | Technology | Data ownership | Status | Limitations | Recommendation | Future milestone |
|---|---|---|---|---|---|---|---|---|
| InSAR map UI | `InSAR-Final-main/frontend/src/components/RiskMap.tsx`, `TimeSlider.tsx`, `src/lib/bundle.ts:240`, `AccessGate.tsx` | Risk map; extruded buildings (`extruded`/`getElevation`); time slider; building detail | React 18, Vite 5, MapLibre GL ^4.5.0, deck.gl ^9.0.0 (`PolygonLayer`, `SolidPolygonLayer`, `ScatterplotLayer`, `TextLayer`, `MapboxOverlay`), pmtiles ^3 | None (reads bundle) | Implemented (synthetic data) | Whole-AOI binary bundle load; no terrain; basemap `nairobi.pmtiles` absent (gitignored) → flat dark fallback (`RiskMap.tsx:1356`) | **Extend** as the 2D/2.5D/3D twin client (ADR-0007) | M2, M6 |
| Weespas frontend | `weespas-frontend/src/App.tsx:366-395`, `src/components/map/*` | Marketplace, trade, profile, admin/staff; InSAR risk pill and building confirmation | React 18, Vite 5, Leaflet ^1.9.4, OSM raster tiles | None | Implemented | Leaflet only; deliberately low-end (SVG prisms) | **Retain**; embed or link twin views; do not rewrite | M16 |

### 2.3 Databases and storage

| Component | Location | Technology | Data | Status | Recommendation | Milestone |
|---|---|---|---|---|---|---|
| InSAR analytical store | `InSAR-Final-main/backend/scripts/init_db.sql`; `data/generations/<id>/demo.duckdb` + Hive Parquet `parquet/<table>/aoi=<code>/` | DuckDB (spatial ext), Parquet | InSAR buildings, time series, coherence, env index | Implemented, **no data committed** | **Retain** as analytical engine (ADR-0001) | M2, M7 |
| Legacy schema copy | `InSAR-Final-main/backend/data/init_db_expanded.sql` | SQL | — | Drifted (no `coh_series`) | **Refactor** (delete or mark legacy) | M2 |
| Weespas DB | `weespas/core/database.py`, `weespas/migrations/versions/` (15 Alembic revisions) | PostgreSQL 14 (no PostGIS); SQLite in main test suite (`tests/conftest.py:43-45`) | Identity, listings, flags, billing | Implemented | **Retain**; add PostGIS extension in a later, separately-reviewed migration | M2/M5 |
| Commerce DB | `commerce/core/database.py:120`, `commerce/scripts/db_migrate.py`, `commerce/core/schema_check.py` | PostgreSQL + PostGIS | Shops, listings | Implemented | **Retain** | M14 |
| Redis | `weespas/core/celery_app.py` (db1), db0 cache/OTP; InSAR db2; mobility db4 | Redis | Queues, cache, OTP, rate limits, geo | Implemented | **Retain** | — |
| Media | `UPLOAD_DIR`, `weespas/main.py:218-220`, `weespas/core/media_policy.py` | Local filesystem | Photos, videos, avatars | Implemented | **Replace** with object storage for twin evidence (ADR-0005) | M2, M13 |
| Object storage | — | — | — | **Absent** (only an example `aws s3 cp` hook in `ops/backup/pg_backup.py:39`) | Introduce (ADR-0005) | M2 |
| Basemap tiles | `InSAR-Final-main/frontend/scripts/fetch_pmtiles.sh:34`, `public/fonts/Noto Sans Regular/` | PMTiles (Protomaps) | OSM-derived basemap | Script only; tiles absent | **Extend** to a three-county basemap | M2 |

### 2.4 Authentication, authorization and access control

| Mechanism | Evidence | Status |
|---|---|---|
| Weespas access tokens HS256; bridge tokens RS256 (scope `insar_telemetry`), algorithm-pinned decode | `weespas/services/auth_service.py:69-80,189-251,255-278`; `SECURITY.md` §1 | Implemented |
| InSAR requires RS256 bearer + revocation introspection, fails closed; **auth disabled if no public key configured** | `InSAR-Final-main/backend/app/auth.py`, `config.py:36-50`, `session_authority.py` | Implemented (production boot refuses missing key per `SECURITY.md` §2) |
| Commerce verifies RS256 + introspection + Redis denylist on money actions | `commerce/core/auth.py:77,167` | Implemented |
| Roles `user/agent/staff/admin` + `professional/property_owner/tenant/authority` | `weespas/models/user.py:11`; `require_certifier` `services/auth_service.py:1055` | Implemented |
| Professional credential verification | `weespas/models/role_application.py:33-34` (agent/staff only) | **Absent** |
| Location privacy (deterministic 1 km fuzz; paid reveal) | `weespas/services/geo_fuzz.py`; `routers/reveal.py` | Implemented |
| Rate limiting per `sub` (fails open on Redis loss) | `InSAR-Final-main/backend/app/ratelimit.py:55`; `SECURITY.md` §3 | Implemented |
| General audit log | Only `NotificationAudit` (hash-chained, not yet populated), `granted_by`/`reviewed_by` columns | **Partial** |
| Retention / deletion | `weespas/models/deletion_request.py`; hard delete `DELETE /admin/users/{id}` | Partial; **no retention policy** |
| Per-AOI / per-tier data authorization | `SECURITY.md` §2 | **Absent** (future) |
| Hard-coded seed credentials in developer scripts | `weespas/add_roles.py`, `weespas/add_staff_roles.py`, `weespas/seed_stats.py` (values intentionally not reproduced here) | Present — dev-only; record for M16 hardening |

### 2.5 Deployment, infrastructure and operations

| Component | Location | Status | Recommendation |
|---|---|---|---|
| Local launchers | `dev/*.sh`, `dev/dev.env.example` | Implemented (single machine, several ports) | Retain for dev; containerise in M16 |
| nginx gateway | `deploy/insar-gateway.conf` (not wired; TLS, HSTS, `/internal/` 404; no `limit_req`), `deploy/weespas-frontend.conf` (CSP) | Reference only; commerce/mobility not routed | Extend in M16 |
| Prod env templates | `deploy/*.env.prod.example` | Implemented; checked by `ci/scripts/check_config.py` | Retain |
| Backups and DR | `ops/backup/pg_backup.py` (pg_dump + gpg), `pg_restore_drill.py`, `media_archive.py`; `docs/production-readiness/DISASTER_RECOVERY_REPORT.md` | Implemented for Postgres + media; **no DuckDB/Parquet backup** | Extend to analytical and raster stores (M2) |
| DB roles and connection security | `ops/db/privileges.py`, `ops/db/connection_security.py` | Implemented | Retain; apply to new spatial schema |
| Monitoring and observability | `ops/monitoring/probe.py`, `ops/observability.py`, `ops/RUNBOOKS.md` | Implemented | Extend with pipeline and tile metrics |
| CI | `.github/workflows/{ci,release,extended,_pipeline}.yml`, `ci/*.sh`, `ci/scripts/*.py`, `ci/TEST_INVENTORY.md` | Implemented; **no Markdown, link or diagram checks** | Add doc checks in M2 (no new dependencies in M1) |
| Containers / IaC | — | **Absent** | M16 |

### 2.6 Tests

| Suite | Location | Size (count of `def test_`) | Coverage relevant to twin |
|---|---|---|---|
| InSAR backend | `InSAR-Final-main/backend/tests/` (33 files) | 271 | Scoring invariants, flag fusion, datasets/publication, auth, load |
| Weespas | `weespas/tests/` (58 files) + `tests/postgres/` (17 files) | ≈795 (≈138 real-Postgres) | Resolver, flags, auth, migrations, backup |
| Commerce | `commerce/tests/` (53 files) + `commerce/e2e/` | 722 | PostGIS proximity, schema |
| Mobility | `mobility/tests/` | 19 | — |
| Frontends | `ci/test-frontend.sh` (weespas-frontend, insar-frontend); `weespas-frontend/e2e/` | see `ci/TEST_INVENTORY.md` | — |

## 3. Existing spatial processing and CRS practice

- CRSs in use: **EPSG:4326** (storage, MintPy template `mintpy_config.tmpl:126`) and **EPSG:32737**
  (HyP3 UTM 37S rasters; `clip_to_common_grid.py`, `reproject_hyp3.py`).
  - AOI squares use an equirectangular approximation (`aois.py:301-309`).
  - Distances in `fetch_env_context.py:204` also use equirectangular metres.
- Spatial indexing:
  - commerce GiST on geography
  - shapely STRtree in `fetch_env_context.py`
  - DuckDB `ST_Intersects`/`ST_DWithin` **scans** (no R-tree index) in InSAR and the Weespas resolver
  - **no H3 or other DGGS anywhere**
- Formats: GeoParquet (footprints), Hive Parquet (analytical), DuckDB, a binary bundle
  (`main.py:78 _build_bundle`), PMTiles basemap. **There are no COG outputs, no STAC catalogue, no
  vector tiles of analytical data and no 3D Tiles.**

## 4. Data provenance, validation and quality controls (existing)

- Generation manifests: `inputs` + `sha256`, `created_at`, `counts`, `producer`, `checksums`,
  `limitations`, `acquisition_range` (`scripts/datasets.py`).
- `config_id` (`scripts/provenance.py:98`; `join_insar.py:1222`).
- Per-building QC columns (`init_db.sql:28-78`):
  - `velocity_sigma_mm_yr`, `trend_r2`, `closure_rms_rad`
  - `dem_err_m`, `insar_pixel_share`, `decomposition_mode`
  - `height_imputed`, `footprint_source`
- Defensibility gate (`postprocess.py:927 defensibility_thresholds`). Pre-join checks
  (`_verify_prejoin.py`).
- Weespas resolver states never treat `unavailable` as safe (`services/insar_verify_tasks.py`). This
  is the existing precedent for the "no data ≠ low risk" invariant in
  [04 §7](04-spatial-asset-data-model.md#7-provenance-and-confidence-envelope).
- **Gaps:**
  - No source-dataset versions.
  - No positional-accuracy assessment of footprints.
  - No reference samples.
  - No county coverage tracking.

## 5. Existing measured performance evidence

These numbers come from `dev/bench/RESULTS.md`. They were measured on a single developer machine
under the conditions described there, at AOI scale with synthetic data. **They are not evidence for
county-wide workloads.**

| Measurement | Value | Source |
|---|---|---|
| Ordinary API at 30 rps | p50/p95/p99 41 / 198 / 389 ms | `dev/bench/RESULTS.md:676` |
| InSAR geospatial at 25 rps | p95 150 ms | `dev/bench/RESULTS.md:692` |
| Session introspection c1 | p50/p95/p99 8.1 / 12.8 / 16.1 ms | `dev/bench/RESULTS.md:306` |
| InSAR process peak PSS (100 concurrent bundle clients) | 370 MiB | `dev/bench/RESULTS.md:1569` |
| Readiness verdict | "READY WITH CONDITIONS" | `dev/bench/RESULTS.md:1049` |

## 6. Documentation vs code inconsistencies

| # | Document claim | Code reality | Evidence | Resolve in |
|---|---|---|---|---|
| D1 | `InSAR-Final-main/README.md:113`: the five neighbourhoods "are processed on real Sentinel-1 InSAR" | Active generation is synthetic for all five AOIs; no measured data committed | `docs/DATASETS.md:237-240`; `backend/data/` listing | M7 (doc fix) |
| D2 | `backend/data/provenance.json` labels all AOIs `partial` | DATASETS.md §8 calls `partial` an overclaim | `docs/DATASETS.md` §8 | M2 |
| D3 | `docs/PLAN.md:22`: Mombasa footprints from OSM | `aois.py:109` uses `open_buildings` (PLAN.md annotated) | DATASETS.md §7 | — (documented) |
| D4 | `hyp3_pipeline.py` docstring: runs MintPy and join, commits seed | Those functions raise `NotImplementedError` (:566, :579) | file | M7 |
| D5 | `join_insar.py` header: env index "synthesized; no real env data yet" | `fetch_env_context.py` fetches real sources | both files | M3 |
| D6 | `init_db_expanded.sql` | Drifted from `scripts/init_db.sql` | both files | M2 |
| D7 | Basemap `nairobi.pmtiles` | Mombasa AOI also served; file absent | `RiskMap.tsx:1368-1380` | M2 |
| D8 | Root `README.md` table: InSAR "scores every building" | Scores buildings inside five 2 km AOIs only | `aois.py` | M4/M7 |
| D9 | `weespas/STATE.md:19-29,66,71`: 15 routers, no Alembic, HS256 only, four roles, starter tests | 24 routers + internal; 15 Alembic revisions; RS256 bridge; 8 roles; ≈795 tests | `weespas/main.py:171-197`, `migrations/versions/` | M2 |
| D10 | `weespas/BACKEND_ARCHITECTURE.md:165,172,262,428,466-479`: SQLite, PostGIS step, RabbitMQ, S3 | Postgres (no PostGIS), Redis broker, local disk | `core/database.py`, `core/celery_app.py`, `main.py:218` | M2 |
| D11 | `weespas/README_V2.md:191,214`: "PostgreSQL + PostGIS" | No PostGIS in Weespas | grep of models/migrations | M2 |
| D12 | Root `README.md`: commerce "Postgres + PostGIS" | Correct (points only) | `commerce/models/geo.py` | — |
| D13 | `weespas/core/config.py:275` `insar_match_radius_m = 30` | Resolver uses `insar_buffer_radius_m = 15` | `services/insar_resolver.py` | M5 (NOT VERIFIED whether 30 m is still read) |

### 6.1 Resolution notes — 2026-12-04 (M7; the findings above are kept as recorded on 2026-11-24)

| # | Resolution (2026-12-04) | Where | Verified by |
|---|---|---|---|
| D1 | **Corrected.** `InSAR-Final-main/README.md` now states separately what is *demonstrated* (the real-data MVP: Sentinel-1 → HyP3 → MintPy → footprints, shown publicly on Kilimani, South C, Huruma and Kilindini Harbour; recorded in `docs/Ref_One.md`, `aois.py`, `provenance_bak_20260605.json`), what is *real in the repository* (the code and the county frame plan from real catalogue metadata), what is *synthetic* (the generation built by default and in CI) and what was *not run* (county-wide processing: NOT RUN — DEFERRED BY OWNER). The finding's "no measured data committed" stands and is not a statement about the MVP: its rasters and footprints are git-ignored artifacts. No synthetic generation is called real anywhere | `InSAR-Final-main/README.md` (Status 2026-12-04, Areas of interest), `docs/DATASETS.md` §8 correction | `tests/test_doc_claims.py` |
| D2 | **Corrected.** `backend/data/provenance.json` now reads `synthetic` for the five AOIs — the status `provenance.derive_status` derives for rows with synthetic footprints. It stays a legacy claim only `adopt-legacy` reads and never trusts. `partial` remains a valid derived status for external footprints without measured deformation. `provenance_bak_20260605.json` (history) is unchanged. (The finding assigned this to M2; M2 fixed the manifest side — DATASETS.md §8 — and left the sidecar) | `backend/data/provenance.json`, `docs/DATASETS.md` §8 correction | `tests/test_doc_claims.py` |
| D4 | **Corrected.** `hyp3_pipeline.py` no longer has `NotImplementedError` stages: `run_mintpy`, `join_to_footprints` and the new `process` command run the existing entry points (`clip_to_common_grid`, `reproject_hyp3`, `mintpy_run`, `_verify_prejoin`, `join_insar --rebuild-db`) and stop, naming the stage and what it needs, where a tool is missing. The unvalidated `load_into_duckdb` was removed: a join ends in a validated candidate generation and activation is a separate step. The docstring states which stage needs what (Earthdata only to order / download; MintPy on this host or OpenSARLab) and that no end-to-end run on real data was made here. In the locked test environment (no MintPy, GDAL, h5py, credentials) the stages are exercised with a stub runner and the join with small synthetic rasters | `backend/scripts/hyp3_pipeline.py`, `scripts/pipeline/README.md` | `tests/test_hyp3_pipeline_stages.py`, `tests/test_generation_lifecycle.py` |
| D8 | **Corrected.** The root `README.md` now says the producer scores the buildings of the dataset generation it serves (today five 2 km areas) and that a building without a measured pixel is reported as unobserved, never as stable; `InSAR-Final-main/README.md` says the same. Per-ward measured fractions are reported by `scripts/quality.py`; `GET /buildings/summaries` gives every building its measurement state | root `README.md`, `InSAR-Final-main/README.md`, `docs/DATASETS.md` §15 | `tests/test_doc_claims.py`, `tests/test_building_summaries.py` |

## 7. What does not exist (explicitly)

These capabilities are **absent**. None of them may be described as implemented:

- County, sub-county or ward boundaries.
- Any Nakuru data.
- County-wide building inventory.
- Parcels.
- Building parts.
- Dwellings.
- Terrain/DEM layers.
- Flood or landslide models.
- Infrastructure layers.
- Inspection records beyond structural flags.
- Professional credential verification.
- Coverage tracking.
- Object storage.
- STAC.
- COG publication.
- Vector or 3D tiles of analytical data.
- 4D temporal record of real changes.
