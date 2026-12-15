"""Multi-source reconciliation of infrastructure (migration 0027, twin/ingest_infrastructure.py) and dam-internal
components — synthetic regression scenarios on throwaway clusters.

EVERY RECORD HERE IS SYNTHETIC: three SIMULATED sources (m10.synthetic_register simulating an authorised bridge register,
m10.synthetic_candidate simulating an observable-feature candidate source such as OSM bridge / culvert tags, and
m10.synthetic_fixture), invented geometry in an invented county square, operators named "SYNTHETIC …". OpenStreetMap,
KeNHA and every other real source are NOT used. A pass here is a test of the software — never a statement about real
bridges, dams or any other infrastructure."""
from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.twin import ingest_infrastructure as I

from .api_support import Api, keys, mint  # noqa: F401
from .infrastructure_support import (AUTHORITY, county_squares, grant, ingest, q, restricted, reviewer_engine, sign,
                                     synthetic_bundle)

REG, CAND = "m10.synthetic_register", "m10.synthetic_candidate"


def line(x, y, dx=0.0005):
    return {"type": "LineString", "coordinates": [[round(x, 7), round(y, 7)], [round(x + dx, 7), round(y, 7)]]}


def rec(rid, x, y, *, family="bridge", asset_type="road_bridge", cls="C0", owner="SYNTHETIC Operator A", geometry=None, **kw):
    r = {"source_record_id": rid, "family": family, "asset_type": asset_type, "sensitivity_class": cls,
         "sensitivity_basis": "synthetic fixture rule (not a classification decision)", "county_iso": "KE-30",
         "asset_class": "SYNTHETIC class", "owner_operator": owner, "source_date": "2026-06-30", "missing_metadata": [],
         "geometry": geometry or line(x, y)}
    r.update(kw)
    return r


DAM = {"type": "Polygon", "coordinates": [[[36.90, -1.40], [36.903, -1.40], [36.903, -1.398], [36.90, -1.398], [36.90, -1.40]]]}


def register_v1():
    return synthetic_bundle(source_id=REG, version="reg-1", records=[
        rec("R1", 36.850, -1.300),
        rec("R2", 36.860, -1.300), rec("R3", 36.860, -1.300),                       # duplicate-looking, two identities
        rec("R4", 36.870, -1.300), rec("R5", 36.8702, -1.300),                      # two close, unrelated bridges (~22 m)
        rec("D1", 0, 0, family="dam_reservoir", asset_type="dam", geometry=DAM),     # a physical dam, public outline (C0)
        rec("G1", 0, 0, family="dam_reservoir", asset_type="dam_spillway_gate", cls="C4",
            geometry={"type": "Point", "coordinates": [36.901, -1.399]}, component_of={"source_record_id": "D1"},
            geometry_uncertainty_m=2.5, source_attributes={"gate_count": 3, "note": "SYNTHETIC"})])


def register_v2():                                                                  # a new version of the SAME source
    return synthetic_bundle(source_id=REG, version="reg-2", records=[
        rec("R1", 36.8503, -1.300, owner="SYNTHETIC Operator B"),                    # moved ~33 m, another operator
        rec("G2", 0, 0, family="dam_reservoir", asset_type="dam_outlet_works", cls="C4",
            geometry={"type": "Point", "coordinates": [36.902, -1.3985]}, component_of={"source_record_id": "D1"})])


def candidate_v1():                                                                 # a second, independently governed source
    return synthetic_bundle(source_id=CAND, version="cand-1", records=[
        rec("C1", 36.8504, -1.3001, asset_type="culvert", owner=None, missing_metadata=["owner_operator"],
            same_as=[{"source_id": REG, "source_record_id": "R1"}], source_attributes={"tag": "culvert=yes (SYNTHETIC)"}),
        rec("C2", 36.8701, -1.3001),                                                 # near R4 / R5, no identifier: held
        rec("C3", 36.880, -1.300, same_as=[{"source_id": REG, "source_record_id": "R4"},
                                           {"source_id": REG, "source_record_id": "R5"}]),   # names two identities: held
        rec("C4", 36.890, -1.300, cls="C4", same_as=[{"source_id": REG, "source_record_id": "R1"}]),   # class conflict: held
        rec("C5", 36.950, -1.350),                                                   # far from everything: a new candidate bridge
        rec("C6", 36.9601, -1.351, same_as=[{"source_id": "m10.synthetic_fixture", "source_record_id": "NOT-REGISTERED"}])])


