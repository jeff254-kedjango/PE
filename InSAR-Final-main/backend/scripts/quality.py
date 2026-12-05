"""InSAR quality and acceptance checks (M7 §4.6; docs/insar-city-digital-twin/05 §6.6).

    cd InSAR-Final-main/backend
    python -m scripts.quality report                               # the ACTIVE generation
    python -m scripts.quality report --generation gen-… --wards ADM3.zip::geoBoundaries-KEN-ADM3.geojson \
        --reference REFERENCE.json --out quality-report.json

One module holds the thresholds and the checks, so the pre-join gate, the join, the manifest
validator, the frame planner, the API and the twin publication all apply the same numbers:

  ≥ 24 epochs per stack     MIN_EPOCHS — a hard gate (the join's existing floor): a stack with fewer
                            acquisitions is never joined, validated, activated or published
  ≤ 36 days between epochs  MAX_GAP_DAYS — PROVISIONAL: a longer gap is FLAGGED in the manifest, the
                            status, the API and every report. It is never concealed and never a pass
  velocity σ                `velocity_sigma_mm_yr` is kept per building and summarised; NULL = not measured
  closure residual          `closure_rms_rad` is kept per building and summarised. No threshold is set
                            here: it needs real-data justification. `INSAR_CLOSURE_RMS_MAX_RAD` configures
                            one; until then the status says the threshold is not set
  measured-pixel fraction   per WARD: buildings with a coherent, measured pixel / buildings in the ward
  external validation       against GNSS or levelling reference data given by the operator. Without
                            reference data the status is exactly `NOT VALIDATED`
  freshness                 FRESHNESS_DAYS (90, PROVISIONAL): a measured stack whose newest acquisition
                            is older is `stale` in the status and the API

What a report is — and is not: it describes ONE dataset generation from its own rows and manifest.
For a synthetic generation every figure describes generated demonstration data (the report says so
in `data_origin` and in its first limitation) — it is not evidence about any building, and a check
passing on synthetic fixtures is not evidence of real-world county-scale quality.

Exit status: 0 report written, 1 refused / failed, 2 usage error.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterable, Optional

MIN_EPOCHS = 24                     # 05 §6.6 "Epoch count per stack ≥ 24 (existing)"
MAX_GAP_DAYS = 36                   # 05 §6.6 "Max temporal gap ≤ 36 days (provisional) else flagged"
FRESHNESS_DAYS = 90                 # provisional active-stack freshness limit
PROVISIONAL = ("max_gap_days", "freshness_days")
NOT_VALIDATED = "NOT VALIDATED"
CLOSURE_THRESHOLD_ENV = "INSAR_CLOSURE_RMS_MAX_RAD"
REPORT_FORMAT = "pe-insar-quality-report/1"
REFERENCE_FORMAT = "pe-insar-validation-reference/1"
REFERENCE_KINDS = ("gnss", "levelling")
SYNTHETIC_NOTICE = ("SYNTHETIC generation: every figure below describes generated demonstration data, not a "
                    "satellite observation — it is not evidence about any building or ward")
ENGINEERING_NOTICE = ("a check passing on synthetic or contract fixtures shows the mechanism works; it is not "
                      "evidence of real-world county-scale quality (real-data validation: NOT RUN — DEFERRED BY OWNER)")


class GateFailed(RuntimeError):
    """A hard quality gate was not met (the stack must not be joined, validated or published)."""


class Refused(RuntimeError):
    """The request or an input document is not accepted."""


# ---- temporal: the ≥ 24-epoch gate and the 36-day gap check ----------------------------------------

def _iso_dates(dates: Iterable) -> list[str]:
    out = []
    for d in dates:
        s = d.isoformat() if isinstance(d, (date, datetime)) else str(d)
        s = s[:10] if "-" in s else (f"{s[:4]}-{s[4:6]}-{s[6:8]}" if len(s) == 8 else s)   # MintPy: YYYYMMDD
        date.fromisoformat(s)
        out.append(s)
    return sorted(set(out))


def temporal_check(dates: Iterable, *, min_epochs: int = MIN_EPOCHS, max_gap_days: int = MAX_GAP_DAYS) -> dict:
    """Epoch count and temporal gaps of ONE stack. `meets_min_epochs` is the hard gate; a gap above
    `max_gap_days` is listed and sets `gap_check` to 'flagged' — it never disappears from the result."""
    ds = _iso_dates(dates)
    gaps, intervals = [], []
    for a, b in zip(ds, ds[1:]):
        d = (date.fromisoformat(b) - date.fromisoformat(a)).days
        intervals.append(d)
        if d > max_gap_days:
            gaps.append({"from": a, "to": b, "days": d})
    return {"n_epochs": len(ds), "min_epochs": min_epochs, "meets_min_epochs": len(ds) >= min_epochs,
            "first": ds[0] if ds else None, "last": ds[-1] if ds else None,
            "max_interval_days": max(intervals) if intervals else None,
            "max_gap_days": max_gap_days, "max_gap_days_status": "provisional",
            "gaps_over_limit": gaps, "gap_check": "flagged" if gaps else "within_limit"}


def require_min_epochs(dates: Iterable, *, what: str = "stack", min_epochs: int = MIN_EPOCHS) -> dict:
    """The pre-join gate: raises GateFailed unless the stack has at least MIN_EPOCHS distinct epochs."""
    t = temporal_check(dates, min_epochs=min_epochs)
    if not t["meets_min_epochs"]:
        raise GateFailed(f"{what}: only {t['n_epochs']} epochs (>= {min_epochs} required before a join)")
    return t


def entry_temporal_errors(code: str, entry: dict) -> list[str]:
    """Manifest-level form of the epoch gate (scripts/provenance.validate_aoi_entry): an AOI whose
    velocity is `measured` must record how many epochs each stack had, and none may have fewer than
    MIN_EPOCHS — a generation is not valid merely because its files exist."""
    lay = (entry.get("layers") or {}).get("velocity") or {}
    if lay.get("classification") != "measured":
        return []
    q = lay.get("quality") or {}
    stacks = q.get("stacks")
    counts = ([(s.get("stack"), s.get("n_epochs")) if isinstance(s, dict) else (f"stack #{i + 1}", None)
               for i, s in enumerate(stacks)]
              if isinstance(stacks, list) and stacks else [("stack", q.get("n_epochs"))])
    errs = []
    for name, n in counts:
        if not isinstance(n, int) or isinstance(n, bool):
            errs.append(f"{code}: measured velocity records no epoch count for {name} (the >= {MIN_EPOCHS}-epoch "
                        "gate cannot be shown to have passed)")
        elif n < MIN_EPOCHS:
            errs.append(f"{code}: measured velocity from {n} epochs ({name}) — at least {MIN_EPOCHS} are required")
    return errs


def entry_gate_errors(code: str, entry: dict) -> list[str]:
    """Manifest-level form of the pre-join gates (scripts/_verify_prejoin.gate_record, run inside the join): an
    AOI whose velocity is `measured` must record a PASSING gate result for every stack it came from — GACOS
    troposphere, EPSG:4326, velocity neither no-data nor degenerate nor implausible, the epoch floor, the MintPy
    products complete. Without it the generation is not valid: it is not finalized, activated, rolled back to,
    served or published (the twin applies this validator too). A generation joined before 2026-12-05 records
    no gates and must be joined again — its gates cannot be shown to have passed."""
    lay = (entry.get("layers") or {}).get("velocity") or {}
    if lay.get("classification") != "measured":
        return []
    q = lay.get("quality") or {}
    gates = q.get("prejoin_gates")
    if not isinstance(gates, list) or not gates or not all(isinstance(g, dict) for g in gates):
        return [f"{code}: measured velocity records no pre-join gate result (GACOS, EPSG, no-data / degenerate "
                "velocity, epochs, product completeness): the gates cannot be shown to have passed — join again"]
    errs = []
    by_stack = {g.get("stack"): g for g in gates}
    stacks = q.get("stacks")
    names = [s.get("stack") for s in stacks if isinstance(s, dict)] if isinstance(stacks, list) else []
    for name in names:
        if name not in by_stack:
            errs.append(f"{code}: stack {name} has no pre-join gate result")
    for g in gates:
        if g.get("passed") is not True or g.get("failures"):
            errs.append(f"{code}: stack {g.get('stack')} did not pass the pre-join gates: "
                        + "; ".join(str(f) for f in (g.get("failures") or ["not recorded as passed"]))[:400])
    return errs


# ---- freshness ------------------------------------------------------------------------------------

def freshness(last_acquisition: Optional[str], *, now: Optional[date] = None, limit_days: int = FRESHNESS_DAYS) -> dict:
    """Age of the newest acquisition of a MEASURED stack against the provisional limit. No measured
    acquisition (synthetic or unavailable deformation) is `not_applicable` — never 'fresh'."""
    base = {"limit_days": limit_days, "limit_status": "provisional"}
    if not last_acquisition:
        return {**base, "state": "not_applicable", "last_acquisition": None, "age_days": None,
                "reason": "no measured satellite acquisition in this dataset"}
    today = now or datetime.now(timezone.utc).date()
    age = (today - date.fromisoformat(str(last_acquisition)[:10])).days
    return {**base, "state": "stale" if age > limit_days else "fresh",
            "last_acquisition": str(last_acquisition)[:10], "age_days": age}


def entry_freshness(entry: dict, *, now: Optional[date] = None) -> dict:
    """Freshness of one AOI manifest entry (measured velocity → its newest acquisition date)."""
    lay = (entry.get("layers") or {}).get("velocity") or {}
    if lay.get("classification") != "measured":
        return freshness(None, now=now)
    rng = lay.get("date_range") or entry.get("acquisition_range") or []
    # `date_range` spans EVERY stack of the AOI. With two stacks (decomposition) its end is the newer
    # stack's last acquisition, while the other stack — whose series may be the one that is served —
    # can be months older. The AOI is as fresh as its OLDEST stack: the newest acquisition every
    # stack has reached. (Until 2026-12-05 the newer stack's date was reported, so an AOI with a
    # stale stack read as fresh.)
    stacks = (lay.get("quality") or {}).get("stacks")
    lasts = [s.get("last") for s in stacks if isinstance(s, dict)] if isinstance(stacks, list) else []
    if lasts and all(isinstance(d, str) and d for d in lasts):
        return freshness(min(lasts), now=now)
    return freshness(rng[1] if len(rng) == 2 else None, now=now)


# ---- per-value summaries: velocity σ and closure residual -------------------------------------------

def _finite(values: Iterable) -> list[float]:
    return [float(v) for v in values if v is not None and isinstance(v, (int, float)) and math.isfinite(v)]


def _quantile(sorted_vals: list[float], q: float) -> float:
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = q * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def summarise(values: Iterable, n_total: Optional[int] = None) -> dict:
    vals = sorted(_finite(values))
    n = len(vals)
    out = {"n_total": n if n_total is None else n_total, "n_with_value": n, "min": None, "median": None,
           "p75": None, "p95": None, "max": None}
    if n:
        out.update(min=vals[0], median=_quantile(vals, 0.5), p75=_quantile(vals, 0.75),
                   p95=_quantile(vals, 0.95), max=vals[-1])
    return out


def sigma_report(sigmas: list) -> dict:
    """`velocity_sigma_mm_yr` per building: present for every measured building, NULL otherwise."""
    return {"quantity": "velocity_sigma_mm_yr", "unit": "mm/yr", **summarise(sigmas, len(sigmas)),
            "n_without_value": len(sigmas) - len(_finite(sigmas)),
            "note": "σ is NULL exactly for buildings without a measured pixel (never 0)"}


def closure_threshold() -> Optional[float]:
    """The configured closure-residual threshold in radians, or None (not set). Never a built-in
    number: a threshold needs empirical justification on real stacks (deferred to the real-data phase)."""
    raw = (os.environ.get(CLOSURE_THRESHOLD_ENV) or "").strip()
    if not raw:
        return None
    try:
        v = float(raw)
    except ValueError as e:
        raise Refused(f"{CLOSURE_THRESHOLD_ENV}={raw!r} is not a number") from e
    if not math.isfinite(v) or v <= 0:
        raise Refused(f"{CLOSURE_THRESHOLD_ENV} must be a positive number of radians")
    return v


def closure_report(values: list, threshold: Optional[float] = None) -> dict:
    """`closure_rms_rad` per building. With no value at all the residual was not computed (the
    existing network is a sequential chain: no triplets, so MintPy has no closure phase to report).
    With a configured threshold the exceedances are counted; without one nothing is passed or failed."""
    s = summarise(values, len(values))
    out = {"quantity": "closure_rms_rad", "unit": "rad", **s, "threshold_rad": threshold,
           "threshold_source": CLOSURE_THRESHOLD_ENV if threshold is not None else None}
    if s["n_with_value"] == 0:
        out.update(status="NOT AVAILABLE", n_over_threshold=None,
                   reason="no closure residual in this generation (a sequential interferogram network has no "
                          "triplets; MintPy writes no closurePhase product)")
    elif threshold is None:
        out.update(status="REPORTED — THRESHOLD NOT SET", n_over_threshold=None,
                   reason="no closure threshold is configured: the final threshold needs real-data "
                          "justification (deferred to the real-data phase)")
    else:
        over = sum(1 for v in _finite(values) if v > threshold)
        out.update(status="FLAGGED" if over else "WITHIN CONFIGURED THRESHOLD", n_over_threshold=over,
                   reason="configured threshold applied; it is an operator setting, not a validated limit")
    return out


# ---- per-ward measured-pixel fraction --------------------------------------------------------------

def ward_coverage(buildings: list[dict], wards: list[dict]) -> dict:
    """Fraction of buildings with a measured pixel, per ward.

    buildings: [{"lon", "lat", "measured": bool, "defensible": bool}] — one per building of the dataset
    wards:     [{"ward_id", "name", "geometry": shapely geometry (lon/lat)}]
    A building belongs to the ward that contains its centroid; buildings in no ward are reported as
    `outside_ward_boundaries`, never dropped. A ward with no building of the dataset has fraction None
    (nothing to measure there is not 'zero measured' and not 'fully measured')."""
    import shapely
    geoms = [w["geometry"] for w in wards]
    tree = shapely.STRtree(geoms) if geoms else None
    rows = [{"ward_id": w["ward_id"], "name": w.get("name", ""), "buildings": 0, "measured": 0, "defensible": 0}
            for w in wards]
    outside = {"buildings": 0, "measured": 0}
    if buildings and tree is not None:
        pts = shapely.points([(b["lon"], b["lat"]) for b in buildings])
        b_idx, w_idx = tree.query(pts, predicate="intersects")
        first: dict[int, int] = {}
        for b, w in zip(b_idx.tolist(), w_idx.tolist()):
            if b not in first or w < first[b]:            # a centroid on a shared edge: the first ward, once
                first[b] = w
    else:
        first = {}
    for i, b in enumerate(buildings):
        w = first.get(i)
        target = outside if w is None else rows[w]
        target["buildings"] += 1
        target["measured"] += bool(b.get("measured"))
        if w is not None:
            rows[w]["defensible"] += bool(b.get("defensible"))
    for r in rows:
        n = r["buildings"]
        r["measured_fraction"] = round(r["measured"] / n, 6) if n else None
        r["defensible_fraction"] = round(r["defensible"] / n, 6) if n else None
        r["unmeasured"] = n - r["measured"]
    total = len(buildings)
    measured = sum(bool(b.get("measured")) for b in buildings)
    return {"wards": rows, "wards_with_buildings": sum(1 for r in rows if r["buildings"]),
            "outside_ward_boundaries": outside,
            "total": {"buildings": total, "measured": measured, "unmeasured": total - measured,
                      "measured_fraction": round(measured / total, 6) if total else None},
            "definitions": {"measured": "the building has a coherent InSAR pixel: velocity σ is present",
                            "defensible": "measured AND passes the existing defensibility gate "
                                          "(σ ≤ the AOI's σ p75, trend R² ≥ 0.7; scripts/postprocess.py)",
                            "unmeasured": "no valid measured pixel — unobserved, NOT stable and NOT safe"}}


def load_wards(spec: str, bbox: Optional[tuple] = None) -> tuple[list[dict], dict]:
    """Ward polygons from `PATH` or `ARCHIVE.zip::member` (GeoJSON), optionally only those meeting
    a (minlon, minlat, maxlon, maxlat) box. Returns (wards, source record with SHA-256)."""
    from scripts import frame_plan
    from shapely.geometry import box
    try:
        fc, src = frame_plan.read_boundary(spec)
    except frame_plan.Refused as e:
        raise Refused(str(e)) from e
    window = box(*bbox) if bbox else None
    out = []
    for i, f in enumerate(fc["features"]):
        g = frame_plan._geom(f)
        if window is not None and not g.intersects(window):
            continue
        p = f.get("properties") or {}
        out.append({"ward_id": str(p.get("shapeID") or f"feature-{i}"), "name": str(p.get("shapeName") or ""),
                    "geometry": g})
    return out, {**src, "path": Path(src["path"]).name}


# ---- external validation (GNSS / levelling) ---------------------------------------------------------

def load_reference(path: Path) -> dict:
    """A `pe-insar-validation-reference/1` document, or Refused. The document must say where its
    points come from; a reference marked `synthetic` exercises the mechanism only."""
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Refused(f"reference unreadable: {e}") from e
    return check_reference(doc)


def check_reference(doc) -> dict:
    if not isinstance(doc, dict) or doc.get("format") != REFERENCE_FORMAT:
        raise Refused(f"not a {REFERENCE_FORMAT} document")
    if doc.get("kind") not in REFERENCE_KINDS:
        raise Refused(f"reference kind must be one of {REFERENCE_KINDS}")
    src = doc.get("source")
    if not isinstance(src, dict) or not str(src.get("name") or "").strip() or not str(src.get("citation") or "").strip():
        raise Refused("a reference names its source (source.name, source.citation): unattributed points are not used")
    if not isinstance(doc.get("synthetic"), bool):
        raise Refused("a reference states whether it is synthetic (synthetic: true | false)")
    pts = doc.get("points")
    if not isinstance(pts, list) or not pts:
        raise Refused("a reference has at least one point")
    for p in pts:
        ok = (isinstance(p, dict) and isinstance(p.get("id"), str)
              and all(isinstance(p.get(k), (int, float)) and math.isfinite(p[k])
                      for k in ("lon", "lat", "vertical_velocity_mm_yr")))
        if not ok:
            raise Refused("every reference point has id, lon, lat and vertical_velocity_mm_yr (finite numbers)")
    return doc


def _metres(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    kx = math.cos(math.radians((lat1 + lat2) / 2.0)) * 111_320.0
    return math.hypot((lon2 - lon1) * kx, (lat2 - lat1) * 110_574.0)


def external_validation(buildings: Optional[list[dict]] = None, reference: Optional[dict] = None, *,
                        radius_m: Optional[float] = None, tolerance_mm_yr: Optional[float] = None) -> dict:
    """Compare measured building velocities with GNSS / levelling reference points.

    Without reference data the status is exactly `NOT VALIDATED`. A synthetic reference, or a dataset
    whose deformation is not measured, also stays `NOT VALIDATED` (the comparison is computed and shown
    as a mechanism check only). `radius_m` (how far from a reference point a building may be) and
    `tolerance_mm_yr` (the acceptable difference) are the operator's to give: neither has a default,
    and without a tolerance the differences are reported with no verdict."""
    base = {"status": NOT_VALIDATED, "kind": None, "source": None, "points": 0, "compared": 0,
            "radius_m": radius_m, "tolerance_mm_yr": tolerance_mm_yr, "comparisons": []}
    if reference is None:
        return {**base, "reason": "no GNSS or levelling reference data was given (none is identified for this "
                                  "project: 05 §6.6)"}
    ref = check_reference(reference)
    base.update(kind=ref["kind"], source=ref["source"], points=len(ref["points"]))
    if radius_m is None or not (isinstance(radius_m, (int, float)) and radius_m > 0):
        return {**base, "reason": "reference data given without a search radius: nothing compared"}
    measured = [b for b in (buildings or []) if b.get("measured") and b.get("velocity_mm_yr") is not None
                and math.isfinite(b["velocity_mm_yr"])]
    comps = []
    for p in ref["points"]:
        near = [b for b in measured if _metres(p["lon"], p["lat"], b["lon"], b["lat"]) <= radius_m]
        if not near:
            comps.append({"id": p["id"], "buildings": 0, "difference_mm_yr": None,
                          "note": "no measured building within the radius"})
            continue
        vals = sorted(b["velocity_mm_yr"] for b in near)
        med = _quantile(vals, 0.5)
        comps.append({"id": p["id"], "buildings": len(near), "insar_median_mm_yr": round(med, 4),
                      "reference_mm_yr": p["vertical_velocity_mm_yr"],
                      "reference_sigma_mm_yr": p.get("sigma_mm_yr"),
                      "difference_mm_yr": round(med - p["vertical_velocity_mm_yr"], 4)})
    diffs = [c["difference_mm_yr"] for c in comps if c["difference_mm_yr"] is not None]
    out = {**base, "comparisons": comps, "compared": len(diffs),
           "rmse_mm_yr": round(math.sqrt(sum(d * d for d in diffs) / len(diffs)), 4) if diffs else None,
           "max_abs_difference_mm_yr": round(max(abs(d) for d in diffs), 4) if diffs else None}
    if ref["synthetic"]:
        return {**out, "reason": "the reference is SYNTHETIC: the comparison shows the mechanism only"}
    if not diffs:
        return {**out, "reason": "no reference point has a measured building within the radius"}
    if tolerance_mm_yr is None:
        return {**out, "status": "COMPARED — NO ACCEPTANCE TOLERANCE GIVEN",
                "reason": "differences reported; no tolerance was given, so no verdict is stated"}
    ok = all(abs(d) <= tolerance_mm_yr for d in diffs)
    return {**out, "status": "VALIDATED WITHIN GIVEN TOLERANCE" if ok else "DISAGREES WITH REFERENCE",
            "reason": f"every compared difference {'is' if ok else 'is NOT'} within {tolerance_mm_yr} mm/yr"}


# ---- one generation -------------------------------------------------------------------------------

def aoi_quality(entry: dict, *, now: Optional[date] = None) -> dict:
    """The quality facts of one AOI entry that are fixed when the generation is written (the API puts
    them in the bundle header) plus its freshness now."""
    layers = entry.get("layers") or {}
    vel = layers.get("velocity") or {}
    q = vel.get("quality") or {}
    measured = vel.get("classification") == "measured"
    stacks = q.get("stacks") if isinstance(q.get("stacks"), list) else []
    drift = (layers.get("horizontal_drift") or {}).get("classification")
    processed = (entry.get("processing_mode") or {}).get("processed")
    return {
        "deformation_origin": {"measured": "satellite_derived", "synthetic": "simulated"}.get(
            vel.get("classification"), "unavailable"),
        "stacks": stacks if measured else [],
        "min_epochs": MIN_EPOCHS,
        "meets_min_epochs": (all(s.get("meets_min_epochs") for s in stacks) if stacks
                             else (isinstance(q.get("n_epochs"), int) and q["n_epochs"] >= MIN_EPOCHS)) if measured else None,
        "max_gap_days": MAX_GAP_DAYS,
        "temporal_gaps_flagged": [{"stack": s.get("stack"), **g} for s in stacks for g in s.get("gaps_over_limit") or []]
        if measured else [],
        "freshness": entry_freshness(entry, now=now),
        "external_validation": NOT_VALIDATED,
        # East-west drift is reportable only for a validated ascending + descending decomposition.
        "horizontal_drift": {"reportable": measured and drift == "measured" and processed == "decomposition",
                             "classification": drift, "processed_mode": processed},
    }


def generation_report(gen_dir: Path, *, wards_spec: Optional[str] = None, reference: Optional[dict] = None,
                      radius_m: Optional[float] = None, tolerance_mm_yr: Optional[float] = None,
                      now: Optional[date] = None) -> dict:
    """The quality report of one FINALIZED generation, from its manifest and its Parquet rows."""
    import pyarrow.parquet as pq
    from scripts import datasets
    from scripts.postprocess import defensibility_thresholds
    import numpy as np
    gen_dir = Path(gen_dir)
    for marker in (datasets.MARK_CANDIDATE, datasets.MARK_FAILED):
        if (gen_dir / marker).exists():
            raise Refused(f"{gen_dir.name} is {marker[1:]}: only finalized generations are reported")
    manifest = datasets.load_manifest(gen_dir)
    threshold = closure_threshold()
    aois, any_measured, any_synthetic = {}, False, False
    for code, entry in sorted(manifest["aois"].items()):
        t = pq.read_table(gen_dir / "parquet" / "buildings" / f"aoi={code}" / "data.parquet",
                          columns=["building_id", "centroid_lon", "centroid_lat", "velocity_sigma_mm_yr",
                                   "closure_rms_rad", "trend_r2", "decomposition_mode", "velocity_ew_sigma_mm_yr"])
        cols = {n: t.column(n).to_pylist() for n in t.column_names}
        sig = np.array([np.nan if v is None else v for v in cols["velocity_sigma_mm_yr"]], dtype=np.float64)
        r2 = np.array([np.nan if v is None else v for v in cols["trend_r2"]], dtype=np.float64)
        r2_min, sigma_max = defensibility_thresholds(sig)
        measured = np.isfinite(sig)
        defensible = measured & (sig <= sigma_max) & (r2 >= r2_min)
        q = aoi_quality(entry, now=now)
        any_measured |= q["deformation_origin"] == "satellite_derived"
        any_synthetic |= q["deformation_origin"] == "simulated"
        rows = [{"lon": lo, "lat": la, "measured": bool(m), "defensible": bool(d)}
                for lo, la, m, d in zip(cols["centroid_lon"], cols["centroid_lat"], measured, defensible)]
        wards, ward_src = [], None
        if wards_spec:
            lons, lats = cols["centroid_lon"], cols["centroid_lat"]
            wards, ward_src = load_wards(wards_spec, (min(lons), min(lats), max(lons), max(lats))) if rows else ([], None)
        cov = ward_coverage(rows, wards)
        if not wards_spec:
            cov["wards_status"] = "no ward boundaries given: per-ward fractions not computed (AOI totals only)"
        n_2look = sum(1 for m in cols["decomposition_mode"] if m == "decomposed_2look")
        aois[code] = {
            **q, "status": entry.get("status"),
            # what the figures of this AOI ARE: never read "measured" below as an observation when this says simulated
            "values_are": {"satellite_derived": "satellite-derived measurements",
                           "simulated": "SIMULATED values — generated demonstration data, not observations"}.get(
                q["deformation_origin"], "no deformation values"),
            "buildings": {"total": len(rows), "measured": int(measured.sum()),
                          "unmeasured": int((~measured).sum()), "defensible": int(defensible.sum()),
                          "measured_fraction": round(float(measured.mean()), 6) if len(rows) else None},
            "defensibility_gate": {"r2_min": r2_min, "sigma_max_mm_yr": None if not math.isfinite(sigma_max) else sigma_max,
                                   "source": "scripts/postprocess.defensibility_thresholds (existing)"},
            "velocity_sigma": sigma_report(cols["velocity_sigma_mm_yr"]),
            "closure": closure_report(cols["closure_rms_rad"], threshold),
            "ward_coverage": cov, "ward_boundaries": ward_src,
            "horizontal_drift": {**q["horizontal_drift"], "buildings_decomposed_2look": n_2look,
                                 "buildings_with_drift_sigma": len(_finite(cols["velocity_ew_sigma_mm_yr"])),
                                 "note": "east-west values of a dataset whose drift is not `measured` are never a "
                                         "validated horizontal drift" if not q["horizontal_drift"]["reportable"] else
                                         "validated ascending + descending decomposition"},
        }
    origin = ("satellite_derived" if any_measured and not any_synthetic else
              "simulated" if any_synthetic and not any_measured else
              "mixed" if any_measured else "unavailable")
    ext = external_validation(None, reference, radius_m=radius_m, tolerance_mm_yr=tolerance_mm_yr)
    if reference is not None and any_measured:
        pts = []
        for code, entry in manifest["aois"].items():
            if ((entry.get("layers") or {}).get("velocity") or {}).get("classification") != "measured":
                continue
            pts += _latest_velocities(gen_dir, code)
        ext = external_validation(pts, reference, radius_m=radius_m, tolerance_mm_yr=tolerance_mm_yr)
    elif reference is not None:
        ext["reason"] = "this generation holds no measured deformation: there is nothing to validate"
    for a in aois.values():
        a["external_validation"] = ext["status"]
    limitations = ([SYNTHETIC_NOTICE] if any_synthetic else []) + [
        ENGINEERING_NOTICE,
        "an absence of concerning observations is not evidence that a building is safe; an unmeasured building "
        "is unobserved, not stable",
        f"the {MAX_GAP_DAYS}-day gap limit and the {FRESHNESS_DAYS}-day freshness limit are provisional"]
    return {"format": REPORT_FORMAT, "generation_id": manifest["generation_id"],
            "manifest_sha256": datasets.sha256_file(gen_dir / datasets.MANIFEST),
            "data_origin": origin, "evaluated_on": (now or datetime.now(timezone.utc).date()).isoformat(),
            "thresholds": {"min_epochs": MIN_EPOCHS, "max_gap_days": MAX_GAP_DAYS, "freshness_days": FRESHNESS_DAYS,
                           "provisional": list(PROVISIONAL), "closure_rms_max_rad": threshold,
                           "closure_threshold_status": "configured by the operator" if threshold is not None
                           else "NOT SET — final threshold validation deferred to the real-data phase"},
            "external_validation": ext, "aois": aois, "limitations": limitations}


def _latest_velocities(gen_dir: Path, code: str) -> list[dict]:
    import pyarrow.parquet as pq
    b = pq.read_table(gen_dir / "parquet" / "buildings" / f"aoi={code}" / "data.parquet",
                      columns=["building_id", "centroid_lon", "centroid_lat", "velocity_sigma_mm_yr"]).to_pydict()
    s = pq.read_table(gen_dir / "parquet" / "subsidence" / f"aoi={code}" / "data.parquet",
                      columns=["building_id", "observation_date", "velocity_mm_yr"]).to_pydict()
    latest: dict = {}
    for bid, d, v in zip(s["building_id"], s["observation_date"], s["velocity_mm_yr"]):
        if bid not in latest or d >= latest[bid][0]:
            latest[bid] = (d, v)
    return [{"lon": lo, "lat": la, "measured": sg is not None and math.isfinite(sg),
             "velocity_mm_yr": latest.get(bid, (None, None))[1]}
            for bid, lo, la, sg in zip(b["building_id"], b["centroid_lon"], b["centroid_lat"], b["velocity_sigma_mm_yr"])]


def main(argv=None) -> int:
    from scripts import datasets
    ap = argparse.ArgumentParser(prog="python -m scripts.quality", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", type=Path, default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("report", help="quality report of one finalized generation")
    r.add_argument("--generation", default="active")
    r.add_argument("--wards", help="ward boundaries: GeoJSON path or ARCHIVE.zip::member")
    r.add_argument("--reference", type=Path, help=f"a {REFERENCE_FORMAT} file (GNSS / levelling)")
    r.add_argument("--radius-m", type=float, help="how far from a reference point a building may be (no default)")
    r.add_argument("--tolerance-mm-yr", type=float, help="acceptable difference (no default: no verdict without it)")
    r.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    d = a.data_dir or datasets.default_data_dir()
    try:
        if a.generation == "active":
            ptr = datasets.read_pointer(d)
            if ptr is None:
                raise Refused(f"no active dataset generation in {d}")
            gid = ptr["generation_id"]
        else:
            gid = a.generation
        rep = generation_report(datasets.generation_dir(d, gid), wards_spec=a.wards,
                                reference=load_reference(a.reference) if a.reference else None,
                                radius_m=a.radius_m, tolerance_mm_yr=a.tolerance_mm_yr)
    except (Refused, datasets.DatasetError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    text = json.dumps(rep, indent=1, sort_keys=True) + "\n"
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(text, encoding="utf-8")
        print(f"quality report of {gid} ({rep['data_origin']}) written to {a.out}; external validation: "
              f"{rep['external_validation']['status']}")
    else:
        print(text, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
