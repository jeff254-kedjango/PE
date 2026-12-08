"""M8 closure — twin flood validation fails closed (twin migration 0024, twin/flood_contract.py, twin/ingest_flood.py,
twin/api/flood.py), on throwaway PostgreSQL clusters.

The rule: a flood layer × county is `validated_with_limitations` only behind a VERIFIED FORMAL PASS — an evidence row
of the exact product (checksum, run, generation, model), with a correct integrity hash, an independently mapped
observation that is no file of the run, classified formal, under the Project Owner's approvals of exactly the CSI
threshold and exactly the binary-extent rule scored, both rows of a registry no runtime credential can write.

EVERYTHING HERE IS SYNTHETIC. The flood run is the dev/flood pipeline on hand-made terrain; the "observed extents" are
derived from its own products; the approvals are TEST-ONLY rows written into disposable test databases
(flood_support.add_test_only_approvals) and TEST-ONLY temporary files for the harness. None of it is an observation, a
validation of any flood product or a decision of the Project Owner. The registry and the approvals file SHIP EMPTY
(pinned below): real-world flood CSI stays NOT VERIFIED — DATA-BLOCKED.

The numbered tests are the fifteen required cases; test_flood_forged_validation.py holds the before / after proof."""
from __future__ import annotations

import copy
import hashlib
import json
import re
import subprocess
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.ops.db import privileges as P
from PE.twin import flood_contract as C
from PE.twin import ingest_flood as F
from PE.twin import migrate as M
from PE.twin import schema_check

from .api_support import Api, keys  # noqa: F401
from .flood_support import (IMERG, TWI, add_test_only_approvals, changed, flood_run, flood_validation, ingest,  # noqa: F401
                            ingest_m3_units, measured, q, register, rehash, withdraw_approval)

REPO = Path(__file__).resolve().parents[2]
MIGRATION = REPO / "twin" / "migrations" / "0024_m8_flood_formal_validation.sql"
RUNTIME_ROLES = ("twin_worker", "twin_api", "twin_reviewer", "twin_contributor")


@pytest.fixture
def vdb(twin, m3_bundle, flood_run):
    """A twin database with the three (synthetic) counties and the synthetic flood run registered: 15 products, all
    NOT VERIFIED, every coverage record 'processed_awaiting_qc' or the state of a layer without data."""
    ingest_m3_units(twin, m3_bundle)
    ingest(twin, flood_run["bundle"])
    return twin


def _api(db, keys):
    return Api(SimpleNamespace(db=db, worker=db.worker), keys, review=False)


def _point(db, iso):
    return q(db, """SELECT ST_X(p), ST_Y(p) FROM (SELECT ST_PointOnSurface(b.geom) AS p FROM admin_boundary_version b
                      JOIN admin_unit u USING (admin_unit_uid) WHERE u.code = :i ORDER BY b.version LIMIT 1) x""", i=iso)[0]


def _view(db, keys, layer=TWI):
    """What the three public flood routes say: ({county: coverage entry}, [products of the layer], {county: /at entry})."""
    a = _api(db, keys)
    try:
        cov = {c["county"]: c for c in a.get("/v1/flood/coverage", layer=layer).json()["coverage"]}
        products = a.get("/v1/flood/products", layer=layer).json()["products"]
        at = {}
        for iso in C.COUNTIES:
            lon, lat = _point(db, iso)
            at[iso] = a.get("/v1/flood/at", lon=lon, lat=lat, layer=layer).json()["layers"][0]
        return cov, products, at
    finally:
        a.close()


def _states(db, iso, layer=TWI):
    return {r[0] for r in q(db, """SELECT c.state::text FROM v_coverage_current c JOIN admin_unit u USING (admin_unit_uid)
                                    WHERE c.layer = :l AND u.code = :i""", l=layer, i=iso)}


def _evidence(db):
    return q(db, """SELECT u.code, e.result_class, e.acceptance, e.threshold, e.recorded_by FROM flood_validation_evidence e
                      JOIN flood_product f USING (product_uid) JOIN admin_unit u USING (admin_unit_uid) ORDER BY e.recorded_at""")


def _never_elevated(db, keys, iso="KE-30", layer=TWI):
    """The fail-closed outcome on every path: records, coverage route, product route, point route."""
    assert _states(db, iso, layer) == {"processed_awaiting_qc"}
    cov, products, at = _view(db, keys, layer)
    assert (cov[iso]["state"], cov[iso]["value"], cov[iso]["value_status"]) == ("processed_awaiting_qc", None, "withheld")
    assert "NOT a statement of low or no flood hazard" in cov[iso]["value_reason"]
    assert (at[iso]["state"], at[iso]["value"], at[iso]["value_status"]) == ("processed_awaiting_qc", None, "withheld")
    mine = [p for p in products if p["county"] == iso]
    assert mine and all(p["coverage_state"] == "processed_awaiting_qc" and p["value_status"] == "withheld" for p in mine)
    assert all(p["validation"]["status"] in ("NOT VERIFIED", "FORMAL FAIL") for p in mine)
    assert q(db, "SELECT count(*) FROM v_flood_formal_validation WHERE elevates") == [(0,)]
    return cov, mine, at


def _verify(db):
    eng = db.api()
    try:
        return F.verify(eng)
    finally:
        eng.dispose()


_ROW_SQL = """
    INSERT INTO flood_validation_evidence (product_uid, generation_uid, bundle_sha256, run_id, product_sha256, model_id,
            model_version, record_format, record_sha256, record_text, evidence_class, result_class, acceptance, metric, rule_layer,
            rule_op, rule_value, threshold, hits, misses, false_alarms, compared_cells, csi, observation_sha256,
            observation_source, threshold_approval_uid, rule_approval_uid)
    SELECT p.product_uid, p.generation_uid, :bundle, :run_id, :product_sha, :model_id, :model_version, 'pe-flood-validation/2',
           :record_sha, :record_text, :evidence_class, :result_class, :acceptance, 'csi', :rule_layer, :rule_op, :rule_value,
           CAST(:threshold AS double precision), :hits, :misses, :false_alarms, :compared_cells, :csi, :observation_sha,
           CAST(:observation_source AS jsonb), CAST(:threshold_approval AS uuid), CAST(:rule_approval AS uuid)
      FROM flood_product p JOIN admin_unit u USING (admin_unit_uid)
     WHERE p.layer = :layer AND u.code = :iso ORDER BY p.recorded_at LIMIT 1"""


def _row(record, iso="KE-30", **over) -> dict:
    """The evidence row `register_validation` would write for a record — for writing it BY HAND, changed."""
    f = C.check_validation_record(record)
    return {"bundle": f["run"]["bundle_sha256"], "run_id": f["run"]["run_id"], "product_sha": f["product"]["sha256"],
            "model_id": f["run"]["model_id"], "model_version": f["run"]["model_version"], "record_sha": f["record_sha256"],
            "record_text": f["record_text"], "evidence_class": f["evidence_class"], "result_class": f["result_class"],
            "acceptance": f["acceptance"], "rule_layer": f["rule"]["layer"], "rule_op": f["rule"]["op"],
            "rule_value": f["rule"]["value"], "threshold": f["threshold"], "hits": f["hits"], "misses": f["misses"],
            "false_alarms": f["false_alarms"], "compared_cells": f["compared_cells"], "csi": f["csi"],
            "observation_sha": f["observation_sha256"], "observation_source": json.dumps(f["observation_source"]),
            "threshold_approval": None, "rule_approval": None, "layer": f["product"]["layer"], "iso": iso, **over}


def _forged_row(record, change, iso="KE-30", **over) -> dict:
    """A row written by hand whose hashed text is the record AFTER `change` (hash recomputed), with the columns that
    `over` names changed to agree with it — an internally consistent forgery."""
    forged = rehash(record, change)
    return _row(record, iso, record_text=C.validation_record_text(forged), record_sha=forged["record_sha256"], **over)


def _insert_row(engine, params) -> None:
    try:
        with engine.begin() as c:
            assert c.execute(text(_ROW_SQL), params).rowcount == 1
    finally:
        engine.dispose()


def _refused_row(engine, params, match: str) -> None:
    with pytest.raises(DBAPIError, match=match):
        _insert_row(engine, params)


# ---- the registry and the migration ----------------------------------------------------------------------------------

def test_the_shipped_registry_and_the_shipped_approvals_file_are_empty(twin):
    """Nothing is approved: not in the database a migration builds, not in the file the harness reads."""
    assert q(twin, "SELECT count(*) FROM flood_validation_approval") == [(0,)]
    assert q(twin, "SELECT count(*) FROM flood_validation_evidence") == [(0,)]
    assert q(twin, "SELECT count(*) FROM v_flood_formal_validation") == [(0,)]
    eng = twin.api()
    try:
        with eng.connect() as c:
            assert F.approvals_in_force(c) == []
    finally:
        eng.dispose()
    # no migration writes an approval or an evidence row (0024 creates the tables; nothing else names them)
    for path in sorted((REPO / "twin" / "migrations").glob("*.sql")):
        sql = re.sub(r"--[^\n]*", "", path.read_text()).upper()
        assert "INSERT INTO FLOOD_VALIDATION" not in sql and "COPY FLOOD_VALIDATION" not in sql, path.name
    doc = json.loads((REPO / "dev" / "flood" / "owner-approvals.json").read_text())
    assert (doc["format"], doc["approvals"]) == ("pe-flood-owner-approvals/1", []) and sorted(doc) == ["approvals", "description", "format"]
    # the provisional 0.5 decides nothing anywhere in the twin
    assert C.PROVISIONAL_CSI_THRESHOLD == 0.5 and not hasattr(C, "CSI_THRESHOLD")
    for src in ("twin/api/flood.py", "twin/ingest_flood.py"):
        assert "CSI_THRESHOLD" not in (REPO / src).read_text() and ">= 0.5" not in (REPO / src).read_text(), src


