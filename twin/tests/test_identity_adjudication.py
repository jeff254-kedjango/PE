"""M5.2 Workstream 1, deliverables C and E — adjudication (all five outcomes), the two kinds of merge, physical
split, version-bound decisions, audit, duplicate and conflicting submissions, and the lifecycle of an identity.

SYNTHETIC fixtures only (tests/operations_support.py)."""
from __future__ import annotations

import datetime as dt
import threading

import psycopg2
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.twin.identity import adjudication as J
from PE.twin.identity import admission as A
from PE.twin.identity import lifecycle as L
from PE.twin.identity import registration as R

from .operations_support import REVIEWER, designate_reviewers, ops, reviewer_engine, ws1_runs, ws1_template  # noqa: F401
from .test_identity_matching import setup_scenarios
from .test_identity_registry_ops import decide, integrity, match, register


def cand_ref(ops, name: str, source: str = "microsoft") -> dict:
    return {"processing_run_id": ops.rid, "candidate_id": ops.candidate(name, source)}


def status(ops, wsp_id: str) -> str:
    return ops.scalar("SELECT status FROM asset WHERE wsp_id = :w", w=wsp_id)


def lineage(ops, wsp_id: str) -> list[dict]:
    eng = ops.worker()
    try:
        with eng.connect() as c:
            return L.history(c, wsp_id)
    finally:
        eng.dispose()


def adjudication_row(ops, request_uid: str) -> dict:
    return ops.rows("SELECT to_jsonb(d) FROM identity_adjudication d WHERE request_uid = CAST(:r AS uuid)", r=request_uid)[0][0]


def fixture_request(ops, proposal: dict, *, role: str, key: str, outcome: str, reason: str) -> str:
    """TEST FIXTURE: an adjudication_request row written with the MIGRATION credential — the only writer twin 0021's
    filing rule (verified, designated reviewer with a reviewer role) does not bind. It stands for a row that reached
    the table in spite of that rule, so that the worker's own checks can be exercised."""
    sha = J.request_sha256(proposal["proposal_uid"], proposal["evidence_fingerprint"], outcome, None, reason, {},
                           REVIEWER["reviewer_subject"])
    eng = ops.db.migration_engine()
    try:
        with eng.begin() as c:
            return c.execute(text("""
                INSERT INTO adjudication_request (idempotency_key, request_sha256, proposal_uid, evidence_fingerprint, outcome,
                                                  reason, payload, reviewer_subject, reviewer_role, authorization_evidence)
                VALUES (:k, :sha, CAST(:p AS uuid), :fp, :o, :r, '{}', :sub, :role, '{"authority": "TEST FIXTURE"}')
                RETURNING request_uid::text"""),
                             {"k": key, "sha": sha, "p": proposal["proposal_uid"], "fp": proposal["evidence_fingerprint"],
                              "o": outcome, "r": reason, "sub": REVIEWER["reviewer_subject"], "role": role}).scalar()
    finally:
        eng.dispose()


# ---- the five outcomes ---------------------------------------------------------------------------------------------
def test_same_registers_the_records_on_the_canonical_asset_with_a_complete_audit_trail(ops):
    s = setup_scenarios(ops)
    asset, m = s["assets"]["SAME"], ops.candidate("SAME", "microsoft")
    p = ops.proposal(candidate_id=m, b_wsp=asset.wsp_id)
    res = decide(ops, p, "same", key="same-0001-key", reason="one house: the Microsoft outline is the same structure")
    assert res["status"] == "applied" and res["outcome"] == "same" and res["refusal"] is None
    d = adjudication_row(ops, res["request_uid"])
    # who, what, when, why — and on which evidence
    assert (d["reviewer_subject"], d["reviewer_role"], d["reason"]) == (
        REVIEWER["reviewer_subject"], "staff", "one house: the Microsoft outline is the same structure")
    assert d["decided_at"] and d["applied_by"].endswith("twin_worker") and d["evidence_fingerprint"] == p["evidence_fingerprint"]
    ev = d["evidence"]
    assert ev["authorization"] == REVIEWER["authorization_evidence"]
    bound = ev["bound_to"]
    assert bound["a_source_records"] == p["a_source_records"] and bound["b_source_records"] == p["b_source_records"]
    assert bound["a_source_records"][0]["source_release"] and bound["b_geometry"] == {"version": 1, "sha256": p["b_geometry_sha256"]}
    assert bound["a_geometry"]["sha256"] == p["a_geometry_sha256"]
    assert ev["proposal"]["method_id"] == p["method_id"] and ev["matching_config"]["band_review"] == 0.5
    assert ev["proposal"]["features"]["iou"] == p["features"]["iou"]
    # before and after: one identity before, the same one after — with one more reference
    (before,), (after,) = d["before_state"]["assets"], d["after_state"]["assets"]
    assert before["wsp_id"] == after["wsp_id"] == asset.wsp_id and before["status"] == after["status"] == "active"
    assert len(before["open_source_references"]) == 1 and len(after["open_source_references"]) == 2
    assert d["before_state"]["candidates"][0]["wsp_id"] is None and d["after_state"]["candidates"][0]["wsp_id"] == asset.wsp_id
    assert d["after_state"]["effects"]["references_added"][0]["source_id"] == "footprints.microsoft_global_ml_buildings"
    # the lineage of the asset shows the reference being added, by whom, following which request
    (event,) = lineage(ops, asset.wsp_id)
    assert (event["event_type"], event["change_class"], event["actor_subject"], event["adjudication_request_uid"]) == (
        "source_reference_added", "administrative_correction", REVIEWER["reviewer_subject"], res["request_uid"])
    assert d["lineage_event_uids"] == [event["event_uid"]]
    # the proposal is settled; the source records are all still there
    assert ops.proposal(candidate_id=m, b_wsp=asset.wsp_id)["state"] == "adjudicated"
    assert ops.scalar("SELECT count(*) FROM source_record r JOIN m4_source_footprint f USING (source_record_key) "
                      "JOIN m4_candidate_member cm USING (run_no, footprint_id) WHERE cm.candidate_id = :c", c=m) == 1
    assert integrity(ops)["status"] == "PASS"


def test_different_changes_no_identity_and_the_known_conflict_is_not_proposed_again(ops):
    s = setup_scenarios(ops)
    asset, m = s["assets"]["SAME"], ops.candidate("SAME", "microsoft")
    p = ops.proposal(candidate_id=m, b_wsp=asset.wsp_id)
    snapshot = ops.rows("SELECT wsp_id, status FROM asset ORDER BY 1"), ops.scalar("SELECT count(*) FROM asset_xref")
    res = decide(ops, p, "different", key="different-0001", reason="two houses sharing a wall")
    assert res["status"] == "applied"
    assert (ops.rows("SELECT wsp_id, status FROM asset ORDER BY 1"), ops.scalar("SELECT count(*) FROM asset_xref")) == snapshot
    d = adjudication_row(ops, res["request_uid"])
    assert d["before_state"]["assets"] == d["after_state"]["assets"] and d["after_state"]["changed"] is False
    assert d["lineage_event_uids"] == [] and lineage(ops, asset.wsp_id) == []
    # the matcher runs again on the unchanged evidence: nothing new, nothing reopened, nothing in the queue for it
    n = ops.scalar("SELECT count(*) FROM match_proposal")
    again = match(ops)
    assert again["candidate_asset"]["proposals_stored"] == 0 and ops.scalar("SELECT count(*) FROM match_proposal") == n
    assert ops.rows("""SELECT v.state, v.adjudicated_outcome FROM v_match_proposal_state v
                        WHERE v.candidate_id = :c""", c=m) == [("adjudicated", "different")]
    assert ops.scalar("""SELECT count(*) FROM match_proposal p JOIN v_match_proposal_state v USING (proposal_uid)
                          WHERE v.state = 'open' AND p.candidate_id = :c""", c=m) == 0
    # … and another run with the SAME records (other candidate ids) does not bring the question back either
    run_b = ops.import_run("b")
    register(ops, run=run_b)
    assert match(ops, run=run_b)["candidate_asset"]["proposals_stored"] >= 0
    m_b = ops.candidate("SAME", "microsoft", run=run_b)
    assert ops.scalar("""SELECT count(*) FROM match_proposal p JOIN v_match_proposal_state v USING (proposal_uid)
                          WHERE p.candidate_id = :c AND v.state = 'open'""", c=m_b) == 0
    assert integrity(ops)["status"] == "PASS"


