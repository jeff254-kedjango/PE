"""M12 — building condition and BIM of a property, for its OWNER (the Weespas side of twin/api/condition.py).

    GET  /properties/{property_id}/condition                    the owner's condition records of the linked building:
                                                                current values, provenance, evidence state, conflicts,
                                                                history, and the vocabulary the form is built from
    POST /properties/{property_id}/condition/assertions         submit condition assertions (+ optional evidence files)
    POST /properties/{property_id}/condition/owner-link         renew the owner's link at the twin (before opening the
                                                                Twin workbench on this building)
    GET  /properties/{property_id}/bim                          every IFC submission and the current BIM product
    GET  /properties/{property_id}/bim/profile                  the supported IFC profile
    POST /properties/{property_id}/bim                          upload an IFC file: validated and converted by the twin
    POST /properties/{property_id}/bim/{product_uid}/withdrawal withdraw the current BIM product

WHO. The listing's OWNING AGENT only — the existing rule of the property documents and the building identity
(services/auth_service.verify_property_owner_only: no admin / staff bypass; 404 unknown listing, 403 anyone else; the
refusal is recorded in the document access log). WHICH BUILDING. The one the listing is LINKED to
(listing_building_identity, status linked — services/building_reference_service.established_wsp_id); a listing that is
not linked has no condition records and nothing is guessed. Weespas then signs a short-lived ownership attestation
for the twin (services/twin_condition_client.py); the twin validates the building identity for its environment and is
the ONLY store of condition assertions and BIM products.

FILES. Evidence files and the original IFC file stay in the Weespas PRIVATE document store (the existing directory
of the property documents — never under /uploads, file mode 0600); the twin receives hashes and an opaque reference.
  * evidence: an ordinary private property document (kind `other`, visibility `private`) through the existing
    service — the same type, size and count rules, the same row security and history;
  * the IFC original: a private property document (kind `building_plan`, visibility `private`) whose file is stored
    under a `.ifc` key. The generic document download serves only pdf / png / jpg / webp keys, so the raw BIM is not
    downloadable through ANY existing route, whatever visibility is later chosen for the row;
  * a QUARANTINED upload (not IFC text, checksum mismatch, limits exceeded) is kept isolated under
    `quarantine/` in the private directory, without a document row, and is never processed or served;
  * a REJECTED upload (outside the supported profile) is not kept.

MALWARE SCANNING. Every evidence file and every IFC upload is scanned in the private directory BEFORE it is recorded
or sent on, through the ONE scanning boundary of the platform (shopfloor/scanner.py — WP-C12's adapter; clamd in
production, the EICAR-only test engine in development): `clean` proceeds; `infected` is refused (evidence) or
quarantined (IFC) and never reaches the twin; `error` — no engine configured, not reachable — refuses the upload
(503 `scan-unavailable`). There is no bypass: a file is never accepted because scanning could not be done.

A submitted assertion is not a professional certification, a regulatory determination or a safety guarantee: every
answer carries the twin's disclaimer, evidence state and — on the development tap — the "Development data" label.
"""
from __future__ import annotations

import hashlib
import json
import os
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Path as PathParam, Response, UploadFile, status
from sqlalchemy.orm import Session

from PE.weespas.core.config import settings
from PE.weespas.core.database import get_db
from PE.weespas.models.property_document import EVENT_UPLOADED, KIND_BUILDING_PLAN, KIND_OTHER, PropertyDocument
from PE.weespas.models.property_document_security import ACTION_OWNER_VIEW, ACTION_UPLOAD, OUTCOME_ALLOWED
from PE.weespas.models.user import User
from PE.weespas.routers.property_documents import _clean_filename, _owned_property
from PE.weespas.services import building_reference_service
from PE.weespas.services import property_document_service as documents
from PE.weespas.services import twin_condition_client as twin
from PE.weespas.services import twin_identity_client as tic
from PE.weespas.services.auth_service import current_sid, require_agent
from PE.weespas.shopfloor import scanner