def test_runtime_roles_cannot_write_the_approval_registry(vdb, flood_validation):
    """No runtime credential approves anything: no INSERT / UPDATE / DELETE / TRUNCATE privilege, and — were one ever
    granted by mistake — the trigger still refuses a writer that is not the owner path. The owner path is append-only."""
    approve = ("INSERT INTO flood_validation_approval (action, kind, metric, threshold, approved_by, decision_reference, decided_on) "
               "VALUES ('approve', 'csi_threshold', 'csi', 0.5, 'Project Owner', 'OD-99 (invented)', DATE '2026-12-07')")
    with vdb.superuser().connect() as c:
        acl = {(r[0], r[1]) for r in c.execute(text(
            "SELECT grantee, privilege_type FROM information_schema.role_table_grants WHERE table_name = 'flood_validation_approval'"))}
        assert {g for g, _ in acl} >= {"twin_worker", "twin_api", "twin_reviewer"}
        assert {(g, p) for g, p in acl if g in RUNTIME_ROLES} == {("twin_worker", "SELECT"), ("twin_api", "SELECT"),
                                                                  ("twin_reviewer", "SELECT")}        # read, nothing else
        for role in RUNTIME_ROLES:
            for priv in ("INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"):
                assert not c.execute(text("SELECT has_table_privilege(:r, 'flood_validation_approval', :p)"), {"r": role, "p": priv}).scalar()
            assert not c.execute(text("SELECT twin_flood_trusted_writer(:r)"), {"r": role}).scalar(), role
        # no SECURITY DEFINER function of 0024: nothing runs with the owner's rights for a runtime caller
        assert c.execute(text("SELECT count(*) FROM pg_proc WHERE proname LIKE 'twin\\_flood\\_%' AND prosecdef")).scalar() == 0
        assert P.audit(c, vdb.model) == [] and schema_check.findings(c, vdb.model) == []
    assert "flood_validation_approval" in P.TWIN.migration_only and "flood_validation_approval" in P.TWIN.append_only
    assert "flood_validation_evidence" in P.TWIN.append_only and "flood_validation_evidence" not in P.TWIN.migration_only
    for role in RUNTIME_ROLES:
        eng = vdb.engine(role)
        try:
            for sql in (approve, "UPDATE flood_validation_approval SET threshold = 0.1", "DELETE FROM flood_validation_approval",
                        "TRUNCATE flood_validation_approval"):
                with pytest.raises(DBAPIError, match="permission denied"):
                    with eng.begin() as c:
                        c.execute(text(sql))
        finally:
            eng.dispose()
    # a mistaken grant does not make a runtime role an approver: the database reads WHO writes
    su = vdb.superuser()
    try:
        with su.begin() as c:
            c.execute(text("GRANT INSERT ON flood_validation_approval TO twin_worker"))
        with pytest.raises(DBAPIError, match="cannot record a Project Owner approval"):
            with vdb.worker().begin() as c:
                c.execute(text(approve))
        with su.connect() as c:
            assert any("flood_validation_approval" in f for f in P.audit(c, vdb.model))      # and the audit reports the grant
        with su.begin() as c:
            c.execute(text("REVOKE INSERT ON flood_validation_approval FROM twin_worker"))
    finally:
        su.dispose()
    assert q(vdb, "SELECT count(*) FROM flood_validation_approval") == [(0,)]
    # the owner path records (TEST-ONLY rows here), stamped by the database, and cannot rewrite or delete
    uids = add_test_only_approvals(vdb, flood_validation)
    assert q(vdb, "SELECT kind, recorded_by, approved_by LIKE 'TEST FIXTURE%' FROM flood_validation_approval ORDER BY kind") == [
        ("binary_extent_rule", vdb.model.migrator, True), ("csi_threshold", vdb.model.migrator, True)]
    eng = vdb.migration_engine()
    try:
        for sql in ("UPDATE flood_validation_approval SET threshold = 0.1", "DELETE FROM flood_validation_approval",
                    "TRUNCATE flood_validation_approval", "TRUNCATE flood_validation_approval CASCADE"):
            with pytest.raises(DBAPIError, match="append-only|cannot truncate a table referenced in a foreign key"):
                with eng.begin() as c:
                    c.execute(text(sql))
        for bad, why in ((("approve", "csi_threshold", "f1", 0.5, None, None, None, None), "flood_validation_approval_shape"),
                         (("approve", "csi_threshold", "csi", 0.0, None, None, None, None), "flood_validation_approval_shape"),
                         (("approve", "csi_threshold", "csi", 1.5, None, None, None, None), "flood_validation_approval_shape"),
                         (("approve", "binary_extent_rule", None, None, TWI, "<", 9.0, None), "flood_validation_approval_shape"),
                         (("approve", "binary_extent_rule", None, None, "ndvi", "<=", 9.0, None), "flood_validation_approval_shape"),
                         (("approve", "binary_extent_rule", "csi", 0.5, TWI, "<=", 9.0, None), "flood_validation_approval_shape"),
                         (("withdraw", "csi_threshold", None, None, None, None, None, uids["rule"]), "names an approval of the same kind"),
                         (("withdraw", "csi_threshold", None, None, None, None, None, str(uuid.uuid4())), "names an approval of the same kind")):
            with pytest.raises(DBAPIError, match=why):
                with eng.begin() as c:
                    c.execute(text("INSERT INTO flood_validation_approval (action, kind, metric, threshold, rule_layer, rule_op, "
                                   "rule_value, withdraws, approved_by, decision_reference, decided_on) VALUES (:a, :k, :m, :t, :l, "
                                   ":o, :v, CAST(:w AS uuid), 'TEST FIXTURE', 'TEST-ONLY', DATE '2020-01-01')"),
                              dict(zip("akmtlovw", bad)))
    finally:
        eng.dispose()


def test_migration_0024_is_forward_only_and_an_upgrade_keeps_every_record(new_twin, m3_bundle, flood_run):
    mig = REPO / "twin" / "migrations"
    assert [p.name for p in sorted(mig.glob("0024*.sql"))] == [MIGRATION.name] and M.latest_version() >= 24
    for name in sorted(p.name for p in mig.glob("00*.sql") if p.name < "0024"):          # 0001–0023 as committed at fa1fc89
        committed = subprocess.run(["git", "-C", str(REPO), "show", f"fa1fc89:twin/migrations/{name}"],
                                   capture_output=True, check=True).stdout
        assert hashlib.sha256(committed).hexdigest() == hashlib.sha256((mig / name).read_bytes()).hexdigest(), name
    sql = re.sub(r"--[^\n]*", "", MIGRATION.read_text()).upper()
    for forbidden in ("SECURITY DEFINER", "CREATE OR REPLACE", "ALTER TABLE", "DROP ", "GRANT ", "UPDATE FLOOD", "DELETE FROM",
                      "INSERT INTO", "DISABLE TRIGGER"):
        assert forbidden not in sql, forbidden
    # a database at 23 that holds a registered run — including a product someone DECLARED measured, and its coverage
    from .identity_support import catalog_lines
    from .test_flood_forged_validation import _FORGED_COVERAGE, _FORGED_PRODUCT
    db = new_twin(target=23)
    ingest_m3_units(db, m3_bundle, check_ready=False)
    eng = db.worker()
    try:
        with eng.begin() as c:
            F.record_layers_without_product(c, F._units(c), evidence="before the upgrade")
    finally:
        eng.dispose()
    su = db.superuser()
    try:
        with su.begin() as c:
            c.execute(text("""INSERT INTO flood_product (generation_uid, admin_unit_uid, layer, product_class, storage_area, run_id,
                                  rel_path, sha256, bytes, crs, resolution_m, resolution_label, units, nodata, footprint, scenario_id,
                                  scenario, scenario_date, return_period, validation_status, validation_evidence_class,
                                  validation_method, validation_evidence_ref, csi, model_id, model_version, limitations, attributes,
                                  provenance_uid)
                              SELECT g.generation_uid, u.admin_unit_uid, 'flood_terrain_hand', 'regional_screening', 'PE_M8_FLOOD_ROOT',
                                     'run-before-upgrade', 'x/hand.tif', repeat('c', 64), 10, 'EPSG:32737', 30, 'regional', 'm', -9999,
                                     ST_MakeEnvelope(36, -2, 37, -1, 4326), 's', '{"description": "d"}'::jsonb,
                                     daterange('2020-01-01', '2020-02-01'), 'not established', 'NOT VERIFIED', 'none', 'm', NULL, NULL,
                                     'model', '1', '{a limitation}', '{}'::jsonb, pv.provenance_uid
                                FROM (SELECT generation_uid FROM dataset_generation LIMIT 1) g,
                                     (SELECT admin_unit_uid FROM admin_unit WHERE code = 'KE-28') u,
                                     (SELECT provenance_uid FROM provenance LIMIT 1) pv"""))
            gen = c.execute(text(_FORGED_PRODUCT), {"l": "flood_terrain_hand", "i": "KE-28"}).scalar()
            c.execute(text(_FORGED_COVERAGE), {"l": "flood_terrain_hand", "i": "KE-28", "g": gen})     # storable at 23
        tables = ("flood_product", "coverage_record", "provenance", "dataset_generation", "processing_run", "processing_input",
                  "data_source", "admin_unit", "admin_boundary_version")
        digest = lambda: {t: q(db, f"SELECT count(*), md5(string_agg(md5(x::text), '' ORDER BY md5(x::text))) FROM {t} x")[0]  # noqa: E731
                          for t in tables}
        before_rows, before = digest(), catalog_lines(su)
        assert db.migrate(24) == [24] and db.migrate(24) == []           # 0024 alone
        after = catalog_lines(su)
        assert {x for x in before - after if not x.startswith("acl ")} == set()         # nothing of the catalogue removed or replaced
        added = {x for x in after - before if not x.startswith("acl ")}
        assert added and all("flood_validation" in x or "twin_flood_" in x or "flood_validated" in x
                             or "v_flood_formal_validation" in x for x in added), sorted(added)[:5]
        assert digest() == before_rows                                    # every record exactly as it was: nothing rewritten
        with su.connect() as c:
            assert schema_check.findings(c, db.model, expected_version=24) == []
        db.migrate()                                                      # … and on to this release: audited and ready
        with su.connect() as c:
            assert P.audit(c, db.model) == [] and schema_check.findings(c, db.model) == []
        assert {t: v for t, v in digest().items() if t != "data_source"} == {t: v for t, v in before_rows.items() if t != "data_source"}
        # … and the declared product keeps its (truthful) columns, is no longer believed, and nothing is formally validated
        assert q(db, "SELECT count(*) FROM flood_validation_evidence") == q(db, "SELECT count(*) FROM flood_validation_approval") == [(0,)]
        v = _verify(db)
        assert (v["flood_coverage_validated_without_formal_proof"], v["flood_products_declared_measured_without_formal_proof"]) == (3, 1)
    finally:
        su.dispose()


