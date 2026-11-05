from sqlalchemy import create_engine, event
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from PE.weespas.core.config import settings

_IS_POSTGRES = settings.database_url.startswith("postgresql")


# Engine execution option: every connection of this engine already carries a statement_timeout.
STATEMENT_BOUNDED = "pe_statement_timeout_bounded"


def _connect_timeout(seconds: float) -> int:
    """libpq's connect_timeout: whole seconds (it treats anything below 2 as 2)."""
    return max(1, int(round(seconds)))


def make_request_engine(url: str):
    """The request pool: every ordinary Weespas query, including the authorization decision of
    Weespas' own routes (session_authority.decide bounds that statement itself)."""
    kwargs = dict(pool_size=10, max_overflow=20, pool_timeout=settings.db_pool_timeout_s,
                  pool_pre_ping=True)
    if url.startswith("postgresql"):
        # Bounded connect: an unreachable primary is a prompt 503, not a request that hangs for
        # the kernel's SYN retries (and holds a threadpool thread all that time).
        kwargs["connect_args"] = {"connect_timeout": _connect_timeout(settings.db_connect_timeout_s)}
    return create_engine(url, **kwargs)


engine = make_request_engine(settings.database_url)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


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
    refused (503), never queued for the 30 s a browser request may wait. Same DATABASE_URL — the
    primary — on purpose: there is no setting that could point authorization at a replica."""
    postgres = url.startswith("postgresql")
    kwargs = dict(pool_size=settings.authority_db_pool_size,
                  max_overflow=settings.authority_db_max_overflow,
                  pool_timeout=settings.authority_db_pool_timeout_s, pool_pre_ping=True)
    if postgres:
        # PostgreSQL's default isolation (READ COMMITTED) is what the decision relies on — each
        # decision is the first statement of a fresh transaction, so it sees every commit made
        # before it. Not forced per connection: that costs a SET on every checkout. The health
        # probe reports the level in force (session_authority.primary_reachable).
        kwargs["connect_args"] = {
            "connect_timeout": _connect_timeout(settings.authority_db_connect_timeout_s),
            "options": f"-c statement_timeout={int(settings.authority_db_statement_timeout_ms)}",
        }
        # Tells session_authority.decide the decision is already bounded on this pool, so it
        # adds no per-request SET of its own (it does on the request pool).
        kwargs["execution_options"] = {STATEMENT_BOUNDED: True}
    eng = create_engine(url, **kwargs)
    if postgres:
        event.listen(eng, "connect", _refuse_standby)
    return eng


authority_engine = make_authority_engine(settings.database_url)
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

def create_tables():
    Base.metadata.create_all(bind=engine)
