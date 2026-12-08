"""M8 flood screening products in the twin database (twin/ingest_flood.py, twin/flood_contract.py, migration 0023), on
throwaway clusters. The flood bundle is produced by the REAL dev/flood pipeline on SYNTHETIC terrain and rainfall
(flood_support.flood_run); the counties' units come from the synthetic M3 bundle. Synthetic results test the software:
they are not real-data evidence and never validation of a flood product."""
from __future__ import annotations

import copy
import hashlib
import importlib.util
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.ops.db import privileges as P
from PE.twin import flood_contract as C
from PE.twin import ingest_flood as F
from PE.twin import schema_check

from .flood_support import IMERG, TAMSAT, changed, flood_run, ingest, ingest_m3_units, measured, q, sign  # noqa: F401

REPO = Path(__file__).resolve().parents[2]
M3_TABLES = ("admin_unit", "admin_boundary_version", "admin_unit_source_code", "hydro_catchment", "hydro_river",
             "hydro_catchment_river_status", "processing_extent", "raster_asset")


def _verify(db):
    eng = db.api()
    try:
        return F.verify(eng)
    finally:
        eng.dispose()


def _current(db, layer=None):
    rows = q(db, """SELECT c.layer, u.code, c.dimension::text, c.state::text, c.fraction, c.limitations, c.origin_basis::text
                      FROM v_coverage_current c JOIN admin_unit u USING (admin_unit_uid)
                     WHERE c.layer LIKE 'flood\\_%' ORDER BY 1, 2, 3""")
    return [r for r in rows if layer is None or r[0] == layer]


def _digest(db, tables):
    return {t: q(db, f"SELECT count(*), md5(string_agg(md5(x::text), '' ORDER BY md5(x::text))) FROM {t} x")[0] for t in tables}


@pytest.fixture
def flood_db(twin, m3_bundle):
    ingest_m3_units(twin, m3_bundle)
    return twin


# ---- schema ----------------------------------------------------------------------------------------------------------

def test_migration_0023_is_ready_audited_and_registers_the_screening_source(twin):
    with twin.superuser().connect() as c:
        assert schema_check.findings(c, twin.model) == []
        assert P.audit(c, twin.model) == []
        src = c.execute(text("""SELECT origin_class::text, licence_verified, internal_use, distribution_clearance, legal_review,
                                       permitted_use FROM data_source WHERE source_id = 'm8.flood_terrain_screening'""")).one()
        n = c.execute(text("SELECT count(*) FROM flood_product")).scalar()
    # the licensing states are the schema defaults: the migration records no authorisation on the Owner's behalf
    assert src[:5] == ("derived", False, "not_authorized", "pending_legal_review", "pending")
    assert "not a validated hydraulic model" in src[5] and n == 0          # the migration creates no product
    assert "flood_product" in P.TWIN.append_only and schema_check.TABLES_BY_VERSION[23] == ("flood_product",)
    for eng in (twin.api(), twin.worker()):
        try:
            with eng.connect() as c:
                assert schema_check.ready(c, twin.model) == []
        finally:
            eng.dispose()


def test_migration_0023_is_forward_only_and_earlier_migrations_are_untouched():
    mig = REPO / "twin" / "migrations"
    earlier = sorted(p.name for p in mig.glob("00*.sql") if p.name < "0023")
    assert len(earlier) == 22
    for name in earlier:
        committed = subprocess.run(["git", "-C", str(REPO), "show", f"7b1ace5:twin/migrations/{name}"],
                                   capture_output=True, check=True).stdout
        assert hashlib.sha256(committed).hexdigest() == hashlib.sha256((mig / name).read_bytes()).hexdigest(), name
    sql = re.sub(r"--[^\n]*", "", (mig / "0023_m8_flood_screening.sql").read_text())
    sql = re.sub(r"'(?:[^']|'')*'", "''", sql)                             # string literals contain ';' and prose
    statements = [st.strip() for st in sql.split(";") if st.strip()]
    # one reference row, one table, two indexes, one append-only trigger — and nothing else: no statement drops, alters,
    # updates, deletes, grants or re-defines anything of an earlier migration
    assert sorted(" ".join(st.split()[:2]).upper() for st in statements) == ["CREATE INDEX", "CREATE INDEX", "CREATE TABLE",
                                                                             "CREATE TRIGGER", "INSERT INTO"]
    assert all(("flood_product" in st) or st.upper().startswith("INSERT INTO DATA_SOURCE") for st in statements)
    for forbidden in ("SECURITY DEFINER", "CREATE OR REPLACE", "ALTER TABLE", "DROP "):
        assert forbidden not in sql.upper(), forbidden


