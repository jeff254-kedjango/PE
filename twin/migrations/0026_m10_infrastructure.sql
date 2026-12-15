-- twin 0026 — M10 Core, Critical Infrastructure Intelligence: the FOUNDATION of the infrastructure register
-- (docs/insar-city-digital-twin/23-m10-critical-infrastructure.md). Roads, bridges, dams and reservoirs, utilities and
-- facilities as assets of the EXISTING permanent identity (asset, 0002 / ADR-0003), each with a mandatory sensitivity
-- class of the EXISTING scheme (06 §2), source lineage and database-enforced access.
--
-- Forward-only; 0001–0025 and their checksums are untouched. No table, column, index, view, function, trigger,
-- constraint, policy or row of an earlier migration is removed or rewritten. Added: one data_source row (the SYNTHETIC
-- fixture source — no real infrastructure source is registered), five tables, their indexes and guards, row-level
-- security on infrastructure_asset, ONE additional RESTRICTIVE policy on each of asset and wsp_identity_ledger (the
-- three policies of 0018 on those tables stay as they are), two SECURITY DEFINER functions for the audited read of
-- restricted infrastructure (the pattern of 0018 / 0021) and their EXECUTE grant. No other grant is issued (the role
-- model applies them: ops/db/privileges.py TWIN).
--
-- NO INFRASTRUCTURE RECORD IS CREATED HERE, and none can be created for a real source: provenance.source_id and
-- infrastructure_dataset.source_id reference data_source, which only a migration writes, and this migration registers
-- ONLY 'm10.synthetic_fixture'. Every catalogue source of 03 §G (DS-INF-001 … 008) is NOT ACQUIRED, its licence or
-- agreement unresolved (ODbL / ADR-0008, CC BY 4.0 graded S, partner agreements — risk R-01): registering one needs a
-- later, reviewed migration that records its verified licence state. A synthetic dataset is recorded as synthetic
-- (source, dataset, asset origin, provenance — all bound together below) and can never be stored as real.
--
-- CLASSIFICATION (06 §2; no other scheme is introduced). An infrastructure asset record is either
--   C0  Public geographic          default access: Public
--   C4  Sensitive infrastructure   default access: Institutional / authorised operator
-- C1 (analytics), C2 / C3 (personal) and C5 (professional evidence) do not describe an asset record and are refused.
-- sensitivity_class is NOT NULL and has NO default: a record that does not state its class is not stored. A utility
-- asset is C4 (04 §2 row 13: "restricted sensitivity class"; 06 §2: utility networks, substations, water-network
-- topology). An asset of the five infrastructure kinds without a register row cannot be committed (deferred check),
-- so "sensitivity class assigned" (05 §6.8) is 100 % by construction.
--
-- WHO READS WHAT (fail closed — an allow-list; a role nobody named, a missing register row, a missing authority → nothing):
--   twin_worker   every row (registration, ingestion, the quality report).
--   twin_api, twin_reviewer, PUBLIC
--                 C0 rows only — of infrastructure_asset AND, through the new RESTRICTIVE policies, of asset and
--                 wsp_identity_ledger; asset_geometry_version, attribute_assertion, asset_xref and asset_lineage follow,
--                 because their 0018 policies read asset under its policies. A C4 asset — its identifier, kind,
--                 geometry, attributes, operator, references — does not exist for these credentials. The same holds
--                 for an infrastructure-kind asset that has no register row.
--   C4, public    absent. Only where the dataset records a decision to publish generalised presence
--                 (c4_public_disclosure = 'generalised' with its decision reference; default 'withheld') does the
--                 database itself derive infrastructure_public_generalised: the family and a 1 000 m grid cell
--                 (06 §4: "generalised (e.g. ≥ 500 m) or not at all") — no identifier, no type, no operator, no count.
--   C4, authorised an account the Owner granted (infrastructure_access_grant — migration-only, append-only, EMPTY:
--                 nobody is granted here) for that family and county, with the Weespas role `authority`
--                 (institutional / authorised operator) or `staff` / `admin` (break-glass), verified by the database
--                 (twin_verified_session, 0021 — never an argument), through twin_infrastructure_read_request()
--                 (committed) and twin_infrastructure_read(): a stated reason, and an append-only
--                 restricted_access_audit row for the request and for EVERY asset returned (06 §4: every read of C4).
--   twin_backup   BYPASSRLS (role model, unchanged). superuser: bypasses row security.
--
-- Geometry stays in asset_geometry_version (0002: SRID 4326, valid, not empty); source references in
-- infrastructure_asset.source_record_id; lineage in dataset_generation / processing_run / provenance.
-- Run as <prefix>twin_owner.

DO $check$
DECLARE
    prefix text;
BEGIN
    IF right(current_user, length('twin_owner')) <> 'twin_owner' THEN
        RAISE EXCEPTION 'twin 0026: run as the twin owner role (SET ROLE <prefix>twin_owner), not as %', current_user;
    END IF;
    prefix := left(current_user, length(current_user) - length('twin_owner'));
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = prefix || 'twin_worker')
       OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = prefix || 'twin_reviewer') THEN
        RAISE EXCEPTION 'twin 0026: roles % and % must exist (provision the role model first)',
            prefix || 'twin_worker', prefix || 'twin_reviewer';
    END IF;
    IF to_regprocedure('public.twin_verified_session()') IS NULL THEN
        RAISE EXCEPTION 'twin 0026: twin_verified_session() (0021) is missing';
    END IF;
END
$check$;

-- ---- 1. the only source this migration registers: the synthetic fixture -----------------------------------------------
INSERT INTO data_source (source_id, name, origin_class, provider, catalogue_ref, licence, licence_verified,
                         permitted_use, notes) VALUES
 ('m10.synthetic_fixture',
  'M10 infrastructure SYNTHETIC TEST FIXTURE (generated records; not a road, bridge, dam, utility or facility of the real world)',
  'simulated', 'Weespas PE (generated in-house)', 'NOT APPLICABLE',
  'generated in-house; no third-party licence', true,
  'software testing and demonstration of the register only; never an observation of the real world, never published as real',
  'SYNTHETIC. No real infrastructure source is registered: DS-INF-001 … 008 are NOT ACQUIRED and their licence / agreement '
  'state is unresolved (03 §G; ADR-0008; risk R-01)');

