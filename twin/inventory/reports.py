"""Run reports: source accounting, coverage (three dimensions kept apart), geometry validation,
matching diagnostics, licensing and performance — as JSON, with one Markdown summary.

Vocabulary (the project's, dev/m3qa): PASS, FAIL, NOT_VERIFIED, BLOCKED; INFORMATIONAL = measured,
no pass/fail. Source-to-source agreement is never called accuracy: without an independent reference
sample (05 §6.1) inventory completeness and correctness are NOT_VERIFIED.
"""
from __future__ import annotations

from pathlib import Path

from . import raw
from .config import COUNTIES, LICENSING_STATE, METRIC_CRS, SOURCES
from .engine import rows, sql_str, write_json


def write_all(run, ctx: dict) -> dict:
    con, cfg, out = run.con, run.cfg, run.dir / "reports"
    acc = accounting_report(con, cfg.raw_root, ctx)
    cov = coverage_report(con, cfg, ctx)
    geom = geometry_report(con, cfg)
    match = matching_report(con, cfg)
    lic = licensing_report(cfg, ctx)
    counties = county_summaries(con, cfg, acc, cov, match)
    write_json(out / "source-accounting.json", acc)
    write_json(out / "coverage.json", cov)
    write_json(out / "geometry-validation.json", geom)
    write_json(out / "matching-diagnostics.json", match)
    write_json(out / "licensing.json", lic)
    for key, c in counties.items():
        write_json(out / f"county-{key}.json", c)
    summary = {
        "processing_run_id": run.state["processing_run_id"], "execution_id": run.dir.name,
        "scope": "Nairobi, Nakuru and Mombasa counties — full administrative extents of the operational boundary baseline",
        "what_this_is": "a multi-source candidate building-footprint inventory with provenance and cross-source diagnostics",
        "what_this_is_not": ["a validated building register", "evidence of footprint precision or recall",
                             "a permanent identity registry (M5)", "a licence clearance (ADR-0008 OPEN)"],
        "totals": {"source_footprints_included": sum(r["included"] for r in acc["by_source"]),
                   "candidates": sum(c["candidates"]["total"] for c in counties.values())},
        "counties": {k: {"candidates": c["candidates"]["total"], "by_source_included": c["source_footprints"]}
                     for k, c in counties.items()},
        "coverage_statement": cov["statement"],
        "empirical_quality": {"status": "NOT_VERIFIED",
                              "reason": "no independent reference sample exists (05 §6.1; DS-RS-006 UNAVAILABLE, R-03); "
                                        "run `assess` with a reference dataset that satisfies the input contract"},
        "open_items": lic["unresolved"] + cov["gaps"],
    }
    write_json(out / "summary.json", summary)
    (out / "summary.md").write_text(render_markdown(summary, acc, cov, geom, match, lic, counties))
    return {"files": sorted(str(p.relative_to(run.dir)) for p in out.glob("*") if p.is_file())}


# ------------------------------------------------------------------------------------------------
def accounting_report(con, raw_root: Path, ctx: dict) -> dict:
    by_file = ctx["accounting"]
    by_source = rows(con, """
        SELECT source_key, sum(n) FILTER (WHERE bucket = 'rows_read') AS rows_read,
               sum(n) FILTER (WHERE bucket = 'outside_processing_extent') AS outside_processing_extent,
               coalesce(sum(n) FILTER (WHERE bucket = 'exact_duplicate_in_source'), 0) AS exact_duplicate_in_source,
               coalesce(sum(n) FILTER (WHERE bucket = 'variant_of_footprint_in_source'), 0) AS variant_of_footprint_in_source,
               coalesce(sum(n) FILTER (WHERE bucket LIKE 'excluded:%'), 0) AS excluded_with_reason,
               coalesce(sum(n) FILTER (WHERE bucket = 'included'), 0) AS included
        FROM (SELECT * FROM accounting UNION ALL SELECT * FROM accounting_fp) GROUP BY 1 ORDER BY 1""")
    for r in by_source:
        r["unaccounted"] = r["rows_read"] - r["outside_processing_extent"] - r["exact_duplicate_in_source"] \
            - r["variant_of_footprint_in_source"] - r["excluded_with_reason"] - r["included"]
    reasons = rows(con, """SELECT source_key, substr(bucket, 10) AS reason, sum(n) AS n FROM accounting_fp
                           WHERE bucket LIKE 'excluded:%' GROUP BY ALL ORDER BY 1, 2""")
    by_county = rows(con, """
        SELECT county_key, source_key, count(*) AS in_extent_records,
               count(*) FILTER (WHERE status = 'included') AS included,
               count(*) FILTER (WHERE status = 'excluded') AS excluded_below_min_area,
               count(*) FILTER (WHERE status = 'included' AND county_relation = 'within') AS within_baseline,
               count(*) FILTER (WHERE status = 'included' AND county_relation = 'straddles_boundary') AS straddles_baseline_boundary,
               count(*) FILTER (WHERE status = 'included' AND county_relation = 'crosscheck_extent_only') AS crosscheck_extent_only
        FROM footprint GROUP BY ALL ORDER BY 1, 2""")
    occ_roles = rows(con, """SELECT source_key, occurrence_role, record_disposition, count(*) AS occurrences,
                                    count(DISTINCT record_key) AS records
                             FROM source_occurrence GROUP BY ALL ORDER BY 1, 2, 3""")
    conflicts = rows(con, """
        SELECT source_key, attr AS attribute, count(*) AS footprints
        FROM (SELECT source_key, unnest(source_attribute_conflicts) AS attr FROM footprint
              UNION ALL SELECT source_key, unnest(source_attribute_conflicts) FROM rejected_record) GROUP BY ALL ORDER BY 1, 2""")
    multi_file = rows(con, """SELECT source_key, count(*) AS footprints FROM footprint WHERE source_file_count > 1
                              GROUP BY 1 ORDER BY 1""")
    from .ingest import OCCURRENCE_ROLES
    return {"rule": "rows_read = outside_processing_extent + exact_duplicate_in_source + variant_of_footprint_in_source + "
                    "excluded_with_reason + included, per file; a run with any unaccounted record fails. Independently, the "
                    "same buckets are recomputed from inventory/source_occurrences (one row per accepted input row) and must "
                    "agree (by_file[].occurrence_reconciliation)",
            "definitions": {
                "rows_read": "records in the raw file (Google: CSV rows; Microsoft: GeoJSON lines; OSM: ways + relations "
                             "tagged building=*, value not 'no')",
                "outside_processing_extent": "no intersection with any target county's processing extent (counted, not listed)",
                "exact_duplicate_in_source": "surplus copies of a byte-identical record within one source, in the same or "
                                             "another file (counted here; each copy is also listed in source_occurrences with "
                                             "its own file, locator and duplicate_of)",
                "variant_of_footprint_in_source": "a further, NOT byte-identical record with the same footprint key (Google: "
                                                  "full plus code + WKT; Microsoft: geometry) — counted here, listed in "
                                                  "source_occurrences with its own attribute values; disagreeing attributes "
                                                  "are named on the footprint (source_attribute_conflicts) and set NULL there",
                "excluded_with_reason": "individually listed: diagnostics/rejected_records.parquet (no usable geometry) or "
                                        "status='excluded' rows in source_footprints (below_min_area — geometry retained)",
                "included": "source footprints in the inventory"},
            "by_source": by_source, "exclusion_reasons": reasons, "by_file": by_file, "by_county_and_source": by_county,
            "source_occurrences": {
                "dataset": "inventory/source_occurrences/source=<source>/occurrences.parquet",
                "unit": "one row per input row / line / OSM element that passed the bbox prefilter, with source_file, "
                        "source_file_sha256, source_tile_id, locator (csv_data_row | geojsonl_line | osm_element), "
                        "record_sha256, its own attribute values, occurrence_role and record_disposition",
                "roles": OCCURRENCE_ROLES, "by_role_and_disposition": occ_roles,
                "attribute_conflicts": conflicts, "footprints_in_several_files": multi_file,
                "attribute_policy": "a footprint attribute is the value every occurrence agrees on; otherwise it is NULL, the "
                                    "attribute is listed in source_attribute_conflicts, every distinct value is in "
                                    "source_attribute_values, and the candidate is flagged 'source_attribute_conflict'"},
            "staging": ctx["staged"], "provider_count_check": provider_count_check(con, raw_root, ctx["staged"])}


