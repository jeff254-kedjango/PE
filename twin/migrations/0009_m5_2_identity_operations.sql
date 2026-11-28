-- twin 0009 — M5.2 Workstream 1: permanent identity operations, persistent matching, adjudication, lifecycle
-- attribution, and the property hierarchy.
--
-- What it adds (everything is additive; no table, column, index, trigger or grant of 0001–0008 is removed):
--   1. reconciliation     identity_resolution(+_member): the explicit link from a run-scoped M4 candidate to the
--                         permanent asset it IS — without creating a second identity (11 §11: "M5.2 defines the
--                         explicit continuity link");
--   2. matching           twin_match_evaluate(): the 04 §3.3 features in EPSG:32737, for any pair of geometries;
--                         match_run / match_proposal: persistent, version-bound, NON-AUTHORITATIVE proposals;
--   3. adjudication       adjudication_request (what an authenticated reviewer submitted — the ONLY table the
--                         narrow twin_reviewer credential may write) and identity_adjudication (the authoritative
--                         decision and what it changed, written by the worker that applies it);
--   4. lifecycle          asset_lineage gains the acting subject, the request it follows from and two event
--                         types (a source reference added / removed); ONE current geometry version per asset;
--   5. property hierarchy asset_registration (parcels, building parts, dwellings: provenance is mandatory) and
--                         asset_hierarchy (bi-temporal parent–child relations; dwellings are restricted);
--   6. attributes         v_attribute_current: the 04 §5 precedence view with has_conflict;
--   7. audit              restricted_access_audit: every read of restricted (C3) records through the API.
--
-- Two functions of 0007 / 0008 are RE-DEFINED with CREATE OR REPLACE (the migration files and their checksums
-- are untouched; the triggers that call them are unchanged):
--   * twin_asset_xref_source_record_check (0008) is WIDENED by one case: a cross-reference to a source record
--     may also be written for a record named in an identity_resolution of that asset that follows from an applied
--     'same' adjudication. Every case 0008 accepted is still accepted; everything else is still refused;
--   * twin_asset_lineage_check (0007) is NARROWED for event shapes M5.1 never produced: a split has one parent
--     and at least two new assets, a merge one resulting asset, a refinement or extension keeps the identity, a
--     replacement names one new asset. Every event M5.1's lifecycle operations write is still accepted.
-- One trigger is ADDED to a table of 0007 (identity_admission): a candidate that was resolved to an existing
-- asset cannot also be admitted as a second one.
--
-- Nothing here approves a policy, a threshold or a validation: none is installed. Bands and rules are the
-- PROVISIONAL, UNCALIBRATED rule baseline of 04 §3.3 / M4; a proposal is never an identity decision.

-- =====================================================================================================================
-- 1. Matching features (04 §3.3) — one definition, used by registration (issuance guard) and by the matcher
-- =====================================================================================================================
-- Prepares one geometry for metric comparison. Returns the polygonal part in EPSG:32737 and what was done to it;
-- `usable` is false with a `reason` when the geometry cannot be compared (NULL, empty, unknown SRID, not areal).
CREATE FUNCTION twin_match_prepare(g geometry, OUT geom geometry, OUT ops text[], OUT usable boolean, OUT reason text)
LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE AS $$
BEGIN
    ops := ARRAY[]::text[];
    usable := false;
    IF g IS NULL THEN
        reason := 'null_geometry'; RETURN;
    END IF;
    IF ST_IsEmpty(g) THEN
        reason := 'empty_geometry'; RETURN;
    END IF;
    IF ST_SRID(g) = 0 THEN
        reason := 'unknown_srid'; RETURN;                    -- never guessed: a wrong CRS gives wrong metres
    END IF;
    IF NOT ST_IsValid(g) THEN
        g := ST_MakeValid(g);
        ops := array_append(ops, 'made_valid'::text);
    END IF;
    IF ST_SRID(g) <> 32737 THEN
        ops := array_append(ops, 'transformed_from_epsg_' || ST_SRID(g)::text);
        g := ST_Transform(g, 32737);
    END IF;
    g := ST_CollectionExtract(g, 3);                         -- polygons only: a point or a line has no footprint
    IF g IS NULL OR ST_IsEmpty(g) THEN
        reason := 'no_areal_geometry'; RETURN;
    END IF;
    IF ST_NumGeometries(g) > 1 THEN
        ops := array_append(ops, 'multipart'::text);
    END IF;
    IF NOT ST_IsValid(g) THEN
        g := ST_CollectionExtract(ST_MakeValid(g), 3);
        ops := array_append(ops, 'made_valid_after_transform'::text);
    END IF;
    IF ST_Area(g) <= 0 THEN
        reason := 'zero_area'; RETURN;
    END IF;
    geom := g;
    usable := true;
END $$;

-- The features, the rule that classifies the pair and its band. `cfg` carries the thresholds (all PROVISIONAL):
--   match_iou, match_centroid_m, containment_overlap, partial_iou, conflict_hausdorff_m, band_auto, band_review,
--   height_tolerance_m, height_tolerance_fraction.
-- Heights and source confidences are optional evidence: a missing value is 'not_available', never a disagreement.
CREATE FUNCTION twin_match_evaluate(a geometry, b geometry, cfg jsonb,
                                    a_height_m double precision DEFAULT NULL, b_height_m double precision DEFAULT NULL,
                                    a_confidence double precision DEFAULT NULL, b_confidence double precision DEFAULT NULL)
RETURNS jsonb LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE AS $$
DECLARE
    pa record;
    pb record;
    a_area double precision;
    b_area double precision;
    inter double precision;
    iou double precision;
    ovs double precision;
    cd double precision;
    hd double precision;
    rule text;
    score double precision;
    band text;
    height text := 'not_available';
    t_iou double precision := coalesce((cfg ->> 'match_iou')::double precision, 0.5);
    t_cd double precision := coalesce((cfg ->> 'match_centroid_m')::double precision, 3.0);
    t_cov double precision := coalesce((cfg ->> 'containment_overlap')::double precision, 0.5);
    t_part double precision := coalesce((cfg ->> 'partial_iou')::double precision, 0.2);
    t_hd double precision := coalesce((cfg ->> 'conflict_hausdorff_m')::double precision, 5.0);
    b_auto double precision := coalesce((cfg ->> 'band_auto')::double precision, 0.85);
    b_review double precision := coalesce((cfg ->> 'band_review')::double precision, 0.5);
    h_abs double precision := coalesce((cfg ->> 'height_tolerance_m')::double precision, 3.0);
    h_rel double precision := coalesce((cfg ->> 'height_tolerance_fraction')::double precision, 0.2);
    base jsonb;
BEGIN
    SELECT * INTO pa FROM twin_match_prepare(a);
    SELECT * INTO pb FROM twin_match_prepare(b);
    base := jsonb_build_object('metric_crs', 'EPSG:32737', 'a_geometry_ops', to_jsonb(pa.ops), 'b_geometry_ops', to_jsonb(pb.ops),
                               'a_source_confidence', a_confidence, 'b_source_confidence', b_confidence,
                               'a_height_m', a_height_m, 'b_height_m', b_height_m);
    IF NOT pa.usable OR NOT pb.usable THEN
        RETURN base || jsonb_build_object('comparable', false,
                                          'not_comparable_reason', coalesce('a:' || pa.reason, 'b:' || pb.reason),
                                          'rule', 'not_comparable', 'score', NULL, 'band', 'not_comparable',
                                          'height_agreement', 'not_available');
    END IF;
    a_area := ST_Area(pa.geom);
    b_area := ST_Area(pb.geom);
    inter := ST_Area(ST_Intersection(pa.geom, pb.geom));
    iou := inter / (a_area + b_area - inter);
    ovs := inter / least(a_area, b_area);
    cd := ST_Distance(ST_Centroid(pa.geom), ST_Centroid(pb.geom));
    hd := ST_HausdorffDistance(pa.geom, pb.geom);          -- discrete, over the vertices (as M4's m4_hausdorff)
    IF a_height_m IS NOT NULL AND b_height_m IS NOT NULL THEN
        height := CASE WHEN abs(a_height_m - b_height_m) <= greatest(h_abs, h_rel * greatest(a_height_m, b_height_m))
                       THEN 'agree' ELSE 'disagree' END;
    END IF;
    IF inter <= 0 THEN
        rule := 'R0_no_overlap'; score := 0.0;
    ELSIF iou >= t_iou AND cd <= t_cd THEN
        rule := 'R1_iou_and_centroid'; score := 0.90;
    ELSIF iou >= t_iou THEN
        rule := 'R2_iou_only'; score := 0.70;
    ELSIF ovs >= t_cov THEN
        rule := 'R3_containment'; score := 0.50;
    ELSIF iou >= t_part THEN
        rule := 'R4_partial_overlap'; score := 0.30;
    ELSE
        rule := 'R5_marginal_overlap'; score := 0.10;
    END IF;
    band := CASE WHEN score >= b_auto THEN 'auto_match_band' WHEN score >= b_review THEN 'review_band' ELSE 'distinct_band' END;
    -- A height that disagrees is evidence against 'same': the pair is never left in the automatic band.
    IF height = 'disagree' AND band = 'auto_match_band' THEN
        band := 'review_band';
    END IF;
    RETURN base || jsonb_build_object(
        'comparable', true, 'a_area_m2', a_area, 'b_area_m2', b_area, 'intersection_m2', inter,
        'iou', iou, 'overlap_of_smaller', ovs, 'a_covered_fraction', inter / a_area, 'b_covered_fraction', inter / b_area,
        'centroid_distance_m', cd, 'hausdorff_m', hd, 'area_ratio', least(a_area, b_area) / greatest(a_area, b_area),
        'height_agreement', height,
        'geometry_conflict', ovs >= t_cov AND (iou < t_iou OR cd > t_cd OR hd > t_hd),
        'rule', rule, 'score', score, 'band', band);
END $$;

-- The geometry an asset has now: the ONE version that was not superseded (a refinement closes the version it
-- replaces in the same transaction). The index makes "current" a property of the table, and lets a spatial
-- predicate reach the GiST index through the view.
CREATE UNIQUE INDEX ux_asset_geometry_current ON asset_geometry_version (asset_uid) WHERE superseded_at IS NULL;
CREATE VIEW v_asset_current_geometry AS
SELECT v.asset_uid, v.version, v.geom, v.provenance_uid, v.valid_from, v.recorded_at,
       encode(sha256(ST_AsEWKB(v.geom)), 'hex') AS geometry_sha256
  FROM asset_geometry_version v
 WHERE v.superseded_at IS NULL;

-- What a proposal or a decision is ABOUT, as one value: the two subjects in the exact state that was compared.
--   a_identity  a candidate: its member source-record keys, sorted and joined by ',' (a key hashes the source, its
--               release, the file and the record — another release gives other keys);
--               an asset: '<asset_uid>:<geometry version>'
-- The method and its configuration are deliberately NOT part of it: a decision is about evidence, not about a score.
CREATE FUNCTION twin_evidence_fingerprint(p_kind text, p_a_identity text, p_a_geometry_sha256 text, p_b_asset_uid uuid,
                                          p_b_geometry_version integer, p_b_geometry_sha256 text)
RETURNS text LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT encode(sha256(convert_to(p_kind || '|' || p_a_identity || '|' || p_a_geometry_sha256 || '|' || p_b_asset_uid::text
                                    || '|' || p_b_geometry_version::text || '|' || p_b_geometry_sha256, 'UTF8')), 'hex')
$$;

CREATE FUNCTION twin_candidate_records_key(p_run_no integer, p_candidate_id text) RETURNS text LANGUAGE sql STABLE AS $$
    SELECT coalesce(string_agg(f.source_record_key, ',' ORDER BY f.source_record_key), '')
      FROM m4_candidate_member m
      JOIN m4_source_footprint f ON f.run_no = m.run_no AND f.footprint_id = m.footprint_id
     WHERE m.run_no = p_run_no AND m.candidate_id = p_candidate_id
$$;

-- =====================================================================================================================
-- 2. Matching runs and proposals
-- =====================================================================================================================
CREATE TABLE match_run (
    match_run_uid uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    method_id     text NOT NULL CHECK (method_id <> ''),
    config        jsonb NOT NULL,
    config_sha256 text NOT NULL CHECK (config_sha256 ~ '^[0-9a-f]{64}$'),
    run_no        integer REFERENCES m4_run,          -- the run whose candidates were evaluated (NULL: assets only)
    scope         jsonb NOT NULL,
    started_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
    started_by    text NOT NULL DEFAULT session_user,
    completed_at  timestamptz,
    summary       jsonb,
    CHECK ((completed_at IS NULL) = (summary IS NULL))
);

-- A proposal says what the EVIDENCE suggests about two subjects — a candidate and an asset, or two assets. It is
-- never an identity decision (`authority` is a constant) and it is bound to the exact evidence it was computed
-- from: `evidence_fingerprint` hashes the subject records, the geometry hashes and the asset geometry versions.
-- The same evidence, method and configuration give the same row (UNIQUE): a repeated run stores nothing.
CREATE TABLE match_proposal (
    proposal_uid            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    proposal_seq            bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    match_run_uid           uuid NOT NULL REFERENCES match_run,
    proposal_kind           text NOT NULL CHECK (proposal_kind IN ('candidate_asset', 'asset_asset')),
    run_no                  integer,
    candidate_id            text,
    a_asset_uid             uuid REFERENCES asset,
    b_asset_uid             uuid NOT NULL REFERENCES asset,
    county_key              text,
    a_geometry_version      integer,                    -- when A is an asset
    a_geometry_sha256       text NOT NULL,
    b_geometry_version      integer NOT NULL,
    b_geometry_sha256       text NOT NULL,
    a_source_records        jsonb NOT NULL,             -- [{source_record_key, source_id, source_release, footprint_id, native id}]
    b_source_records        jsonb NOT NULL,
    pair_key                text NOT NULL CHECK (pair_key ~ '^[0-9a-f]{64}$'),             -- the two subjects, whatever their versions
    evidence_fingerprint    text NOT NULL CHECK (evidence_fingerprint ~ '^[0-9a-f]{64}$'),
    features                jsonb NOT NULL,
    m4_pairs                jsonb NOT NULL DEFAULT '[]',   -- the pairs M4 itself evaluated between the two subjects' footprints
    relationship            text NOT NULL CHECK (relationship IN ('one_to_one', 'one_to_many', 'many_to_one', 'many_to_many')),
    rule                    text NOT NULL,
    score                   double precision CHECK (score BETWEEN 0 AND 1),               -- NULL: not comparable
    score_kind              text NOT NULL DEFAULT 'rule_baseline_uncalibrated'
                            CHECK (score_kind = 'rule_baseline_uncalibrated'),            -- never a calibrated probability
    band                    text NOT NULL CHECK (band IN ('auto_match_band', 'review_band', 'distinct_band', 'not_comparable')),
    proposed_relation       text NOT NULL CHECK (proposed_relation IN ('match', 'non_match', 'undetermined')),
    review_required         boolean NOT NULL,
    authority               text NOT NULL DEFAULT 'non_authoritative_proposal'
                            CHECK (authority = 'non_authoritative_proposal'),
    method_id               text NOT NULL,
    config_sha256           text NOT NULL,
    supersedes_proposal_uid uuid REFERENCES match_proposal,
    prior_adjudication_uid  uuid,                       -- the decision made on EARLIER evidence of these subjects (FK below)
    created_at              timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (evidence_fingerprint, method_id, config_sha256),
    FOREIGN KEY (run_no, candidate_id) REFERENCES m4_candidate,
    CHECK ((proposal_kind = 'candidate_asset') = (run_no IS NOT NULL AND candidate_id IS NOT NULL AND a_asset_uid IS NULL)),
    CHECK ((proposal_kind = 'asset_asset') = (a_asset_uid IS NOT NULL AND a_geometry_version IS NOT NULL)),
    CHECK (a_asset_uid IS NULL OR a_asset_uid <> b_asset_uid),
    CHECK ((band = 'not_comparable') = (score IS NULL)),
    -- Conservative operating mode: whatever looks like a match is reviewed — the automatic band enables nothing.
    CHECK (proposed_relation <> 'match' OR review_required)
);
CREATE INDEX ix_match_proposal_pair ON match_proposal (pair_key, proposal_seq DESC);
CREATE INDEX ix_match_proposal_candidate ON match_proposal (run_no, candidate_id) WHERE candidate_id IS NOT NULL;
CREATE INDEX ix_match_proposal_b ON match_proposal (b_asset_uid);
CREATE INDEX ix_match_proposal_a ON match_proposal (a_asset_uid) WHERE a_asset_uid IS NOT NULL;
CREATE INDEX ix_match_proposal_queue ON match_proposal (proposal_seq) WHERE review_required;

-- =====================================================================================================================
-- 3. Adjudication
-- =====================================================================================================================
-- What a reviewer submitted, as authenticated and authorised by the API (Weespas session authority). This is the
-- only table the twin_reviewer credential can write: it can ask for a decision, it cannot change an identity.
CREATE TABLE adjudication_request (
    request_uid            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    idempotency_key        text NOT NULL UNIQUE CHECK (length(idempotency_key) BETWEEN 8 AND 200),
    request_sha256         text NOT NULL CHECK (request_sha256 ~ '^[0-9a-f]{64}$'),
    proposal_uid           uuid NOT NULL REFERENCES match_proposal,
    evidence_fingerprint   text NOT NULL,          -- the evidence the reviewer looked at
    outcome                text NOT NULL CHECK (outcome IN ('same', 'different', 'split', 'merge', 'not_a_building')),
    merge_kind             text CHECK (merge_kind IN ('duplicate_correction', 'physical_merge')),
    reason                 text NOT NULL CHECK (length(btrim(reason)) >= 3),
    payload                jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(payload) = 'object'),
    reviewer_subject       text NOT NULL CHECK (reviewer_subject <> ''),      -- Weespas subject id, never a name
    reviewer_role          text NOT NULL CHECK (reviewer_role <> ''),
    authorization_evidence jsonb NOT NULL CHECK (jsonb_typeof(authorization_evidence) = 'object'),
    submitted_at           timestamptz NOT NULL DEFAULT clock_timestamp(),
    recorded_by            text NOT NULL DEFAULT session_user,
    CHECK ((outcome = 'merge') = (merge_kind IS NOT NULL))
);
CREATE INDEX ix_adjudication_request_proposal ON adjudication_request (proposal_uid);

CREATE FUNCTION twin_adjudication_request_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    fp text;
BEGIN
    SELECT evidence_fingerprint INTO fp FROM match_proposal WHERE proposal_uid = NEW.proposal_uid;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'twin adjudication: no match proposal %', NEW.proposal_uid USING ERRCODE = 'foreign_key_violation';
    END IF;
    -- Version-bound: a decision is about the evidence the reviewer saw, not about whatever is current.
    IF fp <> NEW.evidence_fingerprint THEN
        RAISE EXCEPTION 'twin adjudication: the request names other evidence than proposal % was computed from', NEW.proposal_uid
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_adjudication_request_check BEFORE INSERT ON adjudication_request
    FOR EACH ROW EXECUTE FUNCTION twin_adjudication_request_check();

-- The decision: one per request. 'applied' = it is authoritative and `after_state` is what it changed; 'refused'
-- = the registry rules did not allow it (nothing changed; the reason is recorded, the request stays on file).
CREATE TABLE identity_adjudication (
    adjudication_uid     uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    adjudication_seq     bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    request_uid          uuid NOT NULL UNIQUE REFERENCES adjudication_request,
    proposal_uid         uuid NOT NULL REFERENCES match_proposal,
    evidence_fingerprint text NOT NULL,
    outcome              text NOT NULL CHECK (outcome IN ('same', 'different', 'split', 'merge', 'not_a_building')),
    merge_kind           text CHECK (merge_kind IN ('duplicate_correction', 'physical_merge')),
    status               text NOT NULL CHECK (status IN ('applied', 'refused')),
    refusal              text,
    reason               text NOT NULL,
    reviewer_subject     text NOT NULL,
    reviewer_role        text NOT NULL,
    evidence             jsonb NOT NULL,     -- source records, releases, geometry versions, features, method, config — as decided
    before_state         jsonb NOT NULL,
    after_state          jsonb NOT NULL,
    lineage_event_uids   uuid[] NOT NULL DEFAULT '{}',
    affected_assets      uuid[] NOT NULL DEFAULT '{}',
    decided_at           timestamptz NOT NULL DEFAULT clock_timestamp(),
    applied_by           text NOT NULL DEFAULT session_user,
    CHECK ((status = 'refused') = (refusal IS NOT NULL))
);
-- One authoritative decision per state of the evidence: a second, conflicting submission cannot be applied.
CREATE UNIQUE INDEX ux_identity_adjudication_applied ON identity_adjudication (evidence_fingerprint) WHERE status = 'applied';
CREATE INDEX ix_identity_adjudication_proposal ON identity_adjudication (proposal_uid);
CREATE INDEX ix_identity_adjudication_assets ON identity_adjudication USING gin (affected_assets);

ALTER TABLE match_proposal ADD CONSTRAINT match_proposal_prior_adjudication_fkey
    FOREIGN KEY (prior_adjudication_uid) REFERENCES identity_adjudication;

CREATE FUNCTION twin_identity_adjudication_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    r adjudication_request%ROWTYPE;
BEGIN
    SELECT * INTO r FROM adjudication_request WHERE request_uid = NEW.request_uid;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'twin adjudication: no request %', NEW.request_uid USING ERRCODE = 'foreign_key_violation';
    END IF;
    -- A decision is exactly what was requested, by whom it was requested, on the evidence that was reviewed.
    IF r.proposal_uid <> NEW.proposal_uid OR r.evidence_fingerprint <> NEW.evidence_fingerprint OR r.outcome <> NEW.outcome
       OR r.merge_kind IS DISTINCT FROM NEW.merge_kind OR r.reviewer_subject <> NEW.reviewer_subject
       OR r.reviewer_role <> NEW.reviewer_role OR r.reason <> NEW.reason THEN
        RAISE EXCEPTION 'twin adjudication: the decision differs from request %', NEW.request_uid
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_identity_adjudication_check BEFORE INSERT ON identity_adjudication
    FOR EACH ROW EXECUTE FUNCTION twin_identity_adjudication_check();

-- =====================================================================================================================
-- 4. Reconciliation: a candidate that IS an existing asset
-- =====================================================================================================================
--   source_record_identity   every member source record of the candidate already has an open cross-reference on the
--                            asset (the same records seen again in another run): nothing is added, nothing is minted;
--   adjudicated_same         an applied 'same' adjudication: the candidate's records are registered on the asset.
CREATE TABLE identity_resolution (
    run_no           integer NOT NULL,
    candidate_id     text NOT NULL,
    asset_uid        uuid NOT NULL REFERENCES asset,
    resolution_kind  text NOT NULL CHECK (resolution_kind IN ('source_record_identity', 'adjudicated_same')),
    adjudication_request_uid uuid UNIQUE REFERENCES adjudication_request,   -- the reviewed request it follows from
    basis            jsonb NOT NULL,
    actor            text NOT NULL CHECK (actor <> ''),
    actor_kind       text NOT NULL CHECK (actor_kind IN ('system', 'reviewer')),
    resolved_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
    recorded_by      text NOT NULL DEFAULT session_user,
    PRIMARY KEY (run_no, candidate_id),              -- a candidate resolves to ONE asset
    UNIQUE (asset_uid, run_no, candidate_id),
    FOREIGN KEY (run_no, candidate_id) REFERENCES m4_candidate,
    CHECK ((resolution_kind = 'adjudicated_same') = (adjudication_request_uid IS NOT NULL)),
    CHECK ((resolution_kind = 'adjudicated_same') = (actor_kind = 'reviewer'))
);
CREATE INDEX ix_identity_resolution_asset ON identity_resolution (asset_uid);

CREATE TABLE identity_resolution_member (
    asset_uid         uuid NOT NULL,
    run_no            integer NOT NULL,
    candidate_id      text NOT NULL,
    footprint_id      text NOT NULL,
    source_id         text NOT NULL REFERENCES data_source,
    source_record_key text NOT NULL REFERENCES source_record,
    reference_state   text NOT NULL CHECK (reference_state IN ('already_referenced', 'reference_added')),
    PRIMARY KEY (run_no, candidate_id, footprint_id),
    FOREIGN KEY (asset_uid, run_no, candidate_id) REFERENCES identity_resolution (asset_uid, run_no, candidate_id),
    FOREIGN KEY (run_no, candidate_id, footprint_id) REFERENCES m4_candidate_member
);
CREATE INDEX ix_identity_resolution_member_record ON identity_resolution_member (source_record_key);

CREATE FUNCTION twin_identity_resolution_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    st text;
    a  asset%ROWTYPE;
BEGIN
    -- The same lock as a decision about the candidate (0007): admission and resolution exclude each other.
    PERFORM pg_advisory_xact_lock(hashtextextended('twin.identity.candidate:' || NEW.run_no || ':' || NEW.candidate_id, 0));
    st := twin_candidate_state(NEW.run_no, NEW.candidate_id);
    IF st IN ('admitted', 'rejected') THEN
        RAISE EXCEPTION 'twin identity: candidate % is % and cannot be resolved to an existing asset', NEW.candidate_id, st
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM m4_import i WHERE i.run_no = NEW.run_no AND i.import_kind = 'evidence_load'
                                               AND i.completed_at IS NOT NULL) THEN
        RAISE EXCEPTION 'twin identity: the evidence import of the run of candidate % is not complete', NEW.candidate_id
            USING ERRCODE = 'restrict_violation';
    END IF;
    SELECT * INTO a FROM asset WHERE asset_uid = NEW.asset_uid;
    IF NOT FOUND OR a.kind <> 'building' OR a.status <> 'active' THEN
        RAISE EXCEPTION 'twin identity: a candidate is resolved to an ACTIVE building asset' USING ERRCODE = 'restrict_violation';
    END IF;
    -- A reviewer's 'same' must be about exactly this candidate and this asset (the decision itself is checked
    -- at COMMIT: twin_identity_resolution_complete).
    IF NEW.resolution_kind = 'adjudicated_same' AND NOT EXISTS (
            SELECT 1 FROM adjudication_request q JOIN match_proposal p ON p.proposal_uid = q.proposal_uid
             WHERE q.request_uid = NEW.adjudication_request_uid AND q.outcome = 'same' AND p.run_no = NEW.run_no
               AND p.candidate_id = NEW.candidate_id AND p.b_asset_uid = NEW.asset_uid) THEN
        RAISE EXCEPTION 'twin identity: resolving % as the same building needs a reviewed ''same'' request about this candidate and asset',
            NEW.candidate_id USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_identity_resolution_check BEFORE INSERT ON identity_resolution
    FOR EACH ROW EXECUTE FUNCTION twin_identity_resolution_check();

