"""M9 landslide terrain screening products in the twin database (twin/ingest_landslide.py, twin/landslide_contract.py,
migration 0025), on throwaway clusters. The bundle is produced by the REAL dev/landslide pipeline on a SYNTHETIC surface
(landslide_support.landslide_run); the counties' units come from the synthetic M3 bundle. Synthetic results test the
software: they are not real-data evidence, never accuracy and never validation of a landslide product.

The rule under test: in this version NOTHING lifts a landslide layer to a validated state — not a bundle, not a row, not
a coverage record written by hand."""
from __future__ import annotations

import copy
import importlib.util
import re
import shutil
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.ops.db import privileges as P
from PE.twin import ingest_landslide as L
from PE.twin import landslide_contract as C
from PE.twin import schema_check

from .landslide_support import INDEX, RELIEF, changed, ingest, ingest_m3_units, landslide_run, product, q  # noqa: F401

REPO = Path(__file__).resolve().parents[2]
M3_TABLES = ("admin_unit", "admin_boundary_version", "admin_unit_source_code", "hydro_catchment", "hydro_river",
             "hydro_catchment_river_status", "processing_extent", "raster_asset")
N_PRODUCTS = 15                                        # 5 produced layers × 3 counties


def _verify(db):
    eng = db.api()
    try:
        return L.verify(eng)
    finally:
        eng.dispose()


def _current(db, layer=None):
    rows = q(db, """SELECT c.layer, u.code, c.dimension::text, c.state::text, c.fraction, c.limitations, c.origin_basis::text
                      FROM v_coverage_current c JOIN admin_unit u USING (admin_unit_uid)
                     WHERE c.layer LIKE 'landslide\\_%' ORDER BY 1, 2, 3""")
    return [r for r in rows if layer is None or r[0] == layer]


def _digest(db, tables):
    return {t: q(db, f"SELECT count(*), md5(string_agg(md5(x::text), '' ORDER BY md5(x::text))) FROM {t} x")[0] for t in tables}


@pytest.fixture
def landslide_db(twin, m3_bundle):
    ingest_m3_units(twin, m3_bundle)
    return twin


# ---- schema ----------------------------------------------------------------------------------------------------------

def test_migration_0025_is_ready_audited_and_registers_the_screening_source(twin):
    with twin.superuser().connect() as c:
        assert schema_check.findings(c, twin.model) == []
        assert P.audit(c, twin.model) == []
        src = c.execute(text("""SELECT origin_class::text, licence_verified, internal_use, distribution_clearance, legal_review,
                                       permitted_use, catalogue_ref, notes FROM data_source
                                 WHERE source_id = 'm9.landslide_terrain_screening'""")).one()
        n = c.execute(text("SELECT count(*) FROM landslide_product")).scalar()
        cov = c.execute(text("SELECT count(*) FROM coverage_record WHERE layer LIKE 'landslide\\_%'")).scalar()
    # the licensing states are the schema defaults: the migration records no authorisation on the Owner's behalf
    assert src[:5] == ("derived", False, "not_authorized", "pending_legal_review", "pending")
    assert "provisional and unvalidated" in src[5] and "not a probability of occurrence" in src[5] and src[6] == "DS-LS-003"
    assert "NOT VERIFIED — DATA-BLOCKED" in src[7] and "not bare earth" in src[7]
    assert n == 0 and cov == 0                                            # the migration creates no product and no coverage
    assert "landslide_product" in P.TWIN.append_only and "landslide_product" not in P.TWIN.migration_only
    assert schema_check.TABLES_BY_VERSION[25] == ("landslide_product",)
    assert (25, "ix_landslide_product_footprint", "landslide_product", "gist") in schema_check.SPATIAL_INDEXES
    assert any(g.table == "coverage_record" and g.trigger == "trg_coverage_record_landslide_validated" for g in P.TWIN.guards)
    for eng in (twin.api(), twin.worker()):
        try:
            with eng.connect() as c:
                assert schema_check.ready(c, twin.model) == []
        finally:
            eng.dispose()


def test_migration_0025_is_forward_only_and_takes_no_shortcut():
    mig = REPO / "twin" / "migrations"
    names = sorted(p.name for p in mig.glob("00*.sql"))
    # (extended for twin 0026 / 0027, M10 infrastructure: 0025 is the 25th migration and is followed by exactly 0026, 0027)
    assert names[24] == "0025_m9_landslide_screening.sql" and len([n for n in names if n < "0025"]) == 24
    # (extended for twin 0028, M12 building condition)
    assert names[25:] == ["0026_m10_infrastructure.sql", "0027_m10_infrastructure_reconciliation.sql",
                          "0028_m12_building_condition.sql"]
    assert [n[:4] for n in names] == [f"{i:04d}" for i in range(1, 29)]   # no gap, no duplicate number
    sql = re.sub(r"--[^\n]*", "", (mig / "0025_m9_landslide_screening.sql").read_text())
    body = re.sub(r"\$check\$.*?\$check\$", "''", sql, flags=re.S)        # the owner-role check (no data, no DDL)
    body = re.sub(r"\$\$.*?\$\$", "''", body, flags=re.S)                 # the one function body
    body = re.sub(r"'(?:[^']|'')*'", "''", body)                          # string literals contain ';' and prose
    statements = [st.strip() for st in body.split(";") if st.strip()]
    # one owner check, one reference row, one table with its two indexes, its comment and its append-only trigger, one
    # function and the coverage trigger that calls it — and nothing else
    assert sorted(" ".join(st.split()[:2]).upper() for st in statements) == [
        "COMMENT ON", "CREATE FUNCTION", "CREATE INDEX", "CREATE INDEX", "CREATE TABLE", "CREATE TRIGGER", "CREATE TRIGGER",
        "DO ''", "INSERT INTO"]
    for forbidden in ("SECURITY DEFINER", "CREATE OR REPLACE", "ALTER ", "DROP ", "GRANT ", "REVOKE ", "UPDATE ", "DELETE ",
                      "TRUNCATE ", "SET ROLE", "DISABLE"):
        assert forbidden not in re.sub(r"BEFORE UPDATE OR DELETE OR TRUNCATE", "", body.upper()), forbidden
    # the only object of an earlier migration it touches is coverage_record — with an ADDED insert guard for landslide layers
    triggers = [st for st in statements if st.upper().startswith("CREATE TRIGGER")]
    assert sorted(re.search(r"\bON (\w+)", st).group(1) for st in triggers) == ["coverage_record", "landslide_product"]
    guard = next(st for st in triggers if "coverage_record" in st)
    assert "BEFORE INSERT" in guard and "NEW.layer LIKE ''" in guard and "FOR EACH ROW" in guard
    # no validated state is storable: the status, class and score columns each admit one value
    table = next(st for st in sql.split(";") if "CREATE TABLE landslide_product" in st)
    assert "CHECK (validation_status = 'NOT VERIFIED')" in table and "CHECK (validation_evidence_class = 'none')" in table
    assert "CHECK (auc IS NULL)" in table and "MEASURED" not in table and "evidence_ref" not in table


