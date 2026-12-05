-- twin 0015 — Owner identity decisions D-1 and D-2 (APPROVED, 4 December 2026) and the preparation of D-3 (DEFERRED).
-- Forward-only; 0001–0014 and their checksums are untouched. No table, column, index, row or grant of an earlier
-- migration is removed; three CHECK constraints are re-created as supersets, two views and four trigger functions
-- are re-defined with CREATE OR REPLACE (each is the earlier text plus the lines marked "0015").
--
-- The decisions, verbatim (docs/insar-city-digital-twin/m5-1/owner-decisions.md):
--   D-1 — APPROVED, 4 December 2026 — Any qualifying building footprint represented in Google Maps, Microsoft Maps or
--         project-held documents is eligible for permanent `wsp_id` issuance without requiring a second source or D-3
--         confirmation. Incorrect footprints can be removed from active use through the identity lifecycle while
--         preserving identity history and audit records.
--   D-2 — APPROVED, 4 December 2026 — Automatic real-world building matching is authorised across eligible source
--         evidence. Matching must retain evidence, scores, configuration and version information and support review,
--         reconciliation, correction and later calibration.
--   D-3 — DEFERRED — Independent real-world matching-quality evaluation using authorised staff/engineer reference
--         data remains scheduled for the post-engineering evaluation phase.
--
-- How a decision takes effect was fixed by M5.1 (0007): "an admission policy is a row of identity_policy, a
-- validation approval a row of match_validation, both written by a reviewed migration carrying the owner's approval
-- reference". This migration is that migration. It writes
--   1. the source catalogue entry for project-held footprints (the third source category of D-1);
--   2. the D-2 authorisation as rows of match_validation — recorded for what it is: an OWNER AUTHORISATION, not a
--      measured validation (nothing was measured: D-3 is deferred). `basis` says which of the two a row is;
--   3. the D-1 admission policies: one per source category (each can be withdrawn on its own — a restriction on one
--      provider does not stop the others), one for the groups M4 matched across those sources, one for reviewers;
--   4. D-3 preparation: a label set declares its PURPOSE (calibration | independent_evaluation) and the database
--      refuses a labelled pair in sets of both purposes; versioned matcher configurations with an explicit promotion
--      record and rollback; calibration and evaluation records bound to the exact labels they used;
--   5. the automatic outcome of D-2: a candidate that the OPERATING configuration classifies as an unambiguous match
--      of ONE active building is attached to that building's identity ('automatic_match') — reversible, with its
--      evidence. Two existing identities are never merged automatically; everything ambiguous stays in review.
--
-- What it does NOT do: it clears no licence (data_source licensing states are untouched — ADR-0008 / D-4 stay open),
-- it claims no precision or recall, it changes no threshold (the operating configuration carries the thresholds
-- M5.2 already used), it admits nothing by itself (admission is still one decision per candidate, by a process that
-- names the policy), and it does not include OpenStreetMap in D-1 (the decision names Google, Microsoft and
-- project-held footprints).

-- =====================================================================================================================
-- 1. Source catalogue: project-held building documents and footprint information
-- =====================================================================================================================
INSERT INTO data_source (source_id, name, origin_class, provider, catalogue_ref, licence, licence_verified, permitted_use, notes) VALUES
 ('footprints.project_held', 'Project-held building documents and footprint information (M4 source key `project`)',
  'external_reference', 'Weespas PE (held by the project; the originator of each document is recorded with its release)',
  'NOT APPLICABLE',
  'per document — recorded with each release (source_release.release_evidence); NOT VERIFIED', false,
  'identity evidence (Owner decision D-1, 4 December 2026); redistribution is not cleared (ADR-0008)',
  'GeoJSON-lines footprint files listed in the acquisition manifest with source = project; a file whose terms forbid '
  'keeping the geometry is not placed in the acquisition');

-- =====================================================================================================================
-- 2. D-2: the authorisation of automatic matching
-- =====================================================================================================================
-- A row of match_validation was, until now, always a MEASURED validation. D-2 authorises automatic matching before
-- any measurement exists (D-3 is deferred), so the row must be able to say so instead of pretending to a measurement.
ALTER TABLE match_validation ADD COLUMN basis text NOT NULL DEFAULT 'measured_validation'
    CHECK (basis IN ('measured_validation', 'owner_authorisation'));
-- Superset of the 0007 rule (same name): a MEASURED production validation still needs an independent reference; an
-- owner authorisation never claims one.
ALTER TABLE match_validation DROP CONSTRAINT match_validation_check;
ALTER TABLE match_validation ADD CONSTRAINT match_validation_check
    CHECK (CASE basis WHEN 'owner_authorisation' THEN NOT independent_reference
                      ELSE scope <> 'production' OR independent_reference END);

