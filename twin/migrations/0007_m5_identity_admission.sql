-- twin 0007 — M5.1 permanent identity: the issuance ledger, admission policies, admission decisions, the
-- admission record, lifecycle safeguards and the persistence for match validation.
--
-- What the DATABASE enforces from here on (triggers bind every role except a superuser; twin_worker holds no
-- UPDATE / DELETE on the append-only tables and cannot write the migration-only ones):
--   * a wsp: identifier, once issued, is on the ledger for good: it cannot be issued again — not even after the
--     asset row was removed by a superuser;
--   * a non-simulated building asset exists only together with an admission record (checked at COMMIT);
--   * an admission exists only for a candidate of a COMPLETE evidence import, under an approved policy in force,
--     within that policy's rules; a rejected or unresolved candidate cannot be admitted; automated admission of a
--     cross-source group is refused unless the policy carries approved validation evidence — none is installed;
--   * what happens to a candidate (identity_decision) is separate from the life of an asset (asset.status):
--     no candidate-review value is ever written to asset.status;
--   * a status change of an admitted asset needs a lineage event of the matching kind in the same transaction;
--     a terminal status is never left (only a retirement can be reversed, by an explicit reinstatement);
--   * a duplicate correction is an administrative correction with its own event type — never a 'merge'.
--
-- Changes to M2 objects (0002), all widening / additive — nothing is dropped or replaced destructively:
--   * asset_lineage.event_type: three event types are ADDED to the allowed list (the CHECK is re-created as a
--     superset; every row that was valid stays valid);
--   * asset_lineage.change_class: a STORED generated column derived from event_type;
--   * asset, asset_lineage: additional triggers (the existing guards are untouched).
-- No policy and no validation record is installed: both are owner decisions (reference data, written by a
-- reviewed migration, like data_source). Without one, nothing can be admitted.

-- ---- the issuance ledger --------------------------------------------------------------------------------------
CREATE TABLE wsp_identity_ledger (
    wsp_id    text PRIMARY KEY,
    asset_uid uuid NOT NULL UNIQUE,
    kind      text NOT NULL,
    issued_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    issued_by text NOT NULL DEFAULT session_user
);
-- Identities issued before this migration (an upgraded database) are on the ledger too.
INSERT INTO wsp_identity_ledger (wsp_id, asset_uid, kind, issued_at)
SELECT wsp_id, asset_uid, kind, created_at FROM asset;

CREATE FUNCTION twin_ledger_issue() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    -- The primary key refuses an identifier that was ever issued, whatever became of its asset row.
    INSERT INTO wsp_identity_ledger (wsp_id, asset_uid, kind) SELECT wsp_id, asset_uid, kind FROM issued;
    RETURN NULL;
END $$;
CREATE TRIGGER trg_asset_ledger AFTER INSERT ON asset REFERENCING NEW TABLE AS issued
    FOR EACH STATEMENT EXECUTE FUNCTION twin_ledger_issue();

CREATE FUNCTION twin_ledger_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF pg_trigger_depth() < 2 THEN
        RAISE EXCEPTION 'twin: wsp_identity_ledger is written only when an asset is created'
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_wsp_identity_ledger_guard BEFORE INSERT ON wsp_identity_ledger
    FOR EACH ROW EXECUTE FUNCTION twin_ledger_guard();

