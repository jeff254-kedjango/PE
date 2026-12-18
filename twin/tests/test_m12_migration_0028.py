"""Migration 0028 (M12 building condition, 2026-12-17) on throwaway clusters: it is additive, a fresh install is ready
and audited, an upgrade 27 → 28 preserves every identity and assertion and what the API's credential could read, the
readiness check and the privilege audit notice each protection that is taken away, checksums. Every record is SYNTHETIC;
no standing database is touched."""
from __future__ import annotations

import hashlib
import re
import subprocess

import pytest
from sqlalchemy import text

from PE.ops.db import privileges as P
from PE.twin import migrate as M
from PE.twin import schema_check

from . import m12_support as S
from .conftest import REPO

MIG = REPO / "twin" / "migrations"
M27, M28 = MIG / "0027_m10_infrastructure_reconciliation.sql", MIG / "0028_m12_building_condition.sql"
# 0027 as published in f224fb2 (never edited: a database that applied it keeps matching)
SHA_0027 = hashlib.sha256(subprocess.run(["git", "-C", str(REPO), "show", "HEAD:twin/migrations/" + M27.name], capture_output=True,
                                         check=True).stdout).hexdigest()
TABLES_28 = ("condition_attribute", "property_owner_link", "condition_submission", "bim_product")
DEFINERS_28 = {"twin_condition_owner_attest", "twin_condition_submit", "twin_condition_read", "twin_bim_record", "twin_bim_withdraw"}


def _sha(p) -> str:
    return hashlib.sha256(p.read_text(encoding="utf-8").encode()).hexdigest()


def q(db, sql: str, role: str | None = None, **kw):
    e = db.engine(role)
    try:
        with e.connect() as c:
            return c.execute(text(sql), kw).all()
    finally:
        e.dispose()


def test_0028_is_additive_and_no_applied_migration_is_edited():
    assert _sha(M27) == SHA_0027 == next(m.sha256 for m in M.migrations() if m.version == 27)
    assert [m.version for m in M.migrations()][-2:] == [27, 28] and M.latest_version() == 28
    assert next(m.sha256 for m in M.migrations() if m.version == 28) == _sha(M28)
    # git knows every earlier migration as committed; the only change under twin/migrations is the new file
    changed = subprocess.run(["git", "-C", str(REPO), "status", "--porcelain", "--", "twin/migrations"], capture_output=True,
                             text=True, check=True).stdout.splitlines()
    assert changed and all(line.endswith(M28.name) for line in changed), changed
    sql = re.sub(r"--[^\n]*", "", M28.read_text(encoding="utf-8"))
    assert set(re.findall(r"CREATE TABLE (\w+)", sql)) == set(TABLES_28) == set(P.TWIN_CONDITION_TABLES)
    # nothing that exists is altered, dropped, replaced or rewritten
    assert not re.search(r"\bALTER\s+(TABLE|VIEW|FUNCTION|POLICY|TYPE)\b|\bDROP\s+\w+|\bCREATE\s+OR\s+REPLACE\b|\bTRUNCATE\s+TABLE\b|\bDELETE\s+FROM\b", sql)
    assert not re.search(r"\bCREATE\s+(OR\s+REPLACE\s+)?VIEW\b", sql)           # v_attribute_current (0009) is read, not redefined
    # the one UPDATE is the close-once of a superseded assertion, inside the owner's submission function
    assert re.findall(r"\bUPDATE\s+([\w.]+)\s+SET\s+(\w+)", sql) == [("public.attribute_assertion", "superseded_at")]
    assert re.findall(r"INSERT INTO\s+(\w+)", sql.split("CREATE FUNCTION")[0]) == ["data_source", "condition_attribute"]
    # ONE policy, restrictive (it can only narrow), on the one table that carries condition assertions
    assert re.findall(r"CREATE POLICY (\w+) ON public\.(\w+) AS (\w+) FOR (\w+)", sql) == [
        ("attribute_assertion_condition", "attribute_assertion", "RESTRICTIVE", "SELECT")]
    assert re.findall(r"CREATE TRIGGER (\w+) BEFORE (INSERT) ON (attribute_assertion)", sql) == [
        ("trg_attribute_assertion_condition_check", "INSERT", "attribute_assertion")]
    definers = set(re.findall(r"CREATE FUNCTION (\w+)\([^$]*?SECURITY DEFINER", sql, re.S))
    assert sql.count("SECURITY DEFINER") == 5 and definers == DEFINERS_28
    assert {f.split("(")[0] for f in P.TWIN_CONDITION_DEFINER_FUNCTIONS} == DEFINERS_28
    for fn in DEFINERS_28:                                                     # each one is closed to PUBLIC and pinned
        assert re.search(rf"REVOKE ALL ON FUNCTION {fn}\(", sql), fn
    assert sql.count("SET search_path = pg_catalog, public, pg_temp") == 7