router = APIRouter()

IFC_MAX_BYTES = 32 * 1024 * 1024          # the twin's own limit (PE.twin.bim.MAX_BYTES); the twin enforces it again
IFC_MIME = "application/x-step"
MAX_EVIDENCE_FILES = 5
VISIBILITY_PRIVATE = "private"
_CHUNK = 1024 * 1024
NOT_LINKED = {
    "code": "building_not_linked",
    "message": "This property is not linked to a building identity yet, so no condition record or BIM model can be "
               "attached to it. Nothing is guessed: the link is made by the building registry.",
}


def _scan_refusal(result: scanner.ScanResult) -> Optional[HTTPException]:
    """None for a clean file; otherwise why the upload is refused (never the file's content)."""
    if result.verdict == scanner.CLEAN:
        return None
    if result.verdict == scanner.INFECTED:
        return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, headers={"Cache-Control": "no-store"}, detail={
            "code": "malware_detected", "message": "The malware scanner flagged this file, so it was not accepted. "
                                                   "Check the file on your device and upload a clean copy."})
    return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, headers={"Cache-Control": "no-store"}, detail={
        "code": "scan-unavailable", "message": "Files cannot be accepted right now because the malware scanner is not "
                                               "available. Nothing was stored; try again later."})


def _http(exc: twin.TwinConditionError) -> HTTPException:
    detail = {"code": exc.code, "message": exc.message}
    if exc.details:
        detail["details"] = exc.details
    return HTTPException(status_code=exc.status, detail=detail, headers={"Cache-Control": "no-store"})


def _owned_building(db: Session, property_id: str, user: User, action: str):
    """(listing, wsp_id | None, link status) for the listing's OWNER — or the existing refusals."""
    prop = _owned_property(db, property_id, user, action)
    row = building_reference_service.identity_row(db, property_id)
    wsp_id = building_reference_service.established_wsp_id(row)
    state = row.status if row is not None else building_reference_service.RESOLUTION_UNCHECKED
    return prop, wsp_id, state


def _session(user: User) -> tuple[str, Optional[str], int]:
    return str(user.id), current_sid(user), int(user.auth_epoch or 0)


def _tap(payload: dict) -> dict:
    """THE TWO-TAP RULE at this service: a production Weespas shows only what a production twin recorded for a genuine
    identity — a development answer is refused here whatever the twin said."""
    if tic.production():
        building = payload.get("building") if isinstance(payload, dict) else None
        if payload.get("development_data") or (isinstance(building, dict) and building.get("environment") != "production"):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, headers={"Cache-Control": "no-store"}, detail={
                "code": "development_data_refused",
                "message": "The building registry answered with development data; it is not shown in production."})
    return payload


def _require_linked(wsp_id: Optional[str], state: str) -> str:
    if not wsp_id:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={**NOT_LINKED, "link_status": state},
                            headers={"Cache-Control": "no-store"})
    return wsp_id


# ===================== condition =====================

@router.get("/properties/{property_id}/condition", summary="Building condition records of a property (owner only)",
            tags=["Property condition"])
def get_condition(response: Response, property_id: str = PathParam(..., description="Property UUID"),
                  current_user: User = Depends(require_agent), db: Session = Depends(get_db)):
    prop, wsp_id, state = _owned_building(db, property_id, current_user, ACTION_OWNER_VIEW)
    response.headers["Cache-Control"] = "no-store"
    if not wsp_id:
        return {"property_id": prop.id, "linked": False, "link_status": state, "not_linked": NOT_LINKED,
                "configured": twin.configured()}
    try:
        payload = _tap(twin.condition(*_session(current_user), wsp_id, prop.id))
    except twin.TwinConditionError as exc:
        raise _http(exc)
    documents.record_access(db, ACTION_OWNER_VIEW, OUTCOME_ALLOWED, property_id=prop.id, detail="condition_read")
    db.commit()
    return {"property_id": prop.id, "linked": True, "link_status": state, "configured": True, **payload}


