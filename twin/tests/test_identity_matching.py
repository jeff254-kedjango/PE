"""M5.2 Workstream 1, deliverables B and D — cross-source matching: the seven documented features, geometry handling,
persistent proposals with their evidence, determinism, the provisional bands and the review-queue rate.

SYNTHETIC geometry and fixtures only. What is established here is that the implementation computes what it says
for the cases shown — NOT how well it matches real buildings: precision, recall and identity stability on real data
are NOT VERIFIED (no labelled pairs exist), and `test_quality_measures_are_not_verified_without_labels` says so in code."""
from __future__ import annotations

import json
import math

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.twin.identity import matching as M
from PE.twin.identity import measure

from .operations_support import MS_SCENARIO, SCENARIO, SYSTEM_POLICY, ops, ws1_runs, ws1_template  # noqa: F401
from .test_identity_registry_ops import decide, match, register

# A metric test square: EPSG:32737 coordinates near Nairobi (x ≈ 257 km E, y ≈ 9 857 km N), metres exactly.
X0, Y0 = 257000.0, 9857000.0


def box(x, y, w=10.0, h=10.0, srid=32737) -> str:
    x, y = X0 + x, Y0 + y
    return f"SRID={srid};POLYGON(({x} {y},{x + w} {y},{x + w} {y + h},{x} {y + h},{x} {y}))"


def ev(ops, a, b, **kw) -> dict:
    eng = ops.db.api()                       # the read-only credential: evaluation writes nothing
    try:
        with eng.connect() as c:
            return M.evaluate(c, a, b, **kw)
    finally:
        eng.dispose()


def reproject(ops, ewkt: str, srid: int) -> str:
    return ops.scalar("SELECT ST_AsEWKT(ST_Transform(ST_GeomFromEWKT(:g), :s))", g=ewkt, s=srid)


# ---- the features, one by one --------------------------------------------------------------------------------------
def test_identical_geometries(ops):
    f = ev(ops, box(0, 0), box(0, 0))
    assert f["comparable"] and f["metric_crs"] == "EPSG:32737"
    assert f["iou"] == pytest.approx(1.0) and f["overlap_of_smaller"] == pytest.approx(1.0) and f["area_ratio"] == pytest.approx(1.0)
    assert f["centroid_distance_m"] == pytest.approx(0.0, abs=1e-6) and f["hausdorff_m"] == pytest.approx(0.0, abs=1e-6)
    assert (f["rule"], f["score"], f["band"]) == ("R1_iou_and_centroid", 0.9, "auto_match_band")
    assert f["geometry_conflict"] is False


def test_partial_overlap_every_feature_has_the_value_geometry_gives(ops):
    # two 20 × 10 rectangles, the second shifted 4 m east: intersection 16 × 10
    f = ev(ops, box(0, 0, 20, 10), box(4, 0, 20, 10))
    assert f["a_area_m2"] == pytest.approx(200.0, rel=1e-9) and f["intersection_m2"] == pytest.approx(160.0, rel=1e-9)
    assert f["iou"] == pytest.approx(160 / 240, rel=1e-9)                       # intersection over union
    assert f["overlap_of_smaller"] == pytest.approx(0.8, rel=1e-9)             # 160 / min(200, 200)
    assert f["a_covered_fraction"] == pytest.approx(0.8, rel=1e-9) and f["b_covered_fraction"] == pytest.approx(0.8, rel=1e-9)
    assert f["centroid_distance_m"] == pytest.approx(4.0, abs=1e-6)
    assert f["hausdorff_m"] == pytest.approx(4.0, abs=1e-6)
    assert f["area_ratio"] == pytest.approx(1.0)
    assert (f["rule"], f["score"], f["band"]) == ("R2_iou_only", 0.7, "review_band")     # IoU ≥ 0.5, centroids > 3 m apart
    assert f["geometry_conflict"] is True                                       # covers, but the centroid test fails


