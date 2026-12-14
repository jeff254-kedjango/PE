"""Read-through cache for the trending slate (§8) — Redis, keyed per locality bucket, TTL = dwell.

The slate is a pure function of (bucket, time window), so every viewer in a locality wants the
SAME payload. Caching it per bucket turns N viewers into ONE compute per dwell window (O(1) per
extra viewer). Stored as the already-serialised JSON of the TrendingSlate response.

**Fail OPEN** (the deliberate opposite of the money denylist, which fails closed): the rail is a
best-effort discovery surface, NOT a security boundary. If Redis is unreachable, ``get`` returns
None (cache miss) and the router recomputes directly from the DB, and ``set`` silently drops — a
blinking cache must degrade to "slightly more DB load", never to an error in the buyer's face.

Lazy module-level client (mirrors services.denylist) with short timeouts so a hung Redis fails
fast into the recompute path rather than stalling the request.

**Invalidation.** A cached slate must not outlive the public visibility of a listing it shows: a withdrawn, removed
or deactivated item stayed in the public rail until the entry expired (up to ``poll_seconds``, 20 s). Every key
carries a GENERATION number; ``invalidate()`` increments it, so every bucket's entry is abandoned at once (atomic,
no key scan) and the next viewer recomputes from the database. ``invalidate()`` runs after the COMMIT of any ORM
session that changed a listing's ``is_active`` or ``catalogue_status`` — whatever service or route did it — through
the session hooks at the end of this module. A generation that cannot be read is a cache miss (fail open: recompute).
"""
from __future__ import annotations

import logging

import redis

from PE.commerce.core.config import settings

logger = logging.getLogger(__name__)

_KEY_PREFIX = "commerce:trending:"
_GENERATION_KEY = _KEY_PREFIX + "generation"
_client: "redis.Redis | None" = None


def _get_client() -> "redis.Redis":
    global _client
    if _client is None:
        _client = redis.Redis.from_url(
            settings.redis_url,
            decode_responses=True,
            socket_connect_timeout=1.0,
            socket_timeout=1.0,
        )
    return _client


def _key(bucket: str, kind: str | None, generation: str | int | None) -> str:
    # The slate is identical for a (bucket) — kind is reserved for a future per-kind rail; included
    # in the key now so adding it later can't collide with already-cached entries.
    return f"{_KEY_PREFIX}g{generation or 0}:{kind or 'all'}:{bucket}"


def get(bucket: str, kind: str | None = None) -> str | None:
    """The cached slate JSON for a bucket, or None on miss / Redis unavailable (fail open)."""
    try:
        client = _get_client()
        return client.get(_key(bucket, kind, client.get(_GENERATION_KEY)))
    except redis.RedisError as exc:
        logger.warning("trending cache get failed (fail open, recomputing): %s", exc)
        return None


def invalidate() -> None:
    """Abandon every cached slate (the next read of each bucket recomputes). Fail open: if Redis is unreachable the
    entries cannot be read either; a blip exactly here leaves them for at most their remaining TTL — logged."""
    try:
        _get_client().incr(_GENERATION_KEY)
    except redis.RedisError as exc:
        logger.warning("trending cache invalidation failed (entries expire within their TTL): %s", exc)


def set(bucket: str, payload: str, ttl_seconds: int, kind: str | None = None) -> None:
    """Cache the slate JSON for ``ttl_seconds`` (= the slate's dwell, so the entry expires exactly
    as the window flips). Silently no-ops if Redis is unavailable (fail open)."""
    try:
        # ttl must be ≥ 1 for SETEX; the dwell floor (min_dwell ≥ 1) already guarantees this, but
        # guard anyway so a misconfigured 0 can't raise.
        client = _get_client()
        client.setex(_key(bucket, kind, client.get(_GENERATION_KEY)), max(1, ttl_seconds), payload)
    except redis.RedisError as exc:
        logger.warning("trending cache set failed (fail open): %s", exc)


# ---- invalidation on any committed change of a listing's public visibility ----------------------------------------
from sqlalchemy import event as _event, inspect as _inspect  # noqa: E402
from sqlalchemy.orm import Session as _Session  # noqa: E402

_VISIBILITY = ("is_active", "catalogue_status")
_FLAG = "pe_trending_invalidate"


def _visibility_changed(obj) -> bool:
    from PE.commerce.models.listing import Listing
    if not isinstance(obj, Listing):
        return False
    state = _inspect(obj)
    return any(state.attrs[a].history.has_changes() for a in _VISIBILITY)


@_event.listens_for(_Session, "before_flush")
def _note_visibility_change(session, _ctx, _instances):
    """Note, before the flush clears the attribute history, that a listing's public visibility is changing (or a
    listing is being created or deleted). The cache is invalidated only after that change is COMMITTED."""
    from PE.commerce.models.listing import Listing
    if any(isinstance(o, Listing) for o in (*session.new, *session.deleted)) \
            or any(_visibility_changed(o) for o in session.dirty):
        session.info[_FLAG] = True


@_event.listens_for(_Session, "after_commit")
def _invalidate_after_commit(session):
    if session.info.pop(_FLAG, False):
        invalidate()


@_event.listens_for(_Session, "after_rollback")
def _forget_on_rollback(session):
    # a REAL rollback discarded the change. (Not after_soft_rollback: a savepoint's rollback leaves earlier changes of
    # the transaction in place — invalidating once too often is harmless, once too rarely is the defect.)
    session.info.pop(_FLAG, None)
