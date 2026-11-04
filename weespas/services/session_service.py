"""Per-device sessions: creation at sign-in, validation on every request, revocation.

Authority. `auth_sessions` in the Weespas database is the ONLY source of truth: Weespas
checks the token's `sid` against it on every authenticated request (get_current_user), and
a revoked row is never reactivated — signing in again creates a new session.

Downstream. Commerce and InSAR verify their tokens offline, so the state of each session is
mirrored into the Redis they share with Weespas (the same store as the account epoch,
services/auth_epoch_store.py):

    pe:auth_session:{sid}  →  "active" | "revoked"

A downstream token is honoured only while its session's key reads "active" (and the store
checkpoint exists — services/revocation_outbox.py). A missing key (expired, or the store lost
its data) therefore REFUSES — fail-closed — and the web app recovers by minting a fresh
downstream token: the mint re-checks the database and re-marks the session active, which a
revoked session can never get. "revoked" is a tombstone the mint's compare-and-set will not
overwrite, and the mint re-reads the session AFTER marking it, so a mint racing a revocation
cannot resurrect the session downstream in any interleaving.

Revocations reach the store through the transactional outbox (services/revocation_outbox.py):
the revocation and its event commit together, the request then tries to publish at once, and
a worker finishes (and retries) whatever is still pending. `revoke` reports which happened.

Independent of the account epoch: nothing here touches users.auth_epoch.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional

from dataclasses import dataclass

from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry
from redis.exceptions import RedisError
from sqlalchemy import and_, update as sa_update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from PE.weespas.core.config import settings
from PE.weespas.models.auth_session import AuthSession

logger = logging.getLogger(__name__)

KEY_PREFIX = "pe:auth_session:"
ACTIVE = "active"
REVOKED = "revoked"

# Mark active unless a revocation tombstone is already there; (re)apply the TTL.
_MARK_ACTIVE = """
local cur = redis.call('GET', KEYS[1])
if cur == ARGV[2] then
  return 0
end
redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[3])
return 1
"""

_client: Optional[Redis] = None


class SessionStoreUnavailable(Exception):
    """The shared session store could not be written — the caller answers 503."""


def _redis() -> Redis:
    global _client
    if _client is None:
        # Fail FAST and explicitly: no client-side retries (redis-py's default differs between
        # constructors and versions — up to ~10 s of backoff per call). A request must answer
        # promptly (202 pending / 503) when the store is down; the outbox worker does the
        # retrying, with its own backoff.
        _client = Redis.from_url(
            settings.auth_epoch_redis_url or settings.redis_url,
            decode_responses=True, socket_connect_timeout=2, socket_timeout=2,
            retry=Retry(NoBackoff(), 0),
        )
    return _client


def _ttl_seconds() -> int:
    """Outlives every downstream token minted while the key was last refreshed."""
    longest_min = max(int(settings.commerce_token_ttl_min),
                      int(settings.insar_telemetry_token_ttl_min),
                      int(settings.access_token_expire_minutes))
    return longest_min * 60 + 3600


# ---- creation -------------------------------------------------------------------------

def create_session(db: Session, user_id: str, *, user_agent: Optional[str] = None,
                   ip_address: Optional[str] = None) -> AuthSession:
    """A new device session for a sign-in that has just succeeded. Committed here, before
    any token naming it is handed out."""
    row = AuthSession(user_id=user_id, user_agent=(user_agent or "")[:500] or None,
                      ip_address=(ip_address or "")[:64] or None)
    db.add(row)
    db.commit()
    db.refresh(row)
    try:
        publish_active(row.id)
    except SessionStoreUnavailable:
        # Not fatal for the sign-in itself: Weespas works, and the first downstream mint
        # re-publishes (and fails closed with 503 if the store is still down).
        pass
    return row


# ---- validation -----------------------------------------------------------------------

def _legacy_window_open(now: Optional[datetime] = None) -> bool:
    raw = (settings.legacy_sessionless_tokens_until or "").strip()
    if not raw:
        return False
    try:
        until = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        logger.error("LEGACY_SESSIONLESS_TOKENS_UNTIL=%r is not ISO-8601 — legacy tokens refused", raw)
        return False
    if until.tzinfo is None:
        until = until.replace(tzinfo=timezone.utc)
    return (now or datetime.now(timezone.utc)) < until


def token_sid(payload: dict) -> Optional[str]:
    """The token's `sid`, or None when absent. A present but malformed claim raises
    ValueError — never treated as "no session"."""
    if "sid" not in payload:
        return None
    sid = payload.get("sid")
    if not isinstance(sid, str) or not (1 <= len(sid) <= 36):
        raise ValueError("malformed sid claim")
    return sid


def active_session(db: Session, payload: dict, user_id: str) -> Optional[AuthSession] | bool:
    """Is the token's session usable for `user_id`?

    Returns the AuthSession when it is active, True for a sid-less legacy token inside the
    configured transition window, and False otherwise (revoked, unknown, another user's,
    malformed, or a legacy token outside the window)."""
    try:
        sid = token_sid(payload)
    except ValueError:
        return False
    if sid is None:
        return True if _legacy_window_open() else False
    row = db.get(AuthSession, sid)
    if row is None or row.user_id != user_id or row.revoked_at is not None:
        return False
    return row


# ---- downstream markers ---------------------------------------------------------------

def publish_active(sid: str) -> bool:
    """(Re)mark `sid` active for commerce / InSAR. Never overwrites a revocation: returns False
    (and writes nothing) when the session's tombstone is already in the store."""
    try:
        return bool(_redis().eval(_MARK_ACTIVE, 1, f"{KEY_PREFIX}{sid}", ACTIVE, REVOKED, _ttl_seconds()))
    except RedisError as exc:
        logger.error("session store publish FAILED sid=%s", sid, exc_info=True)
        raise SessionStoreUnavailable() from exc


