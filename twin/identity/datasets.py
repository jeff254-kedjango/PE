"""How each dataset of an M4 run (`pe-m4-inventory/2`) maps to the twin database.

One `Dataset` per M4 output dataset: the columns read from the Parquet file (in the staging table's column
order), the checks a staged batch must pass, the statement that moves it to its final table, and the query that
reads the same rows back in the file's own layout (deep verification). Column names are the M4 export's;
nothing here is assumed — `M4_COLUMNS` is checked against every file before a row is read.

Column kinds:  s text · d double · i integer · b boolean · a text[] · G geometry (staged as WKB) · w WKB blob ·
               j row as JSON
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# How a column of each kind is rendered for COPY (load) and for the order-independent digest (verify).
_LOAD = {"a": "pg_arr({c})", "G": "'\\x' || hex(ST_AsWKB({c}))", "w": "'\\x' || hex({c})"}
_VERIFY_FILE = {"a": "array_to_string({c}, chr(31))", "G": "hex(ST_AsWKB({c}))", "w": "hex({c})",
                "d": "{c}::DOUBLE", "i": "{c}::BIGINT", "b": "{c}::BOOLEAN", "s": "{c}::VARCHAR"}
_VERIFY_DB = {"a": "array_to_string({c}, chr(31))", "G": "upper(encode(ST_AsBinary({c}), 'hex'))",
              "w": "upper(encode({c}, 'hex'))"}
DUCK_TYPE = {"s": "VARCHAR", "d": "DOUBLE", "i": "BIGINT", "b": "BOOLEAN", "a": "VARCHAR", "G": "VARCHAR", "w": "VARCHAR",
             "j": "VARCHAR"}
_GEOM = "ST_GeomFromWKB(s.geom_wkb)"       # the staged WKB as a geometry (its SRID is set when it is moved)
# A column name READ FROM A FILE may be written into a statement only when it is a plain identifier.
FILE_COLUMN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def unsafe_file_columns(file_columns) -> list[str]:
    """The names among a Parquet file's columns that are not plain identifiers (never interpolated into SQL)."""
    return [c for c in file_columns if not isinstance(c, str) or not FILE_COLUMN_RE.fullmatch(c)]


@dataclass(frozen=True)
class Col:
    name: str            # column of the staging table
    kind: str = "s"
    file: str = ""       # column in the Parquet file when it differs
    db: str = ""         # expression that reads the value back from the final tables (default: the name, alias t)

    @property
    def file_col(self) -> str:
        return self.file or self.name


@dataclass(frozen=True)
class Dataset:
    name: str                       # M4 manifest `dataset`
    stage: str                      # staging table
    target: str                     # final table (row counts, reconciliation)
    cols: tuple                     # staged columns, in the staging table's order
    move: str                       # INSERT … SELECT from the staging table, in the order of the final table's
                                    # primary key (its index is then written in key order); row count = rows inserted
    checks: tuple = ()              # (label, predicate over the staged row `s`): no row of a batch may satisfy one
    unique: tuple = ()              # (label, column list): no two rows of a batch may share these values
    db_from: str = ""               # FROM … of the read-back query (alias t for the final table)
    extra: tuple = ()               # file columns not staged because they are derivable — read back by `db`
    order: int = 0                  # load order (referenced rows first)
    partition: tuple = ()           # manifest keys that select a file's rows in the final table
    json_row: bool = False          # the staged `record` is the whole file row as JSON

    def file_columns(self) -> list[str]:
        return [c.file_col for c in (*self.cols, *self.extra)]


def _cols(spec: str) -> tuple:
    """'name[:kind[:file]] …' → Cols."""
    out = []
    for tok in spec.split():
        parts = tok.split(":")
        out.append(Col(parts[0], parts[1] if len(parts) > 1 and parts[1] else "s", parts[2] if len(parts) > 2 else ""))
    return tuple(out)


_BATCH = "import_uid = %(import_uid)s AND batch_no = %(batch_no)s"
_KEY = "twin_source_record_key(s.source_id, s.source_release, s.source_file_sha256, s.source_locator, s.{sha})"

