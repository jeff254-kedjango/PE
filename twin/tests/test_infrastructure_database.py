"""Migration 0026 (M10 Core): what the DATABASE itself guarantees about infrastructure assets, on throwaway clusters.

  * schema: forward-only, ready, audited; the upgrade from a version-25 database; readiness fails closed;
  * a sensitivity class (06 §2: C0 or C4) on EVERY infrastructure asset — NOT NULL, no default, checked at COMMIT;
  * access per role by direct SQL: a credential without authority reads no C4 row, column, geometry, reference or
    identifier — through the tables, through the views, or through the functions;
  * the audited read of C4 under an Owner grant (verified session, committed request, an audit row per asset);
  * public generalisation (06 §4), coverage guards, append-only history.

Every record is SYNTHETIC (infrastructure_support); the grants are TEST FIXTURES that stand in for Owner decisions in
a disposable database. Nothing here is evidence about real infrastructure."""
from __future__ import annotations

import json
import re
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.ops.db import privileges as P
from PE.twin import migrate as M
from PE.twin import schema_check

from .conftest import REPO
from .helpers import simulated_provenance
from .infrastructure_support import (AUTHORITY, OTHER_AUTHORITY, STAFF, USER, county_squares, generalisation_decision, grant,
                                     ingest, publish_generalised, q, read, read_request, restricted, reviewer_engine,
                                     revoke_owner_key, synthetic_bundle)

PER_CELL = 12
N = PER_CELL * 5 * 3
N_C4 = (PER_CELL + 4) * 3
N_C0 = N - N_C4
TABLES = ("infrastructure_dataset", "infrastructure_public_generalised", "infrastructure_asset", "infrastructure_access_grant",
          "infrastructure_read_request")
TABLES_27 = ("twin_owner_decision", "infrastructure_disclosure_policy", "infrastructure_component", "infrastructure_observation")
MIGRATION = REPO / "twin" / "migrations" / "0026_m10_infrastructure.sql"
MIGRATION_27 = REPO / "twin" / "migrations" / "0027_m10_infrastructure_reconciliation.sql"


@pytest.fixture(scope="module")
def bundle():
    return synthetic_bundle(per_cell=PER_CELL)


@pytest.fixture
def infra_db(twin, bundle):
    twin.units = county_squares(twin)
    ingest(twin, bundle)
    return twin


def _state(eng, fn) -> str:
    """The SQLSTATE with which the database refuses `fn(connection)` in its own transaction."""
    with pytest.raises(DBAPIError) as exc:
        with eng.begin() as c:
            fn(c)
    return exc.value.orig.pgcode


def _one(db, family: str, cls: str, iso: str = "KE-30") -> tuple:
    """(wsp_id, asset_uid) of one synthetic asset of a family, class and county."""
    return tuple(q(db, """SELECT a.wsp_id, a.asset_uid::text FROM infrastructure_asset i JOIN asset a USING (asset_uid)
                           JOIN admin_unit u USING (admin_unit_uid)
                          WHERE i.family = :f AND i.sensitivity_class = :c AND u.code = :iso ORDER BY a.wsp_id LIMIT 1""",
                   f=family, c=cls, iso=iso)[0])


# ---- schema -----------------------------------------------------------------------------------------------------------

def test_migrations_0026_and_0027_are_ready_audited_and_create_no_infrastructure(twin):
    with twin.superuser().connect() as c:
        assert schema_check.findings(c, twin.model) == []
        assert P.audit(c, twin.model) == []
        src = c.execute(text("""SELECT source_id, origin_class::text, licence_verified, internal_use, catalogue_ref, notes
                                  FROM data_source WHERE source_id LIKE 'm10.%' OR catalogue_ref LIKE 'DS-INF%'
                                    OR catalogue_ref LIKE '%DS-FLD-011%' OR catalogue_ref LIKE '%DS-FLD-012%'""")).all()
        counts = [c.execute(text(f"SELECT count(*) FROM {t}")).scalar() for t in TABLES + TABLES_27]
        infra_assets = c.execute(text("SELECT count(*) FROM asset WHERE kind = ANY(:k)"), {"k": list(P.TWIN_INFRASTRUCTURE_KINDS)}).scalar()
        cov = c.execute(text("SELECT count(*) FROM coverage_record WHERE layer LIKE 'infrastructure\\_%'")).scalar()
    # the ONLY infrastructure sources are the three SIMULATED fixtures: no real source is registered, none is authorised
    assert sorted(r[0] for r in src) == ["m10.synthetic_candidate", "m10.synthetic_fixture", "m10.synthetic_register"]
    for r in src:
        assert r[1:5] == ("simulated", True, "not_authorized", "NOT APPLICABLE") and "SYNTHETIC" in r[5], r
    assert "NOT ACQUIRED" in next(r[5] for r in src if r[0] == "m10.synthetic_fixture")
    # no dataset, asset, cell, grant, request, Owner decision, disclosure policy, component, observation, coverage
    assert counts == [0] * 9 and infra_assets == 0 and cov == 0
    assert schema_check.TABLES_BY_VERSION[26] == TABLES and schema_check.TABLES_BY_VERSION[27] == TABLES_27
    assert M.latest_version() == 28                                           # (0028: M12 building condition follows 0027)
    assert (26, "ix_infrastructure_public_generalised_cell", "infrastructure_public_generalised", "gist") in schema_check.SPATIAL_INDEXES
    assert set(TABLES + TABLES_27) <= set(P.TWIN.append_only)
    assert {"twin_owner_decision", "infrastructure_disclosure_policy"} <= set(P.TWIN.migration_only)
    assert {"twin_owner_decision", "infrastructure_component"} <= set(P.TWIN.restricted_read)
    assert {"infrastructure_access_grant", "infrastructure_read_request"} <= set(P.TWIN.migration_only) & set(P.TWIN.restricted_read)
    assert not {"infrastructure_asset", "infrastructure_dataset", "infrastructure_public_generalised"} & set(P.TWIN.migration_only)
    assert dict(P.TWIN.definer_functions)[P.TWIN_INFRASTRUCTURE_READ_FUNCTION] == ("twin_reviewer",)
    assert dict(P.TWIN.definer_functions)[P.TWIN_INFRASTRUCTURE_READ_REQUEST_FUNCTION] == ("twin_reviewer",)
    guards = {(g.table, g.trigger) for g in P.TWIN.guards}
    assert {("asset", "trg_asset_infrastructure_required"), ("infrastructure_asset", "trg_infrastructure_asset_check"),
            ("infrastructure_dataset", "trg_infrastructure_dataset_check"),
            ("coverage_record", "trg_coverage_record_infrastructure_check"),
            ("infrastructure_public_generalised", "trg_infrastructure_public_generalised_guard")} <= guards
    for eng in (twin.api(), twin.worker(), reviewer_engine(twin)):
        try:
            with eng.connect() as c:
                assert schema_check.ready(c, twin.model) == []
        finally:
            eng.dispose()


