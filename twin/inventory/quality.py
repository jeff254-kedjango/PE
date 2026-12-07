"""05 §6.1 building-footprint quality assessment against an independent reference sample, and the
sample design that reviewers work from.

The metric code is complete and is exercised with artificial fixtures. Whether the inventory meets
the provisional targets is an empirical question that only a genuine reference dataset can answer:

  no reference dataset                → every target NOT_VERIFIED
  dataset violates the input contract → BLOCKED (nothing is calculated from unusable evidence)
  artificial_test_fixture             → values are calculated (to test the calculation) and every
                                        acceptance status stays NOT_VERIFIED
  independent_reference, too small    → values reported, status NOT_VERIFIED (insufficient sample)
  independent_reference, sufficient   → PASS / FAIL per target

Input contract `pe-m4-reference-sample/1` (specified here; the planned 10-m4-building-inventory.md was never written):
a directory with reference-manifest.json, cells.csv and buildings.geojson.
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import math
from pathlib import Path

from . import ASSESSMENT_SCHEMA, REFERENCE_CONTRACT, assignment
from .config import COUNTIES, METRIC_CRS, STORAGE_CRS, Params
from .engine import InventoryError, connect, rows, sha256_file, sha256_json, sql_str, write_json
from .ingest import normalise_sql

STRATA = ("urban", "peri_urban", "rural")
EVIDENCE_CLASSES = ("independent_reference", "artificial_test_fixture")
MATCH_IOU = 0.5                 # 05 §6.1: match = IoU ≥ 0.5
MERGE_COVER_FRACTION = 0.5      # PROPOSED: a candidate 'covers' a reference building when it contains ≥ 50 % of it
MIN_PER_COUNTY, MIN_TOTAL, MIN_PER_STRATUM = 300, 900, 75   # 05 §6.1 reference sample

# metric → (direction, {stratum: threshold}); a stratum without an entry has NO approved target.
TARGETS = {
    "precision": (">=", {"urban": 0.90, "peri_urban": 0.85, "rural": 0.85}),
    "recall": (">=", {"urban": 0.85, "rural": 0.75}),          # 05 §6.1 sets no peri-urban recall target
    "duplicate_rate": ("<=", {"*": 0.01}),
    "centroid_offset_median_m": ("<=", {"*": 2.0}),
    "centroid_offset_p90_m": ("<=", {"*": 5.0}),
    "iou_median": (">=", {"*": 0.60}),
    "merge_error_rate": ("<=", {"urban": 0.03}),
}
DEFINITIONS = {
    "precision": "candidates in sampled cells that are matched ONE-TO-ONE to a reference building (match = IoU ≥ 0.5; "
                 "see matching_strategy) ÷ all candidates in sampled cells",
    "recall": "reference buildings in sampled cells matched one-to-one to a candidate ÷ all reference buildings in sampled cells",
    "false_positive_rate": "1 − precision",
    "duplicate_rate": "pairs of candidates with IoU ≥ 0.5 between them that represent ONE structure — i.e. both have IoU ≥ 0.5 "
                      "with the SAME reference building — at least one in a sampled cell ÷ candidates in sampled cells. "
                      "Overlap between candidates alone never makes a duplicate: overlapping candidates associated with "
                      "different reference buildings, or with none, are not counted (the latter are reported as "
                      "overlapping_pairs_without_shared_reference)",
    "centroid_offset_median_m": "median (conventional: the mean of the two middle values for an even count) of the centroid "
                                "distances (m, EPSG:32737) of the one-to-one matched pairs whose reference is in a sampled cell",
    "centroid_offset_p90_m": "P90 (nearest rank: the ⌈0.9·n⌉-th smallest value) of the same distances",
    "iou_median": "median (conventional, as above) IoU of the same matched pairs",
    "merge_error_rate": f"candidates in sampled cells containing ≥ {MERGE_COVER_FRACTION:.0%} of each of ≥ 2 reference "
                        "buildings ÷ candidates in sampled cells",
}
MATCHING_STRATEGY = {
    "id": assignment.STRATEGY_ID,
    "eligible_pairs": "every candidate–reference pair with IoU ≥ 0.5 (05 §6.1), over all loaded candidates (sampled cells and "
                      "their H3 ring-2 neighbourhood) and all reference buildings. Eligibility is a property of a pair; it is "
                      "not a match",
    "assignment": "exact one-to-one assignment on the bipartite graph of eligible pairs (twin/inventory/assignment.py): "
                  "minimum-cost maximum-flow by successive shortest augmenting paths, per connected component, on sparse "
                  "adjacency lists. No candidate and no reference is matched more than once",
    "objectives_in_order": [
        "1. maximum cardinality: the largest possible number of one-to-one matches",
        "2. maximum total IoU among the maximum-cardinality assignments",
        "3. minimum total centroid distance among those",
        "4. identifiers among those: candidates in ascending candidate_id (string order); the assignment that gives the "
        "first candidate at which two tied assignments differ the lower reference_building_id wins, and being matched "
        "beats being unmatched",
    ],
    "numeric_policy": f"objectives 2 and 3 are integer sums: IoU in units of {assignment.IOU_QUANTUM:g}, centroid distance in "
                      f"units of {assignment.DISTANCE_QUANTUM_M:g} m (round-half-even of the stored double). Totals tie exactly "
                      "when the integer sums are equal — no other tolerance — and all solver arithmetic is exact integer "
                      "arithmetic, so the selected assignment is unique and independent of input order. Reported IoU and "
                      "distances of selected pairs are the unquantised values",
    "supersedes": "R1 greedy assignment (IoU descending, distance ascending, ids): deterministic but not maximum-cardinality "
                  "— it could leave a candidate and a reference unmatched although an assignment matching both existed. "
                  "matching_summary.greedy_r1_selected_pairs reports what it would have selected on the same pairs",
    "attribution": "a candidate counts in the cell that holds its centroid, a reference building in the cell that holds its "
                   "centroid; pairs whose ends lie outside the sampled cells still take part in the assignment, so a "
                   "neighbouring candidate can be the better match for a reference near a cell edge",
    "not_identity": "the assignment is an assessment device only: it never merges, deletes, regroups or identifies an "
                    "inventory candidate, and duplicate evidence (candidate–candidate IoU ≥ 0.5 AND a common eligible "
                    "reference building) is computed from eligibility, never from the selected assignment",
}
THRESHOLD_STATUS = "PROVISIONAL (05 §6: confirmed or revised once the first representative reference sample exists)"


def wilson(k: int, n: int, z: float = 1.959964) -> list | None:
    if n == 0:
        return None
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(max(0.0, c - h), 6), round(min(1.0, c + h), 6)]


def nearest_rank(values: list[float], q: float) -> float | None:
    if not values:
        return None
    v = sorted(values)
    return v[max(1, math.ceil(q * len(v))) - 1]


def median(values: list[float]) -> float | None:
    """Conventional median: the middle value, or the mean of the two middle values for an even count."""
    if not values:
        return None
    v, n = sorted(values), len(values)
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2


def greedy_one_to_one(pairs: list[tuple]) -> list[tuple]:
    """SUPERSEDED R1 assignment, kept unchanged for comparison (matching_summary, dev/bench/m4_matching_bench.py):
    eligible pairs in the order IoU ↓ (rounded 1e-9), centroid distance ↑ (rounded 1e-6 m), reference id ↑,
    candidate id ↑, a pair accepted only when neither end is used. Deterministic, NOT maximum-cardinality."""
    used_c, used_r, out = set(), set(), []
    for cid, rid, iou, cd in sorted(pairs, key=lambda p: (-round(p[2], 9), round(p[3], 6), str(p[1]), str(p[0]))):
        if cid not in used_c and rid not in used_r:
            used_c.add(cid)
            used_r.add(rid)
            out.append((cid, rid, iou, cd))
    return out


def one_to_one(pairs: list[tuple]) -> list[tuple]:
    """Exact one-to-one assignment of (cid, rid, iou, cd) pairs that already satisfy IoU ≥ MATCH_IOU: maximum
    cardinality, then maximum total IoU, then minimum total centroid distance, then identifiers
    (MATCHING_STRATEGY; assignment.solve). Returns the selected pairs ordered by candidate id, reference id."""
    return assignment.max_cardinality_matching(pairs)


def insert_rows(con, table: str, columns: dict, rows: list) -> None:
    """Append `rows` (sequences in the order of `columns`: name → 'VARCHAR' | 'DOUBLE') to an existing table in ONE
    statement, through an Arrow table. A parameterised INSERT per row (executemany) costs about a millisecond a
    row in DuckDB — seconds for a minimum reference sample, minutes for a large one; this is the same data, bulk."""
    if not rows:
        return
    import pyarrow as pa
    kinds = {"VARCHAR": pa.string(), "DOUBLE": pa.float64()}
    batch = pa.table({name: pa.array([r[k] for r in rows], type=kinds[kind]) for k, (name, kind) in enumerate(columns.items())})
    con.register("pe_m4_insert_rows", batch)
    try:
        con.execute(f"INSERT INTO {table} ({', '.join(columns)}) SELECT {', '.join(columns)} FROM pe_m4_insert_rows")  # nosec B608  # table and column names are literals at both call sites in _load_and_measure ('cell', 'm11'); the rows travel as a registered Arrow table
    finally:
        con.unregister("pe_m4_insert_rows")


# ------------------------------------------------------------------------------------------------
# contract
# ------------------------------------------------------------------------------------------------
def read_reference(ref_dir: Path) -> tuple[dict, list[str]]:
    """Parse and validate the manifest. Returns (manifest, problems); problems → BLOCKED."""
    problems: list[str] = []
    mpath = ref_dir / "reference-manifest.json"
    if not mpath.is_file():
        return {}, [f"{mpath} not found"]
    try:
        man = json.loads(mpath.read_text())
    except json.JSONDecodeError as exc:
        return {}, [f"{mpath} is not valid JSON: {exc}"]
    if man.get("contract") != REFERENCE_CONTRACT:
        problems.append(f"contract is {man.get('contract')!r}, this assessor implements {REFERENCE_CONTRACT!r}")
    if man.get("evidence_class") not in EVIDENCE_CLASSES:
        problems.append(f"evidence_class must be one of {EVIDENCE_CLASSES}, got {man.get('evidence_class')!r}")
    if not man.get("dataset_id"):
        problems.append("dataset_id is missing")
    for name in ("cells", "buildings"):
        f = (man.get("files") or {}).get(name) or {}
        p = ref_dir / str(f.get("path", ""))
        if not f.get("path") or not p.is_file():
            problems.append(f"files.{name}.path is missing or not a file")
        elif not f.get("sha256"):
            problems.append(f"files.{name}.sha256 is missing")
        elif sha256_file(p) != f["sha256"]:
            problems.append(f"files.{name}: SHA-256 differs from the manifest (the evidence changed after it was recorded)")
    if man.get("evidence_class") == "independent_reference":
        src, proto, appr = man.get("reference_source") or {}, man.get("review_protocol") or {}, man.get("approval") or {}
        if not src.get("kind") or not src.get("description"):
            problems.append("reference_source.kind / description are required for independent evidence")
        if src.get("independent_of_inventory_sources") is not True:
            problems.append("reference_source.independent_of_inventory_sources must be true: evidence derived from an "
                            "inventory source cannot measure that inventory")
        if src.get("newer_than_inventory_sources") is not True:
            problems.append("reference_source.newer_than_inventory_sources must be true (05 §6.1)")
        if not src.get("observed_from") or not src.get("observed_to"):
            problems.append("reference_source.observed_from / observed_to are required")
        if int(proto.get("independent_reviewers_per_cell") or 0) < 2:
            problems.append("review_protocol.independent_reviewers_per_cell must be ≥ 2 (05 §6.1)")
        if not proto.get("disagreement_resolution"):
            problems.append("review_protocol.disagreement_resolution is required (05 §6.1: third reviewer)")
        if not appr.get("approved_by") or not appr.get("approved_utc"):
            problems.append("approval.approved_by / approved_utc are required: unreviewed evidence is not accepted")
    return man, problems


CELL_COLUMNS = ("h3_r9", "county", "stratum", "review_status", "reviewer_a", "reviewer_b", "disagreements", "adjudicator")


def load_frame(frame_rows: list[dict]) -> dict:
    """h3_r9 → [{'county', 'stratum', 'eligible'}] from the run's sampling frame. A cell can appear once per
    county; 'eligible' = its centre lies in that county's baseline polygon (the cells the sample design draws)."""
    frame: dict = {}
    for r in frame_rows:
        frame.setdefault(r["h3_r9"], []).append({"county": r["county_key"], "stratum": r["stratum_provisional"],
                                                 "eligible": bool(r["centre_in_baseline"])})
    return frame