INSERT INTO match_validation (validation_id, scope, match_ruleset_id, label_set_id, metrics, criteria, independent_reference,
                              approval_ref, approved_at, notes, basis) VALUES
 ('owner.d-2.m4-rule-baseline', 'production', 'm4-rule-baseline/1', 'none.d-3-deferred',
  '{"measured": false, "precision": null, "recall": null, "status": "NOT MEASURED — D-3 (independent real-world evaluation) is DEFERRED"}',
  '{"decision": "D-2", "status": "APPROVED", "date": "2026-12-04", "authority": "Project Owner", "numeric_criteria": "none approved — 05 §6.2 values are provisional quality targets"}',
  false, 'D-2 — APPROVED, 4 December 2026 — Project Owner', '2026-12-04 12:00:00+03',
  'Owner authorisation of automatic cross-source matching for groups the M4 rule baseline evaluated as unanimous '
  'likely_same. Not a validation result.', 'owner_authorisation'),
 ('owner.d-2.identity-matcher', 'production', 'm5.2-identity-matcher/1', 'none.d-3-deferred',
  '{"measured": false, "precision": null, "recall": null, "status": "NOT MEASURED — D-3 (independent real-world evaluation) is DEFERRED"}',
  '{"decision": "D-2", "status": "APPROVED", "date": "2026-12-04", "authority": "Project Owner", "numeric_criteria": "none approved — 05 §6.2 values are provisional quality targets"}',
  false, 'D-2 — APPROVED, 4 December 2026 — Project Owner', '2026-12-04 12:00:00+03',
  'Owner authorisation of the automatic outcome of the identity matcher (an unambiguous match of a candidate with '
  'one active building under the operating configuration). Not a validation result.', 'owner_authorisation');

-- =====================================================================================================================
-- 3. D-1: the admission policies
-- =====================================================================================================================
-- One qualifying source is sufficient: max_sources = 1, no second source, no confidence floor (none was approved;
-- Microsoft records carry none), candidates M4 flagged for review included — a flag is a question about a NEIGHBOUR,
-- and the issuance guard of the registration (twin/identity/registration.py) holds a candidate whose geometry matches
-- an existing identity, so a flagged pair gets one identity and a review, never two identities.
INSERT INTO identity_policy (policy_id, policy_version, scope, title, asset_kind, actor_kinds, candidate_statuses, max_sources,
                             source_ids, allow_review_required, min_detection_confidence, cross_source_validation_id,
                             geometry_basis, approval_ref, approved_at, effective_from, notes) VALUES
 ('owner.d-1.google', 1, 'production', 'D-1: single-source admission of Google Open Buildings footprints', 'building',
  ARRAY['system'], ARRAY['single_source'], 1, ARRAY['footprints.google_open_buildings'], true, NULL, NULL,
  'm4_representative_member_geometry', 'D-1 — APPROVED, 4 December 2026 — Project Owner', '2026-12-04 12:00:00+03',
  '2026-12-04 00:00:00+03', 'One qualifying source is sufficient; no second source and no D-3 confirmation is required.'),
 ('owner.d-1.microsoft', 1, 'production', 'D-1: single-source admission of Microsoft Global ML Building Footprints', 'building',
  ARRAY['system'], ARRAY['single_source'], 1, ARRAY['footprints.microsoft_global_ml_buildings'], true, NULL, NULL,
  'm4_representative_member_geometry', 'D-1 — APPROVED, 4 December 2026 — Project Owner', '2026-12-04 12:00:00+03',
  '2026-12-04 00:00:00+03', 'One qualifying source is sufficient; no second source and no D-3 confirmation is required.'),
 ('owner.d-1.project-held', 1, 'production', 'D-1: single-source admission of project-held footprints', 'building',
  ARRAY['system'], ARRAY['single_source'], 1, ARRAY['footprints.project_held'], true, NULL, NULL,
  'm4_representative_member_geometry', 'D-1 — APPROVED, 4 December 2026 — Project Owner', '2026-12-04 12:00:00+03',
  '2026-12-04 00:00:00+03', 'One qualifying source is sufficient; no second source and no D-3 confirmation is required.'),
 -- A building two or three of the D-1 sources agree on is one identity, not none: the group M4 matched across
 -- sources is admitted as ONE asset under the D-2 authorisation. The decision trigger (0007) still requires every
 -- pair of members to be likely_same, and a flagged group is left to review.
 ('owner.d-1-d-2.cross-source', 1, 'production', 'D-1 + D-2: admission of groups matched across the D-1 sources', 'building',
  ARRAY['system'], ARRAY['multi_source_consistent'], 3,
  ARRAY['footprints.google_open_buildings', 'footprints.microsoft_global_ml_buildings', 'footprints.project_held'], false, NULL,
  'owner.d-2.m4-rule-baseline', 'm4_representative_member_geometry',
  'D-1 and D-2 — APPROVED, 4 December 2026 — Project Owner', '2026-12-04 12:00:00+03', '2026-12-04 00:00:00+03',
  'Automatic cross-source matching (D-2) of unanimous likely_same groups; ambiguous and flagged groups go to review.'),
 -- What a reviewer's decision creates a successor identity under (split, physical merge, a released candidate).
 ('owner.d-1.reviewer', 1, 'production', 'D-1: admission by a reviewer''s decision (adjudication)', 'building',
  ARRAY['reviewer'], ARRAY['single_source', 'multi_source_consistent', 'ambiguous', 'within_source_duplicate'], 3,
  ARRAY['footprints.google_open_buildings', 'footprints.microsoft_global_ml_buildings', 'footprints.project_held'], true, NULL,
  NULL, 'm4_representative_member_geometry', 'D-1 — APPROVED, 4 December 2026 — Project Owner', '2026-12-04 12:00:00+03',
  '2026-12-04 00:00:00+03', 'Ambiguous and conflicting cases are decided by the existing adjudication; this is the policy its '
  'successor identities are admitted under.');

