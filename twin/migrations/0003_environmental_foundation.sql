-- twin 0003 — M3 environmental and geographic foundation (docs/insar-city-digital-twin/09-m3-environmental-acceptance.md).
--
-- What M3 adds to the M2 spatial core, following 02 §3–§4 and ADR-0001/0005/0009/0012:
--   * the M3 data sources (curated reference rows; licences recorded as found, NOT VERIFIED where no
--     licence text was acquired);
--   * a per-source code crosswalk for administrative units: geoBoundaries ISO codes and OCHA PCODEs
--     are different code systems and are kept side by side, never assumed equivalent;
--   * the Level-12 HydroBASINS catchments the processing extents are built from;
--   * the processing extents themselves, with their construction and QA gate.
-- Boundaries use the existing admin_unit / admin_boundary_version; coverage uses coverage_record;
-- lineage uses dataset_generation / processing_run / processing_input / provenance. Rasters are NOT
-- stored in the database (ADR-0001: rasters as files / COG, indexed by the static STAC catalogue).
-- No geographic record is created by this migration: ingestion is `python -m PE.twin.ingest_m3`.

INSERT INTO data_source (source_id, name, origin_class, provider, catalogue_ref, licence, licence_verified, permitted_use, notes) VALUES
 ('m3.geoboundaries_ken_adm1', 'geoBoundaries Kenya ADM1 (gbOpen, KEN-ADM1-32016919)', 'external_reference',
  'geoBoundaries (William & Mary geoLab); source RCMRD GeoPortal / Africa GeoPortal', 'DS-ADM-001',
  'Public Domain (as declared in the geoBoundaries metadata) — legal review pending (ADR-0008)', false,
  'operational baseline for the M3 processing extents; not a legally certified boundary (ADR-0012 OPEN)', ''),
 ('m3.ocha_codab_ken', 'OCHA COD-AB Kenya ADM1 (HDX)', 'external_reference', 'UN OCHA / Humanitarian Data Exchange', 'DS-ADM-002',
  'CC BY-IGO (as recorded in the acquisition metadata) — legal review pending', false,
  'independent boundary reference and sensitivity comparison', 'geometry source date 2018-07-03; accuracy review 2025-01-28'),
 ('m3.copernicus_dem_glo30', 'Copernicus DEM GLO-30 Public (DSM)', 'external_reference', 'ESA / Airbus (AWS open data)', 'DS-ENV-001',
  'NOT VERIFIED (licence text not acquired)', false, 'NOT VERIFIED', 'digital SURFACE model, EGM2008'),
 ('m3.esa_worldcover_2021_v200', 'ESA WorldCover 2021 v200', 'external_reference', 'ESA WorldCover consortium', 'DS-ENV-007',
  'CC BY 4.0 (stated in every tile''s metadata)', false, 'attribution required — legal review pending', ''),
 ('m3.soilgrids_2', 'SoilGrids 2.0 (WCS subsets)', 'external_reference', 'ISRIC — World Soil Information', 'DS-ENV-009',
  'CC BY 4.0 per catalogue grade S — NOT VERIFIED', false, 'NOT VERIFIED', 'WCS subsets are resampled off the native lattice'),
 ('m3.chirps_v3_mirror', 'CHIRPS v3.0 monthly (M3-extent crops; BaobabTech mirror retrieval)', 'external_reference',
  'Climate Hazards Center (UCSB); retrieved via the BaobabTech third-party mirror (not CHC)', 'DS-FLD-009',
  'CC BY 4.0 / public domain (CHC statement quoted by the mirror) — NOT VERIFIED on the CHC page', false, 'credit CHC', ''),
 ('m3.hydrobasins_v1c', 'HydroBASINS Africa v1c, levels 01-12', 'external_reference', 'WWF / McGill HydroSHEDS', 'DS-ENV-005',
  'HydroSHEDS licence — NOT VERIFIED (redistribution restrictions)', false, 'NOT VERIFIED', ''),
 ('m3.hydrorivers_v10', 'HydroRIVERS Africa v1.0', 'external_reference', 'WWF / McGill HydroSHEDS', 'DS-ENV-005',
  'HydroSHEDS licence — NOT VERIFIED (redistribution restrictions)', false, 'NOT VERIFIED', ''),
 ('m3.processing_extents', 'M3 processing extents (county + Level-12 upstream catchments + 2 km buffer)', 'derived',
  'Weespas PE (derived from geoBoundaries ADM1 + HydroBASINS L12)', 'NOT APPLICABLE', 'derived in-house; inherits source licences', false,
  'PROVISIONAL', '');

