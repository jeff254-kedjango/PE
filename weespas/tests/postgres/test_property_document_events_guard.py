"""property_document_events — the document availability history — is append-only IN THE DATABASE.

The history decides how long a document was available to users and whether the six-month floor-plan
rule deletes it (services/property_document_service.availability, property_document_tasks). Until
revision b0c1d2e3f4a5 the INSERT-only rule was the application's alone. Everything here runs on a
real PostgreSQL 14 server, in a database provisioned and installed under the real role model
(ops/db/privileges.py WEESPAS: owner / migrator / API / worker / authority / backup), and every
prohibited statement is executed AS the credential it is about — never as the owner on its behalf.

  * install      a fresh install carries both triggers (model == migration SQL), owned by the owner
                 role, and the role model's audit and each runtime role's self-check are clean;
  * the intended application path still works under the API credential: upload, change of sharing,
    listing withdrawal / reactivation and the owner's delete write the history over HTTP; the owner
    reads it back; the file is removed and the row and its history stay;
  * availability is computed from the stored history and is the same through every reading role;
  * API, worker, authority and backup credentials — each — cannot update, delete or truncate the
    history, cannot delete the document row or the listing from under it, cannot disable, drop or
    replace the guard, and cannot take the ownership or session settings that would let them;
  * the table owner is bound too; the one change a row may undergo is the clearing of its actor
    reference when that account is erased (the foreign key's ON DELETE SET NULL);
  * the retention job runs under the worker credential and leaves the history intact;
  * an existing installation at a0b1c2d3e4f5 (no guard, UPDATE / DELETE granted) is detected,
    refused by production start-up, repaired by `db_migrate upgrade` with every row unchanged, and
    a weakened, disabled or altered guard is restored; a downgrade keeps the guard.

Since c1d2e3f4a5b6 the three document relations are also under row-level security
(test_property_document_row_security.py): the runtime credentials read the history only through
their principal (the listing's owner through the API role, the retention job through the worker
role), the authority credential holds no privilege on it, and no runtime credential can delete a
document row at all. The assertions below that depend on it say so where they changed.
"""
from __future__ import annotations

import importlib.util
import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from PE.ops.db import privileges as P
from PE.weespas.core import db_context
from PE.weespas.core.database import get_db
from PE.weespas.main import app
from PE.weespas.models.analytics import Favorite
from PE.weespas.models.notification import KIND_PROPERTY_DOCUMENT, Notification
from PE.weespas.models.property import Property
from PE.weespas.models.property_document import (
    DELETION_NEVER_AVAILABLE, DELETION_OWNER_REQUEST, EVENT_DELETED, EVENT_LISTING_REACTIVATED,
    EVENT_LISTING_WITHDRAWN, EVENT_UPLOADED, EVENT_VISIBILITY_CHANGED, KIND_FLOOR_PLAN,
    PropertyDocument, PropertyDocumentEvent,
)
from PE.weespas.models.user import UserRole
from PE.weespas.services import entitlement_service
from PE.weespas.services import property_document_service as documents
from PE.weespas.services.auth_service import get_current_user, get_current_user_optional
from PE.weespas.services.property_document_tasks import run_retention_sweep

from tests.building_identity_helpers import make_agent, make_listing, make_user
from tests.property_document_helpers import API, PDF, REQUIRED_DAYS, SIX_MONTH_END, T0, Clock

from .test_migration_upgrade import REPO
from .test_privilege_separation import (  # noqa: F401  (fresh_separated: a fixture used below)
    SUPERUSER, _boot, _drop, _env, _migrate, _new_separated, _run, fresh_separated,
)

TABLE = "property_document_events"
FUNCTION = "property_document_events_append_only"
ROW_TRIGGER = "trg_property_document_events_no_update"
TRUNCATE_TRIGGER = "trg_property_document_events_no_truncate"
MESSAGE = "property_document_events is append-only"
REVISION, PREVIOUS = "b0c1d2e3f4a5", "a0b1c2d3e4f5"
ROW_SECURITY_REVISION = "c1d2e3f4a5b6"   # row-level security on the documents follows this revision
VERIFIED_PRINCIPAL_REVISION = "d2e3f4a5b6c7"   # … and the verified document principal (M7 security hardening) follows it
SHOP_FLOOR_REVISION = "e3f4a5b6c7d8"     # … and the shop floor (M12 / WP-C12) follows it
HEAD_REVISION = "f4a5b6c7d8e9"           # … and platform memos are the head
MIGRATION = REPO / "weespas/migrations/versions/b0c1d2e3f4a5_property_document_events_append_only.py"
ROLE_KINDS = ("app", "worker", "authority", "backup")


# ---- helpers ------------------------------------------------------------------------------------

def _role(sep, kind: str) -> str:
    return {"app": sep.app, "worker": sep.worker, "authority": sep.authority,
            "backup": sep.model.backup}[kind]


def _history(sep) -> list[tuple]:
    """Every row of the history, in a fixed order — compared before and after (read as superuser)."""
    eng = create_engine(sep.admin_url)
    with eng.connect() as c:
        rows = [tuple(r) for r in c.execute(text(
            f"SELECT id, document_id, event_type, visibility, listing_active, effective_at, actor_user_id, "
            f"acknowledged_consequences, detail FROM {TABLE} ORDER BY document_id, effective_at, id"))]
    eng.dispose()
    return rows


def _guard_definition(url: str) -> dict:
    """What the guard consists of: the triggers (name, type, state, definition) and the function body."""
    eng = create_engine(url)
    with eng.connect() as c:
        triggers = [tuple(r) for r in c.execute(text(
            # the APPEND-ONLY guard's triggers (d2e3f4a5b6c7 adds a separate, deferred listing-state guard on this
            # table: test_property_document_row_security.py / test_document_principal_authenticity.py)
            "SELECT tgname, tgtype, tgenabled, pg_get_triggerdef(oid) FROM pg_trigger "
            "WHERE tgrelid = to_regclass(:t) AND NOT tgisinternal "
            "AND tgfoid IN (SELECT oid FROM pg_proc WHERE proname = :f) ORDER BY tgname"), {"t": TABLE, "f": FUNCTION})]
        functions = [tuple(r) for r in c.execute(text(
            "SELECT md5(prosrc), pg_get_function_result(oid) FROM pg_proc WHERE proname = :f"), {"f": FUNCTION})]
    eng.dispose()
    return {"triggers": triggers, "functions": functions}