def test_migration_0026_is_forward_only_and_touches_nothing_earlier():
    mig = REPO / "twin" / "migrations"
    names = sorted(p.name for p in mig.glob("00*.sql"))
    assert names[-3:-1] == [MIGRATION.name, MIGRATION_27.name] and [n[:4] for n in names] == [f"{i:04d}" for i in range(1, 29)]   # (+ 0028, M12)
    sql = re.sub(r"--[^\n]*", "", MIGRATION.read_text(encoding="utf-8"))
    # nothing of an earlier migration is dropped, altered, replaced, updated or deleted
    assert not re.search(r"\bDROP\b|\bCREATE OR REPLACE\b|\bUPDATE\s+\w+\s+SET\b|\bDELETE\s+FROM\b|\bTRUNCATE\s+TABLE\b|\bDISABLE\b", sql)
    altered = set(re.findall(r"ALTER TABLE\s+(?:public\.)?(\w+)", sql))
    assert altered == {"infrastructure_asset"}                                 # its own row security only
    assert set(re.findall(r"CREATE TABLE\s+(\w+)", sql)) == set(TABLES)
    assert re.findall(r"INSERT INTO\s+(\w+)", sql.split("CREATE TABLE")[0]) == ["data_source"]
    # no default makes an asset public; the class is mandatory
    table = next(st for st in sql.split(";") if "CREATE TABLE infrastructure_asset" in st)
    line = next(ln for ln in table.splitlines() if ln.strip().startswith("sensitivity_class"))
    assert "NOT NULL" in line and "DEFAULT" not in line and "'C0', 'C4'" in line
    # every policy this migration adds to an EARLIER table is restrictive: it can narrow, never widen
    for stmt in re.findall(r"CREATE POLICY (\w+) ON public\.(\w+) AS (\w+)", sql):
        assert stmt[1] == "infrastructure_asset" or stmt[2] == "RESTRICTIVE", stmt
    assert sorted(re.findall(r"SECURITY DEFINER", sql)) == ["SECURITY DEFINER"] * 2
    assert len(re.findall(r"SET search_path = pg_catalog, public, pg_temp", sql)) == 4
    assert "SET search_path = pg_catalog, public AS" in sql              # the generalisation function (used in a CHECK)
    assert set(re.findall(r"GRANT (\w+) ON", sql)) == {"EXECUTE"}


def test_upgrade_from_25_hides_unregistered_infrastructure_and_ends_as_a_fresh_install(new_twin):
    """The upgrade path of the real database (25 → 26). A version-25 database is NOT ready for this release (fail
    closed) until 0026 is applied. An infrastructure-kind asset that existed before the upgrade has no class: it is
    kept, and from then on it is invisible to every credential but the registrar."""
    db = new_twin(target=25)
    su, api, worker = db.superuser(), db.api(), db.worker()
    try:
        with su.connect() as c:
            assert schema_check.findings(c, db.model, expected_version=25) == []
            now = schema_check.findings(c, db.model)                          # what THIS release's readiness check says
            assert any("this release expects 0..28" in f for f in now) and any("infrastructure_asset" in f for f in now)
        with api.connect() as c:
            assert schema_check.ready(c, db.model) != []                      # the twin API of this code refuses a version-25 database
        with worker.begin() as c:                                             # allowed at 25: an unclassified facility
            c.execute(text("INSERT INTO asset (wsp_id, kind, origin_class) VALUES ('wsp:facility:' || repeat('Z', 26), 'facility', 'simulated')"))
            prov = simulated_provenance(c, label="pre-0026")
            c.execute(text("INSERT INTO asset (wsp_id, kind, origin_class) VALUES ('wsp:building:' || repeat('Y', 26), 'building', 'simulated')"))
            c.execute(text("INSERT INTO asset_geometry_version (asset_uid, version, geom, provenance_uid) SELECT asset_uid, 1, "
                           "ST_SetSRID(ST_MakePoint(36.8, -1.3), 4326), CAST(:p AS uuid) FROM asset"), {"p": prov})
        with api.connect() as c:
            assert c.execute(text("SELECT count(*) FROM asset")).scalar() == 2
        before = q(db, "SELECT wsp_id, asset_uid::text, kind FROM asset ORDER BY 1")
        with su.connect() as c:
            tables_before = set(M.own_tables(c))
        assert db.migrate() == [26, 27, 28]                                   # (and 0028, M12 building condition)
        assert db.migrate() == []                                             # a second run applies nothing
        with su.connect() as c:
            assert schema_check.findings(c, db.model) == [] and P.audit(c, db.model) == []
            assert set(M.own_tables(c)) - tables_before == set(TABLES + TABLES_27) | set(P.TWIN_CONDITION_TABLES)
        assert q(db, "SELECT wsp_id, asset_uid::text, kind FROM asset ORDER BY 1") == before          # every row is kept
        with worker.connect() as c:
            assert c.execute(text("SELECT count(*) FROM asset")).scalar() == 2
        for eng in (api, reviewer_engine(db)):
            with eng.connect() as c:
                assert schema_check.ready(c, db.model) == []
                assert [r[0] for r in c.execute(text("SELECT kind FROM asset"))] == ["building"]      # the facility has no class
                assert c.execute(text("SELECT count(*) FROM asset_geometry_version")).scalar() == 1
                assert c.execute(text("SELECT count(*) FROM wsp_identity_ledger")).scalar() == 1
                assert c.execute(text("SELECT count(*) FROM v_asset_current_geometry")).scalar() == 1
        fresh = new_twin()
        same = """SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull FROM pg_attribute a
                    JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace
                   WHERE n.nspname = 'public' AND a.attnum > 0 AND NOT a.attisdropped AND c.relkind IN ('r', 'v') ORDER BY 1, 2"""
        pol = """SELECT c.relname, p.polname, p.polcmd::text, p.polpermissive, pg_get_expr(p.polqual, p.polrelid)
                   FROM pg_policy p JOIN pg_class c ON c.oid = p.polrelid ORDER BY 1, 2"""
        strip = lambda rows: [tuple(str(v).replace(db.name, "") for v in r) for r in rows]      # noqa: E731
        assert q(db, same) == q(fresh, same) and strip(q(db, pol)) == strip(q(fresh, pol))
    finally:
        for e in (su, api, worker):
            e.dispose()


