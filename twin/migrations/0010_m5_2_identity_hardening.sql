-- twin 0010 — M5.2 WS1.b: hardening of the identity operations of 0009. Forward-only; 0001–0009 and their
-- checksums are untouched. No table, column, index, view, trigger or row of an earlier migration is removed or
-- rewritten; no grant is issued.
--
-- Five trigger FUNCTIONS of 0009 are re-defined with CREATE OR REPLACE (their triggers are unchanged). Each is the
-- 0009 text plus the lines marked "0010"; every row the 0009 definition refused is still refused:
--   * twin_adjudication_request_check   submitted_at / recorded_by are assigned by the server (a submitter could
--                                       back-date a request: the queue is oldest-first and the time is audit data);
--   * twin_identity_adjudication_check  an APPLIED decision is refused when an asset of its proposal has another
--                                       current geometry version than the proposal was computed from (version
--                                       binding no longer depends on the matcher having run again);
--   * twin_identity_resolution_check    the asset row is read FOR SHARE (a concurrent retirement, duplicate
--                                       correction, split or merge of that asset can no longer be overtaken);
--   * twin_asset_hierarchy_check        both assets are read FOR SHARE under a per-child lock; two relations of one
--                                       type for one child may not overlap in valid time; a dwelling's part and
--                                       building are the same building's;
--   * twin_asset_lineage_check          a merge's successor is none of the merged assets; an asset is named once
--                                       on each side of an event. merge_into() of M5.1 and every M5.2 operation
--                                       already satisfy both.
-- Two triggers are ADDED (and see event_seq below):
--   * trg_restricted_access_audit_stamp on restricted_access_audit (0009): `at` / `recorded_by` are the server's;
--   * trg_asset_unit_final_state on asset (0002): a parcel, building part or dwelling registered by 0009 that is
--     demolished, merged or split stays so (0007's final-state rule covers admitted buildings only).
--
-- One column is ADDED to asset_lineage (0002): event_seq, an identity column. Lineage events are stamped with the
-- time of their TRANSACTION (the status rule of 0007 depends on that), so two events of one transaction — a
-- demolition and the replacement that follows it — had no order: history returned them in the order of their random
-- identifiers. event_seq is the order in which the events were written. Existing rows are numbered once, in the
-- order the table holds them; no other value of any row changes.
--
-- Existing data: apart from that numbering nothing is read or changed. A database whose hierarchy rows already overlap keeps them (the rule
-- is checked on INSERT); `python -m PE.twin.identity integrity` reports such rows.

CREATE OR REPLACE FUNCTION twin_adjudication_request_check() RETURNS trigger LANGUAGE plpgsql AS $$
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
    -- 0010: when a request was filed, and by which database role, is what the SERVER saw — never what the
    -- submitter wrote (a back-dated request would jump the oldest-first queue and falsify the audit time).
    NEW.submitted_at := clock_timestamp();
    NEW.recorded_by := session_user;
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION twin_identity_adjudication_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    r adjudication_request%ROWTYPE;
    p match_proposal%ROWTYPE;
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
    -- 0010: version binding is enforced HERE as well as in the worker. A proposal names the geometry version of
    -- each asset it was computed from; if an asset has another current version, the reviewer decided about
    -- evidence that no longer exists, whether or not the matcher has run since. (No effect of a decision changes
    -- the geometry version of the proposal's own assets, so this holds when the decision row is written.)
    IF NEW.status = 'applied' THEN
        SELECT * INTO p FROM match_proposal WHERE proposal_uid = NEW.proposal_uid;
        IF EXISTS (SELECT 1 FROM asset_geometry_version v
                    WHERE v.superseded_at IS NULL
                      AND ((v.asset_uid = p.b_asset_uid AND v.version <> p.b_geometry_version)
                        OR (p.a_asset_uid IS NOT NULL AND v.asset_uid = p.a_asset_uid AND v.version <> p.a_geometry_version))) THEN
            RAISE EXCEPTION 'twin adjudication: the geometry of an asset of proposal % changed after it was computed; the decision is about evidence that is no longer current', NEW.proposal_uid
                USING ERRCODE = 'restrict_violation';
        END IF;
    END IF;
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION twin_identity_resolution_check() RETURNS trigger LANGUAGE plpgsql AS $$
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
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION twin_asset_hierarchy_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    p asset%ROWTYPE;
    c asset%ROWTYPE;
    want text[];
    other uuid;
BEGIN
    -- 0010: relations of one child are written one at a time, and both assets are locked against a concurrent
    -- end of life (a part must not be attached to a building that is being demolished in another transaction).
    PERFORM pg_advisory_xact_lock(hashtextextended('twin.hierarchy.child:' || NEW.child_uid::text, 0));
    SELECT * INTO p FROM asset WHERE asset_uid = NEW.parent_uid FOR SHARE;
    SELECT * INTO c FROM asset WHERE asset_uid = NEW.child_uid FOR SHARE;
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
    -- 0010: valid time. Two relations of the same type for one child must not hold on the same day (a building is
    -- on ONE parcel on any date): an open-ended side counts as unbounded. Superseded rows never held as recorded.
    IF EXISTS (SELECT 1 FROM asset_hierarchy h
                WHERE h.child_uid = NEW.child_uid AND h.relation = NEW.relation AND h.superseded_at IS NULL
                  AND daterange(h.valid_from, h.valid_to, '[)') && daterange(NEW.valid_from, NEW.valid_to, '[)')) THEN
        RAISE EXCEPTION 'twin hierarchy: % already has a % relation in that period (ux_asset_hierarchy_current: one parent of a kind at a time)',
            c.wsp_id, NEW.relation USING ERRCODE = 'exclusion_violation';
    END IF;
    -- 0010: a dwelling is in ONE building. Its part (part_has_dwelling) and its building (building_has_dwelling),
    -- when both are current, are the same building's.
    IF NEW.valid_to IS NULL AND NEW.relation IN ('building_has_dwelling', 'part_has_dwelling') THEN
        IF NEW.relation = 'part_has_dwelling' THEN
            SELECT hb.parent_uid INTO other FROM asset_hierarchy hb
             WHERE hb.child_uid = NEW.child_uid AND hb.relation = 'building_has_dwelling' AND hb.valid_to IS NULL
               AND hb.superseded_at IS NULL
               AND NOT EXISTS (SELECT 1 FROM asset_hierarchy hp WHERE hp.child_uid = NEW.parent_uid AND hp.relation = 'building_has_part'
                                  AND hp.parent_uid = hb.parent_uid AND hp.valid_to IS NULL AND hp.superseded_at IS NULL);
        ELSE
            SELECT hd.parent_uid INTO other FROM asset_hierarchy hd
             WHERE hd.child_uid = NEW.child_uid AND hd.relation = 'part_has_dwelling' AND hd.valid_to IS NULL
               AND hd.superseded_at IS NULL
               AND NOT EXISTS (SELECT 1 FROM asset_hierarchy hp WHERE hp.child_uid = hd.parent_uid AND hp.relation = 'building_has_part'
                                  AND hp.parent_uid = NEW.parent_uid AND hp.valid_to IS NULL AND hp.superseded_at IS NULL);
        END IF;
        IF other IS NOT NULL THEN
            RAISE EXCEPTION 'twin hierarchy: dwelling % is already in another building; a dwelling is in one building at a time', c.wsp_id
                USING ERRCODE = 'restrict_violation';
        END IF;
    END IF;
    RETURN NEW;
END $$;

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
    IF NEW.event_type = 'merge' AND (cardinality(NEW.to_assets) <> 1 OR NEW.from_assets && NEW.to_assets) THEN
        RAISE EXCEPTION 'twin: a merge names exactly one resulting asset, which is none of the merged ones' USING ERRCODE = 'check_violation';
    END IF;
    -- 0010: an asset is named once on each side (a split into {X, X} is not two successors)
    IF (SELECT count(DISTINCT u) FROM unnest(NEW.from_assets) u) <> cardinality(NEW.from_assets)
       OR (SELECT count(DISTINCT u) FROM unnest(NEW.to_assets) u) <> cardinality(NEW.to_assets) THEN
        RAISE EXCEPTION 'twin: a lineage event names each asset once' USING ERRCODE = 'check_violation';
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

CREATE FUNCTION twin_restricted_access_audit_stamp() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.at := clock_timestamp();
    NEW.recorded_by := session_user;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_restricted_access_audit_stamp BEFORE INSERT ON restricted_access_audit
    FOR EACH ROW EXECUTE FUNCTION twin_restricted_access_audit_stamp();

CREATE FUNCTION twin_asset_unit_final_state() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.status IN ('demolished', 'merged', 'split') AND NEW.status IS DISTINCT FROM OLD.status
       AND EXISTS (SELECT 1 FROM asset_registration r WHERE r.asset_uid = OLD.asset_uid) THEN
        RAISE EXCEPTION 'twin identity: % is % — a final state; the identifier is not used again', OLD.wsp_id, OLD.status
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_asset_unit_final_state BEFORE UPDATE OF status ON asset
    FOR EACH ROW EXECUTE FUNCTION twin_asset_unit_final_state();

-- The order of lineage events (see the header). ALWAYS: nobody supplies a position in history.
ALTER TABLE asset_lineage ADD COLUMN event_seq bigint GENERATED ALWAYS AS IDENTITY;
CREATE UNIQUE INDEX ux_asset_lineage_event_seq ON asset_lineage (event_seq);
