"""Durable, recoverable propagation of revocations to the store commerce / InSAR read.

The database is the source of truth. Redis is only where commerce and InSAR (which cannot read
the Weespas database) look a revocation up, so this module's job is to make Redis agree with
the database — and to make commerce / InSAR REFUSE whenever that agreement is not established.

1. Outbox. A revocation and its event commit together (`record_session_revoked`,
   `record_epoch_raised` add the event to the caller's transaction). A committed revocation
   therefore always has a durable "still to publish" record; a crash at any later point
   leaves an unpublished (or unacknowledged) event that a worker picks up.

2. Publishing. A worker claims pending events with a lease (`FOR UPDATE SKIP LOCKED`, then
   `locked_until`), applies each to Redis with ONE Lua script, and only then marks it
   published. Applying is idempotent (a tombstone SET; an epoch compare-and-raise), so a
   duplicate delivery — two workers, a lease that expired mid-publish, a crash between the
   Redis write and the acknowledgement — is harmless. A failed attempt is retried with capped
   exponential backoff and jitter, forever; an event is never discarded, and one that keeps
   failing is reported as stuck (health endpoint, logs).

3. Knowing the store is whole. Every applied event increments `pe:auth_store:seq` inside the
   same script, and the acknowledgement records (store incarnation, seq). The worker refreshes
   the short-lived checkpoint key `pe:auth_store:checkpoint` — which commerce and InSAR
   REQUIRE before honouring any token — only through an atomic compare in Redis: the store's
   incarnation is the one the database trusts AND its seq is at least the highest
   acknowledged seq of that incarnation, AND no event has been pending longer than
   auth_store_max_pending_age_s. A flushed store (no incarnation), a store restarted empty,
   or one restored from an older snapshot (lower seq, or an older incarnation) fails the
   compare: the checkpoint is deleted (commerce / InSAR refuse with 503) and the worker
   recovers — new incarnation, replay of every retained event, then the checkpoint again.
   A restored snapshot also restores its old checkpoint, but with its original absolute
   expiry, so it is already expired (or expires within auth_store_checkpoint_ttl_s).

4. Retention. Events are kept for `retention_seconds()` — the longest downstream-token
   lifetime plus a margin. After that every credential the event protects against has
   expired, so it is no longer needed for replay. Pending events are never deleted.
"""
from __future__ import annotations

import logging
import os
import random
import socket
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional

from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import RedisError
from redis.exceptions import TimeoutError as RedisTimeoutError
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session

from PE.weespas.core.config import settings
from PE.weespas.models.revocation_outbox import (
    KIND_EPOCH_RAISED, KIND_SESSION_REVOKED, AuthStoreState, RevocationEvent, RevocationWorker,
)

logger = logging.getLogger(__name__)

SESSION_PREFIX = "pe:auth_session:"
EPOCH_PREFIX = "pe:auth_epoch:"
SEQ_KEY = "pe:auth_store:seq"
INCARNATION_KEY = "pe:auth_store:incarnation"
CHECKPOINT_KEY = "pe:auth_store:checkpoint"
CHECKPOINT_VALUE = "ok"

COMPLETE = "complete"
PENDING = "pending"

# Apply one event; return {incarnation|false, seq}. Expiry is ABSOLUTE (event time + retention)
# so a replay never extends a key's life, and uses the store's own clock.
_APPLY = """
local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
local remaining = tonumber(ARGV[3]) - now
if ARGV[1] == 'session_revoked' then
  if remaining > 0 then
    redis.call('SET', KEYS[1], 'revoked', 'PX', remaining)
  else
    redis.call('DEL', KEYS[1])
  end
elseif ARGV[1] == 'epoch_raised' then
  local cur = tonumber(redis.call('GET', KEYS[1]) or '-1')
  local new = tonumber(ARGV[2])
  if cur == nil or new > cur then
    if remaining > 0 then
      redis.call('SET', KEYS[1], ARGV[2], 'PX', remaining)
    end
  elseif remaining > 0 then
    local pttl = redis.call('PTTL', KEYS[1])
    if pttl >= 0 and pttl < remaining then
      redis.call('PEXPIRE', KEYS[1], remaining)
    end
  end
else
  return redis.error_reply('unknown event kind')
end
local seq = redis.call('INCR', KEYS[2])
local inc = redis.call('GET', KEYS[3])
return {inc, seq}
"""

