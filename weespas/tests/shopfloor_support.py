"""Support for the shop-floor tests (M12 / WP-C12) — not a test module.

What is REAL here: the shop-floor router, service, store (a real Redis: prompt bodies, presence, limits and call
signalling are exercised against the real commands and Lua scripts), the attachment pipeline on a real temporary
directory, the scanner engines, the SQL (SQLite; the PostgreSQL row-security tests are in tests/postgres/).

What is a DOUBLE here: Commerce (``FakeCommerce`` — the HTTP exchange of shopfloor/authority.py is replaced by a
table of memberships, so that every refusal Commerce can give is reproduced exactly: 404 not a member, 403 not
permitted, unavailable) and the bearer authentication (the signed-in user is chosen by the ``X-Test-User`` header;
the real session authority is covered by the auth suites and by the cross-service journey). These are component
tests: they are never browser or integration evidence.
"""
from __future__ import annotations

import io
import logging
import uuid
from dataclasses import dataclass, field

import pytest
from fastapi import Depends, Request
from fastapi.testclient import TestClient
from redis import Redis
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from PE.weespas.core.database import Base, get_db
from PE.weespas.main import app
from PE.weespas.models.user import User, UserRole
from PE.weespas.services.auth_service import get_current_user
from PE.weespas.shopfloor import authority, config as cfg, references, scanner, store

API = "/api/v1/shopfloor"
ALL = ("presence", "profile", "conversations", "reply", "prompt", "call")
PERMISSION = {c: authority.CAPABILITIES[c][1] for c in ALL}


@dataclass
class FakeCommerce:
    """Commerce's answers: the published shops, and who is a member of which shop with which capability."""
    shops: dict = field(default_factory=dict)             # shop_id → {"name", "avatar_url", "development_data"}
    members: dict = field(default_factory=dict)           # (shop_id, user_id) → {"role", "role_title", "caps": set}
    orders: dict = field(default_factory=dict)            # (kind, id) → {"shop_id", "buyer", …}
    down: bool = False
    calls: list = field(default_factory=list)             # (user_id, method, capability, shop_id): what was ASKED

    def shop(self, shop_id: str, name: str, development: bool = True) -> str:
        self.shops[shop_id] = {"name": name, "avatar_url": f"/uploads/trade/images/{shop_id}.webp",
                               "development_data": development}
        return shop_id

    def member(self, shop_id: str, user, *caps: str, role: str = "staff", title: str = "Customer assistant") -> None:
        self.members[(shop_id, str(user.id))] = {"role": role, "role_title": title, "caps": set(caps or ALL)}

    def remove(self, shop_id: str, user) -> None:
        self.members.pop((shop_id, str(user.id)), None)

    # --- the two seams of shopfloor/authority.py ---
    def _call(self, user, method: str, path: str) -> dict:
        shop_id, capability = path.split("/shops/")[1].split("/shop-floor/authority/")
        self.calls.append((str(user.id), method, capability, shop_id))
        if self.down:
            raise authority.Denied(authority.UNAVAILABLE, unavailable=True)
        entry = self.members.get((shop_id, str(user.id)))
        if entry is None or shop_id not in self.shops:
            raise authority.Denied(authority.NOT_MEMBER)
        if capability not in entry["caps"]:
            raise authority.Denied(authority.NOT_PERMITTED)
        return {"format": authority.FORMAT, "shop": {"shop_id": shop_id, **self.shops[shop_id]},
                "permission": PERMISSION[capability], "outcome": "allowed", "role": entry["role"],
                "role_title": entry["role_title"]}

    def shop_context(self, user, shop_id: str):
        if self.down:
            raise authority.Denied(authority.UNAVAILABLE, unavailable=True)
        if shop_id not in self.shops:
            raise authority.Denied(authority.NOT_FOUND)
        s = self.shops[shop_id]
        return authority.ShopIdentity(shop_id, s["name"], s["avatar_url"], s["development_data"])

    def resolve(self, user, side: str, shop_id: str, kind: str, ref_id: str):
        record = self.orders.get((kind, ref_id))
        if record is None or record["shop_id"] != shop_id:
            return None
        if side == "customer" and record["buyer"] != str(user.id):
            return None
        if side == "shop" and (shop_id, str(user.id)) not in self.members:
            return None
        return {"kind": kind, "id": ref_id, "summary": {"id": ref_id, "shop_id": shop_id,
                                                         "total_cents": record.get("total_cents", 0)},
                "link": f"/trade/orders/{ref_id}"}