-- ---- 2. what was ingested: one row per dataset generation ------------------------------------------------------------
CREATE TABLE infrastructure_dataset (
    dataset_uid          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    generation_uid       uuid NOT NULL UNIQUE REFERENCES dataset_generation,
    source_id            text NOT NULL REFERENCES data_source,
    catalogue_ref        text NOT NULL CHECK (catalogue_ref <> ''),            -- DS-INF-00n, or NOT APPLICABLE (synthetic)
    contract_version     text NOT NULL CHECK (contract_version ~ '^pe-infrastructure-contract/[0-9]+$'),
    source_version       text NOT NULL CHECK (source_version <> ''),
    source_date          date NOT NULL,                                        -- the release / data date of the dataset
    licence              text NOT NULL CHECK (licence <> ''),
    licence_state        text NOT NULL CHECK (licence_state IN ('verified_permits_ingestion', 'synthetic_no_licence')),
    agreement_ref        text CHECK (agreement_ref IS NULL OR btrim(agreement_ref) <> ''),
    is_synthetic         boolean NOT NULL,
    labels               text[] NOT NULL,
    crs_declared         text NOT NULL CHECK (crs_declared ~ '^EPSG:[0-9]+$'), -- the CRS of the source; storage is EPSG:4326
    bundle_sha256        text NOT NULL CHECK (bundle_sha256 ~ '^[0-9a-f]{64}$'),
    record_count         integer NOT NULL CHECK (record_count > 0),
    -- 06 §4: C4 geometry is public only generalised, or not at all. The safe default is not at all.
    c4_public_disclosure text NOT NULL DEFAULT 'withheld' CHECK (c4_public_disclosure IN ('withheld', 'generalised')),
    c4_disclosure_decision_ref text,
    recorded_at          timestamptz NOT NULL DEFAULT clock_timestamp(),
    recorded_by          text NOT NULL DEFAULT session_user,
    CONSTRAINT infrastructure_dataset_synthetic_source CHECK (is_synthetic = (source_id = 'm10.synthetic_fixture')),
    CONSTRAINT infrastructure_dataset_synthetic_label
        CHECK (CASE WHEN is_synthetic THEN licence_state = 'synthetic_no_licence' AND 'SYNTHETIC' = ANY (labels)
                    ELSE licence_state = 'verified_permits_ingestion' AND NOT ('SYNTHETIC' = ANY (labels)) END),
    CONSTRAINT infrastructure_dataset_c4_disclosure_decision
        CHECK (c4_public_disclosure = 'withheld'
               OR (c4_disclosure_decision_ref IS NOT NULL AND length(btrim(c4_disclosure_decision_ref)) >= 3))
);
COMMENT ON TABLE infrastructure_dataset IS
    'M10: one row per ingested infrastructure dataset generation — source, version, source date, licence state, synthetic '
    'flag. Append-only. A synthetic dataset is bound to the synthetic source and labelled SYNTHETIC; it is never real.';

CREATE FUNCTION twin_infrastructure_dataset_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    g  dataset_generation%ROWTYPE;
    ds data_source%ROWTYPE;
BEGIN
    NEW.recorded_at := clock_timestamp();
    NEW.recorded_by := session_user;
    SELECT * INTO g FROM dataset_generation WHERE generation_uid = NEW.generation_uid;
    SELECT * INTO ds FROM data_source WHERE source_id = NEW.source_id;
    IF g.manifest_sha256 IS DISTINCT FROM NEW.bundle_sha256 THEN
        RAISE EXCEPTION 'twin infrastructure: the dataset is not the bundle its generation registered'
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    -- a synthetic dataset is a simulated generation of the simulated source, and only that
    IF NEW.is_synthetic IS DISTINCT FROM g.contains_simulated OR NEW.is_synthetic IS DISTINCT FROM (ds.origin_class = 'simulated') THEN
        RAISE EXCEPTION 'twin infrastructure: synthetic flag % does not agree with the generation (contains simulated: %) and the source (origin %) — a synthetic dataset is never recorded as real, a real one never as synthetic',
            NEW.is_synthetic, g.contains_simulated, ds.origin_class USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    -- a real source is ingested only when its licence is verified AND the Owner authorised its internal use (0005)
    IF NOT NEW.is_synthetic AND NOT (ds.licence_verified AND ds.internal_use = 'authorized_internal_engineering') THEN
        RAISE EXCEPTION 'twin infrastructure: source % may not be ingested — licence verified: %, internal use: % (03 §G: not acquired / licence or agreement unresolved)',
            NEW.source_id, ds.licence_verified, ds.internal_use USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_infrastructure_dataset_check BEFORE INSERT ON infrastructure_dataset
    FOR EACH ROW EXECUTE FUNCTION twin_infrastructure_dataset_check();
CREATE TRIGGER trg_infrastructure_dataset_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON infrastructure_dataset
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();

-- ---- 3. public generalisation of sensitive geometry (06 §4) ------------------------------------------------------------
-- The 1 000 m cell of the EPSG:32737 grid (ADR-0002 planar CRS) that holds the centroid of a geometry, in EPSG:4326.
-- 1 000 m ≥ the 500 m of 06 §4. IMMUTABLE (ST_Transform is): it is used in a CHECK constraint — which a restore
-- evaluates with an EMPTY search_path while it loads the rows, so the function pins its own (PostGIS lives in public).
CREATE FUNCTION twin_infrastructure_generalise(g geometry) RETURNS geometry LANGUAGE sql IMMUTABLE PARALLEL SAFE
SET search_path = pg_catalog, public AS $$
    SELECT ST_Transform(ST_MakeEnvelope(floor(ST_X(c) / 1000.0) * 1000.0, floor(ST_Y(c) / 1000.0) * 1000.0,
                                        floor(ST_X(c) / 1000.0) * 1000.0 + 1000.0, floor(ST_Y(c) / 1000.0) * 1000.0 + 1000.0,
                                        32737), 4326)
      FROM (SELECT ST_Transform(ST_Centroid(g), 32737) AS c) x
