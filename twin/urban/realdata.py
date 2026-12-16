"""M11 — a READ-ONLY real-data computation over genuine files, outside every database.

    python -m PE.twin.urban.realdata <M4_RUN_OR_SAMPLE_DIR> --county nairobi --bbox W,S,E,N \
        --at 2026-12-21T09:00:00Z --date 2026-12-21 --out <summary.json>

    python -m PE.twin.urban.realdata tiles <M6_TILES_DIR> --terrain <M6_TERRAIN_DIR> --county nairobi \
        --bbox W,S,E,N --at … --date … --out <summary.json>        one area over the COMPLETE M6 candidate geometry
    python -m PE.twin.urban.realdata census <M6_TILES_DIR> --at … --out <summary.json>
                                                                     every leaf tile: counts vs the manifest, and the
                                                                     shadow of every source-height building

The `tiles` / `census` modes read the M6 leaf tiles (twin/urban/candidates.py) and the M6 terrain as a surface model
(twin/urban/surface.py); the original mode below reads an M4 run directory (today only the 120k sample survives).

It reads an M4 inventory output (format pe-m4-inventory/2: building candidates, their members and the source
footprints) with pyarrow, re-hashes every file it reads against the run manifest, and runs the M11 analyses
(twin/urban/analysis.py) on the candidates in a small bounding box: separation, shadows at an instant and direct-sun
hours at the bbox centre. It writes a SUMMARY — counts, quality labels, downgrade reasons and distance statistics — and
never writes footprint geometry (the footprint sources' distribution is not cleared; owner decision D-4 open).

What it is evidence of: that the M11 gates and labels behave as specified on REAL third-party geometry. It is never
accuracy or validation evidence, and the buildings are M4 candidates, not admitted identities — every result is at best
`not_verified` (contract.identity_gate), heights are the unverified source statements (OSM `height`, Microsoft
`height`) with no σ, positional accuracy is not assessed, and the terrain is the flat-plane assumption (only a DSM
exists).
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import statistics
import sys
import time
from pathlib import Path

from . import analysis as A
from . import contract as C
from . import geometry as G

SOURCES = ("google", "microsoft", "osm")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _verified(run: Path, manifest: dict, rel: str, checked: list) -> Path:
    p = run / rel
    want = next((o["sha256"] for o in manifest.get("outputs", []) if o.get("path") == rel), None)
    got = _sha256(p)
    checked.append({"path": rel, "sha256": got, "manifest_sha256": want, "match": got == want})
    if want is None or got != want:
        raise SystemExit(f"refused: {rel} does not match its run-manifest SHA-256 (got {got}, manifest {want})")
    return p


def load_buildings(run: Path, county: str, bbox: tuple, checked: list) -> tuple:
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    from PE.twin.tiles3d import heights as H
    from PE.twin.tiles3d import wkb

    manifest_path = run / "run-manifest.json"
    manifest = json.loads(manifest_path.read_text())
    w, s, e, n = bbox
    cands = pq.read_table(_verified(run, manifest, f"inventory/building_candidates/county={county}.parquet", checked),
                          columns=["candidate_id", "centroid_lon", "centroid_lat", "candidate_status", "representative_source_id",
                                   "representative_licence_id", "height_m", "height_status", "identity_status",
                                   "processing_run_id", "geometry"])
    mask = pc.and_(pc.and_(pc.greater_equal(cands["centroid_lon"], w), pc.less_equal(cands["centroid_lon"], e)),
                   pc.and_(pc.greater_equal(cands["centroid_lat"], s), pc.less_equal(cands["centroid_lat"], n)))
    cands = cands.filter(mask).to_pylist()
    ids = {c["candidate_id"] for c in cands}
    members = pq.read_table(_verified(run, manifest, f"inventory/candidate_members/county={county}.parquet", checked),
                            columns=["candidate_id", "footprint_id", "source_key"]).to_pylist()
    by_cand: dict = {}
    for m in members:
        if m["candidate_id"] in ids:
            by_cand.setdefault(m["candidate_id"], []).append(m)
    wanted = {m["footprint_id"] for ms in by_cand.values() for m in ms}
    src_height: dict = {}
    for src in SOURCES:
        rel = f"inventory/source_footprints/source={src}/county={county}.parquet"
        t = pq.read_table(_verified(run, manifest, rel, checked), columns=["footprint_id", "source_height_m"])
        t = t.filter(pc.is_in(t["footprint_id"], value_set=pa.array(sorted(wanted), type=pa.string())))
        for r in t.to_pylist():
            src_height[r["footprint_id"]] = (src, r["source_height_m"])
    out = []
    for c in sorted(cands, key=lambda c: c["candidate_id"]):
        polys = wkb.polygons(c["geometry"])
        geom = {"type": "MultiPolygon", "coordinates": [[[list(map(float, pt)) for pt in ring] for ring in poly] for poly in polys]}
        stated = [(src_height.get(m["footprint_id"]) or (None, None)) for m in by_cand.get(c["candidate_id"], [])]
        values = [h for _, h in stated if h is not None]
        hm, kind, _levels, note = H.decide(values, [], 3.0, 400.0)
        height = None
        if kind == "source_reported":
            srcs = sorted({sname for sname, h in stated if h is not None})
            height = {"value_m": hm, "sigma_m": None, "height_kind": "source_reported",
                      "source": "+".join(srcs) + " source height attribute (unverified)"}
        out.append({"id": c["candidate_id"], "geometry": geom,
                    "identity": {"status": "not_admitted", "admitted": False, "synthetic": False,
                                 "m4_identity_status": c["identity_status"]},
                    "height": height, "height_note": note, "positional": {"rmse_m": None, "basis": None},
                    "provenance": {"processing_run_id": c["processing_run_id"], "candidate_status": c["candidate_status"],
                                   "representative_source_id": c["representative_source_id"],
                                   "licence_id": c["representative_licence_id"]}})
    return out, {"manifest_sha256": _sha256(manifest_path), "processing_run_id": manifest.get("processing_run_id"),
                 "execution_id": manifest.get("execution_id"), "sample": bool(manifest.get("sample"))}


def _distance_to_point_m(frame, b: dict) -> float:
    """Distance from the frame origin to a building's footprint boundary (0 inside)."""
    best = float("inf")
    for p in G.polygons_from_geojson(b["geometry"]):
        poly = frame.polygon_xy(p)
        if G.point_in_polygon((0.0, 0.0), poly):
            return 0.0
        best = min(best, min(G.point_segment_distance((0.0, 0.0), a, c) for ring in poly for a, c in G.edges(ring)))
    return best