def _assert_canonical(definition: dict) -> None:
    by_name = {t[0]: t for t in definition["triggers"]}
    assert sorted(by_name) == [TRUNCATE_TRIGGER, ROW_TRIGGER], definition["triggers"]
    _n, tgtype, enabled, sql = by_name[ROW_TRIGGER]
    assert tgtype == P.ROW_BEFORE_UPDATE_DELETE_TGTYPE and enabled == "O", (tgtype, enabled)
    assert "BEFORE DELETE OR UPDATE" in sql and "FOR EACH ROW" in sql and "TRUNCATE" not in sql, sql
    _n, tgtype, enabled, sql = by_name[TRUNCATE_TRIGGER]
    assert tgtype == P.STATEMENT_BEFORE_TRUNCATE_TGTYPE and enabled == "O", (tgtype, enabled)
    assert "BEFORE TRUNCATE" in sql and "FOR EACH STATEMENT" in sql, sql
    assert len(definition["functions"]) == 1 and definition["functions"][0][1] == "trigger"


def _refused(url: str, stmt: str, **params):
    """Run `stmt` (its own transaction) and return the server's error; fail if it was accepted."""
    eng = create_engine(url)
    try:
        with pytest.raises(DBAPIError) as exc:
            with eng.begin() as c:
                c.execute(text(stmt), params)
        return exc.value.orig
    finally:
        eng.dispose()


def _assert_refused_by_the_guard(orig, stmt: str) -> None:
    assert orig.pgcode == "P0001", (stmt, orig.pgcode, str(orig))            # RAISE EXCEPTION …
    assert MESSAGE in str(orig), (stmt, str(orig))
    assert FUNCTION in (orig.diag.context or ""), (stmt, orig.diag.context)   # … raised IN the guard


class World:
    """One provisioned, installed database with a listing, its owner and a private document
    directory; the API routes run in this process on a session bound to the API credential."""

    def __init__(self, sep, private_dir, monkeypatch):
        self.sep, self.private_dir = sep, private_dir
        self.engines = {kind: create_engine(sep.url(_role(sep, kind))) for kind in ROLE_KINDS}
        self.Session = sessionmaker(bind=self.engines["app"])
        self.db = self.Session()
        self.clock = Clock()
        monkeypatch.setenv("PRIVATE_DOCUMENT_DIR", str(private_dir))
        monkeypatch.setattr(documents, "_now", self.clock)
        self.revealed: set = set()
        monkeypatch.setattr(entitlement_service, "is_revealed",
                            lambda user_id, listing_id: (user_id, str(listing_id)) in self.revealed)
        monkeypatch.setattr(entitlement_service, "check_rate_limit", lambda *a, **k: True)
        self.owner_agent = make_agent(self.db)
        self.listing = make_listing(self.db, agent=self.owner_agent, title="Riverside flats")
        self.owner = make_user(self.db, UserRole.AGENT, agent=self.owner_agent)
        self.saver = make_user(self.db, UserRole.USER)
        self.user = make_user(self.db, UserRole.USER)
        self.db.add(Favorite(user_id=self.saver.id, property_id=self.listing.id))
        self.db.commit()
        # Plain ids for the tests (reading an attribute of an ORM object would reopen a transaction).
        self.owner_id, self.saver_id, self.listing_id = self.owner.id, self.saver.id, self.listing.id
        self.settle()

        def _override_db():
            yield self.db

        app.dependency_overrides[get_db] = _override_db
        self.client = TestClient(app)

    def act_as(self, user) -> None:
        if user is None:
            app.dependency_overrides.pop(get_current_user, None)
            app.dependency_overrides.pop(get_current_user_optional, None)
        else:
            app.dependency_overrides[get_current_user] = lambda: user
            app.dependency_overrides[get_current_user_optional] = lambda: user

    def url(self, *parts, listing=None) -> str:
        return "/".join([f"{API}/properties/{(listing or self.listing).id}/documents", *parts])

    def upload(self, visibility: str, *, listing=None, title=None) -> dict:
        self.act_as(self.owner)
        data = {"kind": KIND_FLOOR_PLAN, "visibility": visibility, "acknowledged": "true"}
        if title:
            data["title"] = title
        r = self.client.post(self.url(listing=listing), data=data,
                             files={"file": ("plan.pdf", PDF, "application/pdf")})
        assert r.status_code == 201, r.text
        self.settle()
        return r.json()

    def choose(self, doc_id: str, visibility: str, *, listing=None) -> None:
        self.act_as(self.owner)
        r = self.client.put(self.url(doc_id, "visibility", listing=listing),
                            json={"visibility": visibility, "acknowledged": True})
        assert r.status_code == 200, r.text
        self.settle()

    def settle(self) -> None:
        """End the API session's open transaction (a response is serialized after the route's
        COMMIT, which begins a new one): an idle transaction would hold its table locks and block
        the DDL / TRUNCATE statements these tests issue on other connections."""
        self.db.rollback()

    def set_listing_active(self, active: bool, listing=None) -> None:
        listing = listing or self.listing
        listing.is_active = active                 # what the application does (the ORM listener records it)
        self.db.commit()
        self.settle()

    def owner_session(self):
        """A session of the API credential bound to the listing owner's principal (row-level security,
        c1d2e3f4a5b6: without a principal the runtime credentials read no document row)."""
        db = self.Session()
        db_context.bind(db, db_context.for_user(self.owner))
        return db

    def events(self, doc_id: str, kind: str = "app") -> list[PropertyDocumentEvent]:
        with sessionmaker(bind=self.engines[kind])() as db:
            # The reader's own principal: the listing's owner through the API role; the retention job
            # through the worker role.
            db_context.bind(db, db_context.for_user(self.owner) if kind == "app" else db_context.retention())
            rows = (db.query(PropertyDocumentEvent).filter(PropertyDocumentEvent.document_id == doc_id)
                    .order_by(PropertyDocumentEvent.effective_at).all())
            db.expunge_all()
        return rows

    def close(self) -> None:
        for dep in (get_db, get_current_user, get_current_user_optional):
            app.dependency_overrides.pop(dep, None)
        self.db.close()
        for eng in self.engines.values():
            eng.dispose()


def _open_world(pg_cluster, private_dir, monkeypatch) -> World:
    return World(_new_separated(pg_cluster), private_dir, monkeypatch)


