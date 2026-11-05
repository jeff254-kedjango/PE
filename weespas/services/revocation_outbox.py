"""The revocation log and the retirement of the pre-M3 Redis enforcement store.

1. Log. `record_session_revoked` / `record_epoch_raised` add a row to `auth_revocation_events`
   inside the CALLER's transaction, so the record commits with the revocation or not at all.
   It is an audit trail (scripts/revocation_status.py), not a delivery queue: enforcement is
   the session authority's single read of the database (services/session_authority.py), which
   sees the revocation the moment it commits. Nothing has to be "published" for any service to
   refuse a revoked session, so rows are written already published.

2. Legacy fence. Before M3, commerce and InSAR honoured a token only while the Redis key
   `pe:auth_store:checkpoint` existed and the session's marker read "active". An instance of
   that version still running during a rollout must not keep trusting those markers, so the
   checkpoint is retired: `fence_legacy_store` deletes it (at every Weespas start, and by the
   operator — `revocation_status --fence-legacy-store`), and migration d7e8f9a0b1c2 makes it
   impossible for a pre-M3 Weespas worker to re-create it (its auth_store_state writes are
   refused by a trigger). Without the checkpoint a pre-M3 commerce / InSAR refuses EVERY token
   (503): during a rollout it fails closed, it never accepts a revoked session.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry
from sqlalchemy.orm import Session

from PE.weespas.core.config import settings
from PE.weespas.models.revocation_outbox import KIND_EPOCH_RAISED, KIND_SESSION_REVOKED, RevocationEvent

logger = logging.getLogger(__name__)

# The pre-M3 store's keys (read only by un-upgraded commerce / InSAR instances).
LEGACY_CHECKPOINT_KEY = "pe:auth_store:checkpoint"
LEGACY_SESSION_PREFIX = "pe:auth_session:"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# ---- recording (inside the revoking transaction) -----------------------------------------

def _event(kind: str, user_id: str, *, sid: Optional[str] = None,
           epoch: Optional[int] = None) -> RevocationEvent:
    now = _now()
    return RevocationEvent(kind=kind, user_id=user_id, sid=sid, epoch=epoch, created_at=now,
                           published_at=now, attempts=0, next_attempt_at=now)


def record_session_revoked(db: Session, user_id: str, sid: str) -> RevocationEvent:
    ev = _event(KIND_SESSION_REVOKED, user_id, sid=sid)
    db.add(ev)
    return ev


def record_epoch_raised(db: Session, user_id: str, epoch: int) -> RevocationEvent:
    ev = _event(KIND_EPOCH_RAISED, user_id, epoch=int(epoch))
    db.add(ev)
    return ev


# ---- the pre-M3 store ------------------------------------------------------------------------

def _legacy_store() -> Redis:
    return Redis.from_url(settings.auth_epoch_redis_url or settings.redis_url,
                          decode_responses=True, socket_connect_timeout=2, socket_timeout=2,
                          retry=Retry(NoBackoff(), 0))


def fence_legacy_store(client: Optional[Redis] = None) -> str:
    """Delete the pre-M3 checkpoint so no un-upgraded commerce / InSAR instance can accept a
    token. Returns "removed", "absent", or "unreachable" (then nothing could have been read
    from it either). Never raises: no decision of this version depends on it."""
    try:
        removed = (client or _legacy_store()).delete(LEGACY_CHECKPOINT_KEY)
    except RedisError as exc:
        logger.warning("legacy_store.fence_unreachable err=%s", type(exc).__name__)
        return "unreachable"
    if removed:
        logger.warning("legacy_store.checkpoint_removed — a pre-M3 commerce / InSAR instance "
                       "reading this store now refuses every token until it is upgraded")
        return "removed"
    return "absent"


def legacy_store_status(client: Optional[Redis] = None) -> str:
    """"absent" (fenced), "PRESENT" (a pre-M3 instance could still trust stale markers — fence
    it), or "unreachable"."""
    try:
        present = (client or _legacy_store()).exists(LEGACY_CHECKPOINT_KEY)
    except RedisError:
        return "unreachable"
    return "PRESENT" if present else "absent"


# ---- runbook ---------------------------------------------------------------------------------

def session_report(db: Session, sid: str) -> dict:
    """Is this session refused everywhere? It is iff it is revoked in the database (or its
    account's epoch moved past every token naming it): every service decides from that read."""
    from PE.weespas.models.auth_session import AuthSession
    row = db.get(AuthSession, sid)
    ev = (db.query(RevocationEvent).filter(RevocationEvent.kind == KIND_SESSION_REVOKED,
                                           RevocationEvent.sid == sid).first())
    return {
        "sid": sid, "exists": row is not None,
        "revoked_at": None if not row or not row.revoked_at else _aware(row.revoked_at).isoformat(),
        "revocation_recorded": ev is not None,
        # Weespas, commerce and InSAR all refuse a revoked (or unknown) session on their next
        # decision: there is no downstream copy that could lag.
        "refused_everywhere": row is None or row.revoked_at is not None,
    }


def stats(db: Session) -> dict:
    """Counts only — no tokens, no session ids."""
    from sqlalchemy import func
    since = _now() - timedelta(hours=1)
    by_kind = dict(db.query(RevocationEvent.kind, func.count(RevocationEvent.id))
                   .filter(RevocationEvent.created_at >= since)
                   .group_by(RevocationEvent.kind).all())
    return {"revocations_last_hour": {KIND_SESSION_REVOKED: int(by_kind.get(KIND_SESSION_REVOKED, 0)),
                                      KIND_EPOCH_RAISED: int(by_kind.get(KIND_EPOCH_RAISED, 0))}}


def cleanup(db: Session, *, older_than_days: int, batch: int = 1000) -> int:
    """Delete log rows older than `older_than_days` (operator-run: retention is a policy
    decision, not a correctness one — no decision reads this table)."""
    cutoff = _now() - timedelta(days=int(older_than_days))
    ids = [i for (i,) in db.query(RevocationEvent.id).filter(RevocationEvent.created_at < cutoff)
           .order_by(RevocationEvent.id).limit(batch).all()]
    if ids:
        db.query(RevocationEvent).filter(RevocationEvent.id.in_(ids)).delete(synchronize_session=False)
    db.commit()
    return len(ids)
