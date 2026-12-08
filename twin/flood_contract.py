"""The M8 flood-layer contract of the twin: which flood layers exist as a CONCEPT, what each needs, what state it is in
when nothing has been produced, and what a product must declare before it is registered (standard library only).

Three rules everything else follows (ADR-0009; 05 §6.7; 07 M8 row):

  1. A layer without data or a model is NEVER "no hazard". Every layer × county has an explicit coverage state — from a
     coverage record when one exists, otherwise the state recorded HERE with its reason and its external dependency.
     A consumer is given that state, not a value.
  2. Every product is a REGIONAL SCREENING result with a scenario and a scenario date. It is not a validated hydraulic
     model, not a site-level depth and not an authoritative warning; a return period is stated only where one is
     established, otherwise the literal "not established".
  3. Validation is NOT VERIFIED until a FORMAL PASS is VERIFIED (M8 closure, 2026-12-07; twin migration 0024). A
     product, and the coverage of its layer × county, is `validated_with_limitations` only when ALL of this holds:
       (1) the evidence is of the exact product; (2) its checksum, run, generation, model version and provenance are
       the recorded ones; (3) the observation is an independently mapped, authorised extent of a documented event;
       (4) it is neither an input nor an output of the run; (5) the validation record is complete and its integrity
       hash is correct; (6) the result is FORMAL, not EXPLORATORY; (7) the Project Owner approved the exact CSI
       threshold; (8) and the exact binary-extent rule; (9) both approvals are rows of the Owner-controlled registry
       (flood_validation_approval — no runtime credential writes it; EMPTY), not strings in the record; (10) the
       approved rule is the rule scored; (11) the threshold is the approved value of the approved metric; (12) the
       result passes it.
     Nothing a product, a bundle or a caller DECLARES is evidence: `validation.status = MEASURED`, an evidence class,
     a CSI, a decision id or an approver's name prove nothing. A synthetic fixture tests software; it is never
     validation evidence. The 0.5 of 05 §6.7 is PROVISIONAL — approved by nobody, applied nowhere.

Nothing here invents data: a layer that depends on a source that is not acquired stays in its not-acquired /
unavailable state, with the catalogue reference of what is missing (03-data-source-catalogue.md, DS-FLD-*).
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Optional

BUNDLE_FORMAT = "pe-flood-bundle/1"
SOURCE_SYSTEM = "flood"
SOURCE_ID = "m8.flood_terrain_screening"
STORAGE_AREA = "PE_M8_FLOOD_ROOT"
PRODUCT_CLASS = "regional_screening"
REGIONAL_FROM_M = 30.0
RETURN_PERIOD_NOT_ESTABLISHED = "not established"
NOT_VERIFIED = "NOT VERIFIED"
MEASURED = "MEASURED"
# 05 §6.7. PROVISIONAL: the Project Owner has approved no CSI threshold. Kept for documentation only — NOTHING compares
# a score with it. A formal result is compared with the threshold approved in flood_validation_approval, and only there.
PROVISIONAL_CSI_THRESHOLD = 0.5
VALIDATION_RECORD_FORMAT = "pe-flood-validation/2"
VALIDATION_METRIC = "csi"
OBSERVATION_SOURCE_FIELDS = ("source_id", "event", "event_date", "mapping_method", "licence", "authorisation")
COUNTIES = {"KE-30": "Nairobi", "KE-28": "Mombasa", "KE-31": "Nakuru"}
DIMENSIONS = ("geographic", "analytical", "quality")
# coverage states in which a value of the layer may be disclosed to a consumer (ADR-0009: otherwise the state itself).
# For a flood layer only 'validated_with_limitations' is ever reached, and only behind a verified formal PASS; a
# coverage record saying plain 'validated' is not believed (twin/api/flood.py) and not storable (migration 0024).
DISCLOSABLE_STATES = ("validated", "validated_with_limitations")
STATEMENT = ("Regional SCREENING information. Not a validated hydraulic model, not a site-level flood depth and not an "
             "authoritative flood warning. Absence of a value, a record or a layer is not absence of flood hazard.")
_RETURN_PERIOD = re.compile(r"^[0-9]+(\.[0-9]+)? years\Z")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}\Z")
_SHA = re.compile(r"^[0-9a-f]{64}\Z")


def _all(state: str, **kw) -> dict:
    return {iso: {"state": state, **kw} for iso in COUNTIES}


_SCREENING_DEFAULT = _all("acquired", acquisition_status="ACQUIRED (M3 surface model and extents)",
                          reason="the inputs are acquired but no screening run is registered in this twin database for "
                                 "the county: no product exists", external_dependency=None)

# layer id → what it is, whether dev/flood produces it, and its state per county while NO product is registered.
LAYERS = {
    "flood_terrain_sink_depth": {
        "title": "Depression depth below spill level (terrain screening)", "kind": "screening", "units": "m",
        "produced_by": "dev/flood", "sources": ["DS-ENV-001", "DS-ENV-005"], "default": _SCREENING_DEFAULT},
    "flood_terrain_hand": {
        "title": "Height above the nearest modelled drainage (terrain screening)", "kind": "screening", "units": "m",
        "produced_by": "dev/flood", "sources": ["DS-ENV-001", "DS-ENV-005"], "default": _SCREENING_DEFAULT},
    "flood_terrain_upstream_area": {
        "title": "Upstream contributing area (terrain screening)", "kind": "screening", "units": "km2",
        "produced_by": "dev/flood", "sources": ["DS-ENV-001", "DS-ENV-005"], "default": _SCREENING_DEFAULT},
    "flood_terrain_twi": {
        "title": "Topographic wetness index (terrain screening)", "kind": "screening", "units": "ln(m)",
        "produced_by": "dev/flood", "sources": ["DS-ENV-001", "DS-ENV-005"], "default": _SCREENING_DEFAULT},
    "flood_rainfall_upstream_volume_tamsat_v3_1": {
        "title": "Upstream rainfall input, TAMSAT 3.1 monthly estimate (screening)", "kind": "screening", "units": "m3",
        "produced_by": "dev/flood", "sources": ["DS-FLD-015", "DS-ENV-001", "DS-ENV-005"], "rainfall_source_id": "rain.tamsat_v3_1",
        "default": _all("acquired", acquisition_status="ACQUIRED for 2020 only (12 monthly files)",
                        reason="TAMSAT 3.1 is acquired for 2020 only and no screening run with a validated TAMSAT crop is "
                               "registered in this twin database for the county: no product exists",
                        external_dependency=None)},
    "flood_rainfall_upstream_volume_imerg_v07b": {
        "title": "Upstream rainfall input, NASA GPM IMERG V07B monthly estimate (screening)", "kind": "screening", "units": "m3",
        "produced_by": "dev/flood", "sources": ["DS-FLD-010", "DS-ENV-001", "DS-ENV-005"], "rainfall_source_id": "rain.gpm_imerg_v07b",
        "default": _all("not_acquired", acquisition_status="NOT ACQUIRED",
                        reason="IMERG V07B granules are not acquired: downloads need NASA Earthdata Login and no account "
                               "exists on the build host. Never substituted by TAMSAT or CHIRPS",
                        external_dependency="NASA Earthdata Login credentials (DS-FLD-010)")},
    "flood_coastal_inundation": {
        "title": "Coastal inundation / sea-level scenarios", "kind": "scenario_hazard", "units": "m",
        "produced_by": None, "sources": ["DS-FLD-001", "DS-FLD-013"],
        "default": {
            "KE-28": {"state": "not_acquired", "acquisition_status": "NOT ACQUIRED",
                      "reason": "the Mombasa Strategic Flood Risk Assessment coastal component (DS-FLD-001 / DS-FLD-013) is "
                                "not acquired and its licence is NOT VERIFIED; no coastal model exists in-house and none is "
                                "derived from the 30 m surface model",
                      "external_dependency": "licence verification and acquisition of DS-FLD-001 (World Bank); tide / "
                                             "surge / sea-level scenario definitions"},
            "KE-30": {"state": "unavailable", "acquisition_status": "NOT APPLICABLE",
                      "reason": "inland county: no coastline — the layer does not apply (this is not a statement about "
                                "other flood hazards)", "external_dependency": None},
            "KE-31": {"state": "unavailable", "acquisition_status": "NOT APPLICABLE",
                      "reason": "inland county: no coastline — the layer does not apply (this is not a statement about "
                                "other flood hazards)", "external_dependency": None}}},
    "flood_hazard_scenario_depth": {
        "title": "Scenario flood hazard (modelled depth / extent with return period)", "kind": "scenario_hazard", "units": "m",
        "produced_by": None, "sources": ["DS-FLD-001", "DS-FLD-003", "DS-FLD-004", "DS-FLD-005", "DS-FLD-008"],
        "default": {
            "KE-28": {"state": "not_acquired", "acquisition_status": "NOT ACQUIRED",
                      "reason": "Mombasa SFRA hazard rasters (DS-FLD-001) are not acquired; licence NOT VERIFIED",
                      "external_dependency": "licence verification and acquisition of DS-FLD-001 (World Bank)"},
            "KE-30": {"state": "unavailable", "acquisition_status": "NOT ACQUIRED",
                      "reason": "no county-wide flood GIS is found for Nairobi (R-02): DS-FLD-005 has no known source and "
                                "DS-FLD-004 is a report without GIS layers; no hydraulic model exists in-house",
                      "external_dependency": "county flood GIS (Nairobi City County) or a calibrated hydraulic model with "
                                             "drainage data (DS-FLD-014)"},
            "KE-31": {"state": "unavailable", "acquisition_status": "NOT ACQUIRED",
                      "reason": "no county-wide flood GIS is found for Nakuru (R-02): DS-FLD-003 is a report without GIS "
                                "layers; no hydraulic model exists in-house",
                      "external_dependency": "county flood GIS (County Government of Nakuru) or a calibrated hydraulic "
                                             "model with drainage data (DS-FLD-014)"}}},
    "flood_fluvial_global_jrc": {
        "title": "Global river flood hazard maps (JRC, ≈ 90 m, fluvial only)", "kind": "external_reference", "units": "m",
        "produced_by": None, "sources": ["DS-FLD-006"],
        "default": _all("not_acquired", acquisition_status="NOT ACQUIRED",
                        reason="JRC Global River Flood Hazard Maps (DS-FLD-006) are not acquired; licence NOT VERIFIED. "
                               "Coarse (≈ 90 m), large rivers only: not a substitute for urban pluvial hazard",
                        external_dependency="licence verification and acquisition of DS-FLD-006")},
    "flood_river_discharge_glofas": {
        "title": "River discharge reanalysis / forecast (GloFAS)", "kind": "external_reference", "units": "m3/s",
        "produced_by": None, "sources": ["DS-FLD-007"],
        "default": _all("not_acquired", acquisition_status="NOT ACQUIRED",
                        reason="GloFAS (DS-FLD-007) is not acquired: access needs an EWDS account and its licence terms "
                               "are NOT VERIFIED. Large rivers only",
                        external_dependency="EWDS account and licence acceptance (Copernicus CEMS)")},
    "flood_urban_drainage_network": {
        "title": "Urban drainage network", "kind": "infrastructure", "units": "n/a",
        "produced_by": None, "sources": ["DS-FLD-014"],
        "default": _all("unavailable", acquisition_status="NOT ACQUIRED",
                        reason="no urban drainage network dataset is identified for the county (DS-FLD-014: gap for all "
                               "three counties). The absence of drainage data is not the absence of drains or watercourses",
                        external_dependency="data-sharing agreement with the county water companies (partner-dependent)")},
    "flood_event_observed_extent": {
        "title": "Independently mapped flood event extents (validation reference)", "kind": "observation", "units": "n/a",
        "produced_by": None, "sources": [],
        "default": _all("not_acquired", acquisition_status="NOT ACQUIRED",
                        reason="no independently mapped, authorised extent of a documented flood event is acquired: CSI "
                               "validation of every flood product is NOT VERIFIED",
                        external_dependency="an authorised event extent (e.g. a Sentinel-1 flood map of a documented "
                                            "event) with its licence and mapping method")},
}
PRODUCED_LAYERS = tuple(k for k, v in LAYERS.items() if v["produced_by"])


class ContractViolation(ValueError):
    """A product or bundle that does not meet the flood contract — refused, nothing is registered."""


def resolution_label(resolution_m: float) -> str:
    return "regional" if resolution_m >= REGIONAL_FROM_M else "local"


def default_state(layer: str, county_iso: str) -> dict:
    """The state of a layer × county for which no coverage record exists (never a hazard statement)."""
    return dict(LAYERS[layer]["default"][county_iso])


def coverage_state_for(product: dict, formal_validation: Optional[dict] = None) -> str:
    """The coverage state a registered product supports (ADR-0009).

    A product is `processed_awaiting_qc` — whatever it declares about its own validation. It is lifted, and then only
    to `validated_with_limitations` (it stays a regional screening result), by a `formal_validation`: the result of
    `assess_validation` for a FORMAL PASS record of exactly this product (checksum and run), matched against the
    approval rows read from the Owner-controlled registry of the twin database. The database decides again when the
    evidence row and the coverage record are written (migration 0024) and whenever they are read: this function never
    is the last word, and without a database nothing is validated."""
    fv = formal_validation
    if isinstance(fv, dict) and fv.get("verified") is True and fv.get("result_class") == "formal" \
            and fv.get("acceptance") == "PASS" and fv.get("threshold_approval_uid") and fv.get("rule_approval_uid") \
            and fv.get("product_sha256") == product.get("sha256") and fv.get("run_id") == product.get("run_id") \
            and _SHA.match(str(product.get("sha256"))):
        return "validated_with_limitations"
    return "processed_awaiting_qc"


def _number(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and x == x and abs(x) != float("inf")


def _count(x) -> bool:
    return isinstance(x, int) and not isinstance(x, bool) and x >= 0


def validation_record_text(rec: dict) -> str:
    """The canonical text a validation record's integrity hash is computed over (dev/flood/validation.py `canonical`):
    the record without `record_sha256`, keys sorted. The twin database stores and re-hashes exactly this text."""
    return json.dumps({k: v for k, v in rec.items() if k != "record_sha256"}, sort_keys=True, ensure_ascii=False)


def check_validation_record(rec: dict) -> dict:
    """The facts of a validation record (dev/flood/validation.py, pe-flood-validation/2) once it is complete, internally
    consistent and its integrity hash is correct. Raises ContractViolation otherwise.

    The hash proves that the record was not altered after it was written — NOT who wrote it, and not that any approval
    it quotes exists. Approvals quoted in the record are ignored here and everywhere in the twin."""
    def bad(msg):
        raise ContractViolation(f"validation record: {msg}")

    if not isinstance(rec, dict) or rec.get("format") != VALIDATION_RECORD_FORMAT:
        bad(f"format is not {VALIDATION_RECORD_FORMAT!r}")
    try:
        text = validation_record_text(rec)
    except (TypeError, ValueError) as exc:
        bad(f"not serialisable: {exc}")
    if not _SHA.match(str(rec.get("record_sha256"))) or hashlib.sha256(text.encode("utf-8")).hexdigest() != rec["record_sha256"]:
        bad("the record hash does not match the record contents (altered after it was written?)")
    if rec.get("evidence_class") == "synthetic_fixture":
        bad("a SYNTHETIC fixture is a test of the software — it is not validation evidence and is never registered")
    if rec.get("evidence_class") != "independent_real":
        bad(f"evidence class {rec.get('evidence_class')!r} is not an independently mapped real event extent")
    if rec.get("metric_id") != VALIDATION_METRIC:
        bad(f"metric {rec.get('metric_id')!r} is not {VALIDATION_METRIC!r}")
    score, rule, product, run, src = (rec.get(k) for k in ("score", "rule", "product", "run", "observed_source"))
    if not all(isinstance(x, dict) for x in (score, rule, product, run, src)):
        bad("score, rule, product, run and observed_source are mandatory (incomplete record)")
    lacking = [k for k in OBSERVATION_SOURCE_FIELDS if not isinstance(src.get(k), str) or not src[k].strip()]
    if lacking or set(src) != set(OBSERVATION_SOURCE_FIELDS):
        bad(f"the observation must record exactly {list(OBSERVATION_SOURCE_FIELDS)} (lacking or extra: "
            f"{lacking or sorted(set(src) - set(OBSERVATION_SOURCE_FIELDS))})")
    if not all(_count(score.get(k)) for k in ("hits", "misses", "false_alarms", "compared_cells")):
        bad("the contingency counts are missing")
    events = score["hits"] + score["misses"] + score["false_alarms"]
    if events == 0 or events > score["compared_cells"] or not _number(score.get("csi")) or score["csi"] != score["hits"] / events:
        bad("the CSI is not hits / (hits + misses + false alarms) of the recorded counts (or is undefined)")
    if not isinstance(rule.get("layer"), str) or LAYERS.get(rule["layer"], {}).get("produced_by") is None \
            or rule.get("op") not in ("<=", ">=", "==") \
            or not _number(rule.get("value")):
        bad("the binary-extent rule is {layer, op, value} on a produced flood layer")
    srule = score.get("rule") or {}
    if srule.get("op") != rule["op"] or not _number(srule.get("value")) or float(srule["value"]) != float(rule["value"]):
        bad("the rule of the record is not the rule that was scored")
    pred, obs = (score.get("predicted") or {}).get("sha256"), (score.get("observed") or {}).get("sha256")
    if not _SHA.match(str(pred)) or not _SHA.match(str(obs)) or pred != product.get("sha256"):
        bad("the scored prediction is not the product the record names")
    if obs == pred:
        bad("the observation is the product itself: a model is not validated against itself")
    if product.get("layer") != rule["layer"] or product.get("county_iso") not in COUNTIES \
            or not str(product.get("scenario_id") or "").strip():
        bad("the product's layer, county and scenario are mandatory, and the rule is on the product's layer")
    model = run.get("model") if isinstance(run.get("model"), dict) else {}
    if not str(run.get("run_id") or "").strip() or not _SHA.match(str(run.get("bundle_sha256"))) \
            or not str(model.get("id") or "").strip() or not str(model.get("version") or "").strip():
        bad("run id, the run's bundle checksum, model id and model version are mandatory")
    cls, acc, thr = rec.get("result_class"), rec.get("acceptance"), rec.get("threshold")
    if cls == "exploratory":
        if acc != NOT_VERIFIED or thr is not None or rec.get("real_world_validation") is not False:
            bad("an exploratory comparison carries no acceptance and no threshold")
    elif cls == "formal":
        if not _number(thr) or not 0 < thr <= 1 or acc != ("PASS" if score["csi"] >= thr else "FAIL") \
                or rec.get("real_world_validation") is not True:
            bad("a formal result is PASS / FAIL by the comparison of its CSI with its threshold")
    else:
        bad(f"result class {cls!r} is neither 'exploratory' nor 'formal'")
    return {"record_sha256": rec["record_sha256"], "record_text": text, "evidence_class": "independent_real",
            "result_class": cls, "acceptance": acc, "metric": VALIDATION_METRIC,
            "rule": {"layer": rule["layer"], "op": rule["op"], "value": float(rule["value"])},
            "threshold": None if thr is None else float(thr),
            "hits": score["hits"], "misses": score["misses"], "false_alarms": score["false_alarms"],
            "compared_cells": score["compared_cells"], "csi": float(score["csi"]),
            "product": {"sha256": pred, "layer": product["layer"], "county_iso": product["county_iso"],
                        "scenario_id": product["scenario_id"]},
            "run": {"run_id": run["run_id"], "bundle_sha256": run["bundle_sha256"], "model_id": model["id"],
                    "model_version": model["version"]},
            "observation_sha256": obs, "observation_source": {k: src[k] for k in OBSERVATION_SOURCE_FIELDS}}


def assess_validation(facts: dict, approvals) -> dict:
    """What a checked validation record (`check_validation_record`) supports, given `approvals` — the rows IN FORCE of
    the Owner-controlled registry (flood_validation_approval), each {"approval_uid", "kind", "metric", "threshold",
    "rule_layer", "rule_op", "rule_value"}. Nothing else is an approval: not the record's own `approvals` block, not a
    decision id, not a name.

    An exploratory record stays exploratory whatever the registry holds (it was not scored as a formal result). A
    FORMAL record is verified only when the registry holds an approval of exactly its threshold (metric and value) and
    an approval of exactly its rule (layer, operator, value); otherwise ContractViolation — a record that claims a
    formal result it cannot prove is refused, not downgraded."""
    out = {"verified": False, "result_class": facts["result_class"], "acceptance": facts["acceptance"],
           "product_sha256": facts["product"]["sha256"], "run_id": facts["run"]["run_id"],
           "threshold_approval_uid": None, "rule_approval_uid": None}
    if facts["result_class"] != "formal":
        return out
    rows = [a for a in (approvals or ()) if isinstance(a, dict) and a.get("approval_uid")]
    thr = [a for a in rows if a.get("kind") == "csi_threshold" and a.get("metric") == facts["metric"]
           and _number(a.get("threshold")) and float(a["threshold"]) == facts["threshold"]]
    rule = [a for a in rows if a.get("kind") == "binary_extent_rule" and a.get("rule_layer") == facts["rule"]["layer"]
            and a.get("rule_op") == facts["rule"]["op"] and _number(a.get("rule_value"))
            and float(a["rule_value"]) == facts["rule"]["value"]]
    if not thr:
        raise ContractViolation(f"validation record: FORMAL result refused — the Project Owner has not approved the CSI "
                                f"threshold {facts['threshold']:g} for formal acceptance (no such approval is in force in "
                                f"the registry; a threshold named in the record is not an approval)")
    if not rule:
        r = facts["rule"]
        raise ContractViolation(f"validation record: FORMAL result refused — the Project Owner has not approved the "
                                f"binary-extent rule that was scored ({r['layer']} {r['op']} {r['value']:g}): no such "
                                f"approval is in force in the registry (a decision id or a name in the record is not one)")
    if facts["acceptance"] != ("PASS" if facts["csi"] >= float(thr[0]["threshold"]) else "FAIL"):
        raise ContractViolation("validation record: the acceptance is not the comparison with the approved threshold")
    return {**out, "verified": True, "threshold_approval_uid": str(thr[0]["approval_uid"]),
            "rule_approval_uid": str(rule[0]["approval_uid"])}


def check_product(p: dict) -> None:
    """Raises ContractViolation naming the first rule a product breaks."""
    def bad(msg):
        raise ContractViolation(f"{p.get('layer')!r} / {p.get('county')!r}: {msg}")

    for key in ("layer", "county", "county_iso", "path", "sha256", "bytes", "storage_area", "crs", "resolution_m",
                "resolution_label", "units", "nodata", "bbox_wgs84", "product_class", "scenario", "scenario_date",
                "return_period", "validation", "statements", "limitations", "model", "run_id", "inputs", "extent", "coverage_state"):
        if p.get(key) is None:
            bad(f"field {key!r} is missing")
    layer = LAYERS.get(p["layer"])
    if layer is None or not layer["produced_by"]:
        bad("is not a flood layer this twin registers products for")
    if COUNTIES.get(p["county_iso"]) != p["county"]:
        bad(f"county code {p['county_iso']!r} is not a county of this twin")
    if p["product_class"] != PRODUCT_CLASS:
        bad(f"product class {p['product_class']!r}: only {PRODUCT_CLASS!r} products are registered")
    if p["storage_area"] != STORAGE_AREA or p["path"].startswith("/") or ".." in p["path"]:
        bad("storage area or path is not allowed")
    if not _SHA.match(str(p["sha256"])) or not isinstance(p["bytes"], int) or p["bytes"] <= 0:
        bad("checksum or size is missing")
    if p["units"] != layer["units"]:
        bad(f"unit {p['units']!r} is not the layer's unit {layer['units']!r}")
    if not re.match(r"^EPSG:\d+\Z", str(p["crs"])):
        bad("CRS is not an EPSG code")
    if not isinstance(p["resolution_m"], (int, float)) or p["resolution_m"] <= 0:
        bad("resolution is missing")
    if p["resolution_label"] != resolution_label(p["resolution_m"]):
        bad(f"a {p['resolution_m']:g} m grid must be labelled {resolution_label(p['resolution_m'])!r}")
    if not isinstance(p["nodata"], (int, float)):
        bad("NoData value is missing")
    s = p["scenario"]
    if not isinstance(s, dict) or not str(s.get("id") or "").strip() or not str(s.get("description") or "").strip():
        bad("scenario id and description are mandatory")
    d = p["scenario_date"]
    if not (isinstance(d, list) and len(d) == 2 and all(_DATE.match(str(x)) for x in d) and d[0] < d[1]):
        bad("scenario date must be [start, end) as two ISO dates")
    want_rain = layer.get("rainfall_source_id")
    if want_rain != s.get("rainfall_source_id"):
        bad(f"rainfall source {s.get('rainfall_source_id')!r} is not this layer's ({want_rain!r}) — providers are separate "
            f"products and are never substituted")
    rp = p["return_period"]
    if rp != RETURN_PERIOD_NOT_ESTABLISHED:
        if not _RETURN_PERIOD.match(str(rp)) or not str(p.get("return_period_basis") or "").strip():
            bad("a return period is '<number> years' with the basis that establishes it, otherwise 'not established'")
    elif str(p.get("return_period_basis") or "").strip():
        bad("a return-period basis is given for a return period that is not established")
    v = p["validation"]
    if not isinstance(v, dict) or not str(v.get("method") or "").strip():
        bad("the validation method is mandatory")
    if v.get("status") == NOT_VERIFIED:
        if v.get("csi") is not None or v.get("evidence_class") != "none":
            bad("a product that is NOT VERIFIED carries no score and no evidence class")
    elif v.get("status") == MEASURED:
        # A product cannot be validated by what its own bundle says. A validation record is made AFTER the run, against
        # the registered product, and is registered on its own (ingest_flood.register_validation), where it is verified.
        bad("a bundle cannot declare its own validation (status MEASURED, an evidence class, a CSI are declarations, "
            "not evidence): products are registered NOT VERIFIED; a validation record of the registered product is "
            "registered separately and only a verified FORMAL PASS under the Project Owner's registered approvals "
            "lifts the state")
    else:
        bad(f"validation status {v.get('status')!r} is neither NOT VERIFIED nor MEASURED")
    st = p["statements"]
    if not isinstance(st, dict) or any(st.get(k) is not False for k in
                                       ("validated_hydraulic_model", "site_level_depth", "authoritative_warning")):
        bad("a screening product must state that it is not a validated hydraulic model, not a site-level depth and not "
            "an authoritative warning")
    if not isinstance(p["limitations"], list) or not p["limitations"] or not all(isinstance(x, str) and x.strip() for x in p["limitations"]):
        bad("at least one limitation is mandatory")
    if not isinstance(p["model"], dict) or not p["model"].get("id") or not p["model"].get("version"):
        bad("model id and version are mandatory")
    if not isinstance(p["inputs"], list) or not p["inputs"]:
        bad("the inputs of the product are mandatory")
    if p["extent"].get("clipped_at_county_boundary") is not False:
        bad("the product does not state that it was computed with its upstream catchments (not clipped at the county boundary)")
    if p["coverage_state"] != coverage_state_for(p):
        bad(f"coverage state {p['coverage_state']!r} is not the state a product is registered in "
            f"({coverage_state_for(p)!r}): a validated state is never declared by a bundle")
    b = p["bbox_wgs84"]
    if not (isinstance(b, list) and len(b) == 4 and -180 <= b[0] < b[2] <= 180 and -90 <= b[1] < b[3] <= 90):
        bad("bbox_wgs84 is not west, south, east, north")


def disclosure(state: Optional[str]) -> dict:
    """What a consumer is told about a VALUE of a layer in a given coverage state. This API never returns a hazard
    value; the state decides whether one could be disclosed at all."""
    if state == "validated_with_limitations":
        return {"value": None, "value_status": "not_served_by_this_api",
                "value_reason": "the layer is validated with limitations (a verified formal validation of a regional "
                                "SCREENING product — not a hydraulic model, not a statement of low or no flood hazard); "
                                "values are read from the registered product files by an authorised internal consumer, "
                                "never from this API"}
    return {"value": None, "value_status": "withheld",
            "value_reason": f"coverage state {state or 'no_coverage_record'!r}: no validated value exists — this is NOT a "
                      f"statement of low or no flood hazard"}
