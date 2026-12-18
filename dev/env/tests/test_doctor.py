"""`dev/env/doctor.sh`: read-only, honest about what it could not inspect, and every finding carries its fix."""
from __future__ import annotations

import json

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

from PE.dev.env import probe

from .stack import show


def test_the_probe_connection_cannot_write_even_as_a_superuser(cluster):
    c = cluster
    eng = create_engine(c.url("pe", "postgres"), poolclass=NullPool, connect_args={"options": probe.READ_ONLY})
    with eng.connect() as conn:
        assert conn.execute(text("SHOW transaction_read_only")).scalar() == "on"
        for stmt in ("CREATE TABLE t (i int)", "CREATE ROLE x", "COMMENT ON DATABASE postgres IS 'x'"):
            with pytest.raises(SQLAlchemyError, match="read-only transaction"):
                conn.execute(text(stmt))
            conn.rollback()
    eng.dispose()


def test_an_empty_cluster_is_not_inspected_not_ready_and_nothing_is_created(cluster):
    c = cluster
    c.write_env(admin=False, migration=False)
    r = c.tool("doctor")
    assert r.returncode == 1, show(r)
    assert r.stdout.count("VERDICT     NOT INSPECTED") == 3 and "RESULT: NOT READY" in r.stdout
    assert "NOT KNOWN   schema version" in r.stdout
    assert "upgrade.sh" in r.stdout                                       # the fix
    assert c.databases() == ["postgres"] and c.roles() == ["pe"]


def test_no_configuration_at_all_uses_the_conventional_names_on_the_given_server(ready):
    c = ready
    c.env_file.unlink()
    r = c.tool("doctor", "--server", f"127.0.0.1:{c.port}")
    assert r.returncode == 0, show(r)
    assert "(ABSENT" in r.stdout and "default (PE_COMMERCE_DATABASE_URL is not set)" in r.stdout


def test_a_database_behind_this_release_lists_what_is_missing_and_the_command(cluster, tmp_path):
    c = cluster
    c.write_env(extra=c.keys())
    for db in ("twin", "commerce"):
        c.createdb(db)
        c.provision(db, db)
    # twin stopped one migration short of this release; commerce provisioned but never installed; weespas absent
    from PE.twin import migrate as M
    latest = M.latest_version()
    r = c.run("twin", ["-m", "PE.twin.migrate", "apply", "--database", "twin", "--target", str(latest - 1)],
              {"TWIN_MIGRATION_DATABASE_URL": c.url("twin_migrator", "twin")})
    assert r.returncode in (0, 1), show(r)
    before = c.fingerprint()
    out = tmp_path / "doctor.json"
    r = c.tool("doctor", "--json", str(out))
    assert r.returncode == 1, show(r)
    s = r.stdout
    assert f"schema      {latest - 1:04d} — this release: {latest:04d} — BEHIND; pending: {latest:04d}_" in s
    assert "python -m PE.twin.migrate apply --database twin" in s
    assert "the schema is not installed (the database holds no table)" in s and "EMPTY" in s
    assert "python -m PE.commerce.scripts.db_migrate apply" in s
    assert "database 'weespas' does not exist on this cluster" in s
    assert "VERDICT     NOT INSPECTED" in s and "RESULT: NOT READY" in s
    assert "WHAT TO RUN" in s and "  1. " in s and "dev/env/upgrade.sh" in s
    data = json.loads(out.read_text())
    assert data["exit"] == 1 and data["probes"]["twin"]["schema"]["state"] == "behind"
    assert data["probes"]["twin"]["identity"]["read_only_transaction"] == "on"
    assert c.fingerprint() == before                                      # the doctor changed nothing
    # … and the one command fixes all of it
    r = c.tool("upgrade")
    assert r.returncode == 0 and "RESULT: READY" in r.stdout, show(r)


def test_missing_assertion_keys_are_findings_with_the_register_command(cluster):
    c = cluster
    c.write_env()                                                         # no development keys configured
    r = c.tool("upgrade")
    assert r.returncode == 1, show(r)                                     # done — with findings
    assert "FAILED" not in r.stdout
    s = r.stdout
    assert "no issuer key in force for purpose tenant presented by commerce_app (profile commerce-tenant)" in s
    assert "assertion-key-register --service commerce --database commerce --profile commerce-tenant" in s
    assert "none registered" in s
    c.write_env(extra=c.keys())
    r = c.tool("upgrade")
    assert r.returncode == 0 and "RESULT: READY" in r.stdout, show(r)
    assert "test-authority-1 [weespas-authority: tenant → commerce_app; in force]" in r.stdout


def test_a_runtime_credential_with_too_much_privilege_is_a_finding(ready):
    """Pointing a service at the superuser (the old single-role habit) is reported, not accepted as 'ready'."""
    c = ready
    c.env_file.write_text(c.env_file.read_text().replace("//twin_api@", "//pe@"))
    r = c.tool("doctor")
    assert r.returncode == 1, show(r)
    assert "as pe (SUPERUSER)" in r.stdout and "VERDICT     NOT READY" in r.stdout
    assert "pe has SUPERUSER" in r.stdout, show(r)
