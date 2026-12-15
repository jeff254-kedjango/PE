-- twin 0027 — M10 critical infrastructure, 2026-12-15 reconciliation (docs/insar-city-digital-twin/23-m10-critical-
-- infrastructure.md §12). Forward-only; 0001–0026 and their checksums are untouched (0026 is published in e2b7e03 and is
-- NOT applied to the standing twin database, which is at version 25: the runner applies 0026 and 0027 in order).
--
-- What 0027 corrects (each is default-deny):
--   1. VERIFIED OWNER DECISIONS. 0026 accepted a C4 access grant on a TEXT `approval_reference`, and public
--      generalisation of C4 on a TEXT `c4_disclosure_decision_ref`. A text is not proof. New: twin_owner_decision —
--      append-only, insertable ONLY in a transaction where pe_auth.claims('pe-db:twin') holds an assertion that
--      PostgreSQL verified against a superuser-registered key of issuer `pe-project-owner`, purpose `owner_decision`,
--      with claims dkd (kind) = the row's kind, dsh = SHA-256 of the exact stored document, okid = the ONLY Owner key
--      in force. A C4 grant, every C4 read (through its grant), the public generalisation of a dataset and the
--      activation of a disclosure policy each require a decision that authorises EXACTLY that action and whose key
--      is still in force. No Owner key is registered in production: nothing is verifiable, everything stays closed.
--   2. DAM-INTERNAL COMPONENTS (06 §2 "dam internals"). Five asset types of the dam_reservoir family, C4 by CHECK, each
--      bound by infrastructure_component to exactly ONE physical dam (one physical wsp_id; the restricted detail is a
--      linked C4 component, never a second identity of the dam). Never generalised, never C0.
--   3. MULTI-SOURCE RECONCILIATION. infrastructure_observation keeps EVERY source record (identifier, version,
--      observation date, record and geometry checksums, attributes, geometry, uncertainty, lineage). An observation
--      joins an existing identity only by an identifier (the same source record; or a cross-reference the record
--      declares) — never by proximity; ambiguous ones stay unmerged (asset_uid NULL, pending review); conflicting
--      values are kept, never overwritten. A source record has at most one identity; a source version is ingested once.
--   4. Two more SIMULATED sources (m10.synthetic_register, m10.synthetic_candidate) so that reconciliation can be
--      tested; still no real infrastructure source is registered.
--
-- Objects of 0026 this migration changes (and ONLY of 0026 — nothing of 0001–0025): the CHECK constraints
-- infrastructure_dataset_synthetic_source and infrastructure_asset_type are replaced (widened by the two synthetic
-- sources / the five dam-internal types); columns are ADDED to infrastructure_dataset and infrastructure_access_grant;
-- the functions twin_infrastructure_asset_check, twin_infrastructure_authority, twin_infrastructure_any_grant and
-- twin_infrastructure_read are replaced (same signatures); row-level security is enabled on
-- infrastructure_public_generalised. STOP CONDITION: 0027 refuses to run on a database whose 0026 tables hold any row
-- (0026 was never applied to a database with infrastructure data; a database that has some must be reviewed first).
-- Run as <prefix>twin_owner.

DO $check$
DECLARE
    prefix text;
    n      bigint;
BEGIN
    IF right(current_user, length('twin_owner')) <> 'twin_owner' THEN
        RAISE EXCEPTION 'twin 0027: run as the twin owner role (SET ROLE <prefix>twin_owner), not as %', current_user;
    END IF;
    prefix := left(current_user, length(current_user) - length('twin_owner'));
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = prefix || 'twin_worker') THEN
        RAISE EXCEPTION 'twin 0027: role % must exist (provision the role model first)', prefix || 'twin_worker';
    END IF;
    IF to_regprocedure('pe_auth.claims(text)') IS NULL OR to_regprocedure('pe_auth.key_status(text)') IS NULL THEN
        RAISE EXCEPTION 'twin 0027: the database assertion verifier (pe_auth.claims, pe_auth.key_status) is missing — provision the role model first';
    END IF;
    SELECT (SELECT count(*) FROM infrastructure_dataset) + (SELECT count(*) FROM infrastructure_asset)
         + (SELECT count(*) FROM infrastructure_public_generalised) + (SELECT count(*) FROM infrastructure_access_grant)
         + (SELECT count(*) FROM infrastructure_read_request) INTO n;
    IF n > 0 THEN
        RAISE EXCEPTION 'twin 0027: STOP — the 0026 infrastructure tables hold % row(s); 0027 replaces text approvals by verified Owner decisions and is applied only to a database without infrastructure data (review: twin/preflight/m10_infrastructure_preflight.sql)', n;
    END IF;
END
$check$;

-- ---- 1. two more SIMULATED sources (tests of multi-source reconciliation; never real) ------------------------------------
INSERT INTO data_source (source_id, name, origin_class, provider, catalogue_ref, licence, licence_verified,
                         permitted_use, notes) VALUES
 ('m10.synthetic_register',
  'M10 infrastructure SYNTHETIC TEST FIXTURE simulating an authorised register (generated records; not real)',
  'simulated', 'Weespas PE (generated in-house)', 'NOT APPLICABLE', 'generated in-house; no third-party licence', true,
  'software testing of multi-source reconciliation only; never an observation of the real world, never published as real',
  'SYNTHETIC. Simulates the evidence kind authoritative_register. No real infrastructure source is registered.'),
 ('m10.synthetic_candidate',
  'M10 infrastructure SYNTHETIC TEST FIXTURE simulating an observable-feature candidate source (generated; not real)',
  'simulated', 'Weespas PE (generated in-house)', 'NOT APPLICABLE', 'generated in-house; no third-party licence', true,
  'software testing of multi-source reconciliation only; never an observation of the real world, never published as real',
  'SYNTHETIC. Simulates the evidence kind observed_feature_candidate (e.g. an OSM-like bridge / culvert candidate). '
  'OpenStreetMap itself is NOT registered (ADR-0008 open).');

ALTER TABLE infrastructure_dataset DROP CONSTRAINT infrastructure_dataset_synthetic_source;
ALTER TABLE infrastructure_dataset ADD CONSTRAINT infrastructure_dataset_synthetic_source
    CHECK (is_synthetic = (source_id IN ('m10.synthetic_fixture', 'm10.synthetic_register', 'm10.synthetic_candidate')));

