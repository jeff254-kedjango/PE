"""Business identity (M7 / WP-C7) — the commercial entity that operates shop locations.

Three different things, three identifiers (15-commerce-development-plan §2):

  * a BUILDING      — ``wsp_id``, issued and owned by the twin's identity registry; commerce only
                      stores a reference (``shops.wsp_id``, written by applying a twin result);
  * a BUSINESS      — ``businesses.id`` (``business_id``), this table: an independent commercial /
                      legal operating entity, owned by one Weespas account (the business Owner);
  * a SHOP LOCATION — ``shops.id`` (``shop_id``): one operating shop or branch. It belongs to exactly
                      one business (``shops.business_id NOT NULL``) and is associated with a building
                      where one was established.

What follows from that, and is enforced here or in services/businesses.py:

  * one building may hold many shops of many businesses; one business may run shops in many buildings;
  * a business may exist with no shop; a shop may exist with no building (and with no point at all:
    ``shops.location_status = 'unmapped'``);
  * being in a building says nothing about owning it — there is NO building-ownership field anywhere
    in commerce, and ``owner_user_uuid`` is the owner of the BUSINESS account only;
  * a duplicate is decided on the entity's own identity: a business by (owner, normalised registration
    reference) when a reference was given; a shop location by (business, building, floor, unit) — see
    models/seller.py ``uq_shops_business_location``. ``wsp_id`` alone is never a unique key.

Privacy: ``registration_reference`` (+ its normalised key), ``legal_name`` and ``owner_user_uuid`` are
PRIVATE to the business owner (PRIV-SHOP-01): no public or cross-owner response carries them. The
public identifiers are ``business_id`` and ``trading_name``.

``user_uuid`` values are Weespas identities (the token ``sub``) — never a foreign key (separate database).
"""
import uuid