@router.post("/properties/{property_id}/condition/owner-link", summary="Renew the owner's link at the building registry (owner only)",
             tags=["Property condition"])
def renew_owner_link(response: Response, property_id: str = PathParam(..., description="Property UUID"),
                     current_user: User = Depends(require_agent), db: Session = Depends(get_db)):
    prop, wsp_id, state = _owned_building(db, property_id, current_user, ACTION_OWNER_VIEW)
    response.headers["Cache-Control"] = "no-store"
    wsp_id = _require_linked(wsp_id, state)
    try:
        payload = _tap(twin.owner_link(*_session(current_user), wsp_id, prop.id))
    except twin.TwinConditionError as exc:
        raise _http(exc)
    return {"property_id": prop.id, **payload}


def _store_evidence(db: Session, prop, user: User, files: list[UploadFile]) -> tuple[list[dict], list[str]]:
    """Each file as a private property document (or the one already held with the same bytes). Returns the evidence
    references for the twin and the storage keys written by THIS request (removed again if it fails)."""
    refs, written = [], []
    now = documents._now()
    try:
        for f in files:
            mime = f.content_type
            if mime not in documents.ALLOWED_TYPES:
                raise HTTPException(status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                                    detail="Unsupported evidence file type. Allowed: PDF, PNG, JPEG, WebP.")
            try:
                key, size, sha256, head = documents.store_stream(f.file, mime, settings.property_document_max_bytes)
            except documents.DocumentTooLarge:
                raise HTTPException(status_code=413, detail=f"An evidence file exceeds "
                                    f"{max(1, settings.property_document_max_bytes // (1024 * 1024))} MB.") from None
            written.append(key)
            if not documents.matches_declared_type(mime, head):
                raise HTTPException(status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                                    detail="An evidence file is not a valid document of the type it was sent as.")
            refused = _scan_refusal(scanner.scan(documents.private_document_dir() / key))
            if refused is not None:
                raise refused
            held = (db.query(PropertyDocument)
                    .filter(PropertyDocument.property_id == prop.id, PropertyDocument.sha256 == sha256,
                            PropertyDocument.deleted_at.is_(None)).first())
            if held is not None:
                documents.delete_stored_file(key)          # the same bytes are already on file: one document, one reference
                written.remove(key)
                doc = held
            else:
                count = (db.query(PropertyDocument)
                         .filter(PropertyDocument.property_id == prop.id, PropertyDocument.deleted_at.is_(None)).count())
                if count >= settings.property_document_max_per_listing:
                    raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={
                        "code": "document_limit_reached",
                        "message": f"A listing can hold at most {settings.property_document_max_per_listing} documents. "
                                   "Delete one before adding evidence."})
                doc = PropertyDocument(property_id=prop.id, kind=KIND_OTHER, title="Building condition evidence",
                                       original_filename=_clean_filename(f.filename), mime_type=mime, file_size=size,
                                       sha256=sha256, storage_key=key, visibility=VISIBILITY_PRIVATE,
                                       uploaded_by_user_id=user.id, uploaded_at=now)
                db.add(doc)
                db.flush()
                documents.record_event(db, doc, event_type=EVENT_UPLOADED, listing_active=prop.is_active is True,
                                       effective_at=now, actor_user_id=user.id, acknowledged=True)
                documents.record_access(db, ACTION_UPLOAD, OUTCOME_ALLOWED, property_id=prop.id, document_id=doc.id,
                                        detail="condition_evidence_private")
            refs.append({"ref": f"weespas:property_document:{doc.id}", "sha256": doc.sha256, "bytes": int(doc.file_size),
                         "media_type": doc.mime_type, "kind": "condition_evidence"})
        return refs, written
    except BaseException:
        db.rollback()
        for key in written:
            documents.delete_stored_file(key)
        raise


