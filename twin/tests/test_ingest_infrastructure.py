"""Ingestion of infrastructure datasets (twin/ingest_infrastructure.py, migration 0026) and the quality report
(twin/infrastructure_quality.py), on throwaway clusters. Every record is SYNTHETIC (infrastructure_support): invented
geometry in invented county squares. What passes here is the software — not the accuracy, completeness or quality of
any real infrastructure dataset; none exists in this project."""
from __future__ import annotations

import copy
import datetime as dt
import json

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.twin import infrastructure_contract as C
from PE.twin import infrastructure_quality as QUALITY
from PE.twin import ingest_infrastructure as I
from PE.twin.identity import keys as K

from .infrastructure_support import changed, county_squares, ingest, q, synthetic_bundle

PER_CELL = 12
N = PER_CELL * 5 * 3                      # 180 synthetic records
N_C4 = (PER_CELL + 4) * 3                 # every utility + the facilities declared C4 (i % 3 == 0), per county


@pytest.fixture(scope="module")
def bundle():
    return synthetic_bundle(per_cell=PER_CELL)


@pytest.fixture
def infra_db(twin, bundle):
    county_squares(twin)
    twin.report = ingest(twin, bundle)
    return twin


def _refused(db, doc, fragment: str):
    with pytest.raises(I.Refused) as exc:
        ingest(db, doc)
    assert fragment in str(exc.value), str(exc.value)


def _counts(db) -> tuple:
    return tuple(q(db, """SELECT (SELECT count(*) FROM asset), (SELECT count(*) FROM asset_geometry_version),
                                 (SELECT count(*) FROM asset_xref), (SELECT count(*) FROM infrastructure_asset),
                                 (SELECT count(*) FROM infrastructure_dataset), (SELECT count(*) FROM dataset_generation),
                                 (SELECT count(*) FROM provenance), (SELECT count(*) FROM coverage_record)""")[0])


def test_a_synthetic_dataset_is_ingested_with_identity_lineage_geometry_and_a_class_on_every_asset(infra_db):
    r = infra_db.report
    assert r["registered"] and r["synthetic"] and r["assets"] == N and r["by_sensitivity_class"] == {"C0": N - N_C4, "C4": N_C4}
    assert r["coverage_records"] == 0 and "no coverage record" in r["coverage_note"]
    eng = infra_db.worker()
    try:
        assert not any(I.verify(eng).values()), I.verify(eng)
    finally:
        eng.dispose()
    rows = q(infra_db, """
        SELECT a.wsp_id, a.kind, a.origin_class::text, a.status, i.family, i.asset_kind, i.sensitivity_class, i.is_synthetic,
               ST_SRID(v.geom), ST_IsValid(v.geom), GeometryType(v.geom), i.geometry_type, v.version, x.external_id,
               x.source_id, i.source_record_id, p.rests_on_simulation, p.source_id, p.origin_class::text, l.wsp_id IS NOT NULL
          FROM infrastructure_asset i JOIN asset a USING (asset_uid)
          JOIN asset_geometry_version v ON v.asset_uid = i.asset_uid AND v.superseded_at IS NULL
          JOIN asset_xref x ON x.asset_uid = i.asset_uid JOIN provenance p ON p.provenance_uid = i.provenance_uid
          LEFT JOIN wsp_identity_ledger l ON l.wsp_id = a.wsp_id""")
    assert len(rows) == N and len({r[0] for r in rows}) == N                         # one permanent identity per record
    for r in rows:
        assert K.is_canonical_wsp_id(r[0]) and r[0].split(":")[1] == r[1] == r[5] == C.FAMILIES[r[4]]["kind"]
        assert r[2] == "simulated" and r[3] == "active" and r[7] is True              # a synthetic asset is a simulated asset
        assert r[6] in ("C0", "C4") and (r[4] != "utility" or r[6] == "C4")
        assert r[8] == 4326 and r[9] is True and r[10] == r[11] and r[12] == 1
        assert r[13] == r[15] and r[14] == "m10.synthetic_fixture" == r[17]
        assert r[16] is True and r[18] == "simulated" and r[19] is True               # lineage rests on simulation; on the ledger
    ds = q(infra_db, """SELECT d.is_synthetic, d.labels, d.licence_state, d.source_id, d.crs_declared, d.record_count,
                               d.c4_public_disclosure, g.contains_simulated, g.source_system, d.contract_version, d.source_date::text
                          FROM infrastructure_dataset d JOIN dataset_generation g USING (generation_uid)""")
    assert ds == [(True, ["SYNTHETIC", "TEST FIXTURE"], "synthetic_no_licence", "m10.synthetic_fixture", "EPSG:4326", N,
                   "withheld", True, "infrastructure", C.CONTRACT_VERSION, "2026-06-30")]
    # a synthetic dataset is never coverage: every family stays "not acquired"; nothing public was generalised
    assert q(infra_db, "SELECT count(*) FROM coverage_record WHERE layer LIKE 'infrastructure\\_%'") == [(0,)]
    assert q(infra_db, "SELECT count(*) FROM infrastructure_public_generalised") == [(0,)]
    assert q(infra_db, "SELECT count(*) FROM simulation_run s JOIN processing_run r USING (run_uid) "
                       "WHERE r.tool = 'PE.twin.ingest_infrastructure'") == [(1,)]


