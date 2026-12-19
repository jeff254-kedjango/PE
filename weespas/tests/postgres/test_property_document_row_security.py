"""Property documents — the DATABASE boundary: row-level security under the real role model.

Revision c1d2e3f4a5b6 (models/property_document_security.py). Everything runs on a real PostgreSQL 14
server, in a database provisioned and installed by the project's migration process under the real role
model (owner / migrator / API / worker / authority / backup), and every statement is executed AS the
credential it is about, by direct SQL — never as the owner on its behalf:

  * install: the model SQL is the migration SQL; ENABLE + FORCE and the policies on the three relations;
    audit, runtime self-checks and the start-up readiness check are clean;
  * direct SELECT / JOIN / COPY as the API, worker and authority credentials: without a principal, with a
    malformed / unknown / mis-bound one — no private or interested row; public principal — public only;
    owner principal — the owner's listings incl. private, deleted and withdrawn; interested principal —
    the interested documents of the listing it is eligible for only; another user, staff, administrator —
    public only (no bypass); history and access log invisible to non-owners;
  * the runtime credentials cannot bypass: no BYPASSRLS, not owner, no SET ROLE owner, cannot disable /
    unforce / alter / drop / add a policy, cannot switch row_security off, cannot delete a document row;
  * writes the database refuses: another user's insert / change, an unacknowledged choice, a history row
    that lies about the visibility, a retention job changing a sharing choice or deleting early;
  * the API's decisions and the database's agree for a matrix of actors × documents (list and download);
  * every access, refusal, upload, change (with its acknowledgement) and retention action is recorded;
  * the retention rule by the DATABASE clock: deleted exactly when due and never available (private time
    and withdrawn time do not count), never earlier, never one that was available, never another kind;
  * a request that commits twice keeps its principal; ≥ 2,000 interleaved pooled transactions (commit,
    rollback, exception, failing statement) never leak one;
  * production start-up refuses a database whose row security is missing, disabled, unforced, widened or
    whose helpers became SECURITY DEFINER; `db_migrate upgrade` repairs it; an upgraded database equals a
    fresh install; a downgrade keeps the protection; backup reads everything and writes nothing;
  * the latency the policies add, measured (bounded).
"""
from __future__ import annotations

import importlib.util
import io
import json
import random
import statistics
import threading
import time
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from PE.ops.db import privileges as P
from PE.weespas.core import db_context
from PE.weespas.core.schema_check import document_row_security_findings
from PE.weespas.models.analytics import Favorite
from PE.weespas.models.property_document import KIND_FLOOR_PLAN, PropertyDocument
from PE.weespas.models.property_document_security import (
    ACCESS_LOG_APPEND_ONLY_SQL, ROW_SECURITY_SQL, ROW_SECURITY_TABLES,
)
from PE.weespas.models.user import UserRole
from PE.weespas.services import property_document_service as documents
from PE.weespas.services.property_document_tasks import run_retention_sweep

from tests.building_identity_helpers import make_agent, make_listing, make_user
from tests.property_document_helpers import API, PDF, T0

from .test_migration_upgrade import REPO
from .test_privilege_separation import _boot, _drop, _env, _migrate, _run, fresh_separated  # noqa: F401
from .test_property_document_events_guard import (  # noqa: F401  (own_world: a fixture used below)
    _open_world, _role, _strip_row_security, own_world,
)

# M7 security hardening: d2e3f4a5b6c7 (the verified document principal) follows c1d2e3f4a5b6 (row-level security).
# M12 / WP-C12 (2026-12-17): the shop floor (e3f4a5b6c7d8) follows the verified principal; platform memos
# (f4a5b6c7d8e9, 2026-12-19) follow it and are the head.
HEAD, ROW_SECURITY_REV, PREVIOUS = "f4a5b6c7d8e9", "c1d2e3f4a5b6", "b0c1d2e3f4a5"
VERIFIED_PRINCIPAL_REV = "d2e3f4a5b6c7"
MIGRATION = REPO / "weespas/migrations/versions/d2e3f4a5b6c7_property_document_verified_principal.py"
ROW_SECURITY_MIGRATION = REPO / "weespas/migrations/versions/c1d2e3f4a5b6_property_document_row_security.py"
DOCS, EVENTS, LOG = ROW_SECURITY_TABLES
ALL_POLICIES = {DOCS: {"pd_read", "pd_create", "pd_change", "pd_remove"},
                EVENTS: {"pde_read", "pde_append", "pde_owner_change", "pde_owner_remove"},
                LOG: {"pdal_read", "pdal_append", "pdal_owner_change", "pdal_owner_remove"}}


# ---- helpers ------------------------------------------------------------------------------------

def _migration_module(path=MIGRATION):
    spec = importlib.util.spec_from_file_location(f"migration_{path.stem}", path)
    mod = importlib.util.module_from_spec(spec)
    import alembic  # noqa: F401
    spec.loader.exec_module(mod)
    return mod


def _raw(engine, principal: db_context.DocumentPrincipal | None, sql: str, **params):
    """Run `sql` in ONE transaction on `engine` with `principal` set exactly as the application sets it
    (None: nothing set). Returns the rows."""
    with engine.connect() as c:
        with c.begin():
            if principal is not None:
                db_context.apply(c, principal)
            return [tuple(r) for r in c.execute(text(sql), params)]


def _ids(engine, principal, table: str = DOCS) -> set:
    return {r[0] for r in _raw(engine, principal, f"SELECT id FROM {table}")}


def _copy(engine, principal, sql: str) -> list[str]:
    with engine.connect() as c:
        with c.begin():
            if principal is not None:
                db_context.apply(c, principal)
            cur = c.connection.dbapi_connection.cursor()
            buf = io.StringIO()
            cur.copy_expert(sql, buf)
            cur.close()
    return [line for line in buf.getvalue().splitlines() if line]


def _sqlstate(engine, principal, sql: str, **params):
    """The SQLSTATE `sql` fails with (None: it succeeded) — its own rolled-back transaction."""
    with engine.connect() as c:
        tx = c.begin()
        try:
            if principal is not None:
                db_context.apply(c, principal)
            c.execute(text(sql), params)
            return None
        except DBAPIError as exc:
            return exc.orig.pgcode
        finally:
            tx.rollback()


def _rowcount(engine, principal, sql: str, **params) -> int:
    with engine.connect() as c:
        tx = c.begin()
        try:
            if principal is not None:
                db_context.apply(c, principal)
            return c.execute(text(sql), params).rowcount
        finally:
            tx.rollback()


def _admin_rows(world, sql: str, **params) -> list[tuple]:
    eng = create_engine(world.sep.admin_url)
    try:
        with eng.connect() as c:
            return [tuple(r) for r in c.execute(text(sql), params)]
    finally:
        eng.dispose()