def provider_count_check(con, raw_root: Path, staged: dict) -> list[dict]:
    files = staged.get("google", {}).get("files", [])
    thr = raw_root / raw.GOOGLE_THRESHOLDS
    if not files or not thr.is_file():
        return []
    pub = {r["t"]: r["n"] for r in rows(con, f"""SELECT s2_token::VARCHAR AS t, building_count AS n
                                               FROM read_csv({sql_str(thr)}, header = true, types = {{'s2_token': 'VARCHAR'}})""")}  # nosec B608  # only the thresholds CSV path under raw_root is interpolated, quoted by sql_str
    out = []
    for f in files:
        p = pub.get(str(f["tile_id"]))
        out.append({"source_key": "google", "tile_id": f["tile_id"], "rows_read": f["rows_read"], "provider_building_count": p,
                    "status": "NOT_VERIFIED" if p is None else ("PASS" if p == f["rows_read"] else "FAIL"),
                    "basis": "google/score_thresholds_s2_level_4.csv building_count"})
    return out


# ------------------------------------------------------------------------------------------------
def coverage_report(con, cfg, ctx: dict) -> dict:
    raw_root = cfg.raw_root
    gaps, per_source = [], {}
    area = {r["county_key"]: r["area_km2"] for r in ctx["boundaries"]["baseline"]["counties"]}

    if "google" in cfg.sources and (raw_root / raw.GOOGLE_TILES).is_file():
        acquired = sorted(str(f["tile_id"]) for f in ctx["manifest"]["files"] if f["source"] == "google")
        ids = ", ".join(sql_str(t) for t in acquired)
        con.execute(f"CREATE OR REPLACE TEMP TABLE g_tile AS SELECT tile_id::VARCHAR AS tile_id, tile_url, geom::GEOMETRY AS geom "
                    f"FROM ST_Read({sql_str(raw_root / raw.GOOGLE_TILES)})")  # nosec B608  # only the google/tiles.geojson path under raw_root is interpolated, quoted by sql_str
        per_source["google"] = {
            "tiling": "S2 level-4 cells (google/tiles.geojson)", "acquired_tiles": acquired,
            "counties": rows(con, f"""
                SELECT e.county_key,
                       list(DISTINCT t.tile_id ORDER BY t.tile_id) AS intersecting_tiles,
                       list(DISTINCT t.tile_id ORDER BY t.tile_id) FILTER (WHERE t.tile_id NOT IN ({ids})) AS intersecting_not_acquired,
                       ST_Area(ST_Intersection(any_value(e.baseline), ST_Union_Agg(t.geom) FILTER (WHERE t.tile_id IN ({ids}))))
                           / ST_Area(any_value(e.baseline)) AS baseline_area_fraction_in_acquired_tiles,
                       ST_Area(ST_Intersection(any_value(e.geom), ST_Union_Agg(t.geom) FILTER (WHERE t.tile_id IN ({ids}))))
                           / ST_Area(any_value(e.geom)) AS processing_extent_fraction_in_acquired_tiles
                FROM extent e JOIN g_tile t ON ST_Intersects(e.geom, t.geom) GROUP BY e.county_key ORDER BY 1""")}  # nosec B608  # ids are the acquisition manifest's google tile ids, each quoted by sql_str
        for c in per_source["google"]["counties"]:
            for t in c["intersecting_not_acquired"] or []:
                url = con.execute("SELECT tile_url FROM g_tile WHERE tile_id = ?", [t]).fetchone()[0]
                gaps.append(f"google: tile {t} intersects {c['county_key']} but was not acquired ({url})")

    if "microsoft" in cfg.sources:
        acquired = {str(f["tile_id"]): f for f in ctx["manifest"]["files"] if f["source"] == "microsoft"}
        links_rel, cat = raw.microsoft_catalogue(raw_root)
        level = len(next(iter(acquired))) if acquired else 9
        acquired_urls = {f.get("source_url") for f in acquired.values()}
        con.execute("CREATE OR REPLACE TEMP TABLE ms_tile (quadkey VARCHAR, acquired BOOLEAN, geom GEOMETRY)")
        seen = set()
        for b in ctx["boundaries"]["bboxes"]:
            for qk in raw.quadkeys_for_bbox(b["w"], b["s"], b["e"], b["n"], level):
                if qk not in seen:
                    seen.add(qk)
                    w, s, e, n = raw.quadkey_bounds(qk)
                    con.execute("INSERT INTO ms_tile VALUES (?, ?, ST_MakeEnvelope(?, ?, ?, ?))", [qk, qk in acquired, w, s, e, n])
        counties = rows(con, """
            SELECT e.county_key, list(t.quadkey ORDER BY t.quadkey) AS intersecting_quadkeys,
                   coalesce(ST_Area(ST_Intersection(any_value(e.baseline), ST_Union_Agg(t.geom) FILTER (WHERE t.acquired)))
                            / ST_Area(any_value(e.baseline)), 0) AS baseline_area_fraction_in_acquired_tiles,
                   coalesce(ST_Area(ST_Intersection(any_value(e.geom), ST_Union_Agg(t.geom) FILTER (WHERE t.acquired)))
                            / ST_Area(any_value(e.geom)), 0) AS processing_extent_fraction_in_acquired_tiles
            FROM extent e JOIN ms_tile t ON ST_Intersects(e.geom, t.geom) GROUP BY e.county_key ORDER BY 1""")
        for c in counties:
            c["catalogue_files_not_acquired"], c["quadkeys_without_catalogue_entry"] = [], []
            for qk in c["intersecting_quadkeys"]:
                entries = [r for r in cat if r.get("QuadKey") == qk]
                if cat and not entries:
                    c["quadkeys_without_catalogue_entry"].append(qk)
                for r in entries:
                    if r.get("Url") not in acquired_urls:
                        item = {"quadkey": qk, "region": r.get("Location"), "size": r.get("Size"), "url": r.get("Url")}
                        c["catalogue_files_not_acquired"].append(item)
                        gaps.append(f"microsoft: catalogue file for quadkey {qk} (RegionName={item['region']}, {item['size']}) "
                                    f"intersects {c['county_key']} but was not acquired: {item['url']}")
        per_source["microsoft"] = {
            "tiling": f"Bing quadkey level {level}; the provider also partitions by RegionName, so one quadkey can have files "
                      "in more than one region", "catalogue": links_rel or "NOT ACQUIRED",
            "acquired_tiles": sorted(acquired), "counties": counties,
            "note": "a quadkey without a catalogue entry means the provider published no footprints there (source-data "
                    "coverage), not that the pipeline skipped it"}

    if "osm" in cfg.sources:
        hb = (ctx["integrity"].get("osm") or {}).get("header", {}).get("bbox")
        cs = []
        for b in ctx["boundaries"]["bboxes"]:
            m = cfg.params.bbox_margin_deg
            inside = bool(hb) and hb["left"] <= b["w"] + m and hb["right"] >= b["e"] - m and hb["bottom"] <= b["s"] + m \
                and hb["top"] >= b["n"] - m
            cs.append({"county_key": b["county_key"], "processing_extent_bbox_inside_extract_bbox": inside if hb else None})
            if hb and not inside:
                gaps.append(f"osm: the extract's header bbox does not contain the {b['county_key']} processing extent")
        per_source["osm"] = {"tiling": "one country extract", "extract_header_bbox": hb or "UNKNOWN (no bbox in the PBF header)",
                             "counties": cs}

    density = rows(con, """
        WITH fr AS (SELECT county_key, count(*) AS cells, count(*) FILTER (WHERE n_google > 0) AS g, count(*) FILTER (WHERE n_microsoft > 0) AS m,
                           count(*) FILTER (WHERE n_osm > 0) AS o, count(*) FILTER (WHERE n_candidates > 0) AS any_c
                    FROM h3_frame WHERE centre_in_baseline GROUP BY 1)
        SELECT * FROM fr ORDER BY 1""")
    src_cov = []
    for d in density:
        k = d["county_key"]
        for s, col in (("google", "g"), ("microsoft", "m"), ("osm", "o")):
            if s not in cfg.sources:
                continue
            n = con.execute("SELECT count(*) FROM footprint WHERE status = 'included' AND county_key = ? AND source_key = ? "
                            "AND county_relation <> 'crosscheck_extent_only'", [k, s]).fetchone()[0]
            src_cov.append({"county_key": k, "source_key": s, "included_footprints_in_baseline": n,
                            "footprints_per_km2": round(n / area[k], 2),
                            "h3_r9_cells_in_county": d["cells"], "h3_r9_cells_with_footprints": d[col],
                            "h3_r9_cell_occupancy": round(d[col] / d["cells"], 4) if d["cells"] else None})
    fracs = [c["processing_extent_fraction_in_acquired_tiles"] for s_ in ("google", "microsoft") if s_ in per_source
             for c in per_source[s_]["counties"]]
    n_expected = sum(len(COUNTIES) for s_ in ("google", "microsoft") if s_ in per_source)
    full = len(fracs) == n_expected and all(f is not None and f >= 0.999999 for f in fracs) and not any(
        g.startswith("osm:") for g in gaps)
    statement = {
        "geographic_processing_coverage": {
            "status": "PASS" if full else "FAIL",
            "meaning": "the acquired tiles of every selected source cover 100 % of each county's processing extent, every "
                       "acquired tile was read in full and every record classified (per_source[*].counties has the fractions)",
            "limits": "relative to the geoBoundaries operational baseline ∪ cross-check extent — not a legally authoritative "
                      "boundary"},
        "source_acquisition_completeness": {
            "status": "NOT_VERIFIED" if gaps else "PASS",
            "meaning": "whether every file the providers' catalogues list for the county extents was acquired; unacquired "
                       "files are listed in gaps with their official URL (their content is unknown to this run)"},
        "source_data_coverage": {
            "status": "INFORMATIONAL",
            "meaning": "what the sources contain inside the counties (counts, density, occupied H3 res-9 cells). A source "
                       "having no footprint somewhere does not show that no building exists there"},
        "independently_validated_completeness": {
            "status": "NOT_VERIFIED",
            "meaning": "the fraction of real buildings captured (recall) can only come from the independent reference "
                       "sample of 05 §6.1, which does not exist yet (R-03). Processing 100 % of a county's extent is NOT "
                       "evidence that every building was captured"}}
    return {"statement": statement, "per_source": per_source, "source_data_coverage": src_cov, "gaps": gaps,
            "boundary": ctx["boundaries"], "boundary_limitations": ctx["integrity"]["boundary"]["limitations"],
            "coverage_states_02_4_4": {k: {"geographic": "processed_awaiting_qc", "inventory": "processed_awaiting_qc",
                                           "quality": "not_acquired (no reference sample)"} for k in COUNTIES}}


