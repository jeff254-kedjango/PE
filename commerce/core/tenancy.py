"""Tenant context of the Commerce database: who a transaction acts for, and with which credential.

OD-27 / OD-28 (Owner-approved direction, 2026-12-05): transaction-local PostgreSQL row-level security for private
tenant-scoped data (core/rls.py), reinforced by the application's own authorisation and by this scoped session layer.

The context
-----------
* the principal — M7 security hardening (2026-12-06): a DATABASE-VERIFIED assertion. The Weespas session authority,
  when it answers that the request's session is in force, also returns a short-lived RS256 assertion naming the
  account (``pur`` = tenant, ``aud`` = pe-db:commerce) signed with a key Commerce never holds. At every transaction
  begin this layer presents it: ``pe_auth.challenge()``, then ``pe_auth.establish(<assertion>, 'pe-db:commerce',
  <proof>)``. PostgreSQL verifies the signature, the issuer, the audience, the purpose, the expiry, that commerce_app
  presents it, and a proof signed by THIS process's ephemeral key (bound into the assertion by the authority) over
  this transaction's challenge — so a copy of the assertion seen elsewhere is useless — and binds the account to THIS
  transaction (ops/db/assertions.py). The policies read it from ``pe_auth.claims`` — the custom
  setting ``pe.principal`` that a holder of the runtime credential could set to any account is no longer read by
  anything. The ``sub`` is still the authenticated principal's (core/auth.py), never request data.
* ``pe.view_session`` — only on the anonymous storefront heartbeat: the visitor's own heartbeat session id, which
  narrows the visitor-telemetry table to that one session row (core/rls.py ``shop_view_events``). It identifies no
  tenant and opens no shop's private data.

Both are applied — the assertion established, the heartbeat session set with ``set_config(name, value, true)``, both
TRANSACTION-LOCAL — by a SQLAlchemy ``after_begin`` listener, i.e. at the begin of EVERY transaction of a session
that is bound to a scope, not once per request: a request that
commits and goes on (most write paths: commit, then refresh) starts a new transaction, and the listener sets the
context again. A transaction-local setting ends with its transaction (COMMIT or ROLLBACK), so a pooled connection
never carries one request's principal into the next (measured: docs/commerce/isolation-options.md §4; proven again
by tests/test_tenant_isolation_postgres.py). A scope bound or changed in the MIDDLE of a transaction is applied to it
at once.

Fail closed. The database denies private rows when no verified assertion is bound to the transaction, or its
subject is malformed (the policy functions return NULL); an assertion the database refuses aborts the transaction. The application refuses earlier: ``bind`` rejects a malformed principal, and a
REQUEST session (created by ``get_db``) that was never bound refuses every ORM statement (``ScopeMissing``) — a route
that forgot ``scoped_db`` fails loudly instead of returning a silently empty page.

The scoped repository layer
---------------------------
On a principal-bound session every ORM SELECT / UPDATE / DELETE of the financial and business entities carries the
owner / party predicate (``with_loader_criteria``) — the same rule as the database policy. On PostgreSQL it is the
first line (and helps the planner: the spike measured join policies at about a third of the cost when the application
sends its own predicate); on SQLite (development / the first test pass), where no row-level security exists, it is
the only row filter. Application-level checks (``_owned_shop`` …, the uniform 404) stay as they are.

Purpose credentials (OD-28)
---------------------------
A cross-shop operation never runs as ``commerce_app`` with a wider context: it opens a session on its OWN database
role (ops/db/privileges.py COMMERCE; policies in core/rls.py) through ``purpose_session``:

    sweeper     COMMERCE_SWEEPER_DATABASE_URL     commerce_sweeper     expire pending orders (services/expiry_sweeper)
    references  COMMERCE_REFERENCES_DATABASE_URL  commerce_references  building references export / apply / reviews
    staff       COMMERCE_STAFF_DATABASE_URL       commerce_staff       sponsored-cap decisions, staff comment moderation
    ranking     COMMERCE_RANKING_DATABASE_URL     commerce_ranking     shop ranking peer signals (read)
    weesstock   COMMERCE_WEESSTOCK_DATABASE_URL   commerce_weesstock   WeesStock market of CONSENTING sellers (read)

Production: a purpose without its URL is refused (``PurposeUnavailable`` → 503 / exit 2) — never a fallback to the
runtime credential. Development (single-role stacks, SQLite): the caller's own session (or ``SessionLocal``) is used,
with a warning; such a stack has no row-level security to cross. Each purpose connection names itself in
``application_name`` (``commerce:<purpose>``) so the database log and pg_stat_activity attribute it.
"""
from __future__ import annotations