# Refresh the checkpoint only if the store is the trusted incarnation and holds every
# acknowledged write; otherwise make sure no checkpoint is left.
_CHECKPOINT = """
local inc = redis.call('GET', KEYS[2])
local seq = tonumber(redis.call('GET', KEYS[1]) or '0')
if inc and inc == ARGV[1] and seq and seq >= tonumber(ARGV[2]) then
  redis.call('SET', KEYS[3], ARGV[4], 'PX', ARGV[3])
  return 1
end
redis.call('DEL', KEYS[3])
return 0
"""

# Start a new incarnation: from here on only writes that land in it count.
_NEW_INCARNATION = """
redis.call('DEL', KEYS[3])
redis.call('SET', KEYS[2], ARGV[1])
redis.call('SET', KEYS[1], 0)
return 1
"""


# ---- configuration ---------------------------------------------------------------------

def retention_seconds() -> int:
    """How long an event (and the tombstone / epoch key it writes) must outlive its
    revocation: the longest-lived credential minted before it, plus a margin that also
    absorbs clock skew between services."""
    longest_min = max(int(settings.commerce_token_ttl_min),
                      int(settings.insar_telemetry_token_ttl_min),
                      int(settings.access_token_expire_minutes))
    return longest_min * 60 + 3600


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _redis():
    from PE.weespas.services import session_service
    return session_service._redis()


def backoff_seconds(attempts: int) -> float:
    """Exponential, capped, with full jitter in [50%, 100%] so failing events spread out."""
    raw = float(settings.revocation_retry_base_s) * (2 ** max(0, attempts - 1))
    return min(float(settings.revocation_retry_max_s), raw) * random.uniform(0.5, 1.0)


# ---- recording (inside the revoking transaction) -----------------------------------------

def record_session_revoked(db: Session, user_id: str, sid: str) -> RevocationEvent:
    now = _now()
    ev = RevocationEvent(kind=KIND_SESSION_REVOKED, user_id=user_id, sid=sid, created_at=now,
                         attempts=0, next_attempt_at=now)
    db.add(ev)
    return ev


def record_epoch_raised(db: Session, user_id: str, epoch: int) -> RevocationEvent:
    now = _now()
    ev = RevocationEvent(kind=KIND_EPOCH_RAISED, user_id=user_id, epoch=int(epoch),
                         created_at=now, attempts=0, next_attempt_at=now)
    db.add(ev)
    return ev


# ---- applying one event to the store ---------------------------------------------------------

def _target_key(ev) -> str:
    if ev.kind == KIND_SESSION_REVOKED:
        return f"{SESSION_PREFIX}{ev.sid}"
    return f"{EPOCH_PREFIX}{ev.user_id}"


def _expire_at_ms(ev) -> int:
    return int((_aware(ev.created_at).timestamp() + retention_seconds()) * 1000)


def apply_to_store(client, ev) -> tuple[Optional[str], int]:
    """Write one event (idempotent). Returns (incarnation or None, write seq). Raises RedisError."""
    inc, seq = client.eval(_APPLY, 3, _target_key(ev), SEQ_KEY, INCARNATION_KEY,
                           ev.kind, str(ev.epoch if ev.epoch is not None else ""), _expire_at_ms(ev))
    return inc, int(seq)


def _ack(db: Session, event_id: int, inc: Optional[str], seq: int) -> bool:
    res = db.execute(
        update(RevocationEvent)
        .where(RevocationEvent.id == event_id, RevocationEvent.published_at.is_(None))
        .values(published_at=_now(), redis_incarnation=inc, redis_write_seq=seq,
                locked_by=None, locked_until=None, last_error=None)
    )
    db.commit()
    return res.rowcount == 1


def _record_failure(db: Session, event_id: int, attempts: int, err: BaseException,
                    *, retry_now: bool = False) -> None:
    delay = 0.0 if retry_now else backoff_seconds(attempts)
    db.execute(
        update(RevocationEvent)
        .where(RevocationEvent.id == event_id, RevocationEvent.published_at.is_(None))
        .values(last_error=f"{type(err).__name__}: {err}"[:500],
                next_attempt_at=_now() + timedelta(seconds=delay),
                locked_by=None, locked_until=None)
    )
    db.commit()


