"""Floor-plan reminders and the six-month retention rule — the daily sweep.

A floor plan should be available to users for at least four months within the six months that
start at its upload (services/property_document_service.py). Once a day `documents.retention_sweep`
looks at every non-deleted FLOOR PLAN and, from its event history:

  1. DELETES it when the six months have ended and it was NEVER available to users in them — the
     file is removed, the row is kept with the reason, and the owner is told. Never before the six
     months end; never a floor plan that was available at any time.
  2. tells the owner — once — when the six months have ended and it was available, but for less
     than the four months expected. Nothing else happens: no deletion, no change of sharing.
  3. warns the owner — once — while there is still time, when it is not available and the four
     months are about to become (or already are) unreachable.
  4. warns the owner — once — before a never-available floor plan is deleted, with the date.

The sweep never changes who can open a document, never touches a document of another kind, and
reaches the owner only through the existing in-app inbox (services/notification_service.py).
The two lead times are settings (core/config.py), defaults awaiting the owner's confirmation.

Logs carry a document id and an exception type only — never a title, a file name or a path.

DATABASE PATH (PostgreSQL row-level security, models/property_document_security.py). The sweep runs
under the `retention` principal (core/db_context.py), which the database admits for the WORKER
credential only and which shows exactly the floor plans that are not deleted (plus those it deleted
itself) and their history — no other kind of document, no access log, no general read. Whatever this
code decides, the database lets it delete a floor plan only when the DATABASE clock says its six
months have ended and the stored history says it was never available to users in them, and it never
lets it change a sharing choice (trg_property_documents_guard). Each reminder and deletion is
recorded in property_document_access_log.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from PE.weespas.core import db_context
from PE.weespas.core.celery_app import celery_app
from PE.weespas.core.config import settings
from PE.weespas.core.database import SessionLocal
from PE.weespas.models.notification import KIND_PROPERTY_DOCUMENT
from PE.weespas.models.property import Property
from PE.weespas.models.property_document import (
    AVAILABLE_VISIBILITIES, DELETION_NEVER_AVAILABLE, EVENT_DELETED, KIND_FLOOR_PLAN,
    PropertyDocument, PropertyDocumentEvent,
)
from PE.weespas.models.property_document_security import (
    ACTION_RETENTION_AVAILABILITY_WARNING, ACTION_RETENTION_DELETED, ACTION_RETENTION_DELETION_WARNING,
    ACTION_RETENTION_EXPECTATION_UNMET, OUTCOME_ALLOWED,
)
from PE.weespas.models.user import User
from PE.weespas.services import notification_service
from PE.weespas.services import property_document_service as documents

logger = logging.getLogger(__name__)

_HOW_TO_MAKE_AVAILABLE = ("Open the document in your listing and choose public or interested users "
                          "only. Interested users only also counts.")
_LISTING_NOT_ACTIVE = ("Users cannot open it while your listing is not active, and that time does "
                       "not count. Reactivate the listing to make the floor plan available.")


def _label(doc: PropertyDocument, prop: Optional[Property]) -> str:
    """How the floor plan is named to its owner (their own title and listing)."""
    name = f'floor plan "{doc.title}"' if doc.title else "floor plan"
    if prop is not None and prop.title:
        name += f' for the listing "{prop.title}"'
    return name


def _notify(db: Session, owner: Optional[User], doc: PropertyDocument, title: str, body: str) -> bool:
    """One inbox notification to the listing owner's account. False when there is none."""
    if owner is None:
        return False
    notification_service.create(
        db, user_id=owner.id, kind=KIND_PROPERTY_DOCUMENT, title=title[:160], body=body,
        link=f"/properties/{doc.property_id}",
    )
    return True


def _record(db: Session, action: str, doc: PropertyDocument, detail: str) -> None:
    """The access-log record of a reminder or deletion, in the same transaction as what it records."""
    documents.record_access(db, action, OUTCOME_ALLOWED, property_id=doc.property_id, document_id=doc.id,
                            detail=detail)


def _how_to(doc: PropertyDocument, av: dict) -> str:
    """What the owner can do, given why users cannot open the floor plan right now."""
    if doc.visibility in AVAILABLE_VISIBILITIES and not av["listing_active"]:
        return _LISTING_NOT_ACTIVE
    return _HOW_TO_MAKE_AVAILABLE