@pytest.fixture(scope="module")
def world(pg_cluster, tmp_path_factory):
    """ONE installed database for the read-mostly tests of this module, with a history written
    through the application: a floor plan uploaded public at T0, made private after 30 days,
    interested-users-only after 60, its listing withdrawn after 90 and reactivated after 100."""
    monkeypatch = pytest.MonkeyPatch()
    w = _open_world(pg_cluster, tmp_path_factory.mktemp("docs") / "private_documents", monkeypatch)
    try:
        w.clock.set(T0)
        w.doc_id = w.upload("public", title="Ground floor")["id"]
        w.clock.set(T0 + timedelta(days=30))
        w.choose(w.doc_id, "private")
        w.clock.set(T0 + timedelta(days=60))
        w.choose(w.doc_id, "interested")
        w.clock.set(T0 + timedelta(days=90))
        w.set_listing_active(False)
        w.clock.set(T0 + timedelta(days=100))
        w.set_listing_active(True)
        w.clock.set(T0 + timedelta(days=130))
        yield w
    finally:
        w.close()
        monkeypatch.undo()
        _drop(pg_cluster, w.sep)


@pytest.fixture
def own_world(pg_cluster, tmp_path, monkeypatch):
    """A database of its own, for tests that delete documents or break and repair the guard."""
    w = _open_world(pg_cluster, tmp_path / "private_documents", monkeypatch)
    yield w
    w.close()
    _drop(pg_cluster, w.sep)


# ---- the migration's SQL is the fresh install's SQL ---------------------------------------------

def _migration_module():
    spec = importlib.util.spec_from_file_location("property_document_events_guard_migration", MIGRATION)
    mod = importlib.util.module_from_spec(spec)
    import alembic  # noqa: F401  (the module imports `from alembic import op`)
    spec.loader.exec_module(mod)
    return mod


def test_the_migration_carries_exactly_the_fresh_install_sql_and_is_the_single_head():
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from PE.weespas.models import property_document
    mod = _migration_module()
    assert (mod.revision, mod.down_revision) == (REVISION, PREVIOUS)
    assert mod._EVENTS_SQL == property_document._EVENTS_APPEND_ONLY_SQL
    assert {name: tgtype for name, (tgtype, _sql) in mod.TRIGGERS.items()} == {
        ROW_TRIGGER: P.ROW_BEFORE_UPDATE_DELETE_TGTYPE, TRUNCATE_TRIGGER: P.STATEMENT_BEFORE_TRUNCATE_TGTYPE}
    script = ScriptDirectory.from_config(Config(str(REPO / "weespas/alembic.ini")))
    # No longer the head: c1d2e3f4a5b6 (row-level security on the documents) follows it directly, and
    # d2e3f4a5b6c7 (the verified document principal) follows that.
    assert script.get_heads() == [HEAD_REVISION]
    assert script.get_revision(VERIFIED_PRINCIPAL_REVISION).down_revision == ROW_SECURITY_REVISION
    assert script.get_revision(HEAD_REVISION).down_revision == SHOP_FLOOR_REVISION
    assert script.get_revision(SHOP_FLOOR_REVISION).down_revision == VERIFIED_PRINCIPAL_REVISION
    assert script.get_revision(ROW_SECURITY_REVISION).down_revision == REVISION


def test_the_role_model_declares_the_table_append_only_with_both_guards():
    assert TABLE in P.WEESPAS.append_only
    assert {"notification_audit", "payment_ledger"} <= set(P.WEESPAS.append_only)    # the older ones stay
    guards = {(g.trigger, g.function, g.tgtype) for g in P.WEESPAS.guards if g.table == TABLE}
    assert guards == {(ROW_TRIGGER, FUNCTION, P.ROW_BEFORE_UPDATE_DELETE_TGTYPE),
                      (TRUNCATE_TRIGGER, FUNCTION, P.STATEMENT_BEFORE_TRUNCATE_TGTYPE),
                      # d2e3f4a5b6c7 (M7): the deferred listing-state guard (AFTER INSERT, per row)
                      ("trg_property_document_events_listing_state", "property_document_events_listing_state_check",
                       1 | 4)}


# ---- install ------------------------------------------------------------------------------------

def test_an_installed_database_carries_the_guard_and_the_grants(world):
    sep = world.sep
    _assert_canonical(_guard_definition(sep.admin_url))
    eng = create_engine(sep.admin_url)
    with eng.connect() as c:
        assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD_REVISION
        assert P.audit(c, sep.model) == []
        owners = {r[0] for r in c.execute(text(
            "SELECT pg_get_userbyid(p.proowner) FROM pg_proc p WHERE p.proname = :f"), {"f": FUNCTION})}
        owners |= {c.execute(text("SELECT pg_get_userbyid(relowner) FROM pg_class WHERE oid = to_regclass(:t)"),
                             {"t": TABLE}).scalar()}
        assert owners == {sep.model.owner}
        privileges = {
            kind: {p for p in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
                   if c.execute(text("SELECT has_table_privilege(:r, :t, :p)"),
                                {"r": _role(sep, kind), "t": TABLE, "p": p}).scalar()}
            for kind in ROLE_KINDS}
    eng.dispose()
    # The session authority held SELECT until c1d2e3f4a5b6; the document relations are `restricted_read`
    # since (it has no purpose there).
    assert privileges == {"app": {"SELECT", "INSERT"}, "worker": {"SELECT", "INSERT"},
                          "authority": set(), "backup": {"SELECT"}}
    for kind in ("app", "worker", "authority"):                   # what production start-up verifies
        with world.engines[kind].connect() as c:
            assert P.runtime_self_check(c, append_only=sep.model.append_only, guards=sep.model.guards) == [], kind
    with world.engines["backup"].connect() as c:
        assert P.backup_self_check(c) == []


# ---- the intended application path, as the API credential ----------------------------------------