-- At COMMIT the resolution is complete: every member record of the candidate is listed and each has an OPEN
-- cross-reference on the asset. For 'source_record_identity' none of them may have been added by the resolution.
CREATE FUNCTION twin_identity_resolution_complete() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    want bigint;
    have bigint;
BEGIN
    SELECT count(*) INTO want FROM m4_candidate_member WHERE run_no = NEW.run_no AND candidate_id = NEW.candidate_id;
    SELECT count(*) INTO have
      FROM identity_resolution_member m
      JOIN m4_source_footprint f ON f.run_no = m.run_no AND f.footprint_id = m.footprint_id
                                AND f.source_record_key = m.source_record_key AND f.source_id = m.source_id
      JOIN asset_xref x ON x.asset_uid = m.asset_uid AND x.source_id = m.source_id AND x.external_id = m.source_record_key
                       AND x.valid_to IS NULL
     WHERE m.run_no = NEW.run_no AND m.candidate_id = NEW.candidate_id AND m.asset_uid = NEW.asset_uid;
    IF want = 0 OR have <> want THEN
        RAISE EXCEPTION 'twin identity: resolution of % has % of % member records referenced on the asset', NEW.candidate_id, have, want
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF NEW.resolution_kind = 'source_record_identity' AND EXISTS (
            SELECT 1 FROM identity_resolution_member m WHERE m.run_no = NEW.run_no AND m.candidate_id = NEW.candidate_id
                                                          AND m.reference_state <> 'already_referenced') THEN
        RAISE EXCEPTION 'twin identity: a resolution by source-record identity adds no cross-reference (candidate %)', NEW.candidate_id
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF NEW.resolution_kind = 'adjudicated_same' AND NOT EXISTS (
            SELECT 1 FROM identity_adjudication d WHERE d.request_uid = NEW.adjudication_request_uid AND d.status = 'applied'
                                                    AND d.outcome = 'same') THEN
        RAISE EXCEPTION 'twin identity: resolution of % has no applied ''same'' adjudication', NEW.candidate_id
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER trg_identity_resolution_complete AFTER INSERT ON identity_resolution
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION twin_identity_resolution_complete();