def _process(db: Session, doc: PropertyDocument, events: list, prop: Optional[Property],
             owner: Optional[User], now: datetime, counts: dict) -> bool:
    """Apply the four rules to one floor plan. True when something was written."""
    av = documents.availability(doc, events, now)
    end = av["six_month_end"]
    end_date = documents.plain_date(end)
    label = _label(doc, prop)
    required_days, available_days = av["required_available_days"], av["available_days"]

    if av["window_closed"]:
        if not av["ever_available"]:
            # 1. Never available in its six months: delete. Deleting is irreversible, so the
            #    decision is re-taken on the row and the history as they are stored NOW (the row
            #    locked where the database supports it), not as the batch read them.
            db.refresh(doc, with_for_update=True)
            fresh = (db.query(PropertyDocumentEvent)
                     .filter(PropertyDocumentEvent.document_id == doc.id)
                     .order_by(PropertyDocumentEvent.effective_at).all())
            if doc.deleted_at is not None or not fresh \
                    or documents.availability(doc, fresh, now)["ever_available"]:
                db.rollback()                # release the row; nothing was written
                return False
            #    The file first — if the database write then fails, the next sweep finds the
            #    file gone (fine) and finishes.
            documents.delete_stored_file(doc.storage_key)
            doc.deleted_at = now
            doc.deletion_reason = DELETION_NEVER_AVAILABLE
            doc.storage_key = None
            documents.record_event(
                db, doc, event_type=EVENT_DELETED, listing_active=av["listing_active"],
                effective_at=now, detail=DELETION_NEVER_AVAILABLE,
            )
            _record(db, ACTION_RETENTION_DELETED, doc, DELETION_NEVER_AVAILABLE)
            counts["deleted"] += 1
            if not _notify(db, owner, doc, "Your floor plan was deleted",
                           f"Your {label} was deleted because it was not made available to users "
                           "in the six months after you uploaded it."):
                counts["owner_missing"] += 1
            return True
        if not av["expectation_met"] and doc.expectation_unmet_notified_at is None:
            # 2. Available, but for less than expected: report it once. Nothing else.
            if not _notify(db, owner, doc, "Your floor plan was available for less than 4 months",
                           f"Your {label} was available to users for {documents._days(available_days)} "
                           f"of the {documents._days(required_days)} expected in the six months after "
                           "you uploaded it. It has not been deleted."):
                counts["owner_missing"] += 1
                return False
            doc.expectation_unmet_notified_at = now
            _record(db, ACTION_RETENTION_EXPECTATION_UNMET, doc, f"available_days={available_days}")
            counts["expectation_unmet_notified"] += 1
            return True
        return False

    changed = False
    # 4. Never available so far and the deletion date is near: warn once, with the date.
    if (not av["ever_available"] and doc.deletion_warning_sent_at is None
            and end - now <= timedelta(days=settings.property_document_deletion_warning_days)):
        if _notify(db, owner, doc, f"Your floor plan will be deleted on {end_date}",
                   f"Your {label} has not been made available to users since you uploaded it. "
                   f"If it is never made available to users, it will be deleted on {end_date}. "
                   f"To keep it, make it available before then. {_how_to(doc, av)}"):
            doc.deletion_warning_sent_at = now
            _record(db, ACTION_RETENTION_DELETION_WARNING, doc, "owner_notified")
            counts["deletion_warnings"] += 1
            changed = True
        else:
            counts["owner_missing"] += 1

    # 3. Not available now, and four months are (about to be) out of reach: warn once.
    if (not av["currently_available"] and not av["expectation_met"]
            and doc.availability_warning_sent_at is None):
        lead = timedelta(days=settings.property_document_availability_warning_days)
        missing = timedelta(seconds=av["required_available_seconds"] - av["available_seconds"])
        latest_start = end - missing         # made available by then (and kept so), it reaches 4 months
        if now + lead >= latest_start:
            body = (f"Your {label} is not available to users at the moment. A floor plan should be "
                    "available to users for at least 4 months during the 6 months after you upload "
                    f"it. So far it has been available for {documents._days(available_days)} of the "
                    f"{documents._days(required_days)} expected. ")
            if av["expectation_still_reachable"]:
                body += (f"To reach 4 months before {end_date}, make it available by "
                         f"{documents.plain_date(latest_start)}. ")
            else:
                body += (f"It is no longer possible to reach 4 months before {end_date}, "
                         "but you can still make it available. ")
            body += _how_to(doc, av)
            if not av["ever_available"]:
                body += (f" If it is never made available to users, it will be deleted on {end_date}.")
            if _notify(db, owner, doc, "Make your floor plan available to users", body):
                doc.availability_warning_sent_at = now
                _record(db, ACTION_RETENTION_AVAILABILITY_WARNING, doc, "owner_notified")
                counts["availability_warnings"] += 1
                changed = True
            else:
                counts["owner_missing"] += 1
    return changed


