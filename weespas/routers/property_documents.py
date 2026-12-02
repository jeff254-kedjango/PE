"""Property documents — floor plans and other building documents of a listing.

The listing's owning agent uploads documents and controls who can open each one: `public`,
`private`, or `interested` (eligible interested users only). The policy lives in
services/property_document_service.py; this module is the HTTP surface.

  * Owner routes (upload, detail, change visibility, delete, the consequence texts) are
    owner-only exactly like GET /properties/{id}/building-identity: `require_agent` +
    `verify_property_owner_only` — 404 for an unknown listing, 403 for anyone who is not the
    owning agent. There is deliberately NO admin / staff bypass.
  * The list and the download take optional authentication and apply ONE rule
    (property_document_service.can_access). A caller who may not have a document gets the same
    404 "Document not found" as for a document that does not exist — whether it is private,
    interested-only, deleted, on a withdrawn listing or was never there. Never a 403.
  * Nothing is stored or changed until the owner has been shown what a choice means and has
    acknowledged it: a visibility write without `visibility` or without `acknowledged: true` is
    answered 409 `confirmation_required` with the three choices and their consequences.
  * Files are stored outside the public /uploads mount and leave only through the download route.

No error message, log line or non-owner response carries a file name, a title, a storage path or
the uploader's identity.
"""
import logging
from typing import Optional

from fastapi import (
    APIRouter, Depends, File, Form, HTTPException, Path as PathParam, Query, Response, UploadFile,
    status,
)
from fastapi.responses import FileResponse
from pydantic import BaseModel, StrictBool
from sqlalchemy.orm import Session

from PE.weespas.core.config import settings
from PE.weespas.core.database import get_db
from PE.weespas.models.property import Property
from PE.weespas.models.property_document import (
    DEFAULT_VISIBILITY, DELETION_OWNER_REQUEST, EVENT_DELETED, EVENT_UPLOADED,
    EVENT_VISIBILITY_CHANGED, KIND_FLOOR_PLAN, VALID_KINDS, VALID_VISIBILITIES,
    VISIBILITY_PUBLIC, PropertyDocument, PropertyDocumentEvent,
)
from PE.weespas.models.user import User
from PE.weespas.services import property_document_service as documents
from PE.weespas.services.auth_service import (
    get_current_user_optional, require_agent, verify_property_owner_only,
)

logger = logging.getLogger(__name__)

router = APIRouter()

# A private directory that is (inside) the public upload directory would publish every document:
# refuse to start rather than discover it at the first upload.
documents.check_storage_configuration()

_DOCUMENT_NOT_FOUND = "Document not found"


class VisibilityChangeRequest(BaseModel):
    """`acknowledged` must be the JSON value true: the owner confirmed the consequences shown."""
    visibility: Optional[str] = None
    acknowledged: StrictBool = False


# ===================== helpers =====================

def _document_not_found() -> HTTPException:
    """The ONE refusal of the list / download rule and of an unknown document."""
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_DOCUMENT_NOT_FOUND)


def _owned_property(db: Session, property_id: str, user: User) -> Property:
    prop = db.query(Property).filter(Property.id == property_id).first()
    if not prop:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Property not found")
    verify_property_owner_only(user, prop)
    return prop


def _owned_document(db: Session, prop: Property, document_id: str) -> PropertyDocument:
    doc = (db.query(PropertyDocument)
           .filter(PropertyDocument.id == document_id, PropertyDocument.property_id == prop.id)
           .first())
    if not doc:
        raise _document_not_found()
    return doc


def _events(db: Session, document_ids: list[str]) -> dict[str, list[PropertyDocumentEvent]]:
    """The history of several documents in one query, each in `effective_at` order."""
    by_document: dict[str, list[PropertyDocumentEvent]] = {i: [] for i in document_ids}
    if document_ids:
        rows = (db.query(PropertyDocumentEvent)
                .filter(PropertyDocumentEvent.document_id.in_(document_ids))
                .order_by(PropertyDocumentEvent.effective_at)
                .all())
        for row in rows:
            by_document[row.document_id].append(row)
    return by_document