-- A candidate that was resolved to an existing asset is not admitted as a second one (and the other way round:
-- twin_identity_resolution_check refuses an admitted candidate). Both run under the candidate's advisory lock.
CREATE FUNCTION twin_identity_admission_not_resolved() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    w text;
BEGIN
    SELECT s.wsp_id INTO w FROM identity_resolution r JOIN asset s ON s.asset_uid = r.asset_uid
     WHERE r.run_no = NEW.run_no AND r.candidate_id = NEW.candidate_id;
    IF FOUND THEN
        RAISE EXCEPTION 'twin identity: candidate % is already resolved to % and cannot be admitted as another asset', NEW.candidate_id, w
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_identity_admission_not_resolved BEFORE INSERT ON identity_admission
    FOR EACH ROW EXECUTE FUNCTION twin_identity_admission_not_resolved();

-- 0008 rule 3, widened by ONE case: the record is named by a resolution of this asset that follows from an
-- applied 'same' adjudication. Everything else is as in 0008.
CREATE OR REPLACE FUNCTION twin_asset_xref_source_record_check() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.external_id NOT LIKE 'srk1:%' THEN
        RETURN NEW;
    END IF;
    -- written by an admission: the record is one the admission of this very asset rested on …
    IF EXISTS (SELECT 1 FROM identity_admission_member m
                WHERE m.asset_uid = NEW.asset_uid AND m.source_record_key = NEW.external_id AND m.source_id = NEW.source_id) THEN
        RETURN NEW;
    END IF;
    -- … or carried over by a duplicate correction recorded in this transaction, from an asset that held it …
    IF EXISTS (SELECT 1 FROM asset_lineage l
                WHERE l.event_type = 'duplicate_correction' AND l.recorded_at = transaction_timestamp()
                  AND NEW.asset_uid = ANY (l.to_assets)
                  AND EXISTS (SELECT 1 FROM asset_xref x WHERE x.asset_uid = ANY (l.from_assets)
                                 AND x.source_id = NEW.source_id AND x.external_id = NEW.external_id)) THEN
        RETURN NEW;
    END IF;
    -- … or (M5.2) registered by an authoritative 'same' adjudication of a candidate that contains the record
    IF EXISTS (SELECT 1 FROM identity_resolution_member m
                 JOIN identity_resolution r ON r.run_no = m.run_no AND r.candidate_id = m.candidate_id
                WHERE m.asset_uid = NEW.asset_uid AND m.source_record_key = NEW.external_id AND m.source_id = NEW.source_id
                  AND m.reference_state = 'reference_added' AND r.resolution_kind = 'adjudicated_same') THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'twin identity: a cross-reference to source record % is written only by the admission that rested on it, by a duplicate correction, or by a ''same'' adjudication',
        NEW.external_id USING ERRCODE = 'restrict_violation';
