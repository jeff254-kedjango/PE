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

The database decides too (models/property_document_security.py). Every route binds the AUTHENTICATED
caller as the session's document principal (core/db_context.py) BEFORE it reads a document; PostgreSQL's
row-level security then returns only the rows that caller may have, and refuses writes that are not the
owner's. The application rule above is applied on top: a document reaches a caller only when BOTH
agree. Every decision — access, refusal, upload, change of sharing (with its acknowledgement), delete —
is recorded in `property_document_access_log`, in the same transaction as what it records or, for a
refusal, committed before the refusal is returned.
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

from PE.weespas.core import db_context
from PE.weespas.core.config import settings
from PE.weespas.core.database import get_db
from PE.weespas.models.property import Property
from PE.weespas.models.property_document import (
    DEFAULT_VISIBILITY, DELETION_OWNER_REQUEST, EVENT_DELETED, EVENT_UPLOADED,
    EVENT_VISIBILITY_CHANGED, KIND_FLOOR_PLAN, VALID_KINDS, VALID_VISIBILITIES,
    VISIBILITY_PUBLIC, PropertyDocument, PropertyDocumentEvent,
)
from PE.weespas.models.property_document_security import (
    ACTION_DELETE, ACTION_DOWNLOAD, ACTION_LIST, ACTION_OWNER_VIEW, ACTION_UPLOAD, ACTION_VISIBILITY_CHANGE,
    OUTCOME_ALLOWED, OUTCOME_REFUSED,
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


def _refusal(db: Session, exc: HTTPException, action: str, property_id: Optional[str],
             document_id: Optional[str] = None, code: Optional[str] = None) -> HTTPException:
    """Record a refusal (committed on its own, before the refusal is answered) and return `exc`."""
    db.rollback()                       # nothing of the refused request is kept — only its record
    documents.record_access(db, action, OUTCOME_REFUSED, property_id=property_id, document_id=document_id,
                            detail=code or f"http_{exc.status_code}")
    db.commit()
    return exc


def _owned_property(db: Session, property_id: str, user: User, action: str,
                    document_id: Optional[str] = None) -> Property:
    """The listing, if `user` is its owning agent (404 unknown listing, 403 anyone else) — with the
    caller bound as the session's document principal first."""
    db_context.bind(db, db_context.for_user(user))
    prop = db.query(Property).filter(Property.id == property_id).first()
    if not prop:
        raise _refusal(db, HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Property not found"),
                       action, property_id, document_id, "listing_not_found")
    try:
        verify_property_owner_only(user, prop)
    except HTTPException as exc:
        raise _refusal(db, exc, action, property_id, document_id, "not_listing_owner")
    return prop


def _owned_document(db: Session, prop: Property, document_id: str, action: str) -> PropertyDocument:
    doc = (db.query(PropertyDocument)
           .filter(PropertyDocument.id == document_id, PropertyDocument.property_id == prop.id)
           .first())
    if not doc:
        raise _refusal(db, _document_not_found(), action, prop.id, document_id, "document_not_found")
    return doc


def _bind_reader(db: Session, user: Optional[User], prop: Property) -> Optional[bool]:
    """Bind the caller as the document principal for reading `prop`'s documents. Returns whether the
    caller is an eligible interested user of `prop` (None for the owner, who needs no interest).

    The unlock half of "interested" lives in Redis, which the database cannot read: when the server
    finds an active unlock for THIS listing it says so in the principal (`unlocked`), and only then."""
    if user is not None and documents.is_owner(user, prop):
        db_context.bind(db, db_context.for_user(user))
        return None
    saved, revealed = documents.interest(db, user, prop)
    db_context.bind(db, db_context.for_user(user, unlocked=(prop.id,) if revealed else ()))
    return saved or revealed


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
    prop = _owned_property(db, property_id, current_user, ACTION_OWNER_VIEW)
    _check_kind_value(kind)
    response.headers["Cache-Control"] = "no-store"
    documents.record_access(db, ACTION_OWNER_VIEW, OUTCOME_ALLOWED, property_id=prop.id, detail="options_new")
    db.commit()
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
    prop = _owned_property(db, property_id, current_user, ACTION_UPLOAD)
    try:
        _check_kind_value(kind)
        _check_visibility_value(visibility)
    except HTTPException as exc:
        raise _refusal(db, exc, ACTION_UPLOAD, prop.id, code="invalid_choice")
    title = (title or "").strip() or None
    if title is not None and len(title) > 160:
        raise HTTPException(status_code=422,
                            detail="title must be at most 160 characters")
    response.headers["Cache-Control"] = "no-store"

    listing_active = prop.is_active is True
    now = documents._now()
    # The confirmation contract, BEFORE any file is written.
    if visibility is None or acknowledged is not True:
        raise _refusal(db, HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=documents.confirmation_required(None, kind, visibility, now,
                                                   listing_active=listing_active),
            headers={"Cache-Control": "no-store"},
        ), ACTION_UPLOAD, prop.id, code="confirmation_required")

    mime_type = file.content_type
    if mime_type not in documents.ALLOWED_TYPES:
        raise _refusal(db, HTTPException(status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                                         detail="Unsupported document type. Allowed: PDF, PNG, JPEG, WebP."),
                       ACTION_UPLOAD, prop.id, code="unsupported_type")
    held = (db.query(PropertyDocument)
            .filter(PropertyDocument.property_id == prop.id, PropertyDocument.deleted_at.is_(None))
            .count())
    if held >= settings.property_document_max_per_listing:
        raise _refusal(db, HTTPException(status_code=status.HTTP_409_CONFLICT, detail={
            "code": "document_limit_reached",
            "message": f"A listing can hold at most {settings.property_document_max_per_listing} documents. "
                       "Delete one before uploading another."}), ACTION_UPLOAD, prop.id, code="document_limit_reached")

    max_bytes = settings.property_document_max_bytes
    try:
        storage_key, size, sha256, head = documents.store_stream(file.file, mime_type, max_bytes)
    except documents.DocumentTooLarge:
        raise _refusal(db, HTTPException(status_code=413,
                                         detail=f"Document exceeds {max(1, max_bytes // (1024 * 1024))} MB limit."),
                       ACTION_UPLOAD, prop.id, code="too_large")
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
        documents.record_access(db, ACTION_UPLOAD, OUTCOME_ALLOWED, property_id=prop.id, document_id=doc.id,
                                detail=f"{visibility}_acknowledged")
        db.commit()
    except HTTPException as exc:
        # Refused after the file was written (its bytes are not the declared type): no row, no file.
        db.rollback()
        documents.delete_stored_file(storage_key)
        raise _refusal(db, exc, ACTION_UPLOAD, prop.id, code="content_mismatch")
    except BaseException:
        # Failed after the file was written: leave no row and no file behind.
        db.rollback()
        documents.delete_stored_file(storage_key)
        raise
    # A second transaction (the row is read back after the COMMIT): it begins with the same principal.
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
    db_context.bind(db, db_context.for_user(current_user))
    prop = db.query(Property).filter(Property.id == property_id).first()
    if not prop:
        raise _refusal(db, HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Property not found"),
                       ACTION_LIST, property_id, code="listing_not_found")
    response.headers["Cache-Control"] = "no-store"
    interested = _bind_reader(db, current_user, prop)
    docs = (db.query(PropertyDocument)
            .filter(PropertyDocument.property_id == prop.id)
            .order_by(PropertyDocument.uploaded_at, PropertyDocument.id)
            .all())
    if interested is None:                  # the listing's owner
        now = documents._now()
        events = _events(db, [d.id for d in docs])
        views = [_owner_view(d, events[d.id], now) for d in docs]
        documents.record_access(db, ACTION_LIST, OUTCOME_ALLOWED, property_id=prop.id,
                                detail=f"owner shown={len(views)}")
        db.commit()
        return views

    visible = [_user_view(doc) for doc in docs
               if documents.can_access(db, current_user, prop, doc, interested=interested)]
    documents.record_access(db, ACTION_LIST, OUTCOME_ALLOWED, property_id=prop.id, detail=f"shown={len(visible)}")
    db.commit()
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
    prop = _owned_property(db, property_id, current_user, ACTION_OWNER_VIEW, document_id)
    doc = _owned_document(db, prop, document_id, ACTION_OWNER_VIEW)
    response.headers["Cache-Control"] = "no-store"
    view = _owner_view(doc, _events(db, [doc.id])[doc.id], documents._now(), with_history=True)
    documents.record_access(db, ACTION_OWNER_VIEW, OUTCOME_ALLOWED, property_id=prop.id, document_id=doc.id,
                            detail="detail")
    db.commit()
    return view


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
    db_context.bind(db, db_context.for_user(current_user))
    prop = db.query(Property).filter(Property.id == property_id).first()
    doc, interested = None, False
    if prop is not None:
        # The principal is bound BEFORE the row is read: the database returns no row the caller may
        # not have, and the storage key of such a row never reaches this process.
        interested = _bind_reader(db, current_user, prop)
        doc = (db.query(PropertyDocument)
               .filter(PropertyDocument.id == document_id, PropertyDocument.property_id == prop.id)
               .first())
    if prop is None or doc is None or not documents.can_access(db, current_user, prop, doc, interested=interested):
        raise _refusal(db, _document_not_found(), ACTION_DOWNLOAD, property_id, document_id,
                       "listing_not_found" if prop is None else "not_found_or_not_permitted")
    path = documents.stored_path(doc.storage_key)
    if path is None:
        logger.error("property_document.file_missing document=%s", doc.id)
        raise _refusal(db, _document_not_found(), ACTION_DOWNLOAD, property_id, document_id, "file_missing")
    media_type, filename, public = doc.mime_type, documents.download_filename(doc), doc.visibility == VISIBILITY_PUBLIC
    documents.record_access(db, ACTION_DOWNLOAD, OUTCOME_ALLOWED, property_id=prop.id, document_id=doc.id,
                            detail="owner" if interested is None else doc.visibility)
    db.commit()                       # recorded before a byte is served
    return FileResponse(
        path,
        media_type=media_type,
        filename=filename,       # Content-Disposition: attachment
        headers={
            "X-Content-Type-Options": "nosniff",
            # A public document may be revalidated but not served stale after the owner changes
            # their choice; anything else is never stored by a cache.
            "Cache-Control": "no-cache" if public else "no-store",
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
    prop = _owned_property(db, property_id, current_user, ACTION_OWNER_VIEW, document_id)
    doc = _owned_document(db, prop, document_id, ACTION_OWNER_VIEW)
    _refuse_deleted(db, doc, ACTION_OWNER_VIEW)
    response.headers["Cache-Control"] = "no-store"
    body = {
        "kind": doc.kind,
        "current_visibility": doc.visibility,
        "default_visibility": DEFAULT_VISIBILITY,
        "options": documents.describe_options(doc, doc.kind, documents._now(),
                                              events=_events(db, [doc.id])[doc.id]),
    }
    documents.record_access(db, ACTION_OWNER_VIEW, OUTCOME_ALLOWED, property_id=prop.id, document_id=doc.id,
                            detail="options")
    db.commit()
    return body


def _refuse_deleted(db: Session, doc: PropertyDocument, action: str) -> None:
    if doc.deleted_at is not None:
        raise _refusal(db, HTTPException(status_code=status.HTTP_409_CONFLICT, detail={
            "code": "document_deleted",
            "message": "This document has been deleted. Its sharing can no longer be changed."}),
            action, doc.property_id, doc.id, "document_deleted")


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
    prop = _owned_property(db, property_id, current_user, ACTION_VISIBILITY_CHANGE, document_id)
    doc = _owned_document(db, prop, document_id, ACTION_VISIBILITY_CHANGE)
    try:
        _check_visibility_value(body.visibility)
    except HTTPException as exc:
        raise _refusal(db, exc, ACTION_VISIBILITY_CHANGE, prop.id, document_id, "invalid_choice")
    _refuse_deleted(db, doc, ACTION_VISIBILITY_CHANGE)
    response.headers["Cache-Control"] = "no-store"
    now = documents._now()
    events = _events(db, [doc.id])[doc.id]
    if body.visibility is None or body.acknowledged is not True:
        raise _refusal(db, HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=documents.confirmation_required(doc, doc.kind, body.visibility, now, events=events),
            headers={"Cache-Control": "no-store"},
        ), ACTION_VISIBILITY_CHANGE, prop.id, document_id, "confirmation_required")
    if body.visibility != doc.visibility:
        previous = doc.visibility
        doc.visibility = body.visibility
        events.append(documents.record_event(
            db, doc, event_type=EVENT_VISIBILITY_CHANGED, listing_active=prop.is_active is True,
            effective_at=now, actor_user_id=current_user.id, acknowledged=True,
        ))
        documents.record_access(db, ACTION_VISIBILITY_CHANGE, OUTCOME_ALLOWED, property_id=prop.id,
                                document_id=doc.id, detail=f"{previous}_to_{body.visibility}_acknowledged")
    else:
        documents.record_access(db, ACTION_VISIBILITY_CHANGE, OUTCOME_ALLOWED, property_id=prop.id,
                                document_id=doc.id, detail="unchanged")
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
    prop = _owned_property(db, property_id, current_user, ACTION_DELETE, document_id)
    doc = _owned_document(db, prop, document_id, ACTION_DELETE)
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
        documents.record_access(db, ACTION_DELETE, OUTCOME_ALLOWED, property_id=prop.id, document_id=doc.id,
                                detail=DELETION_OWNER_REQUEST)
    else:
        documents.record_access(db, ACTION_DELETE, OUTCOME_ALLOWED, property_id=prop.id, document_id=doc.id,
                                detail="already_deleted")
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
