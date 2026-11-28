"""F. synthetic-data compatibility, G. source identity and provenance retention, H. historical
generation integrity, K. failure handling and source-selection safety — publishing dataset
generations produced by the InSAR system's OWN seeder and join helpers (conftest.insar_fixtures)
through PE.twin.publish_insar into a migrated twin database, as the twin_worker runtime role.

The "measured" generation is a CONTRACT FIXTURE (real join_insar.measured_entry over fake hashed
MintPy inputs; values from the synthetic template). It proves that the satellite-derived path and
the simulated path satisfy the same downstream contract. It is NOT real-data verification.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.twin import publish_insar as PUB

from .conftest import writable_copy


def _pub(twin, data_dir, **kw):
    eng = twin.worker()
    try:
        return PUB.publish(eng, Path(data_dir), **kw)
    finally:
        eng.dispose()


def _q(twin, sql, **kw):
    with twin.superuser().connect() as c:
        return c.execute(text(sql), kw).all()


def _expected_observations(counts: dict) -> int:
    return sum(2 * c["buildings"] for c in counts.values())   # upper bound: velocity + coherence per building


# ---- F/G: the simulated path ------------------------------------------------------------------------

def test_synthetic_generation_publishes_with_its_source_identity(twin, insar_fixtures):
    out = _pub(twin, insar_fixtures["synthetic_dir"], expect_origin="simulated", activate_it=True)
    gen_b = insar_fixtures["generation_b"]
    assert out["generation"] == gen_b and out["registered"]
    assert {a["aoi"] for a in out["aois"]} == {"huruma", "mombasa"}
    # 100 % of the generation's records are explicitly labelled simulated (or derived FROM simulated).
    rows = _q(twin, """SELECT p.layer, p.origin_class::text, p.rests_on_simulation FROM provenance p
                         JOIN dataset_generation g USING (generation_uid) WHERE g.external_generation_id = :g""", g=gen_b)
    assert len(rows) == 2 * 9
    assert all(o in ("simulated", "derived") for _, o, _ in rows)
    assert all(r for _, _, r in rows)                                   # every layer rests on simulation
    obs = _q(twin, """SELECT origin_class::text, rests_on_simulation, count(*) FROM v_observation_evidence
                       WHERE external_generation_id = :g GROUP BY 1, 2""", g=gen_b)
    assert obs and all(o == "simulated" and r for o, r, _ in obs)
    n = sum(c for *_, c in obs)
    assert 0 < n <= _expected_observations(insar_fixtures["counts"][gen_b])
    assert n == sum(a["observations"] for a in out["aois"])
    assert _q(twin, "SELECT contains_simulated FROM dataset_generation WHERE external_generation_id = :g", g=gen_b)[0][0]


def test_simulation_identity_is_recorded_completely(twin, insar_fixtures):
    _pub(twin, insar_fixtures["synthetic_dir"], expect_origin="simulated")
    rows = _q(twin, """SELECT r.scope, s.generator, s.generator_version, s.random_seed, s.scenario, s.crs,
                              s.units, s.parameters, s.missing_metadata
                         FROM simulation_run s JOIN processing_run r USING (run_uid)""")
    assert len(rows) == 2
    for scope, gen, ver, seed, scen, crs, units, params, missing in rows:
        code = scope.split(":")[1]
        assert gen == "scripts.seed_synthetic" and ver == insar_fixtures["generator_version"]
        assert seed == __import__("zlib").crc32(code.encode())
        assert scen in ("informal_settlement_subsidence", "coastal_subsidence") and crs == "EPSG:4326"
        assert units["velocity_mm_yr"] == "mm/yr" and params["n_months"] == 24
        assert missing == []


def test_every_observation_is_traceable_to_its_inputs(twin, insar_fixtures):
    """observation → provenance → processing run → generation → the manifest whose SHA-256 is the
    file's on disk (and for simulated data, the simulation record)."""
    _pub(twin, insar_fixtures["synthetic_dir"], expect_origin="simulated")
    orphans = _q(twin, """
        SELECT count(*) FROM observation o
          JOIN provenance p ON p.provenance_uid = o.provenance_uid AND p.origin_class = o.origin_class
          JOIN dataset_generation g ON g.generation_uid = p.generation_uid
          LEFT JOIN simulation_run s ON s.run_uid = p.run_uid
         WHERE s.run_uid IS NULL""")[0][0]
    assert orphans == 0
    gen_dir = Path(insar_fixtures["synthetic_dir"]) / "generations" / insar_fixtures["generation_b"]
    sha = hashlib.sha256((gen_dir / "manifest.json").read_bytes()).hexdigest()
    stored = _q(twin, "SELECT manifest_sha256, manifest->>'generation_id' FROM dataset_generation")[0]
    assert stored == (sha, insar_fixtures["generation_b"])


