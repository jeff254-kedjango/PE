"""Boundaries and source ingestion: raw files → `footprint` (one row per source footprint in the
processing extent), `rejected_record` (individually excluded records) and `accounting` (every input
record of every file classified exactly once).

All geometry stays EPSG:4326 lon/lat in plain GEOMETRY columns; EPSG:32737 is derived for measurement
only (ADR-0002). Source geometry is kept verbatim as WKB next to the normalised geometry.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

from . import raw
from .config import COUNTIES, METRIC_CRS, SOURCES, STORAGE_CRS, Params
from .engine import InventoryError, rows, sql_str

# Individually excluded records keep their reason; these two classes are counted, not listed.
COUNT_ONLY_REASONS = ("outside_processing_extent", "exact_duplicate_in_source", "variant_of_footprint_in_source")
# (exact duplicates and variants are counted in the accounting AND listed one by one in source_occurrences)


# ------------------------------------------------------------------------------------------------
# boundaries
# ------------------------------------------------------------------------------------------------
def load_boundaries(con, raw_root: Path, crosscheck: Path | None, params: Params) -> dict:
    """county (operational baseline, geoBoundaries), the cross-check polygon (COD-AB, optional) and
    the processing extent = their union (ADR-0012), cut into grid pieces for fast exact tests."""
    path = raw_root / raw.BOUNDARY_FILE
    meta = rows(con, f"SELECT layers[1].geometry_fields[1].crs.auth_name a, layers[1].geometry_fields[1].crs.auth_code c, "
                     f"layers[1].feature_count n FROM ST_Read_Meta({sql_str(path)})")[0]  # nosec B608  # only the boundary file path (raw_root / raw.BOUNDARY_FILE) is interpolated, quoted by sql_str
    if (meta["a"], str(meta["c"])) != ("EPSG", "4326"):
        raise InventoryError(f"{path}: CRS is {meta['a']}:{meta['c']}, expected EPSG:4326")
    isos = ", ".join(sql_str(c["iso"]) for c in COUNTIES.values())
    con.execute(f"""
        CREATE OR REPLACE TABLE county AS
        SELECT CASE shapeISO {' '.join(f"WHEN {sql_str(c['iso'])} THEN {sql_str(k)}" for k, c in COUNTIES.items())} END county_key,
               shapeName AS name, shapeISO AS iso, shapeID AS shape_id, geom::GEOMETRY AS geom,
               ST_IsValid(geom::GEOMETRY) AS valid_in_source, ST_NPoints(geom::GEOMETRY) AS n_vertices
        FROM ST_Read({sql_str(path)}) WHERE shapeISO IN ({isos})""")  # nosec B608  # ISO codes and county keys are the config.COUNTIES constants and the file path; each is quoted by sql_str
    found = rows(con, "SELECT county_key, name, iso, shape_id, valid_in_source, n_vertices, ST_GeometryType(geom)::VARCHAR gtype, "
                      "ST_Area_Spheroid(ST_FlipCoordinates(geom)) / 1e6 AS area_km2 FROM county ORDER BY county_key")
    for key, c in COUNTIES.items():
        hit = [r for r in found if r["county_key"] == key]
        if len(hit) != 1:
            raise InventoryError(f"{path}: expected exactly one feature with shapeISO {c['iso']} ({c['name']}), found {len(hit)}")
        if hit[0]["name"].strip().lower() != c["name"].lower():
            raise InventoryError(f"{path}: shapeISO {c['iso']} is named {hit[0]['name']!r}, expected {c['name']!r}")
        if not hit[0]["valid_in_source"]:
            raise InventoryError(f"{path}: the {c['name']} polygon is not a valid geometry")

    report = {"baseline": {"file": raw.BOUNDARY_FILE, "features_in_file": meta["n"], "crs": "EPSG:4326",
                           "counties": found},
              "crosscheck": None, "extent_policy": None}
    if crosscheck is not None:
        src = f"/vsizip/{crosscheck}/ken_admin1.geojson" if str(crosscheck).endswith(".zip") else str(crosscheck)
        pcs = ", ".join(sql_str(c["codab_pcode"]) for c in COUNTIES.values())
        con.execute(f"""
            CREATE OR REPLACE TABLE county_x AS
            SELECT CASE adm1_pcode {' '.join(f"WHEN {sql_str(c['codab_pcode'])} THEN {sql_str(k)}" for k, c in COUNTIES.items())} END county_key,
                   adm1_name AS name, adm1_pcode AS pcode, CASE WHEN ST_IsValid(geom::GEOMETRY) THEN geom::GEOMETRY
                                                                ELSE ST_MakeValid(geom::GEOMETRY) END AS geom
            FROM ST_Read({sql_str(src)}) WHERE adm1_pcode IN ({pcs})""")  # nosec B608  # pcodes and county keys are the config.COUNTIES constants, src is the cross-check file path; each is quoted by sql_str
        n = con.execute("SELECT count(*) FROM county_x").fetchone()[0]
        if n != len(COUNTIES):
            raise InventoryError(f"{crosscheck}: expected {len(COUNTIES)} cross-check counties by pcode, found {n}")
        con.execute("""
            CREATE OR REPLACE TABLE extent AS
            SELECT c.county_key, c.geom AS baseline, ST_Union(c.geom, x.geom) AS geom,
                   ST_CollectionExtract(ST_Difference(x.geom, c.geom), 3) AS xonly
            FROM county c JOIN county_x x USING (county_key)""")
        report["crosscheck"] = {
            "file": str(crosscheck),
            "counties": rows(con, """
                SELECT e.county_key, x.pcode,
                       ST_Area_Spheroid(ST_FlipCoordinates(x.geom)) / 1e6 AS crosscheck_area_km2,
                       ST_Area_Spheroid(ST_FlipCoordinates(e.xonly)) / 1e6 AS crosscheck_only_area_km2,
                       ST_Area_Spheroid(ST_FlipCoordinates(ST_CollectionExtract(ST_Difference(e.baseline, x.geom), 3))) / 1e6
                           AS baseline_only_area_km2,
                       ST_Area_Spheroid(ST_FlipCoordinates(e.geom)) / 1e6 AS union_extent_area_km2
                FROM extent e JOIN county_x x USING (county_key) ORDER BY 1""")}
        report["extent_policy"] = ("ADR-0012: processing extent = geoBoundaries ∪ OCHA COD-AB; the geoBoundaries polygon "
                                   "is the reporting denominator; footprints only inside the cross-check polygon are kept "
                                   "and labelled 'crosscheck_extent_only'")
    else:
        con.execute("CREATE OR REPLACE TABLE extent AS SELECT county_key, geom AS baseline, geom, NULL::GEOMETRY AS xonly FROM county")
        report["extent_policy"] = ("LIMITATION: no cross-check boundary was supplied, so the ADR-0012 union policy is NOT "
                                   "applied; the processing extent is the geoBoundaries polygon alone")

    # Grid pieces: 'interior' cells lie wholly inside the polygon, the rest are clipped to it.
    g = params.piece_grid_deg
    con.execute("CREATE OR REPLACE TABLE piece (county_key VARCHAR, part VARCHAR, interior BOOLEAN, geom GEOMETRY)")
    for part, col in (("baseline", "baseline"), ("crosscheck_only", "xonly")):
        con.execute(f"""
            INSERT INTO piece
            WITH e AS (SELECT county_key, {col} AS geom FROM extent WHERE {col} IS NOT NULL AND NOT ST_IsEmpty({col})),
            cells AS (
                SELECT e.county_key, e.geom, ST_MakeEnvelope(ix * {g}, iy * {g}, (ix + 1) * {g}, (iy + 1) * {g}) AS cell
                FROM e, range(floor(ST_XMin(e.geom) / {g})::BIGINT, floor(ST_XMax(e.geom) / {g})::BIGINT + 1) tx(ix),
                        range(floor(ST_YMin(e.geom) / {g})::BIGINT, floor(ST_YMax(e.geom) / {g})::BIGINT + 1) ty(iy)),
            cut AS (
                SELECT county_key, ST_Covers(geom, cell) AS interior,
                       CASE WHEN ST_Covers(geom, cell) THEN cell ELSE ST_CollectionExtract(ST_Intersection(geom, cell), 3) END AS geom
                FROM cells WHERE ST_Intersects(geom, cell))
            SELECT county_key, {sql_str(part)}, interior, geom FROM cut WHERE NOT ST_IsEmpty(geom) AND ST_Area(geom) > 0""")  # nosec B608  # col/part are the two literal pairs of this loop (part via sql_str); g is Params.piece_grid_deg, a numeric config.Params default with no CLI or file input
    m = params.bbox_margin_deg
    report["bboxes"] = rows(con, f"""SELECT county_key, ST_XMin(geom) - {m} AS w, ST_YMin(geom) - {m} AS s,
                                            ST_XMax(geom) + {m} AS e, ST_YMax(geom) + {m} AS n FROM extent ORDER BY 1""")  # nosec B608  # m is Params.bbox_margin_deg, a numeric config.Params default with no CLI or file input
    report["pieces"] = rows(con, "SELECT county_key, part, count(*) AS pieces, count(*) FILTER (WHERE interior) AS interior "
                                 "FROM piece GROUP BY ALL ORDER BY 1, 2")
    return report


def _bbox_bound(value) -> str:
    """A bbox bound as a SQL numeric literal. The bboxes are the recorded result of the 'boundaries' stage, which a
    resumed run reads back from state.json: anything but a finite number is refused, never written into SQL."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise InventoryError(f"processing-extent bbox bound is not a finite number: {value!r}")
    return repr(value)


def bbox_predicate(bboxes: list[dict], lon: str, lat: str) -> str:
    return "(" + " OR ".join(f"({lon} BETWEEN {_bbox_bound(b['w'])} AND {_bbox_bound(b['e'])} "
                             f"AND {lat} BETWEEN {_bbox_bound(b['s'])} AND {_bbox_bound(b['n'])})"
                             for b in bboxes) + ")"


# ------------------------------------------------------------------------------------------------
# staging: one row per accepted source OCCURRENCE (`occ`) and one row per source footprint (`stg`)
# ------------------------------------------------------------------------------------------------
# A source footprint is identified by the source's geometry key (Google: full plus code + WKT, the plus
# code is never a key by itself; Microsoft: the GeoJSON geometry; OSM: the element). Every input row
# that passes the bbox prefilter is kept in `occ` with its file, tile, row / line locator and record
# hash, so that no occurrence — and no differing attribute value — is lost when several rows share a
# footprint key. Attributes are carried onto the footprint only where every occurrence agrees; a
# disagreement is recorded explicitly (source_attribute_conflicts / source_attribute_values).
STG_DDL = """
CREATE TABLE IF NOT EXISTS stg (
    source_key VARCHAR, footprint_id VARCHAR, source_file VARCHAR, source_tile_id VARCHAR,
    source_native_id VARCHAR, source_occurrences BIGINT, g0 GEOMETRY, raw_excerpt VARCHAR,
    pre_reason VARCHAR, source_confidence DOUBLE, source_area_m2 DOUBLE, source_height_m DOUBLE, source_tags VARCHAR,
    source_locator VARCHAR, source_record_sha256 VARCHAR, source_files VARCHAR[], source_file_count INTEGER,
    exact_duplicate_occurrences BIGINT, variant_occurrences BIGINT,
    source_attribute_conflicts VARCHAR[], source_attribute_values VARCHAR, source_members VARCHAR)"""
OCC_DDL = """
CREATE TABLE IF NOT EXISTS occ (
    source_key VARCHAR, footprint_id VARCHAR, occurrence_key VARCHAR, source_file VARCHAR, source_tile_id VARCHAR,
    locator_kind VARCHAR, locator_value BIGINT, source_locator VARCHAR, source_native_id VARCHAR, record_sha256 VARCHAR,
    source_confidence DOUBLE, source_area_m2 DOUBLE, source_height_m DOUBLE, source_latitude DOUBLE, source_longitude DOUBLE,
    source_properties VARCHAR, occurrence_role VARCHAR, duplicate_of VARCHAR)"""
ACC_DDL = """
CREATE TABLE IF NOT EXISTS accounting (source_key VARCHAR, source_file VARCHAR, bucket VARCHAR, n BIGINT)"""

# Attributes compared between the occurrences of one footprint (column in `occ` == column in `footprint`
# where the footprint carries it). NULL counts as a value: 'missing in one row, present in another' is a conflict.
OCC_ATTRIBUTES = ("source_confidence", "source_area_m2", "source_height_m", "source_latitude", "source_longitude",
                  "source_properties")