def read_cells(path: Path, frame: dict | None) -> tuple[list[dict], list[dict], list[str]]:
    """(usable cells, unusable cells with reason, contract problems).

    Frame validation (`frame` from load_frame): a cell unknown to the frame, or in the frame but not eligible
    for sampling, is unusable (reported, never measured). A cell the frame knows whose declared county or
    stratum differs from the frame's is a CONTRACT PROBLEM (→ BLOCKED): mislabelled evidence is neither
    accepted nor silently re-labelled."""
    problems, usable, unusable, seen = [], [], [], set()
    with open(path, newline="") as fh:
        rd = csv.DictReader(fh)
        missing = [c for c in CELL_COLUMNS if c not in (rd.fieldnames or [])]
        if missing:
            return [], [], [f"cells file lacks columns {missing}"]
        for i, r in enumerate(rd, start=2):
            cell, county, stratum = r["h3_r9"].strip().lower(), r["county"].strip().lower(), r["stratum"].strip().lower()
            if cell in seen:
                problems.append(f"cells line {i}: duplicate cell {cell}")
                continue
            seen.add(cell)
            if county not in COUNTIES:
                problems.append(f"cells line {i}: unknown county {county!r}")
                continue
            if stratum not in STRATA:
                problems.append(f"cells line {i}: unknown stratum {stratum!r} (expected {STRATA})")
                continue
            row = {"h3_r9": cell, "county": county, "stratum": stratum}
            entries = (frame or {}).get(cell, [])
            entry = next((e for e in entries if e["county"] == county), None)
            if frame is not None and entries and entry is None:
                problems.append(f"cells line {i}: cell {cell} is declared in county {county!r} but the run's sampling frame "
                                f"places it in {sorted(e['county'] for e in entries)} — county mismatch")
                continue
            if entry is not None and entry["stratum"] != stratum:
                problems.append(f"cells line {i}: cell {cell} is declared stratum {stratum!r} but the run's sampling frame "
                                f"classifies it {entry['stratum']!r} — stratum mismatch")
                continue
            why = None
            if r["review_status"].strip().lower() != "complete":
                why = f"review_status is {r['review_status']!r}, not 'complete'"
            elif not r["reviewer_a"].strip() or not r["reviewer_b"].strip() or r["reviewer_a"].strip() == r["reviewer_b"].strip():
                why = "two distinct reviewers are required"
            elif (r["disagreements"].strip() or "0") != "0" and not r["adjudicator"].strip():
                why = "disagreements recorded but no adjudicator"
            elif r["adjudicator"].strip() and r["adjudicator"].strip() in (r["reviewer_a"].strip(), r["reviewer_b"].strip()):
                why = "the adjudicator must be a third person"
            elif frame is not None and entry is None:
                why = "cell is not in the run's H3 res-9 sampling frame for this county"
            elif frame is not None and not entry["eligible"]:
                why = ("cell is in the run's frame but not eligible for sampling: its centre lies outside the baseline "
                       "county polygon")
            (unusable.append({**row, "reason": why}) if why else usable.append(row))
    return usable, unusable, problems