def test_unmeasured_buildings_get_no_observation_and_are_counted(twin, insar_fixtures):
    out = _pub(twin, insar_fixtures["synthetic_dir"], expect_origin="simulated")
    for a in out["aois"]:
        assert a["buildings_with_velocity"] <= a["buildings"]
        assert 0 <= a["velocity_observed_fraction"] <= 1
    nulls = _q(twin, "SELECT count(*) FROM observation WHERE value IS NULL OR value = 'NaN'")[0][0]
    assert nulls == 0


# ---- F: the satellite-derived path, same contract ------------------------------------------------------

def test_measured_shape_generation_satisfies_the_same_contract(twin, insar_fixtures):
    out_m = _pub(twin, insar_fixtures["measured_dir"], aois=["huruma"], expect_origin="satellite_derived")
    out_s = _pub(twin, insar_fixtures["synthetic_dir"], aois=["huruma"], expect_origin="simulated")
    assert out_m["aois"][0]["deformation_origin"] == "satellite_derived"
    assert out_s["aois"][0]["deformation_origin"] == "simulated"
    contract = _q(twin, """
        SELECT g.external_generation_id, o.quantity, o.unit, o.uncertainty_kind, GeometryType(o.geom),
               ST_SRID(o.geom), count(*)
          FROM observation o JOIN provenance p USING (provenance_uid) JOIN dataset_generation g USING (generation_uid)
         GROUP BY 1, 2, 3, 4, 5, 6""")
    shape = {}
    for gen, qty, unit, uk, gtype, srid, _n in contract:
        shape.setdefault(gen, set()).add((qty, unit, gtype, srid))
    assert len(shape) == 2
    assert shape[insar_fixtures["generation_m"]] == shape[insar_fixtures["generation_b"]]
    layers = _q(twin, """SELECT g.external_generation_id, array_agg(p.layer ORDER BY p.layer) FROM provenance p
                          JOIN dataset_generation g USING (generation_uid) GROUP BY 1""")
    assert len({tuple(lay) for _, lay in layers}) == 1                    # identical layer set


def test_satellite_lineage_and_missing_metadata_are_explicit(twin, insar_fixtures):
    _pub(twin, insar_fixtures["measured_dir"], aois=["huruma"], expect_origin="satellite_derived")
    gen_dir = Path(insar_fixtures["measured_dir"]) / "generations" / insar_fixtures["generation_m"]
    entry = json.loads((gen_dir / "manifest.json").read_text())["aois"]["huruma"]
    want = {i["path"]: i["sha256"] for i in entry["layers"]["velocity"]["inputs"]}
    want.update({i["path"]: i["sha256"] for i in entry["layers"]["footprints"]["inputs"]})
    got = dict(_q(twin, "SELECT input_path, sha256 FROM processing_input"))
    assert got == want                                                   # every hashed input, nothing else
    prod = _q(twin, "SELECT product_ref, product_type, processing_software, missing_metadata FROM satellite_product")
    assert len(prod) == 1 and prod[0][0] == "huruma_ASCENDING_57" and prod[0][1] == "mintpy_sbas_stack"
    missing = set(prod[0][3])
    # What join_insar does NOT record today is listed, never invented (real-data readiness gap).
    assert {"platform", "polarisation", "acquisition_start", "processing_software_version", "licence",
            "relative_orbit"} <= missing
    prov = _q(twin, """SELECT layer, origin_class::text, basis_origins::text[], rests_on_simulation, lower(observed_range)
                         FROM provenance WHERE scope = 'aoi:huruma'""")
    by = {r[0]: r for r in prov}
    assert by["velocity"][1] == "satellite_derived" and str(by["velocity"][4]) == "2024-06-01"
    assert by["footprints"][1] == "external_reference"
    assert by["horizontal_drift"][1] == "unavailable"                   # single look: never filled in
    assert by["derived_indicators"][1] == "derived" and not by["derived_indicators"][3]
    assert set(by["derived_indicators"][2]) == {"satellite_derived", "external_reference"}
    # The synthetic AOI of the same generation (mombasa) is a legacy entry without a simulation record:
    _pub(twin, insar_fixtures["measured_dir"], aois=["mombasa"], expect_origin="simulated")
    legacy = _q(twin, "SELECT missing_metadata FROM simulation_run")[0][0]
    assert set(legacy) == {"generator_version", "random_seed", "seed_derivation", "scenario", "crs", "units"}