def test_evidence_is_append_only_and_readable_only_as_the_role_model_says(vdb, flood_validation):
    register(vdb, flood_validation["records"]["exploratory"])
    for eng, why in ((vdb.worker(), "append-only|permission denied"), (vdb.migration_engine(), "append-only"),
                     (vdb.api(), "permission denied")):
        try:
            for sql in ("UPDATE flood_validation_evidence SET result_class = 'formal'", "DELETE FROM flood_validation_evidence",
                        "TRUNCATE flood_validation_evidence"):
                with pytest.raises(DBAPIError, match=why):
                    with eng.begin() as c:
                        c.execute(text(sql))
        finally:
            eng.dispose()
    with vdb.superuser().connect() as c:
        for role, privs in (("twin_worker", {"SELECT", "INSERT"}), ("twin_api", {"SELECT"}), ("twin_reviewer", {"SELECT"}),
                            ("twin_contributor", set())):
            have = {p for p in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")
                    if c.execute(text("SELECT has_table_privilege(:r, 'flood_validation_evidence', :p)"), {"r": role, "p": p}).scalar()}
            assert have == privs, role
        assert not c.execute(text("SELECT has_table_privilege('twin_contributor', 'flood_validation_approval', 'SELECT')")).scalar()
        assert not c.execute(text("SELECT has_table_privilege('twin_contributor', 'v_flood_formal_validation', 'SELECT')")).scalar()
    assert _evidence(vdb) == [("KE-30", "exploratory", "NOT VERIFIED", None, vdb.model.readwrite[0])]


# ---- the fifteen cases ---------------------------------------------------------------------------------------------------

def test_01_a_synthetic_fixture_with_csi_one_stays_not_verified(vdb, keys, flood_validation):
    rec = flood_validation["records"]["synthetic"]
    assert (rec["score"]["csi"], rec["evidence_class"], rec["acceptance"], rec["real_world_validation"]) == (1.0, "synthetic_fixture",
                                                                                                           "NOT VERIFIED", False)
    assert "result_class" not in rec and rec["threshold"] is None
    add_test_only_approvals(vdb, flood_validation)                        # even with both approvals in the registry
    for owner_path in (False, True):
        with pytest.raises(F.Refused, match="SYNTHETIC fixture"):
            register(vdb, rec, owner_path=owner_path)
    # relabelled by hand as a real observation of the product (hash recomputed): the record is not a record of a product
    formal = flood_validation["records"]["formal_pass"]
    for forged in (rehash(rec, lambda r: r.update(evidence_class="independent_real")),
                   rehash(rec, lambda r: r.update(evidence_class="independent_real", result_class="formal", acceptance="PASS",
                                                  threshold=0.6, real_world_validation=True))):
        with pytest.raises(F.Refused, match="incomplete record"):
            register(vdb, forged, owner_path=True)
    # the database cannot store a synthetic score as evidence at all — not even for the owner
    _refused_row(vdb.migration_engine(), _forged_row(formal, lambda r: r.update(evidence_class="synthetic_fixture"),
                                                     evidence_class="synthetic_fixture"),
                 "the observation is not an independently mapped real event extent")
    su = vdb.superuser()
    try:
        with pytest.raises(DBAPIError, match="flood_validation_evidence_evidence_class_check"):
            with su.begin() as c:                                         # … and with the triggers switched off, the CHECK still does
                c.execute(text("SET LOCAL session_replication_role = replica"))
                c.execute(text(_ROW_SQL), _row(formal, evidence_class="synthetic_fixture"))
    finally:
        su.dispose()
    assert _evidence(vdb) == []
    _never_elevated(vdb, keys)


def test_02_independent_real_without_owner_approval_stays_exploratory(vdb, keys, flood_validation):
    rec = flood_validation["records"]["exploratory"]
    assert (rec["evidence_class"], rec["result_class"], rec["acceptance"], rec["threshold"]) == ("independent_real", "exploratory",
                                                                                               "NOT VERIFIED", None)
    assert rec["score"]["csi"] > 0.9 and len(rec["missing_approvals"]) == 2                 # a high score — and no approval
    out = register(vdb, rec)                                              # the runtime credential records it …
    assert (out["registered"], out["result_class"], out["acceptance"], out["coverage_records"]) == (True, "exploratory", "NOT VERIFIED", 0)
    assert "not a validation result" in out["coverage_state"]
    assert register(vdb, rec)["status"] == "already registered"            # … once
    assert _evidence(vdb) == [("KE-30", "exploratory", "NOT VERIFIED", None, vdb.model.readwrite[0])]
    cov, mine, _ = _never_elevated(vdb, keys)                             # … and nothing is lifted
    v = mine[0]["validation"]
    assert (v["status"], v["result_class"], v["csi"], v["evidence_ref"], v["declared_unverified"]) == ("NOT VERIFIED", "exploratory", None,
                                                                                                   None, None)
    e = v["evidence"][0]
    assert (e["result_class"], e["acceptance"], e["verified"], e["threshold"]) == ("exploratory", "NOT VERIFIED", True, None)
    assert e["csi"] == rec["score"]["csi"]                                # the number is reported, as what it is
    assert "EXPLORATORY" in e["statement"] and "NOT a validation result" in e["statement"] and "nothing about flood hazard" in e["statement"]
    # with NO approval in the registry, a record the harness classified formal (under its TEST-ONLY file) is refused —
    # by the runtime credential and by the owner path alike; it is not stored, not even as exploratory
    for name in ("formal_pass", "formal_fail"):
        for owner_path in (False, True):
            with pytest.raises(F.Refused, match="has not approved the CSI threshold"):
                register(vdb, flood_validation["records"][name], owner_path=owner_path)
    # an exploratory record cannot be stored as a formal row, nor with an acceptance
    _refused_row(vdb.migration_engine(), _row(rec, result_class="formal", acceptance="PASS", threshold=0.5),
                 "does not state what its hashed record states")
    _refused_row(vdb.worker(), _forged_row(rec, lambda r: r.update(acceptance="PASS"), acceptance="PASS"),
                 "an exploratory comparison carries no acceptance, no threshold and no approval")
    _refused_row(vdb.migration_engine(), _forged_row(rec, lambda r: r.update(result_class="formal", acceptance="PASS", threshold=0.5,
                                                                             real_world_validation=True),
                                                     result_class="formal", acceptance="PASS", threshold=0.5),
                 "no Project Owner approval in force for exactly this CSI threshold")
    assert len(_evidence(vdb)) == 1 and _verify(vdb) == {k: 0 for k in F.VERIFY}
    _never_elevated(vdb, keys)


