-- twin 0006 — M5.1 identity evidence: the M4 building-inventory evidence, persisted with its provenance.
--
-- Three identity levels are kept apart (docs/insar-city-digital-twin/11-m5-1-identity-foundation.md):
--   level 1  source records      source_release / source_file / source_record   (source-scoped, not run-scoped)
--   level 2  candidate identity  m4_run / m4_candidate / m4_candidate_member / m4_match_pair …  (scoped to one M4 run)
--   level 3  canonical assets    asset (0002) — written only through an admission decision (0007)
-- Nothing here creates an asset, a wsp: identifier or an asset_xref: an imported candidate stays a candidate.
--
-- Reused, not duplicated: dataset_generation (one per imported run manifest, verbatim), processing_run,
-- processing_input (the hashed raw inputs of the M4 run) and provenance (one per source layer and one for the
-- candidate layer) carry the run's lineage; data_source is the source catalogue.
--
-- Additive only: no existing table, column, constraint, index, trigger or grant is changed or removed.
-- Every evidence table is append-only (statement guard + no UPDATE/DELETE grant to twin_worker). The single
-- mutable row is m4_import, which may only be CLOSED once (completed_at, reconciliation). The m4_stage_* tables
-- are transient: a batch is staged, validated, moved and removed inside ONE transaction (twin_worker can create
-- neither temporary tables nor indexes, so the staging area is part of the schema).

-- ---- preconditions --------------------------------------------------------------------------------------------
DO $$
BEGIN
    IF current_setting('server_encoding') <> 'UTF8' THEN
        RAISE EXCEPTION 'twin 0006: the database encoding must be UTF8 (found %): source-record keys hash UTF-8 bytes',
            current_setting('server_encoding');
    END IF;
END $$;

-- ---- source catalogue additions ------------------------------------------------------------------------------
-- Only the sources the M4 inventory actually carries. Licences are recorded as found; nothing is cleared:
-- licence_verified stays false, internal_use / distribution_clearance / legal_review keep their defaults
-- (not_authorized / pending_legal_review / pending) — M4 recorded no owner authorisation for these sources.
INSERT INTO data_source (source_id, name, origin_class, provider, catalogue_ref, licence, licence_verified, permitted_use, notes) VALUES
 ('footprints.microsoft_global_ml_buildings', 'Microsoft Global ML Building Footprints', 'external_reference', 'Microsoft',
  'DS-BLD-004',
  'acquired microsoft/LICENSE states "CLDA Permissive 2.0" [sic]; the catalogue (DS-BLD-004) recorded ODbL — NOT VERIFIED', false,
  'NOT VERIFIED', 'the files carry no feature identifier: records are addressed by source_record_key (twin 0006)'),
 ('m4.building_candidates', 'M4 building candidates (run-scoped groupings of source footprints; twin/inventory)', 'derived',
  'Weespas PE (derived from the footprint sources of the run)', 'NOT APPLICABLE',
  'derived in-house; inherits the licences of the member sources (share-alike question OPEN: ADR-0008, Q-08)', false,
  'candidate evidence only — never a permanent identity and never a merge decision',
  'match thresholds are PROVISIONAL and uncalibrated (04 §3.3)');

-- ---- the logical M4 run and its imports -----------------------------------------------------------------------
-- One row per processing_run_id — the identity M4 hashes from everything that decides its rows. Candidate
-- identifiers are scoped to it. A deterministic subset built for testing is a run of its own (subset_of).
CREATE TABLE m4_run (
    run_no            integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    processing_run_id text NOT NULL UNIQUE CHECK (processing_run_id ~ '^m4run-[0-9a-f]{16}(\+sample-[0-9a-f]{12})?$'),
    evidence_class    text NOT NULL CHECK (evidence_class IN ('real_data', 'real_data_sample', 'artificial_test_fixture')),
    subset_of         text CHECK (subset_of ~ '^m4run-[0-9a-f]{16}$'),
    pipeline          text NOT NULL,
    output_schema     text NOT NULL,
    run_identity      jsonb NOT NULL,          -- scheme, compatibility line, what is hashed
    config_sha256     text NOT NULL CHECK (config_sha256 ~ '^[0-9a-f]{64}$'),
    match_ruleset_id  text NOT NULL,
    match_ruleset     jsonb NOT NULL,          -- method, rules, bands, thresholds — as the run recorded them
    parameters        jsonb NOT NULL,
    engine            jsonb NOT NULL,
    crs               jsonb NOT NULL,
    recorded_at       timestamptz NOT NULL DEFAULT now(),
    recorded_by       text NOT NULL DEFAULT session_user,
    CHECK ((evidence_class = 'real_data_sample') = (subset_of IS NOT NULL))
);

