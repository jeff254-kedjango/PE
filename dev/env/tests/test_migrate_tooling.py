"""The migration commands run the way a developer naturally runs them (dev/env/README.md §"what went wrong"): each
used to end in a raw driver error (evidence: failure-matrix-BEFORE-fixes-f224fb2.log); each now either WORKS (the
migrator without the *_SET_ROLE variable, in development) or is REFUSED before any change, naming the credential in
use, the one needed, the variable and the command — exit 2, never a traceback, never a half-applied schema."""
from __future__ import annotations

import pytest

from . import stack
from .stack import show

W = str(stack.REPO / "weespas")
CM = ["-m", "PE.commerce.scripts.db_migrate"]
WM = ["-m", "PE.weespas.scripts.db_migrate"]
TM = ["-m", "PE.twin.migrate"]


@pytest.fixture
def provisioned(cluster):
    c = cluster
    for db in ("twin", "commerce", "weespas"):
        c.createdb(db)
        c.provision(db, db)
    return c


def _wenv(c, **extra):
    return {"SECRET_KEY": "t" * 64, "APP_ENV": "development", "DATABASE_URL": c.url("weespas_app", "weespas"), **extra}


def _refused(r, *needles):
    assert r.returncode == 2, show(r)
    assert "Traceback" not in r.stderr, show(r)
    for n in needles:
        assert n in r.stderr, f"missing {n!r}\n{show(r)}"


def _tables(c, db):
    return c.scalar(db, "SELECT count(*) FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'spatial_ref_sys'")


# ---- commerce ---------------------------------------------------------------------------------------------------------

def test_commerce_runtime_credential_is_refused_with_the_migration_variable(provisioned):
    c = provisioned
    r = c.run("commerce", [*CM, "apply"], {"DATABASE_URL": c.url("commerce_app", "commerce")})
    _refused(r, "connected as commerce_app (a RUNTIME credential)", "schema public is owned by commerce_owner",
             f"COMMERCE_MIGRATION_DATABASE_URL=postgresql+psycopg2://commerce_migrator@127.0.0.1:{c.port}/commerce",
             "Nothing was changed", "dev/env/upgrade.sh")
    assert _tables(c, "commerce") == 0


def test_commerce_migrator_without_set_role_now_acts_as_the_owner_in_development(provisioned):
    c = provisioned
    r = c.run("commerce", [*CM, "apply"], {"DATABASE_URL": c.url("commerce_app", "commerce"),
                                           "COMMERCE_MIGRATION_DATABASE_URL": c.url("commerce_migrator", "commerce")})
    assert r.returncode == 0, show(r)
    assert "acting as commerce_owner (SET ROLE) — COMMERCE_MIGRATION_SET_ROLE was not set" in r.stdout
    assert "apply: OK" in r.stdout and "privilege audit skipped" not in r.stdout        # the audit ran, and is clean
    owners = {x[0] for x in c.sql("commerce", "SELECT DISTINCT tableowner FROM pg_tables WHERE schemaname = 'public' "
                                              "AND tablename <> 'spatial_ref_sys'")}
    assert owners == {"commerce_owner"}
    # and the runtime credential's status still works, read-only
    r = c.run("commerce", [*CM, "status"], {"DATABASE_URL": c.url("commerce_app", "commerce")})
    assert r.returncode == 0 and "status: OK" in r.stdout, show(r)


def test_commerce_runtime_credential_in_the_migration_variable_is_refused(provisioned):
    c = provisioned
    r = c.run("commerce", [*CM, "apply"], {"DATABASE_URL": c.url("commerce_app", "commerce"),
                                           "COMMERCE_MIGRATION_DATABASE_URL": c.url("commerce_app", "commerce"),
                                           "COMMERCE_MIGRATION_SET_ROLE": "commerce_owner"})
    _refused(r, "connected as commerce_app (a RUNTIME credential); it may not act as the owner role commerce_owner",
             "commerce_migrator@")


def test_commerce_unprovisioned_database_and_missing_verifier_name_the_provision_command(provisioned):
    c = provisioned
    c.createdb("bare")
    env = {"DATABASE_URL": c.url("commerce_app", "bare"), "COMMERCE_MIGRATION_SET_ROLE": "commerce_owner",
           "COMMERCE_MIGRATION_DATABASE_URL": c.url("commerce_migrator", "bare")}
    _refused(c.run("commerce", [*CM, "apply"], env), "schema public of database bare is owned by pe",
             "python -m PE.ops.db provision --service commerce --database bare")
    c.sql("commerce", "DROP SCHEMA pe_auth CASCADE")
    env = {"DATABASE_URL": c.url("commerce_app", "commerce"),
           "COMMERCE_MIGRATION_DATABASE_URL": c.url("commerce_migrator", "commerce")}
    _refused(c.run("commerce", [*CM, "apply"], env), "the database assertion verifier (schema pe_auth) is not installed",
             "python -m PE.ops.db provision --service commerce --database commerce")
    assert _tables(c, "commerce") == 0