# ------------------------------------------------------------------------------------------------
# assessment
# ------------------------------------------------------------------------------------------------
def assess(run_dir: Path, ref_dir: Path | None, out_root: Path | None = None, memory_limit: str = "2GB", threads: int = 4) -> Path:
    from .pipeline import load_run
    run = load_run(run_dir)
    stamp = dt.datetime.now(dt.timezone.utc)
    ref_id = sha256_file(ref_dir / "reference-manifest.json")[:12] if ref_dir and (ref_dir / "reference-manifest.json").is_file() \
        else "no-reference"
    out = (out_root or run_dir / "quality") / f"m4qa-{ref_id}-{stamp.strftime('%Y%m%dT%H%M%SZ')}"
    if out.exists():
        raise InventoryError(f"{out} already exists — refusing to overwrite an earlier assessment")
    out.mkdir(parents=True)
    report = {"schema": ASSESSMENT_SCHEMA, "assessed_utc": stamp.strftime("%Y-%m-%dT%H:%M:%SZ"),
              "inventory": {"run_dir": str(run_dir), "processing_run_id": run["processing_run_id"],
                            "execution_id": run["execution_id"], "pipeline_version": run["pipeline_version"]},
              "specification": "docs/insar-city-digital-twin/05-performance-and-quality-specification.md §6.1",
              "threshold_status": THRESHOLD_STATUS, "definitions": DEFINITIONS, "matching_strategy": MATCHING_STRATEGY,
              "statistics": {"median": "conventional median (mean of the two middle values for an even count)",
                             "p90": "nearest rank (05 §6: percentiles are nearest-rank)"},
              "targets": {m: {"direction": d, "thresholds": t} for m, (d, t) in TARGETS.items()},
              "no_target": ["recall for peri_urban (05 §6.1 sets none)", "merge_error_rate outside urban",
                            "precision and recall of unstratified totals"],
              "sample_requirements": {"per_county": MIN_PER_COUNTY, "total": MIN_TOTAL, "per_stratum_where_it_exists": MIN_PER_STRATUM,
                                      "unit": "independently reviewed reference buildings"},
              "reference": None, "evidence_class": None, "problems": [], "coverage": None, "results": [], "decision": None}
    con = connect(":memory:", out / ".tmp", memory_limit, threads)
    try:
        frame_rows = rows(con, f"SELECT county_key, h3_r9, stratum_provisional, centre_in_baseline "
                               f"FROM read_parquet({sql_str(run_dir / 'reference/h3_r9_frame.parquet')})")  # nosec B608  # only the frame parquet path under the run directory is interpolated, quoted by sql_str
        frame = load_frame(frame_rows)
        strata_exist = sorted({(r["county_key"], r["stratum_provisional"]) for r in frame_rows})
        if ref_dir is None:
            report["decision"] = {"status": "NOT_VERIFIED",
                                  "reason": "no independent reference dataset was supplied: none of the 05 §6.1 measurements "
                                            "can be calculated. Source-to-source agreement (reports/matching-diagnostics.json) "
                                            "is not a substitute"}
            report["coverage"] = _coverage({}, strata_exist, None)
            report["results"] = _not_verified_rows(strata_exist, "no independent reference dataset")
        else:
            man, problems = read_reference(ref_dir)
            report["reference"] = {"dir": str(ref_dir), "manifest_sha256": sha256_file(ref_dir / "reference-manifest.json")
                                   if (ref_dir / "reference-manifest.json").is_file() else None,
                                   "dataset_id": man.get("dataset_id"), "manifest": man}
            report["evidence_class"] = man.get("evidence_class")
            usable = unusable = []
            if not problems:
                usable, unusable, problems = read_cells(ref_dir / man["files"]["cells"]["path"], frame)
            if not problems and not usable:
                problems = ["no usable (completely reviewed) cell in the reference dataset"]
            if not problems:
                problems = _load_and_measure(con, run_dir, ref_dir / man["files"]["buildings"]["path"], usable, report)
            report["problems"] = problems
            report["unusable_cells"] = unusable
            if problems:
                report["decision"] = {"status": "BLOCKED", "reason": "the reference dataset does not satisfy the input contract; "
                                                                     "nothing was accepted from it", "problems": problems}
                report["results"] = _not_verified_rows(strata_exist, "reference dataset BLOCKED", status="BLOCKED")
                report["coverage"] = _coverage({}, strata_exist, None)
            else:
                _decide(report, strata_exist)
    finally:
        con.close()
        import shutil
        shutil.rmtree(out / ".tmp", ignore_errors=True)
    write_json(out / "quality-assessment.json", report)
    (out / "quality-assessment.md").write_text(_markdown(report))
    return out


