"""M5.2 WS1 residual hardening — the database boundary of the twin's service credentials, and dwelling privacy.

What the DATABASE says each credential can do (catalogue queries and real statements on a disposable database):

  * the role / privilege matrix of twin_api, twin_reviewer, twin_worker, twin_backup, twin_migrator and PUBLIC —
    tables, views, sequences, functions, schema and database rights, memberships, default privileges for future
    objects, SECURITY DEFINER functions, row-security bypass (set TWIN_PRIVILEGE_MATRIX_OUT to keep it as JSON);
  * real dwelling records are refused by default (twin/identity/hierarchy.py) and, since migration 0012, by the
    DATABASE itself for every caller — real dwelling records stay refused (D-6, the DPIA, is not done);
  * since migration 0018 (PRIV-DWL-03, OD-12 option (b), directed by the Owner's assignment of 2026-12-05) the
    DATABASE hides dwelling rows: row-level security with FORCE on the eight dwelling-bearing tables, so twin_api and
    twin_reviewer read 0 dwelling rows on every path (tables, views, joins, COPY, functions) — and twin_contributor,
    since twin 0022, holds no privilege on any of those relations at all; a
    reviewer reads one only through the audited SECURITY DEFINER function twin_restricted_read(). Until 2026-12-05 this
    file pinned the opposite as a KNOWN GAP and held the row-security design as a PROTOTYPE applied to a test
    database only; both tests are now the enforcement tests of the shipped migration (the function's own contract,
    readiness and upgrade: test_dwelling_row_security.py).
"""
from __future__ import annotations

import json
import os

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.twin.identity import hierarchy as H

from .api_support import Api, api, keys  # noqa: F401
from .operations_support import SCENARIO, ops, point, reviewer_engine, simulated_provenance, ws1_runs, ws1_template  # noqa: F401
from .test_identity_matching import setup_scenarios

RUNTIME = ("twin_api", "twin_reviewer", "twin_contributor", "twin_worker")      # twin_contributor: M7 (twin 0016)


def q(engine, sql: str, **kw) -> list:
    with engine.connect() as c:
        out = [tuple(r) for r in c.execute(text(sql), kw)]
        c.rollback()
    return out


def refused(engine, sql: str, match: str, **kw) -> None:
    with pytest.raises(DBAPIError, match=match):
        with engine.begin() as c:
            c.execute(text(sql), kw)