-- wsp:<kind>:<ULID> — 48-bit millisecond timestamp + 80 random bits, Crockford base32 (04 §3.1). The random
-- bits come from gen_random_uuid() (the server's CSPRNG); the version / variant bytes of the UUIDs are not used.
CREATE FUNCTION twin_mint_wsp_id(p_kind text) RETURNS text LANGUAGE plpgsql VOLATILE AS $$
DECLARE
    alphabet constant text := '0123456789ABCDEFGHJKMNPQRSTVWXYZ';
    ms  bigint := floor(extract(epoch FROM clock_timestamp()) * 1000)::bigint;
    rnd bytea := uuid_send(gen_random_uuid()) || uuid_send(gen_random_uuid());
    pick constant integer[] := ARRAY[0,1,2,3,4,5,7,9,10,11,12,13,14,15,16,17];
    ulid text := '';
BEGIN
    IF p_kind IS NULL OR p_kind !~ '^[a-z_]+$' THEN
        RAISE EXCEPTION 'twin: invalid asset kind %', p_kind USING ERRCODE = 'invalid_parameter_value';
    END IF;
    FOR i IN 0 .. 9 LOOP
        ulid := ulid || substr(alphabet, ((ms >> (5 * (9 - i))) & 31)::integer + 1, 1);
    END LOOP;
    FOR i IN 1 .. 16 LOOP
        ulid := ulid || substr(alphabet, (get_byte(rnd, pick[i]) & 31) + 1, 1);
    END LOOP;
    RETURN 'wsp:' || p_kind || ':' || ulid;
END $$;

-- ---- owner-approved reference data (migration-only: twin_worker and twin_api may only read) --------------------
-- Approved evidence that a match ruleset meets the approved criteria. Without a row here no policy can enable
-- automated admission of cross-source groups. No row is installed by this migration.
CREATE TABLE match_validation (
    validation_id         text PRIMARY KEY CHECK (validation_id ~ '^[a-z][a-z0-9_.-]*$'),
    scope                 text NOT NULL CHECK (scope IN ('production', 'test_fixture')),
    match_ruleset_id      text NOT NULL,
    label_set_id          text NOT NULL,
    metrics               jsonb NOT NULL,        -- what was measured: labelled pairs per county, precision, recall
    criteria              jsonb NOT NULL,        -- the criteria the owner approved them against
    independent_reference boolean NOT NULL,
    approval_ref          text NOT NULL CHECK (approval_ref <> ''),
    approved_at           timestamptz NOT NULL,
    notes                 text NOT NULL DEFAULT '',
    UNIQUE (validation_id, scope),
    CHECK (scope <> 'production' OR independent_reference)
);

-- An admission policy: who may admit which candidates. Every rule is data; none has a default that admits.
CREATE TABLE identity_policy (
    policy_id                  text NOT NULL CHECK (policy_id ~ '^[a-z][a-z0-9_.-]*$'),
    policy_version             integer NOT NULL CHECK (policy_version >= 1),
    scope                      text NOT NULL CHECK (scope IN ('production', 'test_fixture')),
    title                      text NOT NULL,
    asset_kind                 text NOT NULL CHECK (asset_kind = 'building'),
    actor_kinds                text[] NOT NULL CHECK (cardinality(actor_kinds) >= 1 AND actor_kinds <@ ARRAY['system', 'reviewer']),
    candidate_statuses         text[] NOT NULL CHECK (cardinality(candidate_statuses) >= 1),
    max_sources                integer NOT NULL CHECK (max_sources >= 1),
    source_ids                 text[],                 -- NULL: any source; otherwise every member's source must be listed
    allow_review_required      boolean NOT NULL,
    min_detection_confidence   double precision CHECK (min_detection_confidence BETWEEN 0 AND 1),   -- NULL: no rule
    cross_source_validation_id text,
    geometry_basis             text NOT NULL CHECK (geometry_basis = 'm4_representative_member_geometry'),
    approval_ref               text NOT NULL CHECK (approval_ref <> ''),
    approved_at                timestamptz NOT NULL,
    effective_from             timestamptz NOT NULL,
    withdrawn_at               timestamptz,
    notes                      text NOT NULL DEFAULT '',
    PRIMARY KEY (policy_id, policy_version),
    FOREIGN KEY (cross_source_validation_id, scope) REFERENCES match_validation (validation_id, scope),
    -- Automated admission of a group spanning several sources is an automatic cross-source merge: it needs
    -- approved validation evidence. A reviewer deciding one candidate is not an automatic merge.
    CHECK (max_sources = 1 OR NOT ('system' = ANY (actor_kinds)) OR cross_source_validation_id IS NOT NULL),
    -- A group M4 itself labelled ambiguous or a within-source duplicate is never admitted automatically.
    CHECK (NOT ('system' = ANY (actor_kinds)) OR NOT (candidate_statuses && ARRAY['ambiguous', 'within_source_duplicate'])),
    CHECK (withdrawn_at IS NULL OR withdrawn_at >= effective_from)
);

-- ---- decisions about candidates (append-only) -----------------------------------------------------------------
-- The state of a candidate is its latest decision: none or 'reopen' → candidate; 'hold_unresolved' → unresolved;
-- 'reject' → rejected; 'admit' → admitted (final for the candidate; what follows is the asset's own life).
CREATE TABLE identity_decision (
    decision_uid   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    decision_seq   bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    run_no         integer NOT NULL,
    candidate_id   text NOT NULL,
    decision       text NOT NULL CHECK (decision IN ('admit', 'reject', 'hold_unresolved', 'reopen')),
    basis          text NOT NULL CHECK (basis <> ''),
    reason         text NOT NULL CHECK (reason <> ''),
    policy_id      text,
    policy_version integer,
    actor          text NOT NULL CHECK (actor <> ''),
    actor_kind     text NOT NULL CHECK (actor_kind IN ('system', 'reviewer')),
    evidence       jsonb NOT NULL,              -- what the decision rested on, as it was at the time
    decided_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
    recorded_by    text NOT NULL DEFAULT session_user,
    FOREIGN KEY (run_no, candidate_id) REFERENCES m4_candidate,
    FOREIGN KEY (policy_id, policy_version) REFERENCES identity_policy,
    CHECK ((policy_id IS NULL) = (policy_version IS NULL)),
    CHECK (decision <> 'admit' OR policy_id IS NOT NULL)
);
CREATE INDEX ix_identity_decision_candidate ON identity_decision (run_no, candidate_id, decision_seq DESC);

CREATE FUNCTION twin_candidate_state(p_run_no integer, p_candidate_id text) RETURNS text LANGUAGE sql STABLE AS $$
    SELECT coalesce((SELECT CASE d.decision WHEN 'admit' THEN 'admitted' WHEN 'reject' THEN 'rejected'
                                            WHEN 'hold_unresolved' THEN 'unresolved' ELSE 'candidate' END
                       FROM identity_decision d
                      WHERE d.run_no = p_run_no AND d.candidate_id = p_candidate_id
                      ORDER BY d.decision_seq DESC LIMIT 1), 'candidate')
$$;

CREATE FUNCTION twin_identity_decision_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    st    text;
    c     m4_candidate%ROWTYPE;
    r     m4_run%ROWTYPE;
    p     identity_policy%ROWTYPE;
    pairs bigint;
BEGIN
    -- One decision at a time per candidate: concurrent attempts queue here and see each other's outcome.
    PERFORM pg_advisory_xact_lock(hashtextextended('twin.identity.candidate:' || NEW.run_no || ':' || NEW.candidate_id, 0));
    st := twin_candidate_state(NEW.run_no, NEW.candidate_id);
    IF st = 'admitted' THEN
        RAISE EXCEPTION 'twin identity: candidate % is already admitted; later changes are lifecycle events of its asset', NEW.candidate_id
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.decision = 'admit' AND st <> 'candidate' THEN
        RAISE EXCEPTION 'twin identity: candidate % is % and cannot be admitted', NEW.candidate_id, st
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.decision = 'reopen' THEN
        IF st NOT IN ('rejected', 'unresolved') THEN
            RAISE EXCEPTION 'twin identity: candidate % is % — there is nothing to reopen', NEW.candidate_id, st
                USING ERRCODE = 'restrict_violation';
        END IF;
        IF NEW.actor_kind <> 'reviewer' THEN
            RAISE EXCEPTION 'twin identity: only a reviewer reopens a rejected or unresolved candidate'
                USING ERRCODE = 'restrict_violation';
        END IF;
    END IF;
    IF (NEW.decision = 'reject' AND st = 'rejected') OR (NEW.decision = 'hold_unresolved' AND st = 'unresolved') THEN
        RAISE EXCEPTION 'twin identity: candidate % is already %', NEW.candidate_id, st USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.decision = 'hold_unresolved' AND st = 'rejected' THEN
        RAISE EXCEPTION 'twin identity: candidate % is rejected; reopen it first', NEW.candidate_id USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.decision <> 'admit' THEN
        RETURN NEW;
    END IF;

    SELECT * INTO c FROM m4_candidate WHERE run_no = NEW.run_no AND candidate_id = NEW.candidate_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'twin identity: candidate % does not exist in run %', NEW.candidate_id, NEW.run_no
            USING ERRCODE = 'foreign_key_violation';
    END IF;
    SELECT * INTO r FROM m4_run WHERE run_no = NEW.run_no;
    IF NOT EXISTS (SELECT 1 FROM m4_import i WHERE i.run_no = NEW.run_no AND i.import_kind = 'evidence_load'
                                               AND i.completed_at IS NOT NULL) THEN
        RAISE EXCEPTION 'twin identity: the evidence import of run % is not complete; nothing of it can be admitted', r.processing_run_id
            USING ERRCODE = 'restrict_violation';
    END IF;
    SELECT * INTO p FROM identity_policy WHERE policy_id = NEW.policy_id AND policy_version = NEW.policy_version;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'twin identity: no admission policy %/%', NEW.policy_id, NEW.policy_version
            USING ERRCODE = 'foreign_key_violation';
    END IF;
    IF p.effective_from > now() OR (p.withdrawn_at IS NOT NULL AND p.withdrawn_at <= now()) THEN
        RAISE EXCEPTION 'twin identity: policy %/% is not in force', p.policy_id, p.policy_version USING ERRCODE = 'restrict_violation';
    END IF;
    -- A test policy admits artificial fixtures only; a production policy admits the real inventory only — never
    -- a sample of it, never a fixture.
    IF (p.scope = 'test_fixture' AND r.evidence_class <> 'artificial_test_fixture')
       OR (p.scope = 'production' AND r.evidence_class <> 'real_data') THEN
        RAISE EXCEPTION 'twin identity: a % policy cannot admit candidates of a % run', p.scope, r.evidence_class
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NOT (NEW.actor_kind = ANY (p.actor_kinds)) THEN
        RAISE EXCEPTION 'twin identity: policy %/% does not allow % decisions', p.policy_id, p.policy_version, NEW.actor_kind
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NOT (c.candidate_status = ANY (p.candidate_statuses)) THEN
        RAISE EXCEPTION 'twin identity: candidate status % is outside policy %/%', c.candidate_status, p.policy_id, p.policy_version
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF c.n_sources > p.max_sources THEN
        RAISE EXCEPTION 'twin identity: candidate % spans % sources; policy %/% admits at most %', c.candidate_id, c.n_sources,
            p.policy_id, p.policy_version, p.max_sources USING ERRCODE = 'restrict_violation';
    END IF;
    IF c.review_required AND NOT p.allow_review_required THEN
        RAISE EXCEPTION 'twin identity: candidate % is flagged for review (%); policy %/% does not admit flagged candidates',
            c.candidate_id, array_to_string(c.review_reasons, ', '), p.policy_id, p.policy_version USING ERRCODE = 'restrict_violation';
    END IF;
    IF p.min_detection_confidence IS NOT NULL
       AND (c.detection_confidence IS NULL OR c.detection_confidence < p.min_detection_confidence) THEN
        RAISE EXCEPTION 'twin identity: candidate % has detection confidence % (policy %/% requires >= %)', c.candidate_id,
            coalesce(c.detection_confidence::text, 'UNKNOWN'), p.policy_id, p.policy_version, p.min_detection_confidence
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF p.source_ids IS NOT NULL AND EXISTS (
            SELECT 1 FROM m4_candidate_member m JOIN m4_source_footprint f ON f.run_no = m.run_no AND f.footprint_id = m.footprint_id
             WHERE m.run_no = NEW.run_no AND m.candidate_id = NEW.candidate_id AND NOT (f.source_id = ANY (p.source_ids))) THEN
        RAISE EXCEPTION 'twin identity: candidate % has a member from a source outside policy %/%', c.candidate_id,
            p.policy_id, p.policy_version USING ERRCODE = 'restrict_violation';
    END IF;
    -- Independent of what a policy row says: no automatic cross-source merge without approved validation …
    IF NEW.actor_kind = 'system' AND c.n_sources > 1 AND p.cross_source_validation_id IS NULL THEN
        RAISE EXCEPTION 'twin identity: automatic cross-source merging is disabled (no approved validation evidence)'
            USING ERRCODE = 'restrict_violation';
    END IF;
    -- … and no automatic admission of a group whose own pair evidence is not unanimous: every pair of members
    -- must have been evaluated 'likely_same'. A chain A–B, B–C without A–C stays unresolved.
    IF NEW.actor_kind = 'system' AND c.member_count > 1 THEN
        SELECT count(*) INTO pairs
          FROM m4_candidate_member ma
          JOIN m4_match_pair mp ON mp.run_no = ma.run_no AND mp.a_footprint_id = ma.footprint_id
          JOIN m4_candidate_member mb ON mb.run_no = mp.run_no AND mb.footprint_id = mp.b_footprint_id
                                     AND mb.candidate_id = ma.candidate_id
         WHERE ma.run_no = NEW.run_no AND ma.candidate_id = NEW.candidate_id AND mp.match_band = 'likely_same';
        IF pairs < c.member_count * (c.member_count - 1) / 2 THEN
            RAISE EXCEPTION 'twin identity: candidate % has ambiguous pairwise evidence (% of % member pairs are likely_same)',
                c.candidate_id, pairs, c.member_count * (c.member_count - 1) / 2 USING ERRCODE = 'restrict_violation';
        END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_identity_decision_check BEFORE INSERT ON identity_decision
    FOR EACH ROW EXECUTE FUNCTION twin_identity_decision_check();

-- ---- the admission record -------------------------------------------------------------------------------------
CREATE TABLE identity_admission (
    asset_uid                   uuid PRIMARY KEY REFERENCES asset,
    decision_uid                uuid NOT NULL UNIQUE REFERENCES identity_decision,
    run_no                      integer NOT NULL,
    candidate_id                text NOT NULL,
    idempotency_key             text NOT NULL UNIQUE CHECK (length(idempotency_key) BETWEEN 8 AND 200),
    request_sha256              text NOT NULL CHECK (request_sha256 ~ '^[0-9a-f]{64}$'),
    geometry_basis              text NOT NULL,
    geometry_sha256             text NOT NULL,
    representative_footprint_id text NOT NULL,
    geometry_provenance_uid     uuid NOT NULL REFERENCES provenance,
    admitted_at                 timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (run_no, candidate_id),               -- a candidate is admitted at most once: one asset, one wsp: id
    UNIQUE (asset_uid, run_no, candidate_id),
    FOREIGN KEY (run_no, candidate_id) REFERENCES m4_candidate
);

-- The source records the admission rested on (one row per member footprint of the candidate).
CREATE TABLE identity_admission_member (
    asset_uid         uuid NOT NULL,
    run_no            integer NOT NULL,
    candidate_id      text NOT NULL,
    footprint_id      text NOT NULL,
    source_id         text NOT NULL REFERENCES data_source,
    source_record_key text NOT NULL REFERENCES source_record,
    is_representative boolean NOT NULL,
    PRIMARY KEY (asset_uid, footprint_id),
    FOREIGN KEY (asset_uid, run_no, candidate_id) REFERENCES identity_admission (asset_uid, run_no, candidate_id),
    FOREIGN KEY (run_no, candidate_id, footprint_id) REFERENCES m4_candidate_member
);
-- A source record backs at most ONE admission. A candidate of another run that contains an already admitted
-- record is therefore refused: it neither inherits that identity silently nor gets a second one.
CREATE UNIQUE INDEX ux_identity_admission_member_record ON identity_admission_member (source_record_key);

CREATE FUNCTION twin_identity_admission_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    d identity_decision%ROWTYPE;
    a asset%ROWTYPE;
    c m4_candidate%ROWTYPE;
    cls text;
BEGIN
    SELECT * INTO d FROM identity_decision WHERE decision_uid = NEW.decision_uid;
    IF NOT FOUND OR d.decision <> 'admit' OR d.run_no <> NEW.run_no OR d.candidate_id <> NEW.candidate_id THEN
        RAISE EXCEPTION 'twin identity: an admission needs an admit decision for the same candidate'
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    SELECT * INTO a FROM asset WHERE asset_uid = NEW.asset_uid;
    IF NOT FOUND OR a.kind <> 'building' OR a.status <> 'active' THEN
        RAISE EXCEPTION 'twin identity: an admission creates an active building asset' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    SELECT evidence_class INTO cls FROM m4_run WHERE run_no = NEW.run_no;
    -- An asset known only from artificial data is a simulated asset (0002); real evidence is an external reference.
    IF (cls = 'artificial_test_fixture') <> (a.origin_class = 'simulated')
       OR (cls <> 'artificial_test_fixture' AND a.origin_class <> 'external_reference') THEN
        RAISE EXCEPTION 'twin identity: asset origin % does not match the evidence class % of the run', a.origin_class, cls
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    SELECT * INTO c FROM m4_candidate WHERE run_no = NEW.run_no AND candidate_id = NEW.candidate_id;
    IF NEW.geometry_sha256 <> c.geometry_sha256 OR NEW.representative_footprint_id <> c.representative_footprint_id THEN
        RAISE EXCEPTION 'twin identity: the recorded geometry basis is not the candidate''s representative geometry'
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_identity_admission_check BEFORE INSERT ON identity_admission
    FOR EACH ROW EXECUTE FUNCTION twin_identity_admission_check();

-- At COMMIT an admission is complete: every member of the candidate is recorded with its own source record, the
-- first geometry version is the candidate's geometry, and every member has its cross-reference.
CREATE FUNCTION twin_identity_admission_complete() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    want bigint;
    have bigint;
BEGIN
    SELECT count(*) INTO want FROM m4_candidate_member WHERE run_no = NEW.run_no AND candidate_id = NEW.candidate_id;
    SELECT count(*) INTO have
      FROM identity_admission_member m
      JOIN m4_source_footprint f ON f.run_no = m.run_no AND f.footprint_id = m.footprint_id
                                AND f.source_record_key = m.source_record_key AND f.source_id = m.source_id
     WHERE m.asset_uid = NEW.asset_uid;
    IF want = 0 OR have <> want THEN
        RAISE EXCEPTION 'twin identity: admission of % records % of % member source records', NEW.candidate_id, have, want
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM asset_geometry_version v JOIN m4_candidate c ON c.run_no = NEW.run_no AND c.candidate_id = NEW.candidate_id
                    WHERE v.asset_uid = NEW.asset_uid AND v.version = 1 AND v.provenance_uid = NEW.geometry_provenance_uid
                      AND ST_AsBinary(v.geom) = ST_AsBinary(c.geom)) THEN
        RAISE EXCEPTION 'twin identity: admission of % has no first geometry version equal to the candidate geometry', NEW.candidate_id
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    SELECT count(*) INTO have
      FROM identity_admission_member m
      JOIN asset_xref x ON x.asset_uid = m.asset_uid AND x.source_id = m.source_id AND x.external_id = m.source_record_key
     WHERE m.asset_uid = NEW.asset_uid;
    IF have <> want THEN
        RAISE EXCEPTION 'twin identity: admission of % has % of % source cross-references', NEW.candidate_id, have, want
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER trg_identity_admission_complete AFTER INSERT ON identity_admission
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION twin_identity_admission_complete();

-- An admit decision without its admission (and so without an asset) cannot be committed.
CREATE FUNCTION twin_identity_decision_complete() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM identity_admission a WHERE a.decision_uid = NEW.decision_uid) THEN
        RAISE EXCEPTION 'twin identity: admit decision for % has no admission record', NEW.candidate_id
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER trg_identity_decision_complete AFTER INSERT ON identity_decision
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.decision = 'admit')
    EXECUTE FUNCTION twin_identity_decision_complete();