READINESS_BREAKS = {
    "DROP POLICY asset_infrastructure ON asset": "asset_infrastructure on asset is missing",
    "DROP POLICY wsp_identity_ledger_infrastructure ON wsp_identity_ledger": "wsp_identity_ledger_infrastructure on wsp_identity_ledger is missing",
    "ALTER TABLE infrastructure_asset NO FORCE ROW LEVEL SECURITY": "not FORCED on infrastructure_asset",
    "ALTER TABLE infrastructure_asset DISABLE ROW LEVEL SECURITY": "not enabled on infrastructure_asset",
    "CREATE POLICY open_all ON infrastructure_asset USING (true)": "unexpected row-security policy open_all on infrastructure_asset",
    "DROP POLICY infrastructure_asset_public ON infrastructure_asset; CREATE POLICY infrastructure_asset_public ON "
    "infrastructure_asset FOR SELECT TO PUBLIC USING (sensitivity_class IN ('C0', 'C4'))": "is not the C0 allow-list",
    "DROP POLICY asset_infrastructure ON asset; CREATE POLICY asset_infrastructure ON asset FOR SELECT TO PUBLIC USING (true)":
        "asset_infrastructure on asset is PERMISSIVE",
    "DROP POLICY asset_infrastructure ON asset; CREATE POLICY asset_infrastructure ON asset AS RESTRICTIVE FOR SELECT TO PUBLIC "
    "USING (kind <> 'utility_asset')": "does not bind every infrastructure kind to its register row",
    "ALTER TABLE infrastructure_asset ALTER COLUMN sensitivity_class SET DEFAULT 'C0'": "nullable or has a default",
    "ALTER TABLE infrastructure_asset ALTER COLUMN sensitivity_class DROP NOT NULL": "nullable or has a default",
    "DROP FUNCTION twin_infrastructure_read(uuid)": "the audited infrastructure read twin_infrastructure_read(uuid) is missing",
    "ALTER FUNCTION twin_infrastructure_read_request(jsonb, text, text) RESET search_path": "pinned search_path",
    "DROP INDEX ix_infrastructure_public_generalised_cell": "ix_infrastructure_public_generalised_cell",
    "ALTER TABLE asset DISABLE TRIGGER trg_asset_infrastructure_required": None,          # reported by the role audit
}


def test_a_database_whose_infrastructure_protection_was_weakened_is_not_ready(twin):
    su = twin.superuser()
    try:
        for ddl, finding in READINESS_BREAKS.items():
            with su.connect() as c:
                tx = c.begin()
                for stmt in ddl.split(";"):
                    c.execute(text(stmt))
                found = schema_check.findings(c, twin.model) if finding else P.audit(c, twin.model)
                tx.rollback()
            assert any((finding or "trg_asset_infrastructure_required") in f for f in found), (ddl, found)
        with su.connect() as c:
            assert schema_check.findings(c, twin.model) == []
    finally:
        su.dispose()


# ---- 100 % sensitivity: the database refuses an unclassified infrastructure asset ---------------------------------------

def _register(c, db, *, family="road", kind="road_segment", asset_type="road_segment", cls="C0", geom="LINESTRING(36.80 -1.30, 36.81 -1.29)",
              origin="simulated", is_synthetic=True, iso="KE-30", missing="{}", with_register=True, columns=None,
              with_observation=True):
    """One asset of an infrastructure kind written BY HAND as the registrar, with the dataset and provenance of the
    ingested synthetic bundle. `cls=None` leaves the class out of the INSERT altogether."""
    uid = str(uuid.uuid4())
    c.execute(text("INSERT INTO asset (asset_uid, wsp_id, kind, origin_class) VALUES (CAST(:u AS uuid), twin_mint_wsp_id(:k), :k, "
                   "CAST(:o AS data_origin))"), {"u": uid, "k": kind, "o": origin})
    ref = c.execute(text("""SELECT i.dataset_uid::text, i.provenance_uid::text FROM infrastructure_asset i JOIN admin_unit u
                              USING (admin_unit_uid) WHERE i.family = :f AND u.code = :iso LIMIT 1"""), {"f": family, "iso": iso}).one()
    if geom:
        c.execute(text("INSERT INTO asset_geometry_version (asset_uid, version, geom, provenance_uid) VALUES (CAST(:u AS uuid), 1, "
                       "ST_GeomFromText(:g, 4326), CAST(:p AS uuid))"), {"u": uid, "g": geom, "p": ref[1]})
    if with_register:
        cols = {"asset_uid": "CAST(:u AS uuid)", "dataset_uid": "CAST(:d AS uuid)", "admin_unit_uid": "CAST(:au AS uuid)",
                "family": ":f", "asset_kind": ":k", "asset_type": ":t", "sensitivity_class": ":cls",
                "sensitivity_basis": "'by hand (synthetic test)'", "asset_class": "'SYNTHETIC class'",
                "owner_operator": "'SYNTHETIC Operator'", "source_date": "DATE '2026-06-30'", "missing_metadata": "CAST(:mm AS text[])",
                "source_record_id": ":rid", "geometry_type": "'x'", "is_synthetic": ":syn", "provenance_uid": "CAST(:p AS uuid)",
                **(columns or {})}
        if cls is None:
            cols.pop("sensitivity_class")
        c.execute(text(f"INSERT INTO infrastructure_asset ({', '.join(cols)}) VALUES ({', '.join(cols.values())})"),
                  {"u": uid, "d": ref[0], "au": db.units[iso], "f": family, "k": kind, "t": asset_type, "cls": cls, "mm": missing,
                   "rid": "BYHAND-" + uid[:8], "syn": is_synthetic, "p": ref[1]})
        if geom and with_observation:                      # 0027: every register row keeps its source observation
            c.execute(text("""INSERT INTO infrastructure_observation (dataset_uid, source_id, source_record_id, source_version,
                                  record_sha256, geometry_sha256, family, asset_type, sensitivity_class, admin_unit_uid, attributes,
                                  geom, asset_uid, reconciliation, review_state, is_synthetic, provenance_uid)
                              SELECT d.dataset_uid, d.source_id, :rid, d.source_version, repeat('a', 64), repeat('b', 64), :f, :t,
                                     :cls, CAST(:au AS uuid), '{}', ST_GeomFromText(:g, 4326), CAST(:u AS uuid), 'new_identity',
                                     'not_required', d.is_synthetic, CAST(:p AS uuid)
                                FROM infrastructure_dataset d WHERE d.dataset_uid = CAST(:d AS uuid)"""),
                      {"rid": "BYHAND-" + uid[:8], "f": family, "t": asset_type, "cls": cls, "au": db.units[iso], "g": geom,
                       "u": uid, "d": ref[0], "p": ref[1]})
    return uid