@pytest.fixture
def world(twin):
    twin.units = county_squares(twin)
    twin.reports = {"reg1": ingest(twin, register_v1()), "reg2": ingest(twin, register_v2()), "cand1": ingest(twin, candidate_v1())}
    return twin


def _obs(db, source, rid):
    return q(db, """SELECT o.reconciliation, o.review_state, o.review_reasons, o.asset_uid::text, o.conflicts, o.candidates,
                           o.geometry_offset_m, o.source_version, o.record_sha256, o.geometry_sha256, o.observed_on::text
                      FROM infrastructure_observation o WHERE o.source_id = :s AND o.source_record_id = :r ORDER BY o.recorded_at""",
             s=source, r=rid)


def _asset_of(db, source, rid):
    return q(db, """SELECT i.asset_uid::text, a.wsp_id FROM infrastructure_asset i JOIN infrastructure_dataset d USING (dataset_uid)
                     JOIN asset a USING (asset_uid) WHERE d.source_id = :s AND i.source_record_id = :r""", s=source, r=rid)


def test_the_reconciliation_report_of_each_dataset(world):
    r = world.reports
    assert r["reg1"]["reconciliation"] == {"new_identity": 7, "same_source_record": 0, "declared_cross_reference": 0, "unmerged_review": 0}
    assert r["reg2"]["reconciliation"] == {"new_identity": 1, "same_source_record": 1, "declared_cross_reference": 0, "unmerged_review": 0}
    assert r["cand1"]["reconciliation"] == {"new_identity": 2, "same_source_record": 0, "declared_cross_reference": 1, "unmerged_review": 3}
    w = world.worker()
    try:
        assert not any(I.verify(w).values()), I.verify(w)
    finally:
        w.dispose()


def test_exact_source_id_match_and_a_source_version_update_keep_one_identity_and_preserve_every_value(world):
    (uid, wsp), = _asset_of(world, REG, "R1")
    v1, v2 = _obs(world, REG, "R1")
    assert v1[0] == "new_identity" and v1[3] == uid and v1[7] == "reg-1"
    assert v2[0] == "same_source_record" and v2[3] == uid and v2[7] == "reg-2"                # the SAME identity
    # the new version's values are kept on its observation; the register row is not overwritten
    assert v2[4]["owner_operator"] == {"register": "SYNTHETIC Operator A", "observation": "SYNTHETIC Operator B"}
    assert 25 < v2[4]["geometry"]["hausdorff_m"] < 45 and 25 < v2[6] < 45
    assert q(world, "SELECT owner_operator FROM infrastructure_asset WHERE asset_uid = CAST(:u AS uuid)", u=uid) == [("SYNTHETIC Operator A",)]
    assert q(world, "SELECT count(*) FROM asset_geometry_version WHERE asset_uid = CAST(:u AS uuid)", u=uid) == [(1,)]
    # checksums and lineage of each version are kept
    assert v1[8] != v2[8] and v1[9] != v2[9] and len(v1[8]) == len(v1[9]) == 64 and v1[10] == "2026-06-30"
    # idempotent: the same bundle again, and the same version again, change nothing
    before = q(world, "SELECT (SELECT count(*) FROM asset), (SELECT count(*) FROM infrastructure_observation), (SELECT count(*) FROM asset_xref)")
    assert ingest(world, register_v2())["status"] == "already ingested"
    with pytest.raises(I.Refused, match="already ingested from another bundle"):
        ingest(world, synthetic_bundle(source_id=REG, version="reg-2", records=[rec("R1", 36.8503, -1.300)]))
    assert q(world, "SELECT (SELECT count(*) FROM asset), (SELECT count(*) FROM infrastructure_observation), (SELECT count(*) FROM asset_xref)") == before


