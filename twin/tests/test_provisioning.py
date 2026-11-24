"""A. provisioning and isolation, D. schema initialisation and versioning — on a throwaway cluster,
with the production procedure (ops/db provision, then PE.twin.migrate as the migrator)."""
from __future__ import annotations

import hashlib
import shutil

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.pool import NullPool

from PE.ops.db import privileges as P
from PE.twin import migrate as M
from PE.twin import schema_check

from .conftest import provision


def _catalog_fingerprint(engine) -> str:
    """SHA-256 of the schema as the catalogs describe it (tables, columns, constraints, indexes,
    triggers, functions, grants) — independent of names that differ per database."""
    q = """
    SELECT string_agg(x, E'\\n' ORDER BY x) FROM (
      SELECT 'col ' || c.relname || '.' || a.attname || ' ' || format_type(a.atttypid, a.atttypmod) || ' ' || a.attnotnull AS x
        FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace
       WHERE n.nspname = 'public' AND a.attnum > 0 AND NOT a.attisdropped AND c.relkind IN ('r','v')
      UNION ALL SELECT 'con ' || conrelid::regclass::text || ' ' || pg_get_constraintdef(oid)
        FROM pg_constraint WHERE connamespace = 'public'::regnamespace
      UNION ALL SELECT 'idx ' || indexdef FROM pg_indexes WHERE schemaname = 'public'
      UNION ALL SELECT 'trg ' || tgrelid::regclass::text || ' ' || pg_get_triggerdef(oid)
        FROM pg_trigger WHERE NOT tgisinternal
      UNION ALL SELECT 'fn ' || p.proname || ' ' || md5(p.prosrc) FROM pg_proc p
       WHERE p.pronamespace = 'public'::regnamespace
         AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = p.oid AND d.deptype = 'e')
      UNION ALL SELECT 'acl ' || c.relname || ' ' || coalesce(c.relacl::text, '')
        FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r','v','S')
         AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype = 'e')
    ) s"""
    with engine.connect() as c:
        return hashlib.sha256(c.execute(text(q)).scalar().encode()).hexdigest()


def test_fresh_database_is_provisioned_migrated_and_ready(twin):
    with twin.superuser().begin() as c:
        assert P.audit(c, twin.model) == []
        assert schema_check.findings(c, twin.model) == []
        versions = c.execute(text("SELECT version FROM twin_schema_migrations ORDER BY 1")).scalars().all()
        assert versions == list(range(0, M.latest_version() + 1))
        assert c.execute(text("SELECT purpose FROM twin_database_identity")).scalar() == M.PURPOSE
        # The database starts empty: no geographic, asset or observation record is invented.
        for t in ("admin_unit", "admin_boundary_version", "asset", "observation", "dataset_generation",
                  "provenance", "coverage_record"):
            assert c.execute(text(f"SELECT count(*) FROM {t}")).scalar() == 0, t
    for role_engine in (twin.worker(), twin.api()):
        with role_engine.connect() as c:
            assert schema_check.ready(c, twin.model) == []


def test_three_consecutive_isolated_provisionings_are_identical(new_twin):
    """Repeatable provisioning: three fresh databases, each provisioned + migrated from nothing, have
    byte-identical catalogs and each passes the audit and readiness checks."""
    prints = []
    for _ in range(3):
        db = new_twin()
        with db.superuser().begin() as c:
            assert P.audit(c, db.model) == [] and schema_check.findings(c, db.model) == []
        prints.append(_catalog_fingerprint(db.superuser()))
    assert len(set(prints)) == 1


def test_provisioning_and_migration_are_idempotent(twin, cluster):
    before = _catalog_fingerprint(twin.superuser())
    assert twin.migrate() == []                                # nothing pending
    eng = create_engine(cluster.url(twin.name), poolclass=NullPool)
    with eng.begin() as c:                                     # provision again (e.g. a password rotation)
        P.provision(c, twin.model, log=lambda *_: None)
        assert P.audit(c, twin.model) == []
    eng.dispose()
    assert _catalog_fingerprint(twin.superuser()) == before


def test_stepwise_upgrade_preserves_data(new_twin):
    db = new_twin(target=1)
    with db.superuser().connect() as c:
        assert schema_check.findings(c, db.model, expected_version=1) == []
        assert c.execute(text("SELECT to_regclass('public.observation')")).scalar() is None
    with db.worker().begin() as c:                             # data written at version 1, by the runtime
        c.execute(text("INSERT INTO admin_unit (code, level, name) VALUES ('TEST-X', 'country', 'test fixture')"))
        c.execute(text("INSERT INTO publication_event (source_system, scope, action, reason) "
                       "VALUES ('test', 'upgrade', 'refused', 'written before the upgrade')"))
    assert db.migrate() == list(range(2, M.latest_version() + 1))     # 1 → latest, every step applied once
    with db.superuser().connect() as c:
        assert schema_check.findings(c, db.model) == []
        assert c.execute(text("SELECT name FROM admin_unit WHERE code = 'TEST-X'")).scalar() == "test fixture"
        assert c.execute(text("SELECT reason FROM publication_event")).scalar() == "written before the upgrade"