@pytest.mark.parametrize("a, b, iou, rule, score, band", [
    ((0, 0, 10, 10), (2, 0, 10, 10), 80 / 120, "R1_iou_and_centroid", 0.9, "auto_match_band"),   # IoU ≥ 0.5, centroids 2 m apart
    ((0, 0, 20, 10), (4, 0, 20, 10), 160 / 240, "R2_iou_only", 0.7, "review_band"),              # IoU ≥ 0.5, centroids 4 m apart
    ((0, 0, 10, 10), (4.5, 0, 10, 10), 55 / 145, "R3_containment", 0.5, "review_band"),          # 55 % of the smaller covered
    ((0, 0, 30, 10), (18, 0, 30, 10), 120 / 480, "R4_partial_overlap", 0.3, "distinct_band"),    # IoU 0.25, 40 % covered
    ((0, 0, 10, 10), (9, 0, 10, 10), 10 / 190, "R5_marginal_overlap", 0.1, "distinct_band"),     # a 1 m strip
])
def test_the_rule_baseline_and_its_bands(ops, a, b, iou, rule, score, band):
    f = ev(ops, box(*a), box(*b))
    assert f["iou"] == pytest.approx(iou, rel=1e-9)
    assert (f["rule"], f["score"], f["band"]) == (rule, score, band)
    # the documented provisional bands: ≥ 0.85 automatic, 0.50 – 0.85 review, < 0.50 distinct
    assert band == ("auto_match_band" if score >= 0.85 else "review_band" if score >= 0.5 else "distinct_band")
    assert f["score"] in (0.9, 0.7, 0.5, 0.3, 0.1)              # a rank of the rule baseline, never a probability


def test_nearby_distinct_buildings_and_shared_walls_are_not_matches(ops):
    apart = ev(ops, box(0, 0), box(12, 0))                      # 2 m gap
    wall = ev(ops, box(0, 0), box(10, 0))                       # a shared edge: no area in common
    for f in (apart, wall):
        assert f["comparable"] and f["intersection_m2"] == pytest.approx(0.0, abs=1e-9) and f["iou"] == pytest.approx(0.0, abs=1e-12)
        assert (f["rule"], f["score"], f["band"]) == ("R0_no_overlap", 0.0, "distinct_band")
    assert apart["centroid_distance_m"] == pytest.approx(12.0, abs=1e-6)
    assert wall["hausdorff_m"] == pytest.approx(10.0, abs=1e-6)


def test_containment_and_area_ratio(ops):
    f = ev(ops, box(0, 0, 22, 10), box(0, 0, 10, 10))           # one footprint covering a smaller structure
    assert f["overlap_of_smaller"] == pytest.approx(1.0) and f["b_covered_fraction"] == pytest.approx(1.0)
    assert f["a_covered_fraction"] == pytest.approx(100 / 220, rel=1e-9) and f["area_ratio"] == pytest.approx(100 / 220, rel=1e-9)
    assert f["iou"] == pytest.approx(100 / 220, rel=1e-9) and f["centroid_distance_m"] == pytest.approx(6.0, abs=1e-6)
    assert (f["rule"], f["band"], f["geometry_conflict"]) == ("R3_containment", "review_band", True)


def test_multipart_buildings_are_compared_as_one_footprint(ops):
    x, y = X0, Y0
    multi = (f"SRID=32737;MULTIPOLYGON((({x} {y},{x + 10} {y},{x + 10} {y + 10},{x} {y + 10},{x} {y})),"
             f"(({x + 12} {y},{x + 22} {y},{x + 22} {y + 10},{x + 12} {y + 10},{x + 12} {y})))")
    f = ev(ops, multi, box(0, 0, 22, 10))
    assert f["a_geometry_ops"] == ["multipart"] and f["b_geometry_ops"] == []
    assert f["a_area_m2"] == pytest.approx(200.0) and f["iou"] == pytest.approx(200 / 220, rel=1e-9)
    assert f["band"] == "auto_match_band"
    part = ev(ops, multi, box(0, 0))                            # one part of two
    assert part["iou"] == pytest.approx(0.5, rel=1e-9) and part["overlap_of_smaller"] == pytest.approx(1.0)
    assert part["rule"] == "R2_iou_only"                        # the centroids are 6 m apart


