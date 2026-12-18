"""M12 — building condition and owner BIM in the twin API (twin/condition, twin/bim; twin 0028).

    GET  /v1/condition/vocabulary                          the controlled vocabulary, the precedence, the disclaimers
    GET  /v1/condition/bim/profile                         the supported IFC profile (what is accepted, what is rejected)
    GET  /v1/assets/{wsp_id}/condition                     scope=public (default): public-class current values + the InSAR
                                                           dependency state. scope=owner: [owner link] every assertion
                                                           with provenance, history, conflicts, submissions — audited
    POST /v1/assets/{wsp_id}/condition/owner-link          [ownership attestation] record / renew the ownership link
    POST /v1/assets/{wsp_id}/condition/submissions         [ownership attestation] submit condition assertions + evidence refs
    GET  /v1/assets/{wsp_id}/bim                           [owner link] every IFC submission and the current product — audited
    POST /v1/condition/bim                                 [ownership attestation] the IFC file (body), validated, converted
                                                           to OGC 3D Tiles and recorded — or rejected / quarantined
    POST /v1/assets/{wsp_id}/bim/{product_uid}/withdrawal  [ownership attestation] withdraw the current product
    GET  /v1/assets/{wsp_id}/bim/tiles/{name}              [owner link] a file of the current accepted product — audited

WHO. Every route needs a Weespas session (auth.authenticate). The owner routes additionally need an OWNERSHIP LINK in
force for the session's subject and the building — recorded by this API only after it verified a Weespas ownership
attestation (twin/condition/attestation.py; header X-Weespas-Ownership-Attestation), and enforced by the DATABASE: the
five SECURITY DEFINER functions take the caller from the session authority's database assertion and refuse without a
link. No role grants it: staff and admin sessions get the same 403 as anyone else. A browser never holds an
attestation — the Weespas API (the ownership authority) proxies the owner's writes.

WHICH BUILDINGS (the two-tap rule; this service's EXISTING TWIN_ENV): the identity must pass the discovery eligibility
rule of twin/api/discovery_eligibility.py — production: a genuine, active, admitted, real-data identity only;
development: also development identities, and then EVERY payload carries development_data = true and the label
"Development data".

WHAT IS NEVER SERVED HERE: an owner-controlled record to anyone but its verified owner; the original IFC file (it
stays in the Weespas private document store); any BIM product through a public or ordinary map / tile route — there
is NO public BIM product (not even the exterior shell: that needs an Owner decision, document 26 M12-D2).
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import shutil
import uuid
from pathlib import Path
from typing import Literal, Optional

from fastapi import Depends, Header, Query, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from PE.twin.condition import attestation as AT
from PE.twin.condition import insar as INSAR
from PE.twin.condition import service as S
from PE.twin.condition import vocabulary as V

from . import audit, limits, queries as Q
from . import discovery_eligibility as discovery_rule
from .auth import Principal, authenticate
from .errors import ApiError

logger = logging.getLogger("twin.api")

BIM_PATH = "/v1/condition/bim"                   # the one M12 path whose body is a file (app.py: per-path body limit)
OWNER_READ_REASON = "owner view of own building records"
POSITION_TOLERANCE_M = 25.0
_DECLARATION_HEADER_MAX = 2_048
_TILE_MEDIA = {".json": "application/json", ".glb": "model/gltf-binary"}
_PRIVATE_FACTS = ("building_name", "originating_system", "file_description", "project_name", "site_name")
_REFUSAL_STATUS = {"forbidden": 403, "invalid": 422, "conflict": 409, "not_found": 404, "unsupported": 422}


def bim_max_bytes() -> int:
    from PE.twin import bim
    return bim.MAX_BYTES


def _settings(env) -> dict:
    """The M12 settings, read from the API's environment (no second configuration authority).

        TWIN_BIM_ROOT                  directory of accepted BIM products (one sub-directory per product). Unset: the
                                       BIM routes answer 503 — nothing is converted or served.
        TWIN_CONDITION_OWNER_LINK_S    how long a verified ownership attestation keeps the owner link in force
                                       (60 … 86400 s, default 3600). The database caps it at 24 h.
    """
    root = (env.get("TWIN_BIM_ROOT") or "").strip()
    try:
        link_s = int((env.get("TWIN_CONDITION_OWNER_LINK_S") or "3600").strip())
    except ValueError:
        link_s = 3600
    return {"bim_root": Path(root) if root else None, "owner_link_s": min(86400, max(60, link_s))}


def register(app, settings, *, env, reading, review_engine, rid, audit_fields, json_response, responses=None) -> None:
    cfg = _settings(env)
    app.state.condition_writes = limits.WindowLimit(settings.contributions_per_minute)

    # ---- helpers ------------------------------------------------------------------------------------------------------
    def _building(cur, wsp_id: str) -> tuple[dict, dict]:
        """The building and its eligibility in THIS environment (twin/api/discovery_eligibility.py)."""
        if not discovery_rule._CANONICAL_BUILDING.match(wsp_id or ""):
            raise ApiError(422, "invalid_input", "wsp_id is not the permanent identifier of a building (wsp:building:<ULID>)")
        a = Q.asset(cur, wsp_id)
        if a is None:
            raise ApiError(404, "not_found", "No building has this identifier")
        verdict = discovery_rule.evaluate(a, Q.successors(cur, a["asset_uid"]), production=settings.production)
        return a, verdict

    def _block(verdict: dict) -> dict:
        return {"eligible": verdict["eligible"], "environment": verdict["environment"], "development_data": verdict["development_data"],
                "origin_class": verdict["origin_class"], "reasons": verdict["reasons"], "rule": verdict["contract"]}

    def _require_eligible(verdict: dict) -> None:
        if not verdict["eligible"]:
            raise ApiError(409, "building_not_eligible",
                           "Condition records attach only to an active, admitted building identity that this environment accepts",
                           details={"building": _block(verdict)}, audit={"reason": "condition_building_not_eligible"})

    def _envelope(wsp_id: str, verdict: dict, scope: str) -> dict:
        dev = bool(verdict["development_data"])
        return {"contract": V.CONTRACT, "wsp_id": wsp_id, "scope": scope, "building": _block(verdict),
                "development_data": dev, "development_label": V.DEVELOPMENT_LABEL if dev else None,
                "development_note": V.DEVELOPMENT_NOTE if dev else None,
                "disclaimer": V.DISCLAIMER, "precedence": list(V.PRECEDENCE), "recency_rule": V.RECENCY_RULE,
                "professional_verification": dict(V.PROFESSIONAL_VERIFICATION), "unknown_confidence": V.UNKNOWN_CONFIDENCE,
                "provenance_missing_label": V.PROVENANCE_MISSING}

    def _owner_engine(p: Principal):
        if review_engine is None:
            raise ApiError(503, "owner_path_unavailable", "The owner path is not configured on this instance")
        if not p.db_assertion:
            raise ApiError(503, "authorization_unavailable", "Authentication is temporarily unavailable",
                           headers={"Retry-After": "2"}, audit={"reason": "no_database_assertion"})
        return review_engine

    def _refused(exc: S.OwnerPathRefused, action: str) -> ApiError:
        if exc.kind == "forbidden":
            # no link in force, no verified session — or no such building: one answer
            return ApiError(403, "forbidden", "These records are available to the verified owner of the building only",
                            audit={"reason": "condition_owner_path_refused_by_database", "action": action})
        code = {"invalid": "invalid_input", "conflict": "conflict", "not_found": "not_found", "unsupported": "not_supported"}[exc.kind]
        return ApiError(_REFUSAL_STATUS[exc.kind], code, exc.message)

    def _attest(p: Principal, request: Request, wsp_id: str, token: Optional[str], *, required: bool) -> Optional[dict]:
        """Verify the Weespas ownership attestation and record / renew the link. Without one: None (reads rely on a
        link already in force) — or 403 when the route needs it."""
        action = "condition.owner_link.attest"
        if not token:
            if required:
                raise ApiError(403, "forbidden", "This action needs a Weespas ownership attestation: use the Weespas property owner area",
                               audit={"reason": "condition_attestation_missing", "action": action})
            return None
        eng = _owner_engine(p)
        try:
            att = AT.verify(token, public_key=settings.jwt_public_key, algorithm=settings.jwt_algorithm, subject=p.subject, wsp_id=wsp_id)
        except AT.AttestationRefused as exc:
            raise ApiError(403, "forbidden", "The ownership attestation is not valid for this session and building",
                           audit={"reason": exc.reason, "action": action}) from None
        with reading() as cur:
            _a, verdict = _building(cur, wsp_id)
        _require_eligible(verdict)
        try:
            link = S.owner_attest(eng, p.db_assertion, wsp_id=wsp_id, property_ref=att.property_ref, attestation_sha256=att.sha256,
                                  valid_seconds=cfg["owner_link_s"], allow_development=not settings.production, request_id=rid(request))
        except S.OwnerPathRefused as exc:
            raise _refused(exc, action) from None
        if link.get("renewed"):
            audit.emit("condition.owner_link", action=action, wsp_id=wsp_id, outcome="attested", **audit_fields(request))
        return link

    def _owner_read(p: Principal, request: Request, wsp_id: str, section: str) -> dict:
        eng = _owner_engine(p)
        try:
            doc = S.read_owner(eng, p.db_assertion, wsp_id=wsp_id, section=section, reason=OWNER_READ_REASON, request_id=rid(request))
        except S.OwnerPathRefused as exc:
            raise _refused(exc, f"condition.{section}.read_owner") from None
        audit.emit("condition.owner_read", action=f"condition.{section}.read_owner", wsp_id=wsp_id, **audit_fields(request))
        return doc

    def _bim_view(doc: dict) -> dict:
        data = doc["data"] or {}
        products = []
        for b in data.get("products") or []:
            raw = b.pop("provenance", None)
            prov = S.shape_provenance(raw) if b["status"] == "accepted" else None
            products.append({**b, "provenance": prov,
                             "provenance_state": None if prov is None else prov["state"],
                             "original_retained": b["status"] in ("accepted", "quarantined", "withdrawn"),
                             "published": bool(b.get("current"))})
        current = next((b for b in products if b.get("current")), None)
        return {"contract": V.BIM_CONTRACT, "current_product_uid": data.get("current_product_uid"), "current": current,
                "products": products,
                "access": "owner-controlled (C3): the verified owner only; there is no public BIM product",
                "tiles": None if current is None else {
                    "tileset": None, "files": sorted((current.get("product_files") or {}))},
                "note": "a rejected or quarantined file never becomes a product; the previous accepted product stays "
                        "current until a new one validates"}

    # ---- vocabulary and profile ---------------------------------------------------------------------------------------
    @app.get("/v1/condition/vocabulary", tags=["condition"], responses=responses,
             summary="The controlled vocabulary of building condition attributes, the precedence rule and what a record is not")
    def condition_vocabulary(p: Principal = Depends(authenticate)):
        with reading() as cur:
            voc = S.vocabulary(cur)
        return {"contract": V.CONTRACT, "attributes": voc, "precedence": list(V.PRECEDENCE), "recency_rule": V.RECENCY_RULE,
                "evidence_states": V.EVIDENCE_STATE_LABELS, "source_categories": V.SOURCE_CATEGORIES,
                "submission_bases": ["owner_knowledge", "document", "photograph", "professional_report_unverified"],
                "disclaimer": V.DISCLAIMER, "professional_verification": dict(V.PROFESSIONAL_VERIFICATION),
                "unknown_confidence": V.UNKNOWN_CONFIDENCE, "provenance_missing_label": V.PROVENANCE_MISSING,
                "note": "every attribute is a fact or an observation with its unit — never an engineering conclusion"}

    @app.get("/v1/condition/bim/profile", tags=["condition"], responses=responses,
             summary="The supported IFC profile: what is accepted, what is rejected or quarantined, and why")
    def bim_profile(p: Principal = Depends(authenticate)):
        from PE.twin import bim
        return {"contract": V.BIM_CONTRACT, "profile": bim.describe_profile(), "max_bytes": bim.MAX_BYTES,
                "configured": cfg["bim_root"] is not None,
                "note": "an evidence-based subset of IFC; everything outside it is rejected with a reason — nothing is "
                        "silently dropped. Compatibility beyond this profile needs an Owner decision (document 26, M12-D1)."}

    # ---- condition ----------------------------------------------------------------------------------------------------
    @app.get("/v1/assets/{wsp_id}/condition", tags=["condition"], responses=responses,
             summary="Building condition: current values with provenance, confidence, evidence state, conflicts. scope=owner: the owner's records (audited)")
    def building_condition(wsp_id: str, request: Request, p: Principal = Depends(authenticate),
                           scope: Literal["public", "owner"] = Query("public"),
                           x_weespas_ownership_attestation: Optional[str] = Header(None, max_length=4096)):
        with reading() as cur:
            a, verdict = _building(cur, wsp_id)
            out = _envelope(wsp_id, verdict, scope)
            out["remote_sensing"] = {"insar": {**INSAR.building_state(cur, a["asset_uid"]), "rule": V.INSAR_RULE}}
            if scope == "public":
                out["attributes"] = S.public_condition(cur, a["asset_uid"])
                out["note"] = ("public scope: measured / reference values only. Owner-controlled records are shown to the "
                               "verified owner of the building only — this answer does not say whether any exist. "
                               "An attribute that is not recorded was not observed: never 'good' or 'safe'.")
                return out
            voc = S.vocabulary(cur)
        _attest(p, request, wsp_id, x_weespas_ownership_attestation, required=False)
        doc = _owner_read(p, request, wsp_id, "condition")
        view = S.owner_condition(doc["data"], voc)
        out.update(attributes=view["attributes"], submissions=view["submissions"], audited=True,
                   note="owner scope: every assertion recorded for this building, including superseded ones. Conflicting "
                        "live values are all listed; the current value follows the precedence rule. This read was recorded.")
        out["development_data"] = bool(out["development_data"] or doc.get("development_data"))
        if out["development_data"]:
            out["development_label"], out["development_note"] = V.DEVELOPMENT_LABEL, V.DEVELOPMENT_NOTE
        return out

    @app.post("/v1/assets/{wsp_id}/condition/owner-link", tags=["condition"], responses=responses,
              summary="[ownership attestation] Record or renew the ownership link of the session's subject to the building")
    def owner_link(wsp_id: str, request: Request, p: Principal = Depends(authenticate),
                   x_weespas_ownership_attestation: Optional[str] = Header(None, max_length=4096)):
        link = _attest(p, request, wsp_id, x_weespas_ownership_attestation, required=True)
        dev = bool(link["development_data"])
        return {"contract": V.CONTRACT, "wsp_id": wsp_id, "link": {"in_force": True, "valid_until": link["valid_until"]},
                "development_data": dev, "development_label": V.DEVELOPMENT_LABEL if dev else None}

    @app.post("/v1/assets/{wsp_id}/condition/submissions", tags=["condition"], responses=responses, status_code=201,
              summary="[ownership attestation] Submit condition assertions with evidence references. Idempotent on the key.")
    async def submit_condition(wsp_id: str, request: Request, p: Principal = Depends(authenticate),
                               x_weespas_ownership_attestation: Optional[str] = Header(None, max_length=4096),
                               idempotency_key: Optional[str] = Header(None, max_length=100)):
        try:
            body = json.loads((await request.body()).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ApiError(422, "invalid_input", "The submission is not valid JSON") from None
        if isinstance(body, dict) and idempotency_key and not body.get("idempotency_key"):
            body["idempotency_key"] = idempotency_key
        try:
            document = S.clean_submission(body)
        except ValueError as exc:
            raise ApiError(422, "invalid_input", f"The submission is not valid: {exc}") from None
        if not app.state.condition_writes.allow(p.subject):
            raise ApiError(429, "rate_limited", "Too many submissions; retry later", headers={"Retry-After": "60"},
                           audit={"reason": "condition_limit"})

        def work():
            link = _attest(p, request, wsp_id, x_weespas_ownership_attestation, required=True)
            try:
                return S.submit(_owner_engine(p), p.db_assertion, wsp_id=wsp_id, document=document, request_id=rid(request)), link
            except S.OwnerPathRefused as exc:
                raise _refused(exc, "condition.submit") from None
        done, link = await run_in_threadpool(work)
        audit.emit("condition.submitted", action="condition.submit", wsp_id=wsp_id, submission_uid=done["submission_uid"],
                   replay=done["replay"], outcome="recorded", **audit_fields(request))
        dev = bool(done["development_data"])
        out = {"contract": V.CONTRACT, "wsp_id": wsp_id, "submission": done, "evidence_state": "submitted",
               "evidence_state_label": V.EVIDENCE_STATE_LABELS["submitted"], "verified": False,
               "development_data": dev, "development_label": V.DEVELOPMENT_LABEL if dev else None,
               "disclaimer": V.DISCLAIMER, "professional_verification": dict(V.PROFESSIONAL_VERIFICATION),
               "links": {"condition": f"/v1/assets/{wsp_id}/condition?scope=owner"}}
        return json_response(out, status_code=200 if done["replay"] else 201)

    # ---- BIM ----------------------------------------------------------------------------------------------------------
    def _bim_root() -> Path:
        root = cfg["bim_root"]
        if root is None or not root.is_dir():
            raise ApiError(503, "bim_unavailable", "BIM ingestion is not configured on this instance (TWIN_BIM_ROOT)")
        return root

    def _declaration(header: Optional[str]) -> dict:
        if not header:
            raise ApiError(400, "invalid_request", "A BIM-Declaration header is required (base64url of a JSON object: wsp_id, original_ref)")
        try:
            doc = json.loads(base64.urlsafe_b64decode(header + "=" * (-len(header) % 4)).decode("utf-8"))
        except (binascii.Error, ValueError, UnicodeDecodeError):
            raise ApiError(400, "invalid_request", "BIM-Declaration is not base64url of a JSON object") from None
        if not isinstance(doc, dict) or not isinstance(doc.get("wsp_id"), str) or not isinstance(doc.get("original_ref"), str):
            raise ApiError(400, "invalid_request", "BIM-Declaration names wsp_id and original_ref")
        return doc

    def _position_reasons(asset_uid: str, facts: dict) -> list[dict]:
        """The identity reference of a BIM file is WHERE it is: the model must stand on the registered footprint."""
        box = facts.get("footprint_lonlat_bbox")
        if not (isinstance(box, (list, tuple)) and len(box) == 4):
            return [{"code": "bim.identity_position_unknown", "message": "The position of the model could not be determined, so it cannot be tied to this building."}]
        lon, lat = (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0
        with reading() as cur:
            cur.execute("""SELECT ST_Distance(v.geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography)
                             FROM asset_geometry_version v WHERE v.asset_uid = %s AND v.superseded_at IS NULL""", (lon, lat, asset_uid))
            row = cur.fetchone()
        if row is None or row[0] is None:
            return [{"code": "bim.identity_no_registered_footprint", "message": "This building has no registered footprint to check the model against."}]
        if float(row[0]) > POSITION_TOLERANCE_M:
            return [{"code": "bim.identity_position_mismatch",
                     "message": f"The model is georeferenced {float(row[0]):.0f} m from the registered footprint of this building "
                                f"(tolerance {POSITION_TOLERANCE_M:.0f} m). Check IfcMapConversion / IfcProjectedCRS or IfcSite RefLatitude / "
                                "RefLongitude, and that the file is for this building."}]
        return []

    def _ingest(p: Principal, request: Request, declaration: dict, content: bytes, declared_sha: Optional[str]) -> dict:
        from PE.twin import bim
        root = _bim_root()
        wsp_id = declaration["wsp_id"]
        _attest(p, request, wsp_id, request.headers.get(AT.HEADER), required=True)
        with reading() as cur:
            a, _verdict = _building(cur, wsp_id)
        validation = bim.validate(content, declared_sha256=declared_sha, filename=declaration.get("filename"), max_bytes=bim.MAX_BYTES)
        status, reasons = validation.status, list(validation.reasons)
        # what an author typed (names, the authoring system, the header description) is never recorded or returned
        facts = {k: v for k, v in (validation.facts or {}).items() if k not in _PRIVATE_FACTS}
        profile = bim.describe_profile()
        converter = profile.get("converter") or {}
        product_uid, product, out_dir = str(uuid.uuid4()), None, None
        if status == "accepted":
            reasons = _position_reasons(a["asset_uid"], facts)
            if reasons:
                status = "rejected"
        if status == "accepted":
            out_dir = root / product_uid
            try:
                product = bim.convert(validation, out_dir, product_id=product_uid)
            except Exception as exc:                                   # the converter or the validator refused the output
                shutil.rmtree(out_dir, ignore_errors=True)
                logger.warning("twin.api.bim_conversion_failed request_id=%s kind=%s", rid(request), type(exc).__name__)
                status, product, out_dir = "rejected", None, None
                reasons = [{"code": "bim.conversion_failed",
                            "message": "The file passed the profile checks but its 3D Tiles output did not validate, so nothing was published. "
                                       "Simplify the geometry to the supported profile and submit again."}]
        document = {"product_uid": product_uid, "status": status, "reasons": reasons, "ifc_sha256": validation.sha256,
                    "ifc_bytes": validation.bytes, "profile": bim.PROFILE_ID, "converter": converter.get("name", "PE.twin.bim"),
                    "converter_version": str(converter.get("version", "unknown")), "facts": facts,
                    "original_ref": declaration["original_ref"] if status != "rejected" else "not_retained"}
        if product is not None:
            document.update(product_manifest_sha256=product.manifest_sha256, product_files=product.files,
                            limitations=list(product.manifest.get("limitations") or []))
        try:
            done = S.bim_record(_owner_engine(p), p.db_assertion, wsp_id=wsp_id, document=document, request_id=rid(request))
        except Exception as exc:
            if out_dir is not None:
                shutil.rmtree(out_dir, ignore_errors=True)             # never an unrecorded product on disk
            if isinstance(exc, S.OwnerPathRefused):
                raise _refused(exc, "bim.record") from None
            raise
        if done["replay"] and out_dir is not None:
            shutil.rmtree(out_dir, ignore_errors=True)                 # the recorded product stays; this copy is not needed
        return {"contract": V.BIM_CONTRACT, "wsp_id": wsp_id, "product_uid": done["product_uid"], "status": done["status"],
                "replay": done["replay"], "reasons": reasons, "ifc_sha256": validation.sha256, "ifc_bytes": validation.bytes,
                "profile": bim.PROFILE_ID, "facts": facts, "published": done["status"] == "accepted",
                "original_retained": status != "rejected", "provenance_uid": done.get("provenance_uid"),
                "development_data": bool(done["development_data"]),
                "development_label": V.DEVELOPMENT_LABEL if done["development_data"] else None,
                "limitations": document.get("limitations", []), "disclaimer": V.DISCLAIMER}

    @app.post(BIM_PATH, tags=["condition"], responses=responses, status_code=201,
              summary="[ownership attestation] Submit an IFC file for a building: validated, converted to OGC 3D Tiles and recorded — or rejected / quarantined")
    async def submit_bim(request: Request, p: Principal = Depends(authenticate),
                         bim_declaration: Optional[str] = Header(None, max_length=_DECLARATION_HEADER_MAX),
                         content_sha256: Optional[str] = Header(None, max_length=128)):
        declaration = _declaration(bim_declaration)
        if not app.state.condition_writes.allow(p.subject):
            raise ApiError(429, "rate_limited", "Too many submissions; retry later", headers={"Retry-After": "60"},
                           audit={"reason": "bim_limit"})
        content = await request.body()                       # bounded by the body limit of this path
        out = await run_in_threadpool(_ingest, p, request, declaration, content, (content_sha256 or "").strip().lower() or None)
        audit.emit("bim.submitted", action="bim.submit", wsp_id=out["wsp_id"], outcome=out["status"], replay=out["replay"],
                   **audit_fields(request))
        if out["status"] != "accepted":
            raise ApiError(422, f"bim_{out['status']}", "The file was not accepted and nothing from it was published; see details.bim.reasons",
                           details={"bim": json.loads(json.dumps(out, default=str))})
        return json_response(out, status_code=200 if out["replay"] else 201)

    @app.get("/v1/assets/{wsp_id}/bim", tags=["condition"], responses=responses,
             summary="[owner link] Every IFC submission of the building and its current BIM product, with provenance (audited)")
    def building_bim(wsp_id: str, request: Request, p: Principal = Depends(authenticate),
                     x_weespas_ownership_attestation: Optional[str] = Header(None, max_length=4096)):
        with reading() as cur:
            _a, verdict = _building(cur, wsp_id)
        _attest(p, request, wsp_id, x_weespas_ownership_attestation, required=False)
        doc = _owner_read(p, request, wsp_id, "bim")
        out = {**_envelope(wsp_id, verdict, "owner"), **_bim_view(doc), "audited": True, "configured": cfg["bim_root"] is not None}
        if out.get("tiles"):
            out["tiles"]["tileset"] = f"/v1/assets/{wsp_id}/bim/tiles/tileset.json"
        return out

    @app.post("/v1/assets/{wsp_id}/bim/{product_uid}/withdrawal", tags=["condition"], responses=responses,
              summary="[ownership attestation] Withdraw the current BIM product of the building (history is kept)")
    def withdraw_bim(wsp_id: str, product_uid: str, request: Request, p: Principal = Depends(authenticate),
                     x_weespas_ownership_attestation: Optional[str] = Header(None, max_length=4096),
                     x_access_reason: Optional[str] = Header(None, max_length=300)):
        try:
            product_uid = str(uuid.UUID(product_uid))
        except ValueError:
            raise ApiError(422, "invalid_input", "product_uid is not an identifier of this API") from None
        _attest(p, request, wsp_id, x_weespas_ownership_attestation, required=True)
        try:
            done = S.bim_withdraw(_owner_engine(p), p.db_assertion, wsp_id=wsp_id, product_uid=product_uid,
                                  reason=(x_access_reason or "withdrawn by the owner").strip(), request_id=rid(request))
        except S.OwnerPathRefused as exc:
            raise _refused(exc, "bim.withdraw") from None
        audit.emit("bim.withdrawn", action="bim.withdraw", wsp_id=wsp_id, outcome="withdrawn", **audit_fields(request))
        return {"contract": V.BIM_CONTRACT, "wsp_id": wsp_id, **done,
                "note": "the product is no longer displayed; its record and provenance are kept as history"}

    @app.get("/v1/assets/{wsp_id}/bim/tiles/{name}", tags=["condition"], responses=responses,
             summary="[owner link] A file of the current accepted BIM product (tileset.json, shell.glb, interior.glb) — audited")
    def bim_tile(wsp_id: str, name: str, request: Request, p: Principal = Depends(authenticate)):
        root = _bim_root()
        if not discovery_rule._CANONICAL_BUILDING.match(wsp_id or ""):
            raise ApiError(422, "invalid_input", "wsp_id is not the permanent identifier of a building (wsp:building:<ULID>)")
        doc = _owner_read(p, request, wsp_id, "bim_tiles")
        cur = doc["data"]
        files = (cur or {}).get("product_files") or {}
        suffix = Path(name).suffix
        if cur is None or name not in files or suffix not in _TILE_MEDIA or "/" in name or name.startswith("."):
            raise ApiError(404, "not_found", "The building has no such BIM product file")
        path = root / cur["storage_key"] / name
        try:
            data = path.read_bytes()
        except OSError:
            raise ApiError(503, "bim_product_unavailable", "The BIM product is recorded but its files are not available on this instance") from None
        if hashlib.sha256(data).hexdigest() != (files[name] or {}).get("sha256"):
            logger.error("twin.api.bim_file_mismatch request_id=%s", rid(request))
            raise ApiError(503, "bim_product_unavailable", "The BIM product file does not match its recorded checksum; it is not served")
        return Response(content=data, media_type=_TILE_MEDIA[suffix],
                        headers={"X-PE-Development-Data": "true" if cur.get("development_data") else "false",
                                 "X-PE-BIM-Product": cur["product_uid"]})
