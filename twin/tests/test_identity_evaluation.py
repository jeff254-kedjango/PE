"""Preparation of D-3 (DEFERRED — the independent real-world evaluation is NOT started here): the evaluation and
calibration plumbing of twin/identity/evaluation.py and migration 0015, exercised on SYNTHETIC labels.

EVERY LABEL IN THIS FILE IS INVENTED. The label of a pair follows from which scenario the two fixture footprints
belong to — by construction, not by looking at a building. The precision and recall figures that appear below test
that the software counts correctly; they are NOT matching accuracy, and the code and the database say so on every
record (`synthetic_fixture`).
"""
from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.twin.identity import evaluation as E
from PE.twin.identity import matching as M

from . import inventory_fixture as F
from .identity_support import TEST_APPROVAL
from .owner_decisions_support import (BOXES, MB, d_fixture_template, d_production_template, d_runs, dfix, dprod)  # noqa: F401

LABELLER = "synthetic-label-generator (no person, no building)"
REF = "ARTIFICIAL fixture: the label follows from the scenario the two footprints were written for"


def footprint(d, source: str, name: str) -> str:
    x, y, w, h = BOXES[source][name]
    lon, lat = F.rect(MB, x + w / 2, y + h / 2, 0, 0)[0]
    got = d.rows("""SELECT f.footprint_id FROM m4_source_footprint f JOIN m4_run r USING (run_no)
                     WHERE r.processing_run_id = :run AND f.source_key = :s AND f.status = 'included'
                       AND ST_Intersects(f.geom, ST_SetSRID(ST_MakePoint(:lon, :lat), 4326))""", run=d.rid, s=source, lon=lon, lat=lat)
    assert len(got) == 1, (source, name, got)
    return got[0][0]


def lab(d, a, b, label: str) -> dict:
    return {"a_footprint_id": footprint(d, *a), "b_footprint_id": footprint(d, *b), "label": label, "labelled_by": LABELLER,
            "evidence_ref": REF}


def calibration_labels(d) -> list[dict]:
    return [lab(d, ("google", "GM"), ("microsoft", "GM"), "same"),                 # IoU 0.90, centroids 0.5 m
            lab(d, ("google", "AMB"), ("project", "AMB"), "same"),                 # IoU 0.67, centroids 4 m: the review band
            lab(d, ("google", "ONE2MANY"), ("project", "ONE2MANY_1"), "split"),    # one outline over two structures
            lab(d, ("google", "G_ONLY"), ("microsoft", "M_ONLY"), "different")]


def evaluation_labels(d) -> list[dict]:
    return [lab(d, ("google", "GP"), ("project", "GP"), "same"),
            lab(d, ("google", "ONE2MANY"), ("project", "ONE2MANY_2"), "split"),
            lab(d, ("google", "WRONG"), ("project", "P_REPL"), "different"),
            lab(d, ("microsoft", "M_ONLY"), ("project", "P_ONLY"), "different")]


def make_sets(d) -> None:
    w = d.db.worker()
    try:
        E.create_label_set(w, "synthetic.calibration", d.rid, reference_class="artificial_test_fixture", purpose="calibration",
                           description="SYNTHETIC calibration labels (test fixture)", sampling_design={"synthetic": True})
        E.create_label_set(w, "synthetic.evaluation", d.rid, reference_class="artificial_test_fixture",
                           purpose="independent_evaluation", description="SYNTHETIC evaluation labels (test fixture)",
                           sampling_design={"synthetic": True})
        E.add_labels(w, "synthetic.calibration", calibration_labels(d))
        E.add_labels(w, "synthetic.evaluation", evaluation_labels(d))
    finally:
        w.dispose()


LOOSE = {**M.DEFAULT_CONFIG, "match_centroid_m": 5.0}        # a CANDIDATE to try — not a proposed threshold