$$;

CREATE TABLE infrastructure_public_generalised (
    generalised_uid uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    dataset_uid     uuid NOT NULL REFERENCES infrastructure_dataset,
    admin_unit_uid  uuid NOT NULL REFERENCES admin_unit,
    family          text NOT NULL CHECK (family IN ('road', 'bridge', 'dam_reservoir', 'utility', 'facility')),
    cell            geometry(Polygon, 4326) NOT NULL CHECK (ST_IsValid(cell) AND NOT ST_IsEmpty(cell)),
    cell_size_m     integer NOT NULL CHECK (cell_size_m = 1000),
    is_synthetic    boolean NOT NULL,
    recorded_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (dataset_uid, admin_unit_uid, family, cell),
    -- a row is a whole grid cell and nothing finer: the cell regenerates itself from its own centroid
    CONSTRAINT infrastructure_public_generalised_is_grid_cell
        CHECK (ST_AsBinary(cell) = ST_AsBinary(twin_infrastructure_generalise(cell)))
);
CREATE INDEX ix_infrastructure_public_generalised_cell ON infrastructure_public_generalised USING gist (cell);
COMMENT ON TABLE infrastructure_public_generalised IS
    'M10: the ONLY public trace of C4 infrastructure — family and a 1 000 m grid cell, no identifier, type, operator or '
    'count. Written by the database when a C4 asset of a dataset with c4_public_disclosure = generalised is registered. '
    'Empty unless such a decision is recorded.';
CREATE FUNCTION twin_infrastructure_generalised_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF pg_trigger_depth() < 2 THEN
        RAISE EXCEPTION 'twin infrastructure: infrastructure_public_generalised is written only when a C4 asset is registered'
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_infrastructure_public_generalised_guard BEFORE INSERT ON infrastructure_public_generalised
    FOR EACH ROW EXECUTE FUNCTION twin_infrastructure_generalised_guard();
CREATE TRIGGER trg_infrastructure_public_generalised_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON infrastructure_public_generalised
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();

-- ---- 4. the register: one row per infrastructure asset ----------------------------------------------------------------
CREATE TABLE infrastructure_asset (
    asset_uid         uuid PRIMARY KEY REFERENCES asset,
    dataset_uid       uuid NOT NULL REFERENCES infrastructure_dataset,
    admin_unit_uid    uuid NOT NULL REFERENCES admin_unit,                    -- the county the record is reported under
    family            text NOT NULL CHECK (family IN ('road', 'bridge', 'dam_reservoir', 'utility', 'facility')),
    asset_kind        text NOT NULL,                                          -- = asset.kind (checked)
    asset_type        text NOT NULL,
    -- 06 §2. NOT NULL, NO DEFAULT: nothing makes an asset public by omission.
    sensitivity_class text NOT NULL CHECK (sensitivity_class IN ('C0', 'C4')),
    sensitivity_basis text NOT NULL CHECK (length(btrim(sensitivity_basis)) >= 3),   -- who / what assigned the class
    -- 05 §6.8 attribute completeness: class, owner / operator, source date. Unknown = NULL AND named in missing_metadata.
    asset_class       text CHECK (asset_class IS NULL OR btrim(asset_class) <> ''),         -- the source's own class, verbatim
    owner_operator    text CHECK (owner_operator IS NULL OR btrim(owner_operator) <> ''),   -- an organisation, never a person
    source_date       date,
    missing_metadata  text[] NOT NULL,
    source_record_id  text NOT NULL CHECK (source_record_id ~ '^[[:graph:]]{1,200}$'),      -- the record's id in its source
    geometry_type     text NOT NULL,                                          -- of the current geometry (stamped)
    is_synthetic      boolean NOT NULL,
    provenance_uid    uuid NOT NULL REFERENCES provenance,
    recorded_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
    recorded_by       text NOT NULL DEFAULT session_user,
    UNIQUE (dataset_uid, source_record_id),
    CONSTRAINT infrastructure_asset_family_kind
        CHECK (asset_kind = CASE family WHEN 'road' THEN 'road_segment' WHEN 'bridge' THEN 'bridge'
                                        WHEN 'dam_reservoir' THEN 'dam_reservoir' WHEN 'utility' THEN 'utility_asset'
                                        WHEN 'facility' THEN 'facility' END),
    CONSTRAINT infrastructure_asset_type
        CHECK (CASE family
                   WHEN 'road' THEN asset_type IN ('road_segment')
                   WHEN 'bridge' THEN asset_type IN ('road_bridge', 'rail_bridge', 'footbridge', 'culvert', 'other')
                   WHEN 'dam_reservoir' THEN asset_type IN ('dam', 'reservoir', 'dam_and_reservoir')
                   WHEN 'utility' THEN asset_type IN ('power_line', 'power_substation', 'power_plant', 'water_pipeline',
                                                      'water_treatment', 'water_storage', 'water_pumping',
                                                      'sanitation_pipeline', 'wastewater_treatment', 'other')
                   WHEN 'facility' THEN asset_type IN ('health_facility', 'school', 'other')
               END),
    -- 04 §2 row 13 / 06 §2: a utility asset is sensitive infrastructure
    CONSTRAINT infrastructure_asset_utility_is_c4 CHECK (family <> 'utility' OR sensitivity_class = 'C4'),
    CONSTRAINT infrastructure_asset_missing_class CHECK ((asset_class IS NULL) = ('asset_class' = ANY (missing_metadata))),
    CONSTRAINT infrastructure_asset_missing_operator CHECK ((owner_operator IS NULL) = ('owner_operator' = ANY (missing_metadata))),
    CONSTRAINT infrastructure_asset_missing_source_date CHECK ((source_date IS NULL) = ('source_date' = ANY (missing_metadata)))
);
-- the bounded reads: a county and a family, by class (the spatial condition uses ix_asset_geometry_geom, 0002)
CREATE INDEX ix_infrastructure_asset_lookup ON infrastructure_asset (admin_unit_uid, family, sensitivity_class);
CREATE INDEX ix_infrastructure_asset_dataset ON infrastructure_asset (dataset_uid);
COMMENT ON TABLE infrastructure_asset IS
    'M10 register: one row per road segment, bridge, dam / reservoir, utility asset or facility, on the permanent identity '
    'of asset. sensitivity_class (06 §2: C0 or C4) is mandatory. Append-only. Row-level security: C4 rows are read by the '
    'registrar and through twin_infrastructure_read() only.';