import logging
import re
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Callable, Iterator, Optional

from sqlalchemy import create_engine, event, exists, select, text
from sqlalchemy.orm import Session, with_loader_criteria

from PE.commerce.core.rls import PRINCIPAL_PATTERN, VIEW_SESSION_PATTERN

logger = logging.getLogger(__name__)

VIEW_SESSION_GUC = "pe.view_session"
ASSERTION_AUDIENCE = "pe-db:commerce"
# Test harness only (tests/conftest.py, PostgreSQL pass): ``callable(sub) -> assertion`` for a principal the suite
# constructed without a session-authority answer (its fixed test principal). Signed with a key registered in the
# DISPOSABLE test database only. Production registers nothing: a principal without an assertion binds nothing.
ASSERTION_SOURCE: Optional[Callable[[str], Optional[str]]] = None
# The principal grammar the database policy functions accept (core/rls.py commerce_principal()): anything not in it
# never becomes a context. A heartbeat session id: printable, no whitespace.
_PRINCIPAL = re.compile(PRINCIPAL_PATTERN)
_VIEW_SESSION = re.compile(VIEW_SESSION_PATTERN)

_INFO_SCOPE = "pe_scope"
_INFO_REQUEST = "pe_request"
_INFO_PURPOSE = "pe_purpose"


class ScopeError(RuntimeError):
    """A context that must not be used (malformed principal / session id)."""


class ScopeMissing(ScopeError):
    """A request session issued SQL without a bound principal scope (fail closed)."""


class PurposeUnavailable(RuntimeError):
    """The purpose's own database credential is not configured (production): the operation is refused."""


@dataclass(frozen=True)
class Scope:
    """Who the transactions of a session act for. ``principal`` None = anonymous: public rows only."""
    principal: Optional[str]
    view_session: Optional[str] = None
    # The session authority's database assertion for ``principal`` (never printed: repr=False).
    assertion: Optional[str] = field(default=None, repr=False, compare=False)
    # Development only: a cross-shop purpose running on the caller's session (no purpose credential configured).
    # No principal, and the scoped layer adds no predicate — the purpose reads what its code asks for.
    purpose: Optional[str] = None


ANONYMOUS = Scope(principal=None)


def validate_principal(sub) -> str:
    if not isinstance(sub, str) or not _PRINCIPAL.fullmatch(sub):
        raise ScopeError("the authenticated principal is not a valid subject; no database context is set")
    return sub


def principal_scope(sub: str, assertion: Optional[str] = None) -> Scope:
    return Scope(principal=validate_principal(sub), assertion=assertion)


def scope_of(session: Session) -> Optional[Scope]:
    return session.info.get(_INFO_SCOPE)


# Extension point: callables(session, connection, scope) run after the context is applied to a connection. Used by
# the PostgreSQL test harness (tests/conftest.py) only; production registers nothing.
CONTEXT_HOOKS: list[Callable] = []


def _assertion_for(scope: Optional[Scope]) -> Optional[str]:
    if scope is None or scope.principal is None:
        return None
    if scope.assertion:
        return scope.assertion
    if ASSERTION_SOURCE is not None:
        return ASSERTION_SOURCE(scope.principal)
    return None


def _apply(session: Session, connection, *, reapply: bool = False) -> None:
    if connection.dialect.name != "postgresql":
        return
    scope = scope_of(session)
    view_session = scope.view_session if scope is not None else None
    assertion = _assertion_for(scope)
    if assertion is not None:
        # PostgreSQL verifies it — and this process's proof of possession for THIS transaction — and binds its
        # account to the transaction; a refusal raises (fail closed).
        from PE.ops.db import assertions
        assertions.establish(connection, assertion, ASSERTION_AUDIENCE)
    elif reapply:
        # the scope changed inside a transaction that may hold another principal's binding: drop it
        connection.execute(text("SELECT pe_auth.clear()"))
    if scope is not None and scope.principal is not None and assertion is None:
        logger.error("tenancy: principal bound without a database assertion — the database will deny its private rows")
    # Always written, even empty: the heartbeat context of a transaction is exactly the bound scope's.
    connection.execute(text("SELECT set_config(:n, :v, true)"), {"n": VIEW_SESSION_GUC, "v": view_session or ""})
    for hook in CONTEXT_HOOKS:
        hook(session, connection, scope)


