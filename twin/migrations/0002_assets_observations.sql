-- twin 0002 — permanent asset identity (foundation only), geometry versions, external
-- cross-references, attribute assertions, and source-neutral observations, including the field-
-- observation foundation. Matching, review queues and the inspection workflow are later
-- milestones (M5, M13); this migration creates their contracts, not their logic.
--
-- 04-spatial-asset-data-model.md §2–§7. No asset or observation is created here.

-- ---- identity -----------------------------------------------------------------------------------
CREATE TABLE asset (
    asset_uid    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    -- wsp:<kind>:<ULID> (Crockford base32): opaque, never reused, carries no geography or source.
    wsp_id       text NOT NULL UNIQUE CHECK (wsp_id ~ '^wsp:[a-z_]+:[0-9A-HJKMNP-TV-Z]{26}$'),
    kind         text NOT NULL CHECK (kind IN (
                     'country', 'county', 'sub_county', 'ward', 'locality', 'parcel', 'building',
                     'building_part', 'dwelling', 'road_segment', 'bridge', 'dam_reservoir',
                     'utility_asset', 'facility', 'natural_unit', 'business_location')),
    status       text NOT NULL DEFAULT 'active'
                 CHECK (status IN ('active', 'retired', 'demolished', 'merged', 'split')),
    -- An asset known only from simulated data is a simulated asset: it is never a real building.
    origin_class data_origin NOT NULL CHECK (origin_class IN ('simulated', 'satellite_derived',
                                                              'field_observation', 'external_reference')),
    parent_uid   uuid REFERENCES asset,
    valid_from   date,
    valid_to     date,
    created_at   timestamptz NOT NULL DEFAULT now(),
    CHECK (split_part(wsp_id, ':', 2) = kind),
    CHECK (valid_to IS NULL OR valid_from IS NULL OR valid_from <= valid_to)
);

CREATE TABLE asset_geometry_version (
    asset_uid      uuid NOT NULL REFERENCES asset,
    version        integer NOT NULL CHECK (version >= 1),
    geom           geometry(Geometry, 4326) NOT NULL CHECK (ST_IsValid(geom) AND NOT ST_IsEmpty(geom)),
    provenance_uid uuid NOT NULL REFERENCES provenance,
    valid_from     timestamptz,
    valid_to       timestamptz,
    recorded_at    timestamptz NOT NULL DEFAULT now(),
    superseded_at  timestamptz,
    PRIMARY KEY (asset_uid, version)
);
CREATE INDEX ix_asset_geometry_geom ON asset_geometry_version USING gist (geom);

CREATE TABLE asset_xref (
    asset_uid        uuid NOT NULL REFERENCES asset,
    source_id        text NOT NULL REFERENCES data_source,
    external_id      text NOT NULL,
    source_version   text NOT NULL,             -- 'UNKNOWN' allowed, never empty
    match_method     text NOT NULL,
    match_confidence double precision CHECK (match_confidence BETWEEN 0 AND 1),   -- NULL = not assessed
    review_state     text NOT NULL DEFAULT 'unreviewed'
                     CHECK (review_state IN ('unreviewed', 'auto_accepted', 'reviewed', 'rejected')),
    valid_from       timestamptz NOT NULL DEFAULT now(),
    valid_to         timestamptz,
    PRIMARY KEY (source_id, external_id, valid_from),
    CHECK (source_version <> '')
);
CREATE INDEX ix_asset_xref_asset ON asset_xref (asset_uid);

CREATE TABLE asset_lineage (
    event_uid      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    event_type     text NOT NULL CHECK (event_type IN ('split', 'merge', 'demolished', 'replaced_by',
                                                       'geometry_refined', 'extension')),
    from_assets    uuid[] NOT NULL,
    to_assets      uuid[] NOT NULL,
    effective_date date,
    evidence_ref   text NOT NULL,
    recorded_by    text NOT NULL DEFAULT session_user,
    recorded_at    timestamptz NOT NULL DEFAULT now()
);

