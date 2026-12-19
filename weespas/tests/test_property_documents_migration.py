"""property_documents / property_document_events: model == migration == Alembic bookkeeping.

  1. revision a0b1c2d3e4f5 descends from f9a0b1c2d3e4 and is followed by b0c1d2e3f4a5 (the
     append-only guard on the history: tests/postgres/test_property_document_events_guard.py), itself
     followed by the head, c1d2e3f4a5b6 (row-level security on the documents and the access log:
     tests/postgres/test_property_document_row_security.py);
  2. it creates exactly the models' tables — columns, nullability, keys, indexes (SQLite parity,
     the pattern of tests/test_building_references_apply.py) — is a no-op after a `create_all`
     that got there first, and its downgrade drops exactly what it added;
  3. both tables are on the MANAGED_TABLES allow-list and registered on Base.metadata;
  4. no column of the new tables is (or looks like) a public media reference.

The PostgreSQL versions of the upgrade / fresh-install checks live in tests/postgres/.
"""
import importlib.util
import re
from pathlib import Path

from sqlalchemy import create_engine, inspect

from PE.weespas.core.database import Base
from PE.weespas.models.property import Property
from PE.weespas.models.property_document import PropertyDocument, PropertyDocumentEvent
from PE.weespas.models.user import User

WEESPAS = Path(__file__).resolve().parents[1]
REVISION, PREVIOUS = "a0b1c2d3e4f5", "f9a0b1c2d3e4"
GUARD = "b0c1d2e3f4a5"
ROW_SECURITY = "c1d2e3f4a5b6"
# M7 security hardening (2026-12-06): the verified document principal follows row-level security directly.
VERIFIED_PRINCIPAL = "d2e3f4a5b6c7"
# M12 / WP-C12 (2026-12-17): the shop floor (tables sf_*, their row security) follows it.
SHOP_FLOOR = "e3f4a5b6c7d8"
# 2026-12-19: platform memos (memos, memo_dismissals) follow the shop floor and are the head.
HEAD = "f4a5b6c7d8e9"
MIGRATION = WEESPAS / "migrations" / "versions" / f"{REVISION}_property_documents.py"
TABLES = ("property_documents", "property_document_events")


def _describe(engine, name):
    insp = inspect(engine)
    cols = {c["name"]: (str(c["type"]), c["nullable"]) for c in insp.get_columns(name)}
    fks = sorted((tuple(fk["constrained_columns"]), fk["referred_table"], tuple(fk["referred_columns"]),
                  (fk.get("options") or {}).get("ondelete")) for fk in insp.get_foreign_keys(name))
    idx = sorted((i["name"], tuple(i["column_names"]), bool(i["unique"])) for i in insp.get_indexes(name))
    return cols, insp.get_pk_constraint(name)["constrained_columns"], fks, idx


def _migration_module():
    spec = importlib.util.spec_from_file_location("property_documents_migration", MIGRATION)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _parents(engine):
    Base.metadata.create_all(engine, tables=[
        Base.metadata.tables[t] for t in ("property_categories", "agents", "properties", "users")])


def _run(engine, fn):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            fn()