def test_invalid_empty_null_and_incompatible_geometries_are_handled_explicitly(ops):
    x, y = X0, Y0
    bowtie = f"SRID=32737;POLYGON(({x} {y},{x + 10} {y + 10},{x + 10} {y},{x} {y + 10},{x} {y}))"      # self-intersecting
    f = ev(ops, bowtie, box(0, 0))
    assert f["comparable"] and "made_valid" in f["a_geometry_ops"] and f["a_area_m2"] == pytest.approx(50.0)   # repaired, and said so
    assert f["overlap_of_smaller"] == pytest.approx(1.0)
    for bad, reason in ((f"SRID=32737;POLYGON EMPTY", "a:empty_geometry"),
                        (f"SRID=32737;POINT({x} {y})", "a:no_areal_geometry"),
                        (f"SRID=32737;LINESTRING({x} {y},{x + 10} {y})", "a:no_areal_geometry"),
                        (f"POLYGON(({x} {y},{x + 10} {y},{x + 10} {y + 10},{x} {y}))", "a:unknown_srid")):
        g = ev(ops, bad, box(0, 0))
        assert (g["comparable"], g["not_comparable_reason"], g["band"], g["score"], g["rule"]) == (
            False, reason, "not_comparable", None, "not_comparable")
        assert "iou" not in g                                   # no number is invented for a pair that cannot be compared
        assert ev(ops, box(0, 0), bad)["not_comparable_reason"] == "b" + reason[1:]
    null = ops.scalar("SELECT twin_match_evaluate(NULL, ST_GeomFromEWKT(:b), '{}'::jsonb)", b=box(0, 0))
    assert null["comparable"] is False and null["not_comparable_reason"] == "a:null_geometry"
    # a GeometryCollection: only its polygons are a footprint
    coll = f"SRID=32737;GEOMETRYCOLLECTION(POINT({x} {y}),{box(0, 0).split(';')[1]})"
    assert ev(ops, coll, box(0, 0))["iou"] == pytest.approx(1.0)


@pytest.mark.parametrize("srid", [4326, 32736, 21037, 3857])
def test_different_crs_inputs_give_the_same_metric_values(ops, srid):
    """Distances are measured in EPSG:32737 whatever CRS the geometries arrive in — never in degrees, and never in
    Web-Mercator 'metres'."""
    a, b = box(0, 0, 20, 10), box(4, 0, 20, 10)
    ref = ev(ops, a, b)
    got = ev(ops, reproject(ops, a, srid), reproject(ops, b, 4326 if srid != 4326 else 21037))
    assert got["a_geometry_ops"] == [f"transformed_from_epsg_{srid}"]
    for k in ("iou", "overlap_of_smaller", "area_ratio"):
        assert got[k] == pytest.approx(ref[k], abs=2e-4), k
    for k in ("centroid_distance_m", "hausdorff_m"):
        assert got[k] == pytest.approx(ref[k], abs=0.02), k            # centimetres: transformation round-off only
    assert got["a_area_m2"] == pytest.approx(200.0, rel=1e-3)
    assert (got["rule"], got["band"]) == (ref["rule"], ref["band"])
    # the same squares measured naively in degrees would be nowhere near 4 m apart
    deg = ops.scalar("SELECT ST_Distance(ST_Centroid(ST_Transform(ST_GeomFromEWKT(:a), 4326)), ST_Centroid(ST_Transform(ST_GeomFromEWKT(:b), 4326)))",
                     a=a, b=b)
    assert deg < 1e-4


def test_height_and_confidence_are_evidence_and_missing_values_are_not_contradictions(ops):
    a, b = box(0, 0), box(1, 0)                                 # IoU 0.818, 1 m: automatic band on geometry alone
    none = ev(ops, a, b)
    assert none["height_agreement"] == "not_available" and none["band"] == "auto_match_band"
    assert none["a_source_confidence"] is None and none["a_height_m"] is None
    one = ev(ops, a, b, a_height_m=6.0)                         # one side only: still not available, nothing changes
    assert one["height_agreement"] == "not_available" and (one["rule"], one["score"], one["band"]) == (none["rule"], none["score"], none["band"])
    agree = ev(ops, a, b, a_height_m=6.0, b_height_m=7.5, a_confidence=0.71, b_confidence=None)
    assert agree["height_agreement"] == "agree" and agree["band"] == "auto_match_band"
    assert agree["a_source_confidence"] == 0.71 and agree["b_source_confidence"] is None
    assert agree["score"] == none["score"]                       # confidence is recorded, it does not move the score
    clash = ev(ops, a, b, a_height_m=3.0, b_height_m=24.0)
    assert clash["height_agreement"] == "disagree" and clash["score"] == none["score"]
    assert clash["band"] == "review_band"                       # evidence against 'same': never left in the automatic band
    low = ev(ops, a, b, a_confidence=0.05, b_confidence=0.05)   # a low source confidence does not veto or promote
    assert (low["rule"], low["band"]) == (none["rule"], none["band"])


