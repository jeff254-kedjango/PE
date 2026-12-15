"""Harness of the M9 / WP-C9 PostgreSQL suites: a database provisioned exactly as production (ops/db/privileges.py
COMMERCE: owner / migrator / the restricted runtime role / the purpose roles), installed by the migration path
(core/database.create_tables as the owner, with the model) — NO test-harness policy — and the REAL application served
on ``commerce_app`` through a connection pool, each request with its own session and its principal a
database-verified assertion (the suite stands in for the session authority with a key registered in this disposable
database only, as tests/test_governance_isolation_postgres.py does).

Everything the suites seed is written THROUGH THE API by the persons themselves (the Owner registers the business,
the invited person accepts, the Manager creates the catalogue, the customer checks out) — so the seed is itself the
proof that the workflows need nothing but the runtime role and its policies.
"""
from __future__ import annotations

import threading
import uuid
from contextlib import contextmanager

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from PE.commerce.core import tenancy
from PE.commerce.core.database import create_tables
from PE.ops.db import assertions as A
from PE.ops.db import privileges as P

from .owner_decision_support import TestOwner
from .test_schema_postgis import _admin
from .test_tenant_isolation_postgres import Iso


def build_database(prefix: str) -> Iso:
    tag = uuid.uuid4().hex[:8]
    it = Iso(f"{prefix}_{tag}", P.COMMERCE.with_prefix(f"{prefix[:2]}{tag}_"))
    _admin(f"CREATE DATABASE {it.name}")
    eng = create_engine(it.url())
    it.signer, public_pem = A.generate_signer(f"authority-{tag}", A.ISSUER_AUTHORITY)
    # 2026-12-15: the SYNTHETIC Project Owner of this disposable database (tests/owner_decision_support.py)
    it.test_owner = TestOwner(tag)
    with eng.begin() as c:
        P.provision(c, it.model, log=lambda *_: None)
        A.register_key(c, kid=it.signer.kid, issuer=A.ISSUER_AUTHORITY, audience=A.AUD_COMMERCE,
                       public_pem=public_pem, purposes=["tenant"], presenters=[it.role("commerce_app")],
                       max_lifetime_s=300)
        it.test_owner.register(c, it.model.migrator)
    eng.dispose()
    owner = it.engine("owner")
    create_tables(bind=owner, model=it.model)              # the migration path, as db_migrate runs it
    with owner.begin() as c:
        P.apply_grants(c, it.model)
    return it


def drop_database(it: Iso) -> None:
    it.dispose()
    _admin(f"DROP DATABASE IF EXISTS {it.name} WITH (FORCE)")
    for role in reversed(it.model.all_roles):
        _admin(f"DROP ROLE IF EXISTS {role}")


@contextmanager
def serving(it: Iso, pool_size: int = 8):
    """The real application on ``commerce_app`` through ONE pool: yields a factory of TestClients (one per thread)."""
    from fastapi.testclient import TestClient

    from PE.commerce.core.database import get_db
    from PE.commerce.main import app

    eng = create_engine(it.url(it.role("commerce_app")), pool_size=pool_size, max_overflow=0, pool_pre_ping=True,
                        pool_timeout=60)
    factory = sessionmaker(bind=eng, autoflush=False)

    def _db():
        db = tenancy.mark_request_session(factory())
        try:
            yield db
        finally:
            db.close()

    from . import owner_decision_support as ODS
    if getattr(it, "test_owner", None) is None:          # a database built by a test of its own (e.g. an upgrade)
        it.test_owner = TestOwner(uuid.uuid4().hex[:8])
        admin = create_engine(it.url())
        with admin.begin() as c:
            it.test_owner.register(c, it.model.migrator)
        admin.dispose()
    previous_recorder, ODS.RECORDER = ODS.RECORDER, ODS.pg_recorder(it.engine("owner"), it.test_owner)
    previous = tenancy.ASSERTION_SOURCE
    tenancy.ASSERTION_SOURCE = lambda sub: it.signer.mint(audience=A.AUD_COMMERCE, purpose="tenant", subject=sub,
                                                          cnf=A.process_presenter().jwk())
    app.dependency_overrides.clear()
    app.dependency_overrides[get_db] = _db
    try:
        yield lambda: TestClient(app, raise_server_exceptions=False)
    finally:
        app.dependency_overrides.clear()
        tenancy.ASSERTION_SOURCE = previous
        ODS.RECORDER = previous_recorder
        eng.dispose()


def establish(it: Iso, conn, principal: str | None) -> None:
    """Bind ``principal`` to the transaction of ``conn`` the way the application does: a verified assertion."""
    if principal:
        A.establish(conn, it.signer.mint(audience=A.AUD_COMMERCE, purpose="tenant", subject=principal,
                                         cnf=A.process_presenter().jwk()), A.AUD_COMMERCE)
    conn.execute(text("SELECT set_config('pe.view_session', '', true)"))


def together(n: int, work) -> list:
    """Run ``work(i)`` in ``n`` threads released at the same instant; the results in thread order. An exception in a
    thread is returned in its place (the caller asserts on it)."""
    barrier = threading.Barrier(n)
    results: list = [None] * n

    def run(i):
        try:
            barrier.wait(timeout=60)
            results[i] = work(i)
        except Exception as exc:                          # noqa: BLE001 - reported to the asserting test
            results[i] = exc

    threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=300)
    return results


def scalar(it: Iso, sql: str, **params):
    """A value read with the OWNER's rights (the truth, whatever a policy shows a runtime role)."""
    with it.engine("owner").connect() as c:
        return c.execute(text(sql), params).scalar()


def rows(it: Iso, sql: str, **params) -> list:
    with it.engine("owner").connect() as c:
        return [tuple(r) for r in c.execute(text(sql), params)]
