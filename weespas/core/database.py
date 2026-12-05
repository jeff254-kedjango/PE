from contextlib import contextmanager

from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from PE.weespas.core import db_context
from PE.weespas.core.config import settings

_IS_POSTGRES = settings.database_url.startswith("postgresql")


# Engine execution option: every connection of this engine already carries a statement_timeout.
STATEMENT_BOUNDED = "pe_statement_timeout_bounded"


def _connect_timeout(seconds: float) -> int:
    """libpq's connect_timeout: whole seconds (it treats anything below 2 as 2)."""
    return max(1, int(round(seconds)))


def _tls_args() -> dict:
    """DATABASE_SSLMODE / DATABASE_SSLROOTCERT as libpq arguments for every pooled connection (empty =
    the URL's own). config.py refuses a production remote link without verify-full before any engine
    exists, so nothing here can open a weaker connection in production."""
    from PE.ops.db.connection_security import connect_args_for
    return connect_args_for(settings.database_sslmode, settings.database_sslrootcert)


def _liveness_args(tcp_user_timeout_ms: int, keepalive_idle_s: int) -> dict:
    """libpq settings bounding how long an ESTABLISHED connection can block on a primary that has
    vanished without a reset (config.py db_tcp_user_timeout_ms). Both are needed: tcp_user_timeout
    catches a request sent into the void; keepalives catch the void opening while we wait for the
    answer (no data of ours is unacknowledged then)."""
    return {"keepalives": 1, "keepalives_idle": keepalive_idle_s, "keepalives_interval": 1,
            "keepalives_count": 3, "tcp_user_timeout": int(tcp_user_timeout_ms)}


def make_request_engine(url: str):
    """The request pool: every ordinary Weespas query, including the authorization decision of
    Weespas' own routes (session_authority.decide bounds that statement itself)."""
    kwargs = dict(pool_size=10, max_overflow=20, pool_timeout=settings.db_pool_timeout_s,
                  pool_pre_ping=True)
    if url.startswith("postgresql"):
        # Bounded connect: an unreachable primary is a prompt 503, not a request that hangs for
        # the kernel's SYN retries (and holds a threadpool thread all that time).
        kwargs["connect_args"] = {"connect_timeout": _connect_timeout(settings.db_connect_timeout_s),
                                  **_liveness_args(settings.db_tcp_user_timeout_ms, keepalive_idle_s=2),
                                  **_tls_args()}
    return create_engine(url, **kwargs)


engine = make_request_engine(settings.database_url)
# Every session starts with the EMPTY document principal (core/db_context.py): PostgreSQL's row-level
# security on the property documents then shows it nothing until a route or a job binds the
# authenticated user / its purpose. Set again at every transaction begin (the after_begin listener).
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine,
                            info={db_context.KEY: db_context.NONE})


class StandbyDatabaseRefused(SQLAlchemyError):
    """The connection reached a PostgreSQL hot standby. Session state read there may lag the
    primary, so no authorization decision is ever taken on it (services/session_authority.py)."""


def _refuse_standby(dbapi_conn, _record) -> None:
    cur = dbapi_conn.cursor()
    try:
        cur.execute("SELECT pg_is_in_recovery()")
        in_recovery = bool(cur.fetchone()[0])
    finally:
        cur.close()
        dbapi_conn.rollback()    # leave no transaction (or snapshot) open on a fresh connection
    if in_recovery:
        raise StandbyDatabaseRefused("connected to a hot standby; authorization needs the primary")