def test_evaluation_is_deterministic_and_the_configuration_is_recorded_and_checked(ops):
    a, b = box(0, 0, 20, 10), box(4, 0, 20, 10)
    assert ev(ops, a, b) == ev(ops, a, b)
    stricter = ev(ops, a, b, config={"match_iou": 0.7})
    assert stricter["rule"] == "R3_containment"                 # the same geometry under another threshold
    cfg = M.canonical_config()
    assert M.config_sha256(cfg) == M.config_sha256(M.canonical_config({})) and len(M.config_sha256(cfg)) == 64
    assert M.config_sha256(M.canonical_config({"match_iou": 0.7})) != M.config_sha256(cfg)
    with pytest.raises(ValueError, match="unknown matching parameter"):
        M.canonical_config({"auto_merge": True})
    with pytest.raises(ValueError, match="unknown operating mode"):          # 2026-12-04 (D-2): two modes exist; any other is refused
        M.canonical_config({"operating_mode": "automatic"})
    assert M.canonical_config()["operating_mode"] == M.REVIEW_MODE          # a call never switches the automatic mode on by default
    with pytest.raises(ValueError, match="EPSG:32737"):
        M.canonical_config({"metric_crs": "EPSG:4326"})


# ---- proposals -----------------------------------------------------------------------------------------------------
def setup_scenarios(ops) -> dict:
    """Give the Google side of every scenario an identity, then register and match the rest of the run."""
    assets = {name: ops.admit(ops.candidate(name)) for name in ("SPLIT", "MERGE_A", "MERGE_B", "DUP", "SAME", "FAR")}
    assets["DUP_M"] = ops.admit(ops.candidate("DUP", "microsoft"))       # two identities for one building
    rep = register(ops)
    summary = match(ops)
    return {"assets": assets, "registration": rep, "matching": summary}


def test_proposals_carry_the_evidence_they_rest_on(ops):
    s = setup_scenarios(ops)
    m_same = ops.candidate("SAME", "microsoft")
    p = ops.proposal(candidate_id=m_same, b_wsp=s["assets"]["SAME"].wsp_id)
    assert (p["proposal_kind"], p["band"], p["rule"], p["score"], p["score_kind"]) == (
        "candidate_asset", "review_band", "R2_iou_only", 0.7, "rule_baseline_uncalibrated")
    assert (p["proposed_relation"], p["review_required"], p["authority"], p["state"]) == (
        "match", True, "non_authoritative_proposal", "open")
    f = p["features"]
    for k in ("iou", "overlap_of_smaller", "centroid_distance_m", "hausdorff_m", "area_ratio", "a_source_confidence",
              "b_source_confidence", "height_agreement", "a_geometry_ops", "b_geometry_ops", "metric_crs"):
        assert k in f
    assert f["iou"] == pytest.approx(2 / 3, abs=0.01) and f["centroid_distance_m"] == pytest.approx(4.0, abs=0.05)
    assert f["height_agreement"] == "not_available"            # the asset has no height: missing, not contradictory
    # the contributing source records, with source, release and footprint — on both sides
    (a_rec,), (b_rec,) = p["a_source_records"], p["b_source_records"]
    assert a_rec["source_id"] == "footprints.microsoft_global_ml_buildings" and a_rec["source_release"] and a_rec["footprint_id"]
    assert a_rec["source_record_key"].startswith("srk1:") and a_rec["geometry_sha256"] == p["a_geometry_sha256"]
    assert b_rec["source_id"] == "footprints.google_open_buildings" and b_rec["source_release"] == "v3"
    # the geometry versions and the method / configuration that produced it
    assert p["b_geometry_version"] == 1 and len(p["b_geometry_sha256"]) == 64 and len(p["evidence_fingerprint"]) == 64
    run = ops.rows("SELECT method_id, config, config_sha256, completed_at IS NOT NULL FROM match_run WHERE match_run_uid = :u",
                   u=p["match_run_uid"])[0]
    assert run[0] == p["method_id"] == M.METHOD_ID and run[2] == p["config_sha256"] == M.config_sha256(run[1]) and run[3]
    assert run[1]["band_auto"] == 0.85 and run[1]["band_review"] == 0.5 and run[1]["operating_mode"] == "review_every_proposed_match"
    # M4's own evaluation of the same two footprints is reused as evidence, not recomputed away
    (m4,) = p["m4_pairs"]
    assert m4["match_band"] == "review" and m4["rule"] == "R2_iou_only" and m4["iou"] == pytest.approx(f["iou"], abs=1e-6)
    assert m4["centroid_distance_m"] == pytest.approx(f["centroid_distance_m"], abs=1e-3)
    assert m4["hausdorff_m"] == pytest.approx(f["hausdorff_m"], abs=1e-3)


