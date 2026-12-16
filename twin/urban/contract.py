"""M11 Core — the quality / label contract of every geometric urban measurement (02 §7.4, 07 M11 row).

Every M11 output carries an ENVELOPE:

    measurement_kind  "geometric"                          — never "legal", never "compliance"
    legal_status      "not a statutory/legal determination"
    quality           verified | indicative | not_verified | data_blocked | unavailable
    quality_reasons   why the quality is not `verified` (every downgrade names its cause)
    inputs            what the result rests on: role, source, provenance, σ / RMSE used, identity status
    method            algorithm and citation
    limitations       what the measurement does not account for
    quality_by_input  (per-building / per-pair outputs) the quality each input contributes — identity, height,
                      terrain, positional, solar — so that each input visibly limits only the products that use it

Quality, from best to worst (the worst input decides — `worst()`):

    verified      computed from genuine, admitted inputs that meet every provisional gate below
    indicative    computed from genuine inputs, but a gate is not met (σ unknown or > 1.5 m, RMSE unknown or > 1 m, no
                  bare-earth DTM): the value is shown with its limitation and is not metre-level
    not_verified  computed, but an input is not genuine real-world evidence: synthetic / test-fixture data, or a
                  footprint whose identity is not admitted (M5). Never real-data evidence
    data_blocked  a required input does not exist (no height assertion, no authorised parcel, no window / floor
                  evidence): NO value is given
    unavailable   the coverage itself is absent (e.g. no admitted ward boundary): NO value is given — and unavailable is
                  never reported as zero

Provisional engineering gates (02 §7.4; not Owner-approved acceptance thresholds):
    height σ ≤ 1.5 m for a verified sunlight / shadow result, else indicative;
    positional RMSE ≤ 1 m (with a stated basis) for a metre-level separation, else indicative and rounded to whole
    metres (coarser when the RMSE is larger).
Fixed rules: a DSM is not a DTM (never used as bare earth); no LoD2 claim without roof geometry (every prism here is
LoD1, flat roof); privacy / overlooking needs genuine window/opening AND floor-level evidence from the field or BIM —
it is never inferred; ward indicators only from genuine admitted ward boundaries.

Data conventions the twin database is read with (no schema change: twin 0002 tables):
  * height: attribute_assertion, attribute `height_m`, unit `m`, current (superseded_at NULL) and not rejected /
    superseded / contested; value = {"value_m": <m>, "sigma_m": <1σ m or null>, "height_kind": <measured | estimated |
    source_reported | nominal>, "method": ..., "vertical_reference": ..., "roof_geometry": <null | description>}.
    A bare JSON number is read as value_m with σ unknown.
  * positional accuracy: the quality document of the geometry's provenance (provenance.quality) —
    {"positional_rmse_m": <m>, "positional_rmse_basis": "<how it was measured: reference sample, n, date>"}.
    A number without a basis is NOT accepted (not assessed).
  * privacy evidence: attribute_assertion `window_openings` and `floor_levels`, from a field observation, or an
    external reference whose value states {"basis": "bim"}; professionally_verified.
"""
from __future__ import annotations

import math
from typing import Iterable, Optional

CONTRACT_VERSION = "pe-m11-urban/1"
MEASUREMENT_KIND = "geometric"
LEGAL_STATUS = "not a statutory/legal determination"
LEGAL_NOTE = ("Geometric measurement only. Compliance with planning regulations (setbacks, plot ratio, right-to-light) "
              "is a legal determination; it is out of scope for automated output (02 §7.4) and nothing here states "
              "compliance or non-compliance.")

VERIFIED, INDICATIVE, NOT_VERIFIED, DATA_BLOCKED, UNAVAILABLE = (
    "verified", "indicative", "not_verified", "data_blocked", "unavailable")