# ---- K: explicit source selection, no fallback ----------------------------------------------------------

def test_expecting_real_data_from_a_simulated_generation_is_refused_without_fallback(twin, insar_fixtures):
    with pytest.raises(PUB.Refused, match="deformation is simulated .* but satellite_derived was expected"):
        _pub(twin, insar_fixtures["synthetic_dir"], expect_origin="satellite_derived")
    assert _q(twin, "SELECT count(*) FROM dataset_generation")[0][0] == 0
    assert _q(twin, "SELECT count(*) FROM observation")[0][0] == 0
    ev = _q(twin, "SELECT action, reason FROM publication_event")
    assert len(ev) == 1 and ev[0][0] == "refused" and "never replaced by simulated data" in ev[0][1]


def test_expecting_simulated_data_from_a_measured_aoi_is_refused(twin, insar_fixtures):
    with pytest.raises(PUB.Refused, match="huruma: deformation is satellite_derived"):
        _pub(twin, insar_fixtures["measured_dir"], expect_origin="simulated")
    assert _q(twin, "SELECT count(*) FROM provenance")[0][0] == 0


def test_forged_real_claim_is_refused_by_the_insar_validator(twin, insar_fixtures, tmp_path):
    """Relabelling synthetic deformation as measured (no hashed lineage), or claiming status 'insar'
    over synthetic layers, is refused before anything is written."""
    for forge, msg in (
            (lambda e: e["layers"]["velocity"].update(classification="measured"), "measured layer velocity has no hashed input lineage|must be measured together"),
            (lambda e: e.update(status="insar"), "contradicts its layers")):
        d = writable_copy(insar_fixtures["synthetic_dir"], tmp_path / f"forge-{len(list(tmp_path.iterdir()))}")
        gen = d / "generations" / insar_fixtures["generation_b"]
        m = json.loads((gen / "manifest.json").read_text())
        forge(m["aois"]["huruma"])
        raw = json.dumps(m).encode()
        (gen / "manifest.json").write_bytes(raw)
        ptr = json.loads((d / "active.json").read_text())
        ptr["manifest_sha256"] = hashlib.sha256(raw).hexdigest()            # a CONSISTENT forgery
        (d / "active.json").write_text(json.dumps(ptr))
        with pytest.raises(PUB.Refused, match=msg):
            _pub(twin, d, expect_origin="satellite_derived")
    assert _q(twin, "SELECT count(*) FROM dataset_generation")[0][0] == 0


def test_tampered_manifest_or_parquet_is_refused(twin, insar_fixtures, tmp_path):
    d = writable_copy(insar_fixtures["synthetic_dir"], tmp_path / "tamper")
    gen = d / "generations" / insar_fixtures["generation_b"]
    m = gen / "manifest.json"
    m.write_bytes(m.read_bytes() + b" ")                                  # pointer pin no longer matches
    with pytest.raises(PUB.Refused, match="does not match the active pointer"):
        _pub(twin, d, expect_origin="simulated")
    d2 = writable_copy(insar_fixtures["synthetic_dir"], tmp_path / "tamper2")
    pq = d2 / "generations" / insar_fixtures["generation_b"] / "parquet" / "buildings" / "aoi=huruma" / "data.parquet"
    pq.write_bytes(pq.read_bytes()[:-8] + b"\0" * 8)
    with pytest.raises(PUB.Refused, match="does not match its manifest SHA-256"):
        _pub(twin, d2, expect_origin="simulated")
    assert _q(twin, "SELECT count(*) FROM observation")[0][0] == 0      # the transaction wrote nothing


