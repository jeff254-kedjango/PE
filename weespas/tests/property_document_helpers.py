"""Shared helpers for the property-document test modules — not a test module itself.

Everything runs on a private in-memory SQLite database (tests/building_identity_helpers.py); the
documents are written under the test's tmp_path (PRIVATE_DOCUMENT_DIR is redirected through the
environment, which the service reads at call time); the clock is the service's one `_now()`,
frozen and moved by the tests; the paid-reveal signal (Redis) is replaced by a set in the test.
"""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from PE.weespas.core.database import get_db
from PE.weespas.main import app
from PE.weespas.models.analytics import Favorite
from PE.weespas.models.property_document import (
    EVENT_UPLOADED, KIND_FLOOR_PLAN, PropertyDocument, PropertyDocumentEvent,
)
from PE.weespas.models.user import UserRole
from PE.weespas.services import entitlement_service
from PE.weespas.services import property_document_service as documents
from PE.weespas.services.auth_service import get_current_user, get_current_user_optional

from tests.building_identity_helpers import make_agent, make_listing, make_user, memory_db

API = "/api/v1"
UTC = timezone.utc
# Uploaded 10 January 2026 09:00 UTC ⇒ the six months end 10 July 2026 09:00; "four months" is
# 10 January → 10 May = 120 days.
T0 = datetime(2026, 1, 10, 9, 0, tzinfo=UTC)
SIX_MONTH_END = datetime(2026, 7, 10, 9, 0, tzinfo=UTC)
REQUIRED_DAYS = 120

PDF = b"%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\n%%EOF floor plan bytes"
PNG = b"\x89PNG\r\n\x1a\n" + b"png-document-bytes"
JPEG = b"\xff\xd8\xff\xe0" + b"jpeg-document-bytes"
WEBP = b"RIFF\x10\x00\x00\x00WEBPVP8 " + b"webp-bytes"


class Clock:
    """The frozen clock the service's `_now()` is replaced with."""

    def __init__(self, now: datetime = T0):
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta) -> datetime:
        self.now = self.now + timedelta(**delta)
        return self.now

    def set(self, now: datetime) -> datetime:
        self.now = now
        return now


def make_env(monkeypatch, tmp_path) -> dict:
    """The world of one test: database, callers, a listing, the private directory, the clock."""
    engine, Session = memory_db()
    db = Session()

    def _override_db():
        yield db

    app.dependency_overrides[get_db] = _override_db
    private_dir = tmp_path / "private_documents"
    monkeypatch.setenv("PRIVATE_DOCUMENT_DIR", str(private_dir))
    clock = Clock()
    monkeypatch.setattr(documents, "_now", clock)
    revealed: set = set()                       # {(user_id, listing_id)} — the paid-reveal signal
    monkeypatch.setattr(entitlement_service, "is_revealed",
                        lambda user_id, listing_id: (user_id, str(listing_id)) in revealed)
    monkeypatch.setattr(entitlement_service, "check_rate_limit", lambda *a, **k: True)

    owner_agent, other_agent = make_agent(db), make_agent(db)
    listing = make_listing(db, agent=owner_agent, title="Riverside flats")
    ctx = dict(
        engine=engine, db=db, clock=clock, private_dir=private_dir, revealed=revealed,
        listing=listing, owner_agent=owner_agent,
        owner=make_user(db, UserRole.AGENT, agent=owner_agent),
        other_agent=make_user(db, UserRole.AGENT, agent=other_agent),
        user=make_user(db, UserRole.USER),
        saver=make_user(db, UserRole.USER),         # interested: saved the listing
        revealer=make_user(db, UserRole.USER),      # interested: unlocked its location
        staff=make_user(db, UserRole.STAFF),
        admin=make_user(db, UserRole.ADMIN),
        anonymous=None,
        client=TestClient(app),
    )
    db.add(Favorite(user_id=ctx["saver"].id, property_id=listing.id))
    db.commit()
    revealed.add((ctx["revealer"].id, listing.id))
    return ctx


def close_env(ctx: dict) -> None:
    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(get_current_user, None)
    app.dependency_overrides.pop(get_current_user_optional, None)
    ctx["db"].close()
    ctx["engine"].dispose()