@event.listens_for(Session, "after_begin")
def _after_begin(session, _transaction, connection):
    """Every transaction of every session: set the transaction-local context of its scope (PostgreSQL)."""
    if _INFO_SCOPE in session.info or CONTEXT_HOOKS:
        _apply(session, connection)


def _reapply(session: Session) -> None:
    """Apply the (changed) scope to the transaction already in progress, if any.

    2026-12-16: if that transaction can no longer run a statement — it was aborted by an earlier error (e.g. the
    database refused an assertion that expired mid-request) or its connection was lost — it is ROLLED BACK instead.
    That is fail-closed: a pe_auth binding is keyed to its transaction, so a rollback discards it exactly as
    ``pe_auth.clear()`` would, and the next transaction binds the (new) scope in ``after_begin``. Without this, the
    request's teardown (``restore``) raised a second, unmapped error inside the aborted transaction and masked the
    original one as a bare 500."""
    if session.in_transaction() and session.get_bind().dialect.name == "postgresql":
        from sqlalchemy.exc import DBAPIError, PendingRollbackError
        try:
            _apply(session, session.connection(), reapply=True)
        except (DBAPIError, PendingRollbackError):        # aborted / lost, or a flush already failed in it
            logger.warning("tenancy: the transaction could not take the new scope (aborted or connection lost); "
                           "rolled back — its binding is discarded with it")
            session.rollback()


def bind(session: Session, scope: Optional[Scope]) -> Optional[Scope]:
    """Bind ``session`` to ``scope`` (None = unbind); returns the previous scope (for ``restore``)."""
    if scope is not None:
        if scope.principal is not None:
            validate_principal(scope.principal)
        if scope.view_session is not None and not _VIEW_SESSION.fullmatch(scope.view_session):
            raise ScopeError("malformed heartbeat session id; no database context is set")
    previous = session.info.get(_INFO_SCOPE)
    if scope is None:
        session.info.pop(_INFO_SCOPE, None)
    else:
        session.info[_INFO_SCOPE] = scope
    _reapply(session)
    return previous


def restore(session: Session, previous: Optional[Scope]) -> None:
    bind(session, previous)


@contextmanager
def acting(session: Session, scope: Scope) -> Iterator[Session]:
    previous = bind(session, scope)
    try:
        yield session
    finally:
        restore(session, previous)


# ----------------------------- the scoped repository layer (ORM) -----------------------------

def _criteria(principal: Optional[str]):
    """with_loader_criteria options mirroring the database policies of the financial and business entities."""
    from PE.commerce.models.business import Business, BusinessIdentityEvent
    from PE.commerce.models.order import Order, OrderEvent
    from PE.commerce.models.receipt import Receipt
    from PE.commerce.models.seller import Seller

    p = principal if principal is not None else ""          # "" matches no row (no Weespas subject is empty)
    my_sellers = select(Seller.id).where(Seller.user_uuid == p).scalar_subquery()
    my_businesses = select(Business.id).where(Business.owner_user_uuid == p).scalar_subquery()
    party = (Order.buyer_uuid == p) | Order.seller_id.in_(my_sellers)
    return (
        with_loader_criteria(Order, party, include_aliases=True),
        with_loader_criteria(Receipt, (Receipt.buyer_uuid == p) | Receipt.seller_id.in_(my_sellers),
                             include_aliases=True),
        with_loader_criteria(OrderEvent, lambda cls: exists().where(
            Order.id == cls.order_id, (Order.buyer_uuid == p) | Order.seller_id.in_(
                select(Seller.id).where(Seller.user_uuid == p).scalar_subquery())), include_aliases=True),
        with_loader_criteria(Business, Business.owner_user_uuid == p, include_aliases=True),
        with_loader_criteria(BusinessIdentityEvent, BusinessIdentityEvent.business_id.in_(my_businesses),
                             include_aliases=True),
        *_governance_criteria(p, my_businesses),
        *_operations_criteria(p, my_businesses),
    )


