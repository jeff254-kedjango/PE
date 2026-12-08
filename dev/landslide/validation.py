"""Susceptibility skill: ROC AUC against a held-out landslide inventory (05 §6.7) and the harness that decides what a
score is evidence of. FAIL CLOSED: nothing a caller passes can turn a comparison into a formal result.

    AUC = P(score of a landslide cell > score of a non-landslide cell) + ½ · P(equal)
        = (Σ midranks of the positives − n₊(n₊ + 1)/2) / (n₊ · n₋)                         (Mann–Whitney U / n₊n₋)

  * ties share their mean rank (a constant score gives exactly 0.5 — no skill, by definition);
  * with no positive or no negative sample the AUC is 0/0: it is reported as UNDEFINED (None) — never 0.5, never 1.0;
  * a sample without a score (NoData at that cell) or without a label is EXCLUDED and COUNTED — never scored as low;
  * every result carries its sample size, class balance and spatial coverage.

Grids. A label raster must be on the SAME grid as the scored product — same declared CRS, geotransform and size — or
the comparison is REFUSED; a raster or a sample file that declares no CRS, an unreadable CRS or another CRS is
refused. Nothing is resampled or reprojected by assumption.

Evidence. `synthetic_fixture` exercises the software only: its acceptance is always NOT VERIFIED. `independent_real`
needs the inventory's source, licence and authorisation, event dates, geometry type, mapping method, completeness and
positional uncertainty, the definition of the non-landslide samples and its checksum; it must be neither an input nor a
product of the run being scored, nor any dataset that what is scored was trained or calibrated on.

Acceptance. The 05 §6.7 target (AUC ≥ 0.75) is PROVISIONAL — not an Owner-approved acceptance decision, and no
validation protocol (which non-landslide samples, which minimum sample, which threshold) is approved. Approved
protocols live in APPROVED_PROTOCOLS below, in this file, under review — it ships EMPTY. A real comparison under a
protocol that is not in it is EXPLORATORY: the AUC is reported, the acceptance stays NOT VERIFIED. There is no
argument through which a caller supplies an approval.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import List, Optional

import numpy as np
from osgeo import gdal

from m3qa import geo

gdal.UseExceptions()
AUC_TARGET_PROVISIONAL = 0.75             # 05 §6.7 — provisional; NOT an Owner-approved acceptance threshold
EVIDENCE_CLASSES = ("synthetic_fixture", "independent_real")
RECORD_FORMAT = "pe-landslide-validation/1"
NOT_VERIFIED = "NOT VERIFIED"
DATA_BLOCKED = "NOT VERIFIED — DATA-BLOCKED"
METRIC = "ROC AUC (Mann–Whitney, midranks for ties) of the screening index against landslide / non-landslide samples"

# Owner-approved validation protocols: protocol id → {"decision_id", "approved_on", "auc_threshold",
# "negatives_definition", "minimum_positives", "minimum_negatives"}. EMPTY: no protocol and no acceptance threshold has
# been approved by the Project Owner. An entry is added only by a reviewed change to this file that cites the Owner's
# recorded decision — never by an argument, a file or an environment variable at run time.
APPROVED_PROTOCOLS: dict = {}

INVENTORY_FIELDS = ("source_id", "provider", "licence", "authorisation", "event_date_start", "event_date_end",
                    "geometry_type", "mapping_method", "completeness", "positional_uncertainty_m", "negatives_definition",
                    "sha256")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}\Z")
_SHA = re.compile(r"^[0-9a-f]{64}\Z")

DATA_REQUIREMENTS = (
    "an inventory of observed landslides inside the M3 processing extents of Nairobi, Mombasa and / or Nakuru, from a "
    "named source (DS-LS-004: National Disaster Operations Centre / county disaster units; or a published scientific "
    "inventory), obtained under a recorded licence or data-sharing agreement AND the Project Owner's authorisation",
    "per landslide: geometry (point, or better the source-area polygon), its CRS, the event date or date range, the "
    "mapping method (field survey, image interpretation, report geocoding) and the positional uncertainty in metres",
    "a statement of completeness: the area and period that were actually surveyed, and what was not (report-based "
    "catalogues such as NASA GLC / COOLR are biased towards roads and settlements and are sparse in Kenya)",
    "the definition of NON-landslide samples (the surveyed area minus mapped landslides plus a buffer; never 'everywhere "
    "nothing was reported'), fixed and approved before any score is computed",
    "independence: the inventory is not an input or an output of the run, and not a dataset the scored index was trained "
    "or calibrated on (version 1.0.0 is not fitted to anything)",
    "the file's SHA-256, recorded at acquisition, and its catalogue entry (03 §F)",
    "an Owner-approved validation protocol: the metric (ROC AUC), the acceptance threshold (0.75 is provisional), the "
    "minimum number of landslide and non-landslide samples, and the spatial / temporal hold-out rule",
    "enough events: an AUC from a handful of positives has a confidence interval too wide to accept or reject anything",
)
PROCEDURE = (
    "1. register the inventory: catalogue row, licence / authorisation evidence, SHA-256 (no file is used before this)",
    "2. reproject it EXPLICITLY to EPSG:32737 with its declared CRS and write the sample file "
    "{crs, samples: [{x, y, label, event_date}]} or a 0 / 1 / NoData label raster on the product grid "
    "(`validation.same_grid` refuses anything else)",
    "3. split spatially and temporally BEFORE looking at any score: `learning.blocked_split` (blocks with an interior "
    "buffer at least half the widest feature window) and `learning.temporal_split`; keep the split record",
    "4. if a model is to be fitted: fit on the training fold only, calibrate on the calibration fold only "
    "(`learning.fit_calibrate_validate`); the screening index of version 1.0.0 needs no fitting",
    "5. score the HELD-OUT fold only: `python3 -m landslide auc --index … --samples … --evidence independent_real "
    "--inventory-source … --run-bundle …`",
    "6. the record is EXPLORATORY / NOT VERIFIED until the Project Owner approves a protocol and it is added to "
    "validation.APPROVED_PROTOCOLS by a reviewed change; only then is a PASS / FAIL against the approved threshold formal",
    "7. only after a formal result may a later version of the twin contract let a coverage state rise above "
    "'processed_awaiting_qc' — version 1 of the contract has no such path",
)


class GridMismatch(ValueError):
    """The two rasters are not on the same grid, or a CRS is missing, unreadable or different."""


class EvidenceRefused(ValueError):
    """The inventory cannot count as what it claims to be."""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(8 << 20), b""):
            h.update(block)
    return h.hexdigest()


# ---- the metric ------------------------------------------------------------------------------------------------------

def roc_auc(scores, labels) -> dict:
    """ROC AUC of `scores` (float; NaN = no score) against `labels` (1 = landslide, 0 = non-landslide; anything else,
    NaN included = no label). Returns the AUC (None = UNDEFINED) with the counts it rests on."""
    s = np.asarray(scores, dtype=np.float64).ravel()
    y = np.asarray(labels, dtype=np.float64).ravel()
    if s.shape != y.shape:
        raise ValueError(f"scores and labels differ in size: {s.size} vs {y.size}")
    has_score = np.isfinite(s)
    has_label = (y == 1) | (y == 0)
    use = has_score & has_label
    s, y = s[use], y[use]
    n_pos, n_neg = int((y == 1).sum()), int((y == 0).sum())
    out = {"samples_given": int(use.size), "samples_scored": int(use.sum()), "positives": n_pos, "negatives": n_neg,
           "prevalence": (n_pos / (n_pos + n_neg)) if (n_pos + n_neg) else None,
           "excluded": {"no_score": int((~has_score & has_label).sum()), "no_label": int((has_score & ~has_label).sum()),
                        "neither": int((~has_score & ~has_label).sum())},
           "distinct_scores": int(np.unique(s).size), "auc": None, "auc_status": None}
    if n_pos == 0 or n_neg == 0:
        out["auc_status"] = ("UNDEFINED: " + ("no landslide sample" if n_pos == 0 else "no non-landslide sample")
                             + " among the scored samples — a single class has no ROC curve")
        return out
    _, inverse, counts = np.unique(s, return_inverse=True, return_counts=True)
    first = np.concatenate(([0], np.cumsum(counts)[:-1]))                 # samples strictly below each distinct value
    midrank = first + (counts + 1) / 2.0                                  # mean of the ranks first+1 … first+count
    r_pos = float(midrank[inverse][y == 1].sum())
    out["auc"] = (r_pos - n_pos * (n_pos + 1) / 2.0) / (n_pos * n_neg)
    out["auc_status"] = "computed"
    return out


# ---- inputs ----------------------------------------------------------------------------------------------------------

def _open(path: Path, what: str) -> dict:
    try:
        ds = gdal.Open(str(path))
    except RuntimeError as exc:
        raise GridMismatch(f"{what}: cannot be opened ({str(exc)[:120]})") from None
    try:
        srs = geo.verified_srs(ds.GetProjection(), f"{what} ({Path(path).name})")
    except geo.CRSError as exc:
        raise GridMismatch(str(exc)) from None
    b = ds.GetRasterBand(1)
    return {"ds": ds, "band": b, "gt": ds.GetGeoTransform(), "size": (ds.RasterXSize, ds.RasterYSize), "srs": srs,
            "nodata": b.GetNoDataValue(), "path": str(path)}


def same_grid(a: dict, b: dict) -> List[str]:
    """Why two opened rasters are not on the same grid (empty = they are)."""
    out = []
    if not a["srs"].IsSame(b["srs"]):
        out.append("CRS differs")
    if a["size"] != b["size"]:
        out.append(f"size differs: {a['size']} vs {b['size']}")
    if any(abs(x - y) > 1e-9 * max(1.0, abs(x)) for x, y in zip(a["gt"], b["gt"])):
        out.append(f"geotransform differs: {a['gt']} vs {b['gt']}")
    return out


def _values(r: dict):
    a = r["band"].ReadAsArray().astype(np.float64)
    ok = np.isfinite(a)
    if r["nodata"] is not None:
        ok &= a != r["nodata"]
    return np.where(ok, a, np.nan)


def _coverage(scored_cells: int, index_valid: int, rows: np.ndarray, cols: np.ndarray, gt) -> dict:
    out = {"index_valid_cells": int(index_valid), "scored_cells": int(scored_cells),
           "scored_fraction_of_index_valid_cells": (scored_cells / index_valid) if index_valid else None, "scored_bounds": None}
    if rows.size:
        out["scored_bounds"] = [gt[0] + int(cols.min()) * gt[1], gt[3] + (int(rows.max()) + 1) * gt[5],
                                gt[0] + (int(cols.max()) + 1) * gt[1], gt[3] + int(rows.min()) * gt[5]]
    return out


def score_rasters(index_path: Path, labels_path: Path) -> dict:
    """AUC of an index raster against a label raster (1 = landslide, 0 = non-landslide, NoData / other = no label) on
    the SAME grid. Refused otherwise — nothing is resampled."""
    p, o = _open(index_path, "index raster"), _open(labels_path, "label raster")
    why = same_grid(p, o)
    if why:
        raise GridMismatch("refused — the rasters are not on the same grid: " + "; ".join(why))
    pv, ov = _values(p), _values(o)
    res = roc_auc(pv, ov)
    scored = np.isfinite(pv) & ((ov == 1) | (ov == 0))
    rows, cols = np.nonzero(scored)
    return {**res, "kind": "raster", "label_values_other_than_0_1": int((np.isfinite(ov) & (ov != 0) & (ov != 1)).sum()),
            "spatial_coverage": _coverage(int(scored.sum()), int(np.isfinite(pv).sum()), rows, cols, p["gt"]),
            "grid": {"size": list(p["size"]), "geotransform": list(p["gt"])},
            "predicted": {"path": str(index_path), "sha256": sha256_file(Path(index_path))},
            "observed": {"path": str(labels_path), "sha256": sha256_file(Path(labels_path))}}


def load_samples(path: Path) -> dict:
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise EvidenceRefused(f"sample file unreadable: {exc}") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("samples"), list):
        raise EvidenceRefused("a sample file is {crs, samples: [{x, y, label, event_date?}]}")
    return doc


def score_samples(index_path: Path, samples_path: Path) -> dict:
    """AUC of an index raster at sample points: {"crs": "EPSG:…", "samples": [{"x", "y", "label": 0 | 1, …}]} with
    coordinates in the raster's CRS. The file must DECLARE that CRS; a sample outside the raster or on a cell without
    a value is excluded and counted."""
    p = _open(index_path, "index raster")
    doc = load_samples(samples_path)
    crs = doc.get("crs")
    if not isinstance(crs, str) or not crs.strip():
        raise GridMismatch("the sample file declares no CRS — refused (a CRS is never assumed)")
    m = re.match(r"^EPSG:(\d+)\Z", crs.strip())
    if not m:
        raise GridMismatch(f"the sample file's CRS {crs!r} cannot be read (EPSG:<code> expected) — refused")
    try:
        srs = geo.srs_epsg(int(m.group(1)))
    except RuntimeError as exc:
        raise GridMismatch(f"the sample file's CRS {crs!r} cannot be read ({str(exc)[:80]}) — refused") from None
    if not srs.IsSame(p["srs"]):
        raise GridMismatch(f"the sample file's CRS is {crs}, not the raster's — refused, not reprojected by assumption")
    pv = _values(p)
    gt, (xs, ys) = p["gt"], p["size"]
    scores, labels, rows, cols = [], [], [], []
    outside = 0
    for smp in doc["samples"]:
        try:
            x, y = float(smp["x"]), float(smp["y"])
        except (KeyError, TypeError, ValueError):
            raise EvidenceRefused("every sample needs numeric x and y") from None
        c, r = int(np.floor((x - gt[0]) / gt[1])), int(np.floor((y - gt[3]) / gt[5]))
        lab = smp.get("label")
        lab = float(lab) if isinstance(lab, (int, float)) and not isinstance(lab, bool) else np.nan
        if not (0 <= c < xs and 0 <= r < ys):
            outside += 1
            continue
        scores.append(pv[r, c])
        labels.append(lab)
        rows.append(r)
        cols.append(c)
    s, y = np.asarray(scores, dtype=np.float64), np.asarray(labels, dtype=np.float64)
    res = roc_auc(s, y)
    res["samples_given"] = len(doc["samples"])
    res["excluded"]["outside_raster"] = outside
    use = np.isfinite(s) & ((y == 1) | (y == 0))
    rr, cc = np.asarray(rows, dtype=np.int64)[use], np.asarray(cols, dtype=np.int64)[use]
    cov = _coverage(int(np.unique(rr * xs + cc).size) if rr.size else 0, int(np.isfinite(pv).sum()), rr, cc, gt)
    return {**res, "kind": "samples", "spatial_coverage": cov, "grid": {"size": list(p["size"]), "geotransform": list(gt)},
            "predicted": {"path": str(index_path), "sha256": sha256_file(Path(index_path))},
            "observed": {"path": str(samples_path), "sha256": sha256_file(Path(samples_path))}}


# ---- what a score is evidence of ---------------------------------------------------------------------------------------

def check_inventory_source(src: Optional[dict], observed_sha256: Optional[str] = None) -> dict:
    """The record a REAL inventory must bring. Raises EvidenceRefused naming what is missing."""
    src = src if isinstance(src, dict) else {}
    lacking = [k for k in INVENTORY_FIELDS if not str(src.get(k) if src.get(k) is not None else "").strip()]
    if lacking:
        raise EvidenceRefused(f"an independent inventory must record {lacking}")
    for k in ("event_date_start", "event_date_end"):
        if not _DATE.match(str(src[k])):
            raise EvidenceRefused(f"{k} is an ISO date (YYYY-MM-DD)")
    if src["event_date_start"] > src["event_date_end"]:
        raise EvidenceRefused("the event dates are not a range")
    if not _SHA.match(str(src["sha256"])):
        raise EvidenceRefused("the inventory's SHA-256 is missing")
    if observed_sha256 is not None and src["sha256"] != observed_sha256:
        raise EvidenceRefused("the scored file is not the inventory file whose checksum was recorded")
    try:
        if float(src["positional_uncertainty_m"]) < 0:
            raise ValueError
    except (TypeError, ValueError):
        raise EvidenceRefused("positional_uncertainty_m is a non-negative number of metres") from None
    return dict(src)


def record(score: dict, *, evidence_class: str, inventory_source: Optional[dict] = None, run_bundle: Optional[dict] = None,
           fitted_on: Optional[List[str]] = None, protocol_id: Optional[str] = None) -> dict:
    """The validation record of a score: what it is evidence of, and the acceptance it supports.

    `independent_real` needs `inventory_source` (INVENTORY_FIELDS), the `run_bundle` of the run that produced the
    scored raster (pe-landslide-bundle/1) and `fitted_on`: the SHA-256 of every dataset the scored quantity was
    trained or calibrated on ([] only when the bundle records that nothing was). `protocol_id` only NAMES a protocol:
    the result is formal only when that id is a key of APPROVED_PROTOCOLS in this file — which is empty. Nothing
    passed here can add to it.
    """
    if evidence_class not in EVIDENCE_CLASSES:
        raise EvidenceRefused(f"evidence class {evidence_class!r} is not one of {EVIDENCE_CLASSES}")
    out = {"format": RECORD_FORMAT, "metric": METRIC, "provisional_target": AUC_TARGET_PROVISIONAL,
           "target_status": "provisional (05 §6.7) — not an Owner-approved acceptance threshold",
           "approved_protocols_registered": len(APPROVED_PROTOCOLS), "evidence_class": evidence_class, "score": score}
    if evidence_class == "synthetic_fixture":
        out.update(acceptance=NOT_VERIFIED, real_world_validation=False, result_class="software_test",
                   statement="SYNTHETIC fixture: a test of the software only — not an observation, not accuracy, not "
                             "validation of any landslide product")
    else:
        src = check_inventory_source(inventory_source, score.get("observed", {}).get("sha256"))
        if not isinstance(run_bundle, dict) or run_bundle.get("format") != "pe-landslide-bundle/1":
            raise EvidenceRefused("the pe-landslide-bundle/1 of the run being scored is required: independence cannot be "
                                  "checked without it")
        obs = score["observed"]["sha256"]
        products = {f["sha256"] for f in run_bundle.get("files", {}).values()}
        used = {i["sha256"] for i in run_bundle.get("inputs", [])} | products
        if obs in used or obs == score["predicted"]["sha256"]:
            raise EvidenceRefused("the inventory is an input or a product of the run being scored: a product is not "
                                  "validated against itself or against the data it was built from")
        if score["predicted"]["sha256"] not in products:
            raise EvidenceRefused("the scored raster is not a product of the named run")
        if not isinstance(fitted_on, list) or not all(_SHA.match(str(x)) for x in fitted_on):
            raise EvidenceRefused("`fitted_on` (the SHA-256 of every dataset used to train or calibrate what is scored) is "
                                  "required — held-out status cannot be checked without it")
        unfitted = all((run_bundle.get(k) or {}).get("performed") is False for k in ("training", "calibration"))
        if not fitted_on and not unfitted:
            raise EvidenceRefused("the run records training or calibration but no fitting dataset is declared")
        if obs in set(fitted_on):
            raise EvidenceRefused("the inventory was used to train or calibrate what is scored: it is not held out")
        base = dict(inventory_source=src, run_id=run_bundle.get("run_id"), fitted_on=list(fitted_on),
                    protocol_id=protocol_id)
        protocol = APPROVED_PROTOCOLS.get(protocol_id) if isinstance(protocol_id, str) else None
        if score.get("auc") is None:
            out.update(acceptance=NOT_VERIFIED, real_world_validation=False, result_class="undefined", **base,
                       statement=f"AUC {score.get('auc_status')} — no skill is measured")
        elif protocol is None:
            out.update(acceptance=NOT_VERIFIED, real_world_validation=False, result_class="exploratory", **base,
                       statement=f"EXPLORATORY: AUC {score['auc']:.4f} ({score['positives']} landslide / {score['negatives']} "
                                 "non-landslide samples) against an independent inventory. No Owner-approved validation "
                                 "protocol or acceptance threshold is registered: reported, not a validation result, and "
                                 "not compared with the provisional target for acceptance")
        elif score["positives"] < protocol["minimum_positives"] or score["negatives"] < protocol["minimum_negatives"] \
                or src["negatives_definition"] != protocol["negatives_definition"]:
            out.update(acceptance=NOT_VERIFIED, real_world_validation=False, result_class="exploratory", **base,
                       statement=f"EXPLORATORY: AUC {score['auc']:.4f}; the comparison does not meet protocol {protocol_id!r} "
                                 "(sample size or definition of the non-landslide samples)")
        else:
            ok = score["auc"] >= protocol["auc_threshold"]
            out.update(acceptance="PASS" if ok else "FAIL", real_world_validation=True, result_class="formal", **base,
                       protocol=dict(protocol),
                       statement=f"AUC {score['auc']:.4f} {'≥' if ok else '<'} {protocol['auc_threshold']} under the "
                                 f"Owner-approved protocol {protocol_id} ({protocol['decision_id']})")
    out["record_sha256"] = hashlib.sha256(json.dumps(out, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return out


def data_blocked_record(run_bundle: Optional[dict] = None, searched: Optional[dict] = None) -> dict:
    """The record of the validation gate while NO inventory exists: nothing is scored, nothing is invented."""
    out = {"format": RECORD_FORMAT, "metric": METRIC, "gate": DATA_BLOCKED, "acceptance": NOT_VERIFIED, "auc": None,
           "real_world_validation": False, "evidence_class": "none", "provisional_target": AUC_TARGET_PROVISIONAL,
           "target_status": "provisional (05 §6.7) — not an Owner-approved acceptance threshold",
           "approved_protocols_registered": len(APPROVED_PROTOCOLS),
           "reason": "no independent, authorised landslide inventory is available on this host: DS-LS-004 (national / "
                     "county inventory) is unavailable, DS-LS-002 (NASA GLC / COOLR) and DS-LS-001 (LHASA) are not "
                     "acquired and their licences are not verified. No observation was invented and no AUC was computed",
           "run_id": (run_bundle or {}).get("run_id"), "inventory_search": searched,
           "data_requirements": list(DATA_REQUIREMENTS), "procedure_when_data_exists": list(PROCEDURE)}
    out["record_sha256"] = hashlib.sha256(json.dumps(out, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return out
