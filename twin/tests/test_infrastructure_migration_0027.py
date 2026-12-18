"""Migration 0027 (M10 reconciliation, 2026-12-15) on throwaway clusters: fresh install, upgrade from schema version
25 (and 26), idempotent readiness, role privileges, triggers and constraints, the STOP condition, the read-only
pre-flight script, identity preservation, checksums. Every record is SYNTHETIC; no standing database is touched."""
from __future__ import annotations

import hashlib
import re
import subprocess

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.ops.db import privileges as P
from PE.twin import migrate as M
from PE.twin import schema_check

from .conftest import REPO, pg_bin
from .helpers import simulated_provenance
from .infrastructure_support import county_squares, ingest, insert_grant, q, reviewer_engine, synthetic_bundle

MIG = REPO / "twin" / "migrations"
M26, M27 = MIG / "0026_m10_infrastructure.sql", MIG / "0027_m10_infrastructure_reconciliation.sql"
PREFLIGHT = REPO / "twin" / "preflight" / "m10_infrastructure_preflight.sql"
# 0026 as published in e2b7e03 (never edited: a database that applied it keeps matching)
SHA_0026 = "e5abca512d992674631c52e7f0e0297a9797b39fc745b771603f17d5b9cb3e36"
TABLES_26 = ("infrastructure_dataset", "infrastructure_public_generalised", "infrastructure_asset", "infrastructure_access_grant",
             "infrastructure_read_request")
TABLES_27 = ("twin_owner_decision", "infrastructure_disclosure_policy", "infrastructure_component", "infrastructure_observation")
FUNCTIONS_26 = set(re.findall(r"CREATE FUNCTION (\w+)\(", M26.read_text(encoding="utf-8")))


def _sha(p) -> str:
    return hashlib.sha256(p.read_text(encoding="utf-8").encode()).hexdigest()


def test_0026_is_unchanged_and_0027_touches_only_what_0026_created():
    assert _sha(M26) == SHA_0026 == next(m.sha256 for m in M.migrations() if m.version == 26)
    # (extended for twin 0028, M12 building condition: 0027 is followed by exactly one later migration, 0028)
    assert [m.version for m in M.migrations()][-3:] == [26, 27, 28] and M.latest_version() == 28
    # no applied migration (≤ 0025) is edited: git knows each file as committed
    changed = subprocess.run(["git", "-C", str(REPO), "status", "--porcelain", "--", "twin/migrations"], capture_output=True,
                             text=True, check=True).stdout.splitlines()
    assert all(line.endswith(("0027_m10_infrastructure_reconciliation.sql", "0028_m12_building_condition.sql"))
               for line in changed), changed
    sql = re.sub(r"--[^\n]*", "", M27.read_text(encoding="utf-8"))
    # what 0027 alters, drops or replaces is a 0026 object; nothing of 0001–0025
    assert set(re.findall(r"ALTER TABLE\s+(?:public\.)?(\w+)", sql)) <= set(TABLES_26) | set(TABLES_27) | {"public"}
    assert set(re.findall(r"ALTER TABLE (\w+) DROP CONSTRAINT (\w+)", sql)) == {
        ("infrastructure_dataset", "infrastructure_dataset_synthetic_source"), ("infrastructure_asset", "infrastructure_asset_type")}
    assert set(re.findall(r"CREATE OR REPLACE FUNCTION (\w+)\(", sql)) <= FUNCTIONS_26
    assert not re.search(r"\bUPDATE\s+\w+\s+SET\b|\bDELETE\s+FROM\b|\bTRUNCATE\s+TABLE\b|\bDROP\s+(TABLE|POLICY|FUNCTION|TRIGGER|INDEX)\b", sql)
    assert set(re.findall(r"CREATE TABLE (\w+)", sql)) == set(TABLES_27)
    assert re.findall(r"INSERT INTO\s+(\w+)", sql.split("CREATE FUNCTION")[0]) == ["data_source"]
    # every policy 0027 creates is on a 0026 / 0027 table: nothing earlier is widened
    assert set(re.findall(r"CREATE POLICY \w+ ON public\.(\w+)", sql)) == {"infrastructure_public_generalised",
                                                                         "infrastructure_observation"}
    assert "SECURITY DEFINER" in sql and sql.count("SECURITY DEFINER") == 1            # the replaced twin_infrastructure_read only


def test_fresh_install_is_ready_audited_and_idempotent(twin):
    with twin.superuser().connect() as c:
        assert schema_check.findings(c, twin.model) == [] and P.audit(c, twin.model) == []
        assert c.execute(text("SELECT version, sha256 FROM twin_schema_migrations WHERE version IN (26, 27) ORDER BY 1")).all() == [
            (26, SHA_0026), (27, _sha(M27))]
    assert twin.migrate() == []                                                         # a second run applies nothing
    for eng in (twin.api(), twin.worker(), reviewer_engine(twin)):
        try:
            with eng.connect() as c:
                for _ in range(2):                                                      # readiness is repeatable
                    assert schema_check.ready(c, twin.model) == []
        finally:
            eng.dispose()


