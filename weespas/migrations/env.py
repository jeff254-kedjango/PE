"""Alembic environment — SCOPED, NON-DESTRUCTIVE setup for the live `commercial` DB.

The existing 17 tables were created by `Base.metadata.create_all()` plus a series
of ad-hoc `add_*`/`backfill_*` scripts that ALTER the live schema directly. Alembic
is introduced here to manage ONLY the new integration tables (building_link,
structural_flag, notification_audit) — it must never emit DROP/ALTER for the legacy
tables, whose live shape may differ from the ORM models (column-add scripts).

Two independent guards enforce that:
  1. `include_object` allow-list: autogenerate only ever considers MANAGED_TABLES.
     This is the primary guard — even if the baseline stamp is skipped, autogenerate
     cannot touch a legacy table.
  2. a baseline revision + `alembic stamp` records the starting point so Alembic
     doesn't try to re-create anything that already exists.

Run from the weespas/ directory; imports are rooted at the `PE.weespas` namespace
(the repo lives under /home/jeff, which is on sys.path).
"""
from logging.config import fileConfig
import os
import sys
from pathlib import Path

from sqlalchemy import engine_from_config, pool

from alembic import context

# --- make `PE.weespas...` importable regardless of CWD -----------------------
# This file is <repo>/PE/weespas/migrations/env.py; the import root is the parent
# of `PE/`, i.e. three levels up from this file.
_REPO_ROOT = Path(__file__).resolve().parents[3]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from PE.weespas.core.config import settings          # noqa: E402
from PE.weespas.core.database import Base             # noqa: E402

# Import EVERY model module so its tables register on Base.metadata. The managed
# models MUST be imported for autogenerate / `alembic check` to see them; the legacy
# models are imported too (harmless — the allow-list filters them out).
#
# This used to be a hand-written list, and it missed `notification` and `flag_review`:
# with those MANAGED tables absent from the metadata, autogenerate proposed DROP TABLE
# notifications / flag_review / flag_review_view, and `alembic check` could never pass.
# Walking the package cannot miss a module (tests/postgres/test_fresh_install.py).
import importlib                                       # noqa: E402
import pkgutil                                         # noqa: E402

import PE.weespas.models as _models_pkg                # noqa: E402

for _mod in pkgutil.iter_modules(_models_pkg.__path__):
    importlib.import_module(f"{_models_pkg.__name__}.{_mod.name}")

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

# The ONLY tables Alembic is allowed to manage. Everything else (the 17 legacy
# tables) is invisible to autogenerate and to upgrades/downgrades.
MANAGED_TABLES = {"building_link", "building_link_candidate",
                  "structural_flag", "notification_audit",
                  "payment_intent", "payment_ledger",
                  "metering_event", "user_usage_profile",
                  "notifications",
                  "flag_review", "flag_review_view",
                  "auth_sessions", "auth_revocation_events",
                  "listing_building_identity",
                  "property_documents", "property_document_events",
                  "property_document_access_log",
                  # M12 / WP-C12 (e3f4a5b6c7d8): the digital shop floor — models in PE.weespas.shopfloor.models,
                  # registered for this walk by PE.weespas.models.shop_floor
                  "sf_member_grants", "sf_conversations", "sf_prompts", "sf_messages", "sf_attachments",
                  "sf_calls", "sf_blocks", "sf_reports", "sf_erased_files",
                  # platform memos (f4a5b6c7d8e9): staff notices shown as dismissible banners — models/memo.py
                  "memos", "memo_dismissals"}
# auth_store_state / auth_revocation_workers (pre-M3 propagation) are retired: no longer mapped,
# kept in the database (and fenced) by d7e8f9a0b1c2, and outside this set so autogenerate never
# proposes dropping them before the contract migration does it deliberately.
# NOTE: the legacy `properties` table stays OUT of this set on purpose. The
# verification_status / verified_at columns are added by a HAND-WRITTEN migration
# (op.add_column), which runs regardless of this allow-list; keeping `properties`
# invisible to autogenerate prevents it from ever emitting DROP/ALTER on the other
# 20-odd legacy columns it doesn't know about.


def include_object(obj, name, type_, reflected, compare_to):
    """Allow-list filter. Only objects belonging to a MANAGED_TABLE are considered;
    legacy tables (and their indexes/constraints) are ignored entirely, so
    autogenerate can never emit DROP/ALTER against them."""
    if type_ == "table":
        return name in MANAGED_TABLES
    # For columns/indexes/constraints/etc., keep them only if they hang off a
    # managed table. Objects with no resolvable parent table are excluded.
    parent = getattr(obj, "table", None)
    return parent is not None and parent.name in MANAGED_TABLES


def _local_stack() -> bool:
    return (settings.app_env or "").strip().lower() in {"development", "test"}


