"""Append-only guards on notification_audit and payment_ledger, across the database lifecycle.

Each database here is a fresh, disposable one on the throwaway cluster (conftest.py), built the way
such a database really comes to exist — older states from the git history, read-only:

  fresh      the current fresh-install procedure: create_tables() (app start) + `alembic stamp head`
  pre-guard  the fresh-install procedure of 4406314 (the last release without the after_create
             guards): its create_tables() + its `alembic stamp head` → d7e8f9a0b1c2, NO guards.
             Before migration e8f9a0b1c2d3, `alembic upgrade head` did nothing for it.
  af132e7    that release's fresh install: guards present, stamped d7e8f9a0b1c2
  history    production's path (c6d44bd → fd5a483 → M2 → d7e8f9a0b1c2, with data: history_db)

Then `alembic upgrade head` with the current tree, and every resulting database is held to the SAME
standard: exactly the canonical trigger on each table, the canonical function body, identical to a
fresh install; INSERT works; UPDATE, DELETE and TRUNCATE on each table are refused BY THE GUARD
(SQLSTATE P0001 raised in the guard function — not a permission, foreign-key or missing-table
error); and every row that existed before the migration is still there, unchanged.
"""
from __future__ import annotations

import importlib.util
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from .test_migration_upgrade import (  # noqa: F401  (history_db is a fixture used below)
    REPO, _alembic, _env, _extract, _import_root, _py, history_db,
)

TABLES = {  # table → (trigger, function, message the guard raises)
    "notification_audit": ("trg_notification_audit_no_update", "notification_audit_append_only",
                           "notification_audit is append-only"),
    "payment_ledger": ("trg_payment_ledger_no_update", "payment_ledger_append_only",
                       "payment_ledger is append-only"),
}
HEAD, PREVIOUS_HEAD = "e8f9a0b1c2d3", "d7e8f9a0b1c2"    # the guard migration under test, and the one before it
# The head of the migration tree. Later revisions follow the guard migration (f9a0b1c2d3e4:
# listing_building_identity, M5.2 Workstream 2; then a0b1c2d3e4f5: property documents; then
# b0c1d2e3f4a5: the append-only guard on the document history; then c1d2e3f4a5b6: row-level security
# on the documents), so "the
# tree's head" and "the guard revision" differ. FOLLOWING_REVISIONS is the chain from the guard
# revision's successor up to the head, in order.
FOLLOWING_REVISIONS = ("f9a0b1c2d3e4", "a0b1c2d3e4f5", "b0c1d2e3f4a5", "c1d2e3f4a5b6", "d2e3f4a5b6c7",
                       "e3f4a5b6c7d8",          # … and the shop floor (M12 / WP-C12)
                       "f4a5b6c7d8e9")          # … and platform memos
TREE_HEAD = FOLLOWING_REVISIONS[-1]
MIGRATION = REPO / "weespas/migrations/versions/e8f9a0b1c2d3_append_only_guards_on_existing_databases.py"


# ---- building databases -----------------------------------------------------------------------

