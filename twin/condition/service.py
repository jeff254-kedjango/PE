"""M12 — database operations and the shape of a condition payload (twin 0028).

Two read paths, and they never mix:

  public   the API's READ credential (twin_api). Row-level security hides every assertion whose provenance is not
           access_class 'public', directly and through v_attribute_current — so this path returns measured /
           reference values only, and says nothing about owner-controlled records (not even that they exist).
  owner    the review credential, through the audited SECURITY DEFINER functions: the caller is the database-verified
           session, an ownership link must be in force, every read and change writes restricted_access_audit.

`shape_assertion` is the ONE place an assertion becomes what a screen shows: unknown confidence stays `null` /
"unknown"; a missing provenance record is `PROVENANCE MISSING` and is never verified; `verified` is true only for a
professionally verified assertion that has its provenance.
"""
from __future__ import annotations

import json
from typing import Any, Optional

from PE.ops.db import assertions

from . import vocabulary as V

LIVE_NOTE = "live = not superseded, not rejected, and inside its real-world validity"


class OwnerPathRefused(Exception):
    """The database refused the owner path. `kind`: forbidden | invalid | conflict | not_found | unsupported."""

    def __init__(self, kind: str, message: str, pgcode: Optional[str] = None):
        super().__init__(message)
        self.kind, self.message, self.pgcode = kind, message, pgcode


_PG_KINDS = {"42501": "forbidden", "28000": "forbidden", "22023": "invalid", "22P02": "invalid", "22007": "invalid",
             "22008": "invalid", "23514": "invalid", "23505": "conflict", "23001": "conflict", "P0002": "not_found",
             "0A000": "unsupported"}


def _refusal(exc) -> Optional[OwnerPathRefused]:
    orig = getattr(exc, "orig", exc)
    code = getattr(orig, "pgcode", None)
    kind = _PG_KINDS.get(code or "")
    if kind is None:
        return None
    # the database's own sentence (it names no record of anyone else); only its first line
    primary = getattr(getattr(orig, "diag", None), "message_primary", None) or "The request was refused"
    return OwnerPathRefused(kind, primary.replace("twin condition: ", "").replace("twin bim: ", ""), code)


def _call(engine, db_assertion: str, sql: str, params: tuple):
    """One transaction on the review credential under the session authority's database assertion."""
    from sqlalchemy.exc import DBAPIError
    try:
        with engine.begin() as conn:
            assertions.establish(conn, db_assertion, assertions.AUD_TWIN)
            return conn.exec_driver_sql(sql, params).scalar()
    except DBAPIError as exc:
        refused = _refusal(exc)
        if refused is not None:
            raise refused from None
        raise


# ---- the vocabulary ---------------------------------------------------------------------------------------------------
def vocabulary(cur) -> list[dict]:
    cur.execute("""SELECT attribute, label, value_kind, unit, allowed_values, min_value, max_value, data_class,
                          owner_submittable, basis, note FROM condition_attribute ORDER BY attribute""")
    cols = ("attribute", "label", "value_kind", "unit", "allowed_values", "min_value", "max_value", "data_class",
            "owner_submittable", "basis", "note")
    return [dict(zip(cols, r)) for r in cur.fetchall()]


# ---- shaping ----------------------------------------------------------------------------------------------------------
def shape_provenance(pr: Optional[dict]) -> dict:
    """The provenance block of an assertion. None → PROVENANCE MISSING (04 §7 invariant 1), never a default."""
    if not pr or not pr.get("source_id"):
        return {"state": V.PROVENANCE_MISSING, "present": False}
    out = {"state": "present", "present": True}
    for k in ("provenance_uid", "source_id", "source_name", "source_classification", "source_system", "source_version",
              "layer", "origin_class", "rests_on_simulation", "method", "review_state", "access_class", "recorded_at",
              "observed_from", "observed_to", "quality", "crs", "processing_run"):
        if k in pr:
            out[k] = pr[k]
    out["source_version"] = pr.get("source_version") or "UNKNOWN"
    out["limitations"] = list(pr.get("limitations") or [])
    return out