def test_upgrade_from_24_adds_only_the_landslide_register_and_ends_as_a_fresh_install(new_twin, m3_bundle):
    from .identity_support import catalog_lines
    db = new_twin(target=24)
    ingest_m3_units(db, m3_bundle, check_ready=False)                     # an M3 generation recorded BEFORE the upgrade
    su = db.superuser()
    try:
        kept = M3_TABLES + ("coverage_record", "provenance", "dataset_generation", "processing_run", "processing_input")
        before_rows = _digest(db, kept + ("data_source",))
        before = catalog_lines(su)
        assert db.migrate(25) == [25] and db.migrate(25) == []           # 0025 alone (later migrations: below)
        after = catalog_lines(su)
        assert {x for x in before - after if not x.startswith("acl ")} == set()   # nothing of the catalogue removed or replaced
        added = {x for x in after - before if not x.startswith("acl ")}
        assert added and all("landslide" in x for x in added), sorted(x for x in added if "landslide" not in x)[:5]
        after_rows = _digest(db, kept)
        assert all(after_rows[t] == before_rows[t] for t in after_rows)   # every earlier record as it was
        assert q(db, "SELECT count(*) FROM data_source")[0][0] == before_rows["data_source"][0] + 1
        fresh = new_twin(target=25)
        fsu = fresh.superuser()
        try:
            assert catalog_lines(su) == catalog_lines(fsu)
        finally:
            fsu.dispose()
        with su.connect() as c:
            assert schema_check.findings(c, db.model, expected_version=25) == []
        # … and on to this release (0026 — M10 infrastructure — and what follows; the pattern of the flood upgrade
        # test): as a fresh install, audited and ready, with every earlier record as it was
        assert db.migrate()[0] == 26 and db.migrate() == []
        fresh = new_twin()
        fsu = fresh.superuser()
        try:
            assert catalog_lines(su) == catalog_lines(fsu)
        finally:
            fsu.dispose()
        after_rows = _digest(db, kept)
        assert all(after_rows[t] == before_rows[t] for t in after_rows)
        with su.connect() as c:
            assert P.audit(c, db.model) == [] and schema_check.findings(c, db.model) == []
    finally:
        su.dispose()


INSERT_PRODUCT = """
    INSERT INTO landslide_product (generation_uid, admin_unit_uid, layer, kind, product_class, labels, surface_model, storage_area,
                                   run_id, rel_path, sha256, bytes, crs, resolution_m, resolution_label, units, nodata, footprint,
                                   scenario_id, scenario, scenario_date, validation_status, validation_evidence_class,
                                   validation_method, validation_reason, auc, model_id, model_version, limitations, attributes,
                                   provenance_uid)
    SELECT generation_uid, admin_unit_uid, layer, :kind, :product_class, CAST(:labels AS text[]), :surface_model, storage_area,
           run_id, :rel_path, sha256, bytes, crs, CAST(:resolution_m AS double precision), :resolution_label, units, nodata,
           footprint, :scenario_id, scenario, CASE WHEN CAST(:no_date AS boolean) THEN 'empty'::daterange ELSE scenario_date END,
           :validation_status, :validation_evidence_class, validation_method, validation_reason,
           CAST(:auc AS double precision), model_id, model_version, CAST(:limitations AS text[]), attributes, provenance_uid
      FROM landslide_product WHERE layer = 'landslide_screening_index' ORDER BY rel_path LIMIT 1"""
VALID_ROW = {"kind": "screening_index", "product_class": "regional_screening", "labels": "{REGIONAL,PROVISIONAL,UNVALIDATED}",
             "surface_model": "digital_surface_model", "rel_path": "x/other.tif", "resolution_m": 30.0, "resolution_label": "regional",
             "scenario_id": "another-scenario", "no_date": False, "validation_status": "NOT VERIFIED",
             "validation_evidence_class": "none", "auc": None, "limitations": "{a limitation}"}