-- A building identity that is not simulated exists only through an admission (checked at COMMIT). Simulated
-- assets (test and simulation fixtures, 0002: never a real building) and the other asset kinds — which have no
-- admission process yet — are not covered.
CREATE FUNCTION twin_asset_admission_required() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM identity_admission a WHERE a.asset_uid = NEW.asset_uid) THEN
        RAISE EXCEPTION 'twin identity: building % has no admission record — a canonical identity is created only by an admission decision',
            NEW.wsp_id USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER trg_asset_admission_required AFTER INSERT ON asset
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.kind = 'building' AND NEW.origin_class <> 'simulated')
    EXECUTE FUNCTION twin_asset_admission_required();

-- ---- lifecycle and lineage safeguards -------------------------------------------------------------------------
-- Three event types are added; every previously allowed value stays allowed.
ALTER TABLE asset_lineage DROP CONSTRAINT asset_lineage_event_type_check;
ALTER TABLE asset_lineage ADD CONSTRAINT asset_lineage_event_type_check
    CHECK (event_type IN ('split', 'merge', 'demolished', 'replaced_by', 'geometry_refined', 'extension',
                          'duplicate_correction', 'retirement', 'reinstatement'));
-- What kind of change an event records: something that happened to the structure, a better representation of
-- the same structure, or a correction of the registry itself. A duplicate correction is never a physical merge.
ALTER TABLE asset_lineage ADD COLUMN change_class text GENERATED ALWAYS AS (
    CASE WHEN event_type IN ('split', 'merge', 'demolished', 'replaced_by', 'extension') THEN 'physical_change'
         WHEN event_type = 'geometry_refined' THEN 'representation_change'
         ELSE 'administrative_correction' END) STORED;

