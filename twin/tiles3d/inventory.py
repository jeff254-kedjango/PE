"""Reading one accepted M4 inventory run (`pe-m4-inventory/2`) for the tile builder — read-only, through DuckDB.

What is drawn for a candidate is its `geometry`: the unmodified working geometry of its representative member
footprint (M4 `geometry_basis = representative_member_geometry_unmodified`; representative = highest-priority source
of the group, Google > Microsoft > OSM). Original provider polygons stay where they are, in
`source_footprints.geom_source_wkb`; nothing here changes, averages or unions a polygon, and no candidate is left out
because only one source has it.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

import duckdb

from . import Tiles3DError

RUN_SCHEMAS = ("pe-m4-inventory/2",)
PROCESSING_RUN_ID_RE = re.compile(r"m4run-[0-9a-f]{16}(\+sample-[0-9a-f]{12})?\Z")
CANDIDATE_ID_RE = re.compile(r"m4cand:[0-9a-f]{12}:[0-9a-f]{20}\Z")
GEOMETRY_BASIS = "representative_member_geometry_unmodified"
GEOMETRY_NOTE = ("candidate geometry = unmodified working geometry of the representative source footprint (M4 "
                 "geometry_basis representative_member_geometry_unmodified); original provider polygons stay in the "
                 "inventory (source_footprints.geom_source_wkb)")


@dataclass(frozen=True)
class Run:
    directory: Path
    manifest_sha256: str
    processing_run_id: str
    execution_id: str
    schema: str
    pipeline_version: str

    def describe(self) -> dict:
        return {"processing_run_id": self.processing_run_id, "execution_id": self.execution_id,
                "run_manifest_sha256": self.manifest_sha256, "run_schema": self.schema,
                "pipeline_version": self.pipeline_version, "geometry": GEOMETRY_NOTE}


def read_run(run_dir: Path, expect_manifest_sha256: str | None = None) -> Run:
    run_dir = Path(run_dir)
    path = run_dir / "run-manifest.json"
    if not path.is_file():
        raise Tiles3DError(f"{run_dir} is not an M4 run directory (no run-manifest.json)")
    raw = path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    if expect_manifest_sha256 and sha != expect_manifest_sha256:
        raise Tiles3DError(f"run manifest SHA-256 is {sha}, not the expected {expect_manifest_sha256}")
    try:
        m = json.loads(raw)
    except ValueError as exc:
        raise Tiles3DError(f"{path}: not JSON ({exc})") from None
    if m.get("status") != "complete":
        raise Tiles3DError(f"{path}: run status is {m.get('status')!r}, not 'complete'")
    if m.get("schema") not in RUN_SCHEMAS:
        raise Tiles3DError(f"{path}: schema {m.get('schema')!r} is not supported (supported: {', '.join(RUN_SCHEMAS)})")
    rid = str(m.get("processing_run_id", ""))
    if not PROCESSING_RUN_ID_RE.match(rid):
        raise Tiles3DError(f"{path}: processing_run_id {rid!r} is malformed")
    return Run(run_dir, sha, rid, str(m.get("execution_id", "")), m["schema"], str(m.get("pipeline_version", "")))


def connect(tmp_dir: Path, memory_limit: str = "2GB", threads: int = 2):
    tmp_dir.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(":memory:")
    try:
        try:
            con.execute("LOAD spatial")
        except duckdb.Error:
            con.execute("INSTALL spatial")
            con.execute("LOAD spatial")
    except duckdb.Error as exc:
        con.close()
        raise Tiles3DError(f"the DuckDB 'spatial' extension is required and could not be loaded: {exc}") from exc
    con.execute(f"SET memory_limit='{memory_limit}'")
    con.execute(f"SET threads={int(threads)}")
    con.execute(f"SET temp_directory='{tmp_dir}'")
    con.execute("SET TimeZone='UTC'")
    return con


def candidates_path(run: Run, county: str) -> Path:
    p = run.directory / "inventory" / "building_candidates" / f"county={county}.parquet"
    if not p.is_file():
        raise Tiles3DError(f"the run has no building candidates for county {county!r} ({p.name} missing)")
    return p


# Every statement below is a CONSTANT: file names, run ids, boxes and tile numbers are bound parameters or a
# registered table, never text spliced into SQL.
_WORLD = ((-180.0, -90.0, 180.0, 90.0),)
_CONTRACT_SQL = """
    SELECT count(*) FILTER (WHERE c.geometry_basis IS DISTINCT FROM ?),
           count(*) FILTER (WHERE c.processing_run_id IS DISTINCT FROM ?),
           count(*) - count(DISTINCT c.candidate_id),
           count(*) FILTER (WHERE c.county_key IS DISTINCT FROM ?),
           count(*) FILTER (WHERE c.geometry IS NULL OR c.centroid_lon IS NULL OR c.centroid_lat IS NULL),
           count(*)
    FROM read_parquet(?) c"""
_INDEX_SQL = """
    SELECT c.candidate_id, c.centroid_lon, c.centroid_lat, coalesce(c.area_m2, 0.0) AS area
    FROM read_parquet(?) c
    WHERE EXISTS (SELECT 1 FROM m6_boxes b WHERE c.centroid_lon BETWEEN b.w AND b.e
                                                    AND c.centroid_lat BETWEEN b.s AND b.n)
    ORDER BY c.candidate_id"""
_REFS_SQL = """
    SELECT c.candidate_id, c.representative_footprint_id, c.representative_source_key
    FROM read_parquet(?) c
    WHERE EXISTS (SELECT 1 FROM m6_boxes b WHERE c.centroid_lon BETWEEN b.w AND b.e
                                                    AND c.centroid_lat BETWEEN b.s AND b.n)"""
_STAGE_SQL = """
    WITH stated AS (
      SELECT f.footprint_id,
             CASE WHEN f.source_height_m IS NOT NULL THEN CAST(f.source_height_m AS VARCHAR)
                  ELSE json_extract_string(f.source_tags, '$.height') END AS h,
             json_extract_string(f.source_tags, '$."building:levels"') AS lv
      FROM read_parquet(?) f
      WHERE f.source_height_m IS NOT NULL
         OR (f.source_tags IS NOT NULL AND (f.source_tags LIKE '%height%' OR f.source_tags LIKE '%levels%'))),
    per_candidate AS (
      SELECT m.candidate_id, list(s.h ORDER BY s.footprint_id) FILTER (WHERE s.h IS NOT NULL) AS h_stated,
             list(s.lv ORDER BY s.footprint_id) FILTER (WHERE s.lv IS NOT NULL) AS lv_stated
      FROM read_parquet(?) m JOIN stated s USING (footprint_id)
      GROUP BY m.candidate_id)
    SELECT p.tile_no, c.candidate_id, ST_AsWKB(c.geometry) AS wkb, c.centroid_lon, c.centroid_lat,
           c.representative_footprint_id AS canonical_footprint_id,
           c.representative_source_key AS canonical_source, CAST(c.n_sources AS INTEGER) AS n_sources,
           -- M4 candidate_status / review_required -> the evidence wording shown in 3D (never a confidence score)
           CASE WHEN c.candidate_status = 'ambiguous' THEN 'ambiguous_location_awaiting_verification'
                WHEN c.review_required THEN 'under_review'
                WHEN c.n_sources > 1 THEN 'matched_across_sources'
                ELSE 'single_source_record' END AS evidence_status,
           coalesce(h.h_stated, []) AS h_stated, coalesce(h.lv_stated, []) AS lv_stated
    FROM m6_plan p JOIN read_parquet(?) c USING (candidate_id)
    LEFT JOIN per_candidate h USING (candidate_id)
    ORDER BY p.tile_no, c.candidate_id"""
_COUNT_SQL = "SELECT count(*) FROM read_parquet(?)"
STAGED_COLUMNS = ("tile_no", "candidate_id", "wkb", "centroid_lon", "centroid_lat", "canonical_footprint_id",
                  "canonical_source", "n_sources", "evidence_status", "h_stated", "lv_stated")
_READ_STAGED_SQL = """
    SELECT tile_no, candidate_id, wkb, centroid_lon, centroid_lat, canonical_footprint_id, canonical_source, n_sources,
           evidence_status, h_stated, lv_stated
    FROM read_parquet(?) WHERE tile_no BETWEEN ? AND ? AND tile_no IN (SELECT unnest(?))
    ORDER BY tile_no, candidate_id"""


def _register_boxes(con, bboxes) -> None:
    import pyarrow as pa
    boxes = [tuple(float(v) for v in b) for b in (bboxes or _WORLD)]
    con.register("m6_boxes", pa.table({k: pa.array([b[i] for b in boxes], pa.float64())
                                       for i, k in enumerate(("w", "s", "e", "n"))}))


def county_index(con, run: Run, county: str, bboxes=None) -> dict:
    """Light per-candidate arrays for planning, ordered by candidate id: ids, centroid lon/lat, area."""
    src = str(candidates_path(run, county))
    bad = con.execute(_CONTRACT_SQL, [GEOMETRY_BASIS, run.processing_run_id, county, src]).fetchone()
    if any(bad[:5]):
        raise Tiles3DError(f"{county}: the inventory violates the M6 input contract (unexpected geometry_basis: "
                           f"{bad[0]}, foreign run id: {bad[1]}, duplicate candidate ids: {bad[2]}, other county: "
                           f"{bad[3]}, null geometry/centroid: {bad[4]})")
    _register_boxes(con, bboxes)
    try:
        cols = con.execute(_INDEX_SQL, [src]).fetchnumpy()
    finally:
        con.unregister("m6_boxes")
    return {"ids": cols["candidate_id"], "lon": cols["centroid_lon"], "lat": cols["centroid_lat"],
            "area": cols["area"], "county_candidates": int(bad[5])}


def candidate_refs(con, run: Run, county: str, bboxes=None) -> dict:
    """candidate id -> (representative footprint id, representative source) of the run's candidates in the boxes."""
    _register_boxes(con, bboxes)
    try:
        rows = con.execute(_REFS_SQL, [str(candidates_path(run, county))]).fetchall()
    finally:
        con.unregister("m6_boxes")
    return {r[0]: (r[1], r[2]) for r in rows}