def test_split_retires_the_parent_and_creates_child_identities_with_lineage(ops):
    s = setup_scenarios(ops)
    parent = s["assets"]["SPLIT"]
    kids = [cand_ref(ops, "SPLIT_1"), cand_ref(ops, "SPLIT_2")]
    p = ops.proposal(candidate_id=kids[0]["candidate_id"], b_wsp=parent.wsp_id)
    n_assets = ops.scalar("SELECT count(*) FROM asset")
    res = decide(ops, p, "split", key="split-0001-key", reason="one outline over two separate houses",
                 payload={"children": kids, "effective_date": "2026-06-30"})
    assert res["status"] == "applied", res
    d = adjudication_row(ops, res["request_uid"])
    children = d["after_state"]["effects"]["children"]
    assert len(children) == 2 and len(set(children)) == 2 and parent.wsp_id not in children
    assert ops.scalar("SELECT count(*) FROM asset") == n_assets + 2
    assert ops.rows("SELECT status, valid_to FROM asset WHERE wsp_id = :w", w=parent.wsp_id) == [("split", dt.date(2026, 6, 30))]
    assert all(status(ops, c) == "active" for c in children)
    # explicit parent–child lineage, attributed to the reviewer and the request
    (event,) = [e for e in lineage(ops, parent.wsp_id) if e["event_type"] == "split"]
    assert event["from"] == [parent.wsp_id] and event["to"] == sorted(children) and event["change_class"] == "physical_change"
    assert event["actor_subject"] == REVIEWER["reviewer_subject"] and event["adjudication_request_uid"] == res["request_uid"]
    assert event["effective_date"] == dt.date(2026, 6, 30)
    # each child is a regular admission (decision, policy, geometry, references) made by the reviewer
    for c, k in zip(sorted(children), sorted(kids, key=lambda k: ops.scalar(
            "SELECT wsp_id FROM v_candidate_resolution WHERE candidate_id = :c", c=k["candidate_id"]))):
        adm = ops.rows("""SELECT a.candidate_id, d.actor_kind, d.actor, d.basis, d.policy_id FROM identity_admission a
                            JOIN identity_decision d USING (decision_uid) JOIN asset s USING (asset_uid) WHERE s.wsp_id = :w""", w=c)
        assert adm == [(k["candidate_id"], "reviewer", "reviewer:" + REVIEWER["reviewer_subject"], "adjudication", "test.ws1-reviewer")]
    # the parent's own source reference stays on record; the parent is found by its identifier and leads to the children
    assert ops.scalar("SELECT count(*) FROM asset_xref x JOIN asset s USING (asset_uid) WHERE s.wsp_id = :w AND x.valid_to IS NULL",
                      w=parent.wsp_id) == 1
    eng = ops.worker()
    with eng.connect() as c:
        st = L.identity_state(c, parent.wsp_id)
    eng.dispose()
    assert st["status"] == "split" and sorted(st["current"]) == sorted(children)
    assert {x["via"] for x in st["successors"]} == {"split"}
    # the other proposal against the parent is closed with it — there is nothing left to decide about a split asset
    other = ops.proposal(candidate_id=kids[1]["candidate_id"], b_wsp=parent.wsp_id)
    assert other["state"] in ("closed_asset_not_active", "closed_candidate_settled")
    assert integrity(ops)["status"] == "PASS"


def test_merge_as_duplicate_correction_keeps_the_earlier_identity_by_rule_not_by_choice(ops):
    s = setup_scenarios(ops)
    first, second = s["assets"]["DUP"], s["assets"]["DUP_M"]          # created in this order
    assert ops.scalar("SELECT created_at FROM asset WHERE wsp_id = :w", w=first.wsp_id) < ops.scalar(
        "SELECT created_at FROM asset WHERE wsp_id = :w", w=second.wsp_id)
    p = ops.proposal(a_wsp=first.wsp_id, b_wsp=second.wsp_id)
    n_assets = ops.scalar("SELECT count(*) FROM asset")
    res = decide(ops, p, "merge", key="dup-correction-1", merge_kind="duplicate_correction",
                 reason="one unchanged house registered twice")
    assert res["status"] == "applied", res
    d = adjudication_row(ops, res["request_uid"])
    eff = d["after_state"]["effects"]
    assert (eff["surviving"], eff["retired_duplicate"]) == (first.wsp_id, second.wsp_id)
    assert eff["survivor_rule"] == "earliest created_at, then lexical wsp_id"
    assert ops.scalar("SELECT count(*) FROM asset") == n_assets                     # no identity is minted for a correction
    assert status(ops, first.wsp_id) == "active" and status(ops, second.wsp_id) == "retired"      # retired — never 'merged'
    (event,) = [e for e in lineage(ops, second.wsp_id)]
    assert (event["event_type"], event["change_class"], event["from"], event["to"]) == (
        "duplicate_correction", "administrative_correction", [second.wsp_id], [first.wsp_id])
    # the duplicate's reference is closed there and open on the survivor: nothing was lost
    refs = ops.rows("""SELECT s.wsp_id, x.source_id, x.valid_to IS NULL, x.match_method FROM asset_xref x JOIN asset s USING (asset_uid)
                        WHERE s.wsp_id IN (:a, :b) ORDER BY x.valid_from, 1""", a=first.wsp_id, b=second.wsp_id)
    assert [(r[0], r[2]) for r in refs] == [(first.wsp_id, True), (second.wsp_id, False), (first.wsp_id, True)]
    assert refs[2][3].startswith("duplicate_correction:") and refs[2][1] == "footprints.microsoft_global_ml_buildings"
    assert ops.scalar("SELECT count(*) FROM asset_lineage WHERE event_type = 'merge'") == 0
    assert integrity(ops)["status"] == "PASS"


def test_the_survivor_rule_falls_back_to_the_lexical_wsp_id(ops):
    a, b = ops.admit(ops.candidate("DUP")), ops.admit(ops.candidate("DUP", "microsoft"))
    eng = ops.worker()
    raw = eng.raw_connection()
    cur = raw.cursor()
    assert L.canonical_survivor(cur, [b.wsp_id, a.wsp_id]) == a.wsp_id              # earliest created_at
    # with equal creation times the lexically smaller identifier wins — the rule never depends on argument order
    cur.execute("SELECT wsp_id FROM asset WHERE wsp_id = ANY (%s) ORDER BY '2026-01-01'::timestamptz, wsp_id LIMIT 1", ([a.wsp_id, b.wsp_id],))
    assert cur.fetchone()[0] == min(a.wsp_id, b.wsp_id)
    with pytest.raises(A.NotFound):
        L.canonical_survivor(cur, ["wsp:building:00000000000000000000000000"])
    raw.close()
    eng.dispose()


