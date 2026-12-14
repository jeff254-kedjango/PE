"""The backup credentials, least privilege, on real PostgreSQL (ops/db/privileges.py, ops/backup/).

The previous model made `weespas_backup` / `commerce_backup` members of `pg_read_all_data`: SELECT on
every table of EVERY database the login could connect to, cluster-wide — yet unable to dump an
RLS-protected table or a large object. These tests hold the replacement to its acceptance targets on a
DEDICATED cluster, so the ACTUAL role names of both services are provisioned side by side:

    cluster A   weespas       provisioned (WEESPAS), schema installed by the migration process,
                              seeded; plus fixtures created after provisioning by the owner path
                commerce      provisioned (COMMERCE, PostGIS); the same fixtures
                other_tenant  NOT provisioned: PostgreSQL's defaults (PUBLIC may CONNECT)
                postgres      the maintenance database (PUBLIC may CONNECT)
    cluster B   restore target (its own system identifier: the drill refuses the source cluster)
    cluster C   an existing installation of the previous release (git c3493b4) being upgraded

Fixtures in BOTH service databases: `backup_sentinel` (3 distinguishable rows, CHECK + UNIQUE +
index), the sequence `sentinel_counter` at a known state, `rls_sentinel` (2 rows, ROW LEVEL SECURITY
enabled AND forced, a policy that hides one of them from every ordinary credential), and a 1.5 MiB
deterministic large object. Every assertion connects AS the backup login itself.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

import psycopg2
import pytest
from sqlalchemy import create_engine, text

from PE.ops.backup import pg_restore_drill
from PE.ops.backup.pg_backup import decrypt, libpq_env, pg_tool, run as run_tool
from PE.ops.db import privileges as P

from .conftest import PgCluster, _pg_bin
from .test_migration_upgrade import _extract, _import_root, _pythonpath
from .test_privilege_separation import Sep, _env, _migrate, _seed

SERVICES = {"weespas": P.WEESPAS, "commerce": P.COMMERCE}
PAYLOAD = b"".join(hashlib.sha256(i.to_bytes(4, "big")).digest() for i in range(49152))   # 1.5 MiB
PAYLOAD_SHA = hashlib.sha256(PAYLOAD).hexdigest()
FORBIDDEN_ROLES = ("pg_read_all_data", "pg_write_all_data", "pg_read_server_files",
                   "pg_write_server_files", "pg_execute_server_program", "pg_maintain")
PREVIOUS_RELEASE = "c3493b4"


def _connect(cluster, db: str, user: str):
    c = psycopg2.connect(host="127.0.0.1", port=cluster.port, dbname=db, user=user)
    c.autocommit = True
    return c


def _fixtures(cluster, db: str, model: P.RoleModel) -> dict:
    """Created by the OWNER path (the migrator, SET ROLE <owner>) AFTER provisioning — exactly how a
    migration creates objects — then the post-migration grant step (`python -m PE.ops.db grant`,
    which db_migrate runs) for the large object: PostgreSQL < 18 has no default privileges for them."""
    c = _connect(cluster, db, model.migrator)
    cur = c.cursor()
    cur.execute(f"SET ROLE {model.owner}")
    cur.execute("""CREATE TABLE backup_sentinel (id serial PRIMARY KEY, label text NOT NULL UNIQUE,
                                                 amount numeric(10,2) NOT NULL CHECK (amount > 0))""")
    cur.execute("CREATE INDEX ix_backup_sentinel_amount ON backup_sentinel (amount)")
    cur.execute("INSERT INTO backup_sentinel (label, amount) VALUES (%s, 10.50), (%s, 20.25), (%s, 30.75)",
                tuple(f"{db}-sentinel-{x}" for x in "ABC"))
    cur.execute("CREATE SEQUENCE sentinel_counter START 1000")
    cur.execute("SELECT setval('sentinel_counter', 4242, true)")
    cur.execute("CREATE TABLE rls_sentinel (id int PRIMARY KEY, tenant text NOT NULL, secret text NOT NULL)")
    cur.execute("INSERT INTO rls_sentinel VALUES (1, 'visible', %s), (2, 'hidden', %s)",
                (f"{db}-rls-visible", f"{db}-rls-hidden"))
    cur.execute("ALTER TABLE rls_sentinel ENABLE ROW LEVEL SECURITY")
    cur.execute("ALTER TABLE rls_sentinel FORCE ROW LEVEL SECURITY")
    cur.execute("CREATE POLICY only_visible ON rls_sentinel USING (tenant = 'visible')")
    cur.execute("SELECT lo_from_bytea(0, %s)", (psycopg2.Binary(PAYLOAD),))
    lo = cur.fetchone()[0]
    c.close()
    env = {**os.environ, "PYTHONPATH": _import_root(), "PE_DB_MIGRATION_URL":
           f"postgresql://{model.migrator}@127.0.0.1:{cluster.port}/{db}"}
    r = subprocess.run([sys.executable, "-m", "PE.ops.db", "grant", "--service", model.service], env=env,
                       capture_output=True, text=True, timeout=300)
    assert r.returncode in (0, 1), r.stdout + r.stderr          # 1 = audit findings, asserted below
    return {"lo": lo}


@pytest.fixture(scope="module")
def cluster():
    c = PgCluster()
    c.start()
    for db in ("weespas", "commerce", "other_tenant"):
        c.admin(f"CREATE DATABASE {db}")
    for svc, model in SERVICES.items():
        eng = create_engine(c.url(svc))
        with eng.begin() as conn:
            P.provision(conn, model, log=lambda *_: None)
        eng.dispose()
    wsep = Sep(c, "weespas", P.WEESPAS)
    r = _migrate(wsep, "install")                       # the real schema, by the real migration path
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    c.seed = _seed(wsep)
    c.fx = {svc: _fixtures(c, svc, model) for svc, model in SERVICES.items()}
    for db, table in (("other_tenant", "secrets"), ("postgres", "ops_notes")):
        eng = create_engine(c.url(db))
        with eng.begin() as conn:
            conn.execute(text(f"CREATE TABLE {table} (id int, v text)"))
            conn.execute(text(f"INSERT INTO {table} VALUES (1, '{db}-1'), (2, '{db}-2'), (3, '{db}-3')"))
        eng.dispose()
    yield c
    c.stop()


@pytest.fixture(scope="module")
def target():
    c = PgCluster()
    c.start()
    yield c
    c.stop()


def _expect_denied(conn, sql: str, params=None) -> None:
    """The statement must fail with insufficient_privilege, returning nothing."""
    cur = conn.cursor()
    with pytest.raises(psycopg2.Error) as exc:
        cur.execute(sql, params)
        rows = cur.fetchall() if cur.description else []
        pytest.fail(f"{sql!r} returned {len(rows)} row(s) instead of being refused")
    assert exc.value.pgcode == "42501", (sql, exc.value.pgcode, str(exc.value))


# ---- 4.3: attributes, memberships, ownership -----------------------------------------------------

@pytest.mark.parametrize("svc", SERVICES)
def test_the_backup_identity_has_no_membership_administration_or_ownership(cluster, svc):
    model = SERVICES[svc]
    b = model.backup
    eng = create_engine(cluster.url(svc))
    with eng.connect() as c:
        attrs = c.execute(text("""SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls,
                                          rolinherit, rolcanlogin FROM pg_roles WHERE rolname = :r"""), {"r": b}).one()
        assert tuple(attrs) == (False, False, False, False, True, False, True)
        assert c.execute(text("""SELECT count(*) FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member
                                 WHERE r.rolname = :r"""), {"r": b}).scalar() == 0          # direct
        assert P._membership_closure(c, b) == []                                          # indirect
        for role in (*FORBIDDEN_ROLES, model.owner, model.migrator, "pgtest"):
            if c.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}).scalar():
                for mode in ("MEMBER", "USAGE"):
                    assert c.execute(text("SELECT pg_has_role(:b, :r, :m)"), {"b": b, "r": role, "m": mode}).scalar() \
                        is False, (b, role, mode)
        assert c.execute(text("SELECT count(*) FROM pg_database WHERE datdba = (SELECT oid FROM pg_roles "
                              "WHERE rolname = :r)"), {"r": b}).scalar() == 0                # cluster-wide
        assert P._owned_anything(c, b) == []      # schemas, tables, views, matviews, sequences, functions, LOs
        # (commerce here holds the fixtures, not the commerce application schema: its append-only
        # tables are absent by construction — the full commerce schema is commerce/tests' subject. The same
        # holds for a guard ON a table of that schema: the WP-C7 hardening put the location-revision trigger on
        # `shops`, which this database does not have. A guard on a table that IS here is still required.)
        # Likewise a migration-only or restricted-read table of that schema (Commerce OD-27 / OD-28:
        # building_reviewer_designations; Weespas c1d2e3f4a5b6: the property-document tables) is exempt ONLY
        # when the table is absent from this database; one that is here must comply.
        def _absent(t: str) -> bool:
            return c.execute(text("SELECT to_regclass(:t)"), {"t": f"public.{t}"}).scalar() is None

        absent = {f"guard {g.trigger} on {g.table} is MISSING" for g in model.guards if _absent(g.table)}
        absent |= {f"migration-only table {t} does not exist" for t in model.migration_only if _absent(t)}
        absent |= {f"restricted-read table {t} does not exist" for t in model.restricted_read if _absent(t)}
        # … and the table a purpose role files its records into (Commerce M8 / WP-C8: service_purpose_records, the
        # submitter grants of commerce_ranking and the other purpose roles), again only when that table is absent.
        absent |= {f"submitter table {t} of {role} does not exist"
                   for role, tables in model.submitters for t in tables if _absent(t)}
        assert [f for f in P.audit(c, model) if not f.startswith("append-only table") and f not in absent] == []
    eng.dispose()
    eng = create_engine(cluster.url(svc).replace("pgtest@", f"{b}@"))
    with eng.connect() as c:
        assert P.backup_self_check(c) == []
        grantable = c.execute(text("""
            SELECT count(*) FROM (
              SELECT a.is_grantable FROM pg_class x, aclexplode(x.relacl) a WHERE a.grantee = :o
              UNION ALL SELECT a.is_grantable FROM pg_namespace x, aclexplode(x.nspacl) a WHERE a.grantee = :o
              UNION ALL SELECT a.is_grantable FROM pg_database x, aclexplode(x.datacl) a WHERE a.grantee = :o
              UNION ALL SELECT a.is_grantable FROM pg_largeobject_metadata x, aclexplode(x.lomacl) a WHERE a.grantee = :o
              UNION ALL SELECT a.is_grantable FROM pg_default_acl x, aclexplode(x.defaclacl) a WHERE a.grantee = :o
            ) g WHERE is_grantable"""), {"o": c.execute(text("SELECT oid FROM pg_roles WHERE rolname = current_user")).scalar()}
        ).scalar()
        assert grantable == 0
        assert c.execute(text("SELECT has_schema_privilege('public', 'CREATE')")).scalar() is False
        assert c.execute(text("SELECT has_database_privilege(current_database(), 'CREATE')")).scalar() is False
        assert c.execute(text("SELECT has_database_privilege(current_database(), 'TEMPORARY')")).scalar() is False
    eng.dispose()


# ---- its own database: everything readable --------------------------------------------------------

@pytest.mark.parametrize("svc", SERVICES)
def test_the_backup_identity_reads_every_table_sequence_and_large_object_of_its_database(cluster, svc):
    model = SERVICES[svc]
    conn = _connect(cluster, svc, model.backup)                        # 100 % connection success
    cur = conn.cursor()
    cur.execute("SELECT label, amount::text FROM backup_sentinel ORDER BY id")
    assert cur.fetchall() == [(f"{svc}-sentinel-A", "10.50"), (f"{svc}-sentinel-B", "20.25"),
                              (f"{svc}-sentinel-C", "30.75")]
    cur.execute("SELECT last_value, is_called FROM sentinel_counter")
    assert cur.fetchone() == (4242, True)
    cur.execute("SET row_security = off")             # what pg_dump does: an RLS filter would be an ERROR
    cur.execute("SELECT secret FROM rls_sentinel ORDER BY id")
    assert [r[0] for r in cur.fetchall()] == [f"{svc}-rls-visible", f"{svc}-rls-hidden"]
    cur.execute("SELECT lo_get(%s)", (cluster.fx[svc]["lo"],))
    assert hashlib.sha256(bytes(cur.fetchone()[0])).hexdigest() == PAYLOAD_SHA
    cur.execute("""SELECT count(*) FILTER (WHERE NOT has_table_privilege(c.oid, 'SELECT')), count(*)
                     FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = 'public' AND c.relkind IN ('r','p')
                      AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype = 'e')""")
    unreadable, total = cur.fetchone()
    assert unreadable == 0 and total >= 2
    cur.execute("""SELECT count(*) FILTER (WHERE NOT has_sequence_privilege(c.oid, 'SELECT')), count(*)
                     FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = 'public' AND c.relkind = 'S'
                      AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype = 'e')""")
    unreadable, total = cur.fetchone()
    assert unreadable == 0 and total >= 2
    conn.close()


# ---- 4.1: cross-database isolation, both directions --------------------------------------------------

@pytest.mark.parametrize("reader, victim", [("weespas", "commerce"), ("commerce", "weespas")])
def test_a_backup_identity_reads_nothing_of_the_other_service(cluster, reader, victim):
    b = SERVICES[reader].backup
    # 1. As provisioned: the other service's database refuses the connection.
    with pytest.raises(psycopg2.OperationalError, match="permission denied for database"):
        _connect(cluster, victim, b)
    # 2. Even if CONNECT were granted by mistake, no data of it is readable — every object kind.
    cluster.admin(f"GRANT CONNECT ON DATABASE {victim} TO {b}")
    try:
        conn = _connect(cluster, victim, b)
        cur = conn.cursor()
        # Schema-qualified: unqualified names would fail even earlier (the schema is not on its
        # effective search path without USAGE: "does not exist"); this proves insufficient privilege.
        for sql in ("SELECT * FROM public.backup_sentinel", "SELECT * FROM public.rls_sentinel",
                    "SELECT last_value, is_called FROM public.sentinel_counter",
                    "SELECT nextval('public.sentinel_counter')",
                    f"SELECT lo_get({int(cluster.fx[victim]['lo'])})",
                    "SELECT * FROM public.users LIMIT 1" if victim == "weespas"
                    else "SELECT * FROM public.backup_sentinel WHERE id = 1"):
            _expect_denied(conn, sql)
        adm = _connect(cluster, victim, "pgtest")
        acur = adm.cursor()
        acur.execute("SELECT 'public'::regnamespace::oid, 'public.backup_sentinel'::regclass::oid, "
                     "'public.rls_sentinel'::regclass::oid, 'public.sentinel_counter'::regclass::oid")
        nsp, t1, t2, sq = acur.fetchone()
        adm.close()
        cur.execute("""SELECT has_schema_privilege(%s, 'USAGE'), has_table_privilege(%s, 'SELECT'),
                              has_table_privilege(%s, 'SELECT'), has_sequence_privilege(%s, 'SELECT'),
                              has_database_privilege(current_database(), 'TEMPORARY'),
                              has_database_privilege(current_database(), 'CREATE')""", (nsp, t1, t2, sq))
        assert cur.fetchone() == (False, False, False, False, False, False)
        conn.close()
    finally:
        cluster.admin(f"REVOKE CONNECT ON DATABASE {victim} FROM {b}")


@pytest.mark.parametrize("svc", SERVICES)
@pytest.mark.parametrize("db, table", [("other_tenant", "secrets"), ("postgres", "ops_notes")])
def test_databases_with_default_public_connect_are_still_unreadable(cluster, svc, db, table):
    """PostgreSQL lets PUBLIC connect to a database by default: the connection succeeds, the data
    does not — with pg_read_all_data (the previous model) all three rows were returned."""
    conn = _connect(cluster, db, SERVICES[svc].backup)
    _expect_denied(conn, f"SELECT * FROM public.{table}")
    conn.close()


def test_the_isolation_test_detects_the_previous_models_exposure(cluster):
    """Control: with the previous model's membership put back by hand, the SAME reads return the
    other tenant's rows — so the denials above are measured, not assumed. Provisioning then removes it."""
    # The previous model exactly: INHERIT + membership (the new role is NOINHERIT, so a membership
    # granted by mistake stays dormant until SET ROLE — self-check and audit still report it).
    cluster.admin("ALTER ROLE weespas_backup INHERIT")
    cluster.admin("GRANT pg_read_all_data TO weespas_backup")
    cluster.admin("GRANT CONNECT ON DATABASE commerce TO weespas_backup")
    try:
        conn = _connect(cluster, "commerce", "weespas_backup")
        cur = conn.cursor()
        cur.execute("SELECT label FROM backup_sentinel ORDER BY id")
        assert len(cur.fetchall()) == 3                      # exposed under pg_read_all_data
        conn.close()
        conn = _connect(cluster, "other_tenant", "weespas_backup")
        cur = conn.cursor()
        cur.execute("SELECT v FROM secrets")
        assert len(cur.fetchall()) == 3
        conn.close()
        eng = create_engine(cluster.url("weespas"))
        with eng.connect() as c:
            assert any("member of pg_read_all_data" in f for f in P.audit(c, P.WEESPAS))
        with eng.begin() as c:
            P.provision(c, P.WEESPAS, log=lambda *_: None)            # the upgrade step
        eng.dispose()
        conn = _connect(cluster, "commerce", "weespas_backup")
        _expect_denied(conn, "SELECT label FROM public.backup_sentinel")
        conn.close()
        conn = _connect(cluster, "other_tenant", "weespas_backup")
        _expect_denied(conn, "SELECT v FROM public.secrets")
        conn.close()
    finally:
        cluster.admin("REVOKE CONNECT ON DATABASE commerce FROM weespas_backup")
        cluster.admin("REVOKE pg_read_all_data FROM weespas_backup")
        cluster.admin("ALTER ROLE weespas_backup NOINHERIT")