CREATE FUNCTION twin_infrastructure_asset_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    a   asset%ROWTYPE;
    d   infrastructure_dataset%ROWTYPE;
    p   provenance%ROWTYPE;
    g   geometry;
    gt  text;
    ok  text[];
BEGIN
    NEW.recorded_at := clock_timestamp();
    NEW.recorded_by := session_user;
    SELECT * INTO a FROM asset WHERE asset_uid = NEW.asset_uid;
    IF NOT FOUND OR a.kind <> NEW.asset_kind THEN
        RAISE EXCEPTION 'twin infrastructure: a register row names an asset of its own kind' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    SELECT * INTO d FROM infrastructure_dataset WHERE dataset_uid = NEW.dataset_uid;
    SELECT * INTO p FROM provenance WHERE provenance_uid = NEW.provenance_uid;
    -- synthetic is synthetic everywhere: the asset, its dataset and its provenance agree, or nothing is stored
    IF NEW.is_synthetic IS DISTINCT FROM d.is_synthetic OR NEW.is_synthetic IS DISTINCT FROM (a.origin_class = 'simulated')
       OR NEW.is_synthetic IS DISTINCT FROM p.rests_on_simulation THEN
        RAISE EXCEPTION 'twin infrastructure: synthetic flag % does not agree with the dataset (%), the asset origin (%) and the provenance (rests on simulation: %)',
            NEW.is_synthetic, d.is_synthetic, a.origin_class, p.rests_on_simulation USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF p.source_id IS DISTINCT FROM d.source_id OR p.generation_uid IS DISTINCT FROM d.generation_uid THEN
        RAISE EXCEPTION 'twin infrastructure: the provenance of a register row is the provenance of its dataset (source and generation)'
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    -- geometry: the current version of the asset (0002: SRID 4326, valid, not empty), of a type the family allows
    SELECT v.geom INTO g FROM asset_geometry_version v WHERE v.asset_uid = NEW.asset_uid AND v.superseded_at IS NULL;
    IF g IS NULL THEN
        RAISE EXCEPTION 'twin infrastructure: % has no current geometry', a.wsp_id USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    gt := GeometryType(g);
    ok := CASE NEW.family
              WHEN 'road' THEN ARRAY['LINESTRING', 'MULTILINESTRING']
              WHEN 'bridge' THEN ARRAY['LINESTRING', 'MULTILINESTRING', 'POLYGON', 'MULTIPOLYGON']
              WHEN 'dam_reservoir' THEN ARRAY['POLYGON', 'MULTIPOLYGON', 'LINESTRING']
              WHEN 'utility' THEN ARRAY['POINT', 'LINESTRING', 'MULTILINESTRING', 'POLYGON', 'MULTIPOLYGON']
              WHEN 'facility' THEN ARRAY['POINT', 'POLYGON', 'MULTIPOLYGON'] END;
    IF ST_SRID(g) <> 4326 OR NOT (gt = ANY (ok)) THEN
        RAISE EXCEPTION 'twin infrastructure: geometry of % is % (SRID %); a % is one of %', a.wsp_id, gt, ST_SRID(g), NEW.family, ok
            USING ERRCODE = 'check_violation';
    END IF;
    IF ST_XMin(g) < -180 OR ST_XMax(g) > 180 OR ST_YMin(g) < -90 OR ST_YMax(g) > 90 THEN
        RAISE EXCEPTION 'twin infrastructure: geometry of % is outside EPSG:4326 lon/lat bounds', a.wsp_id USING ERRCODE = 'check_violation';
    END IF;
    -- the county: an administrative unit of level county whose boundary (when one is loaded) the geometry touches
    IF NOT EXISTS (SELECT 1 FROM admin_unit u WHERE u.admin_unit_uid = NEW.admin_unit_uid AND u.level = 'county') THEN
        RAISE EXCEPTION 'twin infrastructure: a register row is reported under a county' USING ERRCODE = 'check_violation';
    END IF;
    IF EXISTS (SELECT 1 FROM admin_boundary_version b WHERE b.admin_unit_uid = NEW.admin_unit_uid)
       AND NOT EXISTS (SELECT 1 FROM admin_boundary_version b WHERE b.admin_unit_uid = NEW.admin_unit_uid AND ST_Intersects(b.geom, g)) THEN
        RAISE EXCEPTION 'twin infrastructure: geometry of % does not touch the county it is reported under (axis order or CRS?)', a.wsp_id
            USING ERRCODE = 'check_violation';
    END IF;
    NEW.geometry_type := gt;
    -- 06 §4: public presence of a C4 asset is a generalised cell, and only where the dataset records that decision
    IF NEW.sensitivity_class = 'C4' AND d.c4_public_disclosure = 'generalised' THEN
        INSERT INTO infrastructure_public_generalised (dataset_uid, admin_unit_uid, family, cell, cell_size_m, is_synthetic)
        VALUES (NEW.dataset_uid, NEW.admin_unit_uid, NEW.family, twin_infrastructure_generalise(g), 1000, NEW.is_synthetic)
        ON CONFLICT DO NOTHING;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_infrastructure_asset_check BEFORE INSERT ON infrastructure_asset
    FOR EACH ROW EXECUTE FUNCTION twin_infrastructure_asset_check();
CREATE TRIGGER trg_infrastructure_asset_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON infrastructure_asset
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();

