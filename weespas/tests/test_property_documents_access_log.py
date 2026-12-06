"""property_document_access_log and the document principal — the application side (SQLite).

The database enforcement itself is PostgreSQL's (tests/postgres/test_property_document_row_security.py).
Here, on the developer database, what the APPLICATION does around it:

  * every route records its decision — access, refusal, upload, change of sharing with its
    acknowledgement, delete — with the principal it bound, and the record holds no title, file name,
    storage key or IP;
  * a refused request leaves its record (committed before the refusal) and nothing else;
  * the retention sweep runs as the `retention` principal and records each reminder and deletion;
  * the principal: who it is for each caller, that every SessionLocal session starts with the empty
    one, and that nothing is sent to a database that is not PostgreSQL.
"""
from __future__ import annotations

import json
from datetime import timedelta

import pytest

from PE.weespas.core import db_context
from PE.weespas.models.property_document_security import PropertyDocumentAccessLog

from tests.property_document_helpers import (
    API, SIX_MONTH_END, T0, act_as, close_env, docs_url, make_document, make_env, owner_upload, upload,
)


@pytest.fixture
def env(monkeypatch, tmp_path):
    ctx = make_env(monkeypatch, tmp_path)
    yield ctx
    close_env(ctx)


def _log(env) -> list[tuple]:
    env["db"].expire_all()
    rows = env["db"].query(PropertyDocumentAccessLog).order_by(PropertyDocumentAccessLog.occurred_at,
                                                                PropertyDocumentAccessLog.id).all()
    return [(r.principal, r.actor_user_id, r.property_id, r.document_id, r.action, r.outcome, r.detail)
            for r in rows]


def test_each_route_records_its_decision(env):
    lid = env["listing"].id
    owner, user = env["owner"], env["user"]
    doc = owner_upload(env, visibility="private", title="Flat 4B tenant list", filename="tenant-register.pdf")["id"]
    pub = owner_upload(env, visibility="public")["id"]
    act_as(owner)
    assert upload(env, visibility="public", acknowledged=False).status_code == 409
    act_as(None)
    assert env["client"].get(docs_url(env)).status_code == 200
    assert env["client"].get(docs_url(env, doc, "file")).status_code == 404
    assert env["client"].get(docs_url(env, pub, "file")).status_code == 200
    act_as(env["other_agent"])         # an agent, not this listing's owner: refused BY THE ROUTE
    assert env["client"].get(docs_url(env, doc)).status_code == 403
    act_as(owner)
    assert env["client"].put(docs_url(env, doc, "visibility"),
                             json={"visibility": "interested", "acknowledged": True}).status_code == 200
    assert env["client"].delete(docs_url(env, doc)).status_code == 204
    got = _log(env)
    assert ("user", owner.id, lid, doc, "upload", "allowed", "private_acknowledged") in got
    assert ("user", owner.id, lid, None, "upload", "refused", "confirmation_required") in got
    assert ("public", None, lid, None, "list", "allowed", "shown=1") in got
    assert ("public", None, lid, doc, "download", "refused", "not_found_or_not_permitted") in got
    assert ("public", None, lid, pub, "download", "allowed", "public") in got
    assert ("user", env["other_agent"].id, lid, doc, "owner_view", "refused", "not_listing_owner") in got
    assert ("user", owner.id, lid, doc, "visibility_change", "allowed", "private_to_interested_acknowledged") in got
    assert ("user", owner.id, lid, doc, "delete", "allowed", "owner_request") in got
    text = json.dumps(got)
    for secret in ("Flat 4B", "tenant-register", "private_documents", ".pdf", "testclient", "127.0.0.1"):
        assert secret not in text, secret


def test_a_refusal_leaves_its_record_and_nothing_else(env):
    act_as(env["staff"])                                  # no bypass: the owner route refuses staff
    r = env["client"].post(docs_url(env), data={"kind": "floor_plan", "visibility": "public", "acknowledged": "true"},
                           files={"file": ("plan.pdf", b"%PDF-1.4 x", "application/pdf")})
    assert r.status_code == 403
    assert env["client"].get(f"{API}/properties/does-not-exist/documents").status_code == 404
    got = _log(env)
    assert sorted(g[4:] for g in got) == [("list", "refused", "listing_not_found"),
                                          ("upload", "refused", "not_listing_owner")]
    by_action = {g[4]: g for g in got}
    assert by_action["upload"][:3] == ("user", env["staff"].id, env["listing"].id)
    assert by_action["list"][:3] == ("user", env["staff"].id, "does-not-exist")   # what was requested, as requested


def test_an_id_that_is_not_an_id_is_not_recorded(env):
    act_as(None)
    weird = "x" * 80
    assert env["client"].get(docs_url(env, weird, "file")).status_code == 404
    assert _log(env)[-1][3] is None


