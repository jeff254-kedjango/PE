"""Shared helpers for the permanent-building-identity test modules (M5.2 Workstream 2) — not a
test module itself. Everything runs on a private in-memory SQLite database; the commerce S2S
reads are monkeypatched by the tests (as tests/test_shops_on_map.py does)."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from PE.weespas.core.database import Base
from PE.weespas.models.building_identity import ListingBuildingIdentity
from PE.weespas.models.property import (
    Address, Agent, Property, PropertyCategory, PropertyListingType,
)
from PE.weespas.models.user import User, UserRole
from PE.weespas.services import building_reference_service as refs


def memory_db():
    """(engine, sessionmaker) of a private in-memory SQLite database with the full schema."""
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    import PE.weespas.main  # noqa: F401  — registers every model on Base.metadata

    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine)


def wsp(n: int) -> str:
    """A canonical building identifier (wsp:building:<26-char Crockford ULID>), distinct per n."""
    return f"wsp:building:01HZX5K3QJ8M9N2P4R6S7T8V{n:02d}"


def make_agent(db) -> Agent:
    agent = Agent(agent_name="A", agent_phone_number=f"07{uuid.uuid4().int % 10**8:08d}")
    db.add(agent)
    db.commit()
    return agent


def make_user(db, role: UserRole = UserRole.USER, *, agent: Agent | None = None) -> User:
    user = User(
        id=str(uuid.uuid4()), name="t", email=f"{uuid.uuid4().hex}@t.example",
        phone=f"+2547{uuid.uuid4().int % 10**8:08d}", hashed_password="x", role=role,
        agent_id=agent.id if agent is not None else None,
    )
    db.add(user)
    db.commit()
    return user


def make_listing(db, *, agent: Agent | None = None, lat=-1.283456, lon=36.823456,
                 active: bool = True, with_address: bool = True, listing_id: str | None = None,
                 title: str = "Test home") -> Property:
    cat = db.query(PropertyCategory).first()
    if cat is None:
        cat = PropertyCategory(id=str(uuid.uuid4()), name="House", slug="house")
        db.add(cat)
        db.flush()
    prop = Property(
        id=listing_id or str(uuid.uuid4()), title=title, price=1000, currency="KES",
        listing_type=PropertyListingType.SALE, category_id=cat.id, is_active=active,
        agent_id=agent.id if agent is not None else None,
    )
    if with_address:
        prop.address = Address(location_name="Kilimani", city="Nairobi", latitude=lat, longitude=lon)
    db.add(prop)
    db.commit()
    return prop


def set_identity(db, listing_id: str, status: str = "linked", wsp_id: str | None = None) -> None:
    """Store a local identity row directly (what applying a twin result would have written)."""
    db.add(ListingBuildingIdentity(
        listing_id=listing_id, wsp_id=wsp_id, status=status,
        match_method="ws2:point_in_footprint" if status == "linked" else None,
        result_sha256="0" * 64, checked_at=datetime.now(timezone.utc),
    ))
    db.commit()


def identity(db, listing_id: str):
    db.expire_all()
    row = refs.identity_row(db, listing_id)
    return None if row is None else (row.status, row.wsp_id)


def result_doc(entries: list[dict], *, source_id: str = refs.SOURCE_ID, dry_run: bool = False,
               fmt: str = refs.RESULT_FORMAT) -> dict:
    """A twin result document exactly as twin/identity/references.py apply_bundle writes it."""
    doc = {
        "format": fmt, "bundle_sha256": "b" * 64, "source_id": source_id,
        "source_version": "UNKNOWN", "producer": "weespas", "dry_run": dry_run, "replace": False,
        "references": len(entries), "counts": {}, "changed": 0, "results": entries,
        "note": "a native identifier is a reference to a building, never a permanent identity",
    }
    doc["result_sha256"] = refs.body_sha256(doc, "result_sha256")
    return doc


def entry(listing_id: str, status: str, wsp_id: str | None = None, *, action: str = "link", **extra) -> dict:
    return {"external_id": listing_id, "action": action, "status": status, "wsp_id": wsp_id, **extra}