def test_upgrade_from_22_adds_only_the_flood_register_and_ends_as_a_fresh_install(new_twin, m3_bundle):
    from .identity_support import catalog_lines
    db = new_twin(target=22)
    ingest_m3_units(db, m3_bundle, check_ready=False)                     # an M3 generation recorded BEFORE the upgrade
    su = db.superuser()
    try:
        before_rows = _digest(db, M3_TABLES + ("coverage_record", "provenance", "dataset_generation", "processing_run",
                                               "processing_input", "data_source"))
        before = catalog_lines(su)
        assert db.migrate(23) == [23] and db.migrate(23) == []           # 0023 alone (later migrations: below)
        after = catalog_lines(su)
        assert {x for x in before - after if not x.startswith("acl ")} == set()   # nothing of the catalogue removed or replaced
        added = {x for x in after - before if not x.startswith("acl ")}
        assert added and all("flood_product" in x for x in added), sorted(x for x in added if "flood_product" not in x)[:5]
        after_rows = _digest(db, M3_TABLES + ("coverage_record", "provenance", "dataset_generation", "processing_run",
                                              "processing_input"))
        assert all(after_rows[t] == before_rows[t] for t in after_rows)   # every earlier record as it was
        assert q(db, "SELECT count(*) FROM data_source")[0][0] == before_rows["data_source"][0] + 1
        fresh = new_twin(target=23)
        fsu = fresh.superuser()
        try:
            assert catalog_lines(su) == catalog_lines(fsu)
        finally:
            fsu.dispose()
        with su.connect() as c:
            assert schema_check.findings(c, db.model, expected_version=23) == []
        # … and on to this release (0024 — M8 closure — and what follows): as a fresh install, audited and ready
        assert db.migrate()[0] == 24 and db.migrate() == []
        fresh = new_twin()
        fsu = fresh.superuser()
        try:
            assert catalog_lines(su) == catalog_lines(fsu)
        finally:
            fsu.dispose()
        after_rows = _digest(db, M3_TABLES + ("coverage_record", "provenance", "dataset_generation", "processing_run",
                                              "processing_input"))
        assert all(after_rows[t] == before_rows[t] for t in after_rows)   # still every earlier record as it was
        with su.connect() as c:
            assert P.audit(c, db.model) == [] and schema_check.findings(c, db.model) == []
    finally:
        su.dispose()


INSERT_PRODUCT = """
    INSERT INTO flood_product (generation_uid, admin_unit_uid, layer, product_class, storage_area, run_id, rel_path, sha256, bytes,
                               crs, resolution_m, resolution_label, units, nodata, footprint, scenario_id, scenario, scenario_date,
                               return_period, return_period_basis, validation_status, validation_evidence_class,
                               validation_method, validation_evidence_ref, csi, model_id, model_version, limitations, attributes,
                               provenance_uid)
    SELECT generation_uid, admin_unit_uid, layer, :product_class, storage_area, run_id, :rel_path, sha256, bytes, crs,
           CAST(:resolution_m AS double precision), :resolution_label, units, nodata, footprint, :scenario_id, scenario,
           CASE WHEN CAST(:no_date AS boolean) THEN 'empty'::daterange ELSE scenario_date END, :return_period,
           CAST(:return_period_basis AS text), :validation_status, :validation_evidence_class, validation_method,
           CAST(:validation_evidence_ref AS text), CAST(:csi AS double precision), model_id, model_version,
           CAST(:limitations AS text[]), attributes, provenance_uid
      FROM flood_product ORDER BY rel_path LIMIT 1"""
VALID_ROW = {"product_class": "regional_screening", "rel_path": "x/other.tif", "resolution_m": 30.0, "resolution_label": "regional",
             "scenario_id": "another-scenario", "no_date": False, "return_period": "not established", "return_period_basis": None,
             "validation_status": "NOT VERIFIED", "validation_evidence_class": "none", "validation_evidence_ref": None, "csi": None,
             "limitations": "{a limitation}"}


