-- twin 0024 — M8 closure: flood validation fails closed (docs/insar-city-digital-twin/20-m8-flood-hazard-screening.md,
-- section "M8 closure — formal validation evidence"). Forward-only; 0001–0023 and their checksums are untouched. No
-- table, column, index, view, function, trigger, constraint or row of an earlier migration is removed or rewritten;
-- no grant is issued (the role model applies them: ops/db/privileges.py TWIN).
--
-- The gap (reproduced on fa1fc89 by twin/tests/test_flood_forged_validation.py):
--   * flood_product (0023) stores validation_status / validation_evidence_class / csi as its writer declares them, and
--     everything downstream — coverage_state_for(), ingestion, the coverage calculation of the API — believed a
--     product "validated with limitations" on those four values (MEASURED, independent_real, a CSI, CSI >= 0.5).
--     Nothing proved them: a re-signed bundle or a hand-written row could claim them;
--   * the 0.5 is PROVISIONAL (05 §6.7): the Project Owner has approved no CSI threshold for formal acceptance, and no
--     binary-extent rule (which index layer, operator, value turn a screening index into flooded / not flooded);
--   * a coverage_record of a flood layer could be written 'validated' by any writer.
--
-- The rule now — a flood layer × county is `validated_with_limitations` only through a VERIFIED FORMAL PASS:
--   * flood_validation_approval (NEW, migration-only, append-only, EMPTY): the Project Owner's approvals of the exact
--     CSI threshold and of the exact binary-extent rule. Written only through the owner role (a reviewed migration or
--     the migration credential); no runtime credential can INSERT, UPDATE or DELETE. This migration records NO
--     approval: nothing is approved here on the Owner's behalf;
--   * flood_validation_evidence (NEW, append-only): the validation record of ONE product — the exact text that was
--     hashed, its hash, and the facts read from it. The database itself checks every row when it is written
--     (twin_flood_evidence_refusal): the hash is the hash of the text; the columns are the text's content; the product
--     is the product, run, generation, model and checksum the record names; the observation is documented and is
--     neither the product nor any file the run's generation recorded; the CSI is the counts' CSI; an EXPLORATORY row
--     carries no acceptance; a FORMAL row names two approvals that are in force and are exactly its rule and its
--     threshold, and its PASS / FAIL is the comparison with that threshold. A FORMAL row is written only by the owner
--     path (an operator step) — the runtime credentials record exploratory comparisons, never an acceptance;
--   * v_flood_formal_validation: per product, the formal rows that verify NOW (an approval withdrawn later stops
--     counting). `elevates` = at least one formal PASS and no formal FAIL;
--   * coverage_record: a flood layer's 'validated_with_limitations' row is refused unless a product of that layer,
--     county and generation elevates; plain 'validated' is refused for a flood layer (they are regional screening).
--
-- flood_product is not changed. Its validation_status = 'MEASURED' remains storable (0023's CHECK) and is a DECLARATION
-- only: nothing derives a validated state from it any more. Existing rows keep their truthful state — no product of any
-- database is formally validated, and this migration writes no evidence row, no approval and no coverage record.
--
-- "Verified" means: the approval is a row of a table only the owner role writes. It is not a cryptographic signature
-- of the Project Owner; who holds the migration credential is an operational control outside this database.

DO $check$
BEGIN
    IF right(current_user, length('twin_owner')) <> 'twin_owner' THEN
        RAISE EXCEPTION 'twin 0024: run as the twin owner role (SET ROLE <prefix>twin_owner), not as %', current_user;
    END IF;
END
$check$;

-- ---- 1. the Project Owner's approvals (EMPTY: nothing is approved here) ----------------------------------------------
CREATE TABLE flood_validation_approval (
    approval_uid       uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    action             text NOT NULL CHECK (action IN ('approve', 'withdraw')),
    kind               text NOT NULL CHECK (kind IN ('csi_threshold', 'binary_extent_rule')),
    metric             text,                                   -- csi_threshold: the metric the threshold is of
    threshold          double precision,                       -- csi_threshold: the exact value for formal acceptance
    rule_layer         text,                                   -- binary_extent_rule: the index layer …
    rule_op            text,                                   -- … the operator …
    rule_value         double precision,                       -- … and the exact value: flooded where layer <op> value
    withdraws          uuid REFERENCES flood_validation_approval,
    approved_by        text NOT NULL CHECK (length(btrim(approved_by)) >= 3),          -- the Owner's name for the decision
    decision_reference text NOT NULL CHECK (length(btrim(decision_reference)) >= 3),   -- where the written decision is
    decided_on         date NOT NULL,
    recorded_at        timestamptz NOT NULL DEFAULT clock_timestamp(),
    recorded_by        text NOT NULL DEFAULT session_user,
    CONSTRAINT flood_validation_approval_shape CHECK (
        (action = 'approve' AND withdraws IS NULL AND kind = 'csi_threshold' AND metric = 'csi'
            AND threshold > 0 AND threshold <= 1 AND rule_layer IS NULL AND rule_op IS NULL AND rule_value IS NULL)
     OR (action = 'approve' AND withdraws IS NULL AND kind = 'binary_extent_rule' AND rule_layer ~ '^flood_[a-z0-9_]+$'
            AND rule_op IN ('<=', '>=', '==') AND rule_value BETWEEN '-1e300'::double precision AND '1e300'::double precision
            AND metric IS NULL AND threshold IS NULL)
     OR (action = 'withdraw' AND withdraws IS NOT NULL AND metric IS NULL AND threshold IS NULL AND rule_layer IS NULL
            AND rule_op IS NULL AND rule_value IS NULL))
);
CREATE INDEX ix_flood_validation_approval_withdraws ON flood_validation_approval (withdraws) WHERE withdraws IS NOT NULL;
COMMENT ON TABLE flood_validation_approval IS
    'Project Owner approvals for FORMAL flood validation (M8): the exact CSI threshold and the exact binary-extent rule. '
    'Migration-only, append-only. Empty = nothing is approved: every comparison is exploratory and no flood layer is '
    'validated. A withdrawal is a row naming the approval it ends.';

-- Whether a role may record an approval or a formal acceptance: a member of the owner of the approval registry (the
-- owner role, the migration credential that SETs ROLE to it, a superuser). A runtime role belongs to no role.
CREATE FUNCTION twin_flood_trusted_writer(p_role text) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT p_role IS NOT NULL
       AND EXISTS (SELECT 1 FROM pg_roles r WHERE r.rolname = p_role)
       AND pg_has_role(p_role, (SELECT c.relowner FROM pg_class c WHERE c.oid = 'flood_validation_approval'::regclass), 'MEMBER')
$$;

CREATE FUNCTION twin_flood_validation_approval_check() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.recorded_at := clock_timestamp();         -- who recorded it, and when, is the database's reading
    NEW.recorded_by := session_user;
    IF NOT twin_flood_trusted_writer(session_user) THEN
        RAISE EXCEPTION 'twin flood: % cannot record a Project Owner approval — an approval is recorded only through the owner role (a reviewed migration or the migration credential)',
            session_user USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.action = 'withdraw' AND NOT EXISTS (SELECT 1 FROM flood_validation_approval a
                                                WHERE a.approval_uid = NEW.withdraws AND a.action = 'approve' AND a.kind = NEW.kind) THEN
        RAISE EXCEPTION 'twin flood: a withdrawal names an approval of the same kind' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_flood_validation_approval_check BEFORE INSERT ON flood_validation_approval
    FOR EACH ROW EXECUTE FUNCTION twin_flood_validation_approval_check();
CREATE TRIGGER trg_flood_validation_approval_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON flood_validation_approval
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();

-- An approval counts while it is an 'approve' row of the kind asked for, recorded by a trusted writer, and no
-- withdrawal names it.
CREATE FUNCTION twin_flood_approval_in_force(p_approval uuid, p_kind text) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (SELECT 1 FROM flood_validation_approval a
                    WHERE a.approval_uid = p_approval AND a.action = 'approve' AND a.kind = p_kind
                      AND twin_flood_trusted_writer(a.recorded_by)
                      AND NOT EXISTS (SELECT 1 FROM flood_validation_approval w
                                       WHERE w.action = 'withdraw' AND w.withdraws = a.approval_uid))
$$;

-- ---- 2. the validation evidence of a product -----------------------------------------------------------------------
CREATE TABLE flood_validation_evidence (
    evidence_uid           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    product_uid            uuid NOT NULL REFERENCES flood_product,
    generation_uid         uuid NOT NULL REFERENCES dataset_generation,
    bundle_sha256          text NOT NULL CHECK (bundle_sha256 ~ '^[0-9a-f]{64}$'),      -- the run's bundle = the generation
    run_id                 text NOT NULL CHECK (run_id <> ''),
    product_sha256         text NOT NULL CHECK (product_sha256 ~ '^[0-9a-f]{64}$'),
    model_id               text NOT NULL CHECK (model_id <> ''),
    model_version          text NOT NULL CHECK (model_version <> ''),
    record_format          text NOT NULL CHECK (record_format = 'pe-flood-validation/2'),
    record_sha256          text NOT NULL UNIQUE CHECK (record_sha256 ~ '^[0-9a-f]{64}$'),
    record_text            text NOT NULL,                      -- the exact canonical text record_sha256 is the hash of
    evidence_class         text NOT NULL CHECK (evidence_class = 'independent_real'),   -- a synthetic fixture is not storable
    result_class           text NOT NULL CHECK (result_class IN ('exploratory', 'formal')),
    acceptance             text NOT NULL CHECK (acceptance IN ('NOT VERIFIED', 'PASS', 'FAIL')),
    metric                 text NOT NULL CHECK (metric = 'csi'),
    rule_layer             text NOT NULL CHECK (rule_layer ~ '^flood_[a-z0-9_]+$'),
    rule_op                text NOT NULL CHECK (rule_op IN ('<=', '>=', '==')),
    rule_value             double precision NOT NULL,
    threshold              double precision CHECK (threshold > 0 AND threshold <= 1),
    hits                   bigint NOT NULL CHECK (hits >= 0),
    misses                 bigint NOT NULL CHECK (misses >= 0),
    false_alarms           bigint NOT NULL CHECK (false_alarms >= 0),
    compared_cells         bigint NOT NULL CHECK (compared_cells >= 0),
    csi                    double precision NOT NULL CHECK (csi BETWEEN 0 AND 1),
    observation_sha256     text NOT NULL CHECK (observation_sha256 ~ '^[0-9a-f]{64}$'),
    observation_source     jsonb NOT NULL,                     -- source_id, event, event_date, mapping_method, licence, authorisation
    threshold_approval_uid uuid REFERENCES flood_validation_approval,
    rule_approval_uid      uuid REFERENCES flood_validation_approval,
    recorded_at            timestamptz NOT NULL DEFAULT clock_timestamp(),
    recorded_by            text NOT NULL DEFAULT session_user,
    -- exploratory: no acceptance, no approval. formal: PASS / FAIL against a threshold, under two approvals.
    CONSTRAINT flood_validation_evidence_result CHECK (
        (result_class = 'exploratory' AND acceptance = 'NOT VERIFIED' AND threshold IS NULL
            AND threshold_approval_uid IS NULL AND rule_approval_uid IS NULL)
     OR (result_class = 'formal' AND acceptance IN ('PASS', 'FAIL') AND threshold IS NOT NULL
            AND threshold_approval_uid IS NOT NULL AND rule_approval_uid IS NOT NULL
            AND (acceptance = 'PASS') = (csi >= threshold))),
    CONSTRAINT flood_validation_evidence_counts CHECK (hits + misses + false_alarms > 0
                                                       AND hits + misses + false_alarms <= compared_cells),
    CONSTRAINT flood_validation_evidence_independent CHECK (observation_sha256 <> product_sha256)
);
CREATE INDEX ix_flood_validation_evidence_product ON flood_validation_evidence (product_uid, recorded_at DESC);
COMMENT ON TABLE flood_validation_evidence IS
    'Validation records of flood screening products (M8): one comparison of ONE product with an independently mapped '
    'event extent. Append-only. EXPLORATORY rows report a number and support nothing; a FORMAL row exists only under two '
    'Project Owner approvals in flood_validation_approval and is written by the owner path. See twin_flood_evidence_refusal.';

-- Why an evidence row is NOT verified (NULL = it is). Used when the row is written AND every time it is read
-- (v_flood_formal_validation), so that a row is believed only while everything it rests on still holds.
CREATE FUNCTION twin_flood_evidence_refusal(e flood_validation_evidence) RETURNS text LANGUAGE plpgsql STABLE AS $$
DECLARE
    r jsonb;
    p record;
    k text;
BEGIN
    -- (5) the record is complete and its integrity hash is correct
    IF e.record_text IS NULL OR encode(sha256(convert_to(e.record_text, 'UTF8')), 'hex') IS DISTINCT FROM e.record_sha256 THEN
        RETURN 'the record hash does not match the record contents';
    END IF;
    BEGIN
        r := e.record_text::jsonb;
    EXCEPTION WHEN OTHERS THEN
        RETURN 'the record text is not JSON';
    END;
    IF jsonb_typeof(r) IS DISTINCT FROM 'object' OR r ? 'record_sha256' THEN
        RETURN 'the record text is not the canonical record (an object without its own hash)';
    END IF;
    -- the columns are what the hashed record says — nothing is stated beside the record
    BEGIN
    IF r ->> 'format' IS DISTINCT FROM e.record_format
       OR r ->> 'evidence_class' IS DISTINCT FROM e.evidence_class
       OR r ->> 'result_class' IS DISTINCT FROM e.result_class
       OR r ->> 'acceptance' IS DISTINCT FROM e.acceptance
       OR r ->> 'metric_id' IS DISTINCT FROM e.metric
       OR (r ->> 'real_world_validation') IS DISTINCT FROM (CASE WHEN e.result_class = 'formal' THEN 'true' ELSE 'false' END)
       OR r #>> '{rule,layer}' IS DISTINCT FROM e.rule_layer
       OR r #>> '{rule,op}' IS DISTINCT FROM e.rule_op
       OR jsonb_typeof(r #> '{rule,value}') IS DISTINCT FROM 'number'
       OR (r #>> '{rule,value}')::double precision IS DISTINCT FROM e.rule_value
       OR r #>> '{score,rule,op}' IS DISTINCT FROM e.rule_op
       OR jsonb_typeof(r #> '{score,rule,value}') IS DISTINCT FROM 'number'
       OR (r #>> '{score,rule,value}')::double precision IS DISTINCT FROM e.rule_value
       OR (CASE WHEN jsonb_typeof(r -> 'threshold') = 'number' THEN (r ->> 'threshold')::double precision END)
              IS DISTINCT FROM e.threshold
       OR coalesce(jsonb_typeof(r -> 'threshold'), 'absent') NOT IN ('number', 'null')
       OR jsonb_typeof(r #> '{score,hits}') IS DISTINCT FROM 'number'
       OR jsonb_typeof(r #> '{score,misses}') IS DISTINCT FROM 'number'
       OR jsonb_typeof(r #> '{score,false_alarms}') IS DISTINCT FROM 'number'
       OR jsonb_typeof(r #> '{score,compared_cells}') IS DISTINCT FROM 'number'
       OR jsonb_typeof(r #> '{score,csi}') IS DISTINCT FROM 'number'
       OR (r #> '{score,hits}')::numeric IS DISTINCT FROM e.hits::numeric
       OR (r #> '{score,misses}')::numeric IS DISTINCT FROM e.misses::numeric
       OR (r #> '{score,false_alarms}')::numeric IS DISTINCT FROM e.false_alarms::numeric
       OR (r #> '{score,compared_cells}')::numeric IS DISTINCT FROM e.compared_cells::numeric
       OR (r #>> '{score,csi}')::double precision IS DISTINCT FROM e.csi
       OR r #>> '{score,predicted,sha256}' IS DISTINCT FROM e.product_sha256
       OR r #>> '{product,sha256}' IS DISTINCT FROM e.product_sha256
       OR r #>> '{score,observed,sha256}' IS DISTINCT FROM e.observation_sha256
       OR r #>> '{run,run_id}' IS DISTINCT FROM e.run_id
       OR r #>> '{run,bundle_sha256}' IS DISTINCT FROM e.bundle_sha256
       OR r #>> '{run,model,id}' IS DISTINCT FROM e.model_id
       OR r #>> '{run,model,version}' IS DISTINCT FROM e.model_version
       OR (r -> 'observed_source') IS DISTINCT FROM e.observation_source THEN
        RETURN 'the evidence row does not state what its hashed record states';
    END IF;
    EXCEPTION WHEN OTHERS THEN
        RETURN 'the record cannot be read as a validation record';
    END;
    -- the CSI is the CSI of the counts
    IF e.hits + e.misses + e.false_alarms <= 0
       OR e.csi IS DISTINCT FROM e.hits::double precision / (e.hits + e.misses + e.false_alarms)::double precision THEN
        RETURN 'the CSI is not hits / (hits + misses + false alarms) of the recorded counts';
    END IF;
    -- (1) (2) the exact product: checksum, run, generation (the run''s bundle), model, layer, county, scenario
    SELECT f.sha256, f.run_id, f.generation_uid, f.model_id, f.model_version, f.layer, f.scenario_id, u.code, g.manifest_sha256,
           g.source_system
      INTO p
      FROM flood_product f JOIN admin_unit u USING (admin_unit_uid) JOIN dataset_generation g USING (generation_uid)
     WHERE f.product_uid = e.product_uid;
    IF NOT FOUND THEN
        RETURN 'the product does not exist';
    END IF;
    IF p.sha256 IS DISTINCT FROM e.product_sha256 OR p.run_id IS DISTINCT FROM e.run_id
       OR p.generation_uid IS DISTINCT FROM e.generation_uid OR p.manifest_sha256 IS DISTINCT FROM e.bundle_sha256
       OR p.source_system IS DISTINCT FROM 'flood'
       OR p.model_id IS DISTINCT FROM e.model_id OR p.model_version IS DISTINCT FROM e.model_version
       OR p.layer IS DISTINCT FROM e.rule_layer OR p.layer IS DISTINCT FROM (r #>> '{product,layer}')
       OR p.code IS DISTINCT FROM (r #>> '{product,county_iso}')
       OR p.scenario_id IS DISTINCT FROM (r #>> '{product,scenario_id}') THEN
        RETURN 'the record is not evidence for this product: checksum, run, generation, model, layer, county or scenario differ';
    END IF;
    -- (3) an independently mapped, authorised extent of a documented event
    IF e.evidence_class IS DISTINCT FROM 'independent_real' OR jsonb_typeof(e.observation_source) IS DISTINCT FROM 'object' THEN
        RETURN 'the observation is not an independently mapped real event extent';
    END IF;
    FOREACH k IN ARRAY ARRAY['source_id', 'event', 'event_date', 'mapping_method', 'licence', 'authorisation'] LOOP
        IF jsonb_typeof(e.observation_source -> k) IS DISTINCT FROM 'string' OR btrim(e.observation_source ->> k) = '' THEN
            RETURN 'the observation does not record its ' || k;
        END IF;
    END LOOP;
    -- (4) the observation is neither an input nor an output of the run (every file the generation recorded)
    IF e.observation_sha256 = e.product_sha256
       OR EXISTS (SELECT 1 FROM processing_run pr JOIN processing_input i USING (run_uid)
                   WHERE pr.generation_uid = e.generation_uid AND i.sha256 = e.observation_sha256)
       OR EXISTS (SELECT 1 FROM flood_product f WHERE f.generation_uid = e.generation_uid AND f.sha256 = e.observation_sha256) THEN
        RETURN 'the observation is an input or a product of the run: a model is not validated against itself';
    END IF;
    -- (6) exploratory: a number, no acceptance
    IF e.result_class = 'exploratory' THEN
        IF e.acceptance <> 'NOT VERIFIED' OR e.threshold IS NOT NULL OR e.threshold_approval_uid IS NOT NULL
           OR e.rule_approval_uid IS NOT NULL THEN
            RETURN 'an exploratory comparison carries no acceptance, no threshold and no approval';
        END IF;
        RETURN NULL;
    END IF;
    IF e.result_class IS DISTINCT FROM 'formal' THEN
        RETURN 'the result is neither exploratory nor formal';
    END IF;
    -- (7) (9) (11) the Owner approved exactly this threshold of this metric, in the registry, and it is in force
    IF e.threshold_approval_uid IS NULL OR NOT twin_flood_approval_in_force(e.threshold_approval_uid, 'csi_threshold')
       OR NOT EXISTS (SELECT 1 FROM flood_validation_approval a
                       WHERE a.approval_uid = e.threshold_approval_uid AND a.metric = e.metric AND a.threshold = e.threshold) THEN
        RETURN 'no Project Owner approval in force for exactly this CSI threshold';
    END IF;
    -- (8) (9) (10) the Owner approved exactly the rule that was scored
    IF e.rule_approval_uid IS NULL OR NOT twin_flood_approval_in_force(e.rule_approval_uid, 'binary_extent_rule')
       OR NOT EXISTS (SELECT 1 FROM flood_validation_approval a
                       WHERE a.approval_uid = e.rule_approval_uid AND a.rule_layer = e.rule_layer AND a.rule_op = e.rule_op
                         AND a.rule_value = e.rule_value) THEN
        RETURN 'no Project Owner approval in force for exactly the binary-extent rule that was scored';
    END IF;
    -- (12) PASS / FAIL is the comparison with the approved threshold
    IF e.acceptance IS DISTINCT FROM (CASE WHEN e.csi >= e.threshold THEN 'PASS' ELSE 'FAIL' END) THEN
        RETURN 'the acceptance is not the comparison of the CSI with the approved threshold';
    END IF;
    RETURN NULL;
END $$;

CREATE FUNCTION twin_flood_validation_evidence_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    why text;
BEGIN
    NEW.recorded_at := clock_timestamp();
    NEW.recorded_by := session_user;
    why := twin_flood_evidence_refusal(NEW);
    IF why IS NOT NULL THEN
        RAISE EXCEPTION 'twin flood: validation evidence refused — %', why USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.result_class = 'formal' AND NOT twin_flood_trusted_writer(session_user) THEN
        RAISE EXCEPTION 'twin flood: % cannot record a FORMAL validation result — a formal acceptance is registered only through the owner role (an operator step with the migration credential); a runtime credential records exploratory comparisons only',
            session_user USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_flood_validation_evidence_check BEFORE INSERT ON flood_validation_evidence
    FOR EACH ROW EXECUTE FUNCTION twin_flood_validation_evidence_check();
CREATE TRIGGER trg_flood_validation_evidence_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON flood_validation_evidence
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();

-- ---- 3. what is formally validated NOW -----------------------------------------------------------------------------
-- Per product: its formal rows that verify at the time of reading, recorded by the owner path. A product elevates the
-- coverage of its layer × county × generation only with at least one formal PASS and no formal FAIL.
CREATE VIEW v_flood_formal_validation AS
SELECT f.product_uid, f.generation_uid, f.layer, f.admin_unit_uid,
       count(*) FILTER (WHERE e.acceptance = 'PASS') AS formal_pass,
       count(*) FILTER (WHERE e.acceptance = 'FAIL') AS formal_fail,
       count(*) FILTER (WHERE e.acceptance = 'PASS') > 0 AND count(*) FILTER (WHERE e.acceptance = 'FAIL') = 0 AS elevates
  FROM flood_validation_evidence e JOIN flood_product f USING (product_uid)
 WHERE e.result_class = 'formal' AND twin_flood_trusted_writer(e.recorded_by) AND twin_flood_evidence_refusal(e) IS NULL
 GROUP BY f.product_uid, f.generation_uid, f.layer, f.admin_unit_uid;

-- ---- 4. a flood coverage record says "validated" only with that proof ------------------------------------------------
CREATE FUNCTION twin_flood_coverage_validated_check() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.state = 'validated' THEN
        RAISE EXCEPTION 'twin flood: coverage of % cannot be ''validated'' — a flood layer is a regional screening layer; a formal PASS supports ''validated_with_limitations'' at most',
            NEW.layer USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.generation_uid IS NULL OR NOT EXISTS (
            SELECT 1 FROM v_flood_formal_validation v
             WHERE v.layer = NEW.layer AND v.admin_unit_uid = NEW.admin_unit_uid AND v.generation_uid = NEW.generation_uid
               AND v.elevates) THEN
        RAISE EXCEPTION 'twin flood: coverage state % of % is refused — no product of this layer, county and generation has a verified FORMAL PASS validation under the Project Owner''s registered approvals',
            NEW.state, NEW.layer USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_coverage_record_flood_validated BEFORE INSERT ON coverage_record
    FOR EACH ROW WHEN (NEW.layer LIKE 'flood\_%' AND NEW.state IN ('validated', 'validated_with_limitations'))
    EXECUTE FUNCTION twin_flood_coverage_validated_check();
