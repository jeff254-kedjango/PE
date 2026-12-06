"""Provisioning safety on real PostgreSQL (work package A of
docs/production-readiness/DATABASE_REMEDIATION_REPORT.md; ops/db/privileges.py, ops/db/__main__.py).

  * `--legacy-role postgres` — a SUPERUSER, which owns every object of the observed development
    databases — is refused BEFORE any statement that changes anything: no role is created, no
    ownership moves, no grant is issued (statement capture proves it; the catalog snapshot is
    unchanged). So are the other unsafe kinds: administrative attributes, a path to a superuser by
    SET ROLE, cluster-wide data roles, the provisioning role itself, reserved and unknown names;
  * privileged commands require `--database NAME` and refuse a connection that reached another
    database, a system database or another cluster — again before any change;
  * the role model, provisioned: exactly 6 Weespas and 4 Commerce roles with the required
    attributes, memberships, ownership and SET ROLE reachability;
  * audit() detects each kind of drift the production policy forbids (PUBLIC CONNECT / TEMPORARY /
    USAGE, INHERIT, an unexpected member of a model role, default privileges to PUBLIC or with extra
    rights, a guard trigger re-created on fewer events, a missing extension) and provisioning repairs
    what is repairable.
"""
from __future__ import annotations

import os
import subprocess
import sys
import uuid

import pytest
from sqlalchemy import create_engine, event, text

from PE.ops.db import privileges as P

from .test_migration_upgrade import _import_root

SUPERUSER = "pgtest"


def _snapshot(url: str) -> dict:
    eng = create_engine(url)
    with eng.connect() as c:
        snap = {
            "roles": sorted(r[0] for r in c.execute(text("SELECT rolname FROM pg_roles WHERE rolname !~ '^pg_'"))),
            "memberships": sorted(map(tuple, c.execute(text(
                "SELECT g.rolname, u.rolname FROM pg_auth_members m JOIN pg_roles g ON g.oid = m.roleid "
                "JOIN pg_roles u ON u.oid = m.member")))),
            "db": tuple(c.execute(text("SELECT pg_get_userbyid(datdba), datacl::text FROM pg_database "
                                       "WHERE datname = current_database()")).one()),
            "schema": tuple(c.execute(text("SELECT pg_get_userbyid(nspowner), nspacl::text FROM pg_namespace "
                                           "WHERE nspname = 'public'")).one()),
            "relations": sorted(map(tuple, c.execute(text(
                "SELECT c.relname, pg_get_userbyid(c.relowner), coalesce(c.relacl::text, '') FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public'")))),
            "default_acl": sorted(r[0] for r in c.execute(text("SELECT defaclacl::text FROM pg_default_acl"))),
        }
    eng.dispose()
    return snap