-- ---- 2. verified Owner decisions ------------------------------------------------------------------------------------------
-- The Owner keys in force for the twin audience (no key material; pe_auth.key_status is the verifier's own report).
CREATE FUNCTION twin_owner_kids_in_force() RETURNS text[] LANGUAGE sql STABLE
SET search_path = pg_catalog, public AS $$
    SELECT coalesce(array_agg(s.kid ORDER BY s.kid), '{}')
      FROM pe_auth.key_status('pe-db:twin') s
     WHERE s.in_force AND s.issuer = 'pe-project-owner' AND 'owner_decision' = ANY (s.purposes)
$$;
CREATE FUNCTION twin_owner_kid_in_force(p_kid text) RETURNS boolean LANGUAGE sql STABLE
SET search_path = pg_catalog, public AS $$
    SELECT p_kid IS NOT NULL AND p_kid = ANY (public.twin_owner_kids_in_force())
$$;

-- What a decision of each kind may authorise: exactly these keys, of these shapes.
CREATE FUNCTION twin_owner_decision_scope_ok(p_kind text, a jsonb) RETURNS boolean LANGUAGE plpgsql IMMUTABLE
SET search_path = pg_catalog, public AS $fn$
DECLARE
    fams text[] := ARRAY['road', 'bridge', 'dam_reservoir', 'utility', 'facility'];
    keys text[];
BEGIN
    IF a IS NULL OR jsonb_typeof(a) <> 'object' THEN
        RETURN false;
    END IF;
    SELECT array_agg(k ORDER BY k) INTO keys FROM jsonb_object_keys(a) k;
    -- coalesce(…, false): a JSON null where a value is required is a malformed scope, never an unknown that passes
    IF p_kind = 'infrastructure_c4_access_grant' THEN
        RETURN coalesce(keys = ARRAY['agreement_reference', 'capability', 'county', 'family', 'organisation', 'subject', 'valid_until']
           AND a ->> 'capability' IN ('institutional_read', 'staff_break_glass') AND a ->> 'family' = ANY (fams)
           AND coalesce(a ->> 'county', '') ~ '^KE-[0-9]{2}$' AND coalesce(a ->> 'subject', '') ~ '^[[:graph:]]{1,255}$'
           AND length(btrim(coalesce(a ->> 'organisation', ''))) >= 2 AND length(btrim(coalesce(a ->> 'agreement_reference', ''))) >= 3
           AND jsonb_typeof(a -> 'valid_until') IN ('null', 'string'), false);
    ELSIF p_kind = 'infrastructure_c4_public_generalisation' THEN
        RETURN coalesce(keys = ARRAY['cell_size_m', 'counties', 'families', 'source_id', 'source_version']
           AND jsonb_typeof(a -> 'source_id') = 'string' AND jsonb_typeof(a -> 'source_version') = 'string'
           AND jsonb_typeof(a -> 'families') = 'array' AND jsonb_array_length(a -> 'families') > 0
           AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(a -> 'families') f WHERE jsonb_typeof(f) <> 'string' OR NOT (f #>> '{}') = ANY (fams))
           AND jsonb_typeof(a -> 'counties') = 'array' AND jsonb_array_length(a -> 'counties') > 0
           AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(a -> 'counties') c WHERE jsonb_typeof(c) <> 'string' OR (c #>> '{}') !~ '^KE-[0-9]{2}$')
           AND (a -> 'cell_size_m') = '1000'::jsonb, false);
    ELSIF p_kind = 'infrastructure_disclosure_policy_activation' THEN
        RETURN coalesce(keys = ARRAY['cell_size_m', 'county', 'family', 'policy']
           AND a ->> 'policy' = 'c4_generalised_presence' AND a ->> 'family' = ANY (fams)
           AND coalesce(a ->> 'county', '') ~ '^KE-[0-9]{2}$' AND (a -> 'cell_size_m') = '1000'::jsonb, false);
    END IF;
    RETURN false;
END
$fn$;

CREATE TABLE twin_owner_decision (
    decision_uid    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    decision_kind   text NOT NULL CHECK (decision_kind IN ('infrastructure_c4_access_grant', 'infrastructure_c4_public_generalisation',
                                                           'infrastructure_disclosure_policy_activation')),
    document        text NOT NULL CHECK (length(document) BETWEEN 2 AND 20000),     -- the EXACT text the Owner signed the digest of
    document_sha256 text NOT NULL UNIQUE CHECK (document_sha256 ~ '^[0-9a-f]{64}$'),
    authorises      jsonb NOT NULL,
    owner_kid       text NOT NULL,                                                  -- the Owner key (claim okid), checked in force
    issuer          text NOT NULL CHECK (issuer = 'pe-project-owner'),
    purpose         text NOT NULL CHECK (purpose = 'owner_decision'),
    subject         text,
    claims          jsonb NOT NULL,                                                 -- the VERIFIED claims, without jti
    asserted_at     timestamptz NOT NULL,
    recorded_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
    recorded_by     text NOT NULL DEFAULT session_user,
    CONSTRAINT twin_owner_decision_scope CHECK (twin_owner_decision_scope_ok(decision_kind, authorises)),
    CONSTRAINT twin_owner_decision_no_jti CHECK (NOT claims ? 'jti')
);
COMMENT ON TABLE twin_owner_decision IS
    'M10 (0027): Project-Owner decisions, each recorded only under an RS256 assertion of the Owner key that PostgreSQL '
    'verified in the same transaction (pe_auth). Append-only; migration-only; not readable by the API credentials. EMPTY '
    'until the Owner registers a key and signs a document.';

CREATE FUNCTION twin_owner_decision_verify() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    c     jsonb := pe_auth.claims('pe-db:twin');
    kids  text[] := public.twin_owner_kids_in_force();
    doc   jsonb;
BEGIN
    IF c IS NULL THEN
        RAISE EXCEPTION 'twin owner decision: no verified Owner assertion in this transaction — a decision is recorded only under the Project Owner''s signed assertion (pe_auth.establish), never on a text reference'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF c ->> 'iss' IS DISTINCT FROM 'pe-project-owner' THEN
        RAISE EXCEPTION 'twin owner decision: the verified assertion is not the Project Owner''s (issuer %)', c ->> 'iss'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF c ->> 'pur' IS DISTINCT FROM 'owner_decision' THEN
        RAISE EXCEPTION 'twin owner decision: the verified assertion is not for an owner decision (purpose %)', c ->> 'pur'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF c ->> 'dkd' IS DISTINCT FROM NEW.decision_kind THEN
        RAISE EXCEPTION 'twin owner decision: the Owner signed a % decision, not a % decision', c ->> 'dkd', NEW.decision_kind
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF c ->> 'dsh' IS DISTINCT FROM encode(sha256(convert_to(NEW.document, 'UTF8')), 'hex') THEN
        RAISE EXCEPTION 'twin owner decision: the document is not the one the Owner signed (digest mismatch)'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    -- okid must be the ONLY Owner key in force: pe_auth verified the signature with a key in force, so the claimed id is
    -- then necessarily the signing key (pe_auth.claims does not return the kid; the claim alone would be self-declared)
    IF c ->> 'okid' IS NULL OR NOT (c ->> 'okid') = ANY (kids) THEN
        RAISE EXCEPTION 'twin owner decision: okid % is not a Project-Owner key in force', c ->> 'okid'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF cardinality(kids) <> 1 THEN
        RAISE EXCEPTION 'twin owner decision: % Project-Owner keys are in force — the signing key cannot be identified; rotate keys without overlap', cardinality(kids)
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    BEGIN
        doc := NEW.document::jsonb;
    EXCEPTION WHEN OTHERS THEN
        RAISE EXCEPTION 'twin owner decision: the document is not a pe-twin-owner-decision/1 JSON document' USING ERRCODE = 'check_violation';
    END;
    IF jsonb_typeof(doc) <> 'object' OR doc ->> 'format' IS DISTINCT FROM 'pe-twin-owner-decision/1'
       OR doc ->> 'kind' IS DISTINCT FROM NEW.decision_kind OR length(btrim(coalesce(doc ->> 'statement', ''))) < 3
       OR coalesce(doc ->> 'decided_on', '') !~ '^\d{4}-\d{2}-\d{2}$'
       OR NOT public.twin_owner_decision_scope_ok(NEW.decision_kind, doc -> 'authorises') THEN
        RAISE EXCEPTION 'twin owner decision: the document does not state exactly what a % decision authorises', NEW.decision_kind
            USING ERRCODE = 'check_violation';
    END IF;
    NEW.document_sha256 := c ->> 'dsh';
    NEW.authorises := doc -> 'authorises';
    NEW.owner_kid := c ->> 'okid';
    NEW.issuer := c ->> 'iss';
    NEW.purpose := c ->> 'pur';
    NEW.subject := c ->> 'sub';
    NEW.claims := c - 'jti';
    NEW.asserted_at := to_timestamp((c ->> 'iat')::numeric);
    NEW.recorded_at := clock_timestamp();
    NEW.recorded_by := session_user;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_twin_owner_decision_verify BEFORE INSERT ON twin_owner_decision
    FOR EACH ROW EXECUTE FUNCTION twin_owner_decision_verify();
CREATE TRIGGER trg_twin_owner_decision_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON twin_owner_decision
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();

-- The decision a dependent row rests on: exists, is of the kind, authorises exactly `want`, its key is in force.
CREATE FUNCTION twin_owner_decision_require(p_uid uuid, p_kind text, p_want jsonb, p_what text) RETURNS text
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, public AS $fn$
DECLARE
    d public.twin_owner_decision%ROWTYPE;
BEGIN
    IF p_uid IS NULL THEN
        RAISE EXCEPTION 'twin infrastructure: % needs a verified Project-Owner decision (a text reference is not proof)', p_what
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    SELECT * INTO d FROM public.twin_owner_decision WHERE decision_uid = p_uid;
    IF NOT FOUND OR d.decision_kind <> p_kind THEN
        RAISE EXCEPTION 'twin infrastructure: % needs a verified % decision', p_what, p_kind USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NOT public.twin_owner_kid_in_force(d.owner_kid) THEN
        RAISE EXCEPTION 'twin infrastructure: the Owner decision for % is no longer in force (its key % is revoked or expired)', p_what, d.owner_kid
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF p_want IS NOT NULL AND d.authorises IS DISTINCT FROM p_want THEN
        RAISE EXCEPTION 'twin infrastructure: the Owner decision does not authorise exactly %', p_what USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN d.owner_kid;
END
$fn$;

-- ---- 3. C4 access grants rest on a decision; reads re-check it ------------------------------------------------------------
ALTER TABLE infrastructure_access_grant ADD COLUMN owner_decision_uid uuid UNIQUE REFERENCES twin_owner_decision,
                                        ADD COLUMN owner_kid text;
ALTER TABLE infrastructure_access_grant ADD CONSTRAINT infrastructure_access_grant_owner_decision
    CHECK (action <> 'grant' OR owner_decision_uid IS NOT NULL);
CREATE FUNCTION twin_infrastructure_access_grant_authorised() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    v_county text;
BEGIN
    IF NEW.action = 'withdraw' THEN                       -- a withdrawal only narrows: it needs no decision
        NEW.owner_decision_uid := NULL;
        NEW.owner_kid := NULL;
        RETURN NEW;
    END IF;
    SELECT u.code INTO v_county FROM admin_unit u WHERE u.admin_unit_uid = NEW.admin_unit_uid AND u.level = 'county';
    NEW.owner_kid := public.twin_owner_decision_require(NEW.owner_decision_uid, 'infrastructure_c4_access_grant',
        jsonb_build_object('subject', NEW.subject, 'capability', NEW.capability, 'family', NEW.family, 'county', v_county,
                           'valid_until', CASE WHEN NEW.valid_until IS NULL THEN 'null'::jsonb
                                               ELSE to_jsonb(to_char(NEW.valid_until AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')) END,
                           'organisation', NEW.organisation, 'agreement_reference', NEW.agreement_reference),
        'a C4 access grant');
    RETURN NEW;
END $$;
CREATE TRIGGER trg_infrastructure_access_grant_authorised BEFORE INSERT ON infrastructure_access_grant
    FOR EACH ROW EXECUTE FUNCTION twin_infrastructure_access_grant_authorised();

-- (replaced) the verified caller's authority: the latest grant row, a grant, not past its end, AND its Owner decision
-- still in force. Same signature as 0026.
CREATE OR REPLACE FUNCTION twin_infrastructure_authority(p_family text, p_admin_unit_uid uuid, OUT claims jsonb, OUT capability text, OUT grant_uid uuid)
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
    IF g.owner_decision_uid IS NULL OR NOT public.twin_owner_kid_in_force(g.owner_kid) THEN
        RAISE EXCEPTION 'twin infrastructure read: the grant rests on no Owner decision in force (no grant in force)'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    grant_uid := g.grant_uid;
END
$fn$;

CREATE OR REPLACE FUNCTION twin_infrastructure_any_grant() RETURNS boolean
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
    RETURN EXISTS (SELECT 1 FROM (SELECT DISTINCT ON (x.family, x.admin_unit_uid) x.action, x.valid_until, x.owner_decision_uid, x.owner_kid
                                    FROM public.infrastructure_access_grant x
                                   WHERE x.subject = c ->> 'sub' AND x.capability = cap
                                   ORDER BY x.family, x.admin_unit_uid, x.recorded_at DESC, x.grant_uid DESC) z
                    WHERE z.action = 'grant' AND (z.valid_until IS NULL OR z.valid_until > statement_timestamp())
                      AND z.owner_decision_uid IS NOT NULL AND public.twin_owner_kid_in_force(z.owner_kid));
END
$fn$;
REVOKE ALL ON FUNCTION twin_infrastructure_authority(text, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION twin_infrastructure_any_grant() FROM PUBLIC;

-- ---- 4. restricted disclosure policies (the standing rule for a family in a county) --------------------------------------
CREATE TABLE infrastructure_disclosure_policy (
    policy_uid         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    policy             text NOT NULL CHECK (policy IN ('c4_generalised_presence')),
    family             text NOT NULL CHECK (family IN ('road', 'bridge', 'dam_reservoir', 'utility', 'facility')),
    admin_unit_uid     uuid NOT NULL REFERENCES admin_unit,
    cell_size_m        integer NOT NULL CHECK (cell_size_m = 1000),
    action             text NOT NULL CHECK (action IN ('activate', 'deactivate')),
    owner_decision_uid uuid UNIQUE REFERENCES twin_owner_decision,
    owner_kid          text,
    recorded_at        timestamptz NOT NULL DEFAULT clock_timestamp(),
    recorded_by        text NOT NULL DEFAULT session_user,
    CONSTRAINT infrastructure_disclosure_policy_decision CHECK ((action = 'activate') = (owner_decision_uid IS NOT NULL))
);
CREATE INDEX ix_infrastructure_disclosure_policy_scope ON infrastructure_disclosure_policy (policy, family, admin_unit_uid, recorded_at DESC);
COMMENT ON TABLE infrastructure_disclosure_policy IS
    'M10 (0027): activation / deactivation of a restricted disclosure policy for a family in a county. Activation rests on '
    'a verified Owner decision; the latest row decides; it is in force only while that decision''s key is. Migration-only, '
    'append-only. EMPTY: no policy is active.';
CREATE FUNCTION twin_infrastructure_disclosure_policy_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    v_county text;
BEGIN
    NEW.recorded_at := clock_timestamp();
    NEW.recorded_by := session_user;
    IF NEW.action = 'deactivate' THEN
        NEW.owner_kid := NULL;
        RETURN NEW;
    END IF;
    SELECT u.code INTO v_county FROM admin_unit u WHERE u.admin_unit_uid = NEW.admin_unit_uid AND u.level = 'county';
    NEW.owner_kid := public.twin_owner_decision_require(NEW.owner_decision_uid, 'infrastructure_disclosure_policy_activation',
        jsonb_build_object('policy', NEW.policy, 'family', NEW.family, 'county', v_county, 'cell_size_m', NEW.cell_size_m),
        'activating a restricted disclosure policy');
    RETURN NEW;
END $$;
CREATE TRIGGER trg_infrastructure_disclosure_policy_check BEFORE INSERT ON infrastructure_disclosure_policy
    FOR EACH ROW EXECUTE FUNCTION twin_infrastructure_disclosure_policy_check();
CREATE TRIGGER trg_infrastructure_disclosure_policy_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON infrastructure_disclosure_policy
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();

-- ---- 5. datasets: evidence kind, one ingestion per source version, generalisation on a verified decision ------------------
ALTER TABLE infrastructure_dataset
    ADD COLUMN evidence_kind text NOT NULL CHECK (evidence_kind IN ('authoritative_register', 'observed_feature_candidate',
                                                                    'operator_network_record', 'facility_registry')),
    ADD COLUMN c4_disclosure_decision_uid uuid REFERENCES twin_owner_decision,
    ADD COLUMN c4_disclosure_owner_kid text;
ALTER TABLE infrastructure_dataset ADD CONSTRAINT infrastructure_dataset_synthetic_evidence_kind
    CHECK ((source_id <> 'm10.synthetic_register' OR evidence_kind = 'authoritative_register')
           AND (source_id <> 'm10.synthetic_candidate' OR evidence_kind = 'observed_feature_candidate'));
ALTER TABLE infrastructure_dataset ADD CONSTRAINT infrastructure_dataset_generalisation_decision
    CHECK ((c4_public_disclosure = 'generalised') = (c4_disclosure_decision_uid IS NOT NULL));
CREATE UNIQUE INDEX ux_infrastructure_dataset_source_version ON infrastructure_dataset (source_id, source_version);

CREATE FUNCTION twin_infrastructure_dataset_decision() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    d public.twin_owner_decision%ROWTYPE;
BEGIN
    IF NEW.c4_public_disclosure = 'withheld' THEN
        NEW.c4_disclosure_decision_uid := NULL;
        NEW.c4_disclosure_owner_kid := NULL;
        RETURN NEW;
    END IF;
    NEW.c4_disclosure_owner_kid := public.twin_owner_decision_require(NEW.c4_disclosure_decision_uid,
        'infrastructure_c4_public_generalisation', NULL, 'publishing generalised presence of C4 assets');
    SELECT * INTO d FROM public.twin_owner_decision WHERE decision_uid = NEW.c4_disclosure_decision_uid;
    IF d.authorises ->> 'source_id' IS DISTINCT FROM NEW.source_id OR d.authorises ->> 'source_version' IS DISTINCT FROM NEW.source_version THEN
        RAISE EXCEPTION 'twin infrastructure: the Owner decision authorises generalisation of %/%, not of this dataset (%/%)',
            d.authorises ->> 'source_id', d.authorises ->> 'source_version', NEW.source_id, NEW.source_version
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    -- the text column of 0026 is no longer an approval: it names the verified decision
    NEW.c4_disclosure_decision_ref := 'twin_owner_decision:' || NEW.c4_disclosure_decision_uid::text;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_infrastructure_dataset_decision BEFORE INSERT ON infrastructure_dataset
    FOR EACH ROW EXECUTE FUNCTION twin_infrastructure_dataset_decision();

-- ---- 6. dam-internal components (C4 by type) -------------------------------------------------------------------------------
ALTER TABLE infrastructure_asset DROP CONSTRAINT infrastructure_asset_type;
ALTER TABLE infrastructure_asset ADD CONSTRAINT infrastructure_asset_type
    CHECK (CASE family
               WHEN 'road' THEN asset_type IN ('road_segment')
               WHEN 'bridge' THEN asset_type IN ('road_bridge', 'rail_bridge', 'footbridge', 'culvert', 'other')
               WHEN 'dam_reservoir' THEN asset_type IN ('dam', 'reservoir', 'dam_and_reservoir', 'dam_spillway_gate',
                                                         'dam_outlet_works', 'dam_instrumentation', 'dam_internal_gallery',
                                                         'dam_internal_other')
               WHEN 'utility' THEN asset_type IN ('power_line', 'power_substation', 'power_plant', 'water_pipeline',
                                                  'water_treatment', 'water_storage', 'water_pumping',
                                                  'sanitation_pipeline', 'wastewater_treatment', 'other')
               WHEN 'facility' THEN asset_type IN ('health_facility', 'school', 'other')
           END);
-- 06 §2 "dam internals" are C4: a dam-internal component is never C0, whoever writes it
ALTER TABLE infrastructure_asset ADD CONSTRAINT infrastructure_asset_dam_internal_is_c4
    CHECK (asset_type NOT IN ('dam_spillway_gate', 'dam_outlet_works', 'dam_instrumentation', 'dam_internal_gallery',
                              'dam_internal_other') OR sensitivity_class = 'C4');
CREATE INDEX ix_infrastructure_asset_source_record ON infrastructure_asset (source_record_id);

CREATE TABLE infrastructure_component (
    component_asset_uid uuid PRIMARY KEY REFERENCES infrastructure_asset,
    parent_asset_uid    uuid NOT NULL REFERENCES infrastructure_asset,
    relation            text NOT NULL CHECK (relation = 'dam_internal_component'),
    recorded_at         timestamptz NOT NULL DEFAULT clock_timestamp(),
    recorded_by         text NOT NULL DEFAULT session_user,
    CHECK (component_asset_uid <> parent_asset_uid)
);
CREATE INDEX ix_infrastructure_component_parent ON infrastructure_component (parent_asset_uid);
COMMENT ON TABLE infrastructure_component IS
    'M10 (0027): a dam-internal component (C4) and the ONE physical dam it belongs to. The dam keeps one wsp_id; its '
    'restricted detail is this linked C4 component. Append-only; not readable by the API credentials.';
CREATE FUNCTION twin_infrastructure_component_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    c public.infrastructure_asset%ROWTYPE;
    p public.infrastructure_asset%ROWTYPE;
BEGIN
    NEW.recorded_at := clock_timestamp();
    NEW.recorded_by := session_user;
    SELECT * INTO c FROM public.infrastructure_asset WHERE asset_uid = NEW.component_asset_uid;
    SELECT * INTO p FROM public.infrastructure_asset WHERE asset_uid = NEW.parent_asset_uid;
    IF c.asset_uid IS NULL OR c.asset_type NOT IN ('dam_spillway_gate', 'dam_outlet_works', 'dam_instrumentation',
                                                    'dam_internal_gallery', 'dam_internal_other')
       OR c.sensitivity_class <> 'C4' THEN
        RAISE EXCEPTION 'twin infrastructure: only a C4 dam-internal component is linked to a dam' USING ERRCODE = 'check_violation';
    END IF;
    IF p.family IS DISTINCT FROM 'dam_reservoir' OR p.asset_type NOT IN ('dam', 'dam_and_reservoir') THEN
        RAISE EXCEPTION 'twin infrastructure: a dam-internal component belongs to a physical dam (dam / dam_and_reservoir)'
            USING ERRCODE = 'check_violation';
    END IF;
    IF p.admin_unit_uid IS DISTINCT FROM c.admin_unit_uid OR p.is_synthetic IS DISTINCT FROM c.is_synthetic THEN
        RAISE EXCEPTION 'twin infrastructure: a component is reported under the county of its dam, and is synthetic exactly when its dam is'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_infrastructure_component_check BEFORE INSERT ON infrastructure_component
    FOR EACH ROW EXECUTE FUNCTION twin_infrastructure_component_check();
CREATE TRIGGER trg_infrastructure_component_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON infrastructure_component
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();

CREATE FUNCTION twin_infrastructure_component_required() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM infrastructure_component c WHERE c.component_asset_uid = NEW.asset_uid) THEN
        RAISE EXCEPTION 'twin infrastructure: dam-internal component % names no physical dam — a component exists only linked to ONE dam',
            NEW.source_record_id USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER trg_infrastructure_asset_component_required AFTER INSERT ON infrastructure_asset
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    WHEN (NEW.asset_type IN ('dam_spillway_gate', 'dam_outlet_works', 'dam_instrumentation', 'dam_internal_gallery', 'dam_internal_other'))
    EXECUTE FUNCTION twin_infrastructure_component_required();

-- ---- 7. observations: every source record, kept; reconciliation only by identifier --------------------------------------
CREATE TABLE infrastructure_observation (
    observation_uid        uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    dataset_uid            uuid NOT NULL REFERENCES infrastructure_dataset,
    source_id              text NOT NULL REFERENCES data_source,
    source_record_id       text NOT NULL CHECK (source_record_id ~ '^[[:graph:]]{1,200}$'),
    source_version         text NOT NULL CHECK (source_version <> ''),
    observed_on            date,                                                   -- the record's own source date
    record_sha256          text NOT NULL CHECK (record_sha256 ~ '^[0-9a-f]{64}$'),   -- of the record as the source gave it
    geometry_sha256        text NOT NULL CHECK (geometry_sha256 ~ '^[0-9a-f]{64}$'), -- of its geometry, in the source CRS
    family                 text NOT NULL CHECK (family IN ('road', 'bridge', 'dam_reservoir', 'utility', 'facility')),
    asset_type             text NOT NULL,
    sensitivity_class      text NOT NULL CHECK (sensitivity_class IN ('C0', 'C4')),
    admin_unit_uid         uuid NOT NULL REFERENCES admin_unit,
    attributes             jsonb NOT NULL CHECK (jsonb_typeof(attributes) = 'object'),
    geom                   geometry NOT NULL CHECK (ST_SRID(geom) = 4326 AND ST_IsValid(geom) AND NOT ST_IsEmpty(geom)),
    geometry_uncertainty_m double precision CHECK (geometry_uncertainty_m IS NULL OR geometry_uncertainty_m >= 0),
    same_as                jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(same_as) = 'array'),
    asset_uid              uuid REFERENCES asset,
    reconciliation         text NOT NULL CHECK (reconciliation IN ('new_identity', 'same_source_record', 'declared_cross_reference',
                                                                   'unmerged_review')),
    review_state           text NOT NULL CHECK (review_state IN ('not_required', 'pending_review')),
    review_reasons         text[] NOT NULL DEFAULT '{}',
    candidates             jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(candidates) = 'array'),
    conflicts              jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(conflicts) = 'object'),
    geometry_offset_m      double precision CHECK (geometry_offset_m IS NULL OR geometry_offset_m >= 0),
    is_synthetic           boolean NOT NULL,
    provenance_uid         uuid NOT NULL REFERENCES provenance,
    recorded_at            timestamptz NOT NULL DEFAULT clock_timestamp(),
    recorded_by            text NOT NULL DEFAULT session_user,
    UNIQUE (dataset_uid, source_record_id),
    CONSTRAINT infrastructure_observation_unmerged CHECK ((reconciliation = 'unmerged_review') = (asset_uid IS NULL)),
    CONSTRAINT infrastructure_observation_unmerged_review CHECK (reconciliation <> 'unmerged_review' OR review_state = 'pending_review'),
    CONSTRAINT infrastructure_observation_dam_internal_is_c4
        CHECK (asset_type NOT IN ('dam_spillway_gate', 'dam_outlet_works', 'dam_instrumentation', 'dam_internal_gallery',
                                  'dam_internal_other') OR sensitivity_class = 'C4'),
    CONSTRAINT infrastructure_observation_utility_is_c4 CHECK (family <> 'utility' OR sensitivity_class = 'C4')
);
CREATE INDEX ix_infrastructure_observation_asset ON infrastructure_observation (asset_uid);
CREATE INDEX ix_infrastructure_observation_source_record ON infrastructure_observation (source_id, source_record_id);
CREATE INDEX ix_infrastructure_observation_geom ON infrastructure_observation USING gist (geom);
COMMENT ON TABLE infrastructure_observation IS
    'M10 (0027): every source record of every ingested dataset — identifier, version, observation date, checksums, '
    'attributes, geometry, uncertainty, lineage — and how it was reconciled: a new identity, the same source record, a '
    'cross-reference the record declares, or held UNMERGED for review. Proximity alone never joins a record to an '
    'identity; conflicting values are kept here, never written over the register. Append-only; row-level security.';

CREATE FUNCTION twin_infrastructure_observation_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    d  public.infrastructure_dataset%ROWTYPE;
    p  public.provenance%ROWTYPE;
    i  public.infrastructure_asset%ROWTYPE;
    rd public.infrastructure_dataset%ROWTYPE;
BEGIN
    NEW.recorded_at := clock_timestamp();
    NEW.recorded_by := session_user;
    SELECT * INTO d FROM public.infrastructure_dataset WHERE dataset_uid = NEW.dataset_uid;
    SELECT * INTO p FROM public.provenance WHERE provenance_uid = NEW.provenance_uid;
    IF NEW.source_id IS DISTINCT FROM d.source_id OR NEW.source_version IS DISTINCT FROM d.source_version
       OR NEW.is_synthetic IS DISTINCT FROM d.is_synthetic OR p.generation_uid IS DISTINCT FROM d.generation_uid THEN
        RAISE EXCEPTION 'twin infrastructure: an observation carries the source, version, synthetic flag and lineage of its dataset'
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF NEW.asset_uid IS NULL THEN
        RETURN NEW;                                         -- held unmerged for review: no identity is touched
    END IF;
    SELECT * INTO i FROM public.infrastructure_asset WHERE asset_uid = NEW.asset_uid;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'twin infrastructure: an observation is reconciled onto a registered infrastructure asset' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF i.family <> NEW.family OR i.sensitivity_class <> NEW.sensitivity_class THEN
        RAISE EXCEPTION 'twin infrastructure: an observation of family %/class % cannot be merged onto a %/% asset — held for review instead',
            NEW.family, NEW.sensitivity_class, i.family, i.sensitivity_class USING ERRCODE = 'check_violation';
    END IF;
    SELECT * INTO rd FROM public.infrastructure_dataset WHERE dataset_uid = i.dataset_uid;
    IF NEW.reconciliation = 'new_identity' THEN
        IF i.dataset_uid <> NEW.dataset_uid OR i.source_record_id <> NEW.source_record_id THEN
            RAISE EXCEPTION 'twin infrastructure: a new identity is the register row of this very record' USING ERRCODE = 'integrity_constraint_violation';
        END IF;
    ELSIF NEW.reconciliation = 'same_source_record' THEN
        IF rd.source_id <> NEW.source_id OR i.source_record_id <> NEW.source_record_id THEN
            RAISE EXCEPTION 'twin infrastructure: a same-source match is the same source record id of the same source' USING ERRCODE = 'check_violation';
        END IF;
    ELSIF NEW.reconciliation = 'declared_cross_reference' THEN
        -- ONLY an identifier the record itself declares joins it to an identity — never proximity
        IF NOT EXISTS (SELECT 1 FROM public.infrastructure_observation o, jsonb_array_elements(NEW.same_as) r
                        WHERE o.asset_uid = NEW.asset_uid AND o.source_id = r ->> 'source_id' AND o.source_record_id = r ->> 'source_record_id'
                          AND o.source_id <> NEW.source_id) THEN
            RAISE EXCEPTION 'twin infrastructure: a cross-source match needs a cross-reference declared by the record that names an observation of this asset (proximity never merges)'
                USING ERRCODE = 'check_violation';
        END IF;
        IF EXISTS (SELECT 1 FROM public.infrastructure_observation o
                    WHERE o.asset_uid = NEW.asset_uid AND o.source_id = NEW.source_id AND o.source_record_id <> NEW.source_record_id) THEN
            RAISE EXCEPTION 'twin infrastructure: another record of source % is already this asset — two records of one source are two identities, held for review',
                NEW.source_id USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_infrastructure_observation_check BEFORE INSERT ON infrastructure_observation
    FOR EACH ROW EXECUTE FUNCTION twin_infrastructure_observation_check();
CREATE TRIGGER trg_infrastructure_observation_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON infrastructure_observation
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();

-- every register row keeps the observation it was created from (checked at COMMIT)
CREATE FUNCTION twin_infrastructure_observation_required() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM infrastructure_observation o WHERE o.asset_uid = NEW.asset_uid AND o.reconciliation = 'new_identity'
                      AND o.dataset_uid = NEW.dataset_uid AND o.source_record_id = NEW.source_record_id) THEN
        RAISE EXCEPTION 'twin infrastructure: register row % has no source observation — every identity keeps the source record it rests on',
            NEW.source_record_id USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER trg_infrastructure_asset_observation_required AFTER INSERT ON infrastructure_asset
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION twin_infrastructure_observation_required();

-- ---- 8. (replaced) the register row check: dam-internal geometry, one identity per source record, decided generalisation --
CREATE OR REPLACE FUNCTION twin_infrastructure_asset_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    a   asset%ROWTYPE;
    d   infrastructure_dataset%ROWTYPE;
    p   provenance%ROWTYPE;
    g   geometry;
    gt  text;
    ok  text[];
    v_county text;
    internal boolean := NEW.asset_type IN ('dam_spillway_gate', 'dam_outlet_works', 'dam_instrumentation', 'dam_internal_gallery',
                                           'dam_internal_other');
    dec jsonb;
BEGIN
    NEW.recorded_at := clock_timestamp();
    NEW.recorded_by := session_user;
    SELECT * INTO a FROM asset WHERE asset_uid = NEW.asset_uid;
    IF NOT FOUND OR a.kind <> NEW.asset_kind THEN
        RAISE EXCEPTION 'twin infrastructure: a register row names an asset of its own kind' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    SELECT * INTO d FROM infrastructure_dataset WHERE dataset_uid = NEW.dataset_uid;
    SELECT * INTO p FROM provenance WHERE provenance_uid = NEW.provenance_uid;
    IF NEW.is_synthetic IS DISTINCT FROM d.is_synthetic OR NEW.is_synthetic IS DISTINCT FROM (a.origin_class = 'simulated')
       OR NEW.is_synthetic IS DISTINCT FROM p.rests_on_simulation THEN
        RAISE EXCEPTION 'twin infrastructure: synthetic flag % does not agree with the dataset (%), the asset origin (%) and the provenance (rests on simulation: %)',
            NEW.is_synthetic, d.is_synthetic, a.origin_class, p.rests_on_simulation USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF p.source_id IS DISTINCT FROM d.source_id OR p.generation_uid IS DISTINCT FROM d.generation_uid THEN
        RAISE EXCEPTION 'twin infrastructure: the provenance of a register row is the provenance of its dataset (source and generation)'
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    -- one identity per source record: a record of a source that already has one is an observation of it, never a second identity
    IF EXISTS (SELECT 1 FROM infrastructure_asset i JOIN infrastructure_dataset x ON x.dataset_uid = i.dataset_uid
                WHERE i.source_record_id = NEW.source_record_id AND x.source_id = d.source_id) THEN
        RAISE EXCEPTION 'twin infrastructure: source record % of % already has an identity — a new version is an observation of it, never a second identity',
            NEW.source_record_id, d.source_id USING ERRCODE = 'unique_violation';
    END IF;
    SELECT v.geom INTO g FROM asset_geometry_version v WHERE v.asset_uid = NEW.asset_uid AND v.superseded_at IS NULL;
    IF g IS NULL THEN
        RAISE EXCEPTION 'twin infrastructure: % has no current geometry', a.wsp_id USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    gt := GeometryType(g);
    ok := CASE WHEN internal THEN ARRAY['POINT', 'LINESTRING', 'MULTILINESTRING', 'POLYGON', 'MULTIPOLYGON'] ELSE
          CASE NEW.family
              WHEN 'road' THEN ARRAY['LINESTRING', 'MULTILINESTRING']
              WHEN 'bridge' THEN ARRAY['LINESTRING', 'MULTILINESTRING', 'POLYGON', 'MULTIPOLYGON']
              WHEN 'dam_reservoir' THEN ARRAY['POLYGON', 'MULTIPOLYGON', 'LINESTRING']
              WHEN 'utility' THEN ARRAY['POINT', 'LINESTRING', 'MULTILINESTRING', 'POLYGON', 'MULTIPOLYGON']
              WHEN 'facility' THEN ARRAY['POINT', 'POLYGON', 'MULTIPOLYGON'] END END;
    IF ST_SRID(g) <> 4326 OR NOT (gt = ANY (ok)) THEN
        RAISE EXCEPTION 'twin infrastructure: geometry of % is % (SRID %); a % is one of %', a.wsp_id, gt, ST_SRID(g), NEW.family, ok
            USING ERRCODE = 'check_violation';
    END IF;
    IF ST_XMin(g) < -180 OR ST_XMax(g) > 180 OR ST_YMin(g) < -90 OR ST_YMax(g) > 90 THEN
        RAISE EXCEPTION 'twin infrastructure: geometry of % is outside EPSG:4326 lon/lat bounds', a.wsp_id USING ERRCODE = 'check_violation';
    END IF;
    SELECT u.code INTO v_county FROM admin_unit u WHERE u.admin_unit_uid = NEW.admin_unit_uid AND u.level = 'county';
    IF NOT FOUND THEN
        RAISE EXCEPTION 'twin infrastructure: a register row is reported under a county' USING ERRCODE = 'check_violation';
    END IF;
    IF EXISTS (SELECT 1 FROM admin_boundary_version b WHERE b.admin_unit_uid = NEW.admin_unit_uid)
       AND NOT EXISTS (SELECT 1 FROM admin_boundary_version b WHERE b.admin_unit_uid = NEW.admin_unit_uid AND ST_Intersects(b.geom, g)) THEN
        RAISE EXCEPTION 'twin infrastructure: geometry of % does not touch the county it is reported under (axis order or CRS?)', a.wsp_id
            USING ERRCODE = 'check_violation';
    END IF;
    NEW.geometry_type := gt;
    -- 06 §4: public presence of a C4 asset is a generalised cell — only where a VERIFIED decision for this dataset names
    -- the family and the county; never for a dam-internal component. (Whether a cell is SHOWN is decided at read time:
    -- row security on infrastructure_public_generalised, the decision's key and the disclosure policy must be in force.)
    IF NEW.sensitivity_class = 'C4' AND d.c4_public_disclosure = 'generalised' AND NOT internal THEN
        SELECT o.authorises INTO dec FROM twin_owner_decision o WHERE o.decision_uid = d.c4_disclosure_decision_uid;
        IF dec IS NOT NULL AND (dec -> 'families') ? NEW.family AND (dec -> 'counties') ? v_county THEN
            INSERT INTO infrastructure_public_generalised (dataset_uid, admin_unit_uid, family, cell, cell_size_m, is_synthetic)
            VALUES (NEW.dataset_uid, NEW.admin_unit_uid, NEW.family, twin_infrastructure_generalise(g), 1000, NEW.is_synthetic)
            ON CONFLICT DO NOTHING;
        END IF;
    END IF;
    RETURN NEW;
END $$;

-- ---- 9. (replaced) the audited read returns the component's dam and the authority it rests on ------------------------------
CREATE OR REPLACE FUNCTION twin_infrastructure_read(p_request uuid)
RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
DECLARE
    r       public.infrastructure_read_request%ROWTYPE;
    v_auth  record;
    v_grant public.infrastructure_access_grant%ROWTYPE;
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
    SELECT * INTO v_auth FROM public.twin_infrastructure_authority(r.family, r.admin_unit_uid);   -- still verified, granted, decided
    IF r.subject IS DISTINCT FROM v_auth.claims ->> 'sub' THEN
        RAISE EXCEPTION 'twin infrastructure read: the request was filed by another account' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF pg_xact_status(r.xact) IS DISTINCT FROM 'committed' THEN
        RAISE EXCEPTION 'twin infrastructure read: the request must be committed before the records are read' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF r.expires_at <= clock_timestamp() THEN
        RAISE EXCEPTION 'twin infrastructure read: the request has expired — file a new one' USING ERRCODE = 'insufficient_privilege';
    END IF;
    SELECT * INTO v_grant FROM public.infrastructure_access_grant WHERE grant_uid = v_auth.grant_uid;

    WITH hit AS (
        SELECT a.asset_uid, a.wsp_id, a.kind, a.status, i.family, i.asset_type, i.sensitivity_class, i.sensitivity_basis,
               i.asset_class, i.owner_operator, i.source_date, i.missing_metadata, i.source_record_id, i.geometry_type,
               i.is_synthetic, v.version AS geometry_version, v.geom, d.source_id, d.catalogue_ref, d.source_version,
               d.source_date AS dataset_source_date, d.licence, d.licence_state, d.agreement_ref, d.evidence_kind,
               (SELECT pa.wsp_id FROM public.infrastructure_component cp JOIN public.asset pa ON pa.asset_uid = cp.parent_asset_uid
                 WHERE cp.component_asset_uid = i.asset_uid) AS component_of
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
               'geometry_version', p.geometry_version, 'geometry', ST_AsGeoJSON(p.geom, 7)::jsonb, 'component_of', p.component_of,
               'source', jsonb_build_object('source_id', p.source_id, 'catalogue_ref', p.catalogue_ref, 'source_version', p.source_version,
                                            'source_date', p.dataset_source_date, 'licence', p.licence, 'licence_state', p.licence_state,
                                            'agreement_ref', p.agreement_ref, 'evidence_kind', p.evidence_kind),
               'audit_uid', l.audit_uid::text) ORDER BY p.wsp_id), '[]'),
           count(*), (SELECT count(*) FROM hit) > r.page_limit
      INTO v_rows, v_n, v_more
      FROM page p JOIN logged l ON l.asset_uid = p.asset_uid;
    IF v_n = 0 THEN
        INSERT INTO public.restricted_access_audit (subject, role, action, asset_uid, reason, request_id)
        VALUES (v_auth.claims ->> 'sub', v_auth.claims ->> 'rol', 'infrastructure.read_restricted_empty', NULL, r.reason, r.request_id);
    END IF;
    RAISE LOG 'twin infrastructure read: request=% mode=% family=% admin_unit=% returned=% subject=% role=% capability=% grant=% owner_decision=% request_id=% session_user=%',
        r.request_uid, r.mode, r.family, r.admin_unit_uid, v_n, v_auth.claims ->> 'sub', v_auth.claims ->> 'rol', v_auth.capability,
        v_grant.grant_uid, v_grant.owner_decision_uid, r.request_id, session_user;
    RETURN jsonb_build_object('request_uid', r.request_uid::text, 'mode', r.mode, 'family', r.family, 'capability', v_auth.capability,
                              'count', v_n, 'limit', r.page_limit, 'truncated', v_more,
                              'next_after', CASE WHEN v_more THEN v_rows -> (v_n - 1) ->> 'wsp_id' END, 'assets', v_rows,
                              'authority', jsonb_build_object('grant_uid', v_grant.grant_uid::text,
                                                              'owner_decision_uid', v_grant.owner_decision_uid::text,
                                                              'owner_kid', v_grant.owner_kid));