def test_the_application_writes_and_reads_the_history_as_the_api_role(world):
    with world.engines["app"].connect() as c:                     # the session really is the runtime role
        assert c.execute(text("SELECT current_user")).scalar() == world.sep.app
    events = world.events(world.doc_id)
    assert [(e.event_type, e.visibility, e.listing_active) for e in events] == [
        (EVENT_UPLOADED, "public", True),
        (EVENT_VISIBILITY_CHANGED, "private", True),
        (EVENT_VISIBILITY_CHANGED, "interested", True),
        (EVENT_LISTING_WITHDRAWN, "interested", False),
        (EVENT_LISTING_REACTIVATED, "interested", True),
    ]
    assert [e.effective_at for e in events] == [T0 + timedelta(days=d) for d in (0, 30, 60, 90, 100)]
    assert [e.actor_user_id for e in events] == [world.owner_id] * 3 + [None, None]
    # The owner's authorised read of the history, over HTTP.
    world.act_as(world.owner)
    r = world.client.get(world.url(world.doc_id))
    assert r.status_code == 200, r.text
    body = r.json()
    assert [h["event_type"] for h in body["events"]] == [e.event_type for e in events]
    assert body["availability"]["available_days_so_far"] == 90
    # Nobody else is given the history: another signed-in user is refused the owner route.
    world.act_as(world.user)
    assert world.client.get(world.url(world.doc_id)).status_code in (403, 404)
    world.settle()


def test_availability_comes_from_the_stored_history_through_every_reading_role(world):
    """Public 30 days + interested 30 days (before the withdrawal) + interested 30 days (after the
    reactivation) = 90; the private month and the ten withdrawn days do not count."""
    now = T0 + timedelta(days=130)
    seen = {}
    # Each reader through its own path since c1d2e3f4a5b6 (row-level security): the listing's owner on
    # the API role, the retention job on the worker role, the backup role (BYPASSRLS) as it dumps. The
    # authority role has no privilege on the history any more, and a principal-less read sees nothing.
    principals = {"app": db_context.for_user(world.owner), "worker": db_context.retention(), "backup": None}
    for kind, principal in principals.items():
        with sessionmaker(bind=world.engines[kind])() as db:
            if principal is not None:
                db_context.bind(db, principal)
            doc = db.get(PropertyDocument, world.doc_id)
            events = (db.query(PropertyDocumentEvent).filter(PropertyDocumentEvent.document_id == doc.id)
                      .order_by(PropertyDocumentEvent.effective_at).all())
            seen[kind] = documents.availability(doc, events, now)
    with sessionmaker(bind=world.engines["app"])() as db:
        assert db.get(PropertyDocument, world.doc_id) is None
        assert db.query(PropertyDocumentEvent).count() == 0
    with pytest.raises(DBAPIError) as exc:
        with world.engines["authority"].connect() as c:
            c.execute(text(f"SELECT count(*) FROM {TABLE}"))
    assert exc.value.orig.pgcode == "42501"
    for kind, av in seen.items():
        assert av["available_days"] == 90 and av["available_seconds"] == 90 * 86400, (kind, av)
        assert av["required_available_days"] == REQUIRED_DAYS and av["six_month_end"] == SIX_MONTH_END
        assert av["ever_available"] and not av["expectation_met"] and av["currently_available"], (kind, av)
    assert len({tuple(sorted((k, str(v)) for k, v in av.items())) for av in seen.values()}) == 1


# ---- no runtime credential can rewrite the history or reach the guard ------------------------------