@pytest.fixture
def legacy_postgres_db(pg_cluster):
    """A database shaped like the observed ones: everything owned by a SUPERUSER named `postgres`,
    PUBLIC still holding its default CONNECT / TEMPORARY (the cluster's bootstrap superuser here is
    `pgtest`, so `postgres` is an ordinary superuser role, as on the inspected server)."""
    name = "lp_" + uuid.uuid4().hex[:8]
    pg_cluster.admin("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'postgres') "
                     "THEN CREATE ROLE postgres SUPERUSER LOGIN; END IF; END $$")
    pg_cluster.admin(f"CREATE DATABASE {name} OWNER postgres")
    eng = create_engine(pg_cluster.url(name))
    with eng.begin() as c:
        c.execute(text("SET ROLE postgres"))
        c.execute(text("CREATE TABLE properties (id varchar PRIMARY KEY, title varchar(255) NOT NULL)"))
        c.execute(text("CREATE TABLE users (id varchar PRIMARY KEY, email varchar(255) NOT NULL)"))
        c.execute(text("INSERT INTO properties VALUES ('p1', 'synthetic'), ('p2', 'synthetic')"))
        c.execute(text("INSERT INTO users VALUES ('u1', 'u1@example.invalid')"))
    eng.dispose()
    yield name, pg_cluster.url(name)
    pg_cluster.admin(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


def _cli(*args, url: str, **extra) -> subprocess.CompletedProcess:
    env = {**os.environ, "PYTHONPATH": _import_root(), "PE_DB_ADMIN_URL": url, **extra}
    return subprocess.run([sys.executable, "-m", "PE.ops.db", *args], env=env, capture_output=True,
                          text=True, timeout=300)


_CHANGING = ("CREATE", "ALTER", "GRANT", "REVOKE", "DROP", "COMMENT", "SECURITY", "REASSIGN")


def test_provision_with_legacy_role_postgres_is_refused_before_any_change(legacy_postgres_db):
    name, url = legacy_postgres_db
    model = P.WEESPAS.with_prefix("lp" + uuid.uuid4().hex[:4] + "_")
    before = _snapshot(url)
    eng = create_engine(url)
    executed: list[str] = []
    event.listen(eng, "before_cursor_execute",
                 lambda conn, cur, stmt, *a: executed.append(stmt.strip().split(None, 1)[0].upper()))
    with pytest.raises(P.UnsafeLegacyRole) as exc:
        with eng.begin() as c:
            P.provision(c, model, legacy_roles=["postgres"], log=lambda *_: None)
    eng.dispose()
    msg = str(exc.value)
    assert "postgres has SUPERUSER" in msg and "nothing was changed" in msg
    # Not one statement that changes anything was even sent (not merely rolled back).
    assert not [s for s in executed if s in _CHANGING], executed
    assert _snapshot(url) == before
    # The same through the operator CLI: exit 2, the reason, nothing changed.
    r = _cli("provision", "--service", "weespas", "--prefix", model.owner[:-len("weespas_owner")],
             "--legacy-role", "postgres", "--database", name, url=url)
    assert r.returncode == 2 and "refused" in r.stderr and "postgres has SUPERUSER" in r.stderr, r.stderr
    assert _snapshot(url) == before
    # retire-legacy of a superuser would claim success while it keeps every privilege: refused too.
    r = _cli("retire-legacy", "--service", "weespas", "--legacy-role", "postgres", "--database", name, url=url)
    assert r.returncode == 2 and "SUPERUSER" in r.stderr
    assert _snapshot(url) == before
    # Without the unsafe legacy role, provisioning the same database succeeds and re-owns everything.
    r = _cli("provision", "--service", "weespas", "--prefix", model.owner[:-len("weespas_owner")],
             "--database", name, url=url)
    assert r.returncode in (0, 1), r.stdout + r.stderr            # 1: guards absent (no schema install yet)
    assert f"target: database={name}" in r.stdout
    after = _snapshot(url)
    assert {o for _, o, _ in after["relations"]} == {model.owner}
    assert after["db"][0] == model.owner and after["schema"][0] == model.owner
    # roles are cluster-wide: dropped after the database that holds their objects
    admin = create_engine(url.rsplit("/", 1)[0] + "/postgres", isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))
        for role in reversed(model.all_roles):
            c.execute(text(f"DROP ROLE IF EXISTS {role}"))
    admin.dispose()


@pytest.mark.parametrize("case", ["createrole", "createdb", "replication", "bypassrls", "member-of-superuser",
                                  "member-of-pg_read_all_data", "model-role", "self", "reserved", "missing",
                                  "bad-name", "member-of-model-owner"])
def test_other_unsafe_legacy_roles_are_refused(pg_cluster, legacy_postgres_db, case):
    name, url = legacy_postgres_db
    tag = uuid.uuid4().hex[:6]
    model = P.WEESPAS.with_prefix(f"u{tag}_")
    role = f"legacy_{tag}"
    setup = {
        "createrole": [f"CREATE ROLE {role} LOGIN CREATEROLE"],
        "createdb": [f"CREATE ROLE {role} LOGIN CREATEDB"],
        "replication": [f"CREATE ROLE {role} LOGIN REPLICATION"],
        "bypassrls": [f"CREATE ROLE {role} LOGIN BYPASSRLS"],
        "member-of-superuser": [f"CREATE ROLE {role} LOGIN", f"GRANT postgres TO {role}"],
        "member-of-pg_read_all_data": [f"CREATE ROLE {role} LOGIN", f"GRANT pg_read_all_data TO {role}"],
        "member-of-model-owner": [f"CREATE ROLE {model.owner} NOLOGIN", f"CREATE ROLE {role} LOGIN",
                                  f"GRANT {model.owner} TO {role}"],
    }.get(case, [])
    for sql in setup:
        pg_cluster.admin(sql)
    legacy = {"model-role": model.readwrite[0], "self": SUPERUSER, "reserved": "pg_monitor",
              "missing": f"nobody_{tag}", "bad-name": "Robert'); DROP TABLE users;--"}.get(case, role)
    before = _snapshot(url)
    eng = create_engine(url)
    try:
        with pytest.raises(P.UnsafeLegacyRole):
            with eng.begin() as c:
                P.provision(c, model, legacy_roles=[legacy], log=lambda *_: None)
    finally:
        eng.dispose()
        for r in (role, model.owner):
            pg_cluster.admin(f"DROP ROLE IF EXISTS {r}")
    after = _snapshot(url)
    for k in ("db", "schema", "relations", "default_acl"):
        assert after[k] == before[k], k