def test_a_second_source_observation_joins_the_identity_only_through_the_cross_reference_it_declares(world):
    (uid, wsp), = _asset_of(world, REG, "R1")
    (c1,) = _obs(world, CAND, "C1")
    assert c1[0] == "declared_cross_reference" and c1[3] == uid and c1[1] == "not_required"
    # conflicting geometry and attributes are recorded, not resolved: a culvert by the candidate, a road bridge by the register
    assert c1[4]["asset_type"] == {"register": "road_bridge", "observation": "culvert"}
    assert c1[4]["owner_operator"] == {"register": "SYNTHETIC Operator A", "observation": None}
    assert c1[4]["geometry"]["hausdorff_m"] > 30
    assert q(world, "SELECT asset_type FROM infrastructure_asset WHERE asset_uid = CAST(:u AS uuid)", u=uid) == [("road_bridge",)]
    # one asset, several cross-references (one per source), every source identifier preserved
    assert sorted(q(world, "SELECT source_id, external_id, match_method FROM asset_xref WHERE asset_uid = CAST(:u AS uuid)", u=uid)) == [
        (CAND, "C1", "declared_cross_reference"), (REG, "R1", "source_record_id")]
    assert q(world, "SELECT count(*) FROM infrastructure_observation WHERE asset_uid = CAST(:u AS uuid)", u=uid) == [(3,)]
    # a cross-reference to a record nobody registered is no match: the record is its own (candidate) identity
    (c6,) = _obs(world, CAND, "C6")
    assert c6[0] == "new_identity" and "declared_cross_reference_not_registered" in c6[2]


def test_duplicate_looking_geometry_with_different_identities_is_kept_as_two_assets_and_flagged(world):
    (a2, _), = _asset_of(world, REG, "R2")
    (a3, _), = _asset_of(world, REG, "R3")
    assert a2 != a3
    for rid, other in (("R2", "R3"), ("R3", "R2")):
        (o,) = _obs(world, REG, rid)
        assert o[0] == "new_identity" and o[1] == "pending_review" and "duplicate_looking_geometry_distinct_source_records" in o[2]
        assert any(c.get("source_record_id") == other for c in o[5])


def test_two_close_unrelated_assets_stay_two_and_proximity_alone_never_merges(world):
    (a4, _), = _asset_of(world, REG, "R4")
    (a5, _), = _asset_of(world, REG, "R5")
    assert a4 != a5
    for rid in ("R4", "R5"):
        (o,) = _obs(world, REG, rid)
        assert o[0] == "new_identity" and o[1] == "not_required" and o[2] == []          # ~22 m apart, same source: distinct
    # a record of ANOTHER source near them, without an identifier: held unmerged, no identity touched or minted
    (c2,) = _obs(world, CAND, "C2")
    assert c2[0] == "unmerged_review" and c2[3] is None and c2[1] == "pending_review"
    assert "proximity_only_candidate_from_another_source" in c2[2]
    assert {c["source_record_id"] for c in c2[5]} == {"R4", "R5"} and all(c["distance_m"] <= 50 for c in c2[5])
    assert q(world, "SELECT count(*) FROM asset_xref WHERE source_id = :s AND external_id = 'C2'", s=CAND) == [(0,)]
    # the database itself refuses a cross-source merge that rests on nothing but proximity
    w = world.worker()
    try:
        with pytest.raises(DBAPIError) as exc:
            with w.begin() as c:
                c.execute(text("""INSERT INTO infrastructure_observation (dataset_uid, source_id, source_record_id, source_version,
                                      record_sha256, geometry_sha256, family, asset_type, sensitivity_class, admin_unit_uid, attributes,
                                      geom, asset_uid, reconciliation, review_state, is_synthetic, provenance_uid)
                                  SELECT o.dataset_uid, o.source_id, 'C2-BY-HAND', o.source_version, o.record_sha256, o.geometry_sha256,
                                         o.family, o.asset_type, o.sensitivity_class, o.admin_unit_uid, o.attributes, o.geom,
                                         CAST(:a AS uuid), 'declared_cross_reference', 'not_required', o.is_synthetic, o.provenance_uid
                                    FROM infrastructure_observation o WHERE o.source_id = :s AND o.source_record_id = 'C2'"""),
                          {"a": a4, "s": CAND})
        assert exc.value.orig.pgcode == "23514" and "proximity never merges" in str(exc.value.orig)
    finally:
        w.dispose()


