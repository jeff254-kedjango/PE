"""Cross-source comparison, duplicate / merge / conflict diagnostics and run-scoped candidates.

M4 does not merge anything and mints no permanent identity. It records evidence:

  match_pair     every pair of included footprints whose geometries overlap (area > 0), within and
                 across sources, with the 04 §3.3 features, a rule-based confidence and its band;
  coverage_flag  footprints that cover ≥ 2 footprints of ONE other source (a possible merged footprint,
                 or the other source over-segmenting — which of the two is not decidable here);
  candidate      connected components of 'likely_same' links: a run-scoped, reversible grouping of
                 source footprints with a representative geometry. Anything short of an unambiguous
                 one-per-source clique is labelled, never presented as a settled building.

The rule set is PROVISIONAL and uncalibrated (04 §3.3: calibration needs the M4 reference sample).
Only rule R1 is the documented baseline; R2–R5 are this implementation's PROPOSED extension so that
every overlapping pair carries an explained score instead of none.
"""
from __future__ import annotations

from .config import Params
from .engine import InventoryError, sql_str

RULES = [
    # id, confidence, description — evaluated in order, first match wins
    ("R1_iou_and_centroid", 0.90, "IoU ≥ {match_iou} AND centroid distance ≤ {match_centroid_m} m (04 §3.3 rule baseline)"),
    ("R2_iou_only", 0.70, "IoU ≥ {match_iou} but centroid distance > {match_centroid_m} m (PROPOSED)"),
    ("R3_containment", 0.50, "IoU < {match_iou} and ≥ {containment_overlap} of the smaller footprint is covered (PROPOSED)"),
    ("R4_partial_overlap", 0.30, "{partial_iou} ≤ IoU < {match_iou}, smaller footprint covered < {containment_overlap} (PROPOSED)"),
    ("R5_marginal_overlap", 0.10, "IoU < {partial_iou}, smaller footprint covered < {containment_overlap} (PROPOSED)"),
]


def ruleset(params: Params) -> dict:
    p = params.as_dict()
    return {"status": "PROVISIONAL — uncalibrated; thresholds must be calibrated against the M4 reference sample (04 §3.3)",
            "candidate_generation": "all pairs of included footprints of one county whose EPSG:32737 geometries intersect "
                                    "(R-tree spatial join) with intersection area > 0. This is a superset of the H3 res-12 "
                                    "neighbourhood + bbox-overlap generator of 04 §3.3 for every pair with IoU > 0; H3 res-12 "
                                    "cells are kept on both footprints",
            "features": ["iou", "overlap_of_smaller", "centroid_distance_m", "hausdorff_m (discrete, polygon boundary vertices)",
                         "area_ratio", "source_confidence_a/b", "height agreement: NOT AVAILABLE (no source provides heights)"],
            "rules": [{"rule": r, "confidence": c, "when": d.format(**p)} for r, c, d in RULES],
            "bands": {"likely_same": f"c ≥ {params.band_likely_same} (04 'auto-merge' band — M4 groups, never merges)",
                      "review": f"{params.band_review} ≤ c < {params.band_likely_same}",
                      "distinct": f"c < {params.band_review}"},
            "geometry_conflict": f"cross-source pair with overlap_of_smaller ≥ {params.containment_overlap} AND "
                                 f"(IoU < {params.match_iou} OR centroid distance > {params.match_centroid_m} m OR "
                                 f"Hausdorff > {params.conflict_hausdorff_m} m) (PROPOSED)",
            "likely_duplicate": f"same-source pair with IoU ≥ {params.match_iou} (05 §6.1 duplicate definition, "
                                "without the reference check that both represent one structure)",
            "suspected_shared_origin": {
                "rule": f"cross-source pair with IoU ≥ {params.shared_origin_min_iou} AND Hausdorff ≤ "
                        f"{params.shared_origin_max_hausdorff_m} m",
                "threshold_status": "PROPOSED — not approved; a diagnostic / review safeguard, not a matching or quality threshold",
                "interpretation": SHARED_ORIGIN_INTERPRETATION}}