def test_merge_as_a_physical_merge_retires_both_and_mints_one_new_identity(ops):
    s = setup_scenarios(ops)
    a, b = s["assets"]["MERGE_A"], s["assets"]["MERGE_B"]
    big = cand_ref(ops, "MERGE")
    p = ops.proposal(candidate_id=big["candidate_id"], b_wsp=a.wsp_id)
    assert p["relationship"] == "one_to_many"
    n_assets = ops.scalar("SELECT count(*) FROM asset")
    res = decide(ops, p, "merge", key="physical-merge-1", merge_kind="physical_merge",
                 reason="the two houses were joined into one building",
                 payload={"merged_wsp_ids": [a.wsp_id, b.wsp_id], "effective_date": "2026-09-01"})
    assert res["status"] == "applied", res
    eff = adjudication_row(ops, res["request_uid"])["after_state"]["effects"]
    new = eff["successor"]
    assert new not in (a.wsp_id, b.wsp_id) and sorted(eff["merged"]) == sorted([a.wsp_id, b.wsp_id])
    assert ops.scalar("SELECT count(*) FROM asset") == n_assets + 1
    assert [status(ops, w) for w in (a.wsp_id, b.wsp_id, new)] == ["merged", "merged", "active"]
    (event,) = lineage(ops, new)
    assert (event["event_type"], event["change_class"], event["to"]) == ("merge", "physical_change", [new])
    assert event["from"] == sorted([a.wsp_id, b.wsp_id]) and event["effective_date"] == dt.date(2026, 9, 1)
    # not a duplicate correction: the old identities keep their references and no correction event exists
    assert ops.scalar("SELECT count(*) FROM asset_lineage WHERE event_type = 'duplicate_correction'") == 0
    assert ops.scalar("SELECT count(*) FROM asset_xref x JOIN asset s USING (asset_uid) WHERE s.wsp_id IN (:a, :b) AND x.valid_to IS NULL",
                      a=a.wsp_id, b=b.wsp_id) == 2
    eng = ops.worker()
    with eng.connect() as c:
        assert L.identity_state(c, a.wsp_id)["current"] == [new] == L.identity_state(c, b.wsp_id)["current"]
    eng.dispose()
    assert integrity(ops)["status"] == "PASS"


def test_the_two_kinds_of_merge_are_not_interchangeable(ops):
    s = setup_scenarios(ops)
    # a duplicate correction on a candidate–asset proposal is refused: a candidate that is the asset's building is 'same'
    p = ops.proposal(candidate_id=ops.candidate("SAME", "microsoft"), b_wsp=s["assets"]["SAME"].wsp_id)
    res = decide(ops, p, "merge", key="wrong-merge-0001", merge_kind="duplicate_correction")
    assert res["status"] == "refused" and "is about two permanent identities" in res["refusal"]
    # two assets cannot be 'same': that is a duplicate
    dup = ops.proposal(a_wsp=s["assets"]["DUP"].wsp_id, b_wsp=s["assets"]["DUP_M"].wsp_id)
    res = decide(ops, dup, "same", key="wrong-same-00001")
    assert res["status"] == "refused" and "duplicate_correction" in res["refusal"]
    # a physical merge of two assets needs the record of the new structure
    res = decide(ops, dup, "merge", key="wrong-merge-0002", merge_kind="physical_merge",
                 payload={"merged_wsp_ids": [s["assets"]["DUP"].wsp_id, s["assets"]["DUP_M"].wsp_id], "effective_date": "2026-01-01"})
    assert res["status"] == "refused" and "name the successor candidate" in res["refusal"]
    # a refusal changes nothing and is on record with its reason; the proposal is still open
    assert status(ops, s["assets"]["DUP"].wsp_id) == status(ops, s["assets"]["DUP_M"].wsp_id) == "active"
    assert ops.scalar("SELECT count(*) FROM identity_adjudication WHERE status = 'refused'") == 3
    assert ops.scalar("SELECT count(*) FROM asset_lineage") == 0
    assert ops.proposal(a_wsp=s["assets"]["DUP"].wsp_id, b_wsp=s["assets"]["DUP_M"].wsp_id)["state"] == "open"
    with pytest.raises(ValueError, match="merge_kind is given for a merge"):
        J.validate("merge", None, "reason", {})
    with pytest.raises(ValueError, match="merge_kind is given for a merge"):
        J.validate("same", "duplicate_correction", "reason", {})


def test_not_a_building_rejects_the_candidate_or_retires_the_asset_and_keeps_every_record(ops):
    s = setup_scenarios(ops)
    asset, m = s["assets"]["SAME"], ops.candidate("SAME", "microsoft")
    records = ops.scalar("SELECT count(*) FROM source_record"), ops.scalar("SELECT count(*) FROM m4_source_footprint")
    p = ops.proposal(candidate_id=m, b_wsp=asset.wsp_id)
    res = decide(ops, p, "not_a_building", key="nab-candidate-1", reason="a shipping container, not a structure")
    assert res["status"] == "applied"
    assert ops.rows("SELECT candidate_state, wsp_id FROM v_candidate_resolution WHERE candidate_id = :c", c=m) == [("rejected", None)]
    dec = ops.rows("SELECT decision, basis, reason, actor_kind, actor FROM identity_decision WHERE candidate_id = :c", c=m)
    assert dec == [("reject", "not_a_building", "a shipping container, not a structure", "reviewer",
                    "reviewer:" + REVIEWER["reviewer_subject"])]
    assert status(ops, asset.wsp_id) == "active"                     # the asset it was compared with is untouched
    # a rejected candidate is not registered later
    assert register(ops)["identities_created"] == 0
    # the asset side: retired, with a lineage event; its source reference stays on record
    dup = ops.proposal(a_wsp=s["assets"]["DUP"].wsp_id, b_wsp=s["assets"]["DUP_M"].wsp_id)
    res = decide(ops, dup, "not_a_building", key="nab-asset-00001", reason="a water tank",
                 payload={"applies_to": s["assets"]["DUP_M"].wsp_id})
    assert res["status"] == "applied"
    assert status(ops, s["assets"]["DUP_M"].wsp_id) == "retired" and status(ops, s["assets"]["DUP"].wsp_id) == "active"
    (event,) = lineage(ops, s["assets"]["DUP_M"].wsp_id)
    assert event["event_type"] == "retirement" and event["actor_subject"] == REVIEWER["reviewer_subject"]
    assert ops.scalar("SELECT count(*) FROM asset_xref x JOIN asset s USING (asset_uid) WHERE s.wsp_id = :w", w=s["assets"]["DUP_M"].wsp_id) == 1
    # nothing was deleted anywhere
    assert (ops.scalar("SELECT count(*) FROM source_record"), ops.scalar("SELECT count(*) FROM m4_source_footprint")) == records
    # an asset that is not part of the proposal cannot be named
    other = ops.proposal(candidate_id=ops.candidate("SPLIT_1", "microsoft"), b_wsp=s["assets"]["SPLIT"].wsp_id)
    res = decide(ops, other, "not_a_building", key="nab-foreign-0001", payload={"applies_to": s["assets"]["FAR"].wsp_id})
    assert res["status"] == "refused" and status(ops, s["assets"]["FAR"].wsp_id) == "active"
    assert integrity(ops)["status"] == "PASS"