def _operations_criteria(p: str, my_businesses):
    """The PRIVATE entities of the core shop operations (M9 / WP-C9), by the rule of their database policies
    (core/rls_operations.py): a shop's OPERATORS — the Owner of its business and the persons with a membership in
    force that covers it — reach its ledger, transfers and publication history; the Owner and business-wide members
    the suppliers; a basket and a shop order are their customer's and the shop operators'. (Published entities —
    settings, hours, variants, live offers, listings — carry no criterion here: the services' queries select what is
    public, and PostgreSQL hides a draft listing itself.)"""
    from sqlalchemy import and_, or_, union_all

    from PE.commerce.core.database import utcnow
    from PE.commerce.models.governance import Membership
    from PE.commerce.models.operations import (
        Basket, BasketLine, CatalogueEvent, InventoryLedger, ShopOrder, ShopOrderEvent, ShopOrderLine, StockTransfer,
        Supplier, SupplierPrice,
    )
    from PE.commerce.models.seller import Shop
    now = utcnow()
    in_force = (Membership.user_uuid == p, Membership.revoked_at.is_(None),
                Membership.suspended_at.is_(None),          # OD-30: a deactivated membership is not in force
                or_(Membership.ends_at.is_(None), Membership.ends_at > now))
    # The same set as before — the shops of the principal's own businesses, and the shops a membership in force
    # covers — written as two index-served branches (UNION ALL, the form of the database policy's OPERATED_SHOPS)
    # instead of one OR over `shops`. The OR form made PostgreSQL read every shop row, with a membership sub-plan per
    # row, for each statement on the order path (measured at 5,000 shops: 5.6 sequential scans of `shops` per request,
    # ~2026-12-17 volume run, checkpoint 2). Membership in a set is unaffected by a shop appearing in both branches.
    operated = union_all(
        select(Shop.id).where(Shop.business_id.in_(my_businesses)),
        select(Shop.id).select_from(Membership).join(
            Shop, and_(Shop.business_id == Membership.business_id,
                       or_(Membership.shop_id.is_(None), Membership.shop_id == Shop.id))).where(*in_force),
    ).scalar_subquery()
    business_wide = select(Membership.business_id).where(Membership.shop_id.is_(None), *in_force).scalar_subquery()
    # Likewise the baskets and orders the principal is a party to: the customer's own (index on the customer) and
    # those of the operated shops (index on the shop), as two branches rather than one OR that reads the whole table
    # (checkpoint 3 of the same run: `shop_orders` read in full about once every two requests).
    my_baskets = union_all(select(Basket.id).where(Basket.customer_uuid == p),
                           select(Basket.id).where(Basket.shop_id.in_(operated))).scalar_subquery()
    my_orders = union_all(select(ShopOrder.id).where(ShopOrder.buyer_uuid == p),
                          select(ShopOrder.id).where(ShopOrder.shop_id.in_(operated))).scalar_subquery()
    return (
        with_loader_criteria(InventoryLedger, InventoryLedger.shop_id.in_(operated), include_aliases=True),
        with_loader_criteria(CatalogueEvent, CatalogueEvent.shop_id.in_(operated), include_aliases=True),
        with_loader_criteria(StockTransfer, StockTransfer.from_shop_id.in_(operated)
                             | StockTransfer.to_shop_id.in_(operated), include_aliases=True),
        with_loader_criteria(Supplier, Supplier.business_id.in_(my_businesses)
                             | Supplier.business_id.in_(business_wide), include_aliases=True),
        with_loader_criteria(SupplierPrice, SupplierPrice.business_id.in_(my_businesses)
                             | SupplierPrice.business_id.in_(business_wide), include_aliases=True),
        with_loader_criteria(Basket, (Basket.customer_uuid == p) | Basket.shop_id.in_(operated),
                             include_aliases=True),
        with_loader_criteria(BasketLine, BasketLine.basket_id.in_(my_baskets), include_aliases=True),
        with_loader_criteria(ShopOrder, (ShopOrder.buyer_uuid == p) | ShopOrder.shop_id.in_(operated),
                             include_aliases=True),
        with_loader_criteria(ShopOrderLine, ShopOrderLine.order_id.in_(my_orders), include_aliases=True),
        with_loader_criteria(ShopOrderEvent, ShopOrderEvent.order_id.in_(my_orders), include_aliases=True),
    )


