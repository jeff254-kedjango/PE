-- twin 0018 — dwelling privacy enforced by the DATABASE (privacy requirement PRIV-DWL-03; owner decision OD-12,
-- option (b) of the 2026-12-01 packet, restated 2026-12-01: row-level security with FORCE on the dwelling-bearing
-- tables and a reviewer read through an audited SECURITY DEFINER function, the audit row and the read in ONE
-- transaction). The Project Owner's assignment of 2026-12-05 directs that the database-level access gap be resolved
-- ("API filtering / UI hiding is not sufficient"; the policy is not to be weakened and not every credential is to be
-- made privileged). Nothing else is decided here: real dwelling records stay refused (0012's gate is untouched — D-6,
-- the DPIA, is still required to lift it).
--
-- Forward-only; 0001–0017 and their checksums are untouched. No table, column, index, view, trigger or row is added,
-- removed or rewritten. Added: two functions, row-level security (ENABLE + FORCE) and policies on eight tables, and
-- one EXECUTE grant. The role model (ops/db/privileges.py, TWIN) additionally stops granting SELECT on
-- restricted_access_audit to twin_api / twin_reviewer / twin_contributor (apply_grants, after every migration).
--
-- WHO SEES A DWELLING ROW, by role (the policies are an allow-list: a role nobody named sees public rows only):
--   twin_worker        every row, read and write (policy <t>_registrar, USING (true)): registration, matching,
--                      lifecycle and publication run as today; dwelling WRITES stay simulated-only (0012).
--                      A constant-true policy adds no condition to the worker's plans: its spatial joins keep their
--                      GiST index.
--   twin_owner         every row only while the statement runs AS the owner (migrations; the SECURITY DEFINER
--                      function below). Through a VIEW — the twin's views are owned by twin_owner, and PostgreSQL
--                      applies the VIEW OWNER's policies — `current_user` is still the caller, so the owner policy
--                      (twin_restricted_record_reader()) says no to twin_api / twin_reviewer / twin_contributor: FORCE
--                      makes the owner subject to the policies, which is what closes the views (prototype, measured).
--   twin_api, twin_reviewer, twin_contributor, PUBLIC
--                      public rows only (policy <t>_public, FOR SELECT): no dwelling, no restricted relation, no
--                      geometry / attribute / reference / lineage event / ledger entry of one. A reviewer reads a
--                      dwelling ONLY through twin_restricted_read().
--   twin_backup        BYPASSRLS (role model, unchanged): a dump is complete; it holds SELECT only and executes no
--                      SECURITY DEFINER function.
--   superuser          bypasses row security (as for every rule of this schema).
--
-- Relations (the 11 measured in test_database_privilege_boundary.py):
--   asset, asset_registration, asset_hierarchy, asset_geometry_version, attribute_assertion, asset_xref,
--   asset_lineage, wsp_identity_ledger   row-level security here;
--   v_asset_current_geometry, v_attribute_current, and every other view over these tables   closed by FORCE (above);
--   restricted_access_audit   not readable by twin_api / twin_reviewer / twin_contributor any more (role model).
--
-- The reviewer read: twin_restricted_read(wsp_id, section, subject, role, reason, request_id [, valid_at, known_at]).
-- SECURITY DEFINER (owner twin_owner), search_path pinned, EXECUTE for twin_reviewer only. It validates every
-- argument, refuses without a reason, writes ONE restricted_access_audit row and returns the requested section of
-- the ONE named record in the same transaction; anything but a restricted record is refused (except the 'hierarchy'
-- section, which returns the restricted relations of the named asset). It also writes a LOG line to the server log,
-- which a ROLLBACK by the caller does not remove (PostgreSQL has no autonomous transaction: a holder of the
-- twin_reviewer credential who rolls back keeps the data and loses the row — the server log keeps the trace).
--
-- Role names: the policies name the worker and the reviewer with the prefix of the role that runs this migration
-- (ops/db/privileges.py with_prefix): `<prefix>twin_owner` → `<prefix>twin_worker`, `<prefix>twin_reviewer`.