@pytest.mark.parametrize("change, constraint", [
    # a validated claim of any shape is not a row this table can hold
    ({"validation_status": "MEASURED"}, "landslide_product_validation_status_check"),
    ({"validation_status": "VALIDATED"}, "landslide_product_validation_status_check"),
    ({"validation_status": "PASS"}, "landslide_product_validation_status_check"),
    ({"validation_status": "MEASURED", "validation_evidence_class": "independent_real", "auc": 0.91}, "landslide_product_"),
    ({"auc": 0.91}, "landslide_product_auc_check"),                                        # a score on a NOT VERIFIED product
    ({"auc": 0.0}, "landslide_product_auc_check"),
    ({"validation_evidence_class": "independent_real"}, "landslide_product_validation_evidence_class_check"),
    ({"validation_evidence_class": "synthetic_fixture"}, "landslide_product_validation_evidence_class_check"),
    ({"labels": "{REGIONAL,VALIDATED}"}, "landslide_product_labels_check"),
    ({"labels": "{REGIONAL,PROVISIONAL}"}, "landslide_product_labels_check"),
    ({"labels": "{LOCAL,PROVISIONAL,UNVALIDATED}"}, "landslide_product_labels_check"),
    ({"product_class": "hazard_classification"}, "landslide_product_product_class_check"),
    ({"product_class": "probability_of_occurrence"}, "landslide_product_product_class_check"),
    ({"kind": "risk_class"}, "landslide_product_kind_check"),
    ({"kind": "probability"}, "landslide_product_kind_check"),
    ({"surface_model": "bare_earth_terrain"}, "landslide_product_surface_model_check"),
    ({"resolution_label": "local"}, "landslide_product_regional_label"),                   # 30 m is regional
    ({"resolution_m": 90.0, "resolution_label": "local"}, "landslide_product_regional_label"),
    ({"resolution_m": 10.0, "resolution_label": "site"}, "landslide_product_resolution_label_check"),
    ({"scenario_id": ""}, "landslide_product_scenario_id_check"),
    ({"no_date": True}, "landslide_product_scenario_date_check"),
    ({"limitations": "{}"}, "landslide_product_limitations_check"),
])
def test_the_database_itself_refuses_a_product_that_breaks_the_contract(landslide_db, landslide_run, change, constraint):
    ingest(landslide_db, landslide_run["bundle"])
    for make in (landslide_db.worker, landslide_db.superuser):            # the runtime writer — and a superuser by hand
        eng = make()
        try:
            suffix = make.__name__
            with eng.begin() as c:
                c.execute(text(INSERT_PRODUCT), {**VALID_ROW, "rel_path": f"x/ok-{suffix}.tif", "scenario_id": f"ok-{suffix}"})
            with pytest.raises(DBAPIError) as exc:
                with eng.begin() as c:
                    c.execute(text(INSERT_PRODUCT), {**VALID_ROW, "rel_path": f"x/refused-{suffix}.tif",
                                                     "scenario_id": f"refused-{suffix}", **change})
            assert constraint in str(exc.value)                           # the changed row is refused by the database
        finally:
            eng.dispose()
    assert q(landslide_db, "SELECT count(*) FROM landslide_product WHERE validation_status <> 'NOT VERIFIED' OR auc IS NOT NULL") == [(0,)]


@pytest.mark.parametrize("state", ["validated", "validated_with_limitations"])
def test_no_writer_can_record_a_validated_coverage_state_for_a_landslide_layer(landslide_db, landslide_run, state):
    out = ingest(landslide_db, landslide_run["bundle"])
    sql = text("""INSERT INTO coverage_record (layer, admin_unit_uid, dimension, state, origin_basis, generation_uid, evaluated_at, evidence_ref)
                  SELECT :layer, admin_unit_uid, 'quality', CAST(:state AS coverage_state), '{external_reference}',
                         CAST(:gen AS uuid), now(), 'by hand' FROM admin_unit WHERE code = 'KE-31'""")
    for make in (landslide_db.worker, landslide_db.superuser, landslide_db.migration_engine):
        eng = make()
        try:
            for layer in (INDEX, RELIEF, "landslide_susceptibility_model", "landslide_made_up"):
                for gen in (out["generation_uid"], None):
                    with pytest.raises(DBAPIError) as exc:
                        with eng.begin() as c:
                            c.execute(sql, {"layer": layer, "state": state, "gen": gen})
                    assert "no landslide layer is validated" in str(exc.value), (make.__name__, layer)
            with eng.begin() as c:                                        # the guard is about landslide layers only …
                c.execute(sql, {"layer": INDEX, "state": "processed_awaiting_qc", "gen": out["generation_uid"]})
        finally:
            eng.dispose()
    assert q(landslide_db, "SELECT count(*) FROM coverage_record WHERE layer LIKE 'landslide\\_%' "
                           "AND state IN ('validated', 'validated_with_limitations')") == [(0,)]
    assert _verify(landslide_db) == {k: 0 for k in L.VERIFY}


def test_landslide_products_are_append_only_and_privileges_are_least(landslide_db, landslide_run):
    ingest(landslide_db, landslide_run["bundle"])
    worker, api = landslide_db.worker(), landslide_db.api()
    try:
        for sql in ("UPDATE landslide_product SET validation_status = 'MEASURED'", "DELETE FROM landslide_product",
                    "UPDATE landslide_product SET labels = '{REGIONAL,VALIDATED}'", "UPDATE landslide_product SET auc = 0.9",
                    "TRUNCATE landslide_product"):
            with pytest.raises(DBAPIError):
                with worker.begin() as c:
                    c.execute(text(sql))
        with api.connect() as c:
            assert c.execute(text("SELECT count(*) FROM landslide_product")).scalar() == N_PRODUCTS
        for sql in ("DELETE FROM landslide_product", "UPDATE landslide_product SET auc = 1",
                    "INSERT INTO landslide_product SELECT * FROM landslide_product",
                    "INSERT INTO data_source (source_id, name, origin_class, provider, catalogue_ref, licence, licence_verified, "
                    "permitted_use) VALUES ('m9.x', 'x', 'derived', 'x', 'x', 'x', true, 'x')"):
            with pytest.raises(DBAPIError) as exc:
                with api.begin() as c:
                    c.execute(text(sql))
            assert "permission denied" in str(exc.value)
        with pytest.raises(DBAPIError) as exc:                            # the writer cannot authorise its own source either
            with worker.begin() as c:
                c.execute(text("UPDATE data_source SET licence_verified = true WHERE source_id = 'm9.landslide_terrain_screening'"))
        assert "permission denied" in str(exc.value)
    finally:
        worker.dispose()
        api.dispose()
    model = landslide_db.model
    roles = {"worker": model.readwrite[0], "api": model.readonly[0], **{name.split("twin_")[-1]: name for name, _ in model.submitters}}
    su = landslide_db.superuser()
    try:
        with su.connect() as c:
            by = {k: {p for p in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
                      if c.execute(text("SELECT has_table_privilege(:r, 'landslide_product', :p)"), {"r": r, "p": p}).scalar()}
                  for k, r in roles.items()}
            definer = c.execute(text("SELECT prosecdef FROM pg_proc WHERE proname = 'twin_landslide_coverage_never_validated'")).all()
            public = c.execute(text("SELECT count(*) FROM information_schema.role_table_grants "
                                    "WHERE table_name = 'landslide_product' AND grantee = 'PUBLIC'")).scalar()
    finally:
        su.dispose()
    assert {"worker", "api", "reviewer", "contributor"} <= set(by)
    assert by["worker"] == {"SELECT", "INSERT"} and by["api"] == {"SELECT"}          # read / append — nothing else
    assert by["contributor"] == set()                                                 # the contribution credential: nothing
    assert by["reviewer"] <= {"SELECT"}
    assert definer == [(False,)] and public == 0                                      # no SECURITY DEFINER shortcut; nothing public
    assert q(landslide_db, "SELECT count(*), count(*) FILTER (WHERE validation_status = 'NOT VERIFIED' AND auc IS NULL) "
                           "FROM landslide_product") == [(N_PRODUCTS, N_PRODUCTS)]