def test_calibration_and_evaluation_labels_are_kept_apart_by_the_database(dfix):
    d = dfix
    make_sets(d)
    w = d.db.worker()
    try:
        # the same pair cannot enter a set of the other purpose — in either direction, in either order of the pair
        leak = calibration_labels(d)[0]
        with pytest.raises(E.EvaluationRefused, match="calibration and independent evaluation data are kept apart"):
            E.add_labels(w, "synthetic.evaluation", [leak])
        with pytest.raises(E.EvaluationRefused, match="kept apart"):
            E.add_labels(w, "synthetic.evaluation", [{**leak, "a_footprint_id": leak["b_footprint_id"], "b_footprint_id": leak["a_footprint_id"]}])
        with pytest.raises(E.EvaluationRefused, match="kept apart"):
            E.add_labels(w, "synthetic.calibration", [evaluation_labels(d)[0]])
        with pytest.raises(ValueError, match="purpose is one of"):
            E.create_label_set(w, "synthetic.both", d.rid, reference_class="artificial_test_fixture", purpose="both", description="x")
        # the purpose cannot be changed afterwards, and a label cannot be moved or removed
        for sql in ("UPDATE match_label_set SET purpose = 'independent_evaluation' WHERE label_set_id = 'synthetic.calibration'",
                    "DELETE FROM match_label WHERE label_set_id = 'synthetic.calibration'"):
            with w.connect() as c, pytest.raises(DBAPIError):
                c.execute(text(sql))
        # a set without a declared purpose (every set written before 0015) is usable for neither
        with w.begin() as c:
            c.execute(text("""INSERT INTO match_label_set (label_set_id, run_no, reference_class, description)
                              SELECT 'synthetic.undeclared', run_no, 'artificial_test_fixture', 'no purpose' FROM m4_run LIMIT 1"""))
        E.add_labels(w, "synthetic.undeclared", [calibration_labels(d)[3]])
        with pytest.raises(E.EvaluationRefused, match="set synthetic.undeclared is undeclared"):
            E.evaluate(w, "synthetic.undeclared", actor="test")
        # a calibration set is not evaluated on, an evaluation set is not calibrated on
        with pytest.raises(E.EvaluationRefused, match="match_evaluation uses a label set declared for independent_evaluation"):
            E.evaluate(w, "synthetic.calibration", actor="test")
        with pytest.raises(E.EvaluationRefused, match="match_calibration uses a label set declared for calibration"):
            E.calibrate(w, "synthetic.evaluation", candidates=[M.DEFAULT_CONFIG], actor="test")
        with w.connect() as c:
            sets = {s: E.label_set(c, s) for s in ("synthetic.calibration", "synthetic.evaluation")}
    finally:
        w.dispose()
    assert sets["synthetic.calibration"]["label_count"] == 4 == sets["synthetic.evaluation"]["label_count"]
    assert sets["synthetic.calibration"]["label_fingerprint"] != sets["synthetic.evaluation"]["label_fingerprint"]
    assert all(s["evidence_class"] == "synthetic_fixture" and "NOT real-world accuracy" in s["evidence_status"] for s in sets.values())
    assert d.scalar("SELECT count(*) FROM match_evaluation") == 0 == d.scalar("SELECT count(*) FROM match_calibration")


def test_measurement_counts_precision_recall_false_positives_and_negatives_by_county_source_pair_and_strata(dfix):
    d = dfix
    make_sets(d)
    with d.db.api().connect() as c:                                # read-only role: measuring stores nothing
        base = E.measure(c, "synthetic.calibration")
        loose = E.measure(c, "synthetic.calibration", config=LOOSE)
    o = base["metrics"]["overall"]
    # default configuration: GM is in the automatic band (TP); AMB is 'same' but in the review band (FN, reviewable);
    # the split and the different pair are not in the automatic band (TN)
    assert (o["labelled_pairs"], o["true_positive"], o["false_positive"], o["false_negative"], o["true_negative"]) == (4, 1, 0, 1, 2)
    assert o["false_negative_of_which_in_review_band"] == 1 and o["precision"] == 1.0 and o["recall"] == 0.5
    assert o["precision_ci95"] and o["recall_ci95"] and o["recall_ci95"][0] < 0.5 < o["recall_ci95"][1]
    lo = loose["metrics"]["overall"]                               # a wider centroid tolerance moves AMB into the automatic band
    assert (lo["true_positive"], lo["false_negative"], lo["recall"]) == (2, 0, 1.0) and loose["config_sha256"] != base["config_sha256"]
    m = base["metrics"]
    assert set(m["by_county"]) == {MB} and m["by_county"][MB] == o
    assert set(m["by_source_pair"]) == {"google+microsoft", "google+project"}
    assert m["by_source_pair"]["google+microsoft"]["labelled_pairs"] == 2 and m["by_source_pair"]["google+project"]["false_negative"] == 1
    assert sum(c["labelled_pairs"] for c in m["by_geography_stratum"].values()) == 4
    assert set(m["by_size_quartile"]) == {f"size_quartile_{i}" for i in (1, 2, 3, 4)}
    assert all(len(c["smaller_footprint_area_m2"]) == 2 for c in m["by_size_quartile"].values())
    assert "SYNTHETIC" in base["status"] and base["label_set"]["purpose"] == "calibration"
    assert d.scalar("SELECT count(*) FROM match_evaluation") == 0


