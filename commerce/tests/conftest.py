"""Shared pytest setup for the commerce service.

Runs BEFORE any test imports: puts the repo root on sys.path (so ``import PE.commerce...``
resolves), points DATABASE_URL at SQLite, and configures a dev JWT keypair so the
RS256 verifier is live in tests.

Two SQLite shims make the PostGIS-flavoured models run on SQLite (the fast, dependency-free
default test path):
  1. @compiles(Geography, "sqlite") → "TEXT" so create_all can build the table (the geog
     column is never READ on SQLite — the proximity service uses lat/lng there).
  2. a connect listener registering acos/cos/sin/radians, which stock SQLite lacks but the
     Haversine distance expression needs.
"""
import math
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]  # /home/jeff
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

_KEYS = Path(__file__).resolve().parents[2] / "dev" / "keys"  # this checkout's dev/keys, whatever the directory is named

os.environ.setdefault("DATABASE_URL", "sqlite://")  # in-memory; overridden per-fixture
os.environ.setdefault("COMMERCE_ENV", "development")
os.environ.setdefault("COMMERCE_JWT_PUBLIC_KEY_PATH", str(_KEYS / "insar_jwt_public.pem"))
# The business-logic suites exercise endpoints, not the weespas session authority; they run
# with it disabled (non-production only). tests/test_session_authority.py turns it on against a
# real HTTP authority, and dev/e2e/downstream_revocation_e2e.py against the real weespas.
os.environ.setdefault("SESSION_AUTHORITY_MODE", "disabled")

import pytest
from geoalchemy2 import Geography
from sqlalchemy import create_engine, event, types as sqltypes
from sqlalchemy.dialects import sqlite as sqlite_dialect
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool


# --- Shim 1: Geography compiles to TEXT on SQLite (column is inert there) ---------------
@compiles(Geography, "sqlite")
def _compile_geography_sqlite(_element, _compiler, **_kw):  # pragma: no cover - DDL hook
    return "TEXT"


# --- Shim 3: make SQLite's DateTime behave like Postgres timestamptz --------------------
# PROD is Postgres, whose ``timestamptz`` stores UTC and reads back tz-AWARE. SQLite has no
# native datetime type, so SQLAlchemy's ``DateTime(timezone=True)`` there silently (a) stores
# wall-clock with the tz DROPPED and (b) reads back offset-NAIVE. That mismatch is the root of a
# rare, deterministic test flake: the SQL window filters in boost.eligible_grants /
# flash_sales._active_flash push a tz-aware ``now`` bind and compare it against these naive
# read-backs, occasionally emptying a sponsored/flash lane that should be populated
# (`TypeError: can't compare offset-naive and offset-aware`, or a lexicographic string edge).
#
# This TypeDecorator restores timestamptz semantics on the SQLite TEST path ONLY: normalize any
# bound value to UTC (naive-UTC string on disk, matching SQLite's storage format), and re-attach
# UTC on read so every datetime the ORM hands back is tz-aware — exactly as Postgres does in prod.
# It touches NOTHING on the real Postgres path (colspecs is the SQLite dialect's map alone).
class _UTCDateTime(sqltypes.TypeDecorator):
    """SQLite-only prod-parity adapter for DateTime columns (see block comment above)."""

    impl = sqltypes.DateTime
    cache_ok = True
    _FORMATS = ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S")

    def process_bind_param(self, value, _dialect):
        if value is None:
            return None
        if value.tzinfo is None:  # assume already-UTC naive input (the codebase's convention)
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).replace(tzinfo=None)  # naive-UTC → SQLite text

    def process_result_value(self, value, _dialect):
        if value is None:
            return None
        if isinstance(value, str):  # SQLite hands back the raw stored string
            for fmt in self._FORMATS:
                try:
                    value = datetime.strptime(value, fmt)
                    break
                except ValueError:
                    continue
            else:  # pragma: no cover - guards an unexpected stored format
                raise ValueError(f"unparseable SQLite datetime: {value!r}")
        return value.replace(tzinfo=timezone.utc)


# Register on the SQLite dialect's colspecs so EVERY DateTime column routes through the adapter
# in tests. Mutating the shared map once at import time is intentional (the whole suite runs on
# SQLite); it never affects a Postgres engine.
sqlite_dialect.dialect.colspecs = {
    **sqlite_dialect.dialect.colspecs,
    sqltypes.DateTime: _UTCDateTime,
}