CREATE FUNCTION twin_asset_lineage_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    missing integer;
BEGIN
    IF cardinality(NEW.from_assets) < 1 THEN
        RAISE EXCEPTION 'twin: a lineage event names at least one asset it starts from' USING ERRCODE = 'check_violation';
    END IF;
    SELECT count(*) INTO missing FROM unnest(NEW.from_assets || NEW.to_assets) u(uid)
     WHERE NOT EXISTS (SELECT 1 FROM asset a WHERE a.asset_uid = u.uid);
    IF missing > 0 THEN
        RAISE EXCEPTION 'twin: a lineage event names % asset(s) that do not exist', missing USING ERRCODE = 'foreign_key_violation';
    END IF;
    IF NEW.event_type = 'duplicate_correction'
       AND (cardinality(NEW.from_assets) <> 1 OR cardinality(NEW.to_assets) <> 1 OR NEW.from_assets = NEW.to_assets) THEN
        RAISE EXCEPTION 'twin: a duplicate correction names the duplicate (from) and the one surviving asset (to)'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.event_type IN ('retirement', 'reinstatement', 'demolished') AND cardinality(NEW.to_assets) <> 0 THEN
        RAISE EXCEPTION 'twin: a % event has no successor assets', NEW.event_type USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_asset_lineage_check BEFORE INSERT ON asset_lineage
    FOR EACH ROW EXECUTE FUNCTION twin_asset_lineage_check();