@pytest.mark.parametrize("change, constraint", [
    ({"product_class": "validated_hydraulic_model"}, "flood_product_product_class_check"),
    ({"product_class": "site_level_depth"}, "flood_product_product_class_check"),
    ({"resolution_label": "local"}, "flood_product_regional_label"),                       # 30 m is regional
    ({"resolution_m": 90.0, "resolution_label": "local"}, "flood_product_regional_label"),
    ({"resolution_m": 10.0, "resolution_label": "site"}, "flood_product_resolution_label_check"),
    ({"scenario_id": ""}, "flood_product_scenario_id_check"),
    ({"no_date": True}, "flood_product_scenario_date_check"),
    ({"return_period": "100 years"}, "flood_product_return_period_basis"),                 # a return period without its basis
    ({"return_period": "rare", "return_period_basis": "a basis"}, "flood_product_return_period_check"),
    ({"return_period_basis": "a basis"}, "flood_product_return_period_basis"),             # a basis for nothing established
    ({"validation_status": "VALIDATED"}, "flood_product_validation_status_check"),
    ({"validation_status": "MEASURED"}, "flood_product_validation_evidence"),              # measured, without score or evidence
    ({"validation_status": "MEASURED", "csi": 0.9, "validation_evidence_class": "none"}, "flood_product_validation_evidence"),
    ({"validation_status": "MEASURED", "csi": 0.9, "validation_evidence_class": "independent_real"}, "flood_product_validation_evidence"),
    ({"validation_status": "MEASURED", "csi": 0.9, "validation_evidence_class": "synthetic_fixture",
      "validation_evidence_ref": "a fixture"}, "flood_product_validation_evidence"),        # a synthetic score is not storable
    ({"csi": 0.9}, "flood_product_validation_evidence"),                                   # a score on a NOT VERIFIED product
    ({"validation_evidence_class": "independent_real"}, "flood_product_validation_evidence"),
    ({"limitations": "{}"}, "flood_product_limitations_check"),
])
def test_the_database_itself_refuses_a_product_that_breaks_the_contract(flood_db, flood_run, change, constraint):
    ingest(flood_db, flood_run["bundle"])
    eng = flood_db.worker()
    try:
        with eng.begin() as c:
            c.execute(text(INSERT_PRODUCT), VALID_ROW)                    # the unchanged row is accepted …
        with pytest.raises(DBAPIError) as exc:
            with eng.begin() as c:
                c.execute(text(INSERT_PRODUCT), {**VALID_ROW, "rel_path": "x/refused.tif", "scenario_id": "refused", **change})
        assert constraint in str(exc.value)                               # … the changed one is not
    finally:
        eng.dispose()


def test_flood_products_are_append_only_and_the_read_credential_cannot_write(flood_db, flood_run):
    ingest(flood_db, flood_run["bundle"])
    worker, api = flood_db.worker(), flood_db.api()
    try:
        for sql in ("UPDATE flood_product SET validation_status = 'MEASURED'", "DELETE FROM flood_product",
                    "UPDATE flood_product SET resolution_label = 'local'", "TRUNCATE flood_product"):
            with pytest.raises(DBAPIError):
                with worker.begin() as c:
                    c.execute(text(sql))
        with api.connect() as c:
            assert c.execute(text("SELECT count(*) FROM flood_product")).scalar() == 15
        for sql in ("DELETE FROM flood_product", "UPDATE flood_product SET csi = 1",
                    "INSERT INTO flood_product SELECT * FROM flood_product"):
            with pytest.raises(DBAPIError) as exc:
                with api.begin() as c:
                    c.execute(text(sql))
            assert "permission denied" in str(exc.value)
    finally:
        worker.dispose()
        api.dispose()
    assert q(flood_db, "SELECT count(*), count(*) FILTER (WHERE validation_status = 'NOT VERIFIED') FROM flood_product") == [(15, 15)]


# ---- the contract (no database) --------------------------------------------------------------------------------------

def test_the_synthetic_run_meets_the_contract_and_dev_flood_agrees_with_the_twin(flood_run):
    doc = flood_run["bundle"]
    assert F.check_bundle(copy.deepcopy(doc), flood_run["run_dir"]) and len(doc["products"]) == 15
    for p in doc["products"]:
        C.check_product(p)
    spec_path = REPO / "dev" / "flood" / "spec.py"
    spec = importlib.util.spec_from_file_location("pe_dev_flood_spec", spec_path)
    S = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(S)
    assert set(S.LAYERS) == set(C.PRODUCED_LAYERS)                        # what dev/flood can produce = what the twin registers
    assert {k: v["units"] for k, v in S.LAYERS.items()} == {k: C.LAYERS[k]["units"] for k in C.PRODUCED_LAYERS}
    assert (S.BUNDLE_FORMAT, S.STORAGE_AREA, S.PRODUCT_CLASS, S.SOURCE_ID, S.REGIONAL_FROM_M, S.RETURN_PERIOD_NOT_ESTABLISHED,
            S.VALIDATION_NOT_VERIFIED) == (C.BUNDLE_FORMAT, C.STORAGE_AREA, C.PRODUCT_CLASS, C.SOURCE_ID, C.REGIONAL_FROM_M,
                                           C.RETURN_PERIOD_NOT_ESTABLISHED, C.NOT_VERIFIED)
    assert {S.RAINFALL_LAYERS[k]: v["source_id"] for k, v in S.RAINFALL.items()} == \
           {k: v["rainfall_source_id"] for k, v in C.LAYERS.items() if v.get("rainfall_source_id")}


def _first(doc, layer="flood_terrain_hand"):
    return next(p for p in doc["products"] if p["layer"] == layer)