def shape_assertion(row: dict, *, owner_scope: bool) -> dict:
    prov = shape_provenance(row.get("provenance"))
    present = prov["present"]
    state = row.get("evidence_state")
    category = V.source_category(origin_class=row.get("origin_class") if present else None, evidence_state=state,
                                 source_id=prov.get("source_id"), access_class=prov.get("access_class"),
                                 rests_on_simulation=prov.get("rests_on_simulation"))
    confidence = row.get("confidence")
    out = {
        "attribute": row["attribute"], "value": row.get("value"), "unit": row.get("unit"),
        "confidence": confidence, "confidence_label": V.confidence_label(confidence),
        "evidence_state": state, "evidence_state_label": V.EVIDENCE_STATE_LABELS.get(state, state),
        "verified": V.is_verified(evidence_state=state, provenance_present=present),
        "source_category": category, "source_category_label": V.SOURCE_CATEGORIES[category],
        "origin_class": row.get("origin_class"), "precedence_tier": row.get("precedence_tier"),
        "valid_from": row.get("valid_from"), "valid_to": row.get("valid_to"),
        "recorded_at": row.get("recorded_at"), "superseded_at": row.get("superseded_at"),
        "provenance": prov, "provenance_state": prov["state"],
        "limitations": prov.get("limitations", []) if present else [V.PROVENANCE_MISSING + ": the source of this value cannot be shown; it is not verified"],
    }
    if "live" in row:
        out["live"] = row["live"]
    if owner_scope:
        out["assertion_uid"] = row.get("assertion_uid")
        out["submission"] = row.get("submission")
    return out


def _attribute_view(voc: dict, current: Optional[dict], conflicts: list, history: Optional[list]) -> dict:
    out = {"attribute": voc["attribute"], "label": voc["label"], "unit": voc["unit"], "value_kind": voc["value_kind"],
           "allowed_values": voc["allowed_values"], "data_class": voc["data_class"], "owner_submittable": voc["owner_submittable"],
           "note": voc["note"],
           "state": "recorded" if current else "not_recorded",
           "current": current, "has_conflict": bool(conflicts), "conflicts": conflicts}
    if history is not None:
        out["history"] = history
    return out


def public_condition(cur, asset_uid: str) -> list[dict]:
    """Per C1 vocabulary attribute: the current PUBLIC value and its public conflicts. Under the read credential the
    database returns public-provenance assertions only; owner-controlled attributes are not listed at all."""
    voc = [v for v in vocabulary(cur) if v["data_class"] == "C1"]
    cur.execute("""
        SELECT x.attribute, x.value, x.unit, x.confidence, x.evidence_state, x.origin_class::text,
               twin_attribute_tier(x.evidence_state, x.origin_class), x.valid_from, x.valid_to, x.recorded_at, x.superseded_at,
               c.assertion_uid IS NOT NULL AS is_current, coalesce(c.has_conflict, false),
               pr.provenance_uid::text, pr.source_id, ds.name, pr.source_classification, g.source_system, g.external_generation_id,
               pr.layer, pr.origin_class::text, pr.rests_on_simulation, pr.method, pr.limitations, pr.review_state,
               pr.access_class, pr.recorded_at, lower(pr.observed_range), upper(pr.observed_range)
          FROM attribute_assertion x
          JOIN condition_attribute v ON v.attribute = x.attribute AND v.data_class = 'C1'
          LEFT JOIN v_attribute_current c ON c.asset_uid = x.asset_uid AND c.assertion_uid = x.assertion_uid
          LEFT JOIN provenance pr ON pr.provenance_uid = x.provenance_uid
          LEFT JOIN dataset_generation g ON g.generation_uid = pr.generation_uid
          LEFT JOIN data_source ds ON ds.source_id = pr.source_id
         WHERE x.asset_uid = %s AND x.superseded_at IS NULL AND x.evidence_state NOT IN ('rejected', 'superseded')
           AND (x.valid_to IS NULL OR x.valid_to > now())
         ORDER BY x.attribute, x.recorded_at DESC, x.assertion_uid LIMIT 500""", (asset_uid,))
    by_attr: dict[str, dict] = {}
    for r in cur.fetchall():
        prov = None if r[14] is None else dict(zip(
            ("provenance_uid", "source_id", "source_name", "source_classification", "source_system", "source_version", "layer",
             "origin_class", "rests_on_simulation", "method", "limitations", "review_state", "access_class", "recorded_at",
             "observed_from", "observed_to"), r[13:29]))
        row = dict(zip(("attribute", "value", "unit", "confidence", "evidence_state", "origin_class", "precedence_tier",
                        "valid_from", "valid_to", "recorded_at", "superseded_at"), r[:11]), provenance=prov, live=True)
        slot = by_attr.setdefault(r[0], {"current": None, "live": [], "has_conflict": False})
        shaped = shape_assertion(row, owner_scope=False)
        slot["live"].append(shaped)
        if r[11]:
            slot["current"], slot["has_conflict"] = shaped, bool(r[12])
    out = []
    for v in voc:
        slot = by_attr.get(v["attribute"])
        if slot is None:
            out.append(_attribute_view(v, None, [], None))
            continue
        conflicts = [a for a in slot["live"] if a is not slot["current"]] if slot["has_conflict"] else []
        out.append(_attribute_view(v, slot["current"], conflicts, None))
    return out