def test_fresh_install_is_ready_audited_and_idempotent(twin):
    with twin.superuser().connect() as c:
        assert schema_check.findings(c, twin.model) == [] and P.audit(c, twin.model) == []
        assert c.execute(text("SELECT version, sha256 FROM twin_schema_migrations WHERE version IN (27, 28) ORDER BY 1")).all() == [
            (27, SHA_0027), (28, _sha(M28))]
        assert set(M.own_tables(c)) >= set(TABLES_28)
        assert c.execute(text("SELECT count(*) FROM condition_attribute")).scalar() == 12
        # the owner-controlled tables start empty: nobody is linked, nothing is submitted
        for t in TABLES_28[1:]:
            assert c.execute(text(f"SELECT count(*) FROM {t}")).scalar() == 0
    assert twin.migrate() == []                                                # a second run applies nothing
    for eng in (twin.api(), twin.worker(), S.owner_engine(twin)):
        try:
            with eng.connect() as c:
                for _ in range(2):
                    assert schema_check.ready(c, twin.model) == []
        finally:
            eng.dispose()


def test_role_privileges_after_0028(twin):
    api, reviewer, contributor, worker, backup = (twin.model.readonly[0], twin.model.submitter_roles[0], twin.model.submitter_roles[1],
                                                  twin.model.readwrite[0], twin.model.backup)
    def table_privs(role, table):
        return sorted(p for p in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")
                      if q(twin, "SELECT has_table_privilege(:r, :t, :p)", r=role, t=table, p=p)[0][0])
    for role in (api, reviewer):
        assert table_privs(role, "condition_attribute") == ["SELECT"]
        for t in TABLES_28[1:]:
            assert table_privs(role, t) == [], (role, t)                       # owner-controlled: not even SELECT
    for t in TABLES_28:
        assert table_privs(contributor, t) == [], t                            # the contribution credential reads its allow-list only
        assert table_privs(worker, t) == ["SELECT"], t                         # the registrar reads; only the owner functions write
        assert table_privs(backup, t) == ["SELECT"], t
    for fn in P.TWIN_CONDITION_DEFINER_FUNCTIONS:
        got = {r: q(twin, "SELECT has_function_privilege(:r, :f, 'EXECUTE')", r=r, f=fn)[0][0] for r in (api, reviewer, contributor, worker, backup)}
        assert got == {api: False, reviewer: True, contributor: False, worker: False, backup: False}, fn
        assert q(twin, "SELECT has_function_privilege('public', :f, 'EXECUTE')", f=fn) == [(False,)]
        secdef, owner, config = q(twin, "SELECT prosecdef, pg_get_userbyid(proowner), array_to_string(proconfig, ',') FROM pg_proc WHERE oid = to_regprocedure(:f)", f=fn)[0]
        assert secdef and owner == twin.model.owner and "search_path=pg_catalog, public, pg_temp" in config
    # the restrictive policy and the trigger are in the catalog as the role model says
    assert q(twin, """SELECT polname, polpermissive, polcmd::text FROM pg_policy WHERE polrelid = 'attribute_assertion'::regclass
                       ORDER BY 1""") == [("attribute_assertion_condition", False, "r"), ("attribute_assertion_owner", True, "*"),
                                          ("attribute_assertion_public", True, "r"), ("attribute_assertion_registrar", True, "*")]
    assert any(g.table == "attribute_assertion" and g.trigger == "trg_attribute_assertion_condition_check" for g in twin.model.guards)
    assert set(TABLES_28[1:]) <= set(twin.model.append_only) and set(TABLES_28) <= set(twin.model.migration_only)
    assert set(TABLES_28[1:]) <= set(twin.model.restricted_read)


def test_upgrade_from_27_preserves_identities_assertions_and_what_was_readable(new_twin):
    db = new_twin(target=27)
    ids = S.make_buildings(db, 3)
    e = db.worker()
    try:
        with e.begin() as c:                                                   # assertions written BEFORE 0028 (public provenance)
            prov = S.simulated_provenance(c, label="pre28")
            c.execute(text("""INSERT INTO attribute_assertion (asset_uid, attribute, value, unit, provenance_uid, origin_class)
                              SELECT asset_uid, 'height_m', '9.5', 'm', CAST(:p AS uuid), 'simulated' FROM asset WHERE wsp_id = ANY(:w)"""),
                      {"p": prov, "w": ids})
    finally:
        e.dispose()
    api = db.model.readonly[0]
    ident = q(db, "SELECT wsp_id, asset_uid::text, kind, status FROM asset ORDER BY 1")
    rows = q(db, "SELECT assertion_uid::text, attribute, value, unit, recorded_at FROM attribute_assertion ORDER BY 1")
    seen_by_api = q(db, "SELECT asset_uid::text, attribute, value, tier, has_conflict FROM v_attribute_current ORDER BY 1, 2", api)
    assert len(rows) == 3 and len(seen_by_api) == 3
    with db.superuser().connect() as c:
        assert schema_check.findings(c, db.model, expected_version=27) == []
        assert any("this release expects 0..28" in f for f in schema_check.findings(c, db.model))     # this code refuses v27
    assert db.migrate() == [28]
    assert db.migrate() == []
    assert q(db, "SELECT wsp_id, asset_uid::text, kind, status FROM asset ORDER BY 1") == ident
    assert q(db, "SELECT assertion_uid::text, attribute, value, unit, recorded_at FROM attribute_assertion ORDER BY 1") == rows
    # nothing that the API's credential could read stopped being readable
    assert q(db, "SELECT asset_uid::text, attribute, value, tier, has_conflict FROM v_attribute_current ORDER BY 1, 2", api) == seen_by_api
    with db.superuser().connect() as c:
        assert schema_check.findings(c, db.model) == [] and P.audit(c, db.model) == []
        assert c.execute(text("SELECT sha256 FROM twin_schema_migrations WHERE version = 28")).scalar() == _sha(M28)
    # and the upgraded database works: an owner submission on a pre-existing building
    eng = S.owner_engine(db)
    try:
        S.attest(eng, ids[0])
        S.submit(eng, ids[0], S.submission([{"attribute": "construction_year", "value": 2004, "unit": "year"}]))
        assert len(q(db, "SELECT 1 FROM attribute_assertion x JOIN asset a USING (asset_uid) WHERE a.wsp_id = :w", api, w=ids[0])) == 1   # height_m only
        assert len(q(db, "SELECT 1 FROM attribute_assertion x JOIN asset a USING (asset_uid) WHERE a.wsp_id = :w", w=ids[0])) == 2
    finally:
        eng.dispose()