def _log_published(ev, worker: str) -> None:
    latency = (_now() - _aware(ev.created_at)).total_seconds()
    logger.info("revocation.published event_id=%s kind=%s user_id=%s sid=%s attempts=%s "
                "latency_s=%.3f by=%s", ev.id, ev.kind, ev.user_id, ev.sid, ev.attempts,
                latency, worker)


# ---- request-path fast publish ----------------------------------------------------------

def publish_now(db: Session, event_ids: Iterable[int]) -> str:
    """Try to publish these (just committed) events immediately, from the request. Returns
    COMPLETE only if every one is acknowledged; otherwise PENDING (the worker finishes them).
    Never raises for a store failure — the revocation is already durable."""
    ids = [i for i in event_ids if i is not None]
    if not ids:
        return COMPLETE
    state = COMPLETE
    store_down = False
    rows = db.query(RevocationEvent).filter(RevocationEvent.id.in_(ids)).all()
    for ev in rows:
        if ev.published_at is not None:
            continue
        if store_down:            # already unreachable: don't make the caller wait again per event
            state = PENDING
            continue
        try:
            inc, seq = apply_to_store(_redis(), ev)
        except RedisError as exc:
            store_down = isinstance(exc, (RedisConnectionError, RedisTimeoutError))
            logger.warning("revocation.publish_deferred event_id=%s kind=%s sid=%s err=%s",
                           ev.id, ev.kind, ev.sid, type(exc).__name__)
            db.execute(update(RevocationEvent)
                       .where(RevocationEvent.id == ev.id, RevocationEvent.published_at.is_(None))
                       .values(attempts=RevocationEvent.attempts + 1, last_attempt_at=_now(),
                               last_error=f"{type(exc).__name__}: {exc}"[:500]))
            db.commit()
            state = PENDING
            continue
        _ack(db, ev.id, inc, seq)
        _log_published(ev, "request")
    return state


def propagation_of(db: Session, event_ids: Iterable[int]) -> str:
    ids = [i for i in event_ids if i is not None]
    if not ids:
        return COMPLETE
    pending = (db.query(func.count(RevocationEvent.id))
               .filter(RevocationEvent.id.in_(ids), RevocationEvent.published_at.is_(None)).scalar())
    return PENDING if pending else COMPLETE


def pending_epoch_events(db: Session, user_id: str) -> list[int]:
    return [i for (i,) in db.query(RevocationEvent.id).filter(
        RevocationEvent.user_id == user_id, RevocationEvent.kind == KIND_EPOCH_RAISED,
        RevocationEvent.published_at.is_(None)).all()]


# ---- worker: claiming and draining -----------------------------------------------------

def claim(db: Session, worker_id: str, limit: int = 100) -> list[RevocationEvent]:
    """Lease up to `limit` due events. Postgres: rows another worker holds are skipped, not
    waited on; a lease that expired (its worker died) is claimable again."""
    now = _now()
    q = (select(RevocationEvent)
         .where(RevocationEvent.published_at.is_(None),
                RevocationEvent.next_attempt_at <= now,
                or_(RevocationEvent.locked_until.is_(None), RevocationEvent.locked_until < now))
         .order_by(RevocationEvent.id)
         .limit(limit)
         .with_for_update(skip_locked=True))
    rows = list(db.execute(q).scalars().all())
    for ev in rows:
        ev.locked_by = worker_id
        ev.locked_until = now + timedelta(seconds=int(settings.revocation_lease_s))
        ev.attempts = (ev.attempts or 0) + 1
        ev.last_attempt_at = now
    db.commit()
    return rows


@dataclass
class DrainResult:
    claimed: int = 0
    published: int = 0
    failed: int = 0


class StoreUnreachable(Exception):
    """The store could not be reached while draining. Not the events' fault: the batch was
    released for immediate retry (no per-event backoff); the worker backs off as a whole."""


def _release_for_outage(db: Session, ids: list[int], err: BaseException) -> None:
    """Return claimed events to the queue as if not attempted: due now, unlocked, the claim's
    attempt not counted. An outage is visible through the health endpoint and the worker's
    heartbeat — it must neither delay these events once the store is back nor mark them stuck."""
    if not ids:
        return
    db.execute(
        update(RevocationEvent)
        .where(RevocationEvent.id.in_(ids), RevocationEvent.published_at.is_(None))
        .values(locked_by=None, locked_until=None, next_attempt_at=_now(),
                attempts=func.greatest(RevocationEvent.attempts - 1, 0)
                if db.bind.dialect.name == "postgresql" else RevocationEvent.attempts - 1,
                last_error=f"store unreachable: {type(err).__name__}"[:500])
    )
    db.commit()