def test_ingesting_the_same_bundle_again_changes_nothing(infra_db, bundle):
    before = _counts(infra_db)
    again = ingest(infra_db, copy.deepcopy(bundle))
    assert again == {"generation_uid": infra_db.report["generation_uid"], "registered": False, "status": "already ingested"}
    assert _counts(infra_db) == before


def test_a_new_source_version_is_an_observation_of_the_same_identity_never_a_second_one(infra_db, bundle):
    """0027: a new version of the same source names the same source record ids — each becomes an observation of the
    EXISTING identity (exact source-id match); no wsp_id is minted; re-ingesting it is a no-op; another bundle that claims
    the same version is refused."""
    before = _counts(infra_db)
    v2 = changed(bundle, lambda d: d["dataset"].update(source_version="synthetic-2"))
    rep = ingest(infra_db, v2)
    assert rep["assets"] == 0 and rep["observations"] == N
    assert rep["reconciliation"] == {"new_identity": 0, "same_source_record": N, "declared_cross_reference": 0, "unmerged_review": 0}
    after = _counts(infra_db)
    assert after[0] == before[0] and after[1] == before[1] and after[2] == before[2] and after[3] == before[3]   # no new identity
    assert after[4] == before[4] + 1                                                                         # one more dataset
    assert ingest(infra_db, copy.deepcopy(v2))["status"] == "already ingested"
    _refused(infra_db, changed(v2, lambda d: d["records"].pop()), "is already ingested from another bundle")
    assert q(infra_db, """SELECT count(*) FROM (SELECT d.source_id, i.source_record_id FROM infrastructure_asset i
                            JOIN infrastructure_dataset d USING (dataset_uid) GROUP BY 1, 2 HAVING count(*) > 1) x""") == [(0,)]
    # every version of every record is kept as an observation, with its checksum and lineage
    assert q(infra_db, "SELECT count(*), count(DISTINCT source_version), count(DISTINCT record_sha256) FROM infrastructure_observation") == [(2 * N, 2, N)]
    # the database itself refuses a second identity for the same source record (without the ingestion code)
    w = infra_db.worker()
    try:
        with pytest.raises(DBAPIError) as exc:
            with w.begin() as c:
                c.execute(text("""INSERT INTO asset (wsp_id, kind, origin_class) VALUES (twin_mint_wsp_id('road_segment'), 'road_segment', 'simulated')"""))
                c.execute(text("""INSERT INTO asset_geometry_version (asset_uid, version, geom, provenance_uid)
                                  SELECT a.asset_uid, 1, ST_GeomFromText('LINESTRING(36.80 -1.30, 36.81 -1.29)', 4326), i.provenance_uid
                                    FROM asset a, infrastructure_asset i WHERE a.asset_uid NOT IN (SELECT asset_uid FROM infrastructure_asset)
                                     AND a.kind = 'road_segment' AND i.family = 'road' LIMIT 1"""))
                c.execute(text("""INSERT INTO infrastructure_asset (asset_uid, dataset_uid, admin_unit_uid, family, asset_kind, asset_type,
                                      sensitivity_class, sensitivity_basis, asset_class, owner_operator, source_date, missing_metadata,
                                      source_record_id, geometry_type, is_synthetic, provenance_uid)
                                  SELECT a.asset_uid, i.dataset_uid, i.admin_unit_uid, 'road', 'road_segment', 'road_segment', 'C0', 'by hand',
                                         i.asset_class, i.owner_operator, i.source_date, i.missing_metadata, i.source_record_id, 'x', true,
                                         i.provenance_uid
                                    FROM asset a, infrastructure_asset i WHERE a.asset_uid NOT IN (SELECT asset_uid FROM infrastructure_asset)
                                     AND a.kind = 'road_segment' AND i.family = 'road' LIMIT 1"""))
        assert exc.value.orig.pgcode == "23505" and "already has an identity" in str(exc.value.orig)
    finally:
        w.dispose()