def _iso(value) -> Optional[str]:
    value = documents._utc(value)
    return value.isoformat() if value is not None else None


def _check_visibility_value(visibility: Optional[str]) -> None:
    if visibility is not None and visibility not in VALID_VISIBILITIES:
        raise HTTPException(status_code=422,
                            detail="visibility must be one of: public, interested, private")


def _check_kind_value(kind: str) -> None:
    if kind not in VALID_KINDS:
        raise HTTPException(status_code=422,
                            detail="kind must be one of: floor_plan, building_plan, other")


def _owner_view(doc: PropertyDocument, events: list[PropertyDocumentEvent], now,
                *, with_history: bool = False) -> dict:
    """Everything the listing's owner sees about a document. Never the storage key."""
    deleted = doc.deleted_at is not None
    if deleted:
        who_can_see, consequences = None, []
        block = None
        if doc.kind == KIND_FLOOR_PLAN:
            block = documents.availability_block(doc.uploaded_at, documents.availability(doc, events, now))
    else:
        choice = documents.describe_choice(doc, doc.kind, doc.visibility, now, events=events)
        who_can_see, consequences, block = choice["who_can_see"], choice["consequences"], choice["availability"]
    view = {
        "id": doc.id,
        "property_id": doc.property_id,
        "kind": doc.kind,
        "title": doc.title,
        "original_filename": doc.original_filename,
        "mime_type": doc.mime_type,
        "file_size": doc.file_size,
        "sha256": doc.sha256,
        "visibility": doc.visibility,
        "who_can_see": who_can_see,
        "uploaded_at": _iso(doc.uploaded_at),
        "deleted": deleted,
        "deleted_at": _iso(doc.deleted_at),
        "deletion_reason": doc.deletion_reason,
        "download_available": not deleted,
        "availability": block,
        "consequences": consequences,
        "reminders": {
            "availability_warning_sent_at": _iso(doc.availability_warning_sent_at),
            "deletion_warning_sent_at": _iso(doc.deletion_warning_sent_at),
            "expectation_unmet_notified_at": _iso(doc.expectation_unmet_notified_at),
        },
    }
    if with_history:
        view["events"] = [
            {
                "event_type": e.event_type,
                "visibility": e.visibility,
                "listing_active": e.listing_active,
                "effective_at": _iso(e.effective_at),
                "acknowledged_consequences": e.acknowledged_consequences,
            }
            for e in events
        ]
    return view


def _user_view(doc: PropertyDocument) -> dict:
    """What a caller who is not the owner sees: nothing about the uploader, the file's name on
    the owner's computer, the storage, or any other document."""
    return {
        "id": doc.id,
        "kind": doc.kind,
        "title": doc.title,
        "mime_type": doc.mime_type,
        "file_size": doc.file_size,
        "access": doc.visibility,        # "public" | "interested" — the only two a non-owner can hold
    }


def _clean_filename(name: Optional[str]) -> Optional[str]:
    """The base name the upload carried, bounded to the column — kept for the owner only."""
    if not name:
        return None
    base = name.replace("\\", "/").rsplit("/", 1)[-1].strip()
    return base[:255] or None


# ===================== the consequence texts (owner only) =====================

@router.get(
    "/properties/{property_id}/documents/visibility-options",
    summary="What each sharing choice means for a new document (owner only)",
    tags=["Property documents"],
)
def new_document_visibility_options(
    response: Response,
    property_id: str = PathParam(..., description="Property UUID"),
    kind: str = Query(..., description="floor_plan | building_plan | other"),
    current_user: User = Depends(require_agent),
    db: Session = Depends(get_db),
):
    """The three choices — public, interested users only, private — each with who can open the
    document and what follows from the choice, for a document of `kind` uploaded now. Shown to
    the owner before anything is uploaded. `private` is the choice offered by default; nothing is
    applied until the owner confirms."""
    prop = _owned_property(db, property_id, current_user)
    _check_kind_value(kind)
    response.headers["Cache-Control"] = "no-store"
    return {
        "kind": kind,
        "default_visibility": DEFAULT_VISIBILITY,
        "options": documents.describe_options(None, kind, documents._now(),
                                              listing_active=prop.is_active is True),
    }


