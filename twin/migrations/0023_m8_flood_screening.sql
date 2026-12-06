-- twin 0023 — M8 flood and water-related hazard intelligence: the register of flood SCREENING products
-- (docs/insar-city-digital-twin/20-m8-flood-hazard-screening.md).
-- Forward-only; 0001–0022 and their checksums are untouched. No table, column, index, view, trigger, constraint or row
-- of an earlier migration is removed or rewritten; no grant is issued (the role model applies them).
--
-- Why a migration is needed at all:
--   1. provenance.source_id references data_source, which only a migration writes: the screening products need their
--      own source row (they are derived in-house from the accepted M3 surface model, extents and rainfall crops).
--   2. the products live in their OWN storage area (PE_M8_FLOOD_ROOT), apart from the accepted M3 areas and the
--      rainfall root. raster_asset.storage_area does not allow it, and re-creating that CHECK a second time (0011 did
--      it once) would again replace a constraint of an accepted schema. Instead the flood products get their own
--      register, which also lets the DATABASE hold the scenario contract (05 §6.7) instead of trusting every writer:
--        * a product is a regional screening result — no other class can be stored;
--        * a grid of 30 m or coarser is labelled "regional";
--        * scenario and scenario date are mandatory (100 % labelling);
--        * a return period is either the literal 'not established' or a number of years WITH its basis;
--        * validation is NOT VERIFIED unless a measured CSI against an INDEPENDENT REAL event extent is recorded with
--          its evidence reference — a synthetic fixture cannot be stored as validation at all;
--        * at least one limitation is recorded.
--
-- Rasters stay files (ADR-0001 / ADR-0005): this table holds path, checksum, grid facts, footprint and the contract.
-- Coverage states are coverage_record rows (ADR-0009); lineage is dataset_generation / processing_run /
-- processing_input / provenance, as for every other layer. No geographic record is created by this migration:
-- ingestion is `python -m PE.twin.ingest_flood`.

-- The source row takes the schema defaults for the licensing states (0005): internal_use 'not_authorized',
-- distribution_clearance 'pending_legal_review', legal_review 'pending'. The inputs of the products (m3.*, rain.*) carry
-- the Owner's authorisation for internal engineering; whether that extends to the derived flood products is NOT
-- recorded anywhere, and this migration does not record it on the Owner's behalf.
INSERT INTO data_source (source_id, name, origin_class, provider, catalogue_ref, licence, licence_verified,
                         permitted_use, notes) VALUES
 ('m8.flood_terrain_screening',
  'M8 flood-hazard regional screening indices (terrain: depression depth, HAND, contributing area, TWI; upstream rainfall input per rainfall provider)',
  'derived', 'Weespas PE (derived from Copernicus DEM GLO-30, the M3 processing extents and the rainfall providers'' crops)',
  'NOT APPLICABLE',
  'derived in-house; inherits the Copernicus WorldDEM-30 licence (custom ESA licence; notices required), the HydroSHEDS '
  'licence of the extents and each rainfall provider''s licence', false,
  'regional screening only — not a validated hydraulic model, not a site-level depth, not a warning; no owner '
  'authorisation is recorded for the derived products; external distribution pending legal review',
  'REGIONAL SCREENING on a 30 m Digital SURFACE Model; return period not established; validation against independent '
  'event extents NOT VERIFIED');

CREATE TABLE flood_product (
    product_uid         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    generation_uid      uuid NOT NULL REFERENCES dataset_generation,
    admin_unit_uid      uuid NOT NULL REFERENCES admin_unit,
    layer               text NOT NULL CHECK (layer ~ '^flood_[a-z0-9_]+$'),
    product_class       text NOT NULL CHECK (product_class = 'regional_screening'),
    storage_area        text NOT NULL CHECK (storage_area = 'PE_M8_FLOOD_ROOT'),
    run_id              text NOT NULL CHECK (run_id <> ''),
    rel_path            text NOT NULL CHECK (rel_path <> '' AND rel_path !~ '(^/|\.\.)'),
    sha256              text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    bytes               bigint NOT NULL CHECK (bytes > 0),
    crs                 text NOT NULL CHECK (crs ~ '^EPSG:[0-9]+$'),
    resolution_m        double precision NOT NULL CHECK (resolution_m > 0),
    resolution_label    text NOT NULL CHECK (resolution_label IN ('regional', 'local')),
    units               text NOT NULL CHECK (units <> ''),
    nodata              double precision NOT NULL,
    footprint           geometry(Polygon, 4326) NOT NULL CHECK (ST_IsValid(footprint) AND NOT ST_IsEmpty(footprint)),
    scenario_id         text NOT NULL CHECK (scenario_id <> ''),
    scenario            jsonb NOT NULL,
    scenario_date       daterange NOT NULL CHECK (NOT isempty(scenario_date) AND NOT lower_inf(scenario_date)
                                                  AND NOT upper_inf(scenario_date)),
    return_period       text NOT NULL CHECK (return_period = 'not established' OR return_period ~ '^[0-9]+(\.[0-9]+)? years$'),
    return_period_basis text,
    validation_status   text NOT NULL CHECK (validation_status IN ('NOT VERIFIED', 'MEASURED')),
    validation_evidence_class text NOT NULL CHECK (validation_evidence_class IN ('none', 'independent_real')),
    validation_method   text NOT NULL CHECK (validation_method <> ''),
    validation_evidence_ref text,
    csi                 double precision CHECK (csi BETWEEN 0 AND 1),
    model_id            text NOT NULL CHECK (model_id <> ''),
    model_version       text NOT NULL CHECK (model_version <> ''),
    limitations         text[] NOT NULL CHECK (cardinality(limitations) >= 1),
    attributes          jsonb NOT NULL,
    provenance_uid      uuid NOT NULL REFERENCES provenance,
    recorded_at         timestamptz NOT NULL DEFAULT now(),
    UNIQUE (generation_uid, rel_path),
    UNIQUE (generation_uid, layer, admin_unit_uid, scenario_id),
    -- 05 §6.7: a grid of 30 m or coarser is a REGIONAL product
    CONSTRAINT flood_product_regional_label CHECK (resolution_m < 30 OR resolution_label = 'regional'),
    -- a return period is stated only with what establishes it
    CONSTRAINT flood_product_return_period_basis
        CHECK ((return_period = 'not established') = (return_period_basis IS NULL OR btrim(return_period_basis) = '')),
    -- validated only by a measured score against independent real evidence that is named; otherwise NOT VERIFIED
    CONSTRAINT flood_product_validation_evidence
        CHECK (CASE validation_status
                   WHEN 'MEASURED' THEN csi IS NOT NULL AND validation_evidence_class = 'independent_real'
                                        AND validation_evidence_ref IS NOT NULL AND btrim(validation_evidence_ref) <> ''
                   ELSE csi IS NULL AND validation_evidence_class = 'none' AND validation_evidence_ref IS NULL
               END)
);
CREATE INDEX ix_flood_product_lookup ON flood_product (layer, admin_unit_uid, recorded_at DESC);
CREATE INDEX ix_flood_product_footprint ON flood_product USING gist (footprint);

CREATE TRIGGER trg_flood_product_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON flood_product
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