END $$;

-- Every candidate and the asset it stands for, however that was established.
CREATE VIEW v_candidate_resolution AS
SELECT c.run_no, r.processing_run_id, r.evidence_class, c.candidate_id, c.county_key, c.candidate_status AS m4_candidate_status,
       c.review_required AS m4_review_required, c.member_count, c.n_sources,
       twin_candidate_state(c.run_no, c.candidate_id) AS candidate_state,
       coalesce(a.asset_uid, x.asset_uid) AS asset_uid, s.wsp_id, s.status AS asset_status,
       CASE WHEN a.asset_uid IS NOT NULL THEN 'admission' ELSE x.resolution_kind END AS resolved_by,
       coalesce(a.admitted_at, x.resolved_at) AS resolved_at, x.adjudication_request_uid
  FROM m4_candidate c
  JOIN m4_run r ON r.run_no = c.run_no
  LEFT JOIN identity_admission a ON a.run_no = c.run_no AND a.candidate_id = c.candidate_id
  LEFT JOIN identity_resolution x ON x.run_no = c.run_no AND x.candidate_id = c.candidate_id
  LEFT JOIN asset s ON s.asset_uid = coalesce(a.asset_uid, x.asset_uid);

-- The state of a proposal, derived (nothing is updated): a later proposal of the same two subjects supersedes it;
-- an applied adjudication of the same evidence settles it; a subject that is no longer open closes it.
CREATE VIEW v_match_proposal_state AS
SELECT p.proposal_uid, p.proposal_seq, p.proposal_kind, p.run_no, p.candidate_id, p.a_asset_uid, p.b_asset_uid, p.county_key,
       p.band, p.score, p.rule, p.proposed_relation, p.review_required, p.relationship, p.evidence_fingerprint, p.pair_key,
       p.supersedes_proposal_uid, p.prior_adjudication_uid, p.created_at,
       d.adjudication_uid, d.outcome AS adjudicated_outcome, d.decided_at,
       CASE WHEN d.adjudication_uid IS NOT NULL THEN 'adjudicated'
            WHEN EXISTS (SELECT 1 FROM match_proposal n WHERE n.pair_key = p.pair_key AND n.proposal_seq > p.proposal_seq)
                THEN 'superseded'
            WHEN sb.status <> 'active' OR (p.a_asset_uid IS NOT NULL AND sa.status <> 'active') THEN 'closed_asset_not_active'
            WHEN p.candidate_id IS NOT NULL AND (
                     EXISTS (SELECT 1 FROM identity_admission ia WHERE ia.run_no = p.run_no AND ia.candidate_id = p.candidate_id)
                  OR EXISTS (SELECT 1 FROM identity_resolution ir WHERE ir.run_no = p.run_no AND ir.candidate_id = p.candidate_id)
                  OR twin_candidate_state(p.run_no, p.candidate_id) = 'rejected') THEN 'closed_candidate_settled'
            ELSE 'open' END AS state
  FROM match_proposal p
  JOIN asset sb ON sb.asset_uid = p.b_asset_uid
  LEFT JOIN asset sa ON sa.asset_uid = p.a_asset_uid
  LEFT JOIN identity_adjudication d ON d.evidence_fingerprint = p.evidence_fingerprint AND d.status = 'applied';