# ------------------------------------------------------------------------------------------------
def geometry_report(con, cfg) -> dict:
    p = cfg.params
    per_source = rows(con, """
        SELECT source_key, count(*) AS in_extent_records,
               count(*) FILTER (WHERE NOT geometry_valid_in_source) AS invalid_in_source_repaired,
               count(*) FILTER (WHERE list_contains(geometry_ops, 'dropped_z')) AS z_dropped,
               count(*) FILTER (WHERE geometry_type = 'MULTIPOLYGON') AS multipart,
               count(*) FILTER (WHERE list_contains(qa_flags, 'large_area')) AS large_area_flagged,
               count(*) FILTER (WHERE status = 'excluded') AS excluded_below_min_area,
               count(*) FILTER (WHERE NOT ST_IsValid(geometry)) AS invalid_after_normalisation,
               count(*) FILTER (WHERE ST_IsEmpty(geometry)) AS empty_after_normalisation,
               count(*) FILTER (WHERE geom_source_wkb IS NULL) AS without_source_geometry,
               count(*) FILTER (WHERE NOT (centroid_lon BETWEEN 33 AND 42 AND centroid_lat BETWEEN -5 AND 5)) AS centroid_outside_kenya_bbox,
               min(area_m2) AS min_area_m2, quantile_disc(area_m2, 0.5) AS median_area_m2,
               quantile_disc(area_m2, 0.99) AS p99_area_m2, max(area_m2) AS max_area_m2,
               quantile_disc(n_vertices, 0.5) AS median_vertices, max(n_vertices) AS max_vertices
        FROM footprint GROUP BY 1 ORDER BY 1""")
    crs = rows(con, """
        SELECT county_key, count(*) AS n, quantile_disc(area_utm37s_m2 / area_m2, 0.5) AS median_utm_to_geodesic_area_ratio,
               min(area_utm37s_m2 / area_m2) AS min_ratio, max(area_utm37s_m2 / area_m2) AS max_ratio
        FROM footprint WHERE status = 'included' GROUP BY 1 ORDER BY 1""")
    provider_area = rows(con, """
        SELECT county_key, count(*) AS n, quantile_disc(area_m2 / source_area_m2, 0.5) AS median_calculated_to_provider_area_ratio,
               quantile_disc(abs(area_m2 / source_area_m2 - 1), 0.99) AS p99_abs_relative_difference
        FROM footprint WHERE source_key = 'google' AND source_area_m2 > 0 AND geometry_valid_in_source GROUP BY 1 ORDER BY 1""")
    rejected = rows(con, "SELECT source_key, exclusion_reason, count(*) AS n FROM rejected_record GROUP BY ALL ORDER BY 1, 2")
    osm_rel = None
    if "osm" in cfg.sources:
        from .ingest import (OSM_AREA_PERIMETER_TOLERANCE_M, OSM_AREA_REL_TOLERANCE, OSM_RELATION_REASONS,
                             OSM_RING_OVERLAP_REL_TOLERANCE, post_normalisation_summary)
        osm_rel = {
            "method": "role-aware multipolygon assembly: way members joined per role into closed rings; every inner ring a "
                      "hole of the smallest outer ring covering it; one outer → POLYGON, several → MULTIPOLYGON; the assembled "
                      "geometry must be valid as built (never repaired), free of overlapping rings, and conserve area — "
                      "as assembled and after the footprint coordinate-grid normalisation, which must also keep the number "
                      "of polygons and of holes",
            "exclusion_reasons": OSM_RELATION_REASONS,
            "area_conservation": {
                "invariant": "area(assembled) = Σ area(outer rings) − Σ area(inner rings), planar m² in " + METRIC_CRS,
                "relative_tolerance": OSM_AREA_REL_TOLERANCE, "tolerance_relative_to": "Σ area(outer rings)",
                "perimeter_tolerance_m": OSM_AREA_PERIMETER_TOLERANCE_M,
                "tolerance_m2": "relative_tolerance × Σ area(outer rings) + perimeter_tolerance_m × Σ perimeter(outer and "
                                "inner rings), all in " + METRIC_CRS,
                **rows(con, """SELECT count(*) FILTER (WHERE area_conserved IS NOT NULL) AS relations_assessed,
                                      count(*) FILTER (WHERE area_conserved) AS relations_conserved,
                                      count(*) FILTER (WHERE assembly_status = 'osm_relation_area_not_conserved')
                                          AS relations_excluded_as_not_conserved,
                                      max(abs(area_conservation_residual_m2) / nullif(outer_rings_area_m2, 0))
                                          FILTER (WHERE assembly_status = 'built') AS max_relative_residual_of_built_relations
                               FROM osm_relation""")[0]},
            "ring_overlap": {
                "rule": "two rings overlap when they share interior area (intersect and do not merely touch) and that area "
                        "exceeds relative_tolerance × the smaller ring's area; a smaller shared area is still an invalid "
                        "assembly (osm_relation_geometry_invalid)",
                "relative_tolerance": OSM_RING_OVERLAP_REL_TOLERANCE,
                **rows(con, """SELECT count(*) FILTER (WHERE inner_rings_max_shared_area_fraction IS NOT NULL)
                                          AS relations_with_inner_rings_sharing_interior,
                                      count(*) FILTER (WHERE outer_rings_max_shared_area_fraction IS NOT NULL)
                                          AS relations_with_outer_rings_sharing_interior,
                                      count(*) FILTER (WHERE assembly_status = 'osm_relation_geometry_invalid' AND coalesce(
                                          inner_rings_max_shared_area_fraction, outer_rings_max_shared_area_fraction) IS NOT NULL)
                                          AS of_which_within_tolerance_and_reported_invalid
                               FROM osm_relation""")[0]},
            "post_normalisation": post_normalisation_summary(con, float(p.coord_grid_deg)),
            "by_status": rows(con, """SELECT assembly_status, geometry_type, count(*) AS relations, sum(n_polygons) AS polygons,
                                             sum(n_holes) AS holes FROM osm_relation GROUP BY ALL ORDER BY 1, 2"""),
            "unbuildable": rows(con, """SELECT relation_id, source_element, relation_type, n_members, n_outer_members,
                                               n_inner_members, assembly_status FROM osm_relation WHERE reason IS NOT NULL
                                        ORDER BY relation_id LIMIT 1000"""),
            "member_status": rows(con, """SELECT member_status, member_role, count(*) AS members FROM osm_relation_member
                                          GROUP BY ALL ORDER BY 1, 2"""),
            "datasets": ["diagnostics/osm_relations.parquet", "diagnostics/osm_relation_members.parquet"]}
    bad = sum(r["invalid_after_normalisation"] + r["empty_after_normalisation"] + r["without_source_geometry"]
              + r["centroid_outside_kenya_bbox"] for r in per_source)
    return {"status": "PASS" if bad == 0 else "FAIL",
            "checks": {"every output geometry valid, non-empty, polygonal, inside the Kenya bbox, with its source geometry kept":
                       "PASS" if bad == 0 else "FAIL"},
            "rules": {"storage_crs": "EPSG:4326 lon/lat; every source is declared WGS 84 by its provider/format — no datum "
                                     "transformation is applied or needed",
                      "metric_crs": "EPSG:32737 for matching; geodesic (WGS 84 spheroid) for reported areas (ADR-0002)",
                      "validity": "ST_IsValid; invalid source geometry is repaired with ST_MakeValid (polygonal parts kept) "
                                  "and flagged; the unmodified source geometry stays in geom_source_wkb",
                      "precision": f"coordinates snapped to {p.coord_grid_deg:g}° with a validity-preserving reduction (04 §4)",
                      "min_area": f"{p.min_area_m2} m² geodesic (PROVISIONAL, 04 §4): smaller footprints are kept with "
                                  "status='excluded'",
                      "clipping": "footprints are never clipped to a boundary: a footprint crossing a county boundary is kept "
                                  "whole with county_relation='straddles_boundary' and its area fraction inside"},
            "per_source": per_source, "rejected_records": rejected, "osm_relations": osm_rel,
            "crs_checks": {"utm37s_vs_geodesic_area": crs,
                           "note": "ratio ≠ 1 is the EPSG:32737 scale distortion (largest in western Nakuru, outside zone 37; "
                                   "ADR-0002 measured +0.29 % area there)",
                           "google_provider_area_cross_check": provider_area,
                           "google_note": "area calculated here ÷ area_in_meters published by Google for the same polygon — an "
                                          "independent check of axis order and CRS handling"}}