def _load_and_measure(con, run_dir: Path, buildings: Path, cells: list[dict], report: dict) -> list[str]:
    p = Params()
    con.execute("CREATE TABLE cell (h3_r9 VARCHAR, county VARCHAR, stratum VARCHAR)")
    insert_rows(con, "cell", {"h3_r9": "VARCHAR", "county": "VARCHAR", "stratum": "VARCHAR"},
                [(c["h3_r9"], c["county"], c["stratum"]) for c in cells])
    try:
        con.execute(f"CREATE TABLE ref_raw AS SELECT * EXCLUDE (geom), geom::GEOMETRY AS g0 FROM ST_Read({sql_str(buildings)})")  # nosec B608  # only the reference buildings file path is interpolated, quoted by sql_str
    except Exception as exc:   # a file GDAL cannot read is a contract violation, reported — not a crash
        return [f"buildings file unreadable: {exc}"]
    cols = {r[0] for r in con.execute("DESCRIBE ref_raw").fetchall()}
    missing = [c for c in ("reference_building_id", "h3_r9") if c not in cols]
    if missing:
        return [f"buildings features lack properties {missing}"]
    con.execute(f"""
        CREATE TABLE ref AS
        SELECT reference_building_id::VARCHAR AS rid, lower(h3_r9::VARCHAR) AS declared_cell,
               ST_Transform(g, '{STORAGE_CRS}', '{METRIC_CRS}', always_xy := true) AS g,
               h3_h3_to_string(h3_latlng_to_cell(ST_Y(ST_Centroid(g)), ST_X(ST_Centroid(g)), {p.h3_coverage_res})) AS cell
        FROM (SELECT *, {normalise_sql('g1', p.coord_grid_deg)} FROM (SELECT *, ST_Force2D(g0) AS g1 FROM ref_raw))
        WHERE g IS NOT NULL AND NOT ST_IsEmpty(g)""")  # nosec B608  # CRS codes are config constants; h3_coverage_res and coord_grid_deg come from the Params() defaults instantiated in this function
    n_raw, n_ok, n_ids = con.execute("SELECT (SELECT count(*) FROM ref_raw), count(*), count(DISTINCT rid) FROM ref").fetchone()
    problems = []
    if n_ok != n_raw:
        problems.append(f"{n_raw - n_ok} reference buildings have no usable polygon geometry")
    if n_ids != n_ok:
        problems.append("reference_building_id is not unique")
    if problems:
        return problems
    counties = ", ".join(sql_str(c) for c in sorted({c["county"] for c in cells}))
    files = [str(run_dir / f"inventory/building_candidates/county={c}.parquet") for c in sorted({c["county"] for c in cells})]
    con.execute(f"""
        CREATE TABLE cand AS
        SELECT candidate_id AS cid, h3_r9 AS cell, ST_Transform(geometry::GEOMETRY, '{STORAGE_CRS}', '{METRIC_CRS}', always_xy := true) AS g
        FROM read_parquet([{', '.join(sql_str(f) for f in files)}])
        WHERE county_key IN ({counties}) AND h3_string_to_h3(h3_r9) IN (
            SELECT unnest(h3_grid_disk(h3_string_to_h3(h3_r9), 2)) FROM cell)""")  # nosec B608  # candidate file paths and county keys (checked against config.COUNTIES by read_cells) are quoted by sql_str; CRS codes are config constants
    con.execute("""CREATE TABLE cr AS
                   SELECT c.cid, r.rid, ST_Area(ST_Intersection(c.g, r.g)) AS inter, ST_Area(c.g) AS ca, ST_Area(r.g) AS ra,
                          ST_Distance(ST_Centroid(c.g), ST_Centroid(r.g)) AS cd
                   FROM cand c JOIN ref r ON ST_Intersects(c.g, r.g)""")
    con.execute("CREATE TABLE crm AS SELECT *, inter / (ca + ra - inter) AS iou, inter / ra AS ref_cover FROM cr WHERE inter > 0")
    con.execute("""CREATE TABLE cc AS
                   SELECT a.cid AS a, b.cid AS b, ST_Area(ST_Intersection(a.g, b.g)) AS inter, ST_Area(a.g) AS aa, ST_Area(b.g) AS ba
                   FROM cand a JOIN cand b ON ST_Intersects(a.g, b.g)""")
    # one-to-one assignment (MATCHING_STRATEGY), computed once over every eligible pair
    eligible = con.execute(f"SELECT cid, rid, iou, cd FROM crm WHERE iou >= {MATCH_IOU}").fetchall()  # nosec B608  # only the module constant MATCH_IOU is interpolated
    m11, matching_summary = assignment.solve(eligible)
    matching_summary["greedy_r1_selected_pairs"] = len(greedy_one_to_one(eligible))
    matching_summary["additional_pairs_over_greedy_r1"] = len(m11) - matching_summary["greedy_r1_selected_pairs"]
    matching_summary["scope"] = ("the whole assignment graph: every loaded candidate (sampled cells and their H3 ring-2 "
                                 "neighbourhood) and every reference building, not only the sampled cells")
    report["matching_summary"] = matching_summary
    con.execute("CREATE TABLE m11 (cid VARCHAR, rid VARCHAR, iou DOUBLE, cd DOUBLE)")
    insert_rows(con, "m11", {"cid": "VARCHAR", "rid": "VARCHAR", "iou": "DOUBLE", "cd": "DOUBLE"}, m11)
    report["one_to_one_matches"] = [{"reference_building_id": r, "candidate_id": c, "iou": i, "centroid_distance_m": d}
                                    for c, r, i, d in sorted(m11, key=lambda p: (str(p[1]), str(p[0])))]
    # candidate pairs with IoU ≥ 0.5 between them, counted once (lower id, or the in-cell end), split by
    # whether a common reference building (IoU ≥ 0.5 with both) supports 'one structure'
    con.execute(f"""
        CREATE TABLE cpair AS
        SELECT cc.a, cc.b,
               EXISTS (SELECT 1 FROM crm x JOIN crm y ON y.rid = x.rid
                       WHERE x.cid = cc.a AND y.cid = cc.b AND x.iou >= {MATCH_IOU} AND y.iou >= {MATCH_IOU}) AS same_reference
        FROM cc
        WHERE cc.a <> cc.b AND cc.inter / (cc.aa + cc.ba - cc.inter) >= {MATCH_IOU}
          AND (cc.a < cc.b OR cc.b NOT IN (SELECT cid FROM cand JOIN cell ON cell.h3_r9 = cand.cell))""")  # nosec B608  # only the module constant MATCH_IOU is interpolated
    # per-candidate and per-reference facts, each attributed to its sampled cell
    con.execute(f"""
        CREATE TABLE cand_fact AS
        SELECT c.cid, s.county, s.stratum,
               c.cid IN (SELECT cid FROM m11) AS matched,
               coalesce((SELECT max(iou) FROM crm m WHERE m.cid = c.cid), 0) >= {MATCH_IOU} AS match_eligible,
               (SELECT count(*) FROM crm m WHERE m.cid = c.cid AND m.ref_cover >= {MERGE_COVER_FRACTION}) >= 2 AS merge_error,
               (SELECT count(*) FROM cpair p WHERE p.a = c.cid AND p.same_reference) AS dup_pairs,
               (SELECT count(*) FROM cpair p WHERE p.a = c.cid AND NOT p.same_reference) AS overlap_pairs_unsupported
        FROM cand c JOIN cell s ON s.h3_r9 = c.cell""")  # nosec B608  # only the module constants MATCH_IOU and MERGE_COVER_FRACTION are interpolated
    con.execute(f"""
        CREATE TABLE ref_fact AS
        SELECT r.rid, s.county, s.stratum, b.cid, b.iou, b.cd, b.cid IS NOT NULL AS matched,
               (SELECT count(*) FROM crm m WHERE m.rid = r.rid AND m.iou >= {MATCH_IOU}) AS eligible_candidates
        FROM ref r JOIN cell s ON s.h3_r9 = r.cell
        LEFT JOIN m11 b ON b.rid = r.rid""")  # nosec B608  # only the module constant MATCH_IOU is interpolated
    outside = con.execute("SELECT count(*) FROM ref r ANTI JOIN cell s ON s.h3_r9 = r.cell").fetchone()[0]
    mismatch = con.execute("SELECT count(*) FROM ref WHERE declared_cell <> cell").fetchone()[0]
    report["reference"]["buildings"] = {"features": n_raw, "centroid_in_a_usable_sampled_cell": n_ok - outside,
                                        "context_only_centroid_outside_sampled_cells": outside,
                                        "declared_cell_differs_from_centroid_cell": mismatch}

    groups = [("county, stratum", "county", "stratum"), ("county, 'all'", "county", "'all'"),
              ("'all', stratum", "'all'", "stratum"), ("'all', 'all'", "'all'", "'all'")]
    results = []
    for _, cexpr, sexpr in groups:
        cf = {(r["c"], r["s"]): r for r in rows(con, f"""
            SELECT {cexpr} AS c, {sexpr} AS s, count(*) AS n_cand, count(*) FILTER (WHERE matched) AS cand_matched,
                   count(*) FILTER (WHERE match_eligible) AS cand_match_eligible,
                   count(*) FILTER (WHERE merge_error) AS merge_errors, sum(dup_pairs) AS dup_pairs,
                   sum(overlap_pairs_unsupported) AS overlap_unsupported
            FROM cand_fact GROUP BY ALL""")}  # nosec B608  # cexpr/sexpr are the literal column expressions of the `groups` list defined just above
        rf = {(r["c"], r["s"]): r for r in rows(con, f"""
            SELECT {cexpr} AS c, {sexpr} AS s, count(*) AS n_ref, count(*) FILTER (WHERE matched) AS ref_matched,
                   count(*) FILTER (WHERE eligible_candidates > 1) AS ref_contested,
                   list(cd ORDER BY rid) FILTER (WHERE matched) AS offsets, list(iou ORDER BY rid) FILTER (WHERE matched) AS ious
            FROM ref_fact GROUP BY ALL""")}  # nosec B608  # cexpr/sexpr are the literal column expressions of the `groups` list defined just above
        nc = {(r["c"], r["s"]): r["n"] for r in rows(con, f"SELECT {cexpr} AS c, {sexpr} AS s, count(*) AS n FROM cell GROUP BY ALL")}  # nosec B608  # cexpr/sexpr are the literal column expressions of the `groups` list defined just above
        for key in sorted(set(cf) | set(rf) | set(nc)):
            c, r = cf.get(key, {}), rf.get(key, {})
            n_cand, n_ref = int(c.get("n_cand") or 0), int(r.get("n_ref") or 0)
            tp_c, tp_r = int(c.get("cand_matched") or 0), int(r.get("ref_matched") or 0)
            offs, ious = list(r.get("offsets") or []), list(r.get("ious") or [])
            results.append({
                "county": key[0], "stratum": key[1], "sampled_cells": nc.get(key, 0),
                "reference_buildings": n_ref, "candidates_in_sampled_cells": n_cand, "matched_pairs": len(offs),
                "values": {
                    "precision": tp_c / n_cand if n_cand else None,
                    "recall": tp_r / n_ref if n_ref else None,
                    "false_positive_rate": 1 - tp_c / n_cand if n_cand else None,
                    "duplicate_rate": int(c.get("dup_pairs") or 0) / n_cand if n_cand else None,
                    "centroid_offset_median_m": median(offs),
                    "centroid_offset_p90_m": nearest_rank(offs, 0.9),
                    "iou_median": median(ious),
                    "merge_error_rate": int(c.get("merge_errors") or 0) / n_cand if n_cand else None},
                "counts": {"candidates_matched": tp_c, "reference_matched": tp_r, "duplicate_pairs": int(c.get("dup_pairs") or 0),
                           "merge_error_candidates": int(c.get("merge_errors") or 0),
                           "candidates_match_eligible": int(c.get("cand_match_eligible") or 0),
                           "candidates_eligible_but_not_assigned": int(c.get("cand_match_eligible") or 0) - tp_c,
                           "references_with_several_eligible_candidates": int(r.get("ref_contested") or 0),
                           "overlapping_pairs_without_shared_reference": int(c.get("overlap_unsupported") or 0)},
                "wilson_95": {"precision": wilson(tp_c, n_cand), "recall": wilson(tp_r, n_ref)}})
    report["_measured"] = results
    return []