-- =====================================================================================================================
-- 5. Lifecycle attribution (11 §11: "M5.2's authenticated subject should become a column")
-- =====================================================================================================================
-- Two event types are added (every earlier value stays allowed): a source record registered on, or withdrawn
-- from, an asset. Their change_class is 'administrative_correction' (the generated column's ELSE branch, 0007).
ALTER TABLE asset_lineage DROP CONSTRAINT asset_lineage_event_type_check;
ALTER TABLE asset_lineage ADD CONSTRAINT asset_lineage_event_type_check
    CHECK (event_type IN ('split', 'merge', 'demolished', 'replaced_by', 'geometry_refined', 'extension',
                          'duplicate_correction', 'retirement', 'reinstatement',
                          'source_reference_added', 'source_reference_removed'));
ALTER TABLE asset_lineage ADD COLUMN actor_subject text CHECK (actor_subject <> '');
ALTER TABLE asset_lineage ADD COLUMN adjudication_request_uid uuid REFERENCES adjudication_request;
CREATE INDEX ix_asset_lineage_from ON asset_lineage USING gin (from_assets);
CREATE INDEX ix_asset_lineage_to ON asset_lineage USING gin (to_assets);

-- =====================================================================================================================
-- 6. Property hierarchy: parcels (optional), building parts, dwellings (restricted)
-- =====================================================================================================================
-- How a parcel, a building part or a dwelling came to exist. Provenance is mandatory: an asset of these kinds that
-- is not simulated exists only with a registration (checked at COMMIT) — there is no "verified by default".
CREATE TABLE asset_registration (
    asset_uid        uuid PRIMARY KEY REFERENCES asset,
    kind             text NOT NULL CHECK (kind IN ('parcel', 'building_part', 'dwelling')),
    provenance_uid   uuid NOT NULL REFERENCES provenance,
    basis            text NOT NULL CHECK (basis <> ''),          -- what the registration rests on
    access_class     text NOT NULL CHECK (access_class IN ('public', 'restricted')),
    idempotency_key  text NOT NULL UNIQUE CHECK (length(idempotency_key) BETWEEN 8 AND 200),
    request_sha256   text NOT NULL CHECK (request_sha256 ~ '^[0-9a-f]{64}$'),
    actor_subject    text NOT NULL CHECK (actor_subject <> ''),
    registered_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
    recorded_by      text NOT NULL DEFAULT session_user,
    CHECK (kind <> 'dwelling' OR access_class = 'restricted')    -- 04 §2: a dwelling is restricted by default
);

CREATE FUNCTION twin_asset_registration_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    a asset%ROWTYPE;
    p provenance%ROWTYPE;
BEGIN
    SELECT * INTO a FROM asset WHERE asset_uid = NEW.asset_uid;
    IF NOT FOUND OR a.kind <> NEW.kind THEN
        RAISE EXCEPTION 'twin hierarchy: a registration names an asset of its own kind' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    SELECT * INTO p FROM provenance WHERE provenance_uid = NEW.provenance_uid;
    -- The asset cannot claim a better origin than the record it rests on.
    IF (a.origin_class = 'simulated') <> p.rests_on_simulation THEN
        RAISE EXCEPTION 'twin hierarchy: asset origin % does not match its provenance (rests on simulation: %)', a.origin_class,
            p.rests_on_simulation USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_asset_registration_check BEFORE INSERT ON asset_registration
    FOR EACH ROW EXECUTE FUNCTION twin_asset_registration_check();

CREATE FUNCTION twin_asset_registration_required() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM asset_registration r WHERE r.asset_uid = NEW.asset_uid) THEN
        RAISE EXCEPTION 'twin hierarchy: % has no registration record — a parcel, building part or dwelling exists only with its provenance',
            NEW.wsp_id USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER trg_asset_registration_required AFTER INSERT ON asset
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    WHEN (NEW.kind IN ('parcel', 'building_part', 'dwelling') AND NEW.origin_class <> 'simulated')
    EXECUTE FUNCTION twin_asset_registration_required();