OCCURRENCE_ROLES = {
    "primary": "the first occurrence of the footprint key (by source file path, then row / line number); its file is the "
               "footprint's source_file",
    "exact_duplicate_in_source": "byte-identical to an earlier occurrence of the same footprint key (same record_sha256); "
                                 "duplicate_of names the first such occurrence",
    "variant_of_footprint_in_source": "same footprint key as an earlier occurrence but NOT byte-identical (another "
                                      "attribute value or formatting); the values stay on this row and any attribute "
                                      "disagreement is listed in the footprint's source_attribute_conflicts",
}


def clear_source(con, source_key: str) -> None:
    """Start (or restart after a failure) the staging of one source from a clean slate."""
    con.execute(STG_DDL)
    con.execute(OCC_DDL)
    con.execute(ACC_DDL)
    con.execute("DELETE FROM stg WHERE source_key = ?", [source_key])
    con.execute("DELETE FROM occ WHERE source_key = ?", [source_key])
    con.execute("DELETE FROM accounting WHERE source_key = ?", [source_key])


def _acc(con, source_key: str, source_file: str, bucket: str, n: int) -> None:
    con.execute("INSERT INTO accounting VALUES (?, ?, ?, ?)", [source_key, source_file, bucket, int(n or 0)])


def _acc_many(con, source_key: str, source_file: str, buckets: dict) -> None:
    """Several buckets of one file in ONE statement (each statement has a fixed cost that a small file feels)."""
    con.execute("INSERT INTO accounting VALUES " + ", ".join(["(?, ?, ?, ?)"] * len(buckets)),  # nosec B608  # only '(?, ?, ?, ?)' placeholder groups are concatenated, one per bucket; every value is bound
                [x for bucket, n in buckets.items() for x in (source_key, source_file, bucket, int(n or 0))])


STG_COLS = ("source_key, footprint_id, source_file, source_tile_id, source_native_id, source_occurrences, g0, raw_excerpt, "
            "pre_reason, source_confidence, source_area_m2, source_height_m, source_tags, source_locator, source_record_sha256, "
            "source_members")


def consolidate_occurrences(con, source_key: str) -> None:
    """Classify every occurrence of one source (all of its files together) and complete `stg`.

    - roles: primary / exact_duplicate_in_source / variant_of_footprint_in_source (OCCURRENCE_ROLES), ordered by
      (source_file, locator) — deterministic, independent of scan order;
    - accounting: surplus occurrences are counted to THEIR OWN file under their role;
    - stg keeps one row per footprint key (the primary's file); its attributes are the agreed value of all
      occurrences, or NULL with the attribute named in source_attribute_conflicts and every distinct value in
      source_attribute_values. Nothing is chosen arbitrarily.
    """
    con.execute("""
        CREATE OR REPLACE TEMP TABLE occ_roled AS
        SELECT * EXCLUDE (k, kr, first_same) REPLACE (
                   CASE WHEN k = 1 THEN 'primary' WHEN kr > 1 THEN 'exact_duplicate_in_source'
                        ELSE 'variant_of_footprint_in_source' END AS occurrence_role,
                   CASE WHEN k > 1 AND kr > 1 THEN first_same END AS duplicate_of)
        FROM (SELECT *,
                     row_number() OVER (PARTITION BY footprint_id ORDER BY source_file, locator_value, occurrence_key) AS k,
                     row_number() OVER (PARTITION BY footprint_id, record_sha256
                                        ORDER BY source_file, locator_value, occurrence_key) AS kr,
                     first_value(occurrence_key) OVER (PARTITION BY footprint_id, record_sha256
                                                       ORDER BY source_file, locator_value, occurrence_key) AS first_same
              FROM occ WHERE source_key = ?)""", [source_key])
    con.execute("DELETE FROM occ WHERE source_key = ?", [source_key])
    con.execute("INSERT INTO occ SELECT * FROM occ_roled")
    con.execute("DROP TABLE occ_roled")
    for role in ("exact_duplicate_in_source", "variant_of_footprint_in_source"):
        con.execute(f"""INSERT INTO accounting
                        SELECT source_key, source_file, {sql_str(role)}, count(*) FROM occ
                        WHERE source_key = ? AND occurrence_role = {sql_str(role)} GROUP BY ALL""", [source_key])  # nosec B608  # role is one of the two literals of this loop, quoted by sql_str; source_key is bound
    # one stg row per footprint key: the row staged from the primary occurrence's file
    con.execute("""DELETE FROM stg WHERE source_key = ? AND NOT EXISTS (
                       SELECT 1 FROM occ o WHERE o.occurrence_role = 'primary' AND o.footprint_id = stg.footprint_id
                                                 AND o.source_file = stg.source_file)""", [source_key])
    agreed = ", ".join(f"CASE WHEN count(DISTINCT coalesce({a}::VARCHAR, '<NULL>')) = 1 THEN min({a}) END AS {a}"
                       for a in OCC_ATTRIBUTES)
    conflicts = "list_filter([" + ", ".join(
        f"CASE WHEN count(DISTINCT coalesce({a}::VARCHAR, '<NULL>')) > 1 THEN {sql_str(a)} END" for a in OCC_ATTRIBUTES) \
        + "], x -> x IS NOT NULL)"
    values = "to_json(map_from_entries(list_filter([" + ", ".join(
        f"{{'key': {sql_str(a)}, 'value': CASE WHEN count(DISTINCT coalesce({a}::VARCHAR, '<NULL>')) > 1 "
        f"THEN to_json(list(DISTINCT {a} ORDER BY {a} NULLS FIRST)) END}}" for a in OCC_ATTRIBUTES) \
        + "], x -> x.value IS NOT NULL)))::VARCHAR"
    # Only a footprint with SEVERAL occurrences can disagree with itself, so only those are aggregated. The ordered
    # and DISTINCT lists below are per-group state that DuckDB cannot spill to disk: evaluated for every footprint
    # of a county-scale acquisition (M4 Stage 3: 4,761,336 Google occurrences, every one the only occurrence of its
    # footprint) the statement ran out of memory at the 3 GB limit. A footprint with one occurrence gets the row
    # the aggregate would give it — one occurrence, its own file, no duplicate, no variant, its own values, no
    # conflict — written directly. Same rows, same column types (tested against the aggregate over all footprints).
    con.execute("""CREATE OR REPLACE TEMP TABLE occ_multi AS
                   SELECT footprint_id FROM occ WHERE source_key = ? GROUP BY footprint_id HAVING count(*) > 1""",
                [source_key])
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE occ_agg AS
        SELECT footprint_id, count(*) AS n, list(DISTINCT source_file ORDER BY source_file) AS files,
               count(*) FILTER (WHERE occurrence_role = 'exact_duplicate_in_source') AS n_dup,
               count(*) FILTER (WHERE occurrence_role = 'variant_of_footprint_in_source') AS n_var,
               {agreed}, {conflicts} AS conflicts, {values} AS vals
        FROM occ SEMI JOIN occ_multi USING (footprint_id) WHERE source_key = ? GROUP BY footprint_id""", [source_key])  # nosec B608  # agreed/conflicts/values are built above from the OCC_ATTRIBUTES module constant; source_key is bound
    con.execute(f"""
        INSERT INTO occ_agg
        SELECT footprint_id, 1, [source_file], 0, 0, {', '.join(OCC_ATTRIBUTES)}, []::VARCHAR[], '{{}}'
        FROM occ ANTI JOIN occ_multi USING (footprint_id) WHERE source_key = ?""", [source_key])  # nosec B608  # the column list is the OCC_ATTRIBUTES module constant; source_key is bound
    con.execute("DROP TABLE occ_multi")
    con.execute("""
        UPDATE stg SET source_occurrences = a.n, source_files = a.files, source_file_count = len(a.files),
                       exact_duplicate_occurrences = a.n_dup, variant_occurrences = a.n_var,
                       source_confidence = a.source_confidence, source_area_m2 = a.source_area_m2,
                       source_height_m = a.source_height_m,
                       source_attribute_conflicts = a.conflicts,
                       source_attribute_values = CASE WHEN len(a.conflicts) > 0 THEN a.vals END
        FROM occ_agg a WHERE stg.footprint_id = a.footprint_id AND stg.source_key = ?""", [source_key])
    con.execute("DROP TABLE occ_agg")


def stage_google(con, raw_root: Path, files: list[dict], bboxes: list[dict], log) -> dict:
    """Google Open Buildings V3: CSV with WKT geometry and a provider centroid (latitude/longitude).
    Locator: the 1-based CSV data row (header excluded), from the scan's ordinality."""
    prefix = SOURCES["google"]["id_prefix"]
    info = {"files": []}
    for f in files:
        path = raw_root / f["path"]
        inb = bbox_predicate(bboxes, "TRY_CAST(longitude AS DOUBLE)", "TRY_CAST(latitude AS DOUBLE)")
        # One pass over the gzip: every row is counted; payload is kept only for rows that may be in the extent.
        con.execute(f"""
            CREATE OR REPLACE TEMP TABLE g_scan AS
            SELECT keep, rn,
                   CASE WHEN keep THEN geometry END AS wkt, CASE WHEN keep THEN full_plus_code END AS plus_code,
                   CASE WHEN keep THEN confidence END AS confidence, CASE WHEN keep THEN area_in_meters END AS area,
                   CASE WHEN keep THEN latitude END AS lat, CASE WHEN keep THEN longitude END AS lon,
                   CASE WHEN keep THEN sha256(json_array(latitude, longitude, area_in_meters, confidence, geometry,
                                                         full_plus_code)::VARCHAR) END AS rec_sha
            FROM (SELECT *, ordinality AS rn,
                         ({inb} OR TRY_CAST(longitude AS DOUBLE) IS NULL OR TRY_CAST(latitude AS DOUBLE) IS NULL) AS keep
                  FROM read_csv({sql_str(path)}, header = true, auto_detect = false, delim = ',', quote = '"', escape = '"',
                       columns = {{'latitude': 'VARCHAR', 'longitude': 'VARCHAR', 'area_in_meters': 'VARCHAR',
                                   'confidence': 'VARCHAR', 'geometry': 'VARCHAR', 'full_plus_code': 'VARCHAR'}})
                       WITH ORDINALITY)""")  # nosec B608  # inb is bbox_predicate(): literal column expressions, bounds checked finite numbers by _bbox_bound; the tile path is quoted by sql_str
        total, kept = con.execute("SELECT count(*), count(*) FILTER (WHERE keep) FROM g_scan").fetchone()
        fid = f"'{prefix}:' || left(sha256(coalesce(plus_code, '') || '|' || coalesce(wkt, '')), 20)"
        con.execute(f"""
            INSERT INTO occ
            SELECT 'google', {fid}, {sql_str(f['path'])} || '#csv_data_row:' || rn, {sql_str(f['path'])}, {sql_str(f['tile_id'])},
                   'csv_data_row', rn, 'csv_data_row:' || rn, plus_code, rec_sha,
                   TRY_CAST(confidence AS DOUBLE), TRY_CAST(area AS DOUBLE), NULL, TRY_CAST(lat AS DOUBLE), TRY_CAST(lon AS DOUBLE),
                   NULL, NULL, NULL
            FROM g_scan WHERE keep""")  # nosec B608  # fid uses the SOURCES['google']['id_prefix'] constant; the manifest's path and tile_id are quoted by sql_str
        con.execute(f"""
            INSERT INTO stg ({STG_COLS})
            SELECT 'google', fid, {sql_str(f['path'])}, {sql_str(f['tile_id'])}, plus_code, NULL, TRY(ST_GeomFromText(wkt)),
                   left(wkt, 300), NULL, NULL, NULL, NULL, NULL, 'csv_data_row:' || rn, rec_sha, NULL
            FROM (SELECT {fid} AS fid, arg_min(wkt, rn) AS wkt, arg_min(plus_code, rn) AS plus_code, min(rn) AS rn,
                         arg_min(rec_sha, rn) AS rec_sha
                  FROM g_scan WHERE keep GROUP BY {fid})""")  # nosec B608  # STG_COLS is a module constant, fid uses the SOURCES id_prefix constant; the manifest's path and tile_id are quoted by sql_str
        _acc(con, "google", f["path"], "rows_read", total)
        _acc(con, "google", f["path"], "outside_processing_extent", total - kept)
        _acc(con, "google", f["path"], "exact_duplicate_in_source", 0)        # surplus counted by consolidate_occurrences
        _acc(con, "google", f["path"], "variant_of_footprint_in_source", 0)
        con.execute("DROP TABLE g_scan")
        info["files"].append({"path": f["path"], "tile_id": f["tile_id"], "rows_read": total, "kept_by_bbox_prefilter": kept})
        log(f"google tile {f['tile_id']}: {total:,} rows read, {kept:,} inside the prefilter bbox")
    return info


