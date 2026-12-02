"""A FRESH install on real PostgreSQL, and its parity with a database upgraded the way
production's was.

Weespas' schema has two halves (migrations/env.py): every table is created by the app's
`create_all` at startup, and Alembic manages changes to MANAGED_TABLES. On an empty database
neither `alembic upgrade head` alone (the baseline revision assumes the legacy tables already
exist) nor `create_all` followed by `alembic upgrade head` (the migrations re-create tables
`create_all` already made) works — both fail. The fresh-install procedure that does work, and
that these tests pin down, is:

    1. start the app once (or call core.database.create_tables())   → the full current schema
    2. alembic stamp head                                            → record it as current

after which every later release's `alembic upgrade head` applies on top as usual.

Proven here, against a throwaway cluster (conftest.py):
  * that procedure leaves Alembic at head, a following `upgrade head` is a no-op, and
    `alembic check` finds nothing to migrate (models == schema for the managed tables);
  * the auth invariant triggers are installed by it;
  * a database upgraded along production's path (c6d44bd → fd5a483 → M2 → head, with data —
    the `history_db` fixture) ends with the same managed columns, enforced uniqueness, foreign
    keys, triggers and trigger functions as a fresh install; the only difference `alembic check`
    finds there is the documented, pinned KNOWN_UPGRADE_DRIFT below.
"""
from __future__ import annotations

import uuid

import pytest

from sqlalchemy import create_engine, inspect, text

from .test_migration_upgrade import (  # noqa: F401  (history_db is a fixture used below)
    REPO, _alembic, _import_root, _py, history_db,
)


def _managed_tables() -> set[str]:
    import re
    src = (REPO / "weespas/migrations/env.py").read_text()
    return set(re.findall(r'"([a-z_]+)"', re.search(r"MANAGED_TABLES = \{(.*?)\}", src, re.S).group(1)))


def _head() -> str:
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    return ScriptDirectory.from_config(Config(str(REPO / "weespas/alembic.ini"))).get_current_head()


def _fresh_install(pg_cluster) -> tuple[str, str]:
    """Steps 1 + 2 of the documented procedure, each in its own process with the current code."""
    name = "fresh_" + uuid.uuid4().hex[:10]
    pg_cluster.admin(f"CREATE DATABASE {name}")
    url = pg_cluster.url(name)
    root = _import_root()
    _py(root, url, """
        import PE.weespas.main  # noqa: F401  (registers every model, as the app does at startup)
        from PE.weespas.core.database import create_tables
        create_tables()
    """)
    _alembic(root, url, "stamp", "head")
    return name, url


# KNOWN DRIFT on a database upgraded along production's path (recorded in ci/TEST_INVENTORY.md,
# "Migration findings"). The migrations enforce uniqueness of these two columns with a UNIQUE
# CONSTRAINT; the models (and so a fresh install) declare a UNIQUE INDEX instead — and the billing
# migration also left a redundant NON-unique index beside its constraint. Enforcement is identical
# (asserted below through `unique_sets`); the objects differ, so `alembic check` reports exactly
# these operations on an upgraded database. Pinned EXACTLY: any new drift fails, and so does
# reconciling these without updating this set.
KNOWN_UPGRADE_DRIFT = {
    ("remove_constraint", "flag_review", ("flag_id",)),
    ("add_index", "flag_review", ("flag_id",), True),
    ("remove_constraint", "payment_intent", ("checkout_request_id",)),
    ("remove_index", "payment_intent", ("checkout_request_id",), False),
    ("add_index", "payment_intent", ("checkout_request_id",), True),
}
_REDUNDANT_UPGRADE_INDEXES = {("payment_intent", "ix_payment_intent_checkout_request_id")}


def _pending_operations(url: str) -> set[tuple]:
    """What `alembic check` would report (same metadata, same MANAGED_TABLES filter), normalized."""
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    from PE.weespas.core.database import Base
    import PE.weespas.main  # noqa: F401  (every model registered)

    managed = _managed_tables()

    def include(obj, name, type_, _reflected, _compare_to):
        if type_ == "table":
            return name in managed
        parent = getattr(obj, "table", None)
        return parent is not None and parent.name in managed

    eng = create_engine(url)
    ops = set()
    with eng.connect() as conn:
        ctx = MigrationContext.configure(conn, opts={"include_object": include, "compare_type": True})
        for diff in compare_metadata(ctx, Base.metadata):
            # Column modifications arrive as a list of tuples; everything else as one tuple.
            for op in (diff if isinstance(diff, list) else [diff]):
                kind = op[0]
                if kind in {"add_index", "remove_index"}:
                    idx = op[1]
                    ops.add((kind, idx.table.name, tuple(col.name for col in idx.columns), bool(idx.unique)))
                elif kind in {"add_constraint", "remove_constraint"}:
                    con = op[1]
                    ops.add((kind, con.table.name, tuple(col.name for col in con.columns)))
                else:
                    ops.add((kind, *(str(x) for x in op[1:])))
    eng.dispose()
    return ops


