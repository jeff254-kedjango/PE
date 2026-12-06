"""The database principal of a Weespas session: who PostgreSQL's row-level security decides for.

The property-document tables are protected by row-level security (models/property_document_security.py). Since the
M7 security hardening (2026-12-06; mechanism ops/db/assertions.py) their policies read WHO a transaction acts for
from a DATABASE-VERIFIED assertion, not from custom settings:

  * ``user``          — the signed-in account (``sub``) and the listing ids the server verified as location-unlocked
                        for it in this request (``unl``: the Redis half of "interested");
  * ``listing_state`` — the one listing whose withdrawal / reactivation is being recorded (``lst``) and its NEW state
                        (``act``);
  * ``retention``     — the six-month floor-plan rule (no subject).

Each is an RS256 assertion this process signs with its own key (core/db_assertions.py: the API's key is registered
for ``user`` / ``listing_state`` presented by weespas_app; the workers' for ``retention`` / ``listing_state`` presented
by weespas_worker), bound to this process's ephemeral presenter key; each transaction presents it with a proof
over that transaction's challenge. ``pe_auth.establish`` verifies both IN the database and binds the claims to the
current transaction only — a copy of the assertion is useless in any other transaction.
A holder of the runtime credential who types ``set_config('weespas.doc_user', '<another account>', true)`` — or any
other setting — gains nothing: those settings are not read any more. Only ``public`` (anonymous: public documents of
active listings) needs no assertion; it is the transaction-local setting ``weespas.doc_principal = 'public'``,
accepted from the API credential only, and it can open nothing that is not public.

  * ``bind(session, principal)`` records the principal on the session (``session.info``) and applies it to the
    transaction already open, if any;
  * the ``after_begin`` listener applies the session's principal at EVERY transaction begin — so a request that
    commits and goes on keeps its principal, and nothing depends on "once per request";
  * a session whose principal is ``NONE`` binds nothing: the policies answer with no row (fail closed). Every
    session of SessionLocal starts so (core/database.py).

A binding ends with its transaction (COMMIT, ROLLBACK, an exception, a rolled-back savepoint that established it):
the next transaction of a pooled connection, whoever uses it, has none until it presents its own assertion. An
assertion is reused by the same session while it has at least 30 s left (``session.info``), so the database verifies
its signature once and finds it in its cache for the request's later transactions.

The principal comes from the AUTHENTICATED server-side user (the route's auth dependency) — never from request data.
On SQLite nothing is set (no row-level security there).
"""
from __future__ import annotations

import logging
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Iterable, Optional

from sqlalchemy import event
from sqlalchemy.orm import Session

from PE.ops.db import assertions as A

logger = logging.getLogger(__name__)

KEY = "pe_document_principal"
_MINTED = "pe_document_assertion"            # session.info: (principal, assertion, expires_at)

KIND_PUBLIC = "public"
KIND_USER = "user"
KIND_RETENTION = "retention"
KIND_LISTING_STATE = "listing_state"

AUDIENCE = A.AUD_WEESPAS
_REUSE_MARGIN_S = 30

_SET_PUBLIC_SQL = "SELECT set_config('weespas.doc_principal', %(k)s, true)"
_CLEAR_SQL = "SELECT pe_auth.clear()"


class AssertionUnavailable(RuntimeError):
    """A principal that needs an assertion, and this process has no key to sign one (fail closed)."""


@dataclass(frozen=True)
class DocumentPrincipal:
    kind: str = ""
    user_id: str = ""
    unlocked: tuple = ()
    listing_id: str = ""
    listing_active: Optional[bool] = None     # listing_state: the listing's NEW state

    @property
    def needs_assertion(self) -> bool:
        return self.kind in (KIND_USER, KIND_RETENTION, KIND_LISTING_STATE)


NONE = DocumentPrincipal()


def public() -> DocumentPrincipal:
    return DocumentPrincipal(KIND_PUBLIC)


def for_user(user, *, unlocked: Iterable[str] = ()) -> DocumentPrincipal:
    """The principal of an authenticated caller (None: not signed in). `unlocked` — listing ids the
    server itself verified as location-unlocked for this account (entitlement_service.is_revealed):
    the one half of "interested" the database cannot see."""
    if user is None:
        return public()
    return DocumentPrincipal(KIND_USER, str(user.id), tuple(sorted({str(i) for i in unlocked})))


def retention() -> DocumentPrincipal:
    return DocumentPrincipal(KIND_RETENTION)