READINESS_BREAKS_28 = {
    "DROP POLICY attribute_assertion_condition ON attribute_assertion": "attribute_assertion_condition on attribute_assertion is missing",
    "DROP POLICY attribute_assertion_condition ON attribute_assertion; CREATE POLICY attribute_assertion_condition ON "
    "attribute_assertion AS PERMISSIVE FOR SELECT TO PUBLIC USING (true)": "is not a RESTRICTIVE SELECT policy",
    "DROP POLICY attribute_assertion_condition ON attribute_assertion; CREATE POLICY attribute_assertion_condition ON "
    "attribute_assertion AS RESTRICTIVE FOR SELECT TO PUBLIC USING (true)": "does not bind a row to the access class of its provenance",
    "CREATE POLICY open_all ON attribute_assertion FOR SELECT USING (true)": "unexpected row-security policy open_all",
    "ALTER FUNCTION twin_condition_read(text, text, text, text) SECURITY INVOKER": "twin_condition_read is not a SECURITY DEFINER function",
    "ALTER FUNCTION twin_condition_submit(text, jsonb, text) RESET search_path": "twin_condition_submit is not a SECURITY DEFINER function",
    "DROP FUNCTION twin_bim_withdraw(text, uuid, text, text)": "twin_bim_withdraw(text, uuid, text, text) is missing",
    "DROP TABLE bim_product CASCADE": "table bim_product (schema version 28) is missing",
}
AUDIT_BREAKS_28 = {
    "ALTER TABLE attribute_assertion DISABLE TRIGGER trg_attribute_assertion_condition_check": "trg_attribute_assertion_condition_check",
    "ALTER TABLE bim_product DISABLE TRIGGER trg_bim_product_append_only": "trg_bim_product_append_only",
    "GRANT SELECT ON condition_submission TO {api}": "condition_submission",
    "GRANT INSERT ON property_owner_link TO {worker}": "property_owner_link",
    "GRANT EXECUTE ON FUNCTION twin_condition_read(text, text, text, text) TO {api}": "twin_condition_read",
    "GRANT EXECUTE ON FUNCTION twin_condition_submit(text, jsonb, text) TO PUBLIC": "twin_condition_submit",
}


@pytest.mark.parametrize("sql", sorted(READINESS_BREAKS_28))
def test_the_readiness_check_notices_each_missing_protection(new_twin, sql):
    db = new_twin()
    eng = db.migration_engine()
    try:
        with eng.begin() as c:
            for stmt in sql.split("; "):
                c.execute(text(stmt))
    finally:
        eng.dispose()
    with db.superuser().connect() as c:
        found = schema_check.findings(c, db.model)
    assert any(READINESS_BREAKS_28[sql] in f for f in found), found


@pytest.mark.parametrize("sql", sorted(AUDIT_BREAKS_28))
def test_the_privilege_audit_notices_each_widened_privilege(new_twin, sql):
    db = new_twin()
    with db.superuser().begin() as c:
        c.execute(text(sql.format(api=db.model.readonly[0], worker=db.model.readwrite[0])))
    with db.superuser().connect() as c:
        found = P.audit(c, db.model)
    assert any(AUDIT_BREAKS_28[sql] in f for f in found), found


def test_the_migration_refuses_to_run_without_its_prerequisites(new_twin):
    db = new_twin(target=27)
    eng = db.engine(db.model.readwrite[0])                                     # not the owner role
    try:
        with pytest.raises(Exception) as exc, eng.begin() as c:
            c.execute(text(M28.read_text(encoding="utf-8")))
        assert "run as the twin owner role" in str(exc.value) or "permission denied" in str(exc.value)
    finally:
        eng.dispose()
    assert q(db, "SELECT max(version) FROM twin_schema_migrations") == [(27,)] and q(db, "SELECT to_regclass('condition_attribute')") == [(None,)]
