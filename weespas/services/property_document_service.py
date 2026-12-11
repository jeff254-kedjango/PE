"""Property documents: who may open them, what the owner is told before choosing, how long a
floor plan has really been available to users, and where the files are kept.

The policy implemented here (models/property_document.py holds the tables):

  * The listing's owning agent decides, per document, who may open it: `public`, `private` or
    `interested` (eligible interested users only). Nothing is public automatically, the owner's
    choice is never changed by the system, and every choice is explained — `describe_choice` —
    BEFORE the owner confirms it.
  * A floor plan should be available to users for at least FOUR months within the SIX months
    that start at its upload. `public` and `interested` time both count; `private` time does
    not; time only counts while users could really retrieve the document (the listing active).
  * A floor plan that was NEVER available to users during those six months is deleted after six
    months (services/property_document_tasks.py). Only that case: a floor plan that was available
    for less than four months is reported to its owner and kept.
  * No administrator or staff bypass: `can_access` knows the owner and everyone else.

Nothing in this module logs or raises with a file's contents, a storage path, a document title
or a file name.
"""
from __future__ import annotations

import calendar
import hashlib
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import BinaryIO, Iterable, Optional

from sqlalchemy import insert
from sqlalchemy.orm import Session

from PE.weespas.core import db_context
from PE.weespas.core import media_storage
from PE.weespas.models.analytics import Favorite
from PE.weespas.models.property_document import (
    AVAILABLE_VISIBILITIES, DEFAULT_VISIBILITY, EVENT_DELETED, KIND_FLOOR_PLAN,
    VALID_VISIBILITIES, VISIBILITY_INTERESTED, VISIBILITY_PRIVATE, VISIBILITY_PUBLIC,
    PropertyDocument, PropertyDocumentEvent,
)
from PE.weespas.models.property_document_security import PropertyDocumentAccessLog
from PE.weespas.services import entitlement_service

AVAILABILITY_WINDOW_MONTHS = 6      # the six months that start at the upload
REQUIRED_AVAILABLE_MONTHS = 4       # ...within which the floor plan should be available for four


def _now() -> datetime:
    """The one clock of this feature (tests freeze it by monkeypatching this function)."""
    return datetime.now(timezone.utc)