def listing_state(listing_id: str, active: bool) -> DocumentPrincipal:
    return DocumentPrincipal(KIND_LISTING_STATE, listing_id=str(listing_id), listing_active=bool(active))


def current(session: Session) -> DocumentPrincipal:
    return session.info.get(KEY) or NONE


def _is_postgres(connection) -> bool:
    return connection.dialect.name == "postgresql"


def assertion_for(principal: DocumentPrincipal, cache: Optional[dict] = None, connection=None) -> str:
    """A signed assertion for ``principal`` (reused from ``cache`` while it has ≥ 30 s left)."""
    from PE.weespas.core import db_assertions
    if cache is not None:
        hit = cache.get(_MINTED)
        if hit is not None and hit[0] == principal and hit[2] - time.time() >= _REUSE_MARGIN_S:
            return hit[1]
    signer = db_assertions.document_signer(connection)
    if signer is None:
        raise AssertionUnavailable(f"no database assertion key is configured for the {principal.kind} principal "
                                   "(DB_ASSERTION_KEY_PATH)")
    cnf = A.process_presenter().jwk()
    if principal.kind == KIND_USER:
        token = signer.mint(audience=AUDIENCE, purpose=KIND_USER, subject=principal.user_id,
                            extra={"unl": list(principal.unlocked)}, cnf=cnf)
    elif principal.kind == KIND_LISTING_STATE:
        token = signer.mint(audience=AUDIENCE, purpose=KIND_LISTING_STATE,
                            extra={"lst": principal.listing_id, "act": bool(principal.listing_active)}, cnf=cnf)
    elif principal.kind == KIND_RETENTION:
        token = signer.mint(audience=AUDIENCE, purpose=KIND_RETENTION, cnf=cnf)
    else:
        raise ValueError(f"no assertion for principal kind {principal.kind!r}")
    if cache is not None:
        cache[_MINTED] = (principal, token, time.time() + signer.lifetime_s)
    return token


def apply(connection, principal: DocumentPrincipal, *, cache: Optional[dict] = None, reapply: bool = False) -> None:
    """Set the principal for the transaction open on `connection` (PostgreSQL only). ``reapply``: the transaction may
    already hold another principal's binding (a change mid-transaction) — it is dropped first when the new principal
    has none of its own."""
    if not _is_postgres(connection):
        return
    if principal.needs_assertion:
        try:
            token = assertion_for(principal, cache, connection)
        except AssertionUnavailable:
            logger.error("db_context.no_assertion_key kind=%s (the database will open no document row)",
                         principal.kind)
            token = None
        if token is not None:
            A.establish(connection, token, AUDIENCE)
        elif reapply:
            connection.exec_driver_sql(_CLEAR_SQL)
    elif reapply:
        connection.exec_driver_sql(_CLEAR_SQL)
    connection.exec_driver_sql(_SET_PUBLIC_SQL, {"k": KIND_PUBLIC if principal.kind == KIND_PUBLIC else ""})


def bind(session: Session, principal: DocumentPrincipal) -> None:
    """Make `principal` this session's principal from now on — for the transaction already open (if
    any) and for every later one."""
    session.info[KEY] = principal
    if session.in_transaction():
        conn = session.connection()      # the transaction's connection (procured now if it had none:
        if not _autocommit(conn):        # after_begin then applied the same principal already)
            apply(conn, principal, cache=session.info, reapply=True)


@contextmanager
def temporarily(connection, principal: DocumentPrincipal, restore: DocumentPrincipal, cache: Optional[dict] = None):
    """Run a block of statements on `connection` under `principal`, then put `restore` back — within
    the SAME transaction (the listing-withdrawal recorder: models/property_document.py)."""
    apply(connection, principal, reapply=True)
    try:
        yield
    finally:
        apply(connection, restore, cache=cache, reapply=True)


def _autocommit(connection) -> bool:
    try:
        return bool(getattr(connection.connection.dbapi_connection, "autocommit", False))
    except Exception:   # noqa: BLE001 — a closed / detached connection: nothing to set
        return True


@event.listens_for(Session, "after_begin")
def _apply_on_begin(session: Session, _transaction, connection) -> None:
    """Every transaction of a session that carries a principal key starts with that principal."""
    if KEY not in session.info or not _is_postgres(connection) or _autocommit(connection):
        return
    apply(connection, session.info[KEY] or NONE, cache=session.info)