# ---- the contract (no database) --------------------------------------------------------------------------------------

def test_the_synthetic_run_meets_the_contract_and_dev_landslide_agrees_with_the_twin(landslide_run):
    doc = landslide_run["bundle"]
    assert L.check_bundle(copy.deepcopy(doc), landslide_run["run_dir"]) and len(doc["products"]) == N_PRODUCTS
    for p in doc["products"]:
        C.check_product(p)
    spec = importlib.util.spec_from_file_location("pe_dev_landslide_spec", REPO / "dev" / "landslide" / "spec.py")
    S = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(S)
    assert set(S.LAYERS) == set(C.PRODUCED_LAYERS)                        # what dev/landslide produces = what the twin registers
    assert {k: (v["units"], v["kind"]) for k, v in S.LAYERS.items()} == {k: (C.LAYERS[k]["units"], C.LAYERS[k]["kind"])
                                                                         for k in C.PRODUCED_LAYERS}
    assert (S.BUNDLE_FORMAT, S.STORAGE_AREA, S.PRODUCT_CLASS, S.SOURCE_ID, S.REGIONAL_FROM_M, S.VALIDATION_NOT_VERIFIED,
            S.VALIDATION_GATE, S.LABELS) == (C.BUNDLE_FORMAT, C.STORAGE_AREA, C.PRODUCT_CLASS, C.SOURCE_ID, C.REGIONAL_FROM_M,
                                             C.NOT_VERIFIED, C.VALIDATION_GATE, C.LABELS)
    assert set(S.STATEMENTS) == set(C.STATEMENTS) and not any(S.STATEMENTS.values())
    assert doc["labels"] == ["REGIONAL", "PROVISIONAL", "UNVALIDATED"] and doc["county_order"][0] == "Nakuru"


def _p(doc, layer=INDEX):
    return next(p for p in doc["products"] if p["layer"] == layer)


REFUSALS = [
    # ---- a validated claim, in every shape a writer could give it --------------------------------------------------
    (lambda d: _p(d)["validation"].update(status="MEASURED"), "there is no MEASURED status to claim"),
    (lambda d: _p(d)["validation"].update(status="MEASURED", evidence_class="independent_real", auc=0.91), "there is no MEASURED status"),
    (lambda d: _p(d)["validation"].update(status="VALIDATED"), "is refused: no landslide product is validated"),
    (lambda d: _p(d)["validation"].update(status="PASS"), "is refused: no landslide product is validated"),
    (lambda d: _p(d)["validation"].update(auc=0.91), "a validation score or evidence class is refused"),
    (lambda d: _p(d)["validation"].update(auc=0.0), "a validation score or evidence class is refused"),
    (lambda d: _p(d)["validation"].update(evidence_class="independent_real"), "a validation score or evidence class is refused"),
    (lambda d: _p(d)["validation"].update(evidence_class="synthetic_fixture"), "a validation score or evidence class is refused"),
    (lambda d: _p(d)["validation"].update(evidence_ref="validation record 1"), "cannot carry its own validation evidence"),
    (lambda d: _p(d)["validation"].update(approval={"decision_id": "OD-1", "approved_by": "Project Owner"}), "cannot carry its own"),
    (lambda d: _p(d)["validation"].update(acceptance="PASS", protocol_id="owner-approved"), "cannot carry its own"),
    (lambda d: _p(d).update(coverage_state="validated"), "supports 'processed_awaiting_qc' only"),
    (lambda d: _p(d).update(coverage_state="validated_with_limitations"), "supports 'processed_awaiting_qc' only"),
    (lambda d: _p(d, RELIEF).update(coverage_state="validated_with_limitations"), "supports 'processed_awaiting_qc' only"),
    (lambda d: d["validation"].update(status="MEASURED", auc=0.8), "bundle claims a validation result"),
    (lambda d: d["validation"].update(evidence_class="independent_real"), "bundle claims a validation result"),
    (lambda d: d.update(training={"performed": True, "inventory": "invented"}), "does not record that no training was performed"),
    (lambda d: d.update(calibration={"performed": True}), "does not record that no calibration was performed"),
    (lambda d: d.pop("training"), "does not record that no training was performed"),
    (lambda d: d.update(labels=["REGIONAL", "VALIDATED"]), "bundle is not labelled"),
    # ---- labels, classes, probability --------------------------------------------------------------------------------
    (lambda d: _p(d).update(labels=["REGIONAL", "PROVISIONAL", "VALIDATED"]), "labelled exactly"),
    (lambda d: _p(d).update(labels=["REGIONAL"]), "labelled exactly"),
    (lambda d: _p(d)["statements"].update(validated=True), "must state that it is not a probability"),
    (lambda d: _p(d)["statements"].update(probability_of_occurrence=True), "must state that it is not a probability"),
    (lambda d: _p(d)["statements"].update(hazard_classification=True), "must state that it is not a probability"),
    (lambda d: _p(d)["statements"].update(calibrated=True), "must state that it is not a probability"),
    (lambda d: _p(d)["statements"].pop("risk_classes"), "must state that it is not a probability"),
    (lambda d: _p(d)["statements"].update(bare_earth_terrain=True), "must state that it is not a probability"),
    (lambda d: _p(d).update(classes=["low", "medium", "high"]), "no classes, thresholds or probabilities"),
    (lambda d: _p(d).update(thresholds=[0.2, 0.4]), "no classes, thresholds or probabilities"),
    (lambda d: _p(d).update(probability=0.3), "no classes, thresholds or probabilities"),
    (lambda d: _p(d).update(product_class="hazard_classification"), "only 'regional_screening' products"),
    (lambda d: _p(d).update(kind="factor"), "is not the layer's kind"),
    (lambda d: _p(d).update(surface="bare-earth terrain model"), "Digital SURFACE Model, not bare earth"),
    (lambda d: _p(d)["method"].update(weights_status="calibrated against the national inventory"), "weights are engineering assumptions"),
    (lambda d: _p(d).pop("method"), "must record its formula"),
    # ---- the rest of the contract ------------------------------------------------------------------------------------
    (lambda d: _p(d).update(resolution_label="local"), "must be labelled 'regional'"),
    (lambda d: _p(d).update(resolution_m=90.0, resolution_label="local"), "must be labelled 'regional'"),
    (lambda d: _p(d).pop("scenario"), "field 'scenario' is missing"),
    (lambda d: _p(d)["scenario"].update(id=""), "scenario id and description are mandatory"),
    (lambda d: _p(d).update(scenario_date=["2016-01-01", "2011-01-01"]), "scenario date must be"),
    (lambda d: _p(d)["validation"].update(method=""), "validation method and the reason"),
    (lambda d: _p(d)["validation"].pop("reason"), "validation method and the reason"),
    (lambda d: _p(d).update(limitations=[]), "at least one limitation"),
    (lambda d: _p(d)["extent"].update(clipped_at_county_boundary=True), "not clipped at the county boundary"),
    (lambda d: _p(d).update(units="percent"), "is not the layer's unit"),
    (lambda d: _p(d).update(nodata=None), "field 'nodata' is missing"),
    (lambda d: _p(d).update(crs="UTM 37S"), "CRS is not an EPSG code"),
    (lambda d: _p(d).update(layer="landslide_susceptibility_model"), "not a landslide layer this twin registers products for"),
    (lambda d: _p(d).update(layer="flood_terrain_twi"), "not a landslide layer this twin registers products for"),
    (lambda d: _p(d).update(county_iso="KE-01"), "not a county of this twin"),
    (lambda d: _p(d).update(storage_area="PE_M3_DERIVED_ROOT"), "storage area or path is not allowed"),
    (lambda d: _p(d).update(path="../m3/slope.tif"), "storage area or path is not allowed"),
    (lambda d: _p(d).update(sha256="0" * 64), "not among the bundle's hashed files"),
    (lambda d: _p(d).update(run_id="m9l-other"), "run id or model differs"),
    (lambda d: _p(d)["inputs"].append("landslide-inventory:invented.geojson"), "not among the bundle's hashed inputs"),
    (lambda d: d["products"].append(copy.deepcopy(_p(d))), "more than one product"),
    (lambda d: d.update(format="pe-flood-bundle/1"), "bundle format"),
    (lambda d: d.pop("products"), "bundle lacks 'products'"),
]


