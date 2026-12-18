"""WP-C11 — whether a permanent identity may carry Commerce shops in discovery: ``pe-twin-discovery-eligibility/1``.

A read-only block of ``GET /v1/assets/{wsp_id}`` (``discovery_eligibility``), computed HERE — at the identity
authority — from the registry's own record and this service's EXISTING environment setting (``TWIN_ENV``; no other
mode authority). No migration: every input is already read by ``queries.asset`` (asset row, identity ledger,
``v_identity_admission``, the lineage successors).

An identity is eligible only when EVERY condition holds positively (anything missing or unknown fails):

  1. a canonical permanent identifier of kind ``building`` (``wsp:building:<ULID>``) — a run-scoped candidate id is
     never one;
  2. ``status = active`` AND permanent: the identity was issued by the identity ledger (``issued_at``);
  3. the validity period is current: (``valid_from`` is null — an open start — or ``valid_from <= now``) and
     (``valid_to`` is null or ``now < valid_to``); a set but unreadable bound fails;
  4. EXACTLY ONE unambiguous current identity, and it is this one (zero — an ended identity with no successor — or
     several — an identity that both stands and leads to active successors — is withheld);
  5. the admission record exists;
  6. the origin is on the EXPLICIT allowlist of this environment (THE TWO-TAP RULE):
       PRODUCTION   ``satellite_derived`` | ``field_observation`` | ``external_reference``, admitted from a
                    ``real_data`` run, geometry not resting on simulation. Nothing else — whatever any flag says.
       DEVELOPMENT  the production rule, plus DEVELOPMENT identities: origin ``simulated`` (or a non-``real_data``
                    admission, or geometry resting on simulation). They are eligible ONLY here and always carry
                    ``development_data: true`` so every marker / popup / card can be labelled "Development data".

``reasons`` lists every failed condition (machine codes, no personal data, no evidence detail).
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Any, Optional, Sequence

CONTRACT = "pe-twin-discovery-eligibility/1"
KIND = "building"
_CANONICAL_BUILDING = re.compile(r"^wsp:building:[0-7][0-9A-HJKMNP-TV-Z]{25}\Z")
REAL_ORIGINS = ("satellite_derived", "field_observation", "external_reference")
DEVELOPMENT_ORIGINS = ("simulated",)
REAL_EVIDENCE = "real_data"


def allowlist(production: bool) -> tuple[str, ...]:
    """The explicit origin allowlist of this environment."""
    return REAL_ORIGINS if production else REAL_ORIGINS + DEVELOPMENT_ORIGINS


def _aware(value: Any) -> Optional[dt.datetime]:
    if isinstance(value, dt.datetime):
        return value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)
    if isinstance(value, dt.date):
        return dt.datetime(value.year, value.month, value.day, tzinfo=dt.timezone.utc)
    return None


def evaluate(asset: dict, successors: Sequence[dict], *, production: bool, now: Optional[dt.datetime] = None) -> dict:
    """The ``discovery_eligibility`` block of one asset record (``queries.asset`` shape) and its lineage successors."""
    now = now or dt.datetime.now(dt.timezone.utc)
    reasons: list[str] = []
    wsp_id = asset.get("wsp_id")
    if not isinstance(wsp_id, str) or not _CANONICAL_BUILDING.match(wsp_id):
        reasons.append("not-canonical-building-identity")
    if asset.get("kind") != KIND:
        reasons.append("not-building")
    active = asset.get("status") == "active"
    if not active:
        reasons.append("inactive")
    permanent = asset.get("issued_at") is not None
    if not permanent:
        reasons.append("not-permanent")
    valid_from, valid_to = _aware(asset.get("valid_from")), _aware(asset.get("valid_to"))
    valid_now = True
    # ``asset.valid_from`` / ``valid_to`` are the registry's real-world validity DATES (twin 0002): a null start is an
    # open start (the identity exists from its ledger issue); a start that is set but unreadable, or in the future,
    # is not current
    if asset.get("valid_from") is not None and valid_from is None:
        valid_now = False
        reasons.append("validity-unknown")
    elif valid_from is not None and valid_from > now:
        valid_now = False
        reasons.append("not-yet-valid")
    if asset.get("valid_to") is not None and (valid_to is None or valid_to <= now):
        valid_now = False
        reasons.append("expired")
    current = ([wsp_id] if active else []) + [s.get("wsp_id") for s in successors if s.get("status") == "active"]
    current = list(dict.fromkeys(current))
    if not current:
        reasons.append("no-current-identity")
    elif len(current) > 1:
        reasons.append("ambiguous-current-identity")
    elif current[0] != wsp_id:
        reasons.append("superseded")
    admission = asset.get("admission")
    admitted = isinstance(admission, dict)
    evidence = admission.get("evidence_class") if admitted else None
    if not admitted:
        reasons.append("not-admitted")
    origin = asset.get("origin_class")
    provenance = asset.get("provenance")
    rests_on_simulation = isinstance(provenance, dict) and provenance.get("rests_on_simulation") is True
    development = bool(origin in DEVELOPMENT_ORIGINS or rests_on_simulation or (admitted and evidence != REAL_EVIDENCE))
    allowed = allowlist(production)
    if not isinstance(origin, str) or origin not in allowed:
        reasons.append("development-identity-refused" if production and origin in DEVELOPMENT_ORIGINS
                       else "origin-not-allowlisted")
    if production and admitted and evidence != REAL_EVIDENCE:
        reasons.append("evidence-not-real-data")
    if production and rests_on_simulation:
        reasons.append("rests-on-simulation")
    return {
        "contract": CONTRACT,
        "environment": "production" if production else "development",
        "eligible": not reasons,
        "development_data": development,
        "origin_class": origin if isinstance(origin, str) else None,
        "origin_allowlist": list(allowed),
        "evidence_class": evidence if isinstance(evidence, str) else None,
        "permanent": permanent,
        "valid_now": valid_now,
        "current_identities": len(current),
        "admission_present": admitted,
        "reasons": reasons,
    }