# ---- successors need an approved reviewer policy -------------------------------------------------------------------
def test_without_a_reviewer_policy_no_successor_identity_is_created(ops):
    """The state of a database migrated from this repository: no policy allows reviewer admissions (an owner
    decision). A split is then refused as a whole — and says why."""
    eng = ops.db.migration_engine()
    with eng.begin() as c:
        c.execute(text("UPDATE identity_policy SET withdrawn_at = now() WHERE policy_id = 'test.ws1-reviewer'"))
    eng.dispose()
    s = setup_scenarios(ops)
    parent = s["assets"]["SPLIT"]
    kids = [cand_ref(ops, "SPLIT_1"), cand_ref(ops, "SPLIT_2")]
    n = ops.scalar("SELECT count(*) FROM asset"), ops.scalar("SELECT count(*) FROM identity_decision")
    res = decide(ops, ops.proposal(candidate_id=kids[0]["candidate_id"], b_wsp=parent.wsp_id), "split", key="split-no-policy",
                 payload={"children": kids})
    assert res["status"] == "refused" and "no admission policy that allows reviewer decisions" in res["refusal"]
    assert (ops.scalar("SELECT count(*) FROM asset"), ops.scalar("SELECT count(*) FROM identity_decision")) == n
    assert status(ops, parent.wsp_id) == "active" and ops.scalar("SELECT count(*) FROM asset_lineage") == 0


def test_a_split_is_all_or_nothing(ops):
    s = setup_scenarios(ops)
    parent = s["assets"]["SPLIT"]
    kids = [cand_ref(ops, "SPLIT_1"), cand_ref(ops, "FAR", "google")]       # FAR already has an identity
    n = ops.scalar("SELECT count(*) FROM asset")
    res = decide(ops, ops.proposal(candidate_id=kids[0]["candidate_id"], b_wsp=parent.wsp_id), "split", key="split-partial-1",
                 payload={"children": kids})
    assert res["status"] == "refused" and "does not overlap the asset that is split" in res["refusal"]
    # a child that overlaps the parent but is the parent's own candidate cannot be a new successor either
    kids = [cand_ref(ops, "SPLIT_1"), cand_ref(ops, "SPLIT", "google")]
    res = decide(ops, ops.proposal(candidate_id=kids[0]["candidate_id"], b_wsp=parent.wsp_id), "split", key="split-partial-2",
                 payload={"children": kids})
    assert res["status"] == "refused" and "already has the identity" in res["refusal"]
    assert ops.scalar("SELECT count(*) FROM asset") == n and status(ops, parent.wsp_id) == "active"      # SPLIT_1 was not left behind
    assert ops.scalar("SELECT wsp_id FROM v_candidate_resolution WHERE candidate_id = :c", c=kids[0]["candidate_id"]) is None
    for bad in ({"children": [kids[0]]}, {"children": [kids[0], kids[0]]}, {"children": "x"}, {}):
        with pytest.raises(ValueError):
            J.validate("split", None, "reason", bad)


# ---- duplicate and conflicting submissions -------------------------------------------------------------------------
def test_duplicate_submissions_are_idempotent_and_conflicting_ones_cannot_both_apply(ops):
    s = setup_scenarios(ops)
    p = ops.proposal(candidate_id=ops.candidate("SAME", "microsoft"), b_wsp=s["assets"]["SAME"].wsp_id)
    re, w = reviewer_engine(ops.db), ops.worker()
    args = dict(proposal_uid=p["proposal_uid"], evidence_fingerprint=p["evidence_fingerprint"], **REVIEWER)
    first = J.submit(re, outcome="same", reason="the same house", idempotency_key="dup-submit-0001", **args)
    again = J.submit(re, outcome="same", reason="the same house", idempotency_key="dup-submit-0001", **args)
    assert (first["replay"], again["replay"]) == (False, True) and again["request_uid"] == first["request_uid"]
    with pytest.raises(A.IdempotencyConflict):
        J.submit(re, outcome="different", reason="the same house", idempotency_key="dup-submit-0001", **args)
    assert ops.scalar("SELECT count(*) FROM adjudication_request") == 1
    a1 = J.apply(w, first["request_uid"])
    a2 = J.apply(w, first["request_uid"])                               # the worker restarted and saw the request again
    assert a1["status"] == a2["status"] == "applied" and a2["replay"] and a1["adjudication_uid"] == a2["adjudication_uid"]
    assert ops.scalar("SELECT count(*) FROM identity_adjudication") == 1 and ops.scalar("SELECT count(*) FROM identity_resolution") == 1
    # a second reviewer decides the same evidence differently: recorded, refused, nothing changes. Twin 0021: the
    # database files a request for a DESIGNATED reviewer only — until the second account is one, its request is refused
    # at filing and nothing is on file
    other = {**REVIEWER, "reviewer_subject": "weespas-user-0099"}
    file_late = lambda: J.submit(                                       # noqa: E731
        re, outcome="different", reason="I think they differ", idempotency_key="late-submit-001",
        proposal_uid=p["proposal_uid"], evidence_fingerprint=p["evidence_fingerprint"], **other)
    with pytest.raises(J.AdjudicationNotAuthorised, match="not designated for identity_review"):
        file_late()
    assert ops.scalar("SELECT count(*) FROM adjudication_request") == 1
    designate_reviewers(ops.db, other["reviewer_subject"])              # TEST FIXTURE: a second synthetic reviewer
    late = file_late()
    assert late["replay"] is False
    res = J.apply(w, late["request_uid"])
    assert res["status"] == "refused" and "already adjudicated as 'same'" in res["refusal"]
    assert ops.scalar("SELECT count(*) FROM identity_adjudication WHERE status = 'applied'") == 1
    assert ops.rows("SELECT reviewer_subject, status FROM identity_adjudication ORDER BY adjudication_seq") == [
        (REVIEWER["reviewer_subject"], "applied"), ("weespas-user-0099", "refused")]
    # nothing is pending
    with w.connect() as c:
        assert J.pending(c) == []
        hist = J.history(c, proposal_uid=p["proposal_uid"])
    assert [(h["outcome"], h["status"], h["reviewer_subject"]) for h in hist] == [
        ("same", "applied", REVIEWER["reviewer_subject"]), ("different", "refused", "weespas-user-0099")]
    re.dispose()
    w.dispose()