def owner_condition(doc: dict, voc: list[dict]) -> dict:
    """The owner view from twin_condition_read(section 'condition'): per vocabulary attribute the current value (the
    precedence view's choice), every OTHER live value when they differ (conflicts — never dropped), and the full
    history. `doc` is the function's `data`."""
    current = {c["attribute"]: c for c in doc.get("current") or []}
    by_attr: dict[str, list] = {}
    for a in doc.get("assertions") or []:
        by_attr.setdefault(a["attribute"], []).append(a)
    out = []
    for v in voc:
        rows = by_attr.get(v["attribute"], [])
        cur = current.get(v["attribute"])
        shaped = [shape_assertion(r, owner_scope=True) for r in rows]
        chosen = next((s for s in shaped if cur and s["assertion_uid"] == cur["assertion_uid"]), None)
        conflicts = [s for s in shaped if s.get("live") and s is not chosen] if (cur and cur.get("has_conflict")) else []
        out.append(_attribute_view(v, chosen, conflicts, shaped))
    return {"attributes": out, "submissions": doc.get("submissions") or []}


# ---- the audited owner path ---------------------------------------------------------------------------------------------
def owner_attest(engine, db_assertion: str, *, wsp_id: str, property_ref: str, attestation_sha256: str,
                 valid_seconds: int, allow_development: bool, request_id: str) -> dict:
    return _call(engine, db_assertion, "SELECT twin_condition_owner_attest(%s, %s, %s, %s, %s, %s)",
                 (wsp_id, property_ref, attestation_sha256, int(valid_seconds), bool(allow_development), request_id))


def submit(engine, db_assertion: str, *, wsp_id: str, document: dict, request_id: str) -> dict:
    return _call(engine, db_assertion, "SELECT twin_condition_submit(%s, %s::jsonb, %s)",
                 (wsp_id, json.dumps(document, sort_keys=True, separators=(",", ":")), request_id))


def read_owner(engine, db_assertion: str, *, wsp_id: str, section: str, reason: str, request_id: str) -> dict:
    return _call(engine, db_assertion, "SELECT twin_condition_read(%s, %s, %s, %s)", (wsp_id, section, reason, request_id))


def bim_record(engine, db_assertion: str, *, wsp_id: str, document: dict, request_id: str) -> dict:
    return _call(engine, db_assertion, "SELECT twin_bim_record(%s, %s::jsonb, %s)",
                 (wsp_id, json.dumps(document, sort_keys=True, separators=(",", ":"), default=str), request_id))


def bim_withdraw(engine, db_assertion: str, *, wsp_id: str, product_uid: str, reason: str, request_id: str) -> dict:
    return _call(engine, db_assertion, "SELECT twin_bim_withdraw(%s, %s::uuid, %s, %s)", (wsp_id, product_uid, reason, request_id))


def clean_submission(body: Any) -> dict:
    """The submission document the database records, from a request body: known keys only (nothing else is stored)."""
    if not isinstance(body, dict):
        raise ValueError("the submission is a JSON object")
    assertions_in = body.get("assertions")
    if not isinstance(assertions_in, list):
        raise ValueError("assertions is a list")
    out_assertions = []
    for a in assertions_in:
        if not isinstance(a, dict):
            raise ValueError("an assertion is an object")
        item = {k: a[k] for k in ("attribute", "value", "unit", "confidence", "valid_from", "valid_to", "supersedes")
                if a.get(k) is not None}
        out_assertions.append(item)
    evidence = body.get("evidence") or []
    if not isinstance(evidence, list):
        raise ValueError("evidence is a list")
    out_evidence = [{k: e.get(k) for k in ("ref", "sha256", "bytes", "media_type", "kind")} for e in evidence if isinstance(e, dict)]
    if len(out_evidence) != len(evidence):
        raise ValueError("an evidence reference is an object")
    doc = {"contract": V.SUBMISSION_CONTRACT, "idempotency_key": body.get("idempotency_key"), "basis": body.get("basis"),
           "assertions": out_assertions, "evidence": out_evidence}
    if body.get("statement"):
        doc["statement"] = str(body["statement"])
    return doc