def _qcount(items) -> dict:
    out = {q: 0 for q in C.QUALITIES}
    for i in items:
        out[i["quality"]] += 1
    return out


def _reasons(items) -> dict:
    out: dict = {}
    for i in items:
        for r in i["quality_reasons"]:
            out[r] = out.get(r, 0) + 1
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


def run(run_dir: Path, county: str, bbox: tuple, at: dt.datetime, day: dt.date) -> dict:
    checked: list = []
    t0 = time.perf_counter()
    buildings, man = load_buildings(run_dir, county, bbox, checked)
    t_load = time.perf_counter() - t0
    t0 = time.perf_counter()
    sep = A.separation(buildings, max_distance_m=20.0)
    t_sep = time.perf_counter() - t0
    t0 = time.perf_counter()
    sh = A.shadows(buildings, at)
    t_sh = time.perf_counter() - t0
    lon, lat = (bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2
    frame = G.LocalFrame(lon, lat)
    near = [b for b in buildings if _distance_to_point_m(frame, b) <= 250.0]
    t0 = time.perf_counter()
    sun = A.sunlight_hours(lon, lat, day, near, radius_m=250.0)
    t_sun = time.perf_counter() - t0
    dists = sorted(p["distance_m"] for p in sep["pairs"])
    heights = [b for b in buildings if b["height"]]
    return {
        "evidence_class": "REAL third-party footprint geometry (M4 candidates — NOT admitted identities); engineering "
                          "evidence of the M11 gates and labels; never accuracy or validation evidence",
        "input": {"run_dir": str(run_dir), "county": county, "bbox": list(bbox), **man, "files_rehashed": checked},
        "buildings": {"candidates_in_bbox": len(buildings), "with_source_reported_height": len(heights),
                      "with_height_sigma": 0, "with_positional_rmse": 0, "admitted": 0},
        "separation": {"pairs_within_20m": len(sep["pairs"]), "truncated": sep["truncated"], "overall_quality": sep["quality"],
                       "quality_counts": _qcount(sep["pairs"]), "reasons": _reasons(sep["pairs"]),
                       "distance_m_min": dists[0] if dists else None,
                       "distance_m_median": statistics.median(dists) if dists else None,
                       "touching_or_overlapping_pairs": sum(1 for p in sep["pairs"] if p["touching_or_overlapping"]),
                       "resolutions_m": sorted({p["resolution_m"] for p in sep["pairs"]}),
                       "measurement_kind": sep["measurement_kind"], "legal_status": sep["legal_status"]},
        "shadow": {"at": sh.get("at"), "sun": sh.get("sun"), "overall_quality": sh["quality"],
                   "quality_counts": _qcount(sh["features"]), "reasons": _reasons(sh["features"]),
                   "with_shadow_vector": sum(1 for f in sh["features"] if f["shadow_length_m"] is not None),
                   "terrain": sh.get("terrain"), "lod": C.LOD, "measurement_kind": sh["measurement_kind"],
                   "legal_status": sh["legal_status"]},
        "sunlight_at_bbox_centre": {k: sun.get(k) for k in ("point", "date", "sun_above_horizon_hours", "direct_sun_hours",
                                                            "buildings_considered", "buildings_without_usable_height",
                                                            "quality", "quality_reasons", "measurement_kind",
                                                            "legal_status")},
        "durations_s": {"load_and_rehash": round(t_load, 3), "separation": round(t_sep, 3), "shadows": round(t_sh, 3),
                        "sunlight": round(t_sun, 3)},
        "geometry_written": False,
    }


# ---- the M6 candidate geometry (complete three-county output) ------------------------------------------------------
def _stats(values) -> dict:
    v = sorted(values)
    if not v:
        return {"n": 0}
    q = lambda f: v[min(len(v) - 1, int(round(f * (len(v) - 1))))]  # noqa: E731
    return {"n": len(v), "min": v[0], "p25": q(0.25), "median": q(0.5), "p75": q(0.75), "max": v[-1]}


def _by_input(items, key="quality_by_input") -> dict:
    out: dict = {}
    for i in items:
        for k, q in (i.get(key) or {}).items():
            out.setdefault(k, {qq: 0 for qq in C.QUALITIES})[q] += 1
    return out


def _parts_digest(features) -> str:
    h = hashlib.sha256()
    for f in features:
        if f.get("shadow_parts"):
            h.update(json.dumps([f["id"], f["shadow_parts"]], separators=(",", ":"), default=lambda x: round(x, 7)).encode())
    return h.hexdigest()


def _grid_points(bbox: tuple, n: int) -> list:
    w, s, e, nn = bbox
    return [(w + (e - w) * (i + 0.5) / n, s + (nn - s) * (j + 0.5) / n) for j in range(n) for i in range(n)]


def run_tiles(tiles_root: Path, terrain_root: Path | None, county: str, bbox: tuple, at: dt.datetime, day: dt.date,
              grid_n: int = 5, height_points: int = 10) -> dict:
    """One representative area over the M6 candidate geometry: read, then every M11 product with its own quality."""
    from . import candidates as K
    from . import surface as SF
    src = K.CandidateTiles(tiles_root)
    t0 = time.perf_counter()
    buildings, read = src.buildings_in_bbox(bbox)
    t_read = time.perf_counter() - t0
    lims = (K.FOOTPRINT_NOTE,)
    t0 = time.perf_counter()
    sep = A.separation(buildings, max_distance_m=20.0, max_pairs=10 ** 7, extra_limitations=lims)
    t_sep = time.perf_counter() - t0
    t0 = time.perf_counter()
    sh = A.shadows(buildings, at, extra_limitations=lims)
    t_sh = time.perf_counter() - t0
    # sunlight: a regular grid over the area, plus points 2 m south of buildings that have a source height
    frame0 = G.LocalFrame((bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2)
    pts = [("grid", p) for p in _grid_points(bbox, grid_n)]
    for b in [b for b in buildings if b["height"]][:height_points]:
        poly = frame0.polygon_xy(G.polygons_from_geojson(b["geometry"])[0])
        x0, y0, x1, y1 = G.bbox(poly)
        pts.append(("south_of_source_height_building", frame0.to_lonlat((x0 + x1) / 2, y0 - 2.0)))
    t0 = time.perf_counter()
    sun_out = []
    for kind, (lon, lat) in pts:
        fr = G.LocalFrame(lon, lat)
        near = [b for b in buildings if _distance_to_point_m(fr, b) <= 250.0]
        r = A.sunlight_hours(lon, lat, day, near, radius_m=250.0, extra_limitations=lims)
        # a point within 250 m of the bbox edge may have unread casters outside the bbox: recorded, not hidden
        r["_kind"] = kind
        r["_edge"] = min(abs(lon - bbox[0]) * fr.kx, abs(bbox[2] - lon) * fr.kx, abs(lat - bbox[1]) * fr.ky,
                         abs(bbox[3] - lat) * fr.ky) < 250.0
        sun_out.append(r)
    t_sun = time.perf_counter() - t0
    surf = None
    if terrain_root is not None:
        sf = SF.Surface(terrain_root)
        samples = [sf.sample(lon, lat) for lon, lat in _grid_points(bbox, grid_n)]
        diffs = [round(x["scene_surface_h_m"] - x["dsm_elevation_m"], 2) for x in samples
                 if x["dsm_elevation_m"] is not None and x.get("scene_surface_h_m") is not None]
        surf = {"provenance": sf.provenance(), "samples": len(samples), "quality_counts": _qcount(samples),
                "surface_kind": C.DSM_NOT_DTM, "used_as_ground": False,
                "dsm_elevation_m": _stats([x["dsm_elevation_m"] for x in samples if x["dsm_elevation_m"] is not None]),
                "scene_surface_h_minus_dsm_H_m": _stats(diffs),
                "reasons": _reasons(samples)}
    dists = [p["distance_m"] for p in sep["pairs"]]
    with_h = [f for f in sh["features"] if f["shadow_length_m"] is not None]
    computed = [r for r in sun_out if r["direct_sun_hours"] is not None]
    blocked = [r for r in sun_out if r["direct_sun_hours"] is None]
    centre = A.sun_answer(at, (bbox[1] + bbox[3]) / 2, (bbox[0] + bbox[2]) / 2)
    return {
        "evidence_class": "REAL derived candidate geometry (M6 leaf tiles of M4 run m4run-315a9a014dfc261d) — "
                          "real-data PROCESSING evidence of the M11 gates and labels; never accuracy or validation "
                          "evidence; candidates are NOT admitted identities; D-4 internal engineering use only",
        "input": {"source": src.provenance(), "county": county, "bbox": list(bbox),
                  "leaf_tiles_read": read["leaf_tiles_read"],
                  "tiles": [{"uri": t["uri"], "sha256": t["sha256"], "features": t["features"]} for t in read["tiles"]]},
        "candidates": {"in_leaf_tiles_read": read["candidates_in_tiles_read"], "meeting_bbox": len(buildings),
                       "duplicates_dropped": read["duplicates_dropped"],
                       "by_county_partition": {c: sum(1 for b in buildings if b["county"] == c)
                                               for c in sorted({b["county"] for b in buildings})},
                       "identity": {"admitted": 0, "not_admitted": sum(1 for b in buildings if not b["identity"]["admitted"]),
                                    "id_kind": "candidate_id (never wsp_id)"},
                       "heights_used_source_reported": read["source_reported_heights"],
                       "nominal_heights_never_used": read["nominal_heights"],
                       "source_height_m": _stats([b["height"]["value_m"] for b in buildings if b["height"]]),
                       "with_height_sigma": 0, "with_positional_rmse": 0},
        "sun_at_centre": {"at": centre["at"], "sun": centre["sun"], "quality": centre["quality"],
                          "quality_reasons": centre["quality_reasons"]},
        "separation": {"max_distance_m": 20.0, "pairs": len(sep["pairs"]), "overall_quality": sep["quality"],
                       "quality_counts": _qcount(sep["pairs"]), "quality_by_input": _by_input(sep["pairs"]),
                       "reasons": _reasons(sep["pairs"]), "distance_m": _stats(dists),
                       "touching_or_overlapping_pairs": sum(1 for p in sep["pairs"] if p["touching_or_overlapping"]),
                       "resolutions_m": sorted({p["resolution_m"] for p in sep["pairs"]}),
                       "nearest_neighbour_m": _stats([x["distance_m"] for x in sep["nearest"]]),
                       "legal_status": sep["legal_status"]},
        "shadow": {"at": sh.get("at"), "sun": sh.get("sun"), "overall_quality": sh["quality"],
                   "quality_counts": _qcount(sh["features"]), "height_quality_counts": sh.get("height_quality_counts"),
                   "quality_by_input": _by_input(sh["features"]), "reasons": _reasons(sh["features"]),
                   "with_shadow_polygon": len(with_h),
                   "shadow_polygon_quality_counts": _qcount(with_h),
                   "shadow_polygon_height_quality": _by_input(with_h).get("height"),
                   "shadow_length_m": _stats([f["shadow_length_m"] for f in with_h]),
                   "shadow_parts_sha256": _parts_digest(sh["features"]), "terrain": sh.get("terrain"),
                   "legal_status": sh["legal_status"]},
        "sunlight": {"date": day.isoformat(), "points": len(sun_out),
                     "points_by_kind": {k: sum(1 for r in sun_out if r["_kind"] == k) for k in sorted({r["_kind"] for r in sun_out})},
                     "points_within_250m_of_bbox_edge": sum(1 for r in sun_out if r["_edge"]),
                     "quality_counts": _qcount(sun_out), "quality_by_input": _by_input(sun_out),
                     "reasons": _reasons(sun_out),
                     "direct_sun_hours_computed": _stats([r["direct_sun_hours"] for r in computed]),
                     "blocked_bounds_min_h": _stats([r["direct_sun_hours_bounds"]["min"] for r in blocked
                                                     if r.get("direct_sun_hours_bounds")]),
                     "blocked_bounds_max_h": _stats([r["direct_sun_hours_bounds"]["max"] for r in blocked
                                                     if r.get("direct_sun_hours_bounds")]),
                     "sun_above_horizon_h": _stats([r["sun_above_horizon_hours"] for r in sun_out]),
                     "rule": C.UNKNOWN_HEIGHT_RULE,
                     "note": "points within 250 m of the bbox edge may have casters outside the area read: their "
                             "values are among the modelled footprints only (stated limitation)"},
        "setbacks": {k: v for k, v in A.parcel_distances(buildings, []).items() if k in ("quality", "quality_reasons")},
        "privacy": dict(zip(("status", "quality", "quality_reasons"), C.privacy_gate({}))),
        "surface_dsm": surf,
        "durations_s": {"read_tiles": round(t_read, 3), "separation": round(t_sep, 3), "shadows": round(t_sh, 3),
                        "sunlight": round(t_sun, 3)},
        "geometry_written": False,
    }


def run_census(tiles_root: Path, at: dt.datetime) -> dict:
    """The whole M6 output: every leaf tile read and counted; the shadow of EVERY source-height building at `at`."""
    from . import candidates as K
    src = K.CandidateTiles(tiles_root)
    shadow_feats: list = []
    per_county_shadow: dict = {}

    def on_tile(county, uri, t, abs_m):
        hk = t.table["height_kind"]
        ks = [k for k in range(t.count) if hk[k] == K.HEIGHT_SOURCE_REPORTED]
        if not ks:
            return
        fps = K.footprints(t, abs_m, only=set(ks))
        recs = [src._record(county, uri, t, k, fps[k]) for k in ks if k in fps]
        out = A.shadows(recs, at)
        for f in out["features"]:
            f.pop("inputs", None)
            shadow_feats.append({"quality": f["quality"], "quality_by_input": f["quality_by_input"],
                                 "shadow_length_m": f["shadow_length_m"], "quality_reasons": f["quality_reasons"]})
            per_county_shadow.setdefault(county, []).append(f["quality"])

    t0 = time.perf_counter()
    census = src.census(on_tile=on_tile)
    took = time.perf_counter() - t0
    inv = src.inventory()
    return {
        "evidence_class": "REAL derived candidate geometry, whole M6 output — processing evidence; aggregates only",
        "source": src.provenance(), "census": census,
        "equals_manifest": {"candidates": census["candidates"] == src.manifest["totals"]["buildings"],
                            "leaf_tiles": census["leaf_tiles"] == src.manifest["totals"]["leaf_tiles"],
                            "per_county": {c: v["equals_manifest"] for c, v in census["counties"].items()},
                            "distinct_refs_equal_candidates": census["distinct_building_refs_all"] == census["candidates"]},
        "county_inventory_manifest": inv,
        "county_note": K.COUNTY_PARTITION_NOTE,
        "shadow_of_every_source_height_building": {
            "at": at.astimezone(dt.timezone.utc).isoformat(), "buildings": len(shadow_feats),
            "quality_counts": _qcount(shadow_feats), "quality_by_input": _by_input(shadow_feats),
            "per_county_counts": {c: {q: v.count(q) for q in C.QUALITIES} for c, v in sorted(per_county_shadow.items())},
            "shadow_length_m": _stats([f["shadow_length_m"] for f in shadow_feats if f["shadow_length_m"] is not None]),
            "reasons": _reasons(shadow_feats)},
        "wards": {"quality": C.UNAVAILABLE, "reason": "no admitted ward boundary exists (the ADM3 file is not authorised "
                                                      "and is never used): ward indicators unavailable — never zero"},
        "duration_s": round(took, 1), "geometry_written": False}


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("tiles", "census"):
        return _main_tiles(argv)
    ap = argparse.ArgumentParser(prog="python -m PE.twin.urban.realdata", description=__doc__.split("\n\n")[0])
    ap.add_argument("run_dir", type=Path)
    ap.add_argument("--county", required=True, choices=("nairobi", "mombasa", "nakuru"))
    ap.add_argument("--bbox", required=True, help="W,S,E,N (EPSG:4326), at most 0.02° a side")
    ap.add_argument("--at", required=True)
    ap.add_argument("--date", required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    bbox = _bbox(ap, a.bbox)
    if a.out.exists():
        ap.error(f"{a.out} exists: evidence is never overwritten")
    at = dt.datetime.fromisoformat(a.at.replace("Z", "+00:00"))
    summary = run(a.run_dir, a.county, bbox, at, dt.date.fromisoformat(a.date))
    a.out.write_text(json.dumps(summary, indent=1, sort_keys=True, default=str))
    json.dump({k: summary[k] for k in ("buildings", "durations_s")}, sys.stdout, indent=1)
    print()
    return 0


def _bbox(ap, text: str) -> tuple:
    try:
        bbox = tuple(float(v) for v in text.split(","))
    except ValueError:
        ap.error("bbox must be W,S,E,N")
    if len(bbox) != 4 or not (bbox[0] < bbox[2] and bbox[1] < bbox[3]) or bbox[2] - bbox[0] > 0.02 or bbox[3] - bbox[1] > 0.02:
        ap.error("bbox must be W,S,E,N with W < E, S < N, at most 0.02° a side")
    return bbox


def _main_tiles(argv: list) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.twin.urban.realdata {tiles|census}",
                                 description="M11 over the complete M6 candidate geometry (read-only; aggregates only)")
    sub = ap.add_subparsers(dest="mode", required=True)
    t = sub.add_parser("tiles", help="one representative area")
    t.add_argument("tiles_root", type=Path)
    t.add_argument("--terrain", type=Path)
    t.add_argument("--county", required=True, choices=("nairobi", "mombasa", "nakuru"))
    t.add_argument("--bbox", required=True)
    t.add_argument("--at", required=True)
    t.add_argument("--date", required=True)
    t.add_argument("--out", type=Path, required=True)
    c = sub.add_parser("census", help="every leaf tile of the output")
    c.add_argument("tiles_root", type=Path)
    c.add_argument("--at", required=True)
    c.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    if a.out.exists():
        ap.error(f"{a.out} exists: evidence is never overwritten")
    at = dt.datetime.fromisoformat(a.at.replace("Z", "+00:00"))
    if a.mode == "tiles":
        summary = run_tiles(a.tiles_root, a.terrain, a.county, _bbox(ap, a.bbox), at, dt.date.fromisoformat(a.date))
        brief = {k: summary[k] for k in ("candidates", "durations_s")}
    else:
        summary = run_census(a.tiles_root, at)
        brief = {"equals_manifest": summary["equals_manifest"], "duration_s": summary["duration_s"]}
    a.out.write_text(json.dumps(summary, indent=1, sort_keys=True, default=str))
    json.dump(brief, sys.stdout, indent=1, default=str)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