@pytest.mark.parametrize("kw, state, fragment", [
    ({"cls": None}, "23502", "sensitivity_class"),                                       # left out: there is no default
    ({"columns": {"sensitivity_class": "NULL"}}, "23502", "sensitivity_class"),
    ({"cls": "C1"}, "23514", "infrastructure_asset_sensitivity_class_check"),
    ({"cls": "C2"}, "23514", "infrastructure_asset_sensitivity_class_check"),
    ({"cls": "public"}, "23514", "infrastructure_asset_sensitivity_class_check"),
    ({"cls": ""}, "23514", "infrastructure_asset_sensitivity_class_check"),
    ({"family": "utility", "kind": "utility_asset", "asset_type": "power_substation", "cls": "C0",
      "geom": "POINT(36.8 -1.3)"}, "23514", "infrastructure_asset_utility_is_c4"),
    ({"columns": {"sensitivity_basis": "' '"}}, "23514", "sensitivity_basis"),
    ({"with_register": False}, "23000", "has no register row"),                          # refused at COMMIT
    ({"with_register": False, "kind": "utility_asset"}, "23000", "has no register row"),
    ({"with_register": False, "kind": "dam_reservoir", "origin": "external_reference"}, "23000", "has no register row"),
    ({"asset_type": "motorway"}, "23514", "infrastructure_asset_type"),
    ({"kind": "bridge"}, "23514", "infrastructure_asset_family_kind"),                   # a road row on a bridge identity
    ({"geom": None}, "23000", "has no current geometry"),
    ({"geom": "POINT(36.8 -1.3)"}, "23514", "a road is one of"),
    ({"geom": "LINESTRING(39.60 -4.00, 39.61 -4.01)"}, "23514", "does not touch the county"),
    ({"is_synthetic": False}, "23000", "synthetic flag"),                                # a synthetic asset stored as real
    ({"origin": "external_reference"}, "23000", "synthetic flag"),                       # a 'real' asset on a synthetic dataset
    ({"columns": {"owner_operator": "NULL"}}, "23514", "infrastructure_asset_missing_operator"),
    ({"missing": "{source_date}"}, "23514", "infrastructure_asset_missing_source_date"),
    # 0027: dam-internal components are C4 by CHECK; a register row keeps its source observation
    ({"family": "dam_reservoir", "kind": "dam_reservoir", "asset_type": "dam_spillway_gate", "cls": "C0",
      "geom": "POINT(36.8 -1.3)"}, "23514", "infrastructure_asset_dam_internal_is_c4"),
    ({"family": "dam_reservoir", "kind": "dam_reservoir", "asset_type": "dam_spillway_gate", "cls": "C4",
      "geom": "POINT(36.8 -1.3)"}, "23000", "names no physical dam"),                # C4, but linked to no dam: at COMMIT
    ({"with_observation": False}, "23000", "has no source observation"),
])
def test_the_database_refuses_an_infrastructure_asset_without_class_register_row_geometry_or_honest_labels(infra_db, kw, state, fragment):
    w = infra_db.worker()
    try:
        with pytest.raises(DBAPIError) as exc:
            with w.begin() as c:
                _register(c, infra_db, **kw)
        assert exc.value.orig.pgcode == state and fragment in str(exc.value.orig), str(exc.value.orig)
        with w.begin() as c:                                                             # the same row, complete: accepted
            _register(c, infra_db)
    finally:
        w.dispose()
    assert q(infra_db, "SELECT count(*) FROM infrastructure_asset") == [(N + 1,)]
    assert q(infra_db, """SELECT count(*) FROM asset a WHERE a.kind = ANY(:k) AND NOT EXISTS
                            (SELECT 1 FROM infrastructure_asset i WHERE i.asset_uid = a.asset_uid AND i.sensitivity_class IN ('C0', 'C4'))""",
             k=list(P.TWIN_INFRASTRUCTURE_KINDS)) == [(0,)]


def test_the_register_and_its_history_are_append_only(infra_db):
    w, mig = infra_db.worker(), infra_db.migration_engine()
    try:
        for sql in ("UPDATE infrastructure_asset SET sensitivity_class = 'C0'", "DELETE FROM infrastructure_asset",
                    "TRUNCATE infrastructure_asset", "UPDATE infrastructure_dataset SET is_synthetic = false",
                    "UPDATE infrastructure_dataset SET c4_public_disclosure = 'generalised'", "DELETE FROM infrastructure_dataset",
                    "DELETE FROM infrastructure_public_generalised", "UPDATE asset SET kind = 'building' WHERE kind = 'utility_asset'",
                    "DELETE FROM restricted_access_audit"):
            assert _state(w, lambda c: c.execute(text(sql))) in ("42501", "23001"), sql          # no privilege, or the guard
            if "TRUNCATE" not in sql and "asset SET kind" not in sql:
                assert _state(mig, lambda c: c.execute(text(sql))) == "23001", sql               # the owner is bound by the guard
        # the worker cannot write a generalised cell, a grant or a read request by hand
        cell = ("INSERT INTO infrastructure_public_generalised (dataset_uid, admin_unit_uid, family, cell, cell_size_m, is_synthetic) "
                "SELECT dataset_uid, admin_unit_uid, 'utility', twin_infrastructure_generalise(ST_SetSRID(ST_MakePoint(36.8, -1.3), 4326)), "
                "1000, true FROM infrastructure_asset LIMIT 1")
        assert _state(w, lambda c: c.execute(text(cell))) == "23001"
        assert _state(w, lambda c: c.execute(text(
            "INSERT INTO infrastructure_access_grant (subject, capability, family, admin_unit_uid, action, organisation, "
            "agreement_reference, granted_by, approval_reference) SELECT 'me', 'institutional_read', 'utility', admin_unit_uid, "
            "'grant', 'x org', 'x ref', 'x by', 'x ok' FROM admin_unit WHERE code = 'KE-30'"))) == "42501"
    finally:
        w.dispose()
        mig.dispose()
    assert q(infra_db, "SELECT count(*), count(*) FILTER (WHERE sensitivity_class = 'C4') FROM infrastructure_asset") == [(N, N_C4)]


@pytest.mark.parametrize("state", ["validated", "validated_with_limitations"])
def test_no_infrastructure_coverage_record_can_say_validated_or_rest_on_synthetic_records(infra_db, state):
    w = infra_db.worker()
    ins = ("INSERT INTO coverage_record (layer, admin_unit_uid, dimension, state, origin_basis, evaluated_at, evidence_ref) "
           "VALUES (:l, CAST(:u AS uuid), 'geographic', CAST(:s AS coverage_state), CAST(:o AS data_origin[]), now(), 'by hand')")
    u = infra_db.units["KE-30"]
    try:
        for layer in ("infrastructure_roads", "infrastructure_utilities", "infrastructure_anything"):
            assert _state(w, lambda c: c.execute(text(ins), {"l": layer, "u": u, "s": state, "o": "{external_reference}"})) == "23514"
            for s in ("acquired", "processed_awaiting_qc", "not_acquired"):               # synthetic records are never coverage
                assert _state(w, lambda c: c.execute(text(ins), {"l": layer, "u": u, "s": s, "o": "{simulated}"})) == "23514"
        with w.begin() as c:                                                              # the honest states are accepted
            c.execute(text(ins), {"l": "infrastructure_roads", "u": u, "s": "not_acquired", "o": "{unavailable}"})
            c.execute(text(ins), {"l": "roads_of_another_layer", "u": u, "s": "acquired", "o": "{simulated}"})   # not this guard's layer
    finally:
        w.dispose()