def test_unfinished_or_failed_generation_is_refused(twin, insar_fixtures, tmp_path):
    d = writable_copy(insar_fixtures["synthetic_dir"], tmp_path / "unfinished")
    (d / "generations" / insar_fixtures["generation_a"] / ".failed").write_text("x\n")
    with pytest.raises(PUB.Refused, match="is failed"):
        _pub(twin, d, generation=insar_fixtures["generation_a"], expect_origin="simulated")


def test_unready_database_is_refused(cluster, insar_fixtures, new_twin):
    db = new_twin(target=1)                                               # schema behind this release
    with pytest.raises((PUB.Refused, DBAPIError)):
        _pub(db, insar_fixtures["synthetic_dir"], expect_origin="simulated")


# ---- H: history is never overwritten ---------------------------------------------------------------------

def test_switching_generations_keeps_every_generation_and_is_traceable(twin, insar_fixtures):
    a, b = insar_fixtures["generation_a"], insar_fixtures["generation_b"]
    _pub(twin, insar_fixtures["synthetic_dir"], generation=a, expect_origin="simulated", activate_it=True)
    before = _q(twin, """SELECT md5(string_agg(o.source_record_key || ':' || o.value::text, ',' ORDER BY o.source_record_key))
                           FROM observation o JOIN provenance p USING (provenance_uid)
                           JOIN dataset_generation g USING (generation_uid) WHERE g.external_generation_id = :g""", g=a)
    _pub(twin, insar_fixtures["synthetic_dir"], generation=b, expect_origin="simulated", activate_it=True)
    after = _q(twin, """SELECT md5(string_agg(o.source_record_key || ':' || o.value::text, ',' ORDER BY o.source_record_key))
                          FROM observation o JOIN provenance p USING (provenance_uid)
                          JOIN dataset_generation g USING (generation_uid) WHERE g.external_generation_id = :g""", g=a)
    assert before == after                                                # generation A untouched
    gens = {r[0] for r in _q(twin, "SELECT external_generation_id FROM dataset_generation")}
    assert gens == {a, b}
    active = dict(_q(twin, """SELECT a.scope, g.external_generation_id FROM active_publication a
                               JOIN dataset_generation g USING (generation_uid)"""))
    assert active == {"aoi:huruma": b, "aoi:mombasa": b}
    events = [r[0] for r in _q(twin, "SELECT action FROM publication_event ORDER BY at")]
    assert events.count("registered") == 2 and events.count("activated") == 4


def test_republishing_is_idempotent(twin, insar_fixtures):
    first = _pub(twin, insar_fixtures["synthetic_dir"], expect_origin="simulated")
    n = _q(twin, "SELECT count(*) FROM observation")[0][0]
    again = _pub(twin, insar_fixtures["synthetic_dir"], expect_origin="simulated")
    assert not again["registered"] and all(a["status"] == "already published" for a in again["aois"])
    assert _q(twin, "SELECT count(*) FROM observation")[0][0] == n == sum(a["observations"] for a in first["aois"])


def test_a_registered_generation_cannot_be_replaced_by_different_content(twin, insar_fixtures, tmp_path):
    _pub(twin, insar_fixtures["synthetic_dir"], expect_origin="simulated")
    d = writable_copy(insar_fixtures["synthetic_dir"], tmp_path / "rewritten")
    gen = d / "generations" / insar_fixtures["generation_b"]
    m = json.loads((gen / "manifest.json").read_text())
    m["producer"]["note"] = "rewritten after registration"
    raw = json.dumps(m).encode()
    (gen / "manifest.json").write_bytes(raw)
    ptr = json.loads((d / "active.json").read_text())
    ptr["manifest_sha256"] = hashlib.sha256(raw).hexdigest()
    (d / "active.json").write_text(json.dumps(ptr))
    with pytest.raises(PUB.Refused, match="already registered with manifest .* immutable"):
        _pub(twin, d, expect_origin="simulated")


# ---- G/K: the database itself refuses promotion of simulated data -----------------------------------------

