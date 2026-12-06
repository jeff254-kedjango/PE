"""The seventh Weespas role, `weespas_verifier` (M7 security hardening): intentional, and narrow.

It exists to OWN the database assertion verifier (schema `pe_auth`: the registered public keys, the verified-assertion
cache, the per-transaction binding, four SECURITY DEFINER functions) so that neither the table owner nor any runtime
credential can alter what the database accepts as an identity. Measured on a database provisioned and installed
exactly as production (ops/db/privileges.py; docs/production-readiness/DATABASE_IDENTITY_ASSERTIONS.md):

  * it cannot log in, has no administrative attribute, belongs to no role and no role belongs to it;
  * it owns the pe_auth schema, its three tables and its functions — and nothing else in the database;
  * it holds no privilege on any application table, sequence or the application schema;
  * no credential of the model — API, worker, authority, backup, migrator — nor the owner can become it;
  * the code that runs with its rights is exactly four functions, each with a pinned search_path, and what they can
    touch is pe_auth only; the runtime roles may execute those four and nothing else in the schema;
  * the role inventory of the model is exactly seven roles.
"""
from __future__ import annotations

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from PE.ops.db import assertions as A
from PE.ops.db import privileges as P

from .test_privilege_separation import separated  # noqa: F401  (a provisioned + installed + seeded database)


def _rows(engine, sql: str, **kw) -> list:
    with engine.connect() as c:
        out = [tuple(r) for r in c.execute(text(sql), kw)]
        c.rollback()
    return out


def test_the_role_inventory_is_exactly_seven_and_the_verifier_is_not_a_credential(separated):
    m = separated.model
    assert len(m.all_roles) == 7 and m.verifier.endswith("weespas_verifier")
    su = create_engine(separated.admin_url)
    try:
        prefix = m.owner[: -len("weespas_owner")]
        present = {r[0] for r in _rows(su, "SELECT rolname FROM pg_roles WHERE rolname LIKE :p", p=prefix + "weespas\\_%")}
        assert present == set(m.all_roles)
        attrs = _rows(su, "SELECT rolcanlogin, rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls, "
                          "rolinherit, rolpassword IS NULL FROM pg_authid WHERE rolname = :r", r=m.verifier)
        assert attrs == [(False, False, False, False, False, False, False, True)]
        # member of nothing; nobody is a member of it
        assert _rows(su, "SELECT g.rolname, u.rolname FROM pg_auth_members x JOIN pg_roles g ON g.oid = x.roleid "
                         "JOIN pg_roles u ON u.oid = x.member WHERE g.rolname = :r OR u.rolname = :r", r=m.verifier) == []
        for role in m.all_roles:
            if role != m.verifier:
                assert _rows(su, "SELECT pg_has_role(:a, :v, 'MEMBER'), pg_has_role(:v, :a, 'MEMBER')",
                             a=role, v=m.verifier) == [(False, False)], role
    finally:
        su.dispose()