-- =====================================================================================================================
-- 4. D-3 preparation: label sets, configurations, calibration, evaluation
-- =====================================================================================================================
-- 4.1 A label set says what it is FOR. NULL (every set written before 0015) = undeclared: usable for neither.
ALTER TABLE match_label_set ADD COLUMN purpose text CHECK (purpose IN ('calibration', 'independent_evaluation'));
CREATE INDEX ix_match_label_footprints ON match_label (a_footprint_id, b_footprint_id);

-- The purpose of a label set as it is known: the column, or — for a label set registered by the contribution path of
-- a LATER migration (0016: contribution_dataset_version.label_role), which this migration cannot reference — the role
-- that path recorded. Looked up dynamically so that 0015 is valid with or without that table.
CREATE FUNCTION twin_match_label_set_purpose(p_label_set_id text) RETURNS text LANGUAGE plpgsql STABLE AS $$
DECLARE
    out text;
BEGIN
    SELECT purpose INTO out FROM match_label_set WHERE label_set_id = p_label_set_id;
    IF out IS NULL AND to_regclass('contribution_dataset_version') IS NOT NULL THEN
        EXECUTE 'SELECT CASE v.label_role WHEN ''calibration'' THEN ''calibration'' WHEN ''evaluation'' THEN ''independent_evaluation'' END '
                'FROM contribution_dataset_version v WHERE v.label_set_id = $1' INTO out USING p_label_set_id;
    END IF;
    RETURN out;
END $$;

-- No leakage: a labelled pair is in calibration sets or in evaluation sets, never in both (whatever the run: a
-- footprint id is derived from the footprint's content).
CREATE FUNCTION twin_match_label_separation() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    mine  text;
    other text;
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended('twin.identity.label_pair:' || NEW.a_footprint_id || '|' || NEW.b_footprint_id, 0));
    mine := twin_match_label_set_purpose(NEW.label_set_id);
    IF mine IS NULL THEN
        RETURN NEW;
    END IF;
    SELECT l.label_set_id INTO other
      FROM match_label l
     WHERE l.a_footprint_id = NEW.a_footprint_id AND l.b_footprint_id = NEW.b_footprint_id
       AND l.label_set_id <> NEW.label_set_id
       AND twin_match_label_set_purpose(l.label_set_id) <> mine
     LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION 'twin evaluation: this pair is already labelled in %, a set of the other purpose — calibration and independent evaluation data are kept apart',
            other USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_match_label_separation BEFORE INSERT ON match_label
    FOR EACH ROW EXECUTE FUNCTION twin_match_label_separation();

-- The VERSION of a label set: its size and a hash of its labels as they are now. A set is append-only, so a
-- calibration or an evaluation that recorded (count, fingerprint) can be reproduced on exactly those labels — and a
-- set that has grown since is recognisably another version.
CREATE FUNCTION twin_match_label_set_version(p_label_set_id text, OUT label_count bigint, OUT fingerprint text)
LANGUAGE sql STABLE AS $$
    SELECT count(*),
           encode(sha256(convert_to(coalesce(string_agg(l.a_footprint_id || '|' || l.b_footprint_id || '|' || l.label, E'\n'
                                                        ORDER BY l.a_footprint_id, l.b_footprint_id), ''), 'UTF8')), 'hex')
      FROM match_label l WHERE l.label_set_id = p_label_set_id
$$;

-- 4.2 Matcher configurations. A configuration is content-addressed (method + SHA-256 of its canonical JSON, the
-- value match_run and match_proposal already carry) and numbered in the order it was registered. Registering one
-- changes nothing: `origin = candidate` is a configuration somebody produced, nothing more.
CREATE TABLE match_config (
    method_id      text NOT NULL CHECK (method_id <> ''),
    config_sha256  text NOT NULL CHECK (config_sha256 ~ '^[0-9a-f]{64}$'),
    config_version integer GENERATED ALWAYS AS IDENTITY UNIQUE,
    config         jsonb NOT NULL CHECK (jsonb_typeof(config) = 'object'),
    origin         text NOT NULL CHECK (origin IN ('baseline', 'candidate')),
    title          text NOT NULL CHECK (title <> ''),
    notes          text NOT NULL DEFAULT '',
    created_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
    created_by     text NOT NULL DEFAULT session_user,
    PRIMARY KEY (method_id, config_sha256)
);

