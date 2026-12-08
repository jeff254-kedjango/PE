"""The M9 landslide-layer contract of the twin: which landslide layers exist as a CONCEPT, what each needs, what state
it is in when nothing has been produced, and what a product must declare before it is registered (standard library
only).

Four rules everything else follows (ADR-0009; 05 §6.7; 07 M9 row):

  1. A layer without data or a model is NEVER "low susceptibility" and never "stable". Every layer × county has an
     explicit coverage state — from a coverage record when one exists, otherwise the state recorded HERE with its
     reason and its external dependency. A consumer is given that state, not a value.
  2. Every product is REGIONAL (30 m), PROVISIONAL and UNVALIDATED, derived from a Digital SURFACE Model (not bare
     earth). It is not a probability of occurrence, not a hazard or risk classification and not a site-level
     slope-stability assessment; nothing is trained or calibrated.
  3. THERE IS NO PATH TO A VALIDATED STATE IN THIS VERSION. No landslide inventory exists (DS-LS-004), no validation
     protocol or acceptance threshold is approved by the Project Owner, and the AUC target of 05 §6.7 is provisional.
     A product that claims a validation status, a score, an evidence class or a validated coverage state is REFUSED —
     by this contract, by ingestion, by the database (migration 0025) and by the API. `coverage_state_for` returns
     'processed_awaiting_qc' for every product, whatever it says about itself.
  4. Nothing here invents data: a layer that depends on a source that is not acquired stays in its not-acquired /
     unavailable state, with the catalogue reference of what is missing (03-data-source-catalogue.md, DS-LS-*).
"""
from __future__ import annotations

import re
from typing import Optional

BUNDLE_FORMAT = "pe-landslide-bundle/1"
SOURCE_SYSTEM = "landslide"
SOURCE_ID = "m9.landslide_terrain_screening"
STORAGE_AREA = "PE_M9_LANDSLIDE_ROOT"
PRODUCT_CLASS = "regional_screening"
LABELS = ("REGIONAL", "PROVISIONAL", "UNVALIDATED")
SURFACE_MODEL = "digital_surface_model"
REGIONAL_FROM_M = 30.0
NOT_VERIFIED = "NOT VERIFIED"
VALIDATION_GATE = "NOT VERIFIED — DATA-BLOCKED"
AUC_TARGET_PROVISIONAL = 0.75            # 05 §6.7 — provisional; not an Owner-approved acceptance threshold
PRODUCT_STATE = "processed_awaiting_qc"  # the ONLY state a registered product supports in this version
COUNTIES = {"KE-30": "Nairobi", "KE-28": "Mombasa", "KE-31": "Nakuru"}
DIMENSIONS = ("geographic", "analytical", "quality")
# ADR-0009 states that would let a value be disclosed. No landslide layer can be in one: a record that says so is not
# believed (twin/api/landslide.py) and cannot be written (migration 0025).
VALIDATED_STATES = ("validated", "validated_with_limitations")
DISCLOSABLE_STATES: tuple = ()
# from least to most advanced: the state reported for a layer × county is the least advanced of its dimensions
STATE_ORDER = ("unavailable", "not_acquired", "restricted", "acquisition_requested", "acquired", "processing", "outdated",
               "processed_awaiting_qc")
STATEMENTS = ("probability_of_occurrence", "hazard_classification", "risk_classes", "trained_model", "calibrated", "validated",
              "professionally_verified", "site_level_assessment", "bare_earth_terrain")
FORBIDDEN_KEYS = ("classes", "class_breaks", "thresholds", "probability", "risk_class", "hazard_class")
STATEMENT = ("REGIONAL, PROVISIONAL, UNVALIDATED terrain screening information derived from a Digital SURFACE Model. Not "
             "a probability of landslide occurrence, not a hazard or risk classification and not a site-level "
             "slope-stability assessment. Absence of a value, a record or a layer is not absence of landslide hazard and "
             "does not mean that a slope is stable.")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}\Z")
_SHA = re.compile(r"^[0-9a-f]{64}\Z")


def _all(state: str, **kw) -> dict:
    return {iso: {"state": state, **kw} for iso in COUNTIES}


