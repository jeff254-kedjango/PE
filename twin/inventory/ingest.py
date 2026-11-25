"""Boundaries and source ingestion: raw files → `footprint` (one row per source footprint in the
processing extent), `rejected_record` (individually excluded records) and `accounting` (every input
record of every file classified exactly once).

All geometry stays EPSG:4326 lon/lat in plain GEOMETRY columns; EPSG:32737 is derived for measurement
only (ADR-0002). Source geometry is kept verbatim as WKB next to the normalised geometry.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import raw
from .config import COUNTIES, METRIC_CRS, SOURCES, STORAGE_CRS, Params
from .engine import InventoryError, rows, sql_str

# Individually excluded records keep their reason; these two classes are counted, not listed.
COUNT_ONLY_REASONS = ("outside_processing_extent", "exact_duplicate_in_source")


# ------------------------------------------------------------------------------------------------
# boundaries
# ------------------------------------------------------------------------------------------------
def load_boundaries(con, raw_root: Path, crosscheck: Path | None, params: Params) -> dict:
    """county (operational baseline, geoBoundaries), the cross-check polygon (COD-AB, optional) and
    the processing extent = their union (ADR-0012), cut into grid pieces for fast exact tests."""
    path = raw_root / raw.BOUNDARY_FILE
    meta = rows(con, f"SELECT layers[1].geometry_fields[1].crs.auth_name a, layers[1].geometry_fields[1].crs.auth_code c, "
                     f"layers[1].feature_count n FROM ST_Read_Meta({sql_str(path)})")[0]
    if (meta["a"], str(meta["c"])) != ("EPSG", "4326"):
        raise InventoryError(f"{path}: CRS is {meta['a']}:{meta['c']}, expected EPSG:4326")
    isos = ", ".join(sql_str(c["iso"]) for c in COUNTIES.values())
    con.execute(f"""
        CREATE OR REPLACE TABLE county AS
        SELECT CASE shapeISO {' '.join(f"WHEN {sql_str(c['iso'])} THEN {sql_str(k)}" for k, c in COUNTIES.items())} END county_key,
               shapeName AS name, shapeISO AS iso, shapeID AS shape_id, geom::GEOMETRY AS geom,
               ST_IsValid(geom::GEOMETRY) AS valid_in_source, ST_NPoints(geom::GEOMETRY) AS n_vertices
        FROM ST_Read({sql_str(path)}) WHERE shapeISO IN ({isos})""")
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
            FROM ST_Read({sql_str(src)}) WHERE adm1_pcode IN ({pcs})""")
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
            SELECT county_key, {sql_str(part)}, interior, geom FROM cut WHERE NOT ST_IsEmpty(geom) AND ST_Area(geom) > 0""")
    m = params.bbox_margin_deg
    report["bboxes"] = rows(con, f"""SELECT county_key, ST_XMin(geom) - {m} AS w, ST_YMin(geom) - {m} AS s,
                                            ST_XMax(geom) + {m} AS e, ST_YMax(geom) + {m} AS n FROM extent ORDER BY 1""")
    report["pieces"] = rows(con, "SELECT county_key, part, count(*) AS pieces, count(*) FILTER (WHERE interior) AS interior "
                                 "FROM piece GROUP BY ALL ORDER BY 1, 2")
    return report


def bbox_predicate(bboxes: list[dict], lon: str, lat: str) -> str:
    return "(" + " OR ".join(f"({lon} BETWEEN {b['w']!r} AND {b['e']!r} AND {lat} BETWEEN {b['s']!r} AND {b['n']!r})"
                             for b in bboxes) + ")"


# ------------------------------------------------------------------------------------------------
# staging: one row per distinct source record that may lie in the processing extent
# ------------------------------------------------------------------------------------------------
STG_DDL = """
CREATE TABLE IF NOT EXISTS stg (
    source_key VARCHAR, footprint_id VARCHAR, source_file VARCHAR, source_tile_id VARCHAR,
    source_native_id VARCHAR, source_occurrences BIGINT, g0 GEOMETRY, raw_excerpt VARCHAR,
    pre_reason VARCHAR, source_confidence DOUBLE, source_area_m2 DOUBLE, source_height_m DOUBLE, source_tags VARCHAR)"""
ACC_DDL = """
CREATE TABLE IF NOT EXISTS accounting (source_key VARCHAR, source_file VARCHAR, bucket VARCHAR, n BIGINT)"""


def clear_source(con, source_key: str) -> None:
    """Start (or restart after a failure) the staging of one source from a clean slate."""
    con.execute(STG_DDL)
    con.execute(ACC_DDL)
    con.execute("DELETE FROM stg WHERE source_key = ?", [source_key])
    con.execute("DELETE FROM accounting WHERE source_key = ?", [source_key])


def _acc(con, source_key: str, source_file: str, bucket: str, n: int) -> None:
    con.execute("INSERT INTO accounting VALUES (?, ?, ?, ?)", [source_key, source_file, bucket, int(n or 0)])


def dedupe_across_files(con, source_key: str) -> None:
    """The same record delivered by two files of one source is kept once (first file by path); the
    surplus is accounted to the later file as an exact duplicate."""
    con.execute("""
        INSERT INTO accounting
        SELECT source_key, source_file, 'exact_duplicate_in_source', count(*)
        FROM (SELECT source_key, source_file, row_number() OVER (PARTITION BY footprint_id ORDER BY source_file) AS k
              FROM stg WHERE source_key = ?) WHERE k > 1 GROUP BY ALL""", [source_key])
    con.execute("""
        CREATE OR REPLACE TEMP TABLE stg_keep AS
        SELECT * EXCLUDE (k, total) REPLACE (total AS source_occurrences)
        FROM (SELECT *, row_number() OVER (PARTITION BY footprint_id ORDER BY source_file) AS k,
                     sum(source_occurrences) OVER (PARTITION BY footprint_id) AS total
              FROM stg WHERE source_key = ?) WHERE k = 1""", [source_key])
    con.execute("DELETE FROM stg WHERE source_key = ?", [source_key])
    con.execute("INSERT INTO stg SELECT * FROM stg_keep")
    con.execute("DROP TABLE stg_keep")


def stage_google(con, raw_root: Path, files: list[dict], bboxes: list[dict], log) -> dict:
    """Google Open Buildings V3: CSV with WKT geometry and a provider centroid (latitude/longitude)."""
    prefix = SOURCES["google"]["id_prefix"]
    info = {"files": []}
    for f in files:
        path = raw_root / f["path"]
        inb = bbox_predicate(bboxes, "TRY_CAST(longitude AS DOUBLE)", "TRY_CAST(latitude AS DOUBLE)")
        # One pass over the gzip: every row is counted; payload is kept only for rows that may be in the extent.
        con.execute(f"""
            CREATE OR REPLACE TEMP TABLE g_scan AS
            SELECT keep, CASE WHEN keep THEN geometry END AS wkt, CASE WHEN keep THEN full_plus_code END AS plus_code,
                   CASE WHEN keep THEN confidence END AS confidence, CASE WHEN keep THEN area_in_meters END AS area
            FROM (SELECT *, ({inb} OR TRY_CAST(longitude AS DOUBLE) IS NULL OR TRY_CAST(latitude AS DOUBLE) IS NULL) AS keep
                  FROM read_csv({sql_str(path)}, header = true, auto_detect = false, delim = ',', quote = '"', escape = '"',
                       columns = {{'latitude': 'VARCHAR', 'longitude': 'VARCHAR', 'area_in_meters': 'VARCHAR',
                                   'confidence': 'VARCHAR', 'geometry': 'VARCHAR', 'full_plus_code': 'VARCHAR'}}))""")
        total, kept = con.execute("SELECT count(*), count(*) FILTER (WHERE keep) FROM g_scan").fetchone()
        con.execute(f"""
            INSERT INTO stg
            WITH d AS (SELECT wkt, plus_code, any_value(confidence) AS confidence, any_value(area) AS area, count(*) AS n
                       FROM g_scan WHERE keep GROUP BY wkt, plus_code)
            SELECT 'google', '{prefix}:' || left(sha256(coalesce(plus_code, '') || '|' || coalesce(wkt, '')), 20),
                   {sql_str(f['path'])}, {sql_str(f['tile_id'])}, plus_code, n, TRY(ST_GeomFromText(wkt)), left(wkt, 300),
                   NULL, TRY_CAST(confidence AS DOUBLE), TRY_CAST(area AS DOUBLE), NULL, NULL
            FROM d""")
        distinct = con.execute("SELECT count(*) FROM stg WHERE source_file = ?", [f["path"]]).fetchone()[0]
        _acc(con, "google", f["path"], "rows_read", total)
        _acc(con, "google", f["path"], "outside_processing_extent", total - kept)
        _acc(con, "google", f["path"], "exact_duplicate_in_source", kept - distinct)
        con.execute("DROP TABLE g_scan")
        info["files"].append({"path": f["path"], "tile_id": f["tile_id"], "rows_read": total, "kept_by_bbox_prefilter": kept})
        log(f"google tile {f['tile_id']}: {total:,} rows read, {kept:,} inside the prefilter bbox")
    return info


def stage_microsoft(con, raw_root: Path, files: list[dict], bboxes: list[dict], log) -> dict:
    """Microsoft Global ML Building Footprints: one GeoJSON Feature per line (the '.csv.gz' name is
    the provider's; the content is newline-delimited GeoJSON, read as whole lines, never as CSV fields)."""
    prefix = SOURCES["microsoft"]["id_prefix"]
    info = {"files": []}
    for f in files:
        path = raw_root / f["path"]
        inb = bbox_predicate(bboxes, "ST_XMin(g)", "ST_YMin(g)") + " OR " + bbox_predicate(bboxes, "ST_XMax(g)", "ST_YMax(g)")
        con.execute(f"""
            CREATE OR REPLACE TEMP TABLE m_scan AS
            SELECT g IS NULL AS parse_failed, (g IS NULL OR {inb}) AS keep,
                   CASE WHEN g IS NULL OR {inb} THEN gtext END AS gtext,
                   CASE WHEN g IS NULL THEN left(line, 300) END AS excerpt,
                   CASE WHEN g IS NULL OR {inb} THEN g END AS g, height, confidence
            FROM (SELECT line, CASE WHEN ok THEN json_extract(line, '$.geometry')::VARCHAR END AS gtext,
                         CASE WHEN ok THEN TRY(ST_GeomFromGeoJSON(json_extract(line, '$.geometry'))) END AS g,
                         CASE WHEN ok THEN TRY_CAST(json_extract_string(line, '$.properties.height') AS DOUBLE) END AS height,
                         CASE WHEN ok THEN TRY_CAST(json_extract_string(line, '$.properties.confidence') AS DOUBLE) END AS confidence
                  FROM (SELECT line, json_valid(line) AS ok
                        FROM read_csv({sql_str(path)}, header = false, auto_detect = false, delim = chr(1),
                                      quote = '', escape = '', columns = {{'line': 'VARCHAR'}}, max_line_size = 16777216)
                        WHERE length(trim(line)) > 0))""")
        total, kept = con.execute("SELECT count(*), count(*) FILTER (WHERE keep) FROM m_scan").fetchone()
        con.execute(f"""
            INSERT INTO stg
            WITH d AS (SELECT coalesce(gtext, excerpt) AS idt, any_value(g) AS g, any_value(excerpt) AS excerpt,
                              any_value(height) AS height, any_value(confidence) AS confidence, count(*) AS n
                       FROM m_scan WHERE keep GROUP BY coalesce(gtext, excerpt))
            SELECT 'microsoft', '{prefix}:' || left(sha256(coalesce(idt, '')), 20), {sql_str(f['path'])}, {sql_str(f['tile_id'])},
                   NULL, n, g, coalesce(excerpt, left(idt, 300)), NULL,
                   confidence, NULL, CASE WHEN height >= 0 THEN height END, NULL
            FROM d""")
        distinct = con.execute("SELECT count(*) FROM stg WHERE source_file = ?", [f["path"]]).fetchone()[0]
        _acc(con, "microsoft", f["path"], "rows_read", total)
        _acc(con, "microsoft", f["path"], "outside_processing_extent", total - kept)
        _acc(con, "microsoft", f["path"], "exact_duplicate_in_source", kept - distinct)
        con.execute("DROP TABLE m_scan")
        info["files"].append({"path": f["path"], "tile_id": f["tile_id"], "rows_read": total, "kept_by_bbox_prefilter": kept})
        log(f"microsoft tile {f['tile_id']}: {total:,} lines read, {kept:,} inside the prefilter bbox")
    return info


OSM_TAG_KEYS = ("building", "building:levels", "height", "building:part")


def stage_osm(con, pbf: Path, relpath: str, bboxes: list[dict], log, chunks: int = 4) -> dict:
    """OSM buildings: closed ways and multipolygon relations tagged building=* (not 'no').

    A record is an OSM element. Elements with no node inside the prefilter bbox are counted as outside
    the extent; for the others ALL nodes are fetched, so a missing node is a real defect of the extract.
    """
    src = f"ST_ReadOSM({sql_str(pbf)})"
    is_b = "tags['building'] IS NOT NULL AND tags['building'] <> 'no'"
    con.execute(f"""CREATE OR REPLACE TEMP TABLE osm_rel AS
                    SELECT id, tags, refs, ref_roles, ref_types FROM {src} WHERE kind = 'relation' AND {is_b}""")
    con.execute("""
        CREATE OR REPLACE TEMP TABLE osm_rel_member AS
        SELECT r.id, r.m[1] AS way_id FROM (
            SELECT id, unnest(list_filter(list_zip(refs, ref_types), x -> x[2] = 'way')) AS m FROM osm_rel) r""")
    con.execute(f"""CREATE OR REPLACE TEMP TABLE osm_way AS
                    SELECT id, ({is_b}) AS is_building, tags, refs FROM {src}
                    WHERE kind = 'way' AND (({is_b}) OR id IN (SELECT way_id FROM osm_rel_member))""")
    con.execute(f"""CREATE OR REPLACE TEMP TABLE osm_node AS
                    SELECT id, lon, lat FROM {src} WHERE kind = 'node' AND {bbox_predicate(bboxes, 'lon', 'lat')}""")
    # ways with at least one node in the bbox, then every node they reference
    con.execute("""CREATE OR REPLACE TEMP TABLE osm_near AS
                   SELECT DISTINCT w.id FROM (SELECT id, unnest(refs) AS node_ref FROM osm_way) w
                   JOIN osm_node n ON n.id = w.node_ref""")
    con.execute(f"""INSERT INTO osm_node
                    SELECT id, lon, lat FROM {src} WHERE kind = 'node' AND id IN (
                        SELECT node_ref FROM (SELECT unnest(w.refs) AS node_ref FROM osm_way w JOIN osm_near USING (id))
                        EXCEPT SELECT id FROM osm_node)""")
    con.execute("CREATE OR REPLACE TEMP TABLE osm_line (id BIGINT, nref INTEGER, nfound INTEGER, closed BOOLEAN, line GEOMETRY)")
    for k in range(chunks):
        con.execute(f"""
            INSERT INTO osm_line
            WITH u AS (SELECT w.id, unnest(w.refs) AS node_ref, generate_subscripts(w.refs, 1) AS idx, len(w.refs) AS nref,
                              w.refs[1] = w.refs[len(w.refs)] AS closed
                       FROM osm_way w JOIN osm_near USING (id) WHERE w.id % {chunks} = {k}),
            j AS (SELECT u.id, u.idx, u.nref, u.closed, n.lon, n.lat FROM u JOIN osm_node n ON n.id = u.node_ref)
            SELECT id, any_value(nref), count(*), any_value(closed),
                   CASE WHEN count(*) >= 2 THEN ST_MakeLine(list(ST_Point(lon, lat) ORDER BY idx)) END
            FROM j GROUP BY id""")
    tags_json = "json_object(" + ", ".join(f"{sql_str(k)}, tags[{sql_str(k)}]" for k in OSM_TAG_KEYS) + ")::VARCHAR"
    n_way = con.execute("SELECT count(*) FROM osm_way WHERE is_building").fetchone()[0]
    # ways
    con.execute(f"""
        INSERT INTO stg
        SELECT 'osm', 'osm:way/' || w.id, {sql_str(relpath)}, NULL, 'way/' || w.id, 1,
               CASE WHEN l.closed AND l.nref >= 4 AND l.nfound = l.nref THEN TRY(ST_MakePolygon(l.line)) END,
               'way/' || w.id || ' nodes=' || l.nref || ' found=' || l.nfound,
               CASE WHEN l.nfound <> l.nref THEN 'osm_missing_nodes'
                    WHEN NOT l.closed OR l.nref < 4 THEN 'osm_way_not_closed' END,
               NULL, NULL, NULL, {tags_json.replace('tags[', 'w.tags[')}
        FROM osm_way w JOIN osm_line l USING (id) WHERE w.is_building""")
    way_in = con.execute("SELECT count(*) FROM stg WHERE source_key = 'osm'").fetchone()[0]
    # relations: multipolygons are built from all member ways (even-odd rule gives the holes)
    con.execute(f"""
        INSERT INTO stg
        WITH near_rel AS (SELECT DISTINCT m.id FROM osm_rel_member m JOIN osm_near n ON n.id = m.way_id),
        agg AS (SELECT m.id, count(*) AS n_members, count(l.line) FILTER (WHERE l.nfound = l.nref) AS n_complete,
                       list(l.line ORDER BY m.way_id) FILTER (WHERE l.line IS NOT NULL AND l.nfound = l.nref) AS lines
                FROM osm_rel_member m JOIN near_rel USING (id) LEFT JOIN osm_line l ON l.id = m.way_id GROUP BY m.id)
        SELECT 'osm', 'osm:relation/' || r.id, {sql_str(relpath)}, NULL, 'relation/' || r.id, 1,
               CASE WHEN r.tags['type'] = 'multipolygon' AND a.n_complete = a.n_members
                    THEN TRY(ST_CollectionExtract(ST_BuildArea(ST_Collect(a.lines)), 3)) END,
               'relation/' || r.id || ' type=' || coalesce(r.tags['type'], 'NULL') || ' member_ways=' || a.n_members
                   || ' complete=' || a.n_complete,
               CASE WHEN coalesce(r.tags['type'], '') <> 'multipolygon' THEN 'osm_relation_type_unsupported'
                    WHEN a.n_complete <> a.n_members THEN 'osm_missing_nodes' END,
               NULL, NULL, NULL, {tags_json.replace('tags[', 'r.tags[')}
        FROM osm_rel r JOIN agg a USING (id)""")
    con.execute("UPDATE stg SET pre_reason = 'osm_relation_unbuildable' "
                "WHERE source_key = 'osm' AND source_native_id LIKE 'relation/%' AND pre_reason IS NULL "
                "AND (g0 IS NULL OR ST_IsEmpty(g0))")
    n_rel = con.execute("SELECT count(*) FROM osm_rel").fetchone()[0]
    in_all = con.execute("SELECT count(*) FROM stg WHERE source_key = 'osm'").fetchone()[0]
    _acc(con, "osm", relpath, "rows_read", n_way + n_rel)
    _acc(con, "osm", relpath, "outside_processing_extent", n_way + n_rel - in_all)
    _acc(con, "osm", relpath, "exact_duplicate_in_source", 0)
    for t in ("osm_rel", "osm_way", "osm_node", "osm_near", "osm_line", "osm_rel_member"):
        con.execute(f"DROP TABLE {t}")
    log(f"osm: {n_way:,} building ways + {n_rel:,} building relations in the extract; "
        f"{way_in:,} ways and {in_all - way_in:,} relations have a node inside the prefilter bbox")
    return {"files": [{"path": relpath, "building_ways": n_way, "building_relations": n_rel,
                       "kept_by_bbox_prefilter": in_all}],
            "record_definition": "one record = one OSM way or relation tagged building=* (value not 'no')",
            "tags_retained": list(OSM_TAG_KEYS)}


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
             WHEN ST_IsValid(g1) THEN TRY(ST_ReducePrecision(g1, {grid}))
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
        FROM (SELECT *, CASE WHEN g0 IS NOT NULL THEN ST_Force2D(g0) END AS g1 FROM stg) s""")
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
                                      types = {{'s2_token': 'VARCHAR'}})""")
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
                            CASE WHEN n.source_occurrences > 1 THEN 'exact_duplicate_rows_in_source' END], x -> x IS NOT NULL) AS qa_flags,
               {src_case(lambda k: SOURCES[k]['licence_id'])} AS licence_id,
               {sql_str(run_id)} AS processing_run_id, {sql_str(pipeline_version)} AS pipeline_version,
               n.g_utm
        FROM (SELECT *, ST_GeometryType(g)::VARCHAR AS geometry_type_ FROM base) n
        LEFT JOIN src_file f USING (source_file)
        LEFT JOIN nonunique u ON u.source_key = n.source_key AND u.source_native_id = n.source_native_id
        LEFT JOIN g_thr t ON n.source_key = 'google' AND t.tile = n.source_tile_id""")

    step('footprint table built')
    # individually rejected records (no usable geometry): reason by first failing check
    con.execute("""
        CREATE OR REPLACE TABLE rejected_record AS
        SELECT footprint_id AS record_key, source_key, source_file, source_tile_id, source_native_id, source_occurrences,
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
    for t in ("norm", "membership", "stg"):
        con.execute(f"DROP TABLE {t}")