-- A calibration: which configuration a stated procedure selected, on exactly which labels. It produces a CANDIDATE.
CREATE TABLE match_calibration (
    calibration_uid      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    label_set_id         text NOT NULL REFERENCES match_label_set,
    label_count          bigint NOT NULL CHECK (label_count >= 1),
    label_fingerprint    text NOT NULL CHECK (label_fingerprint ~ '^[0-9a-f]{64}$'),
    method_id            text NOT NULL,
    base_config_sha256   text NOT NULL,
    result_config_sha256 text NOT NULL,
    procedure            jsonb NOT NULL CHECK (jsonb_typeof(procedure) = 'object'),   -- objective, the configurations tried
    metrics              jsonb NOT NULL CHECK (jsonb_typeof(metrics) = 'object'),     -- per configuration tried, on the calibration labels
    evidence_class       text NOT NULL CHECK (evidence_class IN ('synthetic_fixture', 'review_queue_not_independent', 'real_reference')),
    actor                text NOT NULL CHECK (actor <> ''),
    created_at           timestamptz NOT NULL DEFAULT clock_timestamp(),
    created_by           text NOT NULL DEFAULT session_user,
    FOREIGN KEY (method_id, base_config_sha256) REFERENCES match_config,
    FOREIGN KEY (method_id, result_config_sha256) REFERENCES match_config
);

-- An evaluation: what one configuration did on one version of an INDEPENDENT label set. `phase` places it before
-- or after a calibration, so the two can be compared on the same labels.
CREATE TABLE match_evaluation (
    evaluation_uid    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    label_set_id      text NOT NULL REFERENCES match_label_set,
    label_count       bigint NOT NULL CHECK (label_count >= 1),
    label_fingerprint text NOT NULL CHECK (label_fingerprint ~ '^[0-9a-f]{64}$'),
    method_id         text NOT NULL,
    config_sha256     text NOT NULL,
    phase             text NOT NULL CHECK (phase IN ('pre_calibration', 'post_calibration')),
    calibration_uid   uuid REFERENCES match_calibration,
    metrics           jsonb NOT NULL CHECK (jsonb_typeof(metrics) = 'object'),   -- overall; by county, source pair, strata
    evidence_class    text NOT NULL CHECK (evidence_class IN ('synthetic_fixture', 'review_queue_not_independent', 'real_reference')),
    actor             text NOT NULL CHECK (actor <> ''),
    created_at        timestamptz NOT NULL DEFAULT clock_timestamp(),
    created_by        text NOT NULL DEFAULT session_user,
    FOREIGN KEY (method_id, config_sha256) REFERENCES match_config,
    CHECK ((phase = 'post_calibration') = (calibration_uid IS NOT NULL))
);
CREATE INDEX ix_match_evaluation_config ON match_evaluation (method_id, config_sha256);

CREATE FUNCTION twin_match_measurement_check() RETURNS trigger LANGUAGE plpgsql AS $$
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
    -- What the labels ARE decides what the record is evidence of: a synthetic fixture or a review queue never
    -- yields real-world accuracy evidence.
    cls := CASE s.reference_class WHEN 'independent_reference' THEN 'real_reference'
                                  WHEN 'review_queue' THEN 'review_queue_not_independent'
                                  ELSE 'synthetic_fixture' END;
    IF NEW.evidence_class <> cls THEN
        RAISE EXCEPTION 'twin evaluation: evidence class % does not match the reference class % of the label set',
            NEW.evidence_class, s.reference_class USING ERRCODE = 'integrity_constraint_violation';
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
CREATE TRIGGER trg_match_calibration_check BEFORE INSERT ON match_calibration
    FOR EACH ROW EXECUTE FUNCTION twin_match_measurement_check();
CREATE TRIGGER trg_match_evaluation_check BEFORE INSERT ON match_evaluation
    FOR EACH ROW EXECUTE FUNCTION twin_match_measurement_check();

-- 4.3 Promotion. Which configuration OPERATES (per scope) is decided here and nowhere else: migration-only reference
-- data like identity_policy, each row carrying its approval. A configuration is never operating because it exists.
--   promote    the named configuration operates from now on; `previous_config_sha256` records what it replaced;
--   rollback   the configuration that operated BEFORE the current one operates again.
CREATE TABLE match_config_promotion (
    promotion_seq          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    scope                  text NOT NULL CHECK (scope IN ('production', 'test_fixture')),
    action                 text NOT NULL CHECK (action IN ('promote', 'rollback')),
    method_id              text NOT NULL,
    config_sha256          text NOT NULL,
    previous_config_sha256 text,
    evaluation_uid         uuid REFERENCES match_evaluation,
    approval_ref           text NOT NULL CHECK (approval_ref <> ''),
    approved_at            timestamptz NOT NULL,
    reason                 text NOT NULL CHECK (length(btrim(reason)) >= 3),
    recorded_at            timestamptz NOT NULL DEFAULT clock_timestamp(),
    recorded_by            text NOT NULL DEFAULT session_user,
    FOREIGN KEY (method_id, config_sha256) REFERENCES match_config
);

CREATE VIEW v_match_config_operating AS
SELECT DISTINCT ON (p.scope, p.method_id) p.scope, p.method_id, p.config_sha256, c.config_version, c.config, p.action,
       p.previous_config_sha256, p.promotion_seq, p.approval_ref, p.approved_at, p.reason, p.recorded_at
  FROM match_config_promotion p JOIN match_config c ON c.method_id = p.method_id AND c.config_sha256 = p.config_sha256
 ORDER BY p.scope, p.method_id, p.promotion_seq DESC;