-- A relation between two assets, bi-temporal: valid_from / valid_to = when it held in the world; recorded_at /
-- superseded_at = when the registry knew it. A relation is never edited: it is closed and a new one is recorded.
CREATE TABLE asset_hierarchy (
    relation_uid   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    parent_uid     uuid NOT NULL REFERENCES asset,
    child_uid      uuid NOT NULL REFERENCES asset,
    relation       text NOT NULL CHECK (relation IN ('parcel_contains_building', 'building_has_part',
                                                     'building_has_dwelling', 'part_has_dwelling')),
    access_class   text NOT NULL CHECK (access_class IN ('public', 'restricted')),
    provenance_uid uuid NOT NULL REFERENCES provenance,
    basis          text NOT NULL CHECK (basis <> ''),
    actor_subject  text NOT NULL CHECK (actor_subject <> ''),
    valid_from     date,
    valid_to       date,
    recorded_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
    superseded_at  timestamptz,
    recorded_by    text NOT NULL DEFAULT session_user,
    CHECK (parent_uid <> child_uid),
    CHECK (valid_to IS NULL OR valid_from IS NULL OR valid_from <= valid_to),
    CHECK (relation NOT IN ('building_has_dwelling', 'part_has_dwelling') OR access_class = 'restricted')
);
CREATE INDEX ix_asset_hierarchy_parent ON asset_hierarchy (parent_uid);
CREATE INDEX ix_asset_hierarchy_child ON asset_hierarchy (child_uid);
-- One current parent of a kind per child: a building is on at most one parcel, a part in one building.
CREATE UNIQUE INDEX ux_asset_hierarchy_current ON asset_hierarchy (child_uid, relation)
    WHERE superseded_at IS NULL AND valid_to IS NULL;