def test_one_to_many_and_many_to_one_relationships_are_kept_not_forced_one_to_one(ops):
    s = setup_scenarios(ops)
    # SPLIT: one asset (a Google footprint over two structures) and two Microsoft candidates inside it
    kids = [ops.candidate(n, "microsoft") for n in ("SPLIT_1", "SPLIT_2")]
    props = [ops.proposal(candidate_id=k, b_wsp=s["assets"]["SPLIT"].wsp_id) for k in kids]
    assert [p["relationship"] for p in props] == ["many_to_one", "many_to_one"]
    assert all(p["rule"] == "R3_containment" and p["band"] == "review_band" and p["features"]["overlap_of_smaller"] > 0.99 for p in props)
    # MERGE: one Microsoft candidate covering two assets — both pairs are recorded, neither is dropped
    big = ops.candidate("MERGE", "microsoft")
    both = ops.rows("""SELECT s.wsp_id, p.relationship, p.band FROM match_proposal p JOIN asset s ON s.asset_uid = p.b_asset_uid
                        WHERE p.candidate_id = :c ORDER BY 1""", c=big)
    assert {r[0] for r in both} == {s["assets"]["MERGE_A"].wsp_id, s["assets"]["MERGE_B"].wsp_id}
    assert all(r[1] == "one_to_many" and r[2] == "review_band" for r in both)
    # every held candidate has a proposal: nothing was excluded by a greedy assignment
    held = [d["candidate_id"] for d in s["registration"]["details"] if d["outcome"] == "held_for_review"]
    assert held and ops.scalar("SELECT count(DISTINCT candidate_id) FROM match_proposal WHERE candidate_id = ANY (:c)", c=held) == len(held)


def test_duplicate_identities_marginal_overlaps_and_neighbours(ops):
    s = setup_scenarios(ops)
    # two permanent identities over one building: an asset–asset proposal in the review band
    dup = ops.proposal(a_wsp=s["assets"]["DUP"].wsp_id, b_wsp=s["assets"]["DUP_M"].wsp_id)
    assert (dup["proposal_kind"], dup["band"], dup["review_required"], dup["state"]) == ("asset_asset", "review_band", True, "open")
    assert dup["a_geometry_version"] == 1 and dup["candidate_id"] is None
    assert {r["source_id"] for r in dup["a_source_records"] + dup["b_source_records"]} == {
        "footprints.google_open_buildings", "footprints.microsoft_global_ml_buildings"}
    # a 1 m strip in common: recorded as a proposed NON-match in the distinct band, and not put in the queue
    g, m = (ops.scalar("SELECT wsp_id FROM v_candidate_resolution WHERE candidate_id = :c", c=ops.candidate("MARGINAL", src))
            for src in ("google", "microsoft"))
    marg = ops.proposal(a_wsp=g, b_wsp=m)
    assert (marg["band"], marg["rule"], marg["proposed_relation"], marg["review_required"]) == (
        "distinct_band", "R5_marginal_overlap", "non_match", False)
    # a shared wall: no overlapping area, no proposal at all
    g, m = (ops.scalar("SELECT asset_uid::text FROM v_candidate_resolution WHERE candidate_id = :c", c=ops.candidate("ADJACENT", src))
            for src in ("google", "microsoft"))
    assert ops.scalar("""SELECT count(*) FROM match_proposal WHERE (a_asset_uid::text, b_asset_uid::text) IN ((:g, :m), (:m, :g))""",
                      g=g, m=m) == 0
    # the within-source duplicate and the ambiguous group M4 flagged (duplicate / conflicting source records) stay
    # candidates: no identity is issued for them, nothing merges them, and — no asset competing with them — nothing
    # is proposed either. They wait for a reviewer's admission (M5.1), which is not a matching question.
    for status in ("within_source_duplicate", "ambiguous"):
        cand = ops.rows("SELECT candidate_id FROM m4_candidate WHERE candidate_status = :s", s=status)[0][0]
        assert ops.rows("SELECT candidate_state, wsp_id FROM v_candidate_resolution WHERE candidate_id = :c", c=cand) == [("candidate", None)]
        assert ops.scalar("SELECT count(*) FROM match_proposal WHERE candidate_id = :c", c=cand) == 0
    assert s["registration"]["reasons"]["not_eligible:m4_status:ambiguous"] == 1
    assert s["registration"]["reasons"]["not_eligible:m4_status:within_source_duplicate"] == 1
    # several source combinations took part
    combos = {r[0] for r in ops.rows("""SELECT DISTINCT array_to_string(c.member_sources, '+') FROM match_proposal p
                                          JOIN m4_candidate c USING (run_no, candidate_id)""")}
    assert {"microsoft", "google"} <= combos and len(combos) >= 2