def drain_once(db: Session, worker_id: str, *, limit: int = 100, client=None,
               _after_apply=None) -> DrainResult:
    """Claim a batch and publish each event. A store failure on one event is recorded on that
    event (backoff) and the rest of the batch continues. Events of a batch interrupted by a
    crash keep their lease until it expires and are then claimed again — never lost."""
    out = DrainResult()
    rows = claim(db, worker_id, limit)
    out.claimed = len(rows)
    client = client or _redis()
    for n, ev in enumerate(rows):
        try:
            inc, seq = apply_to_store(client, ev)
        except (RedisConnectionError, RedisTimeoutError) as exc:
            _release_for_outage(db, [e.id for e in rows[n:]], exc)
            logger.warning("revocation.store_unreachable released=%s err=%s", len(rows) - n,
                           type(exc).__name__)
            raise StoreUnreachable(str(exc)) from exc
        except RedisError as exc:          # the store answered and refused THIS event
            out.failed += 1
            _record_failure(db, ev.id, ev.attempts, exc)
            level = logging.ERROR if ev.attempts >= settings.revocation_stuck_after_attempts else logging.WARNING
            logger.log(level, "revocation.publish_failed event_id=%s kind=%s user_id=%s sid=%s "
                       "attempts=%s stuck=%s err=%s", ev.id, ev.kind, ev.user_id, ev.sid,
                       ev.attempts, ev.attempts >= settings.revocation_stuck_after_attempts,
                       type(exc).__name__)
            continue
        if _after_apply is not None:      # test seam: crash between the write and the ack
            _after_apply(ev)
        _ack(db, ev.id, inc, seq)
        out.published += 1
        _log_published(ev, worker_id)
    return out


# ---- worker: verifying the store, checkpoint, recovery ----------------------------------------

def _state(db: Session, *, lock: bool = False, nowait: bool = False) -> AuthStoreState:
    q = select(AuthStoreState).where(AuthStoreState.id == 1)
    if lock:
        q = q.with_for_update(nowait=nowait)
    row = db.execute(q).scalars().first()
    if row is None:
        db.add(AuthStoreState(id=1))
        try:
            db.commit()
        except Exception:
            db.rollback()          # another worker created it concurrently
        row = db.execute(q).scalars().first()
    return row


def _min_seq(db: Session, incarnation: Optional[str]) -> int:
    if not incarnation:
        return 0
    v = (db.query(func.max(RevocationEvent.redis_write_seq))
         .filter(RevocationEvent.redis_incarnation == incarnation,
                 RevocationEvent.published_at.isnot(None)).scalar())
    return int(v or 0)


def oldest_pending_age_s(db: Session) -> Optional[float]:
    oldest = (db.query(func.min(RevocationEvent.created_at))
              .filter(RevocationEvent.published_at.is_(None)).scalar())
    return None if oldest is None else max(0.0, (_now() - _aware(oldest)).total_seconds())


def _checkpoint(client, incarnation: str, min_seq: int) -> bool:
    return bool(client.eval(_CHECKPOINT, 3, SEQ_KEY, INCARNATION_KEY, CHECKPOINT_KEY,
                            incarnation, min_seq, int(settings.auth_store_checkpoint_ttl_s) * 1000,
                            CHECKPOINT_VALUE))


def retained_events(db: Session) -> list[RevocationEvent]:
    since = _now() - timedelta(seconds=retention_seconds())
    return (db.query(RevocationEvent).filter(RevocationEvent.created_at >= since)
            .order_by(RevocationEvent.id).all())


