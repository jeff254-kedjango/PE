"""The database principal of a Weespas session: who PostgreSQL's row-level security decides for.

The property-document tables are protected by row-level security (models/property_document_security.py).
Their policies read a TRANSACTION-LOCAL principal — `weespas.doc_principal`, `weespas.doc_user`,
`weespas.doc_unlocked`, `weespas.doc_listing`, set with `set_config(name, value, true)`. This module
puts it there:

  * `bind(session, principal)` records the principal on the session (`session.info`) and applies it to
    the transaction already open, if any;
  * the `after_begin` listener below applies the session's principal at EVERY transaction begin — so a
    request that commits and goes on (an upload commits, then reads the row back) keeps its principal,
    and nothing depends on "once per request";
  * a session that has a principal key but no bound principal (`NONE`) applies the EMPTY principal,
    which the policies answer with no row (fail closed). Every session of SessionLocal starts so
    (core/database.py); workers and background jobs therefore see no document unless they bind their
    purpose-specific principal (the retention sweep: `retention()`).

Transaction-local settings end with the transaction (COMMIT or ROLLBACK, an exception included), so a
pooled connection never carries a principal to its next user; and because every begin sets all four
values, not even a session-level SET left on a connection by someone else is ever read.

The principal comes from the AUTHENTICATED server-side user (the route's auth dependency) — never from
request data. One statement per transaction on PostgreSQL; nothing at all on SQLite.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from typing import Iterable

from sqlalchemy import event
from sqlalchemy.orm import Session

KEY = "pe_document_principal"

KIND_PUBLIC = "public"
KIND_USER = "user"
KIND_RETENTION = "retention"
KIND_LISTING_STATE = "listing_state"

_SET_SQL = ("SELECT set_config('weespas.doc_principal', %(k)s, true), set_config('weespas.doc_user', %(u)s, true), "
            "set_config('weespas.doc_unlocked', %(l)s, true), set_config('weespas.doc_listing', %(p)s, true)")


@dataclass(frozen=True)
class DocumentPrincipal:
    kind: str = ""
    user_id: str = ""
    unlocked: tuple = ()
    listing_id: str = ""

    def settings(self) -> dict:
        return {"k": self.kind, "u": self.user_id or "", "l": ",".join(self.unlocked), "p": self.listing_id or ""}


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


def listing_state(listing_id: str) -> DocumentPrincipal:
    return DocumentPrincipal(KIND_LISTING_STATE, listing_id=str(listing_id))


def current(session: Session) -> DocumentPrincipal:
    return session.info.get(KEY) or NONE


def _is_postgres(connection) -> bool:
    return connection.dialect.name == "postgresql"


def apply(connection, principal: DocumentPrincipal) -> None:
    """Set the principal for the transaction open on `connection` (PostgreSQL only)."""
    if not _is_postgres(connection):
        return
    connection.exec_driver_sql(_SET_SQL, principal.settings())


def bind(session: Session, principal: DocumentPrincipal) -> None:
    """Make `principal` this session's principal from now on — for the transaction already open (if
    any) and for every later one."""
    session.info[KEY] = principal
    if session.in_transaction():
        conn = session.connection()      # the transaction's connection (procured now if it had none:
        if not _autocommit(conn):        # after_begin then applied the same principal already)
            apply(conn, principal)


@contextmanager
def temporarily(connection, principal: DocumentPrincipal, restore: DocumentPrincipal):
    """Run a block of statements on `connection` under `principal`, then put `restore` back — within
    the SAME transaction (the listing-withdrawal recorder: models/property_document.py)."""
    apply(connection, principal)
    try:
        yield
    finally:
        apply(connection, restore)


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
    apply(connection, session.info[KEY] or NONE)
