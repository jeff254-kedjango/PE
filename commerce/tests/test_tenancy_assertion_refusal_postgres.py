"""A request whose database identity assertion is refused mid-request answers 503 — not a masked 500 (2026-12-16).

Found by the development seeder's volume run: when the database refuses a request's assertion (e.g. it expired while
the request was still running) or the connection drops, the request's teardown (``tenancy.restore`` → ``_reapply`` →
``pe_auth.clear()``) ran a statement inside the ABORTED transaction and raised a second, unmapped error that masked
the first → a bare 500. Now the aborted transaction is rolled back (its binding is discarded with it — fail closed),
so the original refusal reaches the existing handler: SQLSTATE 28000 is a psycopg2 OperationalError → 503 with
Retry-After (main.py ``database_unavailable``). No data is served in either case.

DISPOSABLE PostgreSQL only, production role model, the real application as ``commerce_app``.
"""
import time

import pytest
from sqlalchemy import text

from PE.commerce.core import tenancy
from PE.ops.db import assertions as A

from .governance_support import API, auth
from .operations_pg_support import build_database, drop_database, serving
from .test_schema_postgis import _PG_URL

pytestmark = pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set")


@pytest.fixture(scope="module")
def it():
    db = build_database("tnref")
    try:
        yield db
    finally:
        drop_database(db)


def test_an_expired_assertion_is_refused_by_the_database_and_answers_503_not_500(it):
    with serving(it) as make_client:
        client = make_client()
        ok = client.post(f"{API}/businesses", json={"trading_name": "Synthetic Refusal Duka"},
                         headers=auth("tnref-owner"))
        assert ok.status_code in (200, 201), ok.text                  # a valid assertion works
        fresh = tenancy.ASSERTION_SOURCE
        # the authority's assertion for this request has ALREADY expired (minted 10 minutes ago)
        tenancy.ASSERTION_SOURCE = lambda sub: it.signer.mint(audience=A.AUD_COMMERCE, purpose="tenant", subject=sub,
                                                              cnf=A.process_presenter().jwk(),
                                                              now=time.time() - 600)
        try:
            r = client.get(f"{API}/businesses", headers=auth("tnref-owner"))
            assert r.status_code == 503, (r.status_code, r.text)
            assert r.headers.get("retry-after") == "2" and "trading_name" not in r.text
            w = client.post(f"{API}/businesses", json={"trading_name": "Must Not Exist"}, headers=auth("tnref-owner"))
            assert w.status_code == 503, (w.status_code, w.text)
        finally:
            tenancy.ASSERTION_SOURCE = fresh
        # nothing was written under the refused assertion; the next request with a fresh assertion works again
        with it.engine("owner").connect() as c:
            assert c.execute(text("SELECT count(*) FROM businesses WHERE trading_name = 'Must Not Exist'")).scalar() == 0
        again = client.get(f"{API}/businesses", headers=auth("tnref-owner"))
        assert again.status_code == 200, again.text


def test_unbinding_an_aborted_transaction_rolls_it_back_instead_of_masking_the_error(it):
    from sqlalchemy.orm import Session
    from sqlalchemy.exc import DBAPIError
    with Session(bind=it.engine("commerce_app")) as db:
        tenancy.bind(db, tenancy.principal_scope("tnref-owner", it.signer.mint(
            audience=A.AUD_COMMERCE, purpose="tenant", subject="tnref-owner", cnf=A.process_presenter().jwk())))
        db.execute(text("SELECT 1"))
        with pytest.raises(DBAPIError):
            db.execute(text("SELECT 1/0"))                            # the transaction is now aborted
        tenancy.restore(db, None)                                      # must not raise InFailedSqlTransaction
        assert not db.in_transaction()                                 # rolled back
        assert db.execute(text("SELECT pe_auth.claims('pe-db:commerce')")).scalar() is None   # no binding survives


def test_unbinding_after_a_failed_flush_rolls_back_instead_of_raising_pending_rollback(it):
    """A write whose flush failed (e.g. the assertion was refused when the flush began the transaction) leaves the
    session in 'pending rollback'; the request teardown must roll it back, not raise PendingRollbackError."""
    from sqlalchemy.exc import DBAPIError
    from sqlalchemy.orm import Session
    from PE.commerce.models.business import Business
    expired = it.signer.mint(audience=A.AUD_COMMERCE, purpose="tenant", subject="tnref-owner",
                             cnf=A.process_presenter().jwk(), now=time.time() - 600)
    with Session(bind=it.engine("commerce_app")) as db:
        tenancy.bind(db, tenancy.principal_scope("tnref-owner", expired))
        db.add(Business(owner_user_uuid="tnref-owner", trading_name="Must Not Exist Either"))
        with pytest.raises(DBAPIError):
            db.flush()                                                 # begins the transaction → refused
        tenancy.restore(db, None)                                      # must not raise PendingRollbackError
        assert not db.in_transaction()