# --- Shim 2: register the math funcs the Haversine SQL needs (SQLite lacks them) --------
def _register_sqlite_math(dbapi_conn, _rec):  # pragma: no cover - connection hook
    dbapi_conn.create_function("acos", 1, math.acos)
    dbapi_conn.create_function("cos", 1, math.cos)
    dbapi_conn.create_function("sin", 1, math.sin)
    dbapi_conn.create_function("radians", 1, math.radians)
    # GeoAlchemy2 wraps geography writes with ST_GeogFromText (the type's bind expression).
    # On SQLite that function doesn't exist; register identity functions (1- and 2-arg
    # forms) that just pass the WKT string through to the TEXT geog column — inert, since
    # the proximity service reads lat/lng on SQLite, never geog.
    dbapi_conn.create_function("ST_GeogFromText", 1, lambda wkt: wkt)
    dbapi_conn.create_function("ST_GeogFromText", 2, lambda wkt, srid: wkt)
    # GeoAlchemy2 also wraps geography READS with AsBinary/ST_AsBinary. Identity pass-through
    # keeps the TEXT value intact (still never interpreted on SQLite).
    dbapi_conn.create_function("AsBinary", 1, lambda v: v)
    dbapi_conn.create_function("ST_AsBinary", 1, lambda v: v)


# --- PostgreSQL + PostGIS mode (COMMERCE_TEST_DB=postgres) --------------------------------------
# The suites above run on SQLite by default — fast, but SQLite is not the production engine (it
# ignores VARCHAR lengths, has no partial unique indexes, no row locks, no PostGIS). With
# COMMERCE_TEST_DB=postgres every `db_session` is instead a FRESH database on the
# COMMERCE_TEST_PG_URL server, cloned from a template built the way production builds it, under
# the production privilege model (ops/db/privileges.py): a superuser PROVISIONS the roles and
# PostGIS; the schema (create_all, then the additive DDL — core/database.py, where e.g. the
# one-open-order partial unique index lives) is built by the migrator AS the owner role; and every
# test then runs AS the restricted RUNTIME role (commerce_app: DML only, no DDL, no TRUNCATE, and no
# UPDATE / DELETE on the order event log or receipts). So the whole suite doubles as the proof that
# the application's workflows need nothing more. CI runs it this way (ci/test-backend.sh commerce).
_PG_MODE = os.environ.get("COMMERCE_TEST_DB", "sqlite").strip().lower() == "postgres"