def run_retention_sweep(db: Session, now: Optional[datetime] = None, limit: int = 500) -> dict:
    """Apply the reminders and the six-month rule to every non-deleted floor plan, `limit`
    documents per batch (keyset order: upload time, id), committing each document's outcome on its
    own. Idempotent: a second run at the same `now` writes nothing. Returns the counts.

    `owner_missing` counts notifications that had no account to go to (no user is linked to the
    listing's agent): the deletion rule is applied all the same; a reminder is left unsent so it
    goes out once an account exists."""
    # The purpose-specific database path: every transaction of this session runs as `retention`.
    db_context.bind(db, db_context.retention())
    now = documents._utc(now) if now is not None else documents._now()
    limit = max(1, min(int(limit), 1000))
    counts = {"examined": 0, "deleted": 0, "expectation_unmet_notified": 0,
              "availability_warnings": 0, "deletion_warnings": 0, "owner_missing": 0,
              "no_history": 0, "errors": 0}
    cursor = None
    while True:
        query = db.query(PropertyDocument).filter(
            PropertyDocument.kind == KIND_FLOOR_PLAN, PropertyDocument.deleted_at.is_(None))
        if cursor is not None:
            query = query.filter(or_(
                PropertyDocument.uploaded_at > cursor[0],
                and_(PropertyDocument.uploaded_at == cursor[0], PropertyDocument.id > cursor[1])))
        batch = query.order_by(PropertyDocument.uploaded_at, PropertyDocument.id).limit(limit).all()
        if not batch:
            break
        cursor = (batch[-1].uploaded_at, batch[-1].id)
        ids = [d.id for d in batch]

        events: dict[str, list] = {i: [] for i in ids}
        for ev in (db.query(PropertyDocumentEvent)
                   .filter(PropertyDocumentEvent.document_id.in_(ids))
                   .order_by(PropertyDocumentEvent.effective_at).all()):
            events[ev.document_id].append(ev)
        props = {p.id: p for p in db.query(Property)
                 .filter(Property.id.in_({d.property_id for d in batch})).all()}
        agent_ids = {p.agent_id for p in props.values() if p.agent_id}
        owners = ({u.agent_id: u for u in db.query(User).filter(User.agent_id.in_(agent_ids)).all()}
                  if agent_ids else {})

        for doc_id in ids:
            counts["examined"] += 1
            try:
                doc = db.get(PropertyDocument, doc_id)
                if doc is None or doc.deleted_at is not None:
                    continue
                if not events[doc_id]:
                    # No history to compute from: never delete on missing evidence.
                    counts["no_history"] += 1
                    logger.error("documents.retention_sweep no_history document=%s", doc_id)
                    continue
                prop = props.get(doc.property_id)
                owner = owners.get(prop.agent_id) if prop is not None and prop.agent_id else None
                outcome = dict.fromkeys(counts, 0)
                if _process(db, doc, events[doc_id], prop, owner, now, outcome):
                    db.commit()
                for key, n in outcome.items():      # counted only once the outcome is stored
                    counts[key] += n
            except Exception as exc:
                db.rollback()
                counts["errors"] += 1
                logger.error("documents.retention_sweep failed document=%s exc=%s",
                             doc_id, type(exc).__name__)
        if len(batch) < limit:
            break
    return counts


@celery_app.task(name="documents.retention_sweep", acks_late=True)
def retention_sweep() -> dict:
    """Beat-driven (daily, core/celery_app.py): see `run_retention_sweep`."""
    db = SessionLocal()
    try:
        return run_retention_sweep(db)
    finally:
        db.close()