def test_03_an_unapproved_threshold_leaves_the_result_exploratory(vdb, keys, flood_validation):
    add_test_only_approvals(vdb, flood_validation, threshold=False)       # the rule is approved (TEST-ONLY); NO threshold is
    rec = flood_validation["records"]["rule_only"]                        # the harness, with only the rule approved
    assert (rec["result_class"], rec["acceptance"], rec["threshold"]) == ("exploratory", "NOT VERIFIED", None)
    assert len(rec["missing_approvals"]) == 1 and rec["missing_approvals"][0].startswith("csi_threshold")
    assert register(vdb, rec)["result_class"] == "exploratory"
    for name in ("formal_pass", "formal_other_threshold"):                # whatever threshold a record names: 0.6, the provisional 0.5
        with pytest.raises(F.Refused, match="has not approved the CSI threshold"):
            register(vdb, flood_validation["records"][name], owner_path=True)
    # by hand, as the owner, with the (real) rule approval and no / an invented threshold approval
    rule = q(vdb, "SELECT approval_uid::text FROM flood_validation_approval WHERE kind = 'binary_extent_rule'")[0][0]
    formal = flood_validation["records"]["formal_pass"]
    for threshold_approval in (None, str(uuid.uuid4()), rule):            # none, an invented id, a rule passed off as a threshold
        _refused_row(vdb.migration_engine(), _row(formal, rule_approval=rule, threshold_approval=threshold_approval),
                     "no Project Owner approval in force for exactly this CSI threshold")
    assert _evidence(vdb) == [("KE-30", "exploratory", "NOT VERIFIED", None, vdb.model.readwrite[0])]
    _never_elevated(vdb, keys)


def test_04_an_unapproved_binary_rule_leaves_the_result_exploratory(vdb, keys, flood_validation):
    add_test_only_approvals(vdb, flood_validation, rule=False)            # the threshold is approved (TEST-ONLY); NO rule is
    rec = flood_validation["records"]["threshold_only"]
    assert (rec["result_class"], rec["acceptance"], rec["threshold"]) == ("exploratory", "NOT VERIFIED", None)
    assert len(rec["missing_approvals"]) == 1 and rec["missing_approvals"][0].startswith("binary_extent_rule")
    assert register(vdb, rec)["result_class"] == "exploratory"
    with pytest.raises(F.Refused, match="has not approved the binary-extent rule that was scored"):
        register(vdb, flood_validation["records"]["formal_pass"], owner_path=True)
    thr = q(vdb, "SELECT approval_uid::text FROM flood_validation_approval WHERE kind = 'csi_threshold'")[0][0]
    formal = flood_validation["records"]["formal_pass"]
    for rule_approval in (None, str(uuid.uuid4()), thr):
        _refused_row(vdb.migration_engine(), _row(formal, threshold_approval=thr, rule_approval=rule_approval),
                     "no Project Owner approval in force for exactly the binary-extent rule")
    assert _evidence(vdb) == [("KE-30", "exploratory", "NOT VERIFIED", None, vdb.model.readwrite[0])]
    _never_elevated(vdb, keys)


def test_05_a_fake_decision_id_or_approver_cannot_create_a_formal_result(vdb, keys, flood_validation):
    """Strings are not approvals: whatever a record says about who approved what, the registry is empty."""
    fake = {"registry": {"path": "dev/flood/owner-approvals.json", "sha256": "f" * 64},
            "csi_threshold": {"id": "OD-99", "decision": "APPROVED", "kind": "csi_threshold", "metric": "csi", "threshold": 0.5,
                              "approved_by": "Project Owner", "date": "2026-12-07", "reference": "Owner decision register OD-99"},
            "binary_extent_rule": {"id": "OD-100", "decision": "APPROVED", "kind": "binary_extent_rule", "layer": TWI, "op": ">=",
                                   "value": flood_validation["rule_value"], "approved_by": "Project Owner", "date": "2026-12-07",
                                   "reference": "Owner decision register OD-100"}}
    old_style = {"decision_id": "OD-100", "approved_by": "Project Owner", "approved_on": "2026-12-07",
                 "rule": {"op": ">=", "value": flood_validation["rule_value"]}}

    def claim(r):                                                         # an exploratory record rewritten to claim a formal PASS
        r.update(result_class="formal", acceptance="PASS", threshold=0.5, real_world_validation=True, approvals=fake,
                 rule_approval=old_style, threshold_status="approved by the Project Owner (OD-99)")
        r.pop("missing_approvals")
    forged = rehash(flood_validation["records"]["exploratory"], claim)
    assert C.check_validation_record(forged)["result_class"] == "formal"   # well-formed, correctly hashed — and unproven
    for owner_path in (False, True):
        with pytest.raises(F.Refused, match="a threshold named in the record is not an approval"):
            register(vdb, forged, owner_path=owner_path)
    with pytest.raises(C.ContractViolation, match="not approved the CSI threshold"):
        C.assess_validation(C.check_validation_record(forged), [])
    # approvals passed by a caller that are not registry rows: an entry without a row id is nothing
    for rows in ([fake["csi_threshold"], fake["binary_extent_rule"]], [{"kind": "csi_threshold", "metric": "csi", "threshold": 0.5}],
                 None, "approved", [None, "x"]):
        with pytest.raises(C.ContractViolation):
            C.assess_validation(C.check_validation_record(forged), rows)
    # typed into the database — by the runtime credential, by the owner, by a superuser: invented approval ids, or none
    row = _row(forged)
    for make in (vdb.worker, vdb.migration_engine, vdb.superuser):
        _refused_row(make(), {**row, "threshold_approval": str(uuid.uuid4()), "rule_approval": str(uuid.uuid4())},
                     "no Project Owner approval in force for exactly this CSI threshold")
        _refused_row(make(), row, "no Project Owner approval in force for exactly this CSI threshold")
    su = vdb.superuser()
    try:
        with pytest.raises(DBAPIError, match="flood_validation_evidence_result"):     # with the triggers switched off: the CHECK
            with su.begin() as c:
                c.execute(text("SET LOCAL session_replication_role = replica"))
                c.execute(text(_ROW_SQL), row)
    finally:
        su.dispose()
    with pytest.raises(DBAPIError, match="permission denied"):            # … and the runtime credential cannot make the approvals
        with vdb.worker().begin() as c:
            c.execute(text("INSERT INTO flood_validation_approval (action, kind, metric, threshold, approved_by, decision_reference, "
                           "decided_on) VALUES ('approve', 'csi_threshold', 'csi', 0.5, 'Project Owner', 'OD-99', DATE '2026-12-07')"))
    assert _evidence(vdb) == [] and q(vdb, "SELECT count(*) FROM flood_validation_approval") == [(0,)]
    assert C.coverage_state_for({"sha256": forged["product"]["sha256"], "run_id": forged["run"]["run_id"]},
                                {"verified": True, "result_class": "formal", "acceptance": "PASS"}) == "processed_awaiting_qc"
    _never_elevated(vdb, keys)
    su = vdb.superuser()
    try:
        # … and a superuser who switches off triggers AND foreign keys can store a formal row naming invented approvals,
        # and the coverage records to go with it. They are in the database; nothing believes them.
        with su.begin() as c:
            c.execute(text("SET LOCAL session_replication_role = replica"))
            c.execute(text(_ROW_SQL), {**row, "threshold_approval": str(uuid.uuid4()), "rule_approval": str(uuid.uuid4())})
            c.execute(text("""INSERT INTO coverage_record (layer, admin_unit_uid, dimension, state, origin_basis, generation_uid,
                                                           evaluated_at, evidence_ref)
                              SELECT c.layer, c.admin_unit_uid, c.dimension, 'validated_with_limitations', '{external_reference}',
                                     c.generation_uid, now(), 'forced' FROM v_coverage_current c JOIN admin_unit u USING (admin_unit_uid)
                               WHERE c.layer = :l AND u.code = 'KE-30'"""), {"l": TWI})
    finally:
        su.dispose()
    assert [r[:4] for r in _evidence(vdb)] == [("KE-30", "formal", "PASS", 0.5)] and _states(vdb, "KE-30") == {"validated_with_limitations"}
    assert q(vdb, "SELECT count(*) FROM v_flood_formal_validation") == [(0,)]
    cov, products, at = _view(vdb, keys)
    assert (cov["KE-30"]["state"], cov["KE-30"]["value_status"], at["KE-30"]["state"]) == \
        ("inconsistent_validation_record", "withheld", "inconsistent_validation_record")
    p30 = next(p for p in products if p["county"] == "KE-30")
    assert (p30["validation"]["status"], p30["validation"]["csi"], p30["coverage_state"]) == ("NOT VERIFIED", None, "inconsistent_validation_record")
    assert (p30["validation"]["evidence"][0]["verified"], p30["validation"]["evidence"][0]["csi"]) == (False, None)
    found = _verify(vdb)
    assert (found["flood_validation_evidence_not_verified"], found["flood_coverage_validated_without_formal_proof"]) == (1, 3)


def test_06_an_approved_rule_cannot_validate_a_different_scored_rule(vdb, keys, flood_validation):
    uids = add_test_only_approvals(vdb, flood_validation)                 # threshold 0.6 and the rule TWI >= v (TEST-ONLY)
    rec = flood_validation["records"]["formal_other_rule"]                # scored under TWI >= v + 1 (formal for the harness under
    assert rec["rule"]["value"] == flood_validation["other_rule_value"] != flood_validation["rule_value"]   # ITS test-only file)
    assert (rec["result_class"], rec["acceptance"]) == ("formal", "PASS")
    with pytest.raises(F.Refused, match="has not approved the binary-extent rule that was scored"):
        register(vdb, rec, owner_path=True)
    # by hand, naming the approval of the OTHER rule: the database compares the approved rule with the scored one
    _refused_row(vdb.migration_engine(), _row(rec, threshold_approval=uids["threshold"], rule_approval=uids["rule"]),
                 "no Project Owner approval in force for exactly the binary-extent rule that was scored")
    # the record's rule rewritten to the approved value while the score is of the other rule: not the rule that was scored
    relabel = rehash(rec, lambda r: r["rule"].update(value=flood_validation["rule_value"]))
    with pytest.raises(F.Refused, match="not the rule that was scored"):
        register(vdb, relabel, owner_path=True)
    # another operator or another layer is another rule as well
    for change in (lambda r: (r["rule"].update(op="<="), r["score"]["rule"].update(op="<=")),
                   lambda r: (r["rule"].update(layer="flood_terrain_sink_depth"), r["product"].update(layer="flood_terrain_sink_depth"))):
        with pytest.raises(F.Refused, match="not approved the binary-extent rule|not evidence for any registered product"):
            register(vdb, rehash(flood_validation["records"]["formal_pass"], change), owner_path=True)
    assert _evidence(vdb) == []
    _never_elevated(vdb, keys)


