"""Property documents (floor plans and other building documents) and their availability history.

A listing's owning agent (the building owner / landlord) uploads documents and decides, per
document, who may open them. The files live in a PRIVATE directory (never under the public
`/uploads` mount) and leave only through the authorised download route
(routers/property_documents.py; the access rule is services/property_document_service.can_access).

  * `property_documents` — one row per uploaded document. `visibility` is the owner's choice:
      public      anyone using Weespas (the reach of the listing's photos)
      private     the owner only
      interested  eligible interested users of that listing only (NOT public, but it DOES count
                  as "available to users")
    The owner's choice is never changed by the system. A deleted document keeps its row (evidence
    of what happened and why): `deleted_at`, `deletion_reason`, and `storage_key` NULL once the
    file is gone.
  * `property_document_events` — the availability / audit history. INSERT-only: never updated,
    never deleted — enforced by PostgreSQL (the append-only guard at the end of this module and
    migration b0c1d2e3f4a5; the runtime roles hold neither UPDATE nor DELETE on it). Each row says what holds FROM `effective_at`: the
    document's visibility and whether the listing is active. The availability numbers (four months
    within the six months after upload) are computed from this history, never from the
    `visibility` column alone.

Listing withdrawal / reactivation enters the history through the ORM listener at the bottom of
this module (the technique of models/building_identity.py). A raw SQL / bulk UPDATE of
`properties.is_active` bypasses the ORM and therefore the listener: such a script must record the
`listing_withdrawn` / `listing_reactivated` events itself.

PRIVACY: `uploaded_by_user_id`, `original_filename` and `storage_key` are never serialized to
anyone but the listing's owner (`storage_key` to nobody); nothing here is logged. Since revision
c1d2e3f4a5b6 PostgreSQL enforces who may read and write these rows too (row-level security by a
transaction-local principal: models/property_document_security.py, core/db_context.py); the withdrawal
listener below records its events under the `listing_state` principal of the one listing it concerns.

Alembic-managed (migrations/env.py MANAGED_TABLES; revision a0b1c2d3e4f5), and — like every table
on Base.metadata — created by `create_tables()` on a fresh install.
"""
import uuid
import weakref
from datetime import datetime, timedelta, timezone

from sqlalchemy import (
    Boolean, Column, DateTime, ForeignKey, Index, Integer, String, event, func,
    inspect as sa_inspect, insert, select,
)
from sqlalchemy.orm import relationship

from PE.weespas.core import db_context
from PE.weespas.core.database import Base, guard_on_create
from PE.weespas.models.property import Property

KIND_FLOOR_PLAN = "floor_plan"
KIND_BUILDING_PLAN = "building_plan"
KIND_OTHER = "other"
VALID_KINDS = (KIND_FLOOR_PLAN, KIND_BUILDING_PLAN, KIND_OTHER)

VISIBILITY_PUBLIC = "public"
VISIBILITY_PRIVATE = "private"
VISIBILITY_INTERESTED = "interested"
VALID_VISIBILITIES = (VISIBILITY_PUBLIC, VISIBILITY_PRIVATE, VISIBILITY_INTERESTED)
# The visibilities that count as "available to users". `interested` is not public, but it counts.
AVAILABLE_VISIBILITIES = (VISIBILITY_PUBLIC, VISIBILITY_INTERESTED)
# What a new sharing setting is OFFERED as — never applied without the owner's acknowledgement.
DEFAULT_VISIBILITY = VISIBILITY_PRIVATE

EVENT_UPLOADED = "uploaded"
EVENT_VISIBILITY_CHANGED = "visibility_changed"
EVENT_LISTING_WITHDRAWN = "listing_withdrawn"
EVENT_LISTING_REACTIVATED = "listing_reactivated"
EVENT_DELETED = "deleted"
VALID_EVENT_TYPES = (EVENT_UPLOADED, EVENT_VISIBILITY_CHANGED, EVENT_LISTING_WITHDRAWN,
                     EVENT_LISTING_REACTIVATED, EVENT_DELETED)

DELETION_OWNER_REQUEST = "owner_request"
DELETION_NEVER_AVAILABLE = "never_available_6_months"
VALID_DELETION_REASONS = (DELETION_OWNER_REQUEST, DELETION_NEVER_AVAILABLE)