# ---- access per role, by direct SQL ----------------------------------------------------------------------------------------

def test_a_credential_without_authority_reads_no_restricted_row_column_geometry_or_identifier(infra_db):
    """The access matrix, measured as each runtime role (document 23 §5)."""
    c4_wsp, c4_uid = _one(infra_db, "utility", "C4")
    c0_wsp, c0_uid = _one(infra_db, "road", "C0")
    probes = {
        "register rows": "SELECT count(*) FROM infrastructure_asset",
        "register C4 rows": "SELECT count(*) FROM infrastructure_asset WHERE sensitivity_class = 'C4'",
        "register row of the C4 asset": f"SELECT count(*) FROM infrastructure_asset WHERE asset_uid = '{c4_uid}'",
        "C4 operator column": f"SELECT count(owner_operator) FROM infrastructure_asset WHERE asset_uid = '{c4_uid}'",
        "C4 identity by wsp_id": f"SELECT count(*) FROM asset WHERE wsp_id = '{c4_wsp}'",
        "C4 identity by uid": f"SELECT count(*) FROM asset WHERE asset_uid = '{c4_uid}'",
        "utility identities": "SELECT count(*) FROM asset WHERE kind = 'utility_asset'",
        "C4 geometry": f"SELECT count(*) FROM asset_geometry_version WHERE asset_uid = '{c4_uid}'",
        "C4 geometry through the view": f"SELECT count(*) FROM v_asset_current_geometry WHERE asset_uid = '{c4_uid}'",
        "C4 source reference": f"SELECT count(*) FROM asset_xref WHERE asset_uid = '{c4_uid}'",
        "C4 source reference by id": "SELECT count(*) FROM asset_xref WHERE external_id LIKE 'SYN-%-utility-%'",
        "C4 on the issuance ledger": f"SELECT count(*) FROM wsp_identity_ledger WHERE wsp_id = '{c4_wsp}'",
        "utility on the issuance ledger": "SELECT count(*) FROM wsp_identity_ledger WHERE kind = 'utility_asset'",
        "C0 identity": f"SELECT count(*) FROM asset WHERE wsp_id = '{c0_wsp}'",
        "C0 geometry": f"SELECT count(*) FROM asset_geometry_version WHERE asset_uid = '{c0_uid}'",
        "generalised cells": "SELECT count(*) FROM infrastructure_public_generalised",
        "grants": "SELECT count(*) FROM infrastructure_access_grant",
        "read requests": "SELECT count(*) FROM infrastructure_read_request",
        "audit trail": "SELECT count(*) FROM restricted_access_audit",
        "read function": "SELECT twin_infrastructure_read(gen_random_uuid())",
        "request function": "SELECT twin_infrastructure_read_request('{\"mode\":\"area\",\"county\":\"KE-30\",\"family\":\"utility\"}', "
                            "'no authority', 'req-matrix-0001')",
    }
    DENIED = "permission denied"
    public = {"register rows": N_C0, "register C4 rows": 0, "register row of the C4 asset": 0, "C4 operator column": 0,
              "C4 identity by wsp_id": 0, "C4 identity by uid": 0, "utility identities": 0, "C4 geometry": 0,
              "C4 geometry through the view": 0, "C4 source reference": 0, "C4 source reference by id": 0,
              "C4 on the issuance ledger": 0, "utility on the issuance ledger": 0, "C0 identity": 1, "C0 geometry": 1,
              "generalised cells": 0, "grants": DENIED, "read requests": DENIED, "audit trail": DENIED}
    everything = {"register rows": N, "register C4 rows": N_C4, "register row of the C4 asset": 1, "C4 operator column": 1,
                  "C4 identity by wsp_id": 1, "C4 identity by uid": 1, "utility identities": PER_CELL * 3, "C4 geometry": 1,
                  "C4 geometry through the view": 1, "C4 source reference": 1, "C4 source reference by id": PER_CELL * 3,
                  "C4 on the issuance ledger": 1, "utility on the issuance ledger": PER_CELL * 3, "C0 identity": 1, "C0 geometry": 1,
                  "generalised cells": 0, "grants": 0, "read requests": 0, "audit trail": 0}
    expected = {
        "twin_api": {**public, "read function": DENIED, "request function": DENIED},
        # the review credential may CALL the functions — and without a verified, granted session they refuse (42501)
        "twin_reviewer": {**public, "read function": "42501", "request function": "42501"},
        "twin_contributor": {k: DENIED for k in probes},
        "twin_worker": {**everything, "read function": DENIED, "request function": DENIED},
        # BYPASSRLS reads the TABLES (what a dump needs); through the owner's view the owner's policies decide, and the
        # backup role is not the registrar — the same as for dwellings since 0018
        "twin_backup": {**everything, "C4 geometry through the view": 0, "read function": DENIED, "request function": DENIED},
    }
    measured = {}
    for role, want in expected.items():
        eng = infra_db.engine(role)
        got = {}
        try:
            for name, sql in probes.items():
                with eng.connect() as c:
                    try:
                        got[name] = c.execute(text(sql)).scalar()
                    except DBAPIError as exc:
                        got[name] = DENIED if "permission denied" in str(exc.orig) else exc.orig.pgcode
                    c.rollback()
        finally:
            eng.dispose()
        measured[role] = got
        assert got == want, (role, {k: (got[k], want[k]) for k in want if got[k] != want[k]})
    # the owner (the migration credential, as the owner role): every row — it is the registrar's peer (0018)
    mig = infra_db.migration_engine()
    try:
        with mig.connect() as c:
            assert c.execute(text(probes["register C4 rows"])).scalar() == N_C4
    finally:
        mig.dispose()
    # a role nobody named: nothing at all
    with infra_db.superuser().begin() as c:
        c.execute(text("CREATE ROLE m10_stranger LOGIN"))
    eng = infra_db.engine("m10_stranger")
    try:
        for sql in (probes["register rows"], probes["C4 identity by wsp_id"], probes["generalised cells"], probes["read function"]):
            with pytest.raises(DBAPIError) as exc:                    # it cannot even connect to the database
                with eng.begin() as c:
                    c.execute(text(sql))
            assert "permission denied" in str(exc.value.orig), sql
    finally:
        eng.dispose()
        with infra_db.superuser().begin() as c:
            c.execute(text("DROP ROLE m10_stranger"))
    out = __import__("os").environ.get("TWIN_M10_ACCESS_MATRIX_OUT")
    if out:
        with open(out, "w", encoding="utf-8") as f:
            json.dump({"evidence": "disposable PostgreSQL, SYNTHETIC records", "records": N, "c4": N_C4, "matrix": measured}, f,
                      indent=1, default=str)