@pytest.fixture
def new_db(pg_cluster):
    made = []

    def _make(prefix: str) -> str:
        name = f"{prefix}_{uuid.uuid4().hex[:10]}"
        pg_cluster.admin(f"CREATE DATABASE {name}")
        made.append(name)
        return pg_cluster.url(name)

    yield _make
    for name in made:
        pg_cluster.admin(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


@pytest.fixture(scope="module")
def releases():
    """Read-only copies of earlier releases' weespas trees (git archive), extracted once."""
    base = Path(tempfile.mkdtemp(prefix="waol"))
    roots = {rev: str(_extract(rev, base / rev)) for rev in ("4406314", "af132e7")}
    yield roots
    import shutil
    shutil.rmtree(base, ignore_errors=True)


def _install(root: str, url: str) -> None:
    """The fresh-install procedure, run with the code under `root`."""
    _py(root, url, """
        import PE.weespas.main  # noqa: F401  (every model registered, as at app start)
        from PE.weespas.core.database import create_tables
        create_tables()
    """)
    _alembic(root, url, "stamp", "head")


def _current(url: str) -> str:
    """The revision the database is at, as the CURRENT tree's alembic reports it."""
    return _alembic(_import_root(), url, "current").split()[0]


def _alembic_raw(url: str, *args: str) -> subprocess.CompletedProcess:
    root = _import_root()
    return subprocess.run([sys.executable, "-m", "alembic", *args], env=_env(url, root),
                          cwd=str(Path(root) / "PE" / "weespas"), capture_output=True, text=True, timeout=300)


# ---- data ---------------------------------------------------------------------------------------

def _seed(url: str, tag: str) -> None:
    """Representative, valid rows: an audit record, and a ledger row for a real paid intent of a real
    user (so no assertion below can be satisfied by a foreign-key or missing-row error)."""
    from PE.weespas.models.billing import PaymentIntent, PaymentLedger
    from PE.weespas.models.insar_link import NotificationAudit
    from PE.weespas.models.user import User
    eng = create_engine(url)
    with sessionmaker(bind=eng)() as db:
        uid = db.execute(text("SELECT id FROM users ORDER BY id LIMIT 1")).scalar()
        if uid is None:
            uid = f"user-{tag}"
            # The row is written with the columns the CONNECTED database has: this helper also seeds a
            # previous release's schema (test_privilege_separation), which lacks the columns later
            # revisions add to `users` (e3f4a5b6c7d8: shop_presence_visibility, share_phone_with_shops).
            present = {r[0] for r in db.execute(text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = current_schema() AND table_name = 'users'"))}
            values = {"id": uid, "name": "Ledger Owner", "email": f"{tag}@example.com",
                      "phone": "+254700000999", "hashed_password": "$2b$12$" + "x" * 53}
            for col in User.__table__.columns:
                if col.name in present and col.name not in values and col.default is not None \
                        and (col.default.is_scalar or col.default.is_callable):
                    values[col.name] = col.default.arg(None) if col.default.is_callable else col.default.arg
            cols = [c for c in values if c in present]
            db.execute(text(f"INSERT INTO users ({', '.join(cols)}) VALUES ({', '.join(':' + c for c in cols)})"),
                       {c: (v.value if hasattr(v, "value") and not isinstance(v, (str, int, float, bool)) else v)
                        for c, v in values.items() if c in present})
            db.flush()
        intent = PaymentIntent(user_id=uid, phone="+254700000999", tier="T1", amount_kes=100,
                               status="paid", checkout_request_id=f"CR-{tag}", mpesa_receipt=f"RCPT{tag}")
        db.add(intent)
        db.flush()
        db.add(PaymentLedger(intent_id=intent.id, user_id=uid, mpesa_receipt=f"RCPT{tag}", amount_kes=100,
                             tier="T1", quota=5, window_seconds=86400))
        db.add(NotificationAudit(aoi_code="nairobi", insar_building_id=7, recipient_role="owner",
                                 recipient_ref=uid, danger_level=3, channel="dry_run",
                                 payload='{"tier": "HIGH"}', prev_hash=None, row_hash=(tag * 64)[:64]))
        db.commit()
    eng.dispose()


def _rows(url: str) -> dict:
    eng = create_engine(url)
    with eng.connect() as c:
        out = {t: c.execute(text(f"SELECT * FROM {t} ORDER BY id")).all() for t in TABLES}
    eng.dispose()
    return out


# ---- the guards ---------------------------------------------------------------------------------

def _protection(url: str) -> dict:
    """Everything the guards consist of, per table — compared across every kind of database."""
    eng = create_engine(url)
    out = {}
    with eng.connect() as c:
        for table, (trigger, function, _msg) in TABLES.items():
            triggers = c.execute(text(
                "SELECT tgname, tgtype, tgenabled, pg_get_triggerdef(oid) FROM pg_trigger "
                "WHERE tgrelid = to_regclass(:t) AND NOT tgisinternal ORDER BY tgname"), {"t": table}).all()
            functions = c.execute(text(
                "SELECT md5(prosrc), pg_get_function_result(oid) FROM pg_proc WHERE proname = :f"),
                {"f": function}).all()
            acl = c.execute(text("SELECT relacl::text FROM pg_class WHERE oid = to_regclass(:t)"), {"t": table}).scalar()
            out[table] = {"triggers": [tuple(r) for r in triggers], "functions": [tuple(r) for r in functions], "acl": acl}
    eng.dispose()
    return out


def _trigger_oids(url: str) -> dict:
    eng = create_engine(url)
    with eng.connect() as c:
        out = {t: c.execute(text("SELECT oid FROM pg_trigger WHERE tgname = :n"), {"n": trg}).scalar()
               for t, (trg, _f, _m) in TABLES.items()}
    eng.dispose()
    return out


def _assert_canonical(p: dict) -> None:
    for table, (trigger, _function, _msg) in TABLES.items():
        assert [t[0] for t in p[table]["triggers"]] == [trigger], (table, p[table]["triggers"])
        _name, tgtype, enabled, definition = p[table]["triggers"][0]
        assert tgtype == 58 and enabled == "O", (table, tgtype, enabled)   # statement, BEFORE U/D/T
        assert "BEFORE DELETE OR UPDATE OR TRUNCATE" in definition and "FOR EACH STATEMENT" in definition
        assert len(p[table]["functions"]) == 1 and p[table]["functions"][0][1] == "trigger"


def _assert_append_only(url: str) -> int:
    """INSERT works; UPDATE, DELETE and TRUNCATE are each refused by the guard. Returns how many
    prohibited statements were refused for the intended reason (must be 6)."""
    before = _rows(url)
    _seed(url, "ins" + uuid.uuid4().hex[:6])                         # INSERT: both tables
    after_insert = _rows(url)
    for t in TABLES:
        assert len(after_insert[t]) == len(before[t]) + 1, t
        assert after_insert[t][: len(before[t])] == before[t], t

    eng = create_engine(url)
    refused = 0
    ids = {t: after_insert[t][0][0] for t in TABLES}                  # a real, existing row
    for table, (_trigger, function, message) in TABLES.items():
        setter = "delivery_state = 'sent'" if table == "notification_audit" else "quota = 0"
        for stmt in (f"UPDATE {table} SET {setter} WHERE id = {ids[table]}",
                     f"DELETE FROM {table} WHERE id = {ids[table]}",
                     f"TRUNCATE {table}"):
            with pytest.raises(DBAPIError) as exc:
                with eng.begin() as c:
                    c.execute(text(stmt))
            orig = exc.value.orig
            assert orig.pgcode == "P0001", (stmt, orig.pgcode, str(orig))          # RAISE EXCEPTION
            assert message in str(orig), (stmt, str(orig))
            assert function in (orig.diag.context or ""), (stmt, orig.diag.context)  # raised IN the guard
            refused += 1
    eng.dispose()
    assert _rows(url) == after_insert                                 # nothing changed or vanished
    return refused


# ---- the migration's SQL is the fresh install's SQL -----------------------------------------------

def _migration_module():
    spec = importlib.util.spec_from_file_location("append_only_migration", MIGRATION)
    mod = importlib.util.module_from_spec(spec)
    import alembic  # noqa: F401  (the module imports `from alembic import op`)
    spec.loader.exec_module(mod)
    return mod


def test_the_migration_carries_exactly_the_fresh_install_sql():
    from PE.weespas.models import billing, insar_link
    mod = _migration_module()
    assert mod.down_revision == PREVIOUS_HEAD and mod.revision == HEAD
    assert mod._AUDIT_SQL == insar_link._AUDIT_APPEND_ONLY_SQL
    assert mod._LEDGER_SQL == billing._LEDGER_APPEND_ONLY_SQL


def test_exactly_one_head_and_it_follows_the_previous_one():
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    script = ScriptDirectory.from_config(Config(str(REPO / "weespas/alembic.ini")))
    assert script.get_heads() == [TREE_HEAD]
    assert script.get_revision(HEAD).down_revision == PREVIOUS_HEAD
    # The head descends from the guard revision through an unbranched chain.
    chain = (HEAD,) + FOLLOWING_REVISIONS
    for parent, child in zip(chain, chain[1:]):
        assert script.get_revision(child).down_revision == parent


# ---- the lifecycle -----------------------------------------------------------------------------

def test_fresh_install_has_both_guards(new_db):
    url = new_db("fresh")
    _install(_import_root(), url)
    assert f"{TREE_HEAD} (head)" in _alembic(_import_root(), url, "current")
    p = _protection(url)
    _assert_canonical(p)
    assert _assert_append_only(url) == 6


def test_a_pre_guard_install_stamped_at_the_old_head_gets_both_guards(new_db, releases):
    url = new_db("preguard")
    _install(releases["4406314"], url)
    assert f"{PREVIOUS_HEAD} (head)" in _alembic(releases["4406314"], url, "current")
    p = _protection(url)
    assert p["notification_audit"]["triggers"] == [] and p["payment_ledger"]["triggers"] == []   # the defect
    _seed(url, "old")
    rows = _rows(url)
    eng = create_engine(url)
    with eng.begin() as c:   # ...and what it allowed: the records were mutable
        c.execute(text("UPDATE payment_ledger SET quota = quota"))
    eng.dispose()

    out = _alembic(_import_root(), url, "upgrade", "head")
    assert "append-only guard on notification_audit: was missing or wrong — installed" in out
    assert "append-only guard on payment_ledger: was missing or wrong — installed" in out
    assert f"{TREE_HEAD} (head)" in _alembic(_import_root(), url, "current")
    assert _rows(url) == rows
    _assert_canonical(_protection(url))
    assert _assert_append_only(url) == 6


def test_an_already_protected_database_is_left_exactly_as_it_was(new_db, releases):
    url = new_db("protected")
    _install(releases["af132e7"], url)
    _seed(url, "aft")
    rows, before, oids = _rows(url), _protection(url), _trigger_oids(url)
    _assert_canonical(before)

    out = _alembic(_import_root(), url, "upgrade", "head")
    assert out.count("present and correct") == 2 and "was missing or wrong" not in out
    assert _trigger_oids(url) == oids                   # not even recreated
    assert _protection(url) == before                   # same triggers, bodies, privileges
    assert _rows(url) == rows
    assert _assert_append_only(url) == 6


def test_a_partially_protected_database_gets_the_missing_guard(new_db, releases):
    """A pre-guard install on which someone protected only the ledger by hand (the model's SQL)."""
    from PE.weespas.models.billing import _LEDGER_APPEND_ONLY_SQL
    url = new_db("partial")
    _install(releases["4406314"], url)
    eng = create_engine(url)
    with eng.begin() as c:
        for stmt in _LEDGER_APPEND_ONLY_SQL:
            c.execute(text(stmt))
    eng.dispose()
    _seed(url, "par")
    rows, ledger_oid = _rows(url), _trigger_oids(url)["payment_ledger"]
    assert _protection(url)["notification_audit"]["triggers"] == []

    out = _alembic(_import_root(), url, "upgrade", "head")
    assert "append-only guard on notification_audit: was missing or wrong — installed" in out
    assert "append-only guard on payment_ledger: present and correct" in out
    assert _trigger_oids(url)["payment_ledger"] == ledger_oid
    assert _rows(url) == rows
    _assert_canonical(_protection(url))
    assert _assert_append_only(url) == 6


def test_weakened_disabled_or_altered_guards_are_repaired(new_db, releases):
    url = new_db("damaged")
    _install(releases["af132e7"], url)
    _seed(url, "dmg")
    eng = create_engine(url)
    with eng.begin() as c:
        # audit: the trigger now only covers UPDATE (DELETE and TRUNCATE go through)
        c.execute(text("DROP TRIGGER trg_notification_audit_no_update ON notification_audit"))
        c.execute(text("CREATE TRIGGER trg_notification_audit_no_update BEFORE UPDATE ON notification_audit "
                       "FOR EACH STATEMENT EXECUTE FUNCTION notification_audit_append_only()"))
        # ledger: the trigger is disabled AND its function no longer raises
        c.execute(text("ALTER TABLE payment_ledger DISABLE TRIGGER trg_payment_ledger_no_update"))
        c.execute(text("CREATE OR REPLACE FUNCTION payment_ledger_append_only() RETURNS trigger AS $$ "
                       "BEGIN RETURN NULL; END; $$ LANGUAGE plpgsql"))
    with eng.begin() as c:   # proof the damage is real: the ledger is mutable now
        c.execute(text("UPDATE payment_ledger SET quota = quota"))
    eng.dispose()
    rows = _rows(url)

    out = _alembic(_import_root(), url, "upgrade", "head")
    assert out.count("was missing or wrong — installed") == 2
    assert _rows(url) == rows
    _assert_canonical(_protection(url))
    assert _assert_append_only(url) == 6


def test_the_historical_production_upgrade_ends_with_both_guards(history_db):
    url = history_db[0]
    root = _import_root()
    _alembic(root, url, "upgrade", PREVIOUS_HEAD)     # where production stands when this ships
    _seed(url, "his")
    rows = _rows(url)

    out = _alembic(root, url, "upgrade", "head")
    assert out.count("present and correct") == 2      # e15260c80e9d / a1b2c3d4e5f6 installed them
    assert f"{TREE_HEAD} (head)" in _alembic(root, url, "current")
    assert _rows(url) == rows
    _assert_canonical(_protection(url))
    assert _assert_append_only(url) == 6


def test_every_kind_of_database_ends_with_identical_protection(new_db, releases, history_db):
    """Fresh install, repaired pre-guard install, af132e7 install and production's upgrade path:
    the same triggers (pg_get_triggerdef), the same function bodies (md5 of prosrc), the same
    privileges on the tables."""
    root = _import_root()
    fresh = new_db("pfresh")
    _install(root, fresh)
    upgraded = []
    for rev in ("4406314", "af132e7"):
        url = new_db("p" + rev)
        _install(releases[rev], url)
        _alembic(root, url, "upgrade", "head")
        upgraded.append(url)
    _alembic(root, history_db[0], "upgrade", "head")
    upgraded.append(history_db[0])

    expected = _protection(fresh)
    _assert_canonical(expected)
    for url in upgraded:
        assert _protection(url) == expected, url


def test_downgrade_keeps_the_guards_and_reupgrade_is_clean(new_db, releases):
    url = new_db("down")
    _install(releases["4406314"], url)
    _seed(url, "dwn")
    _alembic(_import_root(), url, "upgrade", "head")
    rows, protection, oids = _rows(url), _protection(url), _trigger_oids(url)

    out = _alembic(_import_root(), url, "downgrade", PREVIOUS_HEAD)
    assert "append-only guards on notification_audit and payment_ledger are RETAINED" in out
    assert _current(url) == PREVIOUS_HEAD
    assert _protection(url) == protection and _trigger_oids(url) == oids
    assert _assert_append_only(url) == 6               # still enforced below the revision

    rows = _rows(url)
    out = _alembic(_import_root(), url, "upgrade", "head")
    assert out.count("present and correct") == 2
    assert _protection(url) == protection and _rows(url) == rows


def test_a_database_missing_a_protected_table_is_refused_and_left_unchanged(new_db, releases):
    url = new_db("notable")
    _install(releases["af132e7"], url)
    eng = create_engine(url)
    with eng.begin() as c:
        c.execute(text("DROP TABLE payment_ledger"))
    eng.dispose()

    r = _alembic_raw(url, "upgrade", "head")
    assert r.returncode != 0
    assert "table(s) payment_ledger do not exist" in r.stderr
    assert _current(url) == PREVIOUS_HEAD                                           # rolled back


# ---- who the guard binds -----------------------------------------------------------------------

def test_a_role_that_does_not_own_the_tables_cannot_bypass_the_guard(new_db, pg_cluster):
    """Least privilege: a runtime role GRANTED even UPDATE / DELETE / TRUNCATE is still refused by the
    trigger, and cannot disable it, drop it, or switch triggers off for its session."""
    url = new_db("roles")
    _install(_import_root(), url)
    _seed(url, "rol")
    role = "pe_rt_" + uuid.uuid4().hex[:8]
    db = url.rsplit("/", 1)[1]
    eng = create_engine(url)
    with eng.begin() as c:
        c.execute(text(f"CREATE ROLE {role} LOGIN"))
        c.execute(text(f"GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE ON notification_audit, payment_ledger TO {role}"))
    eng.dispose()
    rt = create_engine(f"postgresql+psycopg2://{role}@127.0.0.1:{pg_cluster.port}/{db}")
    for table, (trigger, function, message) in TABLES.items():
        for stmt in (f"UPDATE {table} SET id = id", f"DELETE FROM {table}", f"TRUNCATE {table}"):
            with pytest.raises(DBAPIError) as exc:
                with rt.begin() as c:
                    c.execute(text(stmt))
            assert exc.value.orig.pgcode == "P0001" and message in str(exc.value.orig), stmt
        for stmt in (f"ALTER TABLE {table} DISABLE TRIGGER {trigger}", f"DROP TRIGGER {trigger} ON {table}",
                     f"DROP FUNCTION {function}()"):
            with pytest.raises(DBAPIError) as exc:
                with rt.begin() as c:
                    c.execute(text(stmt))
            assert exc.value.orig.pgcode == "42501", (stmt, str(exc.value.orig))   # must be owner
    with pytest.raises(DBAPIError) as exc:
        with rt.begin() as c:
            c.execute(text("SET session_replication_role = replica"))
    assert exc.value.orig.pgcode == "42501"
    rt.dispose()
    assert _protection(url)["payment_ledger"]["triggers"][0][2] == "O"


def test_the_table_owner_can_disable_the_guard__documented_limit(new_db, pg_cluster):
    """NOT a guarantee: whoever OWNS the tables (today, the role the application connects with — it
    creates them at start-up) can disable the trigger. Asserted so the documented limit stays true."""
    url = new_db("owner")
    _install(_import_root(), url)
    owner = "pe_own_" + uuid.uuid4().hex[:8]
    db = url.rsplit("/", 1)[1]
    eng = create_engine(url)
    with eng.begin() as c:
        c.execute(text(f"CREATE ROLE {owner} LOGIN"))
        c.execute(text(f"ALTER TABLE payment_ledger OWNER TO {owner}"))
    eng.dispose()
    ow = create_engine(f"postgresql+psycopg2://{owner}@127.0.0.1:{pg_cluster.port}/{db}")
    with ow.begin() as c:
        c.execute(text("ALTER TABLE payment_ledger DISABLE TRIGGER trg_payment_ledger_no_update"))
        c.execute(text("ALTER TABLE payment_ledger ENABLE TRIGGER trg_payment_ledger_no_update"))
    ow.dispose()