-- An asset of an infrastructure kind exists only with its register row — and so with its sensitivity class (checked
-- at COMMIT, whatever its origin: a simulated fixture is classified too).
CREATE FUNCTION twin_asset_infrastructure_required() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM infrastructure_asset i WHERE i.asset_uid = NEW.asset_uid) THEN
        RAISE EXCEPTION 'twin infrastructure: % has no register row — an infrastructure asset exists only with its sensitivity class, source and provenance',
            NEW.wsp_id USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER trg_asset_infrastructure_required AFTER INSERT ON asset
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    WHEN (NEW.kind IN ('road_segment', 'bridge', 'dam_reservoir', 'utility_asset', 'facility'))
    EXECUTE FUNCTION twin_asset_infrastructure_required();

-- ---- 5. coverage: no validated state, and no coverage from synthetic records -------------------------------------------
-- Positional accuracy (05 §6.8) needs an independent reference sample that does not exist, and its thresholds are
-- provisional: no infrastructure layer has a validated state in this version. A synthetic dataset changes nothing
-- about what is acquired: it writes no coverage.
CREATE FUNCTION twin_infrastructure_coverage_check() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'twin infrastructure: coverage state % of % (origin basis %) is refused — no infrastructure layer is validated in this version (no independent reference sample, no Owner-approved thresholds), and synthetic records are never coverage',
        NEW.state, NEW.layer, NEW.origin_basis USING ERRCODE = 'check_violation';
END $$;
CREATE TRIGGER trg_coverage_record_infrastructure_check BEFORE INSERT ON coverage_record
    FOR EACH ROW WHEN (NEW.layer LIKE 'infrastructure\_%'
                       AND (NEW.state IN ('validated', 'validated_with_limitations') OR 'simulated' = ANY (NEW.origin_basis)))
    EXECUTE FUNCTION twin_infrastructure_coverage_check();

-- ---- 6. who may read C4: the Owner's grants (EMPTY: nobody) ------------------------------------------------------------
CREATE TABLE infrastructure_access_grant (
    grant_uid           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    subject             text NOT NULL CHECK (subject ~ '^[[:graph:]]{1,255}$'),         -- a Weespas subject id, never a name
    capability          text NOT NULL CHECK (capability IN ('institutional_read', 'staff_break_glass')),
    family              text NOT NULL CHECK (family IN ('road', 'bridge', 'dam_reservoir', 'utility', 'facility')),
    admin_unit_uid      uuid NOT NULL REFERENCES admin_unit,                           -- the jurisdiction (a county)
    action              text NOT NULL CHECK (action IN ('grant', 'withdraw')),
    valid_until         timestamptz,
    organisation        text NOT NULL CHECK (length(btrim(organisation)) >= 2),
    agreement_reference text NOT NULL CHECK (length(btrim(agreement_reference)) >= 3), -- the organisation agreement record (06 §3)
    granted_by          text NOT NULL CHECK (length(btrim(granted_by)) >= 3),          -- the Owner's name for the decision
    approval_reference  text NOT NULL CHECK (length(btrim(approval_reference)) >= 3),
    recorded_at         timestamptz NOT NULL DEFAULT clock_timestamp(),
    recorded_by         text NOT NULL DEFAULT session_user,
    CHECK (action = 'grant' OR valid_until IS NULL)
);
CREATE INDEX ix_infrastructure_access_grant_subject
    ON infrastructure_access_grant (subject, capability, family, admin_unit_uid, recorded_at DESC);
COMMENT ON TABLE infrastructure_access_grant IS
    'M10: Owner grants to read C4 infrastructure of a family in a county (06 §3: institutional / authorised operator under '
    'agreement; staff break-glass). Migration-only, append-only. Empty = nobody. The latest row per subject, capability, '
    'family and county decides; a withdrawal or a passed valid_until ends a grant.';
CREATE FUNCTION twin_infrastructure_access_grant_stamp() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.recorded_at := clock_timestamp();
    NEW.recorded_by := session_user;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_infrastructure_access_grant_stamp BEFORE INSERT ON infrastructure_access_grant
    FOR EACH ROW EXECUTE FUNCTION twin_infrastructure_access_grant_stamp();
CREATE TRIGGER trg_infrastructure_access_grant_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON infrastructure_access_grant
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();

-- the request of a restricted infrastructure read (as restricted_read_request, 0021 — which names ONE asset and the
-- identity reviewer; an infrastructure read names an asset OR a bounded area of one family in one county)
CREATE TABLE infrastructure_read_request (
    request_uid    uuid PRIMARY KEY,                    -- = the audit_uid of its `infrastructure.read_requested` row
    subject        text NOT NULL,
    role           text NOT NULL,
    capability     text NOT NULL,
    grant_uid      uuid NOT NULL REFERENCES infrastructure_access_grant,
    mode           text NOT NULL CHECK (mode IN ('asset', 'area')),
    asset_uid      uuid REFERENCES asset,
    admin_unit_uid uuid NOT NULL REFERENCES admin_unit,
    family         text NOT NULL,
    bbox           geometry(Polygon, 4326),
    page_limit     integer NOT NULL CHECK (page_limit BETWEEN 1 AND 100),
    after_wsp_id   text,
    reason         text NOT NULL,
    request_id     text NOT NULL,
    xact           xid8 NOT NULL,                       -- the requesting transaction: it must have COMMITTED
    requested_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at     timestamptz NOT NULL,
    CHECK ((mode = 'asset') = (asset_uid IS NOT NULL))
);
CREATE INDEX ix_infrastructure_read_request_subject ON infrastructure_read_request (subject, requested_at);
CREATE TRIGGER trg_infrastructure_read_request_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON infrastructure_read_request
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();

-- The verified caller's authority to read C4 of a family in a county: the grant in force, or an exception. Plain
-- (invoker) function: called from the SECURITY DEFINER functions below it runs as the owner; no runtime role reads
-- infrastructure_access_grant.
CREATE FUNCTION twin_infrastructure_authority(p_family text, p_admin_unit_uid uuid, OUT claims jsonb, OUT capability text, OUT grant_uid uuid)
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, public, pg_temp AS $fn$
DECLARE
    g public.infrastructure_access_grant%ROWTYPE;