def test_an_ambiguous_or_conflicting_match_stays_unmerged_for_review(world):
    (c3,) = _obs(world, CAND, "C3")
    assert c3[0] == "unmerged_review" and c3[3] is None and c3[2] == ["declared_cross_reference_ambiguous"]
    assert len(c3[5]) == 2
    (c4,) = _obs(world, CAND, "C4")                                                   # the candidate says C4, the register C0
    assert c4[0] == "unmerged_review" and c4[2] == ["declared_cross_reference_conflicts_in_family_or_class"]
    # nothing unmerged is public, and nothing unmerged has an identity
    assert q(world, "SELECT count(*) FROM infrastructure_observation WHERE reconciliation = 'unmerged_review' AND asset_uid IS NOT NULL") == [(0,)]
    api = world.api()
    try:
        with api.connect() as c:
            assert c.execute(text("SELECT count(*) FROM infrastructure_observation WHERE reconciliation = 'unmerged_review'")).scalar() == 0
            assert c.execute(text("SELECT count(*) FROM infrastructure_observation WHERE sensitivity_class = 'C4'")).scalar() == 0
            assert c.execute(text("SELECT count(*) FROM infrastructure_component")).scalar() is None
    except DBAPIError as exc:
        assert "permission denied" in str(exc.orig)                                       # components are not readable at all
    finally:
        api.dispose()


def test_a_dam_keeps_one_physical_identity_and_its_internal_components_are_linked_c4(world):
    (dam, dam_wsp), = _asset_of(world, REG, "D1")
    comps = q(world, """SELECT i.source_record_id, i.sensitivity_class, i.asset_type, c.parent_asset_uid::text
                         FROM infrastructure_component c JOIN infrastructure_asset i ON i.asset_uid = c.component_asset_uid ORDER BY 1""")
    assert comps == [("G1", "C4", "dam_spillway_gate", dam), ("G2", "C4", "dam_outlet_works", dam)]   # G2: its dam from the database
    assert q(world, "SELECT count(*) FROM infrastructure_asset WHERE family = 'dam_reservoir' AND asset_type IN ('dam', 'dam_and_reservoir')") == [(1,)]
    (g1,) = _obs(world, REG, "G1")
    assert g1[0] == "new_identity"
    assert q(world, "SELECT geometry_uncertainty_m, attributes -> 'source_attributes' FROM infrastructure_observation "
                    "WHERE source_record_id = 'G1'") == [(2.5, {"gate_count": 3, "note": "SYNTHETIC"})]
    # public: the dam outline (C0) is visible; no component of it exists for the read credential
    api = world.api()
    try:
        with api.connect() as c:
            kinds = [r[0] for r in c.execute(text("SELECT asset_type FROM infrastructure_asset WHERE family = 'dam_reservoir'"))]
            assert kinds == ["dam"]
    finally:
        api.dispose()
    # the database refuses a C0 component, a component of a non-dam, a component without a dam
    w = world.worker()
    try:
        with pytest.raises(DBAPIError) as exc:
            with w.begin() as c:
                c.execute(text("""INSERT INTO infrastructure_component (component_asset_uid, parent_asset_uid, relation)
                                  SELECT i.asset_uid, r.asset_uid, 'dam_internal_component' FROM infrastructure_asset i, infrastructure_asset r
                                   WHERE i.source_record_id = 'G9' OR (i.asset_type = 'road_bridge' AND r.asset_type = 'dam') LIMIT 1"""))
        assert exc.value.orig.pgcode == "23514"
    finally:
        w.dispose()
    with pytest.raises(I.Refused, match="neither in this bundle nor registered"):
        ingest(world, synthetic_bundle(source_id=REG, version="reg-3", records=[
            rec("G9", 0, 0, family="dam_reservoir", asset_type="dam_instrumentation", cls="C4",
                geometry={"type": "Point", "coordinates": [36.9015, -1.3995]}, component_of={"source_record_id": "NO-SUCH-DAM"})]))
    with pytest.raises(I.Refused, match="not a physical dam"):
        ingest(world, synthetic_bundle(source_id=REG, version="reg-3", records=[
            rec("G9", 0, 0, family="dam_reservoir", asset_type="dam_instrumentation", cls="C4",
                geometry={"type": "Point", "coordinates": [36.9015, -1.3995]}, component_of={"source_record_id": "R1"})]))
    # the audited read under a (synthetic, verified-decision) grant returns the component with its ONE dam
    grant(world, AUTHORITY, "dam_reservoir", "KE-30")
    rev = reviewer_engine(world)
    try:
        doc = restricted(rev, {"mode": "area", "county": "KE-30", "family": "dam_reservoir"}, "dam safety (synthetic test)",
                         "req-dam-0001", AUTHORITY, "authority")
    finally:
        rev.dispose()
    assert {a["source_record_id"] for a in doc["assets"]} == {"G1", "G2"}
    assert {a["component_of"] for a in doc["assets"]} == {dam_wsp} and {a["sensitivity_class"] for a in doc["assets"]} == {"C4"}
    assert doc["authority"]["owner_decision_uid"] and doc["authority"]["owner_kid"] == "test-owner-1"