-- An admitted asset leaves 'active' once; only a retirement can be undone. Once it is not active, neither its
-- status nor the date its validity ended is rewritten. (The M2 guard already restricts an UPDATE to status /
-- valid_to and refuses every DELETE, for every asset.)
CREATE FUNCTION twin_asset_lifecycle_check() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.status <> 'active'
       AND (NEW.status IS DISTINCT FROM OLD.status OR NEW.valid_to IS DISTINCT FROM OLD.valid_to)
       AND NOT (OLD.status = 'retired' AND NEW.status = 'active')
       AND EXISTS (SELECT 1 FROM identity_admission a WHERE a.asset_uid = OLD.asset_uid) THEN
        RAISE EXCEPTION 'twin identity: % is % — a final state; its identifier is never reused or revived', OLD.wsp_id, OLD.status
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_asset_lifecycle_check BEFORE UPDATE ON asset
    FOR EACH ROW EXECUTE FUNCTION twin_asset_lifecycle_check();

-- … and the change is explained: a lineage event of the matching kind, naming the asset, in the same transaction.
CREATE FUNCTION twin_asset_status_lineage() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    kinds text[];
BEGIN
    IF NOT EXISTS (SELECT 1 FROM identity_admission a WHERE a.asset_uid = NEW.asset_uid) THEN
        RETURN NULL;
    END IF;
    kinds := CASE NEW.status WHEN 'demolished' THEN ARRAY['demolished']
                             WHEN 'merged' THEN ARRAY['merge']
                             WHEN 'split' THEN ARRAY['split']
                             WHEN 'retired' THEN ARRAY['retirement', 'duplicate_correction', 'replaced_by']
                             ELSE ARRAY['reinstatement'] END;
    IF NOT EXISTS (SELECT 1 FROM asset_lineage l
                    WHERE l.recorded_at = transaction_timestamp() AND l.event_type = ANY (kinds)
                      AND NEW.asset_uid = ANY (l.from_assets)) THEN
        RAISE EXCEPTION 'twin identity: status % of % needs a lineage event (%) recorded in the same transaction',
            NEW.status, NEW.wsp_id, array_to_string(kinds, ' | ') USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER trg_asset_status_lineage AFTER UPDATE OF status ON asset
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.status IS DISTINCT FROM OLD.status)
    EXECUTE FUNCTION twin_asset_status_lineage();