def test_no_condition_a_public_reader_can_write_reaches_a_restricted_row(infra_db):
    """Row security is applied before the caller's conditions: filters, joins, functions and views all see C0 only."""
    api = infra_db.api()
    c4_wsp, c4_uid = _one(infra_db, "utility", "C4")
    attempts = [
        "SELECT count(*) FROM infrastructure_asset i JOIN asset a USING (asset_uid) WHERE i.family = 'utility'",
        "SELECT count(*) FROM asset a LEFT JOIN infrastructure_asset i USING (asset_uid) WHERE a.kind = 'utility_asset'",
        f"SELECT count(*) FROM asset_geometry_version v WHERE v.asset_uid = '{c4_uid}' OR v.asset_uid IN (SELECT asset_uid FROM asset WHERE kind = 'utility_asset')",
        "SELECT count(*) FROM v_asset_current_geometry g JOIN asset a USING (asset_uid) WHERE a.kind IN ('utility_asset')",
        "SELECT count(*) FROM asset_xref x WHERE x.source_id = 'm10.synthetic_fixture' AND x.external_id LIKE '%utility%'",
        "SELECT count(*) FROM infrastructure_asset WHERE family = 'facility' AND sensitivity_class = 'C4'",
        "SELECT count(*) FROM (SELECT asset_uid FROM infrastructure_asset EXCEPT SELECT asset_uid FROM infrastructure_asset WHERE sensitivity_class = 'C0') x",
    ]
    try:
        with api.connect() as c:
            for sql in attempts:
                assert c.execute(text(sql)).scalar() == 0, sql
            assert c.execute(text("SELECT count(*) FROM infrastructure_asset WHERE sensitivity_class <> 'C0' OR true")).scalar() == N_C0
            assert c.execute(text("SELECT count(*) FROM asset_xref WHERE source_id = 'm10.synthetic_fixture'")).scalar() == N_C0
            assert c.execute(text("SELECT count(DISTINCT sensitivity_class) FROM infrastructure_asset")).scalar() == 1
            # the spatial lookup the API uses returns public assets only, and still uses the spatial index
            plan = "\n".join(r[0] for r in c.execute(text(
                "EXPLAIN SELECT a.wsp_id FROM asset_geometry_version v JOIN infrastructure_asset i ON i.asset_uid = v.asset_uid "
                "JOIN asset a ON a.asset_uid = v.asset_uid WHERE v.superseded_at IS NULL AND v.geom && ST_MakeEnvelope(36.6, -1.5, 37.2, -1.1, 4326)")))
            assert "infrastructure_asset" in plan
    finally:
        api.dispose()


# ---- the audited read of C4 --------------------------------------------------------------------------------------------------

AREA = {"mode": "area", "county": "KE-30", "family": "utility"}