def _governance_criteria(p: str, my_businesses):
    """The shop-governance entities (M8 / WP-C8), by the rule of their database policies (core/rls_governance.py):
    the person's own rows, the business Owner's, and — approval requests — a Manager whose membership IN FORCE
    covers the shop."""
    from sqlalchemy import false, or_

    from PE.commerce.core.database import utcnow
    from PE.commerce.models.governance import (
        Membership, MembershipInvitation, PermissionApproval, PermissionDecision, ServicePurposeRecord,
    )
    now = utcnow()
    covering_manager = exists().where(
        Membership.user_uuid == p, Membership.business_id == PermissionApproval.business_id,
        or_(Membership.shop_id.is_(None), Membership.shop_id == PermissionApproval.shop_id),
        Membership.role == "manager", Membership.revoked_at.is_(None),
        or_(Membership.ends_at.is_(None), Membership.ends_at > now))

    # OD-30 (decided 2026-12-08): a Manager reaches the STAFF memberships and Staff invitations of its own scope —
    # the rule of pe_member_select / pe_party_select and of the view commerce_manager_scopes. The Manager's own
    # membership is read through a plain table alias: no loader criterion applies to it (it is the principal's row).
    # A DEACTIVATED membership is hidden from its own holder, as in the database.
    mgr = Membership.__table__.alias("pe_mgr_scope")

    def managed(business_column, shop_column):
        return exists().where(
            mgr.c.user_uuid == p, mgr.c.role == "manager", mgr.c.business_id == business_column,
            or_(mgr.c.shop_id.is_(None), mgr.c.shop_id == shop_column), mgr.c.revoked_at.is_(None),
            mgr.c.suspended_at.is_(None), or_(mgr.c.ends_at.is_(None), mgr.c.ends_at > now))

    return (
        with_loader_criteria(Membership, ((Membership.user_uuid == p) & Membership.suspended_at.is_(None))
                             | Membership.business_id.in_(my_businesses)
                             | ((Membership.role == "staff") & managed(Membership.business_id, Membership.shop_id)),
                             include_aliases=True),
        with_loader_criteria(MembershipInvitation, (MembershipInvitation.invitee_user_uuid == p)
                             | MembershipInvitation.business_id.in_(my_businesses)
                             | ((MembershipInvitation.role == "staff")
                                & managed(MembershipInvitation.business_id, MembershipInvitation.shop_id)),
                             include_aliases=True),
        with_loader_criteria(PermissionApproval, (PermissionApproval.requested_by == p)
                             | PermissionApproval.business_id.in_(my_businesses) | covering_manager,
                             include_aliases=True),
        with_loader_criteria(PermissionDecision, (PermissionDecision.actor_user_uuid == p)
                             | (PermissionDecision.approver_user_uuid == p)
                             | PermissionDecision.business_id.in_(my_businesses), include_aliases=True),
        with_loader_criteria(ServicePurposeRecord, false(), include_aliases=True),     # no principal reads the log
    )


@event.listens_for(Session, "do_orm_execute")
def _scoped_orm(state):
    session = state.session
    scope = session.info.get(_INFO_SCOPE)
    if scope is None:
        if session.info.get(_INFO_REQUEST):
            raise ScopeMissing("a request session was used without a bound principal (route must use scoped_db)")
        return
    if state.is_column_load or state.is_relationship_load or scope.purpose is not None:
        return                           # the parent query already carried the criteria (propagate_to_loaders)
    if state.is_select or state.is_update or state.is_delete:
        state.statement = state.statement.options(*_criteria(scope.principal))


# ----------------------------- FastAPI dependencies -----------------------------

def scoped_db_for(principal_dependency):
    """A request session bound to the principal ``principal_dependency`` resolved (FastAPI caches it per request,
    so the route's own principal dependency and this one are the same object)."""
    from fastapi import Depends

    from PE.commerce.core.database import get_db

    def dependency(principal=Depends(principal_dependency), db: Session = Depends(get_db)):
        previous = bind(db, principal_scope(principal.sub, getattr(principal, "db_assertion", None) or None)
                        if principal is not None else ANONYMOUS)
        try:
            yield db
        finally:
            restore(db, previous)
    return dependency


def _make_scoped_db():
    from PE.commerce.core.auth import get_current_principal
    return scoped_db_for(get_current_principal)


scoped_db = _make_scoped_db()


# ----------------------------- purpose credentials (OD-28) -----------------------------

PURPOSES: dict[str, tuple[str, str]] = {
    # purpose: (settings attribute = environment variable in lower case, role of ops/db/privileges.py COMMERCE)
    "sweeper": ("commerce_sweeper_database_url", "commerce_sweeper"),
    "references": ("commerce_references_database_url", "commerce_references"),
    "staff": ("commerce_staff_database_url", "commerce_staff"),
    "ranking": ("commerce_ranking_database_url", "commerce_ranking"),
    "weesstock": ("commerce_weesstock_database_url", "commerce_weesstock"),
}