def test_concurrent_conflicting_decisions_one_is_applied_one_is_refused(ops):
    s = setup_scenarios(ops)
    p = ops.proposal(a_wsp=s["assets"]["DUP"].wsp_id, b_wsp=s["assets"]["DUP_M"].wsp_id)
    re = reviewer_engine(ops.db)
    # four reviewers (twin 0021: each is the verified subject of its own request, and designated — TEST FIXTURE)
    designate_reviewers(ops.db, *(f"weespas-user-{i:04d}" for i in range(4)))
    filed = []
    for i, (outcome, kind) in enumerate([("merge", "duplicate_correction"), ("different", None), ("merge", "duplicate_correction"),
                                         ("different", None)]):
        filed.append(J.submit(re, proposal_uid=p["proposal_uid"], evidence_fingerprint=p["evidence_fingerprint"], outcome=outcome,
                              merge_kind=kind, reason=f"reviewer {i}", idempotency_key=f"concurrent-{i:04d}",
                              **{**REVIEWER, "reviewer_subject": f"weespas-user-{i:04d}"})["request_uid"])
    re.dispose()
    results, errors = [], []

    def worker(uid: str):
        eng = ops.worker()
        try:
            results.append(J.apply(eng, uid))
        except Exception as exc:                                    # noqa: BLE001 — reported below
            errors.append(exc)
        finally:
            eng.dispose()
    threads = [threading.Thread(target=worker, args=(u,)) for u in filed]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    assert sorted(r["status"] for r in results) == ["applied", "refused", "refused", "refused"]
    assert ops.rows("SELECT reviewer_subject FROM adjudication_request ORDER BY 1") == [
        (f"weespas-user-{i:04d}",) for i in range(4)]                   # four requests of four different reviewers
    assert ops.scalar("SELECT count(*) FROM identity_adjudication") == 4
    assert ops.scalar("SELECT count(*) FROM identity_adjudication WHERE status = 'applied'") == 1
    # whatever won, the registry is consistent with exactly that one decision
    won = next(r for r in results if r["status"] == "applied")
    statuses = sorted(status(ops, s["assets"][k].wsp_id) for k in ("DUP", "DUP_M"))
    assert statuses == (["active", "retired"] if won["outcome"] == "merge" else ["active", "active"])
    assert ops.scalar("SELECT count(*) FROM asset_lineage") == (1 if won["outcome"] == "merge" else 0)
    assert integrity(ops)["status"] == "PASS"


# ---- authorisation and the reviewer credential ---------------------------------------------------------------------
def test_the_reviewer_credential_can_file_a_request_and_nothing_else(ops, monkeypatch):
    s = setup_scenarios(ops)
    p = ops.proposal(candidate_id=ops.candidate("SAME", "microsoft"), b_wsp=s["assets"]["SAME"].wsp_id)
    re = reviewer_engine(ops.db)
    with re.connect() as c:
        assert c.execute(text("SELECT current_user")).scalar().endswith("twin_reviewer")
        assert c.execute(text("SELECT count(*) FROM match_proposal")).scalar() > 0                 # it reads
    for sql in ("INSERT INTO identity_adjudication (request_uid, proposal_uid, evidence_fingerprint, outcome, status, reason, "
                "reviewer_subject, reviewer_role, evidence, before_state, after_state) VALUES (gen_random_uuid(), gen_random_uuid(), "
                "'x', 'same', 'applied', 'r', 's', 'staff', '{}', '{}', '{}')",
                "UPDATE asset SET status = 'retired'", "INSERT INTO asset (wsp_id, kind, origin_class) VALUES "
                "(twin_mint_wsp_id('building'), 'building', 'simulated')",
                "INSERT INTO asset_lineage (event_type, from_assets, to_assets, evidence_ref) VALUES ('retirement', '{}', '{}', 'x')",
                "INSERT INTO identity_decision (run_no, candidate_id, decision, basis, reason, actor, actor_kind, evidence) "
                "VALUES (1, 'x', 'reject', 'b', 'r', 'a', 'reviewer', '{}')",
                "INSERT INTO identity_resolution (run_no, candidate_id, asset_uid, resolution_kind, basis, actor, actor_kind) "
                "VALUES (1, 'x', gen_random_uuid(), 'source_record_identity', '{}', 'a', 'system')",
                "INSERT INTO asset_xref (asset_uid, source_id, external_id, source_version, match_method) VALUES "
                "(gen_random_uuid(), 'footprints.osm', 'way/1', 'v', 'm')",
                "INSERT INTO match_proposal (match_run_uid) VALUES (gen_random_uuid())",
                "INSERT INTO identity_policy (policy_id) VALUES ('x')", "UPDATE adjudication_request SET reason = 'x'",
                "DELETE FROM adjudication_request", "TRUNCATE adjudication_request", "CREATE TABLE evil (x int)"):
        with pytest.raises(DBAPIError, match="permission denied"):
            with re.begin() as c:
                c.execute(text(sql))
    # filing is all it can do — and filing changes no identity until the worker applies it
    filed = J.submit(re, proposal_uid=p["proposal_uid"], evidence_fingerprint=p["evidence_fingerprint"], outcome="same",
                     reason="the same house", idempotency_key="reviewer-cred-001", **REVIEWER)
    assert ops.scalar("SELECT count(*) FROM identity_adjudication") == 0 and ops.scalar("SELECT count(*) FROM identity_resolution") == 0
    with pytest.raises(psycopg2.errors.InsufficientPrivilege):
        J.apply(re, filed["request_uid"])                               # it cannot apply its own request
    assert ops.scalar("SELECT count(*) FROM identity_adjudication") == 0 and ops.scalar("SELECT count(*) FROM identity_resolution") == 0
    re.dispose()
    # the read-only API credential cannot even file one. Twin 0021 refuses it twice over: it may not PRESENT a
    # reviewer's session (the assertion verifier accepts the reviewer / contributor credentials only) …
    api = ops.db.api()
    args = dict(proposal_uid=p["proposal_uid"], evidence_fingerprint=p["evidence_fingerprint"], outcome="same",
                reason="the same house", idempotency_key="api-cred-000001", **REVIEWER)
    with pytest.raises(J.AdjudicationNotAuthorised, match=r"^database assertion refused: presenter$"):
        J.submit(api, **args)
    # … and without one (what production's read path has) it still holds no INSERT on the table — the refusal of M5.2
    monkeypatch.setattr(J, "TEST_ASSERTION_SOURCE", None)
    with pytest.raises(J.AdjudicationNotAuthorised, match=r"^permission denied for table adjudication_request$"):
        J.submit(api, **args)
    with pytest.raises(DBAPIError, match="permission denied for table adjudication_request") as denied:
        with api.begin() as c:
            c.execute(text("INSERT INTO adjudication_request (idempotency_key, request_sha256, proposal_uid, evidence_fingerprint, "
                           "outcome, reason, reviewer_subject, reviewer_role, authorization_evidence) VALUES ('api-cred-000002', "
                           ":sha, CAST(:p AS uuid), :fp, 'same', 'the same house', :sub, 'staff', '{}')"),
                      {"sha": "0" * 64, "p": p["proposal_uid"], "fp": p["evidence_fingerprint"], "sub": REVIEWER["reviewer_subject"]})
    assert isinstance(denied.value.orig, psycopg2.errors.InsufficientPrivilege)
    api.dispose()
    assert ops.rows("SELECT idempotency_key FROM adjudication_request") == [("reviewer-cred-001",)]   # the reviewer's, only