REFUSALS = [
    (lambda d: _first(d).update(product_class="validated_hydraulic_model"), "only 'regional_screening' products"),
    (lambda d: _first(d).update(resolution_label="local"), "must be labelled 'regional'"),
    (lambda d: _first(d).update(resolution_m=90.0, resolution_label="local"), "must be labelled 'regional'"),
    (lambda d: _first(d).pop("scenario"), "field 'scenario' is missing"),
    (lambda d: _first(d)["scenario"].update(id=""), "scenario id and description are mandatory"),
    (lambda d: _first(d)["scenario"].pop("description"), "scenario id and description are mandatory"),
    (lambda d: _first(d).update(scenario_date=None), "field 'scenario_date' is missing"),
    (lambda d: _first(d).update(scenario_date=["2020-05-01", "2020-04-01"]), "scenario date must be"),
    (lambda d: _first(d).update(return_period="100 years"), "with the basis that establishes it"),
    (lambda d: _first(d).update(return_period="about ten years", return_period_basis="guess"), "with the basis that establishes it"),
    (lambda d: _first(d).update(return_period=None), "field 'return_period' is missing"),
    (lambda d: _first(d)["validation"].update(status="VALIDATED"), "neither NOT VERIFIED nor MEASURED"),
    (lambda d: _first(d)["validation"].update(csi=0.9), "carries no score"),
    # M8 closure: a bundle cannot declare its own validation — whatever evidence class, score or record reference it names
    (lambda d: measured(d, "flood_terrain_hand", _first(d)["county_iso"], 0.9, "synthetic_fixture"), "a bundle cannot declare its own validation"),
    (lambda d: _first(d)["validation"].update(status="MEASURED", evidence_class="independent_real", csi=0.9), "a bundle cannot declare its own validation"),
    (lambda d: measured(d, "flood_terrain_hand", _first(d)["county_iso"], 0.9), "a bundle cannot declare its own validation"),
    (lambda d: measured(d, "flood_terrain_hand", _first(d)["county_iso"], 0.2), "a bundle cannot declare its own validation"),
    (lambda d: _first(d).update(coverage_state="validated_with_limitations"), "a validated state is never declared by a bundle"),
    (lambda d: _first(d)["validation"].update(method=""), "validation method is mandatory"),
    (lambda d: _first(d)["statements"].update(validated_hydraulic_model=True), "must state that it is not a validated hydraulic model"),
    (lambda d: _first(d)["statements"].update(site_level_depth=True), "not a site-level depth"),
    (lambda d: _first(d)["statements"].pop("authoritative_warning"), "not an authoritative warning"),
    (lambda d: _first(d).update(limitations=[]), "at least one limitation"),
    (lambda d: _first(d).update(coverage_state="validated"), "a validated state is never declared by a bundle"),
    (lambda d: _first(d)["extent"].update(clipped_at_county_boundary=True), "not clipped at the county boundary"),
    (lambda d: _first(d).update(units="mm"), "is not the layer's unit"),
    (lambda d: _first(d).update(nodata=None), "field 'nodata' is missing"),
    (lambda d: _first(d).update(crs="UTM"), "CRS is not an EPSG code"),
    (lambda d: _first(d).update(layer="flood_coastal_inundation"), "not a flood layer this twin registers products for"),
    (lambda d: _first(d).update(county_iso="KE-01"), "not a county of this twin"),
    (lambda d: _first(d).update(storage_area="PE_M3_DERIVED_ROOT"), "storage area or path is not allowed"),
    (lambda d: _first(d).update(sha256="0" * 64), "not among the bundle's hashed files"),
    (lambda d: _first(d).update(run_id="m8f-other"), "run id or model differs"),
    (lambda d: _first(d)["inputs"].append("m3-derived:unknown.tif"), "not among the bundle's hashed inputs"),
    # rainfall providers are never substituted: TAMSAT's layer fed by IMERG or CHIRPS, or a terrain layer naming a provider
    (lambda d: _first(d, TAMSAT)["scenario"].update(rainfall_source_id="rain.gpm_imerg_v07b"), "never substituted"),
    (lambda d: _first(d, TAMSAT)["scenario"].update(rainfall_source_id="m3.chirps_v3_mirror"), "never substituted"),
    (lambda d: _first(d)["scenario"].update(rainfall_source_id="rain.tamsat_v3_1"), "never substituted"),
    (lambda d: d.update(format="pe-flood-bundle/0"), "bundle format"),
    (lambda d: d.pop("products"), "bundle lacks 'products'"),
]


@pytest.mark.parametrize("n", range(len(REFUSALS)))
def test_a_bundle_that_breaks_the_contract_is_refused_whole(flood_run, n):
    change, message = REFUSALS[n]
    with pytest.raises(F.Refused, match=re.escape(message)):
        F.check_bundle(changed(flood_run["bundle"], change))


def test_an_edited_bundle_and_a_changed_file_are_refused(flood_run, tmp_path):
    doc = copy.deepcopy(flood_run["bundle"])
    doc["products"][0]["validation"]["status"] = "MEASURED"               # edited, not signed again
    with pytest.raises(F.Refused, match="does not match its declared SHA-256"):
        F.check_bundle(doc)
    run = tmp_path / "run"
    shutil.copytree(flood_run["run_dir"], run)
    assert F.load_bundle(run / "flood-bundle.json", run)
    tif = run / flood_run["bundle"]["products"][0]["path"]
    tif.write_bytes(tif.read_bytes()[:-1] + b"\x00")
    with pytest.raises(F.Refused, match="missing or not the file the bundle recorded"):
        F.load_bundle(run / "flood-bundle.json", run)