# ---- source occurrences → source_record (level 1) + m4_source_occurrence (the run's view) ---------------------
OCCURRENCE = Dataset(
    name="source_occurrences", stage="m4_stage_occurrence", target="m4_source_occurrence", order=10,
    partition=("source_key",),
    cols=_cols("occurrence_key source_key record_key source_file source_file_sha256 source_tile_id locator_kind "
               "locator_value:i source_locator source_native_id record_sha256 occurrence_role duplicate_of "
               "source_confidence:d source_area_m2:d source_height_m:d source_latitude:d source_longitude:d "
               "source_properties record_disposition county_key processing_run_id"),
    checks=(
        ("occurrence without key, locator, role or disposition",
         f"(record_key IS NULL OR source_locator IS NULL "
         "OR locator_value IS NULL OR occurrence_role IS NULL OR record_disposition IS NULL OR source_file_sha256 IS NULL)"),
        ("occurrence of another processing run",
         f"processing_run_id IS DISTINCT FROM %(row_run_id)s"),
        ("occurrence in a file that is not a registered input of the run",
         f"NOT EXISTS (SELECT 1 FROM source_file f "   # nosec B608  # literal text of this module, nothing interpolated (f-prefix only); values are bound as %(name)s
         "WHERE f.file_sha256 = s.source_file_sha256 AND f.release_no = ANY (%(release_nos)s))"),
        ("occurrence whose file path or locator kind differs from the registered file",
         "EXISTS (SELECT 1 FROM source_file f WHERE f.file_sha256 = s.source_file_sha256 AND f.release_no = ANY (%(release_nos)s) "
         "AND (f.file_path <> s.source_file OR f.locator_kind <> s.locator_kind))"),
        # The locator is hashed into the source record key: it must be exactly of its file's kind. An OSM element
        # is addressed by its TYPE and id (way/5 and relation/5 are different elements) and its native id is that
        # same typed element — a bare number is never accepted.
        ("occurrence whose locator is not a well-formed locator of its kind",
         "NOT coalesce(CASE locator_kind WHEN 'osm_element' THEN source_locator ~ '^osm_element:(node|way|relation)/[0-9]+$' "
         "WHEN 'csv_data_row' THEN source_locator ~ '^csv_data_row:[0-9]+$' "
         "WHEN 'geojsonl_line' THEN source_locator ~ '^geojsonl_line:[0-9]+$' END, false)"),
        ("OSM occurrence whose native id is not its typed element (type/id)",
         "(locator_kind = 'osm_element' AND source_native_id IS DISTINCT FROM substr(source_locator, 13))"),
    ),
    unique=("two occurrences at one locator of one file", "source_file_sha256, source_locator"),
    move=f"""
        WITH k AS MATERIALIZED (
            SELECT twin_source_record_key(f.source_id, f.source_release, s.source_file_sha256, s.source_locator, s.record_sha256) AS key,
                   f.file_no, s.source_locator, s.locator_value, s.source_native_id, s.record_sha256, s.source_confidence,
                   s.source_area_m2, s.source_height_m, s.source_latitude, s.source_longitude, s.source_properties,
                   s.record_key, s.occurrence_role, s.duplicate_of, s.record_disposition, s.county_key
              FROM m4_stage_occurrence s
              JOIN (SELECT sf.file_no, sf.file_sha256, sr.source_id, sr.source_release
                      FROM source_file sf JOIN source_release sr ON sr.release_no = sf.release_no
                     WHERE sf.release_no = ANY (%(release_nos)s) OFFSET 0) f ON f.file_sha256 = s.source_file_sha256
             WHERE s.import_uid = %(import_uid)s AND s.batch_no = %(batch_no)s),
        rec AS (
            INSERT INTO source_record (source_record_key, file_no, source_locator, locator_value, source_native_id, record_sha256,
                                       source_confidence, source_area_m2, source_height_m, source_latitude, source_longitude,
                                       source_properties, first_run_no)
            SELECT key, file_no, source_locator, locator_value, source_native_id, record_sha256, source_confidence, source_area_m2,
                   source_height_m, source_latitude, source_longitude, source_properties, %(run_no)s FROM k ORDER BY key
            ON CONFLICT (source_record_key) DO NOTHING)
        INSERT INTO m4_source_occurrence (run_no, source_record_key, footprint_id, occurrence_role, duplicate_of, record_disposition,
                                          county_key)
        SELECT %(run_no)s, key, record_key, occurrence_role, duplicate_of, record_disposition, county_key FROM k ORDER BY key
        ON CONFLICT (run_no, source_record_key) DO NOTHING""",   # nosec B608  # literal text of this module, nothing interpolated (f-prefix only); values are bound as %(name)s
    db_from="""m4_source_occurrence t JOIN source_record r ON r.source_record_key = t.source_record_key
               JOIN source_file f ON f.file_no = r.file_no JOIN source_release sr ON sr.release_no = f.release_no""",
)
_OCC_DB = {"occurrence_key": "f.file_path || '#' || r.source_locator", "source_key": "{source_key_case}",
           "record_key": "t.footprint_id", "source_file": "f.file_path", "source_file_sha256": "f.file_sha256",
           "source_tile_id": "f.tile_id", "locator_kind": "f.locator_kind", "locator_value": "r.locator_value",
           "source_locator": "r.source_locator", "source_native_id": "r.source_native_id", "record_sha256": "r.record_sha256",
           "source_confidence": "r.source_confidence", "source_area_m2": "r.source_area_m2", "source_height_m": "r.source_height_m",
           "source_latitude": "r.source_latitude", "source_longitude": "r.source_longitude",
           "source_properties": "r.source_properties", "processing_run_id": "%(row_run_id)s"}