def test_07_a_threshold_different_from_the_approved_one_is_refused(vdb, keys, flood_validation):
    uids = add_test_only_approvals(vdb, flood_validation)                 # the approved (TEST-ONLY) threshold is 0.6
    rec = flood_validation["records"]["formal_other_threshold"]           # formal for the harness under a 0.5 in ITS test-only file
    assert (rec["threshold"], rec["result_class"], rec["acceptance"]) == (0.5, "formal", "PASS")
    with pytest.raises(F.Refused, match=r"has not approved the CSI threshold 0\.5"):
        register(vdb, rec, owner_path=True)
    _refused_row(vdb.migration_engine(), _row(rec, threshold_approval=uids["threshold"], rule_approval=uids["rule"]),
                 "no Project Owner approval in force for exactly this CSI threshold")
    # a lower threshold that would turn the FAIL into a PASS, and the approved threshold with the wrong outcome
    fail = flood_validation["records"]["formal_fail"]
    assert fail["score"]["csi"] < 0.6 and fail["acceptance"] == "FAIL"
    with pytest.raises(F.Refused, match=r"has not approved the CSI threshold 0\.1"):
        register(vdb, rehash(fail, lambda r: r.update(threshold=0.1, acceptance="PASS")), owner_path=True)
    with pytest.raises(F.Refused, match="PASS / FAIL by the comparison of its CSI with its threshold"):
        register(vdb, rehash(fail, lambda r: r.update(acceptance="PASS")), owner_path=True)
    _refused_row(vdb.migration_engine(), _row(fail, threshold_approval=uids["threshold"], rule_approval=uids["rule"], acceptance="PASS"),
                 "does not state what its hashed record states")
    _refused_row(vdb.migration_engine(), _forged_row(fail, lambda r: r.update(acceptance="PASS"), acceptance="PASS",
                                                     threshold_approval=uids["threshold"], rule_approval=uids["rule"]),
                 "the acceptance is not the comparison of the CSI with the approved threshold")
    # another metric under the approved number
    with pytest.raises(F.Refused, match="metric 'f1' is not 'csi'"):
        register(vdb, rehash(flood_validation["records"]["formal_pass"], lambda r: r.update(metric_id="f1")), owner_path=True)
    assert _evidence(vdb) == []
    _never_elevated(vdb, keys)


def test_08_a_record_whose_hash_does_not_match_its_contents_is_refused(vdb, keys, flood_validation):
    uids = add_test_only_approvals(vdb, flood_validation)
    good = flood_validation["records"]["formal_pass"]
    ok = {"threshold_approval": uids["threshold"], "rule_approval": uids["rule"]}
    for change in (lambda r: r["score"].update(hits=r["score"]["hits"] + 1), lambda r: r.update(acceptance="FAIL"),
                   lambda r: r["observed_source"].update(event="another event"), lambda r: r.update(record_sha256="0" * 64),
                   lambda r: r.update(record_sha256=None), lambda r: r.pop("record_sha256"),
                   lambda r: r["run"].update(run_id="another-run"), lambda r: r.update(note="added later")):
        altered = copy.deepcopy(good)
        change(altered)
        with pytest.raises(F.Refused, match="record hash does not match the record contents"):
            register(vdb, altered, owner_path=True)
    # by hand: a text that is not what the hash is of; a hash that is right for a text the columns do not repeat
    row = _row(good, **ok)
    _refused_row(vdb.migration_engine(), {**row, "record_text": row["record_text"].replace('"hits": ', '"hits": 1')},
                 "the record hash does not match the record contents")
    _refused_row(vdb.migration_engine(), {**row, "record_sha": "0" * 64}, "the record hash does not match the record contents")
    for over in ({"hits": row["hits"] + 1}, {"csi": 0.99}, {"observation_sha": "d" * 64}, {"rule_value": row["rule_value"] + 1},
                 {"observation_source": json.dumps({**json.loads(row["observation_source"]), "event": "another event"})},
                 {"run_id": "another-run"}, {"model_version": "9.9.9"}):
        _refused_row(vdb.migration_engine(), {**row, **over}, "does not state what its hashed record states")
    # an incomplete record, correctly hashed
    for change, why in ((lambda r: r.pop("observed_source"), "incomplete record"),
                        (lambda r: r["observed_source"].update(authorisation=" "), "observation must record exactly"),
                        (lambda r: r["observed_source"].pop("licence"), "observation must record exactly"),
                        (lambda r: r["score"].pop("misses"), "contingency counts are missing"),
                        (lambda r: r["score"].update(csi=0.99), "CSI is not hits"),
                        (lambda r: r["run"].pop("bundle_sha256"), "bundle checksum"),
                        (lambda r: r.update(format="pe-flood-validation/1"), "format is not"),
                        (lambda r: r.update(result_class="validated"), "neither 'exploratory' nor 'formal'")):
        with pytest.raises(F.Refused, match=why):
            register(vdb, rehash(good, change), owner_path=True)
    assert _evidence(vdb) == []
    _never_elevated(vdb, keys)
    # the unaltered record IS accepted (the refusals above are of the alterations, not of the fixture)
    assert register(vdb, good, owner_path=True)["acceptance"] == "PASS"


def test_09_an_evidence_record_for_another_product_or_run_cannot_validate_this_product(vdb, keys, flood_run, flood_validation):
    uids = add_test_only_approvals(vdb, flood_validation)
    ok = {"threshold_approval": uids["threshold"], "rule_approval": uids["rule"]}
    other = flood_validation["records"]["formal_pass_other_product"]      # a formal PASS of the KE-28 product
    good = flood_validation["records"]["formal_pass"]                     # … and of the KE-30 product
    assert other["product"]["county_iso"] == "KE-28" and other["product"]["sha256"] != good["product"]["sha256"]
    # by hand: the KE-28 record attached to the KE-30 product
    _refused_row(vdb.migration_engine(), _row(other, iso="KE-30", **ok), "the record is not evidence for this product")
    # the record rewritten to name this product's county / checksum / another run / bundle / model: no such registered product,
    # or no longer the product that was scored
    for change, why in ((lambda r: r["product"].update(county_iso="KE-30"), "not evidence for any registered product"),
                        (lambda r: r["product"].update(sha256=good["product"]["sha256"]), "not the product the record names"),
                        (lambda r: r["run"].update(run_id="m8f-another-run"), "not evidence for any registered product"),
                        (lambda r: r["run"].update(bundle_sha256="e" * 64), "not evidence for any registered product"),
                        (lambda r: r["run"]["model"].update(version="9.9.9"), "not evidence for any registered product"),
                        (lambda r: r["product"].update(scenario_id="another-scenario"), "not evidence for any registered product")):
        with pytest.raises(F.Refused, match=why):
            register(vdb, rehash(other, change), owner_path=True)
    # an "observation" that is a file of the run (an input, or another product) is not independent
    an_input = flood_run["bundle"]["inputs"][0]["sha256"]
    a_product = next(p["sha256"] for p in flood_run["bundle"]["products"] if p["sha256"] != good["product"]["sha256"])
    for sha in (an_input, a_product):
        with pytest.raises(F.Refused, match="input or a product of the run"):
            register(vdb, rehash(good, lambda r: r["score"]["observed"].update(sha256=sha)), owner_path=True)
        forged = rehash(good, lambda r: r["score"]["observed"].update(sha256=sha))
        _refused_row(vdb.migration_engine(), _row(forged, **ok), "the observation is an input or a product of the run")
    assert _evidence(vdb) == []
    # the same files registered again as ANOTHER generation (a re-signed bundle): the evidence names the first bundle only
    second = changed(flood_run["bundle"], lambda d: d["tool"].update(note="re-signed copy") if isinstance(d["tool"], dict)
                     else d.update(tool=str(d["tool"]) + " (re-signed copy)"))
    assert second["bundle_sha256"] != flood_run["bundle"]["bundle_sha256"]
    ingest(vdb, second)
    out = register(vdb, other, owner_path=True)                           # a genuine formal PASS — of the FIRST generation's product
    assert (out["acceptance"], out["coverage_records"]) == ("PASS", 0) and "not the current coverage" in out["coverage_state"]
    assert q(vdb, """SELECT count(*), count(*) FILTER (WHERE v.elevates) FROM flood_product f JOIN admin_unit u USING (admin_unit_uid)
                       LEFT JOIN v_flood_formal_validation v USING (product_uid) WHERE f.layer = :l AND u.code = 'KE-28'""", l=TWI) == [(2, 1)]
    assert _states(vdb, "KE-28") == {"processed_awaiting_qc"}             # the current records are the second generation's
    with pytest.raises(DBAPIError, match="no product of this layer, county and generation has a verified FORMAL PASS"):
        with vdb.worker().begin() as c:                                   # … and its coverage cannot be written validated
            c.execute(text("""INSERT INTO coverage_record (layer, admin_unit_uid, dimension, state, origin_basis, generation_uid,
                                                           evaluated_at, evidence_ref)
                              SELECT :l, c.admin_unit_uid, c.dimension, 'validated_with_limitations', '{external_reference}',
                                     c.generation_uid, now(), 'borrowed from the other generation'
                                FROM v_coverage_current c JOIN admin_unit u USING (admin_unit_uid) WHERE c.layer = :l AND u.code = 'KE-28'"""),
                      {"l": TWI})
    cov, products, at = _view(vdb, keys)
    assert {cov[i]["state"] for i in C.COUNTIES} == {at[i]["state"] for i in C.COUNTIES} == {"processed_awaiting_qc"}
    by = {(p["county"], p["validation"]["status"]) for p in products}
    assert by == {("KE-28", "FORMAL PASS"), ("KE-28", "NOT VERIFIED"), ("KE-30", "NOT VERIFIED"), ("KE-31", "NOT VERIFIED")}
    assert all(p["coverage_state"] == "processed_awaiting_qc" and p["value"] is None for p in products)