def _coverage(by_key: dict, strata_exist: list, total: int | None) -> dict:
    counties = {}
    for k in COUNTIES:
        n = by_key.get((k, "all"), 0)
        counties[k] = {"reference_buildings": n, "required": MIN_PER_COUNTY, "sufficient": n >= MIN_PER_COUNTY,
                       "strata": {s: {"exists_in_frame": True, "reference_buildings": by_key.get((k, s), 0),
                                      "required": MIN_PER_STRATUM, "sufficient": by_key.get((k, s), 0) >= MIN_PER_STRATUM}
                                  for (c, s) in strata_exist if c == k}}
    tot = total or 0
    missing = [f"{k}: {v['reference_buildings']} of {MIN_PER_COUNTY} reviewed buildings" for k, v in counties.items() if not v["sufficient"]]
    missing += [f"{k}/{s}: {x['reference_buildings']} of {MIN_PER_STRATUM} reviewed buildings"
                for k, v in counties.items() for s, x in v["strata"].items() if not x["sufficient"]]
    if tot < MIN_TOTAL:
        missing.append(f"total: {tot} of {MIN_TOTAL} reviewed buildings")
    return {"total_reference_buildings": tot, "total_required": MIN_TOTAL, "counties": counties,
            "stratum_existence_basis": "strata present in the run's H3 res-9 frame (PROPOSED density strata)",
            "missing_reference_coverage": missing, "complete": not missing}


