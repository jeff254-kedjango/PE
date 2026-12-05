-- twin 0020 — an independent real-world reference is not something a runtime credential can declare (M7 engineering
-- hardening, 2026-12-05). Forward-only; 0001–0019 and their checksums are untouched. Re-defined: the function
-- twin_match_label_set_evidence_class(text) (0017); the two CHECK constraints of match_calibration / match_evaluation on
-- evidence_class gain one value. Added: one BEFORE INSERT trigger on match_label_set. No row is rewritten.
-- D-3 (independent real-world evaluation) stays DEFERRED: nothing here verifies or approves any label.
--
-- The gap (reproduced on f5f7030 + 0019 by twin/tests/test_contribution_reference_trust.py
-- ::test_the_contribution_workers_own_credential_cannot_mint_an_independent_reference_by_bypassing_the_service):
-- 0017 demotes a contributed label set to `contributor_declared_unverified` when it is linked to a contribution
-- record. The contribution worker runs as twin_worker, and twin_worker could INSERT a match_label_set with
-- reference_class = 'independent_reference' directly — a bypassed or replaced service under that credential, writing
-- no contribution record, produced labels that measurements recorded as `real_reference` and a production promotion
-- accepted as its basis. `created_by` was a column default the caller could set to anything.
--
-- The rule now:
--   * created_by / created_at of a label set are the database's (session_user, clock_timestamp()), never the caller's;
--   * an `independent_reference` label set is recorded only by a session that is a member of the table owner — the
--     migration credential, i.e. a reviewed change like an admission policy or a promotion. No runtime credential
--     (worker, API, reviewer, contributor, backup) can create one. No authorised independent-verification process
--     exists yet (D-3); when the Owner defines one, it is installed by a migration that names its own credential;
--   * what a set IS evidence of: an `independent_reference` set that a runtime credential wrote before this migration is
--     `runtime_declared_unverified` — an unverified claim, never `real_reference`; contributed sets keep 0017's reading.
--     Measurements (0017 twin_match_measurement_check) and production promotions (twin_match_config_promotion_check) read
--     this function, so both follow.
-- Residual, stated: a legacy row whose `created_by` was FORGED to name the migration credential before this migration
-- cannot be told from a genuine one. No production database holds an independent_reference set (D-3 has not run).

-- ---- 1. evidence classes: one more value ------------------------------------------------------------------------------
ALTER TABLE match_calibration DROP CONSTRAINT match_calibration_evidence_class_check;
ALTER TABLE match_calibration ADD CONSTRAINT match_calibration_evidence_class_check
    CHECK (evidence_class IN ('synthetic_fixture', 'review_queue_not_independent', 'real_reference',
                              'contributor_declared_unverified', 'runtime_declared_unverified'));
ALTER TABLE match_evaluation DROP CONSTRAINT match_evaluation_evidence_class_check;
ALTER TABLE match_evaluation ADD CONSTRAINT match_evaluation_evidence_class_check
    CHECK (evidence_class IN ('synthetic_fixture', 'review_queue_not_independent', 'real_reference',
                              'contributor_declared_unverified', 'runtime_declared_unverified'));

-- ---- 2. whether a role may record a trusted reference: a member of the owner of match_label_set ------------------------
CREATE FUNCTION twin_label_set_trusted_writer(p_role text) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT p_role IS NOT NULL
       AND EXISTS (SELECT 1 FROM pg_roles r WHERE r.rolname = p_role)
       AND pg_has_role(p_role, (SELECT c.relowner FROM pg_class c WHERE c.oid = 'match_label_set'::regclass), 'MEMBER')
$$;

-- ---- 3. what a label set is evidence of ---------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION twin_match_label_set_evidence_class(p_label_set_id text) RETURNS text LANGUAGE sql STABLE AS $$
    SELECT CASE
             WHEN s.reference_class = 'artificial_test_fixture' THEN 'synthetic_fixture'
             WHEN s.reference_class = 'contributor_declared'
                  OR EXISTS (SELECT 1 FROM contribution_dataset_version v WHERE v.label_set_id = s.label_set_id)
                  THEN 'contributor_declared_unverified'
             WHEN s.reference_class = 'review_queue' THEN 'review_queue_not_independent'
             WHEN s.reference_class = 'independent_reference' AND twin_label_set_trusted_writer(s.created_by)
                  THEN 'real_reference'
             WHEN s.reference_class = 'independent_reference' THEN 'runtime_declared_unverified'
           END
      FROM match_label_set s WHERE s.label_set_id = p_label_set_id
$$;

-- ---- 4. the insert rule ------------------------------------------------------------------------------------------------
CREATE FUNCTION twin_match_label_set_check() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.created_by := session_user;               -- who recorded it is the database's reading, never the caller's
    NEW.created_at := clock_timestamp();
    IF NEW.reference_class = 'independent_reference' AND NOT twin_label_set_trusted_writer(session_user) THEN
        RAISE EXCEPTION 'twin evaluation: % cannot record an independent reference — a label set becomes one only through a reviewed migration (no independent-verification process exists: D-3 is deferred); a declaration is not a verification',
            session_user USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_match_label_set_check BEFORE INSERT ON match_label_set
    FOR EACH ROW EXECUTE FUNCTION twin_match_label_set_check();

-- ---- 5. a production configuration must not already operate on what is no longer a real reference --------------------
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
        RAISE EXCEPTION 'twin 0020: a production matcher configuration operates on an evaluation that is not an independent real-world reference: %. Roll it back (twin.identity.evaluation.rollback) before upgrading.', bad;
    END IF;
END $$;