-- Source-specific identifiers of an administrative unit (a crosswalk, never an identity).
CREATE TABLE admin_unit_source_code (
    admin_unit_uid uuid NOT NULL REFERENCES admin_unit,
    source_id      text NOT NULL REFERENCES data_source,
    source_version text NOT NULL CHECK (source_version <> ''),
    source_code    text NOT NULL,
    source_name    text NOT NULL,
    match_method   text NOT NULL,           -- 'source of the operational code' | 'spatial max-IoU crosswalk'
    match_iou      double precision CHECK (match_iou BETWEEN 0 AND 1),
    provenance_uid uuid NOT NULL REFERENCES provenance,
    recorded_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (source_id, source_version, source_code)
);
CREATE INDEX ix_admin_unit_source_code_unit ON admin_unit_source_code (admin_unit_uid);

CREATE TABLE hydro_catchment (
    generation_uid uuid NOT NULL REFERENCES dataset_generation,
    level          smallint NOT NULL CHECK (level BETWEEN 1 AND 12),
    hybas_id       bigint NOT NULL,
    next_down      bigint NOT NULL,
    main_bas       bigint NOT NULL,
    pfaf_id        bigint NOT NULL,
    sub_area_km2   double precision NOT NULL CHECK (sub_area_km2 >= 0),
    up_area_km2    double precision NOT NULL CHECK (up_area_km2 >= 0),
    geom           geometry(MultiPolygon, 4326) NOT NULL CHECK (ST_IsValid(geom) AND NOT ST_IsEmpty(geom)),
    provenance_uid uuid NOT NULL REFERENCES provenance,
    PRIMARY KEY (generation_uid, level, hybas_id)
);
CREATE INDEX ix_hydro_catchment_geom ON hydro_catchment USING gist (geom);

CREATE TABLE processing_extent (
    extent_uid          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    generation_uid      uuid NOT NULL REFERENCES dataset_generation,
    admin_unit_uid      uuid NOT NULL REFERENCES admin_unit,
    geom                geometry(MultiPolygon, 4326) NOT NULL CHECK (ST_IsValid(geom) AND NOT ST_IsEmpty(geom)),
    boundary_source_id  text NOT NULL REFERENCES data_source,
    hydrobasins_level   smallint NOT NULL CHECK (hydrobasins_level BETWEEN 1 AND 12),
    basin_ids           bigint[] NOT NULL CHECK (cardinality(basin_ids) >= 1),
    buffer_m            double precision NOT NULL CHECK (buffer_m > 0),
    buffer_method       text NOT NULL,
    buffer_ground_min_m double precision,
    buffer_ground_max_m double precision,
    status              text NOT NULL CHECK (status IN ('PROVISIONAL', 'CANDIDATE', 'ACCEPTED', 'SUPERSEDED')),
    qa_gate             text NOT NULL CHECK (qa_gate IN ('PASS', 'PASS_WITH_LIMITATIONS')),
    acceptance          jsonb NOT NULL,
    provenance_uid      uuid NOT NULL REFERENCES provenance,
    recorded_at         timestamptz NOT NULL DEFAULT now(),
    UNIQUE (generation_uid, admin_unit_uid)
);
CREATE INDEX ix_processing_extent_geom ON processing_extent USING gist (geom);

-- Boundary versions with the source that produced them (several sources coexist; ADR-0012 OPEN).
CREATE VIEW v_admin_boundary_by_source AS
SELECT b.boundary_uid, u.code, u.name, u.level, b.version, p.source_id, g.external_generation_id, b.legal_status,
       b.valid_from, b.geom, b.provenance_uid
  FROM admin_boundary_version b
  JOIN admin_unit u ON u.admin_unit_uid = b.admin_unit_uid
  JOIN provenance p ON p.provenance_uid = b.provenance_uid
  JOIN dataset_generation g ON g.generation_uid = p.generation_uid;

CREATE TRIGGER trg_admin_unit_source_code_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON admin_unit_source_code
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_hydro_catchment_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON hydro_catchment
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_processing_extent_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON processing_extent
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