def stage_microsoft(con, raw_root: Path, files: list[dict], bboxes: list[dict], log, source_key: str = "microsoft") -> dict:
    """Microsoft Global ML Building Footprints: one GeoJSON Feature per line (the '.csv.gz' name is
    the provider's; the content is newline-delimited GeoJSON, read as whole lines, never as CSV fields).
    Locator: the 1-based physical line number (blank lines are numbered but are not records).

    1.3.0: the same reader stages every GeoJSON-lines source — `source_key` is "microsoft" (the default, unchanged)
    or "project" (project-held footprint documents, stage_project). It must be a key of SOURCES."""
    if source_key not in ("microsoft", "project"):
        raise ValueError(f"{source_key!r} is not a GeoJSON-lines source")
    prefix = SOURCES[source_key]["id_prefix"]
    if source_key == "project":
        # Project-held documents may carry anything (an owner's name, a phone number, notes): only the contracted
        # attributes cross the reader boundary (PROJECT_RETAINED_PROPERTIES, numbers only), and an excerpt is the
        # geometry as parsed (WKT) or a fixed marker — never the line (1.3.1).
        props_expr = "json_object(" + ", ".join(f"'{k}', TRY_CAST(json_extract_string(line, '$.properties.{k}') AS DOUBLE)"
                                                for k in PROJECT_RETAINED_PROPERTIES) + ")::VARCHAR"
        # (the geometry as the reader parsed it — a member a document adds inside its geometry object is not echoed)
        bad_excerpt, good_excerpt = sql_str(PROJECT_EXCERPT_WITHHELD), "left(ST_AsText(g), 300)"
    else:
        props_expr, bad_excerpt, good_excerpt = "json_extract(line, '$.properties')::VARCHAR", "left(line, 300)", "left(gtext, 300)"
    info = {"files": []}
    for f in files:
        path = raw_root / f["path"]
        inb = bbox_predicate(bboxes, "ST_XMin(g)", "ST_YMin(g)") + " OR " + bbox_predicate(bboxes, "ST_XMax(g)", "ST_YMax(g)")
        con.execute(f"""
            CREATE OR REPLACE TEMP TABLE m_scan AS
            SELECT ln, g IS NULL AS parse_failed, (g IS NULL OR {inb}) AS keep,
                   CASE WHEN g IS NULL OR {inb} THEN coalesce(gtext, 'line:' || line) END AS idt,
                   CASE WHEN g IS NULL OR {inb} THEN sha256(line) END AS rec_sha,
                   CASE WHEN g IS NULL THEN {bad_excerpt} ELSE {good_excerpt} END AS excerpt,
                   CASE WHEN g IS NULL OR {inb} THEN g END AS g, height, confidence,
                   CASE WHEN g IS NULL OR {inb} THEN props END AS props
            FROM (SELECT ln, line, CASE WHEN ok THEN json_extract(line, '$.geometry')::VARCHAR END AS gtext,
                         CASE WHEN ok THEN TRY(ST_GeomFromGeoJSON(json_extract(line, '$.geometry'))) END AS g,
                         CASE WHEN ok THEN TRY_CAST(json_extract_string(line, '$.properties.height') AS DOUBLE) END AS height,
                         CASE WHEN ok THEN TRY_CAST(json_extract_string(line, '$.properties.confidence') AS DOUBLE) END AS confidence,
                         CASE WHEN ok AND json_extract(line, '$.properties') IS NOT NULL THEN {props_expr} END AS props
                  FROM (SELECT line, ordinality AS ln, json_valid(line) AS ok
                        FROM read_csv({sql_str(path)}, header = false, auto_detect = false, delim = chr(1),
                                      quote = '', escape = '', columns = {{'line': 'VARCHAR'}}, max_line_size = 16777216)
                             WITH ORDINALITY
                        WHERE length(trim(line)) > 0))""")  # nosec B608  # inb is bbox_predicate(): literal column expressions, bounds checked finite numbers by _bbox_bound; props_expr / bad_excerpt / good_excerpt are module constants (PROJECT_RETAINED_PROPERTIES keys, a quoted literal); the tile path is quoted by sql_str
        total, kept = con.execute("SELECT count(*), count(*) FILTER (WHERE keep) FROM m_scan").fetchone()
        fid = f"'{prefix}:' || left(sha256(idt), 20)"
        con.execute(f"""
            INSERT INTO occ
            SELECT {sql_str(source_key)}, {fid}, {sql_str(f['path'])} || '#geojsonl_line:' || ln, {sql_str(f['path'])}, {sql_str(f['tile_id'])},
                   'geojsonl_line', ln, 'geojsonl_line:' || ln, NULL, rec_sha,
                   confidence, NULL, CASE WHEN height >= 0 THEN height END, NULL, NULL, props, NULL, NULL
            FROM m_scan WHERE keep""")  # nosec B608  # fid uses a SOURCES id_prefix constant and source_key is one of two literals quoted by sql_str; the manifest's path and tile_id are quoted by sql_str
        con.execute(f"""
            INSERT INTO stg ({STG_COLS})
            SELECT {sql_str(source_key)}, {fid}, {sql_str(f['path'])}, {sql_str(f['tile_id'])}, NULL, NULL, arg_min(g, ln),
                   arg_min(excerpt, ln), NULL, NULL, NULL, NULL, NULL, 'geojsonl_line:' || min(ln), arg_min(rec_sha, ln), NULL
            FROM m_scan WHERE keep GROUP BY {fid}""")  # nosec B608  # STG_COLS is a module constant, fid uses a SOURCES id_prefix constant, source_key is one of two literals quoted by sql_str; the manifest's path and tile_id are quoted by sql_str
        _acc(con, source_key, f["path"], "rows_read", total)
        _acc(con, source_key, f["path"], "outside_processing_extent", total - kept)
        _acc(con, source_key, f["path"], "exact_duplicate_in_source", 0)        # surplus counted by consolidate_occurrences
        _acc(con, source_key, f["path"], "variant_of_footprint_in_source", 0)
        con.execute("DROP TABLE m_scan")
        info["files"].append({"path": f["path"], "tile_id": f["tile_id"], "rows_read": total, "kept_by_bbox_prefilter": kept})
        log(f"{source_key} tile {f['tile_id']}: {total:,} lines read, {kept:,} inside the prefilter bbox")
    return info


# The project data contract at the reader boundary (privacy; pipeline 1.3.1). What the twin uses of a project-held
# footprint record is its GEOMETRY and the two attributes the source record of SOURCES["project"] names — `height`
# (source_height_m: a source's height statement, shown as such in the 3D tiles) and `confidence` (confidence_kind:
# "none unless properties.confidence is given by the document") — as numbers. Who holds the document, its licence and
# release are recorded per FILE in the acquisition manifest. Every other property of a record (a name, an owner, a
# phone number, an e-mail address, an identity number, notes, …) is dropped here and never reaches an output, the
# twin database, the API, the 3D tiles or a log; a value of an allowed key that is not a number is dropped too.
PROJECT_RETAINED_PROPERTIES = ("height", "confidence")
PROJECT_EXCERPT_WITHHELD = "(not retained: a project-held record is kept as geometry and contracted attributes only)"


def stage_project(con, raw_root: Path, files: list[dict], bboxes: list[dict], log) -> dict:
    """Project-held building documents and footprint information (Owner decision D-1, source category 3): GeoJSON
    Features, one per line, in the files the acquisition manifest lists with source = "project". Read exactly like
    the Microsoft files (stage_microsoft); the records keep their own source key, source id and licence record."""
    return stage_microsoft(con, raw_root, files, bboxes, log, source_key="project")


OSM_TAG_KEYS = ("building", "building:levels", "height", "building:part")
OSM_RELATION_TAG_KEYS = OSM_TAG_KEYS + ("type",)
OSM_RING_ROLES = ("outer", "inner")
# relation exclusion reasons, in the order they are tested (the first that applies is recorded)
OSM_RELATION_REASONS = {
    "osm_relation_type_unsupported": "type is not 'multipolygon'",
    "osm_relation_member_type_unsupported": "a member is a node or a relation (only way members can form rings)",
    "osm_relation_member_role_unsupported": "a way member's role is neither 'outer' nor 'inner' (empty roles included): "
                                            "the ring's meaning is unknown, so no polygon is guessed",
    "osm_relation_member_missing": "a member way is not in the extract",
    "osm_missing_nodes": "a member way references a node that is not in the extract",
    "osm_relation_no_outer_member": "no way member has the role 'outer'",
    "osm_relation_ring_not_closed": "the member ways of one role do not join into closed rings (≥ 4 points)",
    "osm_relation_inner_ring_outside_outer": "an inner ring is not covered by any outer ring of the relation (it lies "
                                             "outside every outer ring, or crosses one)",
    "osm_relation_inner_rings_overlap": "two inner rings of the same outer ring share interior area (they overlap, one "
                                        "contains the other, or they coincide): the shared area exceeds "
                                        "OSM_RING_OVERLAP_REL_TOLERANCE × the smaller ring's area. Rings that only touch "
                                        "(a point or a line of boundary) do not overlap",
    "osm_relation_outer_rings_overlap": "two outer rings share interior area after their holes are taken out (they overlap, "
                                        "coincide, or one lies inside the other without lying in one of its holes), by more "
                                        "than OSM_RING_OVERLAP_REL_TOLERANCE × the smaller one's area. An outer ring inside "
                                        "a HOLE of another — an island — is legitimate and is not this",
    "osm_relation_geometry_invalid": "the assembled (multi)polygon is not valid for another reason (a self-intersecting ring, "
                                     "a hole that coincides with or runs along its shell, rings sharing a boundary line, "
                                     "interiors that intersect by no more than the overlap tolerance): it is reported, "
                                     "never repaired, because repair would re-interpret roles",
    "osm_relation_area_not_conserved": "the geometry is valid but its area differs from Σ area(outer rings) − "
                                       "Σ area(inner rings) by more than the tolerance, or an area could not be computed: "
                                       "it does not consist of exactly the member rings in their roles. Tested twice — on "
                                       "the geometry as assembled, and on the geometry after the footprint coordinate-grid "
                                       "normalisation (area_conserved / normalised_area_conserved say which)",
    "osm_relation_normalisation_changes_topology": "the footprint coordinate-grid normalisation (ST_ReducePrecision on "
                                                   "Params.coord_grid_deg) of the assembled geometry is empty, not a "
                                                   "(multi)polygon, invalid, or has another number of polygons or of holes "
                                                   "than the member rings: the footprint would not be the relation",
    "osm_relation_unbuildable": "no polygon resulted for another reason",
}
# Area conservation (R2, hardened). Every area and length is planar, in METRIC_CRS (EPSG:32737), from the same vertices:
#     | area(geometry) − (Σ area(outer rings) − Σ area(inner rings)) |
#         ≤  OSM_AREA_REL_TOLERANCE × Σ area(outer rings)  +  OSM_AREA_PERIMETER_TOLERANCE_M × Σ perimeter(all rings)
# Relative term, 1e-9: the two sides come from identical coordinates and differ only by the rounding of a handful
# of double-precision sums, while a ring that was lost, doubled, unioned or clipped changes the area by its own size.
# Perimeter term, 1e-6 m: what the coordinate-grid normalisation does to a legitimate ring does not scale with its
# area but with its boundary. It re-writes each coordinate on the grid (a move of up to one unit in the last place,
# ≈ 1e-9 m here) and it inserts a node where another ring touches an edge; in the metric CRS the two halves of that
# edge are not exactly its chord. Measured on the test fixtures after normalisation: ≤ 5 % of the relative term for
# plain rings, but 1.8e-6 m² — 1.07 × the relative term — for an island that touches its hole at one point
# (fixture relation 85), which a purely relative tolerance would therefore refuse. 1e-6 m is three orders of
# magnitude above the coordinate rounding and four below the 1e-7° (≈ 1.1 cm) grid: what it admits is a boundary
# displaced by less than a micrometre (relation 85 uses 0.7 % of it).
OSM_AREA_REL_TOLERANCE = 1e-9
OSM_AREA_PERIMETER_TOLERANCE_M = 1e-6
# Two rings 'overlap' when they share interior area (they intersect and do not merely touch) AND that area exceeds
# this fraction of the smaller ring's area. A smaller shared area still leaves the assembly invalid — it is then
# reported as osm_relation_geometry_invalid — so the threshold only decides the NAME of the refusal, never a build.
OSM_RING_OVERLAP_REL_TOLERANCE = 1e-9