CREATE FUNCTION twin_match_config_promotion_check() RETURNS trigger LANGUAGE plpgsql AS $$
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
        -- for production, labels that are an independent real-world reference (a synthetic fixture never qualifies).
        SELECT * INTO e FROM match_evaluation WHERE evaluation_uid = NEW.evaluation_uid;
        IF NOT FOUND OR e.method_id <> NEW.method_id OR e.config_sha256 <> NEW.config_sha256 THEN
            RAISE EXCEPTION 'twin evaluation: a candidate configuration is promoted with an evaluation of that configuration on an independent label set'
                USING ERRCODE = 'restrict_violation';
        END IF;
        SELECT reference_class INTO cls FROM match_label_set WHERE label_set_id = e.label_set_id;
        IF NEW.scope = 'production' AND cls <> 'independent_reference' THEN
            RAISE EXCEPTION 'twin evaluation: a production promotion rests on an independent real-world reference; label set % is %',
                e.label_set_id, cls USING ERRCODE = 'restrict_violation';
        END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_match_config_promotion_check BEFORE INSERT ON match_config_promotion
    FOR EACH ROW EXECUTE FUNCTION twin_match_config_promotion_check();

-- Every configuration with what it is NOW, per scope: operating | previously_operating | candidate (never promoted).
CREATE VIEW v_match_config_status AS
SELECT c.method_id, c.config_sha256, c.config_version, c.origin, c.title, s.scope,
       CASE WHEN o.config_sha256 = c.config_sha256 THEN 'operating'
            WHEN EXISTS (SELECT 1 FROM match_config_promotion p WHERE p.scope = s.scope AND p.method_id = c.method_id
                                                                 AND p.config_sha256 = c.config_sha256) THEN 'previously_operating'
            ELSE 'candidate' END AS promotion_status,
       o.config_sha256 AS operating_config_sha256, c.created_at
  FROM match_config c
 CROSS JOIN (VALUES ('production'), ('test_fixture')) s(scope)
  LEFT JOIN v_match_config_operating o ON o.scope = s.scope AND o.method_id = c.method_id;

-- The two configurations of the identity matcher that exist today. Both carry the thresholds M5.2 has used since
-- 0009 (twin/identity/matching.py DEFAULT_CONFIG — the M4 rule baseline, PROVISIONAL and uncalibrated); they differ
-- in the operating mode only. The SHA-256 is that of the canonical JSON the matcher computes (tested).
INSERT INTO match_config (method_id, config_sha256, config, origin, title, notes) VALUES
 ('m5.2-identity-matcher/1', '8c4a6dbc109003c575fb6ba39aa70a34cf3b9e7f1b12ec8d751694e1d570cbf2',
  '{"band_auto": 0.85, "band_review": 0.5, "conflict_hausdorff_m": 5.0, "containment_overlap": 0.5, "height_tolerance_fraction": 0.2, "height_tolerance_m": 3.0, "match_centroid_m": 3.0, "match_iou": 0.5, "metric_crs": "EPSG:32737", "operating_mode": "review_every_proposed_match", "partial_iou": 0.2}',
  'baseline', 'Rule baseline, every proposed match reviewed (M5.2 operating mode until D-2)',
  'Thresholds: 04 §3.3 / M4 defaults, PROVISIONAL and uncalibrated.'),
 ('m5.2-identity-matcher/1', '51f0b0178941ee725888250e1b3231f449fc657ffcc880c34905ff08ca7bf3ca',
  '{"band_auto": 0.85, "band_review": 0.5, "conflict_hausdorff_m": 5.0, "containment_overlap": 0.5, "height_tolerance_fraction": 0.2, "height_tolerance_m": 3.0, "match_centroid_m": 3.0, "match_iou": 0.5, "metric_crs": "EPSG:32737", "operating_mode": "automatic_unambiguous_match", "partial_iou": 0.2}',
  'baseline', 'Rule baseline, unambiguous matches applied automatically (D-2)',
  'The same thresholds; an unambiguous automatic-band match of a candidate with one active building is applied '
  'without a reviewer. Everything else is reviewed.');

INSERT INTO match_config_promotion (scope, action, method_id, config_sha256, approval_ref, approved_at, reason) VALUES
 ('production', 'promote', 'm5.2-identity-matcher/1', '8c4a6dbc109003c575fb6ba39aa70a34cf3b9e7f1b12ec8d751694e1d570cbf2',
  'M5.2 Workstream 1 conservative operating mode (12-m5-2-identity-operations.md) — recorded retrospectively by twin 0015',
  '2026-12-04 12:00:00+03',
  'The operating mode of M5.2 before D-2: every proposed match is reviewed. Recorded so that it is the configuration a rollback returns to.'),
 ('production', 'promote', 'm5.2-identity-matcher/1', '51f0b0178941ee725888250e1b3231f449fc657ffcc880c34905ff08ca7bf3ca',
  'D-2 — APPROVED, 4 December 2026 — Project Owner', '2026-12-04 12:00:00+03',
  'Automatic real-world building matching is authorised across eligible source evidence (D-2).');