QUALITIES = (VERIFIED, INDICATIVE, NOT_VERIFIED, DATA_BLOCKED, UNAVAILABLE)
WITHHOLDS_VALUE = (DATA_BLOCKED, UNAVAILABLE)

HEIGHT_SIGMA_MAX_M = 1.5
POSITIONAL_RMSE_MAX_M = 1.0
GATE_STATUS = "provisional engineering gate (02 §7.4) — not an Owner-approved acceptance threshold"
MAX_PLAUSIBLE_HEIGHT_M = 500.0

HEIGHT_ATTRIBUTE = "height_m"
PRIVACY_ATTRIBUTES = ("window_openings", "floor_levels")
REFUSED_EVIDENCE_STATES = ("rejected", "superseded", "contested")
BUILDING_INVENTORY_COVERAGE_LAYER = "building_identity_inventory"
# County boundaries: the Owner-approved operational baseline (ADR-0012, geoBoundaries KEN ADM1 — the source identifier
# twin/ingest_m3.py records for the M3 bundle layer `boundaries_geoboundaries`). The OCHA COD-AB cross-check
# (m3.ocha_codab_ken) is never used in its place.
COUNTY_BASELINE_SOURCES = ("m3.geoboundaries_ken_adm1",)

LOD = "LoD1 (flat-roof prism)"
LOD_NOTE = "no LoD2 claim: no roof geometry is held; every building is an LoD1 prism of its asserted height"

TERRAIN_DTM, TERRAIN_DSM_ONLY, TERRAIN_NONE = "dtm", "dsm_only", "none"
TERRAIN_NOTES = {
    TERRAIN_DTM: "bare-earth DTM supplied: ground elevations used",
    TERRAIN_DSM_ONLY: ("only a DSM exists (Copernicus GLO-30, DS-ENV-001: buildings and canopy included). A DSM is NOT "
                       "a DTM: it is not used as bare earth. A flat local ground plane is assumed"),
    TERRAIN_NONE: "no terrain model supplied: a flat local ground plane is assumed",
}
# What this twin holds (03 §DS-ENV-001 / DS-ENV-004): a DSM, no bare-earth DTM.
TERRAIN_AVAILABLE = TERRAIN_DSM_ONLY

# The DSM as a SURFACE model (14 §13; DS-ENV-001): usable for what a surface model is — the elevation of the displayed
# surface (roofs, canopy or ground, whichever is on top) at a point, and visualisation. Never bare earth: a method that
# needs ground elevations (shadow / sunlight receivers and building bases) keeps the flat-ground assumption and its
# downgrade (terrain_gate) — the DSM's existence never disables anything globally and never upgrades a ground method.
DSM_NOT_DTM = "dsm_not_dtm"
SURFACE_METHOD = ("bilinear sample of the M6 elevation grid (Copernicus GLO-30 DSM, 1 arc-second, EGM2008 orthometric "
                  "metres, as delivered) and the Terrarium terrain tile pixel containing the point (WGS 84 ellipsoidal, "
                  "1/256 m encoding, the surface the 3D scene draws)")
SURFACE_REASONS = (
    "DSM, not DTM: the elevation of the SURFACE (buildings, vegetation or ground, whichever is on top) — never bare "
    "earth, never a ground elevation",
    "GLO-30 vertical accuracy is not independently assessed here (no reference sample): indicative",
)

# Sunlight at a point with an obstacle of unknown height (the conservative rule; docs 25 §4). A building without a
# usable height might be any height, so wherever the ray from the point towards the sun crosses its footprint during
# the day the obstacle COULD block the sun: those instants are undetermined. A point with one or more undetermined
# instants gets no direct-sun value (data_blocked for that point only); the bounds that the unknown heights leave
# (all such instants shaded / all lit) are reported beside it. A point whose sun rays never cross a height-less
# footprint is computed from the buildings that have heights — the height-less buildings cannot change the answer.
UNKNOWN_HEIGHT_RULE = ("a building without a usable height could be of any height: an instant whose sun ray crosses "
                       "its footprint is undetermined; any undetermined instant withholds the point's value (bounds "
                       "given); otherwise the value is computed from the buildings with heights")