def test_a_calibration_is_reproducible_versioned_and_produces_a_candidate_that_is_not_promoted(dfix):
    d = dfix
    make_sets(d)
    w = d.db.worker()
    try:
        before = E.evaluate(w, "synthetic.evaluation", actor="test")                      # pre-calibration, on the independent set
        cal = E.calibrate(w, "synthetic.calibration", candidates=[M.DEFAULT_CONFIG, LOOSE], actor="test")
        again = E.calibrate(w, "synthetic.calibration", candidates=[LOOSE, M.DEFAULT_CONFIG], actor="test")
        after = E.evaluate(w, "synthetic.evaluation", actor="test", config_sha256=cal["result"]["config_sha256"],
                           calibration_uid=cal["calibration_uid"])
        with pytest.raises(ValueError, match="min_precision is given for"):
            E.calibrate(w, "synthetic.calibration", candidates=[LOOSE], actor="test", objective="max_recall_at_min_precision")
        with pytest.raises(ValueError, match="given the configurations to try"):
            E.calibrate(w, "synthetic.calibration", candidates=[], actor="test")
        with w.connect() as c:
            status, evals = E.config_status(c, "test_fixture"), E.evaluations(c, "synthetic.evaluation")
    finally:
        w.dispose()
    loose_sha = M.config_sha256(M.canonical_config(LOOSE))
    # reproducible: the same labels, candidates and objective select the same configuration, whatever their order
    assert cal["result"]["config_sha256"] == again["result"]["config_sha256"] == loose_sha
    assert cal["metrics"]["selected"] == loose_sha and set(cal["metrics"]["tried"]) == {loose_sha, M.config_sha256(M.canonical_config())}
    assert cal["procedure"]["objective"] == "max_f1_automatic_band" and "PROPOSED" in cal["procedure"]["objective_status"]
    # bound to the dataset version it used
    assert (cal["label_set"]["label_count"], cal["label_set"]["label_fingerprint"]) == (again["label_set"]["label_count"],
                                                                                     again["label_set"]["label_fingerprint"])
    assert d.rows("SELECT DISTINCT label_set_id, label_count, label_fingerprint, evidence_class FROM match_calibration") == [
        ("synthetic.calibration", 4, cal["label_set"]["label_fingerprint"], "synthetic_fixture")]
    # versioned: the candidate has the next configuration version; it is a candidate, and nothing else
    assert cal["result"]["config_version"] == 3 and cal["result"]["origin"] == "candidate" and "NOT promoted" in cal["promotion_status"]
    by_sha = {s["config_sha256"]: s for s in status}
    assert by_sha[loose_sha]["promotion_status"] == "candidate"
    assert by_sha[M.config_sha256(M.canonical_config(M.D2_CONFIG))]["promotion_status"] == "operating"
    assert by_sha[M.config_sha256(M.canonical_config())]["promotion_status"] == "previously_operating"
    with d.db.worker().connect() as c:
        assert M.operating_config(c.connection.cursor(), "test_fixture")["config_sha256"] == M.config_sha256(M.canonical_config(M.D2_CONFIG))
    # pre- and post-calibration on the SAME version of the independent labels, per configuration version
    assert [(e["phase"], e["config_version"], e["label_fingerprint"]) for e in evals] == [
        ("pre_calibration", 1, before["label_set"]["label_fingerprint"]), ("post_calibration", 3, before["label_set"]["label_fingerprint"])]
    assert all(e["evidence_class"] == "synthetic_fixture" and "SYNTHETIC" in e["status"] and e["overall"]["labelled_pairs"] == 4 for e in evals)
    assert before["metrics"]["overall"]["true_positive"] == 1 == after["metrics"]["overall"]["true_positive"]
    assert before["metrics"]["shared_footprints_with_calibration_sets"] >= 1          # reported: pairs are disjoint, footprints may not be
    # a record cannot state another version of the labels than the stored one, nor pass synthetic labels off as real
    with pytest.raises(DBAPIError, match="names another version of label set"):
        with d.db.worker().begin() as c:
            c.execute(text("""INSERT INTO match_evaluation (label_set_id, label_count, label_fingerprint, method_id, config_sha256, phase,
                                                            metrics, evidence_class, actor)
                              VALUES ('synthetic.evaluation', 3, :f, 'm5.2-identity-matcher/1', :s, 'pre_calibration', '{}',
                                      'synthetic_fixture', 'forged')"""), {"f": "0" * 64, "s": loose_sha})
    with pytest.raises(DBAPIError, match="does not match the reference class"):
        with d.db.worker().begin() as c:
            c.execute(text("""INSERT INTO match_evaluation (label_set_id, label_count, label_fingerprint, method_id, config_sha256, phase,
                                                            metrics, evidence_class, actor)
                              VALUES ('synthetic.evaluation', 4, :f, 'm5.2-identity-matcher/1', :s, 'pre_calibration', '{}',
                                      'real_reference', 'forged')"""), {"f": before["label_set"]["label_fingerprint"], "s": loose_sha})
    # the labels grow: it is another version, and the earlier records still name the version they used
    w = d.db.worker()
    try:
        E.add_labels(w, "synthetic.evaluation", [lab(d, ("google", "G_ONLY"), ("project", "P_ONLY"), "different")])
        later = E.evaluate(w, "synthetic.evaluation", actor="test")
    finally:
        w.dispose()
    assert later["label_set"]["label_count"] == 5 and later["label_set"]["label_fingerprint"] != before["label_set"]["label_fingerprint"]
    assert d.scalar("SELECT count(DISTINCT label_fingerprint) FROM match_evaluation") == 2