def prepare_downstream_mint(db: Session, sid: Optional[str]) -> None:
    """Before a commerce / InSAR token is minted for device session `sid` (already checked
    active in the database by get_current_user): (re)mark it active for the downstream
    services, then RE-READ the session. Raises HTTP 503 if the store cannot be written (a
    token commerce / InSAR would refuse anyway is not handed out — fail closed, and not a
    sign-out), and 401 session_revoked if the session was revoked meanwhile.

    Why this order is race-free: the compare-and-set never overwrites a tombstone, and the
    re-read happens after the marker was written. So either the revocation committed before
    the re-read (this mint fails), or it committed after the marker was written — and its
    tombstone, published after that commit, overwrites the marker. No interleaving leaves an
    "active" marker for a session whose revocation has been reported complete."""
    if sid is None:
        return  # legacy session-less token inside its transition window
    from fastapi import HTTPException
    try:
        marked = publish_active(sid)
    except SessionStoreUnavailable:
        raise HTTPException(status_code=503, detail={
            "code": "session_store_unavailable",
            "message": "Authentication is temporarily unavailable. Please try again in a moment.",
        })
    revoked_at = db.query(AuthSession.revoked_at).filter(AuthSession.id == sid).scalar()
    if not marked or revoked_at is not None:
        raise HTTPException(status_code=401, detail={
            "code": "session_revoked", "message": "Your session has ended. Please sign in again."})


# ---- listing / revocation ---------------------------------------------------------------