BEGIN
    claims := public.twin_verified_session();
    IF claims IS NULL THEN
        RAISE EXCEPTION 'twin infrastructure read: no verified session (the caller presented no valid database assertion)'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    capability := CASE WHEN claims ->> 'rol' = 'authority' THEN 'institutional_read'
                       WHEN claims ->> 'rol' IN ('staff', 'admin') THEN 'staff_break_glass' END;
    IF capability IS NULL THEN
        RAISE EXCEPTION 'twin infrastructure read: role % may not read restricted infrastructure', claims ->> 'rol'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    SELECT * INTO g FROM public.infrastructure_access_grant x
     WHERE x.subject = claims ->> 'sub' AND x.capability = twin_infrastructure_authority.capability
       AND x.family = p_family AND x.admin_unit_uid = p_admin_unit_uid
     ORDER BY x.recorded_at DESC, x.grant_uid DESC LIMIT 1;
    IF NOT FOUND OR g.action <> 'grant' OR (g.valid_until IS NOT NULL AND g.valid_until <= statement_timestamp()) THEN
        RAISE EXCEPTION 'twin infrastructure read: the account holds no grant in force for this family and county'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    grant_uid := g.grant_uid;
END
$fn$;

-- Whether the verified caller holds ANY grant in force (used so that an account without one learns nothing from the
-- answer to a request that names an identifier).
CREATE FUNCTION twin_infrastructure_any_grant() RETURNS boolean
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, public, pg_temp AS $fn$
DECLARE
    c   jsonb := public.twin_verified_session();
    cap text;
BEGIN
    IF c IS NULL THEN
        RETURN false;
    END IF;
    cap := CASE WHEN c ->> 'rol' = 'authority' THEN 'institutional_read'
                WHEN c ->> 'rol' IN ('staff', 'admin') THEN 'staff_break_glass' END;
    IF cap IS NULL THEN
        RETURN false;
    END IF;
    RETURN EXISTS (SELECT 1 FROM (SELECT DISTINCT ON (x.family, x.admin_unit_uid) x.action, x.valid_until
                                    FROM public.infrastructure_access_grant x
                                   WHERE x.subject = c ->> 'sub' AND x.capability = cap
                                   ORDER BY x.family, x.admin_unit_uid, x.recorded_at DESC, x.grant_uid DESC) z
                    WHERE z.action = 'grant' AND (z.valid_until IS NULL OR z.valid_until > statement_timestamp()));
END
$fn$;

-- Step 1 — who asks for what and why. p_scope: {"mode":"asset","wsp_id":…} or
-- {"mode":"area","county":<admin_unit code>,"family":…,"bbox":[w,s,e,n],"limit":1..100,"after":<wsp_id>|null}.
-- Must be COMMITTED before the read. An account without any grant in force is refused whatever it names. For an
-- account that holds one, NULL = no restricted infrastructure it may read exists under this identifier (not found,
-- not C4, or outside its grants — one answer, so that a grant for one county discloses nothing about another).
CREATE FUNCTION twin_infrastructure_read_request(p_scope jsonb, p_reason text, p_request_id text)
RETURNS uuid LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
DECLARE
    v_reason text := btrim(p_reason, E' \t\r\n');
    v_mode   text := p_scope ->> 'mode';
    v_asset  uuid;
    v_unit   uuid;
    v_family text;
    v_bbox   geometry;
    v_limit  integer := 1;
    v_after  text;
    v_auth   record;
    v_audit  uuid;
    b        jsonb;