# ---- 4.2 / 4.3 / 4.5: no write, no administration ----------------------------------------------------

@pytest.mark.parametrize("svc", SERVICES)
def test_the_backup_identity_cannot_modify_anything(cluster, svc):
    model = SERVICES[svc]
    lo = int(cluster.fx[svc]["lo"])
    admin = _connect(cluster, svc, "pgtest")
    acur = admin.cursor()

    def state():
        acur.execute("SELECT id, label, amount FROM backup_sentinel ORDER BY id")
        rows = acur.fetchall()
        acur.execute("SELECT id, tenant, secret FROM rls_sentinel ORDER BY id")
        rls = acur.fetchall()
        acur.execute("SELECT last_value, is_called FROM sentinel_counter")
        seq = acur.fetchone()
        acur.execute("SELECT md5(lo_get(%s)), (SELECT count(*) FROM pg_largeobject_metadata)", (lo,))
        return rows, rls, seq, acur.fetchone()

    before = state()
    conn = _connect(cluster, svc, model.backup)
    cases = [
        f"INSERT INTO backup_sentinel (label, amount) VALUES ('{svc}-intruder', 1)",
        "UPDATE backup_sentinel SET amount = amount + 1 WHERE id = 1",
        "DELETE FROM backup_sentinel WHERE id = 2",
        "TRUNCATE backup_sentinel",
        "UPDATE rls_sentinel SET secret = 'x'",
        "SELECT nextval('sentinel_counter')",
        "SELECT setval('sentinel_counter', 1)",
        f"SELECT lo_put({lo}, 0, '\\x00'::bytea)",
        f"SELECT lo_open({lo}, 131072)",                       # INV_WRITE: lo_write / lo_truncate need it
        f"SELECT lo_unlink({lo})",
        "SELECT lo_from_bytea(0, 'new'::bytea)",
        "SELECT lo_create(0)",
        f"ALTER LARGE OBJECT {lo} OWNER TO CURRENT_USER",
        "ALTER TABLE backup_sentinel DISABLE TRIGGER ALL",
        "ALTER TABLE backup_sentinel OWNER TO CURRENT_USER",
        "ALTER TABLE rls_sentinel DISABLE ROW LEVEL SECURITY",
        "DROP POLICY only_visible ON rls_sentinel",
        "DROP TABLE backup_sentinel",
        "CREATE TABLE public.intruder (id int)",
        "CREATE TEMP TABLE intruder (id int)",
        "CREATE SCHEMA intruder",
        "CREATE DATABASE intruder",
        "CREATE ROLE intruder",
        "ALTER ROLE CURRENT_USER CREATEDB",
        f"GRANT {model.owner} TO CURRENT_USER",
        f"SET ROLE {model.owner}",
        "COPY backup_sentinel TO '/tmp/pe_backup_probe'",
    ]
    if svc == "weespas":
        cases += ["ALTER TABLE payment_ledger DISABLE TRIGGER trg_payment_ledger_no_update",
                  "DROP TRIGGER pe_auth_sessions_guard ON auth_sessions",
                  "CREATE OR REPLACE FUNCTION payment_ledger_append_only() RETURNS trigger LANGUAGE plpgsql "
                  "AS $$ BEGIN RETURN NULL; END $$",
                  "TRUNCATE payment_ledger"]
    for sql in cases:
        _expect_denied(conn, sql)
    # GRANT of what it holds, to someone else: it holds no grant option, so nothing is passed on.
    cur = conn.cursor()
    cur.execute(f"GRANT SELECT ON backup_sentinel TO {model.readwrite[0]}")      # a WARNING, no effect
    acur.execute("""SELECT count(*) FROM pg_class c, aclexplode(c.relacl) a
                     WHERE c.relname = 'backup_sentinel' AND a.grantor = (SELECT oid FROM pg_roles WHERE rolname = %s)""",
                 (model.backup,))
    assert acur.fetchone()[0] == 0
    conn.close()
    assert state() == before                             # every row, the sequence and the object unchanged
    admin.close()


