"""Shared fixtures of the Commerce receipt-notice suites (Commerce M10 / WP-C10). SYNTHETIC users in an in-memory
database; no provider is contacted — the external channels are exercised with fakes only."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from PE.weespas.core.config import settings
from PE.weespas.core.database import Base, get_db
from PE.weespas.main import app
from PE.weespas.models.user import User, UserRole
from PE.weespas.services import receipt_channels as channels

SECRET = "commerce-service-secret-for-tests-0123456789abcdef"
OTHER_SECRET = "insar-service-secret-for-tests-0123456789abcdefgh"
URL = "/internal/commerce/receipt-issued"


@pytest.fixture
def env(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()

    def _override_db():
        yield db

    app.dependency_overrides[get_db] = _override_db
    monkeypatch.setattr(settings, "commerce_introspection_secret", SECRET)
    monkeypatch.setattr(settings, "insar_introspection_secret", OTHER_SECRET)
    saved = dict(channels.PROVIDERS)
    channels.PROVIDERS.clear()
    yield db, TestClient(app)
    channels.PROVIDERS.clear()
    channels.PROVIDERS.update(saved)
    app.dependency_overrides.pop(get_db, None)
    db.close()
    engine.dispose()


def user(db, name: str = "synthetic-buyer", **fields) -> User:
    u = User(id=str(uuid.uuid4()), name=name, email=f"{name}-{uuid.uuid4().hex[:6]}@synthetic.test",
             phone="+2547" + str(uuid.uuid4().int)[:8], hashed_password="x", role=UserRole.USER, **fields)
    db.add(u)
    db.commit()
    return u


def event(recipient: str, receipt_id: str | None = None, *, kind: str = "shop_order",
          shop_name: str = "Synthetic Shop", **extra) -> dict:
    receipt_id = receipt_id or str(uuid.uuid4())
    return {"event": "commerce.receipt.issued", "event_id": f"{kind}:{receipt_id}", "receipt_kind": kind,
            "receipt_id": receipt_id, "recipient_user_uuid": recipient, "shop_name": shop_name,
            "issued_at": datetime.now(timezone.utc).isoformat(), "link": "/trade/orders/synthetic-order", **extra}


def post(client, body: dict, secret: str | None = SECRET):
    return client.post(URL, json=body, headers={"X-Service-Secret": secret} if secret is not None else {})


def statuses(response) -> dict:
    return {c["channel"]: c["status"] for c in response.json()["channels"]}