BEGIN
    IF p_scope IS NULL OR jsonb_typeof(p_scope) <> 'object' OR v_mode IS NULL OR v_mode NOT IN ('asset', 'area') THEN
        RAISE EXCEPTION 'twin infrastructure read: unknown scope' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    IF p_reason IS NULL OR length(v_reason) < 3 OR length(p_reason) > 500 THEN
        RAISE EXCEPTION 'twin infrastructure read: a stated reason is required (3 to 500 characters)' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF p_request_id IS NULL OR p_request_id !~ '^[A-Za-z0-9._-]{8,64}$' THEN
        RAISE EXCEPTION 'twin infrastructure read: a request id is required' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF public.twin_verified_session() IS NULL THEN
        RAISE EXCEPTION 'twin infrastructure read: no verified session (the caller presented no valid database assertion)'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF v_mode = 'asset' THEN
        IF (p_scope ->> 'wsp_id') IS NULL OR (p_scope ->> 'wsp_id') !~ '^wsp:[a-z_]+:[0-9A-HJKMNP-TV-Z]{26}$' THEN
            RAISE EXCEPTION 'twin infrastructure read: not a permanent identifier' USING ERRCODE = 'invalid_parameter_value';
        END IF;
        IF NOT public.twin_infrastructure_any_grant() THEN
            RAISE EXCEPTION 'twin infrastructure read: the account holds no grant in force' USING ERRCODE = 'insufficient_privilege';
        END IF;
        SELECT i.asset_uid, i.admin_unit_uid, i.family INTO v_asset, v_unit, v_family
          FROM public.asset a JOIN public.infrastructure_asset i ON i.asset_uid = a.asset_uid
         WHERE a.wsp_id = p_scope ->> 'wsp_id' AND i.sensitivity_class = 'C4';
        IF NOT FOUND THEN
            RETURN NULL;                              -- nothing restricted exists under this identifier: nothing is recorded
        END IF;
        BEGIN
            SELECT * INTO v_auth FROM public.twin_infrastructure_authority(v_family, v_unit);
        EXCEPTION WHEN insufficient_privilege THEN
            RETURN NULL;                              -- it exists, outside the caller's grants: the same answer
        END;
    ELSE
        v_family := p_scope ->> 'family';
        IF v_family IS NULL OR v_family NOT IN ('road', 'bridge', 'dam_reservoir', 'utility', 'facility') THEN
            RAISE EXCEPTION 'twin infrastructure read: unknown family' USING ERRCODE = 'invalid_parameter_value';
        END IF;
        SELECT u.admin_unit_uid INTO v_unit FROM public.admin_unit u WHERE u.code = p_scope ->> 'county' AND u.level = 'county';
        IF NOT FOUND THEN
            RAISE EXCEPTION 'twin infrastructure read: unknown county' USING ERRCODE = 'invalid_parameter_value';
        END IF;
        b := p_scope -> 'bbox';
        IF b IS NOT NULL AND jsonb_typeof(b) <> 'null' THEN
            IF jsonb_typeof(b) <> 'array' OR jsonb_array_length(b) <> 4 THEN
                RAISE EXCEPTION 'twin infrastructure read: bbox is [west, south, east, north]' USING ERRCODE = 'invalid_parameter_value';
            END IF;
            IF NOT ((b ->> 0)::float8 >= -180 AND (b ->> 0)::float8 < (b ->> 2)::float8 AND (b ->> 2)::float8 <= 180
                    AND (b ->> 1)::float8 >= -90 AND (b ->> 1)::float8 < (b ->> 3)::float8 AND (b ->> 3)::float8 <= 90) THEN
                RAISE EXCEPTION 'twin infrastructure read: bbox is [west, south, east, north] in EPSG:4326' USING ERRCODE = 'invalid_parameter_value';
            END IF;
            v_bbox := ST_MakeEnvelope((b ->> 0)::float8, (b ->> 1)::float8, (b ->> 2)::float8, (b ->> 3)::float8, 4326);
        END IF;
        v_limit := coalesce((p_scope ->> 'limit')::integer, 50);
        IF v_limit < 1 OR v_limit > 100 THEN
            RAISE EXCEPTION 'twin infrastructure read: limit is 1 to 100' USING ERRCODE = 'invalid_parameter_value';
        END IF;
        v_after := p_scope ->> 'after';
        IF v_after IS NOT NULL AND v_after !~ '^wsp:[a-z_]+:[0-9A-HJKMNP-TV-Z]{26}$' THEN
            RAISE EXCEPTION 'twin infrastructure read: the cursor is not a permanent identifier' USING ERRCODE = 'invalid_parameter_value';
        END IF;
        SELECT * INTO v_auth FROM public.twin_infrastructure_authority(v_family, v_unit);   -- verified and granted — never an argument
    END IF;

    INSERT INTO public.restricted_access_audit (subject, role, action, asset_uid, reason, request_id)
    VALUES (v_auth.claims ->> 'sub', v_auth.claims ->> 'rol', 'infrastructure.' || v_mode || '.read_requested', v_asset, v_reason, p_request_id)
    RETURNING audit_uid INTO v_audit;
    INSERT INTO public.infrastructure_read_request (request_uid, subject, role, capability, grant_uid, mode, asset_uid, admin_unit_uid,
                                                    family, bbox, page_limit, after_wsp_id, reason, request_id, xact, expires_at)
    VALUES (v_audit, v_auth.claims ->> 'sub', v_auth.claims ->> 'rol', v_auth.capability, v_auth.grant_uid, v_mode, v_asset, v_unit,
            v_family, v_bbox, v_limit, v_after, v_reason, p_request_id, pg_current_xact_id(), clock_timestamp() + interval '5 minutes');
    RAISE LOG 'twin infrastructure read requested: audit_uid=% mode=% family=% admin_unit=% asset_uid=% subject=% role=% capability=% request_id=% session_user=%',
        v_audit, v_mode, v_family, v_unit, v_asset, v_auth.claims ->> 'sub', v_auth.claims ->> 'rol', v_auth.capability, p_request_id, session_user;
    RETURN v_audit;
END
$fn$;

-- Step 2 — the read: only for a request the SAME verified caller committed earlier, at most five minutes ago, and
-- only while the grant is still in force. One restricted_access_audit row per asset returned (and one for an empty
-- answer), in the reading transaction.
CREATE FUNCTION twin_infrastructure_read(p_request uuid)
RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
DECLARE
    r       public.infrastructure_read_request%ROWTYPE;
    v_auth  record;
    v_rows  jsonb;
    v_n     integer;
    v_more  boolean;