# ---- source footprints ----------------------------------------------------------------------------------------
_FP_PLAIN = ("source_native_id source_native_id_unique:b source_occurrences:i source_files:a source_file_count:i "
             "exact_duplicate_occurrences:i variant_occurrences:i source_attribute_conflicts:a source_attribute_values "
             "source_members source_confidence:d source_confidence_band source_area_m2:d source_height_m:d source_tags "
             "geom_source_wkb:w geometry_sha256 geometry_ops:a geometry_valid_in_source:b geometry_type n_vertices:i area_m2:d "
             "area_utm37s_m2:d centroid_lon:d centroid_lat:d h3_r5 h3_r9 h3_r12 county_key county_relation "
             "area_fraction_in_county:d status exclusion_reason qa_flags:a licence_id")
_FP_TARGET_COLS = [c.name for c in _cols(_FP_PLAIN)]
FOOTPRINT = Dataset(
    name="source_footprints", stage="m4_stage_footprint", target="m4_source_footprint", order=20,
    partition=("source_key", "county_key"),
    cols=_cols("footprint_id source_key source_id source_release source_file source_file_sha256 source_locator "
               f"source_record_sha256 {_FP_PLAIN} processing_run_id pipeline_version geom_wkb:G:geometry"),
    extra=_cols("catalogue_ref source_tile_id"),
    checks=(
        ("footprint without id, source or geometry hash",
         f"(footprint_id IS NULL OR source_id IS NULL "
         "OR source_release IS NULL OR source_file_sha256 IS NULL OR source_locator IS NULL OR geometry_sha256 IS NULL)"),
        ("footprint of another processing run",
         f"processing_run_id IS DISTINCT FROM %(row_run_id)s"),
        ("footprint with a missing, empty or invalid geometry",
         f"(s.geom_wkb IS NULL OR ST_IsEmpty({_GEOM}) OR NOT ST_IsValid({_GEOM}))"),
        ("footprint whose primary source occurrence was not imported",
         f"NOT EXISTS (SELECT 1 FROM m4_source_occurrence o "   # nosec B608  # only the module constant _KEY (a literal column expression) is formatted in; run_no is bound
         f"WHERE o.run_no = %(run_no)s AND o.source_record_key = {_KEY.format(sha='source_record_sha256')})"),
    ),
    unique=("footprint id repeated in the batch", "footprint_id"),
    move=f"""
        WITH stored AS (
            INSERT INTO m4_source_footprint (run_no, footprint_id, source_id, source_key, source_record_key,
                                             {', '.join(_FP_TARGET_COLS)}, pipeline_version, geom)
            SELECT %(run_no)s, s.footprint_id, s.source_id, s.source_key, {_KEY.format(sha='source_record_sha256')},
                   {', '.join('s.' + c for c in _FP_TARGET_COLS)}, s.pipeline_version, ST_SetSRID({_GEOM}, 4326)
              FROM m4_stage_footprint s WHERE s.{_BATCH.replace(' AND ', ' AND s.')} ORDER BY s.footprint_id
            ON CONFLICT (run_no, footprint_id) DO NOTHING
            RETURNING footprint_id)
        INSERT INTO m4_footprint_key (run_no, footprint_id)
        SELECT %(run_no)s, footprint_id FROM stored ORDER BY footprint_id
        ON CONFLICT (run_no, footprint_id) DO NOTHING""",   # nosec B608  # interpolates only module constants (_FP_TARGET_COLS from the literal _FP_PLAIN, _KEY, _GEOM, _BATCH); values are bound
    db_from="""m4_source_footprint t JOIN source_record r ON r.source_record_key = t.source_record_key
               JOIN source_file f ON f.file_no = r.file_no JOIN source_release sr ON sr.release_no = f.release_no
               JOIN data_source ds ON ds.source_id = t.source_id""",
)
_FP_DB = {"geom_wkb": "t.geom", "source_release": "sr.source_release", "source_file": "f.file_path", "source_file_sha256": "f.file_sha256",
          "source_locator": "r.source_locator", "source_record_sha256": "r.record_sha256", "processing_run_id": "%(row_run_id)s",
          "catalogue_ref": "ds.catalogue_ref", "source_tile_id": "f.tile_id"}