def recover(db: Session, reason: str, *, client=None, worker_id: str = "?") -> Optional[int]:
    """Rebuild the store from the database: a NEW incarnation (commerce / InSAR refuse while
    it is built: the checkpoint is deleted first), then every retained event replayed, then the
    incarnation recorded as trusted. One worker at a time (row lock on auth_store_state);
    another worker already doing it is not waited for. Returns the number of events replayed,
    or None if skipped because another worker holds the recovery."""
    client = client or _redis()
    try:
        state = _state(db, lock=True, nowait=True)
    except Exception:
        db.rollback()
        logger.info("auth_store.recovery_skipped reason=another worker is recovering")
        return None
    # Re-check under the lock: another worker may have just finished.
    if state.incarnation and _checkpoint(client, state.incarnation, _min_seq(db, state.incarnation)):
        db.commit()
        return 0
    new_inc = str(uuid.uuid4())
    logger.warning("auth_store.recovery_started reason=%s new_incarnation=%s by=%s",
                   reason, new_inc, worker_id)
    client.eval(_NEW_INCARNATION, 3, SEQ_KEY, INCARNATION_KEY, CHECKPOINT_KEY, new_inc)
    events = retained_events(db)
    pipe = client.pipeline(transaction=False)
    for ev in events:
        pipe.eval(_APPLY, 3, _target_key(ev), SEQ_KEY, INCARNATION_KEY, ev.kind,
                  str(ev.epoch if ev.epoch is not None else ""), _expire_at_ms(ev))
    pipe.execute()
    now = _now()
    state.incarnation = new_inc
    state.established_at = now
    state.last_recovery_at = now
    state.last_recovery_reason = reason[:200]
    state.last_recovery_events = len(events)
    db.commit()
    logger.warning("auth_store.recovery_completed incarnation=%s events_replayed=%s by=%s",
                   new_inc, len(events), worker_id)
    return len(events)


@dataclass
class StoreCheck:
    status: str            # "verified" | "recovered" | "pending_overdue" | "recovering_elsewhere" | "unverified"
    checkpoint: bool
    detail: str = ""


def verify_and_checkpoint(db: Session, *, client=None, worker_id: str = "?") -> StoreCheck:
    """Refresh the checkpoint if (and only if) the store is safe to trust; recover it if not.
    Raises RedisError if the store cannot be reached at all (then no checkpoint can be written
    either, and the existing one runs out within auth_store_checkpoint_ttl_s)."""
    client = client or _redis()
    overdue = oldest_pending_age_s(db)
    if overdue is not None and overdue > float(settings.auth_store_max_pending_age_s):
        client.delete(CHECKPOINT_KEY)
        logger.error("auth_store.checkpoint_withheld reason=pending_overdue oldest_pending_age_s=%.1f",
                     overdue)
        return StoreCheck("pending_overdue", False, f"oldest pending event {overdue:.0f}s old")
    state = _state(db)
    db.commit()
    if state.incarnation and _checkpoint(client, state.incarnation, _min_seq(db, state.incarnation)):
        return StoreCheck("verified", True)
    reason = ("no trusted incarnation yet" if not state.incarnation
              else "store is not the trusted incarnation or is missing acknowledged writes")
    logger.warning("auth_store.unverified reason=%s", reason)
    replayed = recover(db, reason, client=client, worker_id=worker_id)
    if replayed is None:
        return StoreCheck("recovering_elsewhere", False)
    state = _state(db)
    db.commit()
    ok = bool(state.incarnation) and _checkpoint(client, state.incarnation, _min_seq(db, state.incarnation))
    return StoreCheck("recovered" if ok else "unverified", ok, f"replayed {replayed} events")


# ---- cleanup ---------------------------------------------------------------------------------

def cleanup(db: Session, *, batch: int = 1000) -> int:
    """Delete PUBLISHED events older than retention + 1 h, and stale worker rows. Never a
    pending event, never one still inside the replay window."""
    cutoff = _now() - timedelta(seconds=retention_seconds() + 3600)
    ids = [i for (i,) in db.query(RevocationEvent.id)
           .filter(RevocationEvent.published_at.isnot(None), RevocationEvent.created_at < cutoff)
           .order_by(RevocationEvent.id).limit(batch).all()]
    if ids:
        db.query(RevocationEvent).filter(RevocationEvent.id.in_(ids)).delete(synchronize_session=False)
    db.query(RevocationWorker).filter(
        RevocationWorker.last_heartbeat_at < _now() - timedelta(days=7)).delete(synchronize_session=False)
    db.commit()
    if ids:
        logger.info("revocation.cleanup deleted_events=%s", len(ids))
    return len(ids)


# ---- heartbeats and stats -------------------------------------------------------------------

def new_worker_id(kind: str = "worker") -> str:
    return f"{kind}-{socket.gethostname()[:40]}-{os.getpid()}-{uuid.uuid4().hex[:8]}"


