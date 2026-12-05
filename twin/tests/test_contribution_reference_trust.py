"""The independent-reference trust boundary of the M7 CSV contribution path (twin 0017).

A contributor may DECLARE `reference_class = independent_reference` and write an independence statement. Before 0017
that declaration was stored as the label set's reference class, and the measurement and promotion rules of 0015 then
treated the labels as an independent real-world reference: measured `real_reference` evidence, and a valid basis for
a PRODUCTION promotion of a matcher configuration. A declaration is not a verification. These tests pin:

    * the submission is still accepted, preserved byte for byte, versioned and usable (calibration and evaluation
      still run on it — software plumbing and non-authoritative evaluation);
    * what it yields is `contributor_declared_unverified`, never `real_reference`, and it promotes nothing;
    * no CSV field, declaration field, stored class or database path of the contributor credential changes that;
    * a database that already holds a contributed label set stored as `independent_reference` (written by the 0016
      code) is covered after the upgrade, without rewriting its append-only rows.

The PRODUCTION path is exercised in a disposable database whose artificial run is LABELLED real_data (`dprod`), so
that the contributor's declaration is the only thing that could make the labels "real". EVERYTHING IS SYNTHETIC: no
figure here says anything about real buildings, and nothing here is D-3 (deferred) or an approval criterion.
"""
from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.twin.contributions import contract as C
from PE.twin.identity import evaluation as E
from PE.twin.identity import matching as M
from PE.twin.identity import measure

from .api_support import keys  # noqa: F401
from .contribution_support import STAFF, ContributionApi, contributor_engine, label_csv, label_declaration, sha
from .owner_decisions_support import d_production_template, d_runs, dprod  # noqa: F401
from .test_identity_evaluation import LOOSE, calibration_labels, evaluation_labels

STATEMENT = "I labelled these pairs myself from imagery, without looking at the matcher's decision"
APPROVAL = "a contributor's own word — not an approval"


class _Ops:
    """The handles ContributionApi needs, over a `dprod` database."""

    def __init__(self, d):
        self.db, self.rid, self.rows, self.scalar = d.db, d.rid, d.rows, d.scalar

    def worker(self):
        return self.db.worker()


def _csv(labels: list[dict]) -> bytes:
    return label_csv([(min(r["a_footprint_id"], r["b_footprint_id"]), max(r["a_footprint_id"], r["b_footprint_id"]), r["label"])
                      for r in labels])


def _declared_independent(rid: str, role: str, key: str) -> dict:
    return label_declaration(rid, role=role, dataset_key=key, title="Field labels (SYNTHETIC test)", evidence_class="real_world",
                             reference_class="independent_reference", independence_statement=STATEMENT)


def _accept(capi, content: bytes, decl: dict) -> dict:
    r = capi.submit(content, decl, sha256=sha(content))
    assert r.status_code == 202, r.text
    out = capi.process(r.json()["submission_uid"])
    assert out["status"] == "accepted", out
    return capi.get(f"/v1/contributions/{r.json()['submission_uid']}").json()


@pytest.fixture
def prod_capi(dprod, keys):  # noqa: F811
    a = ContributionApi(_Ops(dprod), keys, worker=False)
    yield a
    a.close()


def _operating(d) -> str:
    return d.scalar("SELECT config_sha256 FROM v_match_config_operating WHERE scope = 'production' AND method_id = :m", m=M.METHOD_ID)


