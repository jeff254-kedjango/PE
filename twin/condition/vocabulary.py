"""The M12 contract texts and classifications. No database access.

Everything a payload or a screen must SAY lives here once, so the twin API, the Weespas proxy and both front ends show
the same words (04 §7 invariant 1; 06 §6.2, §6.3)."""
from __future__ import annotations

from typing import Optional

CONTRACT = "pe-m12-condition/1"
SUBMISSION_CONTRACT = "pe-m12-condition-submission/1"
BIM_CONTRACT = "pe-m12-bim/1"

PROVENANCE_MISSING = "PROVENANCE MISSING"
DEVELOPMENT_LABEL = "Development data"
DEVELOPMENT_NOTE = ("Development data: this building identity is a development identity for a candidate footprint — it "
                    "is not a real-data admission, and nothing recorded against it is evidence about a real building.")
DISCLAIMER = ("An assertion recorded here is a statement by its source. It is not a professional certification, not a "
              "regulatory determination and not a safety guarantee. Absence of a record is not evidence of good "
              "condition.")
INSAR_RULE = ("InSAR measures line-of-sight ground or structure motion with stated uncertainty: a screening indicator — "
              "not a safety certification, and never proof by itself that a building is structurally safe or unsafe.")
PROFESSIONAL_VERIFICATION = {
    "available": False,
    "reason": "Professional verification needs a verified professional credential and an active assignment to the "
              "building (M13, 06 §6.1). Neither is installed: no record here is professionally verified, and the "
              "database refuses to store one as such.",
    "integration_boundary": "twin_professional_verification_available() (twin 0028) — replaced by M13",
}
UNKNOWN_CONFIDENCE = "unknown"

# 04 §5 — the documented precedence, as implemented by v_attribute_current (twin 0009). Within a tier the most
# recently RECORDED live assertion is the current value.
PRECEDENCE = (
    {"tier": 1, "name": "professionally verified", "rule": "evidence_state = professionally_verified (M13 — not installed)"},
    {"tier": 2, "name": "surveyed or authoritative source", "rule": "origin field_observation or external_reference"},
    {"tier": 3, "name": "measured remote sensing", "rule": "origin satellite_derived"},
    {"tier": 4, "name": "model-derived", "rule": "origin derived"},
    {"tier": 5, "name": "imputed or simulated", "rule": "every other origin (simulated)"},
)
RECENCY_RULE = "within a tier the most recently recorded live assertion is the current value; every other live value stays visible as a conflict"

# 06 §6.2 — what each evidence state is displayed as.
EVIDENCE_STATE_LABELS = {
    "submitted": "Submitted — not verified",
    "under_review": "Under review — not verified",
    "professionally_verified": "Professionally verified",
    "contested": "Contested",
    "rejected": "Rejected",
    "superseded": "Superseded",
    "not_applicable": "Measurement — evidence states do not apply",
}

OWNER_SOURCE = "owner.property_condition"
BIM_SOURCE = "owner.bim_ifc"

SOURCE_CATEGORIES = {
    "professional_verification": "Professional verification (credential-verified professional with an active assignment)",
    "owner_submitted": "Owner-submitted assertion (declared by the verified owner; unchecked)",
    "authoritative_institution": "Authoritative institutional determination (separate from engineering evidence)",
    "surveyed_or_reference": "Surveyed observation or external reference dataset",
    "remote_sensing_measurement": "Remote-sensing measurement",
    "model_derived": "Model-derived result",
    "simulated": "Simulated / synthetic value — not an observation of the real world",
    "unknown": "Source unknown",
}


def source_category(*, origin_class: Optional[str], evidence_state: Optional[str], source_id: Optional[str],
                    access_class: Optional[str] = None, rests_on_simulation: Optional[bool] = None) -> str:
    """Which of the 6.2 categories an assertion belongs to — from the EXISTING origin / evidence / provenance fields.
    A value that rests on simulation is `simulated` whatever else it claims; missing provenance is `unknown`."""
    if source_id is None or origin_class is None:
        return "unknown"
    if rests_on_simulation or origin_class == "simulated":
        return "simulated"
    if evidence_state == "professionally_verified":
        return "professional_verification"
    if source_id == OWNER_SOURCE:
        return "owner_submitted"
    if access_class == "institutional":
        return "authoritative_institution"
    if origin_class == "satellite_derived":
        return "remote_sensing_measurement"
    if origin_class == "derived":
        return "model_derived"
    return "surveyed_or_reference"


def is_verified(*, evidence_state: Optional[str], provenance_present: bool) -> bool:
    """Only a professionally verified assertion WITH its provenance is verified. Never a default."""
    return bool(provenance_present and evidence_state == "professionally_verified")


def confidence_label(confidence) -> str:
    return UNKNOWN_CONFIDENCE if confidence is None else f"{float(confidence):.2f}"