@pytest.mark.parametrize("n", range(len(REFUSALS)))
def test_a_bundle_that_breaks_the_contract_is_refused_whole(landslide_run, n):
    change, message = REFUSALS[n]
    with pytest.raises(L.Refused, match=re.escape(message)):
        L.check_bundle(changed(landslide_run["bundle"], change))          # re-signed: the hash is not what protects


def test_an_edited_bundle_and_a_changed_file_are_refused(landslide_run, tmp_path):
    doc = copy.deepcopy(landslide_run["bundle"])
    doc["products"][0]["labels"] = ["REGIONAL", "VALIDATED"]              # edited, not signed again
    with pytest.raises(L.Refused, match="does not match its declared SHA-256"):
        L.check_bundle(doc)
    run = tmp_path / "run"
    shutil.copytree(landslide_run["run_dir"], run)
    assert L.load_bundle(run / "landslide-bundle.json", run)
    tif = run / landslide_run["bundle"]["products"][0]["path"]
    tif.write_bytes(tif.read_bytes()[:-1] + b"\x00")
    with pytest.raises(L.Refused, match="missing or not the file the bundle recorded"):
        L.load_bundle(run / "landslide-bundle.json", run)
    tif.unlink()
    with pytest.raises(L.Refused, match="missing or not the file the bundle recorded"):
        L.load_bundle(run / "landslide-bundle.json", run)
    (tmp_path / "broken.json").write_text("{not json")
    with pytest.raises(L.Refused, match="bundle unreadable"):
        L.load_bundle(tmp_path / "broken.json")
    with pytest.raises(L.Refused, match="bundle format"):
        L.check_bundle([1, 2, 3])


def test_nothing_a_product_declares_lifts_its_state():
    assert C.coverage_state_for() == C.coverage_state_for({}) == "processed_awaiting_qc"
    for v in ({"status": "MEASURED", "evidence_class": "independent_real", "auc": 0.99},
              {"status": "PASS", "auc": 1.0, "approval": {"approved_by": "Project Owner"}},
              {"status": "NOT VERIFIED", "evidence_class": "none", "auc": None}):
        assert C.coverage_state_for({"validation": v, "coverage_state": "validated"}) == "processed_awaiting_qc"
    assert C.DISCLOSABLE_STATES == () and C.PRODUCT_STATE not in C.VALIDATED_STATES
    assert not set(C.VALIDATED_STATES) & set(C.STATE_ORDER)
    assert [C.resolution_label(r) for r in (10, 29.9, 30, 90)] == ["local", "local", "regional", "regional"]
    names = {n for n in dir(C)}
    assert not {n for n in names if "MEASURED" in n.upper() or "APPROV" in n.upper()}     # no such status, no approval hook
    assert C.AUC_TARGET_PROVISIONAL == 0.75