-- ---- 1. who may read a restricted row in full (used by the owner's policies, i.e. through views) ------------------
-- The role that may create an asset — the registrar (twin_worker) and the owner — reads restricted rows; nobody else.
-- Decided from the effective privilege of the CALLER (current_user is the caller also through a view), so it holds
-- for prefixed role models and binds a role nobody thought of to "no".
CREATE FUNCTION twin_restricted_record_reader() RETURNS boolean LANGUAGE sql STABLE PARALLEL SAFE AS $$
    SELECT pg_catalog.has_table_privilege('public.asset'::pg_catalog.regclass, 'INSERT')
$$;

-- ---- 2. row-level security -----------------------------------------------------------------------------------------
DO $migration$
DECLARE
    owner_role text := current_user;
    prefix     text;
    worker     text;
    t          text;
    -- what a row that is NOT restricted looks like, per table (evaluated for the caller; the sub-queries read asset
    -- under its own policy, so a row that hangs on a dwelling is hidden with the dwelling)
    public_row jsonb := jsonb_build_object(
        'asset',                  $$kind <> 'dwelling'$$,
        'asset_registration',     $$access_class = 'public'$$,
        'asset_hierarchy',        $$access_class = 'public'$$,
        'asset_geometry_version', $$EXISTS (SELECT 1 FROM public.asset a WHERE a.asset_uid = asset_geometry_version.asset_uid)$$,
        'attribute_assertion',    $$EXISTS (SELECT 1 FROM public.asset a WHERE a.asset_uid = attribute_assertion.asset_uid)$$,
        'asset_xref',             $$EXISTS (SELECT 1 FROM public.asset a WHERE a.asset_uid = asset_xref.asset_uid)$$,
        'asset_lineage',          $$NOT EXISTS (SELECT 1 FROM unnest(asset_lineage.from_assets || asset_lineage.to_assets) u(uid)
                                                 WHERE NOT EXISTS (SELECT 1 FROM public.asset a WHERE a.asset_uid = u.uid))$$,
        'wsp_identity_ledger',    $$kind <> 'dwelling'$$);
BEGIN
    IF right(owner_role, length('twin_owner')) <> 'twin_owner' THEN
        RAISE EXCEPTION 'twin 0018: run as the twin owner role (SET ROLE <prefix>twin_owner), not as %', owner_role;
    END IF;
    prefix := left(owner_role, length(owner_role) - length('twin_owner'));
    worker := prefix || 'twin_worker';
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = worker) OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = prefix || 'twin_reviewer') THEN
        RAISE EXCEPTION 'twin 0018: roles % and % must exist (provision the role model first)', worker, prefix || 'twin_reviewer';
    END IF;
    FOR t IN SELECT jsonb_object_keys(public_row) LOOP
        EXECUTE format('CREATE POLICY %I ON public.%I AS PERMISSIVE FOR SELECT TO PUBLIC USING (%s)',
                       t || '_public', t, public_row ->> t);
        EXECUTE format('CREATE POLICY %I ON public.%I AS PERMISSIVE FOR ALL TO %I USING (true) WITH CHECK (true)',
                       t || '_registrar', t, worker);
        EXECUTE format('CREATE POLICY %I ON public.%I AS PERMISSIVE FOR ALL TO %I '
                       'USING ((SELECT public.twin_restricted_record_reader())) WITH CHECK ((SELECT public.twin_restricted_record_reader()))',
                       t || '_owner', t, owner_role);
        EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE public.%I FORCE ROW LEVEL SECURITY', t);
    END LOOP;
END
$migration$;