@router.post("/properties/{property_id}/condition/assertions", status_code=status.HTTP_201_CREATED,
             summary="Submit building condition assertions with evidence (owner only)", tags=["Property condition"])
def submit_assertions(response: Response, property_id: str = PathParam(..., description="Property UUID"),
                      payload: str = Form(..., description="JSON: {basis, statement?, idempotency_key?, assertions: [{attribute, value, unit, …}]}"),
                      files: list[UploadFile] = File(default=[], description="Evidence: PDF, PNG, JPEG or WebP (at most 5)"),
                      current_user: User = Depends(require_agent), db: Session = Depends(get_db)):
    """Record what the owner states about the building, as assertions with their evidence and provenance. Earlier
    assertions are kept; a different live value is shown as a conflict. **Not a professional certification.**"""
    prop, wsp_id, state = _owned_building(db, property_id, current_user, ACTION_UPLOAD)
    response.headers["Cache-Control"] = "no-store"
    wsp_id = _require_linked(wsp_id, state)
    try:
        body = json.loads(payload)
    except ValueError:
        raise HTTPException(status_code=422, detail="payload is not valid JSON") from None
    if not isinstance(body, dict) or not isinstance(body.get("assertions"), list) or not body["assertions"]:
        raise HTTPException(status_code=422, detail="payload names at least one assertion")
    files = [f for f in (files or []) if f is not None and (f.filename or "").strip()]
    if len(files) > MAX_EVIDENCE_FILES:
        raise HTTPException(status_code=422, detail=f"At most {MAX_EVIDENCE_FILES} evidence files per submission")
    evidence, written = _store_evidence(db, prop, current_user, files)
    document = {"basis": body.get("basis"), "statement": body.get("statement"), "assertions": body["assertions"], "evidence": evidence}
    # idempotent on the content: the same statement with the same evidence is the same submission
    document["idempotency_key"] = body.get("idempotency_key") or "w-" + hashlib.sha256(
        json.dumps([prop.id, document], sort_keys=True, default=str).encode("utf-8")).hexdigest()[:48]
    try:
        out = _tap(twin.submit(*_session(current_user), wsp_id, prop.id, document))
        db.commit()
    except BaseException as exc:
        db.rollback()
        for key in written:
            documents.delete_stored_file(key)              # nothing was recorded: no evidence row, no file
        if isinstance(exc, twin.TwinConditionError):
            raise _http(exc) from None
        raise
    if out.get("submission", {}).get("replay"):
        response.status_code = status.HTTP_200_OK
    return {"property_id": prop.id, **out, "evidence": evidence}


# ===================== BIM (IFC) =====================

@router.get("/properties/{property_id}/bim", summary="IFC submissions and the current BIM product of a property (owner only)",
            tags=["Property condition"])
def get_bim(response: Response, property_id: str = PathParam(..., description="Property UUID"),
            current_user: User = Depends(require_agent), db: Session = Depends(get_db)):
    prop, wsp_id, state = _owned_building(db, property_id, current_user, ACTION_OWNER_VIEW)
    response.headers["Cache-Control"] = "no-store"
    if not wsp_id:
        return {"property_id": prop.id, "linked": False, "link_status": state, "not_linked": NOT_LINKED,
                "configured": twin.configured(), "max_bytes": IFC_MAX_BYTES}
    try:
        payload = _tap(twin.bim(*_session(current_user), wsp_id, prop.id))
    except twin.TwinConditionError as exc:
        raise _http(exc)
    documents.record_access(db, ACTION_OWNER_VIEW, OUTCOME_ALLOWED, property_id=prop.id, detail="bim_read")
    db.commit()
    return {"property_id": prop.id, "linked": True, "link_status": state, "max_bytes": IFC_MAX_BYTES, **payload}


