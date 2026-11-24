-- twin 0005 — M3 final integration (docs/insar-city-digital-twin/09-m3-environmental-acceptance.md §F).
--
--   * hydro_river: HydroRIVERS reaches of the M3 processing geography with their SOURCE basin attribution
--     (hybas_l12 is the provider's attribution and is never reassigned);
--   * hydro_catchment_river_status: per selected catchment without an attributed reach, the owner-approved
--     disposition and the geometric crossings by other basins' reaches (recorded separately from attribution);
--   * raster_asset: the register of every integrated raster FILE (rasters stay files — ADR-0001 / ADR-0005 —
--     the database records path, checksum, CRS, footprint, period and provenance);
--   * admin_boundary_version.geodesic_area_m2: the geodesic area computed ONCE per immutable version
--     (STORED generated column of the same expression the API would evaluate: ST_Area(geom::geography));
--   * data_source licensing states: internal use (owner authorisation for internal engineering and private
--     integration) kept SEPARATE from external distribution clearance and legal review — which stay pending.
-- Every new table is append-only (statement guard), owned by the owner role, written by twin_worker, read by twin_api.

CREATE TABLE hydro_river (
    generation_uid uuid NOT NULL REFERENCES dataset_generation,
    hyriv_id       bigint NOT NULL,
    next_down      bigint NOT NULL,
    main_riv       bigint NOT NULL,
    hybas_l12      bigint NOT NULL,             -- the provider's attribution (HydroRIVERS HYBAS_L12), never reassigned
    length_km      double precision NOT NULL CHECK (length_km >= 0),
    upland_skm     double precision NOT NULL CHECK (upland_skm >= 0),
    ord_stra       smallint,
    basin_selected boolean NOT NULL,            -- hybas_l12 is one of the selected Level-12 catchments
    geom           geometry(MultiLineString, 4326) NOT NULL CHECK (ST_IsValid(geom) AND NOT ST_IsEmpty(geom)),
    provenance_uid uuid NOT NULL REFERENCES provenance,
    PRIMARY KEY (generation_uid, hyriv_id)
);
CREATE INDEX ix_hydro_river_geom ON hydro_river USING gist (geom);
CREATE INDEX ix_hydro_river_basin ON hydro_river (generation_uid, hybas_l12);

CREATE TABLE hydro_catchment_river_status (
    generation_uid       uuid NOT NULL,
    level                smallint NOT NULL DEFAULT 12 CHECK (level = 12),
    hybas_id             bigint NOT NULL,
    county_code          text NOT NULL,
    attributed_reaches   integer NOT NULL CHECK (attributed_reaches >= 0),
    geometric_crossings  jsonb NOT NULL,        -- [{hyriv_id, attributed_hybas_l12}] — intersection only, NOT attribution
    disposition          text NOT NULL,
    approval_ref         text,
    provenance_uid       uuid NOT NULL REFERENCES provenance,
    PRIMARY KEY (generation_uid, hybas_id, county_code),
    FOREIGN KEY (generation_uid, level, hybas_id) REFERENCES hydro_catchment (generation_uid, level, hybas_id)
);

CREATE TABLE raster_asset (
    asset_uid      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    generation_uid uuid NOT NULL REFERENCES dataset_generation,
    layer          text NOT NULL,
    dataset        text NOT NULL,
    storage_area   text NOT NULL CHECK (storage_area IN ('PE_M3_DATA_ROOT', 'PE_M3_DERIVED_ROOT')),
    rel_path       text NOT NULL CHECK (rel_path <> '' AND rel_path !~ '(^/|\.\.)'),
    sha256         text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    bytes          bigint NOT NULL CHECK (bytes > 0),
    crs            text NOT NULL,
    footprint      geometry(Polygon, 4326) NOT NULL CHECK (ST_IsValid(footprint) AND NOT ST_IsEmpty(footprint)),
    period         daterange NOT NULL CHECK (NOT isempty(period)),
    attributes     jsonb NOT NULL,
    provenance_uid uuid NOT NULL REFERENCES provenance,
    UNIQUE (generation_uid, storage_area, rel_path)
);
CREATE INDEX ix_raster_asset_footprint ON raster_asset USING gist (footprint);
CREATE INDEX ix_raster_asset_layer_period ON raster_asset (layer, lower(period));

ALTER TABLE admin_boundary_version
    ADD COLUMN geodesic_area_m2 double precision GENERATED ALWAYS AS (ST_Area(geom::geography)) STORED;

ALTER TABLE data_source
    ADD COLUMN internal_use text NOT NULL DEFAULT 'not_authorized'
        CHECK (internal_use IN ('not_authorized', 'authorized_internal_engineering')),
    ADD COLUMN distribution_clearance text NOT NULL DEFAULT 'pending_legal_review'
        CHECK (distribution_clearance IN ('pending_legal_review', 'cleared', 'restricted', 'not_applicable')),
    ADD COLUMN legal_review text NOT NULL DEFAULT 'pending' CHECK (legal_review IN ('pending', 'completed'));
-- Owner decision (M3 final remediation brief §4): internal engineering and private integration of the acquired M3
-- sources is authorised; publication / export / redistribution is NOT (clearance stays pending legal review).
UPDATE data_source SET internal_use = 'authorized_internal_engineering' WHERE source_id LIKE 'm3.%';

CREATE TRIGGER trg_hydro_river_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON hydro_river
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_hydro_catchment_river_status_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON hydro_catchment_river_status
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_raster_asset_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON raster_asset
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
