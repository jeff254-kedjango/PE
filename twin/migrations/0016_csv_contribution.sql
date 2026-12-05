-- twin 0016 — the initial Weespas professional CSV data contribution (M7; the first slice of ADR-0014, Owner
-- direction of 2026-12-04). Forward-only; 0001–0015 and their checksums are untouched. No table, column, view or row
-- of an earlier migration is removed or rewritten.
--
-- What this is: the durable record of a CSV file an AUTHENTICATED, AUTHORISED contributor submitted for a DECLARED
-- purpose, of what the validator found, and — only when it found nothing — of the immutable dataset version that was
-- registered and made available to the workflow of that purpose. It is NOT the ADC platform (ADC-01 … ADC-12 keep
-- their milestone allocations): no purpose catalogue service, no adaptation, no promotion, no approval workflow.
--
-- Two steps, two credentials — the pattern of the reviewer's decision (0009):
--     twin_contributor   the API's contribution credential. INSERT on contribution_submission and
--                        contribution_original, nothing else. It files WHAT WAS RECEIVED; it cannot accept anything.
--     twin_worker        validates one submission and, in ONE transaction, records its result and (accepted only)
--                        registers the dataset version through the EXISTING generation / provenance / label /
--                        observation tables. A fault rolls the whole registration back.
--
-- 1. contribution_submission   who submitted what, for which purpose, declared how — and the SHA-256 of the bytes.
-- 2. contribution_original     the original bytes, verbatim. The database itself checks that they hash to the recorded
--                              value. Readable by the worker and the backup only (ops/db/privileges.py
--                              RoleModel.restricted_read): the API's own credentials cannot read a file back.
-- 3. contribution_result       one per submission: accepted | rejected | quarantined, with machine-readable reasons.
-- 4. contribution_dataset_version   an accepted submission as version N of the contributor's dataset. The database
--                              refuses a version without an 'accepted' result, a version that skips a number, and a
--                              version that does not name its predecessor: an upload is never a dataset by itself.
-- 5. contribution_event        what the worker did with a submission, in order (the audit history).
-- 6. Calibration / evaluation separation is NOT re-implemented here. It is the rule of migration 0015
--    (match_label_set.purpose, twin_match_label_set_purpose(), trg_match_label_separation: a labelled pair is in
--    calibration sets or in independent-evaluation sets, never in both). A contributed label set states its purpose in
--    that column — 'calibration' or 'independent_evaluation' — and its role in contribution_dataset_version.label_role,
--    which 0015's function also reads; the two always agree (checked below).
-- 7. The data-source catalogue is not touched. A real field measurement is registered under the existing source
--    'field.weespas_personnel' with origin 'field_observation'; a SYNTHETIC engineering fixture that travels this path
--    is registered under the same source with origin 'simulated' and a simulation run (the convention of the M5.1
--    fixtures: the source a fixture stands in for, the origin that says what it is) — never as a field observation.
--
-- Nothing is installed: no submission, no dataset, no label, no data source.

-- ---- 1. what was submitted (append-only; filed by twin_contributor) --------------------------------------------------
CREATE TABLE contribution_submission (
    submission_uid         uuid PRIMARY KEY,
    -- SHA-256 over (contributor, purpose, dataset key, declaration, bytes): the SAME submission again is this row.
    submission_key         text NOT NULL UNIQUE CHECK (submission_key ~ '^[0-9a-f]{64}$'),
    contributor_subject    text NOT NULL CHECK (length(contributor_subject) BETWEEN 1 AND 200),   -- Weespas subject id, never a name
    contributor_role       text NOT NULL CHECK (length(contributor_role) BETWEEN 1 AND 60),
    authorization_evidence jsonb NOT NULL CHECK (jsonb_typeof(authorization_evidence) = 'object'),
    purpose                text NOT NULL CHECK (length(purpose) BETWEEN 1 AND 80),       -- as declared; the validator decides
    dataset_key            text NOT NULL CHECK (length(dataset_key) BETWEEN 1 AND 80),   -- as declared; the validator decides
    declaration            jsonb NOT NULL CHECK (jsonb_typeof(declaration) = 'object'),
    declaration_sha256     text NOT NULL CHECK (declaration_sha256 ~ '^[0-9a-f]{64}$'),
    -- a display name only: never a path, never used to read or write a file
    original_filename      text NOT NULL CHECK (original_filename ~ '^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$'),
    declared_content_type  text NOT NULL CHECK (length(declared_content_type) <= 120),
    declared_sha256        text CHECK (length(declared_sha256) <= 128),   -- the client's own checksum, as sent (verified by the validator)
    original_sha256        text NOT NULL CHECK (original_sha256 ~ '^[0-9a-f]{64}$'),
    original_bytes         bigint NOT NULL CHECK (original_bytes BETWEEN 0 AND 5242880),
    request_id             text NOT NULL CHECK (length(request_id) <= 64),
    submitted_at           timestamptz NOT NULL DEFAULT clock_timestamp(),
    submitted_by           text NOT NULL DEFAULT session_user
);
CREATE INDEX ix_contribution_submission_contributor ON contribution_submission (contributor_subject, submitted_at DESC);