def test_the_retention_sweep_records_its_actions_as_the_retention_principal(env):
    from PE.weespas.services.property_document_tasks import run_retention_sweep
    never = make_document(env, visibility="private", uploaded_at=T0)
    never_id = never.id
    counts = run_retention_sweep(env["db"], now=SIX_MONTH_END - timedelta(days=10))
    assert counts["deletion_warnings"] == 1
    counts = run_retention_sweep(env["db"], now=SIX_MONTH_END)
    assert counts["deleted"] == 1
    assert db_context.current(env["db"]).kind == db_context.KIND_RETENTION
    got = [g for g in _log(env) if g[3] == never_id]
    assert sorted((g[0], g[1], g[4]) for g in got) == [
        ("retention", None, "retention_availability_warning"),
        ("retention", None, "retention_deleted"),
        ("retention", None, "retention_deletion_warning"),
    ], got


# ---- the principal -------------------------------------------------------------------------------

def test_the_principal_of_each_caller(env):
    assert db_context.for_user(None) == db_context.public()
    p = db_context.for_user(env["admin"])
    assert (p.kind, p.user_id, p.unlocked) == ("user", env["admin"].id, ())     # staff / admin: an account, no more
    p = db_context.for_user(env["revealer"], unlocked=["b", "a", "a"])
    assert p.unlocked == ("a", "b")
    # M7: who the database decides for is a verified assertion — no custom settings carry an identity any more
    assert not db_context.NONE.needs_assertion and db_context.NONE.kind == ""
    assert db_context.retention().kind == "retention" and db_context.retention().needs_assertion
    assert db_context.listing_state("L1", False) == db_context.DocumentPrincipal(
        "listing_state", listing_id="L1", listing_active=False)
    assert db_context.listing_state("L1", False).needs_assertion and not db_context.public().needs_assertion


def test_every_session_of_the_application_starts_with_the_empty_principal():
    from PE.weespas.core.database import SessionLocal
    db = SessionLocal()
    try:
        assert db.info[db_context.KEY] is db_context.NONE
        db_context.bind(db, db_context.public())
        assert db_context.current(db) == db_context.public()
    finally:
        db.close()
    assert SessionLocal().info[db_context.KEY] is db_context.NONE       # a new session: empty again


def test_nothing_is_sent_to_a_database_that_is_not_postgresql(env, monkeypatch):
    """The document principal is PostgreSQL's (a verified assertion: pe_auth.challenge / pe_auth.establish, the
    transaction-local `public` setting, pe_auth.clear). On SQLite — or any other engine — none of it is issued, no
    assertion is minted and no proof is signed, for EVERY kind of principal and on every path that applies one
    (bind, the after_begin listener at each new transaction, apply, temporarily). Observed at the driver: every
    statement the engine sends is recorded."""
    from sqlalchemy import event, text

    from PE.ops.db import assertions as A
    from PE.weespas.core import db_assertions

    db = env["db"]
    engine = db.get_bind()
    assert engine.dialect.name == "sqlite"
    sent: list[str] = []

    def record(_conn, _cursor, statement, _params, _context, _many):
        sent.append(statement)

    def forbidden(*_a, **_kw):
        raise AssertionError("a database assertion was minted / proven / presented for a non-PostgreSQL database")

    # a signer IS configured (so a mint would succeed): the guard must be the dialect, not a missing key
    signer, _public = A.generate_signer("unit-test", A.ISSUER_WEESPAS_API)
    db_assertions.override(document=signer)
    monkeypatch.setattr(A, "establish", forbidden)
    monkeypatch.setattr(A.Signer, "mint", forbidden)
    monkeypatch.setattr(A.Presenter, "proof", forbidden)
    event.listen(engine, "before_cursor_execute", record)
    principals = (db_context.public(), db_context.for_user(env["owner"], unlocked=["L1"]), db_context.retention(),
                  db_context.listing_state("L1", False), db_context.NONE)
    try:
        for principal in principals:
            db_context.bind(db, principal)            # applied to the open transaction, if any
            db.commit()
            assert db.execute(text("SELECT 1")).scalar() == 1      # after_begin ran at this begin
            conn = db.connection()
            db_context.apply(conn, principal, reapply=True)
            with db_context.temporarily(conn, db_context.listing_state("L1", True), principal):
                pass
            db.rollback()
        issued = [s for s in sent if any(k in s for k in ("pe_auth", "set_config", "weespas.doc_"))]
        assert issued == [] and any(s.strip() == "SELECT 1" for s in sent), issued

        # Control: the same calls DO issue the PostgreSQL statements when the connection is taken for PostgreSQL —
        # so the recorder above would have seen them (the test is able to fail).
        monkeypatch.setattr(db_context, "_is_postgres", lambda _c: True)
        sent.clear()
        with pytest.raises(Exception):
            db_context.apply(db.connection(), db_context.public(), reapply=True)      # SQLite has no pe_auth
        db.rollback()
        assert any("pe_auth.clear" in s for s in sent), sent
    finally:
        event.remove(engine, "before_cursor_execute", record)
        db_assertions.override()
        db_context.bind(db, db_context.NONE)