# ---- the matrix ------------------------------------------------------------------------------------------------------
def privilege_matrix(su) -> dict:
    roles = ("twin_api", "twin_reviewer", "twin_contributor", "twin_worker", "twin_backup", "twin_migrator", "twin_owner")
    m: dict = {"server_version": q(su, "SHOW server_version")[0][0], "roles": {}}
    for name, sup, inherit, createrole, createdb, login, bypass, repl in q(su, """
            SELECT rolname, rolsuper, rolinherit, rolcreaterole, rolcreatedb, rolcanlogin, rolbypassrls, rolreplication
              FROM pg_roles WHERE rolname = ANY (:r) ORDER BY 1""", r=list(roles)):
        m["roles"][name] = {"superuser": sup, "inherit": inherit, "createrole": createrole, "createdb": createdb,
                            "login": login, "bypassrls": bypass, "replication": repl}
    for role in roles:
        r = m["roles"][role]
        r["member_of"] = [x[0] for x in q(su, """SELECT g.rolname FROM pg_auth_members a JOIN pg_roles g ON g.oid = a.roleid
                                                 JOIN pg_roles u ON u.oid = a.member WHERE u.rolname = :r ORDER BY 1""", r=role)]
        r["can_set_role_to"] = [x[0] for x in q(su, """SELECT g.rolname FROM pg_roles g WHERE g.rolname <> :r
                                                       AND pg_has_role(:r, g.oid, 'MEMBER') ORDER BY 1""", r=role)]
        rel = q(su, """SELECT c.relkind::text, count(*),
                              count(*) FILTER (WHERE has_table_privilege(:r, c.oid, 'SELECT')),
                              count(*) FILTER (WHERE has_table_privilege(:r, c.oid, 'INSERT')),
                              count(*) FILTER (WHERE has_table_privilege(:r, c.oid, 'UPDATE')),
                              count(*) FILTER (WHERE has_table_privilege(:r, c.oid, 'DELETE')),
                              count(*) FILTER (WHERE has_table_privilege(:r, c.oid, 'TRUNCATE')),
                              count(*) FILTER (WHERE has_table_privilege(:r, c.oid, 'REFERENCES')),
                              count(*) FILTER (WHERE has_table_privilege(:r, c.oid, 'TRIGGER')),
                              count(*) FILTER (WHERE c.relowner = (SELECT oid FROM pg_roles WHERE rolname = :r))
                         FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                        WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v') GROUP BY 1 ORDER BY 1""", r=role)
        r["relations"] = {("views" if k == "v" else "tables"): dict(zip(
            ("total", "select", "insert", "update", "delete", "truncate", "references", "trigger", "owned"), row)) for k, *row in rel}
        r["insert_tables"] = [x[0] for x in q(su, """SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND has_table_privilege(:r, c.oid, 'INSERT') ORDER BY 1""", r=role)] \
            if role in ("twin_api", "twin_reviewer", "twin_contributor", "twin_backup") else "(see relations)"
        r["sequences_usage_or_update"] = q(su, """SELECT count(*) FROM pg_sequence s JOIN pg_class c ON c.oid = s.seqrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public'
             AND has_sequence_privilege(:r, s.seqrelid, 'USAGE, UPDATE')""", r=role)[0][0]
        r["sequences_select"] = q(su, """SELECT count(*) FROM pg_sequence s JOIN pg_class c ON c.oid = s.seqrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public'
             AND has_sequence_privilege(:r, s.seqrelid, 'SELECT')""", r=role)[0][0]
        r["select_relations"] = [x[0] for x in q(su, """SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm') AND c.relowner = (SELECT oid FROM pg_roles WHERE rolname = 'twin_owner')
              AND (has_table_privilege(:r, c.oid, 'SELECT') OR has_any_column_privilege(:r, c.oid, 'SELECT')) ORDER BY 1""", r=role)] \
            if role == "twin_contributor" else "(see relations)"
        r["schema_public"] = {p: q(su, "SELECT has_schema_privilege(:r, 'public', :p)", r=role, p=p)[0][0] for p in ("USAGE", "CREATE")}
        r["database"] = {p: q(su, "SELECT has_database_privilege(:r, current_database(), :p)", r=role, p=p)[0][0]
                         for p in ("CONNECT", "CREATE", "TEMPORARY")}
        r["functions_owned"] = q(su, """SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
            WHERE n.nspname = 'public' AND p.proowner = (SELECT oid FROM pg_roles WHERE rolname = :r)""", r=role)[0][0]
    m["public"] = {
        "database": {p: q(su, "SELECT has_database_privilege('public', current_database(), :p)", p=p)[0][0]
                     for p in ("CONNECT", "CREATE", "TEMPORARY")},
        "schema_public": {p: q(su, "SELECT has_schema_privilege('public', 'public', :p)", p=p)[0][0] for p in ("USAGE", "CREATE")},
        "twin_relations_with_any_privilege": q(su, """SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'S') AND c.relowner = (SELECT oid FROM pg_roles WHERE rolname = 'twin_owner')
              AND has_table_privilege('public', c.oid, 'SELECT')""")[0][0],
        "twin_functions_executable": q(su, """SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
            WHERE n.nspname = 'public' AND p.proowner = (SELECT oid FROM pg_roles WHERE rolname = 'twin_owner')
              AND has_function_privilege('public', p.oid, 'EXECUTE')""")[0][0]}
    m["security_definer_functions"] = [{"function": f, "owner": o, "extension": e, "search_path_set": cfg} for f, o, e, cfg in q(su, """
        SELECT p.oid::regprocedure::text, pg_get_userbyid(p.proowner),
               (SELECT x.extname FROM pg_depend d JOIN pg_extension x ON x.oid = d.refobjid
                 WHERE d.objid = p.oid AND d.deptype = 'e' LIMIT 1),
               coalesce(array_to_string(p.proconfig, ','), '') LIKE '%search_path%'
          FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
         WHERE p.prosecdef AND n.nspname NOT IN ('pg_catalog', 'information_schema') ORDER BY 1""")]
    m["default_privileges"] = [{"grantor": g, "schema": s, "object_type": t, "acl": a} for g, s, t, a in q(su, """
        SELECT pg_get_userbyid(defaclrole), coalesce(defaclnamespace::regnamespace::text, '(all)'), defaclobjtype::text, defaclacl::text
          FROM pg_default_acl ORDER BY 1, 2, 3""")]
    m["row_security"] = {"tables_with_row_security": q(su, """SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                                                              WHERE n.nspname = 'public' AND c.relrowsecurity""")[0][0],
                         "tables_forced": q(su, """SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                                                   WHERE n.nspname = 'public' AND c.relforcerowsecurity""")[0][0],
                         "policies": q(su, "SELECT count(*) FROM pg_policy")[0][0]}
    m["row_security_policies"] = [{"table": t, "policy": p, "command": c, "roles": r, "using": u} for t, p, c, r, u in q(su, """
        SELECT c.relname, p.polname, p.polcmd::text,
               ARRAY(SELECT CASE WHEN x = 0 THEN 'public' ELSE pg_get_userbyid(x) END FROM unnest(p.polroles) x ORDER BY 1)::text,
               pg_get_expr(p.polqual, p.polrelid) FROM pg_policy p JOIN pg_class c ON c.oid = p.polrelid ORDER BY 1, 2""")]
    # 0021: a committed request, then the read — the reviewer is the database-verified assertion's, never an argument
    m["restricted_read_executable_by"] = [r for r in roles + ("public",) if q(su, """SELECT coalesce(has_function_privilege(:r,
        to_regprocedure('twin_restricted_read(uuid,date,timestamptz)'), 'EXECUTE'), false)
        AND coalesce(has_function_privilege(:r, to_regprocedure('twin_restricted_read_request(text,text,text,text)'), 'EXECUTE'),
                     false)""", r=r)[0][0]]
    m["spoofable_restricted_read_exists"] = q(su, """SELECT to_regprocedure(
        'twin_restricted_read(text,text,text,text,text,text,date,timestamptz)') IS NOT NULL""")[0][0]
    m["views"] = [{"view": v, "owner": o, "options": opt} for v, o, opt in q(su, """
        SELECT c.relname, pg_get_userbyid(c.relowner), coalesce(c.reloptions::text, '') FROM pg_class c
          JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public' AND c.relkind = 'v' AND c.relname LIKE 'v\\_%' ORDER BY 1""")]
    # role by table / view: every relation of the twin with what each role may do to it (r SELECT, a INSERT, w UPDATE,
    # d DELETE, D TRUNCATE) — the matrix the owner's access-policy decision (OD-12) is taken on
    m["relations"] = {}
    for rel, kind in q(su, """SELECT c.relname, c.relkind::text FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                               WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v')
                                 AND c.relowner = (SELECT oid FROM pg_roles WHERE rolname = 'twin_owner') ORDER BY 1"""):
        m["relations"][rel] = {"kind": "view" if kind == "v" else "table", "roles": {}}
    for role in roles + ("public",):
        for rel, r_, a_, w_, d_, t_ in q(su, """
                SELECT c.relname, has_table_privilege(:r, c.oid, 'SELECT'), has_table_privilege(:r, c.oid, 'INSERT'),
                       has_table_privilege(:r, c.oid, 'UPDATE'), has_table_privilege(:r, c.oid, 'DELETE'),
                       has_table_privilege(:r, c.oid, 'TRUNCATE')
                  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                 WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v')
                   AND c.relowner = (SELECT oid FROM pg_roles WHERE rolname = 'twin_owner')""", r=role):
            m["relations"][rel]["roles"][role] = ("r" if r_ else "") + ("a" if a_ else "") + ("w" if w_ else "") + \
                ("d" if d_ else "") + ("D" if t_ else "")
    # privileges granted on single COLUMNS (none are expected: access is decided per table)
    m["column_level_grants"] = q(su, """SELECT count(*) FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public' AND a.attacl IS NOT NULL""")[0][0]
    # where a restricted (dwelling) record lives: the relations that hold or expose its rows, with their columns
    m["restricted_record_relations"] = {}
    for rel in RESTRICTED_RELATIONS:
        m["restricted_record_relations"][rel] = {
            "columns": [c for (c,) in q(su, """SELECT a.attname::text FROM pg_attribute a WHERE a.attrelid = CAST(:t AS regclass)
                                               AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum""", t=rel)],
            "select": sorted(role for role in roles if "r" in m["relations"][rel]["roles"][role]),
            "row_security": q(su, """SELECT CASE WHEN c.relkind = 'v' THEN 'view of forced tables'
                                                 WHEN c.relrowsecurity AND c.relforcerowsecurity THEN 'enabled, forced'
                                                 WHEN c.relrowsecurity THEN 'enabled' ELSE 'none' END
                                       FROM pg_class c WHERE c.oid = CAST(:t AS regclass)""", t=rel)[0][0],
            "write": {role: m["relations"][rel]["roles"][role].replace("r", "") for role in roles
                      if m["relations"][rel]["roles"][role].replace("r", "")}}
    return m