def test_commerce_role_added_by_this_release_but_not_provisioned_is_refused_before_any_change(provisioned):
    c = provisioned
    c.sql("commerce", "DROP OWNED BY commerce_weesstock")
    c.sql("postgres", "DROP ROLE commerce_weesstock")
    r = c.run("commerce", [*CM, "apply"], {"DATABASE_URL": c.url("commerce_app", "commerce"),
                                           "COMMERCE_MIGRATION_DATABASE_URL": c.url("commerce_migrator", "commerce")})
    _refused(r, "role(s) commerce_weesstock of this release's commerce role model do not exist",
             "python -m PE.ops.db provision --service commerce --database commerce")
    assert "schema installed" not in r.stdout and _tables(c, "commerce") == 0   # before f224fb2+: half applied


def test_commerce_missing_postgis_is_refused_not_a_traceback(provisioned):
    c = provisioned
    c.createdb("nogis")
    # provisioned ownership without the extensions (a superuser who created the roles by hand)
    c.sql("nogis", "ALTER SCHEMA public OWNER TO commerce_owner")
    r = c.run("commerce", [*CM, "apply"], {"DATABASE_URL": c.url("commerce_app", "nogis"),
                                           "COMMERCE_MIGRATION_DATABASE_URL": c.url("commerce_migrator", "nogis")})
    _refused(r, "extension(s) postgis, pg_trgm are not installed in database nogis", "provision --service commerce")


def test_commerce_unreachable_server_says_how_to_start_it(provisioned):
    c = provisioned
    dead = stack.free_port()
    r = c.run("commerce", [*CM, "apply"], {
        "DATABASE_URL": f"postgresql+psycopg2://commerce_app@127.0.0.1:{dead}/commerce",
        "COMMERCE_MIGRATION_DATABASE_URL": f"postgresql+psycopg2://commerce_migrator@127.0.0.1:{dead}/commerce"})
    _refused(r, f"no PostgreSQL server answered at 127.0.0.1:{dead}", "pg_lsclusters")


def test_commerce_production_still_requires_the_migration_credential(provisioned):
    c = provisioned
    r = c.run("commerce", [*CM, "apply"], {"COMMERCE_ENV": "production",
                                           "DATABASE_URL": c.url("commerce_app", "commerce")})
    assert r.returncode == 2 and "COMMERCE_MIGRATION_DATABASE_URL is not set" in r.stderr, show(r)


# ---- twin -------------------------------------------------------------------------------------------------------------

def test_twin_runtime_credential_and_unprovisioned_database_are_refused_with_the_fix(provisioned):
    c = provisioned
    r = c.run("twin", [*TM, "apply", "--database", "twin"], {"TWIN_MIGRATION_DATABASE_URL": c.url("twin_api", "twin")})
    _refused(r, "connected as twin_api (a RUNTIME credential); it may not act as the owner role twin_owner",
             f"TWIN_MIGRATION_DATABASE_URL=postgresql+psycopg2://twin_migrator@127.0.0.1:{c.port}/twin")
    c.createdb("bare")
    r = c.run("twin", [*TM, "apply", "--database", "bare"], {"TWIN_MIGRATION_DATABASE_URL": c.url("twin_migrator", "bare")})
    _refused(r, "schema public of database bare is owned by pe", "provision --service twin --database bare")
    r = c.run("twin", [*TM, "apply", "--database", "twin"], {})
    _refused(r, "TWIN_MIGRATION_DATABASE_URL must hold the twin MIGRATION credential",
             "TWIN_MIGRATION_DATABASE_URL=postgresql+psycopg2://twin_migrator@HOST:PORT/twin")
    assert _tables(c, "twin") == 0
    r = c.run("twin", [*TM, "apply", "--database", "twin"], {"TWIN_MIGRATION_DATABASE_URL": c.url("twin_migrator", "twin")})
    assert r.returncode == 0 and "apply twin: OK" in r.stdout, show(r)


def test_twin_lock_held_by_another_session_fails_fast_and_says_who_to_look_for(provisioned):
    c = provisioned
    env = {"TWIN_MIGRATION_DATABASE_URL": c.url("twin_migrator", "twin")}
    from PE.twin import migrate as M
    r = c.run("twin", [*TM, "apply", "--database", "twin", "--target", str(M.latest_version() - 1)], env)
    assert r.returncode in (0, 1), show(r)
    from sqlalchemy import create_engine, text
    eng = create_engine(c.url("pe", "twin"))
    with eng.connect() as held:                                           # a running service's open transaction
        held.execute(text("LOCK TABLE asset, attribute_assertion, twin_schema_migrations IN ACCESS EXCLUSIVE MODE"))
        r = c.run("twin", [*TM, "apply", "--database", "twin"], env, timeout=120)
        held.rollback()
    eng.dispose()
    _refused(r, "another session holds a lock this schema change needs", "pg_stat_activity")
    r = c.run("twin", [*TM, "apply", "--database", "twin"], env)
    assert r.returncode == 0 and "apply twin: OK" in r.stdout, show(r)   # nothing was half applied