# ---- rejected records -----------------------------------------------------------------------------------------
_REJ = ("record_key source_key source_file source_tile_id source_native_id source_occurrences:i source_locator source_files:a "
        "source_attribute_conflicts:a source_attribute_values source_members exclusion_reason raw_excerpt")
REJECTED = Dataset(
    name="rejected_records", stage="m4_stage_rejected", target="m4_rejected_record", order=30, cols=_cols(_REJ),
    checks=(("rejected record without key or reason",
             f"(record_key IS NULL OR exclusion_reason IS NULL)"),),
    move=f"""
        INSERT INTO m4_rejected_record (run_no, {', '.join(c.name for c in _cols(_REJ))})
        SELECT %(run_no)s, {', '.join('s.' + c.name for c in _cols(_REJ))} FROM m4_stage_rejected s
         WHERE s.{_BATCH.replace(' AND ', ' AND s.')} ON CONFLICT (run_no, record_key) DO NOTHING""",   # nosec B608  # column list is the literal _REJ above, _BATCH is a module constant; values are bound
    db_from="m4_rejected_record t",
)

# ---- candidates -----------------------------------------------------------------------------------------------
_CAND = ("candidate_id county_key county_relation geometry_sha256 geometry_basis representative_footprint_id "
         "representative_source_key representative_source_id representative_licence_id member_licence_ids:a member_count:i "
         "n_sources:i member_sources:a candidate_status review_reasons:a review_required:b detection_confidence:d "
         "detection_confidence_basis match_confidence:d min_member_iou:d max_member_centroid_distance_m:d review_links:i "
         "conflict_links:i shared_origin_links:i source_corroboration area_m2:d centroid_lon:d centroid_lat:d h3_r5 h3_r9 h3_r12 "
         "height_m:d height_status stratum_provisional identity_status review_state quality")