# ---- 4.4 / 4.5 / 5 / 6: an actual backup and restore -------------------------------------------------

def _backup(cluster, svc: str, dest: Path, passphrase: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("BACKUP_", "PG"))}
    env.update({"PYTHONPATH": _import_root(), "PG_BIN": str(_pg_bin()), "BACKUP_PASSPHRASE_FILE": str(passphrase),
                "BACKUP_DATABASE_URL": f"postgresql://{SERVICES[svc].backup}@127.0.0.1:{cluster.port}/{svc}"})
    r = subprocess.run([sys.executable, "-m", "PE.ops.backup.pg_backup", "--service", svc, "--dest", str(dest)],
                       env=env, capture_output=True, text=True, timeout=600)
    status = json.loads((dest / "latest.json").read_text())
    assert r.returncode == 0 and status["status"] == "ok", (status, r.stderr[-2000:])
    return {"status": status, "manifest": dest / status["manifest"], "file": dest / status["file"]}


def _compare(src_conn, dst_conn) -> dict:
    """Everything backup-relevant about the fixtures, as superuser on both sides."""
    out = {}
    for name, cn in (("src", src_conn), ("dst", dst_conn)):
        cur = cn.cursor()
        cur.execute("SELECT id, label, amount::text FROM backup_sentinel ORDER BY id")
        rows = cur.fetchall()
        cur.execute("SELECT id, tenant, secret FROM rls_sentinel ORDER BY id")
        rls = cur.fetchall()
        cur.execute("SELECT last_value, is_called FROM sentinel_counter")
        seq = cur.fetchone()
        cur.execute("SELECT oid::text, length(lo_get(oid)), encode(sha256(lo_get(oid)), 'hex') "
                    "FROM pg_largeobject_metadata ORDER BY 1")
        los = cur.fetchall()
        cur.execute("""SELECT policyname, permissive, roles::text, cmd, qual FROM pg_policies
                        WHERE tablename = 'rls_sentinel'""")
        pol = cur.fetchall()
        cur.execute("""SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class
                        WHERE relname IN ('rls_sentinel', 'backup_sentinel') ORDER BY 1""")
        rls_flags = cur.fetchall()
        cur.execute("""SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid) FROM pg_constraint
                        WHERE conrelid IN ('backup_sentinel'::regclass, 'rls_sentinel'::regclass) ORDER BY 1, 2""")
        cons = cur.fetchall()
        cur.execute("SELECT indexname, indexdef FROM pg_indexes WHERE tablename IN ('backup_sentinel', 'rls_sentinel') "
                    "ORDER BY 1")
        idx = cur.fetchall()
        cur.execute("""SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                        WHERE n.nspname = 'public' AND c.relkind IN ('r','S','v','m') ORDER BY 1""")
        rels = cur.fetchall()
        out[name] = {"rows": rows, "rls": rls, "seq": seq, "los": los, "policies": pol, "rls_flags": rls_flags,
                     "constraints": cons, "indexes": idx, "relations": rels}
    return out