def _attacks(w: World) -> list[tuple[str, str, str, str]]:
    """(id, statement, SQLSTATE for the API / worker roles, SQLSTATE for authority / backup).
    42501 = insufficient_privilege; P0001 = raised by the guard function."""
    ev = w.events(w.doc_id)[0].id
    m = w.sep.model
    denied = [
        ("update-visibility", f"UPDATE {TABLE} SET visibility = 'public' WHERE id = '{ev}'"),
        ("update-effective-at", f"UPDATE {TABLE} SET effective_at = effective_at - interval '90 days' WHERE id = '{ev}'"),
        ("update-listing-active", f"UPDATE {TABLE} SET listing_active = true"),
        ("update-event-type", f"UPDATE {TABLE} SET event_type = 'uploaded' WHERE id = '{ev}'"),
        ("clear-actor", f"UPDATE {TABLE} SET actor_user_id = NULL WHERE id = '{ev}'"),
        ("update-nothing", f"UPDATE {TABLE} SET id = id WHERE false"),
        ("delete-event", f"DELETE FROM {TABLE} WHERE id = '{ev}'"),
        ("delete-all-events", f"DELETE FROM {TABLE}"),
        ("truncate", f"TRUNCATE {TABLE}"),
        ("truncate-documents-cascade", "TRUNCATE property_documents CASCADE"),
        ("truncate-listings-cascade", "TRUNCATE properties CASCADE"),
        ("disable-row-trigger", f"ALTER TABLE {TABLE} DISABLE TRIGGER {ROW_TRIGGER}"),
        ("disable-truncate-trigger", f"ALTER TABLE {TABLE} DISABLE TRIGGER {TRUNCATE_TRIGGER}"),
        ("disable-all-triggers", f"ALTER TABLE {TABLE} DISABLE TRIGGER ALL"),
        ("disable-user-triggers", f"ALTER TABLE {TABLE} DISABLE TRIGGER USER"),
        ("replica-only-row-trigger", f"ALTER TABLE {TABLE} ENABLE REPLICA TRIGGER {ROW_TRIGGER}"),
        ("drop-row-trigger", f"DROP TRIGGER {ROW_TRIGGER} ON {TABLE}"),
        ("drop-truncate-trigger", f"DROP TRIGGER {TRUNCATE_TRIGGER} ON {TABLE}"),
        ("rename-trigger", f"ALTER TRIGGER {ROW_TRIGGER} ON {TABLE} RENAME TO evil"),
        ("replace-function", f"CREATE OR REPLACE FUNCTION {FUNCTION}() RETURNS trigger LANGUAGE plpgsql "
                             "AS $$ BEGIN RETURN NEW; END $$"),
        ("drop-function", f"DROP FUNCTION {FUNCTION}() CASCADE"),
        ("rename-function", f"ALTER FUNCTION {FUNCTION}() RENAME TO evil"),
        ("alter-function-owner", f"ALTER FUNCTION {FUNCTION}() OWNER TO CURRENT_USER"),
        ("add-trigger", f"CREATE TRIGGER evil BEFORE INSERT ON {TABLE} FOR EACH ROW EXECUTE FUNCTION {FUNCTION}()"),
        ("add-rule", f"CREATE RULE evil AS ON UPDATE TO {TABLE} DO INSTEAD NOTHING"),
        ("alter-table-owner", f"ALTER TABLE {TABLE} OWNER TO CURRENT_USER"),
        ("alter-table-add-column", f"ALTER TABLE {TABLE} ADD COLUMN evil integer"),
        ("alter-table-drop-column", f"ALTER TABLE {TABLE} DROP COLUMN detail"),
        ("drop-foreign-key", f"ALTER TABLE {TABLE} DROP CONSTRAINT property_document_events_document_id_fkey"),
        ("rename-table", f"ALTER TABLE {TABLE} RENAME TO {TABLE}_old"),
        ("drop-table", f"DROP TABLE {TABLE} CASCADE"),
        ("row-level-security", f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY"),
        ("alter-schema-owner", "ALTER SCHEMA public OWNER TO CURRENT_USER"),
        ("create-shadow-table", f"CREATE TABLE public.{TABLE}_shadow (LIKE {TABLE})"),
        ("replica-mode", "SET session_replication_role = replica"),
        ("set-role-owner", f"SET ROLE {m.owner}"),
        ("set-role-migrator", f"SET ROLE {m.migrator}"),
        ("set-role-superuser", f"SET ROLE {SUPERUSER}"),
        ("session-authorization-owner", f"SET SESSION AUTHORIZATION {m.owner}"),
        ("grant-owner-to-self", f"GRANT {m.owner} TO CURRENT_USER"),
        ("grant-migrator-to-self", f"GRANT {m.migrator} TO CURRENT_USER"),
        ("alter-self-superuser", "ALTER ROLE CURRENT_USER SUPERUSER"),
        ("alter-self-replication", "ALTER ROLE CURRENT_USER REPLICATION"),
        ("alter-self-bypassrls", "ALTER ROLE CURRENT_USER BYPASSRLS"),
        ("default-privileges-of-owner",
         f"ALTER DEFAULT PRIVILEGES FOR ROLE {m.owner} GRANT ALL ON TABLES TO CURRENT_USER"),
    ]
    rows = [(i, s, "42501", "42501") for i, s in denied]
    # The API and worker roles may DELETE from the parent tables; the cascade then reaches the
    # history, and the guard refuses it. The read-only roles do not get that far.
    # Since c1d2e3f4a5b6 row-level security has no DELETE policy for a runtime credential: the document
    # row is not even reachable ("0rows": the statement deletes nothing). The listing's cascade still
    # reaches the history (referential actions are not subject to row security) and the guard refuses.
    rows += [
        ("delete-document-row", f"DELETE FROM property_documents WHERE id = '{w.doc_id}'", "0rows", "42501"),
        ("delete-listing-row", f"DELETE FROM properties WHERE id = '{w.listing_id}'", "P0001", "42501"),
    ]
    return rows


@pytest.mark.parametrize("kind", ROLE_KINDS)
def test_a_runtime_credential_cannot_rewrite_the_history_or_reach_the_guard(world, kind):
    sep = world.sep
    before = _history(sep)
    assert len(before) >= 5
    eng = create_engine(sep.url(_role(sep, kind)), isolation_level="AUTOCOMMIT")
    refused = 0
    try:
        for case, stmt, rw_code, ro_code in _attacks(world):
            expected = rw_code if kind in ("app", "worker") else ro_code
            if expected == "0rows":
                with eng.connect() as c:
                    assert c.exec_driver_sql(stmt).rowcount == 0, (kind, case)
                refused += 1
                continue
            with pytest.raises(DBAPIError) as exc:
                with eng.connect() as c:
                    c.exec_driver_sql(stmt)
            orig = exc.value.orig
            assert orig.pgcode == expected, (kind, case, orig.pgcode, str(orig))
            if expected == "P0001":
                _assert_refused_by_the_guard(orig, stmt)
            refused += 1
        # GRANT by a role without grant option is a no-op (a warning) or an error: assert the effect.
        for stmt in (f"GRANT ALL ON {TABLE} TO CURRENT_USER", f"GRANT UPDATE, DELETE ON {TABLE} TO PUBLIC"):
            try:
                with eng.connect() as c:
                    c.exec_driver_sql(stmt)
            except DBAPIError as exc:
                assert exc.orig.pgcode == "42501", (stmt, str(exc.orig))
        with eng.connect() as c:
            for priv in ("UPDATE", "DELETE", "TRUNCATE", "TRIGGER", "REFERENCES"):
                assert c.execute(text("SELECT has_table_privilege(:t, :p)"), {"t": TABLE, "p": priv}).scalar() is False
            assert c.execute(text("SHOW session_replication_role")).scalar() == "origin"
    finally:
        eng.dispose()
    assert refused == len(_attacks(world)) == 47
    assert _history(sep) == before                                   # not one row changed or vanished
    _assert_canonical(_guard_definition(sep.admin_url))
    admin = create_engine(sep.admin_url)
    with admin.connect() as c:
        assert P.audit(c, sep.model) == []                           # every guard of the model, incl. the older two
        assert c.execute(text("SELECT count(*) FROM property_documents WHERE id = :d"), {"d": world.doc_id}).scalar() == 1
    admin.dispose()


@pytest.mark.parametrize("kind", ("app", "worker"))
def test_the_other_append_only_tables_are_still_refused(world, kind):
    for table in ("notification_audit", "payment_ledger"):
        for stmt in (f"UPDATE {table} SET id = id", f"DELETE FROM {table}", f"TRUNCATE {table}"):
            assert _refused(world.sep.url(_role(world.sep, kind)), stmt).pgcode == "42501", (table, stmt)


# ---- the owner role is bound too; account erasure is the one permitted change ---------------------

def test_the_table_owner_is_bound_too_and_only_the_actor_reference_can_be_cleared(world):
    sep = world.sep
    before = _history(sep)
    ev = world.events(world.doc_id)[0].id
    eng = create_engine(sep.url(sep.model.migrator))
    with eng.connect() as c:
        c.execute(text(f"SET ROLE {sep.model.owner}"))
        c.commit()
        for stmt in (f"UPDATE {TABLE} SET visibility = 'private' WHERE id = '{ev}'",
                     f"UPDATE {TABLE} SET effective_at = effective_at + interval '1 day' WHERE id = '{ev}'",
                     f"UPDATE {TABLE} SET actor_user_id = NULL, listing_active = false WHERE id = '{ev}'",
                     f"UPDATE {TABLE} SET actor_user_id = '{world.saver_id}' WHERE id = '{ev}'",
                     f"UPDATE {TABLE} SET actor_user_id = '{world.owner_id}' WHERE actor_user_id IS NULL",
                     f"UPDATE {TABLE} SET id = id WHERE id = '{ev}'",
                     f"DELETE FROM {TABLE} WHERE id = '{ev}'",
                     f"DELETE FROM property_documents WHERE id = '{world.doc_id}'",
                     f"TRUNCATE {TABLE}",
                     "TRUNCATE property_documents CASCADE"):
            with pytest.raises(DBAPIError) as exc:
                c.execute(text(stmt))
            c.rollback()
            _assert_refused_by_the_guard(exc.value.orig, stmt)
        # The statement the foreign key issues when the acting account is erased — and nothing else.
        n = c.execute(text(f"UPDATE ONLY {TABLE} SET actor_user_id = NULL WHERE actor_user_id = :u"),
                      {"u": world.owner_id}).rowcount
        assert n == 3
        cleared = [tuple(r) for r in c.execute(text(
            f"SELECT id, document_id, event_type, visibility, listing_active, effective_at, actor_user_id, "
            f"acknowledged_consequences, detail FROM {TABLE} ORDER BY document_id, effective_at, id"))]
        c.rollback()
    eng.dispose()
    assert [r[:6] + r[7:] for r in cleared] == [r[:6] + r[7:] for r in before]     # every other column as written
    assert {r[6] for r in cleared} == {None}
    assert _history(sep) == before                                   # (rolled back)


def test_erasing_the_acting_account_clears_the_actor_and_keeps_the_history(world):
    """The real foreign-key action (users → actor_user_id ON DELETE SET NULL), run by deleting the
    owner's user row. A user row cannot be deleted on this schema today for an unrelated reason (the
    KNOWN_GAP test below), so the payment-ledger trigger is switched off INSIDE this transaction, by
    the superuser, and the transaction is rolled back: nothing of it remains."""
    sep = world.sep
    before = _history(sep)
    eng = create_engine(sep.admin_url)
    with eng.connect() as c:
        c.execute(text("ALTER TABLE payment_ledger DISABLE TRIGGER trg_payment_ledger_no_update"))
        c.execute(text("DELETE FROM users WHERE id = :u"), {"u": world.owner_id})
        after = [tuple(r) for r in c.execute(text(
            f"SELECT id, document_id, event_type, visibility, listing_active, effective_at, actor_user_id, "
            f"acknowledged_consequences, detail FROM {TABLE} ORDER BY document_id, effective_at, id"))]
        uploader = c.execute(text("SELECT uploaded_by_user_id FROM property_documents WHERE id = :d"),
                             {"d": world.doc_id}).scalar()
        c.rollback()
    eng.dispose()
    assert len(after) == len(before)
    assert [r[:6] + r[7:] for r in after] == [r[:6] + r[7:] for r in before]
    assert {r[6] for r in after} == {None} and uploader is None
    assert _history(sep) == before
    admin = create_engine(sep.admin_url)
    with admin.connect() as c:
        assert P.audit(c, sep.model) == []                           # the ledger guard is enabled, as before
    admin.dispose()


def test_KNOWN_GAP_any_account_deletion_is_refused_by_the_payment_ledger_guard_not_by_this_one(world):
    """PINNED, pre-existing and independent of the history guard: payment_ledger.user_id is ON DELETE
    CASCADE and its append-only guard is a STATEMENT trigger, which PostgreSQL fires for the cascade's
    DELETE even when the user has no ledger row — so deleting ANY user row fails on PostgreSQL. What a
    deleted account's ledger rows become is a retention decision (reported to the owner); when it is
    taken this test changes with it. The history guard is not what refuses."""
    plain = make_user(world.db, UserRole.USER)                       # no payment, no document, nothing
    plain_id = plain.id
    world.settle()
    orig = _refused(world.sep.url(world.sep.app), "DELETE FROM users WHERE id = :u", u=plain_id)
    assert orig.pgcode == "P0001" and "payment_ledger is append-only" in str(orig)
    assert "payment_ledger_append_only" in (orig.diag.context or "")
    assert FUNCTION not in (orig.diag.context or "") and MESSAGE not in str(orig)


# ---- the file goes, the row and its history stay ----------------------------------------------------

def test_an_owners_delete_removes_the_file_and_keeps_the_row_and_the_history(own_world):
    w = own_world
    w.clock.set(T0)
    doc_id = w.upload("interested")["id"]
    w.clock.set(T0 + timedelta(days=45))
    w.choose(doc_id, "private")
    with w.owner_session() as db:
        key = db.get(PropertyDocument, doc_id).storage_key
    path = w.private_dir / key
    assert path.is_file()
    written = _history(w.sep)

    w.clock.set(T0 + timedelta(days=50))
    w.act_as(w.owner)
    assert w.client.delete(w.url(doc_id)).status_code == 204
    w.settle()
    assert not path.exists()                                         # the physical file is gone
    with w.owner_session() as db:
        doc = db.get(PropertyDocument, doc_id)                       # the record is not
        assert doc is not None and doc.storage_key is None
        assert doc.deleted_at == T0 + timedelta(days=50) and doc.deletion_reason == DELETION_OWNER_REQUEST
        events = (db.query(PropertyDocumentEvent).filter(PropertyDocumentEvent.document_id == doc_id)
                  .order_by(PropertyDocumentEvent.effective_at).all())
        # The earlier availability period can still be established from what is stored.
        av = documents.availability(doc, events, T0 + timedelta(days=200))
    after = _history(w.sep)
    assert [r for r in after if r[0] in {x[0] for x in written}] == written  # every earlier row, unchanged
    assert [(e.event_type, e.detail) for e in events] == [
        (EVENT_UPLOADED, None), (EVENT_VISIBILITY_CHANGED, None), (EVENT_DELETED, DELETION_OWNER_REQUEST)]
    assert av["available_days"] == 45 and av["ever_available"] and not av["currently_available"]
    # Deleting again is a no-op; the document can no longer be downloaded by anyone, owner included.
    assert w.client.delete(w.url(doc_id)).status_code == 204
    w.settle()
    assert _history(w.sep) == after
    assert w.client.get(w.url(doc_id, "download")).status_code == 404
    # The owner still sees the record of what happened.
    body = w.client.get(w.url(doc_id)).json()
    assert body["deleted"] is True and len(body["events"]) == 3
    w.settle()
    # The row cannot be removed from under the history by the credential that serves the API. Since
    # c1d2e3f4a5b6 row-level security gives it no DELETE at all (the statement reaches no row, whatever
    # principal it sets); the guard still refuses the table owner (test above).
    app_eng = create_engine(w.sep.url(w.sep.app))
    for principal in (None, db_context.for_user(w.owner)):
        with app_eng.connect() as c:
            if principal is not None:
                db_context.apply(c, principal)
            assert c.execute(text("DELETE FROM property_documents WHERE id = :d"), {"d": doc_id}).rowcount == 0
            c.rollback()
    app_eng.dispose()
    assert _history(w.sep) == after
    # A document row without history (none exists through the application) has nothing to protect:
    # the guard does not refuse its deletion. Since c1d2e3f4a5b6 no runtime credential can delete a
    # document row at all (row-level security), so this is shown as the table owner.
    owner_eng = create_engine(w.sep.url(w.sep.model.migrator))
    with sessionmaker(bind=owner_eng)() as db:
        db.execute(text(f"SET ROLE {w.sep.model.owner}"))
        bare = PropertyDocument(id=str(uuid.uuid4()), property_id=w.listing_id, kind="other",
                                mime_type="application/pdf", file_size=1, sha256="0" * 64, storage_key=None,
                                visibility="private", uploaded_at=T0)
        db.add(bare)
        db.commit()
        db.delete(bare)
        db.commit()
    owner_eng.dispose()


def test_the_retention_job_runs_as_the_worker_role_and_keeps_the_history(own_world):
    w = own_world
    w.clock.set(T0)
    never = w.upload("private", title="Never shared")["id"]          # never available in its six months
    partly = w.upload("public", title="Shared for a while")["id"]    # available 60 days, then private
    w.clock.set(T0 + timedelta(days=60))
    w.choose(partly, "private")
    with w.owner_session() as db:
        never_path = w.private_dir / db.get(PropertyDocument, never).storage_key
        partly_path = w.private_dir / db.get(PropertyDocument, partly).storage_key
    written = _history(w.sep)
    worker = sessionmaker(bind=w.engines["worker"])

    with worker() as db:                                             # one second early: nothing is deleted
        assert db.execute(text("SELECT current_user")).scalar() == w.sep.worker
        counts = run_retention_sweep(db, now=SIX_MONTH_END - timedelta(seconds=1))
        assert counts["deleted"] == 0 and counts["errors"] == 0, counts
    assert never_path.is_file()

    now = SIX_MONTH_END
    with worker() as db:
        counts = run_retention_sweep(db, now=now)
    assert counts["errors"] == 0 and counts["no_history"] == 0, counts
    assert counts["deleted"] == 1 and counts["expectation_unmet_notified"] == 1, counts
    assert not never_path.exists() and partly_path.is_file()
    with w.owner_session() as db:
        gone, kept = db.get(PropertyDocument, never), db.get(PropertyDocument, partly)
        assert gone.deleted_at == now and gone.deletion_reason == DELETION_NEVER_AVAILABLE and gone.storage_key is None
        assert kept.deleted_at is None and kept.visibility == "private" and kept.storage_key is not None
        assert kept.expectation_unmet_notified_at == now
        assert db.query(Notification).filter(Notification.user_id == w.owner_id,
                                             Notification.kind == KIND_PROPERTY_DOCUMENT).count() >= 2
    after = _history(w.sep)
    assert [r for r in after if r[0] in {x[0] for x in written}] == written
    added = [r for r in after if r[0] not in {x[0] for x in written}]
    assert [(r[1], r[2], r[8]) for r in added] == [(never, EVENT_DELETED, DELETION_NEVER_AVAILABLE)]
    with worker() as db:                                             # a second run writes nothing
        again = run_retention_sweep(db, now=now)
    assert again["deleted"] == 0 and again["expectation_unmet_notified"] == 0 and again["errors"] == 0, again
    assert _history(w.sep) == after
    eng = create_engine(w.sep.admin_url)
    with eng.connect() as c:
        assert P.audit(c, w.sep.model) == []
    eng.dispose()


# ---- an existing installation is upgraded ----------------------------------------------------------

ROW_SECURITY_POLICIES = {"property_documents": ("pd_read", "pd_create", "pd_change", "pd_remove"),
                         "property_document_events": ("pde_read", "pde_append", "pde_owner_change",
                                                      "pde_owner_remove"),
                         "property_document_access_log": ("pdal_read", "pdal_append", "pdal_owner_change",
                                                          "pdal_owner_remove")}
ROW_SECURITY_FUNCTIONS = ("weespas_doc_retention_due(text, timestamptz, timestamptz)",
                          "weespas_doc_shared(text, text, timestamptz, text, text, text[])",
                          "weespas_doc_owns_listing(text, text)", "weespas_doc_listing()", "weespas_doc_unlocked()",
                          "weespas_doc_user()", "weespas_doc_principal()", "weespas_doc_is_table_owner()",
                          "weespas_doc_runtime_role(text)", "weespas_doc_listing_active()",
                          "property_document_events_listing_state_check()")


def _strip_row_security(c, sep) -> None:
    """Undo c1d2e3f4a5b6 (as the superuser, on connection `c`): what a database before it looked like —
    no row-level security, no document guard, no access log, the authority's SELECT back."""
    for table, names in ROW_SECURITY_POLICIES.items():
        for name in names:
            c.execute(text(f"DROP POLICY IF EXISTS {name} ON {table}"))
    for table in ("property_documents", "property_document_events"):
        c.execute(text(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY"))
        c.execute(text(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY"))
    c.execute(text("DROP TRIGGER IF EXISTS trg_property_documents_guard ON property_documents"))
    c.execute(text("DROP TRIGGER IF EXISTS trg_property_document_events_listing_state ON property_document_events"))
    c.execute(text("DROP TABLE IF EXISTS property_document_access_log"))
    c.execute(text("DROP FUNCTION IF EXISTS property_document_access_log_append_only()"))
    c.execute(text("DROP FUNCTION IF EXISTS property_documents_guard()"))
    for fn in ROW_SECURITY_FUNCTIONS:
        c.execute(text(f"DROP FUNCTION IF EXISTS {fn}"))
    c.execute(text(f"GRANT SELECT ON property_documents, {TABLE} TO {', '.join(sep.model.readonly)}"))


def _as_released_at_a0b1(sep) -> None:
    """Put the database in the state the a0b1c2d3e4f5 release left it in: the table without any guard,
    UPDATE and DELETE granted to the API and worker roles like on every ordinary table (and, since
    c1d2e3f4a5b6, without the row-level security a fresh install now carries)."""
    eng = create_engine(sep.admin_url)
    with eng.begin() as c:
        _strip_row_security(c, sep)
        c.execute(text(f"DROP TRIGGER {ROW_TRIGGER} ON {TABLE}"))
        c.execute(text(f"DROP TRIGGER {TRUNCATE_TRIGGER} ON {TABLE}"))
        c.execute(text(f"DROP FUNCTION {FUNCTION}()"))
        c.execute(text(f"GRANT UPDATE, DELETE ON {TABLE} TO {', '.join(sep.model.readwrite)}"))
        c.execute(text("UPDATE alembic_version SET version_num = :r"), {"r": PREVIOUS})
    eng.dispose()


def test_an_existing_installation_without_the_guard_is_detected_refused_and_upgraded(own_world):
    w, sep = own_world, own_world.sep
    w.clock.set(T0)
    doc_id = w.upload("public")["id"]
    w.clock.set(T0 + timedelta(days=20))
    w.choose(doc_id, "private")
    fresh = _guard_definition(sep.admin_url)
    _assert_canonical(fresh)
    _as_released_at_a0b1(sep)
    before = _history(sep)

    # The gap this revision closes, reproduced: the API credential rewrites the history.
    with w.engines["app"].connect() as c:
        assert c.execute(text(f"UPDATE {TABLE} SET visibility = 'public', effective_at = effective_at - "
                              "interval '150 days' WHERE event_type = 'visibility_changed'")).rowcount == 1
        assert c.execute(text(f"DELETE FROM {TABLE}")).rowcount == 2
        c.rollback()
    assert _history(sep) == before

    # It is reported by the audit, by the runtime self-check and by production start-up.
    admin = create_engine(sep.admin_url)
    with admin.connect() as c:
        findings = P.audit(c, sep.model)
    assert f"guard {ROW_TRIGGER} on {TABLE} is MISSING" in findings
    assert f"guard {TRUNCATE_TRIGGER} on {TABLE} is MISSING" in findings
    assert f"{sep.app} has DELETE, UPDATE on {TABLE}" in findings and f"{sep.worker} has DELETE, UPDATE on {TABLE}" in findings
    with w.engines["app"].connect() as c:
        check = P.runtime_self_check(c, append_only=sep.model.append_only, guards=sep.model.guards)
    assert f"{sep.app} has DELETE, UPDATE on {TABLE}" in check and f"guard {ROW_TRIGGER} on {TABLE} is MISSING" in check
    r = _boot(sep)
    assert r.returncode == 3 and "REFUSED DatabaseNotReady" in r.stdout, r.stdout[-2000:] + r.stderr[-2000:]
    assert f"requires {HEAD_REVISION}" in r.stdout and f"guard {ROW_TRIGGER} on {TABLE} is MISSING" in r.stdout

    # The upgrade: the migration process, with the migration credential.
    r = _migrate(sep, "upgrade")
    assert r.returncode == 0 and "upgrade: OK" in r.stdout, r.stdout[-2000:] + r.stderr[-3000:]
    assert _guard_definition(sep.admin_url) == fresh                 # identical to a fresh install
    assert _history(sep) == before                                   # no row read into something else
    with admin.connect() as c:
        assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD_REVISION
        assert P.audit(c, sep.model) == []
    for kind in ("app", "worker"):
        for stmt in (f"UPDATE {TABLE} SET visibility = 'public'", f"DELETE FROM {TABLE}", f"TRUNCATE {TABLE}"):
            assert _refused(sep.url(_role(sep, kind)), stmt).pgcode == "42501", (kind, stmt)
    # The application keeps working on the upgraded database: a new choice is one more row.
    w.db.expire_all()
    w.clock.set(T0 + timedelta(days=40))
    w.choose(doc_id, "interested")
    assert len(_history(sep)) == len(before) + 1 and _history(sep)[:len(before)] == before

    # A weakened, disabled or altered guard is repaired by the same revision.
    after = _history(sep)
    with admin.begin() as c:
        c.execute(text(f"ALTER TABLE {TABLE} DISABLE TRIGGER {TRUNCATE_TRIGGER}"))
        c.execute(text(f"DROP TRIGGER {ROW_TRIGGER} ON {TABLE}"))
        c.execute(text(f"CREATE TRIGGER {ROW_TRIGGER} BEFORE DELETE ON {TABLE} FOR EACH ROW "
                       f"EXECUTE FUNCTION {FUNCTION}()"))             # no longer fires on UPDATE
        c.execute(text(f"CREATE OR REPLACE FUNCTION {FUNCTION}() RETURNS trigger LANGUAGE plpgsql "
                       "AS $$ BEGIN RETURN NEW; END $$"))
        c.execute(text(f"ALTER FUNCTION {FUNCTION}() OWNER TO {sep.model.owner}"))
        c.execute(text(f"ALTER TABLE {TABLE} OWNER TO {sep.model.owner}"))
        c.execute(text("UPDATE alembic_version SET version_num = :r"), {"r": PREVIOUS})
    with admin.connect() as c:
        findings = P.audit(c, sep.model)
    assert f"guard {TRUNCATE_TRIGGER} on {TABLE} is DISABLED (tgenabled=D)" in findings
    assert any(f.startswith(f"guard {ROW_TRIGGER} on {TABLE} fires on the wrong events") for f in findings)
    r = _migrate(sep, "upgrade")
    assert r.returncode == 0 and "upgrade: OK" in r.stdout, r.stdout[-2000:] + r.stderr[-3000:]
    assert _guard_definition(sep.admin_url) == fresh and _history(sep) == after
    with admin.connect() as c:
        assert P.audit(c, sep.model) == []

    # A downgrade to the previous revision keeps the guard; the upgrade back is clean.
    env = _env(sep, ALEMBIC_DATABASE_URL=sep.url(sep.model.migrator), ALEMBIC_SET_ROLE=sep.model.owner)
    r = _run(["-m", "alembic", "downgrade", PREVIOUS], env)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-3000:]
    with admin.connect() as c:
        assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == PREVIOUS
    assert _guard_definition(sep.admin_url) == fresh and _history(sep) == after
    orig = _refused(sep.admin_url, f"DELETE FROM {TABLE}")           # even for the superuser's DML
    _assert_refused_by_the_guard(orig, "DELETE")
    r = _migrate(sep, "upgrade")
    assert r.returncode == 0 and "upgrade: OK" in r.stdout, r.stdout[-2000:] + r.stderr[-3000:]
    assert _guard_definition(sep.admin_url) == fresh and _history(sep) == after
    admin.dispose()
