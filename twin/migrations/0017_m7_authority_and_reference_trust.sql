-- twin 0017 — M7 integrated hardening: two trust boundaries that 0015 and 0016 left open.
-- Forward-only; 0001–0016 and their checksums are untouched. No table, column, index or row of an earlier migration is
-- removed or rewritten. Three functions of earlier migrations are re-defined (CREATE OR REPLACE; their triggers stay):
-- twin_match_measurement_check and twin_match_config_promotion_check (0015), twin_contribution_dataset_version_check
-- (0016). One view is extended at its end (v_contribution_label_set, 0016). Two CHECK constraints gain one value each.
--
-- NO OWNER DECISION IS TAKEN HERE. Both parts are interim, fail-closed boundaries:
--
-- A. Destructive identity operations (OD-6, OD-16 — OPEN).
--    Until 2026-12-04 a split and a physical merge were refused in production "for want of a reviewer admission
--    policy" — the safe default the owner decision register records for OD-6. Migration 0015 installed
--    `owner.d-1.reviewer/1` (D-2 sends ambiguous and conflicting cases to adjudication), which removed that refusal
--    as a side effect: one reviewer's decision could END permanent building identities and mint successors, although
--    who may record a split or a physical merge, and whether a second person must confirm, is not decided.
--    This migration restores the refusal as a rule of its own, independent of the admission policies:
--      * identity_operation_authority   migration-only reference data, like identity_policy: an authority for an
--                                       operation and a scope exists only as a row written by a reviewed migration
--                                       that carries the Owner's approval reference. NO ROW IS INSTALLED.
--      * trg_asset_lineage_operation_authority   the database refuses a 'split' or a 'merge' lineage event without an
--                                       authority in force for the scope of the identities it ends. An identity
--                                       cannot become 'split' or 'merged' without that event (0007:
--                                       twin_asset_status_lineage), so the rule binds every caller: the worker that
--                                       applies a reviewer's request, the lifecycle functions, the CLI, direct SQL.
--    NOT gated (examined one by one; see docs 12 §15):
--      * same / different / not_a_building on a candidate, automatic matching, reversal of a match, registration —
--        the ordinary D-1 / D-2 functions; none ends an identity;
--      * retirement of an incorrect footprint (D-1: "incorrect footprints can be removed from active use through the
--        identity lifecycle while preserving identity history and audit records") — approved, reversible (reinstate),
--        nothing is erased;
--      * duplicate correction (two identifiers of ONE unchanged building) — an administrative correction that the
--        register never listed among the refused outcomes; it creates no identity.
--    Whether a retirement or a duplicate correction needs a second person is part of OD-16 and stays OPEN; this
--    migration neither adds nor removes a control there.
--    An authority row does not, by itself, implement whatever the Owner decides (for instance a two-person rule):
--    the migration that installs a row installs the controls that decision requires with it.
--
-- B. Contributed reference labels (M7 CSV contribution; D-3 — DEFERRED; ADC-11).
--    0016 stored a contributed label set with the reference class its CONTRIBUTOR declared. A contributor who wrote
--    `reference_class = independent_reference` (plus an independence statement of their own) thereby produced a label
--    set that the measurement trigger (0015) accepted as `real_reference` evidence and that the promotion trigger
--    accepted as the basis of a PRODUCTION promotion of a matcher configuration. A declaration is not a verification.
--      * match_label_set.reference_class gains `contributor_declared`: labels whose independence is what the
--        contributor says, verified by nobody. The contribution path writes real-evidence label sets with this class,
--        whatever was declared; the declaration is preserved (contribution_submission.declaration, sampling_design).
--      * twin_match_label_set_evidence_class()   what a label set IS evidence of. A set registered by the contribution
--        path is `contributor_declared_unverified` (or `synthetic_fixture`) WHATEVER its stored class says — so a set
--        registered before this migration, or by any later path that writes the column differently, is not
--        `real_reference` either. No verification record exists: there is no way to make it one (an Owner decision).
--      * the measurement and promotion triggers use that function; the dataset-version trigger refuses a contributed
--        label set stored as `independent_reference` or `review_queue`.
--      * v_contribution_label_set gains `declared_reference_class` and `reference_authority`.
--
-- Nothing is installed: no authority, no label, no verification.

-- =====================================================================================================================
-- A. Authority for destructive identity operations
-- =====================================================================================================================
CREATE TABLE identity_operation_authority (
    operation         text NOT NULL CHECK (operation IN ('split', 'physical_merge')),
    scope             text NOT NULL CHECK (scope IN ('production', 'test_fixture')),
    authority_version integer NOT NULL CHECK (authority_version >= 1),
    -- what was decided, in words: who may record the operation and under which controls (the Owner's text)
    conditions        text NOT NULL CHECK (length(btrim(conditions)) >= 10),
    approval_ref      text NOT NULL CHECK (approval_ref <> ''),
    approved_at       timestamptz NOT NULL,
    effective_from    timestamptz NOT NULL,
    withdrawn_at      timestamptz,
    recorded_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
    recorded_by       text NOT NULL DEFAULT session_user,
    PRIMARY KEY (operation, scope, authority_version),
    CHECK (withdrawn_at IS NULL OR withdrawn_at >= effective_from)
);
COMMENT ON TABLE identity_operation_authority IS
    'Owner authority for destructive identity operations (split, physical merge). Migration-only. Empty = refused '
    '(OD-6 / OD-16 open). A row is installed together with the controls the decision requires.';

CREATE FUNCTION twin_identity_operation_authorised(p_operation text, p_scope text) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (SELECT 1 FROM identity_operation_authority a
                    WHERE a.operation = p_operation AND a.scope = p_scope AND a.effective_from <= now()
                      AND (a.withdrawn_at IS NULL OR a.withdrawn_at > now()))
$$;

-- The scope of an operation on these identities: 'test_fixture' only when EVERY one of them was admitted from an
-- artificial fixture run. Anything else — real evidence, an asset outside the registry, no asset at all — is
-- 'production': the stricter reading.
CREATE FUNCTION twin_identity_operation_scope(p_assets uuid[]) RETURNS text LANGUAGE sql STABLE AS $$
    SELECT CASE WHEN coalesce(cardinality(p_assets), 0) >= 1 AND NOT EXISTS (
                    SELECT 1 FROM unnest(p_assets) u(uid)
                     WHERE NOT EXISTS (SELECT 1 FROM identity_admission a JOIN m4_run r ON r.run_no = a.run_no
                                        WHERE a.asset_uid = u.uid AND r.evidence_class = 'artificial_test_fixture'))
                THEN 'test_fixture' ELSE 'production' END
$$;

CREATE FUNCTION twin_asset_lineage_operation_authority() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    op  text := CASE NEW.event_type WHEN 'split' THEN 'split' ELSE 'physical_merge' END;
    scp text;
BEGIN
    scp := twin_identity_operation_scope(NEW.from_assets);
    IF NOT twin_identity_operation_authorised(op, scp) THEN
        RAISE EXCEPTION 'twin identity: a % of building identities is not authorised for % evidence — who may record one and whether a second person must confirm are open Owner decisions (OD-6, OD-16); nothing was changed',
            replace(op, '_', ' '), scp USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_asset_lineage_operation_authority BEFORE INSERT ON asset_lineage
    FOR EACH ROW WHEN (NEW.event_type IN ('split', 'merge'))
    EXECUTE FUNCTION twin_asset_lineage_operation_authority();

CREATE TRIGGER trg_identity_operation_authority_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON identity_operation_authority
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();

-- =====================================================================================================================
-- B. Contributed reference labels are not an independent reference
-- =====================================================================================================================
ALTER TABLE match_label_set DROP CONSTRAINT match_label_set_reference_class_check;
ALTER TABLE match_label_set ADD CONSTRAINT match_label_set_reference_class_check
    CHECK (reference_class IN ('independent_reference', 'review_queue', 'artificial_test_fixture', 'contributor_declared'));

ALTER TABLE match_calibration DROP CONSTRAINT match_calibration_evidence_class_check;
ALTER TABLE match_calibration ADD CONSTRAINT match_calibration_evidence_class_check
    CHECK (evidence_class IN ('synthetic_fixture', 'review_queue_not_independent', 'real_reference',
                              'contributor_declared_unverified'));
ALTER TABLE match_evaluation DROP CONSTRAINT match_evaluation_evidence_class_check;
ALTER TABLE match_evaluation ADD CONSTRAINT match_evaluation_evidence_class_check
    CHECK (evidence_class IN ('synthetic_fixture', 'review_queue_not_independent', 'real_reference',
                              'contributor_declared_unverified'));

-- What a label set is evidence of. The stored class decides — except that a set the contribution path registered is
-- never more than what a contributor declared.
CREATE FUNCTION twin_match_label_set_evidence_class(p_label_set_id text) RETURNS text LANGUAGE sql STABLE AS $$
    SELECT CASE
             WHEN s.reference_class = 'artificial_test_fixture' THEN 'synthetic_fixture'
             WHEN s.reference_class = 'contributor_declared'
                  OR EXISTS (SELECT 1 FROM contribution_dataset_version v WHERE v.label_set_id = s.label_set_id)
                  THEN 'contributor_declared_unverified'
             WHEN s.reference_class = 'review_queue' THEN 'review_queue_not_independent'
             WHEN s.reference_class = 'independent_reference' THEN 'real_reference'
           END
      FROM match_label_set s WHERE s.label_set_id = p_label_set_id
$$;

CREATE OR REPLACE FUNCTION twin_match_measurement_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    s    match_label_set%ROWTYPE;
    v    record;
    want text := CASE TG_TABLE_NAME WHEN 'match_calibration' THEN 'calibration' ELSE 'independent_evaluation' END;
    have text;
    cls  text;
BEGIN
    SELECT * INTO s FROM match_label_set WHERE label_set_id = NEW.label_set_id;
    have := twin_match_label_set_purpose(NEW.label_set_id);
    IF have IS DISTINCT FROM want THEN
        RAISE EXCEPTION 'twin evaluation: % uses a label set declared for % (set % is %)', TG_TABLE_NAME, want, s.label_set_id,
            coalesce(have, 'undeclared') USING ERRCODE = 'restrict_violation';
    END IF;
    -- The record is about the labels as they ARE: the caller cannot state another version than the stored one.
    SELECT * INTO v FROM twin_match_label_set_version(NEW.label_set_id);
    IF v.label_count <> NEW.label_count OR v.fingerprint <> NEW.label_fingerprint THEN
        RAISE EXCEPTION 'twin evaluation: the record names another version of label set % than is stored', NEW.label_set_id
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    -- What the labels ARE decides what the record is evidence of: a synthetic fixture, a review queue or a
    -- contributor's own declaration never yields real-world accuracy evidence (0017).
    cls := twin_match_label_set_evidence_class(NEW.label_set_id);
    IF NEW.evidence_class IS DISTINCT FROM cls THEN
        RAISE EXCEPTION 'twin evaluation: evidence class % does not match the reference class % of the label set (% is evidence of %)',
            NEW.evidence_class, s.reference_class, s.label_set_id, cls USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF TG_TABLE_NAME = 'match_evaluation' THEN          -- nested: a calibration row has no `phase` to look at
        IF NEW.phase = 'post_calibration' AND NOT EXISTS (
                SELECT 1 FROM match_calibration c WHERE c.calibration_uid = NEW.calibration_uid AND c.method_id = NEW.method_id
                                                    AND c.result_config_sha256 = NEW.config_sha256) THEN
            RAISE EXCEPTION 'twin evaluation: a post-calibration evaluation is of the configuration that calibration produced'
                USING ERRCODE = 'integrity_constraint_violation';
        END IF;
    END IF;
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION twin_match_config_promotion_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    cur_sha text;
    prev    text;
    c       match_config%ROWTYPE;
    e       match_evaluation%ROWTYPE;
    cls     text;
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended('twin.identity.match_config_promotion:' || NEW.scope || ':' || NEW.method_id, 0));
    SELECT o.config_sha256, o.previous_config_sha256 INTO cur_sha, prev FROM v_match_config_operating o
     WHERE o.scope = NEW.scope AND o.method_id = NEW.method_id;
    NEW.previous_config_sha256 := cur_sha;                 -- what this row replaces: the server's reading, not the caller's
    NEW.recorded_at := clock_timestamp();
    NEW.recorded_by := session_user;
    IF cur_sha IS NOT DISTINCT FROM NEW.config_sha256 THEN
        RAISE EXCEPTION 'twin evaluation: that configuration is already the operating configuration (% / %)', NEW.scope, NEW.method_id
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.action = 'rollback' THEN
        IF prev IS NULL OR prev <> NEW.config_sha256 THEN
            RAISE EXCEPTION 'twin evaluation: a rollback returns to the configuration that operated before the current one'
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END IF;
    SELECT * INTO c FROM match_config WHERE method_id = NEW.method_id AND config_sha256 = NEW.config_sha256;
    IF c.origin = 'candidate' THEN
        -- A candidate is promoted on the evidence of an evaluation of THAT configuration on independent labels —
        -- for production, labels that are an independent real-world reference. A synthetic fixture never qualifies,
        -- and neither do labels whose independence is a contributor's own declaration (0017): what the label set IS
        -- decides, read now — not what the evaluation row or the label set's column says.
        SELECT * INTO e FROM match_evaluation WHERE evaluation_uid = NEW.evaluation_uid;
        IF NOT FOUND OR e.method_id <> NEW.method_id OR e.config_sha256 <> NEW.config_sha256 THEN
            RAISE EXCEPTION 'twin evaluation: a candidate configuration is promoted with an evaluation of that configuration on an independent label set'
                USING ERRCODE = 'restrict_violation';
        END IF;
        cls := twin_match_label_set_evidence_class(e.label_set_id);
        IF NEW.scope = 'production' AND cls IS DISTINCT FROM 'real_reference' THEN
            RAISE EXCEPTION 'twin evaluation: a production promotion rests on an independent real-world reference; label set % is %',
                e.label_set_id, coalesce(cls, 'unknown') USING ERRCODE = 'restrict_violation';
        END IF;
    END IF;
    RETURN NEW;
END $$;

-- A production configuration that already operates on the strength of contributed labels is not left standing
-- silently: the upgrade stops and says what to do (evaluation.rollback(), which needs no label set).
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
        RAISE EXCEPTION 'twin 0017: a production matcher configuration operates on an evaluation that is not an independent real-world reference: %. Roll it back (twin.identity.evaluation.rollback) before upgrading.', bad;
    END IF;
END $$;

CREATE OR REPLACE FUNCTION twin_contribution_dataset_version_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    s    contribution_submission%ROWTYPE;
    prev contribution_dataset_version%ROWTYPE;
    cls  text;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM contribution_result r WHERE r.submission_uid = NEW.submission_uid AND r.status = 'accepted') THEN
        RAISE EXCEPTION 'twin contribution: submission % has no accepted validation result — an upload is not a dataset',
            NEW.submission_uid USING ERRCODE = 'restrict_violation';
    END IF;
    SELECT * INTO s FROM contribution_submission WHERE submission_uid = NEW.submission_uid;
    IF (s.contributor_subject, s.purpose, s.dataset_key, s.original_sha256)
       IS DISTINCT FROM (NEW.contributor_subject, NEW.purpose, NEW.dataset_key, NEW.original_sha256) THEN
        RAISE EXCEPTION 'twin contribution: a dataset version states the contributor, purpose, dataset and checksum of its submission'
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    SELECT * INTO prev FROM contribution_dataset_version v
     WHERE v.contributor_subject = NEW.contributor_subject AND v.purpose = NEW.purpose AND v.dataset_key = NEW.dataset_key
     ORDER BY v.version DESC LIMIT 1;
    IF NEW.version <> coalesce(prev.version, 0) + 1 OR NEW.supersedes_version_uid IS DISTINCT FROM prev.version_uid THEN
        RAISE EXCEPTION 'twin contribution: version % of % does not follow version % (versions are consecutive and name their predecessor)',
            NEW.version, NEW.dataset_key, coalesce(prev.version, 0) USING ERRCODE = 'restrict_violation';
    END IF;
    -- the role recorded here IS the purpose the label set declares to the evaluation path (migration 0015)
    IF NEW.label_set_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM match_label_set ls WHERE ls.label_set_id = NEW.label_set_id
               AND ls.purpose = CASE NEW.label_role WHEN 'calibration' THEN 'calibration' ELSE 'independent_evaluation' END) THEN
        RAISE EXCEPTION 'twin contribution: label set % does not declare the purpose of its role (%)', NEW.label_set_id, NEW.label_role
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    -- 0017: a contributed label set is stored as what it is — a contributor's declaration, or an artificial fixture.
    -- It is never stored as an independent reference: nothing verified it.
    IF NEW.label_set_id IS NOT NULL THEN
        SELECT ls.reference_class INTO cls FROM match_label_set ls WHERE ls.label_set_id = NEW.label_set_id;
        IF cls NOT IN ('contributor_declared', 'artificial_test_fixture') THEN
            RAISE EXCEPTION 'twin contribution: label set % is stored as % — a contributed label set is contributor_declared (or an artificial_test_fixture); a declaration does not make an independent reference',
                NEW.label_set_id, cls USING ERRCODE = 'restrict_violation';
        END IF;
    END IF;
    NEW.registered_at := clock_timestamp();
    NEW.registered_by := session_user;
    RETURN NEW;
END $$;

-- Two columns are appended: what the contributor DECLARED, and what the set is evidence of.
CREATE OR REPLACE VIEW v_contribution_label_set AS
SELECT v.label_set_id, v.label_role, ls.purpose, ls.reference_class, r.processing_run_id, r.evidence_class AS run_evidence_class,
       v.contributor_subject, v.dataset_key, v.version, v.version_uid, v.supersedes_version_uid, v.schema_id,
       v.original_sha256, v.generation_uid, g.external_generation_id, g.manifest_sha256, g.contains_simulated,
       v.records, v.registered_at,
       NOT EXISTS (SELECT 1 FROM contribution_dataset_version n WHERE n.supersedes_version_uid = v.version_uid) AS is_current,
       s.declaration ->> 'reference_class' AS declared_reference_class,
       twin_match_label_set_evidence_class(v.label_set_id) AS reference_authority
  FROM contribution_dataset_version v
  JOIN contribution_submission s ON s.submission_uid = v.submission_uid
  JOIN match_label_set ls ON ls.label_set_id = v.label_set_id
  JOIN m4_run r ON r.run_no = ls.run_no
  JOIN dataset_generation g ON g.generation_uid = v.generation_uid;