def test_restricted_infrastructure_is_read_only_by_a_verified_account_with_an_owner_grant(infra_db):
    rev = reviewer_engine(infra_db)
    c4_wsp, c4_uid = _one(infra_db, "utility", "C4")
    try:
        # no grant exists: nobody reads — whatever the role, whatever the reason
        for subject, role in ((None, None), (USER, "user"), (AUTHORITY, "authority"), (STAFF, "staff"), ("weespas-admin-0001", "admin")):
            with pytest.raises(DBAPIError) as exc:
                read_request(rev, AREA, "trying without authority", "req-nogrant-0001", subject, role)
            assert exc.value.orig.pgcode == "42501", (subject, role)
            with pytest.raises(DBAPIError) as exc:
                read_request(rev, {"mode": "asset", "wsp_id": c4_wsp}, "trying without authority", "req-nogrant-0002", subject, role)
            assert exc.value.orig.pgcode == "42501", (subject, role)
        assert q(infra_db, "SELECT count(*) FROM restricted_access_audit") == [(0,)]

        grant(infra_db, AUTHORITY, "utility", "KE-30")                      # TEST FIXTURE grant: utilities of one county
        doc = restricted(rev, AREA, "network outage coordination (synthetic test)", "req-grant-0001", AUTHORITY, "authority")
        assert doc["count"] == PER_CELL and doc["capability"] == "institutional_read" and doc["truncated"] is False
        a = doc["assets"][0]
        assert a["sensitivity_class"] == "C4" and a["family"] == "utility" and a["synthetic"] is True
        assert a["geometry"]["type"] in ("Point", "LineString")
        # The page is ordered by wsp_id (a random ULID), and the fixture declares the operator MISSING on some records:
        # the first asset is either one with its synthetic operator or one whose operator is declared missing — never
        # an undeclared gap — and the cell holds operators.
        if "owner_operator" in a["missing_metadata"]:
            assert a["owner_operator"] is None
        else:
            assert a["owner_operator"].startswith("SYNTHETIC Operator")
        assert any((x["owner_operator"] or "").startswith("SYNTHETIC Operator") for x in doc["assets"])
        assert a["source"]["source_id"] == "m10.synthetic_fixture" and a["source_record_id"].startswith("SYN-KE-30-utility-")
        # every read is on record: who, what, when, why — one row for the request, one per asset returned
        audit = q(infra_db, "SELECT subject, role, action, asset_uid::text, reason, request_id, recorded_by FROM restricted_access_audit ORDER BY at")
        assert len(audit) == 1 + PER_CELL
        assert audit[0][:3] == (AUTHORITY, "authority", "infrastructure.area.read_requested") and audit[0][3] is None
        assert {r[2] for r in audit[1:]} == {"infrastructure.read_restricted"}
        assert {r[3] for r in audit[1:]} == {x[0] for x in q(infra_db, """SELECT i.asset_uid::text FROM infrastructure_asset i
            JOIN admin_unit u USING (admin_unit_uid) WHERE i.family = 'utility' AND u.code = 'KE-30'""")}
        assert {r[4] for r in audit} == {"network outage coordination (synthetic test)"} and {r[6] for r in audit} == {"twin_reviewer"}
        assert {a["audit_uid"] for a in doc["assets"]} == {x[0] for x in q(infra_db, "SELECT audit_uid::text FROM restricted_access_audit WHERE asset_uid IS NOT NULL")}

        # the grant is for ONE family in ONE county, for ONE account, for the capability of ITS role
        for scope, subject, role in (({**AREA, "county": "KE-28"}, AUTHORITY, "authority"),
                                     ({**AREA, "family": "facility"}, AUTHORITY, "authority"),
                                     (AREA, OTHER_AUTHORITY, "authority"), (AREA, STAFF, "staff"), (AREA, AUTHORITY, "user"),
                                     (AREA, AUTHORITY, "staff"), (AREA, None, None)):
            with pytest.raises(DBAPIError) as exc:
                read_request(rev, scope, "outside the grant", "req-outside-0001", subject, role)
            assert exc.value.orig.pgcode == "42501", (scope, subject, role)
        # by identifier: its own county → the record; another county, a public asset, an unknown identifier → one answer
        one = restricted(rev, {"mode": "asset", "wsp_id": c4_wsp}, "single asset (synthetic test)", "req-grant-0002", AUTHORITY, "authority")
        assert one["count"] == 1 and one["assets"][0]["wsp_id"] == c4_wsp
        elsewhere = _one(infra_db, "utility", "C4", "KE-28")[0]
        for wsp in (elsewhere, _one(infra_db, "road", "C0")[0], _one(infra_db, "facility", "C4")[0], "wsp:utility_asset:" + "0" * 26):
            assert read_request(rev, {"mode": "asset", "wsp_id": wsp}, "probing", "req-probe-0001", AUTHORITY, "authority") is None, wsp
        n_before = q(infra_db, "SELECT count(*) FROM restricted_access_audit")[0][0]
        assert n_before == 1 + PER_CELL + 2                                  # the probes recorded nothing: nothing was read

        # staff break-glass is a capability of its own, granted separately
        grant(infra_db, STAFF, "utility", "KE-30")                           # institutional_read — not the capability of a staff role
        with pytest.raises(DBAPIError):
            read_request(rev, AREA, "break glass (synthetic test)", "req-staff-0001", STAFF, "staff")
        grant(infra_db, STAFF, "utility", "KE-30", capability="staff_break_glass")
        doc = restricted(rev, {**AREA, "limit": 5}, "break glass (synthetic test)", "req-staff-0002", STAFF, "staff")
        assert doc["capability"] == "staff_break_glass" and doc["count"] == 5 and doc["truncated"] is True
        nxt = restricted(rev, {**AREA, "limit": 5, "after": doc["next_after"]}, "break glass, next page", "req-staff-0003", STAFF, "staff")
        assert nxt["count"] == 5 and not {a["wsp_id"] for a in nxt["assets"]} & {a["wsp_id"] for a in doc["assets"]}
        assert min(a["wsp_id"] for a in nxt["assets"]) > doc["next_after"]
        # a bounding box that holds nothing: an empty answer, and still a recorded read
        empty = restricted(rev, {**AREA, "bbox": [39.0, -4.2, 39.1, -4.1]}, "empty area (synthetic test)", "req-grant-0003", AUTHORITY, "authority")
        assert empty["count"] == 0 and empty["assets"] == []
        assert q(infra_db, "SELECT count(*) FROM restricted_access_audit WHERE action = 'infrastructure.read_restricted_empty'") == [(1,)]
        # bounds are the database's: no more than 100 per request, a real bounding box, a known family and county
        for scope in ({**AREA, "limit": 101}, {**AREA, "limit": 0}, {**AREA, "bbox": [37, -1, 36, -2]}, {**AREA, "bbox": [1, 2, 3]},
                      {**AREA, "family": "pipeline"}, {**AREA, "county": "KE-99"}, {"mode": "everything"}, {**AREA, "after": "x"}):
            with pytest.raises(DBAPIError) as exc:
                read_request(rev, scope, "out of bounds", "req-bounds-0001", AUTHORITY, "authority")
            assert exc.value.orig.pgcode == "22023", scope
        for reason, rid in (("", "req-reason-0001"), ("  ", "req-reason-0001"), ("x" * 501, "req-reason-0001"), ("fine reason", "short")):
            with pytest.raises(DBAPIError) as exc:
                read_request(rev, AREA, reason, rid, AUTHORITY, "authority")
            assert exc.value.orig.pgcode == "42501", (reason[:10], rid)
    finally:
        rev.dispose()


def test_a_restricted_read_needs_a_committed_request_of_the_same_account_and_a_grant_still_in_force(infra_db):
    from PE.ops.db import assertions as A
    from .conftest import twin_assertion
    rev = reviewer_engine(infra_db)
    grant(infra_db, AUTHORITY, "utility", "KE-30")
    grant(infra_db, OTHER_AUTHORITY, "utility", "KE-30")
    try:
        # request and read in ONE transaction: refused — a rollback would erase who asked
        with pytest.raises(DBAPIError) as exc:
            with rev.begin() as c:
                A.establish(c, twin_assertion(AUTHORITY, "authority"), A.AUD_TWIN)
                req = c.execute(text("SELECT twin_infrastructure_read_request(CAST(:s AS jsonb), 'same transaction', 'req-xact-0001')"),
                                {"s": json.dumps(AREA)}).scalar()
                c.execute(text("SELECT twin_infrastructure_read(CAST(:u AS uuid))"), {"u": str(req)})
        assert exc.value.orig.pgcode == "42501" and "must be committed" in str(exc.value.orig)
        assert q(infra_db, "SELECT count(*) FROM restricted_access_audit") == [(0,)]

        req = read_request(rev, AREA, "a committed request (synthetic test)", "req-commit-0001", AUTHORITY, "authority")
        for subject, role, why in ((OTHER_AUTHORITY, "authority", "another account"), (None, None, "no verified session")):
            with pytest.raises(DBAPIError) as exc:
                read(rev, req, subject, role)
            assert exc.value.orig.pgcode == "42501" and why in str(exc.value.orig), str(exc.value.orig)
        with pytest.raises(DBAPIError):
            read(rev, uuid.uuid4(), AUTHORITY, "authority")                  # no such request
        # a read that is rolled back loses its own audit rows — the committed request still says who asked and why
        with rev.connect() as c:
            A.establish(c, twin_assertion(AUTHORITY, "authority"), A.AUD_TWIN)
            assert c.execute(text("SELECT twin_infrastructure_read(CAST(:u AS uuid))"), {"u": str(req)}).scalar()["count"] == PER_CELL
            c.rollback()
        assert q(infra_db, "SELECT action, subject, reason FROM restricted_access_audit") == [
            ("infrastructure.area.read_requested", AUTHORITY, "a committed request (synthetic test)")]
        # the grant is withdrawn between the request and the read: the read is refused
        grant(infra_db, AUTHORITY, "utility", "KE-30", action="withdraw")
        with pytest.raises(DBAPIError) as exc:
            read(rev, req, AUTHORITY, "authority")
        assert exc.value.orig.pgcode == "42501" and "no grant in force" in str(exc.value.orig)
        # a grant with an end date that has passed is no grant; an expired request is no request
        grant(infra_db, AUTHORITY, "utility", "KE-30", valid_until="2020-01-01T00:00:00Z")
        with pytest.raises(DBAPIError):
            read_request(rev, AREA, "after the end date", "req-expired-0001", AUTHORITY, "authority")
        req2 = read_request(rev, AREA, "to be left to expire", "req-expire-0002", OTHER_AUTHORITY, "authority")
        with infra_db.superuser().begin() as c:                               # the clock, moved by the test only
            c.execute(text("ALTER TABLE infrastructure_read_request DISABLE TRIGGER trg_infrastructure_read_request_append_only"))
            c.execute(text("UPDATE infrastructure_read_request SET expires_at = now() - interval '1 second' WHERE request_uid = :u"), {"u": req2})
            c.execute(text("ALTER TABLE infrastructure_read_request ENABLE TRIGGER trg_infrastructure_read_request_append_only"))
        with pytest.raises(DBAPIError) as exc:
            read(rev, req2, OTHER_AUTHORITY, "authority")
        assert "has expired" in str(exc.value.orig)
        assert q(infra_db, "SELECT count(*) FROM restricted_access_audit WHERE action = 'infrastructure.read_restricted'") == [(0,)]
    finally:
        rev.dispose()


