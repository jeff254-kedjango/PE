"""County-wide Sentinel-1 frame and coverage planning (M7 §4.1) — catalogue metadata only.

    cd InSAR-Final-main/backend
    # 1. catalogue snapshot: small HTTPS metadata queries to the ASF search API (anonymous; no
    #    Earthdata account, no product download). One GeoJSON per county + catalogue.json.
    python -m scripts.frame_plan fetch --county-boundaries ADM1.zip::geoBoundaries-KEN-ADM1.geojson \
        --start 2024-12-01 --end 2026-12-01 --out SNAPSHOT_DIR
    # 2. the plan — OFFLINE, from the snapshot (its SHA-256s and retrieval times go into the plan)
    python -m scripts.frame_plan plan --catalogue SNAPSHOT_DIR \
        --county-boundaries ADM1.zip::geoBoundaries-KEN-ADM1.geojson \
        --ward-boundaries ADM3.zip::geoBoundaries-KEN-ADM3.geojson --out PLAN_DIR
    python -m scripts.frame_plan verify PLAN_DIR          # re-hash every file against MANIFEST.json

What the plan is — and is not
  * It is built from ACQUISITION METADATA of the ASF catalogue (scene footprints, relative orbit,
    flight direction, start time, platform) and from the county / ward boundaries it is given. It
    says which tracks see which county and ward, how often, with which gaps, and what the existing
    processing chain would need. It is the input of the county stack configuration (scripts/counties.py).
  * It is NOT a coverage result: nothing was downloaded, ordered or processed. Every layer it plans
    is `not_acquired` in the coverage vocabulary of ADR-0009. Coherence, measured-pixel fractions and
    quality cannot be known from a catalogue; the plan never states them.
  * Nothing is invented: a property the catalogue does not carry is reported as missing, a ward no
    track covers is a spatial gap, a stack with fewer than 24 epochs or a gap above 36 days is flagged.

Geometry: areas and fractions are computed with shapely on a local equirectangular projection at the
county's mean latitude (the three counties lie within 1.5 degrees of the equator; the scale error is
below 0.1 %). Scene footprints are the catalogue's four-corner SLC outlines, not burst-level valid
data masks. PROJECTION and FULL_COVER are stated in every plan.

Exit status: 0 done, 1 refused / failed (nothing usable written), 2 usage error.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import statistics
import sys
import urllib.parse
import urllib.request
import zipfile
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterable, Optional

from scripts import counties as C
from scripts import quality as Q

FORMAT = "pe-insar-frame-plan/1"
MANIFEST_FORMAT = "pe-insar-frame-plan-manifest/1"
CATALOGUE_FORMAT = "pe-insar-s1-catalogue/1"
ASF_SEARCH_URL = "https://api.daac.asf.alaska.edu/services/search/param"
ASF_SOURCE = ("Alaska Satellite Facility (ASF DAAC) search API — Copernicus Sentinel-1 acquisition metadata")
QUERY_BASE = {"platform": "Sentinel-1", "processingLevel": "SLC", "beamMode": "IW", "output": "geojson",
              "maxResults": 5000}
MAX_RESPONSE_BYTES = 32 << 20        # a county's two-year catalogue is < 1 MiB; anything larger is refused
# An epoch "fully covers" a unit when at least this fraction of the unit's area lies inside the union
# of that pass's scene footprints (a tolerance for footprint-outline rounding, not a quality claim).
FULL_COVER = 0.999
# hyp3_pipeline.make_pairs chains sequential acquisitions no further apart than this (its default).
PAIR_MAX_DAYS = 24
# Frame numbers of one along-track slice drift by a few units between passes; scenes whose frame
# number is within this distance of a slice's most frequent number are counted as that slice.
SLICE_TOLERANCE = 2
# A track's REGULAR epochs are those whose county coverage is within this of the track's median epoch
# coverage; the others (a pass sliced or cut differently) are listed as irregular and left out of the
# stack's footprint and temporal statistics — an irregular epoch must not erase a stack's footprint.
REGULAR_TOLERANCE = 0.01
PROJECTION = ("local equirectangular at the county's mean latitude (x = lon·cos φ0·111 320 m, "
              "y = lat·110 574 m); areas and fractions only")
PLAN_FILES = ("frame-plan.json", "frame-plan.md", "wards.csv")
REQUIRED_PROPERTIES = ("sceneName", "startTime", "flightDirection", "pathNumber", "orbit", "platform")
OPTIONAL_PROPERTIES = ("frameNumber", "polarization", "beamModeType", "stopTime", "processingLevel")


class Refused(RuntimeError):
    """The inputs cannot support a plan (nothing was written)."""


# ---- small helpers ---------------------------------------------------------------------------------

def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _canonical(obj) -> bytes:
    return (json.dumps(obj, indent=1, sort_keys=True, ensure_ascii=False) + "\n").encode()


def _r(x: float, n: int = 6) -> float:
    return round(float(x), n)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---- boundaries -----------------------------------------------------------------------------------

def read_boundary(spec: str) -> tuple[dict, dict]:
    """A GeoJSON FeatureCollection from `PATH` or `ARCHIVE.zip::member`, with what was read:
    (collection, {"path", "sha256", "bytes", "member", "member_sha256"})."""
    path, _, member = str(spec).partition("::")
    p = Path(path)
    if not p.is_file():
        raise Refused(f"boundary file not found: {p}")
    src = {"path": str(p), "sha256": sha256_file(p), "bytes": p.stat().st_size, "member": member or None,
           "member_sha256": None}
    try:
        if member:
            with zipfile.ZipFile(p) as z:
                raw = z.read(member)
            src["member_sha256"] = sha256_bytes(raw)
        else:
            raw = p.read_bytes()
        doc = json.loads(raw)
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as e:
        raise Refused(f"boundary {spec!r} unreadable: {type(e).__name__}: {e}") from e
    if not isinstance(doc, dict) or doc.get("type") != "FeatureCollection" or not isinstance(doc.get("features"), list):
        raise Refused(f"boundary {spec!r} is not a GeoJSON FeatureCollection")
    return doc, src


def _geom(feature: dict):
    from shapely.geometry import shape
    from shapely.validation import make_valid
    g = shape(feature["geometry"])
    return g if g.is_valid else make_valid(g)


def county_geometries(collection: dict, wanted: Iterable[C.County]) -> dict:
    """{county code: (shapely geometry in lon/lat, feature properties)} — by the boundary's own name."""
    out = {}
    for county in wanted:
        hits = [f for f in collection["features"]
                if (f.get("properties") or {}).get("shapeName") == county.boundary_name]
        if len(hits) != 1:
            raise Refused(f"county boundary: {len(hits)} features named {county.boundary_name!r} (expected exactly 1)")
        out[county.code] = (_geom(hits[0]), dict(hits[0].get("properties") or {}))
    return out


