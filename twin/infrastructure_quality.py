"""Quality and completeness report of the M10 infrastructure register (05 §6.8, §6.10), per family and county.

    export TWIN_DATABASE_URL=postgresql+psycopg2://twin_worker@db:5432/twin
    python -m PE.twin.infrastructure_quality [--today YYYY-MM-DD]

Run as the registrar (twin_worker): a credential under row security sees C0 rows only, and the report says which
scope it measured. Evidence language is strict — PASS / FAIL / NOT RUN / NOT VERIFIED — and the kind of evidence is
stated per cell: `none` (no record), `synthetic_fixture` (software verification only — never a quality statement
about a real dataset) or `real_source`.

  attribute completeness   class, owner / operator and source date present, against the PROVISIONAL 95 % target.
                           PASS / FAIL only for real records; a synthetic measurement is reported as a number and
                           NOT VERIFIED; no records → NOT RUN.
  sensitivity assignment   infrastructure-kind assets with a register row carrying C0 or C4, of all such assets.
                           The database makes anything below 100 % impossible to commit (migration 0026); the report
                           measures it anyway and FAILS on any unclassified asset.
  freshness                the newest and oldest source date and their age. 05 §6.10 defines NO freshness SLA for
                           infrastructure layers: the status is NOT VERIFIED until the Project Owner sets one — no
                           threshold is invented here.
  positional accuracy      NOT VERIFIED. RMSE against an independent reference sample of ≥ 50 per class per county
                           (roads ≤ 5 m, point facilities ≤ 25 m — provisional) needs a reference sample that does not
                           exist. `positional_accuracy()` is the harness: it fails closed — a synthetic, non-independent,
                           undersized or unnamed reference never yields more than NOT VERIFIED, and a real one yields
                           MEASURED, never PASS (the thresholds are not Owner-approved).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import sys
from typing import Optional, Sequence

from sqlalchemy import text

from PE.twin import infrastructure_contract as C

NOT_VERIFIED, NOT_RUN, PASS, FAIL, MEASURED = "NOT VERIFIED", "NOT RUN", "PASS", "FAIL", "MEASURED"
EVIDENCE = {None: "none", True: "synthetic_fixture", False: "real_source"}
_NO_REFERENCE = ("no independent reference sample exists (05 §6.8: ≥ 50 per class per county); the RMSE targets are "
                 "provisional, not Owner-approved")
_NO_SLA = "05 §6.10 defines no freshness SLA for infrastructure layers — a Project Owner decision; none is invented"

CELLS_SQL = """
    SELECT u.code, i.family, i.is_synthetic, count(*) AS n,
           count(i.asset_class), count(i.owner_operator), count(i.source_date),
           count(*) FILTER (WHERE i.sensitivity_class = 'C0'), count(*) FILTER (WHERE i.sensitivity_class = 'C4'),
           count(*) FILTER (WHERE i.sensitivity_class IS NULL OR i.sensitivity_class NOT IN ('C0', 'C4')),
           min(i.source_date), max(i.source_date), min(d.source_date), max(d.source_date)
      FROM infrastructure_asset i JOIN admin_unit u USING (admin_unit_uid) JOIN infrastructure_dataset d USING (dataset_uid)
     GROUP BY 1, 2, 3"""
# assets of an infrastructure kind without a register row (the county of such an asset is unknown: it has no row)
UNCLASSIFIED_SQL = """
    SELECT a.kind, count(*) FROM asset a
     WHERE a.kind IN (""" + ", ".join(f"'{k}'" for k in C.KINDS) + """) AND NOT EXISTS (SELECT 1 FROM infrastructure_asset i WHERE i.asset_uid = a.asset_uid)
     GROUP BY 1"""


def _fraction(n: int, total: int) -> Optional[float]:
    return None if total == 0 else round(n / total, 6)


def positional_accuracy(family: str, offsets_m: Sequence[float], reference: Optional[dict]) -> dict:
    """RMSE of the offsets (metres, asset to reference position) for one class in one county — and whether that may
    be called anything. Fails closed: every gate that is not met leaves the status NOT VERIFIED and says why.

    reference: {"source": str, "independent": bool, "synthetic": bool, "evidence_ref": str} — what the reference
    positions are. A status better than NOT VERIFIED needs a NAMED, INDEPENDENT, REAL reference of at least 50
    positions; even then the result is MEASURED, never PASS: the 05 §6.8 thresholds are provisional."""
    target = C.QUALITY_TARGETS["positional_rmse_m"].get(family)
    # the ≥ 50-per-class-per-county rule is stated for roads and point facilities ONLY (05 §6.8); none is invented
    need = (C.QUALITY_TARGETS["reference_sample_min_per_class_per_county"]
            if family in C.QUALITY_TARGETS["reference_sample_families"] else None)
    reasons = []
    vals = list(offsets_m or [])
    usable = bool(vals) and all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0 for v in vals)
    if not usable:
        reasons.append("no usable offsets (finite, non-negative metres)")
    if not isinstance(reference, dict):
        reasons.append(_NO_REFERENCE)
        reference = {}
    else:
        if not str(reference.get("source") or "").strip() or not str(reference.get("evidence_ref") or "").strip():
            reasons.append("the reference sample is not named (source and evidence reference)")
        if reference.get("synthetic") is not False:
            reasons.append("the reference sample is synthetic or does not state that it is real: a synthetic comparison is a "
                           "software test, never accuracy")
        if reference.get("independent") is not True:
            reasons.append("the reference sample is not independent of the dataset it would validate")
    if need is None:
        reasons.append(f"05 §6.8 defines no reference-sample rule for the family {family!r} (an Owner decision; none is invented)")
    elif len(vals) < need:
        reasons.append(f"{len(vals)} reference positions; at least {need} per class per county are required")
    if target is None:
        reasons.append(f"05 §6.8 defines no positional target for the family {family!r}")
    rmse = round(math.sqrt(sum(v * v for v in vals) / len(vals)), 3) if usable else None
    out = {"family": family, "n": len(vals), "required_n": need, "provisional_target_rmse_m": target,
           "target_status": C.QUALITY_TARGETS["status"],
           "reference": {k: reference.get(k) for k in ("source", "independent", "synthetic", "evidence_ref")}}
    if reasons:
        # the number is kept only as what it is: arithmetic on the given offsets, not an accuracy
        return {**out, "status": NOT_VERIFIED, "rmse_m": None, "computed_rmse_m_not_an_accuracy": rmse, "reasons": reasons}
    return {**out, "status": MEASURED, "rmse_m": rmse, "within_provisional_target": rmse <= target,
            "reasons": ["measured against a named, independent, real reference sample; the target is provisional — this is not "
                        "an acceptance (PASS) until the Project Owner approves the threshold and the protocol"]}


def _cell(family: str, iso: str, synthetic: Optional[bool], row, today: dt.date) -> dict:
    target = C.QUALITY_TARGETS["attribute_completeness_min"]
    n = row[3] if row else 0
    evidence = EVIDENCE[synthetic if row else None]
    out = {"county": iso, "county_name": C.COUNTIES[iso], "family": family, "evidence": evidence, "assets": n}
    if not row:
        return {**out,
                "attribute_completeness": {"status": NOT_RUN, "reason": "no registered record", "target": target},
                "sensitivity_assignment": {"status": NOT_RUN, "reason": "no registered record", "target": 1.0},
                "freshness": {"status": NOT_RUN, "reason": "no registered record"},
                "positional_accuracy": {"status": NOT_VERIFIED, "reason": _NO_REFERENCE},
                "note": "no record is not 'no infrastructure': the family is not acquired for this county"}
    per = {"asset_class": _fraction(row[4], n), "owner_operator": _fraction(row[5], n), "source_date": _fraction(row[6], n)}
    meets = all(v is not None and v >= target for v in per.values())
    classified = row[7] + row[8]
    newest, oldest = row[11], row[10]
    completeness = {"per_attribute": per, "target": target, "target_status": C.QUALITY_TARGETS["status"],
                    "meets_provisional_target": meets,
                    "below_target": sorted(k for k, v in per.items() if v is None or v < target)}
    sensitivity = {"classified": classified, "unclassified": row[9], "fraction": _fraction(classified, n), "target": 1.0,
                   "by_class": {"C0": row[7], "C4": row[8]}, "enforced_by": "migration 0026 (NOT NULL, no default; deferred check)"}
    if synthetic:
        why = "synthetic fixture: software verification only — not a quality statement about any real dataset"
        completeness.update(status=NOT_VERIFIED, reason=why)
        sensitivity.update(status=NOT_VERIFIED, reason=why, software_check="pass" if row[9] == 0 and classified == n else "fail")
    else:
        completeness["status"] = PASS if meets else FAIL
        sensitivity["status"] = PASS if row[9] == 0 and classified == n else FAIL
    return {**out, "attribute_completeness": completeness, "sensitivity_assignment": sensitivity,
            "freshness": {"status": NOT_VERIFIED, "reason": _NO_SLA,
                          "record_source_date": {"oldest": oldest, "newest": newest,
                                                 "newest_age_days": (today - newest).days if newest else None,
                                                 "records_without_source_date": n - row[6]},
                          "dataset_source_date": {"oldest": row[12], "newest": row[13],
                                                  "newest_age_days": (today - row[13]).days if row[13] else None}},
            "positional_accuracy": {"status": NOT_VERIFIED, "reason": _NO_REFERENCE,
                                    "provisional_target_rmse_m": C.QUALITY_TARGETS["positional_rmse_m"].get(family)}}


# one row per ingested dataset: identity, version, checksums, evidence kind and what its records became (0027)
DATASETS_SQL = """
    SELECT d.dataset_uid::text, d.source_id, d.catalogue_ref, d.source_version, d.source_date, d.evidence_kind, d.is_synthetic,
           d.bundle_sha256, d.record_count, d.c4_public_disclosure, d.recorded_at,
           count(o.observation_uid), count(*) FILTER (WHERE o.reconciliation = 'new_identity'),
           count(*) FILTER (WHERE o.reconciliation = 'same_source_record'),
           count(*) FILTER (WHERE o.reconciliation = 'declared_cross_reference'),
           count(*) FILTER (WHERE o.reconciliation = 'unmerged_review'), count(*) FILTER (WHERE o.review_state = 'pending_review'),
           count(*) FILTER (WHERE o.conflicts <> '{}'::jsonb), count(*) FILTER (WHERE o.sensitivity_class = 'C4'),
           count(*) FILTER (WHERE o.geometry_uncertainty_m IS NULL),
           count(*) FILTER (WHERE o.attributes ->> 'asset_class' IS NOT NULL), count(*) FILTER (WHERE o.attributes ->> 'owner_operator' IS NOT NULL),
           count(*) FILTER (WHERE o.observed_on IS NOT NULL), min(o.observed_on), max(o.observed_on)
      FROM infrastructure_dataset d LEFT JOIN infrastructure_observation o ON o.dataset_uid = d.dataset_uid
     GROUP BY d.dataset_uid ORDER BY d.recorded_at, d.dataset_uid"""


def dataset_quality(rows, today: dt.date) -> list:
    """The quality fields of each acquired (or synthetic) dataset — measured, never a verdict on synthetic records."""
    out = []
    target = C.QUALITY_TARGETS["attribute_completeness_min"]
    for r in rows:
        n = r[11] or 0
        per = {"asset_class": _fraction(r[20], n), "owner_operator": _fraction(r[21], n), "source_date": _fraction(r[22], n)}
        meets = n > 0 and all(v is not None and v >= target for v in per.values())
        synthetic = bool(r[6])
        out.append({
            "dataset_uid": r[0], "source_id": r[1], "catalogue_ref": r[2], "source_version": r[3], "source_date": r[4],
            "evidence_kind": r[5], "evidence": EVIDENCE[synthetic], "bundle_sha256": r[7], "record_count": r[8],
            "c4_public_disclosure": r[9], "recorded_at": r[10],
            "observations": n, "reconciliation": {"new_identity": r[12], "same_source_record": r[13],
                                                  "declared_cross_reference": r[14], "unmerged_review": r[15]},
            "pending_review": r[16], "observations_with_conflicts": r[17], "c4_observations": r[18],
            "positional_uncertainty": {"stated_by_source": n - (r[19] or 0), "not_stated": r[19] or 0,
                                       "status": NOT_VERIFIED, "reason": _NO_REFERENCE},
            "attribute_completeness": {"per_attribute": per, "target": target, "target_status": C.QUALITY_TARGETS["status"],
                                       "status": (NOT_VERIFIED if synthetic else (PASS if meets else FAIL)) if n else NOT_RUN,
                                       **({"reason": "synthetic fixture: software verification only"} if synthetic else {})},
            "freshness": {"status": NOT_VERIFIED, "reason": _NO_SLA, "dataset_source_date": r[4],
                          "dataset_age_days": (today - r[4]).days if r[4] else None,
                          "observed_on": {"oldest": r[23], "newest": r[24]}},
            "positional_accuracy": {"status": NOT_VERIFIED, "reason": _NO_REFERENCE}})
    return out


def report(conn, *, today: Optional[dt.date] = None, scope: str = "registrar (every row)") -> dict:
    """The report over what THIS connection can read. `conn`: a SQLAlchemy connection."""
    out = build(conn.execute(text(CELLS_SQL)).all(), conn.execute(text(UNCLASSIFIED_SQL)).all(), today=today, scope=scope)
    out["datasets"] = dataset_quality(conn.execute(text(DATASETS_SQL)).all(), today or dt.date.today())
    return out


def build(cell_rows, unclassified_rows, *, today: Optional[dt.date] = None, scope: str) -> dict:
    """The report from the rows of CELLS_SQL and UNCLASSIFIED_SQL (whoever ran them: `scope` says who)."""
    today = today or dt.date.today()
    rows = {(r[0], r[1], r[2]): r for r in cell_rows}
    unclassified = {k: n for k, n in unclassified_rows}
    cells = []
    for family in C.FAMILIES:
        for iso in sorted(C.COUNTIES):
            found = [(syn, rows[(iso, family, syn)]) for syn in (False, True) if (iso, family, syn) in rows]
            if not found:
                cells.append(_cell(family, iso, None, None, today))
            for syn, row in found:
                cells.append(_cell(family, iso, syn, row, today))
    real = [c for c in cells if c["evidence"] == "real_source"]
    total_unclassified = sum(unclassified.values())
    overall_sensitivity = FAIL if total_unclassified or any(c["sensitivity_assignment"]["status"] == FAIL for c in real) \
        else (PASS if real else NOT_RUN)
    return {
        "report": "M10 infrastructure quality and completeness (05 §6.8, §6.10)", "generated_for": today.isoformat(),
        "scope": scope, "contract": C.CONTRACT_VERSION, "targets": C.QUALITY_TARGETS,
        "summary": {
            "real_records": sum(c["assets"] for c in real),
            "synthetic_records": sum(c["assets"] for c in cells if c["evidence"] == "synthetic_fixture"),
            "attribute_completeness": NOT_RUN if not real else
                (PASS if all(c["attribute_completeness"]["status"] == PASS for c in real) else FAIL),
            "sensitivity_assignment": overall_sensitivity,
            "unclassified_infrastructure_assets": {"total": total_unclassified, "by_kind": unclassified},
            "freshness": NOT_VERIFIED, "freshness_reason": _NO_SLA,
            "positional_accuracy": NOT_VERIFIED, "positional_accuracy_reason": _NO_REFERENCE,
            "statement": "A synthetic record is a software fixture: nothing measured on it is a statement about real "
                         "infrastructure. A family without a record is not acquired — never 'no infrastructure'."},
        "cells": cells}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.twin.infrastructure_quality", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--today", type=dt.date.fromisoformat, default=None)
    a = ap.parse_args(argv)
    from PE.twin import db
    try:
        eng = db.runtime_engine(verify=True, application_name="twin-infrastructure-quality")
    except (db.ConfigurationError, db.NotReady) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    try:
        with eng.connect() as conn:
            out = report(conn, today=a.today)
    finally:
        eng.dispose()
    print(json.dumps(out, indent=2, default=str))
    s = out["summary"]
    return 1 if FAIL in (s["attribute_completeness"], s["sensitivity_assignment"]) else 0


if __name__ == "__main__":
    sys.exit(main())
