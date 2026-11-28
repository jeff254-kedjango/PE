-- twin 0008 — M5.1b hardening of the identity foundation (0006, 0007). Forward-only and additive: no table,
-- column, constraint, index, trigger, function or grant of an earlier migration is changed or removed.
--
-- What the DATABASE enforces in addition, from here on (each rule binds every role except a superuser):
--   1. a checkpoint of an import (m4_import_batch) continues the chain of the dataset it belongs to: the next
--      batch number, starting at the first row that is not yet checkpointed, never beyond the rows the manifest
--      records, never for a completed import, never for a dataset that is only registered. A false, repeated or
--      out-of-sequence checkpoint cannot be stored — whoever writes it;
--   2. the evidence a decision rests on is SEALED when its import completes: no candidate, candidate member,
--      footprint key or pair can be added to a run whose evidence load is complete (and so reconciled). A replay
--      stores nothing and is unaffected;
--   3. a cross-reference from an asset to a SOURCE RECORD (asset_xref.external_id = 'srk1:…') exists only as the
--      consequence of an admission that rested on that record, or of a duplicate correction that carries it to
--      the surviving asset — and a source record has at most ONE open cross-reference at a time;
--   4. the identifier of an asset that is not simulated is a canonical ULID: 26 Crockford characters whose first
--      is 0–7 (a 128-bit value; a larger first character does not decode to one).
-- And one read view: v_m4_import_accounting — per dataset of an import, what the manifest expects and what the
-- checkpoints account for.
--
-- Nothing here creates or approves an admission policy or a validation record: none is installed.

-- ---- 1. the checkpoint chain ----------------------------------------------------------------------------------
CREATE FUNCTION twin_m4_import_batch_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    expected bigint;
    disp     text;
    closed   boolean;
    nxt      integer;
    done     bigint;
BEGIN
    SELECT d.rows_expected, d.disposition, i.completed_at IS NOT NULL INTO expected, disp, closed
      FROM m4_import_dataset d JOIN m4_import i ON i.import_uid = d.import_uid
     WHERE d.import_uid = NEW.import_uid AND d.path = NEW.path;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'twin import: % is not a dataset of import %', NEW.path, NEW.import_uid
            USING ERRCODE = 'foreign_key_violation';
    END IF;
    IF closed THEN
        RAISE EXCEPTION 'twin import: import % is complete; no checkpoint can be added to it', NEW.import_uid
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF disp <> 'load' THEN
        RAISE EXCEPTION 'twin import: dataset % is only registered (%); it has no checkpoints', NEW.path, disp
            USING ERRCODE = 'restrict_violation';
    END IF;
    SELECT coalesce(max(b.batch_no) + 1, 0), coalesce(sum(b.rows_read), 0) INTO nxt, done
      FROM m4_import_batch b WHERE b.import_uid = NEW.import_uid AND b.path = NEW.path;
    IF NEW.batch_no <> nxt OR NEW.first_row <> done THEN
        RAISE EXCEPTION 'twin import: checkpoint % of % starts at row %; the chain continues with batch % at row %',
            NEW.batch_no, NEW.path, NEW.first_row, nxt, done USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF done + NEW.rows_read > expected THEN
        RAISE EXCEPTION 'twin import: checkpoint % of % would account for % rows; the manifest records %',
            NEW.batch_no, NEW.path, done + NEW.rows_read, expected USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_m4_import_batch_check BEFORE INSERT ON m4_import_batch
    FOR EACH ROW EXECUTE FUNCTION twin_m4_import_batch_check();

-- ---- 2. evidence is sealed when its import completes ------------------------------------------------------------
-- Statement triggers over the rows a statement actually stored (ON CONFLICT DO NOTHING stores none on a replay):
-- one lookup per statement, not per row — a batch of the import is one statement per table.
CREATE FUNCTION twin_m4_evidence_sealed() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    rid text;
BEGIN
    SELECT r.processing_run_id INTO rid
      FROM m4_import i JOIN m4_run r ON r.run_no = i.run_no
     WHERE i.import_kind = 'evidence_load' AND i.completed_at IS NOT NULL
       AND i.run_no IN (SELECT DISTINCT n.run_no FROM stored n)
     LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION 'twin import: the evidence of run % is complete and sealed; nothing can be added to % of that run',
            rid, TG_TABLE_NAME USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER trg_m4_candidate_sealed AFTER INSERT ON m4_candidate REFERENCING NEW TABLE AS stored
    FOR EACH STATEMENT EXECUTE FUNCTION twin_m4_evidence_sealed();
CREATE TRIGGER trg_m4_candidate_member_sealed AFTER INSERT ON m4_candidate_member REFERENCING NEW TABLE AS stored
    FOR EACH STATEMENT EXECUTE FUNCTION twin_m4_evidence_sealed();
CREATE TRIGGER trg_m4_footprint_key_sealed AFTER INSERT ON m4_footprint_key REFERENCING NEW TABLE AS stored
    FOR EACH STATEMENT EXECUTE FUNCTION twin_m4_evidence_sealed();