_CAND_COLS = [c.name for c in _cols(_CAND)]
CANDIDATE = Dataset(
    name="building_candidates", stage="m4_stage_candidate", target="m4_candidate", order=40, partition=("county_key",),
    cols=_cols(f"{_CAND} processing_run_id pipeline_version geom_wkb:G:geometry"),
    checks=(
        ("candidate without id, status or representative",
         f"(candidate_id IS NULL OR candidate_status IS NULL "
         "OR representative_footprint_id IS NULL)"),
        ("candidate of another processing run",
         f"processing_run_id IS DISTINCT FROM %(row_run_id)s"),
        ("candidate with a missing, empty or invalid geometry",
         f"(s.geom_wkb IS NULL OR ST_IsEmpty({_GEOM}) OR NOT ST_IsValid({_GEOM}))"),
        ("candidate whose representative footprint was not imported",
         f"NOT EXISTS (SELECT 1 FROM m4_footprint_key f "   # nosec B608  # literal text of this module, nothing interpolated (f-prefix only); values are bound as %(name)s
         "WHERE f.run_no = %(run_no)s AND f.footprint_id = s.representative_footprint_id)"),
        ("candidate carrying a permanent identity (an M4 candidate never does)",
         f"identity_status IS DISTINCT FROM "
         "'provisional_candidate_not_a_permanent_identity'"),
    ),
    move=f"""
        INSERT INTO m4_candidate (run_no, {', '.join(_CAND_COLS)}, pipeline_version, geom)
        SELECT %(run_no)s, {', '.join('s.' + c for c in _CAND_COLS)}, s.pipeline_version, ST_SetSRID({_GEOM}, 4326)
          FROM m4_stage_candidate s WHERE s.{_BATCH.replace(' AND ', ' AND s.')} ORDER BY s.candidate_id
        ON CONFLICT (run_no, candidate_id) DO NOTHING""",   # nosec B608  # column list is the literal _CAND above, _GEOM and _BATCH are module constants; values are bound
    db_from="m4_candidate t",
)

# ---- candidate members ----------------------------------------------------------------------------------------
_MEM = "candidate_id county_key footprint_id source_key is_representative:b"
MEMBER = Dataset(
    name="candidate_members", stage="m4_stage_member", target="m4_candidate_member", order=50, partition=("county_key",),
    cols=_cols(_MEM),
    checks=(
        ("member of a candidate that was not imported",
         f"NOT EXISTS (SELECT 1 FROM m4_candidate c "   # nosec B608  # literal text of this module, nothing interpolated (f-prefix only); values are bound as %(name)s
         "WHERE c.run_no = %(run_no)s AND c.candidate_id = s.candidate_id)"),
        ("member footprint that was not imported",
         f"NOT EXISTS (SELECT 1 FROM m4_footprint_key f "   # nosec B608  # literal text of this module, nothing interpolated (f-prefix only); values are bound as %(name)s
         "WHERE f.run_no = %(run_no)s AND f.footprint_id = s.footprint_id)"),
    ),
    move=f"""
        INSERT INTO m4_candidate_member (run_no, {', '.join(c.name for c in _cols(_MEM))})
        SELECT %(run_no)s, {', '.join('s.' + c.name for c in _cols(_MEM))} FROM m4_stage_member s
         WHERE s.{_BATCH.replace(' AND ', ' AND s.')} ORDER BY s.candidate_id, s.footprint_id
        ON CONFLICT (run_no, candidate_id, footprint_id) DO NOTHING""",   # nosec B608  # column list is the literal _MEM above, _BATCH is a module constant; values are bound
    db_from="m4_candidate_member t",
)

# ---- pairwise match evidence ----------------------------------------------------------------------------------
_PAIR = ("pair_id county_key a_footprint_id b_footprint_id a_source_key b_source_key relation intersection_m2:d iou:d "
         "overlap_of_smaller:d a_covered_fraction:d b_covered_fraction:d centroid_distance_m:d hausdorff_m:d area_ratio:d "
         "a_source_confidence:d b_source_confidence:d height_agreement rule match_confidence:d match_band likely_duplicate:b "
         "geometry_conflict:b")
PAIR = Dataset(
    name="match_pairs", stage="m4_stage_pair", target="m4_match_pair", order=60, partition=("county_key",), cols=_cols(_PAIR),
    checks=(
        ("pair with a footprint that was not imported",
         f"(NOT EXISTS (SELECT 1 FROM m4_footprint_key f "   # nosec B608  # literal text of this module, nothing interpolated (f-prefix only); values are bound as %(name)s
         "WHERE f.run_no = %(run_no)s AND f.footprint_id = s.a_footprint_id) OR NOT EXISTS (SELECT 1 FROM m4_footprint_key f "
         "WHERE f.run_no = %(run_no)s AND f.footprint_id = s.b_footprint_id))"),
    ),
    move=f"""
        INSERT INTO m4_match_pair (run_no, {', '.join(c.name for c in _cols(_PAIR))})
        SELECT %(run_no)s, {', '.join('s.' + c.name for c in _cols(_PAIR))} FROM m4_stage_pair s
         WHERE s.{_BATCH.replace(' AND ', ' AND s.')} ORDER BY s.pair_id ON CONFLICT (run_no, pair_id) DO NOTHING""",   # nosec B608  # column list is the literal _PAIR above, _BATCH is a module constant; values are bound
    db_from="m4_match_pair t",
)