def _restore_plain(target, svc: str, manifest: Path, passphrase: Path, tdb: str) -> None:
    """The drill's own restore steps, for the commerce database here (which has no commerce
    application schema to start: the full commerce drill is commerce/tests)."""
    m = json.loads(manifest.read_text())
    clear = manifest.parent / f".{tdb}.dump"
    decrypt(manifest.parent / m["file"], clear, str(passphrase))
    target.admin(f"CREATE DATABASE {tdb}")
    eng = create_engine(target.url(tdb))
    with eng.begin() as c:
        # the roles, not the verifier schema — exactly as the drill does (pg_restore_drill.py provision): the dump
        # carries pe_auth with its registered keys, and the provision after the restore re-installs and audits it
        P.provision(c, SERVICES[svc], log=lambda *_: None, install_verifier=False)
    env = libpq_env(target.url(tdb))
    run_tool([pg_tool("pg_restore"), "--single-transaction", "--exit-on-error", "--no-password",
              "--dbname", env["PGDATABASE"], str(clear)], env=env)
    clear.unlink()
    with eng.begin() as c:
        P.provision(c, SERVICES[svc], log=lambda *_: None)
    eng.dispose()


@pytest.mark.parametrize("svc", SERVICES)
def test_backup_by_the_restricted_identity_restores_completely(cluster, target, svc, tmp_path, store):
    model = SERVICES[svc]
    pf = tmp_path / "pass"
    pf.write_text(secrets.token_urlsafe(32))
    pf.chmod(0o600)

    # 5. future objects: created AFTER provisioning by the owner path, read with NO further GRANT.
    c = _connect(cluster, svc, model.migrator)
    cur = c.cursor()
    cur.execute(f"SET ROLE {model.owner}")
    cur.execute("CREATE TABLE IF NOT EXISTS future_backup_t (id bigserial PRIMARY KEY, note text NOT NULL)")
    cur.execute("INSERT INTO future_backup_t (note) VALUES ('future-1'), ('future-2'), ('future-3')")
    cur.execute("CREATE SEQUENCE IF NOT EXISTS future_backup_seq")
    cur.execute("SELECT setval('future_backup_seq', 777, false)")
    c.close()
    b = _connect(cluster, svc, model.backup)
    bcur = b.cursor()
    bcur.execute("SELECT note FROM future_backup_t ORDER BY id")
    assert [r[0] for r in bcur.fetchall()] == ["future-1", "future-2", "future-3"]
    bcur.execute("SELECT last_value, is_called FROM future_backup_seq")
    assert bcur.fetchone() == (777, False)
    bcur.execute("SELECT has_table_privilege('future_backup_t', 'INSERT'), "
                 "has_sequence_privilege('future_backup_seq', 'USAGE')")
    assert bcur.fetchone() == (False, False)                       # read, not write
    b.close()

    # 4.4: the ordinary application credential sees 1 of the 2 RLS rows; it stays that way.
    app = _connect(cluster, svc, model.readwrite[0])
    acur = app.cursor()
    acur.execute("SELECT secret FROM rls_sentinel")
    assert [r[0] for r in acur.fetchall()] == [f"{svc}-rls-visible"]
    app.close()

    # 6. the supported backup tool, as the backup identity (its credential check runs first).
    bk = _backup(cluster, svc, tmp_path / "bk", pf)
    manifest = json.loads(bk["manifest"].read_text())
    assert manifest["backup_role"] == model.backup
    assert manifest["row_counts"]["rls_sentinel"] == 2 and manifest["row_counts"]["future_backup_t"] == 3
    assert manifest["large_objects"] == {str(cluster.fx[svc]["lo"]): {"bytes": len(PAYLOAD), "sha256": PAYLOAD_SHA}}
    assert manifest["sequences"]["sentinel_counter"] == {"last_value": 4242, "is_called": True}
    assert manifest["sequences"]["future_backup_seq"] == {"last_value": 777, "is_called": False}
    clear = tmp_path / "inspect.dump"
    decrypt(bk["file"], clear, str(pf))
    toc = run_tool([pg_tool("pg_restore"), "--list", str(clear)]).stdout
    for entry in ("TABLE DATA public backup_sentinel", "TABLE DATA public rls_sentinel", "BLOBS",
                  "SEQUENCE SET public sentinel_counter", "POLICY public rls_sentinel only_visible",
                  "ROW SECURITY public rls_sentinel", "TABLE DATA public future_backup_t",
                  "SEQUENCE SET public future_backup_seq"):
        assert entry in toc, entry
    clear.unlink()

    # Restore into the ISOLATED target cluster by an authorized restore identity (its superuser).
    tdb = f"restored_{svc}_{uuid.uuid4().hex[:6]}"
    if svc == "weespas":
        from .conftest import assertion_env                  # M7: the restored API's document-assertion key
        app_env = {"PYTHONPATH": _import_root(), "APP_ENV": "production", "SECRET_KEY": secrets.token_urlsafe(48),
                   "REDIS_URL": store.url(), "LEGACY_STORE_FENCE_ON_STARTUP": "false", "COOKIE_SECURE": "false",
                   **assertion_env()}
        report = pg_restore_drill.drill(bk["manifest"], "weespas", tdb, target.url(), str(pf), app_env=app_env)
        assert report["ok"] is True, json.dumps(report, indent=2)
        assert report["phases"]["data"]["large_objects"] == 1
        assert report["phases"]["data"]["sequences"] == len(manifest["sequences"])
        assert report["phases"]["model"]["audit_findings"] == 0
    else:
        _restore_plain(target, svc, bk["manifest"], pf, tdb)
    src, dst = _connect(cluster, svc, "pgtest"), _connect(target, tdb, "pgtest")
    cmp = _compare(src, dst)
    for key in cmp["src"]:
        assert cmp["src"][key] == cmp["dst"][key], key                        # 100 % agreement
    assert cmp["dst"]["los"][0][1:] == (len(PAYLOAD), PAYLOAD_SHA)
    dcur = dst.cursor()
    dcur.execute("SELECT note FROM future_backup_t ORDER BY id")
    assert [r[0] for r in dcur.fetchall()] == ["future-1", "future-2", "future-3"]
    dcur.execute("SELECT last_value, is_called FROM future_backup_seq")
    assert dcur.fetchone() == (777, False)
    src.close()
    dst.close()
    # The policy still binds the application credential on the restored copy.
    app = _connect(target, tdb, model.readwrite[0])
    acur = app.cursor()
    acur.execute("SELECT secret FROM rls_sentinel")
    assert [r[0] for r in acur.fetchall()] == [f"{svc}-rls-visible"]
    app.close()
    # …and the restored backup identity is as restricted as the original.
    eng = create_engine(target.url(tdb).replace("pgtest@", f"{model.backup}@"))
    with eng.connect() as c:
        assert P.backup_self_check(c) == []
    eng.dispose()
    target.admin(f"DROP DATABASE {tdb} WITH (FORCE)")