# ------------------------------------------------------------------------------------------------
def matching_report(con, cfg) -> dict:
    from .matching import ruleset
    pairs = rows(con, """
        SELECT county_key, relation, a_source_key || '~' || b_source_key AS sources, rule, match_band, count(*) AS pairs,
               count(*) FILTER (WHERE likely_duplicate) AS likely_duplicate, count(*) FILTER (WHERE geometry_conflict) AS geometry_conflict
        FROM match_pair GROUP BY ALL ORDER BY 1, 2, 3, 4""")
    dup = rows(con, """
        WITH f AS (SELECT county_key, source_key, count(*) AS n FROM footprint WHERE status = 'included' GROUP BY ALL),
        d AS (SELECT county_key, a_source_key AS source_key, count(*) AS pairs FROM match_pair WHERE likely_duplicate GROUP BY ALL)
        SELECT f.county_key, f.source_key, f.n AS included_footprints, coalesce(d.pairs, 0) AS likely_duplicate_pairs,
               coalesce(d.pairs, 0) / f.n AS duplicate_pair_rate
        FROM f LEFT JOIN d USING (county_key, source_key) ORDER BY 1, 2""")
    cand_dup = rows(con, """
        WITH c AS (SELECT county_key, count(*) AS n FROM candidate GROUP BY 1),
        d AS (SELECT p.county_key, count(*) AS pairs
              FROM match_pair p JOIN candidate_member ma ON ma.footprint_id = p.a_footprint_id AND ma.is_representative
                   JOIN candidate_member mb ON mb.footprint_id = p.b_footprint_id AND mb.is_representative
              WHERE p.iou >= 0.5 AND ma.candidate_id <> mb.candidate_id GROUP BY 1)
        SELECT c.county_key, c.n AS candidates, coalesce(d.pairs, 0) AS candidate_pairs_iou_ge_0_5,
               coalesce(d.pairs, 0) / c.n AS candidate_duplicate_pair_rate
        FROM c LEFT JOIN d USING (county_key) ORDER BY 1""")
    agree = rows(con, """
        WITH f AS (SELECT footprint_id, county_key, source_key FROM footprint WHERE status = 'included'),
        l AS (SELECT a_footprint_id AS id, b_source_key AS other, match_band FROM match_pair WHERE relation = 'cross_source'
              UNION ALL SELECT b_footprint_id, a_source_key, match_band FROM match_pair WHERE relation = 'cross_source'),
        o AS (SELECT DISTINCT source_key AS other FROM f),
        x AS (SELECT f.county_key, f.source_key, o.other, f.footprint_id,
                     bool_or(l.match_band = 'likely_same') AS same, bool_or(l.match_band = 'review') AS review,
                     count(l.id) > 0 AS any_overlap
              FROM f CROSS JOIN o LEFT JOIN l ON l.id = f.footprint_id AND l.other = o.other
              WHERE o.other <> f.source_key GROUP BY ALL)
        SELECT county_key, source_key, other AS other_source_key, count(*) AS footprints,
               count(*) FILTER (WHERE same) AS with_likely_same, count(*) FILTER (WHERE NOT coalesce(same, FALSE) AND review) AS review_only,
               count(*) FILTER (WHERE NOT any_overlap) AS no_overlap,
               count(*) FILTER (WHERE same) / count(*) AS share_with_likely_same
        FROM x GROUP BY ALL ORDER BY 1, 2, 3""")
    cands = rows(con, """
        SELECT county_key, candidate_status, n_sources, count(*) AS candidates, count(*) FILTER (WHERE review_required) AS review_required
        FROM candidate GROUP BY ALL ORDER BY 1, 2, 3""")
    reasons = rows(con, "SELECT county_key, reason, count(*) AS candidates FROM (SELECT county_key, unnest(review_reasons) AS reason "
                        "FROM candidate) GROUP BY ALL ORDER BY 1, 2")
    cov = rows(con, "SELECT county_key, source_key, other_source_key, count(*) AS flagged_footprints, sum(n_covered) AS covered_footprints "
                    "FROM coverage_flag GROUP BY ALL ORDER BY 1, 2, 3")
    so = rows(con, """SELECT county_key, a_source_key || '~' || b_source_key AS sources, count(*) AS pairs,
                             count(*) FILTER (WHERE identical_normalised_geometry) AS identical_normalised_geometry,
                             min(iou) AS min_iou, max(hausdorff_m) AS max_hausdorff_m
                      FROM shared_origin_pair GROUP BY ALL ORDER BY 1, 2""")
    so_cand = rows(con, """SELECT county_key, source_corroboration, count(*) AS candidates FROM candidate
                           GROUP BY ALL ORDER BY 1, 2""")
    feats = rows(con, """
        SELECT relation, match_band, count(*) AS pairs, quantile_disc(iou, 0.5) AS median_iou,
               quantile_disc(centroid_distance_m, 0.5) AS median_centroid_distance_m,
               quantile_disc(centroid_distance_m, 0.9) AS p90_centroid_distance_m,
               quantile_disc(hausdorff_m, 0.5) AS median_hausdorff_m
        FROM match_pair GROUP BY ALL ORDER BY 1, 2""")
    return {"evidence_class": "SOURCE-TO-SOURCE COMPARISON — agreement between unvalidated sources. It is not precision, "
                              "recall or positional accuracy, and no source is treated as ground truth for another",
            "ruleset": ruleset(cfg.params), "pairs": pairs, "pair_feature_summary": feats,
            "within_source_duplicate_diagnostic": {
                "definition": "same-source pairs with IoU ≥ 0.5 ÷ included footprints of that source (05 §6.1 duplicate "
                              "definition WITHOUT the reference check) — INFORMATIONAL", "rows": dup},
            "candidate_duplicate_diagnostic": {
                "definition": "pairs of different candidates whose representative geometries have IoU ≥ 0.5 ÷ candidates — "
                              "INFORMATIONAL; the 05 §6.1 duplicate rate needs the reference sample", "rows": cand_dup},
            "cross_source_agreement": agree, "candidates": cands, "candidate_review_reasons": reasons,
            "possible_merged_footprints": {
                "definition": f"a footprint covering ≥ {cfg.params.containment_overlap:.0%} of each of ≥ 2 footprints of one "
                              "other source; equally consistent with the other source splitting one building", "rows": cov},
            "shared_origin_diagnostic": {
                "status": "DIAGNOSTIC — thresholds PROPOSED, not approved",
                "definition": f"cross-source pairs with IoU ≥ {cfg.params.shared_origin_min_iou} and Hausdorff ≤ "
                              f"{cfg.params.shared_origin_max_hausdorff_m} m (config.Params.shared_origin_*)",
                "interpretation": ruleset(cfg.params)["suspected_shared_origin"]["interpretation"],
                "effect": "none on footprints, matching or candidates' grouping; candidates holding such a pair carry "
                          "source_corroboration = 'multi_source_qualified_suspected_shared_origin'",
                "dataset": "diagnostics/shared_origin_pairs.parquet", "rows": so, "candidates_by_corroboration": so_cand}}