@pytest.fixture(scope="session")
def _pg_template():
    import uuid

    from sqlalchemy import text
    from sqlalchemy.engine import make_url

    from PE.commerce.core import database as cdb
    import PE.commerce.models  # noqa: F401
    from PE.ops.db import privileges as P

    url = os.environ.get("COMMERCE_TEST_PG_URL")
    if not url:
        pytest.fail("COMMERCE_TEST_DB=postgres needs COMMERCE_TEST_PG_URL (a disposable PostGIS server)")
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    tag = uuid.uuid4().hex[:8]
    name = "ctmpl_" + tag
    model = P.COMMERCE.with_prefix(f"ct{tag}_")
    with admin.connect() as c:
        c.execute(text(f"CREATE DATABASE {name}"))
    tmpl_url = make_url(url).set(database=name)
    eng = create_engine(tmpl_url)
    # M7 security hardening: the tenant principal is a database-verified assertion of the Weespas session authority.
    # The suite stands in for the authority with a key generated here and registered in this DISPOSABLE template
    # (every per-test database is a copy) exactly as an operator registers the real one; requests that carry no
    # authority answer (the fixed test principal) get an assertion through tenancy.ASSERTION_SOURCE (test-only hook).
    from PE.ops.db import assertions as A
    signer, public_pem = A.generate_signer(f"test-authority-{tag}", A.ISSUER_AUTHORITY)
    # 2026-12-15: a SYNTHETIC Project Owner (tests/owner_decision_support.py) — its key registered in this disposable
    # template only, presented by the migrator — so the suites can record TEST-ONLY financial authorities
    from .owner_decision_support import TestOwner
    test_owner = TestOwner(tag)
    with eng.begin() as c:
        P.provision(c, model, log=lambda *_: None)          # roles, PostGIS, ownership, grants, the verifier
        A.register_key(c, kid=signer.kid, issuer=A.ISSUER_AUTHORITY, audience=A.AUD_COMMERCE, public_pem=public_pem,
                       purposes=["tenant"], presenters=[model.readwrite[0]], max_lifetime_s=300)
        test_owner.register(c, model.migrator)
    eng.dispose()
    _PG_TEST_OWNER[tag] = test_owner
    from PE.commerce.core import tenancy as _t
    _t.ASSERTION_SOURCE = lambda sub: signer.mint(audience=A.AUD_COMMERCE, purpose="tenant", subject=sub,
                                                  cnf=A.process_presenter().jwk())
    # OD-30 at the database: the acceptance guard needs the authority's `building_review` assertion (the same key under
    # its review key id, profile commerce-review). HARNESS ONLY: besides commerce_references — the one presenter of
    # production — the suite's fixture role (commerce_app) may present it, because the suite calls accept_review
    # directly on its fixture session (CALLER_SESSION_HOOK below). The production binding — references only, and
    # commerce_app refused — is proven on a production-provisioned database in tests/test_od30_database_enforcement_postgres.py.
    import dataclasses

    from PE.commerce.services import reviewer_authority as _ra
    review_signer = dataclasses.replace(signer, kid=signer.kid + ".review")
    prefix = model.owner[: -len("commerce_owner")]
    # (M8 / WP-C8 fix: this engine used to be left to the garbage collector — `with create_engine(...).begin()` —
    # and its idle connection to the TEMPLATE then made `CREATE DATABASE … TEMPLATE` of the first tests fail with
    # "source database is being accessed by other users" whenever the collector was late. It is disposed now, and
    # the fixture checks below that nothing is left connected to the template.)
    review_engine = create_engine(tmpl_url)
    with review_engine.begin() as c:
        A.register_key(c, kid=review_signer.kid, issuer=A.ISSUER_AUTHORITY, audience=A.AUD_COMMERCE,
                       public_pem=public_pem, purposes=["building_review"],
                       presenters=[prefix + "commerce_references", model.readwrite[0]], max_lifetime_s=300)
    review_engine.dispose()
    _ra.ASSERTION_SOURCE = lambda sub: review_signer.mint(audience=A.AUD_COMMERCE, purpose="building_review",
                                                          subject=sub, cnf=A.process_presenter().jwk())
    owner = create_engine(tmpl_url.set(username=model.migrator, password=None))

    @event.listens_for(owner, "connect")
    def _as_owner(dbapi_conn, _rec):
        cur = dbapi_conn.cursor()
        cur.execute(f"SET ROLE {model.owner}")
        cur.close()
        dbapi_conn.commit()

    cdb.Base.metadata.create_all(owner)
    with owner.begin() as c:
        for stmt in cdb._ADDITIVE_DDL:
            c.execute(text(stmt))
    cdb.apply_row_security(owner, model)                    # OD-27: production's row-level security, as installed
    with owner.begin() as c:
        # TEST HARNESS ONLY (never in the production DDL): the suite SEEDS rows of many users and shops through the
        # one db_session, as no production code path does. Outside a request — no principal bound — the runtime
        # role may therefore act on every row when the harness says so (pe.test_fixture, set by _fixture_context
        # below for db_session only). Inside a request the route binds its principal and the flag is OFF: every
        # request path of the suite runs under the real policies. Purpose sessions use their own roles (no flag).
        from PE.commerce.core import rls
        for table in rls.TABLES:
            c.execute(text(f"CREATE POLICY ct_test_fixture ON {table} TO {model.readwrite[0]} "
                           "USING (current_setting('pe.test_fixture', true) = 'on') "
                           "WITH CHECK (current_setting('pe.test_fixture', true) = 'on')"))
        P.apply_grants(c, model)
        assert P.audit(c, model) == []
    owner.dispose()
    # A template can only be copied while nobody is connected to it: every engine above is disposed. (A backend
    # takes a moment to exit after its client closed: a short, bounded wait — then the harness fails HERE, naming
    # the cause, instead of in the first tests.)
    import time as _time
    deadline = _time.monotonic() + 10
    while True:
        with admin.connect() as c:
            left = c.execute(text("SELECT count(*) FROM pg_stat_activity WHERE datname = :d "
                                  "AND backend_type = 'client backend'"), {"d": name}).scalar()
        if not left or _time.monotonic() > deadline:
            break
        _time.sleep(0.05)
    assert left == 0, f"{left} connection(s) left open on the template database {name}: dispose every engine on it"
    _PG_TEST_OWNER["current"] = test_owner
    yield admin, tmpl_url, name, model
    _t.ASSERTION_SOURCE = None
    _ra.ASSERTION_SOURCE = None
    with admin.connect() as c:
        c.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
        for role in reversed(model.all_roles):
            c.execute(text(f"DROP ROLE IF EXISTS {role}"))
    admin.dispose()