class _Local:
    """The local metric projection of one county (module docstring)."""

    def __init__(self, lat0: float):
        self.kx = math.cos(math.radians(lat0)) * 111_320.0
        self.ky = 110_574.0

    def __call__(self, geom):
        import shapely
        return shapely.transform(geom, lambda xy: xy * (self.kx, self.ky))


def _km2(geom_m) -> float:
    return geom_m.area / 1e6


def assign_wards(wards: dict, county_geoms: dict) -> tuple[dict, dict]:
    """Wards of each county by area: a ward belongs to the county that holds more than half of it
    (the ward file carries no county attribute and is not edge-matched to the county file).
    Returns ({county: [ward dict]}, {county: assignment summary})."""
    import shapely
    feats = wards["features"]
    geoms = [_geom(f) for f in feats]
    tree = shapely.STRtree(geoms)
    out, summary = {}, {}
    for code, (cgeom, _props) in county_geoms.items():
        proj = _Local(cgeom.centroid.y)
        cm = proj(cgeom)
        rows, straddling, in_wards, minority = [], 0, [], []
        for i in sorted(int(i) for i in tree.query(cgeom)):
            wm = proj(geoms[i])
            if wm.is_empty or wm.area <= 0:
                continue
            inside = wm.intersection(cm)
            frac = inside.area / wm.area
            props = feats[i].get("properties") or {}
            if frac <= 0.5:
                if frac >= 0.01:        # a real share of the ward is inside this county, but not most of it
                    minority.append({"ward_id": str(props.get("shapeID") or f"feature-{i}"),
                                     "name": str(props.get("shapeName") or ""),
                                     "area_inside_county_fraction": _r(frac),
                                     "area_inside_county_km2": _r(_km2(inside), 4)})
                continue
            straddle = frac < FULL_COVER
            straddling += straddle
            in_wards.append(inside)
            rows.append({"ward_id": str(props.get("shapeID") or f"feature-{i}"),
                         "name": str(props.get("shapeName") or ""), "area_km2": _r(_km2(wm), 4),
                         "area_inside_county_fraction": _r(frac), "straddles_county_boundary": bool(straddle),
                         "_geom_m": wm})
        rows.sort(key=lambda r: (r["name"], r["ward_id"]))
        covered = shapely.union_all(in_wards).area / cm.area if in_wards else 0.0
        out[code] = rows
        summary[code] = {"wards": len(rows), "wards_straddling_county_boundary": int(straddling),
                         "county_area_inside_assigned_wards_fraction": _r(covered),
                         "wards_partly_inside_not_assigned": sorted(minority, key=lambda m: (m["name"], m["ward_id"])),
                         "rule": "a ward is assigned to the county that contains more than half of its area; wards "
                                 "with 1 – 50 % of their area inside are listed, not assigned"}
    return out, summary


# ---- the catalogue snapshot -----------------------------------------------------------------------

def query_polygon(county_geom) -> str:
    """The WKT sent to the catalogue: the convex hull of the county, simplified outward-safe (a
    superset of the county, so no scene that touches the county can be missed)."""
    hull = county_geom.convex_hull.buffer(0.005).simplify(0.002)
    if not hull.contains(county_geom):                    # simplification must never cut the county
        hull = county_geom.convex_hull.buffer(0.01)
    return hull.wkt