# ------------------------------------------------------------------------------------------------
def licensing_report(cfg, ctx: dict) -> dict:
    integrity = ctx["integrity"]
    files = {r["path"]: r for r in integrity["files"]}
    srcs = {}
    for s in cfg.sources:
        srcs[s] = {**{k: SOURCES[s][k] for k in ("source_id", "catalogue_ref", "provider", "licence_id", "licence_statement",
                                                 "licence_evidence_files", "share_alike", "attribution")},
                   "source_release": ctx["releases"][s], **LICENSING_STATE,
                   "files": [{"path": p, "sha256": r["actual_sha256"], "source_url": r["source_url"]}
                             for p, r in files.items() if r["source"] == s] or
                            ([{"path": raw.OSM_PBF, "sha256": integrity["osm"]["sha256"],
                               "source_url": "NOT RECORDED at acquisition (header: " +
                                             str(integrity["osm"].get("header", {}).get("osmosis_replication_base_url")) + ")"}]
                             if s == "osm" else [])}
    mixed = [s for s in cfg.sources]
    unresolved = [
        "ADR-0008 / Q-08 (OPEN): no legal review of any M4 source has taken place; nothing in this run is cleared for "
        "publication, customer export or commercial redistribution",
        "no owner authorisation for internal engineering use is recorded for the M4 sources (the M3 authorisation covered "
        "the M3 sources only)",
    ]
    if "osm" in cfg.sources:
        unresolved.append("ODbL share-alike (OSM): whether match pairs, candidate groupings and candidates whose members include "
                          "OSM form a 'derivative database' is undecided (Q-08). A run with `--sources google,microsoft` "
                          "produces an inventory with no OSM-derived record")
    if "microsoft" in cfg.sources:
        unresolved.append("Microsoft: the acquired LICENSE file says 'CLDA Permissive 2.0' [sic]; 03 recorded ODbL with a possible "
                          "change NOT VERIFIED; which terms govern release " + ctx["releases"]["microsoft"] + " needs confirmation")
    if "google" in cfg.sources:
        unresolved.append("Google: the CC BY 4.0 / ODbL choice is known only from the catalogue (grade S); no licence text was "
                          "acquired and no choice has been recorded")
    unresolved.append("geoBoundaries: 'Public Domain' is the aggregator's declaration; licensor not established")
    return {"principle": "source records are stored per source with their licence record; derived tables name every source "
                         "that contributed to each row; no redistribution right is claimed for anything",
            "sources": srcs,
            "outputs": {
                "inventory/source_footprints/source=<s>/": "records of exactly one source (LICENCE.json alongside)",
                "inventory/building_candidates/": f"derived from {mixed}; each row has representative_licence_id (licence of "
                                                  "the geometry) and member_licence_ids (every source that contributed)",
                "inventory/candidate_members/, diagnostics/match_pairs/, diagnostics/coverage_flags.parquet":
                    f"derived comparisons between {mixed}; rows carry the source keys of both sides",
                "reference/h3_r9_frame.parquet": "counts per cell derived from all selected sources"},
            "unresolved": unresolved}