-- ---- match validation: persistence and measurement (no labels exist; nothing is validated) ---------------------
CREATE TABLE match_label_set (
    label_set_id    text PRIMARY KEY CHECK (label_set_id ~ '^[a-z][a-z0-9_.-]*$'),
    run_no          integer NOT NULL REFERENCES m4_run,
    reference_class text NOT NULL CHECK (reference_class IN ('independent_reference', 'review_queue', 'artificial_test_fixture')),
    description     text NOT NULL,
    sampling_design jsonb NOT NULL DEFAULT '{}',
    created_at      timestamptz NOT NULL DEFAULT now(),
    created_by      text NOT NULL DEFAULT session_user
);

-- A label says what a pair of source footprints IS, by someone who looked: it refers to footprints, and to the
-- pair M4 evaluated when there is one. No pair evidence is invented for pairs M4 never evaluated (pair_id NULL).
CREATE TABLE match_label (
    label_uid      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    label_set_id   text NOT NULL REFERENCES match_label_set,
    run_no         integer NOT NULL,
    a_footprint_id text NOT NULL,
    b_footprint_id text NOT NULL,
    pair_id        text,
    county_key     text NOT NULL,
    label          text NOT NULL CHECK (label IN ('same', 'different', 'split', 'merge', 'not_a_building')),
    labelled_by    text NOT NULL CHECK (labelled_by <> ''),
    evidence_ref   text NOT NULL CHECK (evidence_ref <> ''),
    labelled_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (label_set_id, a_footprint_id, b_footprint_id),
    FOREIGN KEY (run_no, a_footprint_id) REFERENCES m4_footprint_key,
    FOREIGN KEY (run_no, b_footprint_id) REFERENCES m4_footprint_key,
    FOREIGN KEY (run_no, pair_id) REFERENCES m4_match_pair,
    CHECK (a_footprint_id < b_footprint_id)
);