def test_no_declared_validation_lifts_the_state_only_a_verified_formal_pass_of_the_exact_product_does():
    """M8 closure. Before it, MEASURED + independent_real + CSI >= 0.5 — four declared values — gave
    'validated_with_limitations'. Now no declaration does, and the provisional 0.5 decides nothing."""
    p = {"validation": {"status": "NOT VERIFIED", "evidence_class": "none", "csi": None}}
    assert C.coverage_state_for(p) == "processed_awaiting_qc"
    for status, cls, csi in (("MEASURED", "independent_real", 0.5), ("MEASURED", "independent_real", 0.93),
                             ("MEASURED", "independent_real", 1.0), ("MEASURED", "independent_real", 0.49),
                             ("MEASURED", "synthetic_fixture", 1.0), ("NOT VERIFIED", "independent_real", 1.0),
                             ("FORMAL PASS", "independent_real", 1.0)):
        assert C.coverage_state_for({"validation": {"status": status, "evidence_class": cls, "csi": csi}}) == "processed_awaiting_qc"
    assert C.PROVISIONAL_CSI_THRESHOLD == 0.5 and not hasattr(C, "CSI_THRESHOLD")
    # the only way up: an assessment of a formal PASS, verified against registry rows, of exactly this product and run
    prod = {"sha256": "a" * 64, "run_id": "m8f-x", "validation": {"status": "NOT VERIFIED"}}
    proof = {"verified": True, "result_class": "formal", "acceptance": "PASS", "product_sha256": "a" * 64, "run_id": "m8f-x",
             "threshold_approval_uid": "t", "rule_approval_uid": "r"}
    assert C.coverage_state_for(prod, proof) == "validated_with_limitations"          # never plain 'validated'
    for broken in ({"verified": False}, {"verified": "yes"}, {"result_class": "exploratory"}, {"acceptance": "FAIL"},
                   {"acceptance": "NOT VERIFIED"}, {"product_sha256": "b" * 64}, {"run_id": "m8f-y"}, {"threshold_approval_uid": None},
                   {"rule_approval_uid": ""}):
        assert C.coverage_state_for(prod, {**proof, **broken}) == "processed_awaiting_qc", broken
    for not_a_proof in (None, True, "PASS", ["PASS"], {}):
        assert C.coverage_state_for(prod, not_a_proof) == "processed_awaiting_qc"
    assert [C.resolution_label(r) for r in (10, 29.9, 30, 90)] == ["local", "local", "regional", "regional"]


def test_every_layer_without_data_has_a_state_a_reason_and_never_a_value():
    for layer, spec in C.LAYERS.items():
        assert set(spec["default"]) == set(C.COUNTIES)
        for iso in C.COUNTIES:
            d = C.default_state(layer, iso)
            assert d["state"] in ("not_acquired", "unavailable", "acquired") and d["reason"], (layer, iso)
            assert d["state"] not in C.DISCLOSABLE_STATES
            assert C.disclosure(d["state"])["value"] is None and C.disclosure(d["state"])["value_status"] == "withheld"
            assert "NOT a statement of low or no flood hazard" in C.disclosure(d["state"])["value_reason"]
    coastal = C.LAYERS["flood_coastal_inundation"]["default"]
    assert coastal["KE-28"]["state"] == "not_acquired" and "DS-FLD-001" in coastal["KE-28"]["reason"]
    assert "NOT VERIFIED" in coastal["KE-28"]["reason"] and coastal["KE-28"]["external_dependency"]
    assert coastal["KE-30"]["state"] == coastal["KE-31"]["state"] == "unavailable"
    assert "not a statement about other flood hazards" in coastal["KE-30"]["reason"]
    hazard = C.LAYERS["flood_hazard_scenario_depth"]["default"]
    assert (hazard["KE-30"]["state"], hazard["KE-31"]["state"], hazard["KE-28"]["state"]) == ("unavailable", "unavailable", "not_acquired")
    assert "R-02" in hazard["KE-30"]["reason"] and "R-02" in hazard["KE-31"]["reason"]
    assert "not a substitute for urban pluvial" in C.default_state("flood_fluvial_global_jrc", "KE-30")["reason"]
    assert "Earthdata" in C.default_state(IMERG, "KE-30")["external_dependency"]
    assert "Never substituted by TAMSAT or CHIRPS" in C.default_state(IMERG, "KE-30")["reason"]
    assert "2020 only" in C.default_state(TAMSAT, "KE-30")["reason"]
    drains = C.default_state("flood_urban_drainage_network", "KE-28")
    assert drains["state"] == "unavailable" and "is not the absence of drains or watercourses" in drains["reason"]
    assert "partner-dependent" in drains["external_dependency"]
    assert "NOT VERIFIED" in C.default_state("flood_event_observed_extent", "KE-31")["reason"]
    assert C.disclosure(None)["value_status"] == "withheld" and "no_coverage_record" in C.disclosure(None)["value_reason"]
    d = C.disclosure("validated_with_limitations")                        # even then this API hands out no value
    assert d["value"] is None and d["value_status"] == "not_served_by_this_api"