-- =====================================================================================================================
-- 5. D-2: the automatic outcome, and its correction
-- =====================================================================================================================
-- 5.1 A third way a candidate is resolved to the asset it IS:
--   automatic_match   the OPERATING configuration of the candidate's scope is in the automatic mode, an authorisation
--                     of that matcher is on record (match_validation), and the proposal says: automatic band, one to
--                     one, no geometry conflict, computed from the asset's CURRENT geometry, not decided otherwise by
--                     a reviewer. The candidate's source records are registered on the asset. No identity is created,
--                     changed or ended.
ALTER TABLE identity_resolution DROP CONSTRAINT identity_resolution_resolution_kind_check;
ALTER TABLE identity_resolution ADD CONSTRAINT identity_resolution_resolution_kind_check
    CHECK (resolution_kind IN ('source_record_identity', 'adjudicated_same', 'automatic_match'));
ALTER TABLE identity_resolution ADD COLUMN proposal_uid uuid REFERENCES match_proposal;
ALTER TABLE identity_resolution ADD COLUMN match_validation_id text REFERENCES match_validation;
ALTER TABLE identity_resolution ADD CONSTRAINT identity_resolution_automatic_check
    CHECK ((resolution_kind = 'automatic_match') = (proposal_uid IS NOT NULL AND match_validation_id IS NOT NULL));
CREATE INDEX ix_identity_resolution_proposal ON identity_resolution (proposal_uid) WHERE proposal_uid IS NOT NULL;

-- 5.2 The correction of a resolution that was wrong: it is REVERSED, not erased. The resolution row, the proposal,
-- the score and the closed cross-references stay on record; the reversal says who, when and why. From then on the
-- candidate is open again (it can be reviewed and, once a reviewer has decided 'different', registered on its own).
CREATE TABLE identity_resolution_reversal (
    run_no             integer NOT NULL,
    candidate_id       text NOT NULL,
    asset_uid          uuid NOT NULL,
    reason             text NOT NULL CHECK (length(btrim(reason)) >= 3),
    actor              text NOT NULL CHECK (actor <> ''),
    actor_kind         text NOT NULL CHECK (actor_kind IN ('system', 'reviewer')),
    lineage_event_uids uuid[] NOT NULL DEFAULT '{}',
    reversed_at        timestamptz NOT NULL DEFAULT clock_timestamp(),
    recorded_by        text NOT NULL DEFAULT session_user,
    PRIMARY KEY (run_no, candidate_id),
    FOREIGN KEY (asset_uid, run_no, candidate_id) REFERENCES identity_resolution (asset_uid, run_no, candidate_id)
);

CREATE FUNCTION twin_identity_resolution_reversal_check() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended('twin.identity.candidate:' || NEW.run_no || ':' || NEW.candidate_id, 0));
    NEW.reversed_at := clock_timestamp();
    NEW.recorded_by := session_user;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_identity_resolution_reversal_check BEFORE INSERT ON identity_resolution_reversal
    FOR EACH ROW EXECUTE FUNCTION twin_identity_resolution_reversal_check();

-- At COMMIT a reversal has undone what the resolution did: no cross-reference the resolution ADDED is still open.
CREATE FUNCTION twin_identity_resolution_reversal_complete() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM identity_resolution_member m
                 JOIN asset_xref x ON x.asset_uid = m.asset_uid AND x.source_id = m.source_id AND x.external_id = m.source_record_key
                                  AND x.valid_to IS NULL
                WHERE m.run_no = NEW.run_no AND m.candidate_id = NEW.candidate_id AND m.reference_state = 'reference_added') THEN
        RAISE EXCEPTION 'twin identity: the reversal of % leaves a cross-reference it added open', NEW.candidate_id
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER trg_identity_resolution_reversal_complete AFTER INSERT ON identity_resolution_reversal
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION twin_identity_resolution_reversal_complete();

-- Whether a candidate is resolved NOW (a reversed resolution no longer counts).
CREATE FUNCTION twin_candidate_resolved(p_run_no integer, p_candidate_id text) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (SELECT 1 FROM identity_resolution r
                    WHERE r.run_no = p_run_no AND r.candidate_id = p_candidate_id
                      AND NOT EXISTS (SELECT 1 FROM identity_resolution_reversal v
                                       WHERE v.run_no = r.run_no AND v.candidate_id = r.candidate_id))
$$;