def stage(con, run: Run, county: str, ids, tile_nos, out_path: Path) -> int:
    """Write the rows of the given candidates, with their tile number, the drawn geometry (WKB) and the height
    statements of their member footprints, ordered by tile — the only intermediate file of a build."""
    import pyarrow as pa
    con.register("m6_plan", pa.table({"candidate_id": pa.array(list(ids), pa.string()),
                                      "tile_no": pa.array(list(tile_nos), pa.int32())}))
    members = run.directory / "inventory" / "candidate_members" / f"county={county}.parquet"
    footprints = run.directory / "inventory" / "source_footprints" / "source=*" / f"county={county}.parquet"
    tmp = out_path.with_name(out_path.name + ".tmp")
    try:
        con.sql(_STAGE_SQL, params=[str(footprints), str(members), str(candidates_path(run, county))]).write_parquet(
            str(tmp), compression="zstd", row_group_size=20000)
        n = con.execute(_COUNT_SQL, [str(tmp)]).fetchone()[0]
        if n != len(ids):
            raise Tiles3DError(f"{county}: staged {n} rows for {len(ids)} planned candidates")
        os.replace(tmp, out_path)
    finally:
        con.unregister("m6_plan")
        if tmp.exists():
            tmp.unlink()
    return int(n)


def read_staged(staged: Path, tile_nos) -> dict:
    """Rows of the given tiles from a staged file -> {tile_no: [row tuples in STAGED_COLUMNS order]}."""
    con = duckdb.connect(":memory:")
    try:
        con.execute("SET threads=1")
        nos = sorted(int(t) for t in tile_nos)
        rows = con.execute(_READ_STAGED_SQL, [str(staged), nos[0], nos[-1], nos]).fetchall()
    finally:
        con.close()
    out: dict = {t: [] for t in nos}
    for row in rows:
        out[row[0]].append(row)
    return out