def test_10_a_manually_registered_measured_product_without_formal_proof_cannot_elevate_coverage(vdb, keys, flood_run, flood_validation):
    add_test_only_approvals(vdb, flood_validation)                        # approvals exist — and prove nothing about a product
    # through ingestion: a bundle that declares its own validation is refused whole
    n = q(vdb, "SELECT count(*) FROM flood_product")
    for csi, cls in ((0.71, "independent_real"), (1.0, "independent_real"), (0.31, "independent_real"), (1.0, "synthetic_fixture")):
        forged = changed(flood_run["bundle"], lambda d: measured(d, TWI, "KE-30", csi, cls))
        with pytest.raises(F.Refused, match="a bundle cannot declare its own validation"):
            ingest(vdb, forged)
        with pytest.raises(C.ContractViolation, match="a bundle cannot declare its own validation"):
            C.check_product(next(p for p in forged["products"] if p["layer"] == TWI and p["county_iso"] == "KE-30"))
        with pytest.raises(F.Refused):
            F.check_bundle(forged)
    claimed = changed(flood_run["bundle"], lambda d: [p.update(coverage_state="validated_with_limitations") for p in d["products"]])
    with pytest.raises(F.Refused, match="a validated state is never declared by a bundle"):
        ingest(vdb, claimed)
    assert q(vdb, "SELECT count(*) FROM flood_product") == n
    # the contract function: no declaration, and no dictionary a caller builds, lifts the state
    p = next(x for x in flood_run["bundle"]["products"] if x["layer"] == TWI and x["county_iso"] == "KE-30")
    for v in ({"status": "MEASURED", "evidence_class": "independent_real", "csi": 0.5},
              {"status": "MEASURED", "evidence_class": "independent_real", "csi": 1.0, "evidence_ref": "a record"},
              {"status": "FORMAL PASS", "result_class": "formal", "csi": 1.0}):
        assert C.coverage_state_for({**p, "validation": v}) == "processed_awaiting_qc"
        assert C.coverage_state_for({**p, "validation": v}, {"verified": True}) == "processed_awaiting_qc"
        assert C.coverage_state_for({**p, "validation": v}, {"verified": True, "result_class": "formal", "acceptance": "PASS",
                                                             "threshold_approval_uid": "x", "rule_approval_uid": "y",
                                                             "product_sha256": "0" * 64, "run_id": p["run_id"]}) == "processed_awaiting_qc"
    # typed into the database with the runtime credential: the product row is storable (0023) — a declaration …
    from .test_flood_forged_validation import _FORGED_COVERAGE, _FORGED_PRODUCT
    su = vdb.superuser()
    try:
        with su.begin() as c:
            gen = c.execute(text(_FORGED_PRODUCT), {"l": TWI, "i": "KE-30"}).scalar()
    finally:
        su.dispose()
    for state in ("validated_with_limitations", "validated"):             # … its coverage is not
        for eng in (vdb.worker(), vdb.migration_engine()):
            try:
                with pytest.raises(DBAPIError, match="twin flood: coverage"):
                    with eng.begin() as c:
                        c.execute(text(_FORGED_COVERAGE.replace("'validated_with_limitations'", f"'{state}'")),
                                  {"l": TWI, "i": "KE-30", "g": gen})
            finally:
                eng.dispose()
    cov, mine, _ = _never_elevated(vdb, keys)
    forged = [p for p in mine if p["validation"]["declared_unverified"]]
    assert len(mine) == 2 and len(forged) == 1
    v = forged[0]["validation"]
    assert (v["status"], v["result_class"], v["csi"], v["evidence_class"], v["evidence_ref"], v["evidence"]) == \
        ("NOT VERIFIED", "none", None, "none", None, [])
    assert v["declared_unverified"]["status"] == "MEASURED" and v["declared_unverified"]["believed"] is False
    assert "0.97" not in json.dumps(v)                                    # the declared score is not repeated
    found = _verify(vdb)
    assert found["flood_products_declared_measured_without_formal_proof"] == 1 and found["flood_coverage_validated_without_formal_proof"] == 0


def test_11_a_manually_inserted_validated_coverage_record_is_refused_by_the_api(vdb, keys, flood_validation):
    """Records that say 'validated' with no formally proven product behind them — written past the database's own guard,
    as only a superuser who switches triggers off can — are in the database, and are not believed."""
    add_test_only_approvals(vdb, flood_validation)
    su = vdb.superuser()
    forged = """INSERT INTO coverage_record (layer, admin_unit_uid, dimension, state, origin_basis, generation_uid, evaluated_at, evidence_ref)
                SELECT :l, c.admin_unit_uid, c.dimension, CAST(:s AS coverage_state), '{external_reference}',
                       CASE WHEN CAST(:own AS boolean) THEN c.generation_uid END, now(), 'by hand'
                  FROM v_coverage_current c JOIN admin_unit u USING (admin_unit_uid) WHERE c.layer = :l AND u.code = :i"""
    cases = (("KE-28", TWI, "validated_with_limitations", True),          # the product's own generation, no proof
             ("KE-30", TWI, "validated", True),                           # plain 'validated'
             ("KE-31", TWI, "validated_with_limitations", False),         # no generation at all
             ("KE-28", "flood_coastal_inundation", "validated", False),   # a layer without any product
             ("KE-30", IMERG, "validated_with_limitations", False))
    try:
        for iso, layer, state, own in cases:
            for eng in (vdb.worker(), vdb.migration_engine(), su):        # the database refuses every writer …
                with pytest.raises(DBAPIError, match="twin flood: coverage"):
                    with eng.begin() as c:
                        c.execute(text(forged), {"l": layer, "i": iso, "s": state, "own": own})
            with su.begin() as c:                                         # … unless its triggers are switched off
                c.execute(text("SET LOCAL session_replication_role = replica"))
                assert c.execute(text(forged), {"l": layer, "i": iso, "s": state, "own": own}).rowcount == 3
    finally:
        su.dispose()
    a = _api(vdb, keys)
    try:
        cov = {(c["layer"], c["county"]): c for c in a.get("/v1/flood/coverage").json()["coverage"]}
        for iso, layer, state, _own in cases:
            assert _states(vdb, iso, layer) == {state}                    # the forged records ARE current in the database
            c = cov[(layer, iso)]
            assert (c["state"], c["state_source"], c["value"], c["value_status"]) == \
                ("inconsistent_validation_record", "coverage_record_refused", None, "withheld"), (layer, iso)
            assert "NOT a statement of low or no flood hazard" in c["value_reason"]
            lon, lat = _point(vdb, iso)
            at = a.get("/v1/flood/at", lon=lon, lat=lat, layer=layer).json()["layers"][0]
            assert (at["state"], at["state_source"], at["value_status"]) == ("inconsistent_validation_record", "coverage_record_refused", "withheld")
        products = a.get("/v1/flood/products", layer=TWI).json()["products"]
        assert len(products) == 3 and all(p["coverage_state"] == "inconsistent_validation_record" and p["value_status"] == "withheld"
                                          and p["validation"]["status"] == "NOT VERIFIED" for p in products)
        assert not any(c["state"] in C.DISCLOSABLE_STATES for c in cov.values())
    finally:
        a.close()
    assert _verify(vdb)["flood_coverage_validated_without_formal_proof"] == 3 * len(cases)
    assert cov[("flood_terrain_sink_depth", "KE-30")]["state"] == "processed_awaiting_qc"