def test_matching_is_deterministic_and_a_repeated_run_stores_nothing(ops, cluster, ws1_template, ws1_runs):
    def content(o) -> list:
        return o.rows("""SELECT p.proposal_kind, p.candidate_id, sa.created_at IS NOT NULL, p.evidence_fingerprint IS NOT NULL,
                                p.band, p.rule, p.score, p.relationship, p.proposed_relation, p.review_required,
                                round((p.features ->> 'iou')::numeric, 9), round((p.features ->> 'hausdorff_m')::numeric, 6),
                                round((p.features ->> 'centroid_distance_m')::numeric, 6),
                                -- two assets are an unordered pair (which is 'a' follows the random asset ids)
                                least(p.a_geometry_sha256, p.b_geometry_sha256), greatest(p.a_geometry_sha256, p.b_geometry_sha256),
                                p.config_sha256, p.method_id
                           FROM match_proposal p LEFT JOIN asset sa ON sa.asset_uid = p.a_asset_uid
                          ORDER BY p.proposal_kind, p.candidate_id NULLS FIRST, 14, 15""")
    s1 = setup_scenarios(ops)
    first = content(ops)
    n = ops.scalar("SELECT count(*) FROM match_proposal")
    assert n == s1["matching"]["candidate_asset"]["proposals_stored"] + s1["matching"]["asset_asset"]["proposals_stored"] > 10
    again = match(ops)
    assert again["candidate_asset"]["proposals_stored"] == 0 and again["asset_asset"]["proposals_stored"] == 0
    assert again["candidate_asset"]["already_on_record"] == s1["matching"]["candidate_asset"]["overlapping_pairs_evaluated"]
    assert ops.scalar("SELECT count(*) FROM match_proposal") == n and content(ops) == first
    assert ops.scalar("SELECT count(*) FROM match_run WHERE completed_at IS NOT NULL") == 2          # both runs are on record
    # an independent database, the same inputs and configuration: the same proposals (identifiers aside)
    from PE.ops.db import privileges as P
    from .conftest import TwinDB
    from .identity_support import provision_existing
    from .operations_support import Ops
    name = "twin_ws1_det"
    cluster.admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    cluster.admin(f'CREATE DATABASE "{name}" TEMPLATE "{ws1_template.name}"')
    try:
        provision_existing(cluster, name)
        other = Ops(TwinDB(cluster, name, P.TWIN), ws1_runs)
        setup_scenarios(other)
        assert content(other) == first
    finally:
        cluster.admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def test_a_proposal_cannot_be_stored_as_an_identity_decision_or_as_a_probability(ops):
    setup_scenarios(ops)
    w = ops.worker()
    base = """INSERT INTO match_proposal (match_run_uid, proposal_kind, run_no, candidate_id, b_asset_uid, a_geometry_sha256,
                  b_geometry_version, b_geometry_sha256, a_source_records, b_source_records, pair_key, evidence_fingerprint,
                  features, relationship, rule, score, band, proposed_relation, review_required, method_id, config_sha256 {cols})
              SELECT match_run_uid, proposal_kind, run_no, candidate_id, b_asset_uid, a_geometry_sha256, b_geometry_version,
                     b_geometry_sha256, a_source_records, b_source_records, pair_key, md5(random()::text) || md5(random()::text),
                     features, relationship, rule, {score}, {band}, {relation}, {review}, method_id, config_sha256 {vals}
                FROM match_proposal WHERE proposal_kind = 'candidate_asset' AND band = 'review_band' LIMIT 1"""
    cases = (
        ({"cols": ", authority", "vals": ", 'identity_decision'", "score": "score", "band": "band", "relation": "proposed_relation",
          "review": "review_required"}, "match_proposal_authority_check"),
        ({"cols": ", score_kind", "vals": ", 'calibrated_probability'", "score": "score", "band": "band", "relation": "proposed_relation",
          "review": "review_required"}, "match_proposal_score_kind_check"),
        # a proposed match that is not reviewed = an automatic match: refused whatever the band
        ({"cols": "", "vals": "", "score": "0.99", "band": "'auto_match_band'", "relation": "'match'", "review": "false"},
         "match_proposal_check"),
        ({"cols": "", "vals": "", "score": "1.5", "band": "band", "relation": "proposed_relation", "review": "review_required"},
         "match_proposal_score_check"),
        ({"cols": "", "vals": "", "score": "NULL", "band": "band", "relation": "proposed_relation", "review": "review_required"},
         "match_proposal_check"))
    for fmt, constraint in cases:
        with pytest.raises(DBAPIError, match=constraint):
            with w.begin() as c:
                c.execute(text(base.format(**fmt)))
    # proposals are append-only: the evidence a decision will rest on cannot be edited afterwards
    for sql in ("UPDATE match_proposal SET score = 0.99", "DELETE FROM match_proposal", "UPDATE match_run SET config = '{}'"):
        with pytest.raises(DBAPIError, match="append-only|only \\(completed_at, summary\\) may change|permission denied"):
            with w.begin() as c:
                c.execute(text(sql))
    # the read credential cannot store a proposal at all
    api = ops.db.api()
    with pytest.raises(DBAPIError, match="permission denied"):
        with api.begin() as c:
            c.execute(text("INSERT INTO match_run (method_id, config, config_sha256, scope) VALUES ('x', '{}', repeat('0', 64), '{}')"))
    api.dispose()
    w.dispose()