# ---- ingestion -------------------------------------------------------------------------------------------------------

def test_ingestion_registers_products_lineage_and_coverage_and_is_idempotent(flood_db, flood_run):
    doc = flood_run["bundle"]
    m3_before = _digest(flood_db, M3_TABLES)
    m3_cov = q(flood_db, "SELECT count(*), md5(string_agg(md5(x::text), '' ORDER BY md5(x::text))) FROM coverage_record x "
                         "WHERE layer NOT LIKE 'flood\\_%'")
    out = ingest(flood_db, doc)
    assert out["registered"] and out["products"] == 15 and out["run_id"] == doc["run_id"]
    assert _verify(flood_db) == {k: 0 for k in F.VERIFY}
    rows = q(flood_db, """SELECT f.layer, u.code, f.product_class, f.resolution_m, f.resolution_label, f.crs, f.units, f.nodata,
                                 f.scenario_id, lower(f.scenario_date)::text, upper(f.scenario_date)::text, f.return_period,
                                 f.validation_status, f.csi, f.run_id, f.model_id, f.model_version, f.sha256, f.storage_area,
                                 p.origin_class::text, p.source_id, p.review_state, p.run_kind, cardinality(f.limitations)
                            FROM flood_product f JOIN admin_unit u USING (admin_unit_uid) JOIN provenance p USING (provenance_uid)""")
    assert len(rows) == 15 and {r[1] for r in rows} == set(C.COUNTIES)
    by = {(p["layer"], p["county_iso"]): p for p in doc["products"]}
    for r in rows:
        p = by[(r[0], r[1])]
        assert r[2:8] == ("regional_screening", 30.0, "regional", "EPSG:32737", p["units"], -9999.0)
        assert r[8:11] == (p["scenario"]["id"], p["scenario_date"][0], p["scenario_date"][1])        # 100 % scenario + date
        assert r[11:14] == ("not established", "NOT VERIFIED", None)
        assert r[14:19] == (doc["run_id"], doc["model"]["id"], doc["model"]["version"], p["sha256"], "PE_M8_FLOOD_ROOT")
        assert r[19:23] == ("derived", "m8.flood_terrain_screening", "auto_checked", "derivation") and r[23] >= 5
    tamsat = [r for r in rows if r[0] == TAMSAT]
    assert len(tamsat) == 3 and all(r[8] == "tamsat_v3_1-monthly-2020-04" and r[9:11] == ("2020-04-01", "2020-05-01") for r in tamsat)
    assert not [r for r in rows if r[0] == IMERG]
    # lineage: every input with its checksum, every product file hashed, one derivation run per county
    assert q(flood_db, "SELECT count(*) FROM processing_run r JOIN dataset_generation g USING (generation_uid) "
                       "WHERE g.source_system = 'flood' AND r.run_kind = 'derivation' AND r.tool = 'dev/flood'") == [(3,)]
    inputs = q(flood_db, """SELECT i.input_path, i.sha256, i.role FROM processing_input i JOIN processing_run r USING (run_uid)
                              JOIN dataset_generation g USING (generation_uid) WHERE g.source_system = 'flood' AND r.scope = 'flood:KE-30'""")
    recorded = {i["path"]: i["sha256"] for i in doc["inputs"]}
    got = {r[0]: r[1] for r in inputs}
    for path in ("m3-derived:slope/m3_dem_glo30_dsm_nairobi_epsg32737_30m.tif", "m3-derived:slope/m3_slope_dsm_glo30_nairobi_epsg32737_30m.tif",
                 "m3-derived:extents/m3_processing_extents_level12_geodesic2km_v2.geojson",
                 "m3-derived:hydrology/m3_selected_catchments_level12_repaired.geojson",
                 "rainfall:processed/tamsat_v3_1_monthly/tamsat.2020-04.tif"):
        assert got[path] == recorded[path]
    assert sum(1 for r in inputs if r[2] == "screening_product") == 5
    gen = q(flood_db, "SELECT manifest_sha256, origin_summary::text, contains_simulated, manifest ->> 'run_id' FROM dataset_generation "
                      "WHERE source_system = 'flood'")
    assert gen == [(doc["bundle_sha256"], "{derived,external_reference}", False, doc["run_id"])]
    # every earlier M3 record and coverage row is exactly as it was
    assert _digest(flood_db, M3_TABLES) == m3_before
    assert q(flood_db, "SELECT count(*), md5(string_agg(md5(x::text), '' ORDER BY md5(x::text))) FROM coverage_record x "
                       "WHERE layer NOT LIKE 'flood\\_%'") == m3_cov
    n = q(flood_db, "SELECT count(*) FROM coverage_record")[0][0]
    again = ingest(flood_db, doc)
    assert again == {"generation_uid": out["generation_uid"], "registered": False, "status": "already ingested"}
    assert q(flood_db, "SELECT count(*) FROM coverage_record")[0][0] == n and q(flood_db, "SELECT count(*) FROM flood_product") == [(15,)]