def test_database_refuses_to_promote_simulated_records(twin, insar_fixtures):
    _pub(twin, insar_fixtures["synthetic_dir"], expect_origin="simulated")
    w = twin.worker()
    with w.connect() as c:
        sim_prov, sim_run = c.execute(text("SELECT provenance_uid::text, run_uid::text FROM provenance "
                                           "WHERE layer = 'velocity' LIMIT 1")).one()
        gen = c.execute(text("SELECT generation_uid::text FROM dataset_generation")).scalar()
    attempts = [
        # an observation claiming another origin than its provenance
        ("""INSERT INTO observation (provenance_uid, origin_class, source_record_key, subject_ref, quantity, value, unit,
                uncertainty_kind, observed_at, geom, position_accuracy_basis, method)
            VALUES (CAST(:p AS uuid), 'satellite_derived', 'forged', 'x', 'vertical_velocity', 1, 'mm/yr', 'unknown',
                now(), ST_SetSRID(ST_MakePoint(36.8, -1.3), 4326), 'not_assessed', 'forged')""",
         {"p": sim_prov}, "foreign key"),
        # a satellite-derived provenance on a simulation run
        ("""INSERT INTO provenance (generation_uid, scope, layer, origin_class, basis_origins, source_id,
                source_classification, run_uid, run_kind, method, limitations, observed_range)
            VALUES (CAST(:g AS uuid), 'aoi:forged', 'velocity', 'satellite_derived', '{satellite_derived}',
                'insar.sentinel1.hyp3_mintpy', 'measured', CAST(:r AS uuid), 'simulation', 'forged', '{}', '[2024-01-01,2025-01-01]')""",
         {"g": gen, "r": sim_run}, "check constraint"),
        # a simulated basis claimed as validated coverage
        ("""INSERT INTO admin_unit (code, level, name) VALUES ('TEST-C', 'country', 'test');
            INSERT INTO coverage_record (layer, admin_unit_uid, dimension, state, fraction, origin_basis, evaluated_at, evidence_ref)
            SELECT 'insar', admin_unit_uid, 'analytical', 'validated', 1, '{simulated}', now(), 'test'
              FROM admin_unit WHERE code = 'TEST-C'""", {}, "check constraint"),
    ]
    for sql, args, msg in attempts:
        with w.connect() as c, pytest.raises(DBAPIError, match=msg):
            c.execute(text(sql), args)
            c.commit()


def test_satellite_provenance_without_lineage_fails_at_commit(twin):
    from .helpers import simulated_provenance
    with twin.worker().begin() as c:
        simulated_provenance(c, label="lineage")
    with twin.worker().connect() as c:
        gen = c.execute(text("SELECT generation_uid::text FROM dataset_generation")).scalar()
        run = c.execute(text("""INSERT INTO processing_run (generation_uid, scope, run_kind, tool, tool_version, config_id)
                                VALUES (CAST(:g AS uuid), 'aoi:nolineage', 'satellite_processing', 't', 'v', 'c')
                                RETURNING run_uid::text"""), {"g": gen}).scalar()
        c.execute(text("""INSERT INTO provenance (generation_uid, scope, layer, origin_class, basis_origins, source_id,
                              source_classification, run_uid, run_kind, method, limitations, observed_range)
                          VALUES (CAST(:g AS uuid), 'aoi:nolineage', 'velocity', 'satellite_derived', '{satellite_derived}',
                              'insar.sentinel1.hyp3_mintpy', 'measured', CAST(:r AS uuid), 'satellite_processing', 'x', '{}',
                              '[2024-01-01,2025-01-01]')"""), {"g": gen, "r": run})
        with pytest.raises(DBAPIError, match="no hashed input lineage"):
            c.commit()


# ---- field observations: same asset, distinct origins, never conflated ------------------------------------