def test_matching_refuses_an_unknown_or_incomplete_run(ops):
    eng = ops.worker()
    with pytest.raises(LookupError, match="no imported M4 run"):
        M.run_matching(eng, "m4run-0000000000000000")
    eng.dispose()
    assert ops.scalar("SELECT count(*) FROM match_run") == 0


# ---- the review-queue rate and the quality gates -------------------------------------------------------------------
def test_the_review_queue_rate_is_reported_with_its_numerator_denominator_and_breakdowns(ops):
    s = setup_scenarios(ops)
    eng = ops.worker()
    with eng.connect() as c:
        rate = M.review_queue_rate(c, ops.rid)
    total = rate["total"]
    n_cand = ops.scalar("SELECT count(*) FROM m4_candidate")
    need = ops.scalar("SELECT count(DISTINCT candidate_id) FROM match_proposal WHERE candidate_id IS NOT NULL AND review_required")
    assert rate["definition"] == "unique eligible candidate groups requiring human review / eligible candidate groups evaluated"
    assert (total["evaluated"], total["requiring_review"]) == (n_cand, need) and need > 5
    assert total["rate"] == pytest.approx(need / n_cand)
    assert sum(r["evaluated"] for r in rate["by_county"]) == n_cand and {r["county_key"] for r in rate["by_county"]} == {
        "mombasa", "nairobi", "nakuru"}
    assert sum(r["requiring_review"] for r in rate["by_source_combination"]) == need
    assert sum(r["evaluated"] for r in rate["by_county_and_source_combination"]) == n_cand
    # the proposed 10 % is reported, not applied: this fixture is far above it and that is simply the number
    assert total["rate"] > 0.10 and rate["proposed_target"]["review_queue_rate_max"] == 0.10
    assert "PROPOSED" in rate["proposed_target"]["status"] and rate["status"].startswith("NOT VERIFIED")
    # nothing here is in the automatic band, so the hypothetical rate equals the operational one
    assert total["rate_if_automatic_band_were_enabled"] == pytest.approx(total["rate"])
    # deciding a proposal does not make the rate look better: a candidate that needed review still counts
    p = ops.proposal(candidate_id=ops.candidate("SAME", "microsoft"), b_wsp=s["assets"]["SAME"].wsp_id)
    assert decide(ops, p, "same", key="rate-same-0001")["status"] == "applied"
    with eng.connect() as c:
        assert M.review_queue_rate(c, ops.rid)["total"] == total
    # a rejected candidate is no longer an eligible group: it leaves numerator and denominator together
    p = ops.proposal(candidate_id=ops.candidate("SPLIT_1", "microsoft"), b_wsp=s["assets"]["SPLIT"].wsp_id)
    assert decide(ops, p, "not_a_building", key="rate-nab-00001")["status"] == "applied"
    with eng.connect() as c:
        after = M.review_queue_rate(c, ops.rid)["total"]
    eng.dispose()
    assert (after["evaluated"], after["requiring_review"]) == (n_cand - 1, need - 1)