_SCREENING_DEFAULT = _all("acquired", acquisition_status="ACQUIRED (M3 surface model, slope and extents)",
                          reason="the inputs are acquired but no screening run is registered in this twin database for "
                                 "the county: no product exists", external_dependency=None)

# layer id → what it is, whether dev/landslide produces it, and its state per county while NO product is registered.
LAYERS = {
    "landslide_factor_aspect": {
        "title": "Aspect of the surface model (terrain factor)", "kind": "factor", "units": "degree",
        "produced_by": "dev/landslide", "sources": ["DS-LS-003", "DS-ENV-001"], "default": _SCREENING_DEFAULT},
    "landslide_factor_profile_curvature": {
        "title": "Profile curvature of the surface model (terrain factor)", "kind": "factor", "units": "1/m",
        "produced_by": "dev/landslide", "sources": ["DS-LS-003", "DS-ENV-001"], "default": _SCREENING_DEFAULT},
    "landslide_factor_plan_curvature": {
        "title": "Plan curvature of the surface model (terrain factor)", "kind": "factor", "units": "1/m",
        "produced_by": "dev/landslide", "sources": ["DS-LS-003", "DS-ENV-001"], "default": _SCREENING_DEFAULT},
    "landslide_factor_local_relief": {
        "title": "Local relief of the surface model (terrain factor)", "kind": "factor", "units": "m",
        "produced_by": "dev/landslide", "sources": ["DS-LS-003", "DS-ENV-001"], "default": _SCREENING_DEFAULT},
    "landslide_screening_index": {
        "title": "Terrain screening index (unitless, uncalibrated; not a probability, not a class)",
        "kind": "screening_index", "units": "1", "produced_by": "dev/landslide",
        "sources": ["DS-LS-003", "DS-ENV-001", "DS-ENV-005"], "default": _SCREENING_DEFAULT},
    "landslide_susceptibility_model": {
        "title": "Landslide susceptibility model (trained / calibrated and validated against an inventory)",
        "kind": "susceptibility_model", "units": "n/a", "produced_by": None, "sources": ["DS-LS-004"],
        "default": _all("unavailable", acquisition_status="NOT APPLICABLE (no model exists)",
                        reason="no trained, calibrated or validated susceptibility model exists: there is no landslide "
                               "inventory to fit or to validate one against (DS-LS-004). The terrain screening index is "
                               "not such a model",
                        external_dependency="a landslide inventory (DS-LS-004) and an Owner-approved validation protocol")},
    "landslide_inventory_national": {
        "title": "National / county landslide inventory (validation reference)", "kind": "observation", "units": "n/a",
        "produced_by": None, "sources": ["DS-LS-004"],
        "default": _all("unavailable", acquisition_status="NOT ACQUIRED",
                        reason="no national or county landslide inventory is available (DS-LS-004: source unknown; needs an "
                               "agreement). ROC AUC validation of every landslide product is NOT VERIFIED — DATA-BLOCKED. "
                               "The absence of an inventory is not the absence of landslides",
                        external_dependency="a data-sharing agreement with the National Disaster Operations Centre / the "
                                            "county disaster units, with the Project Owner's authorisation")},
    "landslide_inventory_global_coolr": {
        "title": "NASA Global Landslide Catalog / COOLR (report-based event points)", "kind": "observation", "units": "n/a",
        "produced_by": None, "sources": ["DS-LS-002"],
        "default": _all("not_acquired", acquisition_status="NOT ACQUIRED",
                        reason="NASA GLC / COOLR (DS-LS-002) is not acquired and its licence is NOT VERIFIED. Report-based: "
                               "biased towards roads and settlements, sparse in Kenya — its absence of points is not an "
                               "absence of landslides",
                        external_dependency="licence verification, acquisition and the Project Owner's authorisation of "
                                            "DS-LS-002")},
    "landslide_susceptibility_global_lhasa": {
        "title": "NASA LHASA v2 global landslide susceptibility / nowcast (≈ 1 km)", "kind": "external_reference",
        "units": "n/a", "produced_by": None, "sources": ["DS-LS-001"],
        "default": _all("not_acquired", acquisition_status="NOT ACQUIRED",
                        reason="NASA LHASA v2 (DS-LS-001) is not acquired and its licence is NOT VERIFIED. About 1 km: too "
                               "coarse for slope units, and not a substitute for a local inventory or model",
                        external_dependency="licence verification and acquisition of DS-LS-001")},
    "landslide_rainfall_trigger": {
        "title": "Rainfall-triggered landslide nowcast / threshold model", "kind": "trigger_model", "units": "n/a",
        "produced_by": None, "sources": ["DS-FLD-015", "DS-FLD-010", "DS-LS-004"],
        "default": _all("unavailable", acquisition_status="NOT APPLICABLE (no model exists)",
                        reason="no rainfall-trigger model exists: thresholds need dated landslides (DS-LS-004) and sub-daily "
                               "or daily rainfall; TAMSAT 3.1 is acquired as 12 monthly totals of 2020 only and IMERG V07B "
                               "is not acquired (the providers are never substituted for each other)",
                        external_dependency="a dated landslide inventory (DS-LS-004) and daily rainfall of one provider")},
}
PRODUCED_LAYERS = tuple(k for k, v in LAYERS.items() if v["produced_by"])