-- 5.3 twin_identity_resolution_check (0009, 0010) plus the rules of an automatic match.
CREATE OR REPLACE FUNCTION twin_identity_resolution_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    st  text;
    a   asset%ROWTYPE;
    mp  match_proposal%ROWTYPE;
    sc  text;
    op  record;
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
    -- 0010: FOR SHARE — a transaction that is ending this asset (retirement, duplicate correction, split, merge)
    -- holds its row lock; this waits for it and then sees the asset as it is, instead of resolving a candidate to
    -- an identity that is being withdrawn.
    SELECT * INTO a FROM asset WHERE asset_uid = NEW.asset_uid FOR SHARE;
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
    -- 0015: an automatic match (D-2). Every condition is checked HERE, whatever the caller did.
    IF NEW.resolution_kind = 'automatic_match' THEN
        IF NEW.actor_kind <> 'system' THEN
            RAISE EXCEPTION 'twin identity: an automatic match is a system decision' USING ERRCODE = 'restrict_violation';
        END IF;
        SELECT * INTO mp FROM match_proposal WHERE proposal_uid = NEW.proposal_uid;
        IF NOT FOUND OR mp.proposal_kind <> 'candidate_asset' OR mp.run_no <> NEW.run_no OR mp.candidate_id <> NEW.candidate_id
           OR mp.b_asset_uid <> NEW.asset_uid THEN
            RAISE EXCEPTION 'twin identity: an automatic match rests on a proposal about this candidate and this asset'
                USING ERRCODE = 'restrict_violation';
        END IF;
        SELECT CASE r.evidence_class WHEN 'artificial_test_fixture' THEN 'test_fixture' WHEN 'real_data' THEN 'production' END
          INTO sc FROM m4_run r WHERE r.run_no = NEW.run_no;
        SELECT * INTO op FROM v_match_config_operating o WHERE o.scope = sc AND o.method_id = mp.method_id;
        IF NOT FOUND OR op.config ->> 'operating_mode' IS DISTINCT FROM 'automatic_unambiguous_match' THEN
            RAISE EXCEPTION 'twin identity: automatic matching is not the operating mode for this evidence (no promoted configuration in the automatic mode)'
                USING ERRCODE = 'restrict_violation';
        END IF;
        IF op.config_sha256 <> mp.config_sha256 THEN
            RAISE EXCEPTION 'twin identity: proposal % was not computed with the operating configuration; a candidate configuration decides nothing',
                mp.proposal_uid USING ERRCODE = 'restrict_violation';
        END IF;
        IF NOT EXISTS (SELECT 1 FROM match_validation v WHERE v.validation_id = NEW.match_validation_id AND v.scope = sc
                                                          AND v.match_ruleset_id = mp.method_id) THEN
            RAISE EXCEPTION 'twin identity: no authorisation of automatic matching with % is on record for this evidence', mp.method_id
                USING ERRCODE = 'restrict_violation';
        END IF;
        IF mp.band <> 'auto_match_band' OR mp.relationship <> 'one_to_one'
           OR coalesce((mp.features ->> 'geometry_conflict')::boolean, false) THEN
            RAISE EXCEPTION 'twin identity: proposal % is not an unambiguous match (band %, %): it is decided by a reviewer',
                mp.proposal_uid, mp.band, mp.relationship USING ERRCODE = 'restrict_violation';
        END IF;
        -- version binding: the asset still has the geometry the proposal was computed from
        IF NOT EXISTS (SELECT 1 FROM asset_geometry_version v WHERE v.asset_uid = mp.b_asset_uid AND v.superseded_at IS NULL
                                                                AND v.version = mp.b_geometry_version) THEN
            RAISE EXCEPTION 'twin identity: the geometry of the asset changed after proposal % was computed', mp.proposal_uid
                USING ERRCODE = 'restrict_violation';
        END IF;
        -- a reviewer's decision about this evidence, or an earlier 'different' about these two subjects, stands
        IF EXISTS (SELECT 1 FROM identity_adjudication d WHERE d.status = 'applied' AND d.evidence_fingerprint = mp.evidence_fingerprint)
           OR EXISTS (SELECT 1 FROM identity_adjudication d WHERE d.adjudication_uid = mp.prior_adjudication_uid
                                                              AND d.outcome <> 'same') THEN
            RAISE EXCEPTION 'twin identity: a reviewer has decided about the subjects of proposal %; it is not matched automatically',
                mp.proposal_uid USING ERRCODE = 'restrict_violation';
        END IF;
    END IF;
    RETURN NEW;
END $$;

-- 5.4 twin_identity_resolution_complete (0009) plus: an automatic match is explained by its lineage event.
CREATE OR REPLACE FUNCTION twin_identity_resolution_complete() RETURNS trigger LANGUAGE plpgsql AS $$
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
    -- 0015: the references an automatic match registers are recorded as an event of the asset, in the same transaction
    IF NEW.resolution_kind = 'automatic_match' AND NOT EXISTS (
            SELECT 1 FROM asset_lineage l WHERE l.recorded_at = transaction_timestamp() AND l.event_type = 'source_reference_added'
                                            AND NEW.asset_uid = ANY (l.from_assets)) THEN
        RAISE EXCEPTION 'twin identity: the automatic match of % has no source_reference_added lineage event', NEW.candidate_id
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NULL;
END $$;

-- 5.5 twin_asset_xref_source_record_check (0008, 0009) widened by ONE case: the record is named by an automatic
-- match of this asset. Everything else is as in 0009.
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
    -- … or (M5.2) registered by an authoritative 'same' adjudication of a candidate that contains the record,
    -- or (0015) by an automatic match of such a candidate that has not been reversed
    IF EXISTS (SELECT 1 FROM identity_resolution_member m
                 JOIN identity_resolution r ON r.run_no = m.run_no AND r.candidate_id = m.candidate_id
                WHERE m.asset_uid = NEW.asset_uid AND m.source_record_key = NEW.external_id AND m.source_id = NEW.source_id
                  AND m.reference_state = 'reference_added' AND r.resolution_kind IN ('adjudicated_same', 'automatic_match')
                  AND NOT EXISTS (SELECT 1 FROM identity_resolution_reversal v
                                   WHERE v.run_no = r.run_no AND v.candidate_id = r.candidate_id)) THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'twin identity: a cross-reference to source record % is written only by the admission that rested on it, by a duplicate correction, by a ''same'' adjudication or by an automatic match',
        NEW.external_id USING ERRCODE = 'restrict_violation';