def area_tolerance_m2(outer_rings_area_m2: float, rings_perimeter_m: float) -> float:
    """The area-conservation tolerance in m² (the Python twin of area_tolerance_sql)."""
    return OSM_AREA_REL_TOLERANCE * outer_rings_area_m2 + OSM_AREA_PERIMETER_TOLERANCE_M * rings_perimeter_m


def area_tolerance_sql(outer_area: str, perimeter: str) -> str:
    return f"({OSM_AREA_REL_TOLERANCE!r} * {outer_area} + {OSM_AREA_PERIMETER_TOLERANCE_M!r} * {perimeter})"


def reduce_precision_sql(geom: str, grid: float) -> str:
    """The coordinate-grid normalisation of a VALID geometry — one expression, used by normalise_sql (every
    footprint) and by the OSM relation check that predicts what it will do to an assembled relation."""
    return f"TRY(ST_ReducePrecision({geom}, {grid}))"


# Ways are joined to their nodes in chunks so that the join's working set stays bounded on a small memory budget.
# PROPOSED tuning value (it decides the number of statements, never a row): one chunk per this many ways — a small
# extract is joined in ONE statement instead of four mostly-fixed-cost ones, a county-scale extract in more,
# smaller chunks than the four it used to get whatever its size.
OSM_LINE_CHUNK_WAYS = 250_000