def test_a_refused_bundle_writes_nothing(twin, bundle):
    county_squares(twin)
    before = _counts(twin)
    road = lambda d: next(r for r in d["records"] if r["family"] == "road")           # noqa: E731
    dam = lambda d: next(r for r in d["records"] if r["family"] == "dam_reservoir")   # noqa: E731
    bowtie = {"type": "Polygon", "coordinates": [[[36.8, -1.3], [36.81, -1.29], [36.81, -1.3], [36.8, -1.29], [36.8, -1.3]]]}
    cases = [
        (lambda d: road(d).pop("sensitivity_class"), "sensitivity_class is mandatory"),
        (lambda d: road(d).pop("source_record_id"), "no source lineage"),
        (lambda d: d["dataset"].pop("licence_state"), "field 'licence_state' is missing"),
        (lambda d: d["dataset"].update(crs="EPSG:3857"), "never stored on an unknown CRS"),
        # lat/lon swapped: every number is a legal EPSG:4326 coordinate — PostGIS finds it outside its county
        (lambda d: road(d)["geometry"].update(coordinates=[[c[1], c[0]] for c in road(d)["geometry"]["coordinates"]]),
         "does not touch the county it is reported under"),
        (lambda d: dam(d).update(geometry=bowtie), "invalid geometry"),
        (lambda d: road(d).update(county_iso="KE-28"), "does not touch the county it is reported under"),
    ]
    for change, fragment in cases:
        _refused(twin, changed(bundle, change), fragment)
        assert _counts(twin) == before, fragment


def test_a_bundle_never_creates_geography(twin, bundle):
    _refused(twin, bundle, "no administrative unit for ['KE-28', 'KE-30', 'KE-31']")
    assert _counts(twin)[0] == 0


def test_geometry_in_a_declared_projected_crs_is_transformed_to_storage_crs(twin):
    """The same synthetic records declared in EPSG:32737 (ADR-0002 planar CRS): PostGIS transforms them; what is stored
    is EPSG:4326 and agrees with the original positions to well under a millimetre."""
    county_squares(twin)
    src = synthetic_bundle(per_cell=2, counties=("KE-30",), families=("road", "facility"))

    def project(doc):
        with twin.superuser().connect() as c:
            for r in doc["records"]:
                r["geometry"] = json.loads(c.execute(text(
                    "SELECT ST_AsGeoJSON(ST_Transform(ST_SetSRID(ST_GeomFromGeoJSON(:g), 4326), 32737), 6, 0)"),   # 0: no crs member
                    {"g": json.dumps(r["geometry"])}).scalar())
        doc["dataset"]["crs"] = "EPSG:32737"
    projected = changed(src, project)
    assert projected["records"][0]["geometry"]["coordinates"][0][0] > 100000          # metres, not degrees
    assert ingest(twin, projected)["assets"] == 4
    original = {r["source_record_id"]: json.dumps(r["geometry"]) for r in src["records"]}
    for rid, srid, geom in q(twin, """SELECT i.source_record_id, ST_SRID(v.geom), ST_AsText(v.geom) FROM infrastructure_asset i
                                        JOIN asset_geometry_version v USING (asset_uid)"""):
        off = q(twin, "SELECT ST_HausdorffDistance(ST_GeomFromText(:a, 4326)::geography::geometry, "
                      "ST_SetSRID(ST_GeomFromGeoJSON(:b), 4326))", a=geom, b=original[rid])[0][0]
        assert srid == 4326 and off < 1e-8, (rid, off)
    assert q(twin, "SELECT crs_declared FROM infrastructure_dataset") == [("EPSG:32737",)]
    # a declared CRS the coordinates do not fit is caught by the county check, not stored on a guess
    def mislabel(d):
        d["dataset"].update(crs="EPSG:21037", source_version="synthetic-arc1960")
        for r in d["records"]:
            r["source_record_id"] += "-ARC"
    wrong = changed(src, mislabel)
    _refused(twin, wrong, "geometry")