-- ---- 3. the reviewer's audited read --------------------------------------------------------------------------------
CREATE FUNCTION twin_restricted_read(p_wsp_id text, p_section text, p_subject text, p_role text, p_reason text,
                                     p_request_id text, p_valid_at date DEFAULT NULL, p_known_at timestamptz DEFAULT NULL)
RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
DECLARE
    a          public.asset%ROWTYPE;
    v_reason   text := btrim(p_reason, E' \t\r\n');
    v_audit    uuid;
    v_body     jsonb;
    v_succ     jsonb;
BEGIN
    -- every argument is checked before anything is read: no section, no reason, no identity of the reader → nothing
    IF p_section IS NULL OR p_section NOT IN ('asset', 'xrefs', 'observations', 'geometry_versions', 'lineage', 'attributes',
                                              'hierarchy', 'adjudications') THEN
        RAISE EXCEPTION 'twin restricted read: unknown section' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    IF p_reason IS NULL OR length(v_reason) < 3 OR length(p_reason) > 500 THEN
        RAISE EXCEPTION 'twin restricted read: a stated reason is required (3 to 500 characters)' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF p_subject IS NULL OR p_subject !~ '^[[:graph:]]([[:print:]]{0,198}[[:graph:]])?$' THEN
        RAISE EXCEPTION 'twin restricted read: the reader''s subject is required' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF p_role IS NULL OR p_role !~ '^[A-Za-z0-9_.:-]{1,60}$' THEN
        RAISE EXCEPTION 'twin restricted read: the reader''s role is required' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF p_request_id IS NULL OR p_request_id !~ '^[A-Za-z0-9._-]{8,64}$' THEN
        RAISE EXCEPTION 'twin restricted read: a request id is required' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF p_wsp_id IS NULL OR p_wsp_id !~ '^wsp:[a-z_]+:[0-9A-HJKMNP-TV-Z]{26}$' THEN
        RAISE EXCEPTION 'twin restricted read: not a permanent identifier' USING ERRCODE = 'invalid_parameter_value';
    END IF;

    SELECT * INTO a FROM public.asset WHERE wsp_id = p_wsp_id;
    IF NOT FOUND THEN
        RETURN NULL;                                  -- nothing exists, nothing is read, nothing is recorded
    END IF;
    IF a.kind <> 'dwelling' AND p_section <> 'hierarchy' THEN
        -- this path is for restricted records only; anything else is read with the ordinary credential
        RAISE EXCEPTION 'twin restricted read: % is not a restricted record', p_wsp_id USING ERRCODE = 'insufficient_privilege';
    END IF;

    -- the record of the read, BEFORE the read, in the caller's transaction
    INSERT INTO public.restricted_access_audit (subject, role, action, asset_uid, reason, request_id)
    VALUES (p_subject, p_role, p_section || '.read_restricted', a.asset_uid, v_reason, p_request_id)
    RETURNING audit_uid INTO v_audit;
    -- … and a trace that a ROLLBACK does not remove (the server log; never the stated reason)
    RAISE LOG 'twin restricted read: audit_uid=% action=%.read_restricted asset_uid=% subject=% role=% request_id=% session_user=%',
        v_audit, p_section, a.asset_uid, p_subject, p_role, p_request_id, session_user;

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

    RETURN jsonb_build_object('audit_uid', v_audit::text, 'section', p_section,
                              'asset', jsonb_build_object('asset_uid', a.asset_uid::text, 'wsp_id', a.wsp_id, 'kind', a.kind, 'status', a.status),
                              'data', v_body);
END
$fn$;

REVOKE ALL ON FUNCTION twin_restricted_read(text, text, text, text, text, text, date, timestamptz) FROM PUBLIC;
DO $grant$
BEGIN
    EXECUTE format('GRANT EXECUTE ON FUNCTION public.twin_restricted_read(text, text, text, text, text, text, date, timestamptz) TO %I',
                   left(current_user, length(current_user) - length('twin_owner')) || 'twin_reviewer');
END
$grant$;