# Relations in which a dwelling (a restricted record) has a row, or through which one is exposed.
RESTRICTED_RELATIONS = ("asset", "asset_registration", "asset_hierarchy", "asset_geometry_version", "attribute_assertion",
                        "asset_xref", "asset_lineage", "wsp_identity_ledger", "v_asset_current_geometry", "v_attribute_current",
                        "restricted_access_audit")


def test_the_role_and_privilege_matrix_is_what_the_role_model_says(ops):
    su = ops.db.superuser()
    try:
        m = privilege_matrix(su)
    finally:
        su.dispose()
    out = os.environ.get("TWIN_PRIVILEGE_MATRIX_OUT", "").strip()
    if out:
        with open(out, "w") as f:
            json.dump(m, f, indent=1, default=str)
    R = m["roles"]
    # no service credential is a superuser, creates roles or databases, replicates, or is a member of anything
    for role in RUNTIME:
        r = R[role]
        assert not (r["superuser"] or r["createrole"] or r["createdb"] or r["replication"] or r["bypassrls"]), role
        assert r["member_of"] == [] and r["can_set_role_to"] == [], role                  # no SET ROLE, to anything
        assert r["schema_public"] == {"USAGE": True, "CREATE": False}, role
        assert r["database"] == {"CONNECT": True, "CREATE": False, "TEMPORARY": False}, role
        assert r["functions_owned"] == 0 and r["relations"]["tables"]["owned"] == 0 and r["relations"]["views"]["owned"] == 0, role
        t = r["relations"]["tables"]
        assert (t["truncate"], t["references"], t["trigger"]) == (0, 0, 0), role          # nobody truncates or attaches triggers
    # twin_api: SELECT and nothing else — no write, no sequence
    api_t = R["twin_api"]["relations"]["tables"]
    assert (api_t["insert"], api_t["update"], api_t["delete"]) == (0, 0, 0) and R["twin_api"]["sequences_usage_or_update"] == 0
    assert R["twin_api"]["insert_tables"] == []
    # twin_reviewer: INSERT into exactly ONE table (0021: the audit of restricted reads is written by the audited-read
    # functions, with the verified reviewer — the credential cannot write an audit row naming anyone); no UPDATE /
    # DELETE; no sequence. (It holds SELECT on the same tables as twin_api: row security decides the rows.)
    rev_t = R["twin_reviewer"]["relations"]["tables"]
    assert R["twin_reviewer"]["insert_tables"] == ["adjudication_request"]
    assert (rev_t["update"], rev_t["delete"]) == (0, 0) and R["twin_reviewer"]["sequences_usage_or_update"] == 0
    # … except the three restricted-read tables, which neither reads: the original bytes of a contributed file (M7),
    # since 0018 (OD-12 (b)) the audit of restricted reads, and since 0021 the committed restricted-read requests
    # (twin 0026, M10: two more — the Owner's grants to read C4 infrastructure and the committed requests of such reads;
    # twin 0027, M10: two more — the verified Owner decisions and the links of C4 dam-internal components to their dam)
    # twin 0028, M12: three more — the ownership links, the owner submissions and the BIM products (owner-controlled, C2 / C3))
    assert rev_t["select"] == api_t["select"] == rev_t["total"] - 10 == api_t["total"] - 10
    # twin_contributor (M7): INSERT into exactly its two tables; no UPDATE / DELETE; no sequence. Until twin 0022 it
    # held "the same reads" as twin_api (83 of 86 tables, every view, every sequence's state). Now it reads FOUR tables
    # — the two readiness records, and (rows of the verified session only: row security) its submissions and its
    # designation — no view, no sequence, and nothing by default on a table a future migration creates.
    con_t = R["twin_contributor"]["relations"]["tables"]
    assert R["twin_contributor"]["insert_tables"] == ["contribution_original", "contribution_submission"]
    assert (con_t["update"], con_t["delete"]) == (0, 0) and R["twin_contributor"]["sequences_usage_or_update"] == 0
    assert R["twin_contributor"]["select_relations"] == ["contribution_submission", "twin_database_identity",
                                                         "twin_operator_designation", "twin_schema_migrations"]
    # (the counts of the matrix include what PostGIS itself installs and PUBLIC reads — spatial_ref_sys and its two
    # catalogue views: the contribution credential reads 4 of the twin's tables + that one, and NONE of the twin's views)
    api_v, con_v = R["twin_api"]["relations"]["views"], R["twin_contributor"]["relations"]["views"]
    assert con_t["select"] == 4 + 1 and len(m["views"]) >= 18
    assert con_v["select"] == api_v["select"] - len(m["views"]) == con_v["total"] - len(m["views"])
    assert R["twin_contributor"]["sequences_select"] == 0 and R["twin_api"]["sequences_select"] > 0
    assert api_t["select"] > 80 and api_v["select"] == api_v["total"]
    # twin_worker: writes rows (the triggers decide which); owns and administers nothing
    assert R["twin_worker"]["relations"]["tables"]["insert"] > 0
    # the only role that bypasses row security is the backup role; the only membership is migrator → owner
    assert [n for n, r in R.items() if r["bypassrls"]] == ["twin_backup"]
    assert {n: r["member_of"] for n, r in R.items() if r["member_of"]} == {"twin_migrator": ["twin_owner"]}
    assert R["twin_migrator"]["inherit"] is False                                         # … and only through SET ROLE
    assert R["twin_owner"]["login"] is False
    # PUBLIC: nothing in the database, nothing on a twin relation. It CAN execute the twin's functions (PostgreSQL's
    # default) — they are SECURITY INVOKER, so they do only what the caller's own privileges and row security allow …
    assert m["public"]["database"] == {"CONNECT": False, "CREATE": False, "TEMPORARY": False}
    assert m["public"]["schema_public"]["CREATE"] is False and m["public"]["twin_relations_with_any_privilege"] == 0
    assert m["public"]["twin_functions_executable"] > 0
    # … all but ONE: SECURITY DEFINER code of the twin is exactly the audited dwelling read of 0018 — owned by the
    # owner, search_path pinned, executable by twin_reviewer alone. The other ones belong to the PostGIS extension.
    # M7 security hardening: the database assertion verifier (schema pe_auth) — owned by the NOLOGIN twin_verifier,
    # search_path pinned, the only SECURITY DEFINER code outside the schema's own (ops/db/assertions.py; its EXECUTE
    # grants and the rest of its audit: assertions.findings, part of P.audit)
    verifier = [f for f in m["security_definer_functions"] if f["function"].startswith("pe_auth.")]
    assert sorted(f["function"] for f in verifier) == ["pe_auth.claims(text)", "pe_auth.clear()",
                                                        "pe_auth.establish(text,text,text)", "pe_auth.key_status(text)"]
    assert all(f["owner"] == "twin_verifier" and f["search_path_set"] for f in verifier), verifier
    own = [f for f in m["security_definer_functions"] if f["extension"] is None and f not in verifier]
    assert sorted(own, key=lambda f: f["function"]) == [
        # twin 0028 (M12): the audited owner path of building condition and owner BIM — the verified session + an ownership link
        *({"function": f, "owner": "twin_owner", "extension": None, "search_path_set": True}
          for f in ("twin_bim_record(text,jsonb,text)", "twin_bim_withdraw(text,uuid,text,text)",
                    "twin_condition_owner_attest(text,text,text,integer,boolean,text)",
                    "twin_condition_read(text,text,text,text)", "twin_condition_submit(text,jsonb,text)")),
        # twin 0026 (M10): the audited read of C4 infrastructure — a committed request, then the read
        {"function": "twin_infrastructure_read(uuid)", "owner": "twin_owner", "extension": None, "search_path_set": True},
        {"function": "twin_infrastructure_read_request(jsonb,text,text)", "owner": "twin_owner", "extension": None,
         "search_path_set": True},
        {"function": "twin_restricted_read(uuid,date,timestamp with time zone)", "owner": "twin_owner", "extension": None,
         "search_path_set": True},
        {"function": "twin_restricted_read_request(text,text,text,text)", "owner": "twin_owner", "extension": None,
         "search_path_set": True}], own
    assert all(f["extension"] == "postgis" for f in m["security_definer_functions"] if f not in own and f not in verifier)
    assert sorted(m["restricted_read_executable_by"]) == ["twin_owner", "twin_reviewer"]  # the owner owns it; PUBLIC: no
    assert m["spoofable_restricted_read_exists"] is False                                # 0018's reader is dropped
    # future objects created by the owner: the same rights as today's (a new table is readable by the API role,
    # writable by the worker) — nothing to PUBLIC, nothing for functions or types
    acl = {(d["grantor"], d["object_type"]): d["acl"] for d in m["default_privileges"]}
    assert set(acl) == {("twin_owner", "r"), ("twin_owner", "S")}
    assert "twin_api=r/" in acl[("twin_owner", "r")] and "twin_worker=arwd/" in acl[("twin_owner", "r")]
    assert "=r/twin_owner" in acl[("twin_owner", "r")] and not acl[("twin_owner", "r")].startswith("{=")      # no PUBLIC entry
    assert "twin_reviewer=r/" in acl[("twin_owner", "r")]
    assert all("twin_contributor" not in a for a in acl.values())        # 0022: nothing by default for the contribution credential
    # 0018: the eight dwelling-bearing tables have row security, FORCED, with three policies each. 0022: two more
    # tables — the ones the contribution credential still reads — have row security (enabled, not forced: no
    # restricted credential holds a view) with five policies; the contributor's two are bound to the verified session.
    # Nothing else has.
    # (twin 0026, M10: + the infrastructure register — enabled and forced, three policies — and ONE restrictive policy
    # on each of asset and wsp_identity_ledger: 11 tables, 9 forced, 29 + 3 + 2 = 34 policies; twin 0027, M10: + the
    # generalised public cells and the source observations — enabled and forced, three policies each: 13, 11, 40)
    assert m["row_security"] == {"tables_with_row_security": 13, "tables_forced": 11, "policies": 41}   # (+1: twin 0028's RESTRICTIVE attribute_assertion_condition)
    mine = {(p["table"], p["policy"]): p for p in m["row_security_policies"] if p["table"] in ("contribution_submission",
                                                                                               "twin_operator_designation")}
    assert {k: (p["command"], p["roles"]) for k, p in mine.items()} == {
        ("contribution_submission", "contribution_submission_filer"): ("*", "{twin_contributor}"),
        ("contribution_submission", "contribution_submission_registrar"): ("*", "{twin_worker}"),
        ("contribution_submission", "contribution_submission_readers"): ("r", "{twin_api,twin_reviewer}"),
        ("twin_operator_designation", "twin_operator_designation_filer"): ("r", "{twin_contributor}"),
        ("twin_operator_designation", "twin_operator_designation_readers"): ("r", "{twin_api,twin_reviewer,twin_worker}")}
    assert all("twin_verified_session()" in p["using"] for k, p in mine.items() if k[1].endswith("_filer"))
    # role by table: nothing is granted on single columns, nothing to PUBLIC. The service credentials keep table-level
    # SELECT on the relations that hold a restricted (dwelling) record — the ROWS are decided by row security (the
    # tests below) — except the audit of restricted reads, which only the worker and the backup read
    assert m["column_level_grants"] == 0
    assert all(rel["roles"]["public"] == "" for rel in m["relations"].values())
    for rel, info in m["restricted_record_relations"].items():
        if rel == "restricted_access_audit":
            assert set(info["select"]) & {"twin_api", "twin_reviewer", "twin_contributor"} == set(), info
            assert "twin_worker" in info["select"] and "twin_backup" in info["select"]
        else:
            assert {"twin_api", "twin_reviewer", "twin_worker"} <= set(info["select"]), rel
            assert "twin_contributor" not in info["select"], rel                 # 0022: it reads no registry relation
            assert info["row_security"] in ("enabled, forced", "view of forced tables"), (rel, info["row_security"])
        assert "twin_api" not in info["write"], rel
    assert "twin_reviewer" not in m["restricted_record_relations"]["restricted_access_audit"]["write"]       # 0021