# Test harness only (tests/conftest.py, PostgreSQL pass): a service function the SUITE calls directly on its fixture
# session — no request, no principal — runs on that session, which sees the suite's uncommitted seed. Every request
# path still runs on the purpose's own role. Production registers nothing.
CALLER_SESSION_HOOK: Optional[Callable] = None

_engines: dict[str, object] = {}
_overrides: dict[str, object] = {}
_lock = threading.Lock()


def override_purpose_engines(engines: dict) -> None:
    """Tests: the purpose engines of a disposable database ({} clears)."""
    _overrides.clear()
    _overrides.update(engines)


def purpose_url(purpose: str) -> str:
    from PE.commerce.core.config import settings
    attr, _ = PURPOSES[purpose]
    return (getattr(settings, attr, "") or "").strip()


def purpose_engine(purpose: str):
    """The engine of ``purpose``'s own credential, or None when none is configured."""
    if purpose not in PURPOSES:
        raise ValueError(f"unknown purpose {purpose!r}")
    if purpose in _overrides:
        return _overrides[purpose]
    url = purpose_url(purpose)
    if not url:
        return None
    with _lock:
        eng = _engines.get(purpose)
        if eng is None:
            from PE.commerce.core.database import connect_args
            args = connect_args(url)
            if url.startswith("postgresql"):
                args = {**args, "application_name": f"commerce:{purpose}"}
            eng = create_engine(url, pool_size=4, max_overflow=4, pool_pre_ping=True, connect_args=args) \
                if url.startswith("postgresql") else create_engine(url)
            _engines[purpose] = eng
        return eng


def record_purpose(db: Session, purpose: str, operation: str, detail: Optional[dict] = None) -> None:
    """Append the purpose of a cross-shop service operation to ``service_purpose_records`` (AC-C8-8) and COMMIT it,
    on the purpose's own session. The role is the database's ``session_user`` — a row policy admits a purpose role's
    OWN purpose under its real role only (core/rls_governance.py); the runtime role can write none. A failure raises:
    an operation whose purpose cannot be recorded does not run."""
    import json
    import uuid
    params = {"id": str(uuid.uuid4()), "purpose": purpose, "operation": operation[:80],
              "detail": json.dumps(detail, sort_keys=True) if detail else None}
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("INSERT INTO service_purpose_records (id, purpose, operation, db_role, detail) "
                        "VALUES (:id, :purpose, :operation, session_user::text, :detail)"), params)
    else:
        db.execute(text("INSERT INTO service_purpose_records (id, purpose, operation, db_role, detail) "
                        "VALUES (:id, :purpose, :operation, 'development', :detail)"), params)
    db.commit()


@contextmanager
def purpose_session(purpose: str, *, fallback: Optional[Session] = None, operation: Optional[str] = None,
                    record: bool = True) -> Iterator[Session]:
    """A session on ``purpose``'s own database role. Production without that credential: PurposeUnavailable.
    Development without it: ``fallback`` (the caller's session) or a new ``SessionLocal`` session.

    On the purpose's own role the operation RECORDS ITS PURPOSE first (``record_purpose``; ``operation`` names it,
    default: the purpose) — ``record=False`` only for a caller that records itself when it acted (the sweeper: a tick
    that expired nothing leaves no row). A development run on the caller's session records nothing: it is not a
    cross-shop identity."""
    from PE.commerce.core import database
    from PE.commerce.core.config import settings

    engine = purpose_engine(purpose)
    if fallback is not None and CALLER_SESSION_HOOK is not None and CALLER_SESSION_HOOK(fallback, purpose):
        yield fallback
        return
    if engine is None:
        if settings.is_production():
            raise PurposeUnavailable(f"the {purpose} credential ({PURPOSES[purpose][0].upper()}) is not configured: "
                                     "a cross-shop operation never falls back to the runtime credential")
        if fallback is not None:
            previous = bind(fallback, Scope(principal=None, purpose=purpose))
            try:
                yield fallback
            finally:
                restore(fallback, previous)
            return
        logger.warning("tenancy: purpose %s has no credential of its own (development): using DATABASE_URL", purpose)
        db = database.SessionLocal()
        try:
            yield db
        finally:
            db.close()
        return
    db = Session(bind=engine, autoflush=False)
    db.info[_INFO_PURPOSE] = purpose
    try:
        if record:
            record_purpose(db, purpose, operation or purpose)
        yield db
    finally:
        db.close()


def purpose_of(session: Session) -> Optional[str]:
    return session.info.get(_INFO_PURPOSE)


def mark_request_session(session: Session) -> Session:
    session.info[_INFO_REQUEST] = True
    return session
