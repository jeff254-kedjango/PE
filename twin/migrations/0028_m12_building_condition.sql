-- twin 0028 — M12 Building Condition and Property Intelligence (2026-12-17). Forward-only and ADDITIVE; 0001–0027
-- and their checksums are untouched. No existing table, column, index, view, function, trigger, policy or row is
-- altered, dropped or rewritten. Added: two data_source rows, four tables, ten functions (five of them SECURITY DEFINER), one BEFORE INSERT trigger
-- on attribute_assertion, ONE RESTRICTIVE row-security policy on attribute_assertion, EXECUTE grants.
--
-- Design: docs/insar-city-digital-twin/26-m12-building-condition-and-property-intelligence.md; 04 §5–§7 (assertions,
-- bi-temporal records, provenance, precedence); 06 §2–§6 (C2 / C3 owner-controlled data, evidence states, what an
-- indicator must never claim); ADR-0004 (RECOMMENDED, NOT formally validated — this migration implements 04 as written
-- and validates nothing).
--
-- WHAT IS REUSED (no parallel authority)
--   attribute_assertion (0002)   every condition attribute IS an assertion: wsp identity, attribute, value + unit,
--                                provenance, confidence (NULL = UNKNOWN, never 1), evidence_state, valid_from / valid_to,
--                                recorded_at / superseded_at. Nothing is updated in place (0002's guard: superseded_at
--                                is closed once); history and conflicting values stay.
--   v_attribute_current (0009)   the 04 §5 precedence view (professionally verified > surveyed / authoritative >
--                                measured remote sensing > derived > the rest; most recent within a tier; has_conflict).
--                                NOT redefined here: M12 reads it.
--   dataset_generation / processing_run / processing_input / provenance (0001)
--                                one provenance chain per owner submission and per accepted BIM product.
--   restricted_access_audit (0009), twin_verified_session() (0021: the database-verified Weespas session)
--                                who read or changed owner-controlled records, and who the caller IS — never an argument.
--   row-level security (0018)    attribute_assertion keeps its three policies; ONE RESTRICTIVE policy is added (it can
--                                only narrow): a row whose provenance is not access_class 'public' is not readable by
--                                twin_api / twin_reviewer / twin_contributor / PUBLIC — directly or through any view.
--
-- WHO MAY DO WHAT
--   twin_api, twin_contributor, PUBLIC   read the vocabulary and PUBLIC-class assertions only. They hold no privilege on
--                                        property_owner_link, condition_submission or bim_product (role model:
--                                        restricted_read) and cannot see an owner-class assertion.
--   twin_reviewer (the API's audited credential)   EXECUTE on the five SECURITY DEFINER functions below — nothing else
--                                        new. Each function takes WHO from the database-verified session, requires an
--                                        ownership link IN FORCE for that subject and that building, and writes the
--                                        restricted_access_audit row in the same transaction. The credential alone
--                                        (no verified session), or a verified session without a link, reads and writes
--                                        nothing.
--   twin_worker                          registrar, as for every identity table: it records remote-sensing assertions
--                                        (public provenance) under the vocabulary trigger.
--
-- THE OWNERSHIP LINK. Ownership of a property is Weespas's fact (the twin holds no owner). property_owner_link records
-- that the twin API verified a short-lived Weespas ownership attestation for the database-verified subject and this
-- building; it EXPIRES (at most 24 h) and is renewed by the next attested call. Stated residual: the database verifies
-- WHO the subject is (pe_auth) but not the attestation itself — a holder of the twin_reviewer credential who also holds
-- a valid session assertion of subject S could link S to a building. Closing it needs a pe_auth key profile for a
-- Weespas `property_owner` assertion (decision M12-D3 in document 26); nothing here widens what that holder can do to
-- anyone else's records.
--
-- PROFESSIONAL VERIFICATION (M13) IS NOT INSTALLED. A condition assertion can never be written as
-- 'professionally_verified': twin_professional_verification_available() returns false until M13 provides the verified
-- credential and the active assignment (06 §6.1). An owner-submitted assertion is evidence_state 'submitted' — it is
-- not a professional certification, a regulatory determination or a safety guarantee.
--
-- Requires the database assertion verifier (pe_auth, version 1). Run as <prefix>twin_owner.

DO $check$
BEGIN
    IF to_regprocedure('pe_auth.version()') IS NULL OR pe_auth.version() <> 1 THEN
        RAISE EXCEPTION 'twin 0028: the database assertion verifier (schema pe_auth, version 1) is not installed — provision the role model first (python -m PE.ops.db provision --service twin)';
    END IF;
    IF right(current_user, length('twin_owner')) <> 'twin_owner' THEN
        RAISE EXCEPTION 'twin 0028: run as the twin owner role (SET ROLE <prefix>twin_owner), not as %', current_user;
    END IF;
    IF to_regprocedure('public.twin_verified_session()') IS NULL OR to_regprocedure('public.twin_restricted_record_reader()') IS NULL THEN
        RAISE EXCEPTION 'twin 0028: migrations 0018 and 0021 are required';
    END IF;
END
$check$;

-- =====================================================================================================================
-- 1. Sources (reference data, as in 0001)
-- =====================================================================================================================
INSERT INTO data_source (source_id, name, origin_class, provider, catalogue_ref, licence, licence_verified, permitted_use, notes) VALUES
 ('owner.property_condition', 'Building condition attributes declared by the verified owner of a Weespas property',
  'field_observation', 'Property owners, through the Weespas property owner area', 'NOT APPLICABLE',
  'owner-controlled record (06-security-privacy-governance.md §3, §6.2): the submitter is the author, the owner controls access', false,
  'owner and recipients the owner authorises only; never public; never a professional certification, a regulatory determination or a safety guarantee',
  'evidence_state submitted: received, unchecked. Professional verification is M13.'),
 ('owner.bim_ifc', 'BIM / as-built models submitted by the owner of a Weespas property (IFC, converted to OGC 3D Tiles)',
  'external_reference', 'Owners, developers', 'DS-PRO-002',
  'owner-controlled record; no licence to redistribute is implied by an upload', false,
  'owner and recipients the owner authorises only; interior detail is C3 and never public',
  'the supported IFC profile is pe-bim-ifc-profile/1 (twin/bim); files outside it are rejected or quarantined');

-- =====================================================================================================================
-- 2. The controlled vocabulary of M12 condition attributes (reference data: migration-only)
-- =====================================================================================================================
-- Every entry is a FACT or an OBSERVATION someone can state about a building, with its unit — never an engineering
-- conclusion (no "safe", no "structurally sound", no risk grade). 04 §5 names the pattern ("height_m", "levels", "use",
-- "construction_material"); the names used here are new, so no attribute another milestone already writes (height_m,
-- levels, use, level, unit_label, window_openings, floor_levels, development_m4_candidate) changes meaning.
CREATE TABLE condition_attribute (
    attribute         text PRIMARY KEY CHECK (attribute ~ '^[a-z][a-z0-9_]*$'),
    label             text NOT NULL CHECK (label <> ''),
    value_kind        text NOT NULL CHECK (value_kind IN ('integer', 'number', 'category', 'date')),
    unit              text NOT NULL CHECK (unit <> ''),            -- '1' = dimensionless / categorical (0002)
    allowed_values    text[],
    min_value         double precision,
    max_value         double precision,
    data_class        text NOT NULL CHECK (data_class IN ('C1', 'C2', 'C3')),      -- 06 §2
    owner_submittable boolean NOT NULL,
    basis             text NOT NULL CHECK (basis <> ''),           -- where the design names it
    note              text NOT NULL,
    CHECK ((value_kind = 'category') = (allowed_values IS NOT NULL AND cardinality(allowed_values) >= 2)),
    CHECK (value_kind IN ('integer', 'number') OR (min_value IS NULL AND max_value IS NULL)),
    CHECK (min_value IS NULL OR max_value IS NULL OR min_value <= max_value)
);
COMMENT ON TABLE condition_attribute IS
    'M12 controlled vocabulary of building condition attributes (migration-only reference data). A fact or an observation with its unit; never an engineering conclusion.';

INSERT INTO condition_attribute (attribute, label, value_kind, unit, allowed_values, min_value, max_value, data_class, owner_submittable, basis, note) VALUES
 ('construction_year', 'Year construction was completed', 'integer', 'year', NULL, 1800, NULL, 'C2', true,
  '04 §5 (material attributes as assertions); 02 §7 (4D: when a structure came to exist)',
  'a calendar year, not later than the current year'),
 ('construction_material', 'Main structural material', 'category', '1',
  ARRAY['reinforced_concrete', 'stone_masonry', 'brick_or_block_masonry', 'steel_frame', 'timber', 'iron_sheet', 'mixed', 'other'],
  NULL, NULL, 'C2', true, '04 §5 names "construction_material"', 'what the building is built of, as stated; not an assessment of its quality'),
 ('storeys_above_ground', 'Storeys above ground', 'integer', '1', NULL, 1, 150, 'C2', true,
  '04 §5 ("levels"); 04 §3.4 (extension / extra floors is a 4D event)', 'a count; the registry''s own "levels" attribute is not changed'),
 ('primary_use', 'Primary use', 'category', '1',
  ARRAY['residential', 'commercial', 'mixed_use', 'industrial', 'institutional', 'other'], NULL, NULL, 'C2', true,
  '04 §5 names "use"', 'as stated by the owner; not a planning or zoning determination'),
 ('roof_material', 'Roof covering material', 'category', '1',
  ARRAY['concrete_slab', 'iron_sheet', 'clay_or_concrete_tile', 'other'], NULL, NULL, 'C2', true,
  '02 §7.1 (roof shapes / parts only where a source exists); 04 §2 (building_part: own roof)', 'the covering, as stated'),
 ('last_major_renovation_year', 'Year of the last major renovation', 'integer', 'year', NULL, 1800, NULL, 'C2', true,
  '04 §3.4 (extension / refinement as events in time)', 'a calendar year, not later than the current year'),
 ('last_inspection_date', 'Date of the last inspection the owner knows of', 'date', 'date', NULL, NULL, NULL, 'C2', true,
  '04 §2 entity 19 (inspection); 06 §6 (evidence states)',
  'the owner''s statement that an inspection took place on that date — NOT an inspection record and not a verification (M13)'),
 ('owner_reported_condition', 'Condition as reported by the owner', 'category', '1',
  ARRAY['no_defects_reported', 'minor_defects_reported', 'major_defects_reported'], NULL, NULL, 'C3', true,
  '07 §2 M12 ("condition attributes as assertions"); 06 §3 (owner writes own attributes, evidence_state = submitted)',
  'what the owner reports seeing — an observation by a non-professional, never a structural assessment'),
 ('visible_cracks_reported', 'Visible cracks reported by the owner', 'category', '1',
  ARRAY['none_reported', 'reported'], NULL, NULL, 'C3', true,
  '07 §2 M12; 06 §6.3 (never "safe" from the absence of a report)', '"none_reported" is the absence of a report, never the absence of cracks'),
 ('water_ingress_reported', 'Water ingress or damp reported by the owner', 'category', '1',
  ARRAY['none_reported', 'reported'], NULL, NULL, 'C3', true,
  '07 §2 M12; 06 §6.3', '"none_reported" is the absence of a report, never the absence of damp'),
 ('occupancy_status', 'Occupancy status', 'category', '1',
  ARRAY['occupied', 'partly_occupied', 'vacant', 'under_construction'], NULL, NULL, 'C3', true,
  '06 §2 (occupancy is C3 sensitive personal data)', 'owner and authorised recipients only'),
 ('insar_vertical_velocity', 'InSAR velocity (the M7 building summary quantity vertical_velocity)', 'number', 'mm/yr', NULL, -1000, 1000, 'C1', false,
  '07 §2 M7 → M12; 04 §7 (InSAR velocity provenance); 06 §6.3 (the InSAR rule); twin/publish_insar.py (quantity vertical_velocity, unit mm/yr)',
  'a remote-sensing MEASUREMENT with its own provenance, the value and unit exactly as M7 published them; a screening indicator, never proof that a building is safe or unsafe; recorded by the registrar from a published M7 generation only');

-- M13 hook: whether a verified professional credential AND an active assignment can be checked. They cannot: M13 is not
-- installed. M13 replaces this function; until then no condition assertion is professionally verified, whoever writes.
CREATE FUNCTION twin_professional_verification_available() RETURNS boolean LANGUAGE sql IMMUTABLE AS $$ SELECT false $$;

-- The precedence tier of an assertion, EXACTLY as v_attribute_current (0009) ranks it (kept equal by test).
CREATE FUNCTION twin_attribute_tier(p_evidence_state text, p_origin data_origin) RETURNS integer LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE WHEN p_evidence_state = 'professionally_verified' THEN 1
                WHEN p_origin IN ('field_observation', 'external_reference') THEN 2
                WHEN p_origin = 'satellite_derived' THEN 3
                WHEN p_origin = 'derived' THEN 4
                ELSE 5 END
$$;

-- Every assertion of a vocabulary attribute is checked, whoever writes it (the registrar included).
CREATE FUNCTION twin_condition_assertion_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    v   public.condition_attribute%ROWTYPE;
    num numeric;
    txt text;
BEGIN
    SELECT * INTO v FROM public.condition_attribute WHERE attribute = NEW.attribute;
    IF NOT FOUND THEN
        RETURN NEW;                                   -- not an M12 condition attribute: 0002's rules only
    END IF;
    IF NEW.unit <> v.unit THEN
        RAISE EXCEPTION 'twin condition: % is recorded in unit % (got %)', NEW.attribute, v.unit, NEW.unit USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.valid_from IS NOT NULL AND NEW.valid_to IS NOT NULL AND NEW.valid_from > NEW.valid_to THEN
        RAISE EXCEPTION 'twin condition: valid_from is after valid_to' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.evidence_state = 'professionally_verified' AND NOT public.twin_professional_verification_available() THEN
        RAISE EXCEPTION 'twin condition: professional verification needs a verified credential and an active assignment (M13) — neither is installed; % stays unverified', NEW.attribute
            USING ERRCODE = 'feature_not_supported';
    END IF;
    IF v.value_kind IN ('integer', 'number') THEN
        IF jsonb_typeof(NEW.value) <> 'number' THEN
            RAISE EXCEPTION 'twin condition: % takes a number', NEW.attribute USING ERRCODE = 'check_violation';
        END IF;
        num := (NEW.value #>> '{}')::numeric;
        IF v.value_kind = 'integer' AND num <> trunc(num) THEN
            RAISE EXCEPTION 'twin condition: % takes a whole number', NEW.attribute USING ERRCODE = 'check_violation';
        END IF;
        IF (v.min_value IS NOT NULL AND num < v.min_value::numeric) OR (v.max_value IS NOT NULL AND num > v.max_value::numeric) THEN
            RAISE EXCEPTION 'twin condition: % is outside the accepted range', NEW.attribute USING ERRCODE = 'check_violation';
        END IF;
        IF v.unit = 'year' AND num > extract(year FROM now()) THEN
            RAISE EXCEPTION 'twin condition: % is a year that has not happened yet', NEW.attribute USING ERRCODE = 'check_violation';
        END IF;
    ELSIF v.value_kind = 'category' THEN
        IF jsonb_typeof(NEW.value) <> 'string' OR NOT (NEW.value #>> '{}') = ANY (v.allowed_values) THEN
            RAISE EXCEPTION 'twin condition: % takes one of: %', NEW.attribute, array_to_string(v.allowed_values, ', ') USING ERRCODE = 'check_violation';
        END IF;
    ELSE                                              -- date
        txt := NEW.value #>> '{}';
        IF jsonb_typeof(NEW.value) <> 'string' OR txt !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' THEN
            RAISE EXCEPTION 'twin condition: % takes a date (YYYY-MM-DD)', NEW.attribute USING ERRCODE = 'check_violation';
        END IF;
        BEGIN
            IF txt::date > current_date THEN
                RAISE EXCEPTION 'twin condition: % is a date that has not happened yet', NEW.attribute USING ERRCODE = 'check_violation';
            END IF;
        EXCEPTION WHEN datetime_field_overflow OR invalid_datetime_format THEN
            RAISE EXCEPTION 'twin condition: % takes a date (YYYY-MM-DD)', NEW.attribute USING ERRCODE = 'check_violation';
        END;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_attribute_assertion_condition_check BEFORE INSERT ON attribute_assertion
    FOR EACH ROW EXECUTE FUNCTION twin_condition_assertion_check();

-- =====================================================================================================================
-- 3. Owner-controlled records (C2 / C3): the ownership link, the submissions, the BIM products
-- =====================================================================================================================
-- Written ONLY by the SECURITY DEFINER functions of §5 (the role model lists these tables migration-only and
-- restricted-read: no runtime credential reads or writes them directly). Append-only.
CREATE TABLE property_owner_link (
    link_uid           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    asset_uid          uuid NOT NULL REFERENCES asset,
    subject            text NOT NULL CHECK (subject ~ '^[[:graph:]]{1,200}$'),      -- a Weespas subject id, never a name
    role               text NOT NULL CHECK (role <> ''),
    authority          text NOT NULL CHECK (authority = 'weespas_ownership_attestation'),
    property_ref       text NOT NULL CHECK (property_ref ~ '^[A-Za-z0-9_.:-]{1,100}$'),   -- the Weespas property, opaque here
    attestation_sha256 text NOT NULL CHECK (attestation_sha256 ~ '^[0-9a-f]{64}$'),
    development_data   boolean NOT NULL,
    valid_until        timestamptz NOT NULL,
    request_id         text NOT NULL,
    recorded_at        timestamptz NOT NULL DEFAULT clock_timestamp(),
    recorded_by        text NOT NULL DEFAULT session_user,
    CHECK (valid_until > recorded_at AND valid_until <= recorded_at + interval '24 hours 1 minute')
);
CREATE INDEX ix_property_owner_link_asset ON property_owner_link (asset_uid, subject, recorded_at DESC);
COMMENT ON TABLE property_owner_link IS
    'M12: the twin API verified a Weespas ownership attestation for this database-verified subject and building. Expires (≤ 24 h); the latest row per (building, subject) decides. Owner-controlled (C2): no runtime credential reads it.';

CREATE TABLE condition_submission (
    submission_uid   uuid PRIMARY KEY,
    asset_uid        uuid NOT NULL REFERENCES asset,
    subject          text NOT NULL CHECK (subject ~ '^[[:graph:]]{1,200}$'),
    role             text NOT NULL CHECK (role <> ''),
    link_uid         uuid NOT NULL REFERENCES property_owner_link,
    provenance_uid   uuid NOT NULL UNIQUE REFERENCES provenance,
    idempotency_key  text NOT NULL CHECK (idempotency_key ~ '^[A-Za-z0-9_.:-]{8,100}$'),
    basis            text NOT NULL CHECK (basis IN ('owner_knowledge', 'document', 'photograph', 'professional_report_unverified')),
    document         jsonb NOT NULL CHECK (jsonb_typeof(document) = 'object'),      -- the submission, verbatim (assertions, evidence)
    document_sha256  text NOT NULL CHECK (document_sha256 ~ '^[0-9a-f]{64}$'),
    evidence         jsonb NOT NULL CHECK (jsonb_typeof(evidence) = 'array'),       -- [{ref, sha256, bytes, media_type, kind}]
    development_data boolean NOT NULL,
    request_id       text NOT NULL,
    submitted_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
    recorded_by      text NOT NULL DEFAULT session_user,
    UNIQUE (subject, idempotency_key)
);
CREATE INDEX ix_condition_submission_asset ON condition_submission (asset_uid, submitted_at);
COMMENT ON TABLE condition_submission IS
    'M12: one owner submission of condition assertions with its evidence references (hashes; the files stay in the Weespas private document store). Its assertions are the attribute_assertion rows of provenance_uid. Owner-controlled (C2 / C3).';

CREATE TABLE bim_product (
    product_uid            uuid PRIMARY KEY,
    asset_uid              uuid NOT NULL REFERENCES asset,
    subject                text NOT NULL CHECK (subject ~ '^[[:graph:]]{1,200}$'),
    role                   text NOT NULL CHECK (role <> ''),
    link_uid               uuid NOT NULL REFERENCES property_owner_link,
    status                 text NOT NULL CHECK (status IN ('accepted', 'rejected', 'quarantined', 'withdrawn')),
    reasons                jsonb NOT NULL CHECK (jsonb_typeof(reasons) = 'array'),
    ifc_sha256             text NOT NULL CHECK (ifc_sha256 ~ '^[0-9a-f]{64}$'),
    ifc_bytes              bigint NOT NULL CHECK (ifc_bytes >= 0),
    original_ref           text NOT NULL CHECK (original_ref ~ '^[A-Za-z0-9_.:-]{1,160}$'),  -- where Weespas keeps the original
    profile                text NOT NULL CHECK (profile <> ''),
    converter              text NOT NULL CHECK (converter <> ''),
    converter_version      text NOT NULL CHECK (converter_version <> ''),
    facts                  jsonb NOT NULL CHECK (jsonb_typeof(facts) = 'object'),
    provenance_uid         uuid UNIQUE REFERENCES provenance,
    product_manifest_sha256 text CHECK (product_manifest_sha256 ~ '^[0-9a-f]{64}$'),
    product_files          jsonb,
    storage_key            text CHECK (storage_key ~ '^[0-9a-f-]{36}$'),
    supersedes_product_uid uuid REFERENCES bim_product,
    development_data       boolean NOT NULL,
    request_id             text NOT NULL,
    recorded_at            timestamptz NOT NULL DEFAULT clock_timestamp(),
    recorded_by            text NOT NULL DEFAULT session_user,
    -- an accepted product has its provenance, its validated manifest and where it is stored; nothing else does
    CHECK ((status = 'accepted') = (provenance_uid IS NOT NULL)),
    CHECK ((status = 'accepted') = (product_manifest_sha256 IS NOT NULL AND product_files IS NOT NULL AND storage_key IS NOT NULL)),
    CHECK (status = 'accepted' OR status = 'withdrawn' OR jsonb_array_length(reasons) >= 1),
    CHECK ((status = 'withdrawn') = (supersedes_product_uid IS NOT NULL))
);
CREATE INDEX ix_bim_product_asset ON bim_product (asset_uid, recorded_at);
COMMENT ON TABLE bim_product IS
    'M12: every IFC file an owner submitted for a building — accepted (converted to validated OGC 3D Tiles, with provenance), rejected or quarantined (with the reasons; never a product) — and withdrawals. The current product is the latest accepted / withdrawn row when it is accepted. Owner-controlled (C3: interior detail).';

CREATE TRIGGER trg_property_owner_link_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON property_owner_link
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_condition_submission_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON condition_submission
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_bim_product_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON bim_product
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();

-- =====================================================================================================================
-- 4. Row-level security: an assertion whose provenance is not public is not a public row
-- =====================================================================================================================
-- RESTRICTIVE: it narrows what 0018's three policies allow and cannot widen them. The registrar and the owner path
-- (twin_restricted_record_reader, 0018) are not narrowed. Every assertion written before this migration has a
-- provenance of access_class 'public' (the column's default; nothing wrote another value), so nothing that was
-- readable stops being readable.
CREATE POLICY attribute_assertion_condition ON public.attribute_assertion AS RESTRICTIVE FOR SELECT TO PUBLIC
    USING ((SELECT public.twin_restricted_record_reader())
           OR EXISTS (SELECT 1 FROM public.provenance p
                       WHERE p.provenance_uid = attribute_assertion.provenance_uid AND p.access_class = 'public'));

-- =====================================================================================================================
-- 5. The audited owner path (SECURITY DEFINER, owner rights, search_path pinned, EXECUTE for the review credential)
-- =====================================================================================================================
-- the link of (building, subject) that is in force now, or NULL
CREATE FUNCTION twin_property_owner_link_in_force(p_asset uuid, p_subject text) RETURNS uuid LANGUAGE sql STABLE
SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT CASE WHEN l.valid_until > statement_timestamp() THEN l.link_uid END
      FROM (SELECT x.link_uid, x.valid_until FROM public.property_owner_link x
             WHERE x.asset_uid = p_asset AND x.subject = p_subject
             ORDER BY x.recorded_at DESC, x.link_uid DESC LIMIT 1) l
$$;
REVOKE ALL ON FUNCTION twin_property_owner_link_in_force(uuid, text) FROM PUBLIC;

-- the verified caller and the ACTIVE BUILDING they own (link in force), or an exception. Invoker function: it is
-- called from the definer functions below (owner rights); no runtime role may EXECUTE it.
CREATE FUNCTION twin_condition_owner_context(p_wsp_id text, OUT claims jsonb, OUT asset_uid uuid, OUT link_uid uuid,
                                             OUT development_data boolean)
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, public, pg_temp AS $fn$
DECLARE
    a public.asset%ROWTYPE;
BEGIN
    claims := public.twin_verified_session();
    IF claims IS NULL THEN
        RAISE EXCEPTION 'twin condition: no verified session (the caller presented no valid database assertion)'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF p_wsp_id IS NULL OR p_wsp_id !~ '^wsp:building:[0-9A-HJKMNP-TV-Z]{26}$' THEN
        RAISE EXCEPTION 'twin condition: not the permanent identifier of a building' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    SELECT * INTO a FROM public.asset s WHERE s.wsp_id = p_wsp_id AND s.kind = 'building';
    -- one answer for "no such building" and "not yours": the caller learns nothing about a building it does not own
    IF NOT FOUND THEN
        RAISE EXCEPTION 'twin condition: the account holds no ownership link in force for this building'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    link_uid := public.twin_property_owner_link_in_force(a.asset_uid, claims ->> 'sub');
    IF link_uid IS NULL THEN
        RAISE EXCEPTION 'twin condition: the account holds no ownership link in force for this building'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    asset_uid := a.asset_uid;
    development_data := a.origin_class = 'simulated' OR NOT EXISTS (
        SELECT 1 FROM public.v_identity_admission ad WHERE ad.asset_uid = a.asset_uid AND ad.evidence_class = 'real_data');
END
$fn$;
REVOKE ALL ON FUNCTION twin_condition_owner_context(text) FROM PUBLIC;

-- Record (or renew) the ownership link. The twin API calls this ONLY after it verified the Weespas ownership
-- attestation (signature, subject = the session's subject, this building, expiry). p_allow_development is the API's
-- environment (TWIN_ENV): in production a development identity — simulated, or not admitted from real data — is refused.
CREATE FUNCTION twin_condition_owner_attest(p_wsp_id text, p_property_ref text, p_attestation_sha256 text,
                                            p_valid_seconds integer, p_allow_development boolean, p_request_id text)
RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
DECLARE
    c      jsonb := public.twin_verified_session();
    a      public.asset%ROWTYPE;
    v_dev  boolean;
    v_link uuid;
    v_until timestamptz;
BEGIN
    IF c IS NULL THEN
        RAISE EXCEPTION 'twin condition: no verified session (the caller presented no valid database assertion)'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF p_wsp_id IS NULL OR p_wsp_id !~ '^wsp:building:[0-9A-HJKMNP-TV-Z]{26}$' THEN
        RAISE EXCEPTION 'twin condition: not the permanent identifier of a building' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    IF p_property_ref IS NULL OR p_property_ref !~ '^[A-Za-z0-9_.:-]{1,100}$'
       OR p_attestation_sha256 IS NULL OR p_attestation_sha256 !~ '^[0-9a-f]{64}$'
       OR p_valid_seconds IS NULL OR p_valid_seconds < 60 OR p_valid_seconds > 86400
       OR p_request_id IS NULL OR p_request_id = '' OR p_allow_development IS NULL THEN
        RAISE EXCEPTION 'twin condition: the ownership attestation record is not valid' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    SELECT * INTO a FROM public.asset s WHERE s.wsp_id = p_wsp_id AND s.kind = 'building';
    IF NOT FOUND THEN
        RAISE EXCEPTION 'twin condition: no building has this identifier' USING ERRCODE = 'no_data_found';
    END IF;
    IF a.status <> 'active' OR (a.valid_to IS NOT NULL AND a.valid_to <= current_date) THEN
        RAISE EXCEPTION 'twin condition: the building identity is % — condition records attach to an active identity only', a.status
            USING ERRCODE = 'restrict_violation';
    END IF;
    v_dev := a.origin_class = 'simulated' OR NOT EXISTS (
        SELECT 1 FROM public.v_identity_admission ad WHERE ad.asset_uid = a.asset_uid AND ad.evidence_class = 'real_data');
    IF v_dev AND NOT p_allow_development THEN
        RAISE EXCEPTION 'twin condition: a development identity is refused in production (only a genuine, admitted, real-data building identity is eligible)'
            USING ERRCODE = 'restrict_violation';
    END IF;
    -- a link of the same property that still has more than half of the requested validity is not recorded again
    SELECT l.link_uid, l.valid_until INTO v_link, v_until
      FROM (SELECT x.* FROM public.property_owner_link x WHERE x.asset_uid = a.asset_uid AND x.subject = c ->> 'sub'
             ORDER BY x.recorded_at DESC, x.link_uid DESC LIMIT 1) l
     WHERE l.property_ref = p_property_ref AND l.valid_until > clock_timestamp() + make_interval(secs => p_valid_seconds / 2.0);
    IF FOUND THEN
        RETURN jsonb_build_object('link_uid', v_link::text, 'valid_until', v_until, 'development_data', v_dev,
                                  'wsp_id', a.wsp_id, 'identity_origin_class', a.origin_class::text, 'renewed', false);
    END IF;
    v_until := clock_timestamp() + make_interval(secs => p_valid_seconds);
    INSERT INTO public.property_owner_link (asset_uid, subject, role, authority, property_ref, attestation_sha256,
                                            development_data, valid_until, request_id)
    VALUES (a.asset_uid, c ->> 'sub', c ->> 'rol', 'weespas_ownership_attestation', p_property_ref, p_attestation_sha256,
            v_dev, v_until, p_request_id)
    RETURNING link_uid INTO v_link;
    INSERT INTO public.restricted_access_audit (subject, role, action, asset_uid, reason, request_id)
    VALUES (c ->> 'sub', c ->> 'rol', 'condition.owner_link.attested', a.asset_uid,
            'Weespas ownership attestation ' || left(p_attestation_sha256, 16), p_request_id);
    RETURN jsonb_build_object('link_uid', v_link::text, 'valid_until', v_until, 'development_data', v_dev,
                              'wsp_id', a.wsp_id, 'identity_origin_class', a.origin_class::text, 'renewed', true);
END
$fn$;

-- An owner's submission of condition assertions. p_document:
--   {"idempotency_key", "basis", "statement"?, "assertions": [{"attribute", "value", "unit", "confidence"?, "valid_from"?,
--    "valid_to"?, "supersedes"?}], "evidence": [{"ref", "sha256", "bytes", "media_type", "kind"}]}
-- One provenance chain per submission; each assertion is evidence_state 'submitted', origin field_observation, with the
-- confidence the owner stated or NULL (UNKNOWN — never a default). An earlier assertion is closed (superseded_at) only
-- when the SAME subject submitted it and names it; everything else stays live, and a different live value is a conflict.
CREATE FUNCTION twin_condition_submit(p_wsp_id text, p_document jsonb, p_request_id text)
RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
DECLARE
    ctx        record;
    v_key      text := p_document ->> 'idempotency_key';
    v_basis    text := p_document ->> 'basis';
    v_sha      text;
    v_prev     public.condition_submission%ROWTYPE;
    v_sub      uuid := gen_random_uuid();
    v_gen      uuid;
    v_run      uuid;
    v_prov     uuid;
    v_item     jsonb;
    v_voc      public.condition_attribute%ROWTYPE;
    v_conf     double precision;
    v_old      uuid;
    v_new      uuid;
    v_out      jsonb := '[]'::jsonb;
    v_evidence jsonb := coalesce(p_document -> 'evidence', '[]'::jsonb);
    v_limits   text[];
BEGIN
    SELECT * INTO ctx FROM public.twin_condition_owner_context(p_wsp_id);
    IF p_request_id IS NULL OR p_request_id = '' OR p_document IS NULL OR jsonb_typeof(p_document) <> 'object' THEN
        RAISE EXCEPTION 'twin condition: the submission is not valid' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    IF v_key IS NULL OR v_key !~ '^[A-Za-z0-9_.:-]{8,100}$' THEN
        RAISE EXCEPTION 'twin condition: an idempotency key of 8 to 100 characters is required' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    IF v_basis IS NULL OR v_basis NOT IN ('owner_knowledge', 'document', 'photograph', 'professional_report_unverified') THEN
        RAISE EXCEPTION 'twin condition: basis is one of owner_knowledge, document, photograph, professional_report_unverified'
            USING ERRCODE = 'invalid_parameter_value';
    END IF;
    IF jsonb_typeof(p_document -> 'assertions') IS DISTINCT FROM 'array' OR jsonb_array_length(p_document -> 'assertions') NOT BETWEEN 1 AND 20 THEN
        RAISE EXCEPTION 'twin condition: a submission carries 1 to 20 assertions' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    IF jsonb_typeof(v_evidence) <> 'array' OR jsonb_array_length(v_evidence) > 10 THEN
        RAISE EXCEPTION 'twin condition: a submission carries at most 10 evidence references' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    IF v_basis <> 'owner_knowledge' AND jsonb_array_length(v_evidence) = 0 THEN
        RAISE EXCEPTION 'twin condition: basis % needs at least one evidence file', v_basis USING ERRCODE = 'invalid_parameter_value';
    END IF;
    IF length(coalesce(p_document ->> 'statement', '')) > 500 THEN
        RAISE EXCEPTION 'twin condition: the statement is at most 500 characters' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    FOR v_item IN SELECT * FROM jsonb_array_elements(v_evidence) LOOP
        IF jsonb_typeof(v_item) <> 'object' OR coalesce(v_item ->> 'ref', '') !~ '^[A-Za-z0-9_.:-]{1,160}$'
           OR coalesce(v_item ->> 'sha256', '') !~ '^[0-9a-f]{64}$' OR jsonb_typeof(v_item -> 'bytes') IS DISTINCT FROM 'number'
           OR coalesce(v_item ->> 'media_type', '') !~ '^[a-z0-9.+-]+/[a-z0-9.+-]+$' OR coalesce(v_item ->> 'kind', '') !~ '^[a-z_]{1,32}$' THEN
            RAISE EXCEPTION 'twin condition: an evidence reference names ref, sha256, bytes, media_type and kind' USING ERRCODE = 'invalid_parameter_value';
        END IF;
    END LOOP;
    v_sha := encode(sha256(convert_to(p_document::text, 'UTF8')), 'hex');

    -- idempotent replay: the same key with the same content answers the recorded submission; with other content it is refused
    SELECT * INTO v_prev FROM public.condition_submission s WHERE s.subject = ctx.claims ->> 'sub' AND s.idempotency_key = v_key;
    IF FOUND THEN
        IF v_prev.document_sha256 <> v_sha OR v_prev.asset_uid <> ctx.asset_uid THEN
            RAISE EXCEPTION 'twin condition: this idempotency key was used for a different submission' USING ERRCODE = 'unique_violation';
        END IF;
        RETURN jsonb_build_object('submission_uid', v_prev.submission_uid::text, 'replay', true, 'submitted_at', v_prev.submitted_at,
                                  'provenance_uid', v_prev.provenance_uid::text, 'development_data', v_prev.development_data,
                                  'assertions', (SELECT coalesce(jsonb_agg(jsonb_build_object('assertion_uid', x.assertion_uid::text, 'attribute', x.attribute)
                                                                           ORDER BY x.attribute, x.assertion_uid), '[]')
                                                   FROM public.attribute_assertion x WHERE x.provenance_uid = v_prev.provenance_uid));
    END IF;

    v_limits := ARRAY['declared by the property owner; received, unchecked (evidence state: submitted)',
                      'not a professional certification, not a regulatory determination and not a safety guarantee',
                      'professional verification (M13) is not installed: nothing here is professionally verified'];
    IF ctx.development_data THEN
        v_limits := array_append(v_limits, 'DEVELOPMENT DATA: the building identity is a development identity, not a real-data admission');
    END IF;
    INSERT INTO public.dataset_generation (source_system, external_generation_id, manifest_sha256, manifest_schema_version,
                                           created_at, producer, origin_summary, manifest)
    VALUES ('owner_condition', v_sub::text, v_sha, 1, clock_timestamp(),
            jsonb_build_object('service', 'weespas', 'path', 'property owner area → twin API'), '{field_observation}',
            jsonb_build_object('contract', 'pe-m12-condition-submission/1', 'kind', 'owner_condition_submission',
                               'development_data', ctx.development_data))
    RETURNING generation_uid INTO v_gen;
    INSERT INTO public.processing_run (generation_uid, scope, run_kind, tool, tool_version, config_id, parameters, missing_metadata)
    VALUES (v_gen, 'building_condition', 'field_collection', 'weespas.property_condition', 'pe-m12-condition-submission/1', NULL,
            jsonb_build_object('basis', v_basis), '{config_id}')
    RETURNING run_uid INTO v_run;
    INSERT INTO public.provenance (generation_uid, scope, layer, origin_class, basis_origins, source_id, source_classification,
                                   source_ref, run_uid, run_kind, method, limitations, quality, review_state, access_class)
    VALUES (v_gen, 'building_condition', 'owner_declared', 'field_observation', '{field_observation}', 'owner.property_condition',
            'owner_declared_unverified', v_sub::text, v_run, 'field_collection',
            'declared by the verified owner of the Weespas property; basis: ' || v_basis, v_limits,
            jsonb_build_object('assessment', 'NOT ASSESSED', 'evidence_items', jsonb_array_length(v_evidence), 'basis', v_basis),
            'unreviewed', 'owner')
    RETURNING provenance_uid INTO v_prov;
    INSERT INTO public.condition_submission (submission_uid, asset_uid, subject, role, link_uid, provenance_uid, idempotency_key,
                                             basis, document, document_sha256, evidence, development_data, request_id)
    VALUES (v_sub, ctx.asset_uid, ctx.claims ->> 'sub', ctx.claims ->> 'rol', ctx.link_uid, v_prov, v_key, v_basis, p_document,
            v_sha, v_evidence, ctx.development_data, p_request_id);

    FOR v_item IN SELECT * FROM jsonb_array_elements(p_document -> 'assertions') LOOP
        IF jsonb_typeof(v_item) <> 'object' OR (v_item ->> 'attribute') IS NULL OR (v_item -> 'value') IS NULL
           OR jsonb_typeof(v_item -> 'value') = 'null' OR (v_item ->> 'unit') IS NULL THEN
            RAISE EXCEPTION 'twin condition: an assertion names attribute, value and unit' USING ERRCODE = 'invalid_parameter_value';
        END IF;
        SELECT * INTO v_voc FROM public.condition_attribute WHERE attribute = v_item ->> 'attribute';
        IF NOT FOUND THEN
            RAISE EXCEPTION 'twin condition: % is not an attribute of the controlled vocabulary', v_item ->> 'attribute' USING ERRCODE = 'check_violation';
        END IF;
        IF NOT v_voc.owner_submittable THEN
            RAISE EXCEPTION 'twin condition: % is recorded from its measurement source, not declared by an owner', v_voc.attribute USING ERRCODE = 'check_violation';
        END IF;
        v_conf := NULL;                                   -- UNKNOWN unless the owner stated one
        IF (v_item -> 'confidence') IS NOT NULL AND jsonb_typeof(v_item -> 'confidence') <> 'null' THEN
            IF jsonb_typeof(v_item -> 'confidence') <> 'number' OR (v_item ->> 'confidence')::double precision NOT BETWEEN 0 AND 1 THEN
                RAISE EXCEPTION 'twin condition: confidence is a number from 0 to 1, or absent (unknown)' USING ERRCODE = 'check_violation';
            END IF;
            v_conf := (v_item ->> 'confidence')::double precision;
        END IF;
        INSERT INTO public.attribute_assertion (asset_uid, attribute, value, unit, provenance_uid, origin_class, confidence,
                                                evidence_state, valid_from, valid_to)
        VALUES (ctx.asset_uid, v_voc.attribute, v_item -> 'value', v_item ->> 'unit', v_prov, 'field_observation', v_conf, 'submitted',
                (v_item ->> 'valid_from')::timestamptz, (v_item ->> 'valid_to')::timestamptz)
        RETURNING assertion_uid INTO v_new;
        IF (v_item ->> 'supersedes') IS NOT NULL THEN
            v_old := (v_item ->> 'supersedes')::uuid;
            -- only the submitter's own earlier, still open assertion of the same attribute of the same building
            PERFORM 1 FROM public.attribute_assertion o JOIN public.condition_submission s ON s.provenance_uid = o.provenance_uid
              WHERE o.assertion_uid = v_old AND o.asset_uid = ctx.asset_uid AND o.attribute = v_voc.attribute
                AND o.superseded_at IS NULL AND s.subject = ctx.claims ->> 'sub';
            IF NOT FOUND THEN
                RAISE EXCEPTION 'twin condition: an assertion supersedes only the submitter''s own open assertion of the same attribute'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            UPDATE public.attribute_assertion SET superseded_at = clock_timestamp() WHERE assertion_uid = v_old;
        END IF;
        v_out := v_out || jsonb_build_object('assertion_uid', v_new::text, 'attribute', v_voc.attribute,
                                             'supersedes', v_item ->> 'supersedes');
    END LOOP;

    INSERT INTO public.restricted_access_audit (subject, role, action, asset_uid, reason, request_id)
    VALUES (ctx.claims ->> 'sub', ctx.claims ->> 'rol', 'condition.submitted', ctx.asset_uid,
            'owner condition submission ' || v_sub::text, p_request_id);
    RAISE LOG 'twin condition submitted: submission_uid=% asset_uid=% subject=% assertions=% request_id=% session_user=%',
        v_sub, ctx.asset_uid, ctx.claims ->> 'sub', jsonb_array_length(v_out), p_request_id, session_user;
    RETURN jsonb_build_object('submission_uid', v_sub::text, 'replay', false, 'provenance_uid', v_prov::text,
                              'development_data', ctx.development_data, 'assertions', v_out);
END
$fn$;

-- The owner's audited read. Sections: 'condition' (current values, every assertion with its provenance and state,
-- the submissions with their evidence references), 'bim' (every IFC submission and the current product), 'bim_tiles'
-- (the current accepted product only — what the API needs to serve its files). One audit row per read.
CREATE FUNCTION twin_condition_read(p_wsp_id text, p_section text, p_reason text, p_request_id text)
RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
DECLARE
    ctx     record;
    v_body  jsonb;
    v_audit uuid;
    v_cur   public.bim_product%ROWTYPE;
BEGIN
    SELECT * INTO ctx FROM public.twin_condition_owner_context(p_wsp_id);
    IF p_section IS NULL OR p_section NOT IN ('condition', 'bim', 'bim_tiles') THEN
        RAISE EXCEPTION 'twin condition: unknown section' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    IF p_reason IS NULL OR length(btrim(p_reason)) < 3 OR p_request_id IS NULL OR p_request_id = '' THEN
        RAISE EXCEPTION 'twin condition: a read of owner-controlled records needs a reason' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    INSERT INTO public.restricted_access_audit (subject, role, action, asset_uid, reason, request_id)
    VALUES (ctx.claims ->> 'sub', ctx.claims ->> 'rol', 'condition.' || p_section || '.read_owner', ctx.asset_uid, btrim(p_reason), p_request_id)
    RETURNING audit_uid INTO v_audit;

    -- the current product: the latest accepted / withdrawn row, when it is accepted
    SELECT * INTO v_cur FROM public.bim_product b WHERE b.asset_uid = ctx.asset_uid AND b.status IN ('accepted', 'withdrawn')
     ORDER BY b.recorded_at DESC, b.product_uid DESC LIMIT 1;
    IF FOUND AND v_cur.status <> 'accepted' THEN
        v_cur := NULL;
    END IF;

    IF p_section = 'condition' THEN
        SELECT jsonb_build_object(
            'current', coalesce((SELECT jsonb_agg(jsonb_build_object(
                    'attribute', c.attribute, 'assertion_uid', c.assertion_uid::text, 'value', c.value, 'unit', c.unit,
                    'confidence', c.confidence, 'evidence_state', c.evidence_state, 'origin_class', c.origin_class::text,
                    'precedence_tier', c.tier, 'has_conflict', c.has_conflict, 'live_assertions', c.live_assertions,
                    'valid_from', c.valid_from, 'valid_to', c.valid_to, 'recorded_at', c.recorded_at) ORDER BY c.attribute)
                 FROM public.v_attribute_current c JOIN public.condition_attribute v ON v.attribute = c.attribute
                WHERE c.asset_uid = ctx.asset_uid), '[]'),
            'assertions', coalesce((SELECT jsonb_agg(r.doc ORDER BY r.attribute, r.recorded_at DESC, r.assertion_uid) FROM (
                SELECT x.attribute, x.recorded_at, x.assertion_uid, jsonb_build_object(
                    'assertion_uid', x.assertion_uid::text, 'attribute', x.attribute, 'value', x.value, 'unit', x.unit,
                    'confidence', x.confidence, 'evidence_state', x.evidence_state, 'origin_class', x.origin_class::text,
                    'precedence_tier', public.twin_attribute_tier(x.evidence_state, x.origin_class),
                    'valid_from', x.valid_from, 'valid_to', x.valid_to, 'recorded_at', x.recorded_at, 'superseded_at', x.superseded_at,
                    'live', x.superseded_at IS NULL AND x.evidence_state NOT IN ('rejected', 'superseded') AND (x.valid_to IS NULL OR x.valid_to > now()),
                    'provenance', CASE WHEN pr.provenance_uid IS NULL THEN NULL ELSE jsonb_build_object(
                        'provenance_uid', pr.provenance_uid::text, 'source_id', pr.source_id, 'source_name', ds.name,
                        'source_classification', pr.source_classification, 'source_ref', pr.source_ref, 'layer', pr.layer,
                        'origin_class', pr.origin_class::text, 'rests_on_simulation', pr.rests_on_simulation, 'method', pr.method,
                        'limitations', to_jsonb(pr.limitations), 'review_state', pr.review_state, 'access_class', pr.access_class,
                        'recorded_at', pr.recorded_at, 'observed_from', lower(pr.observed_range), 'observed_to', upper(pr.observed_range),
                        'source_version', g.external_generation_id, 'source_system', g.source_system, 'quality', pr.quality) END,
                    'submission', CASE WHEN s.submission_uid IS NULL THEN NULL ELSE jsonb_build_object(
                        'submission_uid', s.submission_uid::text, 'submitted_by_caller', s.subject = ctx.claims ->> 'sub',
                        'basis', s.basis, 'evidence_items', jsonb_array_length(s.evidence), 'submitted_at', s.submitted_at,
                        'development_data', s.development_data) END) AS doc
                  FROM public.attribute_assertion x
                  JOIN public.condition_attribute v ON v.attribute = x.attribute
                  LEFT JOIN public.provenance pr ON pr.provenance_uid = x.provenance_uid
                  LEFT JOIN public.dataset_generation g ON g.generation_uid = pr.generation_uid
                  LEFT JOIN public.data_source ds ON ds.source_id = pr.source_id
                  LEFT JOIN public.condition_submission s ON s.provenance_uid = x.provenance_uid
                 WHERE x.asset_uid = ctx.asset_uid ORDER BY x.attribute, x.recorded_at DESC, x.assertion_uid LIMIT 2000) r), '[]'),
            'submissions', coalesce((SELECT jsonb_agg(jsonb_build_object(
                    'submission_uid', s.submission_uid::text, 'submitted_by_caller', s.subject = ctx.claims ->> 'sub', 'basis', s.basis,
                    'statement', s.document ->> 'statement', 'evidence', s.evidence, 'submitted_at', s.submitted_at,
                    'provenance_uid', s.provenance_uid::text, 'document_sha256', s.document_sha256,
                    'development_data', s.development_data) ORDER BY s.submitted_at DESC, s.submission_uid)
                 FROM (SELECT * FROM public.condition_submission q WHERE q.asset_uid = ctx.asset_uid
                        ORDER BY q.submitted_at DESC, q.submission_uid LIMIT 200) s), '[]'))
          INTO v_body;
    ELSIF p_section = 'bim' THEN
        SELECT jsonb_build_object(
            'current_product_uid', v_cur.product_uid::text,
            'products', coalesce((SELECT jsonb_agg(jsonb_build_object(
                    'product_uid', b.product_uid::text, 'status', b.status, 'reasons', b.reasons, 'ifc_sha256', b.ifc_sha256,
                    'ifc_bytes', b.ifc_bytes, 'original_ref', b.original_ref, 'profile', b.profile, 'converter', b.converter,
                    'converter_version', b.converter_version, 'facts', b.facts, 'product_manifest_sha256', b.product_manifest_sha256,
                    'product_files', b.product_files, 'supersedes_product_uid', b.supersedes_product_uid::text,
                    'development_data', b.development_data, 'recorded_at', b.recorded_at,
                    'submitted_by_caller', b.subject = ctx.claims ->> 'sub',
                    'current', coalesce(b.product_uid = v_cur.product_uid, false),
                    'provenance', CASE WHEN pr.provenance_uid IS NULL THEN NULL ELSE jsonb_build_object(
                        'provenance_uid', pr.provenance_uid::text, 'source_id', pr.source_id, 'source_name', ds.name,
                        'source_classification', pr.source_classification, 'layer', pr.layer, 'origin_class', pr.origin_class::text,
                        'method', pr.method, 'limitations', to_jsonb(pr.limitations), 'review_state', pr.review_state,
                        'access_class', pr.access_class, 'crs', pr.crs, 'recorded_at', pr.recorded_at, 'quality', pr.quality,
                        'processing_run', (SELECT jsonb_build_object('run_uid', r.run_uid::text, 'tool', r.tool, 'tool_version', r.tool_version,
                                                                     'config_id', r.config_id, 'recorded_at', r.recorded_at,
                                                                     'inputs', (SELECT coalesce(jsonb_agg(jsonb_build_object('role', i.role, 'sha256', i.sha256, 'bytes', i.bytes)), '[]')
                                                                                  FROM public.processing_input i WHERE i.run_uid = r.run_uid))
                                             FROM public.processing_run r WHERE r.run_uid = pr.run_uid)) END)
                    ORDER BY b.recorded_at DESC, b.product_uid)
                 FROM (SELECT * FROM public.bim_product q WHERE q.asset_uid = ctx.asset_uid ORDER BY q.recorded_at DESC, q.product_uid LIMIT 200) b
                 LEFT JOIN public.provenance pr ON pr.provenance_uid = b.provenance_uid
                 LEFT JOIN public.data_source ds ON ds.source_id = pr.source_id), '[]'))
          INTO v_body;
    ELSE
        v_body := CASE WHEN v_cur.product_uid IS NULL THEN NULL ELSE jsonb_build_object(
            'product_uid', v_cur.product_uid::text, 'storage_key', v_cur.storage_key, 'product_files', v_cur.product_files,
            'product_manifest_sha256', v_cur.product_manifest_sha256, 'development_data', v_cur.development_data) END;
    END IF;
    RETURN jsonb_build_object('audit_uid', v_audit::text, 'section', p_section, 'development_data', ctx.development_data,
                              'link_uid', ctx.link_uid::text, 'data', v_body);
END
$fn$;

-- Record the outcome of an IFC submission (the twin API validated — and, when accepted, converted and validated — the
-- file BEFORE calling this; a rejected or quarantined file never has a product). p_document:
--   {"product_uid", "status", "reasons", "ifc_sha256", "ifc_bytes", "original_ref", "profile", "converter",
--    "converter_version", "facts", "limitations"?, "product_manifest_sha256"?, "product_files"?}
-- Idempotent: the same bytes converted by the same converter version, already the current product, answer that product.
CREATE FUNCTION twin_bim_record(p_wsp_id text, p_document jsonb, p_request_id text)
RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
DECLARE
    ctx      record;
    v_status text := p_document ->> 'status';
    v_uid    uuid;
    v_cur    public.bim_product%ROWTYPE;
    v_gen    uuid;
    v_run    uuid;
    v_prov   uuid;
    v_limits text[];
BEGIN
    SELECT * INTO ctx FROM public.twin_condition_owner_context(p_wsp_id);
    IF p_request_id IS NULL OR p_request_id = '' OR p_document IS NULL OR jsonb_typeof(p_document) <> 'object'
       OR v_status IS NULL OR v_status NOT IN ('accepted', 'rejected', 'quarantined')
       OR coalesce(p_document ->> 'ifc_sha256', '') !~ '^[0-9a-f]{64}$' OR jsonb_typeof(p_document -> 'ifc_bytes') IS DISTINCT FROM 'number'
       OR coalesce(p_document ->> 'product_uid', '') !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
       OR coalesce(p_document ->> 'profile', '') = '' OR coalesce(p_document ->> 'converter', '') = ''
       OR coalesce(p_document ->> 'converter_version', '') = ''
       OR jsonb_typeof(p_document -> 'reasons') IS DISTINCT FROM 'array' OR jsonb_typeof(p_document -> 'facts') IS DISTINCT FROM 'object' THEN
        RAISE EXCEPTION 'twin bim: the product record is not valid' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    v_uid := (p_document ->> 'product_uid')::uuid;
    SELECT * INTO v_cur FROM public.bim_product b WHERE b.asset_uid = ctx.asset_uid AND b.status IN ('accepted', 'withdrawn')
     ORDER BY b.recorded_at DESC, b.product_uid DESC LIMIT 1;
    IF FOUND AND v_status = 'accepted' AND v_cur.status = 'accepted' AND v_cur.ifc_sha256 = p_document ->> 'ifc_sha256'
       AND v_cur.converter = p_document ->> 'converter' AND v_cur.converter_version = p_document ->> 'converter_version'
       AND v_cur.profile = p_document ->> 'profile' THEN
        RETURN jsonb_build_object('product_uid', v_cur.product_uid::text, 'status', 'accepted', 'replay', true,
                                  'storage_key', v_cur.storage_key, 'provenance_uid', v_cur.provenance_uid::text,
                                  'product_manifest_sha256', v_cur.product_manifest_sha256, 'development_data', v_cur.development_data);
    END IF;
    IF v_status = 'accepted' THEN
        IF coalesce(p_document ->> 'product_manifest_sha256', '') !~ '^[0-9a-f]{64}$' OR jsonb_typeof(p_document -> 'product_files') IS DISTINCT FROM 'object'
           OR jsonb_array_length(p_document -> 'reasons') <> 0 THEN
            RAISE EXCEPTION 'twin bim: an accepted product names its validated manifest and files, and no reason' USING ERRCODE = 'invalid_parameter_value';
        END IF;
        v_limits := ARRAY['owner-submitted BIM (IFC) converted to OGC 3D Tiles; the file was checked against the supported profile only — it was not surveyed, not professionally verified, and is not an as-built certification',
                          'the vertical datum of the IFC file is not verified: heights are as declared in the file',
                          'interior detail is owner-controlled (C3): never public'];
        IF jsonb_typeof(p_document -> 'limitations') = 'array' THEN
            v_limits := v_limits || ARRAY(SELECT left(x, 400) FROM jsonb_array_elements_text(p_document -> 'limitations') x LIMIT 20);
        END IF;
        IF ctx.development_data THEN
            v_limits := array_append(v_limits, 'DEVELOPMENT DATA: the building identity is a development identity, not a real-data admission');
        END IF;
        INSERT INTO public.dataset_generation (source_system, external_generation_id, manifest_sha256, manifest_schema_version,
                                               created_at, producer, origin_summary, manifest)
        VALUES ('owner_bim', v_uid::text, p_document ->> 'product_manifest_sha256', 1, clock_timestamp(),
                jsonb_build_object('service', 'twin', 'tool', p_document ->> 'converter', 'tool_version', p_document ->> 'converter_version'),
                '{external_reference}',
                jsonb_build_object('kind', 'bim_ifc_product', 'profile', p_document ->> 'profile', 'development_data', ctx.development_data))
        RETURNING generation_uid INTO v_gen;
        INSERT INTO public.processing_run (generation_uid, scope, run_kind, tool, tool_version, config_id, parameters, missing_metadata)
        VALUES (v_gen, 'building_bim', 'ingest', p_document ->> 'converter', p_document ->> 'converter_version', p_document ->> 'profile',
                jsonb_build_object('output', 'OGC 3D Tiles 1.1'), '{}')
        RETURNING run_uid INTO v_run;
        INSERT INTO public.processing_input (run_uid, input_path, sha256, bytes, role)
        VALUES (v_run, 'owner-ifc-original', p_document ->> 'ifc_sha256', (p_document ->> 'ifc_bytes')::bigint, 'ifc_original');
        INSERT INTO public.provenance (generation_uid, scope, layer, origin_class, basis_origins, source_id, source_classification,
                                       source_ref, run_uid, run_kind, method, limitations, crs, quality, review_state, access_class)
        VALUES (v_gen, 'building_bim', 'bim_3dtiles', 'external_reference', '{external_reference}', 'owner.bim_ifc',
                'owner_submitted_unverified', v_uid::text, v_run, 'ingest',
                'IFC (' || (p_document ->> 'profile') || ') tessellated and converted to OGC 3D Tiles 1.1 by ' || (p_document ->> 'converter')
                    || ' ' || (p_document ->> 'converter_version') || '; output validated by the project 3D Tiles validator',
                v_limits, 'EPSG:4979',
                jsonb_build_object('assessment', 'NOT ASSESSED', 'validator', 'passed', 'height_reference', 'ifc_declared_unverified'),
                'auto_checked', 'owner')
        RETURNING provenance_uid INTO v_prov;
    END IF;
    INSERT INTO public.bim_product (product_uid, asset_uid, subject, role, link_uid, status, reasons, ifc_sha256, ifc_bytes, original_ref,
                                    profile, converter, converter_version, facts, provenance_uid, product_manifest_sha256, product_files,
                                    storage_key, development_data, request_id)
    VALUES (v_uid, ctx.asset_uid, ctx.claims ->> 'sub', ctx.claims ->> 'rol', ctx.link_uid, v_status, p_document -> 'reasons',
            p_document ->> 'ifc_sha256', (p_document ->> 'ifc_bytes')::bigint, coalesce(p_document ->> 'original_ref', 'not_retained'),
            p_document ->> 'profile', p_document ->> 'converter', p_document ->> 'converter_version', p_document -> 'facts', v_prov,
            CASE WHEN v_status = 'accepted' THEN p_document ->> 'product_manifest_sha256' END,
            CASE WHEN v_status = 'accepted' THEN p_document -> 'product_files' END,
            CASE WHEN v_status = 'accepted' THEN v_uid::text END, ctx.development_data, p_request_id);
    INSERT INTO public.restricted_access_audit (subject, role, action, asset_uid, reason, request_id)
    VALUES (ctx.claims ->> 'sub', ctx.claims ->> 'rol', 'bim.' || v_status, ctx.asset_uid, 'IFC submission ' || v_uid::text, p_request_id);
    RAISE LOG 'twin bim recorded: product_uid=% status=% asset_uid=% subject=% request_id=% session_user=%',
        v_uid, v_status, ctx.asset_uid, ctx.claims ->> 'sub', p_request_id, session_user;
    RETURN jsonb_build_object('product_uid', v_uid::text, 'status', v_status, 'replay', false,
                              'storage_key', CASE WHEN v_status = 'accepted' THEN v_uid::text END,
                              'provenance_uid', v_prov::text, 'development_data', ctx.development_data,
                              'product_manifest_sha256', p_document ->> 'product_manifest_sha256');
END
$fn$;

-- The owner withdraws the current accepted product: a new row; the accepted row and its provenance stay as history.
CREATE FUNCTION twin_bim_withdraw(p_wsp_id text, p_product uuid, p_reason text, p_request_id text)
RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
DECLARE
    ctx   record;
    v_cur public.bim_product%ROWTYPE;
    v_uid uuid := gen_random_uuid();
BEGIN
    SELECT * INTO ctx FROM public.twin_condition_owner_context(p_wsp_id);
    IF p_reason IS NULL OR length(btrim(p_reason)) < 3 OR p_request_id IS NULL OR p_request_id = '' OR p_product IS NULL THEN
        RAISE EXCEPTION 'twin bim: a withdrawal names the product and a reason' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    SELECT * INTO v_cur FROM public.bim_product b WHERE b.asset_uid = ctx.asset_uid AND b.status IN ('accepted', 'withdrawn')
     ORDER BY b.recorded_at DESC, b.product_uid DESC LIMIT 1;
    IF NOT FOUND OR v_cur.status <> 'accepted' OR v_cur.product_uid <> p_product THEN
        RAISE EXCEPTION 'twin bim: only the current accepted product of the building can be withdrawn' USING ERRCODE = 'restrict_violation';
    END IF;
    INSERT INTO public.bim_product (product_uid, asset_uid, subject, role, link_uid, status, reasons, ifc_sha256, ifc_bytes, original_ref,
                                    profile, converter, converter_version, facts, supersedes_product_uid, development_data, request_id)
    VALUES (v_uid, ctx.asset_uid, ctx.claims ->> 'sub', ctx.claims ->> 'rol', ctx.link_uid, 'withdrawn',
            jsonb_build_array(jsonb_build_object('code', 'bim.withdrawn_by_owner', 'message', left(btrim(p_reason), 300))),
            v_cur.ifc_sha256, v_cur.ifc_bytes, v_cur.original_ref, v_cur.profile, v_cur.converter, v_cur.converter_version, '{}'::jsonb,
            v_cur.product_uid, ctx.development_data, p_request_id);
    INSERT INTO public.restricted_access_audit (subject, role, action, asset_uid, reason, request_id)
    VALUES (ctx.claims ->> 'sub', ctx.claims ->> 'rol', 'bim.withdrawn', ctx.asset_uid, 'withdrawal of ' || v_cur.product_uid::text, p_request_id);
    RETURN jsonb_build_object('withdrawal_uid', v_uid::text, 'withdrawn_product_uid', v_cur.product_uid::text, 'status', 'withdrawn');
END
$fn$;

REVOKE ALL ON FUNCTION twin_condition_owner_attest(text, text, text, integer, boolean, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION twin_condition_submit(text, jsonb, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION twin_condition_read(text, text, text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION twin_bim_record(text, jsonb, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION twin_bim_withdraw(text, uuid, text, text) FROM PUBLIC;
DO $grant$
DECLARE
    reviewer text := left(current_user, length(current_user) - length('twin_owner')) || 'twin_reviewer';
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = reviewer) THEN
        RAISE EXCEPTION 'twin 0028: role % must exist (provision the role model first)', reviewer;
    END IF;
    EXECUTE format('GRANT EXECUTE ON FUNCTION public.twin_condition_owner_attest(text, text, text, integer, boolean, text) TO %I', reviewer);
    EXECUTE format('GRANT EXECUTE ON FUNCTION public.twin_condition_submit(text, jsonb, text) TO %I', reviewer);
    EXECUTE format('GRANT EXECUTE ON FUNCTION public.twin_condition_read(text, text, text, text) TO %I', reviewer);
    EXECUTE format('GRANT EXECUTE ON FUNCTION public.twin_bim_record(text, jsonb, text) TO %I', reviewer);
    EXECUTE format('GRANT EXECUTE ON FUNCTION public.twin_bim_withdraw(text, uuid, text, text) TO %I', reviewer);
END
$grant$;
