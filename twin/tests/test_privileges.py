"""B. database privilege and security verification: what each twin credential can and cannot do,
read from the server's own refusals (not from configuration)."""
from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, ProgrammingError

from PE.ops.db import privileges as P

from .helpers import insert_observations, points, simulated_provenance


def _refused(engine, sql: str, match: str):
    with engine.connect() as c:
        with pytest.raises(DBAPIError, match=match):
            c.execute(text(sql))
            c.commit()


@pytest.fixture
def seeded(twin):
    with twin.worker().begin() as c:
        prov = simulated_provenance(c)
        insert_observations(c, prov, points(10))
    return twin


ADMIN_STATEMENTS = [
    "CREATE TABLE evil (x int)",
    "CREATE TEMP TABLE evil (x int)",
    "CREATE SCHEMA evil",
    "ALTER TABLE observation ADD COLUMN x int",
    "ALTER TABLE observation DISABLE TRIGGER trg_observation_append_only",
    "DROP TABLE observation",
    "TRUNCATE observation",
    "CREATE INDEX evil ON observation (quantity)",
    "CREATE FUNCTION evil() RETURNS int LANGUAGE sql AS 'SELECT 1'",
    "CREATE EXTENSION dblink",
    "SET ROLE twin_owner",
    "ALTER ROLE twin_worker CREATEROLE",
    "CREATE ROLE evil LOGIN",
    "UPDATE twin_schema_migrations SET sha256 = repeat('a', 64)",
    "INSERT INTO twin_schema_migrations VALUES (99, 'evil', repeat('a', 64), now(), 'x', 0)",
    "INSERT INTO data_source VALUES ('evil.source', 'n', 'satellite_derived', 'p', 'c', 'l', true, 'u', '')",
    "UPDATE data_source SET licence_verified = true",
    "DELETE FROM twin_database_identity",
]


@pytest.mark.parametrize("role", ["twin_worker", "twin_api"])
@pytest.mark.parametrize("sql", ADMIN_STATEMENTS)
def test_runtime_roles_cannot_administer_or_change_the_schema(seeded, role, sql):
    _refused(seeded.engine(role), sql, "permission denied|must be owner|must be superuser|"
                                       "not allowed|only superuser|insufficient privilege")


@pytest.mark.parametrize("role", ["twin_worker", "twin_api"])
def test_runtime_roles_cannot_grant_access_onwards(seeded, cluster, role):
    """PostgreSQL answers a GRANT without grant option with a WARNING and grants nothing: the effective
    privilege afterwards is what matters."""
    with seeded.engine(role).connect() as c:
        c.execute(text("GRANT SELECT ON observation TO PUBLIC"))
        c.commit()
    with seeded.superuser().connect() as c:
        assert c.execute(text("SELECT has_table_privilege('public', 'observation', 'SELECT')")).scalar() is False
        assert c.execute(text("SELECT has_table_privilege('twin_migrator', 'observation', 'SELECT')")).scalar() is False


@pytest.mark.parametrize("sql", [
    "UPDATE observation SET origin_class = 'satellite_derived'",
    "UPDATE observation SET value = 0",
    "DELETE FROM observation",
    "UPDATE provenance SET origin_class = 'satellite_derived'",
    "DELETE FROM provenance",
    "UPDATE dataset_generation SET manifest_sha256 = repeat('f', 64)",
    "DELETE FROM simulation_run",
    "DELETE FROM processing_run",
])
def test_worker_cannot_rewrite_or_delete_evidence(seeded, sql):
    _refused(seeded.worker(), sql, "permission denied")


def test_api_role_is_read_only(seeded):
    with seeded.api().connect() as c:
        assert c.execute(text("SELECT count(*) FROM observation")).scalar() == 10
    for sql in ("INSERT INTO admin_unit (code, level, name) VALUES ('x', 'country', 'x')",
                "UPDATE active_publication SET scope = 'x'", "DELETE FROM asset"):
        _refused(seeded.api(), sql, "permission denied")


def test_guards_bind_even_the_owner_role(seeded):
    """The append-only and identity guards are triggers: they bind every role except a superuser —
    the migration credential included (it can only change them by a reviewed migration)."""
    eng = seeded.migration_engine()
    for sql, msg in (("UPDATE observation SET value = 1", "append-only"),
                     ("DELETE FROM provenance", "append-only"),
                     ("TRUNCATE twin_schema_migrations", "append-only"),
                     ("UPDATE twin_database_identity SET purpose = 'x'", "append-only")):
        with eng.connect() as c, pytest.raises(DBAPIError, match=msg) as exc:
            c.execute(text(sql))
        assert exc.value.orig.pgcode == "23001"           # restrict_violation, raised by the guard
    eng.dispose()


def test_identity_rows_are_never_deleted_and_only_closed(twin):
    with twin.worker().begin() as c:
        prov = simulated_provenance(c)
        uid = c.execute(text("INSERT INTO asset (wsp_id, kind, origin_class) VALUES "
                             "('wsp:building:01ARZ3NDEKTSV4RRFFQ69G5FAV', 'building', 'simulated') RETURNING asset_uid")).scalar()
        c.execute(text("INSERT INTO asset_geometry_version (asset_uid, version, geom, provenance_uid) VALUES "
                       "(:a, 1, ST_GeomFromText('POINT(36.8 -1.29)', 4326), CAST(:p AS uuid))"), {"a": uid, "p": prov})
    with twin.worker().begin() as c:          # allowed: status change; closing a validity interval once
        c.execute(text("UPDATE asset SET status = 'demolished', valid_to = '2026-01-01' WHERE asset_uid = :a"), {"a": uid})
        c.execute(text("UPDATE asset_geometry_version SET valid_to = now(), superseded_at = now() WHERE asset_uid = :a"), {"a": uid})
    for sql, msg in (("DELETE FROM asset WHERE asset_uid = :a", "never deleted"),
                     ("UPDATE asset SET wsp_id = 'wsp:building:01ARZ3NDEKTSV4RRFFQ69G5FAW' WHERE asset_uid = :a", "only"),
                     ("UPDATE asset_geometry_version SET valid_to = now() + interval '1 day' WHERE asset_uid = :a", "already set"),
                     ("UPDATE asset_geometry_version SET geom = ST_GeomFromText('POINT(0 0)', 4326) WHERE asset_uid = :a", "only")):
        with twin.worker().connect() as c, pytest.raises(DBAPIError, match=msg):
            c.execute(text(sql), {"a": uid})