def test_the_public_api_lists_the_sources_of_an_asset_and_tells_a_candidate_from_a_register_record(world, keys):
    a = Api(SimpleNamespace(db=world, worker=world.worker), keys, review=True, env={"TWIN_API_MAX_BBOX_KM2": "100"})
    try:
        body = a.get("/v1/infrastructure/assets", headers=a.user(), bbox="36.845,-1.355,36.965,-1.295", family="bridge").json()
        by = {f["sources"][0]["source_record_id"]: f for f in body["features"]}
        r1 = by["R1"]
        assert [(s["source_id"], s["source_record_id"], s["source_version"]) for s in r1["sources"]] == [
            (REG, "R1", "reg-1"), (REG, "R1", "reg-2"), (CAND, "C1", "cand-1")]
        assert r1["bridge_subtype"] == "road" and r1["bridge_evidence"] == "structural_register_record"
        assert r1["evidence_kind"] == "authoritative_register" and r1["synthetic"] is True
        assert by["C5"]["bridge_evidence"] == "observed_feature_candidate" and by["C5"]["evidence_kind"] == "observed_feature_candidate"
        assert by["R2"]["review_pending"] is True and by["R4"]["review_pending"] is False
        # unmerged and C4 records are never public; every answer is labelled synthetic
        listed = {x["source_record_id"] for f in body["features"] for x in f["sources"]}
        assert not listed & {"C2", "C3", "C4"}, listed
        assert all(f["synthetic"] for f in body["features"]) and {f["sensitivity_class"] for f in body["features"]} == {"C0"}
        dams = a.get("/v1/infrastructure/assets", headers=a.user(), bbox="36.89,-1.41,36.91,-1.39", family="dam_reservoir").json()
        assert [f["asset_type"] for f in dams["features"]] == ["dam"] and "G1" not in json.dumps(dams) and "spillway" not in json.dumps(dams)
    finally:
        a.close()


def test_a_bundle_cannot_smuggle_a_second_identity_through_a_copy_of_itself(world):
    """The same records under a new bundle hash and version of the SAME source are observations of the existing
    identities, never new ones."""
    doc = copy.deepcopy(register_v1())
    doc["dataset"]["source_version"] = "reg-1-copy"
    before = q(world, "SELECT count(*) FROM asset")
    rep = ingest(world, sign(doc))
    assert rep["assets"] == 0 and rep["reconciliation"]["same_source_record"] == 7
    assert q(world, "SELECT count(*) FROM asset") == before