def _utc(value: Optional[datetime]) -> Optional[datetime]:
    """Every stored timestamp is UTC; SQLite hands timezone-aware columns back naive."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


# ===================== the calendar =====================

def add_months(dt: datetime, n: int) -> datetime:
    """`dt` moved by `n` calendar months, the day clamped to the end of the target month
    (31 August + 6 months = 28 / 29 February)."""
    month_index = dt.year * 12 + (dt.month - 1) + n
    year, month = divmod(month_index, 12)
    month += 1
    day = min(dt.day, calendar.monthrange(year, month)[1])
    return dt.replace(year=year, month=month, day=day)


def six_month_end(uploaded_at: datetime) -> datetime:
    """The end of the six months that start at the upload."""
    return add_months(_utc(uploaded_at), AVAILABILITY_WINDOW_MONTHS)


def required_available(uploaded_at: datetime) -> timedelta:
    """How long a floor plan should be available to users within its six months.

    The implemented reading of "four months" (an identified calculation detail): the length of
    the FIRST FOUR CALENDAR MONTHS after the upload — `add_months(uploaded_at, 4) - uploaded_at`,
    120 to 123 days depending on the months involved. A floor plan available from its upload
    until the same day four months later therefore meets the expectation exactly."""
    start = _utc(uploaded_at)
    return add_months(start, REQUIRED_AVAILABLE_MONTHS) - start


# ===================== availability, from the history =====================

def availability(doc: PropertyDocument, events: Iterable[PropertyDocumentEvent], now: datetime) -> dict:
    """How long users could really retrieve `doc` so far, computed from its event history.

    The events are walked in `effective_at` order. The interval from one event to the next (the
    last one runs to `min(now, six_month_end, deleted_at)`) counts when that event says the
    document was `public` or `interested` AND its listing was active. Only time inside
    [uploaded_at, six_month_end] counts. The `visibility` column is never consulted."""
    now = _utc(now)
    uploaded = _utc(doc.uploaded_at)
    end = six_month_end(uploaded)
    required = required_available(uploaded)
    deleted = _utc(doc.deleted_at)
    horizon = min(now, end) if deleted is None else min(now, end, deleted)

    ordered = sorted(events, key=lambda e: _utc(e.effective_at))
    total = timedelta(0)
    for i, ev in enumerate(ordered):
        start = max(_utc(ev.effective_at), uploaded)
        stop = horizon if i + 1 == len(ordered) else min(_utc(ordered[i + 1].effective_at), horizon)
        if stop > start and _counts(ev):
            total += stop - start

    last = ordered[-1] if ordered else None
    if deleted is not None:
        remaining = timedelta(0)
    else:
        remaining = max(end - max(now, uploaded), timedelta(0))
    return {
        "available_seconds": total.total_seconds(),
        "available_days": total // timedelta(days=1),
        "required_available_days": required.days,
        "required_available_seconds": required.total_seconds(),
        "ever_available": total > timedelta(0),
        "expectation_met": total >= required,
        "expectation_still_reachable": total + remaining >= required,
        "six_month_end": end,
        "window_closed": now >= end,
        # What the history says holds right now (not part of the counted numbers).
        "listing_active": bool(last.listing_active) if last is not None else False,
        "currently_available": deleted is None and last is not None and _counts(last),
    }


def _counts(ev: PropertyDocumentEvent) -> bool:
    return (ev.event_type != EVENT_DELETED and ev.visibility in AVAILABLE_VISIBILITIES
            and ev.listing_active is True)


def _days_still_needed(av: dict) -> int:
    missing = av["required_available_seconds"] - av["available_seconds"]
    if missing <= 0:
        return 0
    return int(-(-missing // 86400))     # rounded up: this many more days are enough


def _new_upload_availability(now: datetime) -> dict:
    """The availability numbers of a document that would be uploaded at `now`."""
    required = required_available(now)
    return {
        "available_seconds": 0.0, "available_days": 0,
        "required_available_days": required.days,
        "required_available_seconds": required.total_seconds(),
        "ever_available": False, "expectation_met": False, "expectation_still_reachable": True,
        "six_month_end": six_month_end(now), "window_closed": False,
        "listing_active": True, "currently_available": False,
    }


def availability_block(uploaded_at: datetime, av: dict) -> dict:
    """The availability numbers as shown to the owner (floor plans)."""
    never = not av["ever_available"]
    return {
        "uploaded_at": _utc(uploaded_at).isoformat(),
        "six_month_end": av["six_month_end"].isoformat(),
        "required_available_days": av["required_available_days"],
        "available_days_so_far": av["available_days"],
        "days_still_needed": _days_still_needed(av),
        "expectation_met": av["expectation_met"],
        "expectation_still_reachable": av["expectation_still_reachable"],
        "never_available_so_far": never,
        "deletion_date_if_never_available": av["six_month_end"].isoformat() if never else None,
        "window_closed": av["window_closed"],
    }


# ===================== what the owner is told before choosing =====================

WHO_CAN_SEE = {
    VISIBILITY_PUBLIC: "Anyone using Weespas can open this document.",
    VISIBILITY_INTERESTED: ("Only people who have shown interest in this listing (they saved it or "
                            "unlocked its location) can open this document. It is not public."),
    VISIBILITY_PRIVATE: "Only you can open this document. Other users cannot see it.",
}
COUNTS_SENTENCE = "This counts as making the document available to users."
DOES_NOT_COUNT_SENTENCE = "Time spent private does not count as making the document available to users."
FLOOR_PLAN_RULE = ("A floor plan should be available to users for at least 4 months during the 6 "
                   "months after you upload it. Public and interested-users-only both count.")
INTERESTED_ALSO_COUNTS = "You can choose interested users only instead of public and it still counts."
LISTING_NOT_ACTIVE = ("Your listing is not active at the moment, so users cannot open this document. "
                      "Time only counts while the listing is active.")
NOT_DELETED_ALREADY_AVAILABLE = ("It will not be deleted under the six-month rule, because it has "
                                 "already been available to users.")


def plain_date(dt: datetime) -> str:
    """A date as a landlord reads it: 2 June 2027 (the UTC calendar date)."""
    dt = _utc(dt)
    return f"{dt.day} {calendar.month_name[dt.month]} {dt.year}"


def _days(n: int) -> str:
    return "1 day" if n == 1 else f"{n} days"


def describe_choice(doc: Optional[PropertyDocument], kind: str, visibility: str, now: datetime, *,
                    events: Optional[Iterable[PropertyDocumentEvent]] = None,
                    listing_active: Optional[bool] = None) -> dict:
    """What choosing `visibility` means, in plain words, for a new document of `kind`
    (`doc` None: it would be uploaded at `now`) or for the existing `doc` as it stands at `now`.

    Shown to the owner BEFORE a choice is confirmed; the interface only displays it. The
    retention sentences exist for floor plans only — no retention rule is defined for the other
    kinds, so they carry no deletion sentence at all. `listing_active` is the listing's state for
    a new upload (an existing document's comes from its history)."""
    now = _utc(now)
    counts = visibility in AVAILABLE_VISIBILITIES
    consequences = [WHO_CAN_SEE[visibility], COUNTS_SENTENCE if counts else DOES_NOT_COUNT_SENTENCE]
    result = {
        "visibility": visibility,
        "who_can_see": WHO_CAN_SEE[visibility],
        "counts_towards_availability": counts,
        "availability": None,
        "consequences": consequences,
    }
    if kind != KIND_FLOOR_PLAN:
        return result

    if doc is None:
        uploaded_at, av = now, _new_upload_availability(now)
    else:
        uploaded_at = _utc(doc.uploaded_at)
        av = availability(doc, doc.events if events is None else events, now)
    active = av["listing_active"] if listing_active is None else bool(listing_active)
    result["availability"] = block = availability_block(uploaded_at, av)

    end = plain_date(av["six_month_end"])
    required = _days(av["required_available_days"])
    so_far = _days(av["available_days"])
    never = not av["ever_available"]
    retrievable = counts and active          # users could really open it under this choice

    consequences.append(FLOOR_PLAN_RULE)
    if counts and not active:
        consequences.append(LISTING_NOT_ACTIVE)

    if av["window_closed"]:
        if av["expectation_met"]:
            consequences.append(f"The 6 months after upload ended on {end}. This floor plan was "
                                "available to users for the expected 4 months.")
        elif never:
            consequences.append(f"The 6 months after upload ended on {end} and this floor plan was "
                                "never made available to users. It will be deleted.")
        else:
            consequences.append(f"The 6 months after upload ended on {end}. This floor plan was "
                                f"available to users for {so_far} of the {required} expected. "
                                "It has not been deleted for that reason.")
        return result

    if av["expectation_met"]:
        consequences.append("This floor plan has already been available to users for the expected 4 months.")
        if not retrievable:
            consequences.append(NOT_DELETED_ALREADY_AVAILABLE)
        return result

    if not av["expectation_still_reachable"]:
        consequences.append(f"It is no longer possible to reach 4 months of availability before {end}: "
                            "too little time is left.")
    if never:
        if retrievable:
            consequences.append(f"It should stay available to users for {required} in total before {end}.")
        else:
            consequences.append("If this floor plan is never made available to users, "
                                f"it will be deleted on {end}.")
            if visibility == VISIBILITY_PRIVATE:
                consequences.append(INTERESTED_ALSO_COUNTS)
    else:
        consequences.append(f"So far it has been available to users for {so_far}. It needs "
                            f"{_days(block['days_still_needed'])} more before {end}.")
        if not retrievable:
            consequences.append(NOT_DELETED_ALREADY_AVAILABLE)
    return result


def describe_options(doc: Optional[PropertyDocument], kind: str, now: datetime, *,
                     events: Optional[Iterable[PropertyDocumentEvent]] = None,
                     listing_active: Optional[bool] = None) -> list[dict]:
    """The three choices, in the order they are offered."""
    return [describe_choice(doc, kind, v, now, events=events, listing_active=listing_active)
            for v in (VISIBILITY_PUBLIC, VISIBILITY_INTERESTED, VISIBILITY_PRIVATE)]


def confirmation_required(doc: Optional[PropertyDocument], kind: str, visibility: Optional[str],
                          now: datetime, *, events=None, listing_active: Optional[bool] = None) -> dict:
    """The body of the 409 that answers a visibility write the owner has not confirmed: the three
    choices with their consequences. `private` is the choice OFFERED by default; it is never
    applied without the owner's acknowledgement."""
    options = describe_options(doc, kind, now, events=events, listing_active=listing_active)
    selected = next((o for o in options if o["visibility"] == visibility), None)
    return {
        "code": "confirmation_required",
        "default_visibility": DEFAULT_VISIBILITY,
        "options": options,
        "selected": selected,
    }


# ===================== who may open a document =====================

def is_owner(user, prop) -> bool:
    """The listing's owning agent — the only caller with more than a user's access. Role plays
    no part: an administrator or staff member who is not the owning agent is an ordinary caller."""
    return bool(user is not None and user.agent_id and prop.agent_id == user.agent_id)


def interest(db: Session, user, prop) -> tuple[bool, bool]:
    """(saved, unlocked): the two halves of `is_interested` — the second evaluated only when the first
    is not enough. The routes tell the database (core/db_context.py) about a verified unlock, the one
    half it cannot see itself (it lives in Redis)."""
    if user is None:
        return False, False
    saved = (db.query(Favorite.id)
             .filter(Favorite.user_id == user.id, Favorite.property_id == prop.id)
             .first()) is not None
    if saved:
        return True, False
    return False, bool(entitlement_service.is_revealed(user.id, prop.id))


def is_interested(db: Session, user, prop) -> bool:
    """Is `user` an eligible interested user of this listing?

    The established rule (owner decision register, reconciliation of 2026-12-02; OD-26 a): the
    user is signed in AND has either saved the listing (a `favorites` row) OR holds an ACTIVE
    location unlock for THIS listing (entitlement_service.is_revealed — it ends with its window,
    and is False when it cannot be checked). Either one is enough; neither is required with the
    other. This function (with its two halves, `interest`) is the single place the rule lives:
    narrowing or widening it is an owner decision, not an engineering one."""
    saved, unlocked = interest(db, user, prop)
    return saved or unlocked


def can_access(db: Session, user, prop, doc: PropertyDocument, *,
               interested: Optional[bool] = None) -> bool:
    """May `user` (None = not signed in) see and download `doc` of listing `prop`? The one rule,
    used by both the list and the download:

      * a deleted document: nobody;
      * the listing's owning agent: always;
      * everyone else — anonymous, ordinary user, another agent, staff, administrator: only while
        the listing is active AND the document is `public`, or `interested` and the caller is an
        eligible interested user.

    `interested` lets a caller that already evaluated `is_interested` for this user and listing
    pass the answer in (the list checks several documents)."""
    if doc.deleted_at is not None or doc.property_id != prop.id:
        return False
    if is_owner(user, prop):
        return True
    if prop.is_active is not True:
        return False
    if doc.visibility == VISIBILITY_PUBLIC:
        return True
    if doc.visibility == VISIBILITY_INTERESTED:
        return is_interested(db, user, prop) if interested is None else bool(interested)
    return False


# ===================== the history =====================

def latest_event_at(db: Session, document_id: str) -> Optional[datetime]:
    row = (db.query(PropertyDocumentEvent.effective_at)
           .filter(PropertyDocumentEvent.document_id == document_id)
           .order_by(PropertyDocumentEvent.effective_at.desc())
           .first())
    return _utc(row[0]) if row is not None else None


def record_event(db: Session, doc: PropertyDocument, *, event_type: str, listing_active: bool,
                 effective_at: datetime, actor_user_id: Optional[str] = None,
                 acknowledged: bool = False, detail: Optional[str] = None) -> PropertyDocumentEvent:
    """INSERT one history row saying what holds for `doc` from `effective_at` (the document's
    visibility as it is now, the listing's state). Rows are never updated or deleted. A new row
    always follows the document's latest one, by a microsecond if the clock would not order them.
    Flushes (the document's own pending change first: the database accepts a history row only for a
    visibility the document really has); the caller commits."""
    db.flush()
    effective_at = _utc(effective_at)
    last = latest_event_at(db, doc.id)
    if last is not None and effective_at <= last:
        effective_at = last + timedelta(microseconds=1)
    row = PropertyDocumentEvent(
        id=str(uuid.uuid4()), document_id=doc.id, event_type=event_type, visibility=doc.visibility,
        listing_active=listing_active is True, effective_at=effective_at,
        actor_user_id=actor_user_id, acknowledged_consequences=bool(acknowledged), detail=detail,
    )
    db.add(row)
    db.flush()
    return row


# ===================== the access record =====================

_RECORDED_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _recorded_id(value) -> Optional[str]:
    """An id as requested — kept only when it has the shape of an id (a refusal can name anything)."""
    value = None if value is None else str(value)
    return value if value is not None and _RECORDED_ID.fullmatch(value) else None


def record_access(db: Session, action: str, outcome: str, *, property_id=None, document_id=None,
                  detail: Optional[str] = None) -> None:
    """Append one row to `property_document_access_log` in the session's current transaction (the
    caller commits). The principal and the account are the session's document principal — the very
    values the database's policy checks the row against. No title, file name, storage key or IP."""
    principal = db_context.current(db)
    db.execute(insert(PropertyDocumentAccessLog.__table__).values(
        id=str(uuid.uuid4()), principal=principal.kind or "none", actor_user_id=principal.user_id or None,
        property_id=_recorded_id(property_id), document_id=_recorded_id(document_id),
        action=action, outcome=outcome, detail=(detail or None) and str(detail)[:64],
    ))


# ===================== storage: a private directory =====================

ALLOWED_TYPES = {            # declared content type → stored extension
    "application/pdf": "pdf",
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/webp": "webp",
}
_STREAM_CHUNK = 1024 * 1024          # peak memory per in-flight upload is one chunk
_STORAGE_KEY = re.compile(r"[0-9a-f]{32}\.(pdf|png|jpg|webp)")


class DocumentTooLarge(Exception):
    """The upload exceeded the size bound while it was being written (nothing is left on disk)."""


def private_document_dir() -> Path:
    """The directory the documents are stored in, read from the environment at call time.

    Refuses — RuntimeError — a private directory that is the public upload directory or lies
    inside it: main.py serves UPLOAD_DIR to everyone at /uploads, so that misconfiguration would
    publish every document."""
    # both resolved in core/media_storage.py (absolute; the same whatever the working directory is)
    private = media_storage.private_document_root()
    uploads = media_storage.upload_root()
    resolved, public_root = private.resolve(), uploads.resolve()
    if resolved == public_root or public_root in resolved.parents:
        raise RuntimeError(
            "PRIVATE_DOCUMENT_DIR is inside UPLOAD_DIR, the directory served publicly at /uploads: "
            "every private document would be public. Point PRIVATE_DOCUMENT_DIR outside it. "
            "Refusing to store or serve documents.")
    return private


def check_storage_configuration() -> None:
    """Fail at start-up, not at the first upload, when the private directory would be public."""
    private_document_dir()


def _ensure_private_dir() -> Path:
    root = private_document_dir()
    if not root.is_dir():
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.chmod(root, 0o700)
    except OSError:
        pass
    return root


def stored_path(storage_key: Optional[str]) -> Optional[Path]:
    """The file behind a storage key, or None when there is none (deleted, missing, malformed)."""
    if not storage_key or not _STORAGE_KEY.fullmatch(storage_key):
        return None
    path = private_document_dir() / storage_key
    return path if path.is_file() else None


def matches_declared_type(mime_type: str, head: bytes) -> bool:
    """Do the file's first bytes belong to the type the upload declared?"""
    if mime_type == "application/pdf":
        return head.startswith(b"%PDF-")
    if mime_type == "image/png":
        return head.startswith(b"\x89PNG\r\n\x1a\n")
    if mime_type == "image/jpeg":
        return head.startswith(b"\xff\xd8\xff")
    if mime_type == "image/webp":
        return len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    return False


def store_stream(source: BinaryIO, mime_type: str, max_bytes: int) -> tuple[str, int, str, bytes]:
    """Stream an upload into the private directory (file mode 0600) in fixed chunks, enforcing
    `max_bytes` AS IT WRITES. Returns (storage_key, size, sha256, first bytes). On overflow
    (DocumentTooLarge) or any other failure the partial file is removed before the exception
    propagates, so a refused upload leaves nothing behind."""
    key = f"{uuid.uuid4().hex}.{ALLOWED_TYPES[mime_type]}"
    dest = _ensure_private_dir() / key
    digest = hashlib.sha256()
    written, head = 0, b""
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as out:
            while True:
                chunk = source.read(_STREAM_CHUNK)
                if not chunk:
                    break
                written += len(chunk)
                if written > max_bytes:
                    raise DocumentTooLarge()
                if len(head) < 16:
                    head += chunk[:16 - len(head)]
                digest.update(chunk)
                out.write(chunk)
        return key, written, digest.hexdigest(), head
    except BaseException:
        dest.unlink(missing_ok=True)
        raise


def delete_stored_file(storage_key: Optional[str]) -> None:
    """Remove a document's file. A file that is already gone is fine."""
    if not storage_key or not _STORAGE_KEY.fullmatch(storage_key):
        return
    (private_document_dir() / storage_key).unlink(missing_ok=True)


def download_filename(doc: PropertyDocument) -> str:
    """A safe attachment name built from the kind and the document id — never the name the file
    had on the owner's computer."""
    ext = ALLOWED_TYPES.get(doc.mime_type, "bin")
    return f"{doc.kind}-{str(doc.id)[:8]}.{ext}"


__all__ = [
    "ALLOWED_TYPES", "DocumentTooLarge", "VALID_VISIBILITIES", "add_months", "availability",
    "availability_block", "can_access", "check_storage_configuration", "confirmation_required",
    "delete_stored_file", "describe_choice", "describe_options", "download_filename",
    "interest", "is_interested", "is_owner", "record_access", "latest_event_at", "matches_declared_type", "plain_date",
    "private_document_dir", "record_event", "required_available", "six_month_end",
    "store_stream", "stored_path",
]