def _field_provenance(c) -> str:
    gen = c.execute(text("""
        INSERT INTO dataset_generation (source_system, external_generation_id, manifest_sha256, manifest_schema_version,
            created_at, producer, origin_summary, manifest)
        VALUES ('field', 'campaign-test-0001', repeat('1', 64), 1, now(), '{"tool": "test"}', '{field_observation}',
            '{"fixture": "field-contract test"}') RETURNING generation_uid::text""")).scalar()
    run = c.execute(text("""
        INSERT INTO processing_run (generation_uid, scope, run_kind, tool, tool_version, config_id)
        VALUES (CAST(:g AS uuid), 'campaign:test', 'field_collection', 'manual survey', 'n/a', 'n/a')
        RETURNING run_uid::text"""), {"g": gen}).scalar()
    return c.execute(text("""
        INSERT INTO provenance (generation_uid, scope, layer, origin_class, basis_origins, source_id, source_classification,
            run_uid, run_kind, method, limitations, access_class)
        VALUES (CAST(:g AS uuid), 'campaign:test', 'gnss_displacement', 'field_observation', '{field_observation}',
            'field.weespas_personnel', 'field', CAST(:r AS uuid), 'field_collection', 'static GNSS occupation',
            ARRAY['contract-test fixture: not a real survey'], 'professional')
        RETURNING provenance_uid::text"""), {"g": gen, "r": run}).scalar()


def _field_obs(c, prov, asset, key, value, supersedes=None) -> str:
    uid = c.execute(text("""
        INSERT INTO observation (provenance_uid, origin_class, source_record_key, subject_ref, asset_uid, quantity, value,
            unit, uncertainty, uncertainty_kind, observed_at, geom, position_accuracy_m, position_accuracy_basis, method,
            supersedes_observation_uid)
        VALUES (CAST(:p AS uuid), 'field_observation', :k, 'field:test:station:1', :a, 'vertical_displacement', :v, 'mm', 2.5,
            '1sigma', '2026-03-01T09:00:00Z', ST_SetSRID(ST_MakePoint(36.874, -1.251), 4326), 0.02, 'gnss_rtk_fix',
            'static GNSS, 2 h occupation', CAST(:s AS uuid)) RETURNING observation_uid::text"""),
        {"p": prov, "k": key, "a": asset, "v": value, "s": supersedes}).scalar()
    c.execute(text("""
        INSERT INTO field_observation_detail (observation_uid, observer_subject, observer_role, credential_ref, equipment,
            equipment_serial, calibration_ref, calibration_date, measurement_method, evidence, missing_metadata)
        VALUES (CAST(:o AS uuid), 'sub-test-0001', 'professional', NULL, 'GNSS receiver (test)', NULL, 'cal-test-1',
            '2026-01-15', 'static occupation, post-processed', '[{"sha256": "%s", "media_type": "text/plain"}]',
            '{credential_ref,equipment_serial}')""" % ("0" * 64)), {"o": uid})
    return uid


def test_field_and_satellite_observations_of_one_asset_stay_distinct(twin, insar_fixtures):
    _pub(twin, insar_fixtures["measured_dir"], aois=["huruma"], expect_origin="satellite_derived")
    with twin.worker().begin() as c:
        # A SIMULATED asset: since twin 0007 a building identity that is not simulated exists only through an
        # admission decision (twin/tests/test_identity_admission.py); what this test is about — observations of
        # different origins on ONE asset — does not depend on the asset's own origin class.
        asset = c.execute(text("INSERT INTO asset (wsp_id, kind, origin_class) VALUES "
                               "('wsp:building:01J9Z7E57F1E7D000000000000', 'building', 'simulated') "
                               "RETURNING asset_uid")).scalar()
        sat = c.execute(text("SELECT provenance_uid::text FROM provenance WHERE layer = 'velocity' AND scope = 'aoi:huruma'")).scalar()
        c.execute(text("""INSERT INTO observation (provenance_uid, origin_class, source_record_key, subject_ref, asset_uid,
                              quantity, value, unit, uncertainty, uncertainty_kind, observed_range, geom,
                              position_accuracy_basis, method)
                          VALUES (CAST(:p AS uuid), 'satellite_derived', 'asset-link-test', 'insar:huruma:building:1', :a,
                              'vertical_velocity', -4.2, 'mm/yr', 1.1, '1sigma', '[2024-06-01,2026-05-01]',
                              ST_SetSRID(ST_MakePoint(36.874, -1.251), 4326), 'not_assessed', 'contract fixture')"""),
                  {"p": sat, "a": asset})
        prov = _field_provenance(c)
        first = _field_obs(c, prov, asset, "station-1:2026-03-01", -3.0)
        c.execute(text("INSERT INTO observation_review (observation_uid, state, decided_by, reason) "
                       "VALUES (CAST(:o AS uuid), 'submitted', 'sub-test-0001', 'recorded in the field')"), {"o": first})
        _field_obs(c, prov, asset, "station-1:2026-03-01:corrected", -3.4, supersedes=first)   # a correction
    rows = _q(twin, """SELECT origin_class::text, quantity, unit, value, method, is_current, rests_on_simulation
                         FROM v_observation_evidence WHERE asset_uid = (SELECT asset_uid FROM asset LIMIT 1)""")
    assert sorted((r[0], r[1], r[3], r[5]) for r in rows) == [
        ("field_observation", "vertical_displacement", -3.4, True),      # the correction is current
        ("field_observation", "vertical_displacement", -3.0, False),     # the original is kept, superseded
        ("satellite_derived", "vertical_velocity", -4.2, True)]          # untouched by either
    assert all(not r[6] for r in rows)
    # Being collected in person does not make a field value authoritative: its review state is explicit.
    assert _q(twin, "SELECT state FROM observation_review")[0][0] == "submitted"
    detail = _q(twin, "SELECT missing_metadata, calibration_ref FROM field_observation_detail")
    assert all(set(m) == {"credential_ref", "equipment_serial"} and cal == "cal-test-1" for m, cal in detail)