CREATE FUNCTION twin_asset_hierarchy_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    p asset%ROWTYPE;
    c asset%ROWTYPE;
    want text[];
BEGIN
    SELECT * INTO p FROM asset WHERE asset_uid = NEW.parent_uid;
    SELECT * INTO c FROM asset WHERE asset_uid = NEW.child_uid;
    want := CASE NEW.relation WHEN 'parcel_contains_building' THEN ARRAY['parcel', 'building']
                              WHEN 'building_has_part' THEN ARRAY['building', 'building_part']
                              WHEN 'building_has_dwelling' THEN ARRAY['building', 'dwelling']
                              ELSE ARRAY['building_part', 'dwelling'] END;
    IF p.kind <> want[1] OR c.kind <> want[2] THEN
        RAISE EXCEPTION 'twin hierarchy: % relates a % to a % (found % and %)', NEW.relation, want[1], want[2], p.kind, c.kind
            USING ERRCODE = 'check_violation';
    END IF;
    -- 04 §3.4: a part or a dwelling cannot outlive its building — nothing new is attached to one that is gone.
    IF NEW.valid_to IS NULL AND (p.status <> 'active' OR c.status <> 'active') THEN
        RAISE EXCEPTION 'twin hierarchy: a current relation needs two active assets (% is %, % is %)', p.wsp_id, p.status,
            c.wsp_id, c.status USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_asset_hierarchy_check BEFORE INSERT ON asset_hierarchy
    FOR EACH ROW EXECUTE FUNCTION twin_asset_hierarchy_check();