def test_coverage_is_recorded_per_layer_county_and_dimension_and_missing_data_is_recorded_as_missing(flood_db, flood_run):
    out = ingest(flood_db, flood_run["bundle"])
    cov = _current(flood_db)
    assert len(cov) == len(C.LAYERS) * 3 * 3 == out["coverage_records"]   # 12 layers × 3 counties × 3 dimensions
    assert {r[3] for r in cov} == {"processed_awaiting_qc", "not_acquired", "unavailable"}      # nothing is 'validated'
    produced = [r for r in cov if r[0] in C.PRODUCED_LAYERS and r[0] != IMERG]
    assert len(produced) == 5 * 3 * 3 and {r[3] for r in produced} == {"processed_awaiting_qc"}
    for r in produced:
        text_ = " ".join(r[5])
        assert "validation NOT VERIFIED" in text_ and "return period: not established" in text_ and "regional screening at 30 m" in text_
        assert (r[4] is not None) == (r[2] == "geographic") and r[6] == "{external_reference}"
    hand = {(r[1], r[2]): r for r in cov if r[0] == "flood_terrain_hand"}
    assert hand[("KE-30", "geographic")][4] == 0.0                         # HAND has no value on the fixture: fraction 0, not "dry"
    state = {(r[0], r[1]): r[3] for r in cov}
    lims = {(r[0], r[1]): " ".join(r[5]) for r in cov}
    assert [state[(IMERG, c)] for c in sorted(C.COUNTIES)] == ["not_acquired"] * 3
    assert "Earthdata" in lims[(IMERG, "KE-28")] and "DS-FLD-010" in lims[(IMERG, "KE-28")]
    assert state[("flood_coastal_inundation", "KE-28")] == "not_acquired"
    assert "licence is NOT VERIFIED" in lims[("flood_coastal_inundation", "KE-28")] and "DS-FLD-001" in lims[("flood_coastal_inundation", "KE-28")]
    assert state[("flood_coastal_inundation", "KE-30")] == state[("flood_coastal_inundation", "KE-31")] == "unavailable"
    assert (state[("flood_hazard_scenario_depth", "KE-30")], state[("flood_hazard_scenario_depth", "KE-31")],
            state[("flood_hazard_scenario_depth", "KE-28")]) == ("unavailable", "unavailable", "not_acquired")
    assert {state[("flood_fluvial_global_jrc", c)] for c in C.COUNTIES} == {"not_acquired"}
    assert {state[("flood_river_discharge_glofas", c)] for c in C.COUNTIES} == {"not_acquired"}
    assert {state[("flood_urban_drainage_network", c)] for c in C.COUNTIES} == {"unavailable"}
    assert {state[("flood_event_observed_extent", c)] for c in C.COUNTIES} == {"not_acquired"}
    missing = [r for r in cov if r[3] in ("not_acquired", "unavailable")]
    assert all(r[4] is None and r[6] == "{unavailable}" for r in missing)  # no fraction, no value, origin 'unavailable'
    assert all("NOT a statement of low or no flood hazard" in " ".join(r[5]) and "external dependency:" in " ".join(r[5]) for r in missing)
    assert q(flood_db, "SELECT count(*) FROM flood_product WHERE layer NOT IN :l", l=tuple(C.PRODUCED_LAYERS)) == [(0,)]


def test_layer_states_can_be_recorded_without_any_product_and_never_overwrite_a_record(flood_db, flood_run):
    eng = flood_db.worker()
    try:
        first = F.record_unavailable(eng)
        assert first == {"coverage_records": len(C.LAYERS) * 9}
        cov = _current(flood_db)
        assert {r[3] for r in cov if r[0] in C.PRODUCED_LAYERS and r[0] != IMERG} == {"acquired"}   # inputs acquired, no product
        assert {r[3] for r in cov} == {"acquired", "not_acquired", "unavailable"}
        assert F.record_unavailable(eng) == {"coverage_records": 0}                       # nothing is written twice
    finally:
        eng.dispose()
    # state transition: acquired (no product) → processed_awaiting_qc when a run is registered; history is kept
    ingest(flood_db, flood_run["bundle"])
    assert {r[3] for r in _current(flood_db, "flood_terrain_hand")} == {"processed_awaiting_qc"}
    hist = q(flood_db, """SELECT c.state::text FROM coverage_record c JOIN admin_unit u USING (admin_unit_uid)
                           WHERE c.layer = 'flood_terrain_hand' AND u.code = 'KE-30' AND c.dimension = 'quality'
                           ORDER BY c.evaluated_at, c.recorded_at""")
    assert [r[0] for r in hist] == ["acquired", "processed_awaiting_qc"]
    assert {r[3] for r in _current(flood_db, "flood_coastal_inundation") if r[1] == "KE-28"} == {"not_acquired"}
    eng = flood_db.worker()
    try:
        assert F.record_unavailable(eng) == {"coverage_records": 0}                       # … and a default never replaces it
    finally:
        eng.dispose()
    assert {r[3] for r in _current(flood_db, "flood_terrain_hand")} == {"processed_awaiting_qc"}