-- A material attribute is an assertion with its own provenance; conflicting assertions coexist.
CREATE TABLE attribute_assertion (
    assertion_uid  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    asset_uid      uuid NOT NULL REFERENCES asset,
    attribute      text NOT NULL CHECK (attribute ~ '^[a-z][a-z0-9_]*$'),
    value          jsonb NOT NULL,
    unit           text NOT NULL,                     -- '1' for dimensionless / categorical
    provenance_uid uuid NOT NULL,
    origin_class   data_origin NOT NULL CHECK (origin_class <> 'unavailable'),
    confidence     double precision CHECK (confidence BETWEEN 0 AND 1),   -- NULL = UNKNOWN, never 1
    evidence_state text NOT NULL DEFAULT 'submitted'
                   CHECK (evidence_state IN ('submitted', 'under_review', 'professionally_verified',
                                             'contested', 'rejected', 'superseded', 'not_applicable')),
    valid_from     timestamptz,
    valid_to       timestamptz,
    recorded_at    timestamptz NOT NULL DEFAULT now(),
    superseded_at  timestamptz,
    FOREIGN KEY (provenance_uid, origin_class) REFERENCES provenance (provenance_uid, origin_class)
);
CREATE INDEX ix_attribute_assertion_asset ON attribute_assertion (asset_uid, attribute);

-- ---- observations (source-neutral) --------------------------------------------------------------
-- One table for every measured or generated value of the world, whatever produced it. origin_class
-- is bound to the provenance record (composite foreign key), so an observation cannot claim another
-- origin than its provenance; corrections are NEW rows that supersede a row of the SAME origin
-- (composite foreign key again): a field measurement never overwrites a satellite value, and no
-- value is ever updated in place (append-only).
CREATE TABLE observation (
    observation_uid            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    provenance_uid             uuid NOT NULL,
    origin_class               data_origin NOT NULL CHECK (origin_class <> 'unavailable'),
    source_record_key          text NOT NULL,           -- stable key of the record within its provenance
    subject_ref                text NOT NULL,           -- the producer's subject key, e.g. insar:huruma:building:17
    asset_uid                  uuid REFERENCES asset,   -- resolved identity, when known (M5)
    quantity                   text NOT NULL CHECK (quantity ~ '^[a-z][a-z0-9_]*$'),
    value                      double precision,
    value_text                 text,
    unit                       text NOT NULL,
    uncertainty                double precision CHECK (uncertainty >= 0),
    uncertainty_kind           text NOT NULL CHECK (uncertainty_kind IN ('1sigma', '2sigma', 'range', 'unknown')),
    observed_at                timestamptz,
    observed_range             tstzrange,
    geom                       geometry(Geometry, 4326) NOT NULL CHECK (ST_IsValid(geom) AND NOT ST_IsEmpty(geom)),
    position_accuracy_m        double precision CHECK (position_accuracy_m >= 0),
    position_accuracy_basis    text NOT NULL,           -- how the accuracy is known, or 'not_assessed'
    method                     text NOT NULL,
    supersedes_observation_uid uuid,
    recorded_at                timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (provenance_uid, origin_class) REFERENCES provenance (provenance_uid, origin_class),
    UNIQUE (observation_uid, origin_class),
    FOREIGN KEY (supersedes_observation_uid, origin_class) REFERENCES observation (observation_uid, origin_class),
    UNIQUE (provenance_uid, source_record_key),
    CHECK (value IS NOT NULL OR value_text IS NOT NULL),
    CHECK (value IS NULL OR value NOT IN ('NaN', 'Infinity', '-Infinity')),  -- finite values only
    CHECK (observed_at IS NOT NULL OR observed_range IS NOT NULL),
    CHECK ((uncertainty_kind = 'unknown') = (uncertainty IS NULL)),
    CHECK ((position_accuracy_m IS NULL) = (position_accuracy_basis = 'not_assessed')),
    CHECK (supersedes_observation_uid IS NULL OR supersedes_observation_uid <> observation_uid)
);
CREATE INDEX ix_observation_geom ON observation USING gist (geom);
CREATE INDEX ix_observation_asset ON observation (asset_uid) WHERE asset_uid IS NOT NULL;
CREATE INDEX ix_observation_subject ON observation (subject_ref, quantity);