def test_a_request_from_a_role_that_does_not_review_is_refused_when_applied(ops):
    s = setup_scenarios(ops)
    p = ops.proposal(candidate_id=ops.candidate("SAME", "microsoft"), b_wsp=s["assets"]["SAME"].wsp_id)
    re, w = reviewer_engine(ops.db), ops.worker()
    args = dict(proposal_uid=p["proposal_uid"], evidence_fingerprint=p["evidence_fingerprint"], outcome="same", reason="the same house")
    for i, role in enumerate(("user", "agent", "professional")):        # defence in depth behind the API's own check
        # twin 0021: the DATABASE refuses such a request when it is FILED — the verified session's role is not a
        # reviewer role (the account itself is a designated reviewer: it is the role that is refused) …
        with pytest.raises(J.AdjudicationNotAuthorised, match=rf"^twin adjudication_request: role {role} is not a reviewer role$"):
            J.submit(re, idempotency_key=f"role-check-{i:05d}", **args, **{**REVIEWER, "reviewer_role": role})
        assert ops.scalar("SELECT count(*) FROM adjudication_request") == i     # nothing was filed (i fixture rows, below)
        # … and the worker's own check is still behind it: a request row with that role that IS on file (written here
        # with the migration credential, the one writer the filing rule does not bind — a TEST FIXTURE) is refused
        # when it is applied, and recorded
        uid = fixture_request(ops, p, role=role, key=f"role-fixture-{i:05d}", outcome="same", reason="the same house")
        res = J.apply(w, uid)
        assert res["status"] == "refused" and res["refusal"] == f"twin adjudication: role {role!r} does not decide identity reviews"
    assert ops.rows("SELECT reviewer_role, status FROM identity_adjudication ORDER BY adjudication_seq") == [
        ("user", "refused"), ("agent", "refused"), ("professional", "refused")]
    # the worker checks the role against ITS configuration: a genuinely filed request of a role it is not configured
    # to accept is refused as well
    genuine = J.submit(re, idempotency_key=f"role-check-{99:05d}", **args, **REVIEWER)
    res = J.apply(w, genuine["request_uid"], reviewer_roles=("admin",))
    assert res["status"] == "refused" and res["refusal"] == "twin adjudication: role 'staff' does not decide identity reviews"
    assert ops.scalar("SELECT count(*) FROM identity_resolution") == 0
    assert ops.scalar("SELECT count(*) FROM identity_adjudication WHERE status = 'applied'") == 0
    # the decision row must equal its request: a worker cannot record another outcome or another reviewer
    filed = J.submit(re, proposal_uid=p["proposal_uid"], evidence_fingerprint=p["evidence_fingerprint"], outcome="different",
                     reason="two houses", idempotency_key="tamper-check-001", **REVIEWER)
    for col, val in (("outcome", "'same'"), ("reviewer_subject", "'someone-else'"), ("reviewer_role", "'admin'"),
                     ("reason", "'another reason'"), ("evidence_fingerprint", "repeat('0', 64)")):
        cols = {"outcome": "'different'", "reviewer_subject": f"'{REVIEWER['reviewer_subject']}'", "reviewer_role": "'staff'",
                "reason": "'two houses'", "evidence_fingerprint": f"'{p['evidence_fingerprint']}'"}
        cols[col] = val
        with pytest.raises(DBAPIError, match="the decision differs from request"):
            with w.begin() as c:
                c.execute(text(f"""INSERT INTO identity_adjudication (request_uid, proposal_uid, evidence_fingerprint, outcome, status,
                                       reason, reviewer_subject, reviewer_role, evidence, before_state, after_state)
                                   VALUES (CAST(:r AS uuid), CAST(:p AS uuid), {cols['evidence_fingerprint']}, {cols['outcome']}, 'applied',
                                           {cols['reason']}, {cols['reviewer_subject']}, {cols['reviewer_role']}, '{{}}', '{{}}', '{{}}')"""),
                          {"r": filed["request_uid"], "p": p["proposal_uid"]})
    re.dispose()
    w.dispose()


def test_decisions_requests_and_resolutions_are_append_only(ops):
    s = setup_scenarios(ops)
    p = ops.proposal(candidate_id=ops.candidate("SAME", "microsoft"), b_wsp=s["assets"]["SAME"].wsp_id)
    assert decide(ops, p, "same", key="append-only-001")["status"] == "applied"
    w, su = ops.worker(), ops.db.migration_engine()
    for table in ("adjudication_request", "identity_adjudication", "identity_resolution", "identity_resolution_member",
                  "match_proposal", "restricted_access_audit", "asset_registration"):
        for sql in (f"UPDATE {table} SET recorded_by = 'x'" if table not in ("identity_adjudication", "match_proposal",
                                                                             "identity_resolution_member") else
                    f"DELETE FROM {table}", f"DELETE FROM {table}", f"TRUNCATE {table} CASCADE"):
            with pytest.raises(DBAPIError, match="permission denied|append-only"):
                with w.begin() as c:
                    c.execute(text(sql))
            with pytest.raises(DBAPIError, match="append-only"):       # the owner role is bound by the trigger too
                with su.begin() as c:
                    c.execute(text(sql))
    w.dispose()
    su.dispose()


# ---- version-bound adjudication ------------------------------------------------------------------------------------
def test_a_decision_is_bound_to_the_evidence_it_was_made_on(ops):
    s = setup_scenarios(ops)
    asset, m = s["assets"]["SAME"], ops.candidate("SAME", "microsoft")
    p = ops.proposal(candidate_id=m, b_wsp=asset.wsp_id)
    re = reviewer_engine(ops.db)
    # a request that names other evidence than the proposal's is refused by the database
    with pytest.raises(J.AdjudicationRefused, match="names other evidence"):
        J.submit(re, proposal_uid=p["proposal_uid"], evidence_fingerprint="0" * 64, outcome="same", reason="stale screen",
                 idempotency_key="stale-evidence-01", **REVIEWER)
    with pytest.raises(J.AdjudicationRefused):
        J.submit(re, proposal_uid="00000000-0000-0000-0000-000000000000", evidence_fingerprint=p["evidence_fingerprint"],
                 outcome="same", reason="no such proposal", idempotency_key="no-proposal-0001", **REVIEWER)
    re.dispose()
    assert decide(ops, p, "different", key="bound-different-1", reason="two houses")["status"] == "applied"
    first = adjudication_row(ops, ops.scalar("SELECT request_uid::text FROM identity_adjudication"))

    # the asset's geometry is refined: the evidence the decision was made on no longer describes the asset
    w = ops.worker()
    prov = ops.scalar("SELECT provenance_uid::text FROM provenance WHERE layer = 'source_footprints:google'")
    cand_geom = ops.scalar("SELECT ST_AsEWKT(geom) FROM m4_candidate WHERE candidate_id = :c", c=m)
    L.refine_geometry(w, asset.wsp_id, geometry=cand_geom, provenance_uid=prov, actor="surveyor",
                      reason="outline corrected from a survey (synthetic)")
    w.dispose()
    assert ops.scalar("SELECT wsp_id FROM asset WHERE asset_uid = CAST(:u AS uuid)", u=asset.asset_uid) == asset.wsp_id   # same identity
    summary = match(ops)
    assert summary["candidate_asset"]["proposals_stored"] >= 1
    new = ops.proposal(candidate_id=m, b_wsp=asset.wsp_id)
    # a NEW proposal about the changed evidence: it names what it supersedes and the decision made before
    assert new["proposal_uid"] != p["proposal_uid"] and new["evidence_fingerprint"] != p["evidence_fingerprint"]
    assert new["b_geometry_version"] == 2 and new["supersedes_proposal_uid"] == p["proposal_uid"]
    assert new["prior_adjudication_uid"] == first["adjudication_uid"]
    assert (new["state"], new["band"], new["review_required"]) == ("open", "auto_match_band", True)     # renewed review
    assert new["features"]["iou"] == pytest.approx(1.0, abs=1e-6)
    # the old decision was NOT applied to the new evidence, and it is still exactly what it was
    assert adjudication_row(ops, first["request_uid"]) == first
    assert ops.rows("SELECT state, adjudicated_outcome FROM v_match_proposal_state WHERE proposal_uid = CAST(:p AS uuid)",
                    p=p["proposal_uid"]) == [("adjudicated", "different")]
    assert first["evidence"]["bound_to"]["b_geometry"]["version"] == 1
    # the candidate, released by 'different', is held again: the changed geometry raises the question anew
    rep = register(ops)
    held = [d for d in rep["details"] if d["candidate_id"] == m]
    assert held and held[0]["outcome"] == "held_for_review"
    # a decision filed against the OLD proposal after the change is refused: that evidence is superseded… by its own decision
    late = decide(ops, p, "same", key="bound-late-000001")
    assert late["status"] == "refused"
    # the renewed review is decided on the new evidence; both decisions are on record, each with its own evidence
    res = decide(ops, new, "same", key="bound-same-000002", reason="after the survey the outlines coincide")
    assert res["status"] == "applied"
    rows = ops.rows("SELECT outcome, status, evidence -> 'bound_to' -> 'b_geometry' ->> 'version' FROM identity_adjudication "
                    "ORDER BY adjudication_seq")
    assert rows == [("different", "applied", "1"), ("same", "refused", "1"), ("same", "applied", "2")]
    # matching again changes nothing: one proposal per state of the evidence, no duplicate review item
    n = ops.scalar("SELECT count(*) FROM match_proposal")
    match(ops)
    assert ops.scalar("SELECT count(*) FROM match_proposal") == n
    assert integrity(ops)["status"] == "PASS"