def test_privileged_commands_require_the_confirmed_target(pg_cluster, legacy_postgres_db):
    name, url = legacy_postgres_db
    before = _snapshot(url)
    r = _cli("provision", "--service", "weespas", url=url)
    assert r.returncode == 2 and "--database" in r.stderr
    r = _cli("provision", "--service", "weespas", "--database", "commercial", url=url)  # a mis-set URL
    assert r.returncode == 2 and f"connected to database '{name}'" in r.stderr and "'commercial'" in r.stderr
    r = _cli("provision", "--service", "weespas", "--database", name, "--system-identifier", "1", url=url)
    assert r.returncode == 2 and "confirmed for cluster 1" in r.stderr
    r = _cli("provision", "--service", "weespas", "--database", "postgres", url=pg_cluster.url("postgres"))
    assert r.returncode == 2 and "system database" in r.stderr
    r = _cli("retire-legacy", "--service", "weespas", "--legacy-role", "x", url=url)
    assert r.returncode == 2 and "--database" in r.stderr
    assert _snapshot(url) == before
    # The read-only audit accepts --database too, and checks it.
    r = _cli("audit", "--service", "weespas", "--database", "elsewhere", url=url)
    assert r.returncode == 2 and "confirmed for 'elsewhere'" in r.stderr


# ---- the role model, provisioned ---------------------------------------------------------------