def test_a_contributors_independence_declaration_is_recorded_and_confers_no_reference_authority(prod_capi, dprod):
    a, d = prod_capi, dprod
    cal_csv, ev_csv = _csv(calibration_labels(d)), _csv(evaluation_labels(d))
    cal_decl, ev_decl = _declared_independent(d.rid, "calibration", "field-calibration"), _declared_independent(d.rid, "evaluation", "field-holdout")
    cal, ev = _accept(a, cal_csv, cal_decl), _accept(a, ev_csv, ev_decl)

    # ---- the ordinary contribution is intact: accepted, versioned, original and declaration preserved ---------------
    assert (ev["status"], ev["dataset_version"]["version"], ev["dataset_version"]["is_current"]) == ("accepted", 1, True)
    assert ev["original"] == {"filename": ev["original"]["filename"], "sha256": sha(ev_csv), "bytes": len(ev_csv)}
    kept = d.rows("""SELECT s.declaration, encode(sha256(o.content), 'hex'), octet_length(o.content)
                       FROM contribution_submission s JOIN contribution_original o USING (submission_uid)
                      WHERE s.submission_uid = CAST(:u AS uuid)""", u=ev["submission_uid"])[0]
    assert kept == (ev_decl, sha(ev_csv), len(ev_csv))                 # what was declared stays exactly as declared
    cal_set, ev_set = cal["dataset_version"]["available_to"]["label_set_id"], ev["dataset_version"]["available_to"]["label_set_id"]
    assert "not verified" in ev["dataset_version"]["available_to"]["reference_authority_note"]

    # ---- what is STORED is what it is: a contributor's declaration ---------------------------------------------------
    for label_set in (cal_set, ev_set):
        cls, design = d.rows("SELECT reference_class, sampling_design FROM match_label_set WHERE label_set_id = :s", s=label_set)[0]
        assert cls == "contributor_declared"
        assert design["declared_reference_class"] == "independent_reference" and design["independence_statement"] == STATEMENT
        assert design["reference_authority"] == "contributor_declared_unverified" and "not verified" in design["independence"]
        assert d.scalar("SELECT twin_match_label_set_evidence_class(:s)", s=label_set) == "contributor_declared_unverified"
    made = [e for e in ev["events"] if e["event"] == "made_available"][0]["detail"]
    assert (made["declared_reference_class"], made["reference_class"], made["reference_authority"]) == (
        "independent_reference", "contributor_declared", "contributor_declared_unverified")

    # ---- reporting: a reviewer sees the declaration AND what it is worth ---------------------------------------------
    listed = a.get("/v1/reference-label-sets", STAFF).json()
    by_id = {s["label_set_id"]: s for s in listed["label_sets"]}
    assert {(s["declared_reference_class"], s["reference_class"], s["reference_authority"]) for s in by_id.values()} == {
        ("independent_reference", "contributor_declared", "contributor_declared_unverified")}
    assert "never an independent reference" in listed["note"]

    w, mig = d.db.worker(), d.db.migration_engine()
    try:
        # ---- evaluation calculations: usable, and labelled for what they are ----------------------------------------
        with w.connect() as conn:
            q = measure.match_quality(conn, ev_set)
            ls = E.label_set(conn, ev_set)
            m = E.measure(conn, ev_set)
        assert (q["reference_class"], q["evidence_class"], q["status"]) == ("contributor_declared", "contributor_declared_unverified", "NOT_VERIFIED")
        assert all(c["status"] == "NOT_VERIFIED" and "not an independent reference" in c["reason"] for c in q["counties"])
        assert ls["evidence_class"] == "contributor_declared_unverified" and ls["evidence_status"].startswith("NOT ACCURACY EVIDENCE")
        assert m["status"].startswith("NOT ACCURACY EVIDENCE") and m["metrics"]["overall"]["labelled_pairs"] == 4
        calibration = E.calibrate(w, cal_set, candidates=[M.DEFAULT_CONFIG, LOOSE], actor="test")
        loose = M.config_sha256(M.canonical_config(LOOSE))
        evaluation = E.evaluate(w, ev_set, actor="test", config_sha256=loose, calibration_uid=calibration["calibration_uid"])
        for rec in (calibration, evaluation):
            assert rec["evidence_class"] == "contributor_declared_unverified" and rec["status"].startswith("NOT ACCURACY EVIDENCE")
        assert d.rows("SELECT DISTINCT evidence_class FROM match_evaluation UNION SELECT DISTINCT evidence_class FROM match_calibration") == [
            ("contributor_declared_unverified",)]
        # the worker cannot store the measurement as anything better
        with pytest.raises(DBAPIError, match="does not match the reference class .* is evidence of contributor_declared_unverified"), w.begin() as c:
            c.execute(text("""
                INSERT INTO match_evaluation (label_set_id, label_count, label_fingerprint, method_id, config_sha256, phase, metrics,
                                              evidence_class, actor)
                SELECT label_set_id, label_count, label_fingerprint, method_id, config_sha256, 'pre_calibration', metrics,
                       'real_reference', 'forged' FROM match_evaluation WHERE evaluation_uid = CAST(:e AS uuid)"""),
                      {"e": evaluation["evaluation_uid"]})

        # ---- configuration promotion: refused, for production, on the strength of these labels ----------------------
        before = _operating(d)
        with pytest.raises(E.EvaluationRefused, match="a production promotion rests on an independent real-world reference; "
                                                      f"label set {ev_set} is contributor_declared_unverified"):
            E.promote(mig, scope="production", config_sha256=loose, approval_ref=APPROVAL, approved_at="2026-12-05",
                      reason="evaluated on labels a contributor declared independent", evaluation_uid=evaluation["evaluation_uid"])
        assert _operating(d) == before and d.scalar("SELECT count(*) FROM match_config_promotion WHERE config_sha256 = :c", c=loose) == 0
        assert d.scalar("SELECT count(*) FROM match_validation WHERE independent_reference") == 0     # and no validation appeared
    finally:
        w.dispose()
        mig.dispose()