def _schema(url: str, tables: set[str], *, ignore_indexes: set[tuple[str, str]] = frozenset()) -> dict:
    """Everything about the managed tables that a migration is responsible for. Uniqueness is
    compared as the SET OF UNIQUE COLUMN-TUPLES (pk, unique constraints and unique indexes alike)
    — what the database enforces — while non-unique indexes are compared by name and columns."""
    eng = create_engine(url)
    insp = inspect(eng)
    out = {}
    for t in sorted(tables):
        indexes = [i for i in insp.get_indexes(t) if (t, i["name"]) not in ignore_indexes]
        pk = tuple(insp.get_pk_constraint(t)["constrained_columns"])
        out[t] = {
            "columns": sorted((c["name"], str(c["type"]), c["nullable"],
                               (str(c["default"]) if c.get("default") is not None else None))
                              for c in insp.get_columns(t)),
            "pk": pk,
            "unique_sets": sorted({pk}
                                  | {tuple(u["column_names"]) for u in insp.get_unique_constraints(t)}
                                  | {tuple(i["column_names"]) for i in indexes if i["unique"]}),
            "plain_indexes": sorted((i["name"], tuple(i["column_names"])) for i in indexes if not i["unique"]),
            "fks": sorted((tuple(f["constrained_columns"]), f["referred_table"],
                           tuple(f["referred_columns"])) for f in insp.get_foreign_keys(t)),
        }
    with eng.connect() as c:
        out["__triggers__"] = sorted(c.execute(text(
            "SELECT tgname, tgrelid::regclass::text, pg_get_triggerdef(oid) FROM pg_trigger "
            "WHERE NOT tgisinternal")).all())
        out["__functions__"] = sorted(c.execute(text(
            "SELECT p.proname, md5(p.prosrc) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
            "WHERE n.nspname = 'public'")).all())
    eng.dispose()
    return out


def _assert_append_only(url: str) -> None:
    """The audit chain (legal evidence) and the payment ledger (exactly one row per settled
    payment): rows can be added and read, never changed or removed. A fresh install used to
    create both tables WITHOUT these guards — only their migrations installed them. The
    triggers are statement-level, so they refuse even a statement that matches no row."""
    from sqlalchemy.exc import DBAPIError
    eng = create_engine(url)
    with eng.begin() as c:
        c.execute(text("INSERT INTO notification_audit (aoi_code, insar_building_id, recipient_role, "
                       "danger_level, channel, delivery_state, row_hash) "
                       "VALUES ('nairobi', 1, 'owner', 3, 'dry_run', 'pending', :h)"), {"h": "a" * 64})
    for table, setter in (("notification_audit", "delivery_state = 'sent'"), ("payment_ledger", "quota = 0")):
        for stmt in (f"UPDATE {table} SET {setter}", f"DELETE FROM {table}", f"TRUNCATE {table}"):
            with pytest.raises(DBAPIError, match="append-only"):
                with eng.begin() as c:
                    c.execute(text(stmt))
    with eng.connect() as c:
        assert c.execute(text("SELECT delivery_state FROM notification_audit")).scalars().all() == ["pending"]
    eng.dispose()


def test_fresh_install_is_create_all_then_stamp_head(pg_cluster):
    name, url = _fresh_install(pg_cluster)
    root = _import_root()
    try:
        head = _head()
        assert head in _alembic(root, url, "current")
        _alembic(root, url, "upgrade", "head")                 # nothing left to apply
        assert head in _alembic(root, url, "current")
        # Models == schema for every managed table: no pending upgrade operation. (Before
        # migrations/env.py imported every model module, this reported DROP TABLE notifications,
        # flag_review and flag_review_view — live managed tables.)
        out = _alembic(root, url, "check")
        assert "No new upgrade operations detected" in out, out
        assert _pending_operations(url) == set()
        eng = create_engine(url)
        with eng.connect() as c:
            triggers = {t for (t,) in c.execute(text("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal"))}
            tables = set(inspect(eng).get_table_names())
        eng.dispose()
        assert {"pe_auth_sessions_guard", "pe_users_auth_epoch_guard",
                "trg_notification_audit_no_update", "trg_payment_ledger_no_update",
                "trg_property_document_events_no_update", "trg_property_document_events_no_truncate"} <= triggers
        assert _managed_tables() <= tables, sorted(_managed_tables() - tables)
        _assert_append_only(url)
    finally:
        pg_cluster.admin(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


def test_an_upgraded_database_matches_a_fresh_install(pg_cluster, history_db):
    upgraded_url, _base, _name, _ids = history_db
    root = _import_root()
    _alembic(root, upgraded_url, "upgrade", "head")
    assert _head() in _alembic(root, upgraded_url, "current")
    # Exactly the known drift — nothing new, nothing silently gone (see KNOWN_UPGRADE_DRIFT).
    assert _pending_operations(upgraded_url) == KNOWN_UPGRADE_DRIFT

    name, fresh_url = _fresh_install(pg_cluster)
    try:
        managed = _managed_tables()
        fresh = _schema(fresh_url, managed)
        upgraded = _schema(upgraded_url, managed, ignore_indexes=_REDUNDANT_UPGRADE_INDEXES)
        # The pre-M3 tables the M3 migration retires are kept (fenced, unmapped) on an upgraded
        # database only — the migration's documented choice, not drift.
        upgraded_triggers = [t for t in upgraded["__triggers__"] if t[0] != "pe_legacy_auth_store_retired"]
        assert fresh["__triggers__"] == upgraded_triggers
        assert set(fresh["__functions__"]) <= set(upgraded["__functions__"])
        for t in sorted(managed):
            assert fresh[t] == upgraded[t], f"managed table {t!r} differs between fresh install and upgrade"
    finally:
        pg_cluster.admin(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