def _http_get(url: str, timeout: float = 120.0) -> bytes:
    if not url.startswith("https://"):
        raise Refused("catalogue queries use HTTPS only")
    req = urllib.request.Request(url, headers={"User-Agent": "insar-frame-plan/1", "Accept": "application/geo+json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:      # noqa: S310  # nosec B310  # the scheme is checked two lines above (https only, else Refused); no file: or custom scheme reaches this call
        if resp.status != 200:
            raise Refused(f"catalogue query failed: HTTP {resp.status}")
        data = resp.read(MAX_RESPONSE_BYTES + 1)
    if len(data) > MAX_RESPONSE_BYTES:
        raise Refused("catalogue response larger than the metadata size limit — refused")
    return data


def fetch_catalogue(out_dir: Path, county_geoms: dict, boundary_src: dict, *, start: str, end: str,
                    url: str = ASF_SEARCH_URL, http_get=_http_get, now=_utc_now) -> dict:
    """Write one `<county>.geojson` per county and `catalogue.json` (queries, retrieval times,
    SHA-256s). `http_get` is injectable (tests never touch the network)."""
    date.fromisoformat(start), date.fromisoformat(end)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    if (out_dir / "catalogue.json").exists():
        raise Refused(f"{out_dir} already holds a catalogue snapshot: snapshots are never overwritten")
    doc = {"format": CATALOGUE_FORMAT, "source": ASF_SOURCE, "url": url, "start": start, "end": end,
           "boundaries_sha256": boundary_src["sha256"], "counties": {}}
    for code in sorted(county_geoms):
        county = C.by_code(code)
        query = {**QUERY_BASE, "start": f"{start}T00:00:00Z", "end": f"{end}T00:00:00Z",
                 "intersectsWith": query_polygon(county_geoms[code][0])}
        raw = http_get(url + "?" + urllib.parse.urlencode(query))
        try:
            n = len(json.loads(raw)["features"])
        except (ValueError, KeyError, TypeError) as e:
            raise Refused(f"{code}: the catalogue did not return a GeoJSON FeatureCollection") from e
        name = f"{code}.geojson"
        (out_dir / name).write_bytes(raw)
        doc["counties"][county.name] = {"file": name, "query": query, "retrieved_utc": now(), "scenes": n,
                                        "sha256": sha256_bytes(raw)}
    (out_dir / "catalogue.json").write_bytes(_canonical(doc))
    return doc


def load_catalogue(snapshot_dir: Path) -> tuple[dict, dict]:
    """(catalogue.json, {county code: [scene features]}) — every file checked against its recorded
    SHA-256 and scene count: an edited or truncated snapshot is refused."""
    snapshot_dir = Path(snapshot_dir)
    try:
        raw = (snapshot_dir / "catalogue.json").read_bytes()
        doc = json.loads(raw)
    except (OSError, ValueError) as e:
        raise Refused(f"catalogue snapshot unreadable: {e}") from e
    if not isinstance(doc, dict) or doc.get("format") != CATALOGUE_FORMAT or not isinstance(doc.get("counties"), dict):
        raise Refused(f"not a {CATALOGUE_FORMAT} snapshot")
    doc["_catalogue_json_sha256"] = sha256_bytes(raw)
    scenes = {}
    for name, meta in doc["counties"].items():
        county = C.by_name(name)
        try:
            data = (snapshot_dir / meta["file"]).read_bytes()
        except (OSError, KeyError, TypeError) as e:
            raise Refused(f"{name}: catalogue file unreadable: {e}") from e
        if sha256_bytes(data) != meta.get("sha256"):
            raise Refused(f"{name}: {meta['file']} does not match the snapshot's SHA-256 (edited or corrupt)")
        feats = json.loads(data).get("features")
        if not isinstance(feats, list) or len(feats) != meta.get("scenes"):
            raise Refused(f"{name}: {meta['file']} holds {len(feats or [])} scenes, the snapshot records {meta.get('scenes')}")
        scenes[county.code] = feats
    return doc, scenes


# ---- planning -------------------------------------------------------------------------------------

def _scene_rows(features: list, problems: list) -> list[dict]:
    rows = []
    for f in features:
        p = f.get("properties") or {}
        missing = [k for k in REQUIRED_PROPERTIES if p.get(k) in (None, "")]
        if missing or not f.get("geometry"):
            problems.append(f"scene {str(p.get('sceneName'))[:80]!r}: no {missing or ['geometry']} — left out")
            continue
        rows.append({"name": p["sceneName"], "date": p["startTime"][:10], "start": p["startTime"],
                     "direction": str(p["flightDirection"]).upper(), "path": int(p["pathNumber"]),
                     "orbit": int(p["orbit"]), "platform": p["platform"], "frame": p.get("frameNumber"),
                     "polarization": p.get("polarization"), "geom": _geom(f)})
    return rows


def _gaps(dates: list[str], limit: int) -> list[dict]:
    out = []
    for a, b in zip(dates, dates[1:]):
        d = (date.fromisoformat(b) - date.fromisoformat(a)).days
        if d > limit:
            out.append({"from": a, "to": b, "days": d})
    return out


def temporal(dates: list[str]) -> dict:
    """Temporal coverage of one epoch list — the facts the ≥ 24-epoch gate and the 36-day gap check
    (scripts/quality.py; 05 §6.6) will be applied to once a stack is processed."""
    dates = sorted(set(dates))
    if not dates:
        return {"epochs": 0, "first": None, "last": None, "span_days": 0, "median_interval_days": None,
                "max_interval_days": None, "interval_days_histogram": {}, "gaps_over_36_days": [],
                "meets_min_epochs": False, "min_epochs": Q.MIN_EPOCHS, "max_gap_days": Q.MAX_GAP_DAYS,
                "sequential_pairs_within_24_days": 0, "network_breaks_over_24_days": []}
    iv = [(date.fromisoformat(b) - date.fromisoformat(a)).days for a, b in zip(dates, dates[1:])]
    return {"epochs": len(dates), "first": dates[0], "last": dates[-1],
            "span_days": (date.fromisoformat(dates[-1]) - date.fromisoformat(dates[0])).days,
            "median_interval_days": statistics.median(iv) if iv else None,
            "max_interval_days": max(iv) if iv else None,
            "interval_days_histogram": {str(k): v for k, v in sorted(Counter(iv).items())},
            "gaps_over_36_days": _gaps(dates, Q.MAX_GAP_DAYS),
            "meets_min_epochs": len(dates) >= Q.MIN_EPOCHS, "min_epochs": Q.MIN_EPOCHS,
            "max_gap_days": Q.MAX_GAP_DAYS,
            # what hyp3_pipeline.make_pairs (sequential pairs, ≤ 24 days) would order, and where its
            # network would be disconnected (MintPy needs one connected network: check_coverage)
            "sequential_pairs_within_24_days": sum(1 for d in iv if 0 < d <= PAIR_MAX_DAYS),
            "network_breaks_over_24_days": _gaps(dates, PAIR_MAX_DAYS)}


def _slices(scenes: list[dict]) -> list[dict]:
    """Along-track slices of one track: frame numbers clustered around the most frequent ones."""
    counts = Counter(s["frame"] for s in scenes if s["frame"] is not None)
    centres: list[int] = []
    for frame, _n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
        if all(abs(frame - c) > SLICE_TOLERANCE for c in centres):
            centres.append(frame)
    centres.sort()
    out = []
    for i, c in enumerate(centres):
        members = [s for s in scenes if s["frame"] is not None and abs(s["frame"] - c) <= SLICE_TOLERANCE
                   and min(centres, key=lambda x: abs(s["frame"] - x)) == c]
        if not members:
            continue
        latest = max(members, key=lambda s: s["start"])
        import shapely
        union = shapely.union_all([s["geom"] for s in members])
        out.append({"slice": chr(ord("a") + i), "nominal_frame": c,
                    "frame_numbers": {str(k): v for k, v in sorted(Counter(s["frame"] for s in members).items())},
                    "scenes": len(members), "epochs": len({s["orbit"] for s in members}),
                    "first": min(s["date"] for s in members), "last": max(s["date"] for s in members),
                    "representative_scene": latest["name"],
                    "representative_footprint_wkt": shapely.to_wkt(latest["geom"], rounding_precision=5),
                    "all_footprints_bounds": [_r(v, 5) for v in union.bounds]})
    return out


def _track_plan(code: str, direction: str, path: int, scenes: list[dict], county_m, proj, wards: list[dict]) -> dict:
    import shapely
    by_orbit: dict[int, list[dict]] = defaultdict(list)
    for s in scenes:
        by_orbit[s["orbit"]].append(s)
    epochs = []
    for orbit, group in by_orbit.items():
        group.sort(key=lambda s: s["start"])
        union_m = proj(shapely.union_all([s["geom"] for s in group]))
        frac = union_m.intersection(county_m).area / county_m.area
        best_single = max(proj(s["geom"]).intersection(county_m).area / county_m.area for s in group)
        epochs.append({"date": group[0]["date"], "orbit": orbit, "scenes": [s["name"] for s in group],
                       "platforms": sorted({s["platform"] for s in group}),
                       "frames": [s["frame"] for s in group], "union_m": union_m,
                       "county_fraction": frac, "best_single_scene_county_fraction": best_single})
    epochs.sort(key=lambda e: (e["date"], e["orbit"]))
    fracs = sorted(e["county_fraction"] for e in epochs)
    median_frac = statistics.median(fracs)
    regular = [e for e in epochs if abs(e["county_fraction"] - median_frac) <= REGULAR_TOLERANCE]
    irregular = [e for e in epochs if abs(e["county_fraction"] - median_frac) > REGULAR_TOLERANCE]
    need_mosaic = [e for e in regular
                   if e["best_single_scene_county_fraction"] < e["county_fraction"] - (1.0 - FULL_COVER)]
    # the stack's footprint: the part of the county inside EVERY regular epoch
    core = county_m
    for e in regular:
        core = core.intersection(e["union_m"])
    core_frac = core.area / county_m.area
    ward_rows = []
    for w in wards:
        wm, area = w["_geom_m"], w["_geom_m"].area
        per = [(e["date"], e["union_m"].intersection(wm).area / area) for e in epochs]
        full_dates = sorted(d for d, f in per if f >= FULL_COVER)
        t = temporal(full_dates)
        fr = [f for _, f in per]
        state = ("plannable" if t["meets_min_epochs"] and not t["gaps_over_36_days"] else
                 "plannable_with_flagged_gaps" if t["meets_min_epochs"] else
                 "insufficient_epochs" if full_dates else
                 "partial_footprint_only" if max(fr, default=0.0) > 0 else "not_covered")
        ward_rows.append({"ward_id": w["ward_id"], "name": w["name"], "epochs_full": t["epochs"],
                          "epochs_partial": sum(1 for f in fr if 0 < f < FULL_COVER),
                          "epochs_none": sum(1 for f in fr if f <= 0),
                          "min_covered_fraction": _r(min(fr, default=0.0)), "max_covered_fraction": _r(max(fr, default=0.0)),
                          "first": t["first"], "last": t["last"], "max_interval_days": t["max_interval_days"],
                          "gaps_over_36_days": len(t["gaps_over_36_days"]), "meets_min_epochs": t["meets_min_epochs"],
                          "planning_state": state})
    slices = _slices(scenes)
    nominal = {s["nominal_frame"] for s in slices if s["epochs"] >= max(2, len(epochs) // 4)}
    off_nominal = sorted({e["date"] for e in epochs
                          if any(f is not None and min((abs(f - n) for n in nominal), default=0) > SLICE_TOLERANCE
                                 for f in e["frames"])})
    t = temporal([e["date"] for e in regular])
    requirements, n_states = [], Counter(r["planning_state"] for r in ward_rows)
    if core_frac < FULL_COVER:
        requirements.append(f"the stack's footprint holds {core_frac * 100:.1f} % of the county: the rest needs "
                            "another track of the same direction (a separate stack with its own look geometry)")
    if need_mosaic:
        requirements.append(
            f"{len(need_mosaic)} of {len(regular)} regular epochs need more than one along-track scene to cover "
            "the stack's footprint: scripts/hyp3_pipeline.py orders such a stack as one InSAR_GAMMA job per "
            "along-track slice a tile needs and epoch pair (job key <direction><path>-<reference date><baseline "
            "days>-<reference frame>), and scripts/mosaic_slices.py mosaics the slices of a tile on a slice seam "
            "at the clip stage — verified with synthetic scenes and rasters only; a real multi-slice order and "
            "mosaic were NOT RUN")
    if irregular:
        requirements.append(f"{len(irregular)} irregular epoch(s) (coverage {min(e['county_fraction'] for e in irregular) * 100:.1f}"
                            f" – {max(e['county_fraction'] for e in irregular) * 100:.1f} % of the county against a median of "
                            f"{median_frac * 100:.1f} %): left out of the stack's footprint and temporal statistics")
    if off_nominal:
        requirements.append(f"{len(off_nominal)} epoch(s) were sliced off the nominal frame position "
                            f"({', '.join(off_nominal[:6])}{'…' if len(off_nominal) > 6 else ''}): pairs with them "
                            "overlap only partly — review before ordering")
    if t["network_breaks_over_24_days"]:
        requirements.append(f"{len(t['network_breaks_over_24_days'])} interval(s) above {PAIR_MAX_DAYS} days: "
                            "sequential pairing (hyp3_pipeline.make_pairs) would leave a disconnected network; "
                            "longer-baseline pairs are needed to bridge them")
    if len({p for e in epochs for p in e["platforms"]}) > 1:
        requirements.append("epochs come from more than one Sentinel-1 unit: cross-platform pairs are assumed by "
                            "the existing pairing (by track only) — NOT VERIFIED for this project")
    core_ll = shapely.transform(core, lambda xy: xy / (proj.kx, proj.ky))
    return {
        "track_id": f"{direction}/{path}", "stack_id": C.stack_id(code, direction, path),
        "flight_direction": direction, "relative_orbit": path,
        "scenes": len(scenes), "platforms": dict(sorted(Counter(s["platform"] for s in scenes).items())),
        "polarizations": dict(sorted(Counter(str(s["polarization"]) for s in scenes).items())),
        "slices": slices,
        "scenes_per_epoch": {str(k): v for k, v in sorted(Counter(len(e["scenes"]) for e in epochs).items())},
        "county_coverage": {
            "epochs": len(epochs), "epochs_regular": len(regular), "epochs_irregular": len(irregular),
            "epoch_fraction_min": _r(fracs[0]), "epoch_fraction_median": _r(median_frac),
            "epoch_fraction_max": _r(fracs[-1]),
            "stack_footprint_fraction": _r(core_frac), "stack_footprint_km2": _r(_km2(core), 3),
            "stack_footprint_wkt": shapely.to_wkt(core_ll.simplify(0.0005), rounding_precision=5),
            "covers_whole_county": bool(core_frac >= FULL_COVER),
            "regular_epochs_needing_more_than_one_scene": len(need_mosaic),
            "scenes_needed_per_regular_epoch": 2 if len(need_mosaic) > len(regular) / 2 else 1,
            "irregular_epochs": [{"date": e["date"], "fraction": _r(e["county_fraction"])} for e in irregular]},
        "temporal": t,
        "epoch_dates_regular": [e["date"] for e in regular],
        "off_nominal_slice_epochs": off_nominal,
        "wards": ward_rows,
        "ward_summary": {k: n_states.get(k, 0) for k in ("plannable", "plannable_with_flagged_gaps",
                                                         "insufficient_epochs", "partial_footprint_only", "not_covered")},
        "processing_requirements": requirements,
        "_core_m": core,
    }


def _county_plan(county: C.County, cgeom, cprops: dict, features: list, wards: list[dict], ward_summary: dict,
                 cat_meta: dict) -> dict:
    import shapely
    from shapely import wkt as _wkt
    problems: list[str] = []
    rows = _scene_rows(features, problems)
    proj = _Local(cgeom.centroid.y)
    county_m = proj(cgeom)
    tracks = []
    by_track: dict[tuple[str, int], list[dict]] = defaultdict(list)
    for s in rows:
        by_track[(s["direction"], s["path"])].append(s)
    for (direction, path), scenes in sorted(by_track.items()):
        tracks.append(_track_plan(county.code, direction, path, scenes, county_m, proj, wards))
    # the query polygon must contain the county, or scenes touching only the missing part were never asked for
    try:
        qfrac = proj(_wkt.loads(cat_meta["query"]["intersectsWith"])).intersection(county_m).area / county_m.area
    except Exception:  # noqa: BLE001 — an unreadable query is reported, not guessed
        qfrac = None
    eligible = [t for t in tracks if t["temporal"]["meets_min_epochs"]]
    overlaps = []
    for i, a in enumerate(tracks):
        for b in tracks[i + 1:]:
            inter = a["_core_m"].intersection(b["_core_m"])
            overlaps.append({"tracks": [a["track_id"], b["track_id"]],
                             "kind": "ascending+descending" if a["flight_direction"] != b["flight_direction"]
                             else f"same direction ({a['flight_direction'].lower()})",
                             "overlap_county_fraction": _r(inter.area / county_m.area),
                             "overlap_km2": _r(_km2(inter), 3)})
    # per ward: the tracks of each direction that see the WHOLE ward on at least 24 epochs
    per_ward = {}
    for w in wards:
        per_ward[w["ward_id"]] = {"ward_id": w["ward_id"], "name": w["name"], "area_km2": w["area_km2"],
                                  "area_inside_county_fraction": w["area_inside_county_fraction"],
                                  "straddles_county_boundary": w["straddles_county_boundary"],
                                  "ascending_tracks": [], "descending_tracks": [],
                                  "ascending_stack": None, "descending_stack": None}
    for t in tracks:
        for r in t["wards"]:
            if r["meets_min_epochs"]:
                per_ward[r["ward_id"]][f"{t['flight_direction'].lower()}_tracks"].append(t["relative_orbit"])
    # stacks per direction: a greedy cover of the wards (most wards first; then the larger footprint,
    # the longer record, the lower orbit number). `required` stacks together serve every ward the
    # direction can serve; `optional` ones are eligible but add no ward.
    stacks, union_dir = [], {}
    for direction in ("ASCENDING", "DESCENDING"):
        key = f"{direction.lower()}_stack"
        cands = [t for t in eligible if t["flight_direction"] == direction]
        served = {t["stack_id"]: {r["ward_id"] for r in t["wards"] if r["meets_min_epochs"]} for t in cands}
        todo, order = set().union(*served.values()) if served else set(), []
        while todo:
            best = max(cands, key=lambda t: (len(served[t["stack_id"]] & todo),
                                             t["county_coverage"]["stack_footprint_fraction"],
                                             t["temporal"]["epochs"], -t["relative_orbit"]))
            gain = served[best["stack_id"]] & todo
            if not gain:
                break
            order.append(best["stack_id"])
            for wid in gain:
                per_ward[wid][key] = best["stack_id"]
            todo -= gain
        required = [t for t in cands if t["stack_id"] in order]
        union_dir[direction] = shapely.union_all([t["_core_m"] for t in required]) if required else None
        for t in sorted((t for t in tracks if t["flight_direction"] == direction), key=lambda t: t["relative_orbit"]):
            tt = t["temporal"]
            role = ("required" if t["stack_id"] in order else "optional" if tt["meets_min_epochs"] else "not_eligible")
            stacks.append({"stack_id": t["stack_id"], "track_id": t["track_id"], "role": role,
                           "selection_order": order.index(t["stack_id"]) + 1 if t["stack_id"] in order else None,
                           "epochs_regular": tt["epochs"], "first": tt["first"], "last": tt["last"],
                           "meets_min_epochs": tt["meets_min_epochs"],
                           "gaps_over_36_days": len(tt["gaps_over_36_days"]),
                           "stack_footprint_fraction": t["county_coverage"]["stack_footprint_fraction"],
                           "scenes_needed_per_regular_epoch": t["county_coverage"]["scenes_needed_per_regular_epoch"],
                           "wards_meeting_min_epochs": len(served.get(t["stack_id"], ())),
                           "wards_assigned": sum(1 for w in per_ward.values() if w[key] == t["stack_id"]),
                           "reason": ("serves wards no earlier-selected stack of this direction serves" if role == "required"
                                      else "meets the epoch requirement but adds no ward to the required stacks" if role == "optional"
                                      else f"fewer than {Q.MIN_EPOCHS} regular epochs")})
    for w in per_ward.values():
        a, d = bool(w["ascending_tracks"]), bool(w["descending_tracks"])
        w["planning_state"] = ("ascending+descending" if a and d else "ascending_only" if a
                               else "descending_only" if d else "no_stack_with_24_epochs")
    ward_states = Counter(w["planning_state"] for w in per_ward.values())
    ua, ud = union_dir["ASCENDING"], union_dir["DESCENDING"]
    union_any = shapely.union_all([g for g in (ua, ud) if g is not None]) if (ua is not None or ud is not None) else None

    def _frac(g) -> float:
        return 0.0 if g is None else g.area / county_m.area
    both = ua.intersection(ud) if ua is not None and ud is not None else None
    req = {s["stack_id"]: s for s in stacks if s["role"] == "required"}
    t_by = {t["stack_id"]: t for t in tracks}
    firsts = {d: [t_by[i]["temporal"]["first"] for i in req if t_by[i]["flight_direction"] == d]
              for d in ("ASCENDING", "DESCENDING")}
    lasts = {d: [t_by[i]["temporal"]["last"] for i in req if t_by[i]["flight_direction"] == d]
             for d in ("ASCENDING", "DESCENDING")}
    n_both = ward_states.get("ascending+descending", 0)
    decomposition = {"plannable": n_both > 0,
                     "wards_with_both_directions": n_both, "wards_total": len(per_ward),
                     "county_fraction_inside_both_directions": _r(_frac(both)),
                     "ascending_stacks": sorted(i for i in req if t_by[i]["flight_direction"] == "ASCENDING"),
                     "descending_stacks": sorted(i for i in req if t_by[i]["flight_direction"] == "DESCENDING"),
                     "common_window": None}
    if n_both:
        lo, hi = max(firsts["ASCENDING"] + firsts["DESCENDING"]), min(lasts["ASCENDING"] + lasts["DESCENDING"])
        decomposition["common_window"] = [lo, hi] if lo <= hi else None
        decomposition["note"] = (
            "planning only: east-west drift may be reported for a building only after BOTH stacks pass the "
            "pre-join gates and the join decomposes its pixel (scripts/join_insar.py, scripts/provenance.py)"
            + ("; the descending record starts later than the ascending one, so the two velocities are estimated "
               "over different windows unless the ascending stack is cut to the common window"
               if min(firsts["ASCENDING"]) != min(firsts["DESCENDING"]) else ""))
    else:
        decomposition["note"] = f"no ward is seen whole by both an ascending and a descending stack with ≥ {Q.MIN_EPOCHS} epochs"
    for t in tracks:
        del t["_core_m"]
    missing_props = sorted(k for k in OPTIONAL_PROPERTIES
                           if any((f.get("properties") or {}).get(k) in (None, "") for f in features))
    return {
        "county": county.code, "name": county.name,
        "boundary": {"feature_name": cprops.get("shapeName"), "feature_id": cprops.get("shapeID"),
                     "iso": cprops.get("shapeISO"), "area_km2": _r(_km2(county_m), 3),
                     "bounds": [_r(v, 5) for v in cgeom.bounds]},
        "wards_assignment": ward_summary,
        "catalogue": {"file": cat_meta["file"], "sha256": cat_meta["sha256"], "scenes": cat_meta["scenes"],
                      "retrieved_utc": cat_meta["retrieved_utc"], "query": cat_meta["query"],
                      "query_polygon_covers_county_fraction": None if qfrac is None else _r(qfrac),
                      "scenes_left_out": problems,
                      "optional_properties_missing_on_some_scenes": missing_props},
        "tracks": tracks,
        "track_overlaps": overlaps,
        "candidate_stacks": stacks,
        "decomposition": decomposition,
        "wards": sorted(per_ward.values(), key=lambda w: (w["name"], w["ward_id"])),
        "ward_state_counts": dict(sorted(ward_states.items())),
        "spatial_gaps": {
            "county_fraction_outside_required_ascending_stacks": _r(max(0.0, 1.0 - _frac(ua))),
            "county_fraction_outside_required_descending_stacks": _r(max(0.0, 1.0 - _frac(ud))),
            "county_fraction_outside_every_required_stack": _r(max(0.0, 1.0 - _frac(union_any))),
            "wards_without_a_24_epoch_stack": sorted(w["name"] for w in per_ward.values()
                                                     if w["planning_state"] == "no_stack_with_24_epochs"),
            "wards_ascending_only": sorted(w["name"] for w in per_ward.values() if w["planning_state"] == "ascending_only"),
            "wards_descending_only": sorted(w["name"] for w in per_ward.values() if w["planning_state"] == "descending_only"),
            "note": "an eligible stack is a track with ≥ 24 regular epochs; its footprint is the part of the county "
                    "inside EVERY regular epoch; a ward counts for a stack only when the whole ward is inside the "
                    "footprints of ≥ 24 epochs"},
        "coverage_state": "not_acquired",
    }


def build_plan(snapshot_dir: Path, county_spec: str, ward_spec: str, codes: Optional[list[str]] = None) -> dict:
    """The frame plan as a JSON-serialisable dict. Deterministic: the same snapshot and boundaries give
    the same bytes (no clock, no ordering by hash)."""
    cat, scenes = load_catalogue(snapshot_dir)
    wanted = [C.by_code(c) for c in (codes or sorted(scenes))]
    missing = [c.code for c in wanted if c.code not in scenes]
    if missing:
        raise Refused(f"the catalogue snapshot has no county {missing}")
    counties_fc, county_src = read_boundary(county_spec)
    wards_fc, ward_src = read_boundary(ward_spec)
    cgeoms = county_geometries(counties_fc, wanted)
    wards, ward_summary = assign_wards(wards_fc, cgeoms)
    out_counties = []
    for county in wanted:
        cgeom, cprops = cgeoms[county.code]
        out_counties.append(_county_plan(county, cgeom, cprops, scenes[county.code], wards[county.code],
                                         ward_summary[county.code], cat["counties"][county.name]))
    limitations = [
        "catalogue metadata only: nothing was ordered, downloaded or processed; every planned layer is "
        "`not_acquired` (ADR-0009)",
        "coherence, measured-pixel fractions, closure and velocity uncertainty are properties of processed "
        "stacks and are NOT known from a catalogue — a covered ward is not a measured ward (R-08: vegetated "
        "rural wards may decorrelate)",
        "scene footprints are the catalogue's four-corner SLC outlines, not burst-level valid-data masks; "
        "burst-level coverage was not evaluated",
        "boundaries are the interim operational sources of ADR-0012 (geoBoundaries): not legally authoritative; "
        "the ward file is a third-party compilation, carries no county attribute, is not edge-matched to the "
        "county file, and its licence is NOT VERIFIED (03 DS-ADM-001)",
        "an 'epoch' is one pass (absolute orbit) of one track; its date is the UTC date of its first scene",
        f"the window is the catalogue query's ({cat['start']} … {cat['end']}); availability outside it was not queried",
        "the catalogue lists what was acquired and archived at retrieval time; future acquisitions are not planned here",
        "GACOS grid coverage, HyP3 credit cost, storage and compute sizing are not part of this plan",
        "large-scale download, county-wide processing and real-data validation: NOT RUN — DEFERRED BY OWNER",
    ]
    plan = {
        "format": FORMAT,
        "window": [cat["start"], cat["end"]],
        "thresholds": {"min_epochs": Q.MIN_EPOCHS, "max_gap_days": Q.MAX_GAP_DAYS,
                       "max_gap_days_status": "provisional (05 §6.6)", "full_cover_fraction": FULL_COVER,
                       "pair_max_days": PAIR_MAX_DAYS, "slice_tolerance_frames": SLICE_TOLERANCE,
                       "regular_epoch_tolerance": REGULAR_TOLERANCE},
        "projection": PROJECTION,
        "source": {"catalogue": {"format": cat["format"], "source": cat["source"], "endpoint": cat["url"],
                                 "catalogue_json_sha256": cat["_catalogue_json_sha256"],
                                 "boundaries_sha256_recorded_at_fetch": cat.get("boundaries_sha256")},
                   "county_boundaries": {**county_src, "path": Path(county_src["path"]).name,
                                         "catalogue_ref": "DS-ADM-001 geoBoundaries ADM1 (ADR-0012 operational baseline)"},
                   "ward_boundaries": {**ward_src, "path": Path(ward_src["path"]).name,
                                       "catalogue_ref": "DS-ADM-001 geoBoundaries ADM3 (ADR-0012 interim; not ingested into the twin)"}},
        "counties": out_counties,
        "limitations": limitations,
    }
    # the id: the day the catalogue was retrieved + the first 12 hex digits of the plan's own content hash
    retrieved = max(str(c["catalogue"]["retrieved_utc"])[:10] for c in out_counties)
    plan["plan_id"] = "frame-plan-" + retrieved.replace("-", "") + "-" + sha256_bytes(_canonical(plan))[:12]
    return plan


# ---- writing --------------------------------------------------------------------------------------

def _csv(plan: dict) -> str:
    cols = ["county", "ward_id", "ward", "area_km2", "straddles_county_boundary", "track", "epochs_full",
            "epochs_partial", "epochs_none", "min_covered_fraction", "max_covered_fraction", "first", "last",
            "max_interval_days", "gaps_over_36_days", "meets_min_epochs", "planning_state"]
    lines = [",".join(cols)]
    for c in plan["counties"]:
        meta = {w["ward_id"]: w for w in c["wards"]}
        for t in c["tracks"]:
            for r in t["wards"]:
                w = meta[r["ward_id"]]
                vals = [c["county"], r["ward_id"], '"' + r["name"].replace('"', '""') + '"', w["area_km2"],
                        w["straddles_county_boundary"], t["track_id"], r["epochs_full"], r["epochs_partial"],
                        r["epochs_none"], r["min_covered_fraction"], r["max_covered_fraction"], r["first"] or "",
                        r["last"] or "", "" if r["max_interval_days"] is None else r["max_interval_days"],
                        r["gaps_over_36_days"], r["meets_min_epochs"], r["planning_state"]]
                lines.append(",".join(str(v) for v in vals))
    return "\n".join(lines) + "\n"


def render_markdown(plan: dict) -> str:
    L = [f"# County Sentinel-1 frame plan `{plan['plan_id']}`", "",
         f"Format `{plan['format']}` · window {plan['window'][0]} … {plan['window'][1]} · catalogue: "
         f"{plan['source']['catalogue']['source']} (`{plan['source']['catalogue']['endpoint']}`).", "",
         "**Catalogue metadata only — nothing was ordered, downloaded or processed.** Every planned layer is "
         "`not_acquired` (ADR-0009). A covered ward is not a measured ward. Large-scale download, county-wide "
         "processing and real-data validation: NOT RUN — DEFERRED BY OWNER.", ""]
    for c in plan["counties"]:
        b = c["boundary"]
        L += [f"## {c['name']} (`{c['county']}`)", "",
              f"Boundary feature `{b['feature_id']}` ({b['iso']}), {b['area_km2']:.1f} km²; "
              f"{c['wards_assignment']['wards']} wards assigned "
              f"({c['wards_assignment']['wards_straddling_county_boundary']} straddle the county outline; assigned wards "
              f"hold {c['wards_assignment']['county_area_inside_assigned_wards_fraction'] * 100:.2f} % of the county area). "
              f"Catalogue: {c['catalogue']['scenes']} scenes, retrieved {c['catalogue']['retrieved_utc']}, "
              f"SHA-256 `{c['catalogue']['sha256'][:16]}…`.", "",
              "| Track | Scenes | Epochs (all / regular) | First – last | Median / max interval (d) | "
              "Gaps > 36 d | ≥ 24 epochs | Stack footprint (% of county) | Scenes needed per epoch | Wards whole on ≥ 24 epochs | Role |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
        roles = {s["stack_id"]: s["role"] for s in c["candidate_stacks"]}
        for t in c["tracks"]:
            tt, cc = t["temporal"], t["county_coverage"]
            L.append(f"| {t['track_id']} | {t['scenes']} | {cc['epochs']} / {cc['epochs_regular']} | "
                     f"{tt['first'] or '—'} – {tt['last'] or '—'} | {tt['median_interval_days']} / {tt['max_interval_days']} | "
                     f"{len(tt['gaps_over_36_days'])} | {'yes' if tt['meets_min_epochs'] else '**no**'} | "
                     f"{cc['stack_footprint_fraction'] * 100:.2f} | {cc['scenes_needed_per_regular_epoch']} | "
                     f"{sum(1 for r in t['wards'] if r['meets_min_epochs'])} / {len(t['wards'])} | {roles[t['stack_id']]} |")
        d = c["decomposition"]
        L += ["", f"Ascending + descending decomposition plannable: **{'yes' if d['plannable'] else 'no'}** — "
              f"{d['wards_with_both_directions']} of {d['wards_total']} wards are seen whole by an eligible stack in both "
              f"directions; {d['county_fraction_inside_both_directions'] * 100:.2f} % of the county lies inside required "
              "stacks of both directions"
              + (f"; common window {d['common_window'][0]} … {d['common_window'][1]}" if d.get("common_window") else "")
              + f". {d['note']}.", ""]
        for o in c["track_overlaps"]:
            L.append(f"- overlap {o['tracks'][0]} ∩ {o['tracks'][1]} ({o['kind']}): "
                     f"{o['overlap_county_fraction'] * 100:.2f} % of the county ({o['overlap_km2']:.1f} km²)")
        g = c["spatial_gaps"]
        L += ["", f"Spatial gaps: {g['county_fraction_outside_required_ascending_stacks'] * 100:.2f} % of the county lies "
              f"outside the required ascending stacks, {g['county_fraction_outside_required_descending_stacks'] * 100:.2f} % "
              f"outside the required descending stacks, {g['county_fraction_outside_every_required_stack'] * 100:.2f} % outside "
              f"both. Wards without a 24-epoch stack: {', '.join(g['wards_without_a_24_epoch_stack']) or 'none'}; "
              f"ascending only: {', '.join(g['wards_ascending_only']) or 'none'}; "
              f"descending only: {', '.join(g['wards_descending_only']) or 'none'}.", "",
              "Ward planning states: " + ", ".join(f"{k} {v}" for k, v in c["ward_state_counts"].items()) + ".", ""]
        for t in c["tracks"]:
            tf = t["temporal"]
            L.append(f"**{t['track_id']}** — platforms {t['platforms']}; slices "
                     + ", ".join(f"{s['slice']} (frame {s['nominal_frame']}, {s['epochs']} epochs)" for s in t["slices"]) + ".")
            for gap in tf["gaps_over_36_days"]:
                L.append(f"  - gap {gap['from']} → {gap['to']}: {gap['days']} days (> 36: flagged)")
            for req in t["processing_requirements"]:
                L.append(f"  - {req}")
        L.append("")
    L += ["## Limitations and assumptions", ""] + [f"- {x}" for x in plan["limitations"]] + [""]
    return "\n".join(L)


def write_plan(plan: dict, out_dir: Path, *, now=_utc_now) -> dict:
    """PLAN_DIR/{frame-plan.json, frame-plan.md, wards.csv, MANIFEST.json}. Refuses to overwrite: a
    plan is a versioned record (its id is derived from its content)."""
    out_dir = Path(out_dir)
    if (out_dir / "MANIFEST.json").exists():
        raise Refused(f"{out_dir} already holds a plan: plans are versioned, never overwritten")
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = {"frame-plan.json": _canonical(plan), "frame-plan.md": render_markdown(plan).encode(),
               "wards.csv": _csv(plan).encode()}
    for name, data in payload.items():
        (out_dir / name).write_bytes(data)
    code = Path(__file__).resolve().parent
    manifest = {"format": MANIFEST_FORMAT, "plan_id": plan["plan_id"], "generated_utc": now(),
                "files": [{"path": n, "sha256": sha256_bytes(d), "bytes": len(d)} for n, d in sorted(payload.items())],
                "inputs": plan["source"],
                "catalogue_files": [{"county": c["county"], **{k: c["catalogue"][k] for k in ("file", "sha256", "scenes", "retrieved_utc")}}
                                    for c in plan["counties"]],
                "planner": {"module": "scripts.frame_plan",
                            "code_sha256": {f: sha256_file(code / f) for f in ("frame_plan.py", "counties.py", "quality.py")}}}
    (out_dir / "MANIFEST.json").write_bytes(_canonical(manifest))
    return manifest


def verify_plan(plan_dir: Path) -> list[str]:
    """Every problem of a written plan: files against MANIFEST.json, the plan id against its content."""
    plan_dir = Path(plan_dir)
    try:
        manifest = json.loads((plan_dir / "MANIFEST.json").read_bytes())
    except (OSError, ValueError) as e:
        return [f"MANIFEST.json unreadable: {e}"]
    errs = []
    if manifest.get("format") != MANIFEST_FORMAT:
        errs.append(f"not a {MANIFEST_FORMAT} manifest")
    listed = {f["path"] for f in manifest.get("files", [])}
    if listed != set(PLAN_FILES):
        errs.append(f"manifest lists {sorted(listed)}, expected {sorted(PLAN_FILES)}")
    for f in manifest.get("files", []):
        p = plan_dir / f["path"]
        if not p.is_file():
            errs.append(f"{f['path']}: missing")
        elif sha256_file(p) != f["sha256"] or p.stat().st_size != f["bytes"]:
            errs.append(f"{f['path']}: does not match its manifest SHA-256 (edited or corrupt)")
    if not errs:
        plan = json.loads((plan_dir / "frame-plan.json").read_bytes())
        body = {k: v for k, v in plan.items() if k != "plan_id"}
        if plan.get("plan_id") != manifest.get("plan_id") or not str(plan.get("plan_id", "")).endswith(
                sha256_bytes(_canonical(body))[:12]):
            errs.append("plan id does not match the plan's content")
    return errs


def load_plan(plan_dir: Path) -> dict:
    """A written plan, verified — or Refused."""
    errs = verify_plan(plan_dir)
    if errs:
        raise Refused("frame plan invalid: " + "; ".join(errs))
    return json.loads((Path(plan_dir) / "frame-plan.json").read_bytes())


# ---- CLI ------------------------------------------------------------------------------------------

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m scripts.frame_plan", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch", help="query the ASF catalogue (metadata only) and save a snapshot")
    f.add_argument("--county-boundaries", required=True, help="GeoJSON path or ARCHIVE.zip::member (ADM1)")
    f.add_argument("--start", required=True, help="YYYY-MM-DD")
    f.add_argument("--end", required=True, help="YYYY-MM-DD")
    f.add_argument("--county", action="append", choices=[c.code for c in C.COUNTIES])
    f.add_argument("--out", required=True, type=Path)
    p = sub.add_parser("plan", help="build the frame plan from a snapshot (offline)")
    p.add_argument("--catalogue", required=True, type=Path, help="snapshot directory (catalogue.json + GeoJSON)")
    p.add_argument("--county-boundaries", required=True)
    p.add_argument("--ward-boundaries", required=True, help="GeoJSON path or ARCHIVE.zip::member (ADM3)")
    p.add_argument("--county", action="append", choices=[c.code for c in C.COUNTIES])
    p.add_argument("--out", required=True, type=Path)
    v = sub.add_parser("verify", help="re-hash a written plan against its manifest")
    v.add_argument("plan_dir", type=Path)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "fetch":
            fc, src = read_boundary(a.county_boundaries)
            wanted = [C.by_code(c) for c in (a.county or [c.code for c in C.COUNTIES])]
            doc = fetch_catalogue(a.out, county_geometries(fc, wanted), src, start=a.start, end=a.end)
            print(json.dumps({"snapshot": str(a.out), "counties": {k: {"scenes": v["scenes"], "sha256": v["sha256"],
                                                                      "retrieved_utc": v["retrieved_utc"]}
                                                                  for k, v in doc["counties"].items()}}, indent=1))
            return 0
        if a.cmd == "plan":
            plan = build_plan(a.catalogue, a.county_boundaries, a.ward_boundaries, a.county)
            manifest = write_plan(plan, a.out)
            print(json.dumps({"plan_id": plan["plan_id"], "out": str(a.out),
                              "files": {f["path"]: f["sha256"] for f in manifest["files"]},
                              "counties": {c["county"]: {"tracks": [t["track_id"] for t in c["tracks"]],
                                                         "candidate_stacks": [(s["stack_id"], s["role"]) for s in c["candidate_stacks"]],
                                                         "decomposition_wards": [c["decomposition"]["wards_with_both_directions"], c["decomposition"]["wards_total"]],
                                                         "ward_states": c["ward_state_counts"]}
                                           for c in plan["counties"]}}, indent=1))
            return 0
        errs = verify_plan(a.plan_dir)
        for e in errs:
            print(f"ERROR: {e}", file=sys.stderr)
        if not errs:
            print(f"{a.plan_dir}: frame plan verified")
        return 1 if errs else 0
    except Refused as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as e:
        print(f"ERROR: {a.cmd} failed: {type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