def test_no_service_credential_can_become_another_role_or_escape_its_rights(ops):
    db = ops.db
    engines = {"twin_api": db.api(), "twin_reviewer": reviewer_engine(db), "twin_worker": db.worker()}
    db_su = db.superuser()
    try:
        for name, eng in engines.items():
            for target in ("twin_owner", "twin_worker", "twin_migrator", "twin_backup", "twin_reviewer", "twin_api", "pgtest"):
                if target != name:
                    refused(eng, f'SET ROLE "{target}"', "permission denied to set role")
            refused(eng, "SET SESSION AUTHORIZATION twin_owner", "permission denied")
            refused(eng, "CREATE TEMPORARY TABLE scratch (x int)", "permission denied")
            refused(eng, "CREATE TABLE public.scratch (x int)", "permission denied")
            refused(eng, "CREATE FUNCTION public.f() RETURNS int LANGUAGE sql AS 'SELECT 1'", "permission denied")
            refused(eng, "CREATE SCHEMA mine", "permission denied")
            refused(eng, "ALTER TABLE asset DISABLE TRIGGER ALL", "must be owner")
            # a grant by a role without the grant option is not an error in PostgreSQL (a warning) — it grants nothing
            with eng.begin() as c:
                c.execute(text("GRANT SELECT ON asset TO PUBLIC"))
                c.execute(text("GRANT ALL ON asset TO twin_api"))
            assert q(db_su, "SELECT has_table_privilege('public', 'asset', 'SELECT'), has_table_privilege('twin_api', 'asset', 'INSERT')") \
                == [(False, False)], name
            refused(eng, "COPY asset TO PROGRAM 'cat'", "must be superuser|permission denied|pg_execute_server_program")
            refused(eng, "SELECT pg_read_file('/etc/hostname')", "permission denied")
            refused(eng, "SELECT set_config('session_replication_role', 'replica', false)", "permission denied")
        # the read credential and the reviewer credential cannot touch an identity, a proposal or a decision
        for name in ("twin_api", "twin_reviewer"):
            for sql in ("UPDATE asset SET status = 'retired'", "DELETE FROM asset", "INSERT INTO asset_lineage DEFAULT VALUES",
                        "UPDATE match_proposal SET band = 'auto_match_band'", "DELETE FROM adjudication_request",
                        "UPDATE adjudication_request SET outcome = 'same'", "INSERT INTO identity_adjudication DEFAULT VALUES",
                        "TRUNCATE restricted_access_audit", "DELETE FROM restricted_access_audit",
                        "UPDATE restricted_access_audit SET reason = 'x'", "SELECT nextval(pg_get_serial_sequence('asset_lineage', 'event_seq'))"):
                refused(engines[name], sql, "permission denied")
    finally:
        for e in (*engines.values(), db_su):
            e.dispose()