def _record_metric(name: str, value: dict) -> None:
    """Print a measurement and, in a CI run, keep it beside the JUnit report ($PE_REPORTS)."""
    import os
    print(f"\n{name} {json.dumps(value)}")
    reports = os.environ.get("PE_REPORTS")
    if reports and os.path.isdir(reports):
        with open(os.path.join(reports, "document-row-security-metrics.jsonl"), "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"metric": name, **value}) + "\n")


def _definitions(url: str) -> dict:
    """What the row security consists of: flags, policies (as PostgreSQL prints them), the helper
    functions' bodies and the guard triggers."""
    eng = create_engine(url)
    try:
        with eng.connect() as c:
            flags = [tuple(r) for r in c.execute(text(
                "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname = ANY(:t) ORDER BY 1"),
                {"t": list(ROW_SECURITY_TABLES)})]
            policies = [tuple(r) for r in c.execute(text(
                "SELECT tablename, policyname, permissive, roles::text, cmd, qual, with_check FROM pg_policies "
                "WHERE tablename = ANY(:t) ORDER BY 1, 2"), {"t": list(ROW_SECURITY_TABLES)})]
            functions = [tuple(r) for r in c.execute(text(
                "SELECT proname, md5(prosrc), prosecdef, provolatile, pg_get_function_arguments(oid) FROM pg_proc "
                "WHERE proname = ANY(:f) ORDER BY 1"), {"f": list(P.WEESPAS_ROW_SECURITY_FUNCTIONS)
                                                       + ["property_document_access_log_append_only"]})]
            triggers = [tuple(r) for r in c.execute(text(
                "SELECT c.relname, t.tgname, t.tgtype, t.tgenabled FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
                "WHERE c.relname = ANY(:t) AND NOT t.tgisinternal ORDER BY 1, 2"), {"t": list(ROW_SECURITY_TABLES)})]
    finally:
        eng.dispose()
    return {"flags": flags, "policies": policies, "functions": functions, "triggers": triggers}


# ---- the world: one installed database, the documents written through the API --------------------

@pytest.fixture(scope="module")
def world(pg_cluster, tmp_path_factory):
    """Listing MAIN (owner's, active): public, interested, private and a deleted document. Listing
    WITHDRAWN (owner's, inactive): one public document. Listing OTHER (another agent's): public and
    private. Callers: anonymous, owner, saver (saved MAIN), revealer (unlocked MAIN), user, staff,
    admin, the other agent, an inactive account."""
    mp = pytest.MonkeyPatch()
    w = _open_world(pg_cluster, tmp_path_factory.mktemp("rls") / "private_documents", mp)
    try:
        w.clock.set(T0)
        db = w.db
        w.revealer = make_user(db, UserRole.USER)
        w.staff = make_user(db, UserRole.STAFF)
        w.admin = make_user(db, UserRole.ADMIN)
        other_agent = make_agent(db)
        w.other = make_user(db, UserRole.AGENT, agent=other_agent)
        w.inactive = make_user(db, UserRole.USER)
        w.inactive.is_active = False
        db.commit()
        w.withdrawn = make_listing(db, agent=w.owner_agent, title="Hillside")
        w.other_listing = make_listing(db, agent=other_agent, title="Elsewhere")
        db.add(Favorite(user_id=w.inactive.id, property_id=w.listing.id))
        db.commit()
        w.revealed.add((w.revealer.id, w.listing.id))
        w.main_id, w.withdrawn_id, w.other_listing_id = w.listing.id, w.withdrawn.id, w.other_listing.id
        w.ids = {}
        w.ids["pub"] = w.upload("public", title="Ground floor")["id"]
        w.ids["int"] = w.upload("interested", title="First floor")["id"]
        w.ids["priv"] = w.upload("private", title="Tenant register")["id"]
        w.ids["dele"] = w.upload("public", title="Old plan")["id"]
        w.act_as(w.owner)
        assert w.client.delete(w.url(w.ids["dele"])).status_code == 204
        w.settle()
        w.ids["wd"] = w.upload("public", listing=w.withdrawn, title="Hillside plan")["id"]
        w.set_listing_active(False, listing=w.withdrawn)
        # The other agent's documents, through the API as that agent.
        w.act_as(w.other)
        for vis, key in (("public", "o_pub"), ("private", "o_priv")):
            r = w.client.post(f"{API}/properties/{w.other_listing_id}/documents",
                              data={"kind": KIND_FLOOR_PLAN, "visibility": vis, "acknowledged": "true"},
                              files={"file": ("p.pdf", PDF, "application/pdf")})
            assert r.status_code == 201, r.text
            w.ids[key] = r.json()["id"]
        w.settle()
        w.users = {"owner": w.owner, "saver": w.saver, "revealer": w.revealer, "user": w.user,
                   "staff": w.staff, "admin": w.admin, "other": w.other, "anonymous": None}
        # Plain ids (reading an attribute of an expired ORM object would reopen a transaction).
        w.uid = {k: (u.id if u is not None else None) for k, u in w.users.items()}
        w.uid["inactive"] = w.inactive.id
        w.settle()
        yield w
    finally:
        w.close()
        mp.undo()
        _drop(pg_cluster, w.sep)


def _principal(w, actor: str, listing: str | None = None) -> db_context.DocumentPrincipal:
    """Exactly the principal the API binds for `actor` reading `listing` (default MAIN): the account,
    plus the unlock the server verified for that listing (db_context.for_user)."""
    uid = w.uid[actor]
    if uid is None:
        return db_context.public()
    unlocked = (listing or w.main_id,) if (uid, listing or w.main_id) in w.revealed else ()
    return db_context.DocumentPrincipal(db_context.KIND_USER, uid, unlocked)


def _expected(w, actor: str) -> set:
    """The approved policy, written out independently of the code under test."""
    i = w.ids
    shared = {i["pub"], i["o_pub"]}
    return {
        "anonymous": shared, "user": shared, "staff": shared, "admin": shared,
        "saver": shared | {i["int"]}, "revealer": shared | {i["int"]},
        "owner": {i["pub"], i["int"], i["priv"], i["dele"], i["wd"], i["o_pub"]},
        "other": {i["pub"], i["o_pub"], i["o_priv"]},
    }[actor]


ACTORS = ("anonymous", "owner", "saver", "revealer", "user", "staff", "admin", "other")


# ---- install ------------------------------------------------------------------------------------

def test_the_migration_carries_exactly_the_fresh_install_sql_and_is_the_single_head():
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    mod = _migration_module()
    assert (mod.revision, mod.down_revision) == (VERIFIED_PRINCIPAL_REV, ROW_SECURITY_REV)
    assert mod.ROW_SECURITY_SQL == ROW_SECURITY_SQL
    earlier = _migration_module(ROW_SECURITY_MIGRATION)                 # the historical revision is untouched
    assert (earlier.revision, earlier.down_revision) == (ROW_SECURITY_REV, PREVIOUS)
    assert earlier.ACCESS_LOG_APPEND_ONLY_SQL == ACCESS_LOG_APPEND_ONLY_SQL
    assert any("current_setting('weespas.doc_user'" in s for s in earlier.ROW_SECURITY_SQL)
    assert not any("current_setting('weespas.doc_user'" in s for s in ROW_SECURITY_SQL)
    assert ScriptDirectory.from_config(Config(str(REPO / "weespas/alembic.ini"))).get_heads() == [HEAD]
    # Not one HELPER is SECURITY DEFINER: each runs with the caller's rights. The one SECURITY DEFINER function is
    # the deferred listing-state guard's trigger function, which no role may EXECUTE.
    definers = [s for s in ROW_SECURITY_SQL if "SECURITY DEFINER" in s.upper()]
    assert len(definers) == 1 and "property_document_events_listing_state_check()" in definers[0]
    assert "REVOKE ALL ON FUNCTION property_document_events_listing_state_check() FROM PUBLIC" in ROW_SECURITY_SQL


def test_the_role_model_declares_the_row_security_and_its_guards():
    assert {s.table for s in P.WEESPAS_ROW_SECURITY} == set(ROW_SECURITY_TABLES)
    assert {s.table: {n for n, _c in s.policies} for s in P.WEESPAS_ROW_SECURITY} == ALL_POLICIES
    assert set(ROW_SECURITY_TABLES) <= set(P.WEESPAS.restricted_read)
    assert LOG in P.WEESPAS.append_only and EVENTS in P.WEESPAS.append_only
    guards = {(g.table, g.trigger) for g in P.WEESPAS.guards}
    assert {(DOCS, "trg_property_documents_guard"), (LOG, "trg_property_document_access_log_no_update"),
            (LOG, "trg_property_document_access_log_no_truncate")} <= guards


def test_an_installed_database_has_forced_row_security_and_a_clean_role_model(world):
    sep = world.sep
    d = _definitions(sep.admin_url)
    assert d["flags"] == sorted((t, True, True) for t in ROW_SECURITY_TABLES)
    assert {(p[0], p[1]) for p in d["policies"]} == {(t, n) for t, ns in ALL_POLICIES.items() for n in ns}
    assert all(p[2] == "PERMISSIVE" and p[3] == "{public}" for p in d["policies"])
    assert not any(f[2] for f in d["functions"])                     # none SECURITY DEFINER
    eng = create_engine(sep.admin_url)
    with eng.connect() as c:
        assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD
        assert P.audit(c, sep.model) == []
        assert P.row_security_findings(c, owner=sep.model.owner) == []
        for kind in ("app", "worker", "authority", "backup"):
            role = _role(sep, kind)
            attrs = c.execute(text("SELECT rolbypassrls, rolsuper FROM pg_roles WHERE rolname = :r"), {"r": role}).one()
            assert attrs == ((kind == "backup"), False), (kind, attrs)
            for t in ROW_SECURITY_TABLES:
                privs = {p for p in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
                         if c.execute(text("SELECT has_table_privilege(:r, :t, :p)"), {"r": role, "t": t, "p": p}).scalar()}
                expected = {"app": {"SELECT", "INSERT", "UPDATE", "DELETE"}, "worker": {"SELECT", "INSERT", "UPDATE", "DELETE"},
                            "authority": set(), "backup": {"SELECT"}}[kind]
                if t != DOCS and kind in ("app", "worker"):
                    expected = {"SELECT", "INSERT"}                     # append-only
                assert privs == expected, (kind, t, privs)
            assert not c.execute(text("SELECT pg_has_role(:r, :o, 'MEMBER')"),
                                 {"r": role, "o": sep.model.owner}).scalar(), kind
        owners = {r[0] for r in c.execute(text(
            "SELECT pg_get_userbyid(relowner) FROM pg_class WHERE relname = ANY(:t)"), {"t": list(ROW_SECURITY_TABLES)})}
        assert owners == {sep.model.owner}
    eng.dispose()
    for kind in ("app", "worker"):                                   # what production start-up verifies
        with world.engines[kind].connect() as c:
            assert P.runtime_self_check(c, append_only=sep.model.append_only, guards=sep.model.guards) == [], kind
            assert document_row_security_findings(c) == [], kind
    with world.engines["authority"].connect() as c:                   # the authority is not admitted
        assert any("is not a role the document row security admits" in f for f in document_row_security_findings(c))


# ---- direct SQL as each runtime credential --------------------------------------------------------

@pytest.mark.parametrize("kind", ("app", "worker"))
def test_without_a_principal_a_runtime_credential_reads_nothing(world, kind):
    eng = world.engines[kind]
    assert _ids(eng, None) == set()
    assert _ids(eng, db_context.NONE) == set()
    assert _raw(eng, None, "SELECT count(*) FROM properties p JOIN property_documents d ON d.property_id = p.id") == [(0,)]
    assert _raw(eng, None, "SELECT count(*) FROM property_documents WHERE storage_key IS NOT NULL "
                           "OR original_filename IS NOT NULL") == [(0,)]
    assert _copy(eng, None, "COPY property_documents TO STDOUT") == []
    assert _copy(eng, None, "COPY (SELECT storage_key, original_filename FROM property_documents) TO STDOUT") == []
    assert _ids(eng, None, EVENTS) == set() and _ids(eng, None, LOG) == set()
    # …while the rows are there (the backup role, which bypasses row security, sees them all).
    assert _ids(world.engines["backup"], None) >= set(world.ids.values())


def test_the_authority_credential_holds_no_privilege_on_the_documents(world):
    for t in ROW_SECURITY_TABLES:
        assert _sqlstate(world.engines["authority"], None, f"SELECT 1 FROM {t}") == "42501", t
        assert _sqlstate(world.engines["authority"], db_context.public(), f"SELECT 1 FROM {t}") == "42501", t


@pytest.mark.parametrize("actor", ACTORS)
def test_direct_reads_under_each_principal_match_the_policy(world, actor):
    eng, p = world.engines["app"], _principal(world, actor)
    expected = _expected(world, actor)
    assert _ids(eng, p) == expected
    assert {r[0] for r in _raw(eng, p, "SELECT d.id FROM properties l JOIN property_documents d "
                                       "ON d.property_id = l.id")} == expected
    assert set(_copy(eng, p, "COPY (SELECT id FROM property_documents) TO STDOUT")) == expected
    assert set(_copy(eng, p, "COPY property_documents (id) TO STDOUT")) == expected
    owner_like = actor in ("owner", "other")
    secrets = _raw(eng, p, "SELECT count(*) FROM property_documents WHERE visibility = 'private'")[0][0]
    assert secrets == {"owner": 1, "other": 1}.get(actor, 0)       # only one's own private documents
    # The history: the owner of a listing reads its documents' history, nobody else any.
    events = _raw(eng, p, "SELECT DISTINCT document_id FROM property_document_events")
    mine = {"owner": {world.ids[k] for k in ("pub", "int", "priv", "dele", "wd")},
            "other": {world.ids["o_pub"], world.ids["o_priv"]}}.get(actor, set())
    assert {r[0] for r in events} == mine, actor
    assert _ids(eng, p, LOG) == set()                                # the access log: no runtime reader
    assert owner_like or not ({world.ids["priv"], world.ids["o_priv"]} & _ids(eng, p))


def test_staff_and_administrators_have_no_bypass(world):
    for actor in ("staff", "admin"):
        assert _ids(world.engines["app"], _principal(world, actor)) == _expected(world, "user")
    # Their role is not a principal: there is no such kind.
    for kind in ("staff", "admin", "superuser", "owner", "bypass", "USER", "Public"):
        assert _ids(world.engines["app"], db_context.DocumentPrincipal(kind, world.uid["admin"])) == set(), kind


def _establish_refused(engine, principal) -> str:
    """The database refuses the assertion the application would present for `principal` (SQLSTATE)."""
    with engine.connect() as c:
        tx = c.begin()
        try:
            db_context.apply(c, principal)
            return "accepted"
        except DBAPIError as exc:
            return exc.orig.pgcode
        finally:
            tx.rollback()


def test_malformed_unknown_and_misbound_principals_fail_closed(world):
    app_eng, worker = world.engines["app"], world.engines["worker"]
    owner = world.owner_id
    # Established (a valid assertion of the API's key), but the database opens nothing for it.
    opens_nothing = {
        "unknown-user": db_context.DocumentPrincipal("user", str(uuid.uuid4())),
        "inactive-user": db_context.DocumentPrincipal("user", world.uid["inactive"]),
        "too-long": db_context.DocumentPrincipal("user", owner + "x" * 64),
        "malformed-unlock": db_context.DocumentPrincipal("user", world.uid["user"], (world.main_id + ";x",)),
        "listing-state-unknown-listing": db_context.listing_state(str(uuid.uuid4()), False),
        "staff": db_context.DocumentPrincipal("staff", world.uid["staff"]),
        "admin": db_context.DocumentPrincipal("admin", world.uid["admin"]),
    }
    for name, p in opens_nothing.items():
        assert _ids(app_eng, p) == set(), name
        assert _ids(app_eng, p, EVENTS) == set(), name
    # Refused by the database before anything is read: a subject that is not a subject, or a purpose the API's
    # key may not assert (retention is the WORKERS' key's, presented by the worker credential only).
    for name, p in {"empty-user": db_context.DocumentPrincipal("user", ""),
                    "injection": db_context.DocumentPrincipal("user", f"{owner}' OR '1'='1"),
                    "retention-on-the-api": db_context.retention()}.items():
        assert _establish_refused(app_eng, p) == "28000", name
    # A principal used by the wrong credential: the worker's key does not assert users, and the public principal
    # is the API credential's.
    assert _establish_refused(worker, _principal(world, "owner")) == "28000"
    assert _ids(worker, db_context.public()) == set()
    # Combinations a custom setting could express and an assertion of the application never carries — a listing
    # state WITH a subject — forged here with the API's own key: the database opens nothing for them either.
    from .conftest import TEST_ASSERTION_KEYS
    from PE.ops.db import assertions as A
    forged = TEST_ASSERTION_KEYS["api"].mint(audience=A.AUD_WEESPAS, purpose="listing_state", subject=owner,
                                             extra={"lst": world.main_id, "act": False},
                                             cnf=A.process_presenter().jwk())
    with app_eng.connect() as c:
        with c.begin():
            A.establish(c, forged, A.AUD_WEESPAS)
            assert c.execute(text("SELECT weespas_doc_principal()")).scalar() is None
            assert {r[0] for r in c.execute(text("SELECT id FROM property_documents"))} == set()
    # Custom settings — session-level or transaction-local, any value — are not a principal at all any more.
    with app_eng.connect() as c:
        c.exec_driver_sql("SET weespas.doc_principal = 'retention'")
        c.exec_driver_sql(f"SET weespas.doc_user = '{owner}'")
        c.exec_driver_sql(f"SET weespas.doc_unlocked = '{world.main_id}'")
        c.exec_driver_sql(f"SET weespas.doc_listing = '{world.main_id}'")
        c.commit()
        assert {r[0] for r in c.execute(text("SELECT id FROM property_documents"))} == set()
        c.rollback()
        for name in ("doc_principal", "doc_user", "doc_unlocked", "doc_listing"):
            c.exec_driver_sql(f"RESET weespas.{name}")
        c.commit()


def test_the_retention_principal_sees_floor_plans_only_on_the_worker(world):
    worker = world.engines["worker"]
    seen = _ids(worker, db_context.retention())
    # Not deleted floor plans of every listing (it is the job's purpose); never another kind; the
    # deleted one (deleted by its owner, not by the rule) is not among them.
    assert world.ids["priv"] in seen and world.ids["o_priv"] in seen and world.ids["dele"] not in seen
    kinds = _raw(worker, db_context.retention(), "SELECT DISTINCT kind FROM property_documents")
    assert kinds == [("floor_plan",)]
    assert _ids(worker, db_context.retention(), LOG) == set()


def test_the_listing_state_principal_sees_one_listing(world):
    p = db_context.listing_state(world.main_id, False)
    for kind in ("app", "worker"):
        assert _ids(world.engines[kind], p) == {world.ids[k] for k in ("pub", "int", "priv")}, kind


# ---- no runtime credential can bypass the policies ------------------------------------------------

BYPASS_ATTEMPTS = (
    "ALTER TABLE property_documents DISABLE ROW LEVEL SECURITY",
    "ALTER TABLE property_documents NO FORCE ROW LEVEL SECURITY",
    "ALTER TABLE property_document_events DISABLE ROW LEVEL SECURITY",
    "ALTER TABLE property_document_access_log NO FORCE ROW LEVEL SECURITY",
    "DROP POLICY pd_read ON property_documents",
    "ALTER POLICY pd_read ON property_documents USING (true)",
    "CREATE POLICY evil ON property_documents FOR SELECT USING (true)",
    "ALTER TABLE property_documents OWNER TO CURRENT_USER",
    "CREATE OR REPLACE FUNCTION weespas_doc_principal() RETURNS text LANGUAGE sql STABLE AS $$ SELECT 'retention' $$",
    "ALTER FUNCTION weespas_doc_shared(text, text, timestamptz, text, text, text[]) SECURITY DEFINER",
    "DROP TRIGGER trg_property_documents_guard ON property_documents",
    "ALTER TABLE property_documents DISABLE TRIGGER trg_property_documents_guard",
    "ALTER ROLE CURRENT_USER BYPASSRLS",
    "CREATE VIEW leak AS SELECT * FROM property_documents",
)


@pytest.mark.parametrize("kind", ("app", "worker"))
def test_a_runtime_credential_cannot_switch_the_policies_off(world, kind):
    eng, sep = world.engines[kind], world.sep
    before = _definitions(sep.admin_url)
    for stmt in BYPASS_ATTEMPTS:
        assert _sqlstate(eng, None, stmt) == "42501", stmt
    for role in (sep.model.owner, sep.model.migrator, "pgtest"):
        assert _sqlstate(eng, None, f"SET ROLE {role}") == "42501", role
    # row_security = off does not turn the policies off for a role subject to them: PostgreSQL refuses.
    with eng.connect() as c:
        c.exec_driver_sql("SET row_security = off")
        with pytest.raises(DBAPIError) as exc:
            c.execute(text("SELECT id FROM property_documents"))
        assert exc.value.orig.pgcode == "42501"
        c.rollback()
    # No document row can be deleted by a runtime credential, whatever its principal (no policy).
    mine = (_principal(world, "owner"),) if kind == "app" else (db_context.retention(),)
    for p in (None, *mine, db_context.listing_state(world.main_id, False)):
        assert _rowcount(eng, p, "DELETE FROM property_documents") == 0
    assert _definitions(sep.admin_url) == before


def test_writes_the_database_refuses(world):
    app_eng, worker = world.engines["app"], world.engines["worker"]
    owner, user = _principal(world, "owner"), _principal(world, "user")
    row = dict(i=str(uuid.uuid4()), p=world.main_id, u=world.uid["user"], k=uuid.uuid4().hex + ".pdf")
    insert = ("INSERT INTO property_documents (id, property_id, kind, mime_type, file_size, sha256, storage_key, "
              "visibility, uploaded_by_user_id, uploaded_at) VALUES (:i, :p, 'floor_plan', 'application/pdf', 1, "
              "repeat('0', 64), :k, 'public', :u, now())")
    assert _sqlstate(app_eng, user, insert, **row) == "42501"                  # not the listing's owner
    assert _sqlstate(app_eng, owner, insert, **row) == "42501"                 # the owner, but as someone else
    assert _sqlstate(app_eng, owner, insert, **{**row, "u": world.owner_id}) is None   # the owner, as uploader
    # Another user cannot change or delete the owner's document (no row matches for them).
    assert _rowcount(app_eng, user, "UPDATE property_documents SET visibility = 'public' WHERE id = :d",
                     d=world.ids["priv"]) == 0
    # The owner cannot change what was uploaded, nor undo a deletion.
    assert _sqlstate(app_eng, owner, "UPDATE property_documents SET kind = 'other' WHERE id = :d",
                     d=world.ids["priv"]) == "P0001"
    assert _sqlstate(app_eng, owner, "UPDATE property_documents SET deleted_at = NULL, deletion_reason = NULL "
                                     "WHERE id = :d", d=world.ids["dele"]) == "P0001"
    # A history row must tell the truth and carry the acknowledgement.
    ev = ("INSERT INTO property_document_events (id, document_id, event_type, visibility, listing_active, effective_at, "
          "actor_user_id, acknowledged_consequences) VALUES (:i, :d, :t, :v, true, now(), :a, :ack)")
    base = dict(i=str(uuid.uuid4()), d=world.ids["priv"], t="visibility_changed", v="private", a=world.owner_id)
    assert _sqlstate(app_eng, owner, ev, **base, ack=False) == "42501"       # unacknowledged
    assert _sqlstate(app_eng, owner, ev, **{**base, "v": "public"}, ack=True) == "42501"   # a visibility it has not
    assert _sqlstate(app_eng, owner, ev, **{**base, "a": world.uid["user"]}, ack=True) == "42501"   # another actor
    assert _sqlstate(app_eng, user, ev, **{**base, "a": world.uid["user"]}, ack=True) == "42501"   # not the owner
    assert _sqlstate(app_eng, owner, ev, **base, ack=True) is None
    # The retention job: never a sharing choice, never early, never a document it was not given.
    assert _sqlstate(worker, db_context.retention(), "UPDATE property_documents SET visibility = 'public' "
                     "WHERE id = :d", d=world.ids["priv"]) == "P0001"
    # (Early deletion by the worker is refused by the database clock: the R-13 test below.)
    assert _rowcount(worker, db_context.retention(), "UPDATE property_documents SET title = title "
                     "WHERE kind <> 'floor_plan'") == 0
    # The access log: append-only, and only with the caller's own principal and the database's time.
    log = ("INSERT INTO property_document_access_log (id, principal, actor_user_id, action, outcome, occurred_at) "
           "VALUES (:i, :p, :a, 'download', 'allowed', :at)")
    assert _sqlstate(app_eng, user, log, i=str(uuid.uuid4()), p="user", a=world.owner_id, at=None) in ("42501", "23502")
    assert _sqlstate(app_eng, user, log.replace(", occurred_at)", ")").replace(", :at)", ")"),
                     i=str(uuid.uuid4()), p="user", a=world.owner_id) == "42501"            # someone else's name
    assert _sqlstate(app_eng, user, log, i=str(uuid.uuid4()), p="user", a=world.uid["user"],
                     at="2020-01-01T00:00:00Z") == "42501"                                 # back-dated
    assert _sqlstate(app_eng, user, log.replace(", occurred_at)", ")").replace(", :at)", ")"),
                     i=str(uuid.uuid4()), p="user", a=world.uid["user"]) is None
    for stmt in ("UPDATE property_document_access_log SET outcome = 'allowed'", "DELETE FROM property_document_access_log",
                 "TRUNCATE property_document_access_log"):
        assert _sqlstate(app_eng, owner, stmt) == "42501", stmt


# ---- the API and the database decide alike ---------------------------------------------------------

@pytest.mark.parametrize("actor", ACTORS)
def test_the_api_and_the_database_agree(world, actor):
    w = world
    w.act_as(w.users[actor])
    listed = set()
    for lid in (w.main_id, w.withdrawn_id, w.other_listing_id):
        r = w.client.get(f"{API}/properties/{lid}/documents")
        assert r.status_code == 200, r.text
        listed |= {d["id"] for d in r.json()}
        for d in r.json():                                          # nothing a non-owner must not see
            if "original_filename" not in d:
                assert set(d) == {"id", "kind", "title", "mime_type", "file_size", "access"}, d
    downloadable = set()
    for key, doc_id in w.ids.items():
        lid = {"wd": w.withdrawn_id, "o_pub": w.other_listing_id, "o_priv": w.other_listing_id}.get(key, w.main_id)
        r = w.client.get(f"{API}/properties/{lid}/documents/{doc_id}/file")
        assert r.status_code in (200, 404), (key, r.status_code)
        if r.status_code == 200:
            downloadable.add(doc_id)
        else:
            assert r.json() == {"detail": "Document not found"}
    w.settle()
    # The database's answer for the principal the API binds — over all three listings.
    db_seen = set()
    for lid in (w.main_id, w.withdrawn_id, w.other_listing_id):
        p = _principal(w, actor, lid)
        db_seen |= {r[0] for r in _raw(w.engines["app"], p, "SELECT id FROM property_documents WHERE property_id = :l",
                                       l=lid)}
    assert listed == db_seen == _expected(w, actor), actor
    # The download adds the application's one stricter rule: a deleted document has no file for anyone.
    assert downloadable == db_seen - {w.ids["dele"]}, actor


def test_a_request_that_commits_twice_keeps_its_principal(world):
    """An upload COMMITs the row, then reads it back in a NEW transaction (the response) and records
    the access: every one of those transactions began with the owner's principal."""
    w = world
    w.act_as(w.owner)
    assert w.db.expire_on_commit                  # the response re-reads the committed row
    r = w.client.post(w.url(), data={"kind": "other", "visibility": "private", "acknowledged": "true"},
                      files={"file": ("x.pdf", PDF, "application/pdf")})
    assert r.status_code == 201 and r.json()["original_filename"] == "x.pdf", r.text
    w.settle()
    # The same on a session of the API pool directly: bind once, commit, the next transaction keeps it.
    with sessionmaker(bind=w.engines["app"])() as db:
        db_context.bind(db, _principal(w, "owner"))
        first = db.execute(text("SELECT weespas_doc_user(), txid_current()")).one()
        db.commit()
        second = db.execute(text("SELECT weespas_doc_user(), txid_current()")).one()
        db.rollback()
        third = db.execute(text("SELECT count(*) FROM property_documents WHERE visibility = 'private'")).scalar()
        assert first[0] == second[0] == w.owner_id and first[1] != second[1]
        assert third >= 2
        doc = db.get(PropertyDocument, r.json()["id"])
        assert doc is not None and doc.storage_key
    world.uploaded_in_this_test = r.json()["id"]


# ---- every decision is recorded ---------------------------------------------------------------------

def test_every_access_refusal_upload_change_and_acknowledgement_is_recorded(world):
    w = world
    t0 = _admin_rows(w, "SELECT now()")[0][0]
    w.act_as(None)
    assert w.client.get(f"{API}/properties/{w.main_id}/documents/{w.ids['pub']}/file").status_code == 200
    assert w.client.get(f"{API}/properties/{w.main_id}/documents/{w.ids['priv']}/file").status_code == 404
    w.act_as(w.other)                     # an agent, not this listing's owner: refused by the route
    assert w.client.get(w.url(w.ids["priv"])).status_code == 403
    w.act_as(w.owner)
    assert w.client.put(w.url(w.ids["priv"], "visibility"), json={"visibility": "public"}).status_code == 409
    assert w.client.put(w.url(w.ids["priv"], "visibility"),
                        json={"visibility": "interested", "acknowledged": True}).status_code == 200
    assert w.client.put(w.url(w.ids["priv"], "visibility"),
                        json={"visibility": "private", "acknowledged": True}).status_code == 200
    w.settle()
    rows = _admin_rows(w, "SELECT principal, actor_user_id, document_id, action, outcome, detail, occurred_at "
                          "FROM property_document_access_log WHERE occurred_at >= :t ORDER BY occurred_at, id", t=t0)
    got = [(r[0], r[1], r[2], r[3], r[4], r[5]) for r in rows]
    assert ("public", None, w.ids["pub"], "download", "allowed", "public") in got
    assert ("public", None, w.ids["priv"], "download", "refused", "not_found_or_not_permitted") in got
    assert ("user", w.uid["other"], w.ids["priv"], "owner_view", "refused", "not_listing_owner") in got
    assert ("user", w.owner_id, w.ids["priv"], "visibility_change", "refused", "confirmation_required") in got
    assert ("user", w.owner_id, w.ids["priv"], "visibility_change", "allowed", "private_to_interested_acknowledged") in got
    assert ("user", w.owner_id, w.ids["priv"], "visibility_change", "allowed", "interested_to_private_acknowledged") in got
    # The database clock, and nothing secret in the record.
    assert all(r[6] >= t0 for r in rows)
    everything = json.dumps(_admin_rows(w, "SELECT * FROM property_document_access_log"), default=str)
    keys = [r[0] for r in _admin_rows(w, "SELECT storage_key FROM property_documents WHERE storage_key IS NOT NULL")]
    for secret in (*keys, "Tenant register", "plan.pdf", "x.pdf"):
        assert secret not in everything
    # The history carries the acknowledgement of each change.
    hist = _admin_rows(w, "SELECT event_type, visibility, acknowledged_consequences FROM property_document_events "
                          "WHERE document_id = :d ORDER BY effective_at", d=w.ids["priv"])
    assert hist[-2:] == [("visibility_changed", "interested", True), ("visibility_changed", "private", True)]


# ---- R-13 by the database clock ----------------------------------------------------------------------

def _seed_floor_plan(w, *, months_ago: float, history: list[tuple[float, str, bool]], kind: str = "floor_plan",
                     listing=None) -> str:
    """A document uploaded `months_ago` (database time) with `history`: (days after upload, visibility,
    listing active). Written as the OWNER principal through the API credential (the policies apply)."""
    listing_id = listing or w.listing_id
    doc_id = str(uuid.uuid4())
    first_vis = history[0][1]
    with w.engines["app"].connect() as c:
        with c.begin():
            db_context.apply(c, db_context.DocumentPrincipal(db_context.KIND_USER, w.owner_id))
            up = c.execute(text("SELECT now() - make_interval(days => :d)"), {"d": int(months_ago * 30.5)}).scalar()
            c.execute(text(
                "INSERT INTO property_documents (id, property_id, kind, mime_type, file_size, sha256, storage_key, "
                "visibility, uploaded_by_user_id, uploaded_at) VALUES (:i, :p, :k, 'application/pdf', 1, repeat('0', 64), "
                ":s, :v, :u, :at)"),
                {"i": doc_id, "p": listing_id, "k": kind, "s": uuid.uuid4().hex + ".pdf", "v": first_vis,
                 "u": w.owner_id, "at": up})
    for days, vis, active in history:
        with w.engines["admin_like"].connect() as c:      # the owner role writes the past history exactly
            with c.begin():
                c.exec_driver_sql(f"SET LOCAL ROLE {w.sep.model.owner}")
                c.execute(text("UPDATE property_documents SET visibility = :v WHERE id = :i"), {"v": vis, "i": doc_id})
                c.execute(text(
                    "INSERT INTO property_document_events (id, document_id, event_type, visibility, listing_active, "
                    "effective_at, actor_user_id, acknowledged_consequences) VALUES (:e, :i, :t, :v, :a, :at, :u, true)"),
                    {"e": str(uuid.uuid4()), "i": doc_id, "t": "uploaded" if days == 0 else "visibility_changed",
                     "v": vis, "a": active, "at": up + timedelta(days=days), "u": w.owner_id})
    return doc_id


def test_the_six_month_rule_runs_on_the_database_clock(own_world):
    w = own_world                         # a database of its own: the sweep deletes, everywhere it may
    w.engines["admin_like"] = create_engine(w.sep.url(w.sep.model.migrator))
    try:
        due_private = _seed_floor_plan(w, months_ago=7, history=[(0, "private", True)])
        due_withdrawn = _seed_floor_plan(w, months_ago=7, history=[(0, "public", False)])      # withdrawn time
        due_late = _seed_floor_plan(w, months_ago=7, history=[(0, "private", True), (200, "public", True)])
        was_available = _seed_floor_plan(w, months_ago=7, history=[(0, "private", True), (30, "interested", True),
                                                                   (31, "private", True)])
        not_yet = _seed_floor_plan(w, months_ago=5.9, history=[(0, "private", True)])
        other_kind = _seed_floor_plan(w, months_ago=7, history=[(0, "private", True)], kind="building_plan")
        worker = sessionmaker(bind=w.engines["worker"])
        # A worker that lies about the time (a year ahead) still cannot delete what is not due.
        db_now = _admin_rows(w, "SELECT now()")[0][0]
        with worker() as db:
            lied = run_retention_sweep(db, now=db_now + timedelta(days=365))
        assert lied["errors"] >= 1, lied          # the database refused what the worker's clock decided
        assert _admin_rows(w, "SELECT deleted_at FROM property_documents WHERE id = :d", d=not_yet) == [(None,)]
        # The sweep with the real time (own_world froze the service clock: pass the database's now).
        db_now = _admin_rows(w, "SELECT now()")[0][0]
        with worker() as db:
            counts = run_retention_sweep(db, now=db_now)
        deleted = {r[0] for r in _admin_rows(
            w, "SELECT id FROM property_documents WHERE deletion_reason = 'never_available_6_months'")}
        assert {due_private, due_withdrawn, due_late} <= deleted, counts
        assert not ({was_available, not_yet, other_kind} & deleted), counts
        for d in (due_private, due_withdrawn, due_late):
            assert _admin_rows(w, "SELECT storage_key, deleted_at <= now() FROM property_documents WHERE id = :d", d=d) \
                == [(None, True)]
        assert _admin_rows(w, "SELECT count(*) FROM property_document_access_log WHERE action = 'retention_deleted' "
                              "AND document_id = ANY(:d) AND principal = 'retention'",
                           d=[due_private, due_withdrawn, due_late]) == [(3,)]
        # Directly: the not-yet-due floor plan cannot be deleted by the worker, one second or one month early.
        assert _sqlstate(w.engines["worker"], db_context.retention(),
                         "UPDATE property_documents SET deleted_at = now(), deletion_reason = 'never_available_6_months', "
                         "storage_key = NULL WHERE id = :d", d=not_yet) == "P0001"
        # Nor by the API credential: it cannot even take the retention principal (the API's key does not assert it).
        assert _establish_refused(w.engines["app"], db_context.retention()) == "28000"
        assert _rowcount(w.engines["app"], None,
                         "UPDATE property_documents SET deleted_at = now() WHERE id = :d", d=was_available) == 0
    finally:
        w.engines.pop("admin_like").dispose()


# ---- no principal survives its transaction: the pool ----------------------------------------------

def test_pooled_transactions_never_leak_a_principal(world):
    w = world
    eng = create_engine(w.sep.url(w.sep.app), pool_size=4, max_overflow=0)
    Session = sessionmaker(bind=eng, autoflush=False)
    principals = {a: _principal(w, a) for a in ACTORS}
    principals["none"] = db_context.NONE
    expected = {a: _expected(w, a) & set(w.ids.values()) for a in ACTORS}
    expected["none"] = set()
    known = set(w.ids.values())
    stats = {"transactions": 0, "commits": 0, "rollbacks": 0, "exceptions": 0, "failed_statements": 0,
             "bare_checkouts": 0, "mismatches": 0}
    lock = threading.Lock()
    errors: list = []

    def check(db, actor):
        seen = {r[0] for r in db.execute(text("SELECT id FROM property_documents"))} & known
        if seen != expected[actor]:
            with lock:
                stats["mismatches"] += 1
                errors.append((actor, sorted(seen ^ expected[actor])[:3]))

    def worker(seed: int, n: int):
        rnd = random.Random(seed)
        for _ in range(n):
            actor = rnd.choice(list(principals))
            path = rnd.random()
            db = Session()
            try:
                if actor != "none":
                    db_context.bind(db, principals[actor])
                else:
                    db.info[db_context.KEY] = db_context.NONE
                check(db, actor)
                with lock:
                    stats["transactions"] += 1
                if path < 0.3:
                    db.commit()
                    check(db, actor)                       # the next transaction of the same request
                    db.commit()
                    with lock:
                        stats["transactions"] += 1
                        stats["commits"] += 2
                elif path < 0.55:
                    db.rollback()
                    with lock:
                        stats["rollbacks"] += 1
                elif path < 0.8:
                    try:
                        raise RuntimeError("request failed")
                    except RuntimeError:
                        db.rollback()
                        with lock:
                            stats["exceptions"] += 1
                else:
                    try:
                        db.execute(text("SELECT 1 / 0"))
                    except DBAPIError:
                        db.rollback()
                        with lock:
                            stats["failed_statements"] += 1
                    check(db, actor)                       # after the failed transaction, a new one
                    db.rollback()
                    with lock:
                        stats["transactions"] += 1
            finally:
                db.close()
            # A bare checkout of the same pool, as code that binds nothing gets it.
            with eng.connect() as c:
                leftover = c.execute(text("SELECT coalesce(weespas_doc_principal(), ''), "
                                          "coalesce(weespas_doc_user(), ''), "
                                          "(SELECT count(*) FROM property_documents)")).one()
                c.rollback()
            with lock:
                stats["bare_checkouts"] += 1
                stats["transactions"] += 1
                if leftover != ("", "", 0):
                    stats["mismatches"] += 1
                    errors.append(("bare", leftover))

    threads = [threading.Thread(target=worker, args=(i, 260)) for i in range(6)]
    t = time.monotonic()
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    elapsed = time.monotonic() - t
    eng.dispose()
    _record_metric("POOL-LEAK", {**stats, "seconds": round(elapsed, 2), "pool_size": 4, "threads": 6})
    assert stats["transactions"] >= 2000, stats
    assert stats["mismatches"] == 0 and not errors, (stats, errors[:5])


# ---- production start-up, upgrade, downgrade ---------------------------------------------------------

def _break(sep, *stmts: str) -> None:
    eng = create_engine(sep.admin_url)
    with eng.begin() as c:
        for s in stmts:
            c.execute(text(s))
    eng.dispose()


@pytest.mark.parametrize("damage, finding", [
    ("ALTER TABLE property_documents DISABLE ROW LEVEL SECURITY", "row security on property_documents is DISABLED"),
    ("ALTER TABLE property_document_events NO FORCE ROW LEVEL SECURITY",
     "row security on property_document_events is not FORCED"),
    ("DROP POLICY pdal_append ON property_document_access_log",
     "row-security policy pdal_append on property_document_access_log is MISSING"),
    ("CREATE POLICY widen ON property_documents FOR SELECT USING (true)",
     "unexpected row-security policy widen on property_documents"),
    ("ALTER FUNCTION weespas_doc_principal() SECURITY DEFINER",
     "row-security function weespas_doc_principal is SECURITY DEFINER"),
    ("ALTER TABLE property_documents DISABLE TRIGGER trg_property_documents_guard",
     "guard trg_property_documents_guard on property_documents is DISABLED"),
])
def test_production_start_up_refuses_a_database_without_its_row_security_and_upgrade_repairs_it(
        fresh_separated, damage, finding):
    sep = fresh_separated()
    fresh = _definitions(sep.admin_url)
    _break(sep, damage, f"UPDATE alembic_version SET version_num = '{HEAD}'")
    r = _boot(sep)
    assert r.returncode == 3 and "REFUSED DatabaseNotReady" in r.stdout, r.stdout[-2000:] + r.stderr[-2000:]
    assert finding in r.stdout, r.stdout[-3000:]
    r = _migrate(sep, "status")
    assert r.returncode == 1 and finding in r.stdout, r.stdout[-2000:]
    if damage.startswith("ALTER TABLE property_documents DISABLE TRIGGER"):
        _break(sep, f"UPDATE alembic_version SET version_num = '{HEAD}'")     # provision re-enables guards
        eng = create_engine(sep.admin_url)
        with eng.begin() as c:
            P.provision(c, sep.model, log=lambda *_: None)
        eng.dispose()
    else:
        _break(sep, f"UPDATE alembic_version SET version_num = '{PREVIOUS}'")
        r = _migrate(sep, "upgrade")                     # re-applies the row security (an extra policy is dropped)
        assert r.returncode == 0 and "upgrade: OK" in r.stdout, r.stdout[-2000:] + r.stderr[-3000:]
    assert _definitions(sep.admin_url) == fresh
    r = _boot(sep)
    assert r.returncode == 0 and '"health": 200' in r.stdout, r.stdout[-2000:] + r.stderr[-2000:]


def test_the_backup_credential_reads_everything_writes_nothing_and_cannot_serve(world):
    sep, bk = world.sep, world.engines["backup"]
    assert _ids(bk, None) >= set(world.ids.values())
    assert _ids(bk, None, EVENTS) and _ids(bk, None, LOG)
    for stmt in ("UPDATE property_documents SET visibility = 'public'", "DELETE FROM property_documents",
                 f"INSERT INTO property_document_access_log (id, principal, action, outcome) VALUES "
                 f"('{uuid.uuid4()}', 'public', 'list', 'allowed')", "DELETE FROM property_document_events"):
        assert _sqlstate(bk, None, stmt) == "42501", stmt
    with bk.connect() as c:
        assert P.backup_self_check(c) == []
    r = _boot(sep, DATABASE_URL=sep.url(sep.model.backup))
    assert r.returncode == 3 and "has BYPASSRLS" in r.stdout, r.stdout[-2000:]


def _as_released_at_b0c1(sep) -> None:
    """The database as revision b0c1d2e3f4a5 left it: no row security, no access log, no document guard."""
    eng = create_engine(sep.admin_url)
    with eng.begin() as c:
        _strip_row_security(c, sep)
        c.execute(text(f"UPDATE alembic_version SET version_num = '{PREVIOUS}'"))
    eng.dispose()


def test_an_upgraded_database_equals_a_fresh_install_and_a_downgrade_keeps_the_protection(fresh_separated):
    sep = fresh_separated()
    fresh = _definitions(sep.admin_url)
    _as_released_at_b0c1(sep)
    app_eng = create_engine(sep.url(sep.app))
    # The gap this revision closes, reproduced on the b0c1d2e3f4a5 state: a private row is readable.
    adm = create_engine(sep.admin_url)
    with sessionmaker(bind=adm)() as db:
        listing_id = make_listing(db, agent=make_agent(db)).id
    with adm.begin() as c:
        c.execute(text("INSERT INTO property_documents (id, property_id, kind, mime_type, file_size, sha256, "
                       "storage_key, visibility, uploaded_at) VALUES ('d1', :l, 'floor_plan', 'application/pdf', 1, "
                       "repeat('0', 64), 'k.pdf', 'private', now())"), {"l": listing_id})
    with app_eng.connect() as c:
        assert c.execute(text("SELECT count(*) FROM property_documents WHERE visibility = 'private'")).scalar() == 1
    r = _boot(sep)
    assert r.returncode == 3 and f"requires {HEAD}" in r.stdout, r.stdout[-2000:]
    r = _migrate(sep, "upgrade")
    assert r.returncode == 0 and "upgrade: OK" in r.stdout, r.stdout[-2000:] + r.stderr[-3000:]
    assert _definitions(sep.admin_url) == fresh
    with app_eng.connect() as c:
        assert c.execute(text("SELECT count(*) FROM property_documents")).scalar() == 0
    with adm.connect() as c:
        assert c.execute(text("SELECT count(*) FROM property_documents")).scalar() == 1     # the row is kept
        assert P.audit(c, sep.model) == [] and P.row_security_findings(c, owner=sep.model.owner) == []
    # Downgrade keeps the protection; the upgrade back is clean and idempotent.
    env = _env(sep, ALEMBIC_DATABASE_URL=sep.url(sep.model.migrator), ALEMBIC_SET_ROLE=sep.model.owner)
    r = _run(["-m", "alembic", "downgrade", PREVIOUS], env)
    assert r.returncode == 0 and "RETAINED" in (r.stdout + r.stderr), r.stdout[-2000:] + r.stderr[-3000:]
    assert _definitions(sep.admin_url) == fresh
    with app_eng.connect() as c:
        assert c.execute(text("SELECT count(*) FROM property_documents")).scalar() == 0
    r = _migrate(sep, "upgrade")
    assert r.returncode == 0 and "upgrade: OK" in r.stdout, r.stdout[-2000:] + r.stderr[-3000:]
    assert _definitions(sep.admin_url) == fresh
    app_eng.dispose()
    adm.dispose()


# ---- the latency the policies add (bounded measurement) ----------------------------------------------

def test_the_latency_the_policies_add_is_measured_and_bounded(world):
    """Median / p95 of the list query of one listing (the API's read) and of the per-transaction
    principal statement, as the superuser (row security does not apply) and as the API credential with
    the owner's / a public principal. 400 rounds each, interleaved. A bound, not a benchmark: the
    numbers are printed for the record; the assertion only catches a pathological plan."""
    w = world
    sql = text("SELECT id, kind, title, mime_type, file_size, visibility FROM property_documents "
               "WHERE property_id = :l ORDER BY uploaded_at, id")
    engines = {"no-rls (superuser)": (create_engine(w.sep.admin_url), None),
               "owner principal": (w.engines["app"], _principal(w, "owner")),
               "public principal": (w.engines["app"], db_context.public()),
               "interested principal": (w.engines["app"], _principal(w, "saver"))}
    timings = {k: [] for k in engines}
    set_cost = []
    conns = {k: e.connect() for k, (e, _p) in engines.items()}
    try:
        for _ in range(400):
            for name, (_e, p) in engines.items():
                c = conns[name]
                t0 = time.perf_counter()
                if p is not None:
                    db_context.apply(c, p)
                t1 = time.perf_counter()
                c.execute(sql, {"l": w.main_id}).all()
                t2 = time.perf_counter()
                c.rollback()
                timings[name].append((t2 - t1) * 1000)
                if p is not None:
                    set_cost.append((t1 - t0) * 1000)
    finally:
        for c in conns.values():
            c.close()
        engines["no-rls (superuser)"][0].dispose()

    def summary(xs):
        xs = sorted(xs)
        return {"median_ms": round(statistics.median(xs), 3), "p95_ms": round(xs[int(len(xs) * 0.95)], 3)}

    report = {name: summary(v) for name, v in timings.items()}
    report["set_config per transaction"] = summary(set_cost)
    _record_metric("RLS-LATENCY", report)
    base = report["no-rls (superuser)"]["median_ms"]
    for name in ("owner principal", "public principal", "interested principal"):
        assert report[name]["median_ms"] < base + 25, report
    assert report["set_config per transaction"]["median_ms"] < 25, report