def build_pairs(con, params: Params, counties: list[str]) -> None:
    con.execute("""
        CREATE OR REPLACE TABLE match_pair (
            pair_id VARCHAR, county_key VARCHAR, a_footprint_id VARCHAR, b_footprint_id VARCHAR,
            a_source_key VARCHAR, b_source_key VARCHAR, relation VARCHAR,
            intersection_m2 DOUBLE, iou DOUBLE, overlap_of_smaller DOUBLE, a_covered_fraction DOUBLE, b_covered_fraction DOUBLE,
            centroid_distance_m DOUBLE, hausdorff_m DOUBLE, area_ratio DOUBLE,
            a_source_confidence DOUBLE, b_source_confidence DOUBLE, height_agreement VARCHAR,
            rule VARCHAR, match_confidence DOUBLE, match_band VARCHAR,
            likely_duplicate BOOLEAN, geometry_conflict BOOLEAN)""")
    p = params
    for county in counties:
        con.execute(f"""CREATE OR REPLACE TEMP TABLE fpm AS
                        SELECT footprint_id, source_key, source_confidence, g_utm AS g, ST_Area(g_utm) AS area,
                               ST_Centroid(g_utm) AS c
                        FROM footprint WHERE status = 'included' AND county_key = {sql_str(county)}""")  # nosec B608  # county is a config.COUNTIES key (pipeline passes sorted(COUNTIES)), quoted by sql_str
        con.execute("""CREATE OR REPLACE TEMP TABLE raw_pair AS
                       SELECT a.footprint_id AS a_id, b.footprint_id AS b_id
                       FROM fpm a JOIN fpm b ON ST_Intersects(a.g, b.g)""")
        con.execute(f"""
            INSERT INTO match_pair
            WITH m AS (
                SELECT a.footprint_id AS a_id, b.footprint_id AS b_id, a.source_key AS a_src, b.source_key AS b_src,
                       a.source_confidence AS a_conf, b.source_confidence AS b_conf, a.area AS a_area, b.area AS b_area,
                       ST_Area(ST_Intersection(a.g, b.g)) AS inter, ST_Distance(a.c, b.c) AS cd, m4_hausdorff(a.g, b.g) AS hd
                FROM raw_pair r JOIN fpm a ON a.footprint_id = r.a_id JOIN fpm b ON b.footprint_id = r.b_id
                WHERE r.a_id < r.b_id),
            f AS (SELECT *, inter / (a_area + b_area - inter) AS iou, inter / least(a_area, b_area) AS ovs FROM m WHERE inter > 0),
            s AS (SELECT *, CASE WHEN iou >= {p.match_iou} AND cd <= {p.match_centroid_m} THEN 'R1_iou_and_centroid'
                                 WHEN iou >= {p.match_iou} THEN 'R2_iou_only'
                                 WHEN ovs >= {p.containment_overlap} THEN 'R3_containment'
                                 WHEN iou >= {p.partial_iou} THEN 'R4_partial_overlap'
                                 ELSE 'R5_marginal_overlap' END AS rule FROM f),
            c AS (SELECT *, CASE rule {' '.join(f"WHEN '{r}' THEN {c}" for r, c, _ in RULES)} END AS conf FROM s)
            SELECT 'm4p:' || left(sha256(a_id || '|' || b_id), 20), {sql_str(county)}, a_id, b_id, a_src, b_src,
                   CASE WHEN a_src = b_src THEN 'within_source' ELSE 'cross_source' END,
                   inter, iou, ovs, inter / a_area, inter / b_area, cd, hd, least(a_area, b_area) / greatest(a_area, b_area),
                   a_conf, b_conf, 'not_available', rule, conf,
                   CASE WHEN conf >= {p.band_likely_same} THEN 'likely_same' WHEN conf >= {p.band_review} THEN 'review'
                        ELSE 'distinct' END,
                   a_src = b_src AND iou >= {p.match_iou},
                   a_src <> b_src AND ovs >= {p.containment_overlap}
                       AND (iou < {p.match_iou} OR cd > {p.match_centroid_m} OR hd > {p.conflict_hausdorff_m})
            FROM c""")  # nosec B608  # thresholds are numeric config.Params defaults (none CLI-settable), rule ids/confidences the RULES constant; county is quoted by sql_str
        con.execute("DROP TABLE raw_pair")
        con.execute("DROP TABLE fpm")