CREATE TRIGGER trg_m4_match_pair_sealed AFTER INSERT ON m4_match_pair REFERENCING NEW TABLE AS stored
    FOR EACH STATEMENT EXECUTE FUNCTION twin_m4_evidence_sealed();

-- ---- 3. source-record cross-references ------------------------------------------------------------------------
-- An external_id of the form srk1:… is a source_record_key (0006). Other reference kinds (M5.2: InSAR, Weespas,
-- Commerce) use other identifiers and are not touched by this rule.
CREATE FUNCTION twin_asset_xref_source_record_check() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.external_id NOT LIKE 'srk1:%' THEN
        RETURN NEW;
    END IF;
    -- written by an admission: the record is one the admission of this very asset rested on …
    IF EXISTS (SELECT 1 FROM identity_admission_member m
                WHERE m.asset_uid = NEW.asset_uid AND m.source_record_key = NEW.external_id AND m.source_id = NEW.source_id) THEN
        RETURN NEW;
    END IF;
    -- … or carried over by a duplicate correction recorded in this transaction, from an asset that held it
    IF EXISTS (SELECT 1 FROM asset_lineage l
                WHERE l.event_type = 'duplicate_correction' AND l.recorded_at = transaction_timestamp()
                  AND NEW.asset_uid = ANY (l.to_assets)
                  AND EXISTS (SELECT 1 FROM asset_xref x WHERE x.asset_uid = ANY (l.from_assets)
                                 AND x.source_id = NEW.source_id AND x.external_id = NEW.external_id)) THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'twin identity: a cross-reference to source record % is written only by the admission that rested on it or by a duplicate correction',
        NEW.external_id USING ERRCODE = 'restrict_violation';
END $$;
CREATE TRIGGER trg_asset_xref_source_record BEFORE INSERT ON asset_xref
    FOR EACH ROW EXECUTE FUNCTION twin_asset_xref_source_record_check();

-- One open reference per source record: a record points at one asset at a time (a duplicate correction closes
-- the reference on the duplicate and opens it on the surviving asset in one statement).
CREATE UNIQUE INDEX ux_asset_xref_open_source_record ON asset_xref (external_id)
    WHERE valid_to IS NULL AND external_id LIKE 'srk1:%';

-- ---- 4. canonical ULID for every identity that is not simulated -------------------------------------------------
-- twin_mint_wsp_id() has always produced canonical ULIDs; this makes it a property of the table for the
-- identities that matter. Simulated assets (test and simulation fixtures, never a real building) keep the 0002
-- format rule only. NOT VALID: rows that exist are not re-read by the upgrade (the registry holds no real asset
-- before an admission policy exists); every row written from now on is checked.
ALTER TABLE asset ADD CONSTRAINT asset_wsp_id_canonical_ulid
    CHECK (origin_class = 'simulated' OR wsp_id ~ '^wsp:[a-z_]+:[0-7][0-9A-HJKMNP-TV-Z]{25}$') NOT VALID;

-- ---- read view: what an import accounts for, per dataset --------------------------------------------------------
-- rows_checkpointed = rows read from the file, staged, checked and committed with a checkpoint (a batch is
-- stored whole or not at all: read = staged = checked for every checkpointed row); rows_stored + rows_already_present
-- = rows_checkpointed (CHECK on m4_import_batch). outstanding = 0 for every loaded dataset of a complete import.
CREATE VIEW v_m4_import_accounting AS
SELECT i.import_uid, r.processing_run_id, r.evidence_class, i.import_kind,
       CASE WHEN i.completed_at IS NULL THEN 'incomplete' ELSE 'complete' END AS import_status,
       d.path, d.dataset, d.source_key, d.county_key, d.disposition, d.rows_expected,
       coalesce(b.batches, 0) AS batches,
       coalesce(b.rows_read, 0) AS rows_checkpointed,
       coalesce(b.rows_inserted, 0) AS rows_stored,
       coalesce(b.rows_existing, 0) AS rows_already_present,
       CASE WHEN d.disposition = 'load' THEN d.rows_expected - coalesce(b.rows_read, 0) ELSE 0 END AS rows_outstanding,
       b.first_commit, b.last_commit,
       CASE WHEN d.disposition <> 'load' THEN 'registered_only'
            WHEN coalesce(b.rows_read, 0) = d.rows_expected THEN 'checkpointed'
            WHEN coalesce(b.rows_read, 0) = 0 THEN 'not_started'
            ELSE 'in_progress' END AS dataset_status
  FROM m4_import i
  JOIN m4_run r ON r.run_no = i.run_no
  JOIN m4_import_dataset d ON d.import_uid = i.import_uid
  LEFT JOIN (SELECT import_uid, path, count(*) AS batches, sum(rows_read)::bigint AS rows_read,
                    sum(rows_inserted)::bigint AS rows_inserted, sum(rows_existing)::bigint AS rows_existing,
                    min(committed_at) AS first_commit, max(committed_at) AS last_commit
               FROM m4_import_batch GROUP BY import_uid, path) b ON b.import_uid = d.import_uid AND b.path = d.path;