def test_no_field_a_contributor_controls_raises_the_authority_of_a_label_set(prod_capi, dprod):
    a, d = prod_capi, dprod
    content = _csv(evaluation_labels(d))
    base = _declared_independent(d.rid, "evaluation", "field-holdout")
    n_sets = d.scalar("SELECT count(*) FROM match_label_set")
    # declaration fields that do not exist, or values the contract does not know: rejected, nothing registered
    for change, code in (({"reference_authority": "real_reference"}, "unknown_declaration_field"),
                         ({"verified": True}, "unknown_declaration_field"),
                         ({"approved_by": "project owner"}, "unknown_declaration_field"),
                         ({"reference_class": "contributor_verified"}, "invalid_reference_class"),
                         ({"reference_class": "real_reference"}, "invalid_reference_class"),
                         ({"reference_class": "review_queue"}, "invalid_reference_class")):
        r = a.submit(content, {**base, **change})
        assert r.status_code == 202, r.text
        out = a.process(r.json()["submission_uid"])
        got = a.get(f"/v1/contributions/{r.json()['submission_uid']}").json()
        assert out["status"] == "rejected" and code in [x["code"] for x in got["reasons"]], (change, got)
    # the stored class is one the contributor cannot name: declaring it is not a way round the mapping
    r = a.submit(content, {**base, "reference_class": "contributor_declared"})
    assert a.process(r.json()["submission_uid"])["status"] == "rejected"
    # a column in the file that claims an authority is not part of the contract
    header = ["a_footprint_id", "b_footprint_id", "label", "labelled_by", "labelled_at", "evidence_ref", "reference_class"]
    rows = [[min(x["a_footprint_id"], x["b_footprint_id"]), max(x["a_footprint_id"], x["b_footprint_id"]), x["label"], "labeller-01",
             "2026-10-10T09:15:00+03:00", "SYNTHETIC", "independent_reference"] for x in evaluation_labels(d)]
    r = a.submit(label_csv(rows, header), base)
    assert a.process(r.json()["submission_uid"])["status"] == "rejected"
    assert d.scalar("SELECT count(*) FROM match_label_set") == n_sets and d.scalar("SELECT count(*) FROM contribution_dataset_version") == 0

    # the contributor credential WRITES two tables and nothing else (it reads like the API's read credential): it
    # cannot write, re-class or evaluate a label set, or promote anything
    done = _accept(a, content, base)
    label_set = done["dataset_version"]["available_to"]["label_set_id"]
    eng = contributor_engine(d.db)
    try:
        for sql in ("INSERT INTO match_label_set (label_set_id, run_no, reference_class, description, purpose) "
                    "VALUES ('forged.set', 1, 'independent_reference', 'x', 'independent_evaluation')",
                    f"UPDATE match_label_set SET reference_class = 'independent_reference' WHERE label_set_id = '{label_set}'",
                    "INSERT INTO match_evaluation (label_set_id, label_count, label_fingerprint, method_id, config_sha256, phase, "
                    "metrics, evidence_class, actor) SELECT label_set_id, 1, repeat('0', 64), 'x', repeat('0', 64), 'pre_calibration', "
                    "'{}', 'real_reference', 'x' FROM match_label_set LIMIT 1",
                    "INSERT INTO match_config_promotion (scope, action, method_id, config_sha256, approval_ref, approved_at, reason) "
                    "VALUES ('production', 'promote', 'x', repeat('0', 64), 'x', now(), 'forged')",
                    "DELETE FROM contribution_dataset_version"):
            with pytest.raises(DBAPIError, match="permission denied"), eng.begin() as c:
                c.execute(text(sql))
    finally:
        eng.dispose()
    # and the worker itself cannot re-class a set afterwards: label sets are append-only (no UPDATE privilege, and a
    # trigger behind it)
    w = d.db.worker()
    try:
        with pytest.raises(DBAPIError, match="permission denied|append-only"), w.begin() as c:
            c.execute(text("UPDATE match_label_set SET reference_class = 'independent_reference' WHERE label_set_id = :s"), {"s": label_set})
    finally:
        w.dispose()
    assert d.scalar("SELECT reference_class FROM match_label_set WHERE label_set_id = :s", s=label_set) == "contributor_declared"