def test_12_a_valid_formal_proof_is_accepted_only_for_the_exact_product_evidence_rule_and_threshold(vdb, keys, flood_validation):
    """The positive path, under TEST-ONLY approvals in a disposable database."""
    rec = flood_validation["records"]["formal_pass"]
    assert (rec["result_class"], rec["acceptance"], rec["threshold"], rec["product"]["county_iso"]) == ("formal", "PASS", 0.6, "KE-30")
    uids = add_test_only_approvals(vdb, flood_validation)
    with pytest.raises(F.Refused, match="only through the owner path"):   # the runtime credential never registers an acceptance
        register(vdb, rec)
    _refused_row(vdb.worker(), _row(rec, threshold_approval=uids["threshold"], rule_approval=uids["rule"]),
                 "cannot record a FORMAL validation result")
    assert _evidence(vdb) == []
    _never_elevated(vdb, keys)
    out = register(vdb, rec, owner_path=True)                             # the operator step
    assert (out["registered"], out["result_class"], out["acceptance"], out["coverage_records"], out["coverage_state"]) == \
        (True, "formal", "PASS", 3, "validated_with_limitations")
    assert register(vdb, rec, owner_path=True)["status"] == "already registered"
    assert _evidence(vdb) == [("KE-30", "formal", "PASS", 0.6, vdb.model.migrator)]
    row = q(vdb, """SELECT e.threshold_approval_uid::text, e.rule_approval_uid::text, e.product_sha256 = f.sha256, e.run_id = f.run_id,
                           e.generation_uid = f.generation_uid, e.bundle_sha256 = g.manifest_sha256, e.rule_layer, e.rule_op, e.rule_value,
                           e.csi, e.hits, e.misses, e.false_alarms, encode(sha256(convert_to(e.record_text, 'UTF8')), 'hex') = e.record_sha256,
                           twin_flood_evidence_refusal(e)
                      FROM flood_validation_evidence e JOIN flood_product f USING (product_uid) JOIN dataset_generation g
                        ON g.generation_uid = f.generation_uid""")[0]
    assert row == (uids["threshold"], uids["rule"], True, True, True, True, TWI, ">=", flood_validation["rule_value"], rec["score"]["csi"],
                   rec["score"]["hits"], rec["score"]["misses"], rec["score"]["false_alarms"], True, None)
    # exactly this layer × county: every dimension, with the limitation that it is one event of a screening product
    assert _states(vdb, "KE-30") == {"validated_with_limitations"}
    assert _states(vdb, "KE-28") == _states(vdb, "KE-31") == _states(vdb, "KE-30", "flood_terrain_sink_depth") == {"processed_awaiting_qc"}
    lims = q(vdb, """SELECT c.limitations, c.evidence_ref FROM v_coverage_current c JOIN admin_unit u USING (admin_unit_uid)
                      WHERE c.layer = :l AND u.code = 'KE-30' AND c.dimension = 'quality'""", l=TWI)[0]
    assert lims[0][0].startswith("FORMAL PASS: CSI 0.9") and uids["rule"] in lims[0][0] and "not a validated hydraulic model" in lims[0][1]
    assert lims[1].startswith("flood validation evidence ") and "TEST-ONLY.synthetic-event-extent" in lims[0][0]
    assert _verify(vdb) == {k: 0 for k in F.VERIFY}
    cov, products, at = _view(vdb, keys)
    c = cov["KE-30"]
    assert (c["state"], c["state_source"], c["value"], c["value_status"]) == ("validated_with_limitations", "coverage_record", None,
                                                                             "not_served_by_this_api")
    assert "not a statement of low or no flood hazard" in c["value_reason"] and "SCREENING" in c["value_reason"]
    assert (at["KE-30"]["state"], at["KE-30"]["value"], at["KE-30"]["value_status"]) == ("validated_with_limitations", None, "not_served_by_this_api")
    assert {cov[i]["state"] for i in ("KE-28", "KE-31")} == {at[i]["state"] for i in ("KE-28", "KE-31")} == {"processed_awaiting_qc"}
    by = {p["county"]: p for p in products}
    v = by["KE-30"]["validation"]
    assert (v["status"], v["result_class"], v["evidence_class"], v["csi"], v["declared_unverified"]) == \
        ("FORMAL PASS", "formal", "independent_real", rec["score"]["csi"], None)
    assert v["evidence_ref"] == f"flood_validation_evidence {out['evidence_uid']}"
    e = v["evidence"][0]
    assert (e["verified"], e["acceptance"], e["threshold"], e["rule"], e["record_sha256"]) == \
        (True, "PASS", 0.6, {"layer": TWI, "op": ">=", "cutoff": flood_validation["rule_value"]}, rec["record_sha256"])
    assert "not a validated hydraulic model" in e["statement"] and "not a statement of low or no flood hazard" in e["statement"]
    assert by["KE-30"]["coverage_state"] == "validated_with_limitations" and by["KE-30"]["statements"]["validated_hydraulic_model"] is False
    assert (by["KE-30"]["label"], by["KE-30"]["return_period"]) == ("REGIONAL SCREENING", "not established")
    assert all(by[i]["coverage_state"] == "processed_awaiting_qc" and by[i]["validation"]["status"] == "NOT VERIFIED" for i in ("KE-28", "KE-31"))
    # the same evidence cannot be registered for another product, under another rule or another threshold (cases 6, 7, 9),
    # and the proof holds only while BOTH approvals are in force: withdrawing one un-validates the layer on every path
    withdraw_approval(vdb, uids["rule"], "binary_extent_rule")
    assert q(vdb, "SELECT count(*) FROM v_flood_formal_validation") == [(0,)]
    assert _states(vdb, "KE-30") == {"validated_with_limitations"}        # the record still says so (append-only) …
    cov, products, at = _view(vdb, keys)                                  # … and is not believed
    assert (cov["KE-30"]["state"], cov["KE-30"]["state_source"], cov["KE-30"]["value_status"]) == \
        ("inconsistent_validation_record", "coverage_record_refused", "withheld")
    assert at["KE-30"]["state"] == "inconsistent_validation_record"
    p30 = next(p for p in products if p["county"] == "KE-30")
    assert (p30["coverage_state"], p30["validation"]["status"], p30["validation"]["csi"]) == ("inconsistent_validation_record", "NOT VERIFIED", None)
    assert (p30["validation"]["evidence"][0]["verified"], p30["validation"]["evidence"][0]["csi"]) == (False, None)
    found = _verify(vdb)
    assert (found["flood_coverage_validated_without_formal_proof"], found["flood_validation_evidence_not_verified"]) == (3, 1)
    with pytest.raises(F.Refused, match="has not approved the binary-extent rule"):
        register(vdb, flood_validation["records"]["formal_pass_again"], owner_path=True)


def test_13_a_formal_fail_never_elevates(vdb, keys, flood_validation):
    add_test_only_approvals(vdb, flood_validation)
    fail = flood_validation["records"]["formal_fail"]
    assert (fail["result_class"], fail["acceptance"], fail["threshold"]) == ("formal", "FAIL", 0.6) and fail["score"]["csi"] < 0.6
    with pytest.raises(F.Refused, match="only through the owner path"):
        register(vdb, fail)
    out = register(vdb, fail, owner_path=True)                            # a verified formal result — a FAIL
    assert (out["registered"], out["acceptance"], out["coverage_records"]) == (True, "FAIL", 0) and "not lifted" in out["coverage_state"]
    cov, mine, _ = _never_elevated(vdb, keys)
    v = mine[0]["validation"]
    assert (v["status"], v["result_class"], v["csi"]) == ("FORMAL FAIL", "formal", fail["score"]["csi"])
    assert v["evidence"][0]["acceptance"] == "FAIL"
    # a FAIL rewritten as a PASS is not the comparison with the approved threshold (case 7); a later PASS on other
    # evidence does not erase the FAIL: the product has failed a formal validation, and stays unvalidated
    out = register(vdb, flood_validation["records"]["formal_pass"], owner_path=True)
    assert (out["acceptance"], out["coverage_records"]) == ("PASS", 0)
    assert q(vdb, "SELECT formal_pass, formal_fail, elevates FROM v_flood_formal_validation") == [(1, 1, False)]
    _, mine, _ = _never_elevated(vdb, keys)
    assert mine[0]["validation"]["status"] == "FORMAL FAIL"
    # the other order, on another county: a PASS lifts the state; a FAIL registered afterwards takes it back
    assert register(vdb, flood_validation["records"]["formal_pass_other_product"], owner_path=True)["coverage_state"] == "validated_with_limitations"
    assert _states(vdb, "KE-28") == {"validated_with_limitations"}
    out = register(vdb, flood_validation["records"]["formal_fail_other_product"], owner_path=True)
    assert (out["acceptance"], out["coverage_records"], out["coverage_state"]) == ("FAIL", 3, "processed_awaiting_qc")
    assert _states(vdb, "KE-28") == {"processed_awaiting_qc"}
    cov, products, at = _view(vdb, keys)
    assert {c["state"] for c in cov.values()} == {x["state"] for x in at.values()} == {"processed_awaiting_qc"}
    assert {p["county"]: p["validation"]["status"] for p in products} == {"KE-28": "FORMAL FAIL", "KE-30": "FORMAL FAIL", "KE-31": "NOT VERIFIED"}
    assert _verify(vdb) == {k: 0 for k in F.VERIFY}
    # a coverage record of a product whose formal validation failed cannot be written validated by anyone
    with pytest.raises(DBAPIError, match="twin flood: coverage"):
        with vdb.migration_engine().begin() as c:
            c.execute(text("""INSERT INTO coverage_record (layer, admin_unit_uid, dimension, state, origin_basis, generation_uid,
                                                           evaluated_at, evidence_ref)
                              SELECT c.layer, c.admin_unit_uid, c.dimension, 'validated_with_limitations', '{external_reference}',
                                     c.generation_uid, now(), 'by hand' FROM v_coverage_current c WHERE c.layer = :l"""), {"l": TWI})