def test_every_layer_without_data_has_a_state_a_reason_and_never_a_value():
    for layer, spec in C.LAYERS.items():
        assert set(spec["default"]) == set(C.COUNTIES) and layer.startswith("landslide_")
        for iso in C.COUNTIES:
            d = C.default_state(layer, iso)
            assert d["state"] in ("not_acquired", "unavailable", "acquired") and d["reason"], (layer, iso)
            assert d["state"] not in C.VALIDATED_STATES
    for state in list(C.STATE_ORDER) + list(C.VALIDATED_STATES) + [None, "inconsistent_validation_record"]:
        x = C.disclosure(state)                                           # whatever the state: no value, and it says why
        assert x["value"] is None and x["value_status"] == "withheld"
        assert "NOT a statement of low or no landslide susceptibility" in x["value_reason"]
        assert "not a statement that a slope is stable" in x["value_reason"]
    assert "no_coverage_record" in C.disclosure(None)["value_reason"]
    inv = C.default_state("landslide_inventory_national", "KE-31")
    assert inv["state"] == "unavailable" and "DS-LS-004" in inv["reason"] and "DATA-BLOCKED" in inv["reason"]
    assert "is not the absence of landslides" in inv["reason"] and "National Disaster Operations Centre" in inv["external_dependency"]
    coolr = C.default_state("landslide_inventory_global_coolr", "KE-30")
    assert coolr["state"] == "not_acquired" and "licence is NOT VERIFIED" in coolr["reason"] and "sparse in Kenya" in coolr["reason"]
    lhasa = C.default_state("landslide_susceptibility_global_lhasa", "KE-28")
    assert lhasa["state"] == "not_acquired" and "1 km" in lhasa["reason"] and "DS-LS-001" in lhasa["reason"]
    model = C.default_state("landslide_susceptibility_model", "KE-31")
    assert model["state"] == "unavailable" and "The terrain screening index is not such a model" in model["reason"]
    trig = C.default_state("landslide_rainfall_trigger", "KE-31")
    assert trig["state"] == "unavailable" and "never substituted" in trig["reason"] and "IMERG V07B is not acquired" in trig["reason"]
    assert {C.default_state(k, "KE-31")["state"] for k in C.PRODUCED_LAYERS} == {"acquired"}
    assert "does not mean that a slope is stable" in C.STATEMENT and "Digital SURFACE Model" in C.STATEMENT


# ---- ingestion -------------------------------------------------------------------------------------------------------

def test_ingestion_registers_products_lineage_and_coverage_and_is_idempotent(landslide_db, landslide_run):
    doc = landslide_run["bundle"]
    m3_before = _digest(landslide_db, M3_TABLES)
    others = "SELECT count(*), md5(string_agg(md5(x::text), '' ORDER BY md5(x::text))) FROM coverage_record x WHERE layer NOT LIKE 'landslide\\_%'"
    cov_before = q(landslide_db, others)
    out = ingest(landslide_db, doc)
    assert out["registered"] and out["products"] == N_PRODUCTS and out["run_id"] == doc["run_id"]
    assert _verify(landslide_db) == {k: 0 for k in L.VERIFY}
    rows = q(landslide_db, """SELECT f.layer, u.code, f.product_class, f.resolution_m, f.resolution_label, f.crs, f.units, f.nodata,
                                     f.scenario_id, lower(f.scenario_date)::text, upper(f.scenario_date)::text, f.labels,
                                     f.validation_status, f.auc, f.validation_evidence_class, f.run_id, f.model_id, f.model_version,
                                     f.sha256, f.storage_area, f.kind, f.surface_model, p.origin_class::text, p.source_id,
                                     p.review_state, p.run_kind, cardinality(f.limitations), f.attributes, f.validation_reason,
                                     p.spatial_resolution_m, p.crs
                                FROM landslide_product f JOIN admin_unit u USING (admin_unit_uid) JOIN provenance p USING (provenance_uid)""")
    assert len(rows) == N_PRODUCTS and {r[1] for r in rows} == set(C.COUNTIES) and {r[0] for r in rows} == set(C.PRODUCED_LAYERS)
    by = {(p["layer"], p["county_iso"]): p for p in doc["products"]}
    for r in rows:
        p = by[(r[0], r[1])]
        assert r[2:8] == ("regional_screening", 30.0, "regional", "EPSG:32737", p["units"], -9999.0)
        assert r[8:11] == ("static-terrain-no-trigger", "2011-01-01", "2016-01-01")
        assert r[11] == ["REGIONAL", "PROVISIONAL", "UNVALIDATED"] and r[12:15] == ("NOT VERIFIED", None, "none")
        assert r[15:20] == (doc["run_id"], doc["model"]["id"], doc["model"]["version"], p["sha256"], "PE_M9_LANDSLIDE_ROOT")
        assert r[20:22] == (p["kind"], "digital_surface_model")
        assert r[22:26] == ("derived", "m9.landslide_terrain_screening", "auto_checked", "derivation") and r[26] >= 8
        assert r[27]["extent"]["clipped_at_county_boundary"] is False and r[27]["inputs"] == p["inputs"]
        assert r[27]["stats"]["valid_cells"] == p["stats"]["valid_cells"] and "DS-LS-004" in r[28]
        assert r[29:31] == (30.0, "EPSG:32737")
    idx = next(r for r in rows if r[0] == INDEX)
    assert idx[27]["method"]["weights"] == {"slope": 0.6, "relief": 0.25, "convergence": 0.15}
    assert "engineering assumptions" in idx[27]["method"]["weights_status"]
    # lineage: every input with its checksum, every product file hashed, one derivation run per county
    assert q(landslide_db, "SELECT count(*) FROM processing_run r JOIN dataset_generation g USING (generation_uid) "
                           "WHERE g.source_system = 'landslide' AND r.run_kind = 'derivation' AND r.tool = 'dev/landslide'") == [(3,)]
    inputs = q(landslide_db, """SELECT i.input_path, i.sha256, i.role FROM processing_input i JOIN processing_run r USING (run_uid)
                                  JOIN dataset_generation g USING (generation_uid)
                                 WHERE g.source_system = 'landslide' AND r.scope = 'landslide:KE-31'""")
    recorded = {i["path"]: i["sha256"] for i in doc["inputs"]}
    got = {r[0]: r[1] for r in inputs}
    for path in ("m3-derived:slope/m3_dem_glo30_dsm_nakuru_epsg32737_30m.tif", "m3-derived:slope/m3_slope_dsm_glo30_nakuru_epsg32737_30m.tif",
                 "m3-derived:extents/m3_processing_extents_level12_geodesic2km_v2.geojson",
                 "m3-derived:hydrology/m3_selected_catchments_level12_repaired.geojson"):
        assert got[path] == recorded[path]
    assert sum(1 for r in inputs if r[2] == "screening_product") == 5 and not [p for p in got if "rain" in p.lower()]
    gen = q(landslide_db, """SELECT manifest_sha256, origin_summary::text, contains_simulated, manifest ->> 'run_id',
                                    manifest -> 'training' ->> 'performed', manifest -> 'validation' ->> 'gate',
                                    manifest -> 'input_decisions' -> 'landslide_inventory' ->> 'used'
                               FROM dataset_generation WHERE source_system = 'landslide'""")
    assert gen == [(doc["bundle_sha256"], "{derived,external_reference}", False, doc["run_id"], "false",
                    "NOT VERIFIED — DATA-BLOCKED", "false")]
    # every earlier M3 record and every other layer's coverage row is exactly as it was
    assert _digest(landslide_db, M3_TABLES) == m3_before and q(landslide_db, others) == cov_before
    n = q(landslide_db, "SELECT count(*) FROM coverage_record")[0][0]
    again = ingest(landslide_db, doc)
    assert again == {"generation_uid": out["generation_uid"], "registered": False, "status": "already ingested"}
    assert q(landslide_db, "SELECT count(*) FROM coverage_record")[0][0] == n
    assert q(landslide_db, "SELECT count(*) FROM landslide_product") == [(N_PRODUCTS,)]
    assert q(landslide_db, "SELECT count(*) FROM dataset_generation WHERE source_system = 'landslide'") == [(1,)]