-- Per label set and county: how many labelled pairs, how the 'likely_same' band did against the labels.
-- These are measurements. Whether they meet a criterion is decided against approved criteria (match_validation).
CREATE VIEW v_match_label_measure AS
SELECT s.label_set_id, s.reference_class, r.processing_run_id, l.county_key,
       count(*) AS labelled_pairs,
       count(*) FILTER (WHERE p.match_band = 'likely_same') AS auto_band_pairs,
       count(*) FILTER (WHERE p.match_band = 'likely_same' AND l.label = 'same') AS auto_band_same,
       count(*) FILTER (WHERE l.label = 'same') AS labelled_same,
       count(*) FILTER (WHERE l.pair_id IS NULL) AS labelled_pairs_not_evaluated_by_m4,
       (count(*) FILTER (WHERE p.match_band = 'likely_same' AND l.label = 'same'))::double precision
           / nullif(count(*) FILTER (WHERE p.match_band = 'likely_same'), 0) AS auto_merge_precision,
       (count(*) FILTER (WHERE p.match_band = 'likely_same' AND l.label = 'same'))::double precision
           / nullif(count(*) FILTER (WHERE l.label = 'same'), 0) AS match_recall
  FROM match_label l
  JOIN match_label_set s ON s.label_set_id = l.label_set_id
  JOIN m4_run r ON r.run_no = l.run_no
  LEFT JOIN m4_match_pair p ON p.run_no = l.run_no AND p.pair_id = l.pair_id
 GROUP BY s.label_set_id, s.reference_class, r.processing_run_id, l.county_key;