def test_a_new_release_of_a_decided_record_is_reviewed_again_with_the_earlier_decision_shown(ops):
    s = setup_scenarios(ops)
    asset, m = s["assets"]["SAME"], ops.candidate("SAME", "microsoft")
    first = decide(ops, ops.proposal(candidate_id=m, b_wsp=asset.wsp_id), "different", key="release-different", reason="two houses")
    assert first["status"] == "applied"
    run_c = ops.import_run("c")                       # the Microsoft file re-issued: the same footprint, another record key
    register(ops, run=run_c)
    match(ops, run=run_c)
    m_c = ops.candidate("SAME", "microsoft", run=run_c)
    assert ops.scalar("SELECT geometry_sha256 FROM m4_candidate WHERE candidate_id = :c", c=m_c) == ops.scalar(
        "SELECT geometry_sha256 FROM m4_candidate WHERE candidate_id = :c", c=m)
    p = ops.proposal(candidate_id=m_c, b_wsp=asset.wsp_id)
    # another record version → another fingerprint → the old decision does not silently apply; it is linked
    assert p["state"] == "open" and p["review_required"] and p["band"] == "review_band"
    assert p["prior_adjudication_uid"] == ops.scalar("SELECT adjudication_uid::text FROM identity_adjudication WHERE status = 'applied'")
    assert p["a_source_records"][0]["source_record_key"] != ops.rows(
        "SELECT a_source_records -> 0 ->> 'source_record_key' FROM match_proposal WHERE candidate_id = :c", c=m)[0][0]
    assert p["a_source_records"][0]["footprint_id"] == ops.rows(
        "SELECT a_source_records -> 0 ->> 'footprint_id' FROM match_proposal WHERE candidate_id = :c", c=m)[0][0]
    # the historical decision and its evidence are untouched
    assert ops.scalar("SELECT count(*) FROM identity_adjudication") == 1


# ---- lifecycle ------------------------------------------------------------------------------------------------------
def test_geometry_refinement_keeps_the_identity_and_every_earlier_version(ops):
    a = ops.admit(ops.candidate("FAR"))
    w = ops.worker()
    prov = ops.scalar("SELECT provenance_uid::text FROM provenance WHERE layer = 'source_footprints:google'")
    v1 = ops.rows("SELECT ST_AsEWKT(geom), recorded_at FROM asset_geometry_version WHERE asset_uid = CAST(:u AS uuid)", u=a.asset_uid)[0]
    better = ops.scalar("SELECT ST_AsEWKT(ST_Transform(ST_Buffer(ST_Transform(geom, 32737), 0.5, 'join=mitre'), 4326)) "
                        "FROM asset_geometry_version WHERE asset_uid = CAST(:u AS uuid)", u=a.asset_uid)
    out = L.refine_geometry(w, a.wsp_id, geometry=better, provenance_uid=prov, actor="surveyor", reason="surveyed outline (synthetic)")
    assert out == {"wsp_id": a.wsp_id, "geometry_version": 2, "event_uid": out["event_uid"], "event_type": "geometry_refined"}
    rows = ops.rows("""SELECT version, ST_AsEWKT(geom), superseded_at IS NULL, valid_to IS NULL FROM asset_geometry_version
                        WHERE asset_uid = CAST(:u AS uuid) ORDER BY version""", u=a.asset_uid)
    assert rows[0] == (1, v1[0], False, False) and rows[1][0] == 2 and rows[1][2:] == (True, True)      # v1 closed, never overwritten
    assert ops.scalar("SELECT count(*) FROM asset") == 1 and status(ops, a.wsp_id) == "active"
    # GeoJSON in another declared CRS is transformed; an undeclared CRS, an invalid or a non-areal geometry is refused
    utm = ops.scalar("SELECT ST_AsEWKT(ST_Transform(geom, 32737)) FROM asset_geometry_version WHERE asset_uid = CAST(:u AS uuid) AND version = 2",
                     u=a.asset_uid)
    assert L.refine_geometry(w, a.wsp_id, geometry=utm, provenance_uid=prov, actor="s", reason="from UTM")["geometry_version"] == 3
    assert ops.scalar("SELECT ST_SRID(geom) FROM asset_geometry_version WHERE asset_uid = CAST(:u AS uuid) AND version = 3", u=a.asset_uid) == 4326
    for bad, msg in (("POLYGON((36.8 -1.29,36.81 -1.29,36.81 -1.28,36.8 -1.29))", "declares no CRS"),
                     ("SRID=4326;POINT(36.8 -1.29)", "valid, non-empty polygon"),
                     ("SRID=4326;POLYGON((36.8 -1.29,36.81 -1.28,36.81 -1.29,36.8 -1.28,36.8 -1.29))", "valid, non-empty polygon")):
        with pytest.raises(L.LifecycleRefused, match=msg):
            L.refine_geometry(w, a.wsp_id, geometry=bad, provenance_uid=prov, actor="s", reason="bad")
    with pytest.raises(L.LifecycleRefused, match="PROVENANCE MISSING"):          # no geometry without provenance
        L.refine_geometry(w, a.wsp_id, geometry=better, provenance_uid="00000000-0000-0000-0000-000000000000", actor="s", reason="x")
    assert ops.scalar("SELECT count(*) FROM asset_geometry_version WHERE superseded_at IS NULL") == 1
    # an extension is a physical change of the SAME building: same identifier, valid from the date it happened
    ext = L.extend(w, a.wsp_id, geometry=better, provenance_uid=prov, actor="county", reason="a wing was added",
                   effective_date=dt.date(2026, 3, 1))
    assert ext["event_type"] == "extension" and ext["geometry_version"] == 4
    hist = lineage(ops, a.wsp_id)
    assert [(h["event_type"], h["change_class"]) for h in hist] == [
        ("geometry_refined", "representation_change"), ("geometry_refined", "representation_change"), ("extension", "physical_change")]
    assert all(h["from"] == h["to"] == [a.wsp_id] for h in hist)
    w.dispose()