def build_coverage_flags(con, params: Params) -> None:
    """Footprints covering ≥ 2 footprints of one other source (possible merged footprint — or its
    mirror image, the other source splitting one building; M4 flags both sides and decides neither)."""
    t = params.containment_overlap
    con.execute(f"""
        CREATE OR REPLACE TABLE coverage_flag AS
        WITH d AS (
            SELECT county_key, a_footprint_id AS big, a_source_key AS big_src, b_footprint_id AS small, b_source_key AS small_src
            FROM match_pair WHERE relation = 'cross_source' AND b_covered_fraction >= {t}
            UNION ALL
            SELECT county_key, b_footprint_id, b_source_key, a_footprint_id, a_source_key
            FROM match_pair WHERE relation = 'cross_source' AND a_covered_fraction >= {t})
        SELECT county_key, big AS footprint_id, big_src AS source_key, small_src AS other_source_key,
               count(*) AS n_covered, list(small ORDER BY small) AS covered_footprint_ids,
               'possible_merged_footprint' AS flag
        FROM d GROUP BY ALL HAVING count(*) >= 2""")  # nosec B608  # t is Params.containment_overlap, a numeric config.Params default with no CLI or file input


SHARED_ORIGIN_INTERPRETATION = (
    "geometric near-identity between footprints of two DIFFERENT sources. It is a review signal only: it does not prove "
    "copying, derivation or any actual source lineage, and it does not prove the opposite either. Two such records are not "
    "counted as independent corroboration of one building without qualification (candidate.source_corroboration)")


def build_shared_origin(con, params: Params) -> None:
    """Suspected shared-origin pairs: cross-source footprints that are identical or near-identical
    (IoU ≥ shared_origin_min_iou AND Hausdorff ≤ shared_origin_max_hausdorff_m — both PROPOSED).

    Diagnostic only: nothing is merged, deleted or re-labelled; the pair is reported with its evidence,
    and candidates containing such a pair say so in `source_corroboration`. The thresholds are not
    matching or quality thresholds and change neither."""
    con.execute(f"""
        CREATE OR REPLACE TABLE shared_origin_pair AS
        SELECT p.pair_id, p.county_key, p.a_footprint_id, p.b_footprint_id, p.a_source_key, p.b_source_key,
               fa.source_native_id AS a_source_native_id, fb.source_native_id AS b_source_native_id,
               fa.source_file AS a_source_file, fb.source_file AS b_source_file,
               fa.source_locator AS a_source_locator, fb.source_locator AS b_source_locator,
               p.iou, p.hausdorff_m, p.centroid_distance_m, p.area_ratio,
               fa.n_vertices AS a_n_vertices, fb.n_vertices AS b_n_vertices,
               fa.geometry_sha256 = fb.geometry_sha256 AS identical_normalised_geometry,
               fa.n_vertices = fb.n_vertices AS same_vertex_count,
               'suspected_shared_origin' AS relationship,
               {params.shared_origin_min_iou}::DOUBLE AS threshold_min_iou,
               {params.shared_origin_max_hausdorff_m}::DOUBLE AS threshold_max_hausdorff_m,
               'PROPOSED' AS threshold_status,
               {sql_str(SHARED_ORIGIN_INTERPRETATION)} AS interpretation
        FROM match_pair p JOIN footprint fa ON fa.footprint_id = p.a_footprint_id
             JOIN footprint fb ON fb.footprint_id = p.b_footprint_id
        WHERE p.relation = 'cross_source' AND p.iou >= {params.shared_origin_min_iou}
          AND p.hausdorff_m <= {params.shared_origin_max_hausdorff_m}""")  # nosec B608  # the two thresholds are Params.shared_origin_* floats (defaults, or CLI options parsed by argparse type=float); the text constant is quoted by sql_str