-- One row per imported run manifest. 'evidence_load' loads the rows (at most one per run); a further execution
-- of the SAME run whose datasets are content-identical is recorded as 'equivalent_execution' and loads nothing.
-- completed_at IS NULL = the import is incomplete: no consumer may treat its run as usable evidence.
CREATE TABLE m4_import (
    import_uid       uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    run_no           integer NOT NULL REFERENCES m4_run,
    generation_uid   uuid NOT NULL UNIQUE REFERENCES dataset_generation,
    import_kind      text NOT NULL CHECK (import_kind IN ('evidence_load', 'equivalent_execution')),
    execution_id     text NOT NULL,
    manifest_sha256  text NOT NULL CHECK (manifest_sha256 ~ '^[0-9a-f]{64}$'),
    pipeline_version text NOT NULL,
    importer         jsonb NOT NULL,
    started_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
    started_by       text NOT NULL DEFAULT session_user,
    completed_at     timestamptz,
    reconciliation   jsonb,
    CHECK ((completed_at IS NULL) = (reconciliation IS NULL))
);
CREATE UNIQUE INDEX ux_m4_import_evidence_load ON m4_import (run_no) WHERE import_kind = 'evidence_load';

CREATE TABLE m4_import_dataset (
    import_uid         uuid NOT NULL REFERENCES m4_import,
    path               text NOT NULL,
    dataset            text NOT NULL,
    source_key         text,
    county_key         text,
    rows_expected      bigint NOT NULL CHECK (rows_expected >= 0),
    bytes              bigint NOT NULL CHECK (bytes >= 0),
    sha256             text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    content_digest     text NOT NULL,
    disposition        text NOT NULL CHECK (disposition IN ('load', 'register_only')),
    disposition_reason text NOT NULL,
    PRIMARY KEY (import_uid, path)
);

-- The checkpoint: one row per committed batch, written in the batch's own transaction.
CREATE TABLE m4_import_batch (
    import_uid    uuid NOT NULL,
    path          text NOT NULL,
    batch_no      integer NOT NULL CHECK (batch_no >= 0),
    first_row     bigint NOT NULL CHECK (first_row >= 0),
    rows_read     integer NOT NULL CHECK (rows_read > 0),
    rows_inserted integer NOT NULL CHECK (rows_inserted >= 0),
    rows_existing integer NOT NULL CHECK (rows_existing >= 0),
    committed_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (import_uid, path, batch_no),
    FOREIGN KEY (import_uid, path) REFERENCES m4_import_dataset,
    CHECK (rows_read = rows_inserted + rows_existing)
);