class ContractViolation(ValueError):
    """A product or bundle that does not meet the landslide contract — refused, nothing is registered."""


def resolution_label(resolution_m: float) -> str:
    return "regional" if resolution_m >= REGIONAL_FROM_M else "local"


def default_state(layer: str, county_iso: str) -> dict:
    """The state of a layer × county for which no coverage record exists (never a hazard statement)."""
    return dict(LAYERS[layer]["default"][county_iso])


def coverage_state_for(product: Optional[dict] = None) -> str:
    """The coverage state a registered product supports (ADR-0009): 'processed_awaiting_qc' — always. The argument is
    deliberately not read: nothing a product declares can raise its state in this version."""
    return PRODUCT_STATE


def check_product(p: dict) -> None:
    """Raises ContractViolation naming the first rule a product breaks."""
    def bad(msg):
        raise ContractViolation(f"{p.get('layer')!r} / {p.get('county')!r}: {msg}")

    for key in ("layer", "kind", "county", "county_iso", "path", "sha256", "bytes", "storage_area", "crs", "resolution_m",
                "resolution_label", "units", "nodata", "bbox_wgs84", "product_class", "labels", "surface", "scenario",
                "scenario_date", "validation", "statements", "limitations", "model", "run_id", "inputs", "extent", "coverage_state"):
        if p.get(key) is None:
            bad(f"field {key!r} is missing")
    layer = LAYERS.get(p["layer"])
    if layer is None or not layer["produced_by"]:
        bad("is not a landslide layer this twin registers products for")
    if COUNTIES.get(p["county_iso"]) != p["county"]:
        bad(f"county code {p['county_iso']!r} is not a county of this twin")
    if p["product_class"] != PRODUCT_CLASS:
        bad(f"product class {p['product_class']!r}: only {PRODUCT_CLASS!r} products are registered")
    if p["kind"] != layer["kind"]:
        bad(f"kind {p['kind']!r} is not the layer's kind {layer['kind']!r}")
    if list(p["labels"]) != list(LABELS):
        bad(f"labels {p['labels']!r}: every product is labelled exactly {list(LABELS)}")
    if "SURFACE" not in str(p["surface"]) or "not bare earth" not in str(p["surface"]):
        bad("the product does not state that it is derived from a Digital SURFACE Model, not bare earth")
    if p["storage_area"] != STORAGE_AREA or str(p["path"]).startswith("/") or ".." in str(p["path"]):
        bad("storage area or path is not allowed")
    if not _SHA.match(str(p["sha256"])) or not isinstance(p["bytes"], int) or isinstance(p["bytes"], bool) or p["bytes"] <= 0:
        bad("checksum or size is missing")
    if p["units"] != layer["units"]:
        bad(f"unit {p['units']!r} is not the layer's unit {layer['units']!r}")
    if not re.match(r"^EPSG:\d+\Z", str(p["crs"])):
        bad("CRS is not an EPSG code")
    if not isinstance(p["resolution_m"], (int, float)) or isinstance(p["resolution_m"], bool) or p["resolution_m"] <= 0:
        bad("resolution is missing")
    if p["resolution_label"] != resolution_label(p["resolution_m"]):
        bad(f"a {p['resolution_m']:g} m grid must be labelled {resolution_label(p['resolution_m'])!r}")
    if not isinstance(p["nodata"], (int, float)) or isinstance(p["nodata"], bool):
        bad("NoData value is missing")
    s = p["scenario"]
    if not isinstance(s, dict) or not str(s.get("id") or "").strip() or not str(s.get("description") or "").strip():
        bad("scenario id and description are mandatory")
    d = p["scenario_date"]
    if not (isinstance(d, list) and len(d) == 2 and all(_DATE.match(str(x)) for x in d) and d[0] < d[1]):
        bad("scenario date must be [start, end) as two ISO dates")
    # ---- no validated claim of any kind ------------------------------------------------------------------------------
    v = p["validation"]
    if not isinstance(v, dict) or not str(v.get("method") or "").strip() or not str(v.get("reason") or "").strip():
        bad("the validation method and the reason it is not verified are mandatory")
    if v.get("status") != NOT_VERIFIED:
        bad(f"validation status {v.get('status')!r} is refused: no landslide product is validated in this version "
            f"({VALIDATION_GATE}) — there is no MEASURED status to claim")
    if v.get("evidence_class") != "none" or v.get("auc") is not None:
        bad("a validation score or evidence class is refused: no independent inventory and no approved protocol exist")
    extra = sorted(set(v) - {"status", "gate", "evidence_class", "auc", "method", "reason"})
    if extra:
        bad(f"validation carries {extra}: a bundle cannot carry its own validation evidence, approval or acceptance")
    if p["coverage_state"] != PRODUCT_STATE:
        bad(f"coverage state {p['coverage_state']!r} is refused: a landslide product supports {PRODUCT_STATE!r} only")
    st = p["statements"]
    if not isinstance(st, dict) or any(st.get(k) is not False for k in STATEMENTS):
        bad("a screening product must state that it is not a probability, not a hazard or risk classification, not "
            "trained, calibrated, validated or professionally verified, not site-level and not bare-earth terrain")
    present = [k for k in FORBIDDEN_KEYS if k in p]
    if present:
        bad(f"carries {present}: no classes, thresholds or probabilities are registered")
    if layer["kind"] == "screening_index":
        m = p.get("method")
        if not isinstance(m, dict) or not str(m.get("formula") or "").strip() or not isinstance(m.get("weights"), dict) \
                or not m["weights"] or "assumption" not in str(m.get("weights_status") or ""):
            bad("the index must record its formula, its weights and that the weights are engineering assumptions")
    if not isinstance(p["limitations"], list) or not p["limitations"] or not all(isinstance(x, str) and x.strip() for x in p["limitations"]):
        bad("at least one limitation is mandatory")
    if not isinstance(p["model"], dict) or not p["model"].get("id") or not p["model"].get("version"):
        bad("model id and version are mandatory")
    if not isinstance(p["inputs"], list) or not p["inputs"]:
        bad("the inputs of the product are mandatory")
    if not isinstance(p["extent"], dict) or p["extent"].get("clipped_at_county_boundary") is not False:
        bad("the product does not state that it was computed over the processing extent (not clipped at the county boundary)")
    b = p["bbox_wgs84"]
    if not (isinstance(b, list) and len(b) == 4 and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in b)
            and -180 <= b[0] < b[2] <= 180 and -90 <= b[1] < b[3] <= 90):
        bad("bbox_wgs84 is not west, south, east, north")


def disclosure(state: Optional[str]) -> dict:
    """What a consumer is told about a VALUE of a layer. Always withheld: no landslide layer is validated, and this
    API never returns a value in any case."""
    return {"value": None, "value_status": "withheld",
            "value_reason": f"coverage state {state or 'no_coverage_record'!r}: no validated value exists — this is NOT a "
                            f"statement of low or no landslide susceptibility, and not a statement that a slope is stable"}