def build_candidates(con, params: Params, run_id: str, max_iter: int = 64) -> dict:
    """Connected components over 'likely_same' links by min-label propagation (bounded iterations)."""
    con.execute("""CREATE OR REPLACE TEMP TABLE edge AS
                   SELECT a_footprint_id AS a, b_footprint_id AS b FROM match_pair WHERE match_band = 'likely_same'
                   UNION ALL SELECT b_footprint_id, a_footprint_id FROM match_pair WHERE match_band = 'likely_same'""")
    con.execute("CREATE OR REPLACE TEMP TABLE label AS SELECT DISTINCT a AS id, a AS lab FROM edge")
    iterations = 0
    while True:
        iterations += 1
        if iterations > max_iter:
            raise InventoryError(f"candidate clustering did not converge in {max_iter} iterations")
        con.execute("""CREATE OR REPLACE TEMP TABLE label2 AS
                       SELECT l.id, least(l.lab, coalesce(min(n.lab), l.lab)) AS lab
                       FROM label l LEFT JOIN edge e ON e.a = l.id LEFT JOIN label n ON n.id = e.b GROUP BY l.id, l.lab""")
        changed = con.execute("SELECT count(*) FROM label l JOIN label2 n USING (id) WHERE l.lab <> n.lab").fetchone()[0]
        con.execute("DROP TABLE label")
        con.execute("ALTER TABLE label2 RENAME TO label")
        if changed == 0:
            break
    prio = "CASE f.source_key " + " ".join(f"WHEN {sql_str(s)} THEN {i}" for i, s in enumerate(params.representative_priority)) \
           + " ELSE 99 END"
    con.execute(f"""
        CREATE OR REPLACE TABLE candidate_member AS
        WITH m AS (SELECT f.footprint_id, f.source_key, f.county_key, coalesce(l.lab, f.footprint_id) AS lab,
                          {prio} AS prio, f.source_confidence
                   FROM footprint f LEFT JOIN label l ON l.id = f.footprint_id WHERE f.status = 'included'),
        k AS (SELECT lab, 'm4cand:' || {sql_str(run_id[-12:])} || ':' ||
                          left(sha256(string_agg(footprint_id, '|' ORDER BY footprint_id)), 20) AS candidate_id
              FROM m GROUP BY lab)
        SELECT k.candidate_id, m.county_key, m.footprint_id, m.source_key,
               row_number() OVER (PARTITION BY m.lab ORDER BY m.prio, m.source_confidence DESC NULLS LAST, m.footprint_id) = 1
                   AS is_representative
        FROM m JOIN k USING (lab)""")  # nosec B608  # prio is built from Params.representative_priority, each key quoted by sql_str, with enumerate() integers; the run_id suffix is quoted by sql_str
    con.execute("DROP TABLE label")
    con.execute("DROP TABLE edge")
    # The candidate table is put together from eight per-candidate aggregates. As CTEs of ONE statement they were all
    # evaluated at the same time, and their state — ordered DISTINCT lists per candidate among it, which DuckDB cannot
    # spill — exceeded the 3 GB limit on the real three-county acquisition (M4 Stage 3: 4,563,860 candidates, 6,826,901
    # pairs), although each of them fits on its own. They are therefore materialised one after the other, each by the
    # SELECT it had as a CTE, unchanged, and the final statement joins the results exactly as it joined the CTEs.
    parts = {
        "mem": """SELECT candidate_id, count(*) AS member_count, count(DISTINCT source_key) AS n_sources,
                   list(DISTINCT source_key ORDER BY source_key) AS member_sources,
                   max(cnt_src) AS max_members_per_source
            FROM (SELECT *, count(*) OVER (PARTITION BY candidate_id, source_key) AS cnt_src FROM candidate_member)
            GROUP BY candidate_id""",
        "intra": """-- pairs with both ends in the candidate
            SELECT ma.candidate_id, count(*) AS n_pairs, count(*) FILTER (WHERE p.match_band = 'likely_same') AS n_same,
                   min(p.match_confidence) AS min_conf, min(p.iou) AS min_iou, max(p.centroid_distance_m) AS max_cd
            FROM match_pair p JOIN candidate_member ma ON ma.footprint_id = p.a_footprint_id
                 JOIN candidate_member mb ON mb.footprint_id = p.b_footprint_id AND mb.candidate_id = ma.candidate_id
            GROUP BY ma.candidate_id""",
        "ext": """-- links leaving the candidate
            SELECT candidate_id, count(*) FILTER (WHERE match_band = 'review') AS n_review,
                   count(*) FILTER (WHERE geometry_conflict) AS n_conflict,
                   count(*) FILTER (WHERE likely_duplicate) AS n_dup
            FROM (SELECT ma.candidate_id, p.match_band, p.geometry_conflict, p.likely_duplicate
                  FROM match_pair p JOIN candidate_member ma ON ma.footprint_id = p.a_footprint_id
                       JOIN candidate_member mb ON mb.footprint_id = p.b_footprint_id WHERE mb.candidate_id <> ma.candidate_id
                  UNION ALL
                  SELECT mb.candidate_id, p.match_band, p.geometry_conflict, p.likely_duplicate
                  FROM match_pair p JOIN candidate_member ma ON ma.footprint_id = p.a_footprint_id
                       JOIN candidate_member mb ON mb.footprint_id = p.b_footprint_id WHERE mb.candidate_id <> ma.candidate_id)
            GROUP BY candidate_id""",
        "cov": """SELECT m.candidate_id, count(*) AS n_cov FROM coverage_flag c JOIN candidate_member m USING (footprint_id)
            GROUP BY m.candidate_id""",
        "so": """SELECT ma.candidate_id, count(*) AS n_so
            FROM shared_origin_pair s JOIN candidate_member ma ON ma.footprint_id = s.a_footprint_id
                 JOIN candidate_member mb ON mb.footprint_id = s.b_footprint_id AND mb.candidate_id = ma.candidate_id
            GROUP BY ma.candidate_id""",
        "ac": """SELECT m.candidate_id, count(*) AS n_ac FROM candidate_member m JOIN footprint f USING (footprint_id)
            WHERE len(f.source_attribute_conflicts) > 0 GROUP BY m.candidate_id""",
        "det": """SELECT m.candidate_id, max(f.source_confidence) AS detection_confidence
            FROM candidate_member m JOIN footprint f USING (footprint_id) GROUP BY m.candidate_id""",
        "lic": """SELECT m.candidate_id, list(DISTINCT f.licence_id ORDER BY f.licence_id) AS member_licence_ids
            FROM candidate_member m JOIN footprint f USING (footprint_id) GROUP BY m.candidate_id""",
    }
    for name, select in parts.items():
        con.execute(f"CREATE OR REPLACE TEMP TABLE cand_{name} AS {select}")
    con.execute("""
        CREATE OR REPLACE TABLE candidate AS
        WITH st AS (
            SELECT mem.*, coalesce(i.n_pairs, 0) AS n_pairs, coalesce(i.n_same, 0) AS n_same, i.min_conf, i.min_iou, i.max_cd,
                   coalesce(e.n_review, 0) AS n_review, coalesce(e.n_conflict, 0) AS n_conflict, coalesce(e.n_dup, 0) AS n_dup,
                   coalesce(c.n_cov, 0) AS n_cov, coalesce(so.n_so, 0) AS n_so, coalesce(ac.n_ac, 0) AS n_ac,
                   CASE WHEN mem.member_count = 1 THEN 'single_source'
                        WHEN coalesce(i.n_same, 0) = mem.member_count * (mem.member_count - 1) / 2 AND mem.max_members_per_source = 1
                             THEN 'multi_source_consistent'
                        WHEN coalesce(i.n_same, 0) = mem.member_count * (mem.member_count - 1) / 2 AND mem.n_sources = 1
                             THEN 'within_source_duplicate'
                        ELSE 'ambiguous' END AS candidate_status
            FROM cand_mem mem LEFT JOIN cand_intra i USING (candidate_id) LEFT JOIN cand_ext e USING (candidate_id)
                 LEFT JOIN cand_cov c USING (candidate_id) LEFT JOIN cand_so so USING (candidate_id)
                 LEFT JOIN cand_ac ac USING (candidate_id))
        SELECT st.candidate_id, f.county_key, f.county_relation,
               f.geometry, f.geometry_sha256, 'representative_member_geometry_unmodified' AS geometry_basis,
               f.footprint_id AS representative_footprint_id, f.source_key AS representative_source_key,
               f.source_id AS representative_source_id, f.licence_id AS representative_licence_id,
               lic.member_licence_ids, st.member_count, st.n_sources, st.member_sources,
               st.candidate_status,
               list_filter([CASE WHEN st.candidate_status = 'ambiguous' THEN 'ambiguous_grouping' END,
                            CASE WHEN st.candidate_status = 'within_source_duplicate' THEN 'likely_duplicate_in_source' END,
                            CASE WHEN st.n_review > 0 THEN 'review_band_link_to_other_candidate' END,
                            CASE WHEN st.n_conflict > 0 THEN 'conflicting_source_geometry' END,
                            CASE WHEN st.n_dup > 0 THEN 'likely_duplicate_of_other_candidate' END,
                            CASE WHEN st.n_cov > 0 THEN 'possible_merged_footprint' END,
                            CASE WHEN st.n_ac > 0 THEN 'source_attribute_conflict' END], x -> x IS NOT NULL) AS review_reasons,
               (st.candidate_status IN ('ambiguous', 'within_source_duplicate') OR st.n_review > 0 OR st.n_conflict > 0
                OR st.n_dup > 0 OR st.n_cov > 0 OR st.n_ac > 0) AS review_required,
               det.detection_confidence,
               CASE WHEN det.detection_confidence IS NULL THEN NULL ELSE 'google source_model_confidence (max over members)' END
                   AS detection_confidence_basis,
               st.min_conf AS match_confidence, st.min_iou AS min_member_iou, st.max_cd AS max_member_centroid_distance_m,
               st.n_review AS review_links, st.n_conflict AS conflict_links,
               st.n_so AS shared_origin_links,
               CASE WHEN st.n_sources = 1 THEN 'single_source'
                    WHEN st.n_so > 0 THEN 'multi_source_qualified_suspected_shared_origin'
                    ELSE 'multi_source_no_shared_origin_signal' END AS source_corroboration,
               f.area_m2, f.centroid_lon, f.centroid_lat, f.h3_r5, f.h3_r9, f.h3_r12,
               NULL::DOUBLE AS height_m, 'unknown' AS height_status,
               NULL::VARCHAR AS stratum_provisional,
               'provisional_candidate_not_a_permanent_identity' AS identity_status,
               'unreviewed' AS review_state, 'NOT ASSESSED' AS quality,
               f.processing_run_id, f.pipeline_version
        FROM st JOIN candidate_member m ON m.candidate_id = st.candidate_id AND m.is_representative
             JOIN footprint f ON f.footprint_id = m.footprint_id
             JOIN cand_det det ON det.candidate_id = st.candidate_id JOIN cand_lic lic ON lic.candidate_id = st.candidate_id""")
    con.execute("; ".join(f"DROP TABLE cand_{name}" for name in parts))
    n, nd = con.execute("SELECT count(*), count(DISTINCT candidate_id) FROM candidate").fetchone()
    if n != nd:
        raise InventoryError("candidate_id is not unique — refusing to continue")
    return {"cluster_iterations": iterations, "candidates": n}