@router.get("/properties/{property_id}/bim/profile", summary="The supported IFC profile (owner only)", tags=["Property condition"])
def get_bim_profile(response: Response, property_id: str = PathParam(..., description="Property UUID"),
                    current_user: User = Depends(require_agent), db: Session = Depends(get_db)):
    _owned_building(db, property_id, current_user, ACTION_OWNER_VIEW)
    response.headers["Cache-Control"] = "no-store"
    try:
        sub, sid, epoch = _session(current_user)
        return twin.bim_profile(sub, sid, epoch)
    except twin.TwinConditionError as exc:
        raise _http(exc)


def _private_file(name: str, *, quarantine: bool = False):
    root = documents._ensure_private_dir()
    if quarantine:
        root = root / "quarantine"
        root.mkdir(mode=0o700, exist_ok=True)
    return root / name


def _receive_ifc(source) -> tuple[str, bytes, str]:
    """Stream the upload into the private directory (mode 0600), bounded AS IT WRITES. (storage key, content, sha256)."""
    key = f"{uuid.uuid4().hex}.ifc"
    dest = _private_file(key)
    digest, written, parts = hashlib.sha256(), 0, []
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as out:
            while True:
                chunk = source.read(_CHUNK)
                if not chunk:
                    break
                written += len(chunk)
                if written > IFC_MAX_BYTES:
                    raise documents.DocumentTooLarge()
                digest.update(chunk)
                out.write(chunk)
                parts.append(chunk)
        return key, b"".join(parts), digest.hexdigest()
    except BaseException:
        dest.unlink(missing_ok=True)
        raise


@router.post("/properties/{property_id}/bim", status_code=status.HTTP_201_CREATED,
             summary="Upload an IFC (BIM) file for the building of a property (owner only)", tags=["Property condition"])