END
$fn$;
REVOKE ALL ON FUNCTION twin_infrastructure_read(uuid) FROM PUBLIC;

-- ---- 10. which generalised cells are public NOW: a decided dataset AND an active policy, both keys in force -----------------
CREATE FUNCTION twin_infrastructure_public_cell_keys() RETURNS text[] LANGUAGE sql STABLE
SET search_path = pg_catalog, public AS $$
    WITH kids AS (SELECT public.twin_owner_kids_in_force() AS k),
         pol AS (SELECT DISTINCT ON (x.family, x.admin_unit_uid) x.family, x.admin_unit_uid, x.action, x.owner_kid
                   FROM public.infrastructure_disclosure_policy x WHERE x.policy = 'c4_generalised_presence'
                  ORDER BY x.family, x.admin_unit_uid, x.recorded_at DESC, x.policy_uid DESC)
    SELECT coalesce(array_agg(d.dataset_uid::text || '|' || pol.family || '|' || pol.admin_unit_uid::text), '{}')
      FROM public.infrastructure_dataset d, pol, kids
     WHERE d.c4_public_disclosure = 'generalised' AND d.c4_disclosure_owner_kid = ANY (kids.k)
       AND pol.action = 'activate' AND pol.owner_kid = ANY (kids.k)
$$;