# ---- public generalisation (06 §4) ---------------------------------------------------------------------------------------

def test_sensitive_geometry_is_public_only_as_a_grid_cell_and_only_by_a_recorded_decision(new_twin, bundle):
    withheld, generalised = new_twin(), new_twin()
    for db in (withheld, generalised):
        db.units = county_squares(db)
    ingest(withheld, bundle)                                                  # the default: nothing public at all
    assert q(withheld, "SELECT count(*) FROM infrastructure_public_generalised") == [(0,)]
    ingest(generalised, synthetic_bundle(per_cell=PER_CELL, c4_public_disclosure="generalised",
                                         decision_uid=generalisation_decision(generalised)))   # a SYNTHETIC verified decision
    cells = q(generalised, """SELECT g.family, g.cell_size_m, ST_Area(ST_Transform(g.cell, 32737)), ST_NPoints(g.cell), g.is_synthetic,
                                     (SELECT count(*) FROM infrastructure_asset i JOIN asset_geometry_version v USING (asset_uid)
                                       WHERE i.sensitivity_class = 'C4' AND i.family = g.family AND i.admin_unit_uid = g.admin_unit_uid
                                         AND ST_Covers(g.cell, ST_Centroid(v.geom))),
                                     (SELECT count(*) FROM infrastructure_asset i JOIN asset_geometry_version v USING (asset_uid)
                                       WHERE i.sensitivity_class = 'C0' AND ST_Equals(v.geom, g.cell))
                                FROM infrastructure_public_generalised g""")
    assert 0 < len(cells) <= N_C4 and {c[0] for c in cells} == {"utility", "facility"}
    for fam, size, area, npoints, syn, c4_inside, _ in cells:
        assert size == 1000 and area == pytest.approx(1_000_000, rel=1e-6) and npoints == 5 and syn is True and c4_inside >= 1
    # every C4 asset is inside a published cell of its family; the cell carries no identifier, type, operator or count
    assert q(generalised, """SELECT count(*) FROM infrastructure_asset i JOIN asset_geometry_version v USING (asset_uid)
                              WHERE i.sensitivity_class = 'C4' AND NOT EXISTS (SELECT 1 FROM infrastructure_public_generalised g
                                 WHERE g.family = i.family AND ST_Covers(g.cell, ST_Centroid(v.geom)))""") == [(0,)]
    cols = {r[0] for r in q(generalised, "SELECT column_name FROM information_schema.columns WHERE table_name = 'infrastructure_public_generalised'")}
    assert cols == {"generalised_uid", "dataset_uid", "admin_unit_uid", "family", "cell", "cell_size_m", "is_synthetic", "recorded_at"}
    def public_cells():
        api = generalised.api()
        try:
            with api.connect() as c:                                          # the public reader: cells, and still no C4 row
                assert c.execute(text("SELECT count(*) FROM infrastructure_asset WHERE sensitivity_class = 'C4'")).scalar() == 0
                return c.execute(text("SELECT count(*) FROM infrastructure_public_generalised")).scalar()
        finally:
            api.dispose()
    # 0027: a decided dataset alone shows nothing — an ACTIVE disclosure policy for the family and county must be in force too
    assert public_cells() == 0
    publish_generalised(generalised)
    assert public_cells() == len(cells)
    revoke_owner_key(generalised)                                             # the Owner key is withdrawn: every decision with it
    assert public_cells() == 0
    # a finer cell, a shifted cell or a raw geometry cannot be stored as "generalised" — even with the guard bypassed
    su = generalised.superuser()
    try:
        for cell in ("ST_Expand(ST_SetSRID(ST_MakePoint(36.8, -1.3), 4326), 0.0001)",
                     "ST_Translate(twin_infrastructure_generalise(ST_SetSRID(ST_MakePoint(36.8, -1.3), 4326)), 0.001, 0)",
                     "ST_Transform(ST_MakeEnvelope(250000, 9850000, 250100, 9850100, 32737), 4326)"):
            def bad(c, cell=cell):
                c.execute(text("ALTER TABLE infrastructure_public_generalised DISABLE TRIGGER trg_infrastructure_public_generalised_guard"))
                c.execute(text(f"""INSERT INTO infrastructure_public_generalised (dataset_uid, admin_unit_uid, family, cell, cell_size_m, is_synthetic)
                                   SELECT dataset_uid, admin_unit_uid, 'utility', {cell}, 1000, true FROM infrastructure_asset LIMIT 1"""))
            assert _state(su, bad) == "23514", cell
        assert _state(su, lambda c: c.execute(text("UPDATE infrastructure_public_generalised SET cell_size_m = 100"))) in ("23001", "23514")
    finally:
        su.dispose()
    # a restore loads rows with an EMPTY search_path: the CHECK's function must work there (it pins its own)
    with generalised.superuser().begin() as c:
        c.execute(text("SET LOCAL search_path = ''"))
        assert c.execute(text("SELECT count(*) FROM public.infrastructure_public_generalised g "
                              "WHERE public.ST_AsBinary(g.cell) = public.ST_AsBinary(public.twin_infrastructure_generalise(g.cell))")).scalar() == len(cells)
    # the decision is part of the dataset: 'generalised' without a verified decision is not storable
    assert _state(generalised.superuser(), lambda c: c.execute(text(
        "INSERT INTO infrastructure_dataset (generation_uid, source_id, catalogue_ref, contract_version, source_version, source_date, "
        "licence, licence_state, is_synthetic, labels, crs_declared, bundle_sha256, record_count, c4_public_disclosure) "
        "SELECT generation_uid, source_id, catalogue_ref, contract_version, 'v2', source_date, licence, licence_state, is_synthetic, "
        "labels, crs_declared, bundle_sha256, 1, 'generalised' FROM infrastructure_dataset"))) == "42501"
