"""The M8 flood-layer contract of the twin: which flood layers exist as a CONCEPT, what each needs, what state it is in
when nothing has been produced, and what a product must declare before it is registered (standard library only).

Three rules everything else follows (ADR-0009; 05 §6.7; 07 M8 row):

  1. A layer without data or a model is NEVER "no hazard". Every layer × county has an explicit coverage state — from a
     coverage record when one exists, otherwise the state recorded HERE with its reason and its external dependency.
     A consumer is given that state, not a value.
  2. Every product is a REGIONAL SCREENING result with a scenario and a scenario date. It is not a validated hydraulic
     model, not a site-level depth and not an authoritative warning; a return period is stated only where one is
     established, otherwise the literal "not established".
  3. Validation is NOT VERIFIED until a CSI is MEASURED against an independently mapped, real event extent. A synthetic
     fixture tests software; it is never validation evidence.

Nothing here invents data: a layer that depends on a source that is not acquired stays in its not-acquired /
unavailable state, with the catalogue reference of what is missing (03-data-source-catalogue.md, DS-FLD-*).
"""
from __future__ import annotations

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
CSI_THRESHOLD = 0.5                      # 05 §6.7 (provisional)
COUNTIES = {"KE-30": "Nairobi", "KE-28": "Mombasa", "KE-31": "Nakuru"}
DIMENSIONS = ("geographic", "analytical", "quality")
# coverage states in which a value of the layer may be disclosed to a consumer (ADR-0009: otherwise the state itself)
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


def coverage_state_for(product: dict) -> str:
    """The coverage state a registered product supports (ADR-0009). Only a MEASURED CSI at or above the threshold,
    against independent real evidence, lifts a screening product out of 'processed_awaiting_qc' — and then only to
    'validated_with_limitations' (it stays a regional screening result)."""
    v = product["validation"]
    if v["status"] == MEASURED and v.get("evidence_class") == "independent_real" and v.get("csi") is not None \
            and v["csi"] >= CSI_THRESHOLD:
        return "validated_with_limitations"
    return "processed_awaiting_qc"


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
        if v.get("evidence_class") != "independent_real":
            bad(f"evidence class {v.get('evidence_class')!r} is not validation evidence: only an independently mapped "
                f"real event extent is (a synthetic fixture tests software)")
        if not isinstance(v.get("csi"), (int, float)) or not 0 <= v["csi"] <= 1 or not str(v.get("evidence_ref") or "").strip():
            bad("a measured validation needs its CSI in [0, 1] and the reference of the validation record")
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
        bad(f"coverage state {p['coverage_state']!r} is not the state its validation supports ({coverage_state_for(p)!r})")
    b = p["bbox_wgs84"]
    if not (isinstance(b, list) and len(b) == 4 and -180 <= b[0] < b[2] <= 180 and -90 <= b[1] < b[3] <= 90):
        bad("bbox_wgs84 is not west, south, east, north")


def disclosure(state: Optional[str]) -> dict:
    """What a consumer is told about a VALUE of a layer in a given coverage state. This API never returns a hazard
    value; the state decides whether one could be disclosed at all."""
    if state in DISCLOSABLE_STATES:
        return {"value": None, "value_status": "not_served_by_this_api",
                "value_reason": "the layer is validated with limitations; values are read from the registered product files by "
                          "an authorised internal consumer, never from this API"}
    return {"value": None, "value_status": "withheld",
            "value_reason": f"coverage state {state or 'no_coverage_record'!r}: no validated value exists — this is NOT a "
                      f"statement of low or no flood hazard"}