# ---- dwellings -------------------------------------------------------------------------------------------------------
def real_provenance(db) -> str:
    """A provenance record that does NOT rest on simulation (an external reference) — a test row, about no person."""
    w = db.worker()
    try:
        with w.begin() as c:
            gen = c.execute(text("""
                INSERT INTO dataset_generation (source_system, external_generation_id, manifest_sha256, manifest_schema_version,
                                                created_at, producer, origin_summary, manifest)
                VALUES ('test', 'gen-real-unit', repeat('0', 64), 0, now(), '{"tool": "test"}', '{external_reference}', '{"fixture": true}')
                RETURNING generation_uid::text""")).scalar()
            source = c.execute(text("SELECT source_id FROM data_source ORDER BY 1 LIMIT 1")).scalar()
            return c.execute(text("""
                INSERT INTO provenance (generation_uid, scope, layer, origin_class, basis_origins, source_id, source_classification,
                                        method, limitations)
                VALUES (CAST(:g AS uuid), 'test:real-unit', 'units', 'external_reference', '{external_reference}', :s, 'reference',
                        'test fixture', '{}') RETURNING provenance_uid::text"""), {"g": gen, "s": source}).scalar()
    finally:
        w.dispose()


def dwelling(ops, building, idem: str = "privacy-dwelling-0001") -> dict:
    w = ops.worker()
    try:
        return H.register_unit(w, kind="dwelling", provenance_uid=simulated_provenance(ops.db, label=idem), basis="synthetic",
                               actor_subject="weespas-user-0042", idempotency_key=idem, parent_wsp_id=building.wsp_id,
                               attributes={"level": 3, "unit_label": "3B"}, geometry="SRID=4326;POINT(%s %s)" % point(SCENARIO["FAR"]))
    finally:
        w.dispose()


def test_a_real_dwelling_record_is_refused_until_the_owner_decides(ops):
    b = ops.admit(ops.candidate("FAR"))
    prov = real_provenance(ops.db)
    assert ops.scalar("SELECT rests_on_simulation FROM provenance WHERE provenance_uid = CAST(:p AS uuid)", p=prov) is False
    w = ops.worker()
    try:
        common = dict(provenance_uid=prov, basis="a real record", actor_subject="weespas-user-0042", parent_wsp_id=b.wsp_id)
        with pytest.raises(H.HierarchyRefused, match="a real dwelling record is not registered"):
            H.register_unit(w, kind="dwelling", idempotency_key="real-dwelling-0001", **common)
        assert ops.scalar("SELECT count(*) FROM asset WHERE kind = 'dwelling'") == 0      # nothing was written, no identity issued
        assert ops.scalar("SELECT count(*) FROM wsp_identity_ledger WHERE wsp_id LIKE 'wsp:dwl:%' OR wsp_id LIKE 'wsp:dwelling:%'") == 0
        # the same record for a kind that is not restricted is accepted: the refusal is about dwellings
        part = H.register_unit(w, kind="building_part", idempotency_key="real-part-0000001", **common)
        assert part["created"] and ops.scalar("SELECT origin_class::text FROM asset WHERE wsp_id = :w", w=part["wsp_id"]) == "external_reference"
        # a simulated dwelling (every fixture of this repository) is registered as before
        d = dwelling(ops, b)
        assert d["created"] and ops.scalar("SELECT origin_class::text FROM asset WHERE wsp_id = :w", w=d["wsp_id"]) == "simulated"
        # the application switch exists for the day the owner decides — nothing in the code base passes it, and since
        # migration 0012 passing it is not enough: the database itself refuses the record (the test below)
        with pytest.raises(H.HierarchyRefused, match="twin privacy: a real dwelling record is not admitted"):
            H.register_unit(w, kind="dwelling", idempotency_key="real-dwelling-0002", allow_real_restricted=True, **common)
        assert ops.scalar("SELECT count(*) FROM asset WHERE kind = 'dwelling' AND origin_class <> 'simulated'") == 0
        assert ops.scalar("SELECT count(*) FROM asset_registration WHERE idempotency_key = 'real-dwelling-0002'") == 0
    finally:
        w.dispose()
    from .conftest import REPO
    import subprocess
    users = subprocess.run(["git", "-C", str(REPO), "grep", "-l", "--untracked", "allow_real_restricted", "--", "*.py"], capture_output=True,
                           text=True).stdout.split()
    assert sorted(users) == ["twin/identity/hierarchy.py", "twin/tests/test_database_privilege_boundary.py"]


REAL_DWELLING_INSERTS = {
    # every way a credential with INSERT on asset could try to create a dwelling that does not rest on simulation
    "plain insert": "INSERT INTO asset (wsp_id, kind, origin_class) VALUES (twin_mint_wsp_id('dwelling'), 'dwelling', '{origin}'::data_origin)",
    "insert from a select": "INSERT INTO asset (wsp_id, kind, origin_class) SELECT twin_mint_wsp_id('dwelling'), 'dwelling', '{origin}'::data_origin",
    "several rows, one of them real": "INSERT INTO asset (wsp_id, kind, origin_class) VALUES "
                                      "(twin_mint_wsp_id('dwelling'), 'dwelling', 'simulated'), "
                                      "(twin_mint_wsp_id('dwelling'), 'dwelling', '{origin}'::data_origin)",
}
GATE = "twin privacy: a real dwelling record is not admitted"