def test_a_hashed_input_no_product_names_is_recorded_on_every_county_run(landslide_db, landslide_run):
    """A real run (`--data-root`) hashes the county-boundary archive it uses ONLY to count cells: no product names it
    as an input, but the run id and the manifest's county counts depend on it. Its checksum belongs to the lineage
    (found 2026-12-08 on the real bundle and again 2026-12-15: 9 hashed inputs, 8 recorded — the row was missing).
    The synthetic bundle has no such input, so one is added (synthetic: a test of the software only)."""
    boundary = {"path": "m3-inputs:boundaries/geoboundaries/geoBoundaries-KEN-ADM1-all.zip", "sha256": "ab" * 32, "bytes": 5728988,
                "role": "county_boundary_for_cell_counts_only", "source_id": "m3.geoboundaries_ken_adm1", "catalogue_ref": "DS-ADM-001"}
    assert boundary["path"] not in {i["path"] for i in landslide_run["bundle"]["inputs"]}
    doc = changed(landslide_run["bundle"], lambda d: d["inputs"].append(dict(boundary)))
    out = ingest(landslide_db, doc)
    plain = sum(len({i for p in doc["products"] if p["county_iso"] == iso for i in p["inputs"]}) for iso in C.COUNTIES)
    assert out["input_files"] == plain + N_PRODUCTS + 3                   # product inputs + product files + the archive × 3 runs
    rows = q(landslide_db, """SELECT r.scope, i.sha256, i.bytes, i.role FROM processing_input i JOIN processing_run r USING (run_uid)
                               WHERE i.input_path = :p ORDER BY 1""", p=boundary["path"])
    assert rows == [(f"landslide:{iso}", boundary["sha256"], boundary["bytes"], "run_level:county_boundary_for_cell_counts_only")
                    for iso in sorted(C.COUNTIES)]
    # every hashed input of the bundle is in the lineage of every county run that used it — none is dropped
    recorded = {r[0] for r in q(landslide_db, """SELECT DISTINCT i.input_path FROM processing_input i JOIN processing_run r USING (run_uid)
                                                  JOIN dataset_generation g USING (generation_uid) WHERE g.source_system = 'landslide'""")}
    assert {i["path"] for i in doc["inputs"]} <= recorded
    # it is lineage only: no product names it, and nothing else of the registration changes
    assert q(landslide_db, "SELECT count(*) FROM landslide_product WHERE attributes -> 'inputs' ? :p", p=boundary["path"]) == [(0,)]
    assert q(landslide_db, "SELECT count(*) FROM landslide_product") == [(N_PRODUCTS,)] and _verify(landslide_db) == {k: 0 for k in L.VERIFY}
    again = ingest(landslide_db, doc)                                     # and the repeat is still a no-op
    assert again["registered"] is False and q(landslide_db, "SELECT count(*) FROM processing_input WHERE input_path = :p",
                                              p=boundary["path"]) == [(3,)]


def test_coverage_is_recorded_per_layer_county_and_dimension_and_missing_data_is_recorded_as_missing(landslide_db, landslide_run):
    out = ingest(landslide_db, landslide_run["bundle"])
    cov = _current(landslide_db)
    assert len(cov) == len(C.LAYERS) * 3 * 3 == out["coverage_records"]   # 10 layers × 3 counties × 3 dimensions
    assert {r[3] for r in cov} == {"processed_awaiting_qc", "not_acquired", "unavailable"}      # nothing is 'validated'
    produced = [r for r in cov if r[0] in C.PRODUCED_LAYERS]
    assert len(produced) == 5 * 3 * 3 and {r[3] for r in produced} == {"processed_awaiting_qc"}
    by_product = {(p["layer"], p["county_iso"]): p for p in landslide_run["bundle"]["products"]}
    for r in produced:
        text_ = " ".join(r[5])
        assert "validation NOT VERIFIED — DATA-BLOCKED" in text_ and "REGIONAL · PROVISIONAL · UNVALIDATED" in text_
        assert "regional screening at 30 m on a Digital SURFACE Model (not bare earth)" in text_
        assert (r[4] is not None) == (r[2] == "geographic") and r[6] == "{external_reference}"
        if r[2] == "geographic":                                          # the valid fraction of the domain — NoData is counted
            assert r[4] == pytest.approx(by_product[(r[0], r[1])]["stats"]["valid_fraction_of_domain"])
            assert 0 < r[4] <= 1
            if r[0] in (INDEX, RELIEF):                                   # the 11 × 11 window is incomplete at the extent edge:
                assert r[4] < 1                                           # those cells are missing, never rounded up to 1
    state = {(r[0], r[1]): r[3] for r in cov}
    lims = {(r[0], r[1]): " ".join(r[5]) for r in cov}
    assert {state[("landslide_inventory_national", c)] for c in C.COUNTIES} == {"unavailable"}
    assert "DS-LS-004" in lims[("landslide_inventory_national", "KE-31")]
    assert {state[("landslide_inventory_global_coolr", c)] for c in C.COUNTIES} == {"not_acquired"}
    assert {state[("landslide_susceptibility_global_lhasa", c)] for c in C.COUNTIES} == {"not_acquired"}
    assert {state[("landslide_susceptibility_model", c)] for c in C.COUNTIES} == {"unavailable"}
    assert {state[("landslide_rainfall_trigger", c)] for c in C.COUNTIES} == {"unavailable"}
    missing = [r for r in cov if r[3] in ("not_acquired", "unavailable")]
    assert len(missing) == 5 * 3 * 3 and all(r[4] is None and r[6] == "{unavailable}" for r in missing)
    assert all("NOT a statement of low or no landslide susceptibility" in " ".join(r[5]) and "external dependency:" in " ".join(r[5])
               for r in missing)
    assert q(landslide_db, "SELECT count(*) FROM landslide_product WHERE layer NOT IN :l", l=tuple(C.PRODUCED_LAYERS)) == [(0,)]