def _preflight(db) -> str:
    """The runbook's command: psql with the MIGRATION credential, the pre-flight file, stop on error."""
    psql = pg_bin() / "psql"
    url = db.url(db.model.migrator).replace("postgresql+psycopg2://", "postgresql://")
    r = subprocess.run([str(psql), url, "-X", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-f", str(PREFLIGHT)], capture_output=True,
                       text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_upgrade_from_25_preserves_every_identity_and_ends_as_a_fresh_install(new_twin):
    db = new_twin(target=25)
    worker = db.worker()
    try:
        with worker.begin() as c:                                                       # allowed at 25: an unclassified bridge
            prov = simulated_provenance(c, label="pre-0026")
            c.execute(text("INSERT INTO asset (wsp_id, kind, origin_class) VALUES ('wsp:bridge:' || repeat('Z', 26), 'bridge', 'simulated')"))
            c.execute(text("INSERT INTO asset (wsp_id, kind, origin_class) VALUES ('wsp:building:' || repeat('Y', 26), 'building', 'simulated')"))
            c.execute(text("INSERT INTO asset_geometry_version (asset_uid, version, geom, provenance_uid) SELECT asset_uid, 1, "
                           "ST_SetSRID(ST_MakePoint(36.8, -1.3), 4326), CAST(:p AS uuid) FROM asset"), {"p": prov})
    finally:
        worker.dispose()
    before_pf = _preflight(db)
    assert "REVIEW: unclassified infrastructure-kind assets exist" in before_pf
    assert re.search(r"^bridge\|simulated\|active\|1$", before_pf, re.M), before_pf
    ident = q(db, "SELECT wsp_id, asset_uid::text, kind, status FROM asset ORDER BY 1")
    ledger = q(db, "SELECT wsp_id, asset_uid::text FROM wsp_identity_ledger ORDER BY 1")
    with db.superuser().connect() as c:
        assert schema_check.findings(c, db.model, expected_version=25) == []
        assert any("this release expects 0..28" in f for f in schema_check.findings(c, db.model))   # this code refuses v25
    assert db.migrate(27) == [26, 27]                   # (the M10 pre-flight is read at version 27; 0028, M12, follows below)
    assert q(db, "SELECT wsp_id, asset_uid::text, kind, status FROM asset ORDER BY 1") == ident          # identities preserved
    assert q(db, "SELECT wsp_id, asset_uid::text FROM wsp_identity_ledger ORDER BY 1") == ledger
    after_pf = _preflight(db)
    assert "OK: 0027 applied" in after_pf and re.search(r"^twin_owner_decision\|0$", after_pf, re.M)
    assert re.search(r"^27\|m10_infrastructure_reconciliation\|" + _sha(M27), after_pf, re.M)
    assert db.migrate() == [28]                                                        # twin 0028 (M12 building condition)
    assert db.migrate() == []
    with db.superuser().connect() as c:
        assert schema_check.findings(c, db.model) == [] and P.audit(c, db.model) == []
    for eng in (db.api(), reviewer_engine(db)):                                          # the unclassified bridge: hidden, kept
        try:
            with eng.connect() as c:
                assert schema_check.ready(c, db.model) == []
                assert [r[0] for r in c.execute(text("SELECT kind FROM asset"))] == ["building"]
        finally:
            eng.dispose()


def test_upgrade_from_26_and_the_stop_condition(new_twin):
    empty26 = new_twin(target=26)
    assert "OK: version 26, ready for 0027" in _preflight(empty26)
    assert empty26.migrate() == [27, 28]
    held = new_twin(target=26)
    held.units = county_squares(held)
    # at version 26 a grant could rest on a TEXT approval: 0027 refuses to upgrade such a database
    eng = held.migration_engine()
    try:
        with eng.begin() as c:
            c.execute(text("""INSERT INTO infrastructure_access_grant (subject, capability, family, admin_unit_uid, action, organisation,
                                  agreement_reference, granted_by, approval_reference)
                              SELECT 'weespas-authority-0300', 'institutional_read', 'utility', admin_unit_uid, 'grant', 'SYNTHETIC org',
                                     'TEST-ONLY', 'TEST FIXTURE (text approval)', 'TEST-ONLY' FROM admin_unit WHERE code = 'KE-30'"""))
    finally:
        eng.dispose()
    assert "STOP: 0026 tables hold rows" in _preflight(held)
    with pytest.raises(Exception) as exc:
        held.migrate()
    assert "STOP" in str(exc.value)
    assert q(held, "SELECT max(version) FROM twin_schema_migrations") == [(26,)]            # nothing applied


READINESS_BREAKS_27 = {
    "ALTER TABLE infrastructure_observation DISABLE ROW LEVEL SECURITY": "not enabled on infrastructure_observation",
    "ALTER TABLE infrastructure_public_generalised NO FORCE ROW LEVEL SECURITY": "not FORCED on infrastructure_public_generalised",
    "DROP POLICY infrastructure_public_generalised_public ON infrastructure_public_generalised; CREATE POLICY "
    "infrastructure_public_generalised_public ON infrastructure_public_generalised FOR SELECT TO PUBLIC USING (true)":
        "is not bound to twin_infrastructure_public_cell_keys()",
    "CREATE POLICY open_all ON infrastructure_observation FOR SELECT USING (true)": "unexpected row-security policy open_all",
    "ALTER TABLE infrastructure_asset DROP CONSTRAINT infrastructure_asset_dam_internal_is_c4": "dam_internal_is_c4 is missing",
    "CREATE OR REPLACE FUNCTION twin_owner_decision_verify() RETURNS trigger LANGUAGE plpgsql AS $f$ BEGIN RETURN NEW; END $f$":
        "does not verify the Project Owner's assertion",
    "DROP TABLE infrastructure_component": "table infrastructure_component (schema version 27) is missing",
    "DROP INDEX ix_infrastructure_observation_geom": "ix_infrastructure_observation_geom",
}
AUDIT_BREAKS_27 = {
    "ALTER TABLE twin_owner_decision DISABLE TRIGGER trg_twin_owner_decision_verify": "trg_twin_owner_decision_verify",
    "ALTER TABLE infrastructure_access_grant DISABLE TRIGGER trg_infrastructure_access_grant_authorised":
        "trg_infrastructure_access_grant_authorised",
    "DROP TRIGGER trg_infrastructure_observation_check ON infrastructure_observation": "trg_infrastructure_observation_check",
    "GRANT SELECT ON twin_owner_decision TO twin_api": "twin_owner_decision",
    "GRANT INSERT ON twin_owner_decision TO twin_worker": "twin_owner_decision",
}


def test_a_database_whose_0027_protection_was_weakened_is_not_ready(twin):
    su = twin.superuser()
    try:
        for breaks, check in ((READINESS_BREAKS_27, lambda c: schema_check.findings(c, twin.model)),
                              (AUDIT_BREAKS_27, lambda c: P.audit(c, twin.model))):
            for ddl, finding in breaks.items():
                with su.connect() as c:
                    tx = c.begin()
                    for stmt in (ddl.split("; ") if "CREATE OR REPLACE" not in ddl else [ddl]):
                        c.execute(text(stmt))
                    found = check(c)
                    tx.rollback()
                assert any(finding in f for f in found), (ddl, found)
        with su.connect() as c:
            assert schema_check.findings(c, twin.model) == [] and P.audit(c, twin.model) == []
    finally:
        su.dispose()


def test_role_privileges_on_the_0027_tables(twin):
    twin.units = county_squares(twin)
    ingest(twin, synthetic_bundle(per_cell=2))
    probes = {t: f"SELECT count(*) FROM {t}" for t in TABLES_27}
    expected = {
        "twin_api": {"twin_owner_decision": "denied", "infrastructure_disclosure_policy": 0, "infrastructure_component": "denied",
                     "infrastructure_observation": 21},                                # C0 observations of C0 assets only
        "twin_reviewer": {"twin_owner_decision": "denied", "infrastructure_disclosure_policy": 0, "infrastructure_component": "denied",
                          "infrastructure_observation": 21},
        "twin_contributor": {t: "denied" for t in TABLES_27},
        "twin_worker": {"twin_owner_decision": 0, "infrastructure_disclosure_policy": 0, "infrastructure_component": 0,
                        "infrastructure_observation": 2 * 3 * 5},
        "twin_backup": {"twin_owner_decision": 0, "infrastructure_disclosure_policy": 0, "infrastructure_component": 0,
                        "infrastructure_observation": 2 * 3 * 5},
    }
    for role, want in expected.items():
        eng = twin.engine(role)
        got = {}
        try:
            for t, sql in probes.items():
                with eng.connect() as c:
                    try:
                        got[t] = c.execute(text(sql)).scalar()
                    except DBAPIError as exc:
                        got[t] = "denied" if "permission denied" in str(exc.orig) else exc.orig.pgcode
        finally:
            eng.dispose()
        assert got == want, (role, got)
    # no runtime credential writes a decision or a disclosure policy; the worker writes observations / components only
    w = twin.worker()
    try:
        for sql in ("INSERT INTO twin_owner_decision (decision_kind, document) VALUES ('infrastructure_c4_access_grant', '{}')",
                    "INSERT INTO infrastructure_disclosure_policy (policy, family, admin_unit_uid, cell_size_m, action) "
                    "SELECT 'c4_generalised_presence', 'utility', admin_unit_uid, 1000, 'deactivate' FROM admin_unit LIMIT 1",
                    "UPDATE infrastructure_observation SET review_state = 'not_required'", "DELETE FROM infrastructure_observation"):
            with pytest.raises(DBAPIError) as exc:
                with w.begin() as c:
                    c.execute(text(sql))
            assert exc.value.orig.pgcode in ("42501", "23001"), sql
    finally:
        w.dispose()
    with pytest.raises(DBAPIError):
        insert_grant(twin, "weespas-authority-0300", "utility", "KE-30")                 # text approval: refused (42501)
