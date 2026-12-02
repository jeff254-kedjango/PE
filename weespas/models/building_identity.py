"""The permanent building identity of a listing (M5.2 Workstream 2).

The digital twin issues the permanent building identity (`wsp_id`, canonical form
`wsp:building:<26-char Crockford ULID>`). Weespas never writes to the twin and never derives,
guesses or mints an identity: it EXPORTS a reference bundle (listing id + exact point), the
twin's worker registers the references and writes a result, and Weespas APPLIES that result
here (services/building_reference_service.py, scripts/building_references.py).

  * A listing id is a REFERENCE to a building, never a building identity. `properties.id`, the
    listing's data and the InSAR `building_link` flow are untouched by this table.
  * One row per listing that a twin result has spoken about. No row ⇒ "unchecked".
  * `status` is the outcome of the last applied result:
      linked      `wsp_id` is the listing's building (the only status that establishes one)
      conflict    the twin holds an open reference to ANOTHER building; `wsp_id` is that open
                  reference (in dispute — never served as the listing's building)
      unresolved  the point lies in no building footprint         (`wsp_id` NULL)
      ambiguous   the point lies in several footprints            (`wsp_id` NULL)
      invalid     the twin refused the reference, or the result carried a non-canonical
                  identifier                                      (`wsp_id` NULL)
      unlinked    the reference was closed (the listing was withdrawn) (`wsp_id` NULL)
    An unresolved / ambiguous listing stays exactly that: nothing is created or guessed for it.

PRIVACY: which building a listing is in pins its exact location, so `wsp_id` here is as
sensitive as `addresses.latitude / longitude` (private by default; fuzzed in every public
response). It is read only by the listing's owning agent (GET /properties/{id}/building-identity)
and server-side by the shop lookups in routers/insar.py — never serialized into a public
listing response, never logged, never put in an error message.

Alembic-managed (migrations/env.py MANAGED_TABLES; revision f9a0b1c2d3e4), and — like every
table on Base.metadata — created by `create_tables()` on a fresh install.
"""
from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, ForeignKey, String, event, inspect as sa_inspect, update

from PE.weespas.core.database import Base
from PE.weespas.models.property import Address

STATUS_LINKED = "linked"
STATUS_UNRESOLVED = "unresolved"
STATUS_AMBIGUOUS = "ambiguous"
STATUS_CONFLICT = "conflict"
STATUS_INVALID = "invalid"
STATUS_UNLINKED = "unlinked"
VALID_STATUSES = (STATUS_LINKED, STATUS_UNRESOLVED, STATUS_AMBIGUOUS,
                  STATUS_CONFLICT, STATUS_INVALID, STATUS_UNLINKED)


class ListingBuildingIdentity(Base):
    """The last applied twin outcome for one listing (see the module docstring)."""
    __tablename__ = "listing_building_identity"

    listing_id = Column(String, ForeignKey("properties.id", ondelete="CASCADE"), primary_key=True)
    # NOT unique: several listings (and shops) in one building is the normal case.
    wsp_id = Column(String(64), nullable=True, index=True)
    status = Column(String(16), nullable=False)
    # How the twin established the reference (e.g. 'ws2:point_in_footprint'); audit only.
    match_method = Column(String(48), nullable=True)
    # result_sha256 of the twin result document this row was last written from.
    result_sha256 = Column(String(64), nullable=True)
    # When this outcome was stored (changed), UTC. Re-applying the same result leaves it alone.
    checked_at = Column(DateTime(timezone=True), nullable=False,
                        default=lambda: datetime.now(timezone.utc))


def _coordinate_changed(history) -> bool:
    if not history.has_changes() or not history.added:
        return False
    if not history.deleted:
        return True
    try:
        return round(float(history.added[0]), 6) != round(float(history.deleted[0]), 6)
    except (TypeError, ValueError):
        return True


@event.listens_for(Address, "before_update")
def _stale_identity_on_coordinate_change(mapper, connection, target) -> None:
    """A building identity was established for a POINT. No API path changes a listing's
    coordinates today (PropertyUpdateRequest has no location field); should any ORM write ever
    move them, the stored identity no longer describes the listing — it is marked stale
    (`unresolved`, no `wsp_id`) in the same flush, so a stale building is never served. The next
    export sends the new point to the twin. (A raw SQL UPDATE of `addresses` bypasses the ORM
    and therefore this guard: such a script must call
    building_reference_service.mark_stale itself.)"""
    state = sa_inspect(target)
    if not (_coordinate_changed(state.attrs.latitude.history)
            or _coordinate_changed(state.attrs.longitude.history)):
        return
    table = ListingBuildingIdentity.__table__
    connection.execute(
        update(table)
        .where(table.c.listing_id == target.property_id)
        .values(wsp_id=None, status=STATUS_UNRESOLVED, match_method=None, result_sha256=None,
                checked_at=datetime.now(timezone.utc))
    )