-- Server-assigned: nobody supplies when a submission arrived or which credential filed it.
CREATE FUNCTION twin_contribution_submission_stamp() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.submitted_at := clock_timestamp();
    NEW.submitted_by := session_user;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_contribution_submission_stamp BEFORE INSERT ON contribution_submission
    FOR EACH ROW EXECUTE FUNCTION twin_contribution_submission_stamp();

-- ---- 2. the original bytes (append-only; filed with the submission; read by the worker and the backup only) ---------
CREATE TABLE contribution_original (
    submission_uid uuid PRIMARY KEY REFERENCES contribution_submission,
    content        bytea NOT NULL CHECK (octet_length(content) <= 5242880),
    sha256         text NOT NULL,
    stored_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (sha256 = encode(sha256(content), 'hex'))          -- the stored bytes ARE the bytes that were hashed
);

CREATE FUNCTION twin_contribution_original_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    s contribution_submission%ROWTYPE;
BEGIN
    SELECT * INTO s FROM contribution_submission WHERE submission_uid = NEW.submission_uid;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'twin contribution: no submission % for these bytes', NEW.submission_uid
            USING ERRCODE = 'foreign_key_violation';
    END IF;
    IF s.original_sha256 <> NEW.sha256 OR s.original_bytes <> octet_length(NEW.content) THEN
        RAISE EXCEPTION 'twin contribution: the bytes are not the ones submission % recorded (sha256 / size differ)',
            NEW.submission_uid USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    NEW.stored_at := clock_timestamp();
    RETURN NEW;
END $$;
CREATE TRIGGER trg_contribution_original_check BEFORE INSERT ON contribution_original
    FOR EACH ROW EXECUTE FUNCTION twin_contribution_original_check();

-- ---- 3. what the validator found (append-only; twin_worker) ---------------------------------------------------------
CREATE TABLE contribution_result (
    submission_uid    uuid PRIMARY KEY REFERENCES contribution_submission,
    -- rejected: the file or its declaration cannot be read as the declared contract. quarantined: it can, and at
    -- least one record or reference is not acceptable. Neither registers anything.
    status            text NOT NULL CHECK (status IN ('accepted', 'rejected', 'quarantined')),
    reasons           jsonb NOT NULL CHECK (jsonb_typeof(reasons) = 'array'),     -- [{code, message, row, column}]
    report            jsonb NOT NULL CHECK (jsonb_typeof(report) = 'object'),
    validator_version text NOT NULL CHECK (validator_version <> ''),
    processed_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
    processed_by      text NOT NULL DEFAULT session_user,
    CHECK ((status = 'accepted') = (jsonb_array_length(reasons) = 0))
);

-- ---- 4. accepted datasets, immutably versioned (append-only; twin_worker) -------------------------------------------
CREATE TABLE contribution_dataset_version (
    version_uid            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    submission_uid         uuid NOT NULL UNIQUE REFERENCES contribution_result,
    contributor_subject    text NOT NULL,
    purpose                text NOT NULL CHECK (purpose IN ('match_reference_labels', 'field_observations')),
    schema_id              text NOT NULL CHECK (schema_id <> ''),
    dataset_key            text NOT NULL CHECK (dataset_key ~ '^[a-z][a-z0-9_.-]{2,63}$'),
    version                integer NOT NULL CHECK (version >= 1),
    supersedes_version_uid uuid UNIQUE REFERENCES contribution_dataset_version,
    original_sha256        text NOT NULL CHECK (original_sha256 ~ '^[0-9a-f]{64}$'),
    generation_uid         uuid NOT NULL UNIQUE REFERENCES dataset_generation,
    provenance_uid         uuid REFERENCES provenance,                 -- field observations: the layer they were written under
    label_set_id           text UNIQUE REFERENCES match_label_set,     -- reference labels: the label set they were written as
    label_role             text CHECK (label_role IN ('calibration', 'evaluation')),
    records                integer NOT NULL CHECK (records >= 1),
    transformations        jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(transformations) = 'array'),
    registered_at          timestamptz NOT NULL DEFAULT clock_timestamp(),
    registered_by          text NOT NULL DEFAULT session_user,
    UNIQUE (contributor_subject, purpose, dataset_key, version),
    CHECK ((version = 1) = (supersedes_version_uid IS NULL)),
    CHECK ((purpose = 'match_reference_labels') = (label_set_id IS NOT NULL)),
    CHECK ((label_set_id IS NULL) = (label_role IS NULL)),
    CHECK ((purpose = 'field_observations') = (provenance_uid IS NOT NULL))
);