_SO = ("pair_id county_key a_footprint_id b_footprint_id iou:d hausdorff_m:d centroid_distance_m:d area_ratio:d a_n_vertices:i "
       "b_n_vertices:i identical_normalised_geometry:b same_vertex_count:b relationship threshold_min_iou:d "
       "threshold_max_hausdorff_m:d threshold_status interpretation")
SHARED_ORIGIN = Dataset(
    name="shared_origin_pairs", stage="m4_stage_shared_origin", target="m4_shared_origin_pair", order=70, cols=_cols(_SO),
    extra=_cols("a_source_key b_source_key a_source_native_id b_source_native_id a_source_file b_source_file "
                "a_source_locator b_source_locator"),
    checks=(
        ("shared-origin record of a pair that was not imported",
         f"NOT EXISTS (SELECT 1 FROM m4_match_pair p "   # nosec B608  # literal text of this module, nothing interpolated (f-prefix only); values are bound as %(name)s
         "WHERE p.run_no = %(run_no)s AND p.pair_id = s.pair_id AND p.a_footprint_id = s.a_footprint_id "
         "AND p.b_footprint_id = s.b_footprint_id)"),
    ),
    move=f"""
        INSERT INTO m4_shared_origin_pair (run_no, {', '.join(c.name for c in _cols(_SO))})
        SELECT %(run_no)s, {', '.join('s.' + c.name for c in _cols(_SO))} FROM m4_stage_shared_origin s
         WHERE s.{_BATCH.replace(' AND ', ' AND s.')} ON CONFLICT (run_no, pair_id) DO NOTHING""",   # nosec B608  # column list is the literal _SO above, _BATCH is a module constant; values are bound
    db_from="""m4_shared_origin_pair t
               JOIN m4_source_footprint fa ON fa.run_no = t.run_no AND fa.footprint_id = t.a_footprint_id
               JOIN source_record ra ON ra.source_record_key = fa.source_record_key JOIN source_file ffa ON ffa.file_no = ra.file_no
               JOIN m4_source_footprint fb ON fb.run_no = t.run_no AND fb.footprint_id = t.b_footprint_id
               JOIN source_record rb ON rb.source_record_key = fb.source_record_key JOIN source_file ffb ON ffb.file_no = rb.file_no""",
)
_SO_DB = {"a_source_key": "fa.source_key", "b_source_key": "fb.source_key", "a_source_native_id": "fa.source_native_id",
          "b_source_native_id": "fb.source_native_id", "a_source_file": "ffa.file_path", "b_source_file": "ffb.file_path",
          "a_source_locator": "ra.source_locator", "b_source_locator": "rb.source_locator"}

_COV = "county_key footprint_id source_key other_source_key n_covered:i covered_footprint_ids:a flag"
COVERAGE_FLAG = Dataset(
    name="coverage_flags", stage="m4_stage_coverage_flag", target="m4_coverage_flag", order=80, cols=_cols(_COV),
    checks=(
        ("coverage flag on a footprint that was not imported",
         f"NOT EXISTS (SELECT 1 FROM m4_footprint_key f "   # nosec B608  # literal text of this module, nothing interpolated (f-prefix only); values are bound as %(name)s
         "WHERE f.run_no = %(run_no)s AND f.footprint_id = s.footprint_id)"),
    ),
    move=f"""
        INSERT INTO m4_coverage_flag (run_no, {', '.join(c.name for c in _cols(_COV))})
        SELECT %(run_no)s, {', '.join('s.' + c.name for c in _cols(_COV))} FROM m4_stage_coverage_flag s
         WHERE s.{_BATCH.replace(' AND ', ' AND s.')} ON CONFLICT (run_no, footprint_id, other_source_key) DO NOTHING""",   # nosec B608  # column list is the literal _COV above, _BATCH is a module constant; values are bound
    db_from="m4_coverage_flag t",
)