@pytest.mark.parametrize("svc", ["weespas", "commerce"])
def test_the_role_model_has_exactly_the_required_roles_and_attributes(pg_cluster, svc):
    base = P.MODELS[svc]
    # COMMERCE: the separated runtime roles of the Commerce isolation work (owner decisions OD-27 / OD-28,
    # 2026-12-05): readwrite app / sweeper / references / staff, readonly ranking / weesstock.
    # M7 security hardening: + the NOLOGIN <svc>_verifier that owns the database assertion verifier (pe_auth).
    assert len(base.all_roles) == {"weespas": 7, "commerce": 10}[svc]
    assert set(base.all_roles) == {
        "weespas": {"weespas_owner", "weespas_migrator", "weespas_app", "weespas_worker", "weespas_authority",
                    "weespas_backup", "weespas_verifier"},
        "commerce": {"commerce_owner", "commerce_migrator", "commerce_app", "commerce_sweeper", "commerce_references",
                     "commerce_staff", "commerce_ranking", "commerce_weesstock", "commerce_backup",
                     "commerce_verifier"}}[svc]
    tag = uuid.uuid4().hex[:6]
    model = base.with_prefix(f"m{tag}_")
    db = f"rm_{tag}"
    pg_cluster.admin(f"CREATE DATABASE {db}")
    eng = create_engine(pg_cluster.url(db))
    try:
        with eng.begin() as c:
            P.provision(c, model, log=lambda *_: None)
            c.execute(text(f"SET ROLE {model.owner}"))
            c.execute(text("CREATE TABLE sample (id serial PRIMARY KEY, v text)"))   # a "future migration"
            c.execute(text("RESET ROLE"))
        with eng.connect() as c:
            attrs = {r[0]: r[1:] for r in c.execute(text(
                "SELECT rolname, rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls, rolinherit, "
                "rolcanlogin FROM pg_roles WHERE rolname = ANY(:r)"), {"r": list(model.all_roles)})}
            for role in model.all_roles:
                sup, cdb, crole, repl, bypass, inherit, login = attrs[role]
                assert not (sup or cdb or crole or repl), role
                assert bypass == (role == model.backup), role
                assert login == (role not in (model.owner, model.verifier)), role
                if role != model.owner:
                    assert not inherit, role                       # every login role NOINHERIT
            members = sorted(map(tuple, c.execute(text(
                "SELECT g.rolname, u.rolname FROM pg_auth_members m JOIN pg_roles g ON g.oid = m.roleid "
                "JOIN pg_roles u ON u.oid = m.member WHERE g.rolname = ANY(:r) OR u.rolname = ANY(:r)"),
                {"r": list(model.all_roles)})))
            assert members == [(model.owner, model.migrator)]       # the ONLY membership
            reach = {r: c.execute(text("SELECT pg_has_role(:r, :o, 'MEMBER')"), {"r": r, "o": model.owner}).scalar()
                     for r in model.login_roles}
            assert reach == {r: r == model.migrator for r in model.login_roles}
            # Future objects: exactly the runtime grants, through the default privileges.
            for role in model.readwrite:
                assert [c.execute(text(f"SELECT has_table_privilege(:r, 'sample', '{p}')"), {"r": role}).scalar()
                        for p in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")] == \
                       [True, True, True, True, False, False, False]
                assert c.execute(text("SELECT has_sequence_privilege(:r, 'sample_id_seq', 'USAGE')"), {"r": role}).scalar()
            for role in (*model.readonly, model.backup):
                assert [c.execute(text(f"SELECT has_table_privilege(:r, 'sample', '{p}')"), {"r": role}).scalar()
                        for p in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")] == [True, False, False, False, False]
            for ext in model.extensions:
                assert c.execute(text("SELECT 1 FROM pg_extension WHERE extname = :e"), {"e": ext}).scalar(), ext
            assert P.audit(c, model, schema_installed=False) == []
    finally:
        eng.dispose()
        pg_cluster.admin(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
        for role in reversed(model.all_roles):
            pg_cluster.admin(f"DROP ROLE IF EXISTS {role}")


def test_the_audit_detects_policy_drift_and_provisioning_repairs_it(pg_cluster):
    tag = uuid.uuid4().hex[:6]
    model = P.COMMERCE.with_prefix(f"d{tag}_")
    db = f"dr_{tag}"
    intruder = f"intruder_{tag}"
    pg_cluster.admin(f"CREATE DATABASE {db}")
    pg_cluster.admin(f"CREATE ROLE {intruder} LOGIN")
    eng = create_engine(pg_cluster.url(db))
    try:
        with eng.begin() as c:
            P.provision(c, model, log=lambda *_: None)
            assert P.audit(c, model, schema_installed=False) == []
        app = model.readwrite[0]
        drift = [
            (f"GRANT CONNECT, TEMPORARY ON DATABASE {db} TO PUBLIC", "PUBLIC has CONNECT on the database"),
            ("GRANT USAGE ON SCHEMA public TO PUBLIC", "PUBLIC has USAGE on schema public"),
            (f"GRANT TEMPORARY ON DATABASE {db} TO {app}", f"{app} has TEMPORARY on the database"),
            (f"ALTER ROLE {app} INHERIT", f"{app} INHERITs"),
            (f"GRANT {app} TO {intruder}", f"unexpected membership: {intruder} is a member of {app}"),
            (f"ALTER DEFAULT PRIVILEGES FOR ROLE {model.owner} IN SCHEMA public GRANT SELECT ON TABLES TO PUBLIC",
             "default privileges grant SELECT on new tables to PUBLIC"),
            (f"ALTER DEFAULT PRIVILEGES FOR ROLE {model.owner} IN SCHEMA public GRANT TRUNCATE ON TABLES TO {app}",
             f"default privileges grant TRUNCATE to {app}"),
            ("DROP EXTENSION pg_trgm", "required extension pg_trgm is not installed"),
        ]
        with eng.begin() as c:
            for sql, _ in drift:
                c.execute(text(sql))
        with eng.connect() as c:
            found = P.audit(c, model, schema_installed=False)
        for _, expect in drift:
            assert any(expect in f for f in found), (expect, found)
        with eng.begin() as c:
            c.execute(text(f"REVOKE {app} FROM {intruder}"))        # a foreign membership: the operator's call
            P.provision(c, model, log=lambda *_: None)
        with eng.connect() as c:
            assert P.audit(c, model, schema_installed=False) == []
    finally:
        eng.dispose()
        pg_cluster.admin(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
        pg_cluster.admin(f"DROP ROLE IF EXISTS {intruder}")
        for role in reversed(model.all_roles):
            pg_cluster.admin(f"DROP ROLE IF EXISTS {role}")


def test_a_guard_recreated_on_fewer_events_is_reported(pg_cluster):
    """A trigger with the right name and function that no longer fires on UPDATE / TRUNCATE leaves the
    ledger mutable: audit and the runtime self-check both report it."""
    from .test_privilege_separation import _drop, _new_separated
    sep = _new_separated(pg_cluster)
    try:
        eng = create_engine(sep.admin_url)
        with eng.begin() as c:
            c.execute(text("DROP TRIGGER trg_payment_ledger_no_update ON payment_ledger"))
            c.execute(text("CREATE TRIGGER trg_payment_ledger_no_update BEFORE DELETE ON payment_ledger "
                           "FOR EACH STATEMENT EXECUTE FUNCTION payment_ledger_append_only()"))
            c.execute(text(f"ALTER FUNCTION payment_ledger_append_only() OWNER TO {sep.model.owner}"))
        with eng.connect() as c:
            assert any("trg_payment_ledger_no_update on payment_ledger fires on the wrong events" in f
                       for f in P.audit(c, sep.model))
        eng.dispose()
        app = create_engine(sep.url(sep.app))
        with app.connect() as c:
            assert any("fires on the wrong events" in f for f in
                       P.runtime_self_check(c, append_only=sep.model.append_only, guards=sep.model.guards))
        app.dispose()
    finally:
        _drop(pg_cluster, sep)