CREATE FUNCTION twin_contribution_dataset_version_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    s    contribution_submission%ROWTYPE;
    prev contribution_dataset_version%ROWTYPE;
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
    NEW.registered_at := clock_timestamp();
    NEW.registered_by := session_user;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_contribution_dataset_version_check BEFORE INSERT ON contribution_dataset_version
    FOR EACH ROW EXECUTE FUNCTION twin_contribution_dataset_version_check();

-- ---- 5. processing history (append-only; twin_worker) ---------------------------------------------------------------
CREATE TABLE contribution_event (
    event_uid      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    event_seq      bigint GENERATED ALWAYS AS IDENTITY UNIQUE,      -- ALWAYS: nobody supplies a position in history
    submission_uid uuid NOT NULL REFERENCES contribution_submission,
    event          text NOT NULL CHECK (event IN ('integrity_verified', 'rejected', 'quarantined', 'accepted',
                                                  'registered', 'made_available', 'processing_failed')),
    detail         jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(detail) = 'object'),
    at             timestamptz NOT NULL DEFAULT clock_timestamp(),
    recorded_by    text NOT NULL DEFAULT session_user
);
CREATE INDEX ix_contribution_event_submission ON contribution_event (submission_uid, event_seq);

-- ---- read views -----------------------------------------------------------------------------------------------------
-- Every submission with its state: 'pending' until the worker recorded a result.
CREATE VIEW v_contribution_submission AS
SELECT s.submission_uid, s.contributor_subject, s.contributor_role, s.purpose, s.dataset_key, s.declaration,
       s.original_filename, s.original_sha256, s.original_bytes, s.declared_sha256, s.submitted_at, s.request_id,
       coalesce(r.status, 'pending') AS status, r.reasons, r.report, r.validator_version, r.processed_at,
       v.version_uid, v.version, v.supersedes_version_uid, v.schema_id, v.generation_uid, v.provenance_uid, v.label_set_id,
       v.label_role, v.records, v.transformations, v.registered_at,
       v.version_uid IS NOT NULL
           AND NOT EXISTS (SELECT 1 FROM contribution_dataset_version n WHERE n.supersedes_version_uid = v.version_uid) AS is_current
  FROM contribution_submission s
  LEFT JOIN contribution_result r ON r.submission_uid = s.submission_uid
  LEFT JOIN contribution_dataset_version v ON v.submission_uid = s.submission_uid;

-- What the matching-evaluation path reads: the label sets accepted contributions registered, with their role,
-- dataset version, contributor, checksum and lineage. Whether a set is an INDEPENDENT reference is what the
-- contributor declared (match_label_set.reference_class); nothing here approves it (ADC-11, D-3).
CREATE VIEW v_contribution_label_set AS
SELECT v.label_set_id, v.label_role, ls.purpose, ls.reference_class, r.processing_run_id, r.evidence_class AS run_evidence_class,
       v.contributor_subject, v.dataset_key, v.version, v.version_uid, v.supersedes_version_uid, v.schema_id,
       v.original_sha256, v.generation_uid, g.external_generation_id, g.manifest_sha256, g.contains_simulated,
       v.records, v.registered_at,
       NOT EXISTS (SELECT 1 FROM contribution_dataset_version n WHERE n.supersedes_version_uid = v.version_uid) AS is_current
  FROM contribution_dataset_version v
  JOIN match_label_set ls ON ls.label_set_id = v.label_set_id
  JOIN m4_run r ON r.run_no = ls.run_no
  JOIN dataset_generation g ON g.generation_uid = v.generation_uid;

-- ---- guards ---------------------------------------------------------------------------------------------------------
CREATE TRIGGER trg_contribution_submission_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON contribution_submission
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_contribution_original_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON contribution_original
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_contribution_result_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON contribution_result
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_contribution_dataset_version_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON contribution_dataset_version
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_contribution_event_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON contribution_event
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