BEGIN
    IF public.twin_verified_session() IS NULL THEN
        RAISE EXCEPTION 'twin infrastructure read: no verified session (the caller presented no valid database assertion)'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    SELECT * INTO r FROM public.infrastructure_read_request WHERE request_uid = p_request;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'twin infrastructure read: no such request' USING ERRCODE = 'insufficient_privilege';
    END IF;
    SELECT * INTO v_auth FROM public.twin_infrastructure_authority(r.family, r.admin_unit_uid);   -- still verified, still granted
    IF r.subject IS DISTINCT FROM v_auth.claims ->> 'sub' THEN
        RAISE EXCEPTION 'twin infrastructure read: the request was filed by another account' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF pg_xact_status(r.xact) IS DISTINCT FROM 'committed' THEN
        RAISE EXCEPTION 'twin infrastructure read: the request must be committed before the records are read' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF r.expires_at <= clock_timestamp() THEN
        RAISE EXCEPTION 'twin infrastructure read: the request has expired — file a new one' USING ERRCODE = 'insufficient_privilege';
    END IF;

    WITH hit AS (
        SELECT a.asset_uid, a.wsp_id, a.kind, a.status, i.family, i.asset_type, i.sensitivity_class, i.sensitivity_basis,
               i.asset_class, i.owner_operator, i.source_date, i.missing_metadata, i.source_record_id, i.geometry_type,
               i.is_synthetic, v.version AS geometry_version, v.geom, d.source_id, d.catalogue_ref, d.source_version,
               d.source_date AS dataset_source_date, d.licence, d.licence_state, d.agreement_ref
          FROM public.infrastructure_asset i
          JOIN public.asset a ON a.asset_uid = i.asset_uid
          JOIN public.asset_geometry_version v ON v.asset_uid = i.asset_uid AND v.superseded_at IS NULL
          JOIN public.infrastructure_dataset d ON d.dataset_uid = i.dataset_uid
         WHERE i.sensitivity_class = 'C4' AND i.admin_unit_uid = r.admin_unit_uid AND i.family = r.family
           AND (r.mode = 'area' OR i.asset_uid = r.asset_uid)
           AND (r.bbox IS NULL OR v.geom && r.bbox)
           AND (r.after_wsp_id IS NULL OR a.wsp_id > r.after_wsp_id)
         ORDER BY a.wsp_id LIMIT r.page_limit + 1),
    page AS (SELECT * FROM hit ORDER BY wsp_id LIMIT r.page_limit),
    logged AS (
        INSERT INTO public.restricted_access_audit (subject, role, action, asset_uid, reason, request_id)
        SELECT v_auth.claims ->> 'sub', v_auth.claims ->> 'rol', 'infrastructure.read_restricted', p.asset_uid, r.reason, r.request_id
          FROM page p RETURNING audit_uid, asset_uid)
    SELECT coalesce(jsonb_agg(jsonb_build_object(
               'wsp_id', p.wsp_id, 'kind', p.kind, 'status', p.status, 'family', p.family, 'asset_type', p.asset_type,
               'sensitivity_class', p.sensitivity_class, 'sensitivity_basis', p.sensitivity_basis, 'asset_class', p.asset_class,
               'owner_operator', p.owner_operator, 'source_date', p.source_date, 'missing_metadata', to_jsonb(p.missing_metadata),
               'source_record_id', p.source_record_id, 'geometry_type', p.geometry_type, 'synthetic', p.is_synthetic,
               'geometry_version', p.geometry_version, 'geometry', ST_AsGeoJSON(p.geom, 7)::jsonb,
               'source', jsonb_build_object('source_id', p.source_id, 'catalogue_ref', p.catalogue_ref, 'source_version', p.source_version,
                                            'source_date', p.dataset_source_date, 'licence', p.licence, 'licence_state', p.licence_state,
                                            'agreement_ref', p.agreement_ref),
               'audit_uid', l.audit_uid::text) ORDER BY p.wsp_id), '[]'),
           count(*), (SELECT count(*) FROM hit) > r.page_limit
      INTO v_rows, v_n, v_more
      FROM page p JOIN logged l ON l.asset_uid = p.asset_uid;
    IF v_n = 0 THEN
        INSERT INTO public.restricted_access_audit (subject, role, action, asset_uid, reason, request_id)
        VALUES (v_auth.claims ->> 'sub', v_auth.claims ->> 'rol', 'infrastructure.read_restricted_empty', NULL, r.reason, r.request_id);
    END IF;
    RAISE LOG 'twin infrastructure read: request=% mode=% family=% admin_unit=% returned=% subject=% role=% capability=% request_id=% session_user=%',
        r.request_uid, r.mode, r.family, r.admin_unit_uid, v_n, v_auth.claims ->> 'sub', v_auth.claims ->> 'rol', v_auth.capability,
        r.request_id, session_user;
    RETURN jsonb_build_object('request_uid', r.request_uid::text, 'mode', r.mode, 'family', r.family, 'capability', v_auth.capability,
                              'count', v_n, 'limit', r.page_limit, 'truncated', v_more,
                              'next_after', CASE WHEN v_more THEN v_rows -> (v_n - 1) ->> 'wsp_id' END, 'assets', v_rows);
END
$fn$;

REVOKE ALL ON FUNCTION twin_infrastructure_read_request(jsonb, text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION twin_infrastructure_read(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION twin_infrastructure_authority(text, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION twin_infrastructure_any_grant() FROM PUBLIC;

-- ---- 7. row-level security ------------------------------------------------------------------------------------------------
DO $migration$
DECLARE
    owner_role text := current_user;
    prefix     text := left(current_user, length(current_user) - length('twin_owner'));
    infra      text := $$('road_segment', 'bridge', 'dam_reservoir', 'utility_asset', 'facility')$$;
BEGIN
    -- the register: C0 for everyone who may read the table at all; every row for the registrar; the owner as in 0018
    EXECUTE $p$CREATE POLICY infrastructure_asset_public ON public.infrastructure_asset AS PERMISSIVE FOR SELECT TO PUBLIC
               USING (sensitivity_class = 'C0')$p$;
    EXECUTE format('CREATE POLICY infrastructure_asset_registrar ON public.infrastructure_asset AS PERMISSIVE FOR ALL TO %I '
                   'USING (true) WITH CHECK (true)', prefix || 'twin_worker');
    EXECUTE format('CREATE POLICY infrastructure_asset_owner ON public.infrastructure_asset AS PERMISSIVE FOR ALL TO %I '
                   'USING ((SELECT public.twin_restricted_record_reader())) WITH CHECK ((SELECT public.twin_restricted_record_reader()))',
                   owner_role);
    ALTER TABLE public.infrastructure_asset ENABLE ROW LEVEL SECURITY;
    ALTER TABLE public.infrastructure_asset FORCE ROW LEVEL SECURITY;
    -- the identity of an infrastructure asset is visible only with a register row the caller can read (a C0 row). A
    -- RESTRICTIVE policy narrows what 0018's three policies allow; it cannot widen them. The registrar and the owner
    -- path (twin_restricted_record_reader, 0018) are not narrowed.
    EXECUTE format($p$CREATE POLICY asset_infrastructure ON public.asset AS RESTRICTIVE FOR SELECT TO PUBLIC
                      USING (kind NOT IN %s OR (SELECT public.twin_restricted_record_reader())
                             OR EXISTS (SELECT 1 FROM public.infrastructure_asset i WHERE i.asset_uid = asset.asset_uid))$p$, infra);
    EXECUTE format($p$CREATE POLICY wsp_identity_ledger_infrastructure ON public.wsp_identity_ledger AS RESTRICTIVE FOR SELECT TO PUBLIC
                      USING (kind NOT IN %s OR (SELECT public.twin_restricted_record_reader())
                             OR EXISTS (SELECT 1 FROM public.asset a WHERE a.asset_uid = wsp_identity_ledger.asset_uid))$p$, infra);
    EXECUTE format('GRANT EXECUTE ON FUNCTION public.twin_infrastructure_read_request(jsonb, text, text) TO %I', prefix || 'twin_reviewer');
    EXECUTE format('GRANT EXECUTE ON FUNCTION public.twin_infrastructure_read(uuid) TO %I', prefix || 'twin_reviewer');
END
$migration$;
