"""Shared helpers for the authentication test modules (not a test module itself)."""
from __future__ import annotations

import secrets
from datetime import datetime, timezone

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from PE.weespas.core.database import Base
from PE.weespas.models.user import User, UserRole, UserRoleRow
from PE.weespas.services.auth_service import hash_password

PASSWORD = "correct-horse-battery"


def unique_phone() -> str:
    """A fresh, syntactically valid Kenyan number per call, so tests never share
    per-phone limiter state even on a Redis that is not flushed between tests."""
    return "+2547" + "".join(secrets.choice("0123456789") for _ in range(8))


def unique_email(tag: str = "u") -> str:
    return f"{tag}-{secrets.token_hex(5)}@authtest.example"


def memory_sessionmaker():
    """A private in-memory SQLite database with the full schema (one connection,
    shared across threads so the TestClient's worker thread sees the same data)."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    # Importing the app registers every model on Base.metadata.
    import PE.weespas.main  # noqa: F401

    Base.metadata.create_all(bind=engine)
    return sessionmaker(autocommit=False, autoflush=False, bind=engine)


def make_user(db, *, verified: bool = True, active: bool = True,
              role: UserRole = UserRole.USER, roles: list[str] | None = None,
              password: str = PASSWORD, email: str | None = None,
              phone: str | None = None, name: str = "Test User") -> User:
    """Insert a user directly (bypassing the API) in a chosen lifecycle state."""
    user = User(
        name=name,
        email=email or unique_email(),
        phone=phone or unique_phone(),
        hashed_password=hash_password(password),
        role=role,
        is_active=active,
        phone_verified_at=datetime.now(timezone.utc) if verified else None,
    )
    db.add(user)
    db.flush()
    for r in roles or []:
        db.add(UserRoleRow(user_id=user.id, role=r))
    db.commit()
    db.refresh(user)
    return user


def all_redis_text(client) -> str:
    """Every key and every value in the test Redis, as one string — for asserting
    that something (a code, a phone number) is stored NOWHERE in the clear."""
    parts: list[str] = []
    for key in client.scan_iter("*"):
        parts.append(str(key))
        kind = client.type(key)
        if kind == "string":
            parts.append(str(client.get(key)))
        elif kind == "hash":
            parts.append(str(client.hgetall(key)))
        elif kind == "set":
            parts.append(str(client.smembers(key)))
        elif kind == "list":
            parts.append(str(client.lrange(key, 0, -1)))
    return "\n".join(parts)


def device_token(user_id: str, *, epoch: int = 0, kind: str = "access", db=None, **claims) -> str:
    """A token for `user_id` bound to a NEW device session — what a real sign-in hands out.
    Uses `db` if given, else the database the app is currently pointed at by the test's
    get_db override. `kind`: "access" | "insar" | "commerce"."""
    from PE.weespas.core.database import get_db
    from PE.weespas.main import app
    from PE.weespas.models.auth_session import AuthSession
    from PE.weespas.services import auth_service

    gen = None
    if db is None:
        gen = app.dependency_overrides[get_db]()
        db = next(gen)
    try:
        row = AuthSession(user_id=user_id)
        db.add(row)
        db.commit()
        sid = row.id
    finally:
        if gen is not None:
            gen.close()
    if kind == "insar":
        return auth_service.create_insar_telemetry_token(user_id, claims.get("role", "user"), epoch, sid)
    if kind == "commerce":
        return auth_service.create_commerce_token(user_id, claims.get("role", "user"),
                                                  claims.get("scopes"), epoch=epoch, sid=sid)
    return auth_service.create_access_token(user_id, claims.get("role", "user"), epoch, sid)