def stage_osm(con, pbf: Path, relpath: str, bboxes: list[dict], log, chunks: int | None = None,
              coord_grid_deg: float | None = None) -> dict:
    """OSM buildings: closed ways and multipolygon relations tagged building=* (not 'no').

    A record is an OSM element. Elements with no node inside the prefilter bbox are counted as outside
    the extent; for the others ALL nodes are fetched, so a missing node is a real defect of the extract.

    Multipolygon relations are assembled role-aware (see OSM_RELATION_REASONS for every refusal): the way
    members of each role are joined into rings (ST_LineMerge); each inner ring becomes a hole of the
    smallest outer ring that covers it; one outer → POLYGON, several → MULTIPOLYGON. The result must be
    valid as assembled, free of overlapping rings, and must conserve area (area_tolerance_m2) — and so must
    its coordinate-grid normalisation, the geometry build_footprints will store: `coord_grid_deg` is that
    grid (default Params.coord_grid_deg; the pipeline passes the run's value).
    Members, roles and per-member status are kept (osm_relation_member).
    """
    grid = float(Params().coord_grid_deg if coord_grid_deg is None else coord_grid_deg)
    if not (grid > 0 and grid < 1):
        raise InventoryError(f"coord_grid_deg must be a positive fraction of a degree, got {coord_grid_deg!r}")
    src = f"ST_ReadOSM({sql_str(pbf)})"
    is_b = "tags['building'] IS NOT NULL AND tags['building'] <> 'no'"
    con.execute(f"""CREATE OR REPLACE TEMP TABLE osm_rel AS
                    SELECT id, tags, refs, ref_roles, ref_types FROM {src} WHERE kind = 'relation' AND {is_b}""")  # nosec B608  # src is ST_ReadOSM(sql_str(pbf path)); is_b is the literal tag predicate defined above
    con.execute("""
        CREATE OR REPLACE TEMP TABLE osm_rel_member AS
        SELECT id AS rel_id, idx, ref_types[idx]::VARCHAR AS mtype, refs[idx] AS ref, ref_roles[idx] AS role
        FROM (SELECT id, refs, ref_types, ref_roles, unnest(generate_series(1, len(refs))) AS idx FROM osm_rel)""")
    con.execute(f"""CREATE OR REPLACE TEMP TABLE osm_way AS
                    SELECT id, ({is_b}) AS is_building, tags, refs FROM {src}
                    WHERE kind = 'way' AND (({is_b}) OR id IN (SELECT ref FROM osm_rel_member WHERE mtype = 'way'))""")  # nosec B608  # src is ST_ReadOSM(sql_str(pbf path)); is_b is the literal tag predicate defined above
    con.execute(f"""CREATE OR REPLACE TEMP TABLE osm_node AS
                    SELECT id, lon, lat FROM {src} WHERE kind = 'node' AND {bbox_predicate(bboxes, 'lon', 'lat')}""")  # nosec B608  # src is ST_ReadOSM(sql_str(pbf path)); bbox_predicate() gets literal column names and bounds checked by _bbox_bound
    # ways with at least one node in the bbox; relations with such a member way; then EVERY member way of
    # those relations (a member far from the bbox must not look 'missing'), then every node they reference
    near = con.execute("""CREATE OR REPLACE TEMP TABLE osm_near AS
                          SELECT DISTINCT w.id FROM (SELECT id, unnest(refs) AS node_ref FROM osm_way) w
                          JOIN osm_node n ON n.id = w.node_ref""").fetchone()[0]   # (a statement returns its row count)
    con.execute("""CREATE OR REPLACE TEMP TABLE osm_near_rel AS
                   SELECT DISTINCT m.rel_id FROM osm_rel_member m JOIN osm_near n ON m.mtype = 'way' AND n.id = m.ref""")
    near += con.execute("""INSERT INTO osm_near
                           SELECT DISTINCT m.ref FROM osm_rel_member m JOIN osm_near_rel USING (rel_id)
                           WHERE m.mtype = 'way' AND m.ref IN (SELECT id FROM osm_way)
                             AND m.ref NOT IN (SELECT id FROM osm_near)""").fetchone()[0]
    if chunks is None:
        chunks = max(1, -(-near // OSM_LINE_CHUNK_WAYS))
    con.execute(f"""INSERT INTO osm_node
                    SELECT id, lon, lat FROM {src} WHERE kind = 'node' AND id IN (
                        SELECT node_ref FROM (SELECT unnest(w.refs) AS node_ref FROM osm_way w JOIN osm_near USING (id))
                        EXCEPT SELECT id FROM osm_node)""")  # nosec B608  # src is ST_ReadOSM(sql_str(pbf path)); nothing else is interpolated
    con.execute("CREATE OR REPLACE TEMP TABLE osm_line (id BIGINT, nref INTEGER, nfound INTEGER, closed BOOLEAN, line GEOMETRY)")
    for k in range(chunks):
        con.execute(f"""
            INSERT INTO osm_line
            WITH u AS (SELECT w.id, unnest(w.refs) AS node_ref, generate_subscripts(w.refs, 1) AS idx, len(w.refs) AS nref,
                              w.refs[1] = w.refs[len(w.refs)] AS closed
                       FROM osm_way w JOIN osm_near USING (id){f" WHERE w.id % {chunks} = {k}" if chunks > 1 else ""}),
            j AS (SELECT u.id, u.idx, u.nref, u.closed, n.lon, n.lat FROM u JOIN osm_node n ON n.id = u.node_ref)
            SELECT id, any_value(nref), count(*), any_value(closed),
                   CASE WHEN count(*) >= 2 THEN ST_MakeLine(list(ST_Point(lon, lat) ORDER BY idx)) END
            FROM j GROUP BY id""")  # nosec B608  # chunks and k are integers computed in this function (k from range(chunks))
    tags_json = "json_object(" + ", ".join(f"{sql_str(k)}, tags[{sql_str(k)}]" for k in OSM_TAG_KEYS) + ")::VARCHAR"
    rel_tags_json = "json_object(" + ", ".join(f"{sql_str(k)}, r.tags[{sql_str(k)}]" for k in OSM_RELATION_TAG_KEYS) + ")::VARCHAR"
    n_way, threads = con.execute("SELECT count(*), current_setting('threads')::INTEGER FROM osm_way WHERE is_building").fetchone()
    # ways
    con.execute(f"""
        INSERT INTO stg ({STG_COLS})
        SELECT 'osm', 'osm:way/' || w.id, {sql_str(relpath)}, NULL, 'way/' || w.id, 1,
               CASE WHEN l.closed AND l.nref >= 4 AND l.nfound = l.nref THEN TRY(ST_MakePolygon(l.line)) END,
               'way/' || w.id || ' nodes=' || l.nref || ' found=' || l.nfound,
               CASE WHEN l.nfound <> l.nref THEN 'osm_missing_nodes'
                    WHEN NOT l.closed OR l.nref < 4 THEN 'osm_way_not_closed' END,
               NULL, NULL, NULL, {tags_json.replace('tags[', 'w.tags[')}, 'osm_element:way/' || w.id, NULL, NULL
        FROM osm_way w JOIN osm_line l USING (id) WHERE w.is_building""")  # nosec B608  # STG_COLS and tags_json come from module constants (OSM_TAG_KEYS through sql_str); relpath is quoted by sql_str
    way_in = con.execute("SELECT count(*) FROM stg WHERE source_key = 'osm'").fetchone()[0]
    _assemble_relations(con, grid, threads)
    con.execute(f"""
        INSERT INTO stg ({STG_COLS})
        SELECT 'osm', 'osm:relation/' || r.id, {sql_str(relpath)}, NULL, 'relation/' || r.id, 1, a.geom,
               'relation/' || r.id || ' type=' || coalesce(r.tags['type'], 'NULL') || ' members=' || a.n_members
                   || ' outer=' || a.n_outer_members || ' inner=' || a.n_inner_members || ' status=' || a.assembly_status,
               a.reason, NULL, NULL, NULL, {rel_tags_json}, 'osm_element:relation/' || r.id, NULL, a.members_json
        FROM osm_rel r JOIN osm_relation a ON a.relation_id = r.id""")  # nosec B608  # STG_COLS and rel_tags_json come from module constants (OSM_RELATION_TAG_KEYS through sql_str); relpath is quoted by sql_str
    con.execute("UPDATE stg SET pre_reason = 'osm_relation_unbuildable' "
                "WHERE source_key = 'osm' AND source_native_id LIKE 'relation/%' AND pre_reason IS NULL "
                "AND (g0 IS NULL OR ST_IsEmpty(g0))")
    con.execute("UPDATE osm_relation SET assembly_status = 'osm_relation_unbuildable', reason = 'osm_relation_unbuildable' "
                "WHERE reason IS NULL AND (geom IS NULL OR ST_IsEmpty(geom))")
    n_rel = con.execute("SELECT count(*) FROM osm_rel").fetchone()[0]
    in_all = con.execute("SELECT count(*) FROM stg WHERE source_key = 'osm'").fetchone()[0]
    # every staged element is one occurrence (an OSM element cannot repeat in one extract)
    con.execute("""
        INSERT INTO occ
        SELECT 'osm', footprint_id, source_file || '#osm_element:' || source_native_id, source_file, NULL,
               'osm_element', CAST(split_part(source_native_id, '/', 2) AS BIGINT), source_locator, source_native_id, NULL,
               NULL, NULL, NULL, NULL, NULL, source_tags, NULL, NULL
        FROM stg WHERE source_key = 'osm'""")
    # Independent reconciliation of the relation path: every member of every relation that entered staging
    # has exactly one member row with a status, and the per-kind element counts are re-read from the PBF by a
    # query that shares nothing with the staging joins.
    # (one scan of the PBF for both element counts instead of one scan each)
    chk = con.execute(f"""
        SELECT c.ways, c.relations,
               (SELECT coalesce(sum(len(refs)), 0) FROM osm_rel WHERE id IN (SELECT relation_id FROM osm_relation)),
               (SELECT count(*) FROM osm_relation_member)
        FROM (SELECT count(*) FILTER (WHERE kind = 'way') AS ways, count(*) FILTER (WHERE kind = 'relation') AS relations
              FROM {src} WHERE kind IN ('way', 'relation') AND {is_b}) c""").fetchone()  # nosec B608  # src is ST_ReadOSM(sql_str(pbf path)); is_b is the literal tag predicate defined above
    recon = {"building_ways_in_pbf": chk[0], "building_relations_in_pbf": chk[1],
             "members_of_staged_relations_in_pbf": chk[2], "member_rows_classified": chk[3],
             "status": "PASS" if (chk[0], chk[1], chk[2]) == (n_way, n_rel, chk[3]) else "FAIL"}
    if recon["status"] != "PASS":
        raise InventoryError(f"OSM element / relation-member reconciliation failed: {recon}")
    _acc_many(con, "osm", relpath, {"rows_read": n_way + n_rel, "outside_processing_extent": n_way + n_rel - in_all,
                                    "exact_duplicate_in_source": 0, "variant_of_footprint_in_source": 0})
    rel_status = dict(con.execute("SELECT assembly_status, count(*) FROM osm_relation GROUP BY 1 ORDER BY 1").fetchall())
    cons = con.execute("""SELECT count(*) FILTER (WHERE area_conserved IS NOT NULL), count(*) FILTER (WHERE area_conserved),
                                 count(*) FILTER (WHERE assembly_status = 'built' AND area_conserved IS NOT TRUE),
                                 max(abs(area_conservation_residual_m2) / nullif(outer_rings_area_m2, 0))
                                     FILTER (WHERE assembly_status = 'built'),
                                 count(*) FILTER (WHERE assembly_status = 'built' AND (normalisation_preserves_topology IS NOT TRUE
                                                                                      OR normalised_area_conserved IS NOT TRUE))
                          FROM osm_relation""").fetchone()
    if cons[2]:
        raise InventoryError(f"{cons[2]} OSM relations were built without passing the area-conservation check")
    if cons[4]:
        raise InventoryError(f"{cons[4]} OSM relations were built without passing the post-normalisation checks")
    post = post_normalisation_summary(con, grid)
    con.execute("; ".join(f"DROP TABLE IF EXISTS {t}" for t in (
        "osm_rel", "osm_way", "osm_node", "osm_near", "osm_near_rel", "osm_line", "osm_rel_member", "osm_mem")))
    log(f"osm: {n_way:,} building ways + {n_rel:,} building relations in the extract; "
        f"{way_in:,} ways and {in_all - way_in:,} relations have a node inside the prefilter bbox; relations: {rel_status}")
    return {"files": [{"path": relpath, "building_ways": n_way, "building_relations": n_rel,
                       "kept_by_bbox_prefilter": in_all}],
            "record_definition": "one record = one OSM way or relation tagged building=* (value not 'no')",
            "tags_retained": list(OSM_TAG_KEYS), "relation_tags_retained": list(OSM_RELATION_TAG_KEYS),
            "relation_assembly": {"method": "role-aware: ways of each role joined into rings (ST_LineMerge); every inner "
                                            "ring a hole of the smallest covering outer; validity required as assembled; "
                                            "overlapping rings and non-conserved area refused; the coordinate-grid "
                                            "normalisation must keep the polygons, the holes and the area",
                                  "supported_roles": list(OSM_RING_ROLES), "status_counts": rel_status,
                                  "exclusion_reasons": OSM_RELATION_REASONS,
                                  "area_conservation": {
                                      "invariant": "area(assembled) = Σ area(outer rings) − Σ area(inner rings)",
                                      "crs": METRIC_CRS, "unit": "m²", "relative_tolerance": OSM_AREA_REL_TOLERANCE,
                                      "tolerance_relative_to": "Σ area(outer rings)",
                                      "perimeter_tolerance_m": OSM_AREA_PERIMETER_TOLERANCE_M,
                                      "tolerance_m2": "relative_tolerance × Σ area(outer rings) + perimeter_tolerance_m × "
                                                      "Σ perimeter(outer and inner rings)",
                                      "relations_assessed": cons[0], "relations_conserved": cons[1],
                                      "max_relative_residual_of_built_relations": cons[3]},
                                  "ring_overlap_relative_tolerance": OSM_RING_OVERLAP_REL_TOLERANCE,
                                  "post_normalisation": post},
            "reconciliation": recon}


def post_normalisation_summary(con, grid: float) -> dict:
    """What the coordinate-grid normalisation check found (reads osm_relation)."""
    r = con.execute("""
        SELECT count(*) FILTER (WHERE normalisation_preserves_topology IS NOT NULL),
               count(*) FILTER (WHERE normalisation_preserves_topology),
               count(*) FILTER (WHERE normalised_area_conserved),
               count(*) FILTER (WHERE normalised_area_conserved AND normalised_area_reference = 'member_rings_normalised'),
               count(*) FILTER (WHERE assembly_status = 'osm_relation_normalisation_changes_topology'),
               count(*) FILTER (WHERE assembly_status = 'osm_relation_area_not_conserved' AND area_conserved),
               max(abs(normalised_area_residual_m2)) FILTER (WHERE assembly_status = 'built'),
               max(abs(normalised_area_residual_m2) / nullif(area_tolerance_m2, 0)) FILTER (
                   WHERE assembly_status = 'built' AND normalised_area_reference = 'member_rings')
        FROM osm_relation""").fetchone()
    return {"operation": "ST_ReducePrecision of the assembled geometry on the footprint coordinate grid — the "
                         "normalisation build_footprints applies (ingest.reduce_precision_sql)",
            "coord_grid_deg": grid,
            "checks": ["non-empty (multi)polygon", "valid", "same number of polygons", "same number of holes",
                       "area conserved within area_conservation.tolerance_m2 against the member rings, or — when the grid "
                       "moved the vertices — against the member rings normalised one by one on the same grid"],
            "relations_assessed": r[0], "topology_preserved": r[1], "area_conserved": r[2],
            "area_conserved_only_against_normalised_rings": r[3],
            "relations_excluded_topology_changed": r[4], "relations_excluded_area_not_conserved_after_normalisation": r[5],
            "max_abs_area_residual_m2_of_built_relations": r[6],
            "max_residual_as_fraction_of_tolerance_built_relations_against_member_rings": r[7]}


# DuckDB reads a table of fewer than ~120 000 rows on a single thread, so on any realistic OSM extract the whole
# relation assembly would run on one core. Its two GEOS-heavy steps (joining ways into rings; the coordinate-grid
# normalisation) are therefore cut by relation id into slices, each a branch of a UNION ALL inside a materialised
# CTE — such branches run concurrently. A slice costs the planning of its branch, so it must be worth a minimum of
# relations: the ring statement is long (≈ 6 ms to plan), the normalisation branch short.
# PROPOSED tuning values. They decide how the work is scheduled, never a result: which slice a relation falls in
# changes nothing about its row, and one thread (or a small extract) gives one slice — the plain statement.
OSM_RING_SLICE_MIN_RELATIONS = 512
OSM_NORMALISE_SLICE_MIN_RELATIONS = 64
OSM_SLICE_MAX = 8
SLICE_PREDICATE = "/*slice*/"


def slice_count(threads: int, relations: int, min_relations: int) -> int:
    """Slices to cut per-relation work into: one per thread, at most OSM_SLICE_MAX, each of ≥ min_relations."""
    return max(1, min(int(threads), OSM_SLICE_MAX, int(relations) // int(min_relations)))


def _sliced(select: str, key: str, slices: int) -> str:
    """`select` once per slice of the integer column `key`, as UNION ALL branches. `select` marks the place of the
    slice's predicate — directly after a WHERE condition on the rows it reads — with SLICE_PREDICATE."""
    if slices <= 1:
        return select.replace(SLICE_PREDICATE, "")
    # (floor modulo: an id below zero — an element not yet uploaded — must still fall in exactly one slice)
    return "\n            UNION ALL ".join(
        select.replace(SLICE_PREDICATE, f" AND ({key} % {slices} + {slices}) % {slices} = {k}") for k in range(slices))


def _assemble_relations(con, grid: float, threads: int | None = None) -> None:
    """osm_relation (one row per staged relation, with its geometry or exclusion reason) and
    osm_relation_member (one row per member, with role and status). Reads osm_rel / osm_rel_member /
    osm_way / osm_line / osm_near_rel. `grid`: the footprint coordinate grid in degrees. `threads`: the
    session's thread count when the caller already knows it (it only decides the slicing of the work)."""
    if threads is None:
        threads = int(con.execute("SELECT current_setting('threads')").fetchone()[0])
    # way_ref makes both joins plain equality joins (hash joins): a condition that also names the member type
    # made them nested loops, the single largest cost of the assembly
    con.execute("""
        CREATE OR REPLACE TEMP TABLE osm_mem AS
        SELECT m.rel_id, m.idx, m.mtype, m.ref, m.role, w.id IS NOT NULL AS way_in_extract, l.nref, l.nfound, l.line,
               CASE WHEN m.mtype <> 'way' THEN 'member_type_unsupported'
                    WHEN m.role IS NULL OR m.role NOT IN ('outer', 'inner') THEN 'member_role_unsupported'
                    WHEN w.id IS NULL THEN 'member_way_missing_from_extract'
                    WHEN l.id IS NULL OR l.nfound <> l.nref THEN 'member_way_missing_nodes'
                    WHEN l.nref < 2 OR l.line IS NULL THEN 'member_way_degenerate'
                    ELSE 'ok' END AS member_status
        FROM (SELECT x.rel_id, x.idx, x.mtype, x.ref, x.role, CASE WHEN x.mtype = 'way' THEN x.ref END AS way_ref
              FROM osm_rel_member x JOIN osm_near_rel USING (rel_id)) m
        LEFT JOIN (SELECT DISTINCT id FROM osm_way) w ON w.id = m.way_ref
        LEFT JOIN osm_line l ON l.id = m.way_ref""")
    # The members are aggregated per relation id first (integer key), then joined to the relation; a relation id is
    # unique in an extract. Ordered lists are built as list_sort(list({key, value})) — the key is unique within the
    # group, so the order is the same as list(value ORDER BY key), which DuckDB evaluates several times slower.
    staged = con.execute("""
        CREATE OR REPLACE TEMP TABLE rel_pre AS
        WITH m AS (
            SELECT rel_id, count(idx) AS n_members,
                   count(idx) FILTER (WHERE mtype = 'way' AND role = 'outer') AS n_outer_members,
                   count(idx) FILTER (WHERE mtype = 'way' AND role = 'inner') AS n_inner_members,
                   CASE WHEN bool_or(member_status = 'member_type_unsupported') THEN 'osm_relation_member_type_unsupported'
                        WHEN bool_or(member_status = 'member_role_unsupported') THEN 'osm_relation_member_role_unsupported'
                        WHEN bool_or(member_status = 'member_way_missing_from_extract') THEN 'osm_relation_member_missing'
                        WHEN bool_or(member_status = 'member_way_missing_nodes') THEN 'osm_missing_nodes'
                        WHEN bool_or(member_status = 'member_way_degenerate') THEN 'osm_relation_ring_not_closed'
                        WHEN count(idx) FILTER (WHERE mtype = 'way' AND role = 'outer') = 0 THEN 'osm_relation_no_outer_member'
                        END AS member_reason,
                   to_json(list_sort(list({'idx': idx, 'type': mtype, 'ref': ref, 'role': role, 'status': member_status})))::VARCHAR
                       AS members_json
            FROM osm_mem GROUP BY rel_id)
        SELECT r.id AS relation_id, coalesce(r.tags['type'], '') AS relation_type,
               m.n_members, m.n_outer_members, m.n_inner_members,
               CASE WHEN coalesce(r.tags['type'], '') <> 'multipolygon' THEN 'osm_relation_type_unsupported'
                    ELSE m.member_reason END AS reason,
               m.members_json
        FROM osm_rel r JOIN m ON m.rel_id = r.id""").fetchone()[0]   # (the statement returns its row count)
    # Rings and their polygons in ONE statement: the way members of one role joined (each resulting component must
    # be a closed ring), each ring as a polygon of its own, and ONE transform to the metric CRS that gives its
    # planar area and perimeter (the conservation evidence and the scale of its tolerance; the metric polygon
    # itself is not kept).
    metric = f"'{STORAGE_CRS}', '{METRIC_CRS}', always_xy := true"
    # ring_no: by the ring's lower-left bbox corner, then its text. The text is only ever compared between rings
    # of one relation and role that share that corner, so it is only produced for those (same order, less work).
    # Every window is within one relation, so the relations can be cut into slices (see OSM_RING_SLICE_MIN_RELATIONS).
    rings = _sliced(f"""
            SELECT rel_id, role, ring, closed,
                   row_number() OVER (PARTITION BY rel_id, role ORDER BY x0, y0, CASE WHEN n_same > 1 THEN ST_AsText(ring) END) AS ring_no,
                   poly, poly IS NOT NULL AND ST_IsValid(poly) AS poly_valid,
                   CASE WHEN poly IS NOT NULL THEN TRY(ST_Transform(poly, {metric})) END AS pm
            FROM (SELECT rel_id, role, ring, x0, y0, count(*) OVER (PARTITION BY rel_id, role, x0, y0) AS n_same,
                         ST_GeometryType(ring)::VARCHAR = 'LINESTRING' AND ST_IsClosed(ring) AND ST_NPoints(ring) >= 4 AS closed,
                         CASE WHEN closed THEN TRY(ST_MakePolygon(ring)) END AS poly
                  FROM (SELECT rel_id, role, ring, ST_XMin(ring) AS x0, ST_YMin(ring) AS y0
                        FROM (SELECT rel_id, role, unnest(ST_Dump(mg)).geom AS ring
                              FROM (SELECT rel_id, role, ST_LineMerge(ST_Collect(list_transform(
                                               list_sort(list({{'k': idx, 'g': line}})), x -> x.g))) AS mg
                                    FROM osm_mem
                                    WHERE rel_id IN (SELECT relation_id FROM rel_pre WHERE reason IS NULL){SLICE_PREDICATE}
                                    GROUP BY rel_id, role))))""",  # nosec B608  # metric is built from the STORAGE_CRS / METRIC_CRS constants; SLICE_PREDICATE is a constant marker that _sliced replaces with integers
                    "rel_id", slice_count(threads, staged, OSM_RING_SLICE_MIN_RELATIONS))
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE rel_poly AS
        WITH r AS MATERIALIZED ({rings})
        SELECT * EXCLUDE (pm), ST_Area(pm) AS ring_area_m2, ST_Perimeter(pm) AS ring_perimeter_m FROM r""")  # nosec B608  # rings is the statement built just above from module constants and integer slice numbers
    # (the row carries the inner ring itself, so that neither the hole lists nor the overlap test join rel_poly again)
    con.execute("""
        CREATE OR REPLACE TEMP TABLE rel_hole AS
        SELECT i.rel_id, i.ring_no AS inner_no, o.ring_no AS outer_no, i.ring, i.poly, i.poly_valid, i.ring_area_m2
        FROM rel_poly i JOIN rel_poly o ON o.rel_id = i.rel_id AND o.role = 'outer' AND i.role = 'inner'
             AND o.poly IS NOT NULL AND i.poly IS NOT NULL AND ST_Covers(o.poly, i.poly)
        QUALIFY row_number() OVER (PARTITION BY i.rel_id, i.ring_no ORDER BY ST_Area(o.poly), o.ring_no) = 1""")
    _build_relation_parts(con)
    # Ring-topology refusals that validity alone would report only as 'invalid' (io, oo below). Interiors intersect
    # ⇔ the polygons intersect and do not merely touch (exact predicates). For those pairs only — the others are
    # never transformed or intersected — the shared area is measured in the metric CRS against the smaller ring.
    # Outer rings are compared as assembled parts (holes taken out), so an island inside a hole is not an overlap;
    # parts whose bounding boxes are apart are not examined at all.
    tol = repr(OSM_RING_OVERLAP_REL_TOLERANCE)
    # ONE statement writes osm_relation: the assembled geometry and every refusal that does not depend on the
    # coordinate grid (`a`, reason1); the coordinate-grid normalisation of every relation that is still a candidate,
    # evaluated ONCE — the geometry build_footprints will store — with its polygons, holes and metric area compared
    # with the member rings (`n`; as_assembled: the area is that of the rings as they are, within the tolerance);
    # and the verdict. These were three tables and two joins of their own; on a small extract their planning and
    # hand-over, not the geometry, was what the checks cost (m4-r2 benchmark: a fixed ≈ 20 ms per extract).
    #
    # ST_ReducePrecision is the one expensive operation of the checks (a GEOS overlay per geometry — an order of
    # magnitude above the validity, hole-count and area tests on its result), so it is the part that is cut into
    # slices (see OSM_NORMALISE_SLICE_MIN_RELATIONS).
    assembled = f"""io AS MATERIALIZED (
            SELECT rel_id, bool_or(NOT coalesce(shared <= {tol} * smaller, false)) AS overlap, max(shared / nullif(smaller, 0)) AS max_fraction
            FROM (SELECT a.rel_id, least(a.ring_area_m2, b.ring_area_m2) AS smaller,
                         ST_Area(ST_Intersection(ST_Transform(a.poly, {metric}), ST_Transform(b.poly, {metric}))) AS shared
                  FROM rel_hole a JOIN rel_hole b ON b.rel_id = a.rel_id AND b.outer_no = a.outer_no AND a.inner_no < b.inner_no
                  WHERE a.poly_valid AND b.poly_valid AND ST_Intersects(a.poly, b.poly) AND NOT ST_Touches(a.poly, b.poly))
            GROUP BY rel_id),
        oo AS MATERIALIZED (
            SELECT rel_id, bool_or(NOT coalesce(shared <= {tol} * smaller, false)) AS overlap, max(shared / nullif(smaller, 0)) AS max_fraction
            FROM (SELECT rel_id, least(ST_Area(am), ST_Area(bm)) AS smaller, ST_Area(ST_Intersection(am, bm)) AS shared
                  FROM (SELECT a.rel_id, ST_Transform(a.part, {metric}) AS am, ST_Transform(b.part, {metric}) AS bm
                        FROM rel_part a JOIN rel_part b ON b.rel_id = a.rel_id AND a.outer_no < b.outer_no
                        WHERE a.part IS NOT NULL AND b.part IS NOT NULL AND ST_Intersects_Extent(a.part, b.part)
                          AND ST_IsValid(a.part) AND ST_IsValid(b.part)
                          AND ST_Intersects(a.part, b.part) AND NOT ST_Touches(a.part, b.part)))
            GROUP BY rel_id),
        -- The sums are taken in ring order (role, ring_no): a floating-point sum of three or more rings in whatever
        -- order the rows arrive differs in its last bit from one execution to the next, and with it the content
        -- digest of the diagnostics. A sorted list summed in place costs a fraction of sum(… ORDER BY …).
        rs AS MATERIALIZED (
            SELECT * EXCLUDE (rl), list_sum(list_transform(list_filter(rl, s -> s.r = 'outer'), s -> s.a)) AS outer_area,
                   coalesce(list_sum(list_transform(list_filter(rl, s -> s.r = 'inner'), s -> s.a)), 0) AS inner_area,
                   list_sum(list_transform(rl, s -> s.p)) AS perimeter
            FROM (SELECT rel_id, count(*) FILTER (WHERE role = 'outer') AS n_outer_rings,
                         count(*) FILTER (WHERE role = 'inner') AS n_inner_rings, bool_and(closed) AS all_closed,
                         bool_and(ring_area_m2 IS NOT NULL AND isfinite(ring_area_m2)
                                  AND ring_perimeter_m IS NOT NULL AND isfinite(ring_perimeter_m)) AS ring_areas_ok,
                         list_sort(list({{'r': role, 'k': ring_no, 'a': ring_area_m2, 'p': ring_perimeter_m}})) AS rl
                  FROM rel_poly GROUP BY rel_id)),
        -- inner rings that no outer ring covers = the relation's inner rings − those that were given an outer ring
        placed AS MATERIALIZED (SELECT rel_id, count(*) AS n FROM rel_hole GROUP BY rel_id),
        g0 AS (SELECT rel_id, count(*) AS n_parts, sum(n_holes)::INTEGER AS n_holes, bool_and(part IS NOT NULL) AS parts_ok,
                      list_transform(list_sort(list({{'k': outer_no, 'g': part}})), x -> x.g) AS parts
               FROM rel_part GROUP BY rel_id),
        g1 AS (SELECT * EXCLUDE (parts), CASE WHEN n_parts = 1 THEN parts[1] ELSE ST_Collect(parts) END AS geom FROM g0),
        g AS MATERIALIZED (
            SELECT *, CASE WHEN geom IS NOT NULL THEN TRY(ST_Area(ST_Transform(geom, {metric}))) END AS assembled_area FROM g1),
        c AS (SELECT p.*, rs.n_outer_rings, rs.n_inner_rings, rs.all_closed,   -- NULL: rings were not assembled (excluded before)
                     g.n_parts, g.n_holes, g.parts_ok, g.geom AS g_built, rs.n_inner_rings - coalesce(o.n, 0) AS n_orphans,
                     coalesce(io.overlap, false) AS inner_overlap, coalesce(oo.overlap, false) AS outer_overlap,
                     io.max_fraction AS inner_fraction, oo.max_fraction AS outer_fraction,
                     rs.outer_area, rs.inner_area, rs.perimeter, g.assembled_area,
                     {area_tolerance_sql('rs.outer_area', 'rs.perimeter')} AS tolerance,
                     g.assembled_area - (rs.outer_area - rs.inner_area) AS residual,
                     CASE WHEN rs.rel_id IS NULL THEN NULL
                          ELSE coalesce(rs.ring_areas_ok AND isfinite(g.assembled_area)
                                        AND abs(g.assembled_area - (rs.outer_area - rs.inner_area))
                                            <= {area_tolerance_sql('rs.outer_area', 'rs.perimeter')}, false) END AS conserved
              FROM rel_pre p LEFT JOIN rs ON rs.rel_id = p.relation_id LEFT JOIN placed o ON o.rel_id = p.relation_id
                   LEFT JOIN g ON g.rel_id = p.relation_id
                   LEFT JOIN io ON io.rel_id = p.relation_id
                   LEFT JOIN oo ON oo.rel_id = p.relation_id)"""  # nosec B608  # tol is repr(OSM_RING_OVERLAP_REL_TOLERANCE), metric the CRS constants, area_tolerance_sql() two module constants around literal column names
    polygonal = "gn IS NOT NULL AND NOT ST_IsEmpty(gn) AND ST_GeometryType(gn)::VARCHAR IN ('POLYGON', 'MULTIPOLYGON')"
    # (each slice measures the geometries it normalised: numbers leave it, no second copy of a geometry)
    normalised = _sliced(f"""
            SELECT relation_id, asm_parts, asm_holes, ring_area, tolerance, polygonal AND ST_IsValid(gn) AS valid,
                   CASE WHEN polygonal THEN ST_NumGeometries(gn) END AS n_parts,
                   CASE WHEN polygonal THEN list_sum(list_transform(ST_Dump(gn), x -> ST_NumInteriorRings(x.geom))) END AS n_holes,
                   CASE WHEN polygonal THEN TRY(ST_Area(ST_Transform(gn, {metric}))) END AS area
            FROM (SELECT *, {polygonal} AS polygonal
                  FROM (SELECT relation_id, n_parts AS asm_parts, n_holes AS asm_holes, outer_area - inner_area AS ring_area,
                               tolerance, {reduce_precision_sql('g_built', grid)} AS gn
                        FROM a WHERE reason1 IS NULL{SLICE_PREDICATE}))""",  # nosec B608  # metric/polygonal are constants and literals; grid is the float that stage_osm converts and range-checks (0 < grid < 1)
                         "relation_id", slice_count(threads, staged, OSM_NORMALISE_SLICE_MIN_RELATIONS))
    # Where the grid really moved the vertices, the area is no longer that of the rings as assembled. Those
    # relations — none when the source coordinates already lie on the grid, as OSM's do on the default grid —
    # are compared with their member rings normalised one by one on the same grid (`nr`). The statement is first
    # run without that comparison; only if a relation turns out to need it is the statement run again with it.
    needs_rings = "topology AND NOT as_assembled"
    rings_cte = f""",
        nr AS (
            SELECT rel_id, sum(ST_Area(pm) ORDER BY role, ring_no) FILTER (WHERE role = 'outer') AS outer_area,
                   coalesce(sum(ST_Area(pm) ORDER BY role, ring_no) FILTER (WHERE role = 'inner'), 0) AS inner_area,
                   sum(ST_Perimeter(pm) ORDER BY role, ring_no) AS perimeter, bool_and(pm IS NOT NULL) AS rings_ok
            FROM (SELECT rel_id, role, ring_no,
                         CASE WHEN {polygonal} AND ST_IsValid(gn) THEN TRY(ST_Transform(gn, {metric})) END AS pm
                  FROM (SELECT rel_id, role, ring_no, {reduce_precision_sql('poly', grid)} AS gn
                        FROM rel_poly WHERE rel_id IN (SELECT relation_id FROM n WHERE {needs_rings})))
            GROUP BY rel_id)"""  # nosec B608  # polygonal, metric and needs_rings are literals/constants above; grid is the float range-checked in stage_osm

    def result_sql(with_rings: bool) -> str:
        nr_cte, nr_join, on_rings, ring_residual, ring_ok = "", "", "false", "NULL::DOUBLE", "false"
        if with_rings:
            nr_cte, nr_join = rings_cte, "LEFT JOIN nr ON nr.rel_id = a.relation_id"
            on_rings = "(nr.rel_id IS NOT NULL AND NOT coalesce(n.as_assembled, false))"
            ring_residual = "n.area - (nr.outer_area - nr.inner_area)"
            ring_ok = (f"coalesce(nr.rings_ok AND isfinite(n.area) AND abs(n.area - (nr.outer_area - nr.inner_area)) "
                       f"<= {area_tolerance_sql('nr.outer_area', 'nr.perimeter')}, false)")
        reason2 = (f"coalesce(a.reason1, CASE WHEN NOT coalesce(n.topology, false) THEN 'osm_relation_normalisation_changes_topology' "
                   f"WHEN NOT (coalesce(n.as_assembled, false) OR {ring_ok}) THEN 'osm_relation_area_not_conserved' END)")
        return f"""
        CREATE OR REPLACE TABLE osm_relation AS
        WITH {assembled},
        a AS MATERIALIZED (
            SELECT *, coalesce(reason,
                               CASE WHEN NOT all_closed OR NOT parts_ok THEN 'osm_relation_ring_not_closed'
                                    WHEN n_orphans > 0 THEN 'osm_relation_inner_ring_outside_outer'
                                    WHEN inner_overlap THEN 'osm_relation_inner_rings_overlap'
                                    WHEN outer_overlap THEN 'osm_relation_outer_rings_overlap'
                                    WHEN g_built IS NULL OR NOT ST_IsValid(g_built) THEN 'osm_relation_geometry_invalid'
                                    WHEN NOT conserved THEN 'osm_relation_area_not_conserved' END) AS reason1
            FROM c),
        nz AS MATERIALIZED (
            {normalised}),
        n AS MATERIALIZED (
            SELECT *, coalesce(valid AND n_parts = asm_parts AND n_holes = asm_holes, false) AS topology,
                   coalesce(isfinite(area) AND abs(area - ring_area) <= tolerance, false) AS as_assembled
            FROM nz){nr_cte}
        -- (the verdict reason2 is computed once, in the inner SELECT of the columns the result needs — not handed up
        -- through layers of `SELECT *`)
        SELECT relation_id, 'relation/' || relation_id AS source_element, relation_type, n_members, n_outer_members,
               n_inner_members, n_outer_rings, n_inner_rings,
               coalesce(reason2, 'built') AS assembly_status, reason2 AS reason,
               CASE WHEN reason2 IS NULL THEN n_parts END AS n_polygons, CASE WHEN reason2 IS NULL THEN n_holes END AS n_holes,
               CASE WHEN reason2 IS NULL THEN ST_GeometryType(g_built)::VARCHAR END AS geometry_type,
               outer_area AS outer_rings_area_m2, inner_area AS inner_rings_area_m2, assembled_area AS assembled_area_m2,
               residual AS area_conservation_residual_m2, conserved AS area_conserved,
               perimeter AS rings_perimeter_m, tolerance AS area_tolerance_m2,
               inner_fraction AS inner_rings_max_shared_area_fraction, outer_fraction AS outer_rings_max_shared_area_fraction,
               norm_parts AS normalised_n_polygons, norm_holes AS normalised_n_holes, norm_area AS normalised_area_m2,
               normalised_area_residual_m2, normalised_area_reference, normalisation_preserves_topology,
               normalised_area_conserved, CASE WHEN reason2 IS NULL THEN g_built END AS geom, members_json
        FROM (SELECT a.relation_id, a.relation_type, a.n_members, a.n_outer_members, a.n_inner_members, a.n_outer_rings,
                     a.n_inner_rings, a.n_parts, a.n_holes, a.g_built, a.outer_area, a.inner_area, a.assembled_area, a.residual,
                     a.conserved, a.perimeter, a.tolerance, a.inner_fraction, a.outer_fraction, a.members_json,
                     n.n_parts AS norm_parts, n.n_holes AS norm_holes, n.area AS norm_area,
                     {reason2} AS reason2,
                     CASE WHEN a.reason1 IS NULL AND n.area IS NOT NULL
                          THEN CASE WHEN {on_rings} THEN {ring_residual} ELSE n.area - n.ring_area END
                          END AS normalised_area_residual_m2,
                     CASE WHEN a.reason1 IS NULL AND n.area IS NOT NULL
                          THEN CASE WHEN {on_rings} THEN 'member_rings_normalised' ELSE 'member_rings' END
                          END AS normalised_area_reference,
                     CASE WHEN a.reason1 IS NULL THEN coalesce(n.topology, false) END AS normalisation_preserves_topology,
                     CASE WHEN a.reason1 IS NULL AND coalesce(n.topology, false)
                          THEN coalesce(n.as_assembled, false) OR {ring_ok} END AS normalised_area_conserved
              FROM a LEFT JOIN n ON n.relation_id = a.relation_id {nr_join})"""  # nosec B608  # every fragment is composed in this function from literals, module constants, integer slice numbers and the range-checked float grid

    con.execute(result_sql(with_rings=False))
    # without `nr`, a relation whose normalisation kept its topology but not the area of its rings as assembled is
    # exactly one that needs its rings normalised
    if con.execute("SELECT count(*) FROM osm_relation WHERE normalisation_preserves_topology "
                   "AND NOT normalised_area_conserved").fetchone()[0]:
        con.execute(result_sql(with_rings=True))
    con.execute("""
        CREATE OR REPLACE TABLE osm_relation_member AS
        SELECT rel_id AS relation_id, idx AS member_index, mtype AS member_type, ref AS member_ref,
               mtype || '/' || ref AS member_element, role AS member_role, way_in_extract,
               nref AS way_node_refs, nfound AS way_nodes_found, member_status
        FROM osm_mem""")
    con.execute("; ".join(f"DROP TABLE {t}" for t in ("rel_pre", "rel_poly", "rel_hole", "rel_part")))


def _build_relation_parts(con) -> None:
    """rel_part: one polygon per outer ring, with the inner rings assigned to it (rel_hole) as its holes — built
    from the rings exactly as they are, nothing repaired. A separate step so that the checks which follow
    (validity, overlapping rings, area conservation, coordinate-grid normalisation) judge its output without
    sharing its logic."""
    con.execute("""
        CREATE OR REPLACE TEMP TABLE rel_part AS
        WITH holes AS (SELECT rel_id, outer_no, count(*) AS n,
                              list_transform(list_sort(list({'k': inner_no, 'g': ring})), x -> x.g) AS hl
                       FROM rel_hole GROUP BY rel_id, outer_no)
        SELECT o.rel_id, o.ring_no AS outer_no, coalesce(holes.n, 0) AS n_holes,
               TRY(ST_MakePolygon(o.ring, coalesce(holes.hl, []::GEOMETRY[]))) AS part
        FROM rel_poly o LEFT JOIN holes ON holes.rel_id = o.rel_id AND holes.outer_no = o.ring_no
        WHERE o.role = 'outer'""")


# ------------------------------------------------------------------------------------------------
# normalisation, extent test, classification
# ------------------------------------------------------------------------------------------------
def normalise_sql(src_geom: str, grid: float) -> str:
    """SELECT-list fragment turning a parsed geometry column into the normalised geometry `g` and
    the facts about what was done to it. Shared by the inventory and the reference-sample reader."""
    return f"""
        g1 IS NOT NULL AND ST_GeometryType(g1)::VARCHAR IN ('POLYGON', 'MULTIPOLYGON') AS type_ok,
        ST_IsValid(g1) AS valid_in_source,
        CASE WHEN g1 IS NULL OR ST_GeometryType(g1)::VARCHAR NOT IN ('POLYGON', 'MULTIPOLYGON') OR ST_IsEmpty(g1) THEN NULL
             WHEN ST_IsValid(g1) THEN {reduce_precision_sql('g1', grid)}
             ELSE TRY(ST_ReducePrecision(ST_CollectionExtract(ST_MakeValid(g1), 3), {grid})) END AS g"""


def build_footprints(con, params: Params, run_id: str, pipeline_version: str, file_sha: dict, releases: dict,
                     thresholds_path: Path | None, log=lambda msg: None) -> None:
    import time
    t0 = [time.monotonic()]

    def step(name: str) -> None:      # per-step timing in the run log: a slow or stuck step is identifiable
        now = time.monotonic()
        log(f"footprints: {name} in {now - t0[0]:.1f}s")
        t0[0] = now
    con.execute(f"""
        CREATE OR REPLACE TABLE norm AS
        SELECT s.* EXCLUDE (g0), ST_AsWKB(g0) AS geom_source_wkb, g1 IS NULL AS parse_failed,
               g1 IS NOT NULL AND ST_IsEmpty(g1) AS empty_in_source, ST_HasZ(g0) AS had_z,
               g1 IS NOT NULL AND NOT (isfinite(ST_XMin(g1)) AND isfinite(ST_YMin(g1)) AND ST_XMin(g1) >= -180 AND ST_XMax(g1) <= 180
                                       AND ST_YMin(g1) >= -90 AND ST_YMax(g1) <= 90) AS coords_bad,
               {normalise_sql('g1', params.coord_grid_deg)}
        FROM (SELECT *, CASE WHEN g0 IS NOT NULL THEN ST_Force2D(g0) END AS g1 FROM stg) s""")  # nosec B608  # normalise_sql() gets the literal column name 'g1' and Params.coord_grid_deg, a numeric config.Params default with no CLI or file input
    con.execute("""UPDATE norm SET g = NULL WHERE g IS NOT NULL AND (ST_IsEmpty(g) OR NOT ST_IsValid(g)
                   OR ST_GeometryType(g)::VARCHAR NOT IN ('POLYGON', 'MULTIPOLYGON') OR coords_bad)""")
    step('geometry normalised')
    dup = con.execute("SELECT count(*) - count(DISTINCT footprint_id) FROM norm").fetchone()[0]
    if dup:
        raise InventoryError(f"{dup} footprint_id collisions between distinct source records — refusing to continue")

    # exact extent test against the grid pieces (R-tree spatial join)
    con.execute("""
        CREATE OR REPLACE TABLE hit AS
        SELECT n.footprint_id, p.county_key, p.part, p.interior, n.g, p.geom AS pg
        FROM (SELECT footprint_id, g FROM norm WHERE g IS NOT NULL) n JOIN piece p ON ST_Intersects(n.g, p.geom)""")
    step('extent join')
    con.execute("""
        CREATE OR REPLACE TABLE membership AS
        WITH simple AS (SELECT footprint_id FROM hit GROUP BY footprint_id
                        HAVING bool_and(interior AND part = 'baseline') AND count(DISTINCT county_key) = 1),
        frac AS (
            SELECT h.footprint_id, h.county_key,
                   sum(CASE WHEN h.part = 'baseline' THEN ST_Area(ST_Intersection(h.g, h.pg)) ELSE 0 END) / any_value(ST_Area(h.g)) AS f_base,
                   sum(CASE WHEN h.part <> 'baseline' THEN ST_Area(ST_Intersection(h.g, h.pg)) ELSE 0 END) / any_value(ST_Area(h.g)) AS f_x,
                   bool_or(h.part = 'baseline') AS touches_base
            FROM hit h ANTI JOIN simple s USING (footprint_id) GROUP BY h.footprint_id, h.county_key),
        best AS (SELECT * FROM frac QUALIFY row_number() OVER (PARTITION BY footprint_id
                                                               ORDER BY touches_base DESC, f_base DESC, f_x DESC, county_key) = 1)
        SELECT h.footprint_id, any_value(h.county_key) AS county_key, 'within' AS county_relation, 1.0::DOUBLE AS area_fraction_in_county
        FROM hit h SEMI JOIN simple s USING (footprint_id) GROUP BY h.footprint_id
        UNION ALL
        SELECT footprint_id, county_key,
               CASE WHEN NOT touches_base THEN 'crosscheck_extent_only' WHEN f_base >= 0.999999 THEN 'within'
                    ELSE 'straddles_boundary' END,
               least(f_base, 1.0)
        FROM best""")
    con.execute("DROP TABLE hit")
    step('county membership resolved')

    if thresholds_path is not None and thresholds_path.is_file():
        con.execute(f"""CREATE OR REPLACE TEMP TABLE g_thr AS
                        SELECT s2_token::VARCHAR AS tile, "confidence_threshold_80%_precision" AS t80,
                               "confidence_threshold_85%_precision" AS t85, "confidence_threshold_90%_precision" AS t90
                        FROM read_csv({sql_str(thresholds_path)}, header = true, all_varchar = false,
                                      types = {{'s2_token': 'VARCHAR'}})""")  # nosec B608  # only the thresholds file path (raw_root / raw.GOOGLE_THRESHOLDS) is interpolated, quoted by sql_str
    else:
        con.execute("CREATE OR REPLACE TEMP TABLE g_thr (tile VARCHAR, t80 DOUBLE, t85 DOUBLE, t90 DOUBLE)")

    con.execute("CREATE OR REPLACE TEMP TABLE src_file (source_file VARCHAR, sha256 VARCHAR)")
    con.executemany("INSERT INTO src_file VALUES (?, ?)", [[k, v] for k, v in sorted(file_sha.items())])
    con.execute("""CREATE OR REPLACE TEMP TABLE nonunique AS
                   SELECT n.source_key, n.source_native_id FROM norm n SEMI JOIN membership m USING (footprint_id)
                   WHERE n.source_native_id IS NOT NULL GROUP BY ALL HAVING count(*) > 1""")
    src_case = lambda fld: "CASE n.source_key " + " ".join(   # noqa: E731
        f"WHEN {sql_str(k)} THEN {sql_str(fld(k))}" for k in SOURCES) + " END"
    con.execute(f"""
        CREATE OR REPLACE TABLE footprint AS
        WITH base AS (
            SELECT n.*, m.county_key, m.county_relation, m.area_fraction_in_county,
                   ST_Area_Spheroid(ST_FlipCoordinates(n.g)) AS area_m2,
                   ST_Transform(n.g, '{STORAGE_CRS}', '{METRIC_CRS}', always_xy := true) AS g_utm,
                   ST_Centroid(n.g) AS c
            FROM norm n JOIN membership m USING (footprint_id))
        SELECT n.footprint_id, n.source_key,
               {src_case(lambda k: SOURCES[k]['source_id'])} AS source_id,
               {src_case(lambda k: SOURCES[k]['catalogue_ref'])} AS catalogue_ref,
               {src_case(lambda k: releases.get(k, 'UNKNOWN'))} AS source_release,
               n.source_file, f.sha256 AS source_file_sha256, n.source_tile_id,
               n.source_native_id,
               (n.source_native_id IS NOT NULL AND u.source_native_id IS NULL) AS source_native_id_unique,
               n.source_occurrences,
               n.source_locator, n.source_record_sha256, n.source_files, n.source_file_count,
               n.exact_duplicate_occurrences, n.variant_occurrences,
               n.source_attribute_conflicts, n.source_attribute_values, n.source_members,
               n.source_confidence,
               CASE WHEN n.source_key <> 'google' OR n.source_confidence IS NULL OR t.t80 IS NULL THEN NULL
                    WHEN n.source_confidence >= t.t90 THEN 'ge_provider_90pct_precision_threshold'
                    WHEN n.source_confidence >= t.t85 THEN 'ge_provider_85pct_precision_threshold'
                    WHEN n.source_confidence >= t.t80 THEN 'ge_provider_80pct_precision_threshold'
                    ELSE 'below_provider_80pct_precision_threshold' END AS source_confidence_band,
               n.source_area_m2, n.source_height_m, n.source_tags,
               n.geom_source_wkb, n.g AS geometry, sha256(hex(ST_AsWKB(n.g))) AS geometry_sha256,
               list_filter(['parsed_as_{STORAGE_CRS}',
                            CASE WHEN n.had_z THEN 'dropped_z' END,
                            CASE WHEN NOT n.valid_in_source THEN 'make_valid_polygonal_extract' END,
                            'reduce_precision_{params.coord_grid_deg:g}_deg'], x -> x IS NOT NULL) AS geometry_ops,
               n.valid_in_source AS geometry_valid_in_source,
               ST_GeometryType(n.g)::VARCHAR AS geometry_type, ST_NPoints(n.g) AS n_vertices,
               n.area_m2, ST_Area(n.g_utm) AS area_utm37s_m2,
               ST_X(n.c) AS centroid_lon, ST_Y(n.c) AS centroid_lat,
               h3_h3_to_string(h3_latlng_to_cell(ST_Y(n.c), ST_X(n.c), {params.h3_partition_res})) AS h3_r5,
               h3_h3_to_string(h3_latlng_to_cell(ST_Y(n.c), ST_X(n.c), {params.h3_coverage_res})) AS h3_r9,
               h3_h3_to_string(h3_latlng_to_cell(ST_Y(n.c), ST_X(n.c), {params.h3_match_res})) AS h3_r12,
               n.county_key, n.county_relation, n.area_fraction_in_county,
               CASE WHEN n.area_m2 < {params.min_area_m2} THEN 'excluded' ELSE 'included' END AS status,
               CASE WHEN n.area_m2 < {params.min_area_m2} THEN 'below_min_area' END AS exclusion_reason,
               list_filter([CASE WHEN NOT n.valid_in_source THEN 'repaired_invalid_source_geometry' END,
                            CASE WHEN n.geometry_type_ = 'MULTIPOLYGON' THEN 'multipart' END,
                            CASE WHEN n.area_m2 > {params.large_area_m2} THEN 'large_area' END,
                            CASE WHEN n.exact_duplicate_occurrences > 0 THEN 'exact_duplicate_rows_in_source' END,
                            CASE WHEN n.variant_occurrences > 0 THEN 'non_identical_rows_share_footprint_key' END,
                            CASE WHEN len(n.source_attribute_conflicts) > 0 THEN 'source_attribute_conflict' END,
                            CASE WHEN n.source_file_count > 1 THEN 'occurs_in_multiple_source_files' END],
                           x -> x IS NOT NULL) AS qa_flags,
               {src_case(lambda k: SOURCES[k]['licence_id'])} AS licence_id,
               {sql_str(run_id)} AS processing_run_id, {sql_str(pipeline_version)} AS pipeline_version,
               n.g_utm
        FROM (SELECT *, ST_GeometryType(g)::VARCHAR AS geometry_type_ FROM base) n
        LEFT JOIN src_file f USING (source_file)
        LEFT JOIN nonunique u ON u.source_key = n.source_key AND u.source_native_id = n.source_native_id
        LEFT JOIN g_thr t ON n.source_key = 'google' AND t.tile = n.source_tile_id""")  # nosec B608  # CRS codes are config constants; resolutions, areas and grid are numeric config.Params defaults (no CLI or file input); SOURCES fields, releases, run_id and version are quoted by sql_str

    step('footprint table built')
    # individually rejected records (no usable geometry): reason by first failing check
    con.execute("""
        CREATE OR REPLACE TABLE rejected_record AS
        SELECT footprint_id AS record_key, source_key, source_file, source_tile_id, source_native_id, source_occurrences,
               source_locator, source_files, source_attribute_conflicts, source_attribute_values, source_members,
               CASE WHEN pre_reason IS NOT NULL THEN pre_reason
                    WHEN parse_failed THEN 'geometry_parse_error'
                    WHEN empty_in_source THEN 'empty_geometry'
                    WHEN NOT type_ok THEN 'unsupported_geometry_type'
                    WHEN coords_bad THEN 'coordinates_out_of_range'
                    ELSE 'invalid_unrepairable' END AS exclusion_reason,
               raw_excerpt
        FROM norm WHERE g IS NULL""")
    # accounting per file (a table of its own so that a resumed stage replaces, never double-counts)
    con.execute("""
        CREATE OR REPLACE TABLE accounting_fp AS
        SELECT source_key, source_file, 'outside_processing_extent' AS bucket, count(*) AS n
        FROM norm n ANTI JOIN membership m USING (footprint_id) WHERE n.g IS NOT NULL GROUP BY ALL
        UNION ALL
        SELECT source_key, source_file, 'excluded:' || exclusion_reason, count(*) FROM rejected_record GROUP BY ALL
        UNION ALL
        SELECT source_key, source_file, CASE WHEN status = 'included' THEN 'included' ELSE 'excluded:' || exclusion_reason END,
               count(*) FROM footprint GROUP BY ALL""")
    # every accepted occurrence with its own file checksum and the disposition of the record it belongs to
    con.execute(f"""
        CREATE OR REPLACE TABLE source_occurrence AS
        SELECT o.occurrence_key, o.source_key, o.footprint_id AS record_key, o.source_file, sf.sha256 AS source_file_sha256,
               o.source_tile_id, o.locator_kind, o.locator_value, o.source_locator, o.source_native_id, o.record_sha256,
               o.occurrence_role, o.duplicate_of,
               o.source_confidence, o.source_area_m2, o.source_height_m, o.source_latitude, o.source_longitude,
               o.source_properties,
               CASE WHEN fp.status = 'included' THEN 'included'
                    WHEN fp.status IS NOT NULL THEN 'excluded:' || fp.exclusion_reason
                    WHEN r.record_key IS NOT NULL THEN 'excluded:' || r.exclusion_reason
                    ELSE 'outside_processing_extent' END AS record_disposition,
               fp.county_key, {sql_str(run_id)} AS processing_run_id
        FROM occ o LEFT JOIN src_file sf ON sf.source_file = o.source_file
        LEFT JOIN footprint fp ON fp.footprint_id = o.footprint_id
        LEFT JOIN rejected_record r ON r.record_key = o.footprint_id""")  # nosec B608  # only run_id ('m4run-' + hex digest from pipeline.run_identity) is interpolated, quoted by sql_str
    step('source occurrences resolved')
    for t in ("norm", "membership", "stg"):
        con.execute(f"DROP TABLE {t}")


def reconcile(con) -> list[dict]:
    """rows_read must equal the sum of every other bucket, per file. Anything else is a defect.

    Second, independent check: the per-file buckets are recomputed from the occurrence table (one row per
    accepted input row, with its role and its record's disposition) and must agree with the accounting:
    rows_read = rows outside the bbox prefilter + occurrences, and occurrences by role / disposition =
    the duplicate, variant, excluded, outside and included buckets."""
    out = rows(con, """
        SELECT source_key, source_file,
               sum(n) FILTER (WHERE bucket = 'rows_read') AS rows_read,
               sum(n) FILTER (WHERE bucket = 'outside_processing_extent') AS outside_processing_extent,
               coalesce(sum(n) FILTER (WHERE bucket = 'exact_duplicate_in_source'), 0) AS exact_duplicate_in_source,
               coalesce(sum(n) FILTER (WHERE bucket = 'variant_of_footprint_in_source'), 0) AS variant_of_footprint_in_source,
               coalesce(sum(n) FILTER (WHERE bucket LIKE 'excluded:%'), 0) AS excluded_with_reason,
               coalesce(sum(n) FILTER (WHERE bucket = 'included'), 0) AS included,
               sum(n) FILTER (WHERE bucket <> 'rows_read') AS classified
        FROM (SELECT * FROM accounting UNION ALL SELECT * FROM accounting_fp) GROUP BY ALL ORDER BY 1, 2""")
    occ = {(r["source_file"], r["bucket"]): r["n"] for r in rows(con, """
        SELECT source_file, CASE WHEN occurrence_role = 'primary' THEN record_disposition ELSE occurrence_role END AS bucket,
               count(*) AS n
        FROM source_occurrence GROUP BY ALL""")}
    prefilter = {r["source_file"]: r["n"] for r in rows(con, """
        SELECT source_file, sum(n) AS n FROM accounting WHERE bucket = 'outside_processing_extent' GROUP BY 1""")}
    for r in out:
        f = r["source_file"]
        r["unaccounted"] = int(r["rows_read"]) - int(r["classified"])
        r["reasons"] = {x["bucket"][9:]: x["n"] for x in rows(
            con, "SELECT bucket, sum(n) AS n FROM accounting_fp WHERE source_file = ? AND bucket LIKE 'excluded:%' "
                 "GROUP BY 1 ORDER BY 1", [f])}
        n_occ = sum(n for (ff, _), n in occ.items() if ff == f)
        expect = {"exact_duplicate_in_source": r["exact_duplicate_in_source"],
                  "variant_of_footprint_in_source": r["variant_of_footprint_in_source"],
                  "included": r["included"],
                  "outside_processing_extent": int(r["outside_processing_extent"]) - int(prefilter.get(f, 0)),
                  **{f"excluded:{k}": v for k, v in r["reasons"].items()}}
        got = {b: occ.get((f, b), 0) for b in set(expect) | {b for (ff, b) in occ if ff == f}}
        diffs = {b: {"accounting": expect.get(b, 0), "occurrences": got.get(b, 0)}
                 for b in sorted(got) if int(expect.get(b, 0)) != int(got.get(b, 0))}
        if int(r["rows_read"]) != int(prefilter.get(f, 0)) + n_occ:
            diffs["rows_read"] = {"accounting": r["rows_read"], "prefilter_outside_plus_occurrences": prefilter.get(f, 0) + n_occ}
        r["occurrences"] = n_occ
        r["occurrence_reconciliation"] = {"status": "PASS" if not diffs else "FAIL", "differences": diffs}
    bad = [r for r in out if r["unaccounted"] != 0 or r["occurrence_reconciliation"]["status"] != "PASS"]
    if bad:
        raise InventoryError("input records are not fully accounted for: " + json.dumps(bad, default=str))
    return out