# ---- refusing the wrong target, before any change -------------------------------------------------

def _migrator_engine(cluster, db, model=P.TWIN):
    return M._engine(cluster.url(db, model.migrator), model.owner)


def test_populated_foreign_database_is_refused_before_any_change(cluster, twin):
    """A Weespas- / commerce-like database the migrator can reach (wrongly granted) is refused: it
    has tables and no twin identity marker. Its catalog is unchanged afterwards."""
    name = "weespas_like"
    cluster.admin(f"CREATE DATABASE {name}")
    cluster.admin("CREATE EXTENSION postgis", db=name)
    cluster.admin("CREATE TABLE users (id int primary key); CREATE TABLE payment_ledger (id int)", db=name)
    cluster.admin(f"GRANT CONNECT ON DATABASE {name} TO twin_migrator", db=name)
    cluster.admin("GRANT USAGE, CREATE ON SCHEMA public TO twin_owner", db=name)
    sup = create_engine(cluster.url(name), poolclass=NullPool)
    before = _catalog_fingerprint(sup)
    eng = _migrator_engine(cluster, name)
    with pytest.raises(M.Refused, match="is not a twin database.*payment_ledger"):
        M.apply(eng.begin, P.TWIN, database=name, log=lambda *_: None)
    assert _catalog_fingerprint(sup) == before
    with sup.connect() as c:
        assert c.execute(text("SELECT to_regclass('public.twin_schema_migrations')")).scalar() is None
    eng.dispose()
    sup.dispose()
    cluster.admin(f"DROP DATABASE {name} WITH (FORCE)")


def test_wrong_database_name_and_system_database_are_refused(cluster, twin):
    eng = _migrator_engine(cluster, twin.name)
    with pytest.raises(P.TargetMismatch, match="confirmed for 'twin_prod'"):
        M.apply(eng.begin, P.TWIN, database="twin_prod", log=lambda *_: None)
    with pytest.raises(P.TargetMismatch, match="confirmed explicitly"):
        M.apply(eng.begin, P.TWIN, database=None, log=lambda *_: None)
    eng.dispose()
    sup = create_engine(cluster.url("postgres"), poolclass=NullPool)
    with sup.connect() as c, pytest.raises(P.TargetMismatch, match="system database"):
        P.confirm_target(c, "postgres")
    sup.dispose()


def test_empty_database_without_postgis_is_refused(cluster):
    name = "no_postgis"
    cluster.admin(f"CREATE DATABASE {name}")
    cluster.admin("CREATE ROLE tmp_owner NOLOGIN; CREATE ROLE tmp_migrator LOGIN NOINHERIT IN ROLE tmp_owner", db=name)
    cluster.admin(f"ALTER DATABASE {name} OWNER TO tmp_owner; ALTER SCHEMA public OWNER TO tmp_owner", db=name)
    import dataclasses
    model = dataclasses.replace(P.TWIN, owner="tmp_owner", migrator="tmp_migrator")
    eng = M._engine(cluster.url(name, "tmp_migrator"), "tmp_owner")
    with pytest.raises(M.Refused, match="PostGIS is not installed"):
        M.apply(eng.begin, model, database=name, log=lambda *_: None)
    eng.dispose()
    cluster.admin(f"DROP DATABASE {name} WITH (FORCE)")
    cluster.admin("DROP ROLE tmp_migrator; DROP ROLE tmp_owner")


def test_runtime_and_backup_credentials_cannot_migrate(twin):
    for role in ("twin_worker", "twin_api", "twin_backup"):
        eng = create_engine(twin.url(role), poolclass=NullPool)
        with eng.begin() as c:
            with pytest.raises(M.Refused, match="owner role"):
                M.check_target(c, twin.model, database=twin.name)
        eng.dispose()
        # …and SET ROLE twin_owner is impossible for them (no membership).
        eng = M._engine(twin.url(role), twin.model.owner)
        with pytest.raises((ProgrammingError, OperationalError), match="permission denied to set role"):
            with eng.connect():
                pass
        eng.dispose()


def test_edited_applied_migration_stops_the_run(twin, tmp_path, monkeypatch):
    d = tmp_path / "migrations"
    shutil.copytree(M.MIGRATIONS_DIR, d)
    f = d / "0001_foundation.sql"
    f.write_text(f.read_text() + "\n-- edited after it was applied\n")
    monkeypatch.setattr(M, "MIGRATIONS_DIR", d)
    eng = twin.migration_engine()
    with pytest.raises(M.Refused, match="0001_foundation differs"):
        M.apply(eng.begin, twin.model, database=twin.name, log=lambda *_: None)
    with eng.connect() as c:
        assert any("differs" in x for x in schema_check.findings(c, twin.model))
    eng.dispose()