SYNTHETIC_REASON = "synthetic / test-fixture input — never real-data evidence"
NOT_ADMITTED_REASON = "footprint identity not admitted (M5): a candidate footprint, not a canonical building"


def quality_by_input(**components: Optional[str]) -> dict:
    """The quality each INPUT contributes to one output (e.g. identity, height, terrain, positional, solar), so that a
    reader sees which input limits it: `quality` is the worst of these. An input that an output does not use is not
    listed — an input never downgrades a product that does not depend on it."""
    out = {}
    for k, q in components.items():
        if q is None:
            continue
        if q not in QUALITIES:
            raise ValueError(f"unknown quality {q!r} for input {k!r}")
        out[k] = q
    return out


def worst(*qualities: str) -> str:
    qs = [q for q in qualities if q is not None]
    return max(qs, key=QUALITIES.index) if qs else UNAVAILABLE


def _uniq(items: Iterable[str]) -> list:
    out = []
    for i in items:
        if i and i not in out:
            out.append(i)
    return out


def envelope(quality: str, reasons: Iterable[str], *, inputs: Optional[list] = None, method: Optional[dict] = None,
             limitations: Iterable[str] = (), **extra) -> dict:
    if quality not in QUALITIES:
        raise ValueError(f"unknown quality {quality!r}")
    reasons = _uniq(reasons)
    if quality != VERIFIED and not reasons:
        raise ValueError("a downgraded result must name the reason for its downgrade")
    return {"measurement_kind": MEASUREMENT_KIND, "legal_status": LEGAL_STATUS, "legal_note": LEGAL_NOTE,
            "quality": quality, "quality_reasons": reasons, "value_withheld": quality in WITHHOLDS_VALUE,
            "inputs": inputs or [], "method": method or {}, "limitations": _uniq(limitations),
            "contract": CONTRACT_VERSION, **extra}


# ---- gates -----------------------------------------------------------------------------------------------------------
def identity_gate(identity: dict) -> tuple:
    """-> (quality, reasons). `identity`: admitted (bool), synthetic (bool)."""
    if identity.get("synthetic"):
        return NOT_VERIFIED, [SYNTHETIC_REASON]
    if not identity.get("admitted"):
        return NOT_VERIFIED, [NOT_ADMITTED_REASON]
    return VERIFIED, []


def height_gate(height: Optional[dict]) -> tuple:
    """-> (quality, reasons, usable). Only an asserted height is used; a nominal drawing height never is."""
    if not height:
        return DATA_BLOCKED, ["no height assertion: height unknown (nominal drawing heights are never used)"], False
    if height.get("height_kind") == "nominal":
        return DATA_BLOCKED, ["only a nominal drawing height exists: height unknown"], False
    v = height.get("value_m")
    if not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v) or not (0 < v <= MAX_PLAUSIBLE_HEIGHT_M):
        return DATA_BLOCKED, ["the height assertion is not a usable positive value in metres"], False
    reasons = []
    q = VERIFIED
    s = height.get("sigma_m")
    if height.get("conflicting"):
        q, reasons = INDICATIVE, reasons + ["conflicting current height assertions: the latest is used"]
    if s is None or not isinstance(s, (int, float)) or isinstance(s, bool) or not math.isfinite(s) or s < 0:
        q = worst(q, INDICATIVE)
        reasons.append(f"height σ not stated: the σ ≤ {HEIGHT_SIGMA_MAX_M:g} m gate cannot be met — indicative")
    elif s > HEIGHT_SIGMA_MAX_M:
        q = worst(q, INDICATIVE)
        reasons.append(f"height σ = {s:g} m exceeds the σ ≤ {HEIGHT_SIGMA_MAX_M:g} m gate (provisional) — indicative")
    if height.get("height_kind") == "source_reported":
        q = worst(q, INDICATIVE)
        reasons.append("source-reported height: an unverified source statement, not a measurement")
    return q, reasons, True