def _not_verified_rows(strata_exist: list, reason: str, status: str = "NOT_VERIFIED") -> list[dict]:
    out = []
    for (county, stratum) in strata_exist + [(k, "all") for k in COUNTIES] + [("all", "all")]:
        for metric, (direction, thr) in TARGETS.items():
            t = thr.get(stratum, thr.get("*"))
            if t is None:
                continue
            out.append({"county": county, "stratum": stratum, "metric": metric, "threshold": f"{direction} {t}",
                        "value": None, "status": status, "reason": reason})
    return out


def _decide(report: dict, strata_exist: list) -> None:
    measured = report.pop("_measured")
    fixture = report["evidence_class"] == "artificial_test_fixture"
    by_key = {(m["county"], m["stratum"]): m["reference_buildings"] for m in measured}
    total = by_key.get(("all", "all"), 0)
    report["coverage"] = _coverage(by_key, strata_exist, total)
    out = []
    for m in measured:
        need = MIN_TOTAL if m["county"] == "all" and m["stratum"] == "all" else \
            MIN_PER_COUNTY if m["stratum"] == "all" else MIN_PER_STRATUM
        if m["county"] == "all" and m["stratum"] != "all":
            need = MIN_PER_STRATUM
        for metric, value in m["values"].items():
            direction, thr = TARGETS.get(metric, (None, {}))
            t = thr.get(m["stratum"], thr.get("*")) if m["stratum"] != "all" or "*" in thr else None
            row = {"county": m["county"], "stratum": m["stratum"], "metric": metric, "value": value,
                   "threshold": f"{direction} {t}" if t is not None else None,
                   "n_reference": m["reference_buildings"], "n_candidates": m["candidates_in_sampled_cells"],
                   "n_matched_pairs": m["matched_pairs"]}
            if metric in m["wilson_95"]:
                row["wilson_95"] = m["wilson_95"][metric]
            if t is None:
                row.update(status="INFORMATIONAL", reason="05 §6.1 sets no target for this metric and stratum")
            elif value is None:
                row.update(status="NOT_VERIFIED", reason="no observations: the metric cannot be calculated")
            else:
                meets = value >= t if direction == ">=" else value <= t
                row["meets_threshold"] = meets
                if fixture:
                    row.update(status="NOT_VERIFIED", reason="calculated from an ARTIFICIAL TEST FIXTURE: demonstrates the "
                                                             "calculation only, never real-world quality")
                elif m["reference_buildings"] < need:
                    row.update(status="NOT_VERIFIED", reason=f"insufficient reference sample: {m['reference_buildings']} "
                                                             f"reviewed buildings, {need} required for this scope")
                else:
                    row.update(status="PASS" if meets else "FAIL", reason="independent reference sample of sufficient size")
            out.append(row)
    report["results"] = out
    report["measured_groups"] = measured
    targeted = [r for r in out if r["status"] != "INFORMATIONAL"]
    if fixture:
        dec = {"status": "NOT_VERIFIED", "reason": "ARTIFICIAL TEST FIXTURE — the values test the metric calculations; they are "
                                                   "not evidence about any real building"}
    elif any(r["status"] == "FAIL" for r in targeted):
        dec = {"status": "FAIL", "reason": "at least one provisional target is missed on a sufficient independent sample",
               "failed": [f"{r['county']}/{r['stratum']} {r['metric']} = {r['value']:.4g} (target {r['threshold']})"
                          for r in targeted if r["status"] == "FAIL"]}
    elif not report["coverage"]["complete"] or any(r["status"] == "NOT_VERIFIED" for r in targeted):
        dec = {"status": "NOT_VERIFIED", "reason": "the reference sample does not yet cover every county and stratum at the "
                                                   "required size", "missing": report["coverage"]["missing_reference_coverage"]}
    else:
        dec = {"status": "PASS", "reason": "every provisional target is met on a sufficient independent reference sample"}
    report["decision"] = dec


