"""The session authority: may this token's session act, decided against the database NOW.

Every protected request on all three services ends here — Weespas' own routes through
get_current_user / require_insar_telemetry_token, commerce and InSAR through
POST /internal/auth/introspect (routers/internal_auth.py). Nothing else authorizes a session:
there is no cache, no Redis marker and no copy that could be stale (SECURITY.md §11.12).

Linearization point. A revocation takes effect at the COMMIT of the transaction that sets
`auth_sessions.revoked_at` (one device) or advances `users.auth_epoch` (account-wide — that
transaction also ends the account's other sessions). A decision is ONE SQL statement on the
PRIMARY under READ COMMITTED, whose snapshot is taken when the statement starts: it sees every
transaction committed before that instant. So a decision whose statement starts after the
revocation commit refuses the session — on every service, with no other step in between — and
one that started before it is an in-flight request (SECURITY.md lists what such a request can
still do).

Both revocations are permanent, and the database enforces that (triggers, migration
d7e8f9a0b1c2): a revoked_at is never cleared or moved, an epoch never decreases, a session never
changes owner. Signing in again creates a NEW session; minting a token checks the session but
writes nothing that a later decision trusts. So no interleaving of sign-in, mint, revocation or
retry can make a revoked session acceptable again: the next decision reads the same refusal.

Failures. A decision that cannot be taken — database unreachable, pool exhausted, statement
timeout, a standby instead of the primary — raises AuthorityUnavailable (503 to the caller),
never a positive answer.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import and_, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, noload

from PE.weespas.core.config import settings
from PE.weespas.core.database import STATEMENT_BOUNDED
from PE.weespas.models.auth_session import AuthSession
from PE.weespas.models.user import User

logger = logging.getLogger(__name__)

# Reasons a session is refused (logged; the HTTP layers map them to their own opaque 401s).
INVALID = "invalid"            # malformed claims
UNKNOWN_ACCOUNT = "unknown_account"   # no such account, or deactivated
REVOKED = "revoked"            # session revoked / unknown / another account's, or epoch moved on
UNVERIFIED = "unverified"      # account never proved its phone


class SessionRejected(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class AuthorityUnavailable(Exception):
    """The decision could not be taken. Never a reason to admit: callers answer 503."""


@dataclass(frozen=True)
class Decision:
    user: User
    session: Optional[AuthSession]   # None only for an admitted session-less legacy token


def legacy_window_open(now: Optional[datetime] = None) -> bool:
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


def token_epoch(payload: dict) -> Optional[int]:
    """The `ae` claim (0 when absent: minted before epochs existed); None when malformed."""
    claim = payload.get("ae", 0)
    if isinstance(claim, bool) or not isinstance(claim, int) or claim < 0:
        return None
    return claim


def _needs_decision_bound(db: Session) -> bool:
    """PostgreSQL, and the session's connections do not already carry a statement_timeout
    (the authority pool's do: core/database.make_authority_engine)."""
    bind = db.get_bind()
    return bind.dialect.name == "postgresql" and \
        not bind.get_execution_options().get(STATEMENT_BOUNDED, False)


def decide(db: Session, payload: dict, *, load_roles: bool = True) -> Decision:
    """Authorize the session a verified token names. Raises SessionRejected or
    AuthorityUnavailable; returns the account (and its session) only when, as of this single
    read of the primary, the account is active and phone-verified, the token's epoch is the
    account's current one, and its session exists, belongs to the account and is not revoked.

    `load_roles` False skips the account's role rows (a second, unrelated read the
    introspection answer does not need); the decision itself is the one statement either way."""
    sub = payload.get("sub")
    epoch = token_epoch(payload)
    if not isinstance(sub, str) or not sub or len(sub) > 64 or epoch is None:
        raise SessionRejected(INVALID)
    try:
        sid = token_sid(payload)
    except ValueError:
        raise SessionRejected(INVALID)

    # ONE statement: account and session from the same snapshot. populate_existing so an
    # object already in this Session's identity map is overwritten with what was just read.
    q = select(User, AuthSession) if sid else select(User)
    if sid:
        q = q.outerjoin(AuthSession, and_(AuthSession.id == sid, AuthSession.user_id == User.id))
    q = q.where(User.id == sub).execution_options(populate_existing=True)
    if not load_roles:
        q = q.options(noload(User._role_rows))
    bound = _needs_decision_bound(db)
    try:
        if bound:
            # The request pool has no statement_timeout (its other queries must not inherit
            # one), so bound THIS statement, transaction-locally, and restore the default for
            # whatever the request runs next. A decision blocked behind a lock (DDL on users /
            # auth_sessions) is then a 503 in bounded time, as on the authority pool — not a
            # request, and a threadpool thread, held for as long as the lock is.
            db.execute(text("SELECT set_config('statement_timeout', :ms, true)"),
                       {"ms": str(int(settings.authority_db_statement_timeout_ms))})
        row = db.execute(q).first()
        if bound:
            db.execute(text("SET LOCAL statement_timeout TO DEFAULT"))
    except SQLAlchemyError as exc:
        logger.error("session_authority.unavailable err=%s", type(exc).__name__)
        try:
            db.rollback()
        except Exception:
            pass
        raise AuthorityUnavailable() from exc

    user = row[0] if row else None
    session = row[1] if (row and sid) else None
    if user is None or not user.is_active:
        raise SessionRejected(UNKNOWN_ACCOUNT)
    if epoch != int(user.auth_epoch or 0):
        raise SessionRejected(REVOKED)
    if sid is None:
        if not legacy_window_open():
            raise SessionRejected(REVOKED)
    elif session is None or session.revoked_at is not None:
        raise SessionRejected(REVOKED)
    if user.phone_verified_at is None:
        raise SessionRejected(UNVERIFIED)
    return Decision(user=user, session=session)


def fence(db: Session, user_id: str, sid: Optional[str], epoch: int) -> None:
    """Inside the transaction of a state-changing request that was authorized EARLIER (at its
    start): re-decide the caller's session and LOCK the account row and the session row until
    that transaction ends. A revocation that committed in between is seen (SessionRejected); one
    that comes later waits for this transaction. Either way, no change requested by a session
    commits after that session's revocation — the request is serialized against it, not merely
    "in flight". Used by the credential-changing endpoints (routers/auth.py, routers/me.py).

    On SQLite (tests) FOR UPDATE is a no-op and this is a plain re-decision."""
    q = select(User.auth_epoch, User.is_active)
    if sid:
        q = q.add_columns(AuthSession.revoked_at).join(
            AuthSession, and_(AuthSession.id == sid, AuthSession.user_id == User.id))
        q = q.with_for_update(of=(User.__table__, AuthSession.__table__))
    else:
        q = q.with_for_update(of=User.__table__)
    try:
        row = db.execute(q.where(User.id == user_id)).first()
    except SQLAlchemyError as exc:
        logger.error("session_authority.fence_unavailable err=%s", type(exc).__name__)
        raise AuthorityUnavailable() from exc
    if row is None or not row[1] or int(row[0] or 0) != int(epoch):
        raise SessionRejected(REVOKED)
    if sid and row[2] is not None:
        raise SessionRejected(REVOKED)
    if not sid and not legacy_window_open():
        raise SessionRejected(REVOKED)


def primary_reachable(db: Session) -> dict:
    """Health probe: can a decision be taken right now, on the primary? Raises on failure."""
    from sqlalchemy import text
    out = {"database": "ok"}
    if db.bind.dialect.name == "postgresql":
        in_recovery = db.execute(text("SELECT pg_is_in_recovery()")).scalar()
        isolation = db.execute(text("SHOW transaction_isolation")).scalar()
        out.update(primary=not in_recovery, isolation=isolation)
    db.rollback()
    return out