from sqlalchemy import (
    DDL, CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, event,
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from PE.commerce.core.database import DESIGNATION_GUARD_TRIGGER, Base, utcnow

BUSINESS_ACTIVE = "active"          # the only status M7 writes; a business lifecycle arrives with M8 / M9

# Engineering bounds of the stored text (not product rules): generous for a company name / number.
TRADING_NAME_MAX = 160
LEGAL_NAME_MAX = 200
REGISTRATION_REFERENCE_MAX = 64


class Business(Base):
    __tablename__ = "businesses"

    # == business_id. Stable for the life of the business; never derived from a seller, shop or building.
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    # The business OWNER: the Weespas account that owns the business / shop account — not the owner of
    # any building. Private (never in a public response).
    owner_user_uuid = Column(String, nullable=False, index=True)
    # The name the business trades under — public. NOT NULL: every business has one.
    trading_name = Column(String(TRADING_NAME_MAX), nullable=False)
    # The legal (registered) name — private, optional: unknown for a business created by the M7
    # migration from a seller (nothing is invented; the storefront name became the trading name).
    legal_name = Column(String(LEGAL_NAME_MAX), nullable=True)
    # Optional registration reference as the owner wrote it (private), and its normalised key
    # (services/businesses.py registration_key: upper-case letters and digits only) which the
    # duplicate rule compares. Both NULL together.
    registration_reference = Column(String(REGISTRATION_REFERENCE_MAX), nullable=True)
    registration_reference_key = Column(String(REGISTRATION_REFERENCE_MAX), nullable=True)
    status = Column(String(16), nullable=False, default=BUSINESS_ACTIVE, server_default=BUSINESS_ACTIVE)
    # The seller this business was created FOR as its initial business: by the M7 migration (one per
    # existing seller) or, afterwards, on a seller's first write. NULL for a business registered through
    # POST /businesses. UNIQUE ⇒ the migration and the first-write path are idempotent and race-safe:
    # a seller can never get two initial businesses.
    origin_seller_id = Column(String, ForeignKey("sellers.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), default=utcnow, server_default=func.now(), onupdate=utcnow)

    shops = relationship("Shop", back_populates="business")

    __table_args__ = (
        # Business identity: one business per (owner, registration reference). Rows WITHOUT a reference
        # have a NULL key and never collide (NULLs are distinct in a unique constraint on both engines):
        # such a business has no identity of its own beyond business_id, and none is invented.
        UniqueConstraint("owner_user_uuid", "registration_reference_key", name="uq_businesses_owner_registration"),
        UniqueConstraint("origin_seller_id", name="uq_businesses_origin_seller"),
    )


class BusinessIdentityEvent(Base):
    """Who did what to a business / shop-location identity, and when — APPEND-ONLY.

    The runtime role may INSERT and SELECT only (ops/db/privileges.py COMMERCE.append_only): a row is
    never updated or deleted by the service. ``actor`` is the Weespas ``user_uuid`` of the business
    owner for an API action, or the name of the operator / tool for the migration and the twin-result
    apply. For an operator action the ``actor`` is a free-text LABEL, not an authenticated identity:
    what the system verified (the database login, the OS account) is in ``detail.recorded_by``
    (services/building_identity.py system_principal). ``detail`` is a small JSON object of identifiers
    and field NAMES — never a registration reference, a legal name or a coordinate.
    """
    __tablename__ = "business_identity_events"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    business_id = Column(String, ForeignKey("businesses.id"), nullable=False, index=True)
    shop_id = Column(String, nullable=True, index=True)       # not a FK: history outlives nothing it blocks
    actor = Column(String, nullable=False)
    actor_kind = Column(String(16), nullable=False)           # owner | operator | migration | system
    event = Column(String(40), nullable=False)
    detail = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())


REVIEW_OPEN, REVIEW_ACCEPTED, REVIEW_SUPERSEDED = "open", "accepted", "superseded"


class ShopBuildingReview(Base):
    """A change to a shop's building association that was REPORTED, not applied (F-06 / D-R7).

    The twin owns buildings. When a building is merged, split or retired, or a result would otherwise
    point a shop that HAS an established building at another one (or at none), applying it would move
    the shop — and, with it, what a customer finds in which building — without anybody deciding so.
    services/building_identity.py therefore leaves the shop's ``wsp_id`` as it is and files one row
    here. ``business_id`` is recorded to show it is NOT part of the change: no review ever proposes
    another business. A review ends ``accepted`` (a named person applied the proposal to this one
    shop) or ``superseded`` (the twin confirmed the old building again, or the owner re-mapped the shop).
    """
    __tablename__ = "shop_building_reviews"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    shop_id = Column(String, ForeignKey("shops.id"), nullable=False, index=True)
    business_id = Column(String, ForeignKey("businesses.id"), nullable=False)
    # building_changed | building_ended | duplicate_location
    kind = Column(String(24), nullable=False)
    previous_wsp_id = Column(String(64), nullable=True)
    proposed_wsp_id = Column(String(64), nullable=True)       # NULL: the twin now names no building
    twin_outcome = Column(String(16), nullable=False)         # the result entry's status word
    result_sha256 = Column(String(64), nullable=False)        # the twin result that reported it
    # The shop's location state the review was filed for (services/building_identity.py source_state:
    # "<location_status>:<location_revision>"). A review is accepted only while the shop is still in
    # it. NULL on a row written before this column existed (then the shop's own state is the check).
    shop_source_state = Column(String(32), nullable=True)
    state = Column(String(16), nullable=False, default=REVIEW_OPEN, server_default=REVIEW_OPEN)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())
    resolved_at = Column(DateTime(timezone=True), nullable=True)
    resolved_by = Column(String, nullable=True)

    __table_args__ = (
        Index("ix_shop_building_reviews_state", "state"),
    )


# ----------------------------- OD-30: who may decide a building review -----------------------------
DESIGNATE, WITHDRAW = "designate", "withdraw"


class BuildingReviewerDesignation(Base):
    """The Project Owner's designation of a building-review reviewer (OD-30 direction, 2026-12-05) — APPEND-ONLY,
    MIGRATION-ONLY.

    Accepting a building review (services/building_identity.py ``accept_review``) requires a reviewer the Owner
    designated, identified by a WEESPAS-VERIFIED subject (the token ``sub`` the session authority confirmed at the
    time of the decision) — never by the free-text ``--actor`` label, never by a Weespas role (staff / admin) or a
    Commerce role (Manager does not exist yet). The default is NO reviewer: an empty table refuses every operator.

    One row per decision, never updated or deleted (a withdrawal is a new row with ``action = 'withdraw'``):
    a subject is designated while its LATEST row (``id`` order) is a ``designate`` whose ``effective_from`` has come.
    ``recorded_at`` / ``effective_from`` are DATABASE time (server defaults; nothing the operator types).

    Who writes it: ONLY the migration credential (the owner role) through
    ``python -m PE.commerce.scripts.building_references designate-reviewer | withdraw-reviewer`` — the runtime and
    service roles may only read it (ops/db/privileges.py COMMERCE.migration_only / append_only, plus the guard
    trigger ``trg_building_reviewer_designations_append_only`` that refuses UPDATE / DELETE / TRUNCATE for every
    role, the owner included). No migration, seed or fixture installs a row (tests/test_reviewer_designation.py)."""
    __tablename__ = "building_reviewer_designations"

    id = Column(Integer, primary_key=True, autoincrement=True)
    subject = Column(String(255), nullable=False, index=True)
    action = Column(String(16), nullable=False)
    designated_by = Column(String(200), nullable=False)              # the Owner (or delegate) who decided — text
    approval_reference = Column(String(200), nullable=False)         # where the Owner's decision is recorded
    recorded_by = Column(String(128), nullable=True)                 # the database login that wrote the row
    recorded_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    effective_from = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        CheckConstraint("action IN ('designate', 'withdraw')", name="ck_reviewer_designation_action"),
        CheckConstraint("length(trim(subject)) > 0", name="ck_reviewer_designation_subject"),
        CheckConstraint("length(trim(approval_reference)) > 0", name="ck_reviewer_designation_approval"),
        CheckConstraint("length(trim(designated_by)) > 0", name="ck_reviewer_designation_by"),
    )


# PostgreSQL: core/database.py POSTGRES_DESIGNATION_GUARD_DDL (additive DDL; a registered guard in
# ops/db/privileges.py COMMERCE).
# SQLite (development / tests): the same rule, created with the table.
SQLITE_DESIGNATION_GUARD_DDL: tuple[str, ...] = (
    f"CREATE TRIGGER IF NOT EXISTS {DESIGNATION_GUARD_TRIGGER}_u BEFORE UPDATE ON building_reviewer_designations "
    "BEGIN SELECT RAISE(ABORT, 'building_reviewer_designations is append-only'); END",
    f"CREATE TRIGGER IF NOT EXISTS {DESIGNATION_GUARD_TRIGGER}_d BEFORE DELETE ON building_reviewer_designations "
    "BEGIN SELECT RAISE(ABORT, 'building_reviewer_designations is append-only'); END",
)
for _stmt in SQLITE_DESIGNATION_GUARD_DDL:
    event.listen(BuildingReviewerDesignation.__table__, "after_create", DDL(_stmt).execute_if(dialect="sqlite"))