def test_the_migration_creates_exactly_the_models_tables_and_downgrades_cleanly():
    mod = _migration_module()
    assert mod.revision == REVISION and mod.down_revision == PREVIOUS

    by_model = create_engine("sqlite://")
    _parents(by_model)
    PropertyDocument.__table__.create(by_model)
    PropertyDocumentEvent.__table__.create(by_model)

    by_migration = create_engine("sqlite://")
    _parents(by_migration)
    _run(by_migration, mod.upgrade)
    _run(by_migration, mod.upgrade)                       # after a create_all that got there first: a no-op
    for table in TABLES:
        assert _describe(by_migration, table) == _describe(by_model, table), table

    cols, pk, fks, idx = _describe(by_migration, "property_documents")
    assert set(cols) == {
        "id", "property_id", "kind", "title", "original_filename", "mime_type", "file_size", "sha256",
        "storage_key", "visibility", "uploaded_by_user_id", "uploaded_at", "deleted_at",
        "deletion_reason", "availability_warning_sent_at", "deletion_warning_sent_at",
        "expectation_unmet_notified_at"}
    assert pk == ["id"]
    assert fks == [(("property_id",), "properties", ("id",), "CASCADE"),
                   (("uploaded_by_user_id",), "users", ("id",), "SET NULL")]
    assert idx == [("ix_property_documents_property_id", ("property_id",), False)]
    assert {n for n, (_t, nullable) in cols.items() if not nullable} == {
        "id", "property_id", "kind", "mime_type", "file_size", "sha256", "visibility", "uploaded_at"}
    assert cols["kind"][0] == "VARCHAR(32)" and cols["visibility"][0] == "VARCHAR(16)"
    assert cols["title"][0] == "VARCHAR(160)" and cols["deletion_reason"][0] == "VARCHAR(48)"

    cols, pk, fks, idx = _describe(by_migration, "property_document_events")
    assert set(cols) == {"id", "document_id", "event_type", "visibility", "listing_active",
                         "effective_at", "actor_user_id", "acknowledged_consequences", "detail"}
    assert pk == ["id"]
    assert fks == [(("actor_user_id",), "users", ("id",), "SET NULL"),
                   (("document_id",), "property_documents", ("id",), "CASCADE")]
    assert idx == [("ix_property_document_events_document_effective", ("document_id", "effective_at"), False),
                   ("ix_property_document_events_document_id", ("document_id",), False)]
    assert {n for n, (_t, nullable) in cols.items() if nullable} == {"actor_user_id", "detail"}

    _run(by_migration, mod.downgrade)
    insp = inspect(by_migration)
    assert not any(insp.has_table(t) for t in TABLES)
    assert insp.has_table("properties") and insp.has_table("users")      # nothing else was touched


def test_the_migration_is_a_no_op_on_tables_made_by_create_all():
    mod = _migration_module()
    engine = create_engine("sqlite://")
    _parents(engine)
    PropertyDocument.__table__.create(engine)
    PropertyDocumentEvent.__table__.create(engine)
    before = [_describe(engine, t) for t in TABLES]
    _run(engine, mod.upgrade)
    assert [_describe(engine, t) for t in TABLES] == before


def test_the_new_revision_is_the_single_head_and_follows_the_previous_one():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    script = ScriptDirectory.from_config(Config(str(WEESPAS / "alembic.ini")))
    # The revision that guards the history table follows this one directly; row-level security on the documents
    # (c1d2e3f4a5b6) follows that one, and the verified principal (the head, d2e3f4a5b6c7) follows it.
    assert script.get_heads() == [HEAD]
    assert script.get_revision(VERIFIED_PRINCIPAL).down_revision == ROW_SECURITY
    assert script.get_revision(HEAD).down_revision == SHOP_FLOOR
    assert script.get_revision(SHOP_FLOOR).down_revision == VERIFIED_PRINCIPAL
    assert script.get_revision(ROW_SECURITY).down_revision == GUARD
    assert script.get_revision(GUARD).down_revision == REVISION
    assert script.get_revision(REVISION).down_revision == PREVIOUS
    assert script.get_revision(PREVIOUS).down_revision == "e8f9a0b1c2d3"
    assert len(list(script.walk_revisions())) == 22          # + e3f4a5b6c7d8 (the shop floor, M12 / WP-C12)
    #                                                           + f4a5b6c7d8e9 (platform memos)
    assert len(script.get_bases()) == 1                               # one unbranched chain


def test_both_tables_are_managed_and_registered():
    env = (WEESPAS / "migrations" / "env.py").read_text()
    managed = set(re.findall(r'"([a-z_]+)"', re.search(r"MANAGED_TABLES = \{(.*?)\}", env, re.S).group(1)))
    for table in TABLES:
        assert table in managed
        assert table in Base.metadata.tables                           # registered like every model
    assert "listing_building_identity" in managed                      # the allow-list only grew
    import PE.weespas.main  # noqa: F401  — the application registers the models too
    assert PropertyDocument.__table__ is Base.metadata.tables["property_documents"]
    assert Property.__tablename__ == "properties" and User.__tablename__ == "users"


def test_no_column_of_the_new_tables_looks_like_a_public_media_reference():
    """ops/backup/media_refs.py tracks columns holding /uploads URLs (tests/test_media_refs_unit.py
    finds them by name). A document is never under /uploads, so no column may look like one."""
    words = ("url", "avatar", "picture", "icon", "image", "photo", "logo", "thumbnail", "banner")
    for table in TABLES:
        for col in Base.metadata.tables[table].columns:
            assert not any(w in col.name for w in words), (table, col.name)