class PropertyDocument(Base):
    """One document uploaded to a listing by its owner (see the module docstring)."""
    __tablename__ = "property_documents"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    property_id = Column(String, ForeignKey("properties.id", ondelete="CASCADE"),
                         nullable=False, index=True)
    kind = Column(String(32), nullable=False)
    title = Column(String(160), nullable=True)
    # The file's name on the owner's computer. Owner-only: never shown to another user.
    original_filename = Column(String(255), nullable=True)
    mime_type = Column(String(100), nullable=False)
    file_size = Column(Integer, nullable=False)
    sha256 = Column(String(64), nullable=False)
    # Relative key inside the PRIVATE document directory; NULL once the file is deleted. Never
    # serialized, never a URL: the file is reachable only through the authorised download route.
    storage_key = Column(String(255), nullable=True)
    visibility = Column(String(16), nullable=False)
    uploaded_by_user_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    uploaded_at = Column(DateTime(timezone=True), nullable=False)
    deleted_at = Column(DateTime(timezone=True), nullable=True)
    deletion_reason = Column(String(48), nullable=True)
    # Each reminder is sent once: the timestamp of the sweep that sent it.
    availability_warning_sent_at = Column(DateTime(timezone=True), nullable=True)
    deletion_warning_sent_at = Column(DateTime(timezone=True), nullable=True)
    expectation_unmet_notified_at = Column(DateTime(timezone=True), nullable=True)

    events = relationship(
        "PropertyDocumentEvent", order_by="PropertyDocumentEvent.effective_at",
        viewonly=True, lazy="select",
    )


class PropertyDocumentEvent(Base):
    """What holds for a document FROM `effective_at` (INSERT-only; see the module docstring)."""
    __tablename__ = "property_document_events"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    document_id = Column(String, ForeignKey("property_documents.id", ondelete="CASCADE"),
                         nullable=False, index=True)
    event_type = Column(String(32), nullable=False)
    # The document's visibility FROM this moment.
    visibility = Column(String(16), nullable=False)
    # Whether the listing is active FROM this moment (users can retrieve nothing while it is not).
    listing_active = Column(Boolean, nullable=False)
    effective_at = Column(DateTime(timezone=True), nullable=False)
    actor_user_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    # True when the owner confirmed the consequences shown for this choice.
    acknowledged_consequences = Column(Boolean, nullable=False, default=False)
    # A short machine note (e.g. the deletion reason). Never personal data.
    detail = Column(String(255), nullable=True)

    __table_args__ = (
        Index("ix_property_document_events_document_effective", "document_id", "effective_at"),
    )


# ---------------------------------------------------------------------------------------------
# APPEND-ONLY guard for the history (PostgreSQL). Run when create_all CREATES the table — a fresh
# install (core.database.guard_on_create); migration b0c1d2e3f4a5 carries the same SQL, byte for
# byte, for a database that already has the table (equality and parity of the two installs:
# tests/postgres/test_property_document_events_guard.py). The triggers are guards of the role model
# (ops/db/privileges.py WEESPAS): production start-up refuses a database without them.
#
# UPDATE and DELETE are refused per ROW and TRUNCATE per statement. Not one statement trigger, as on
# notification_audit / payment_ledger, because this table's foreign keys carry referential actions,
# which PostgreSQL runs as statements on this table even when no row matches:
#   * actor_user_id → users ON DELETE SET NULL: erasing a user account clears the actor reference
#     of the rows that user wrote. That clearing — `actor_user_id` from a value to NULL, every other
#     column unchanged — is the ONE change the guard lets through; a statement trigger would refuse
#     every account deletion. Nothing availability is computed from can change.
#   * document_id → property_documents ON DELETE CASCADE: deleting a document ROW (no application
#     path does; a deleted document keeps its row) or its listing is refused while the document has
#     history, instead of erasing that history.
# ---------------------------------------------------------------------------------------------
_EVENTS_APPEND_ONLY_SQL = (
    """
        CREATE OR REPLACE FUNCTION property_document_events_append_only()
        RETURNS trigger AS $$
        BEGIN
            IF TG_LEVEL = 'ROW' AND TG_OP = 'UPDATE' THEN
                -- The one permitted change: the actor reference is cleared when that user account
                -- is erased (the foreign key's ON DELETE SET NULL). Every other column is unchanged.
                IF OLD.actor_user_id IS NOT NULL AND NEW.actor_user_id IS NULL
                   AND (to_jsonb(NEW) - 'actor_user_id') = (to_jsonb(OLD) - 'actor_user_id') THEN
                    RETURN NEW;
                END IF;
            END IF;
            RAISE EXCEPTION
                'property_document_events is append-only: % is not permitted (document availability history)',
                TG_OP;
        END;
        $$ LANGUAGE plpgsql;
    """,
    """
        CREATE TRIGGER trg_property_document_events_no_update
        BEFORE UPDATE OR DELETE ON property_document_events
        FOR EACH ROW EXECUTE FUNCTION property_document_events_append_only();
    """,
    """
        CREATE TRIGGER trg_property_document_events_no_truncate
        BEFORE TRUNCATE ON property_document_events
        FOR EACH STATEMENT EXECUTE FUNCTION property_document_events_append_only();
    """,
)
guard_on_create(PropertyDocumentEvent.__table__, *_EVENTS_APPEND_ONLY_SQL)