def test_the_database_refuses_a_real_dwelling_record_whatever_the_application_passes(ops):
    """Privacy requirement PRIV-DWL-02 (docs/privacy/privacy-traceability.md): the prohibition on real dwelling records
    is enforced by the DATABASE (migration 0012), not only by register_unit(). It holds for direct SQL with the
    worker's credential, for every real origin, and no runtime credential can switch it off. It is the safe default of
    OD-12 / D-6 — NOT the access policy those decisions are about (the read gap stays pinned below)."""
    b = ops.admit(ops.candidate("FAR"))
    db = ops.db
    su, worker = db.superuser(), db.worker()
    engines = {name: db.engine(name) for name in RUNTIME}
    try:
        for origin in ("satellite_derived", "field_observation", "external_reference"):
            for name, sql in REAL_DWELLING_INSERTS.items():
                refused(worker, sql.format(origin=origin), GATE)                     # twin_worker: the only runtime writer of asset
        # the credentials that cannot write an asset at all are refused before the gate is reached — also a refusal
        for name in ("twin_api", "twin_reviewer"):
            refused(engines[name], REAL_DWELLING_INSERTS["plain insert"].format(origin="external_reference"), "permission denied")
        # COPY fires row triggers as well — and since twin 0018 PostgreSQL refuses COPY FROM into a table with row-level
        # security for every role that is subject to it (the worker is): refused before the gate is reached
        raw = worker.raw_connection()
        try:
            cur = raw.cursor()
            import io
            import psycopg2
            cur.execute("SELECT twin_mint_wsp_id('dwelling')")
            wsp = cur.fetchone()[0]
            with pytest.raises(psycopg2.Error, match=GATE + "|COPY FROM not supported with row-level security"):
                cur.copy_expert("COPY asset (wsp_id, kind, origin_class) FROM STDIN", io.StringIO(f"{wsp}\tdwelling\texternal_reference\n"))
            raw.rollback()
        finally:
            raw.close()
        assert ops.scalar("SELECT count(*) FROM asset WHERE kind = 'dwelling'") == 0          # nothing was written by any of it
        assert ops.scalar("SELECT count(*) FROM wsp_identity_ledger l WHERE NOT EXISTS (SELECT 1 FROM asset a WHERE a.wsp_id = l.wsp_id)") == 0

        # an asset cannot BECOME a real dwelling afterwards: kind and origin are fixed at the insert (trg_asset_guard, 0002)
        d = dwelling(ops, b)
        refused(worker, "UPDATE asset SET origin_class = 'external_reference' WHERE wsp_id = :w", "twin", w=d["wsp_id"])
        refused(worker, "UPDATE asset SET kind = 'dwelling' WHERE wsp_id = :w", "twin", w=b.wsp_id)

        # no runtime credential can remove, disable or step around the gate
        for name, eng in engines.items():
            refused(eng, "ALTER TABLE asset DISABLE TRIGGER trg_asset_real_dwelling_gate", "must be owner")
            refused(eng, "DROP TRIGGER trg_asset_real_dwelling_gate ON asset", "must be owner")
            refused(eng, "CREATE OR REPLACE FUNCTION twin_real_dwelling_gate() RETURNS trigger LANGUAGE plpgsql AS "
                         "'BEGIN RETURN NEW; END'", "must be owner|permission denied")
            refused(eng, "SELECT set_config('session_replication_role', 'replica', false)", "permission denied")
            refused(eng, "SET ROLE twin_owner", "permission denied to set role")
        # the trigger is an ordinary, always-on row trigger owned by the schema owner; the function is not SECURITY DEFINER
        assert q(su, """SELECT t.tgenabled::text, p.prosecdef, pg_get_userbyid(c.relowner), pg_get_userbyid(p.proowner)
                          FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_proc p ON p.oid = t.tgfoid
                         WHERE t.tgname = 'trg_asset_real_dwelling_gate'""") == [("O", False, "twin_owner", "twin_owner")]

        # a database without the gate is not a ready twin database: the start-up check of every runtime credential says so
        from PE.twin import schema_check
        for name, eng in engines.items():
            with eng.connect() as c:
                assert schema_check.ready(c, db.model) == [], name
        with su.begin() as c:
            c.execute(text("ALTER TABLE asset DISABLE TRIGGER trg_asset_real_dwelling_gate"))
        try:
            for name, eng in engines.items():
                with eng.connect() as c:
                    found = schema_check.ready(c, db.model)
                assert found == ["guard trg_asset_real_dwelling_gate on asset is DISABLED (tgenabled=D)"], (name, found)
        finally:
            with su.begin() as c:
                c.execute(text("ALTER TABLE asset ENABLE TRIGGER trg_asset_real_dwelling_gate"))

        # what is allowed still works: simulated dwellings, and real units of the kinds that are not restricted
        again = dwelling(ops, b, "privacy-dwelling-0003")
        assert again["created"]
        part = H.register_unit(worker, kind="building_part", idempotency_key="real-part-gate-0001", provenance_uid=real_provenance(db),
                               basis="a real record", actor_subject="weespas-user-0042", parent_wsp_id=b.wsp_id)
        assert part["created"]
    finally:
        for e in (*engines.values(), su, worker):
            e.dispose()


PATHS = {
    "direct": "SELECT count(*) FROM asset WHERE kind = 'dwelling'",
    "by identifier": "SELECT count(*) FROM asset WHERE wsp_id = :w",
    "registration": "SELECT count(*) FROM asset_registration WHERE kind = 'dwelling'",
    "relation": "SELECT count(*) FROM asset_hierarchy WHERE access_class = 'restricted'",
    "join to the building": "SELECT count(*) FROM asset_hierarchy h JOIN asset c ON c.asset_uid = h.child_uid WHERE c.wsp_id = :w",
    "geometry": "SELECT count(*) FROM asset_geometry_version v JOIN asset s ON s.asset_uid = v.asset_uid WHERE s.wsp_id = :w",
    "spatial function": """SELECT count(*) FROM asset_geometry_version v JOIN asset s ON s.asset_uid = v.asset_uid
                            WHERE s.kind = 'dwelling' AND ST_DWithin(v.geom::geography, ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography, 5)""",
    "view of current geometry": "SELECT count(*) FROM v_asset_current_geometry g JOIN asset s USING (asset_uid) WHERE s.wsp_id = :w",
    "attributes": "SELECT count(*) FROM attribute_assertion a JOIN asset s ON s.asset_uid = a.asset_uid WHERE s.wsp_id = :w",
    "view of current attributes": "SELECT count(*) FROM v_attribute_current a JOIN asset s USING (asset_uid) WHERE s.wsp_id = :w",
    "issuance ledger": "SELECT count(*) FROM wsp_identity_ledger WHERE wsp_id = :w",
}