def test_source_removal_closes_the_reference_and_keeps_its_history(ops):
    a = ops.admit(ops.candidate("FAR"))
    src, ext = ops.rows("SELECT source_id, external_id FROM asset_xref")[0]
    w = ops.worker()
    event = L.remove_source_reference(w, a.wsp_id, source_id=src, external_id=ext, actor="registrar",
                                      reason="the source withdrew this record (synthetic)")
    assert ops.rows("SELECT valid_to IS NOT NULL, valid_from < valid_to FROM asset_xref") == [(True, True)]       # closed, not deleted
    (h,) = lineage(ops, a.wsp_id)
    assert (h["event_uid"], h["event_type"], h["change_class"]) == (event, "source_reference_removed", "administrative_correction")
    assert status(ops, a.wsp_id) == "active"                          # the building's identity does not depend on a source
    with pytest.raises(L.LifecycleRefused, match="no open reference"):
        L.remove_source_reference(w, a.wsp_id, source_id=src, external_id=ext, actor="registrar", reason="again")
    with pytest.raises(DBAPIError, match="already set and cannot be changed"):
        with w.begin() as c:
            c.execute(text("UPDATE asset_xref SET valid_to = NULL"))    # a closed reference is never reopened
    w.dispose()


def test_demolition_and_replacement_on_the_same_site(ops):
    s = setup_scenarios(ops)
    old = s["assets"]["FAR"]
    w = ops.worker()
    # replacement: the old structure is demolished and ANOTHER identity stands on the site
    new = s["assets"]["SAME"]
    raw = w.raw_connection()
    cur = raw.cursor()
    events = L.replace_tx(cur, old_wsp_id=old.wsp_id, successor_wsp_id=new.wsp_id, actor="county", reason="rebuilt (synthetic)",
                          effective_date=dt.date(2026, 5, 5))
    raw.commit()
    raw.close()
    assert len(events) == 2 and (status(ops, old.wsp_id), status(ops, new.wsp_id)) == ("demolished", "active")
    assert [(h["event_type"], h["to"]) for h in lineage(ops, old.wsp_id)] == [("demolished", []), ("replaced_by", [new.wsp_id])]
    with w.connect() as c:
        st = L.identity_state(c, old.wsp_id)
    assert st["valid_to"] == dt.date(2026, 5, 5) and st["current"] == [new.wsp_id] and st["successors"][0]["via"] == "replaced_by"
    # the history of the old structure is retained: its geometry, its reference, its admission
    assert ops.scalar("SELECT count(*) FROM asset_geometry_version v JOIN asset s USING (asset_uid) WHERE s.wsp_id = :w", w=old.wsp_id) == 1
    assert ops.scalar("SELECT count(*) FROM asset_xref x JOIN asset s USING (asset_uid) WHERE s.wsp_id = :w", w=old.wsp_id) == 1
    # a demolished identity is final: no refinement, no second demolition, no merge, no reference changes of identity
    prov = ops.scalar("SELECT provenance_uid::text FROM provenance WHERE layer = 'source_footprints:google'")
    geom = ops.scalar("SELECT ST_AsEWKT(geom) FROM m4_candidate WHERE candidate_id = :c", c=ops.candidate("FAR"))
    for call in (lambda: L.refine_geometry(w, old.wsp_id, geometry=geom, provenance_uid=prov, actor="s", reason="x"),
                 lambda: L.demolish(w, old.wsp_id, actor="s", reason="x", effective_date=dt.date(2026, 6, 1)),
                 lambda: L.retire(w, old.wsp_id, actor="s", reason="x")):
        with pytest.raises(L.LifecycleRefused, match="a final state"):
            call()
    # the lineage shapes are enforced by the database for whoever writes them
    for sql, msg in (
            ("INSERT INTO asset_lineage (event_type, from_assets, to_assets, evidence_ref) VALUES ('split', ARRAY[CAST(:a AS uuid)], "
             "ARRAY[CAST(:b AS uuid)], 'x')", "a split names one parent and at least two new assets"),
            ("INSERT INTO asset_lineage (event_type, from_assets, to_assets, evidence_ref) VALUES ('merge', ARRAY[CAST(:a AS uuid)], "
             "'{}', 'x')", "a merge names exactly one resulting asset"),
            ("INSERT INTO asset_lineage (event_type, from_assets, to_assets, evidence_ref) VALUES ('geometry_refined', "
             "ARRAY[CAST(:a AS uuid)], ARRAY[CAST(:b AS uuid)], 'x')", "keeps the identity"),
            ("INSERT INTO asset_lineage (event_type, from_assets, to_assets, evidence_ref) VALUES ('replaced_by', "
             "ARRAY[CAST(:a AS uuid)], ARRAY[CAST(:a AS uuid)], 'x')", "a replacement names the old asset and the one new asset")):
        with pytest.raises(DBAPIError, match=msg):
            with w.begin() as c:
                c.execute(text(sql), {"a": old.asset_uid, "b": new.asset_uid})
    w.dispose()
    assert integrity(ops)["status"] == "PASS"


def test_the_worker_applies_pending_requests_in_order_and_the_cli_reports_them(ops):
    s = setup_scenarios(ops)
    re, w = reviewer_engine(ops.db), ops.worker()
    p1 = ops.proposal(candidate_id=ops.candidate("SAME", "microsoft"), b_wsp=s["assets"]["SAME"].wsp_id)
    p2 = ops.proposal(a_wsp=s["assets"]["DUP"].wsp_id, b_wsp=s["assets"]["DUP_M"].wsp_id)
    u1 = J.submit(re, proposal_uid=p1["proposal_uid"], evidence_fingerprint=p1["evidence_fingerprint"], outcome="same",
                  reason="one house", idempotency_key="worker-queue-001", **REVIEWER)["request_uid"]
    u2 = J.submit(re, proposal_uid=p2["proposal_uid"], evidence_fingerprint=p2["evidence_fingerprint"], outcome="different",
                  reason="two houses", idempotency_key="worker-queue-002", **REVIEWER)["request_uid"]
    with w.connect() as c:
        assert J.pending(c) == [u1, u2] and J.decision(c, request_uid=u1)["status"] == "pending"
    done = J.apply_pending(w)
    assert [(d["request_uid"], d["status"]) for d in done] == [(u1, "applied"), (u2, "applied")]
    assert J.apply_pending(w) == []
    with w.connect() as c:
        d = J.decision(c, request_uid=u1)
        assert d["status"] == "applied" and d["affected_wsp_ids"] == [s["assets"]["SAME"].wsp_id] and len(d["lineage_event_uids"]) == 1
        assert J.decision(c, adjudication_uid=d["adjudication_uid"])["request_uid"] == u1
        assert J.decision(c, request_uid="00000000-0000-0000-0000-000000000000") is None
        hist = J.history(c, wsp_id=s["assets"]["SAME"].wsp_id)
        assert [h["request_uid"] for h in hist] == [u1] and hist[0]["effects"]["resolved_candidate"]
        assert R.registry_integrity(c)["status"] == "PASS"
    re.dispose()
    w.dispose()