def test_field_contract_violations_are_refused(twin, insar_fixtures):
    _pub(twin, insar_fixtures["measured_dir"], aois=["huruma"], expect_origin="satellite_derived")
    w = twin.worker()
    with w.begin() as c:
        prov = _field_provenance(c)
    sat_obs = _q(twin, "SELECT observation_uid::text FROM observation WHERE origin_class = 'satellite_derived' LIMIT 1")[0][0]
    # 1. a field observation without its detail (observer, method, equipment) fails at commit
    with w.connect() as c:
        c.execute(text("""INSERT INTO observation (provenance_uid, origin_class, source_record_key, subject_ref, quantity, value,
                              unit, uncertainty_kind, observed_at, geom, position_accuracy_basis, method)
                          VALUES (CAST(:p AS uuid), 'field_observation', 'no-detail', 'x', 'crack_width', 0.3, 'mm', 'unknown',
                              now(), ST_SetSRID(ST_MakePoint(36.8, -1.3), 4326), 'not_assessed', 'gauge')"""), {"p": prov})
        with pytest.raises(DBAPIError, match="has no field_observation_detail"):
            c.commit()
    # 2. a field value can never supersede (overwrite) a satellite value
    with w.connect() as c, pytest.raises(DBAPIError, match="foreign key"):
        _field_obs(c, prov, None, "overwrite-attempt", 0.0, supersedes=sat_obs)
        c.commit()
    # 3. field detail cannot be attached to a satellite observation
    with w.connect() as c, pytest.raises(DBAPIError, match="foreign key|check constraint"):
        c.execute(text("""INSERT INTO field_observation_detail (observation_uid, observer_subject, observer_role,
                              measurement_method, missing_metadata)
                          VALUES (CAST(:o AS uuid), 's', 'professional', 'm',
                              '{credential_ref,equipment,equipment_serial,calibration_ref,calibration_date}')"""),
                  {"o": sat_obs})
        c.commit()
    # 4. undeclared missing metadata is refused (a NULL must be listed)
    with w.connect() as c:
        uid = c.execute(text("""INSERT INTO observation (provenance_uid, origin_class, source_record_key, subject_ref, quantity,
                                    value, unit, uncertainty_kind, observed_at, geom, position_accuracy_basis, method)
                                VALUES (CAST(:p AS uuid), 'field_observation', 'undeclared', 'x', 'crack_width', 0.3, 'mm',
                                    'unknown', now(), ST_SetSRID(ST_MakePoint(36.8, -1.3), 4326), 'not_assessed', 'gauge')
                                RETURNING observation_uid::text"""), {"p": prov}).scalar()
        with pytest.raises(DBAPIError, match="check constraint"):
            c.execute(text("""INSERT INTO field_observation_detail (observation_uid, observer_subject, observer_role,
                                  measurement_method, missing_metadata)
                              VALUES (CAST(:o AS uuid), 's', 'professional', 'm', '{}')"""), {"o": uid})
    # The satellite value is unchanged by every attempt.
    assert _q(twin, "SELECT count(*) FROM observation WHERE origin_class = 'satellite_derived'")[0][0] > 0