-- ---- read views -----------------------------------------------------------------------------------------------
-- Every candidate with its identity state; a candidate without a decision is simply a candidate.
CREATE VIEW v_candidate_identity AS
SELECT c.run_no, r.processing_run_id, r.evidence_class, c.candidate_id, c.county_key, c.candidate_status AS m4_candidate_status,
       c.review_required, c.member_count, c.n_sources,
       CASE d.decision WHEN 'admit' THEN 'admitted' WHEN 'reject' THEN 'rejected'
                       WHEN 'hold_unresolved' THEN 'unresolved' ELSE 'candidate' END AS identity_state,
       d.decision_uid, d.decision AS last_decision, d.basis, d.reason, d.decided_at, d.actor, d.actor_kind,
       a.asset_uid, s.wsp_id, s.status AS asset_status
  FROM m4_candidate c
  JOIN m4_run r ON r.run_no = c.run_no
  LEFT JOIN LATERAL (SELECT * FROM identity_decision x WHERE x.run_no = c.run_no AND x.candidate_id = c.candidate_id
                      ORDER BY x.decision_seq DESC LIMIT 1) d ON true
  LEFT JOIN identity_admission a ON a.run_no = c.run_no AND a.candidate_id = c.candidate_id
  LEFT JOIN asset s ON s.asset_uid = a.asset_uid;

-- An admission with everything that explains it.
CREATE VIEW v_identity_admission AS
SELECT s.wsp_id, a.asset_uid, s.kind, s.status AS asset_status, s.origin_class, r.processing_run_id, r.evidence_class,
       a.candidate_id, a.idempotency_key, a.request_sha256, a.geometry_basis, a.geometry_sha256,
       a.representative_footprint_id, a.geometry_provenance_uid, a.admitted_at,
       d.decision_uid, d.basis, d.reason, d.policy_id, d.policy_version, d.actor, d.actor_kind, d.evidence, d.decided_at,
       (SELECT count(*) FROM identity_admission_member m WHERE m.asset_uid = a.asset_uid) AS member_records
  FROM identity_admission a
  JOIN asset s ON s.asset_uid = a.asset_uid
  JOIN identity_decision d ON d.decision_uid = a.decision_uid
  JOIN m4_run r ON r.run_no = a.run_no;

-- ---- guards ---------------------------------------------------------------------------------------------------
CREATE TRIGGER trg_wsp_identity_ledger_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON wsp_identity_ledger
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_identity_decision_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON identity_decision
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_identity_admission_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON identity_admission
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_identity_admission_member_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON identity_admission_member
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_match_label_set_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON match_label_set
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_match_label_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON match_label
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
