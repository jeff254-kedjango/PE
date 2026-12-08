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

Formal or exploratory (M8 closure, 2026-12-07). A real comparison is FORMAL (PASS / FAIL) only when the Project Owner
has approved BOTH the exact CSI threshold for formal acceptance AND the exact binary-extent rule that was scored
(which index layer, operator, value), and both approvals are listed in `dev/flood/owner-approvals.json` — a file of the
repository, read from that path only, that ships EMPTY. Nothing a caller passes (no argument of `record`, no
command-line option, no environment variable) is an approval or a threshold: self-asserted strings are not proof of
the Owner's decision. Without both approvals the comparison is EXPLORATORY: counts and CSI are reported, the
acceptance is NOT VERIFIED, and the provisional 0.5 of 05 §6.7 is not applied. What that file proves is limited — see
`load_owner_approvals`. The twin database does not believe it: it verifies a formal record against its own
Owner-controlled registry (flood_validation_approval, twin migration 0024).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Optional

import numpy as np
from osgeo import gdal, osr

gdal.UseExceptions()
# 05 §6.7. PROVISIONAL: no Project Owner approval exists for it. It is reported for context and is NEVER applied for
# acceptance — the only threshold a formal result is compared with is the one approved in OWNER_APPROVALS.
PROVISIONAL_CSI_THRESHOLD = 0.5
METRIC_ID = "csi"
EVIDENCE_CLASSES = ("synthetic_fixture", "independent_real")
RECORD_FORMAT = "pe-flood-validation/2"
NOT_VERIFIED = "NOT VERIFIED"
OWNER_APPROVALS = Path(__file__).resolve().parent / "owner-approvals.json"
APPROVALS_FORMAT = "pe-flood-owner-approvals/1"
_OBSERVED_SOURCE_FIELDS = ("source_id", "event", "event_date", "mapping_method", "licence", "authorisation")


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