# ------------------------------------------------------------------------------------------------
def county_summaries(con, cfg, acc: dict, cov: dict, match: dict) -> dict:
    out = {}
    for key, c in COUNTIES.items():
        base = [r for r in cov["boundary"]["baseline"]["counties"] if r["county_key"] == key][0]
        cand = rows(con, """SELECT count(*) AS total, count(*) FILTER (WHERE review_required) AS review_required,
                                   count(*) FILTER (WHERE n_sources = 3) AS three_sources, count(*) FILTER (WHERE n_sources = 2) AS two_sources,
                                   count(*) FILTER (WHERE n_sources = 1) AS one_source,
                                   count(*) FILTER (WHERE county_relation = 'crosscheck_extent_only') AS crosscheck_extent_only,
                                   count(*) FILTER (WHERE county_relation = 'straddles_boundary') AS straddles_boundary,
                                   sum(area_m2) / 1e6 AS representative_footprint_area_km2
                            FROM candidate WHERE county_key = ?""", [key])[0]
        out[key] = {
            "county": c["name"], "county_key": key, "boundary": {"source": "geoBoundaries (operational baseline, not legally "
                                                                           "authoritative)", "iso": c["iso"],
                                                                 "shape_id": base["shape_id"], "area_km2": base["area_km2"]},
            "source_footprints": {r["source_key"]: r["included"] for r in acc["by_county_and_source"] if r["county_key"] == key},
            "source_accounting": [r for r in acc["by_county_and_source"] if r["county_key"] == key],
            "candidates": {**cand,
                           "by_status": rows(con, "SELECT candidate_status, count(*) AS n FROM candidate WHERE county_key = ? "
                                                  "GROUP BY 1 ORDER BY 1", [key]),
                           "by_representative_source": rows(con, "SELECT representative_source_key AS source_key, count(*) AS n "
                                                                 "FROM candidate WHERE county_key = ? GROUP BY 1 ORDER BY 1", [key]),
                           "by_provisional_stratum": rows(con, "SELECT stratum_provisional, count(*) AS n FROM candidate "
                                                               "WHERE county_key = ? GROUP BY 1 ORDER BY 1", [key]),
                           "density_per_km2_baseline": round((cand["total"] - cand["crosscheck_extent_only"]) / base["area_km2"], 2)},
            "sampling_frame": rows(con, """SELECT stratum_provisional, count(*) AS h3_r9_cells, sum(n_candidates) AS candidates
                                           FROM h3_frame WHERE county_key = ? GROUP BY 1 ORDER BY 1""", [key]),
            "source_data_coverage": [r for r in cov["source_data_coverage"] if r["county_key"] == key],
            "cross_source_agreement": [r for r in match["cross_source_agreement"] if r["county_key"] == key],
            "duplicates_within_source": [r for r in match["within_source_duplicate_diagnostic"]["rows"] if r["county_key"] == key],
            "possible_merged_footprints": [r for r in match["possible_merged_footprints"]["rows"] if r["county_key"] == key],
            "review_reasons": [r for r in match["candidate_review_reasons"] if r["county_key"] == key],
            "independently_validated_completeness": "NOT_VERIFIED",
        }
    return out