def test_the_backup_tool_refuses_an_over_privileged_or_insufficient_credential(cluster, tmp_path):
    pf = tmp_path / "pass"
    pf.write_text(secrets.token_urlsafe(32))
    pf.chmod(0o600)

    def attempt(user: str) -> dict:
        dest = tmp_path / user
        env = {k: v for k, v in os.environ.items() if not k.startswith(("BACKUP_", "PG"))}
        env.update({"PYTHONPATH": _import_root(), "PG_BIN": str(_pg_bin()), "BACKUP_PASSPHRASE_FILE": str(pf),
                    "BACKUP_DATABASE_URL": f"postgresql://{user}@127.0.0.1:{cluster.port}/weespas"})
        r = subprocess.run([sys.executable, "-m", "PE.ops.backup.pg_backup", "--service", "weespas",
                            "--dest", str(dest)], env=env, capture_output=True, text=True, timeout=600)
        st = json.loads((dest / "latest.json").read_text())
        assert r.returncode == 1 and st["status"] == "failed" and not list(dest.glob("*.dump*")), st
        return st

    assert "has SUPERUSER" in attempt("pgtest")["error"]                     # an admin credential
    assert "weespas_app has DELETE, INSERT, UPDATE" in attempt("weespas_app")["error"]   # a runtime one
    cluster.admin("GRANT pg_read_all_data TO weespas_backup")                  # an un-upgraded install
    try:
        assert "member of pg_read_all_data" in attempt("weespas_backup")["error"]
    finally:
        cluster.admin("REVOKE pg_read_all_data FROM weespas_backup")
    eng = create_engine(cluster.url("weespas"))
    with eng.begin() as c:                                                   # a table it cannot read
        c.execute(text("CREATE TABLE by_hand_no_grant (id int)"))
    try:
        assert "lacks SELECT on table by_hand_no_grant" in attempt("weespas_backup")["error"]
    finally:
        with eng.begin() as c:
            c.execute(text("DROP TABLE by_hand_no_grant"))
        eng.dispose()