# ===================== upload (owner only) =====================

@router.post(
    "/properties/{property_id}/documents",
    status_code=status.HTTP_201_CREATED,
    summary="Upload a floor plan or another building document (owner only)",
    tags=["Property documents"],
)
def upload_document(
    response: Response,
    property_id: str = PathParam(..., description="Property UUID"),
    file: UploadFile = File(..., description="PDF, PNG, JPEG or WebP"),
    kind: str = Form(..., description="floor_plan | building_plan | other"),
    title: Optional[str] = Form(None),
    visibility: Optional[str] = Form(None, description="public | interested | private"),
    acknowledged: bool = Form(False, description="true once the owner confirmed the consequences shown"),
    current_user: User = Depends(require_agent),
    db: Session = Depends(get_db),
):
    """Upload one document to a listing. **Owner only** (no admin / staff bypass).

    The owner must choose who can open it and confirm the consequences: without `visibility`, or
    without `acknowledged=true`, nothing is stored and the answer is 409 `confirmation_required`
    with the three choices explained (`private` offered as the default)."""
    prop = _owned_property(db, property_id, current_user)
    _check_kind_value(kind)
    _check_visibility_value(visibility)
    title = (title or "").strip() or None
    if title is not None and len(title) > 160:
        raise HTTPException(status_code=422,
                            detail="title must be at most 160 characters")
    response.headers["Cache-Control"] = "no-store"

    listing_active = prop.is_active is True
    now = documents._now()
    # The confirmation contract, BEFORE any file is written.
    if visibility is None or acknowledged is not True:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=documents.confirmation_required(None, kind, visibility, now,
                                                   listing_active=listing_active),
            headers={"Cache-Control": "no-store"},
        )

    mime_type = file.content_type
    if mime_type not in documents.ALLOWED_TYPES:
        raise HTTPException(status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                            detail="Unsupported document type. Allowed: PDF, PNG, JPEG, WebP.")
    held = (db.query(PropertyDocument)
            .filter(PropertyDocument.property_id == prop.id, PropertyDocument.deleted_at.is_(None))
            .count())
    if held >= settings.property_document_max_per_listing:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={
            "code": "document_limit_reached",
            "message": f"A listing can hold at most {settings.property_document_max_per_listing} documents. "
                       "Delete one before uploading another."})

    max_bytes = settings.property_document_max_bytes
    try:
        storage_key, size, sha256, head = documents.store_stream(file.file, mime_type, max_bytes)
    except documents.DocumentTooLarge:
        raise HTTPException(status_code=413,
                            detail=f"Document exceeds {max(1, max_bytes // (1024 * 1024))} MB limit.")
    try:
        if not documents.matches_declared_type(mime_type, head):
            raise HTTPException(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                detail="The file is not a valid document of the type it was sent as. "
                       "Allowed: PDF, PNG, JPEG, WebP.")
        doc = PropertyDocument(
            property_id=prop.id, kind=kind, title=title,
            original_filename=_clean_filename(file.filename),
            mime_type=mime_type, file_size=size, sha256=sha256, storage_key=storage_key,
            visibility=visibility, uploaded_by_user_id=current_user.id, uploaded_at=now,
        )
        db.add(doc)
        db.flush()
        event = documents.record_event(
            db, doc, event_type=EVENT_UPLOADED, listing_active=listing_active, effective_at=now,
            actor_user_id=current_user.id, acknowledged=True,
        )
        db.commit()
    except BaseException:
        # Refused or failed after the file was written: leave no row and no file behind.
        db.rollback()
        documents.delete_stored_file(storage_key)
        raise
    return _owner_view(doc, [event], now, with_history=True)