def _as_utc(value):
    """SQLite returns naive datetimes for timezone-aware columns; every stored value is UTC."""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


@event.listens_for(Property, "before_update")
def _record_listing_withdrawal_in_document_history(mapper, connection, target) -> None:
    """Users can retrieve a document only while its listing is active, so a withdrawal or a
    reactivation changes what counts as "available to users". When `is_active` actually changes,
    one event per non-deleted document of the listing is inserted in the same flush, carrying the
    document's current visibility.

    Cheap: nothing is read unless the flag was written; then one SELECT (the listing's documents
    with their latest event time) — preceded by one read of the stored flag only when the old
    value was not loaded, and by one catalogue lookup per engine until the table is seen to exist
    (a database that has not been migrated to this revision yet has no documents)."""
    history = sa_inspect(target).attrs.is_active.history
    if not history.has_changes() or not history.added:
        return
    new_active = history.added[0] is True
    if history.deleted:
        old_active = history.deleted[0] is True
    else:
        # The previous value was not loaded (an expired instance): read the stored one — this
        # UPDATE has not been emitted yet.
        stored = connection.execute(
            select(Property.__table__.c.is_active).where(Property.__table__.c.id == target.id)
        ).scalar()
        old_active = stored is True
    if new_active == old_active:
        return
    if not _documents_table_exists(connection):
        return
    # PostgreSQL row-level security: whoever changes the listing (its owner, an administrator, a job),
    # this ONE purpose may read the listing's non-deleted documents and append exactly these events —
    # under the `listing_state` principal for this listing, for these statements only; the session's
    # own principal is restored afterwards, in the same transaction (core/db_context.py).
    # M7: the purpose is a database-verified assertion of THIS process, bound to this listing and its new state;
    # PostgreSQL also checks at COMMIT that the recorded state is the listing's actual one (a deferred guard), so a
    # withdrawal can never be written into the history of a listing that stayed active (models/
    # property_document_security.py, trg_property_document_events_listing_state).
    session = sa_inspect(target).session
    restore = db_context.current(session) if session is not None else db_context.NONE
    with db_context.temporarily(connection, db_context.listing_state(target.id, new_active), restore,
                                cache=session.info if session is not None else None):
        _append_listing_state_events(connection, target, new_active)


def _append_listing_state_events(connection, target, new_active: bool) -> None:
    docs, events = PropertyDocument.__table__, PropertyDocumentEvent.__table__
    rows = connection.execute(
        select(docs.c.id, docs.c.visibility, func.max(events.c.effective_at))
        .select_from(docs.outerjoin(events, events.c.document_id == docs.c.id))
        .where(docs.c.property_id == target.id, docs.c.deleted_at.is_(None))
        .group_by(docs.c.id, docs.c.visibility)
    ).all()
    if not rows:
        return
    from PE.weespas.services import property_document_service   # the one clock (tests freeze it)
    now = property_document_service._now()
    connection.execute(insert(events), [
        {
            "id": str(uuid.uuid4()),
            "document_id": doc_id,
            "event_type": EVENT_LISTING_REACTIVATED if new_active else EVENT_LISTING_WITHDRAWN,
            "visibility": visibility,
            "listing_active": new_active,
            # Strictly after the document's latest event, so the history has one order.
            "effective_at": _after(now, _coerce_datetime(last)),
            "actor_user_id": None,
            "acknowledged_consequences": False,
            "detail": None,
        }
        for doc_id, visibility, last in rows
    ])


def _coerce_datetime(value):
    """An aggregate over a DateTime column comes back as text on SQLite."""
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return _as_utc(value)


def _after(now, last):
    """`now`, or one microsecond after `last` when `now` would not follow it."""
    if last is not None and now <= last:
        return last + timedelta(microseconds=1)
    return now


_ENGINES_WITH_DOCUMENT_TABLES: "weakref.WeakSet" = weakref.WeakSet()


def _documents_table_exists(connection) -> bool:
    engine = connection.engine
    if engine in _ENGINES_WITH_DOCUMENT_TABLES:
        return True
    inspector = sa_inspect(connection)
    if inspector.has_table(PropertyDocument.__tablename__) and \
            inspector.has_table(PropertyDocumentEvent.__tablename__):
        _ENGINES_WITH_DOCUMENT_TABLES.add(engine)
        return True
    return False
