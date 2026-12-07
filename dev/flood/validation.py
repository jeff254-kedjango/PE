"""Flood-extent skill: the Critical Success Index (05 §6.7) and the harness that decides what a score is evidence of.

    CSI = hits / (hits + misses + false alarms)

  hit          predicted flooded AND observed flooded
  miss         observed flooded, NOT predicted
  false alarm  predicted flooded, NOT observed
Correct negatives do not enter the index. Only cells where BOTH rasters have a value are compared; the cells excluded
(NoData in either) are counted and reported. With no flooded cell in either raster the index is 0/0: it is reported as
UNDEFINED (None) — never as 1.0 and never as 0.0.

Grids. The two rasters must be on the SAME grid — same CRS, same geotransform, same size. Anything else is REFUSED:
the harness never resamples silently. `to_grid` puts an observed extent on the prediction's grid explicitly (nearest
neighbour) and returns what it did, so the alignment is part of the record.

Evidence. A score is real-world validation only when the observed extent is `independent_real`: an independently
mapped, authorised extent of a documented event, with its source, licence / authorisation and checksum recorded, and
that is neither an input nor an output of the run being scored. A `synthetic_fixture` exercises the software only —
its record says so and its acceptance is always NOT VERIFIED, whatever the score.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Optional

import numpy as np
from osgeo import gdal, osr

gdal.UseExceptions()
CSI_THRESHOLD = 0.5                      # 05 §6.7 (provisional)
EVIDENCE_CLASSES = ("synthetic_fixture", "independent_real")
RECORD_FORMAT = "pe-flood-validation/1"
NOT_VERIFIED = "NOT VERIFIED"


class GridMismatch(ValueError):
    """The two rasters are not on the same grid (CRS, geotransform or size)."""


class EvidenceRefused(ValueError):
    """The observed extent cannot count as what it claims to be."""


def contingency(predicted: np.ndarray, observed: np.ndarray, valid: Optional[np.ndarray] = None) -> dict:
    """Counts over boolean arrays of the same shape. `valid`: cells to compare (default: all)."""
    if predicted.shape != observed.shape:
        raise GridMismatch(f"shapes differ: {predicted.shape} vs {observed.shape}")
    p, o = predicted.astype(bool), observed.astype(bool)
    v = np.ones(p.shape, dtype=bool) if valid is None else valid.astype(bool)
    if v.shape != p.shape:
        raise GridMismatch("the validity mask is not on the grid of the rasters")
    hits = int((p & o & v).sum())
    misses = int((~p & o & v).sum())
    false_alarms = int((p & ~o & v).sum())
    correct_negatives = int((~p & ~o & v).sum())
    return {"hits": hits, "misses": misses, "false_alarms": false_alarms, "correct_negatives": correct_negatives,
            "compared_cells": int(v.sum()), "excluded_cells": int((~v).sum())}


def csi(hits: int, misses: int, false_alarms: int) -> Optional[float]:
    """hits / (hits + misses + false alarms); None when there is no event cell at all (0/0)."""
    for n in (hits, misses, false_alarms):
        if n < 0 or int(n) != n:
            raise ValueError("counts are non-negative integers")
    d = hits + misses + false_alarms
    return None if d == 0 else hits / d


def _open(path: Path) -> dict:
    ds = gdal.Open(str(path))
    b = ds.GetRasterBand(1)
    srs = osr.SpatialReference(wkt=ds.GetProjection()) if ds.GetProjection() else None
    return {"ds": ds, "band": b, "gt": ds.GetGeoTransform(), "size": (ds.RasterXSize, ds.RasterYSize), "srs": srs,
            "nodata": b.GetNoDataValue()}


def same_grid(a: dict, b: dict) -> list:
    """Why two opened rasters are not on the same grid (empty = they are)."""
    out = []
    if a["srs"] is None or b["srs"] is None:
        out.append("a raster has no CRS")
    elif not a["srs"].IsSame(b["srs"]):
        out.append("CRS differs")
    if a["size"] != b["size"]:
        out.append(f"size differs: {a['size']} vs {b['size']}")
    if any(abs(x - y) > 1e-9 * max(1.0, abs(x)) for x, y in zip(a["gt"], b["gt"])):
        out.append(f"geotransform differs: {a['gt']} vs {b['gt']}")
    return out


def _values(r: dict):
    a = r["band"].ReadAsArray().astype(np.float64)
    valid = np.isfinite(a)
    if r["nodata"] is not None:
        valid &= a != r["nodata"]
    return a, valid


def to_grid(observed_path: Path, like_path: Path, out_path: Path) -> dict:
    """Writes the observed extent on the grid of `like_path` (nearest neighbour; NoData kept) and returns the record of
    that alignment. The ONLY resampling this module does, and only when asked."""
    like = _open(like_path)
    xs, ys = like["size"]
    gt = like["gt"]
    src = _open(observed_path)
    if src["srs"] is None:
        raise GridMismatch("the observed extent has no CRS: it cannot be placed on any grid")
    nod = src["nodata"] if src["nodata"] is not None else 255
    gdal.Warp(str(out_path), str(observed_path), format="GTiff", dstSRS=like["ds"].GetProjection(), resampleAlg="near",
              errorThreshold=0, outputBounds=(gt[0], gt[3] + ys * gt[5], gt[0] + xs * gt[1], gt[3]), width=xs, height=ys,
              dstNodata=nod, warpOptions=["INIT_DEST=NO_DATA"], creationOptions=["COMPRESS=DEFLATE"])
    return {"method": "nearest neighbour onto the prediction's grid (gdal.Warp, error threshold 0)", "source": str(observed_path),
            "source_sha256": sha256_file(Path(observed_path)), "output": str(out_path), "output_sha256": sha256_file(Path(out_path)),
            "nodata": nod}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(8 << 20), b""):
            h.update(block)
    return h.hexdigest()


def score_files(predicted_path: Path, observed_path: Path, *, rule: dict, observed_flooded_value: float = 1.0) -> dict:
    """Contingency and CSI of a prediction raster against an observed-extent raster on the SAME grid.

    `rule` turns the prediction into flooded / not flooded and is recorded: {"op": "<=" | ">=" | "==", "value": x}
    (e.g. HAND ≤ x, sink depth ≥ x). The observed raster is flooded where it equals `observed_flooded_value`.
    """
    if rule.get("op") not in ("<=", ">=", "==") or not isinstance(rule.get("value"), (int, float)):
        raise ValueError("rule is {'op': '<=' | '>=' | '==', 'value': number}")
    p, o = _open(predicted_path), _open(observed_path)
    why = same_grid(p, o)
    if why:
        raise GridMismatch("refused — the rasters are not on the same grid: " + "; ".join(why))
    pv, p_ok = _values(p)
    ov, o_ok = _values(o)
    pred = {"<=": pv <= rule["value"], ">=": pv >= rule["value"], "==": pv == rule["value"]}[rule["op"]]
    c = contingency(pred, ov == observed_flooded_value, p_ok & o_ok)
    return {**c, "csi": csi(c["hits"], c["misses"], c["false_alarms"]), "rule": dict(rule),
            "excluded": {"prediction_nodata": int((~p_ok).sum()), "observed_nodata": int((~o_ok).sum())},
            "grid": {"size": list(p["size"]), "geotransform": list(p["gt"])},
            "predicted": {"path": str(predicted_path), "sha256": sha256_file(Path(predicted_path))},
            "observed": {"path": str(observed_path), "sha256": sha256_file(Path(observed_path))}}


def record(score: dict, *, evidence_class: str, observed_source: Optional[dict] = None, run_bundle: Optional[dict] = None,
           rule_approval: Optional[dict] = None, threshold: float = CSI_THRESHOLD) -> dict:
    """The validation record of a score: what it is evidence of, and the acceptance it supports.

    `observed_source` (required for `independent_real`): {"source_id", "event", "event_date", "mapping_method",
    "licence", "authorisation"} — all non-empty. `run_bundle` (the pe-flood-bundle/1 of the run being scored, required
    for `independent_real`): the observed extent must be neither one of its inputs nor one of its products.

    `rule_approval` — the Project Owner's recorded approval of the BINARY-EXTENT RULE used (`score["rule"]`: which
    operator and value turn a screening index into flooded / not flooded): {"decision_id", "approved_by",
    "approved_on", "rule": {"op", "value"}}, all non-empty, its rule equal to the rule scored. The products are indices,
    not extents, and no such rule is approved (20-m8-flood-hazard-screening.md §1.7.1 item 9). Without it a comparison
    with a real observation is recorded as EXPLORATORY: the counts and the CSI are reported, the acceptance stays
    NOT VERIFIED and `real_world_validation` stays False — this function never turns an engineer's choice of rule,
    or the provisional threshold, into a formal PASS / FAIL. With it the result is PASS / FAIL against the threshold,
    which is still recorded as provisional; acceptance itself remains the Project Owner's.
    """
    if evidence_class not in EVIDENCE_CLASSES:
        raise EvidenceRefused(f"evidence class {evidence_class!r} is not one of {EVIDENCE_CLASSES}")
    out = {"format": RECORD_FORMAT, "metric": "Critical Success Index = hits / (hits + misses + false alarms)",
           "threshold": threshold, "threshold_status": "provisional (05 §6.7)", "evidence_class": evidence_class,
           "score": score}
    if evidence_class == "synthetic_fixture":
        out.update(acceptance=NOT_VERIFIED, real_world_validation=False,
                   statement="SYNTHETIC fixture: a test of the software only — not an observation, not validation of any "
                             "flood product")
    else:
        need = ("source_id", "event", "event_date", "mapping_method", "licence", "authorisation")
        src = observed_source or {}
        lacking = [k for k in need if not str(src.get(k) or "").strip()]
        if lacking:
            raise EvidenceRefused(f"an independent observed extent must record {lacking}")
        if run_bundle is None:
            raise EvidenceRefused("the bundle of the run being scored is required: independence cannot be checked without it")
        obs_sha = score["observed"]["sha256"]
        used = {i["sha256"] for i in run_bundle.get("inputs", [])} | {f["sha256"] for f in run_bundle.get("files", {}).values()}
        if obs_sha in used or obs_sha == score["predicted"]["sha256"]:
            raise EvidenceRefused("the observed extent is an input or a product of the run being scored: a model is not "
                                  "validated against itself or against the data it was built from")
        if score["predicted"]["sha256"] not in {f["sha256"] for f in run_bundle.get("files", {}).values()}:
            raise EvidenceRefused("the scored prediction is not a product of the named run")
        if score["csi"] is None:
            out.update(acceptance=NOT_VERIFIED, real_world_validation=False,
                       statement="CSI UNDEFINED: neither raster has a flooded cell in the compared area — no skill is measured")
        elif rule_approval is None:
            out.update(acceptance=NOT_VERIFIED, real_world_validation=False, result_class="exploratory",
                       observed_source=dict(src), run_id=run_bundle.get("run_id"),
                       statement=f"EXPLORATORY: CSI {score['csi']:.4f} against an independently mapped extent, under a "
                                 "binary-extent rule that has NO recorded Project Owner approval — reported, not a "
                                 "validation result and not compared with the provisional threshold for acceptance")
        else:
            need_a = ("decision_id", "approved_by", "approved_on")
            lacking = [k for k in need_a if not str((rule_approval or {}).get(k) or "").strip()] \
                if isinstance(rule_approval, dict) else list(need_a)
            if lacking:
                raise EvidenceRefused(f"the approval of the binary-extent rule must record {lacking}")
            approved = rule_approval.get("rule")
            if not isinstance(approved, dict) or approved.get("op") != score["rule"].get("op") \
                    or not isinstance(approved.get("value"), (int, float)) or isinstance(approved.get("value"), bool) \
                    or float(approved["value"]) != float(score["rule"]["value"]):
                raise EvidenceRefused("the approved binary-extent rule is not the rule that was scored: "
                                      f"approved {approved!r}, scored {score['rule']!r}")
            ok = score["csi"] >= threshold
            out.update(acceptance="PASS" if ok else "FAIL", real_world_validation=True, result_class="formal",
                       observed_source=dict(src), run_id=run_bundle.get("run_id"), rule_approval=dict(rule_approval),
                       statement=f"CSI {score['csi']:.4f} {'≥' if ok else '<'} {threshold} (provisional threshold) against an "
                                 "independently mapped extent, under the Owner-approved binary-extent rule "
                                 f"{rule_approval['decision_id']}")
    out["record_sha256"] = hashlib.sha256(json.dumps(out, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return out