def test_instance_pin_refuses_another_twin_database(new_twin):
    a, b = new_twin(), new_twin()
    with a.superuser().connect() as c:
        uid_a = c.execute(text("SELECT instance_uid::text FROM twin_database_identity")).scalar()
    eng = b.migration_engine()
    with pytest.raises(M.Refused, match="expected " + uid_a):
        M.apply(eng.begin, b.model, database=b.name, expect_instance=uid_a, log=lambda *_: None)
    eng.dispose()


def test_runtime_refuses_a_database_that_is_not_a_twin_database(cluster):
    """The twin runtime pointed at another service's database stops at readiness, before any statement
    of its own; it never falls back to DATABASE_URL."""
    from PE.twin import db as twin_db
    name = "commerce_like"
    cluster.admin(f"CREATE DATABASE {name}")
    cluster.admin("CREATE EXTENSION postgis", db=name)
    cluster.admin("CREATE TABLE shops (id int)", db=name)
    with pytest.raises(twin_db.ConfigurationError, match="TWIN_DATABASE_URL is not set"):
        twin_db.runtime_engine({"DATABASE_URL": cluster.url(name)})
    with pytest.raises(twin_db.NotReady, match="no twin identity marker"):
        twin_db.runtime_engine({"TWIN_DATABASE_URL": cluster.url(name)})
    cluster.admin(f"DROP DATABASE {name} WITH (FORCE)")


def test_production_refuses_unverified_tls_to_a_remote_host():
    from PE.twin import db as twin_db
    env = {"TWIN_ENV": "production", "TWIN_DATABASE_URL": "postgresql+psycopg2://twin_worker@db.example.internal/twin"}
    with pytest.raises(twin_db.ConfigurationError, match="verify-full"):
        twin_db.runtime_engine(env)
    env["TWIN_DATABASE_SSLMODE"] = "require"
    with pytest.raises(twin_db.ConfigurationError, match="verify-full"):
        twin_db.runtime_engine(env)


def test_connection_failure_is_bounded_and_reported():
    """An unreachable server fails within the connect timeout instead of hanging; the error names no
    credential."""
    import time

    from PE.twin import db as twin_db
    from .conftest import free_port
    url = f"postgresql+psycopg2://twin_worker:not-a-real-secret@127.0.0.1:{free_port()}/twin"
    t0 = time.monotonic()
    with pytest.raises(OperationalError) as exc:
        twin_db.runtime_engine({"TWIN_DATABASE_URL": url, "TWIN_CONNECT_TIMEOUT_S": "2"})
    assert time.monotonic() - t0 < 10
    assert "not-a-real-secret" not in str(exc.value)


def test_runtime_sessions_carry_server_side_time_limits(twin, cluster):
    from PE.twin import db as twin_db
    eng = twin_db.runtime_engine({"TWIN_DATABASE_URL": twin.url("twin_worker"), "TWIN_STATEMENT_TIMEOUT_MS": "1500"})
    with eng.connect() as c:
        assert c.execute(text("SHOW statement_timeout")).scalar() == "1500ms"
        assert c.execute(text("SHOW lock_timeout")).scalar() == "5s"
        assert c.execute(text("SHOW idle_in_transaction_session_timeout")).scalar() == "1min"
        with pytest.raises(OperationalError, match="statement timeout"):
            c.execute(text("SELECT pg_sleep(3)"))
    eng.dispose()


def test_isolation_from_other_service_databases(cluster, twin):
    """The twin roles cannot even connect to a provisioned Weespas database, nor its roles to the twin;
    no cross-database access path (dblink / postgres_fdw) exists or can be created by a runtime role."""
    name = "weespas_iso"
    provision(cluster, name, P.WEESPAS)
    try:
        for role in (*twin.model.runtime, twin.model.migrator, twin.model.backup):
            eng = create_engine(cluster.url(name, role), poolclass=NullPool)
            with pytest.raises(OperationalError, match="permission denied for database"):
                with eng.connect():
                    pass
            eng.dispose()
        for role in (*P.WEESPAS.runtime, P.WEESPAS.migrator, P.WEESPAS.backup):
            eng = create_engine(twin.url(role), poolclass=NullPool)
            with pytest.raises(OperationalError, match="permission denied for database"):
                with eng.connect():
                    pass
            eng.dispose()
        with twin.worker().connect() as c:
            assert c.execute(text("SELECT count(*) FROM pg_extension WHERE extname IN ('dblink','postgres_fdw')")).scalar() == 0
            with pytest.raises(ProgrammingError, match="permission denied"):
                c.execute(text("CREATE EXTENSION dblink"))
    finally:
        cluster.admin(f'DROP DATABASE "{name}" WITH (FORCE)')