def _number(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and x == x and abs(x) != float("inf")


def load_owner_approvals() -> dict:
    """The Project Owner's approvals in OWNER_APPROVALS — the ONLY source of an approval in this harness.

    Returns {"path", "sha256", "csi_threshold": [entry …], "binary_extent_rule": [entry …]} with the complete APPROVED
    entries only. An absent file is no approval; a file that is unreadable or not of the expected format is REFUSED
    (never read as "nothing to check").

    What this proves, and what it does not: the entry is in the file the repository ships at this path — the Owner
    controls what is committed there. It is not a signature: someone who can edit the working tree can edit the file,
    so a FORMAL record of this harness is a classification under the repository's content, not proof of the Owner's
    decision. The twin database therefore re-verifies every formal record against its own registry, which no runtime
    credential can write."""
    out = {"path": "dev/flood/owner-approvals.json", "sha256": None, "csi_threshold": [], "binary_extent_rule": []}
    if not OWNER_APPROVALS.is_file():
        return out
    raw = OWNER_APPROVALS.read_bytes()
    out["sha256"] = hashlib.sha256(raw).hexdigest()
    try:
        doc = json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise EvidenceRefused(f"the Owner approvals file is unreadable: {exc}") from exc
    if not isinstance(doc, dict) or doc.get("format") != APPROVALS_FORMAT or not isinstance(doc.get("approvals"), list):
        raise EvidenceRefused(f"the Owner approvals file is not a {APPROVALS_FORMAT} document")
    for a in doc["approvals"]:
        if not isinstance(a, dict) or a.get("decision") != "APPROVED" \
                or any(not isinstance(a.get(k), str) or not a[k].strip() for k in ("id", "approved_by", "date", "reference")):
            continue
        if a.get("kind") == "csi_threshold" and a.get("metric") == METRIC_ID and _number(a.get("threshold")) \
                and 0 < a["threshold"] <= 1:
            out["csi_threshold"].append(dict(a))
        elif a.get("kind") == "binary_extent_rule" and isinstance(a.get("layer"), str) and a["layer"].strip() \
                and a.get("op") in ("<=", ">=", "==") and _number(a.get("value")):
            out["binary_extent_rule"].append(dict(a))
    return out


def record_sha256(rec: dict) -> str:
    """The integrity hash of a validation record: SHA-256 over its canonical JSON without `record_sha256`."""
    return hashlib.sha256(canonical(rec).encode("utf-8")).hexdigest()


def canonical(rec: dict) -> str:
    """The exact text the integrity hash is computed over (the twin database stores and re-hashes this text)."""
    return json.dumps({k: v for k, v in rec.items() if k != "record_sha256"}, sort_keys=True, ensure_ascii=False)


def record(score: dict, *, evidence_class: str, observed_source: Optional[dict] = None, run_bundle: Optional[dict] = None) -> dict:
    """The validation record of a score: what it is evidence of, and the acceptance it supports.

    `observed_source` (required for `independent_real`): {"source_id", "event", "event_date", "mapping_method",
    "licence", "authorisation"} — all non-empty. `run_bundle` (the pe-flood-bundle/1 of the run being scored, required
    for `independent_real`): the scored prediction must be exactly one PRODUCT of that run (its layer is the index the
    rule is applied to) and the observed extent must be neither one of its inputs nor one of its files.

    There is NO approval argument and NO threshold argument. The record is FORMAL (PASS / FAIL, against the approved
    threshold) only when `load_owner_approvals()` lists exactly one approved CSI threshold and an approval of exactly
    the rule scored — layer, operator and value. Otherwise a real comparison is EXPLORATORY: counts and CSI are
    reported, the acceptance is NOT VERIFIED, `real_world_validation` is False, `threshold` is None (the provisional
    0.5 is named and not applied) and `missing_approvals` says what the Owner has not approved. Acceptance of a flood
    product remains the Project Owner's, and registration in the twin is verified again there."""
    if evidence_class not in EVIDENCE_CLASSES:
        raise EvidenceRefused(f"evidence class {evidence_class!r} is not one of {EVIDENCE_CLASSES}")
    out = {"format": RECORD_FORMAT, "metric": "Critical Success Index = hits / (hits + misses + false alarms)",
           "metric_id": METRIC_ID, "threshold": None,
           "threshold_status": f"no threshold applied — the {PROVISIONAL_CSI_THRESHOLD} of 05 §6.7 is PROVISIONAL and has "
                               "no Project Owner approval",
           "evidence_class": evidence_class, "score": score}
    if evidence_class == "synthetic_fixture":
        out.update(acceptance=NOT_VERIFIED, real_world_validation=False,
                   statement="SYNTHETIC fixture: a test of the software only — not an observation, not validation of any "
                             "flood product")
    else:
        src = observed_source or {}
        lacking = [k for k in _OBSERVED_SOURCE_FIELDS if not str(src.get(k) or "").strip()]
        if lacking:
            raise EvidenceRefused(f"an independent observed extent must record {lacking}")
        if run_bundle is None:
            raise EvidenceRefused("the bundle of the run being scored is required: independence cannot be checked without it")
        obs_sha = score["observed"]["sha256"]
        used = {i["sha256"] for i in run_bundle.get("inputs", [])} | {f["sha256"] for f in run_bundle.get("files", {}).values()}
        if obs_sha in used or obs_sha == score["predicted"]["sha256"]:
            raise EvidenceRefused("the observed extent is an input or a product of the run being scored: a model is not "
                                  "validated against itself or against the data it was built from")
        mine = [p for p in run_bundle.get("products", []) if p.get("sha256") == score["predicted"]["sha256"]]
        if len(mine) != 1 or run_bundle.get("files", {}).get(mine[0].get("path"), {}).get("sha256") != mine[0]["sha256"]:
            raise EvidenceRefused("the scored prediction is not a product of the named run (exactly one product of the "
                                  "run's bundle must have its checksum)")
        product = mine[0]
        rule = {"layer": product["layer"], "op": score["rule"]["op"], "value": score["rule"]["value"]}
        out.update(observed_source={k: str(src[k]) for k in _OBSERVED_SOURCE_FIELDS}, rule=rule,
                   product={"layer": product["layer"], "county_iso": product.get("county_iso"),
                            "scenario_id": (product.get("scenario") or {}).get("id"), "path": product.get("path"),
                            "sha256": product["sha256"]},
                   run={"run_id": run_bundle.get("run_id"), "bundle_sha256": run_bundle.get("bundle_sha256"),
                        "model": run_bundle.get("model")})
        if score["csi"] is None:
            out.update(acceptance=NOT_VERIFIED, real_world_validation=False,
                       statement="CSI UNDEFINED: neither raster has a flooded cell in the compared area — no skill is measured")
        else:
            approvals = load_owner_approvals()
            thresholds = approvals["csi_threshold"]
            rules = [a for a in approvals["binary_extent_rule"]
                     if a["layer"] == rule["layer"] and a["op"] == rule["op"] and float(a["value"]) == float(rule["value"])]
            missing = []
            if len(thresholds) != 1:
                missing.append("csi_threshold: no Project Owner approval of a CSI threshold for formal acceptance is recorded"
                               if not thresholds else "csi_threshold: more than one approved threshold is recorded — ambiguous")
            if len(rules) != 1:
                missing.append(f"binary_extent_rule: no Project Owner approval of the rule scored ({rule['layer']} "
                               f"{rule['op']} {rule['value']:g}) is recorded" if not rules
                               else "binary_extent_rule: the rule scored is approved more than once — ambiguous")
            if missing:
                out.update(acceptance=NOT_VERIFIED, real_world_validation=False, result_class="exploratory",
                           missing_approvals=missing,
                           statement=f"EXPLORATORY: CSI {score['csi']:.4f} against an independently mapped extent. Reported, "
                                     "not a validation result and not an acceptance: " + "; ".join(missing))
            else:
                threshold = float(thresholds[0]["threshold"])
                ok = score["csi"] >= threshold
                out.update(acceptance="PASS" if ok else "FAIL", real_world_validation=True, result_class="formal",
                           threshold=threshold,
                           threshold_status=f"approved by the Project Owner ({thresholds[0]['id']}: {thresholds[0]['reference']})",
                           approvals={"registry": {"path": approvals["path"], "sha256": approvals["sha256"]},
                                      "csi_threshold": thresholds[0], "binary_extent_rule": rules[0]},
                           statement=f"FORMAL {'PASS' if ok else 'FAIL'}: CSI {score['csi']:.4f} {'≥' if ok else '<'} {threshold:g} "
                                     f"(threshold approval {thresholds[0]['id']}) against an independently mapped extent, "
                                     f"under the binary-extent rule approval {rules[0]['id']} — as listed in "
                                     f"{approvals['path']}; the twin verifies both against its own registry")
    out["record_sha256"] = record_sha256(out)
    return out