def _markdown(rep: dict) -> str:
    d = rep["decision"]
    md = ["# M4 footprint quality assessment (05 §6.1)", "",
          f"Inventory run: `{rep['inventory']['execution_id']}`", f"Evidence class: **{rep['evidence_class'] or 'NONE'}**",
          f"Decision: **{d['status']}** — {d['reason']}", "", f"Thresholds: {rep['threshold_status']}", ""]
    if rep["evidence_class"] == "artificial_test_fixture":
        md += ["> ARTIFICIAL TEST FIXTURE. These numbers exercise the calculation. They say nothing about real buildings.", ""]
    for p in rep.get("problems") or []:
        md.append(f"- BLOCKED: {p}")
    cov = rep.get("coverage") or {}
    if cov.get("missing_reference_coverage"):
        md += ["", "## Missing reference coverage", ""] + [f"- {m}" for m in cov["missing_reference_coverage"]]
    ms = rep.get("matching_summary")
    if ms:
        md += ["", "## Matching", "",
               f"Strategy `{rep['matching_strategy']['id']}`: maximum cardinality, then maximum total IoU, then minimum total "
               "centroid distance, then identifiers (exact; see `matching_strategy` in the JSON report).", "",
               f"- eligible pairs (IoU ≥ {MATCH_IOU}): {ms['eligible_pairs']} in {ms['connected_components']} connected "
               f"components ({ms['contested_components']} with more than one pair)",
               f"- selected one-to-one pairs: {ms['selected_pairs']} (the superseded R1 greedy order selects "
               f"{ms['greedy_r1_selected_pairs']} on the same pairs)",
               f"- total IoU of the selection: {ms['total_iou']:.9f}; total centroid distance: "
               f"{ms['total_centroid_distance_m']:.6f} m"]
    md += ["", "## Results", "", "| county | stratum | metric | value | threshold | status | reason |", "|---|---|---|---|---|---|---|"]
    for r in rep["results"]:
        v = "—" if r.get("value") is None else f"{r['value']:.4f}"
        md.append(f"| {r['county']} | {r['stratum']} | {r['metric']} | {v} | {r.get('threshold') or '—'} | {r['status']} | {r['reason']} |")
    return "\n".join(md) + "\n"


