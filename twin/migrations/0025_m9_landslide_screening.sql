-- twin 0025 — M9 landslide and slope-instability intelligence: the register of landslide terrain SCREENING products
-- (docs/insar-city-digital-twin/22-m9-landslide-susceptibility-screening.md).
-- Forward-only; 0001–0024 and their checksums are untouched. No table, column, index, view, function, trigger,
-- constraint or row of an earlier migration is removed or rewritten; no grant is issued (the role model applies
-- them: ops/db/privileges.py TWIN). No SECURITY DEFINER function is created.
--
-- What the products are: terrain factor layers (aspect, profile and plan curvature, local relief) and one unitless
-- screening index, derived in-house from the accepted M3 surface model (Copernicus DEM GLO-30 — a Digital SURFACE
-- Model, not bare earth) and its M3 slope product, at 30 m, over the M3 processing extents. They are REGIONAL,
-- PROVISIONAL and UNVALIDATED: no landslide inventory exists (DS-LS-004 unavailable; DS-LS-001 / DS-LS-002 not
-- acquired), nothing is trained or calibrated, and ROC AUC validation (05 §6.7) is NOT VERIFIED — DATA-BLOCKED.
--
-- Why a migration (as 0023 for flood): provenance.source_id references data_source, which only a migration writes;
-- the products live in their own storage area (PE_M9_LANDSLIDE_ROOT); and the DATABASE, not each writer, holds the
-- contract. In THIS VERSION that contract has NO path to a validated state:
--   * a product is a regional screening result, labelled exactly REGIONAL / PROVISIONAL / UNVALIDATED;
--   * a grid of 30 m or coarser is labelled "regional";
--   * the surface is recorded as a digital surface model;
--   * validation is 'NOT VERIFIED' with evidence class 'none' and NO score — nothing else can be stored. There is no
--     MEASURED status, no AUC column that accepts a value and no evidence reference: a claim of validation is not a
--     row this table can hold;
--   * a coverage_record of a landslide layer can never be written 'validated' or 'validated_with_limitations'.
-- Lifting any of this needs a later, reviewed migration together with an Owner-approved validation protocol and a
-- genuinely independent inventory — not a change of data.
--
-- Rasters stay files (ADR-0001 / ADR-0005): this table holds path, checksum, grid facts, footprint and the contract.
-- Coverage states are coverage_record rows (ADR-0009); lineage is dataset_generation / processing_run /
-- processing_input / provenance, as for every other layer. No geographic record, no product and no coverage record is
-- created by this migration: ingestion is `python -m PE.twin.ingest_landslide`.

DO $check$
BEGIN
    IF right(current_user, length('twin_owner')) <> 'twin_owner' THEN
        RAISE EXCEPTION 'twin 0025: run as the twin owner role (SET ROLE <prefix>twin_owner), not as %', current_user;
    END IF;
END
$check$;

-- The source row takes the schema defaults for the licensing states (0005): internal_use 'not_authorized',
-- distribution_clearance 'pending_legal_review', legal_review 'pending'. The inputs (m3.*) carry the Owner's
-- authorisation for internal engineering; whether that extends to the derived landslide products is NOT recorded
-- anywhere, and this migration does not record it on the Owner's behalf.
INSERT INTO data_source (source_id, name, origin_class, provider, catalogue_ref, licence, licence_verified,
                         permitted_use, notes) VALUES
 ('m9.landslide_terrain_screening',
  'M9 landslide terrain screening: factor layers (aspect, profile and plan curvature, local relief) and a unitless, uncalibrated screening index',
  'derived', 'Weespas PE (derived from Copernicus DEM GLO-30, its M3 slope product and the M3 processing extents)',
  'DS-LS-003',
  'derived in-house; inherits the Copernicus WorldDEM-30 licence (custom ESA licence; notices required) and the '
  'HydroSHEDS licence of the extents', false,
  'regional screening only — provisional and unvalidated; not a probability of occurrence, not a hazard '
  'classification, not a site-level assessment; no owner authorisation is recorded for the derived products; external '
  'distribution pending legal review',
  'REGIONAL · PROVISIONAL · UNVALIDATED on a 30 m Digital SURFACE Model (not bare earth); index weights are engineering '
  'assumptions; validation against a landslide inventory NOT VERIFIED — DATA-BLOCKED (DS-LS-004)');

CREATE TABLE landslide_product (
    product_uid         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    generation_uid      uuid NOT NULL REFERENCES dataset_generation,
    admin_unit_uid      uuid NOT NULL REFERENCES admin_unit,
    layer               text NOT NULL CHECK (layer ~ '^landslide_[a-z0-9_]+$'),
    kind                text NOT NULL CHECK (kind IN ('factor', 'screening_index')),
    product_class       text NOT NULL CHECK (product_class = 'regional_screening'),
    labels              text[] NOT NULL CHECK (labels = ARRAY['REGIONAL', 'PROVISIONAL', 'UNVALIDATED']),
    surface_model       text NOT NULL CHECK (surface_model = 'digital_surface_model'),
    storage_area        text NOT NULL CHECK (storage_area = 'PE_M9_LANDSLIDE_ROOT'),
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
    -- no validation exists in this version: the only storable status, class and score
    validation_status   text NOT NULL CHECK (validation_status = 'NOT VERIFIED'),
    validation_evidence_class text NOT NULL CHECK (validation_evidence_class = 'none'),
    validation_method   text NOT NULL CHECK (validation_method <> ''),
    validation_reason   text NOT NULL CHECK (validation_reason <> ''),
    auc                 double precision CHECK (auc IS NULL),
    model_id            text NOT NULL CHECK (model_id <> ''),
    model_version       text NOT NULL CHECK (model_version <> ''),
    limitations         text[] NOT NULL CHECK (cardinality(limitations) >= 1),
    attributes          jsonb NOT NULL,
    provenance_uid      uuid NOT NULL REFERENCES provenance,
    recorded_at         timestamptz NOT NULL DEFAULT now(),
    UNIQUE (generation_uid, rel_path),
    UNIQUE (generation_uid, layer, admin_unit_uid, scenario_id),
    -- 05 §6.7: a grid of 30 m or coarser is a REGIONAL product
    CONSTRAINT landslide_product_regional_label CHECK (resolution_m < 30 OR resolution_label = 'regional')
);
CREATE INDEX ix_landslide_product_lookup ON landslide_product (layer, admin_unit_uid, recorded_at DESC);
CREATE INDEX ix_landslide_product_footprint ON landslide_product USING gist (footprint);
COMMENT ON TABLE landslide_product IS
    'M9 landslide terrain screening products: REGIONAL, PROVISIONAL, UNVALIDATED. Append-only. No row can claim a '
    'validation result: validation_status is NOT VERIFIED, auc is NULL. A missing row or value is never low susceptibility.';

CREATE TRIGGER trg_landslide_product_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON landslide_product
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();

-- A landslide layer has no validated state in this version — whoever writes the coverage record.
CREATE FUNCTION twin_landslide_coverage_never_validated() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'twin landslide: coverage state % of % is refused — no landslide layer is validated: no independent inventory, no Owner-approved validation protocol and no validation path exist in this version (NOT VERIFIED — DATA-BLOCKED)',
        NEW.state, NEW.layer USING ERRCODE = 'check_violation';
END $$;
CREATE TRIGGER trg_coverage_record_landslide_validated BEFORE INSERT ON coverage_record
    FOR EACH ROW WHEN (NEW.layer LIKE 'landslide\_%' AND NEW.state IN ('validated', 'validated_with_limitations'))
    EXECUTE FUNCTION twin_landslide_coverage_never_validated();