def performance(run, ctx: dict, total_seconds: float, work_bytes: int, outputs: list[dict]) -> dict:
    from .pipeline import env_info
    st = run.state["stages"]
    rows_read = sum(r["rows_read"] for r in ctx["accounting"])
    included = sum(r["included"] for r in ctx["accounting"])
    ingest_s = sum(v.get("seconds", 0) for k, v in st.items() if k.startswith("ingest:")) or None
    match_s = st.get("matching", {}).get("seconds")
    return {
        "environment": {**env_info(), "class": "DEV — developer machine; not SRV-REF (05 §1.2)"},
        "limits": {"duckdb_memory_limit": run.cfg.memory_limit, "duckdb_threads": run.cfg.threads,
                   "spill": "DuckDB temp_directory inside the execution's work/ directory"},
        "total_seconds": round(total_seconds, 1),
        "raw_hashing_seconds": ctx["raw_snapshot_seconds"],
        "stages": {k: {"seconds": v.get("seconds"), "process_peak_rss_mb_at_end": v.get("peak_rss_mb"),
                       "attempts": v.get("attempts")} for k, v in st.items()},
        "process_peak_rss_mb": max(v.get("peak_rss_mb") or 0 for v in st.values()),
        "volumes": {"source_records_read": rows_read, "source_footprints_included": included,
                    "match_pairs": ctx["matching"]["pairs"],
                    "output_bytes": sum(o["bytes"] for o in outputs), "work_database_peak_bytes": work_bytes},
        "throughput": {"ingest_records_read_per_second": round(rows_read / ingest_s) if ingest_s else None,
                       "matching_included_footprints_per_second": round(included / match_s) if match_s else None,
                       "end_to_end_included_footprints_per_second": round(included / total_seconds) if total_seconds else None},
        "targets": {"05 §5.3 county-wide footprint matching": {
            "target": "≤ 6 h per full re-match on one 16-vCPU worker (provisional, NOT MEASURED on SRV-REF)",
            "measured_here": f"{match_s} s for the matching stage on this DEV machine",
            "status": "NOT_VERIFIED on the reference environment; DEV measurement recorded"},
            "05 §5.1 volume": "estimate 1.5–4 M buildings; this run's included source footprints and candidates are the "
                              "first measured re-baseline (see summary.json)"},
        "bounded_processing": ["raw files are streamed once per source file (two scans of the OSM PBF node section)",
                               "all joins are set-based (R-tree spatial joins per county); no per-record queries",
                               "memory is capped by the DuckDB memory limit with spill to disk; OSM way assembly is chunked",
                               "candidate clustering is bounded to 64 label-propagation iterations and fails loudly beyond"],
    }