def reads(engine, wsp_id: str) -> dict:
    lon, lat = point(SCENARIO["FAR"])
    return {name: q(engine, sql, w=wsp_id, lon=lon, lat=lat)[0][0] for name, sql in PATHS.items()}


# What a non-restricted row of each row-security table is, as the SUPERUSER counts it (it bypasses row security):
# the rows the API's credential must still read, exactly.
PUBLIC_ROWS = {
    "asset": "SELECT count(*) FROM asset WHERE kind <> 'dwelling'",
    "asset_registration": "SELECT count(*) FROM asset_registration WHERE access_class = 'public'",
    "asset_hierarchy": "SELECT count(*) FROM asset_hierarchy WHERE access_class = 'public'",
    "asset_geometry_version": "SELECT count(*) FROM asset_geometry_version t JOIN asset a USING (asset_uid) WHERE a.kind <> 'dwelling'",
    "attribute_assertion": "SELECT count(*) FROM attribute_assertion t JOIN asset a USING (asset_uid) WHERE a.kind <> 'dwelling'",
    "asset_xref": "SELECT count(*) FROM asset_xref t JOIN asset a USING (asset_uid) WHERE a.kind <> 'dwelling'",
    "asset_lineage": "SELECT count(*) FROM asset_lineage l WHERE NOT EXISTS (SELECT 1 FROM asset a WHERE a.asset_uid = ANY (l.from_assets || "
                     "l.to_assets) AND a.kind = 'dwelling')",
    "wsp_identity_ledger": "SELECT count(*) FROM wsp_identity_ledger WHERE kind <> 'dwelling'",
}


def copy_out(engine, sql: str) -> str:
    raw = engine.raw_connection()
    try:
        import io
        buf = io.StringIO()
        raw.cursor().copy_expert(f"COPY ({sql}) TO STDOUT", buf)
        raw.rollback()
        return buf.getvalue()
    finally:
        raw.close()