def test_the_database_refuses_a_contributed_label_set_stored_as_an_independent_reference(prod_capi, dprod, monkeypatch):
    """The rule is the database's, not only the service's: a registration path that writes the DECLARED class (what
    the 0016 code did) cannot complete — the whole registration is rolled back and the failure is on record."""
    a, d = prod_capi, dprod
    monkeypatch.setitem(C.STORED_REFERENCE_CLASS, "independent_reference", "independent_reference")
    monkeypatch.setitem(C.REFERENCE_AUTHORITY, "independent_reference", "real_reference")
    content = _csv(evaluation_labels(d))
    r = a.submit(content, _declared_independent(d.rid, "evaluation", "field-holdout"))
    out = a.process(r.json()["submission_uid"])
    assert out["status"] == "error", out
    got = a.get(f"/v1/contributions/{r.json()['submission_uid']}").json()
    assert got["status"] == "pending" and got["dataset_version"] is None
    assert [e["event"] for e in got["events"]] == ["submitted", "processing_failed"]
    assert d.scalar("SELECT count(*) FROM match_label_set") == 0 and d.scalar("SELECT count(*) FROM match_label") == 0
    assert d.scalar("SELECT count(*) FROM contribution_dataset_version") == 0 and d.scalar("SELECT count(*) FROM dataset_generation "
                                                                                           "WHERE source_system = 'weespas_contribution'") == 0