def terrain_gate(terrain_kind: str) -> tuple:
    if terrain_kind == TERRAIN_DTM:
        return VERIFIED, []
    return INDICATIVE, [TERRAIN_NOTES.get(terrain_kind, TERRAIN_NOTES[TERRAIN_NONE])]


def positional_gate(rmse_m: Optional[float], basis: Optional[str]) -> tuple:
    """-> (quality, reasons, resolution_m). resolution_m: the step a distance is reported in."""
    if rmse_m is None or not basis or not isinstance(rmse_m, (int, float)) or not math.isfinite(rmse_m) or rmse_m < 0:
        return INDICATIVE, ["positional accuracy not assessed (no RMSE with a stated basis; 05 §6.1 needs an independent "
                            "reference sample): not metre-level — reported to the whole metre, indicative"], 1.0
    if rmse_m > POSITIONAL_RMSE_MAX_M:
        return INDICATIVE, [f"positional RMSE {rmse_m:g} m exceeds the ≤ {POSITIONAL_RMSE_MAX_M:g} m gate (provisional): not "
                            "metre-level — reported coarser, indicative"], float(max(1, math.ceil(rmse_m)))
    return VERIFIED, [], 0.1


def pair_uncertainty_m(rmse_a: Optional[float], rmse_b: Optional[float]) -> Optional[float]:
    """Approximate 1-RMSE uncertainty of a distance between two independently positioned features."""
    if rmse_a is None or rmse_b is None:
        return None
    return math.sqrt(rmse_a ** 2 + rmse_b ** 2)


def report_distance(d: float, resolution_m: float) -> float:
    return round(round(d / resolution_m) * resolution_m, 1)


def privacy_gate(evidence: dict) -> tuple:
    """-> (status, quality, reasons). `evidence`: {"window_openings": bool, "floor_levels": bool} — genuine field / BIM
    evidence present per attribute. Nothing is inferred; even with evidence no overlooking value is computed in this
    version (the gate only)."""
    missing = [a for a in PRIVACY_ATTRIBUTES if not evidence.get(a)]
    if missing:
        return "data_blocked", DATA_BLOCKED, [
            "privacy / overlooking needs genuine window/opening positions AND floor levels from field survey or BIM "
            f"(02 §7.4); missing: {', '.join(missing)}. Not available from any public source; never inferred"]
    return "evidence_present", NOT_VERIFIED, [
        "field / BIM evidence is present, but no overlooking analysis is implemented in this version (evidence gate only)"]


def lod_statement(height: Optional[dict]) -> dict:
    roof = (height or {}).get("roof_geometry")
    note = LOD_NOTE if not roof else ("a roof description is asserted, but no roof GEOMETRY is modelled: the prism is "
                                      "LoD1; no LoD2 claim")
    return {"lod": LOD, "lod_note": note}


def method(name: str, **kw) -> dict:
    return {"name": name, **kw}


def building_input(b: dict, *, role: str, extra: Optional[dict] = None) -> dict:
    """The input record of a building as it appears in an envelope: identity, height + σ, positional RMSE, provenance."""
    h = b.get("height") or None
    pos = b.get("positional") or {}
    return {"role": role, "id": b["id"], "identity": b.get("identity", {}).get("status"),
            "synthetic": bool(b.get("identity", {}).get("synthetic")),
            "height_m": (h or {}).get("value_m"), "height_sigma_m": (h or {}).get("sigma_m"),
            "height_kind": (h or {}).get("height_kind"), "height_source": (h or {}).get("source"),
            "positional_rmse_m": pos.get("rmse_m"), "positional_rmse_basis": pos.get("basis"),
            "provenance": b.get("provenance"), **(extra or {})}