def make_authority_engine(url: str):
    """The engine the session authority answers commerce / InSAR from (routers/internal_auth.py).

    Its own small pool, so a burst of ordinary Weespas traffic can never starve authorization
    (and the reverse), with bounded waits everywhere: a decision that cannot be taken quickly is
    refused (503), never queued for the 30 s a browser request may wait. The same database as
    DATABASE_URL — the primary: AUTHORITY_DATABASE_URL (empty = DATABASE_URL) only names a different,
    read-only ROLE for it (ops/db/privileges.py), and a connection that reaches a hot standby is
    refused at connect (_refuse_standby), whichever URL got it there."""
    postgres = url.startswith("postgresql")
    kwargs = dict(pool_size=settings.authority_db_pool_size,
                  max_overflow=settings.authority_db_max_overflow,
                  pool_timeout=settings.authority_db_pool_timeout_s, pool_pre_ping=True)
    if postgres:
        # Autocommit: a decision is ONE read-only SELECT, and in autocommit that statement is its
        # own transaction, whose snapshot is taken when it starts — so it sees every commit made
        # before it, exactly as the first statement of a READ COMMITTED transaction did. What it
        # removes is psycopg2's BEGIN and the closing ROLLBACK: two of the four round trips each
        # decision cost on a pooled connection (pre-ping, BEGIN, SELECT, ROLLBACK). The level is
        # set client-side once per connection (psycopg2's `autocommit`), not by a SET per checkout.
        # Nothing on this pool writes (routers/internal_auth.py, the health probe, the operator
        # report in scripts/revocation_status.py).
        kwargs["isolation_level"] = "AUTOCOMMIT"
        kwargs["connect_args"] = {
            "connect_timeout": _connect_timeout(settings.authority_db_connect_timeout_s),
            "options": f"-c statement_timeout={int(settings.authority_db_statement_timeout_ms)}",
            **_liveness_args(settings.authority_db_tcp_user_timeout_ms, keepalive_idle_s=1),
            **_tls_args(),
        }
        # Tells session_authority.decide the decision is already bounded on this pool, so it
        # adds no per-request SET of its own (it does on the request pool).
        kwargs["execution_options"] = {STATEMENT_BOUNDED: True}
    eng = create_engine(url, **kwargs)
    if postgres:
        event.listen(eng, "connect", _refuse_standby)
    return eng


authority_engine = make_authority_engine(settings.authority_database_url or settings.database_url)
AuthoritySession = sessionmaker(autocommit=False, autoflush=False, bind=authority_engine)

if _IS_POSTGRES:
    # Every new connection of either pool must be to the primary. A standby (a DSN that
    # failed over the wrong way, a read-only endpoint configured by mistake) is refused at
    # connect, so a lagging copy of auth_sessions / users can never decide a request.
    event.listen(engine, "connect", _refuse_standby)

class Base(DeclarativeBase):
    pass

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

def get_authority_db():
    """A session on the authority pool (routers/internal_auth.py) — a dependency, so tests
    point it at their database the same way they override get_db."""
    db = AuthoritySession()
    try:
        yield db
    finally:
        db.close()

# Startup schema work runs in EVERY worker of EVERY instance at once (uvicorn --workers N, a rolling
# deploy). Concurrent create_all on a database missing a table races on PostgreSQL's catalog
# (UniqueViolation on pg_type) and the losing worker exits at startup — nothing restarts it, so
# capacity silently drops (measured: dev/bench/RESULTS.md). One process at a time does it; the rest
# then find the schema in place. Session-level advisory lock, bounded wait.
_SCHEMA_LOCK_KEY = 0x5765657370617301      # "Weespas\x01": any constant unique to this database
_SCHEMA_LOCK_TIMEOUT = "120s"


@contextmanager
def schema_lock(bind):
    if bind.dialect.name != "postgresql":
        yield
        return
    with bind.connect() as conn:
        conn.exec_driver_sql(f"SET lock_timeout = '{_SCHEMA_LOCK_TIMEOUT}'")
        conn.exec_driver_sql(f"SELECT pg_advisory_lock({_SCHEMA_LOCK_KEY})")
        try:
            yield
        finally:
            conn.exec_driver_sql(f"SELECT pg_advisory_unlock({_SCHEMA_LOCK_KEY})")


def guard_on_create(table, *statements: str) -> None:
    """Run `statements` on PostgreSQL right after `create_all` CREATES `table` — for the
    database-level guards a column definition cannot express (the append-only triggers on
    the audit chain and the payment ledger). A fresh install builds its schema this way
    (tests/postgres/test_fresh_install.py); an upgraded database gets the same SQL from the
    table's migration. Never runs for a table that already exists; a no-op on SQLite."""
    def _apply(_table, connection, **_kw) -> None:
        if connection.dialect.name != "postgresql":
            return
        for stmt in statements:
            connection.execute(text(stmt))

    event.listen(table, "after_create", _apply)


def create_tables(bind=None):
    bind = bind if bind is not None else engine
    with schema_lock(bind):
        Base.metadata.create_all(bind=bind)