def test_the_verifier_owns_pe_auth_and_nothing_else_and_holds_nothing_on_the_application(separated):
    m = separated.model
    su = create_engine(separated.admin_url)
    try:
        owned = _rows(su, """
            SELECT n.nspname, c.relkind::text, c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
             WHERE c.relowner = (SELECT oid FROM pg_roles WHERE rolname = :v) AND n.nspname <> 'pg_toast' ORDER BY 3""",
                      v=m.verifier)
        assert {(s, k) for s, k, _n in owned} <= {("pe_auth", "r"), ("pe_auth", "i")}
        assert {n for s, k, n in owned if k == "r"} == {"issuer_key", "verified", "binding"}
        assert _rows(su, "SELECT DISTINCT n.nspname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                         "WHERE p.proowner = (SELECT oid FROM pg_roles WHERE rolname = :v)", v=m.verifier) == [("pe_auth",)]
        assert _rows(su, "SELECT nspname FROM pg_namespace WHERE nspowner = (SELECT oid FROM pg_roles WHERE rolname = :v)",
                     v=m.verifier) == [("pe_auth",)]
        assert _rows(su, "SELECT count(*) FROM pg_database WHERE datdba = (SELECT oid FROM pg_roles WHERE rolname = :v)",
                     v=m.verifier) == [(0,)]
        # nothing on the application: no table or sequence privilege, no USAGE / CREATE on its schema, no CREATE /
        # TEMPORARY on the database (it could not even read a document, a user or a session)
        assert _rows(su, """
            SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
             WHERE n.nspname = 'public' AND c.relkind IN ('r', 'v', 'm', 'S', 'p')
               AND (has_table_privilege(:v, c.oid, 'SELECT') OR (c.relkind <> 'S' AND (
                    has_table_privilege(:v, c.oid, 'INSERT') OR has_table_privilege(:v, c.oid, 'UPDATE')
                    OR has_table_privilege(:v, c.oid, 'DELETE') OR has_table_privilege(:v, c.oid, 'TRUNCATE'))))""",
                     v=m.verifier) == [(0,)]
        assert _rows(su, "SELECT has_schema_privilege(:v, 'public', 'USAGE'), has_schema_privilege(:v, 'public', 'CREATE'), "
                         "has_database_privilege(:v, current_database(), 'CREATE'), "
                         "has_database_privilege(:v, current_database(), 'TEMPORARY'), "
                         "has_database_privilege(:v, current_database(), 'CONNECT')", v=m.verifier) \
            == [(False, False, False, False, False)]
        # the security-definer boundary: exactly the four verifier functions, search_path pinned
        definers = _rows(su, "SELECT p.oid::regprocedure::text, array_to_string(p.proconfig, ',') FROM pg_proc p "
                             "WHERE p.prosecdef AND p.proowner = (SELECT oid FROM pg_roles WHERE rolname = :v) ORDER BY 1",
                         v=m.verifier)
        assert [d[0] for d in definers] == sorted(f"pe_auth.{f}".replace(", ", ",") for f in A.DEFINER_FUNCTIONS)
        assert all(cfg == "search_path=pg_catalog, pg_temp" for _f, cfg in definers)
        with su.connect() as c:
            assert A.findings(c, verifier=m.verifier, presenters=(*m.runtime, m.owner)) == []
            assert P.audit(c, m) == []
    finally:
        su.dispose()


@pytest.mark.parametrize("kind", ["app", "worker", "authority", "backup", "migrator", "owner"])
def test_no_credential_can_become_the_verifier_or_reach_its_state(separated, kind):
    m = separated.model
    role = {"app": separated.app, "worker": separated.worker, "authority": separated.authority, "backup": m.backup,
            "migrator": m.migrator, "owner": m.migrator}[kind]
    eng = create_engine(separated.url(role))
    try:
        with eng.connect() as c:
            if kind == "owner":
                c.execute(text(f"SET ROLE {m.owner}"))
            for stmt in (f"SET ROLE {m.verifier}", f"SET SESSION AUTHORIZATION {m.verifier}",
                         "UPDATE pe_auth.issuer_key SET revoked_at = NULL",
                         "INSERT INTO pe_auth.binding (backend_pid, postmaster, xact, presenter, audience, kid, claims, "
                         "expires_at, bound_at) VALUES (pg_backend_pid(), pg_postmaster_start_time(), pg_current_xact_id(), "
                         "current_user, 'pe-db:weespas', 'x', '{}', now(), now())",
                         "DELETE FROM pe_auth.verified", "ALTER FUNCTION pe_auth.claims(text) OWNER TO CURRENT_USER",
                         "CREATE OR REPLACE FUNCTION pe_auth.claims(text) RETURNS jsonb LANGUAGE sql AS $$ SELECT '{}'::jsonb $$",
                         "DROP SCHEMA pe_auth CASCADE", "ALTER SCHEMA pe_auth OWNER TO CURRENT_USER",
                         "CREATE TABLE pe_auth.extra (x int)", f"GRANT {m.verifier} TO CURRENT_USER"):
                with pytest.raises(DBAPIError) as exc:
                    with c.begin_nested():
                        c.exec_driver_sql(stmt)
                assert exc.value.orig.pgcode in ("42501", "0LP01"), (kind, stmt, exc.value.orig.pgcode)
            # only the backup role reads the registry (a dump is complete); nobody else reads a pe_auth table
            for table in ("issuer_key", "binding", "verified"):
                can = c.execute(text("SELECT has_table_privilege(current_user, :t, 'SELECT')"),
                                {"t": f"pe_auth.{table}"}).scalar() if c.execute(text(
                    "SELECT has_schema_privilege(current_user, 'pe_auth', 'USAGE')")).scalar() else False
                assert can == (kind == "backup"), (kind, table)
            c.rollback()
    finally:
        eng.dispose()