# ------------------------------------------------------------------------------------------------
# sample design
# ------------------------------------------------------------------------------------------------
def design_sample(run_dir: Path, seed: str, out_root: Path | None = None, per_stratum_target: int = 100,
                  per_county_target: int = 360, max_cells_per_stratum: int = 600) -> Path:
    """A seeded, reproducible draw of H3 res-9 cells per county and stratum for the reviewers.

    The package given to reviewers contains cell outlines only — no inventory footprint — so the
    reference is digitised without sight of the sources it will be used to judge.
    """
    from .pipeline import load_run
    run = load_run(run_dir)
    out = (out_root or run_dir / "reference") / f"sample-design-{seed}"
    if out.exists():
        raise InventoryError(f"{out} already exists — refusing to overwrite an earlier sample design")
    out.mkdir(parents=True)
    con = connect(":memory:", out / ".tmp", "1GB", 2)
    try:
        frame = sql_str(run_dir / "reference/h3_r9_frame.parquet")
        con.execute(f"""
            CREATE TABLE draw AS
            WITH f AS (SELECT *, sha256({sql_str(seed)} || '|' || h3_r9) AS k FROM read_parquet({frame}) WHERE centre_in_baseline),
            n AS (SELECT county_key, count(DISTINCT stratum_provisional) AS n_strata FROM f GROUP BY 1),
            o AS (SELECT f.*, row_number() OVER w AS draw_order,
                         coalesce(sum(n_candidates) OVER (w ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING), 0) AS before,
                         greatest({per_stratum_target}, ceil({per_county_target} / n.n_strata)) AS target
                  FROM f JOIN n USING (county_key) WINDOW w AS (PARTITION BY f.county_key, f.stratum_provisional ORDER BY k))
            SELECT county_key, stratum_provisional, h3_r9, draw_order, n_candidates, target
            FROM o WHERE before < target AND draw_order <= {max_cells_per_stratum}""")  # nosec B608  # seed (CLI) and the frame path are quoted by sql_str; the three targets are this function's integer defaults, which the CLI does not expose
        cells = rows(con, "SELECT * FROM draw ORDER BY county_key, stratum_provisional, draw_order")
        summary = rows(con, """SELECT county_key, stratum_provisional, count(*) AS cells, sum(n_candidates) AS expected_buildings_proxy,
                                      any_value(target) AS target_buildings, sum(n_candidates) >= 75 AS proxy_reaches_75
                               FROM draw GROUP BY ALL ORDER BY 1, 2""")
        with open(out / "cells.csv", "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(CELL_COLUMNS)
            for c in cells:
                w.writerow([c["h3_r9"], c["county_key"], c["stratum_provisional"], "pending", "", "", "", ""])
        con.execute(f"""COPY (SELECT h3_r9, county_key AS county, stratum_provisional AS stratum, draw_order,
                                     ST_GeomFromText(h3_cell_to_boundary_wkt(h3_string_to_h3(h3_r9))) AS geom
                              FROM draw ORDER BY county_key, stratum_provisional, draw_order)
                        TO {sql_str(out / 'sample-cells.geojson')} WITH (FORMAT GDAL, DRIVER 'GeoJSON')""")  # nosec B608  # only the output GeoJSON path is interpolated, quoted by sql_str
    finally:
        con.close()
        import shutil
        shutil.rmtree(out / ".tmp", ignore_errors=True)
    design = {"contract": REFERENCE_CONTRACT, "seed": seed, "inventory_processing_run_id": run["processing_run_id"],
              "method": "cells of the run's H3 res-9 frame (centre inside the baseline county polygon), ordered by "
                        "sha256(seed|cell) within county × stratum, taken until the inventory's own candidate count reaches the "
                        "target — a planning proxy only; the reviewed count decides sufficiency",
              "stratification": "PROPOSED density strata from the inventory (config.Params.stratum_*); not an approved definition",
              "rule_for_reviewers": "digitise EVERY structure in each cell, including where the inventory shows none; cells "
                                    "with no candidate are part of the frame so that recall is measurable",
              "allocation": summary,
              "files": {"cells.csv": sha256_file(out / "cells.csv"), "sample-cells.geojson": sha256_file(out / "sample-cells.geojson")},
              "design_sha256": sha256_json(cells)}
    write_json(out / "sample-design.json", design)
    return out