# ===================== list (the access rule) =====================

@router.get(
    "/properties/{property_id}/documents",
    summary="The documents of a listing the caller may open",
    tags=["Property documents"],
)
def list_documents(
    response: Response,
    property_id: str = PathParam(..., description="Property UUID"),
    current_user: Optional[User] = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    """Only the documents the caller can open. The listing's owner sees all of theirs —
    including deleted ones (flagged, with the reason) — each with its availability and the
    current consequences of its sharing choice. Anyone else sees the public documents of an
    active listing, plus the interested-users-only ones if they are an eligible interested user;
    a private document is not mentioned at all."""
    prop = db.query(Property).filter(Property.id == property_id).first()
    if not prop:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Property not found")
    response.headers["Cache-Control"] = "no-store"
    docs = (db.query(PropertyDocument)
            .filter(PropertyDocument.property_id == prop.id)
            .order_by(PropertyDocument.uploaded_at, PropertyDocument.id)
            .all())
    if documents.is_owner(current_user, prop):
        now = documents._now()
        events = _events(db, [d.id for d in docs])
        return [_owner_view(d, events[d.id], now) for d in docs]

    interested: Optional[bool] = None       # evaluated once, and only if a document needs it
    visible = []
    for doc in docs:
        if doc.deleted_at is None and prop.is_active is True \
                and doc.visibility != VISIBILITY_PUBLIC and interested is None:
            interested = documents.is_interested(db, current_user, prop)
        if documents.can_access(db, current_user, prop, doc, interested=interested):
            visible.append(_user_view(doc))
    return visible


# ===================== one document (owner only) =====================

@router.get(
    "/properties/{property_id}/documents/{document_id}",
    summary="A document's sharing, availability and history (owner only)",
    tags=["Property documents"],
)
def get_document(
    response: Response,
    property_id: str = PathParam(..., description="Property UUID"),
    document_id: str = PathParam(..., description="Document UUID"),
    current_user: User = Depends(require_agent),
    db: Session = Depends(get_db),
):
    """The owner's full view: who can open the document, how long it has been available to users,
    its history, which reminders were sent, and whether (and why) it was deleted."""
    prop = _owned_property(db, property_id, current_user)
    doc = _owned_document(db, prop, document_id)
    response.headers["Cache-Control"] = "no-store"
    return _owner_view(doc, _events(db, [doc.id])[doc.id], documents._now(), with_history=True)


@router.get(
    "/properties/{property_id}/documents/{document_id}/file",
    summary="Download a document the caller may open",
    tags=["Property documents"],
)
def download_document(
    property_id: str = PathParam(..., description="Property UUID"),
    document_id: str = PathParam(..., description="Document UUID"),
    current_user: Optional[User] = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    """The file itself — the only way a document leaves the server. The same rule as the list;
    every refusal is the 404 of a document that does not exist."""
    prop = db.query(Property).filter(Property.id == property_id).first()
    doc = None
    if prop is not None:
        doc = (db.query(PropertyDocument)
               .filter(PropertyDocument.id == document_id, PropertyDocument.property_id == prop.id)
               .first())
    if prop is None or doc is None or not documents.can_access(db, current_user, prop, doc):
        raise _document_not_found()
    path = documents.stored_path(doc.storage_key)
    if path is None:
        logger.error("property_document.file_missing document=%s", doc.id)
        raise _document_not_found()
    return FileResponse(
        path,
        media_type=doc.mime_type,
        filename=documents.download_filename(doc),       # Content-Disposition: attachment
        headers={
            "X-Content-Type-Options": "nosniff",
            # A public document may be revalidated but not served stale after the owner changes
            # their choice; anything else is never stored by a cache.
            "Cache-Control": "no-cache" if doc.visibility == VISIBILITY_PUBLIC else "no-store",
        },
    )


# ===================== change who can open it (owner only) =====================

@router.get(
    "/properties/{property_id}/documents/{document_id}/visibility-options",
    summary="What each sharing choice means for this document now (owner only)",
    tags=["Property documents"],
)
def document_visibility_options(
    response: Response,
    property_id: str = PathParam(..., description="Property UUID"),
    document_id: str = PathParam(..., description="Document UUID"),
    current_user: User = Depends(require_agent),
    db: Session = Depends(get_db),
):
    """The three choices described for THIS document as it stands now — with its real
    availability numbers and dates."""
    prop = _owned_property(db, property_id, current_user)
    doc = _owned_document(db, prop, document_id)
    _refuse_deleted(doc)
    response.headers["Cache-Control"] = "no-store"
    return {
        "kind": doc.kind,
        "current_visibility": doc.visibility,
        "default_visibility": DEFAULT_VISIBILITY,
        "options": documents.describe_options(doc, doc.kind, documents._now(),
                                              events=_events(db, [doc.id])[doc.id]),
    }


def _refuse_deleted(doc: PropertyDocument) -> None:
    if doc.deleted_at is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={
            "code": "document_deleted",
            "message": "This document has been deleted. Its sharing can no longer be changed."})


@router.put(
    "/properties/{property_id}/documents/{document_id}/visibility",
    summary="Change who can open a document (owner only)",
    tags=["Property documents"],
)
def change_document_visibility(
    body: VisibilityChangeRequest,
    response: Response,
    property_id: str = PathParam(..., description="Property UUID"),
    document_id: str = PathParam(..., description="Document UUID"),
    current_user: User = Depends(require_agent),
    db: Session = Depends(get_db),
):
    """Set the document to `public`, `interested` or `private`. Takes effect immediately.

    Without `visibility`, or without `acknowledged: true`, nothing changes and the answer is 409
    `confirmation_required` with the three choices explained for this document. Choosing the
    value the document already has changes nothing and records nothing."""
    prop = _owned_property(db, property_id, current_user)
    doc = _owned_document(db, prop, document_id)
    _check_visibility_value(body.visibility)
    _refuse_deleted(doc)
    response.headers["Cache-Control"] = "no-store"
    now = documents._now()
    events = _events(db, [doc.id])[doc.id]
    if body.visibility is None or body.acknowledged is not True:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=documents.confirmation_required(doc, doc.kind, body.visibility, now, events=events),
            headers={"Cache-Control": "no-store"},
        )
    if body.visibility != doc.visibility:
        doc.visibility = body.visibility
        events.append(documents.record_event(
            db, doc, event_type=EVENT_VISIBILITY_CHANGED, listing_active=prop.is_active is True,
            effective_at=now, actor_user_id=current_user.id, acknowledged=True,
        ))
        db.commit()
    return _owner_view(doc, events, now, with_history=True)


# ===================== delete (owner only) =====================

@router.delete(
    "/properties/{property_id}/documents/{document_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a document (owner only)",
    tags=["Property documents"],
)
def delete_document(
    property_id: str = PathParam(..., description="Property UUID"),
    document_id: str = PathParam(..., description="Document UUID"),
    current_user: User = Depends(require_agent),
    db: Session = Depends(get_db),
):
    """Delete the file. The row stays, marked deleted with the reason, as the record of what
    happened; nobody can download the document again. Deleting an already deleted document is a
    no-op (204)."""
    prop = _owned_property(db, property_id, current_user)
    doc = _owned_document(db, prop, document_id)
    if doc.deleted_at is None:
        now = documents._now()
        documents.delete_stored_file(doc.storage_key)
        doc.deleted_at = now
        doc.deletion_reason = DELETION_OWNER_REQUEST
        doc.storage_key = None
        documents.record_event(
            db, doc, event_type=EVENT_DELETED, listing_active=prop.is_active is True,
            effective_at=now, actor_user_id=current_user.id, detail=DELETION_OWNER_REQUEST,
        )
        db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