def list_active(db: Session, user_id: str) -> list[AuthSession]:
    return (db.query(AuthSession)
            .filter(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
            .order_by(AuthSession.last_seen_at.desc(), AuthSession.created_at.desc())
            .all())


def list_revoking(db: Session, user_id: str) -> list[AuthSession]:
    """Sessions of `user_id` revoked in the database whose revocation has not yet reached the
    store commerce / InSAR read — shown as "signing out" so they never look finished."""
    from PE.weespas.models.revocation_outbox import KIND_SESSION_REVOKED, RevocationEvent
    return (db.query(AuthSession)
            .join(RevocationEvent, and_(RevocationEvent.sid == AuthSession.id,
                                        RevocationEvent.kind == KIND_SESSION_REVOKED))
            .filter(AuthSession.user_id == user_id, AuthSession.revoked_at.isnot(None),
                    RevocationEvent.published_at.is_(None))
            .order_by(AuthSession.revoked_at.desc())
            .all())


@dataclass
class Revocation:
    """Outcome of revoking one session. `found` False → not one of the caller's sessions.
    `propagation`: "complete" once commerce / InSAR's store has acknowledged the tombstone,
    "pending" while the durable event is still being delivered (the worker retries)."""
    found: bool
    propagation: Optional[str] = None
    newly_revoked: bool = False


def revoke(db: Session, user_id: str, sid: str) -> Revocation:
    """Revoke ONE session of `user_id`.

    The revocation and its outbox event commit in ONE transaction — a commit failure raises
    and revokes nothing (the caller reports failure). After the commit the request tries to
    publish at once; if the store does not acknowledge, the revocation is still durable and
    the worker delivers it ("pending"). Repeating the call is safe: an already-revoked session
    is not revoked again (its timestamp and event are kept) and the call reports — and nudges
    — its propagation. 404-equivalent (found=False) for an id that is not one of the caller's,
    whether someone else's or nonexistent."""
    from PE.weespas.services import revocation_outbox as outbox
    from PE.weespas.models.revocation_outbox import KIND_SESSION_REVOKED, RevocationEvent

    if not isinstance(sid, str) or not (1 <= len(sid) <= 36):
        return Revocation(found=False)
    row = db.get(AuthSession, sid)
    if row is None or row.user_id != user_id:
        return Revocation(found=False)

    newly = False
    try:
        # Conditional UPDATE: of concurrent revocations of one row exactly one changes it (the
        # others wait for its row lock, then match nothing) and only that one adds the event.
        changed = (db.query(AuthSession)
                   .filter(AuthSession.id == sid, AuthSession.user_id == user_id,
                           AuthSession.revoked_at.is_(None))
                   .update({AuthSession.revoked_at: datetime.now(timezone.utc)},
                           synchronize_session=False))
        if changed:
            outbox.record_session_revoked(db, user_id, sid)
            newly = True
        else:
            # Already revoked. A session revoked before the outbox existed (and not covered by
            # the migration backfill) gets its event now — never a revocation without one.
            has_event = db.query(RevocationEvent.id).filter(
                RevocationEvent.kind == KIND_SESSION_REVOKED, RevocationEvent.sid == sid).first()
            if not has_event:
                outbox.record_session_revoked(db, user_id, sid)
        db.commit()
    except IntegrityError:
        # Only the backfill path can collide (two retries for a pre-outbox revocation both
        # adding its event): the unique index kept ONE — the revocation is recorded.
        db.rollback()
        if db.get(AuthSession, sid).revoked_at is None:
            raise
    except Exception:
        db.rollback()
        raise
    event_ids = [i for (i,) in db.query(RevocationEvent.id).filter(
        RevocationEvent.kind == KIND_SESSION_REVOKED, RevocationEvent.sid == sid).all()]
    propagation = outbox.publish_now(db, event_ids)
    logger.info("auth_session.revoked user_id=%s sid=%s newly=%s propagation=%s",
                user_id, sid, newly, propagation)
    return Revocation(found=True, propagation=propagation, newly_revoked=newly)


def revocation_status(db: Session, user_id: str, sid: str) -> Optional[dict]:
    """{"status": "active"} or {"status": "revoked", "propagation": ...} for one of the caller's
    sessions; None if it is not one of theirs."""
    from PE.weespas.services import revocation_outbox as outbox
    from PE.weespas.models.revocation_outbox import KIND_SESSION_REVOKED, RevocationEvent
    if not isinstance(sid, str) or not (1 <= len(sid) <= 36):
        return None
    row = db.get(AuthSession, sid)
    if row is None or row.user_id != user_id:
        return None
    if row.revoked_at is None:
        return {"status": "active", "propagation": None}
    ids = [i for (i,) in db.query(RevocationEvent.id).filter(
        RevocationEvent.kind == KIND_SESSION_REVOKED, RevocationEvent.sid == sid).all()]
    return {"status": "revoked", "propagation": outbox.propagation_of(db, ids) if ids else outbox.PENDING}


def end_other_sessions(db: Session, user_id: str, keep_sid: Optional[str]) -> list[str]:
    """Mark every OTHER active session of the account ended — the bookkeeping half of an
    account-wide revocation (the epoch bump is what kills their tokens) — and add an outbox
    event for each, in the caller's transaction: all of it takes effect with its commit, or
    none of it. Conditional (revoked_at IS NULL), so a session concurrently revoked on its own
    keeps its single event. Returns the ended session ids."""
    from PE.weespas.services import revocation_outbox as outbox
    conds = [AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None)]
    if keep_sid:
        conds.append(AuthSession.id != keep_sid)
    ids = [r[0] for r in db.execute(
        sa_update(AuthSession).where(*conds)
        .values(revoked_at=datetime.now(timezone.utc))
        .returning(AuthSession.id)
        .execution_options(synchronize_session=False)
    ).all()]
    for sid in ids:
        outbox.record_session_revoked(db, user_id, sid)
    return ids