# ---- 7: an existing installation of the previous release, upgraded --------------------------------

def _privileges(url: str, roles: list[str]) -> dict:
    """The effective privilege set: role attributes, membership closures, and every ACL entry of the
    database (relations, schemas, database, large objects, functions, default privileges)."""
    eng = create_engine(url)
    with eng.connect() as c:
        # None for a role this installation does not have: the previous release provisioned no verifier role
        # (weespas_verifier arrived with M7), so the state BEFORE the upgrade has none.
        attrs = {r: (lambda row: tuple(row) if row is not None else None)(c.execute(text(
                     """SELECT rolsuper, rolinherit, rolcreaterole, rolcreatedb, rolcanlogin,
                               rolreplication, rolbypassrls FROM pg_roles WHERE rolname = :r"""), {"r": r}).first())
                 for r in roles}
        closure = {r: P._membership_closure(c, r) for r in roles}
        acl = sorted(tuple(map(str, row)) for row in c.execute(text("""
            SELECT 'rel', x.oid::regclass::text, pg_get_userbyid(a.grantee), a.privilege_type, a.is_grantable
              FROM pg_class x, aclexplode(x.relacl) a WHERE x.relnamespace = 'public'::regnamespace
            UNION ALL SELECT 'nsp', x.nspname, pg_get_userbyid(a.grantee), a.privilege_type, a.is_grantable
              FROM pg_namespace x, aclexplode(x.nspacl) a WHERE x.nspname = 'public'
            UNION ALL SELECT 'db', x.datname, pg_get_userbyid(a.grantee), a.privilege_type, a.is_grantable
              FROM pg_database x, aclexplode(x.datacl) a WHERE x.datname = current_database()
            UNION ALL SELECT 'lo', x.oid::text, pg_get_userbyid(a.grantee), a.privilege_type, a.is_grantable
              FROM pg_largeobject_metadata x, aclexplode(x.lomacl) a
            UNION ALL SELECT 'fn', x.oid::regprocedure::text, pg_get_userbyid(a.grantee), a.privilege_type,
                             a.is_grantable FROM pg_proc x, aclexplode(x.proacl) a
              WHERE x.proname IN ('lo_create', 'lo_creat', 'lo_from_bytea')
            UNION ALL SELECT 'def:' || x.defaclobjtype, pg_get_userbyid(x.defaclrole), pg_get_userbyid(a.grantee),
                             a.privilege_type, a.is_grantable FROM pg_default_acl x, aclexplode(x.defaclacl) a""")))
        # The APPLICATION's guards (tables of schema public). The identity-assertion verifier's own triggers on
        # pe_auth.issuer_key (M7, ops/db/assertions.py) are re-installed by every provision by design — they are checked
        # by the privilege audit (P.audit) that this test asserts, not by trigger identity.
        guards = sorted(tuple(map(str, r)) for r in c.execute(text(
            """SELECT t.oid, t.tgname, t.tgenabled, md5(p.prosrc) FROM pg_trigger t JOIN pg_proc p ON p.oid = t.tgfoid
                 JOIN pg_class r ON r.oid = t.tgrelid
                WHERE NOT t.tgisinternal AND r.relnamespace = 'public'::regnamespace""")))
    eng.dispose()
    return {"attrs": attrs, "closure": closure, "acl": acl, "guards": guards}