def upload_bim(response: Response, property_id: str = PathParam(..., description="Property UUID"),
               file: UploadFile = File(..., description="An IFC file (ISO 10303-21 text, .ifc)"),
               current_user: User = Depends(require_agent), db: Session = Depends(get_db)):
    """The file is validated by the building registry BEFORE anything is processed. Accepted: converted to 3D Tiles,
    recorded with provenance, shown to the owner only. Rejected (outside the supported profile): not kept, with the
    reasons. Quarantined (not what it claims to be): kept isolated, never processed. Answers 201 accepted, 200 the same
    file was already the current model, 422 rejected / quarantined with `reasons`."""
    prop, wsp_id, state = _owned_building(db, property_id, current_user, ACTION_UPLOAD)
    response.headers["Cache-Control"] = "no-store"
    wsp_id = _require_linked(wsp_id, state)
    if not twin.configured():
        raise _http(twin.TwinConditionError(503, "twin-not-configured", "Building condition records are not available on this deployment yet"))
    filename = _clean_filename(file.filename)
    if not (filename or "").lower().endswith(".ifc"):
        raise HTTPException(status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                            detail="Upload an IFC file (.ifc, ISO 10303-21 text). ifcZIP and ifcXML are not supported.")
    try:
        key, content, sha256 = _receive_ifc(file.file)
    except documents.DocumentTooLarge:
        raise HTTPException(status_code=413, detail=f"The IFC file exceeds {IFC_MAX_BYTES // (1024 * 1024)} MB.") from None
    path = _private_file(key)
    scanned = scanner.scan(path)
    if scanned.verdict == scanner.INFECTED:
        # held isolated, never sent to the twin, never processed; no document row
        os.replace(path, _private_file(f"{sha256}.bin", quarantine=True))
        documents.record_access(db, ACTION_UPLOAD, "refused", property_id=prop.id, detail="bim_quarantined_malware")
        db.commit()
        response.status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
        return {"property_id": prop.id, "wsp_id": wsp_id, "status": "quarantined", "replay": False, "published": False,
                "original_retained": True, "ifc_sha256": sha256, "ifc_bytes": len(content),
                "reasons": [{"code": "bim.malware_detected",
                             "message": "The malware scanner flagged this file. It was set aside and not processed. "
                                        "Export the model again from the authoring tool and upload a clean file."}]}
    refused = _scan_refusal(scanned)
    if refused is not None:
        path.unlink(missing_ok=True)
        raise refused
    doc_id = str(uuid.uuid4())
    try:
        code, out = twin.submit_bim(*_session(current_user), wsp_id, prop.id, content=content, sha256=sha256,
                                    original_ref=f"weespas:property_document:{doc_id}", filename=filename)
        out = _tap(out) if code != 422 else out
    except BaseException as exc:
        path.unlink(missing_ok=True)
        if isinstance(exc, twin.TwinConditionError):
            raise _http(exc) from None
        raise
    outcome = out.get("status")
    if outcome == "quarantined":
        os.replace(path, _private_file(f"{sha256}.bin", quarantine=True))       # isolated; no document row; never served
        documents.record_access(db, ACTION_UPLOAD, "refused", property_id=prop.id, detail="bim_quarantined")
        db.commit()
    elif outcome != "accepted" or out.get("replay"):
        path.unlink(missing_ok=True)                                            # rejected, or already the current model
        if outcome != "accepted":
            documents.record_access(db, ACTION_UPLOAD, "refused", property_id=prop.id, detail="bim_rejected")
            db.commit()
    else:
        now = documents._now()
        try:
            doc = PropertyDocument(id=doc_id, property_id=prop.id, kind=KIND_BUILDING_PLAN, title="BIM model (IFC)",
                                   original_filename=filename, mime_type=IFC_MIME, file_size=len(content), sha256=sha256,
                                   storage_key=key, visibility=VISIBILITY_PRIVATE, uploaded_by_user_id=current_user.id,
                                   uploaded_at=now)
            db.add(doc)
            db.flush()
            documents.record_event(db, doc, event_type=EVENT_UPLOADED, listing_active=prop.is_active is True,
                                   effective_at=now, actor_user_id=current_user.id, acknowledged=True)
            documents.record_access(db, ACTION_UPLOAD, OUTCOME_ALLOWED, property_id=prop.id, document_id=doc.id,
                                    detail="bim_original_private")
            db.commit()
        except BaseException:
            # the original could not be put on file: the product must not stay published without its source
            db.rollback()
            path.unlink(missing_ok=True)
            try:
                twin.withdraw_bim(*_session(current_user), wsp_id, prop.id, out["product_uid"],
                                  "the original file could not be stored")
            except twin.TwinConditionError:
                pass
            raise
    body = {"property_id": prop.id, **out}
    if outcome != "accepted":
        response.status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    elif out.get("replay"):
        response.status_code = status.HTTP_200_OK
    return body


@router.post("/properties/{property_id}/bim/{product_uid}/withdrawal", summary="Withdraw the current BIM product (owner only)",
             tags=["Property condition"])
def withdraw_bim(response: Response, property_id: str = PathParam(..., description="Property UUID"),
                 product_uid: str = PathParam(..., description="The product to withdraw"),
                 reason: Optional[str] = Form(None), current_user: User = Depends(require_agent), db: Session = Depends(get_db)):
    prop, wsp_id, state = _owned_building(db, property_id, current_user, ACTION_UPLOAD)
    response.headers["Cache-Control"] = "no-store"
    wsp_id = _require_linked(wsp_id, state)
    try:
        out = twin.withdraw_bim(*_session(current_user), wsp_id, prop.id, product_uid, (reason or "withdrawn by the owner").strip())
    except twin.TwinConditionError as exc:
        raise _http(exc)
    documents.record_access(db, ACTION_UPLOAD, OUTCOME_ALLOWED, property_id=prop.id, detail="bim_withdrawn")
    db.commit()
    return {"property_id": prop.id, **out}