def test_quality_measures_are_not_verified_without_labels(ops):
    """No labelled pairs exist — none are fabricated here. Precision, recall and identity stability therefore
    report NOT_VERIFIED, with the proposed targets shown beside them."""
    setup_scenarios(ops)
    # 2026-12-04: the production rows are the D-2 AUTHORISATION (migration 0015) — nothing was measured
    assert ops.scalar("SELECT count(*) FROM match_label") == 0 and ops.scalar(
        "SELECT count(*) FROM match_validation WHERE scope = 'production' AND basis = 'measured_validation'") == 0
    eng = ops.worker()
    with eng.connect() as c:
        q = measure.match_quality(c, "no.such.labels")
        assert q["status"] == "NOT_VERIFIED" and q["targets"] == {
            "auto_merge_precision": 0.97, "match_recall": 0.90, "labelled_pairs_per_county": 500, "identity_stability": 0.99}
        assert "PROPOSED" in q["targets_status"]
        stab = measure.identity_stability(c, ops.rid, ops.rid)
    eng.dispose()
    assert stab["status"] == "NOT_VERIFIED" and stab["target"] == 0.99
    assert stab["evidence_class"] == "artificial_test_fixture" and "consecutive source releases" in stab["reason"]


def test_identity_stability_is_measured_between_two_runs_and_never_claimed_from_a_fixture(ops):
    """The measurement itself works (here: release 1 → release 2 of the synthetic acquisition, after a reviewer
    confirmed one building). On synthetic evidence it is reported as a measurement with status NOT_VERIFIED."""
    register(ops)
    run_c = ops.import_run("c")
    register(ops, run=run_c)
    match(ops, run=run_c)
    eng = ops.worker()
    with eng.connect() as c:
        before = measure.identity_stability(c, ops.rid, run_c)
    far_asset = ops.scalar("SELECT wsp_id FROM v_candidate_resolution WHERE candidate_id = :c", c=ops.candidate("FAR"))
    p = ops.proposal(candidate_id=ops.candidate("FAR", run=run_c), b_wsp=far_asset)
    assert decide(ops, p, "same", key="stability-far-01")["status"] == "applied"
    with eng.connect() as c:
        after = measure.identity_stability(c, ops.rid, run_c)
    eng.dispose()
    assert before["assets_of_run_a"] == after["assets_of_run_a"] > 30
    assert after["resolved_to_the_same_identity_in_run_b"] == before["resolved_to_the_same_identity_in_run_b"] + 1
    assert after["given_another_identity_in_run_b"] == 0 == before["given_another_identity_in_run_b"]
    assert 0 < after["fraction_resolved_to_the_same_identity"] < 1
    assert math.isclose(after["fraction_resolved_to_the_same_identity"],
                        after["resolved_to_the_same_identity_in_run_b"] / after["assets_of_run_a"])
    assert after["unresolved_in_run_b"] == after["assets_of_run_a"] - after["resolved_to_the_same_identity_in_run_b"]
    assert after["status"] == "NOT_VERIFIED" and json.dumps(after)      # serialisable evidence