-- Field-observation detail: who measured, with what, calibrated when, how well. Only a
-- field_observation can have one (composite FK), and every field_observation must (deferred check).
CREATE TABLE field_observation_detail (
    observation_uid       uuid PRIMARY KEY,
    origin_class          data_origin NOT NULL DEFAULT 'field_observation' CHECK (origin_class = 'field_observation'),
    observer_subject      text NOT NULL,        -- authenticated Weespas subject id (never a name or phone)
    observer_role         text NOT NULL,
    credential_ref        text,
    equipment             text,
    equipment_serial      text,
    calibration_ref       text,
    calibration_date      date,
    measurement_method    text NOT NULL,
    evidence              jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(evidence) = 'array'),
    missing_metadata      text[] NOT NULL,
    FOREIGN KEY (observation_uid, origin_class) REFERENCES observation (observation_uid, origin_class),
    CHECK ((credential_ref IS NULL) = ('credential_ref' = ANY (missing_metadata))),
    CHECK ((equipment IS NULL) = ('equipment' = ANY (missing_metadata))),
    CHECK ((equipment_serial IS NULL) = ('equipment_serial' = ANY (missing_metadata))),
    CHECK ((calibration_ref IS NULL) = ('calibration_ref' = ANY (missing_metadata))),
    CHECK ((calibration_date IS NULL) = ('calibration_date' = ANY (missing_metadata)))
);

-- Review history of an observation (06 §6.2 evidence states). The current state is the latest row;
-- no state is ever edited. A field observation starts unreviewed: being collected in person does
-- not make it authoritative.
CREATE TABLE observation_review (
    review_uid      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    observation_uid uuid NOT NULL REFERENCES observation,
    state           text NOT NULL CHECK (state IN ('submitted', 'under_review', 'professionally_verified',
                                                   'contested', 'rejected', 'superseded')),
    decided_by      text NOT NULL,
    reason          text NOT NULL,
    decided_at      timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX ix_observation_review ON observation_review (observation_uid, decided_at DESC);

CREATE FUNCTION twin_check_field_detail() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.origin_class = 'field_observation'
       AND NOT EXISTS (SELECT 1 FROM field_observation_detail d WHERE d.observation_uid = NEW.observation_uid) THEN
        RAISE EXCEPTION 'twin: field observation % has no field_observation_detail (observer, method, equipment)',
            NEW.observation_uid USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NULL;
END $$;

CREATE CONSTRAINT TRIGGER trg_observation_field_detail AFTER INSERT ON observation
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION twin_check_field_detail();

-- ---- read views ---------------------------------------------------------------------------------
-- Every observation with the facts needed to compare sources without conflating them.
CREATE VIEW v_observation_evidence AS
SELECT o.observation_uid, o.asset_uid, o.subject_ref, o.quantity, o.value, o.value_text, o.unit,
       o.uncertainty, o.uncertainty_kind, o.observed_at, o.observed_range, o.geom,
       o.position_accuracy_m, o.position_accuracy_basis, o.method, o.origin_class,
       p.rests_on_simulation, p.layer, p.scope, p.source_id, p.source_classification, p.review_state,
       g.source_system, g.external_generation_id, g.generation_uid, o.supersedes_observation_uid,
       NOT EXISTS (SELECT 1 FROM observation s WHERE s.supersedes_observation_uid = o.observation_uid) AS is_current,
       o.recorded_at
  FROM observation o
  JOIN provenance p ON p.provenance_uid = o.provenance_uid
  JOIN dataset_generation g ON g.generation_uid = p.generation_uid;

-- ---- guards -------------------------------------------------------------------------------------
CREATE TRIGGER trg_observation_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON observation
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_field_observation_detail_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON field_observation_detail
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_observation_review_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON observation_review
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_asset_lineage_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON asset_lineage
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_asset_guard BEFORE UPDATE OR DELETE ON asset
    FOR EACH ROW EXECUTE FUNCTION twin_restrict_update('any', 'status', 'valid_to');
CREATE TRIGGER trg_asset_geometry_version_guard BEFORE UPDATE OR DELETE ON asset_geometry_version
    FOR EACH ROW EXECUTE FUNCTION twin_restrict_update('close_only', 'valid_to', 'superseded_at');
CREATE TRIGGER trg_asset_xref_guard BEFORE UPDATE OR DELETE ON asset_xref
    FOR EACH ROW EXECUTE FUNCTION twin_restrict_update('close_only', 'valid_to');
CREATE TRIGGER trg_attribute_assertion_guard BEFORE UPDATE OR DELETE ON attribute_assertion
    FOR EACH ROW EXECUTE FUNCTION twin_restrict_update('close_only', 'superseded_at');