-- =====================================================================================================================
-- 7. Attributes: the current value (04 §5) — precedence, most recent within a tier, conflicts made visible
-- =====================================================================================================================
CREATE VIEW v_attribute_current AS
WITH live AS (
    SELECT a.*, CASE WHEN a.evidence_state = 'professionally_verified' THEN 1
                     WHEN a.origin_class IN ('field_observation', 'external_reference') THEN 2
                     WHEN a.origin_class = 'satellite_derived' THEN 3
                     WHEN a.origin_class = 'derived' THEN 4
                     ELSE 5 END AS tier
      FROM attribute_assertion a
     WHERE a.superseded_at IS NULL AND a.evidence_state NOT IN ('rejected', 'superseded')
       AND (a.valid_to IS NULL OR a.valid_to > now())),
ranked AS (
    SELECT l.*, row_number() OVER (PARTITION BY l.asset_uid, l.attribute ORDER BY l.tier, l.recorded_at DESC, l.assertion_uid) AS rn,
           min(l.value::text) OVER (PARTITION BY l.asset_uid, l.attribute) AS lo,
           max(l.value::text) OVER (PARTITION BY l.asset_uid, l.attribute) AS hi,
           count(*) OVER (PARTITION BY l.asset_uid, l.attribute) AS live_assertions
      FROM live l)
SELECT asset_uid, attribute, assertion_uid, value, unit, provenance_uid, origin_class, confidence, evidence_state, tier,
       valid_from, valid_to, recorded_at, live_assertions, lo <> hi AS has_conflict
  FROM ranked WHERE rn = 1;

-- =====================================================================================================================
-- 8. Audit of restricted reads (06 §5: every read of C3+ — who, what, when, why)
-- =====================================================================================================================
CREATE TABLE restricted_access_audit (
    audit_uid     uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    subject       text NOT NULL CHECK (subject <> ''),
    role          text NOT NULL CHECK (role <> ''),
    action        text NOT NULL CHECK (action <> ''),
    asset_uid     uuid REFERENCES asset,
    reason        text NOT NULL CHECK (length(btrim(reason)) >= 3),
    request_id    text NOT NULL,
    at            timestamptz NOT NULL DEFAULT clock_timestamp(),
    recorded_by   text NOT NULL DEFAULT session_user
);
CREATE INDEX ix_restricted_access_audit_asset ON restricted_access_audit (asset_uid, at);

-- =====================================================================================================================
-- 9. Lineage check of 0007, re-defined with the shapes of the events M5.2 writes (see the header)
-- =====================================================================================================================
CREATE OR REPLACE FUNCTION twin_asset_lineage_check() RETURNS trigger LANGUAGE plpgsql AS $$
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
    -- M5.2: a split has at least two successors, none of them the parent; a merge has one successor; a refinement
    -- or an extension keeps the identity (the asset is its own successor); a replacement names one new asset.
    IF NEW.event_type = 'split' AND (cardinality(NEW.from_assets) <> 1 OR cardinality(NEW.to_assets) < 2
                                     OR NEW.from_assets && NEW.to_assets) THEN
        RAISE EXCEPTION 'twin: a split names one parent and at least two new assets' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.event_type = 'merge' AND cardinality(NEW.to_assets) <> 1 THEN
        RAISE EXCEPTION 'twin: a merge names exactly one resulting asset' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.event_type IN ('geometry_refined', 'extension', 'source_reference_added', 'source_reference_removed')
       AND (NEW.to_assets <> NEW.from_assets OR cardinality(NEW.from_assets) <> 1) THEN
        RAISE EXCEPTION 'twin: a % keeps the identity: it names one asset, which is its own successor', NEW.event_type
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.event_type = 'replaced_by' AND (cardinality(NEW.from_assets) <> 1 OR cardinality(NEW.to_assets) <> 1
                                           OR NEW.from_assets = NEW.to_assets) THEN
        RAISE EXCEPTION 'twin: a replacement names the old asset and the one new asset' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;

-- =====================================================================================================================
-- Guards
-- =====================================================================================================================
CREATE TRIGGER trg_match_run_guard BEFORE UPDATE OR DELETE ON match_run
    FOR EACH ROW EXECUTE FUNCTION twin_restrict_update('close_only', 'completed_at', 'summary');
CREATE TRIGGER trg_asset_hierarchy_guard BEFORE UPDATE OR DELETE ON asset_hierarchy
    FOR EACH ROW EXECUTE FUNCTION twin_restrict_update('close_only', 'valid_to', 'superseded_at');
CREATE TRIGGER trg_match_proposal_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON match_proposal
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_adjudication_request_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON adjudication_request
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_identity_adjudication_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON identity_adjudication
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_identity_resolution_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON identity_resolution
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_identity_resolution_member_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON identity_resolution_member
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_asset_registration_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON asset_registration
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_restricted_access_audit_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON restricted_access_audit
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