def _data(url: str) -> dict:
    eng = create_engine(url)
    with eng.connect() as c:
        out = {t: c.execute(text(f"SELECT * FROM {t} ORDER BY 1")).all()
               for t in ("users", "auth_sessions", "payment_intent", "payment_ledger", "notification_audit")}
    eng.dispose()
    return out


def test_an_existing_installation_is_upgraded_safely_and_idempotently(tmp_path):
    legacy = PgCluster()
    legacy.start()
    base = Path(tempfile.mkdtemp(prefix="wbkup"))
    try:
        old = str(_extract(PREVIOUS_RELEASE, base / "old", "ops"))          # the previous release's code
        legacy.admin("CREATE DATABASE weespas")
        legacy.admin("CREATE ROLE reporting_ro LOGIN")                     # an unrelated role of the cluster
        legacy.admin("GRANT pg_read_all_data TO reporting_ro")
        url = legacy.url("weespas")
        sep = Sep(legacy, "weespas", P.WEESPAS)

        def old_tool(*args, **extra):
            env = {**_env(sep), "PYTHONPATH": _pythonpath(old), **extra}
            r = subprocess.run([sys.executable, "-m", *args], env=env, capture_output=True, text=True, timeout=300,
                               cwd=str(Path(old) / "PE" / "weespas"))
            assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
        old_tool("PE.ops.db", "provision", "--service", "weespas", PE_DB_ADMIN_URL=url)
        old_tool("PE.weespas.scripts.db_migrate", "install", ALEMBIC_DATABASE_URL=sep.url(sep.model.migrator))
        _seed(sep)
        eng = create_engine(url)
        with eng.connect() as c:                                              # the state being upgraded
            assert "pg_read_all_data" in P._membership_closure(c, "weespas_backup")
        eng.dispose()
        roles = [*P.WEESPAS.all_roles, "reporting_ro"]
        before, data_before = _privileges(url, roles), _data(url)

        # The previous release's schema predates the document history (a0b1c2d3e4f5 / b0c1d2e3f4a5):
        # until the schema migration runs (below), the audit names exactly that table and its two
        # guards as outstanding — and nothing else.
        # Since c1d2e3f4a5b6 also the access log, the document tables' restricted read and their guards.
        awaiting_migration = [
            "append-only table property_document_events does not exist",
            "append-only table property_document_access_log does not exist",
            "restricted-read table property_documents does not exist",
            "restricted-read table property_document_events does not exist",
            "restricted-read table property_document_access_log does not exist",
            "guard trg_property_document_events_no_update on property_document_events is MISSING",
            "guard trg_property_document_events_no_truncate on property_document_events is MISSING",
            "guard trg_property_document_access_log_no_update on property_document_access_log is MISSING",
            "guard trg_property_document_access_log_no_truncate on property_document_access_log is MISSING",
            "guard trg_property_documents_guard on property_documents is MISSING",
            # d2e3f4a5b6c7 (M7): the listing-state guard of the document history
            "guard trg_property_document_events_listing_state on property_document_events is MISSING",
        ]
        runs = []
        for _ in range(2):                                                     # 2 consecutive applications
            eng = create_engine(url)
            with eng.begin() as c:
                P.provision(c, P.WEESPAS, log=lambda *_: None)
                assert P.audit(c, P.WEESPAS) == awaiting_migration
            eng.dispose()
            runs.append(_privileges(url, roles))
        assert runs[0] == runs[1]                       # the second application changed nothing at all
        after = runs[0]
        assert after["closure"]["weespas_backup"] == []                        # membership removed
        assert after["attrs"]["weespas_backup"] == (False, False, False, False, True, False, True)
        assert after["closure"]["reporting_ro"] == ["pg_read_all_data"]          # unrelated role untouched
        assert after["attrs"]["reporting_ro"] == before["attrs"]["reporting_ro"]
        assert after["guards"] == before["guards"]                              # same trigger OIDs, bodies
        assert _data(url) == data_before                                        # no row changed
        runtime = set(P.WEESPAS.runtime) | {P.WEESPAS.migrator, P.WEESPAS.owner}

        def of(state, who):
            return [a for a in state["acl"] if a[2] in who and a[0] != "fn"]
        assert of(after, runtime) == of(before, runtime)                         # runtime grants unchanged
        for who in runtime:
            assert after["attrs"][who] == before["attrs"][who] and after["closure"][who] == before["closure"][who]
        # The new tool backs up the upgraded installation with the restricted identity.
        dest = tmp_path / "bk"
        _backup(legacy, "weespas", dest, _passfile(tmp_path))
        assert json.loads((dest / "latest.json").read_text())["status"] == "ok"
        # The deployment's next step — the schema migration of this release — leaves nothing
        # outstanding: the model is met in full, the guards that existed are the same objects, and
        # no pre-existing row changed.
        r = _migrate(sep, "upgrade")
        assert r.returncode == 0 and "upgrade: OK" in r.stdout, r.stdout[-2000:] + r.stderr[-3000:]
        eng = create_engine(url)
        with eng.connect() as c:
            assert P.audit(c, P.WEESPAS) == []
        eng.dispose()
        migrated = _privileges(url, roles)
        assert set(before["guards"]) <= set(migrated["guards"])
        assert {g[1] for g in set(migrated["guards"]) - set(before["guards"])} == {
            "trg_property_document_events_no_update", "trg_property_document_events_no_truncate",
            # c1d2e3f4a5b6: the access log's two guards and the document row guard
            "trg_property_document_access_log_no_update", "trg_property_document_access_log_no_truncate",
            "trg_property_documents_guard",
            # d2e3f4a5b6c7 (M7): the listing-state guard of the document history
            "trg_property_document_events_listing_state"}
        assert _data(url) == data_before
    finally:
        legacy.stop()
        shutil.rmtree(base, ignore_errors=True)