def reconcile(con) -> list[dict]:
    """rows_read must equal the sum of every other bucket, per file. Anything else is a defect."""
    out = rows(con, """
        SELECT source_key, source_file,
               sum(n) FILTER (WHERE bucket = 'rows_read') AS rows_read,
               sum(n) FILTER (WHERE bucket = 'outside_processing_extent') AS outside_processing_extent,
               sum(n) FILTER (WHERE bucket = 'exact_duplicate_in_source') AS exact_duplicate_in_source,
               coalesce(sum(n) FILTER (WHERE bucket LIKE 'excluded:%'), 0) AS excluded_with_reason,
               coalesce(sum(n) FILTER (WHERE bucket = 'included'), 0) AS included,
               sum(n) FILTER (WHERE bucket <> 'rows_read') AS classified
        FROM (SELECT * FROM accounting UNION ALL SELECT * FROM accounting_fp) GROUP BY ALL ORDER BY 1, 2""")
    for r in out:
        r["unaccounted"] = int(r["rows_read"]) - int(r["classified"])
        r["reasons"] = {x["bucket"][9:]: x["n"] for x in rows(
            con, "SELECT bucket, sum(n) AS n FROM accounting_fp WHERE source_file = ? AND bucket LIKE 'excluded:%' "
                 "GROUP BY 1 ORDER BY 1", [r["source_file"]])}
    bad = [r for r in out if r["unaccounted"] != 0]
    if bad:
        raise InventoryError("input records are not fully accounted for: " + json.dumps(bad, default=str))
    return out