def _db_url() -> str:
    """The MIGRATION credential (ops/README.md). Outside development / test it must be given
    explicitly as ALEMBIC_DATABASE_URL: there is no fallback to DATABASE_URL, which is the
    application's runtime credential and cannot (and must not) change the schema."""
    url = os.environ.get("ALEMBIC_DATABASE_URL", "").strip()
    if url:
        return url
    if _local_stack():
        return settings.database_url
    raise SystemExit(
        "ALEMBIC_DATABASE_URL is not set. Migrations run with the migration credential "
        "(weespas_migrator, which SETs ROLE weespas_owner), never with DATABASE_URL — the runtime "
        "credential. Set ALEMBIC_DATABASE_URL (and ALEMBIC_SET_ROLE=weespas_owner), or use "
        "python -m PE.weespas.scripts.db_migrate. Refusing to migrate.")


# Lock acquisition is BOUNDED: a migration that cannot get its lock (a long transaction holds the
# table) fails after this long and rolls back, instead of queueing every later query on that table
# behind its own pending ACCESS EXCLUSIVE request for as long as the blocker lives.
_LOCK_TIMEOUT_DEFAULT = "30s"


def _lock_timeout() -> str:
    import re
    value = os.environ.get("MIGRATION_LOCK_TIMEOUT", "").strip() or _LOCK_TIMEOUT_DEFAULT
    if not re.fullmatch(r"[1-9][0-9]{0,6}(ms|s|min)", value):
        raise SystemExit(f"MIGRATION_LOCK_TIMEOUT must look like 500ms / 30s / 2min, got {value!r}")
    return value


def _assume_owner(connection) -> None:
    """SET ROLE to the owner role (ALEMBIC_SET_ROLE), so everything a migration creates is owned
    by it and inherits its default privileges. Outside development / test, refuse to migrate as
    any role that does not own the schema: objects created by another role would escape the
    privilege model (ops/db/privileges.py audit reports them)."""
    from sqlalchemy import text
    role = os.environ.get("ALEMBIC_SET_ROLE", "").strip()
    if role:
        connection.exec_driver_sql(f"SET ROLE {connection.dialect.identifier_preparer.quote(role)}")
    if connection.dialect.name == "postgresql" and not _local_stack():
        me, schema_owner = connection.execute(text(
            "SELECT current_user, pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = 'public'")).one()
        if me != schema_owner:
            raise SystemExit(
                f"migrating as {me}, but schema public is owned by {schema_owner}. Migrations must "
                f"run as the owner role (ALEMBIC_SET_ROLE={schema_owner}), after provisioning "
                "(python -m PE.ops.db provision). Refusing to migrate.")
    # End the implicit transaction those statements opened (SET ROLE is session-level and survives
    # a COMMIT): Alembic's begin_transaction() would otherwise join it and never commit.
    if connection.in_transaction():
        connection.commit()


def _refuse_uninstalled(connection) -> None:
    """`alembic upgrade head` run by hand on a database that is NOT under Alembic and has no `users` table (an empty
    database) dies inside the first revision that touches a legacy table, with a page of SQL. The baseline revision
    is empty by design: the schema is INSTALLED by scripts/db_migrate.py (create_all + stamp), never by this chain.
    Say so instead. (A database under Alembic, or one holding the legacy tables, is not affected.)"""
    if connection.dialect.name != "postgresql":
        return
    from sqlalchemy import text
    # Read from the catalog, not through to_regclass(): this runs BEFORE the role switch, and the migrator itself has
    # no USAGE on the schema (a name lookup there would be refused).
    row = connection.execute(text(
        "SELECT EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "               WHERE n.nspname = 'public' AND c.relname = 'alembic_version' AND c.relkind = 'r'), "
        "       EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "               WHERE n.nspname = 'public' AND c.relname = 'users' AND c.relkind IN ('r', 'p'))")).one()
    if connection.in_transaction():
        connection.rollback()
    if not row[0] and not row[1]:
        raise SystemExit(
            "this database is not under Alembic and holds no Weespas schema: the Alembic chain cannot install it "
            "(its baseline assumes the tables the installer creates). Nothing was changed.\n"
            "  an EMPTY, provisioned database:   python -m PE.weespas.scripts.db_migrate install\n"
            "  a pre-Alembic legacy database:    python -m PE.weespas.scripts.db_migrate adopt-legacy --database NAME\n"
            "  the whole local development environment in one command:  PE/dev/env/upgrade.sh")


def run_migrations_offline() -> None:
    context.configure(
        url=_db_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        include_object=include_object,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    supplied = config.attributes.get("connection")
    if supplied is not None:
        # The caller (scripts/db_migrate.py) already holds the connection, has SET ROLE and opened
        # the transaction: the migrations join it, and the caller decides whether it commits (legacy
        # adoption verifies the result first). Alembic's begin_transaction() is a no-op inside it.
        if supplied.dialect.name == "postgresql":
            supplied.exec_driver_sql(f"SET LOCAL lock_timeout = '{_lock_timeout()}'")
        context.configure(
            connection=supplied,
            target_metadata=target_metadata,
            include_object=include_object,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()
        return
    section = config.get_section(config.config_ini_section) or {}
    section["sqlalchemy.url"] = _db_url()
    connectable = engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        _refuse_uninstalled(connection)
        _assume_owner(connection)
        if connection.dialect.name == "postgresql":
            connection.exec_driver_sql(f"SET lock_timeout = '{_lock_timeout()}'")
            connection.commit()
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            include_object=include_object,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