_FIXTURE_SESSION = "pe_test_fixture_session"
_PG_TEST_OWNER: dict = {}


def _fixture_context(session, connection, scope):
    """PostgreSQL harness only: db_session acts on every row while NO principal is bound (seeding, direct service
    calls), and under the real policies while a request has bound one (core/tenancy.py CONTEXT_HOOKS)."""
    if not session.info.get(_FIXTURE_SESSION):
        return
    from sqlalchemy import text
    connection.execute(text("SELECT set_config('pe.test_fixture', :v, true)"),
                       {"v": "on" if scope is None else ""})


def _direct_call_on_fixture_session(session, _purpose):
    """A purpose function the suite calls DIRECTLY on db_session (no principal bound: seeding / unit level) uses that
    session — it sees the uncommitted seed, as on SQLite. Under a request (principal bound) the purpose's own role."""
    from PE.commerce.core import tenancy
    return bool(session.info.get(_FIXTURE_SESSION)) and tenancy.scope_of(session) is None


if _PG_MODE:
    from PE.commerce.core import tenancy as _tenancy
    _tenancy.CONTEXT_HOOKS.append(_fixture_context)
    _tenancy.CALLER_SESSION_HOOK = _direct_call_on_fixture_session


def _pg_db_session(request):
    import uuid

    from sqlalchemy import text

    admin, tmpl_url, tmpl, model = request.getfixturevalue("_pg_template")
    name = "ct_" + uuid.uuid4().hex[:12]
    runtime = model.readwrite[0]
    # @pytest.mark.db_owner: the few tests of a DEVELOPMENT tool that legitimately rewrites rows the
    # runtime role may never touch (scripts/seed_weesstock_credit.py back-dates and purges seeded
    # receipts and order events) run as the owner — exactly what that tool needs in a real stack.
    as_owner = request.node.get_closest_marker("db_owner") is not None
    role = model.migrator if as_owner else runtime
    with admin.connect() as c:
        c.execute(text(f"CREATE DATABASE {name} TEMPLATE {tmpl} OWNER {model.owner}"))
        # A database's own ACL is not copied from its template: restore the provisioned one.
        c.execute(text(f"REVOKE ALL ON DATABASE {name} FROM PUBLIC"))
        c.execute(text(f"GRANT CONNECT ON DATABASE {name} TO {runtime}, {model.migrator}"))
    engine = create_engine(tmpl_url.set(database=name, username=role, password=None))
    if as_owner:
        @event.listens_for(engine, "connect")
        def _as_owner(dbapi_conn, _rec):
            cur = dbapi_conn.cursor()
            cur.execute(f"SET ROLE {model.owner}")
            cur.close()
            dbapi_conn.commit()
    db = sessionmaker(bind=engine)()
    db.info[_FIXTURE_SESSION] = True
    from PE.commerce.core import tenancy
    purpose_engines = {}
    if not as_owner:
        # OD-28: the cross-shop purposes of this database run as their own roles, as in production.
        roles = dict(zip(tenancy.PURPOSES, (tenancy.PURPOSES[p][1] for p in tenancy.PURPOSES)))
        prefix = model.owner[: -len("commerce_owner")]
        with admin.connect() as c:
            c.execute(text(f"GRANT CONNECT ON DATABASE {name} TO "
                           + ", ".join(prefix + r for r in roles.values())))
        purpose_engines = {p: create_engine(tmpl_url.set(database=name, username=prefix + r, password=None))
                           for p, r in roles.items()}
    tenancy.override_purpose_engines(purpose_engines)
    from . import owner_decision_support as _ods
    decisions = _ods.owner_engine(tmpl_url.set(database=name), model.migrator, model.owner)
    previous, _ods.RECORDER = _ods.RECORDER, _ods.pg_recorder(decisions, _PG_TEST_OWNER["current"])
    try:
        yield db
    finally:
        _ods.RECORDER = previous
        decisions.dispose()
        tenancy.override_purpose_engines({})
        db.close()
        engine.dispose()
        for e in purpose_engines.values():
            e.dispose()
        with admin.connect() as c:
            c.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))