# ------------------------------------------------------------------------------------------------
def _table(headers: list[str], data: list[list]) -> str:
    def fmt(v):
        if isinstance(v, float):
            return f"{v:,.4f}" if abs(v) < 10 else f"{v:,.1f}"
        if isinstance(v, int):
            return f"{v:,}"
        return "—" if v is None else str(v)
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    lines += ["| " + " | ".join(fmt(v) for v in r) + " |" for r in data]
    return "\n".join(lines)


def render_markdown(summary, acc, cov, geom, match, lic, counties) -> str:
    md = [f"# M4 building inventory — run `{summary['execution_id']}`", "",
          f"`processing_run_id`: `{summary['processing_run_id']}`", "",
          "> Candidate inventory from unvalidated public sources. **Empirical quality: NOT_VERIFIED** — "
          "no independent reference sample exists. Source-to-source agreement below is not accuracy.", "",
          "## Source accounting", "",
          _table(["source", "records read", "outside extent", "exact duplicates", "same-key variants", "excluded (reason)",
                  "included", "unaccounted"],
                 [[r["source_key"], r["rows_read"], r["outside_processing_extent"], r["exact_duplicate_in_source"],
                   r["variant_of_footprint_in_source"], r["excluded_with_reason"], r["included"], r["unaccounted"]]
                  for r in acc["by_source"]]), "",
          _table(["source", "exclusion reason", "records"], [[r["source_key"], r["reason"], r["n"]] for r in acc["exclusion_reasons"]])
          if acc["exclusion_reasons"] else "No individually excluded records.", "",
          "## Counties", ""]
    for key, c in counties.items():
        cd = c["candidates"]
        md += [f"### {c['county']} ({c['boundary']['iso']}, {c['boundary']['area_km2']:,.1f} km² baseline)", "",
               _table(["source", "in extent", "included", "below min area", "within", "straddles boundary", "cross-check extent only"],
                      [[r["source_key"], r["in_extent_records"], r["included"], r["excluded_below_min_area"], r["within_baseline"],
                        r["straddles_baseline_boundary"], r["crosscheck_extent_only"]] for r in c["source_accounting"]]), "",
               f"Candidates: **{cd['total']:,}** ({cd['three_sources']:,} three-source, {cd['two_sources']:,} two-source, "
               f"{cd['one_source']:,} single-source); review required: {cd['review_required']:,}; "
               f"density {cd['density_per_km2_baseline']:,} per km².", "",
               _table(["source", "other source", "footprints", "with likely-same link", "share", "no overlap"],
                      [[r["source_key"], r["other_source_key"], r["footprints"], r["with_likely_same"], r["share_with_likely_same"],
                        r["no_overlap"]] for r in c["cross_source_agreement"]]), "",
               "Independently validated completeness: **NOT_VERIFIED**.", ""]
    md += ["## Coverage", ""]
    for k, v in cov["statement"].items():
        md.append(f"- **{k}** — {v['status']}: {v['meaning']}")
    md += ["", "Gaps:" if cov["gaps"] else "No acquisition gaps found.", *[f"- {g}" for g in cov["gaps"]], "",
           "## Geometry validation", "", f"Status: **{geom['status']}**", "",
           _table(["source", "in extent", "invalid in source (repaired)", "multipart", "below min area", "invalid after", "median m²"],
                  [[r["source_key"], r["in_extent_records"], r["invalid_in_source_repaired"], r["multipart"],
                    r["excluded_below_min_area"], r["invalid_after_normalisation"], r["median_area_m2"]] for r in geom["per_source"]]), "",
           "## Duplicate and merge diagnostics (INFORMATIONAL)", "",
           _table(["county", "source", "footprints", "likely-duplicate pairs", "rate"],
                  [[r["county_key"], r["source_key"], r["included_footprints"], r["likely_duplicate_pairs"], r["duplicate_pair_rate"]]
                   for r in match["within_source_duplicate_diagnostic"]["rows"]]), "",
           _table(["county", "source", "covers ≥2 of", "flagged footprints"],
                  [[r["county_key"], r["source_key"], r["other_source_key"], r["flagged_footprints"]]
                   for r in match["possible_merged_footprints"]["rows"]]), "",
           "## Licensing — unresolved", "", *[f"- {u}" for u in lic["unresolved"]], ""]
    return "\n".join(md)
