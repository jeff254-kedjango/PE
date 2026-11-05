"""Per-device sessions: creation at sign-in, revocation, and the device list.

Authority. `auth_sessions` in the Weespas database is the ONLY source of truth, for all three
services: every protected request on Weespas, commerce and InSAR is decided against it by the
session authority (services/session_authority.py) — there is no downstream copy. A revoked row
is never reactivated (the database refuses it: models/auth_invariants.py); signing in again
creates a new session.

A revocation is enforced everywhere at its COMMIT. `revoke` therefore reports a revocation only
once the commit is known to have happened, and an uncertain commit is re-read from the database
before anything is reported (Revocation.outcome).

Independent of the account epoch: nothing here touches users.auth_epoch.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional

from dataclasses import dataclass

from sqlalchemy import update as sa_update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from PE.weespas.models.auth_session import AuthSession
from PE.weespas.services.session_authority import token_sid  # noqa: F401  (re-exported)

logger = logging.getLogger(__name__)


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
    return row


# ---- listing / revocation ---------------------------------------------------------------

def list_active(db: Session, user_id: str) -> list[AuthSession]:
    return (db.query(AuthSession)
            .filter(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
            .order_by(AuthSession.last_seen_at.desc(), AuthSession.created_at.desc())
            .all())


# Revocation outcomes.
REVOKED = "revoked"            # committed: refused by every service from that commit on
NOT_REVOKED = "not_revoked"    # the database did not record it: the session is still active
UNKNOWN = "unknown"            # the commit's outcome could not be established (retry is safe)


@dataclass
class Revocation:
    """Outcome of revoking one session. `found` False → not one of the caller's sessions.
    `outcome` REVOKED only when the revocation is known to be committed — the instant from which
    Weespas, commerce and InSAR all refuse the session (there is nothing left to deliver)."""
    found: bool
    outcome: Optional[str] = None
    newly_revoked: bool = False


def _recheck_committed(bind, sid: str) -> Optional[bool]:
    """After a failed commit: is the session revoked in the database? Read in a NEW session —
    a new connection from the same pool (the request's may be the broken one). None if it
    cannot be read."""
    db = Session(bind=bind)
    try:
        revoked_at = db.query(AuthSession.revoked_at).filter(AuthSession.id == sid).scalar()
        return revoked_at is not None
    except SQLAlchemyError:
        return None
    finally:
        db.close()


def revoke(db: Session, user_id: str, sid: str) -> Revocation:
    """Revoke ONE session of `user_id`.

    The revocation and its log record commit in ONE transaction; from that commit every
    service's next decision refuses the session. A commit that raises is not assumed to have
    failed (the server may have committed and the acknowledgement been lost): the row is
    re-read on a fresh connection, and the outcome is REVOKED / NOT_REVOKED as the database
    says, or UNKNOWN if it cannot be read — never reported as revoked without evidence.

    Repeating the call is safe: an already-revoked session is not revoked again (its timestamp
    and record are kept) and the call reports REVOKED. 404-equivalent (found=False) for an id
    that is not one of the caller's, whether someone else's or nonexistent."""
    from PE.weespas.services import revocation_outbox as log
    from PE.weespas.models.revocation_outbox import KIND_SESSION_REVOKED, RevocationEvent

    if not isinstance(sid, str) or not (1 <= len(sid) <= 36):
        return Revocation(found=False)
    try:
        row = db.get(AuthSession, sid)
    except SQLAlchemyError:
        db.rollback()
        return Revocation(found=True, outcome=UNKNOWN)   # nothing attempted; state not readable
    if row is None or row.user_id != user_id:
        return Revocation(found=False)

    newly = False
    bind = db.get_bind()
    try:
        # Conditional UPDATE: of concurrent revocations of one row exactly one changes it (the
        # others wait for its row lock, then match nothing) and only that one adds the record.
        changed = (db.query(AuthSession)
                   .filter(AuthSession.id == sid, AuthSession.user_id == user_id,
                           AuthSession.revoked_at.is_(None))
                   .update({AuthSession.revoked_at: datetime.now(timezone.utc)},
                           synchronize_session=False))
        if changed:
            log.record_session_revoked(db, user_id, sid)
            newly = True
        else:
            # Already revoked. A session revoked before the log existed (and not covered by
            # the migration backfill) gets its record now.
            has_event = db.query(RevocationEvent.id).filter(
                RevocationEvent.kind == KIND_SESSION_REVOKED, RevocationEvent.sid == sid).first()
            if not has_event:
                log.record_session_revoked(db, user_id, sid)
        db.commit()
    except IntegrityError:
        # Only the backfill path can collide (two retries for a pre-log revocation both adding
        # its record): the unique index kept ONE — and the session is revoked either way.
        db.rollback()
        revoked = _recheck_committed(bind, sid)
        if revoked is None:
            return Revocation(found=True, outcome=UNKNOWN)
        if not revoked:
            raise
    except SQLAlchemyError:
        try:
            db.rollback()
        except SQLAlchemyError:
            pass
        revoked = _recheck_committed(bind, sid)
        outcome = UNKNOWN if revoked is None else (REVOKED if revoked else NOT_REVOKED)
        logger.error("auth_session.revoke_commit_failed user_id=%s sid=%s outcome=%s",
                     user_id, sid, outcome, exc_info=True)
        return Revocation(found=True, outcome=outcome)
    logger.info("auth_session.revoked user_id=%s sid=%s newly=%s", user_id, sid, newly)
    return Revocation(found=True, outcome=REVOKED, newly_revoked=newly)


def revocation_status(db: Session, user_id: str, sid: str) -> Optional[dict]:
    """{"status": "active"} or {"status": "revoked"} for one of the caller's sessions, as of
    this read of the database; None if it is not one of theirs."""
    if not isinstance(sid, str) or not (1 <= len(sid) <= 36):
        return None
    row = db.get(AuthSession, sid)
    if row is None or row.user_id != user_id:
        return None
    return {"status": "revoked" if row.revoked_at is not None else "active"}


def end_other_sessions(db: Session, user_id: str, keep_sid: Optional[str]) -> list[str]:
    """Mark every OTHER active session of the account ended — the bookkeeping half of an
    account-wide revocation (the epoch bump is what kills their tokens) — and add an outbox
    event for each, in the caller's transaction: all of it takes effect with its commit, or
    none of it. Conditional (revoked_at IS NULL), so a session concurrently revoked on its own
    keeps its single record. Returns the ended session ids."""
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