def heartbeat(db: Session, worker_id: str, *, ok: Optional[bool], error: Optional[str] = None,
              published: int = 0, started_at: Optional[datetime] = None) -> None:
    now = _now()
    row = db.get(RevocationWorker, worker_id)
    if row is None:
        row = RevocationWorker(worker_id=worker_id, hostname=socket.gethostname()[:255],
                               pid=os.getpid(), started_at=started_at or now, last_heartbeat_at=now,
                               events_published=0)
        db.add(row)
    row.last_heartbeat_at = now
    row.last_cycle_ok = ok
    row.last_error = (error or None) and error[:500]
    row.events_published = int(row.events_published or 0) + int(published)
    db.commit()


def stats(db: Session, *, client=None) -> dict:
    """Everything the health endpoint and the runbook need — counts and ages, no secrets."""
    now = _now()
    pending = db.query(func.count(RevocationEvent.id)).filter(RevocationEvent.published_at.is_(None)).scalar()
    stuck = (db.query(func.count(RevocationEvent.id))
             .filter(RevocationEvent.published_at.is_(None),
                     RevocationEvent.attempts >= settings.revocation_stuck_after_attempts).scalar())
    oldest = oldest_pending_age_s(db)
    hour_ago = now - timedelta(hours=1)
    recent = (db.query(RevocationEvent.created_at, RevocationEvent.published_at)
              .filter(RevocationEvent.published_at.isnot(None), RevocationEvent.published_at >= hour_ago).all())
    lat = sorted((_aware(p) - _aware(c)).total_seconds() for c, p in recent)
    alive_after = now - timedelta(seconds=int(settings.revocation_worker_stale_after_s))
    workers = db.query(RevocationWorker).filter(RevocationWorker.last_heartbeat_at >= alive_after).all()
    state = db.get(AuthStoreState, 1)
    out = {
        "pending_events": int(pending or 0),
        "stuck_events": int(stuck or 0),
        "oldest_pending_age_s": None if oldest is None else round(oldest, 1),
        "published_last_hour": len(lat),
        "propagation_latency_s": None if not lat else {
            "p50": round(lat[len(lat) // 2], 3), "p95": round(lat[min(len(lat) - 1, int(len(lat) * 0.95))], 3),
            "max": round(lat[-1], 3)},
        "workers_alive": len(workers),
        "workers_last_cycle_ok": sum(1 for w in workers if w.last_cycle_ok),
        "store_incarnation": state.incarnation if state else None,
        "last_recovery": None if not (state and state.last_recovery_at) else {
            "at": _aware(state.last_recovery_at).isoformat(), "reason": state.last_recovery_reason,
            "events_replayed": state.last_recovery_events},
    }
    try:
        c = client or _redis()
        cp, inc = c.mget(CHECKPOINT_KEY, INCARNATION_KEY)
        out["redis"] = "ok"
        out["store_checkpoint"] = "valid" if cp == CHECKPOINT_VALUE else "missing"
        out["store_matches_trusted_incarnation"] = bool(state and inc and inc == state.incarnation)
    except RedisError as exc:
        out["redis"] = f"unavailable ({type(exc).__name__})"
        out["store_checkpoint"] = "unknown"
        out["store_matches_trusted_incarnation"] = False
    return out


def session_report(db: Session, sid: str, *, client=None) -> dict:
    """Runbook helper: has this session's revocation reached the store?"""
    from PE.weespas.models.auth_session import AuthSession
    row = db.get(AuthSession, sid)
    ev = (db.query(RevocationEvent).filter(RevocationEvent.kind == KIND_SESSION_REVOKED,
                                           RevocationEvent.sid == sid).first())
    out = {"sid": sid, "exists": row is not None,
           "revoked_at": None if not row or not row.revoked_at else _aware(row.revoked_at).isoformat(),
           "event": None if not ev else {
               "id": ev.id, "published": ev.published_at is not None, "attempts": ev.attempts,
               "last_error": ev.last_error}}
    try:
        out["store_marker"] = (client or _redis()).get(f"{SESSION_PREFIX}{sid}")
    except RedisError as exc:
        out["store_marker"] = f"unavailable ({type(exc).__name__})"
    out["enforced_downstream"] = bool(row and row.revoked_at and out["store_marker"] != "active")
    return out