@pytest.fixture
def db_session(request):
    """A fresh database with all commerce tables: in-memory SQLite (math funcs registered), or —
    with COMMERCE_TEST_DB=postgres — a fresh PostgreSQL + PostGIS database (see above)."""
    if _PG_MODE:
        yield from _pg_db_session(request)
        return
    from PE.commerce.core.database import Base
    import PE.commerce.models  # noqa: F401 — register tables on Base.metadata

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    event.listen(engine, "connect", _register_sqlite_math)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    db = Session()
    from . import owner_decision_support as _ods
    previous, _ods.RECORDER = _ods.RECORDER, _ods.sqlite_recorder(db)
    try:
        yield db
    finally:
        _ods.RECORDER = previous
        db.close()
        engine.dispose()


@pytest.fixture
def client(db_session):
    """A TestClient with get_db overridden to the test session and auth bypassed by a
    fixed principal. Use the `auth_*` helpers in test_auth.py for real token verification."""
    from fastapi.testclient import TestClient

    from PE.commerce.main import app
    from PE.commerce.core.auth import CommercePrincipal, get_current_principal
    from PE.commerce.core.database import get_db

    def _override_db():
        yield db_session

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_principal] = lambda: CommercePrincipal(
        sub="test-user", role="user", scopes=("commerce_trade", "read:feed")
    )
    yield TestClient(app)
    app.dependency_overrides.clear()


# --- OD-30: a designated building-review reviewer, for the tests that exercise an acceptance -----------------------
# A SYNTHETIC Weespas subject, designated in the DISPOSABLE test database only (never a seed, a migration or a
# configuration file: tests/test_reviewer_designation.py checks the source tree for that). On PostgreSQL the
# designation is written as production writes it: by the migration credential (SET ROLE owner) — the runtime role
# cannot. The token is a real RS256 Commerce token signed with the dev key pair; the session authority is disabled
# in this suite (SESSION_AUTHORITY_MODE above), and tests/test_reviewer_designation.py runs it enabled too.
TEST_REVIEWER_SUBJECT = "od30-test-reviewer"


def mint_commerce_token(sub: str, *, role: str = "user", sid: str | None = None, minutes: int = 10) -> str:
    from datetime import timedelta

    import jwt
    claims = {"sub": sub, "role": role, "scope": "commerce_trade", "scopes": ["read:feed", "create:trades"],
              "exp": datetime.now(timezone.utc) + timedelta(minutes=minutes)}
    if sid:
        claims["sid"] = sid
    return jwt.encode(claims, (_KEYS / "insar_jwt_private.pem").read_text(), algorithm="RS256")


def owner_engine_for(request, db_session):
    """An engine on db_session's database as the OWNER role (PostgreSQL: the migrator + SET ROLE owner) — the
    credential that writes migration-only rows. SQLite: db_session's own bind."""
    if not _PG_MODE:
        return db_session.get_bind()
    _admin, _tmpl_url, _tmpl, model = request.getfixturevalue("_pg_template")
    url = db_session.get_bind().url.set(username=model.migrator, password=None)
    eng = create_engine(url)

    @event.listens_for(eng, "connect")
    def _as_owner(dbapi_conn, _rec):
        cur = dbapi_conn.cursor()
        cur.execute(f"SET ROLE {model.owner}")
        cur.close()
        dbapi_conn.commit()
    request.addfinalizer(eng.dispose)
    return eng


def record_designation(request, db_session, subject: str, action: str = "designate", **extra) -> int:
    from sqlalchemy import insert

    from PE.commerce.models.business import BuildingReviewerDesignation
    eng = owner_engine_for(request, db_session)
    values = {"subject": subject, "action": action, "designated_by": "test: the Project Owner (synthetic)",
              "approval_reference": "TEST-ONLY synthetic approval", **extra}
    if eng is db_session.get_bind():
        row = BuildingReviewerDesignation(**values)
        db_session.add(row)
        db_session.commit()
        return row.id
    with eng.begin() as c:
        return c.execute(insert(BuildingReviewerDesignation).values(**values)
                         .returning(BuildingReviewerDesignation.id)).scalar()


@pytest.fixture
def designated_reviewer(request, db_session):
    """(VerifiedReviewer, token) of a synthetic reviewer the 'Owner' designated in this disposable database."""
    from PE.commerce.services import reviewer_authority as ra
    record_designation(request, db_session, TEST_REVIEWER_SUBJECT)
    token = mint_commerce_token(TEST_REVIEWER_SUBJECT, sid="od30-test-session")
    return ra.verify_reviewer_token(token), token