def test_promotion_is_an_approved_act_with_evidence_and_can_be_rolled_back(dfix, dprod):
    d = dfix
    make_sets(d)
    w, mig = d.db.worker(), d.db.migration_engine()
    d2, base, loose_sha = (M.config_sha256(M.canonical_config(M.D2_CONFIG)), M.config_sha256(M.canonical_config()),
                           M.config_sha256(M.canonical_config(LOOSE)))
    try:
        cal = E.calibrate(w, "synthetic.calibration", candidates=[M.DEFAULT_CONFIG, LOOSE], actor="test")
        # the runtime credential cannot promote, whatever it holds
        with pytest.raises(Exception, match="permission denied"):
            E.promote(w, scope="test_fixture", config_sha256=loose_sha, approval_ref=TEST_APPROVAL, approved_at="2026-12-04",
                      reason="the worker tries")
        # a candidate is not promoted because it was produced: it needs an evaluation of THAT configuration on independent labels
        with pytest.raises(E.EvaluationRefused, match="promoted with an evaluation of that configuration"):
            E.promote(mig, scope="test_fixture", config_sha256=loose_sha, approval_ref=TEST_APPROVAL, approved_at="2026-12-04",
                      reason="no evidence")
        other = E.evaluate(w, "synthetic.evaluation", actor="test")                      # an evaluation of ANOTHER configuration
        with pytest.raises(E.EvaluationRefused, match="promoted with an evaluation of that configuration"):
            E.promote(mig, scope="test_fixture", config_sha256=loose_sha, approval_ref=TEST_APPROVAL, approved_at="2026-12-04",
                      reason="the wrong evidence", evaluation_uid=other["evaluation_uid"])
        ev = E.evaluate(w, "synthetic.evaluation", actor="test", config_sha256=loose_sha, calibration_uid=cal["calibration_uid"])
        # production never rests on synthetic labels
        with pytest.raises(E.EvaluationRefused, match="a production promotion rests on an independent real-world reference"):
            E.promote(mig, scope="production", config_sha256=loose_sha, approval_ref="not an approval", approved_at="2026-12-04",
                      reason="synthetic evidence", evaluation_uid=ev["evaluation_uid"])
        with pytest.raises(Exception, match="match_config_promotion_approval_ref_check"):
            E.promote(mig, scope="test_fixture", config_sha256=loose_sha, approval_ref="", approved_at="2026-12-04", reason="no approval",
                      evaluation_uid=ev["evaluation_uid"])
        done = E.promote(mig, scope="test_fixture", config_sha256=loose_sha, approval_ref=TEST_APPROVAL, approved_at="2026-12-04",
                         reason="SYNTHETIC: exercising the promotion path", evaluation_uid=ev["evaluation_uid"])
        assert done["previous_config_sha256"] == d2
        with pytest.raises(E.EvaluationRefused, match="already the operating configuration"):
            E.promote(mig, scope="test_fixture", config_sha256=loose_sha, approval_ref=TEST_APPROVAL, approved_at="2026-12-04",
                      reason="twice", evaluation_uid=ev["evaluation_uid"])
        with w.connect() as c:
            assert M.operating_config(c.connection.cursor(), "test_fixture")["config_sha256"] == loose_sha
        run = d.match()                                               # the matcher now uses the promoted configuration, and records it
        assert run["config_sha256"] == loose_sha and run["configuration"]["config_version"] == 3
        # rollback: the configuration that operated before operates again; nothing is deleted
        back = E.rollback(mig, scope="test_fixture", approval_ref=TEST_APPROVAL, approved_at="2026-12-04",
                          reason="SYNTHETIC: the candidate is withdrawn")
        assert (back["config_sha256"], back["rolled_back_from"]) == (d2, loose_sha)
        with w.connect() as c:
            assert M.operating_config(c.connection.cursor(), "test_fixture")["config_sha256"] == d2
            record = E.promotions(c, "test_fixture")
            status = {s["config_sha256"]: s["promotion_status"] for s in E.config_status(c, "test_fixture")}
        assert [(r["action"], r["config_sha256"], r["previous_config_sha256"]) for r in record] == [
            ("promote", base, None), ("promote", d2, base), ("promote", loose_sha, d2), ("rollback", d2, loose_sha)]
        assert status == {base: "previously_operating", d2: "operating", loose_sha: "previously_operating"}
        assert d.match()["config_sha256"] == d2
        # a rollback goes one step back, not to an arbitrary configuration
        with pytest.raises(DBAPIError, match="a rollback returns to the configuration that operated before"):
            with mig.begin() as c:
                c.execute(text("""INSERT INTO match_config_promotion (scope, action, method_id, config_sha256, approval_ref, approved_at, reason)
                                  VALUES ('test_fixture', 'rollback', 'm5.2-identity-matcher/1', :s, 'x', now(), 'not the previous one')"""),
                          {"s": base})
        for sql in ("DELETE FROM match_config_promotion", "UPDATE match_config SET origin = 'baseline'", "DELETE FROM match_evaluation"):
            with mig.connect() as c, pytest.raises(DBAPIError, match="append-only"):
                c.execute(text(sql))
    finally:
        w.dispose()
        mig.dispose()
    # production: the operating configuration is the one D-2 promoted, and it can be rolled back to the review-only mode
    mig = dprod.db.migration_engine()
    try:
        back = E.rollback(mig, scope="production", approval_ref="TEST — disposable database", approved_at="2026-12-04",
                          reason="exercising the rollback of the D-2 configuration in a disposable database")
    finally:
        mig.dispose()
    assert (back["config_sha256"], back["rolled_back_from"]) == (base, d2)
    dprod.register()
    assert dprod.auto_match()["status"] == "not_applied"