# ---- small diagnostic datasets, kept row by row as JSON -------------------------------------------------------
_DIAG_KEY = {"osm_relations": "relation_id::VARCHAR", "osm_relation_members": "relation_id::VARCHAR || ':' || member_index::VARCHAR",
             "h3_r9_frame": "county_key || ':' || h3_r9"}
_DIAG_MOVE = f"""
    INSERT INTO m4_diagnostic_record (run_no, dataset, record_key, record)
    SELECT %(run_no)s, s.dataset, s.record_key, s.record FROM m4_stage_diagnostic s
     WHERE s.{_BATCH.replace(' AND ', ' AND s.')} ON CONFLICT (run_no, dataset, record_key) DO NOTHING"""   # nosec B608  # only the module constant _BATCH is interpolated; values are bound
_DIAG_CHECKS = (("diagnostic record without a key", "record_key IS NULL"),)
_DIAG_UNIQUE = ("diagnostic record key repeated in the batch", "record_key")
DIAGNOSTICS = tuple(
    Dataset(name=n, stage="m4_stage_diagnostic", target="m4_diagnostic_record", order=90 + i, json_row=True,
            cols=_cols("dataset record_key record:j"), checks=_DIAG_CHECKS, unique=_DIAG_UNIQUE, move=_DIAG_MOVE,
            db_from="m4_diagnostic_record t")
    for i, n in enumerate(_DIAG_KEY))

DATASETS = {d.name: d for d in (OCCURRENCE, FOOTPRINT, REJECTED, CANDIDATE, MEMBER, PAIR, SHARED_ORIGIN, COVERAGE_FLAG,
                                *DIAGNOSTICS)}
# Datasets of the run that are recorded (path, rows, checksum) but whose rows are not loaded, and why.
REGISTER_ONLY = {
    "county_boundaries": "reference geometry of the M4 run, not identity evidence: the twin's boundaries are the M3 "
                         "administrative units (admin_boundary_version); the file stays addressable by its checksum",
}
_DB_OVERRIDES = {"source_occurrences": _OCC_DB, "source_footprints": _FP_DB, "shared_origin_pairs": _SO_DB,
                 "building_candidates": {"geom_wkb": "t.geom", "processing_run_id": "%(row_run_id)s"}}


def load_select(ds: Dataset, file_columns: list[str]) -> str:
    """DuckDB SELECT list that renders one file row as the staging table's COPY columns."""
    if ds.json_row:
        # the only place a name taken from the imported file is written into a statement
        bad = unsafe_file_columns(file_columns)
        if bad:
            raise ValueError(f"dataset {ds.name}: file column name(s) {bad!r} are not plain identifiers")
        row = "to_json({" + ", ".join(f"'{c}': {c}" for c in file_columns) + "})::VARCHAR"
        return f"'{ds.name}' AS dataset, {_DIAG_KEY[ds.name]} AS record_key, {row} AS record"
    return ", ".join(f"{_LOAD.get(c.kind, '{c}').format(c=c.file_col)} AS {c.name}" for c in ds.cols)


def verify_columns(ds: Dataset) -> list[Col]:
    if ds.json_row:
        return [Col("record_key"), Col("record", "j")]
    return [*ds.cols, *ds.extra]


def verify_file_select(ds: Dataset, file_columns: list[str]) -> str:
    """DuckDB SELECT list giving each file row in the canonical, typed form the read-back is compared in."""
    if ds.json_row:
        return load_select(ds, file_columns).split(", ", 1)[1]
    return ", ".join(f"{_VERIFY_FILE[c.kind].format(c=c.file_col)} AS {c.name}" for c in verify_columns(ds))


def verify_db_select(ds: Dataset, source_key_case: str) -> str:
    """PostgreSQL SELECT list reading the same columns back from the final tables (alias t)."""
    if ds.json_row:
        return "t.record_key, t.record::text"
    over = _DB_OVERRIDES.get(ds.name, {})
    out = []
    for c in verify_columns(ds):
        expr = over.get(c.name, f"t.{c.name}").replace("{source_key_case}", source_key_case)
        out.append(f"{_VERIFY_DB.get(c.kind, '{c}').format(c=expr)} AS {c.name}")
    return ", ".join(out)
