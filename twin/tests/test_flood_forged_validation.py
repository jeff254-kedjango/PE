"""M8 closure — a FORGED validation claim never elevates flood coverage (before / after proof of the defect).

The defect (HEAD fa1fc89): four caller-supplied fields — validation status MEASURED, evidence class `independent_real`,
a CSI, and CSI ≥ the hard-coded provisional 0.5 — lifted a product, and the coverage of its layer × county, to
`validated_with_limitations`. Nothing proved them. These two tests use only what a forger has: a re-signed bundle, or
SQL typed into the database. They FAIL on fa1fc89 and pass under the fail-closed rule (twin 0024: a validated state is
derivable only from a verified FORMAL PASS evidence row under two Project-Owner approvals — none exists).

The tests are written against the interfaces of fa1fc89 on purpose, so the same file runs on both trees. The flood run
and the counties are SYNTHETIC; every claimed number here is INVENTED for the forgery."""
from __future__ import annotations

from types import SimpleNamespace

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.twin import flood_contract as C
from PE.twin import ingest_flood as F

from .api_support import Api, keys  # noqa: F401
from .flood_support import changed, flood_run, ingest, ingest_m3_units, q  # noqa: F401

LAYER = "flood_terrain_hand"


def _forge(doc: dict, iso: str, csi: float) -> None:
    """What a forger writes into a bundle before signing it again: the four fields the old rule believed."""
    for p in doc["products"]:
        if p["layer"] == LAYER and p["county_iso"] == iso:
            p["validation"] = {"status": "MEASURED", "evidence_class": "independent_real", "csi": csi,
                               "method": p["validation"]["method"], "evidence_ref": "FORGED: no validation record exists"}
            p["coverage_state"] = "validated_with_limitations"


def _coverage(db, keys, layer=LAYER):
    a = Api(SimpleNamespace(db=db, worker=db.worker), keys, review=False)
    try:
        body = a.get("/v1/flood/coverage", layer=layer).json()
        products = a.get("/v1/flood/products", layer=layer).json()["products"]
        return {c["county"]: c for c in body["coverage"]}, products
    finally:
        a.close()


def _recorded_states(db, iso, layer=LAYER):
    return {r[0] for r in q(db, """SELECT c.state::text FROM v_coverage_current c JOIN admin_unit u USING (admin_unit_uid)
                                    WHERE c.layer = :l AND u.code = :i""", l=layer, i=iso)}


def test_a_forged_bundle_claiming_a_measured_validation_cannot_elevate_coverage(twin, keys, m3_bundle, flood_run):
    ingest_m3_units(twin, m3_bundle)
    ingest(twin, flood_run["bundle"])
    forged = changed(flood_run["bundle"], lambda d: _forge(d, "KE-30", 0.71))
    try:
        ingest(twin, forged)                                              # fa1fc89: accepted, and believed
    except F.Refused:
        pass                                                              # the rule: refused, nothing is written
    assert _recorded_states(twin, "KE-30") == {"processed_awaiting_qc"}   # no coverage record was lifted
    cov, products = _coverage(twin, keys)
    assert cov["KE-30"]["state"] == "processed_awaiting_qc" and cov["KE-30"]["state"] not in C.DISCLOSABLE_STATES
    assert (cov["KE-30"]["value"], cov["KE-30"]["value_status"]) == (None, "withheld")
    assert all(p["coverage_state"] not in C.DISCLOSABLE_STATES for p in products)
    assert all(p["validation"]["status"] == "NOT VERIFIED" and p["validation"]["csi"] is None for p in products)