_FORBIDDEN_KEYS = {"depth", "depth_m", "hazard", "hazard_value", "risk", "safe", "low_risk", "low_hazard", "record_text", "record",
                   "url", "href", "download", "content", "data", "pixels", "values"}


def _keys(obj):
    if isinstance(obj, dict):
        return set(obj) | {k for v in obj.values() for k in _keys(v)}
    if isinstance(obj, list):
        return {k for v in obj for k in _keys(v)}
    return set()


def _no_value_anywhere(obj) -> bool:
    if isinstance(obj, dict):
        return all((v is None if k == "value" else _no_value_anywhere(v)) for k, v in obj.items())
    if isinstance(obj, list):
        return all(_no_value_anywhere(v) for v in obj)
    return True


def test_14_product_files_and_hazard_values_stay_undisclosed_on_public_api_paths(vdb, keys, flood_run, flood_validation):
    """In every evidence state — none, exploratory, formal PASS — no route serves a value, a file or a validation record."""
    add_test_only_approvals(vdb, flood_validation)
    register(vdb, flood_validation["records"]["formal_pass"], owner_path=True)       # KE-30: validated with limitations
    register(vdb, flood_validation["records"]["rule_only"])                          # KE-30: an exploratory comparison as well
    a = _api(vdb, keys)
    try:
        lon, lat = _point(vdb, "KE-30")
        bodies = {path: a.get(path, **kw).json() for path, kw in (("/v1/flood/coverage", {}), ("/v1/flood/products", {}),
                                                                  ("/v1/flood/at", {"lon": lon, "lat": lat}))}
        assert {c["state"] for c in bodies["/v1/flood/coverage"]["coverage"]} >= {"validated_with_limitations", "processed_awaiting_qc"}
        for path, body in bodies.items():
            assert _no_value_anywhere(body), path                         # every 'value' is None — validated or not
            assert not _FORBIDDEN_KEYS & _keys(body), (path, _FORBIDDEN_KEYS & _keys(body))
            dump = json.dumps(body, default=str)
            for leak in (str(flood_run["run_dir"]), "TEST-ONLY-observed", "/tmp/", "record_text", '"score"'):
                assert leak not in dump, (path, leak)                     # no file-system path, no raw record
            low = dump.lower()
            for assurance in ("no flood hazard here", "is safe", "low hazard", "low risk", "no risk", "not at risk"):
                assert assurance not in low, (path, assurance)
            assert "Not a validated hydraulic model" in body["statement"] and "is not absence of flood hazard" in body["statement"]
        products = bodies["/v1/flood/products"]["products"]
        assert len(products) == 15 and all(p["file"]["served"] is False and "not served" in p["file"]["note"] for p in products)
        assert all(set(p["file"]) == {"storage_area", "rel_path", "sha256", "bytes", "served", "note"} for p in products)
        validated = [p for p in products if p["coverage_state"] == "validated_with_limitations"]
        assert len(validated) == 1 and (validated[0]["value"], validated[0]["value_status"]) == (None, "not_served_by_this_api")
        assert all(p["value_status"] == "withheld" for p in products if p is not validated[0])
        # the validation evidence is described, never handed out: ids, checksums, the event — not the record, not a raster
        ev = validated[0]["validation"]["evidence"]
        assert {e["result_class"] for e in ev} == {"formal", "exploratory"}
        assert all(set(e) == {"evidence_uid", "verified", "result_class", "acceptance", "csi", "threshold", "rule", "record_sha256",
                              "observation", "recorded_at", "statement"} for e in ev)
        assert all(set(e["observation"]) == {"source_id", "event", "event_date", "sha256"} for e in ev)
        # there is no route under /v1/flood that serves a file, a raster, a tile or an evidence record
        paths = sorted(p for p in a.client.get("/openapi.json").json()["paths"] if "flood" in p)
        assert paths == ["/v1/flood/at", "/v1/flood/coverage", "/v1/flood/products"]
        uid, rel = validated[0]["product_uid"], validated[0]["file"]["rel_path"]
        for path in (f"/v1/flood/products/{uid}", f"/v1/flood/products/{uid}/file", f"/v1/flood/files/{rel}", f"/v1/flood/{rel}",
                     f"/v1/flood/evidence/{ev[0]['evidence_uid']}", "/v1/flood/validation", "/v1/flood/tiles/0/0/0"):
            assert a.get(path).status_code == 404, path
        for path in ("/v1/flood/coverage", "/v1/flood/products", f"/v1/flood/at?lon={lon}&lat={lat}"):
            assert a.client.get(path).status_code == 401, path            # and nothing is public
            assert a.client.post(path, headers=a.staff()).status_code == 405, path
    finally:
        a.close()
    # the read credential of the API cannot write evidence, approvals or coverage
    eng = vdb.api()
    try:
        for sql in ("INSERT INTO flood_validation_evidence SELECT * FROM flood_validation_evidence",
                    "INSERT INTO flood_validation_approval SELECT * FROM flood_validation_approval",
                    "INSERT INTO coverage_record (layer, admin_unit_uid, dimension, state, origin_basis, evaluated_at, evidence_ref) "
                    "SELECT layer, admin_unit_uid, dimension, state, origin_basis, now(), 'x' FROM coverage_record"):
            with pytest.raises(DBAPIError, match="permission denied"):
                with eng.begin() as c:
                    c.execute(text(sql))
    finally:
        eng.dispose()


def test_15_no_product_and_missing_coverage_states_stay_explicit(twin, keys, m3_bundle, flood_run, flood_validation):
    # (a) nothing at all in the database: every layer × county answers from the flood contract, with its reason
    a = _api(twin, keys)
    try:
        body = a.get("/v1/flood/coverage").json()
        cov = body["coverage"]
        assert len(cov) == len(C.LAYERS) * 3
        assert all(c["state_source"] == "flood_contract_default" and c["products"] == 0 and c["dimensions"] == {} for c in cov)
        assert {c["state"] for c in cov} == {"acquired", "not_acquired", "unavailable"}
        assert all(c["value"] is None and c["value_status"] == "withheld" and c["reason"] for c in cov)
        assert all("NOT a statement of low or no flood hazard" in c["value_reason"] for c in cov)
        assert a.get("/v1/flood/products").json() == {"statement": C.STATEMENT, "products": [], "count": 0, "limit": 100}
        out = a.get("/v1/flood/at", lon=36.8, lat=-1.3).json()             # no boundary ingested: nothing is known here
        assert (out["counties"], out["coverage_state"], out["value"], out["value_status"], out["layers"]) == ([], "no_coverage_record", None, "withheld", [])
        assert "not a statement of low or no flood hazard" in out["note"]
    finally:
        a.close()
    # (b) a registered run, one layer × county formally validated (TEST-ONLY): every OTHER state is exactly what it was
    ingest_m3_units(twin, m3_bundle)
    ingest(twin, flood_run["bundle"])
    a = _api(twin, keys)
    try:
        before = {(c["layer"], c["county"]): c for c in a.get("/v1/flood/coverage").json()["coverage"]}
    finally:
        a.close()
    add_test_only_approvals(twin, flood_validation)
    register(twin, flood_validation["records"]["formal_pass"], owner_path=True)
    a = _api(twin, keys)
    try:
        after = {(c["layer"], c["county"]): c for c in a.get("/v1/flood/coverage").json()["coverage"]}
        assert after[(TWI, "KE-30")]["state"] == "validated_with_limitations"
        for key, c in after.items():
            if key != (TWI, "KE-30"):
                assert c == before[key], key
        assert (after[(IMERG, "KE-30")]["state"], after[(IMERG, "KE-30")]["products"]) == ("not_acquired", 0)
        assert "Earthdata" in after[(IMERG, "KE-30")]["external_dependency"]
        coastal = after[("flood_coastal_inundation", "KE-28")]
        assert (coastal["state"], coastal["acquisition_status"], coastal["value_status"]) == ("not_acquired", "NOT ACQUIRED", "withheld")
        assert "DS-FLD-001" in coastal["reason"] and coastal["external_dependency"]
        assert after[("flood_coastal_inundation", "KE-30")]["state"] == "unavailable"
        assert after[("flood_urban_drainage_network", "KE-31")]["state"] == "unavailable"
        assert after[("flood_event_observed_extent", "KE-30")]["state"] == "not_acquired"       # no real event extent is acquired
        assert "CSI validation of every flood product is NOT VERIFIED" in after[("flood_event_observed_extent", "KE-30")]["reason"]
        assert a.get("/v1/flood/products", layer=IMERG).json()["products"] == []
        # a point outside the counties: no coverage — said in so many words, never an empty "all clear"
        out = a.get("/v1/flood/at", lon=10.0, lat=50.0).json()
        assert (out["counties"], out["coverage_state"], out["value"], out["value_status"], out["layers"]) == ([], "no_coverage_record", None, "withheld", [])
        # a point inside: every layer has a state, the validated one included, and none has a value
        lon, lat = _point(twin, "KE-30")
        layers = a.get("/v1/flood/at", lon=lon, lat=lat).json()["layers"]
        assert len(layers) == len(C.LAYERS) and all(x["value"] is None and x["state"] for x in layers)
        assert {x["state"] for x in layers} == {"validated_with_limitations", "processed_awaiting_qc", "not_acquired", "unavailable"}
    finally:
        a.close()