def test_a_declared_measured_validation_is_refused_and_never_reaches_a_validated_state(flood_db, flood_run):
    """M8 closure. Before it this test ingested bundles DECLARING a measured CSI (0.31, then 0.62) and found the second
    one 'validated_with_limitations'. A bundle cannot carry its own validation: each is refused whole, nothing is
    written, and no state moves. (The way to a validated state — a verified formal PASS under the Project Owner's
    registered approvals — is tests/test_flood_formal_validation.py.)"""
    ingest(flood_db, flood_run["bundle"])
    before = (q(flood_db, "SELECT count(*) FROM flood_product"), q(flood_db, "SELECT count(*) FROM coverage_record"),
              q(flood_db, "SELECT count(*) FROM dataset_generation"))
    for csi, cls in ((0.31, "independent_real"), (0.62, "independent_real"), (1.0, "independent_real"), (1.0, "synthetic_fixture")):
        with pytest.raises(F.Refused, match="a bundle cannot declare its own validation"):
            ingest(flood_db, changed(flood_run["bundle"], lambda d: measured(d, "flood_terrain_hand", "KE-30", csi, cls)))
    assert before == (q(flood_db, "SELECT count(*) FROM flood_product"), q(flood_db, "SELECT count(*) FROM coverage_record"),
                      q(flood_db, "SELECT count(*) FROM dataset_generation"))
    assert {r[3] for r in _current(flood_db) if r[0] in C.PRODUCED_LAYERS and r[0] != IMERG} == {"processed_awaiting_qc"}
    assert q(flood_db, "SELECT validation_status, csi, validation_evidence_class, product_class, resolution_label FROM flood_product f "
                       "JOIN admin_unit u USING (admin_unit_uid) WHERE layer = 'flood_terrain_hand' AND u.code = 'KE-30' "
                       "ORDER BY recorded_at") == [("NOT VERIFIED", None, "none", "regional_screening", "regional")]
    assert q(flood_db, "SELECT count(*) FROM flood_validation_evidence") == q(flood_db, "SELECT count(*) FROM flood_validation_approval") == [(0,)]
    assert _verify(flood_db) == {k: 0 for k in F.VERIFY}
    # a 'validated' coverage record no formally proven product stands behind: the database refuses it from every writer …
    by_hand = """INSERT INTO coverage_record (layer, admin_unit_uid, dimension, state, origin_basis, evaluated_at, evidence_ref)
                 SELECT 'flood_terrain_twi', admin_unit_uid, 'quality', 'validated', '{external_reference}', now(), 'by hand'
                   FROM admin_unit WHERE code = 'KE-31'"""
    su = flood_db.superuser()
    try:
        for eng in (flood_db.worker(), flood_db.migration_engine(), su):
            with pytest.raises(DBAPIError, match="twin flood: coverage"):
                with eng.begin() as c:
                    c.execute(text(by_hand))
        assert _verify(flood_db) == {k: 0 for k in F.VERIFY}
        with su.begin() as c:                                             # … and one forced in with the triggers switched off
            c.execute(text("SET LOCAL session_replication_role = replica"))
            c.execute(text(by_hand))
    finally:
        su.dispose()
    found = _verify(flood_db)                                             # is found by the verification
    assert found.pop("flood_coverage_validated_without_formal_proof") == 1 and found == {k: 0 for k in found}
    assert set(F.VERIFY) >= {"flood_coverage_validated_without_formal_proof", "flood_products_declared_measured_without_formal_proof",
                             "flood_validation_evidence_not_verified"}


def test_a_flood_bundle_never_creates_geography_and_a_refusal_writes_nothing(twin, flood_run):
    with pytest.raises(F.Refused, match="the M3 boundaries are not ingested"):
        ingest(twin, flood_run["bundle"])
    eng = twin.worker()
    try:
        with pytest.raises(F.Refused, match="the M3 boundaries are not ingested"):
            F.record_unavailable(eng)
    finally:
        eng.dispose()
    assert q(twin, """SELECT (SELECT count(*) FROM admin_unit), (SELECT count(*) FROM dataset_generation), (SELECT count(*) FROM flood_product),
                             (SELECT count(*) FROM coverage_record), (SELECT count(*) FROM provenance)""") == [(0, 0, 0, 0, 0)]


def test_a_database_that_is_not_ready_is_refused(new_twin, flood_run):
    db = new_twin(target=22)
    with pytest.raises(F.Refused, match="twin database not ready"):
        ingest(db, flood_run["bundle"])