def test_layer_states_can_be_recorded_without_any_product_and_never_overwrite_a_record(landslide_db, landslide_run):
    eng = landslide_db.worker()
    try:
        assert L.record_unavailable(eng) == {"coverage_records": len(C.LAYERS) * 9}
        cov = _current(landslide_db)
        assert {r[3] for r in cov if r[0] in C.PRODUCED_LAYERS} == {"acquired"}           # inputs acquired, no product
        assert {r[3] for r in cov} == {"acquired", "not_acquired", "unavailable"}
        assert L.record_unavailable(eng) == {"coverage_records": 0}                       # nothing is written twice
    finally:
        eng.dispose()
    # state transition: acquired (no product) → processed_awaiting_qc when a run is registered; history is kept
    ingest(landslide_db, landslide_run["bundle"])
    assert {r[3] for r in _current(landslide_db, INDEX)} == {"processed_awaiting_qc"}
    hist = q(landslide_db, """SELECT c.state::text FROM coverage_record c JOIN admin_unit u USING (admin_unit_uid)
                               WHERE c.layer = 'landslide_screening_index' AND u.code = 'KE-31' AND c.dimension = 'quality'
                               ORDER BY c.evaluated_at, c.recorded_at""")
    assert [r[0] for r in hist] == ["acquired", "processed_awaiting_qc"]
    eng = landslide_db.worker()
    try:
        assert L.record_unavailable(eng) == {"coverage_records": 0}                       # … and a default never replaces it
    finally:
        eng.dispose()
    assert {r[3] for r in _current(landslide_db, INDEX)} == {"processed_awaiting_qc"}
    assert {r[3] for r in _current(landslide_db, "landslide_inventory_national")} == {"unavailable"}


@pytest.mark.parametrize("change, message", [
    (lambda d: product(d)["validation"].update(status="MEASURED", evidence_class="independent_real", auc=0.93), "no MEASURED status"),
    (lambda d: product(d).update(coverage_state="validated_with_limitations"), "supports 'processed_awaiting_qc' only"),
    (lambda d: product(d)["validation"].update(auc=0.93), "a validation score or evidence class is refused"),
    (lambda d: product(d)["validation"].update(approval={"decision_id": "OD-1"}), "cannot carry its own validation evidence"),
    (lambda d: d["validation"].update(status="MEASURED", auc=0.93, gate="PASS"), "bundle claims a validation result"),
    (lambda d: d.update(training={"performed": True}), "no training was performed"),
])
def test_a_resigned_bundle_claiming_validation_is_refused_and_writes_nothing(landslide_db, landslide_run, change, message):
    ingest(landslide_db, landslide_run["bundle"])
    counts = "SELECT (SELECT count(*) FROM landslide_product), (SELECT count(*) FROM coverage_record), " \
             "(SELECT count(*) FROM dataset_generation), (SELECT count(*) FROM provenance), (SELECT count(*) FROM processing_run)"
    before = q(landslide_db, counts)
    with pytest.raises(L.Refused, match=re.escape(message)):
        ingest(landslide_db, changed(landslide_run["bundle"], change))    # signed again: integrity is not authority
    assert q(landslide_db, counts) == before
    assert {r[3] for r in _current(landslide_db) if r[0] in C.PRODUCED_LAYERS} == {"processed_awaiting_qc"}
    assert _verify(landslide_db) == {k: 0 for k in L.VERIFY}


def test_a_validated_row_planted_behind_the_guards_is_found_by_verification(landslide_db, landslide_run):
    """The database refuses such a row (above). If the guard itself were removed — a damaged or tampered database —
    the verification still finds the row, and the API does not believe it (test_twin_api_landslide.py)."""
    ingest(landslide_db, landslide_run["bundle"])
    su = landslide_db.superuser()
    try:
        with su.begin() as c:
            c.execute(text("ALTER TABLE coverage_record DISABLE TRIGGER trg_coverage_record_landslide_validated"))
            c.execute(text("""INSERT INTO coverage_record (layer, admin_unit_uid, dimension, state, origin_basis, evaluated_at, evidence_ref)
                              SELECT 'landslide_screening_index', admin_unit_uid, 'quality', 'validated', '{external_reference}',
                                     now() + interval '1 second', 'by hand' FROM admin_unit WHERE code = 'KE-31'"""))
        with su.connect() as c:
            assert [f for f in schema_check.findings(c, landslide_db.model) if "landslide" in f] or \
                   [f for f in P.audit(c, landslide_db.model) if "landslide" in f]       # the disabled guard is itself reported
    finally:
        su.dispose()
    assert _verify(landslide_db)["landslide_coverage_claiming_a_validated_state"] == 1


def test_a_landslide_bundle_never_creates_geography_and_a_refusal_writes_nothing(twin, landslide_run):
    with pytest.raises(L.Refused, match="the M3 boundaries are not ingested"):
        ingest(twin, landslide_run["bundle"])
    eng = twin.worker()
    try:
        with pytest.raises(L.Refused, match="the M3 boundaries are not ingested"):
            L.record_unavailable(eng)
    finally:
        eng.dispose()
    assert q(twin, """SELECT (SELECT count(*) FROM admin_unit), (SELECT count(*) FROM dataset_generation),
                             (SELECT count(*) FROM landslide_product), (SELECT count(*) FROM coverage_record),
                             (SELECT count(*) FROM provenance)""") == [(0, 0, 0, 0, 0)]


def test_a_database_that_is_not_ready_is_refused(new_twin, landslide_run):
    db = new_twin(target=24)
    with pytest.raises(L.Refused, match="twin database not ready"):
        ingest(db, landslide_run["bundle"])