def test_no_real_source_is_ingested_by_the_contract_or_by_the_database(twin, bundle, monkeypatch):
    """Two locks. (1) The contract: no catalogue source permits ingestion. (2) The database: a source a bundle names
    must be registered by a migration, and a real one needs a verified licence and the Owner's authorisation."""
    county_squares(twin)

    def as_real(source_id, ref="DS-INF-001"):
        def change(d):
            d["dataset"].update(source_id=source_id, catalogue_ref=ref, synthetic=False, labels=["claimed official"],
                                licence_state="verified_permits_ingestion", licence="claimed CC BY 4.0")
            d["dataset"].pop("generator")
        return changed(bundle, change)
    _refused(twin, as_real("infra.krb_roads"), "DS-INF-001 (")                         # lock 1
    # lock 2, with lock 1 removed on purpose (a future contract that permits a source): the database still decides
    monkeypatch.setitem(C.CATALOGUE["DS-INF-001"], "ingestion_permitted", True)
    _refused(twin, as_real("infra.krb_roads"), "is not a registered data source of this twin")
    eng = twin.migration_engine()                         # TEST FIXTURE: a source row with an UNVERIFIED licence
    try:
        with eng.begin() as c:
            c.execute(text("INSERT INTO data_source (source_id, name, origin_class, provider, catalogue_ref, licence, "
                           "licence_verified, permitted_use, notes) VALUES ('infra.test_unverified', 'TEST FIXTURE source row', "
                           "'external_reference', 'TEST', 'DS-INF-001', 'NOT VERIFIED', false, 'NOT VERIFIED', 'TEST FIXTURE')"))
    finally:
        eng.dispose()
    _refused(twin, as_real("infra.test_unverified"), "may not be ingested: licence verified False")
    w = twin.worker()
    try:                                                  # the database's own refusal, without the ingestion code
        with pytest.raises(DBAPIError) as exc:
            with w.begin() as c:
                gen = c.execute(text("""INSERT INTO dataset_generation (source_system, external_generation_id, manifest_sha256,
                                            manifest_schema_version, created_at, producer, origin_summary, manifest)
                                        VALUES ('infrastructure', 'by-hand', repeat('a', 64), 1, now(), '{}', '{external_reference}', '{}')
                                        RETURNING generation_uid""")).scalar()
                c.execute(text("""INSERT INTO infrastructure_dataset (generation_uid, source_id, catalogue_ref, contract_version,
                                      source_version, source_date, licence, licence_state, is_synthetic, labels, crs_declared,
                                      bundle_sha256, record_count, evidence_kind)
                                  VALUES (:g, 'infra.test_unverified', 'DS-INF-001', 'pe-infrastructure-contract/1', 'v', '2017-01-01',
                                          'claimed', 'verified_permits_ingestion', false, '{official}', 'EPSG:4326', repeat('a', 64), 1,
                                          'authoritative_register')"""),
                          {"g": gen})
        assert exc.value.orig.pgcode == "42501" and "may not be ingested" in str(exc.value.orig)
        # a synthetic dataset cannot be stored as real, nor a real one as synthetic
        for values, name in ((("m10.synthetic_fixture", False, "{official}", "verified_permits_ingestion"), "never recorded as real"),
                             (("infra.test_unverified", True, "{SYNTHETIC}", "synthetic_no_licence"), "never recorded as real"),
                             (("m10.synthetic_fixture", True, "{official}", "synthetic_no_licence"), "synthetic_label")):
            with pytest.raises(DBAPIError) as exc:
                with w.begin() as c:
                    gen = c.execute(text("""INSERT INTO dataset_generation (source_system, external_generation_id, manifest_sha256,
                                                manifest_schema_version, created_at, producer, origin_summary, manifest)
                                            VALUES ('infrastructure', 'by-hand', repeat('a', 64), 1, now(), '{}', '{simulated}', '{}')
                                            RETURNING generation_uid""")).scalar()
                    c.execute(text("""INSERT INTO infrastructure_dataset (generation_uid, source_id, catalogue_ref, contract_version,
                                          source_version, source_date, licence, licence_state, is_synthetic, labels, crs_declared,
                                          bundle_sha256, record_count, evidence_kind)
                                      VALUES (:g, :s, 'NOT APPLICABLE', 'pe-infrastructure-contract/1', 'v', '2026-01-01', 'x', :ls,
                                              :syn, CAST(:lab AS text[]), 'EPSG:4326', repeat('a', 64), 1, 'authoritative_register')"""),
                              {"g": gen, "s": values[0], "syn": values[1], "lab": values[2], "ls": values[3]})
            assert name in str(exc.value.orig), (values, str(exc.value.orig))
    finally:
        w.dispose()
    assert q(twin, "SELECT count(*) FROM infrastructure_dataset") == [(0,)]
    # the three SIMULATED sources of 0026 / 0027 and the test's own unverified row — no real source
    assert q(twin, "SELECT count(*) FROM data_source WHERE source_id LIKE 'm10.%' OR catalogue_ref LIKE 'DS-INF%'") == [(4,)]