def build_frame(con, params: Params) -> None:
    """H3 res-9 sampling frame per county: every cell whose centre lies in the baseline polygon plus
    every cell holding a candidate, with a PROPOSED density stratum (05 §6.1 names the strata only)."""
    r = params.h3_coverage_res
    con.execute(f"""
        CREATE OR REPLACE TABLE h3_frame AS
        WITH poly AS (SELECT county_key, unnest(h3_polygon_wkt_to_cells(ST_AsText(d.geom), {r})) AS cell
                      FROM (SELECT county_key, unnest(ST_Dump(geom)).geom AS geom FROM county) d),
        cells AS (SELECT county_key, h3_h3_to_string(cell) AS h3_r9, TRUE AS centre_in_baseline FROM poly
                  UNION
                  SELECT county_key, h3_r9, FALSE FROM candidate),
        u AS (SELECT county_key, h3_r9, bool_or(centre_in_baseline) AS centre_in_baseline FROM cells GROUP BY ALL),
        c AS (SELECT county_key, h3_r9, count(*) AS n FROM candidate GROUP BY ALL),
        s AS (SELECT county_key, h3_r9, count(*) FILTER (WHERE source_key = 'google') AS g,
                     count(*) FILTER (WHERE source_key = 'microsoft') AS m, count(*) FILTER (WHERE source_key = 'osm') AS o
              FROM footprint WHERE status = 'included' GROUP BY ALL)
        SELECT u.county_key, u.h3_r9, u.centre_in_baseline, coalesce(c.n, 0) AS n_candidates,
               coalesce(s.g, 0) AS n_google, coalesce(s.m, 0) AS n_microsoft, coalesce(s.o, 0) AS n_osm,
               CASE WHEN coalesce(c.n, 0) >= {params.stratum_urban_min_per_cell} THEN 'urban'
                    WHEN coalesce(c.n, 0) >= {params.stratum_peri_urban_min_per_cell} THEN 'peri_urban'
                    ELSE 'rural' END AS stratum_provisional
        FROM u LEFT JOIN c USING (county_key, h3_r9) LEFT JOIN s USING (county_key, h3_r9)""")  # nosec B608  # r and the two stratum minima are integer config.Params defaults (h3_coverage_res, stratum_*_min_per_cell) with no CLI or file input
    con.execute("""UPDATE candidate SET stratum_provisional = f.stratum_provisional
                   FROM h3_frame f WHERE f.county_key = candidate.county_key AND f.h3_r9 = candidate.h3_r9""")