@dataclass
class World:
    client: TestClient
    db: object
    commerce: FakeCommerce
    redis: Redis
    attachment_dir: object

    def user(self, name: str, *, role: UserRole = UserRole.USER, visibility: str | None = None,
             share_phone: bool = False, avatar: str | None = None) -> User:
        u = User(id=str(uuid.uuid4()), name=name, email=f"{uuid.uuid4().hex[:10]}@sf.test",
                 phone="+254199" + f"{uuid.uuid4().int % 1_000_000:06d}", hashed_password="x", role=role,
                 avatar=avatar)
        if visibility:
            u.shop_presence_visibility = visibility
        u.share_phone_with_shops = share_phone
        self.db.add(u)
        self.db.commit()
        return u

    @staticmethod
    def h(user) -> dict:
        return {"X-Test-User": str(user.id)}

    def enter(self, customer, shop_id: str):
        r = self.client.post(f"{API}/shops/{shop_id}/presence/heartbeat", headers=self.h(customer))
        assert r.status_code == 200, r.text
        return r.json()

    def presence(self, member, shop_id: str) -> list:
        r = self.client.get(f"{API}/shops/{shop_id}/presence", headers=self.h(member))
        assert r.status_code == 200, r.text
        return r.json()["presence"]

    def ref_of(self, member, shop_id: str) -> str:
        entries = self.presence(member, shop_id)
        assert len(entries) == 1, entries
        return entries[0]["presence_ref"]

    def prompt(self, member, shop_id: str, ref: str, body: str):
        return self.client.post(f"{API}/shops/{shop_id}/prompts", json={"presence_ref": ref, "body": body},
                                headers=self.h(member))

    def sync(self, customer) -> dict:
        r = self.client.get(f"{API}/me/sync", headers=self.h(customer))
        assert r.status_code == 200, r.text
        return r.json()

    def conversation(self, customer, shop_id: str) -> str:
        self.enter(customer, shop_id)
        r = self.client.post(f"{API}/shops/{shop_id}/conversation", headers=self.h(customer))
        assert r.status_code == 200, r.text
        return r.json()["id"]

    def say(self, user, cid: str, text: str, shop_id: str | None = None, **extra):
        base = f"{API}/shops/{shop_id}/conversations/{cid}" if shop_id else f"{API}/me/conversations/{cid}"
        return self.client.post(f"{base}/messages", json={"kind": "text", "body": text, **extra},
                                headers=self.h(user))

    def read(self, user, cid: str, shop_id: str | None = None, **params) -> list:
        base = f"{API}/shops/{shop_id}/conversations/{cid}" if shop_id else f"{API}/me/conversations/{cid}"
        r = self.client.get(f"{base}/messages", params=params, headers=self.h(user))
        assert r.status_code == 200, r.text
        return r.json()["messages"]

    def upload(self, user, cid: str, data: bytes, *, kind: str, content_type: str, shop_id: str | None = None,
               **form):
        base = f"{API}/shops/{shop_id}/conversations/{cid}" if shop_id else f"{API}/me/conversations/{cid}"
        return self.client.post(f"{base}/attachments", files={"file": ("upload.bin", io.BytesIO(data), content_type)},
                                data={"kind": kind, **{k: str(v) for k, v in form.items()}}, headers=self.h(user))


def png(color=(200, 30, 30), size=(8, 8)) -> bytes:
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, format="PNG")
    return out.getvalue()


WEBM = b"\x1a\x45\xdf\xa3" + b"\x01\x00\x00\x00\x00\x00\x00\x1f" + b"webm-voice-note-fixture" * 20


def every_sf_key(redis: Redis) -> dict:
    """Every shop-floor key in Redis with its full value — for "the body is stored nowhere" sweeps."""
    out = {}
    for key in redis.scan_iter("*"):
        kind = redis.type(key)
        if kind == "string":
            out[key] = redis.get(key)
        elif kind == "list":
            out[key] = redis.lrange(key, 0, -1)
        elif kind == "zset":
            out[key] = redis.zrange(key, 0, -1, withscores=True)
        elif kind == "hash":
            out[key] = redis.hgetall(key)
        elif kind == "set":
            out[key] = sorted(redis.smembers(key))
        else:
            out[key] = f"<{kind}>"
    return out


def every_row_text(db) -> str:
    """Every value of every table of the database, as text."""
    from sqlalchemy import text
    parts = []
    for table in Base.metadata.sorted_tables:
        for row in db.execute(text(f'SELECT * FROM "{table.name}"')):
            parts.append(table.name + "|" + "|".join("" if v is None else str(v) for v in row))
    return "\n".join(parts)


@pytest.fixture
def world(auth_redis_url, tmp_path, monkeypatch, caplog):
    url, _owned = auth_redis_url
    redis = Redis.from_url(url, decode_responses=True, socket_connect_timeout=2, socket_timeout=2)
    for key in redis.scan_iter("sf:*"):
        redis.delete(key)
    store.use_client(redis)
    authority.clear_cache()
    monkeypatch.setenv("SHOPFLOOR_ATTACHMENT_DIR", str(tmp_path / "private_shopfloor"))
    monkeypatch.setenv("SHOPFLOOR_SCANNER", "local-test")
    monkeypatch.setenv("SHOPFLOOR_AUTHORITY_CACHE_S", "0")           # every answer is Commerce's, now
    for name in cfg.LIMIT_DEFAULTS:
        monkeypatch.delenv(f"SHOPFLOOR_LIMIT_{name.upper()}", raising=False)
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, autoflush=False)()
    commerce = FakeCommerce()
    monkeypatch.setattr(authority, "_call", commerce._call)
    monkeypatch.setattr(authority, "shop_context", commerce.shop_context)
    monkeypatch.setattr(references, "resolve", commerce.resolve)

    def _db():
        yield db

    def _user(request: Request, session=Depends(get_db)) -> User:
        from fastapi import HTTPException
        uid = request.headers.get("X-Test-User")
        user = session.get(User, uid) if uid else None
        if user is None:
            raise HTTPException(status_code=401, detail="Not authenticated")
        user._auth_sid = "test-sid"
        return user

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = _user
    caplog.set_level(logging.DEBUG)
    with TestClient(app) as client:
        yield World(client, db, commerce, redis, tmp_path / "private_shopfloor")
    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(get_current_user, None)
    store.use_client(None)
    scanner.use(None)
    authority.clear_cache()
    for key in redis.scan_iter("sf:*"):
        redis.delete(key)
    redis.close()
    db.close()
    engine.dispose()
