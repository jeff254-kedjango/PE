"""Core shop operations (M9 / WP-C9) — what every operations service shares: the refusal type, the shop a request is
about, idempotency, cursors.

Authorisation is NOT here: a member route is authorised by the permission engine before its service runs
(core/shop_context.py ``authorised`` — the shop of the path, the caller's membership in force, the declared
permission), and the service receives the resulting ``Authority``. A service still filters every query by the shop /
business of that authority: a record of another shop is "not found", never "forbidden".
"""
from __future__ import annotations

import base64
import json
from typing import Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from PE.commerce.core import permissions as perms
from PE.commerce.models.order import IdempotencyKey
from PE.commerce.models.seller import Shop

IDEMPOTENCY_KEY_MAX = 128


class OperationError(Exception):
    """An operation was refused. ``code`` is a fixed word, safe to return; ``extra`` rides in the error detail."""

    def __init__(self, status_code: int, code: str, **extra) -> None:
        super().__init__(code)
        self.status_code = status_code
        self.code = code
        self.extra = {k: v for k, v in extra.items() if v is not None}


def http_error(exc: OperationError):
    from fastapi import HTTPException
    return HTTPException(status_code=exc.status_code, detail={"code": exc.code, **exc.extra})


def shop_or_404(db: Session, shop_id: str) -> Shop:
    shop = db.query(Shop).filter(Shop.id == shop_id).one_or_none()
    if shop is None:
        raise OperationError(404, "not-found")
    return shop


def actor_kind(authority) -> str:
    """owner | manager | staff — the role the acting member holds in the shop (models/operations.py ACTOR_KINDS)."""
    return authority.role if authority.role in perms.ROLES else "staff"


# ----------------------------- idempotency (the existing idempotency_keys store) -----------------------------
# scope = "<action>:<user_uuid>:<shop_id>": the second segment is the acting person — what the row policy of
# idempotency_keys reads (core/rls.py). ``order_id`` holds the id of the resource the first call produced.

def idempotency_key(value: Optional[str]) -> str:
    if value is None or not value.strip():
        raise OperationError(422, "idempotency-key-required")
    value = value.strip()
    if len(value) > IDEMPOTENCY_KEY_MAX:
        raise OperationError(422, "idempotency-key-invalid")
    return value


def scope(action: str, user_uuid: str, shop_id: str) -> str:
    return f"{action}:{user_uuid}:{shop_id}"


def replayed(db: Session, scope_: str, key: str, fingerprint: Optional[str] = None) -> Optional[str]:
    """The resource id of the request this key already stood for in this scope, or None.

    With ``fingerprint`` (a financial request — 2026-12-16, C10 defect 1A) the key replays ONLY the identical
    request: a stored row whose fingerprint differs is a conflicting reuse (409 ``idempotency-key-reused``), and a
    stored row without a fingerprint (written before fingerprints existed) can never be verified as the same request
    (409 ``idempotency-key-unverifiable``) — it is never assumed to be an identical retry."""
    row = db.query(IdempotencyKey).filter(IdempotencyKey.scope == scope_, IdempotencyKey.idem_key == key).one_or_none()
    if row is None:
        return None
    if fingerprint is not None:
        if row.request_fingerprint is None:
            raise OperationError(409, "idempotency-key-unverifiable")
        if row.request_fingerprint != fingerprint:
            raise OperationError(409, "idempotency-key-reused")
    return row.order_id


def remember(db: Session, scope_: str, key: str, resource_id: str, status_code: int,
             fingerprint: Optional[str] = None) -> None:
    """Record the outcome in the caller's transaction (it commits — or rolls back — with the operation)."""
    db.add(IdempotencyKey(scope=scope_, idem_key=key, order_id=resource_id, status_code=status_code,
                          request_fingerprint=fingerprint))


def commit_or_replay(db: Session, scope_: str, key: str, fingerprint: Optional[str] = None) -> Optional[str]:
    """Commit the operation together with its idempotency row. A CONCURRENT request with the same key that
    committed first makes this one fail on the unique (scope, key): everything of this transaction is rolled back
    (nothing was moved twice) and the first request's resource id is returned for the replay — only if it was the
    SAME request (``fingerprint``); a concurrent mismatched reuse is refused (409). None = committed."""
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        first = replayed(db, scope_, key, fingerprint)
        if first is None:
            raise
        return first
    return None


# ----------------------------- keyset cursors -----------------------------

def encode_cursor(*parts) -> str:
    return base64.urlsafe_b64encode(json.dumps([str(p) for p in parts]).encode()).decode()


def decode_cursor(cursor: Optional[str], n: int) -> Optional[list[str]]:
    if not cursor:
        return None
    try:
        parts = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
    except (ValueError, TypeError):
        raise OperationError(422, "cursor-invalid")
    if not isinstance(parts, list) or len(parts) != n or not all(isinstance(p, str) for p in parts):
        raise OperationError(422, "cursor-invalid")
    return parts


def page_size(limit: Optional[int], default: int = 20, maximum: int = 100) -> int:
    if limit is None:
        return default
    return max(1, min(int(limit), maximum))