# ---- weespas ----------------------------------------------------------------------------------------------------------

def test_weespas_runtime_credential_is_refused_and_the_migrator_alone_is_enough(provisioned):
    c = provisioned
    r = c.run("weespas", [*WM, "install"], _wenv(c), cwd=W)
    _refused(r, "connected as weespas_app (a RUNTIME credential)", "schema public is owned by weespas_owner",
             f"ALEMBIC_DATABASE_URL=postgresql+psycopg2://weespas_migrator@127.0.0.1:{c.port}/weespas")
    assert _tables(c, "weespas") == 0
    r = c.run("weespas", [*WM, "install"], _wenv(c, ALEMBIC_DATABASE_URL=c.url("weespas_migrator", "weespas")), cwd=W)
    assert r.returncode == 0, show(r)
    assert "acting as weespas_owner (SET ROLE) — ALEMBIC_SET_ROLE was not set" in r.stdout and "install: OK" in r.stdout
    r = c.run("weespas", [*WM, "upgrade"], _wenv(c, ALEMBIC_DATABASE_URL=c.url("weespas_migrator", "weespas")), cwd=W)
    assert r.returncode == 0 and "upgrade: OK" in r.stdout, show(r)
    r = c.run("weespas", [*WM, "status"], _wenv(c), cwd=W)                # the runtime credential may still ask
    assert r.returncode == 0 and "status: OK" in r.stdout, show(r)


def test_weespas_install_refuses_a_database_that_already_holds_tables(provisioned):
    """Before: create_all added the MISSING tables only and stamped head — a schema that claims migrations it never
    ran. Now: refused, pointing at adopt-legacy; nothing changed."""
    c = provisioned
    c.sql("weespas", "SET ROLE weespas_owner", "CREATE TABLE users (id serial PRIMARY KEY, phone text)")
    r = c.run("weespas", [*WM, "install"], _wenv(c, ALEMBIC_DATABASE_URL=c.url("weespas_migrator", "weespas")), cwd=W)
    _refused(r, "`install` is for an EMPTY database, but this one already holds 1 table(s) (users)", "adopt-legacy")
    assert _tables(c, "weespas") == 1
    assert c.scalar("weespas", "SELECT to_regclass('public.alembic_version')") is None


def test_weespas_alembic_by_hand_on_an_empty_database_says_what_to_run_instead(provisioned):
    c = provisioned
    env = _wenv(c, ALEMBIC_DATABASE_URL=c.url("weespas_migrator", "weespas"), ALEMBIC_SET_ROLE="weespas_owner")
    r = c.run("weespas", ["-m", "alembic", "upgrade", "head"], env, cwd=W)
    assert r.returncode != 0 and "Traceback" not in r.stderr, show(r)
    assert "the Alembic chain cannot install it" in r.stderr
    assert "python -m PE.weespas.scripts.db_migrate install" in r.stderr
    assert _tables(c, "weespas") == 0


def test_weespas_upgrade_on_an_empty_database_and_unprovisioned_database(provisioned):
    c = provisioned
    env = _wenv(c, ALEMBIC_DATABASE_URL=c.url("weespas_migrator", "weespas"))
    _refused(c.run("weespas", [*WM, "upgrade"], env, cwd=W), "not under Alembic", "`install`")
    c.createdb("bare")
    env = _wenv(c, ALEMBIC_DATABASE_URL=c.url("weespas_migrator", "bare"), ALEMBIC_SET_ROLE="weespas_owner")
    _refused(c.run("weespas", [*WM, "install"], env, cwd=W), "schema public of database bare is owned by pe",
             "provision --service weespas --database bare")


# ---- ops.db ----------------------------------------------------------------------------------------------------------

def test_provision_explains_a_missing_url_a_non_superuser_and_a_missing_database(provisioned):
    c = provisioned
    argv = ["-m", "PE.ops.db", "provision", "--service", "commerce", "--database", "commerce"]
    r = c.run("commerce", argv, {})
    _refused(r, "PE_DB_ADMIN_URL must hold", "a SUPERUSER of the cluster")
    r = c.run("commerce", argv, {"PE_DB_ADMIN_URL": c.url("commerce_migrator", "commerce")})
    _refused(r, "provisioning needs a superuser connection")
    r = c.run("commerce", [*argv[:-1], "nosuch"], {"PE_DB_ADMIN_URL": c.url("pe", "nosuch")})
    _refused(r, 'database "nosuch" does not exist', "createdb")