END $$;

-- 5.6 twin_identity_admission_not_resolved (0009): a REVERSED resolution no longer stands in the way.
CREATE OR REPLACE FUNCTION twin_identity_admission_not_resolved() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    w text;
BEGIN
    SELECT s.wsp_id INTO w FROM identity_resolution r JOIN asset s ON s.asset_uid = r.asset_uid
     WHERE r.run_no = NEW.run_no AND r.candidate_id = NEW.candidate_id
       AND NOT EXISTS (SELECT 1 FROM identity_resolution_reversal v WHERE v.run_no = r.run_no AND v.candidate_id = r.candidate_id);
    IF FOUND THEN
        RAISE EXCEPTION 'twin identity: candidate % is already resolved to % and cannot be admitted as another asset', NEW.candidate_id, w
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END $$;

-- 5.7 The two read views of 0009 that say whether a candidate is resolved: same columns, a reversed resolution is
-- shown as what it is (v_candidate_resolution) and no longer closes a proposal (v_match_proposal_state).
CREATE OR REPLACE VIEW v_candidate_resolution AS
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
        AND NOT EXISTS (SELECT 1 FROM identity_resolution_reversal v WHERE v.run_no = x.run_no AND v.candidate_id = x.candidate_id)
  LEFT JOIN asset s ON s.asset_uid = coalesce(a.asset_uid, x.asset_uid);

CREATE OR REPLACE VIEW v_match_proposal_state AS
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
                  OR twin_candidate_resolved(p.run_no, p.candidate_id)
                  OR twin_candidate_state(p.run_no, p.candidate_id) = 'rejected') THEN 'closed_candidate_settled'
            ELSE 'open' END AS state
  FROM match_proposal p
  JOIN asset sb ON sb.asset_uid = p.b_asset_uid
  LEFT JOIN asset sa ON sa.asset_uid = p.a_asset_uid
  LEFT JOIN identity_adjudication d ON d.evidence_fingerprint = p.evidence_fingerprint AND d.status = 'applied';

-- 5.8 What a proposal SAYS, in the three classes of D-2 — derived from what is stored, with the existing rule and
-- bands only (no new threshold):
--   likely_same            automatic band, one to one, no geometry conflict, no earlier decision to the contrary
--   different              distinct band
--   ambiguous_conflicting  everything else: the review band, a pair that cannot be compared, a subject that matches
--                          several, a geometry conflict, an earlier decision that says otherwise — a reviewer decides
CREATE VIEW v_match_proposal_classification AS
SELECT p.proposal_uid, p.proposal_seq, p.proposal_kind, p.run_no, p.candidate_id, p.a_asset_uid, p.b_asset_uid, p.county_key,
       p.method_id, p.config_sha256, p.match_run_uid, p.rule, p.score, p.score_kind, p.band, p.relationship, p.evidence_fingerprint,
       CASE WHEN p.band = 'distinct_band' AND NOT coalesce(pa.outcome = 'same', false) THEN 'different'
            WHEN p.band = 'auto_match_band' AND p.relationship = 'one_to_one'
                 AND NOT coalesce((p.features ->> 'geometry_conflict')::boolean, false)
                 AND coalesce(pa.outcome = 'same', true) THEN 'likely_same'
            ELSE 'ambiguous_conflicting' END AS classification,
       array_remove(ARRAY[
           CASE WHEN p.band = 'review_band' THEN 'review_band' END,
           CASE WHEN p.band = 'not_comparable' THEN 'not_comparable:' || coalesce(p.features ->> 'not_comparable_reason', '') END,
           CASE WHEN p.relationship <> 'one_to_one' AND p.band <> 'distinct_band' THEN p.relationship END,
           CASE WHEN coalesce((p.features ->> 'geometry_conflict')::boolean, false) THEN 'geometry_conflict' END,
           CASE WHEN p.features ->> 'height_agreement' = 'disagree' THEN 'height_disagreement' END,
           CASE WHEN pa.outcome IS NOT NULL AND ((p.band = 'distinct_band' AND pa.outcome = 'same')
                                                 OR (p.band <> 'distinct_band' AND pa.outcome <> 'same'))
                THEN 'contradicts_earlier_decision:' || pa.outcome END], NULL) AS uncertainty,
       (p.proposal_kind = 'candidate_asset') AS automatic_outcome_possible
  FROM match_proposal p
  LEFT JOIN identity_adjudication pa ON pa.adjudication_uid = p.prior_adjudication_uid;

-- =====================================================================================================================
-- Guards
-- =====================================================================================================================
CREATE TRIGGER trg_match_config_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON match_config
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_match_config_promotion_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON match_config_promotion
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_match_calibration_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON match_calibration
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_match_evaluation_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON match_evaluation
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_identity_resolution_reversal_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON identity_resolution_reversal
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