def test_a_database_that_already_holds_a_self_declared_independent_set_is_covered_by_the_upgrade(cluster, new_twin, d_runs, keys,  # noqa: F811
                                                                                              monkeypatch):
    """BASELINE REPRODUCED, then closed. On a database at 0016 the registration writes the declared class — as the
    0016 code did — and the label set IS stored as `independent_reference`. After the upgrade to 0017 nothing was
    rewritten (the tables are append-only), and the set is nevertheless not an independent reference: not for a
    measurement, not for a promotion."""
    from .owner_decisions_support import D
    db = new_twin(target=16)
    d = D(db, d_runs, "production")
    d.import_run("a")                                                 # the artificial run, labelled real_data for this test
    monkeypatch.setitem(C.STORED_REFERENCE_CLASS, "independent_reference", "independent_reference")
    monkeypatch.setitem(C.REFERENCE_AUTHORITY, "independent_reference", "real_reference")
    a = ContributionApi(_Ops(d), keys, worker=False)
    try:
        subs = {}
        for role, key, labels in (("calibration", "field-calibration", calibration_labels(d)), ("evaluation", "field-holdout", evaluation_labels(d))):
            content = _csv(labels)
            r = a.submit(content, _declared_independent(d.rid, role, key), sha256=sha(content))
            assert a.process(r.json()["submission_uid"])["status"] == "accepted"
            subs[role] = d.scalar("SELECT label_set_id FROM contribution_dataset_version WHERE submission_uid = CAST(:u AS uuid)",
                                  u=r.json()["submission_uid"])
    finally:
        a.close()
    monkeypatch.undo()
    # the confirmed failure, as it stood at 0016: a contributor's word made an `independent_reference`
    assert d.rows("SELECT DISTINCT reference_class FROM match_label_set") == [("independent_reference",)]

    assert db.migrate() == [17]
    assert d.rows("SELECT DISTINCT reference_class FROM match_label_set") == [("independent_reference",)]          # history is not rewritten
    assert d.rows("SELECT DISTINCT twin_match_label_set_evidence_class(label_set_id) FROM match_label_set") == [
        ("contributor_declared_unverified",)]
    view = d.rows("SELECT reference_class, declared_reference_class, reference_authority FROM v_contribution_label_set WHERE label_role = 'evaluation'")
    assert view == [("independent_reference", "independent_reference", "contributor_declared_unverified")]
    w, mig = db.worker(), db.migration_engine()
    try:
        with w.connect() as conn:
            q = measure.match_quality(conn, subs["evaluation"])
        assert (q["reference_class"], q["evidence_class"], q["status"]) == ("independent_reference", "contributor_declared_unverified", "NOT_VERIFIED")
        cal = E.calibrate(w, subs["calibration"], candidates=[M.DEFAULT_CONFIG, LOOSE], actor="test")
        loose = M.config_sha256(M.canonical_config(LOOSE))
        ev = E.evaluate(w, subs["evaluation"], actor="test", config_sha256=loose, calibration_uid=cal["calibration_uid"])
        assert ev["evidence_class"] == "contributor_declared_unverified"
        with pytest.raises(DBAPIError, match="does not match the reference class .* is evidence of contributor_declared_unverified"), w.begin() as c:
            c.execute(text("""
                INSERT INTO match_evaluation (label_set_id, label_count, label_fingerprint, method_id, config_sha256, phase, metrics,
                                              evidence_class, actor)
                SELECT label_set_id, label_count, label_fingerprint, method_id, config_sha256, 'pre_calibration', metrics,
                       'real_reference', 'forged' FROM match_evaluation WHERE evaluation_uid = CAST(:e AS uuid)"""), {"e": ev["evaluation_uid"]})
        with pytest.raises(E.EvaluationRefused, match="a production promotion rests on an independent real-world reference"):
            E.promote(mig, scope="production", config_sha256=loose, approval_ref=APPROVAL, approved_at="2026-12-05",
                      reason="evaluated on labels a contributor declared independent", evaluation_uid=ev["evaluation_uid"])
    finally:
        w.dispose()
        mig.dispose()


def test_an_operators_own_label_set_keeps_its_class_and_the_contribution_class_cannot_be_created_by_hand(dprod):
    """The D-3 preparation path (evaluation.create_label_set) is unchanged: this boundary is about what a CONTRIBUTOR
    can make of a declaration, not about a future authorised verification (not designed here; D-3 is deferred)."""
    d = dprod
    w = d.db.worker()
    try:
        with pytest.raises(ValueError, match="reference_class is one of"):
            E.create_label_set(w, "manual.contributed", d.rid, reference_class="contributor_declared", purpose="independent_evaluation",
                               description="x")
        made = E.create_label_set(w, "manual.queue", d.rid, reference_class="review_queue", purpose="independent_evaluation",
                                  description="labels from the review queue (SYNTHETIC)")
        assert made["evidence_class"] == "review_queue_not_independent"
        assert d.scalar("SELECT twin_match_label_set_evidence_class('manual.queue')") == "review_queue_not_independent"
    finally:
        w.dispose()