-- ---- 11. row-level security on the new and changed tables ------------------------------------------------------------------
DO $migration$
DECLARE
    owner_role text := current_user;
    prefix     text := left(current_user, length(current_user) - length('twin_owner'));
    t          text;
BEGIN
    -- the generalised cells: public only while decided (see 10); every row for the registrar and the owner path
    EXECUTE $p$CREATE POLICY infrastructure_public_generalised_public ON public.infrastructure_public_generalised AS PERMISSIVE
               FOR SELECT TO PUBLIC
               USING ((dataset_uid::text || '|' || family || '|' || admin_unit_uid::text) = ANY (CAST((SELECT public.twin_infrastructure_public_cell_keys()) AS text[])))$p$;
    -- observations: a public reader sees a C0 observation of an identity whose register row it can read (a C0 row)
    EXECUTE $p$CREATE POLICY infrastructure_observation_public ON public.infrastructure_observation AS PERMISSIVE FOR SELECT TO PUBLIC
               USING (sensitivity_class = 'C0' AND asset_uid IS NOT NULL
                      AND EXISTS (SELECT 1 FROM public.infrastructure_asset i WHERE i.asset_uid = infrastructure_observation.asset_uid))$p$;
    FOREACH t IN ARRAY ARRAY['infrastructure_public_generalised', 'infrastructure_observation'] LOOP
        EXECUTE format('CREATE POLICY %I ON public.%I AS PERMISSIVE FOR ALL TO %I USING (true) WITH CHECK (true)',
                       t || '_registrar', t, prefix || 'twin_worker');
        EXECUTE format('CREATE POLICY %I ON public.%I AS PERMISSIVE FOR ALL TO %I '
                       'USING ((SELECT public.twin_restricted_record_reader())) WITH CHECK ((SELECT public.twin_restricted_record_reader()))',
                       t || '_owner', t, owner_role);
        EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE public.%I FORCE ROW LEVEL SECURITY', t);
    END LOOP;
    EXECUTE format('GRANT EXECUTE ON FUNCTION public.twin_infrastructure_read(uuid) TO %I', prefix || 'twin_reviewer');
END
$migration$;