-- What happened to an import, in order. A correction is a new row here — never an edit of the provenance.
CREATE TABLE m4_import_event (
    event_uid  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    import_uid uuid NOT NULL REFERENCES m4_import,
    event_type text NOT NULL CHECK (event_type IN ('started', 'resumed', 'interrupted', 'completed', 'replayed',
                                                   'verified', 'verification_failed', 'correction')),
    detail     jsonb NOT NULL DEFAULT '{}',
    actor      text NOT NULL DEFAULT session_user,
    at         timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX ix_m4_import_event_import ON m4_import_event (import_uid, at);

-- ---- level 1: source records ----------------------------------------------------------------------------------
CREATE TABLE source_release (
    release_no       integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_id        text NOT NULL REFERENCES data_source,
    source_release   text NOT NULL CHECK (source_release <> ''),     -- 'UNKNOWN' allowed, never empty
    release_evidence jsonb NOT NULL DEFAULT '{}',
    recorded_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (source_id, source_release)
);

-- A file is identified by its SHA-256 within a release; the path is where the acquisition kept it.
CREATE TABLE source_file (
    file_no      integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    release_no   integer NOT NULL REFERENCES source_release,
    file_sha256  text NOT NULL CHECK (file_sha256 ~ '^[0-9a-f]{64}$'),
    file_path    text NOT NULL,
    bytes        bigint CHECK (bytes >= 0),
    tile_id      text,
    locator_kind text NOT NULL CHECK (locator_kind IN ('csv_data_row', 'geojsonl_line', 'osm_element')),
    recorded_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (release_no, file_sha256)
);

-- The deterministic key of ONE occurrence of a source record: source, release, file content (SHA-256), locator
-- within the file and the record's own hash where the source has one. Re-importing the same release and file
-- reproduces it; a changed file (another release, a re-ordered or edited file) gives other keys — by design:
-- it is an occurrence key, not a building identity, and it is never a wsp: identifier.
-- The hash is over the UTF-8 bytes of the five values joined by newlines. The text → bytea cast (backslashes
-- doubled first, so no escape is interpreted) yields exactly those bytes in a UTF8 database — checked above — and,
-- unlike convert_to(), is immutable: the function is inlined into the statements that use it for millions of rows.
CREATE FUNCTION twin_source_record_key(p_source_id text, p_source_release text, p_file_sha256 text,
                                       p_source_locator text, p_record_sha256 text)
RETURNS text LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT 'srk1:' || left(encode(sha256(replace(
               p_source_id || E'\n' || p_source_release || E'\n' || p_file_sha256 || E'\n' || p_source_locator || E'\n'
               || coalesce(p_record_sha256, ''), E'\\', E'\\\\')::bytea), 'hex'), 32)
$$;

CREATE TABLE source_record (
    source_record_key text PRIMARY KEY CHECK (source_record_key ~ '^srk1:[0-9a-f]{32}$'),
    file_no           integer NOT NULL REFERENCES source_file,
    source_locator    text NOT NULL,            -- csv_data_row:<n> | geojsonl_line:<n> | osm_element:<type>/<id>
    locator_value     bigint NOT NULL,
    source_native_id  text,                     -- Google full_plus_code (NOT unique), OSM <type>/<id>; Microsoft: none
    record_sha256     text CHECK (record_sha256 ~ '^[0-9a-f]{64}$'),
    source_confidence double precision,
    source_area_m2    double precision,
    source_height_m   double precision,
    source_latitude   double precision,
    source_longitude  double precision,
    source_properties text,                     -- the source's own properties, as the run kept them (JSON text)
    first_run_no      integer NOT NULL          -- m4_run.run_no of the run that first stored it (information, not a key)
);
-- One record per (file, locator) follows from the key, which hashes both: it is verified for every import
-- (reconciliation) rather than carried as a second 9-million-entry unique index.
CREATE INDEX ix_source_record_native ON source_record (source_native_id) WHERE source_native_id IS NOT NULL;

-- ---- level 2: what one M4 run made of the source records -------------------------------------------------------
-- The run's view of each occurrence: which footprint key it belongs to and what became of it.
CREATE TABLE m4_source_occurrence (
    run_no             integer NOT NULL REFERENCES m4_run,
    source_record_key  text NOT NULL REFERENCES source_record,
    footprint_id       text NOT NULL,           -- M4 record_key (content-derived, source-scoped)
    occurrence_role    text NOT NULL CHECK (occurrence_role IN ('primary', 'exact_duplicate_in_source',
                                                                'variant_of_footprint_in_source')),
    duplicate_of       text,                    -- M4 occurrence_key of the first identical occurrence
    record_disposition text NOT NULL,           -- included | outside_processing_extent | excluded:<reason> | …
    county_key         text,
    PRIMARY KEY (run_no, source_record_key)
);

CREATE TABLE m4_source_footprint (
    run_no                      integer NOT NULL,          -- of an existing run: through the occurrence it references
    footprint_id                text NOT NULL,
    source_id                   text NOT NULL REFERENCES data_source,
    source_key                  text NOT NULL,
    source_record_key           text NOT NULL,  -- the primary occurrence (its file and locator)
    source_native_id            text,
    source_native_id_unique     boolean,
    source_occurrences          bigint NOT NULL,
    source_files                text[] NOT NULL,
    source_file_count           integer NOT NULL,
    exact_duplicate_occurrences bigint NOT NULL,
    variant_occurrences         bigint NOT NULL,
    source_attribute_conflicts  text[] NOT NULL,
    source_attribute_values     text,
    source_members              text,
    source_confidence           double precision,
    source_confidence_band      text,
    source_area_m2              double precision,
    source_height_m             double precision,
    source_tags                 text,
    geom_source_wkb             bytea,          -- the source geometry verbatim (may be invalid in the source)
    geometry_sha256             text NOT NULL,
    geometry_ops                text[] NOT NULL,
    geometry_valid_in_source    boolean,
    geometry_type               text NOT NULL,
    n_vertices                  bigint NOT NULL,
    area_m2                     double precision NOT NULL,
    area_utm37s_m2              double precision NOT NULL,
    centroid_lon                double precision NOT NULL,
    centroid_lat                double precision NOT NULL,
    h3_r5                       text,
    h3_r9                       text,
    h3_r12                      text,
    county_key                  text NOT NULL,
    county_relation             text NOT NULL,
    area_fraction_in_county     double precision,
    status                      text NOT NULL CHECK (status IN ('included', 'excluded')),
    exclusion_reason            text,
    qa_flags                    text[] NOT NULL,
    licence_id                  text NOT NULL,
    pipeline_version            text NOT NULL,
    geom                        geometry(Geometry, 4326) NOT NULL CHECK (ST_IsValid(geom) AND NOT ST_IsEmpty(geom)),
    PRIMARY KEY (run_no, footprint_id),
    FOREIGN KEY (run_no, source_record_key) REFERENCES m4_source_occurrence,
    CHECK ((status = 'excluded') = (exclusion_reason IS NOT NULL))
);

-- The register of a run's footprint identifiers — one narrow row per footprint, written with it. Everything that
-- refers to a footprint (candidates, members, pairs, flags, labels) references THIS table: a foreign-key check
-- locks the row it finds, and 24 million such checks against the wide footprint rows (two geometries each) would
-- rewrite that whole table at random; against this one they stay in memory. A key exists only for a stored
-- footprint (foreign key), and every footprint has its key (reconciliation).
CREATE TABLE m4_footprint_key (
    run_no       integer NOT NULL,
    footprint_id text NOT NULL,
    PRIMARY KEY (run_no, footprint_id),
    FOREIGN KEY (run_no, footprint_id) REFERENCES m4_source_footprint
);

-- Records the run could not turn into a footprint (no usable geometry) — listed individually, never dropped.
CREATE TABLE m4_rejected_record (
    run_no                     integer NOT NULL REFERENCES m4_run,
    record_key                 text NOT NULL,
    source_key                 text NOT NULL,
    source_file                text,
    source_tile_id             text,
    source_native_id           text,
    source_occurrences         bigint,
    source_locator             text,
    source_files               text[],
    source_attribute_conflicts text[],
    source_attribute_values    text,
    source_members             text,
    exclusion_reason           text NOT NULL,
    raw_excerpt                text,
    PRIMARY KEY (run_no, record_key)
);

-- A candidate group: a run-scoped, reversible grouping. candidate_id is NOT a permanent identity; the same
-- candidate_id in another run says nothing about a building. Whether a candidate was admitted, rejected or held
-- is NOT a column here (identity_decision, 0007): review of a candidate and the life of an asset stay apart.
CREATE TABLE m4_candidate (
    run_no                         integer NOT NULL,       -- of an existing run: through its representative footprint
    candidate_id                   text NOT NULL CHECK (candidate_id ~ '^m4cand:[0-9a-f]{12}:[0-9a-f]{20}$'),
    county_key                     text NOT NULL,
    county_relation                text NOT NULL,
    geometry_sha256                text NOT NULL,
    geometry_basis                 text NOT NULL,
    representative_footprint_id    text NOT NULL,
    representative_source_key      text NOT NULL,
    representative_source_id       text NOT NULL REFERENCES data_source,
    representative_licence_id      text NOT NULL,
    member_licence_ids             text[] NOT NULL,
    member_count                   bigint NOT NULL CHECK (member_count >= 1),
    n_sources                      bigint NOT NULL CHECK (n_sources >= 1),
    member_sources                 text[] NOT NULL,
    candidate_status               text NOT NULL,      -- M4: single_source | multi_source_consistent | ambiguous | …
    review_reasons                 text[] NOT NULL,
    review_required                boolean NOT NULL,
    detection_confidence           double precision,
    detection_confidence_basis     text,
    match_confidence               double precision,
    min_member_iou                 double precision,
    max_member_centroid_distance_m double precision,
    review_links                   bigint NOT NULL,
    conflict_links                 bigint NOT NULL,
    shared_origin_links            bigint NOT NULL,
    source_corroboration           text NOT NULL,
    area_m2                        double precision NOT NULL,
    centroid_lon                   double precision NOT NULL,
    centroid_lat                   double precision NOT NULL,
    h3_r5                          text,
    h3_r9                          text,
    h3_r12                         text,
    height_m                       double precision,
    height_status                  text,
    stratum_provisional            text,
    identity_status                text NOT NULL,      -- M4's own label: provisional_candidate_not_a_permanent_identity
    review_state                   text NOT NULL,      -- M4's own label at export time (unreviewed)
    quality                        text,
    pipeline_version               text NOT NULL,
    geom                           geometry(Geometry, 4326) NOT NULL CHECK (ST_IsValid(geom) AND NOT ST_IsEmpty(geom)),
    PRIMARY KEY (run_no, candidate_id),
    FOREIGN KEY (run_no, representative_footprint_id) REFERENCES m4_footprint_key
);
CREATE INDEX ix_m4_candidate_geom ON m4_candidate USING gist (geom);

CREATE TABLE m4_candidate_member (
    run_no            integer NOT NULL,
    candidate_id      text NOT NULL,
    footprint_id      text NOT NULL,
    county_key        text NOT NULL,
    source_key        text NOT NULL,
    is_representative boolean NOT NULL,
    PRIMARY KEY (run_no, candidate_id, footprint_id),
    UNIQUE (run_no, footprint_id),               -- a footprint belongs to exactly one candidate of a run
    FOREIGN KEY (run_no, candidate_id) REFERENCES m4_candidate,
    FOREIGN KEY (run_no, footprint_id) REFERENCES m4_footprint_key
);

-- Every pair the run evaluated, with its features and the rule that classified it — including the 'review' and
-- 'distinct' pairs that link DIFFERENT candidates. A candidate is a connected component of 'likely_same' pairs;
-- a component is not proof that all its members are one building, so the pairs are kept, not only the groups.
CREATE TABLE m4_match_pair (
    run_no              integer NOT NULL,
    pair_id             text NOT NULL,
    county_key          text NOT NULL,
    a_footprint_id      text NOT NULL,
    b_footprint_id      text NOT NULL,
    a_source_key        text NOT NULL,
    b_source_key        text NOT NULL,
    relation            text NOT NULL CHECK (relation IN ('cross_source', 'within_source')),
    intersection_m2     double precision,
    iou                 double precision,
    overlap_of_smaller  double precision,
    a_covered_fraction  double precision,
    b_covered_fraction  double precision,
    centroid_distance_m double precision,
    hausdorff_m         double precision,
    area_ratio          double precision,
    a_source_confidence double precision,
    b_source_confidence double precision,
    height_agreement    text,
    rule                text NOT NULL,
    match_confidence    double precision,
    match_band          text NOT NULL CHECK (match_band IN ('likely_same', 'review', 'distinct')),
    likely_duplicate    boolean NOT NULL,
    geometry_conflict   boolean NOT NULL,
    PRIMARY KEY (run_no, pair_id),
    FOREIGN KEY (run_no, a_footprint_id) REFERENCES m4_footprint_key,
    FOREIGN KEY (run_no, b_footprint_id) REFERENCES m4_footprint_key,
    CHECK (a_footprint_id <> b_footprint_id)
);
CREATE INDEX ix_m4_match_pair_a ON m4_match_pair (run_no, a_footprint_id);
CREATE INDEX ix_m4_match_pair_b ON m4_match_pair (run_no, b_footprint_id);

-- The shared-origin diagnostic (cross-source geometric near-identity): a review signal, never a proof.
CREATE TABLE m4_shared_origin_pair (
    run_no                        integer NOT NULL,
    pair_id                       text NOT NULL,
    county_key                    text NOT NULL,
    a_footprint_id                text NOT NULL,
    b_footprint_id                text NOT NULL,
    iou                           double precision,
    hausdorff_m                   double precision,
    centroid_distance_m           double precision,
    area_ratio                    double precision,
    a_n_vertices                  bigint,
    b_n_vertices                  bigint,
    identical_normalised_geometry boolean,
    same_vertex_count             boolean,
    relationship                  text NOT NULL,
    threshold_min_iou             double precision,
    threshold_max_hausdorff_m     double precision,
    threshold_status              text,
    interpretation                text,
    PRIMARY KEY (run_no, pair_id),
    FOREIGN KEY (run_no, pair_id) REFERENCES m4_match_pair
);

-- 'possible merged footprint' flags: one footprint of a source covering several of another.
CREATE TABLE m4_coverage_flag (
    run_no                integer NOT NULL,
    footprint_id          text NOT NULL,
    other_source_key      text NOT NULL,
    county_key            text NOT NULL,
    source_key            text NOT NULL,
    n_covered             bigint NOT NULL,
    covered_footprint_ids text[] NOT NULL,
    flag                  text NOT NULL,
    PRIMARY KEY (run_no, footprint_id, other_source_key),
    FOREIGN KEY (run_no, footprint_id) REFERENCES m4_footprint_key
);

-- Small diagnostic datasets of the run, kept row by row as the run wrote them (OSM relation assembly, the
-- H3 res-9 sampling frame): evidence about how a footprint was built and where a reference sample would be drawn.
CREATE TABLE m4_diagnostic_record (
    run_no     integer NOT NULL REFERENCES m4_run,
    dataset    text NOT NULL CHECK (dataset IN ('osm_relations', 'osm_relation_members', 'h3_r9_frame')),
    record_key text NOT NULL,
    record     json NOT NULL,          -- json, not jsonb: the row exactly as the run wrote it
    PRIMARY KEY (run_no, dataset, record_key)
);

-- ---- staging (transient; one batch, one transaction) ----------------------------------------------------------
-- COPY fills the file's columns; the two bookkeeping columns default to settings the importer makes for the
-- batch's transaction (SET LOCAL twin.m4_import_uid / twin.m4_batch_no). Without them an insert fails.
-- A staged geometry is WKB (bytea), not a geometry column: every geometry column of the schema is EPSG:4326,
-- and a file's WKB carries no SRID until the move sets it.
CREATE UNLOGGED TABLE m4_stage_occurrence (
    import_uid uuid NOT NULL DEFAULT current_setting('twin.m4_import_uid')::uuid,
    batch_no integer NOT NULL DEFAULT current_setting('twin.m4_batch_no')::integer,
    occurrence_key text, source_key text, record_key text, source_file text, source_file_sha256 text, source_tile_id text,
    locator_kind text, locator_value bigint, source_locator text, source_native_id text, record_sha256 text,
    occurrence_role text, duplicate_of text, source_confidence double precision, source_area_m2 double precision,
    source_height_m double precision, source_latitude double precision, source_longitude double precision,
    source_properties text, record_disposition text, county_key text, processing_run_id text
);
CREATE UNLOGGED TABLE m4_stage_footprint (
    import_uid uuid NOT NULL DEFAULT current_setting('twin.m4_import_uid')::uuid,
    batch_no integer NOT NULL DEFAULT current_setting('twin.m4_batch_no')::integer,
    footprint_id text, source_key text, source_id text, source_release text, source_file text, source_file_sha256 text,
    source_locator text, source_record_sha256 text, source_native_id text, source_native_id_unique boolean,
    source_occurrences bigint, source_files text[], source_file_count integer, exact_duplicate_occurrences bigint,
    variant_occurrences bigint, source_attribute_conflicts text[], source_attribute_values text, source_members text,
    source_confidence double precision, source_confidence_band text, source_area_m2 double precision,
    source_height_m double precision, source_tags text, geom_source_wkb bytea, geometry_sha256 text, geometry_ops text[],
    geometry_valid_in_source boolean, geometry_type text, n_vertices bigint, area_m2 double precision,
    area_utm37s_m2 double precision, centroid_lon double precision, centroid_lat double precision, h3_r5 text, h3_r9 text,
    h3_r12 text, county_key text, county_relation text, area_fraction_in_county double precision, status text,
    exclusion_reason text, qa_flags text[], licence_id text, processing_run_id text, pipeline_version text, geom_wkb bytea
);
CREATE UNLOGGED TABLE m4_stage_rejected (
    import_uid uuid NOT NULL DEFAULT current_setting('twin.m4_import_uid')::uuid,
    batch_no integer NOT NULL DEFAULT current_setting('twin.m4_batch_no')::integer,
    record_key text, source_key text, source_file text, source_tile_id text, source_native_id text, source_occurrences bigint,
    source_locator text, source_files text[], source_attribute_conflicts text[], source_attribute_values text,
    source_members text, exclusion_reason text, raw_excerpt text
);
CREATE UNLOGGED TABLE m4_stage_candidate (
    import_uid uuid NOT NULL DEFAULT current_setting('twin.m4_import_uid')::uuid,
    batch_no integer NOT NULL DEFAULT current_setting('twin.m4_batch_no')::integer,
    candidate_id text, county_key text, county_relation text, geometry_sha256 text, geometry_basis text,
    representative_footprint_id text, representative_source_key text, representative_source_id text,
    representative_licence_id text, member_licence_ids text[], member_count bigint, n_sources bigint, member_sources text[],
    candidate_status text, review_reasons text[], review_required boolean, detection_confidence double precision,
    detection_confidence_basis text, match_confidence double precision, min_member_iou double precision,
    max_member_centroid_distance_m double precision, review_links bigint, conflict_links bigint, shared_origin_links bigint,
    source_corroboration text, area_m2 double precision, centroid_lon double precision, centroid_lat double precision,
    h3_r5 text, h3_r9 text, h3_r12 text, height_m double precision, height_status text, stratum_provisional text,
    identity_status text, review_state text, quality text, processing_run_id text, pipeline_version text, geom_wkb bytea
);
CREATE UNLOGGED TABLE m4_stage_member (
    import_uid uuid NOT NULL DEFAULT current_setting('twin.m4_import_uid')::uuid,
    batch_no integer NOT NULL DEFAULT current_setting('twin.m4_batch_no')::integer,
    candidate_id text, county_key text, footprint_id text, source_key text, is_representative boolean
);
CREATE UNLOGGED TABLE m4_stage_pair (
    import_uid uuid NOT NULL DEFAULT current_setting('twin.m4_import_uid')::uuid,
    batch_no integer NOT NULL DEFAULT current_setting('twin.m4_batch_no')::integer,
    pair_id text, county_key text, a_footprint_id text, b_footprint_id text, a_source_key text, b_source_key text,
    relation text, intersection_m2 double precision, iou double precision, overlap_of_smaller double precision,
    a_covered_fraction double precision, b_covered_fraction double precision, centroid_distance_m double precision,
    hausdorff_m double precision, area_ratio double precision, a_source_confidence double precision,
    b_source_confidence double precision, height_agreement text, rule text, match_confidence double precision,
    match_band text, likely_duplicate boolean, geometry_conflict boolean
);
CREATE UNLOGGED TABLE m4_stage_shared_origin (
    import_uid uuid NOT NULL DEFAULT current_setting('twin.m4_import_uid')::uuid,
    batch_no integer NOT NULL DEFAULT current_setting('twin.m4_batch_no')::integer,
    pair_id text, county_key text, a_footprint_id text, b_footprint_id text, iou double precision, hausdorff_m double precision,
    centroid_distance_m double precision, area_ratio double precision, a_n_vertices bigint, b_n_vertices bigint,
    identical_normalised_geometry boolean, same_vertex_count boolean, relationship text, threshold_min_iou double precision,
    threshold_max_hausdorff_m double precision, threshold_status text, interpretation text
);
CREATE UNLOGGED TABLE m4_stage_coverage_flag (
    import_uid uuid NOT NULL DEFAULT current_setting('twin.m4_import_uid')::uuid,
    batch_no integer NOT NULL DEFAULT current_setting('twin.m4_batch_no')::integer,
    county_key text, footprint_id text, source_key text, other_source_key text, n_covered bigint,
    covered_footprint_ids text[], flag text
);
CREATE UNLOGGED TABLE m4_stage_diagnostic (
    import_uid uuid NOT NULL DEFAULT current_setting('twin.m4_import_uid')::uuid,
    batch_no integer NOT NULL DEFAULT current_setting('twin.m4_batch_no')::integer,
    dataset text, record_key text, record json
);

-- A batch is addressed through an index, never by scanning the table: rows deleted by earlier batches stay on
-- disk until autovacuum reclaims them (twin_worker can neither VACUUM nor TRUNCATE), and must not slow a batch.
CREATE INDEX ix_m4_stage_occurrence_batch ON m4_stage_occurrence (batch_no);
CREATE INDEX ix_m4_stage_footprint_batch ON m4_stage_footprint (batch_no);
CREATE INDEX ix_m4_stage_rejected_batch ON m4_stage_rejected (batch_no);
CREATE INDEX ix_m4_stage_candidate_batch ON m4_stage_candidate (batch_no);
CREATE INDEX ix_m4_stage_member_batch ON m4_stage_member (batch_no);
CREATE INDEX ix_m4_stage_pair_batch ON m4_stage_pair (batch_no);
CREATE INDEX ix_m4_stage_shared_origin_batch ON m4_stage_shared_origin (batch_no);
CREATE INDEX ix_m4_stage_coverage_flag_batch ON m4_stage_coverage_flag (batch_no);
CREATE INDEX ix_m4_stage_diagnostic_batch ON m4_stage_diagnostic (batch_no);

-- ---- read views -----------------------------------------------------------------------------------------------
-- A source record with its file and release: what an occurrence key resolves to.
CREATE VIEW v_source_record AS
SELECT r.source_record_key, sr.source_id, sr.source_release, f.file_path, f.file_sha256, f.tile_id, f.locator_kind,
       r.source_locator, r.locator_value, r.source_native_id, r.record_sha256, r.source_confidence, r.source_area_m2,
       r.source_height_m, r.source_latitude, r.source_longitude, r.source_properties, r.first_run_no
  FROM source_record r
  JOIN source_file f ON f.file_no = r.file_no
  JOIN source_release sr ON sr.release_no = f.release_no;

-- Imports and whether their evidence is usable.
CREATE VIEW v_m4_import_status AS
SELECT i.import_uid, r.run_no, r.processing_run_id, r.evidence_class, r.subset_of, i.import_kind, i.execution_id,
       i.manifest_sha256, i.pipeline_version, i.started_at, i.completed_at,
       CASE WHEN i.completed_at IS NULL THEN 'incomplete' ELSE 'complete' END AS status,
       (SELECT count(*) FROM m4_import_dataset d WHERE d.import_uid = i.import_uid AND d.disposition = 'load') AS datasets_to_load,
       (SELECT coalesce(sum(b.rows_read), 0) FROM m4_import_batch b WHERE b.import_uid = i.import_uid) AS rows_checkpointed,
       (SELECT coalesce(sum(d.rows_expected), 0) FROM m4_import_dataset d
         WHERE d.import_uid = i.import_uid AND d.disposition = 'load') AS rows_expected
  FROM m4_import i JOIN m4_run r ON r.run_no = i.run_no;

-- ---- guards ---------------------------------------------------------------------------------------------------
CREATE TRIGGER trg_m4_run_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON m4_run
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_m4_import_dataset_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON m4_import_dataset
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_m4_import_batch_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON m4_import_batch
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_m4_import_event_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON m4_import_event
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_source_release_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON source_release
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_source_file_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON source_file
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_source_record_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON source_record
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_m4_source_occurrence_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON m4_source_occurrence
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_m4_source_footprint_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON m4_source_footprint
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_m4_footprint_key_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON m4_footprint_key
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_m4_rejected_record_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON m4_rejected_record
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_m4_candidate_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON m4_candidate
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_m4_candidate_member_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON m4_candidate_member
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_m4_match_pair_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON m4_match_pair
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_m4_shared_origin_pair_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON m4_shared_origin_pair
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_m4_coverage_flag_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON m4_coverage_flag
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_m4_diagnostic_record_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON m4_diagnostic_record
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
-- An import is never deleted and is closed exactly once: completed_at and reconciliation go from NULL to a
-- value together (CHECK above) and cannot change afterwards; nothing else on the row may change at all.
CREATE TRIGGER trg_m4_import_guard BEFORE UPDATE OR DELETE ON m4_import
    FOR EACH ROW EXECUTE FUNCTION twin_restrict_update('close_only', 'completed_at', 'reconciliation');