def _passfile(tmp_path: Path) -> Path:
    p = tmp_path / "upgrade-pass"
    p.write_text(secrets.token_urlsafe(32))
    p.chmod(0o600)
    return p


def test_the_real_weespas_schema_uses_no_rls_or_large_objects(cluster):
    """Evidence for the scope of 4.4 / 4.5: apart from this module's fixtures, the installed Weespas
    schema enables row-level security nowhere and holds no large object (the application code
    creates none: no lo_* call or OID column exists). The fixtures above exercise both anyway."""
    eng = create_engine(cluster.url("weespas"))
    with eng.connect() as c:
        rls = [r[0] for r in c.execute(text("""SELECT c.relname FROM pg_class c JOIN pg_namespace n
                 ON n.oid = c.relnamespace WHERE n.nspname = 'public'
                 AND (c.relrowsecurity OR c.relforcerowsecurity) ORDER BY 1"""))]
        # Since c1d2e3f4a5b6 the three property-document relations are under row-level security too (their
        # rows must be dumped completely: the backup role's BYPASSRLS, exercised by rls_sentinel above).
        assert rls == ["property_document_access_log", "property_document_events", "property_documents",
                       "rls_sentinel"]
        assert sorted(r[0] for r in c.execute(text("SELECT polname FROM pg_policy"))) == sorted(
            ["only_visible", *(n for s in P.WEESPAS_ROW_SECURITY for n, _c in s.policies)])
        assert [str(r[0]) for r in c.execute(text("SELECT oid FROM pg_largeobject_metadata"))] == \
            [str(cluster.fx["weespas"]["lo"])]
    eng.dispose()