# ---- quality and completeness -------------------------------------------------------------------------------------------

def test_the_quality_report_measures_synthetic_records_and_claims_nothing_about_real_ones(infra_db):
    w = infra_db.worker()
    try:
        with w.connect() as c:
            rep = QUALITY.report(c, today=dt.date(2026, 12, 15))
    finally:
        w.dispose()
    s = rep["summary"]
    assert s["real_records"] == 0 and s["synthetic_records"] == N
    assert s["attribute_completeness"] == "NOT RUN" and s["sensitivity_assignment"] == "NOT RUN"     # no real record exists
    assert s["positional_accuracy"] == "NOT VERIFIED" and "no independent reference sample" in s["positional_accuracy_reason"]
    assert s["freshness"] == "NOT VERIFIED" and "no freshness SLA" in s["freshness_reason"]
    assert s["unclassified_infrastructure_assets"] == {"total": 0, "by_kind": {}}
    cells = {(c["family"], c["county"]): c for c in rep["cells"]}
    assert len(rep["cells"]) == 15 and {c["evidence"] for c in rep["cells"]} == {"synthetic_fixture"}
    road = cells[("road", "KE-30")]
    assert road["assets"] == PER_CELL
    comp = road["attribute_completeness"]
    assert comp["per_attribute"] == {"asset_class": 1.0, "owner_operator": pytest.approx(11 / 12, abs=1e-6), "source_date": 1.0}
    assert comp["target"] == 0.95 and comp["meets_provisional_target"] is False and comp["below_target"] == ["owner_operator"]
    assert comp["status"] == "NOT VERIFIED" and "synthetic fixture" in comp["reason"]             # a number, not a verdict
    sens = road["sensitivity_assignment"]
    assert sens["fraction"] == 1.0 and sens["unclassified"] == 0 and sens["by_class"] == {"C0": PER_CELL, "C4": 0}
    assert sens["status"] == "NOT VERIFIED" and sens["software_check"] == "pass"
    assert cells[("utility", "KE-28")]["sensitivity_assignment"]["by_class"] == {"C0": 0, "C4": PER_CELL}
    assert cells[("facility", "KE-31")]["sensitivity_assignment"]["by_class"] == {"C0": 8, "C4": 4}
    fresh = road["freshness"]
    assert fresh["status"] == "NOT VERIFIED" and fresh["record_source_date"]["newest_age_days"] == 168
    assert road["positional_accuracy"] == {"status": "NOT VERIFIED", "reason": s["positional_accuracy_reason"],
                                           "provisional_target_rmse_m": 5.0}
    assert "PASS" not in json.dumps(rep["cells"], default=str)                                     # nothing passes on synthetic data


def test_the_quality_report_of_an_empty_register_says_not_run_never_zero_defects(twin):
    w = twin.worker()
    try:
        with w.connect() as c:
            rep = QUALITY.report(c)
    finally:
        w.dispose()
    assert rep["summary"]["real_records"] == 0 and rep["summary"]["attribute_completeness"] == "NOT RUN"
    assert len(rep["cells"]) == 15
    for cell in rep["cells"]:
        assert cell["evidence"] == "none" and cell["assets"] == 0
        assert cell["attribute_completeness"]["status"] == "NOT RUN" and cell["positional_accuracy"]["status"] == "NOT VERIFIED"
        assert "not 'no infrastructure'" in cell["note"]


def test_the_quality_report_under_the_read_credential_counts_public_records_only(infra_db):
    api = infra_db.api()
    try:
        with api.connect() as c:
            rep = QUALITY.report(c, scope="read credential")
    finally:
        api.dispose()
    cells = {(c["family"], c["county"]): c for c in rep["cells"]}
    assert rep["summary"]["synthetic_records"] == N - N_C4                    # the C4 rows do not exist for this credential
    assert cells[("utility", "KE-30")]["evidence"] == "none" and cells[("utility", "KE-30")]["assets"] == 0
    assert cells[("facility", "KE-30")]["sensitivity_assignment"]["by_class"] == {"C0": 8, "C4": 0}