def act_as(user) -> None:
    """Sign in as `user`; None = not signed in (the real dependencies then refuse / see nobody)."""
    if user is None:
        app.dependency_overrides.pop(get_current_user, None)
        app.dependency_overrides.pop(get_current_user_optional, None)
    else:
        app.dependency_overrides[get_current_user] = lambda: user
        app.dependency_overrides[get_current_user_optional] = lambda: user


def docs_url(env, *parts, listing_id=None) -> str:
    return "/".join([f"{API}/properties/{listing_id or env['listing'].id}/documents", *parts])


def upload(env, *, visibility="public", acknowledged=True, kind=KIND_FLOOR_PLAN, title=None,
           content=PDF, content_type="application/pdf", filename="plan.pdf", listing_id=None):
    """POST the upload form as the current caller. `visibility` / `acknowledged` None = not sent."""
    data = {"kind": kind}
    if title is not None:
        data["title"] = title
    if visibility is not None:
        data["visibility"] = visibility
    if acknowledged is not None:
        data["acknowledged"] = "true" if acknowledged else "false"
    return env["client"].post(docs_url(env, listing_id=listing_id), data=data,
                              files={"file": (filename, content, content_type)})


def owner_upload(env, **kwargs) -> dict:
    act_as(env["owner"])
    r = upload(env, **kwargs)
    assert r.status_code == 201, r.text
    return r.json()


def stored_files(env) -> list[Path]:
    root = env["private_dir"]
    return sorted(p for p in root.iterdir()) if root.is_dir() else []


def document_rows(env) -> list[PropertyDocument]:
    env["db"].expire_all()
    return env["db"].query(PropertyDocument).order_by(PropertyDocument.uploaded_at).all()


def event_rows(env, document_id: str) -> list[PropertyDocumentEvent]:
    env["db"].expire_all()
    return (env["db"].query(PropertyDocumentEvent)
            .filter(PropertyDocumentEvent.document_id == document_id)
            .order_by(PropertyDocumentEvent.effective_at).all())


def set_listing_active(env, active: bool, listing=None) -> None:
    """Withdraw / reactivate the listing through the ORM (what the application does)."""
    listing = listing or env["listing"]
    listing.is_active = active
    env["db"].commit()


def make_document(env, *, kind=KIND_FLOOR_PLAN, visibility="private", uploaded_at=T0, listing=None,
                  title=None, content=PDF) -> PropertyDocument:
    """A stored document written directly (row + `uploaded` event + file), as an upload at
    `uploaded_at` with that choice would have left it."""
    db = env["db"]
    listing = listing or env["listing"]
    root = env["private_dir"]
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    key = f"{uuid.uuid4().hex}.pdf"
    (root / key).write_bytes(content)
    os.chmod(root / key, 0o600)
    doc = PropertyDocument(
        id=str(uuid.uuid4()), property_id=listing.id, kind=kind, title=title,
        original_filename="plan.pdf", mime_type="application/pdf", file_size=len(content),
        sha256="0" * 64, storage_key=key, visibility=visibility,
        uploaded_by_user_id=env["owner"].id, uploaded_at=uploaded_at,
    )
    db.add(doc)
    db.flush()
    documents.record_event(db, doc, event_type=EVENT_UPLOADED, listing_active=listing.is_active is True,
                           effective_at=uploaded_at, actor_user_id=env["owner"].id, acknowledged=True)
    db.commit()
    return doc


def change_visibility(env, doc: PropertyDocument, visibility: str, at: datetime) -> None:
    """The owner's acknowledged change of choice at `at`, written as the route writes it."""
    from PE.weespas.models.property_document import EVENT_VISIBILITY_CHANGED
    db = env["db"]
    doc.visibility = visibility
    documents.record_event(db, doc, event_type=EVENT_VISIBILITY_CHANGED,
                           listing_active=env["db"].get(type(env["listing"]), doc.property_id).is_active is True,
                           effective_at=at, actor_user_id=env["owner"].id, acknowledged=True)
    db.commit()
