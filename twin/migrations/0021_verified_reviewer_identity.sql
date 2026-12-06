-- twin 0021 — the reviewer and the contributor are VERIFIED by the database, not named by the caller (M7 security
-- hardening, 2026-12-06). Forward-only; 0001–0020 and their checksums are untouched.
--
-- The gaps (reproduced on 8fe34b3 by twin/tests/test_verified_reviewer_identity.py):
--   * twin_restricted_read(wsp_id, section, p_subject, p_role, …) (0018) recorded WHATEVER subject and role its
--     caller passed: a holder of the twin_reviewer credential could read a dwelling and attribute the read to another
--     reviewer, or invent a reviewer role; format checks are not authentication;
--   * twin_reviewer held INSERT on restricted_access_audit (0009): it could write audit rows naming anyone;
--   * adjudication_request.reviewer_subject / reviewer_role (0009) and contribution_submission.contributor_subject /
--     contributor_role (0016) were the caller's values: a decision or a contribution could be filed in another
--     account's name by anyone holding the reviewer / contributor credential;
--   * the audit row of a restricted read lived in the reader's transaction: a direct caller who ROLLED BACK kept the
--     data and lost the row (0018's stated residual).
--
-- The rule now:
--   * WHO is asking is the subject of a database-verified assertion (ops/db/assertions.py): the Weespas session
--     authority signs, for the twin API, an RS256 assertion (aud pe-db:twin, pur session, sub, rol = the account's
--     role NOW); pe_auth.establish verifies it in this database (signature, issuer, audience, expiry, and that the
--     twin_reviewer or twin_contributor credential presents it) and binds it to the transaction. twin_verified_session()
--     reads it. No argument of any function and no column value a caller supplies is an identity;
--   * a reviewer is someone the OWNER designated: twin_operator_designation (NEW, migration-only, append-only, EMPTY —
--     no account is designated here; the latest row per subject and capability decides; a withdrawal or an end date
--     ends it), and whose role is a reviewer role (staff / admin, config REVIEWER_ROLES_ALLOWED);
--   * a restricted read is TWO steps: twin_restricted_read_request() records who asks for which section of which
--     record and why (an audit row `<section>.read_requested` and a restricted_read_request row carrying the
--     requesting transaction's id) and must be COMMITTED; twin_restricted_read(request) returns the data only when
--     that request was committed by an earlier transaction (pg_xact_status), is the caller's own, is at most five
--     minutes old, and the reviewer is still designated — and writes the `<section>.read_restricted` audit row in the
--     reading transaction, as 0018 did. A rollback of the read can no longer erase who asked and why;
--   * the reviewer credential loses INSERT on restricted_access_audit (the role model: ops/db/privileges.py TWIN);
--   * adjudication_request and contribution_submission rows must name the verified subject and role, and that subject
--     must be designated for the capability (identity_review / data_contribution). The migration credential (the
--     table owner: fixtures, reviewed corrections) is the only writer not bound by this — it can switch the trigger
--     off anyway;
--   * 0018's twin_restricted_read(text, text, text, text, text, text, date, timestamptz) is DROPPED: it is the
--     spoofable entry point.
--
-- Reference provenance (0020's stated residual): an `independent_reference` label set written before 0020 could carry
-- a FORGED created_by naming the migration credential, indistinguishable from a genuine one. Whether a production
-- database holds such a row is NOT VERIFIED (no production database was available to engineering). Fail closed: every
-- independent_reference label set that exists when this migration runs is recorded in match_label_set_legacy
-- (migration-only, append-only) and reads `runtime_declared_unverified` — never `real_reference` — until a reviewed
-- migration attests it. Sets recorded after this migration pass 0020's database-stamped rule.
--
-- Requires the database assertion verifier (schema pe_auth), installed by `python -m PE.ops.db provision --service
-- twin` with the provisioning credential. Run as <prefix>twin_owner.

DO $check$
BEGIN
    IF to_regprocedure('pe_auth.version()') IS NULL OR pe_auth.version() <> 1 THEN
        RAISE EXCEPTION 'twin 0021: the database assertion verifier (schema pe_auth, version 1) is not installed — provision the role model first (python -m PE.ops.db provision --service twin)';
    END IF;
    IF right(current_user, length('twin_owner')) <> 'twin_owner' THEN
        RAISE EXCEPTION 'twin 0021: run as the twin owner role (SET ROLE <prefix>twin_owner), not as %', current_user;
    END IF;
END
$check$;

-- ---- 1. Owner designations of reviewers and contributors (EMPTY: nobody is designated here) --------------------------
CREATE TABLE twin_operator_designation (
    designation_uid    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    subject            text NOT NULL CHECK (subject ~ '^[[:graph:]]{1,255}$'),       -- a Weespas subject id, never a name
    capability         text NOT NULL CHECK (capability IN ('identity_review', 'data_contribution')),
    action             text NOT NULL CHECK (action IN ('designate', 'withdraw')),
    valid_until        timestamptz,
    designated_by      text NOT NULL CHECK (length(btrim(designated_by)) >= 3),     -- the Owner's name for the decision
    approval_reference text NOT NULL CHECK (length(btrim(approval_reference)) >= 3),
    recorded_at        timestamptz NOT NULL DEFAULT clock_timestamp(),
    recorded_by        text NOT NULL DEFAULT session_user,
    CHECK (action = 'designate' OR valid_until IS NULL)
);
CREATE INDEX ix_twin_operator_designation_subject ON twin_operator_designation (subject, capability, recorded_at DESC);
COMMENT ON TABLE twin_operator_designation IS
    'Owner designations of identity reviewers and data contributors (M7). Migration-only, append-only. Empty = nobody. '
    'The latest row per subject and capability decides; a withdrawal or a passed valid_until ends a designation.';
CREATE FUNCTION twin_operator_designation_stamp() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.recorded_at := clock_timestamp();
    NEW.recorded_by := session_user;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_twin_operator_designation_stamp BEFORE INSERT ON twin_operator_designation
    FOR EACH ROW EXECUTE FUNCTION twin_operator_designation_stamp();
CREATE TRIGGER trg_twin_operator_designation_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON twin_operator_designation
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();

CREATE FUNCTION twin_designation_in_force(p_subject text, p_capability text) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT coalesce((SELECT d.action = 'designate' AND (d.valid_until IS NULL OR d.valid_until > statement_timestamp())
                       FROM twin_operator_designation d
                      WHERE d.subject = p_subject AND d.capability = p_capability
                      ORDER BY d.recorded_at DESC, d.designation_uid DESC LIMIT 1), false)
$$;

-- ---- 2. the verified caller ---------------------------------------------------------------------------------------------
-- The claims of the assertion bound to THIS transaction for the twin database (purpose `session`), or NULL. The subject
-- and role are the session authority's; the presenting credential was checked by pe_auth.establish.
CREATE FUNCTION twin_verified_session() RETURNS jsonb LANGUAGE sql STABLE AS $$
    SELECT c FROM (SELECT pe_auth.claims('pe-db:twin') AS c) x
     WHERE c ->> 'pur' = 'session'
       AND (c ->> 'sub') ~ '^[[:graph:]]{1,200}$'
       AND (c ->> 'rol') ~ '^[A-Za-z0-9_.:-]{1,60}$'
$$;

-- ---- 3. reads of restricted records: a committed request, then the read ------------------------------------------------
CREATE TABLE restricted_read_request (
    request_uid  uuid PRIMARY KEY,                     -- = the audit_uid of its `<section>.read_requested` row
    subject      text NOT NULL,
    role         text NOT NULL,
    section      text NOT NULL,
    asset_uid    uuid NOT NULL REFERENCES asset,
    reason       text NOT NULL,
    request_id   text NOT NULL,
    xact         xid8 NOT NULL,                        -- the requesting transaction: it must have COMMITTED
    requested_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at   timestamptz NOT NULL
);
CREATE INDEX ix_restricted_read_request_subject ON restricted_read_request (subject, requested_at);
CREATE TRIGGER trg_restricted_read_request_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON restricted_read_request
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();

-- the caller's verified reviewer identity, or an exception (shared by the two functions below)
CREATE FUNCTION twin_verified_reviewer() RETURNS jsonb LANGUAGE plpgsql STABLE AS $$
DECLARE
    c jsonb := twin_verified_session();
BEGIN
    IF c IS NULL THEN
        RAISE EXCEPTION 'twin restricted read: no verified reviewer session (the caller presented no valid database assertion)'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NOT (c ->> 'rol') = ANY (ARRAY['staff', 'admin']) THEN
        RAISE EXCEPTION 'twin restricted read: role % is not a reviewer role', c ->> 'rol' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NOT twin_designation_in_force(c ->> 'sub', 'identity_review') THEN
        RAISE EXCEPTION 'twin restricted read: the account is not a designated identity reviewer (or no longer is)'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN c;
END $$;

-- The section of a restricted record (0018's bodies, verbatim). Plain (invoker) function: called from the SECURITY
-- DEFINER functions below it runs as the owner; no runtime role may EXECUTE it, and as an invoker it would be under
-- row-level security anyway.
CREATE FUNCTION twin_restricted_section(p_asset_uid uuid, p_section text, p_valid_at date, p_known_at timestamptz)
RETURNS jsonb LANGUAGE plpgsql STABLE SET search_path = pg_catalog, public, pg_temp AS $fn$
DECLARE
    a          public.asset%ROWTYPE;
    v_body     jsonb;
    v_succ     jsonb;
BEGIN
    SELECT * INTO a FROM public.asset WHERE asset_uid = p_asset_uid;
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;
    IF p_section IN ('asset', 'lineage') THEN
        WITH RECURSIVE nxt AS (
            SELECT unnest(l.to_assets) AS uid, l.event_type, 1 AS depth FROM public.asset_lineage l
             WHERE a.asset_uid = ANY (l.from_assets) AND l.event_type IN ('split', 'merge', 'replaced_by', 'duplicate_correction')
            UNION
            SELECT unnest(l.to_assets), l.event_type, n.depth + 1 FROM public.asset_lineage l JOIN nxt n ON n.uid = ANY (l.from_assets)
             WHERE l.event_type IN ('split', 'merge', 'replaced_by', 'duplicate_correction') AND n.depth < 20)
        SELECT coalesce(jsonb_agg(jsonb_build_object('wsp_id', x.wsp_id, 'status', x.status, 'via', x.event_type, 'depth', x.depth)
                                  ORDER BY x.depth, x.wsp_id), '[]')
          INTO v_succ
          FROM (SELECT DISTINCT s.wsp_id, s.status, n.event_type, n.depth FROM nxt n JOIN public.asset s ON s.asset_uid = n.uid
                 WHERE s.asset_uid <> a.asset_uid) x;
    END IF;

    IF p_section = 'asset' THEN
        SELECT jsonb_build_object(
                   'asset_uid', s.asset_uid::text, 'wsp_id', s.wsp_id, 'kind', s.kind, 'status', s.status,
                   'origin_class', s.origin_class::text, 'created_at', s.created_at, 'valid_from', s.valid_from, 'valid_to', s.valid_to,
                   'issued_at', l.issued_at, 'geometry_version', v.version, 'geometry', ST_AsGeoJSON(v.geom, 7)::jsonb,
                   'provenance', CASE WHEN pr.provenance_uid IS NULL THEN NULL ELSE jsonb_build_object(
                       'provenance_uid', pr.provenance_uid, 'source_id', pr.source_id, 'layer', pr.layer, 'origin_class', pr.origin_class,
                       'rests_on_simulation', pr.rests_on_simulation, 'review_state', pr.review_state, 'method', pr.method) END,
                   'open_source_references', (SELECT count(*) FROM public.asset_xref x WHERE x.asset_uid = s.asset_uid AND x.valid_to IS NULL),
                   'geometry_versions', (SELECT count(*) FROM public.asset_geometry_version g WHERE g.asset_uid = s.asset_uid),
                   'lineage_events', (SELECT count(*) FROM public.asset_lineage e WHERE s.asset_uid = ANY (e.from_assets || e.to_assets)),
                   'admission', (SELECT to_jsonb(ad) - 'asset_uid' - 'decision_uid' - 'evidence' - 'geometry_provenance_uid'
                                   FROM public.v_identity_admission ad WHERE ad.asset_uid = s.asset_uid),
                   'successors', v_succ)
          INTO v_body
          FROM public.asset s
          LEFT JOIN public.wsp_identity_ledger l ON l.wsp_id = s.wsp_id
          LEFT JOIN public.asset_geometry_version v ON v.asset_uid = s.asset_uid AND v.superseded_at IS NULL
          LEFT JOIN public.provenance pr ON pr.provenance_uid = v.provenance_uid
         WHERE s.asset_uid = a.asset_uid;

    ELSIF p_section = 'xrefs' THEN
        SELECT coalesce(jsonb_agg(jsonb_build_object(
                   'source_id', x.source_id, 'external_id', x.external_id, 'source_version', x.source_version,
                   'match_method', x.match_method, 'match_confidence', x.match_confidence, 'review_state', x.review_state,
                   'valid_from', x.valid_from, 'valid_to', x.valid_to, 'open', x.valid_to IS NULL,
                   'source_native_id', r.source_native_id, 'source_name', ds.name, 'licence_verified', ds.licence_verified,
                   '_k', to_char(x.valid_from AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US'))
                   ORDER BY x.source_id, x.external_id, x.valid_from), '[]')
          INTO v_body
          FROM (SELECT * FROM public.asset_xref WHERE asset_uid = a.asset_uid ORDER BY source_id, external_id, valid_from LIMIT 1000) x
          JOIN public.data_source ds ON ds.source_id = x.source_id
          LEFT JOIN public.source_record r ON r.source_record_key = x.external_id;

    ELSIF p_section = 'observations' THEN
        SELECT coalesce(jsonb_agg(o ORDER BY o.generation_id, o.subject_ref, o.quantity, o.observation_uid), '[]')
          INTO v_body
          FROM (SELECT o.observation_uid::text AS observation_uid, o.subject_ref, g.external_generation_id AS generation_id, o.quantity,
                       o.value, o.value_text, o.unit, o.uncertainty, o.uncertainty_kind, o.observed_at,
                       lower(o.observed_range) AS observed_from, upper(o.observed_range) AS observed_to,
                       o.origin_class::text AS origin_class, o.method, o.provenance_uid::text AS provenance_uid,
                       x.match_method AS reference_match_method, x.review_state AS reference_review_state
                  FROM public.asset_xref x
                  JOIN public.observation o ON o.subject_ref = x.external_id
                  JOIN public.provenance p ON p.provenance_uid = o.provenance_uid
                  JOIN public.dataset_generation g ON g.generation_uid = p.generation_uid
                 WHERE x.asset_uid = a.asset_uid AND x.source_id = 'insar.building_id' AND x.valid_to IS NULL
                   AND g.source_system = 'insar' AND g.external_generation_id = x.source_version
                   AND NOT EXISTS (SELECT 1 FROM public.observation n WHERE n.supersedes_observation_uid = o.observation_uid)
                 ORDER BY g.external_generation_id, o.subject_ref, o.quantity, o.observation_uid LIMIT 1001) o;

    ELSIF p_section = 'geometry_versions' THEN
        SELECT coalesce(jsonb_agg(gv ORDER BY gv.version), '[]')
          INTO v_body
          FROM (SELECT v.version, ST_AsGeoJSON(v.geom, 7)::jsonb AS geometry, encode(sha256(ST_AsEWKB(v.geom)), 'hex') AS geometry_sha256,
                       v.valid_from, v.valid_to, v.recorded_at, v.superseded_at, v.superseded_at IS NULL AS current,
                       CASE WHEN pr.provenance_uid IS NULL THEN NULL ELSE jsonb_build_object(
                           'provenance_uid', pr.provenance_uid, 'source_id', pr.source_id, 'layer', pr.layer, 'origin_class', pr.origin_class,
                           'rests_on_simulation', pr.rests_on_simulation, 'review_state', pr.review_state, 'method', pr.method) END AS provenance,
                       ST_Area(v.geom::geography) AS area_m2
                  FROM public.asset_geometry_version v LEFT JOIN public.provenance pr ON pr.provenance_uid = v.provenance_uid
                 WHERE v.asset_uid = a.asset_uid ORDER BY v.version DESC LIMIT 500) gv;

    ELSIF p_section = 'lineage' THEN
        SELECT jsonb_build_object('events', coalesce(jsonb_agg(e ORDER BY e.recorded_at, e.event_seq), '[]'), 'successors', v_succ,
                                  'status', a.status)
          INTO v_body
          FROM (SELECT l.event_uid::text AS event_uid, l.event_type, l.change_class, l.effective_date, l.recorded_at, l.actor_subject,
                       l.adjudication_request_uid::text AS adjudication_request_uid, l.evidence_ref, l.event_seq,
                       ARRAY(SELECT s.wsp_id FROM public.asset s WHERE s.asset_uid = ANY (l.from_assets) ORDER BY 1) AS "from",
                       ARRAY(SELECT s.wsp_id FROM public.asset s WHERE s.asset_uid = ANY (l.to_assets) ORDER BY 1) AS "to"
                  FROM public.asset_lineage l WHERE a.asset_uid = ANY (l.from_assets || l.to_assets)
                 ORDER BY l.recorded_at DESC, l.event_seq DESC LIMIT 500) e;

    ELSIF p_section = 'attributes' THEN
        SELECT coalesce(jsonb_agg(c ORDER BY c.attribute), '[]')
          INTO v_body
          FROM (SELECT c.attribute, c.value, c.unit, c.confidence, c.evidence_state, c.origin_class::text AS origin_class,
                       c.tier AS precedence_tier, c.has_conflict, c.live_assertions, c.valid_from, c.valid_to, c.recorded_at,
                       pr.source_id, pr.review_state AS provenance_review_state, pr.rests_on_simulation
                  FROM public.v_attribute_current c LEFT JOIN public.provenance pr ON pr.provenance_uid = c.provenance_uid
                 WHERE c.asset_uid = a.asset_uid ORDER BY c.attribute LIMIT 500) c;

    ELSIF p_section = 'hierarchy' THEN
        SELECT jsonb_build_object(
                   'parents', coalesce((SELECT jsonb_agg(r ORDER BY r.relation, r.child_wsp_id, r.recorded_at) FROM (
                       SELECT h.relation_uid::text AS relation_uid, h.relation, h.access_class, p.wsp_id AS parent_wsp_id, p.kind AS parent_kind,
                              c.wsp_id AS child_wsp_id, c.kind AS child_kind, c.status AS child_status, h.valid_from, h.valid_to,
                              h.recorded_at, h.superseded_at, h.basis, h.provenance_uid::text AS provenance_uid,
                              pr.review_state AS provenance_review_state, pr.rests_on_simulation
                         FROM public.asset_hierarchy h JOIN public.asset p ON p.asset_uid = h.parent_uid
                         JOIN public.asset c ON c.asset_uid = h.child_uid JOIN public.provenance pr ON pr.provenance_uid = h.provenance_uid
                        WHERE h.child_uid = a.asset_uid
                          AND (p_valid_at IS NULL OR ((h.valid_from IS NULL OR h.valid_from <= p_valid_at)
                                                      AND (h.valid_to IS NULL OR h.valid_to > p_valid_at)))
                          AND h.recorded_at <= coalesce(p_known_at, 'infinity')
                          AND (h.superseded_at IS NULL OR h.superseded_at > coalesce(p_known_at, now()))
                        ORDER BY h.relation, c.wsp_id, h.recorded_at LIMIT 500) r), '[]'),
                   'children', coalesce((SELECT jsonb_agg(r ORDER BY r.relation, r.child_wsp_id, r.recorded_at) FROM (
                       SELECT h.relation_uid::text AS relation_uid, h.relation, h.access_class, p.wsp_id AS parent_wsp_id, p.kind AS parent_kind,
                              c.wsp_id AS child_wsp_id, c.kind AS child_kind, c.status AS child_status, h.valid_from, h.valid_to,
                              h.recorded_at, h.superseded_at, h.basis, h.provenance_uid::text AS provenance_uid,
                              pr.review_state AS provenance_review_state, pr.rests_on_simulation
                         FROM public.asset_hierarchy h JOIN public.asset p ON p.asset_uid = h.parent_uid
                         JOIN public.asset c ON c.asset_uid = h.child_uid JOIN public.provenance pr ON pr.provenance_uid = h.provenance_uid
                        WHERE h.parent_uid = a.asset_uid
                          AND (p_valid_at IS NULL OR ((h.valid_from IS NULL OR h.valid_from <= p_valid_at)
                                                      AND (h.valid_to IS NULL OR h.valid_to > p_valid_at)))
                          AND h.recorded_at <= coalesce(p_known_at, 'infinity')
                          AND (h.superseded_at IS NULL OR h.superseded_at > coalesce(p_known_at, now()))
                        ORDER BY h.relation, c.wsp_id, h.recorded_at LIMIT 500) r), '[]'))
          INTO v_body;

    ELSE  -- 'adjudications': every request about the asset with its decision, newest 100, oldest first
        SELECT coalesce(jsonb_agg(q ORDER BY q.submitted_at, q.request_uid), '[]')
          INTO v_body
          FROM (SELECT q.request_uid::text AS request_uid, q.proposal_uid::text AS proposal_uid, q.outcome, q.merge_kind, q.reason,
                       q.reviewer_subject, q.reviewer_role, q.submitted_at, coalesce(d.status, 'pending') AS status, d.refusal, d.decided_at,
                       d.adjudication_uid::text AS adjudication_uid, q.evidence_fingerprint, d.after_state -> 'effects' AS effects
                  FROM public.adjudication_request q JOIN public.match_proposal p ON p.proposal_uid = q.proposal_uid
                  LEFT JOIN public.identity_adjudication d ON d.request_uid = q.request_uid
                 WHERE a.asset_uid IN (p.a_asset_uid, p.b_asset_uid) OR a.asset_uid = ANY (coalesce(d.affected_assets, '{}'))
                 ORDER BY q.submitted_at DESC, q.request_uid DESC LIMIT 100) q;
    END IF;

    RETURN v_body;
END
$fn$;
REVOKE ALL ON FUNCTION twin_restricted_section(uuid, text, date, timestamptz) FROM PUBLIC;

CREATE FUNCTION twin_restricted_read_request(p_wsp_id text, p_section text, p_reason text, p_request_id text)
RETURNS uuid LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
DECLARE
    c          jsonb;
    a          public.asset%ROWTYPE;
    v_reason   text := btrim(p_reason, E' \t\r\n');
    v_audit    uuid;
BEGIN
    IF p_section IS NULL OR p_section NOT IN ('asset', 'xrefs', 'observations', 'geometry_versions', 'lineage', 'attributes',
                                              'hierarchy', 'adjudications') THEN
        RAISE EXCEPTION 'twin restricted read: unknown section' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    IF p_reason IS NULL OR length(v_reason) < 3 OR length(p_reason) > 500 THEN
        RAISE EXCEPTION 'twin restricted read: a stated reason is required (3 to 500 characters)' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF p_request_id IS NULL OR p_request_id !~ '^[A-Za-z0-9._-]{8,64}$' THEN
        RAISE EXCEPTION 'twin restricted read: a request id is required' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF p_wsp_id IS NULL OR p_wsp_id !~ '^wsp:[a-z_]+:[0-9A-HJKMNP-TV-Z]{26}$' THEN
        RAISE EXCEPTION 'twin restricted read: not a permanent identifier' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    c := twin_verified_reviewer();               -- who asks: the verified, designated reviewer — never an argument

    SELECT * INTO a FROM public.asset WHERE wsp_id = p_wsp_id;
    IF NOT FOUND THEN
        RETURN NULL;                                  -- nothing exists, nothing is read, nothing is recorded
    END IF;
    IF a.kind <> 'dwelling' AND p_section <> 'hierarchy' THEN
        RAISE EXCEPTION 'twin restricted read: % is not a restricted record', p_wsp_id USING ERRCODE = 'insufficient_privilege';
    END IF;

    INSERT INTO public.restricted_access_audit (subject, role, action, asset_uid, reason, request_id)
    VALUES (c ->> 'sub', c ->> 'rol', p_section || '.read_requested', a.asset_uid, v_reason, p_request_id)
    RETURNING audit_uid INTO v_audit;
    INSERT INTO public.restricted_read_request (request_uid, subject, role, section, asset_uid, reason, request_id, xact, expires_at)
    VALUES (v_audit, c ->> 'sub', c ->> 'rol', p_section, a.asset_uid, v_reason, p_request_id, pg_current_xact_id(),
            clock_timestamp() + interval '5 minutes');
    RAISE LOG 'twin restricted read requested: audit_uid=% action=%.read_requested asset_uid=% subject=% role=% request_id=% session_user=%',
        v_audit, p_section, a.asset_uid, c ->> 'sub', c ->> 'rol', p_request_id, session_user;
    RETURN v_audit;
END
$fn$;

CREATE FUNCTION twin_restricted_read(p_request uuid, p_valid_at date DEFAULT NULL, p_known_at timestamptz DEFAULT NULL)
RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
DECLARE
    c          jsonb;
    r          public.restricted_read_request%ROWTYPE;
    a          public.asset%ROWTYPE;
    v_audit    uuid;
BEGIN
    c := twin_verified_reviewer();
    SELECT * INTO r FROM public.restricted_read_request WHERE request_uid = p_request;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'twin restricted read: no such request' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF r.subject IS DISTINCT FROM c ->> 'sub' THEN
        RAISE EXCEPTION 'twin restricted read: the request was filed by another reviewer' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF pg_xact_status(r.xact) IS DISTINCT FROM 'committed' THEN
        RAISE EXCEPTION 'twin restricted read: the request must be committed before the record is read' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF r.expires_at <= clock_timestamp() THEN
        RAISE EXCEPTION 'twin restricted read: the request has expired — file a new one' USING ERRCODE = 'insufficient_privilege';
    END IF;
    SELECT * INTO a FROM public.asset WHERE asset_uid = r.asset_uid;

    INSERT INTO public.restricted_access_audit (subject, role, action, asset_uid, reason, request_id)
    VALUES (c ->> 'sub', c ->> 'rol', r.section || '.read_restricted', r.asset_uid, r.reason, r.request_id)
    RETURNING audit_uid INTO v_audit;
    RAISE LOG 'twin restricted read: audit_uid=% request=% action=%.read_restricted asset_uid=% subject=% role=% request_id=% session_user=%',
        v_audit, r.request_uid, r.section, r.asset_uid, c ->> 'sub', c ->> 'rol', r.request_id, session_user;
    RETURN jsonb_build_object('audit_uid', v_audit::text, 'request_uid', r.request_uid::text, 'section', r.section,
                              'asset', jsonb_build_object('asset_uid', a.asset_uid::text, 'wsp_id', a.wsp_id, 'kind', a.kind, 'status', a.status),
                              'data', twin_restricted_section(r.asset_uid, r.section, p_valid_at, p_known_at));
END
$fn$;

DROP FUNCTION twin_restricted_read(text, text, text, text, text, text, date, timestamptz);
REVOKE ALL ON FUNCTION twin_restricted_read_request(text, text, text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION twin_restricted_read(uuid, date, timestamptz) FROM PUBLIC;
DO $grant$
DECLARE
    prefix text := left(current_user, length(current_user) - length('twin_owner'));
BEGIN
    EXECUTE format('GRANT EXECUTE ON FUNCTION public.twin_restricted_read_request(text, text, text, text) TO %I', prefix || 'twin_reviewer');
    EXECUTE format('GRANT EXECUTE ON FUNCTION public.twin_restricted_read(uuid, date, timestamptz) TO %I', prefix || 'twin_reviewer');
    -- the audit trail is written by the functions above only (the role model stops granting it as well)
    EXECUTE format('REVOKE INSERT ON public.restricted_access_audit FROM %I', prefix || 'twin_reviewer');
END
$grant$;

-- ---- 4. a decision and a contribution name the verified caller ----------------------------------------------------------
CREATE FUNCTION twin_verified_filer_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    c   jsonb;
    cap text := TG_ARGV[0];
    who text;
    rol text;
BEGIN
    IF pg_has_role(session_user, (SELECT relowner FROM pg_class WHERE oid = TG_RELID), 'MEMBER') THEN
        RETURN NEW;                               -- the migration credential (fixtures, reviewed corrections)
    END IF;
    IF TG_TABLE_NAME = 'adjudication_request' THEN
        who := NEW.reviewer_subject; rol := NEW.reviewer_role;
    ELSE
        who := NEW.contributor_subject; rol := NEW.contributor_role;
    END IF;
    c := twin_verified_session();
    IF c IS NULL THEN
        RAISE EXCEPTION 'twin %: no verified session (the caller presented no valid database assertion)', TG_TABLE_NAME
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF who IS DISTINCT FROM c ->> 'sub' OR rol IS DISTINCT FROM c ->> 'rol' THEN
        RAISE EXCEPTION 'twin %: the row names another account or role than the verified caller', TG_TABLE_NAME
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF cap = 'identity_review' AND NOT (c ->> 'rol') = ANY (ARRAY['staff', 'admin']) THEN
        RAISE EXCEPTION 'twin %: role % is not a reviewer role', TG_TABLE_NAME, c ->> 'rol' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NOT twin_designation_in_force(c ->> 'sub', cap) THEN
        RAISE EXCEPTION 'twin %: the account is not designated for %', TG_TABLE_NAME, cap USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_adjudication_request_verified_reviewer BEFORE INSERT ON adjudication_request
    FOR EACH ROW EXECUTE FUNCTION twin_verified_filer_check('identity_review');
CREATE TRIGGER trg_contribution_submission_verified_contributor BEFORE INSERT ON contribution_submission
    FOR EACH ROW EXECUTE FUNCTION twin_verified_filer_check('data_contribution');

-- ---- 5. legacy independent references (0020's residual): fail closed --------------------------------------------------
CREATE TABLE match_label_set_legacy (
    label_set_id text PRIMARY KEY REFERENCES match_label_set,
    recorded_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
    reason       text NOT NULL
);
CREATE TRIGGER trg_match_label_set_legacy_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON match_label_set_legacy
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
INSERT INTO match_label_set_legacy (label_set_id, reason)
SELECT s.label_set_id, 'independent_reference recorded before twin 0021: its created_by / created_at were caller-settable before 0020, so its provenance cannot be verified'
  FROM match_label_set s WHERE s.reference_class = 'independent_reference';

CREATE OR REPLACE FUNCTION twin_match_label_set_evidence_class(p_label_set_id text) RETURNS text LANGUAGE sql STABLE AS $$
    SELECT CASE
             WHEN s.reference_class = 'artificial_test_fixture' THEN 'synthetic_fixture'
             WHEN s.reference_class = 'contributor_declared'
                  OR EXISTS (SELECT 1 FROM contribution_dataset_version v WHERE v.label_set_id = s.label_set_id)
                  THEN 'contributor_declared_unverified'
             WHEN s.reference_class = 'review_queue' THEN 'review_queue_not_independent'
             WHEN s.reference_class = 'independent_reference'
                  AND NOT EXISTS (SELECT 1 FROM match_label_set_legacy l WHERE l.label_set_id = s.label_set_id)
                  AND twin_label_set_trusted_writer(s.created_by)
                  THEN 'real_reference'
             WHEN s.reference_class = 'independent_reference' THEN 'runtime_declared_unverified'
           END
      FROM match_label_set s WHERE s.label_set_id = p_label_set_id
$$;

-- a production configuration must not already operate on what is no longer a real reference (as 0020)
DO $$
DECLARE
    bad text;
BEGIN
    SELECT string_agg(o.method_id || ' ' || left(o.config_sha256, 12) || ' (label set ' || e.label_set_id || ')', ', ')
      INTO bad
      FROM v_match_config_operating o
      JOIN match_config_promotion p ON p.promotion_seq = o.promotion_seq
      JOIN match_evaluation e ON e.evaluation_uid = p.evaluation_uid
     WHERE o.scope = 'production' AND twin_match_label_set_evidence_class(e.label_set_id) IS DISTINCT FROM 'real_reference';
    IF bad IS NOT NULL THEN
        RAISE EXCEPTION 'twin 0021: a production matcher configuration operates on an evaluation that is not an independent real-world reference: %. Roll it back (twin.identity.evaluation.rollback) before upgrading.', bad;
    END IF;
END $$;