def views(su) -> list[str]:
    return [v for (v,) in q(su, "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                                "WHERE n.nspname = 'public' AND c.relkind = 'v' AND c.relname LIKE 'v\\_%' ORDER BY 1")]


def test_the_database_hides_a_dwelling_from_every_service_credential_but_the_worker(api):
    """PRIV-DWL-03, enforced (twin 0018). Until 2026-12-05 this test pinned the KNOWN GAP: the API hid a dwelling
    and its own read credential read it straight from the database on every path below. Now the database decides
    what the API decides: twin_api and twin_reviewer read 0 dwelling rows on every path — tables, joins, the owner's
    views, spatial and application functions, COPY — while buildings read exactly as before, the worker reads
    everything it needs, and the backup role dumps everything. twin_contributor (which until twin 0022 was the third
    credential in that loop, reading buildings like the API) is now refused on every one of those relations."""
    s = setup_scenarios(api.ops)
    d = dwelling(api.ops, s["assets"]["FAR"])
    building = s["assets"]["FAR"].wsp_id
    db = api.ops.db
    su, worker, backup, review, contrib = db.superuser(), db.worker(), db.engine("twin_backup"), reviewer_engine(db), db.engine("twin_contributor")
    restricted = {"twin_api": api.read_engine, "twin_reviewer": review}
    try:
        uid = q(su, "SELECT asset_uid::text FROM asset WHERE wsp_id = :w", w=d["wsp_id"])[0][0]
        secrets = (uid, d["wsp_id"])
        # the API, as before: a user learns nothing; a reviewer must state a reason; nothing was recorded
        assert api.client.get(f"/v1/assets/{d['wsp_id']}", headers=api.user()).status_code == 404
        assert api.client.get(f"/v1/assets/{d['wsp_id']}", headers=api.staff()).status_code == 400
        lon, lat = point(SCENARIO["FAR"])
        found = api.client.get("/v1/assets", headers=api.user(), params={"lon": lon, "lat": lat, "radius_m": 50}).json()
        assert d["wsp_id"] not in [f["wsp_id"] for f in found["features"]]
        assert api.ops.scalar("SELECT count(*) FROM restricted_access_audit") == 0

        # the database, with each credential of the API: every path returns nothing
        for name, eng in restricted.items():
            assert reads(eng, d["wsp_id"]) == {p: 0 for p in PATHS}, name
            assert q(eng, "SELECT count(*) FROM asset_hierarchy h JOIN asset b ON b.asset_uid = h.parent_uid WHERE b.wsp_id = :w "
                          "AND h.access_class = 'restricted'", w=building) == [(0,)], name
            # every view of the schema — the owner's views read under the policies of their owner, for this caller
            for v in views(su):
                body = "\n".join(r[0] for r in q(eng, f"SELECT to_jsonb(x)::text FROM {v} x"))
                assert not any(x in body for x in secrets), (name, v)
            # COPY … TO STDOUT of every row-security table and both dwelling views
            for t in (*PUBLIC_ROWS, "v_asset_current_geometry", "v_attribute_current"):
                assert not any(x in copy_out(eng, f"SELECT * FROM {t}") for x in secrets), (name, t)
            # application functions with every switch on: the database decides, not the argument
            with eng.connect() as c:
                assert all(ch["child_kind"] != "dwelling" for ch in H.children(c, building, include_restricted=True)), name
                assert H.restricted_children_exist(c, building) is False, name
                c.rollback()
            # a predicate that would reveal the row through an error is evaluated after the policy: no error
            assert q(eng, "SELECT count(*) FROM asset WHERE wsp_id = :w AND 1 / (length(kind) - length(kind)) = 1", w=d["wsp_id"]) == [(0,)]
            # the credential cannot switch the filter off or step around it
            refused(eng, "SET row_security = off; SELECT count(*) FROM asset", "query would be affected by row-level security policy")
            refused(eng, "SET ROLE twin_worker", "permission denied to set role")
            refused(eng, "ALTER TABLE asset DISABLE ROW LEVEL SECURITY", "must be owner")
            refused(eng, "ALTER TABLE asset NO FORCE ROW LEVEL SECURITY", "must be owner")
            refused(eng, "DROP POLICY asset_public ON asset", "must be owner")
            refused(eng, "CREATE POLICY open ON asset USING (true)", "must be owner")
            refused(eng, "SELECT count(*) FROM restricted_access_audit", "permission denied")       # who read what, and why
            # … and buildings read exactly as before: every non-restricted row of every table
            for t, sql in PUBLIC_ROWS.items():
                assert q(eng, f"SELECT count(*) FROM {t}") == q(su, sql), (name, t)
            assert q(eng, "SELECT count(*) FROM asset WHERE wsp_id = :w", w=building) == [(1,)]
        # twin 0022: the contribution credential reads NONE of it — not a dwelling, not a building: every path, every
        # row-security table, every view and COPY is refused before a row is considered
        for name, sql in PATHS.items():
            refused(contrib, sql, "permission denied", w=d["wsp_id"], lon=lon, lat=lat)
        for t in (*PUBLIC_ROWS, *views(su)):
            refused(contrib, f"SELECT count(*) FROM {t}", "permission denied")
            with pytest.raises(Exception, match="permission denied"):
                copy_out(contrib, f"SELECT * FROM {t}")
        refused(contrib, "SELECT count(*) FROM restricted_access_audit", "permission denied")
        refused(contrib, "SET ROLE twin_worker", "permission denied to set role")
        refused(contrib, "ALTER TABLE asset DISABLE ROW LEVEL SECURITY", "must be owner")
        # every function of the twin but the audited read runs with the CALLER's rights (row security applies inside)
        # (twin 0026, M10: the audited read of C4 infrastructure is the same kind of exception — exactly these four, no other)
        assert sorted(q(su, """SELECT array_agg(p.proname::text ORDER BY 1) FROM pg_proc p WHERE p.pronamespace = 'public'::regnamespace AND p.prosecdef
                          AND NOT EXISTS (SELECT 1 FROM pg_depend x WHERE x.objid = p.oid AND x.deptype = 'e')""")[0][0]) \
            == ["twin_bim_record", "twin_bim_withdraw", "twin_condition_owner_attest", "twin_condition_read", "twin_condition_submit",   # twin 0028, M12: the audited owner path
                "twin_infrastructure_read", "twin_infrastructure_read_request", "twin_restricted_read", "twin_restricted_read_request"]

        # the worker (registration, matching, lifecycle, publication) reads every row, as the superuser counts them
        assert all(n >= 1 for n in reads(worker, d["wsp_id"]).values())
        for t in PUBLIC_ROWS:
            assert q(worker, f"SELECT count(*) FROM {t}") == q(su, f"SELECT count(*) FROM {t}"), t
        again = dwelling(api.ops, s["assets"]["FAR"], "privacy-dwelling-0002")          # … and still registers (simulated only)
        assert again["created"] and reads(api.read_engine, again["wsp_id"])["direct"] == 0

        # the backup role: BYPASSRLS (a dump is complete), SELECT only, not a credential of the API or the worker
        assert q(backup, "SELECT count(*) FROM asset WHERE kind = 'dwelling'") == [(2,)]
        with backup.begin() as c:
            c.execute(text("SET row_security = off"))                                     # what pg_dump does
            assert c.execute(text("SELECT count(*) FROM asset WHERE kind = 'dwelling'")).scalar() == 2
        for sql in ("INSERT INTO restricted_access_audit (subject, role, action, reason, request_id) VALUES ('x', 'x', 'x', 'xxx', 'x')",
                    "UPDATE asset SET status = 'retired' WHERE kind = 'dwelling'", "DELETE FROM asset_hierarchy",
                    "SELECT twin_restricted_read_request(:w, 'asset', 'backup', 'req-backup-0001')"):
            refused(backup, sql, "permission denied", w=d["wsp_id"])
        from PE.twin import schema_check
        from PE.twin.api.app import verify_credentials
        assert any("bypass row security" in x for x in verify_credentials(backup, None)), "the API refuses the backup credential"
        with backup.connect() as c:
            assert "twin_backup has BYPASSRLS" in schema_check.ready(c, db.model)            # … and so does every runtime
    finally:
        for e in (su, worker, backup, review, contrib):
            e.dispose()


def test_a_reviewer_reads_a_dwelling_only_through_the_audited_function_and_the_api_agrees(api):
    """The reviewer's path (twin 0018): the API's read credential cannot read a dwelling any more, so a granted
    reviewer's read goes through twin_restricted_read() on the reviewer credential — the audit row and the data in
    one transaction. What the API serves is what the function returns; a refused read leaves no row."""
    s = setup_scenarios(api.ops)
    d = dwelling(api.ops, s["assets"]["FAR"])
    reason = {"X-Access-Reason": "checking a unit report (synthetic)"}
    count = lambda: api.ops.scalar("SELECT count(*) FROM restricted_access_audit")      # noqa: E731
    r = api.client.get(f"/v1/assets/{d['wsp_id']}", headers={**api.staff(), **reason, "X-Request-ID": "req-agree-0001"})
    assert r.status_code == 200 and r.json()["wsp_id"] == d["wsp_id"] and r.json()["kind"] == "dwelling"
    # 0021: the committed request, then the read — each attributed to the VERIFIED reviewer
    assert api.ops.rows("SELECT subject, role, action, reason, request_id, recorded_by FROM restricted_access_audit "
                        "ORDER BY at") == [
        ("weespas-user-0042", "staff", "asset.read_requested", reason["X-Access-Reason"], "req-agree-0001", "twin_reviewer"),
        ("weespas-user-0042", "staff", "asset.read_restricted", reason["X-Access-Reason"], "req-agree-0001", "twin_reviewer")]
    review = reviewer_engine(api.ops.db)
    try:
        doc = restricted_read(review, d["wsp_id"], "asset", "cross-check", "req-agree-0002", "weespas-user-0042", "staff")
        body = r.json()
        for k in ("wsp_id", "kind", "status", "origin_class", "geometry_version", "geometry", "open_source_references", "geometry_versions"):
            assert body[k] == doc["data"][k], k
        assert count() == 4
        # with the grant withdrawn the API answers 404 and calls nothing; the database would refuse no-reason calls anyway
        assert api.client.get(f"/v1/assets/{d['wsp_id']}", headers=api.user()).status_code == 404
        assert api.client.get(f"/v1/assets/{d['wsp_id']}", headers=api.staff()).status_code == 400
        assert count() == 4
    finally:
        review.dispose()


def restricted_read(engine, wsp_id: str, section: str, reason: str, request_id: str, subject: str, role: str, **window):
    """A reviewer's restricted read exactly as the API makes it (twin 0021): on the reviewer credential, presenting the
    session authority's database assertion, a COMMITTED request, then the read in a second transaction."""
    from PE.ops.db import assertions as A
    from .conftest import twin_assertion
    token = twin_assertion(subject, role)
    with engine.begin() as c:
        A.establish(c, token, A.AUD_TWIN)
        req = c.execute(text("SELECT twin_restricted_read_request(:w, :s, :r, :i)"),
                        {"w": wsp_id, "s": section, "r": reason, "i": request_id}).scalar()
    if req is None:
        return None
    with engine.begin() as c:
        A.establish(c, token, A.AUD_TWIN)
        return c.execute(text("SELECT twin_restricted_read(:q, :v, :k)"),
                         {"q": req, "v": window.get("valid_at"), "k": window.get("known_at")}).scalar()