def test_runtime_and_backup_self_checks_are_clean(seeded):
    for role in ("twin_worker", "twin_api"):
        with seeded.engine(role).connect() as c:
            assert P.runtime_self_check(c, append_only=seeded.model.append_only, guards=seeded.model.guards,
                                        migration_only=seeded.model.migration_only) == []
    with seeded.engine("twin_backup").connect() as c:
        assert P.backup_self_check(c) == []
        assert c.execute(text("SELECT count(*) FROM observation")).scalar() == 10   # can read everything
    _refused(seeded.engine("twin_backup"), "INSERT INTO admin_unit (code, level, name) VALUES ('x','country','x')",
             "permission denied")


def test_migrator_without_set_role_holds_nothing(seeded):
    """NOINHERIT: the migration login has no privilege of its own until SET ROLE twin_owner."""
    with seeded.engine("twin_migrator").connect() as c:
        assert c.execute(text("SELECT has_schema_privilege('public', 'USAGE')")).scalar() is False
        assert c.execute(text("SELECT has_database_privilege(current_database(), 'CREATE')")).scalar() is False
        with pytest.raises(ProgrammingError, match="permission denied|does not exist"):
            c.execute(text("SELECT count(*) FROM public.observation"))


def test_audit_detects_drift_and_grant_repairs_it(seeded, cluster):
    cluster.admin("GRANT TRUNCATE, UPDATE ON observation TO twin_worker", db=seeded.name)
    cluster.admin("ALTER TABLE provenance DISABLE TRIGGER trg_provenance_append_only", db=seeded.name)
    with seeded.superuser().connect() as c:
        found = P.audit(c, seeded.model)
    assert any("twin_worker has TRUNCATE, UPDATE on observation" in f for f in found)
    assert any("trg_provenance_append_only on provenance is DISABLED" in f for f in found)
    with seeded.superuser().begin() as c:
        P.provision(c, seeded.model, log=lambda *_: None)    # re-enables guards, re-applies grants
        assert P.audit(c, seeded.model) == []


def test_no_credential_is_stored_in_clear_text(twin, cluster):
    eng = twin.superuser()
    with eng.begin() as c:
        P.provision(c, twin.model, passwords={"twin_worker": "a-test-only-password-123"}, log=lambda *_: None)
        stored = c.execute(text("SELECT rolpassword FROM pg_authid WHERE rolname = 'twin_worker'")).scalar()
    assert stored.startswith("SCRAM-SHA-256$") and "a-test-only-password-123" not in stored


def test_integrity_errors_do_not_leak_values_of_other_rows(seeded):
    """A unique violation names the conflicting key of the INSERTED row only (PostgreSQL behaviour) —
    recorded here so a future change to error handling is noticed."""
    with seeded.worker().connect() as c:
        prov = c.execute(text("SELECT provenance_uid::text FROM provenance LIMIT 1")).scalar()
        import psycopg2.errors
        with pytest.raises(psycopg2.errors.UniqueViolation, match="observation_provenance_uid_source_record_key_key"):
            insert_observations(c, prov, points(1))


def test_batched_readiness_checks_still_catch_every_guard_and_index_defect(twin, cluster):
    """The readiness gate reads guards and spatial indexes in one catalog query each (M3 final remediation): every
    defect class must still be reported for the new M3 tables, and the runtime role must still be refused."""
    from PE.twin import schema_check
    with twin.worker().connect() as c:
        assert schema_check.ready(c, twin.model) == []
    cluster.admin("ALTER TABLE hydro_river DISABLE TRIGGER trg_hydro_river_append_only", db=twin.name)
    cluster.admin("DROP TRIGGER trg_raster_asset_append_only ON raster_asset", db=twin.name)
    cluster.admin("DROP TRIGGER trg_hydro_catchment_river_status_append_only ON hydro_catchment_river_status", db=twin.name)
    cluster.admin("""CREATE TRIGGER trg_hydro_catchment_river_status_append_only BEFORE UPDATE OR DELETE OR TRUNCATE
                     ON hydro_catchment_river_status FOR EACH STATEMENT EXECUTE FUNCTION twin_meta_append_only()""", db=twin.name)
    cluster.admin("DROP INDEX ix_hydro_river_geom", db=twin.name)
    with twin.worker().connect() as c:
        found = schema_check.ready(c, twin.model)
    joined = "\n".join(found)
    assert "trg_hydro_river_append_only on hydro_river is DISABLED" in joined
    assert "trg_raster_asset_append_only on raster_asset is MISSING" in joined
    assert "on hydro_catchment_river_status calls twin_meta_append_only, expected twin_append_only" in joined
    assert "spatial index ix_hydro_river_geom on hydro_river is missing" in joined
    with twin.superuser().connect() as c:
        audit = P.audit(c, twin.model)
    assert any("trg_hydro_river_append_only" in f for f in audit) and any("trg_raster_asset_append_only" in f for f in audit)
