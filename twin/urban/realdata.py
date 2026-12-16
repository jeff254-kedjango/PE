"""M11 — a READ-ONLY real-data computation over genuine files, outside every database.

    python -m PE.twin.urban.realdata <M4_RUN_OR_SAMPLE_DIR> --county nairobi --bbox W,S,E,N \
        --at 2026-12-21T09:00:00Z --date 2026-12-21 --out <summary.json>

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


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.twin.urban.realdata", description=__doc__.split("\n\n")[0])
    ap.add_argument("run_dir", type=Path)
    ap.add_argument("--county", required=True, choices=("nairobi", "mombasa", "nakuru"))
    ap.add_argument("--bbox", required=True, help="W,S,E,N (EPSG:4326), at most 0.02° a side")
    ap.add_argument("--at", required=True)
    ap.add_argument("--date", required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    bbox = tuple(float(v) for v in a.bbox.split(","))
    if len(bbox) != 4 or not (bbox[0] < bbox[2] and bbox[1] < bbox[3]) or bbox[2] - bbox[0] > 0.02 or bbox[3] - bbox[1] > 0.02:
        ap.error("bbox must be W,S,E,N with W < E, S < N, at most 0.02° a side")
    if a.out.exists():
        ap.error(f"{a.out} exists: evidence is never overwritten")
    at = dt.datetime.fromisoformat(a.at.replace("Z", "+00:00"))
    summary = run(a.run_dir, a.county, bbox, at, dt.date.fromisoformat(a.date))
    a.out.write_text(json.dumps(summary, indent=1, sort_keys=True, default=str))
    json.dump({k: summary[k] for k in ("buildings", "durations_s")}, sys.stdout, indent=1)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