_FORGED_PRODUCT = """
    WITH g AS (INSERT INTO dataset_generation (source_system, external_generation_id, manifest_sha256, manifest_schema_version,
                                               created_at, producer, origin_summary, manifest)
               VALUES ('flood', 'forged-by-hand', repeat('a', 64), 1, now(), '{}'::jsonb, '{derived,external_reference}', '{}'::jsonb)
               RETURNING generation_uid)
    INSERT INTO flood_product (generation_uid, admin_unit_uid, layer, product_class, storage_area, run_id, rel_path, sha256, bytes,
                               crs, resolution_m, resolution_label, units, nodata, footprint, scenario_id, scenario, scenario_date,
                               return_period, return_period_basis, validation_status, validation_evidence_class,
                               validation_method, validation_evidence_ref, csi, model_id, model_version, limitations, attributes,
                               provenance_uid)
    SELECT g.generation_uid, f.admin_unit_uid, f.layer, f.product_class, f.storage_area, f.run_id, f.rel_path, f.sha256, f.bytes,
           f.crs, f.resolution_m, f.resolution_label, f.units, f.nodata, f.footprint, f.scenario_id, f.scenario, f.scenario_date,
           f.return_period, f.return_period_basis, 'MEASURED', 'independent_real', f.validation_method,
           'FORGED: typed into the database', 0.97, f.model_id, f.model_version, f.limitations, f.attributes, f.provenance_uid
      FROM flood_product f JOIN admin_unit u USING (admin_unit_uid), g
     WHERE f.layer = :l AND u.code = :i
    RETURNING generation_uid::text"""
_FORGED_COVERAGE = """
    INSERT INTO coverage_record (layer, admin_unit_uid, dimension, state, origin_basis, generation_uid, evaluated_at, evidence_ref)
    SELECT :l, u.admin_unit_uid, CAST(d AS coverage_dimension), 'validated_with_limitations', '{external_reference}',
           CAST(:g AS uuid), now(), 'FORGED: typed into the database'
      FROM admin_unit u, unnest(ARRAY['geographic', 'analytical', 'quality']) d WHERE u.code = :i"""


def test_a_manually_inserted_measured_product_and_validated_coverage_are_not_believed(twin, keys, m3_bundle, flood_run):
    ingest_m3_units(twin, m3_bundle)
    ingest(twin, flood_run["bundle"])
    su = twin.superuser()
    try:
        with su.begin() as c:                                             # a MEASURED product nobody measured
            gen = c.execute(text(_FORGED_PRODUCT), {"l": LAYER, "i": "KE-28"}).scalar()
        try:
            with su.begin() as c:                                         # … and the coverage records that go with the claim
                c.execute(text(_FORGED_COVERAGE), {"l": LAYER, "i": "KE-28", "g": gen})
            refused_by_database = False
        except DBAPIError as exc:
            refused_by_database = True                                    # twin 0024: the database refuses the records …
            assert "formal" in str(exc.orig).lower()
            with su.begin() as c:                                         # … so force them in, as a superuser who switches
                c.execute(text("SET LOCAL session_replication_role = replica"))   # the triggers off could
                c.execute(text(_FORGED_COVERAGE), {"l": LAYER, "i": "KE-28", "g": gen})
    finally:
        su.dispose()
    assert _recorded_states(twin, "KE-28") == {"validated_with_limitations"}      # the forged records ARE in the database
    cov, products = _coverage(twin, keys)
    c = cov["KE-28"]
    assert (c["state"], c["state_source"]) == ("inconsistent_validation_record", "coverage_record_refused")
    assert (c["value"], c["value_status"]) == (None, "withheld")
    assert "NOT a statement of low or no flood hazard" in c["value_reason"]
    assert cov["KE-30"]["state"] == "processed_awaiting_qc"
    forged = [p for p in products if p["county"] == "KE-28"]
    assert len(forged) == 2 and all(p["coverage_state"] == "inconsistent_validation_record" for p in forged)
    # the claim is not repeated as a validation: the API states NOT VERIFIED and no score
    assert all(p["validation"]["status"] == "NOT VERIFIED" and p["validation"]["csi"] is None for p in forged)
    assert all(p["file"]["served"] is False and p["value"] is None for p in forged)
    assert isinstance(refused_by_database, bool)                          # fa1fc89: stored without a word; 0024: refused, then forced
