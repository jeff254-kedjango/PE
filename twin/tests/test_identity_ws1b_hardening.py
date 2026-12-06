"""M5.2 WS1.b — hardening of the identity operations. Every test here reproduces a defect or a verification gap
found when WS1.a (commit 00525e1) was reviewed, and asserts the corrected behaviour:

  * version binding at the moment a decision is APPLIED (not only when the matcher has run again);
  * a request the worker cannot execute is refused and recorded — it never blocks the requests behind it;
  * decisions and lifecycle events that touch the same asset wait for each other;
  * a physical merge ends only structures the successor covers; a corrected duplicate is not reinstated;
  * all-or-nothing under an injected failure, for every outcome that changes the registry;
  * recovery when the worker's connection dies in the middle of a decision; two workers at once;
  * decisions about assets that are no longer active;
  * identifiers: one spelling, nothing after it;
  * the rules migration 0010 added (hierarchy valid time, one building per dwelling, final states of units,
    lineage shapes, server-assigned audit columns).

SYNTHETIC fixtures only (tests/operations_support.py): nothing here says anything about real matching quality.
"""
from __future__ import annotations

import datetime as dt
import json
import threading
import time
import uuid

import psycopg2
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.ops.db import assertions as DBA
from PE.twin.identity import adjudication as J
from PE.twin.identity import admission as A
from PE.twin.identity import hierarchy as H
from PE.twin.identity import keys as K
from PE.twin.identity import lifecycle as L
from PE.twin.identity import matching as M
from PE.twin.identity import registration as R

from .conftest import twin_assertion
from .operations_support import (REVIEWER, SYSTEM_POLICY, designate_reviewers, ops, reviewer_engine, simulated_provenance,  # noqa: F401
                                 ws1_runs, ws1_template)
from .test_database_privilege_boundary import dwelling, restricted_read
from .test_identity_adjudication import adjudication_row, cand_ref, status
from .test_identity_matching import setup_scenarios
from .test_identity_registry_ops import decide as decide_with_exact_key
from .test_identity_registry_ops import integrity, match, register

STATE_TABLES = ("asset", "asset_xref", "asset_lineage", "asset_geometry_version", "identity_admission", "identity_resolution",
                "identity_resolution_member", "identity_decision", "wsp_identity_ledger", "asset_hierarchy")


def fresh_key(label: str) -> str:
    """An idempotency key no other operation has: the label (for the reader of a failure) and 96 random bits.

    Independent operations must never share a key. In this module every helper that files, decides or registers
    derives its key here, so two scenarios — two parameter sets of one test, two helpers of one scenario — cannot
    collide by accident and be answered with IdempotencyConflict (three tests of this file once did). A test ABOUT
    idempotency names its keys itself and calls the library directly: see the idempotency section below."""
    return f"{label[:150]}:{uuid.uuid4().hex[:24]}"


def decide(ops, proposal: dict, outcome: str, *, key: str, **kw) -> dict:
    """File and apply a decision as an INDEPENDENT operation (a key of its own)."""
    return decide_with_exact_key(ops, proposal, outcome, key=fresh_key(key), **kw)


def file(ops, proposal: dict, outcome: str, *, key: str, reason: str = "synthetic decision", **kw) -> str:
    """File a request as the reviewer credential, as an INDEPENDENT operation — and do NOT apply it."""
    re = reviewer_engine(ops.db)
    try:
        return J.submit(re, proposal_uid=proposal["proposal_uid"], evidence_fingerprint=proposal["evidence_fingerprint"],
                        outcome=outcome, reason=reason, idempotency_key=fresh_key(key), **{**REVIEWER, **kw})["request_uid"]
    finally:
        re.dispose()


def apply(ops, request_uid: str) -> dict:
    w = ops.worker()
    try:
        return J.apply(w, request_uid)
    finally:
        w.dispose()


def registry_digest(ops) -> dict:
    return {t: ops.rows(f"SELECT count(*), md5(coalesce(string_agg(md5(x::text), '' ORDER BY md5(x::text)), '')) FROM {t} x")[0]
            for t in STATE_TABLES}


def refine(ops, wsp_id: str, to_candidate: str) -> None:
    """Give an asset a new geometry version (the outline of a candidate), as a survey correction would."""
    w = ops.worker()
    try:
        prov = ops.scalar("SELECT provenance_uid::text FROM provenance WHERE layer = 'source_footprints:google'")
        geom = ops.scalar("SELECT ST_AsEWKT(geom) FROM m4_candidate WHERE candidate_id = :c", c=to_candidate)
        L.refine_geometry(w, wsp_id, geometry=geom, provenance_uid=prov, actor="surveyor", reason="outline corrected (synthetic)")
    finally:
        w.dispose()


def raw_request(ops, proposal: dict, outcome: str, payload, key: str, merge_kind=None) -> str:
    """A request written with the reviewer credential WITHOUT the library's validation — what a compromised or
    faulty submitter could file (the credential may INSERT any object as the payload). Twin 0021: what it cannot do
    is file in another name or in none — the row names the reviewer of the session the database verified for this
    transaction, so the raw INSERT presents that session first, as the API does."""
    re = reviewer_engine(ops.db)
    try:
        with re.begin() as c:
            DBA.establish(c, twin_assertion(REVIEWER["reviewer_subject"], REVIEWER["reviewer_role"]), DBA.AUD_TWIN)
            return c.execute(text("""
                INSERT INTO adjudication_request (idempotency_key, request_sha256, proposal_uid, evidence_fingerprint, outcome, merge_kind,
                                                  reason, payload, reviewer_subject, reviewer_role, authorization_evidence)
                VALUES (:k, :sha, CAST(:p AS uuid), :fp, :o, :mk, 'raw request (synthetic)', CAST(:payload AS jsonb), :sub, 'staff',
                        '{"authority": "TEST FIXTURE"}') RETURNING request_uid::text"""),
                             {"k": key, "sha": "0" * 64, "p": proposal["proposal_uid"], "fp": proposal["evidence_fingerprint"], "o": outcome,
                              "mk": merge_kind, "payload": json.dumps(payload), "sub": REVIEWER["reviewer_subject"]}).scalar()
    finally:
        re.dispose()


# ---- version binding when the decision is applied ------------------------------------------------------------------
@pytest.mark.parametrize("outcome, kw", [
    ("same", {}), ("different", {}), ("not_a_building", {"payload": {"applies_to": "candidate"}}),
    ("split", {"payload": "split"}), ("merge", {"merge_kind": "duplicate_correction"})])
def test_a_decision_filed_before_the_geometry_changed_is_refused_when_it_is_applied(ops, outcome, kw):
    """The reviewer looked at version 1. The asset's outline is corrected (version 2) BEFORE the request is applied —
    and the matcher has not run since, so no newer proposal exists and the old one still reads 'open'. The decision
    is about evidence that no longer exists: it is refused, whatever the outcome, and nothing changes."""
    s = setup_scenarios(ops)
    if outcome == "merge":
        target = s["assets"]["DUP"]
        p = ops.proposal(a_wsp=target.wsp_id, b_wsp=s["assets"]["DUP_M"].wsp_id)
        target_wsp = ops.scalar("SELECT wsp_id FROM asset WHERE asset_uid = CAST(:u AS uuid)", u=p["b_asset_uid"])
        new_outline = ops.candidate("SAME", "microsoft")
    elif outcome == "split":
        target_wsp = s["assets"]["SPLIT"].wsp_id
        p = ops.proposal(candidate_id=ops.candidate("SPLIT_1", "microsoft"), b_wsp=target_wsp)
        kw = {"payload": {"children": [cand_ref(ops, "SPLIT_1"), cand_ref(ops, "SPLIT_2")]}}
        new_outline = ops.candidate("SPLIT_1", "microsoft")
    else:
        target_wsp = s["assets"]["SAME"].wsp_id
        p = ops.proposal(candidate_id=ops.candidate("SAME", "microsoft"), b_wsp=target_wsp)
        new_outline = ops.candidate("SAME", "microsoft")
    uid = file(ops, p, outcome, key=f"stale-at-apply-{outcome}", **kw)
    refine(ops, target_wsp, new_outline)
    assert ops.rows("SELECT state FROM v_match_proposal_state WHERE proposal_uid = CAST(:p AS uuid)", p=p["proposal_uid"]) == [("open",)]
    before = registry_digest(ops)
    res = apply(ops, uid)
    assert res["status"] == "refused" and "changed after this proposal was computed" in res["refusal"], res
    assert "version 1 was reviewed, version 2 is current" in res["refusal"]
    assert registry_digest(ops) == before                                # no identity, reference, lineage or resolution moved
    assert ops.scalar("SELECT count(*) FROM identity_adjudication WHERE status = 'applied'") == 0
    assert apply(ops, uid)["status"] == "refused"                        # the refusal is the decision on record
    assert integrity(ops)["status"] == "PASS"


def test_the_database_itself_refuses_an_applied_decision_about_a_superseded_geometry(ops, monkeypatch):
    """The same rule one level down: with the worker's own check switched off, the decision row is refused by the
    trigger of migration 0010 — and the whole decision is undone with it."""
    s = setup_scenarios(ops)
    asset = s["assets"]["SAME"]
    p = ops.proposal(candidate_id=ops.candidate("SAME", "microsoft"), b_wsp=asset.wsp_id)
    uid = file(ops, p, "same", key="stale-db-level-01")
    refine(ops, asset.wsp_id, ops.candidate("SAME", "microsoft"))
    monkeypatch.setattr(J, "_stale_evidence", lambda cur, p: None)
    before = registry_digest(ops)
    res = apply(ops, uid)
    assert res["status"] == "refused" and "is about evidence that is no longer current" in res["refusal"], res
    assert registry_digest(ops) == before
    assert integrity(ops)["status"] == "PASS"


def test_a_proposal_whose_evidence_changed_while_it_was_open_is_superseded_and_cannot_be_decided(ops):
    s = setup_scenarios(ops)
    asset, m = s["assets"]["SAME"], ops.candidate("SAME", "microsoft")
    old = ops.proposal(candidate_id=m, b_wsp=asset.wsp_id)
    uid = file(ops, old, "same", key="superseded-open-01")
    refine(ops, asset.wsp_id, m)
    match(ops)
    new = ops.proposal(candidate_id=m, b_wsp=asset.wsp_id)
    assert new["proposal_uid"] != old["proposal_uid"] and new["supersedes_proposal_uid"] == old["proposal_uid"]
    assert new["prior_adjudication_uid"] is None                         # nothing had been decided before
    assert ops.rows("SELECT state FROM v_match_proposal_state WHERE proposal_uid = CAST(:p AS uuid)", p=old["proposal_uid"]) == [("superseded",)]
    res = apply(ops, uid)
    assert res["status"] == "refused" and "superseded" in res["refusal"]
    # the renewed proposal is decided on ITS evidence
    assert decide(ops, new, "same", key="superseded-open-02")["status"] == "applied"
    assert adjudication_row(ops, ops.scalar("SELECT request_uid::text FROM identity_adjudication WHERE status = 'applied'"))[
        "evidence"]["bound_to"]["b_geometry"]["version"] == 2
    assert integrity(ops)["status"] == "PASS"


def test_the_same_evidence_proposed_again_under_another_configuration_can_still_be_decided(ops):
    """A matcher run with another threshold stores the SAME evidence again (same fingerprint, a later row). The
    earlier proposal then reads 'superseded' — but nothing about the evidence changed, so a request a reviewer
    filed on it is still a decision about what they saw."""
    s = setup_scenarios(ops)
    asset, m = s["assets"]["SAME"], ops.candidate("SAME", "microsoft")
    old = ops.proposal(candidate_id=m, b_wsp=asset.wsp_id)
    uid = file(ops, old, "same", key="other-config-0001")
    match(ops, config={**M.DEFAULT_CONFIG, "band_review": 0.45})
    new = ops.proposal(candidate_id=m, b_wsp=asset.wsp_id)
    assert new["proposal_uid"] != old["proposal_uid"] and new["evidence_fingerprint"] == old["evidence_fingerprint"]
    res = apply(ops, uid)
    assert res["status"] == "applied", res
    # one decision for that evidence: both rows are settled by it
    assert {r[0] for r in ops.rows("SELECT state FROM v_match_proposal_state WHERE evidence_fingerprint = :f",
                                   f=old["evidence_fingerprint"])} == {"adjudicated"}
    assert integrity(ops)["status"] == "PASS"


# ---- requests the worker cannot execute ----------------------------------------------------------------------------
@pytest.mark.parametrize("outcome, merge_kind, payload", [
    ("split", None, {"children": [{"processing_run_id": 1, "candidate_id": 1}, {"processing_run_id": 2, "candidate_id": 2}]}),
    ("split", None, {"children": [{"processing_run_id": [], "candidate_id": {"x": 1}}, {"processing_run_id": "a", "candidate_id": "b"}]}),
    ("split", None, {}),
    ("split", None, {"children": "all of them"}),
    ("merge", "physical_merge", {"merged_wsp_ids": [{}, {}], "effective_date": "2026-01-01"}),
    ("merge", "physical_merge", {"merged_wsp_ids": ["wsp:building:01ARZ3NDEKTSV4RRFFQ69G5FAV", "x"], "effective_date": 20260101}),
    ("merge", "physical_merge", {"merged_wsp_ids": ["a", "b"], "successor": {"processing_run_id": 7, "candidate_id": None},
                                 "effective_date": "2026-01-01"}),
    ("not_a_building", None, {"applies_to": {"wsp_id": "x"}}),
    ("same", None, {"unexpected": True})])
def test_validation_checks_the_types_of_a_decision_not_only_its_keys(outcome, merge_kind, payload):
    with pytest.raises(ValueError):
        J.validate(outcome, merge_kind, "a reason", payload)


def test_a_request_that_cannot_be_executed_is_refused_and_does_not_block_the_queue(ops):
    """WS1.a: such a request raised out of the worker, the worker died, and after a restart the same request was the
    oldest pending one again — every later decision waited for ever (the request table is append-only)."""
    s = setup_scenarios(ops)
    split_p = ops.proposal(candidate_id=ops.candidate("SPLIT_1", "microsoft"), b_wsp=s["assets"]["SPLIT"].wsp_id)
    same_p = ops.proposal(candidate_id=ops.candidate("SAME", "microsoft"), b_wsp=s["assets"]["SAME"].wsp_id)
    # the raw INSERT needs the verified session (twin 0021): without one the database files nothing at all
    re = reviewer_engine(ops.db)
    with pytest.raises(DBAPIError, match="twin adjudication_request: no verified session") as unverified:
        with re.begin() as c:
            c.execute(text("INSERT INTO adjudication_request (idempotency_key, request_sha256, proposal_uid, evidence_fingerprint, "
                           "outcome, reason, payload, reviewer_subject, reviewer_role, authorization_evidence) VALUES "
                           "('poison-0000', :sha, CAST(:p AS uuid), :fp, 'split', 'raw request (synthetic)', '{}', :sub, 'staff', '{}')"),
                      {"sha": "0" * 64, "p": split_p["proposal_uid"], "fp": split_p["evidence_fingerprint"],
                       "sub": REVIEWER["reviewer_subject"]})
    re.dispose()
    assert unverified.value.orig.pgcode == "42501" and ops.scalar("SELECT count(*) FROM adjudication_request") == 0
    bad = [raw_request(ops, split_p, "split", {"children": [{"processing_run_id": 1, "candidate_id": 1},
                                                            {"processing_run_id": 2, "candidate_id": 2}]}, "poison-0001"),
           raw_request(ops, split_p, "split", {}, "poison-0002"),
           raw_request(ops, split_p, "merge", {"merged_wsp_ids": [{}, []], "effective_date": "2026-01-01"}, "poison-0003",
                       merge_kind="physical_merge")]
    good = file(ops, same_p, "same", key="after-the-poison")
    before = registry_digest(ops)
    w = ops.worker()
    try:
        results = {r["request_uid"]: r for r in J.apply_pending(w)}
    finally:
        w.dispose()
    for uid in bad:
        assert results[uid]["status"] == "refused" and "not a valid decision" in results[uid]["refusal"], results[uid]
    assert results[good]["status"] == "applied"
    assert ops.scalar("SELECT count(*) FROM adjudication_request q WHERE NOT EXISTS (SELECT 1 FROM identity_adjudication d "
                      "WHERE d.request_uid = q.request_uid)") == 0     # nothing is left pending
    after = registry_digest(ops)
    assert after["asset"] == before["asset"] and after["identity_resolution"][0] == before["identity_resolution"][0] + 1
    assert integrity(ops)["status"] == "PASS"


def test_a_fault_inside_a_decision_is_recorded_as_a_refusal_and_a_lost_connection_is_retried(ops, monkeypatch):
    s = setup_scenarios(ops)
    p1 = ops.proposal(candidate_id=ops.candidate("SAME", "microsoft"), b_wsp=s["assets"]["SAME"].wsp_id)
    p2 = ops.proposal(a_wsp=s["assets"]["DUP"].wsp_id, b_wsp=s["assets"]["DUP_M"].wsp_id)
    first, second = file(ops, p1, "different", key="fault-inside-0001"), file(ops, p2, "different", key="fault-inside-0002")
    calls = {"n": 0}

    def broken(cur, req, p):
        calls["n"] += 1
        if req["request_uid"] == first:
            raise KeyError("a fault this code does not know")
        return {"lineage": [], "assets": []}
    monkeypatch.setitem(J._EFFECTS, "different", broken)
    w = ops.worker()
    res = {r["request_uid"]: r for r in J.apply_pending(w)}
    assert res[first]["status"] == "refused" and "could not be applied (KeyError)" in res[first]["refusal"]
    assert res[second]["status"] == "applied"

    # a lost connection is not the request's fault: it stays pending, the ones behind it are decided, and it is
    # decided on the next pass
    p3 = ops.proposal(candidate_id=ops.candidate("MERGE", "microsoft"), b_wsp=s["assets"]["MERGE_A"].wsp_id)
    third = file(ops, p3, "different", key="fault-inside-0003")
    fourth = file(ops, ops.proposal(candidate_id=ops.candidate("MERGE", "microsoft"), b_wsp=s["assets"]["MERGE_B"].wsp_id), "different",
                  key="fault-inside-0004")
    state = {"fail": True}

    def flaky(cur, req, p):
        if req["request_uid"] == third and state["fail"]:
            raise psycopg2.OperationalError("server closed the connection unexpectedly (simulated)")
        return {"lineage": [], "assets": []}
    monkeypatch.setitem(J._EFFECTS, "different", flaky)
    res = {r["request_uid"]: r for r in J.apply_pending(w)}
    assert res[third]["status"] == "error" and res[third]["error"] == "OperationalError" and res[fourth]["status"] == "applied"
    assert ops.scalar("SELECT count(*) FROM identity_adjudication WHERE request_uid = CAST(:r AS uuid)", r=third) == 0
    state["fail"] = False
    assert [r["status"] for r in J.apply_pending(w)] == ["applied"]
    w.dispose()
    assert integrity(ops)["status"] == "PASS"


def test_the_worker_loop_keeps_running_when_a_pass_fails(ops, monkeypatch):
    s = setup_scenarios(ops)
    uid = file(ops, ops.proposal(candidate_id=ops.candidate("SAME", "microsoft"), b_wsp=s["assets"]["SAME"].wsp_id), "different",
               key="worker-loop-0001")
    real, passes, log = J.apply_pending, {"n": 0}, []

    def sometimes(engine, **kw):
        passes["n"] += 1
        if passes["n"] == 1:
            raise psycopg2.OperationalError("the database is restarting (simulated)")
        return real(engine, **kw)
    monkeypatch.setattr(J, "apply_pending", sometimes)
    w = ops.worker()
    J.serve(w, poll_s=0.01, stop=lambda: passes["n"] >= 3, log=log.append)
    w.dispose()
    assert passes["n"] >= 3 and any(uid in line and "applied" in line for line in log)


# ---- concurrency: decisions and lifecycle events about ONE asset ---------------------------------------------------
def test_a_same_decision_waits_for_a_concurrent_retirement_of_its_asset_and_is_then_refused(ops):
    """WS1.a: the resolution trigger read the asset without a lock, saw it active, and the candidate's record was
    attached to an identity that another transaction was withdrawing at that moment."""
    s = setup_scenarios(ops)
    asset = s["assets"]["SAME"]
    p = ops.proposal(candidate_id=ops.candidate("SAME", "microsoft"), b_wsp=asset.wsp_id)
    uid = file(ops, p, "same", key="race-same-retire-1")
    w = ops.worker()
    raw = w.raw_connection()
    cur = raw.cursor()
    L.retire_tx(cur, asset.wsp_id, actor="registrar", reason="admitted in error (synthetic)")       # … not committed yet
    out = {}
    t = threading.Thread(target=lambda: out.update(apply(ops, uid)))
    t.start()
    time.sleep(0.8)
    assert t.is_alive()                                                  # the decision waits for the asset's row lock
    raw.commit()
    t.join(timeout=30)
    raw.close()
    w.dispose()
    assert not t.is_alive() and out["status"] == "refused" and "closed_asset_not_active" in out["refusal"], out
    assert status(ops, asset.wsp_id) == "retired"
    assert ops.scalar("SELECT count(*) FROM identity_resolution") == s["registration"]["outcomes"].get("reconciled", 0)
    assert ops.scalar("SELECT count(*) FROM asset_xref x JOIN asset a USING (asset_uid) WHERE a.wsp_id = :w AND x.valid_to IS NULL "
                      "AND x.match_method LIKE 'adjudicated_same:%'", w=asset.wsp_id) == 0
    assert integrity(ops)["status"] == "PASS"


def test_decisions_on_two_proposals_that_share_an_asset_are_applied_one_after_the_other(ops):
    """Two different proposals (different fingerprints, so the per-evidence lock does not serialise them) about the
    same asset: a duplicate correction that retires it and a 'same' that attaches a record to it, at once, many
    times over. Whatever the order, no open reference is left on a retired identity."""
    s = setup_scenarios(ops)
    dup, dup_m = s["assets"]["DUP"], s["assets"]["DUP_M"]
    pair = ops.proposal(a_wsp=dup.wsp_id, b_wsp=dup_m.wsp_id)
    # the younger of the two is the one a correction retires; attach nothing to it afterwards
    loser = ops.scalar("SELECT wsp_id FROM asset WHERE wsp_id IN (:a, :b) ORDER BY created_at DESC, wsp_id DESC LIMIT 1", a=dup.wsp_id, b=dup_m.wsp_id)
    others = ops.rows("""SELECT p.proposal_uid::text FROM match_proposal p JOIN v_match_proposal_state v USING (proposal_uid)
                          JOIN asset sb ON sb.asset_uid = p.b_asset_uid
                         WHERE v.state = 'open' AND p.proposal_kind = 'candidate_asset' AND sb.wsp_id = :w""", w=loser)
    uids = [file(ops, pair, "merge", key="race-two-proposals-1", merge_kind="duplicate_correction")]
    for i, (puid,) in enumerate(others):
        prop = ops.rows("SELECT to_jsonb(p) FROM match_proposal p WHERE proposal_uid = CAST(:p AS uuid)", p=puid)[0][0]
        uids.append(file(ops, prop, "same", key=f"race-two-proposals-s{i}"))
    results, errors = [], []

    def run(u):
        try:
            results.append(apply(ops, u))
        except Exception as exc:                                         # noqa: BLE001 — reported below
            errors.append(exc)
    threads = [threading.Thread(target=run, args=(u,)) for u in uids]
    [t.start() for t in threads]
    [t.join(timeout=60) for t in threads]
    assert not errors and len(results) == len(uids)
    assert all(r["status"] in ("applied", "refused") for r in results)
    assert integrity(ops)["status"] == "PASS"                            # incl. no open reference on a corrected duplicate
    assert ops.scalar("""SELECT count(*) FROM identity_resolution r JOIN asset a USING (asset_uid)
                          WHERE a.status <> 'active' AND r.resolved_at > (SELECT max(recorded_at) FROM asset_lineage
                                 WHERE event_type = 'duplicate_correction')""") == 0


def test_two_workers_draining_the_queue_apply_every_request_exactly_once(ops):
    s = setup_scenarios(ops)
    props = ops.rows("""SELECT to_jsonb(p) FROM match_proposal p JOIN v_match_proposal_state v USING (proposal_uid)
                         WHERE v.state = 'open' AND p.review_required ORDER BY p.proposal_seq""")
    uids = [file(ops, r[0], "different", key=f"two-workers-{i:04d}") for i, r in enumerate(props)]
    assert len(uids) >= 4
    seen, errors, gate = [], [], threading.Barrier(3)

    def drain():
        w = ops.worker()
        try:
            gate.wait(timeout=10)
            seen.extend(J.apply_pending(w))
        except Exception as exc:                                         # noqa: BLE001
            errors.append(exc)
        finally:
            w.dispose()
    threads = [threading.Thread(target=drain) for _ in range(3)]
    [t.start() for t in threads]
    [t.join(timeout=120) for t in threads]
    assert not errors
    assert ops.scalar("SELECT count(*) FROM identity_adjudication") == len(uids)            # one decision row per request
    assert ops.scalar("SELECT count(*) FROM identity_adjudication WHERE status = 'applied'") == len(uids)
    assert {r["request_uid"] for r in seen} == set(uids)
    assert integrity(ops)["status"] == "PASS"


def test_a_worker_whose_connection_dies_in_the_middle_of_a_decision_leaves_nothing_and_the_decision_is_made_once(ops, monkeypatch):
    """An interrupted adjudication: the backend is terminated after the references were moved and before the
    decision was committed. PostgreSQL rolls the transaction back; the request is still pending; a restarted
    worker applies it — once."""
    s = setup_scenarios(ops)
    pair = ops.proposal(a_wsp=s["assets"]["DUP"].wsp_id, b_wsp=s["assets"]["DUP_M"].wsp_id)
    uid = file(ops, pair, "merge", key="worker-crash-0001", merge_kind="duplicate_correction")
    before = registry_digest(ops)
    real = L._set_status

    def die(cur, asset_uid, new_status, valid_to):
        cur.execute("SELECT pg_backend_pid()")
        pid = cur.fetchone()[0]
        ops.scalar("SELECT pg_terminate_backend(:p)", p=pid)             # the worker's own connection, killed from outside
        time.sleep(0.3)
        return real(cur, asset_uid, new_status, valid_to)
    monkeypatch.setattr(L, "_set_status", die)
    with pytest.raises((psycopg2.Error, RuntimeError)):
        apply(ops, uid)
    monkeypatch.setattr(L, "_set_status", real)
    assert registry_digest(ops) == before                                # nothing of the half-made decision exists
    assert ops.scalar("SELECT count(*) FROM identity_adjudication") == 0
    w = ops.worker()
    assert [r["status"] for r in J.apply_pending(w)] == ["applied"]      # the restarted worker
    assert J.apply_pending(w) == []
    w.dispose()
    assert sorted(status(ops, s["assets"][k].wsp_id) for k in ("DUP", "DUP_M")) == ["active", "retired"]
    assert ops.scalar("SELECT count(*) FROM asset_lineage WHERE event_type = 'duplicate_correction'") == 1
    assert integrity(ops)["status"] == "PASS"


# ---- all-or-nothing under an injected failure -----------------------------------------------------------------------
@pytest.mark.parametrize("outcome", ["duplicate_correction", "physical_merge", "split", "same", "not_a_building"])
def test_a_decision_that_fails_half_way_changes_nothing(ops, monkeypatch, outcome):
    s = setup_scenarios(ops)
    if outcome == "duplicate_correction":
        p, kw = ops.proposal(a_wsp=s["assets"]["DUP"].wsp_id, b_wsp=s["assets"]["DUP_M"].wsp_id), {"merge_kind": "duplicate_correction"}
        name, target = "merge", (L, "_set_status")                       # after the references were carried over
    elif outcome == "physical_merge":
        big = cand_ref(ops, "MERGE")
        p = ops.proposal(candidate_id=big["candidate_id"], b_wsp=s["assets"]["MERGE_A"].wsp_id)
        kw = {"merge_kind": "physical_merge", "payload": {"merged_wsp_ids": [s["assets"]["MERGE_A"].wsp_id, s["assets"]["MERGE_B"].wsp_id],
                                                          "effective_date": "2026-09-01"}}
        name, target = "merge", (L, "_retire_dependants")                # after the successor was minted and one asset ended
    elif outcome == "split":
        p = ops.proposal(candidate_id=ops.candidate("SPLIT_1", "microsoft"), b_wsp=s["assets"]["SPLIT"].wsp_id)
        kw = {"payload": {"children": [cand_ref(ops, "SPLIT_1"), cand_ref(ops, "SPLIT_2")]}}
        name, target = "split", (L, "_retire_dependants")                # after both children were minted
    elif outcome == "same":
        p, kw = ops.proposal(candidate_id=ops.candidate("SAME", "microsoft"), b_wsp=s["assets"]["SAME"].wsp_id), {}
        name, target = "same", (L, "_lineage")                           # after the resolution and the reference were written
    else:
        p, kw = ops.proposal(a_wsp=s["assets"]["DUP"].wsp_id, b_wsp=s["assets"]["DUP_M"].wsp_id), {"payload": {"applies_to": s["assets"]["DUP"].wsp_id}}
        name, target = "not_a_building", (L, "_set_status")              # after the retirement event was written
    uid = file(ops, p, name, key=f"half-way-{outcome}", **kw)
    before = registry_digest(ops)
    real = getattr(*target)
    hit = {"n": 0}

    def fail(*a, **k):
        hit["n"] += 1
        raise L.LifecycleRefused("twin: injected failure in the middle of the decision")
    monkeypatch.setattr(*target, fail)
    res = apply(ops, uid)
    monkeypatch.setattr(*target, real)
    assert hit["n"] >= 1 and res["status"] == "refused" and "injected failure" in res["refusal"], res
    assert registry_digest(ops) == before                                # not one row of the registry differs
    d = adjudication_row(ops, uid)
    assert d["status"] == "refused" and d["lineage_event_uids"] == [] and d["after_state"]["changed"] is False
    assert integrity(ops)["status"] == "PASS"


# ---- scope of a physical merge; corrected duplicates ----------------------------------------------------------------
def test_a_physical_merge_cannot_end_a_building_the_successor_does_not_cover(ops):
    """WS1.a: merged_wsp_ids only had to INCLUDE the proposal's asset; any other admitted building could be named
    and was ended with it."""
    s = setup_scenarios(ops)
    a, b, far = s["assets"]["MERGE_A"], s["assets"]["MERGE_B"], s["assets"]["FAR"]
    p = ops.proposal(candidate_id=ops.candidate("MERGE", "microsoft"), b_wsp=a.wsp_id)
    before = registry_digest(ops)
    res = decide(ops, p, "merge", key="merge-scope-0001", merge_kind="physical_merge",
                 payload={"merged_wsp_ids": [a.wsp_id, far.wsp_id], "effective_date": "2026-09-01"})
    assert res["status"] == "refused" and far.wsp_id in res["refusal"] and "does not overlap the successor" in res["refusal"]
    assert registry_digest(ops) == before and status(ops, far.wsp_id) == "active"
    # the decision the evidence supports is still possible afterwards (another request: the refused one is on record)
    ok = decide(ops, p, "merge", key="merge-scope-0002", merge_kind="physical_merge",
                payload={"merged_wsp_ids": [a.wsp_id, b.wsp_id], "effective_date": "2026-09-01"})
    assert ok["status"] == "applied" and status(ops, far.wsp_id) == "active"
    assert integrity(ops)["status"] == "PASS"


def test_a_corrected_duplicate_is_not_reinstated(ops):
    s = setup_scenarios(ops)
    p = ops.proposal(a_wsp=s["assets"]["DUP"].wsp_id, b_wsp=s["assets"]["DUP_M"].wsp_id)
    eff = adjudication_row(ops, decide(ops, p, "merge", key="no-reinstate-0001", merge_kind="duplicate_correction")["request_uid"])[
        "after_state"]["effects"]
    w = ops.worker()
    with pytest.raises(L.LifecycleRefused, match="corrected duplicate is not reinstated"):
        L.reinstate(w, eff["retired_duplicate"], actor="registrar", reason="undo (synthetic)")
    # an ordinary retirement can still be undone
    far = s["assets"]["FAR"].wsp_id
    L.retire(w, far, actor="registrar", reason="by mistake (synthetic)")
    L.reinstate(w, far, actor="registrar", reason="it was a mistake (synthetic)")
    w.dispose()
    assert status(ops, eff["retired_duplicate"]) == "retired" and status(ops, far) == "active"
    assert integrity(ops)["status"] == "PASS"


# ---- decisions about identities that are no longer active -----------------------------------------------------------
@pytest.mark.parametrize("ended_by", ["retired", "demolished", "split"])
@pytest.mark.parametrize("outcome, kw", [("same", {}), ("different", {}), ("not_a_building", {"payload": {"applies_to": "candidate"}})])
def test_no_decision_is_applied_to_an_identity_that_is_no_longer_active(ops, ended_by, outcome, kw):
    s = setup_scenarios(ops)
    name = {"retired": "SAME", "demolished": "SAME", "split": "SPLIT"}[ended_by]
    cand = {"SAME": "SAME", "SPLIT": "SPLIT_2"}[name]
    target = s["assets"][name].wsp_id
    p = ops.proposal(candidate_id=ops.candidate(cand, "microsoft"), b_wsp=target)
    uid = file(ops, p, outcome, key="decision-about-an-identity-that-ends", **kw)
    w = ops.worker()
    if ended_by == "retired":
        L.retire(w, target, actor="registrar", reason="admitted in error (synthetic)")
    elif ended_by == "demolished":
        L.demolish(w, target, actor="county", reason="demolished (synthetic)", effective_date=dt.date(2026, 8, 1))
    else:
        other = ops.proposal(candidate_id=ops.candidate("SPLIT_1", "microsoft"), b_wsp=target)
        assert decide(ops, other, "split", key="the-split-that-ends-it",
                      payload={"children": [cand_ref(ops, "SPLIT_1"), cand_ref(ops, "SPLIT_2")]})["status"] == "applied"
    w.dispose()
    assert status(ops, target) != "active"
    before = registry_digest(ops)
    res = apply(ops, uid)
    assert res["status"] == "refused", res
    assert "closed_asset_not_active" in res["refusal"] or "closed_candidate_settled" in res["refusal"], res["refusal"]
    assert registry_digest(ops) == before
    assert integrity(ops)["status"] == "PASS"


# ---- identifiers ----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("bad", [
    "wsp:building:01ARZ3NDEKTSV4RRFFQ69G5FAV\n", " wsp:building:01ARZ3NDEKTSV4RRFFQ69G5FAV", "wsp:building:01ARZ3NDEKTSV4RRFFQ69G5FAV ",
    "wsp:building:01arz3ndektsv4rrffq69g5fav", "wsp:building:81ARZ3NDEKTSV4RRFFQ69G5FAV", "wsp:building:01ARZ3NDEKTSV4RRFFQ69G5FA",
    "wsp:building:01ARZ3NDEKTSV4RRFFQ69G5FAVX", "wsp:building:01ARZ3NDEKTSV4RRFFQ69G5FAI", "wsp:Building:01ARZ3NDEKTSV4RRFFQ69G5FAV",
    "WSP:building:01ARZ3NDEKTSV4RRFFQ69G5FAV", "wsp::01ARZ3NDEKTSV4RRFFQ69G5FAV", "wsp:building:", "", "wsp:building:01ARZ3NDEKTSV4RRFFQ69G5FAV\x00"])
def test_a_permanent_identifier_has_one_spelling_and_nothing_after_it(bad):
    """WS1.a validated identifiers with `$`, which in Python also matches before a trailing newline: an identifier
    followed by a line feed was accepted as canonical."""
    assert not K.is_canonical_wsp_id(bad)
    with pytest.raises(ValueError):
        K.parse_wsp_id(bad)
    if bad:
        assert not K.WSP_ID_RE.match(bad) or bad[:13] == "wsp:building:" and bad[13] == "8"       # (a 26-character ULID > 128 bits)
    for rx, good in ((K.CANDIDATE_ID_RE, "m4cand:0123456789ab:0123456789abcdef0123"), (K.PROCESSING_RUN_ID_RE, "m4run-0123456789abcdef"),
                     (K.SOURCE_RECORD_KEY_RE, "srk1:0123456789abcdef0123456789abcdef")):
        assert rx.match(good) and not rx.match(good + "\n") and not rx.match(good + " ")
    assert K.is_canonical_wsp_id("wsp:building:01ARZ3NDEKTSV4RRFFQ69G5FAV")


def test_the_database_refuses_a_malformed_identifier_and_mints_only_canonical_ones(ops):
    s = setup_scenarios(ops)
    minted = [r[0] for r in ops.rows("SELECT wsp_id FROM asset WHERE kind = 'building'")]
    assert minted and all(K.is_canonical_wsp_id(w) and K.parse_wsp_id(w)["kind"] == "building" for w in minted)
    assert len(set(minted)) == len(minted) == ops.scalar("SELECT count(*) FROM wsp_identity_ledger WHERE wsp_id LIKE 'wsp:building:%'")
    w = ops.worker()
    for bad in ("wsp:building:01ARZ3NDEKTSV4RRFFQ69G5FAV\n", "wsp:building:01arz3ndektsv4rrffq69g5fav", "wsp:building:not-a-ulid",
                "wsp:facility:81ARZ3NDEKTSV4RRFFQ69G5FAV", "building:01ARZ3NDEKTSV4RRFFQ69G5FAV"):
        with pytest.raises(DBAPIError):
            with w.begin() as c:
                c.execute(text("INSERT INTO asset (wsp_id, kind, origin_class) VALUES (:w, 'facility', 'external_reference')"), {"w": bad})
    # an identity that exists cannot be given to another row, or changed
    with pytest.raises(DBAPIError):
        with w.begin() as c:
            c.execute(text("INSERT INTO asset (wsp_id, kind, origin_class) VALUES (:w, 'building', 'satellite_derived')"), {"w": minted[0]})
    with pytest.raises(DBAPIError):
        with w.begin() as c:
            c.execute(text("UPDATE asset SET wsp_id = :n WHERE wsp_id = :w"), {"n": "wsp:building:01ARZ3NDEKTSV4RRFFQ69G5FAV", "w": minted[0]})
    w.dispose()
    assert integrity(ops)["status"] == "PASS" and s["registration"]["identities_created"] >= 0


# ---- registration under concurrency ---------------------------------------------------------------------------------
def test_racing_registrations_of_a_whole_run_issue_each_identity_once(ops):
    """Four registrars start on the same run at the same instant. Exactly the identities one registrar would issue
    exist afterwards — no candidate twice, no source record on two identities — and a replay issues none."""
    gate, reports, errors = threading.Barrier(4), [], []

    def run():
        eng = ops.worker()
        try:
            gate.wait(timeout=10)
            reports.append(R.register_run(eng, ops.rid, policy_id=SYSTEM_POLICY[0], policy_version=SYSTEM_POLICY[1], actor="racer"))
        except Exception as exc:                                         # noqa: BLE001 — a refused racer is expected
            errors.append(exc)
        finally:
            eng.dispose()
    threads = [threading.Thread(target=run) for _ in range(4)]
    [t.start() for t in threads]
    [t.join(timeout=120) for t in threads]
    assert reports, errors                                               # at least one registrar did the work
    assert all("registration" in str(e) or "already running" in str(e) or "lock" in str(e).lower() for e in errors), errors
    issued = ops.scalar("SELECT count(*) FROM asset WHERE kind = 'building'")
    assert issued == sum(r["identities_created"] for r in reports) > 0
    assert ops.scalar("SELECT count(*) FROM identity_admission") == issued == ops.scalar(
        "SELECT count(DISTINCT (run_no, candidate_id)) FROM identity_admission")
    assert ops.scalar("""SELECT count(*) FROM (SELECT external_id FROM asset_xref WHERE valid_to IS NULL
                                               GROUP BY source_id, external_id HAVING count(DISTINCT asset_uid) > 1) x""") == 0
    again = register(ops)
    assert again["identities_created"] == 0 and ops.scalar("SELECT count(*) FROM asset WHERE kind = 'building'") == issued
    assert integrity(ops)["status"] == "PASS"


def evidence_digest(ops) -> dict:
    return {t: ops.rows(f"SELECT count(*), md5(coalesce(string_agg(md5(x::text), '' ORDER BY md5(x::text)), '')) FROM {t} x")[0]
            for t in ("m4_candidate", "m4_candidate_member", "m4_source_footprint", "m4_match_pair", "source_record")}


def test_conversion_keeps_the_m4_candidate_its_records_and_its_confidence(ops):
    """What a provisional M4 candidate carried is still there, value for value, after it became a permanent identity:
    its run and candidate identifier, its member source records with their native identifiers and releases, the
    provenance of its geometry, M4's confidence and pair evidence — read from the tables as the admission schema
    defines them (identity_admission is keyed by asset_uid; its members by (asset_uid, footprint_id))."""
    evidence_before = evidence_digest(ops)
    rep = register(ops)
    assert rep["identities_created"] > 0
    rows = ops.rows("""
        SELECT s.wsp_id, s.asset_uid::text, r.processing_run_id, a.candidate_id, ST_AsEWKB(c.geom) = ST_AsEWKB(g.geom), g.version,
               a.geometry_sha256 = c.geometry_sha256, a.geometry_provenance_uid = g.provenance_uid,
               ARRAY(SELECT f.source_record_key FROM m4_candidate_member m JOIN m4_source_footprint f
                       ON f.run_no = m.run_no AND f.footprint_id = m.footprint_id
                      WHERE m.run_no = a.run_no AND m.candidate_id = a.candidate_id ORDER BY 1),
               ARRAY(SELECT x.external_id FROM asset_xref x WHERE x.asset_uid = a.asset_uid AND x.valid_to IS NULL ORDER BY 1),
               ARRAY(SELECT am.source_record_key FROM identity_admission_member am WHERE am.asset_uid = a.asset_uid ORDER BY 1),
               (SELECT count(*) FROM identity_admission_member am WHERE am.asset_uid = a.asset_uid AND am.is_representative
                   AND am.footprint_id = a.representative_footprint_id),
               EXISTS (SELECT 1 FROM wsp_identity_ledger l WHERE l.wsp_id = s.wsp_id), s.status, s.kind
          FROM identity_admission a JOIN asset s USING (asset_uid) JOIN m4_run r USING (run_no)
          JOIN m4_candidate c ON c.run_no = a.run_no AND c.candidate_id = a.candidate_id
          JOIN v_asset_current_geometry g ON g.asset_uid = a.asset_uid""")
    assert len(rows) == rep["identities_created"]
    for (wsp_id, asset_uid, rid, cand, same_bytes, version, sha_candidate, same_provenance, members, xrefs, admitted,
         representative, in_ledger, state, kind) in rows:
        # the two identities, each what it is: an internal UUID and a permanent external identifier
        assert uuid.UUID(asset_uid).version == 4 and K.is_canonical_wsp_id(wsp_id) and K.parse_wsp_id(wsp_id)["kind"] == kind == "building"
        assert asset_uid not in wsp_id and in_ledger and state == "active"
        assert rid == ops.rid and K.CANDIDATE_ID_RE.match(cand)          # the M4 candidate it came from stays addressable
        assert members == xrefs == admitted and members                  # every member record is referenced, none invented
        assert same_bytes is True and version == 1                       # the candidate's geometry is version 1, byte for byte
        # … the admission records M4's own hash of that geometry (M4 hashes its canonical text, the registry the
        # stored bytes: two definitions, so the bytes above are what is compared) and the provenance of the footprint
        assert sha_candidate and same_provenance
        assert representative == 1
    assert len({r[0] for r in rows}) == len({r[1] for r in rows}) == len(rows)                     # one wsp_id per asset_uid
    # source records: the original identifier and release of every referenced record are those of the source
    refs = ops.rows("""
        SELECT x.external_id, x.source_id, x.source_version, sr.source_release, r.source_native_id IS NOT NULL OR x.source_id LIKE '%%osm%%',
               f.source_id, pr.source_id, pr.layer
          FROM identity_admission a JOIN asset_xref x ON x.asset_uid = a.asset_uid
          JOIN source_record r ON r.source_record_key = x.external_id
          JOIN source_file sf ON sf.file_no = r.file_no JOIN source_release sr ON sr.release_no = sf.release_no
          JOIN m4_source_footprint f ON f.run_no = a.run_no AND f.source_record_key = x.external_id
          JOIN provenance pr ON pr.provenance_uid = a.geometry_provenance_uid""")
    assert refs and len(refs) == sum(len(r[8]) for r in rows)
    for key, xref_source, xref_release, release, _, footprint_source, prov_source, layer in refs:
        assert K.SOURCE_RECORD_KEY_RE.match(key) and xref_source == footprint_source and xref_release == release
        assert layer.startswith("source_footprints:") and prov_source.startswith("footprints.")
    # the confidence M4 gave the candidate is what the references carry (multi-source) — and it is none for a
    # single-source candidate, never an invented 1.0
    confidences = ops.rows("""
            SELECT c.member_count > 1, c.match_confidence, x.match_confidence
              FROM identity_admission a JOIN m4_candidate c ON c.run_no = a.run_no AND c.candidate_id = a.candidate_id
              JOIN asset_xref x ON x.asset_uid = a.asset_uid""")
    assert {r[0] for r in confidences} == {True, False}                  # the fixture holds both kinds
    for multi, m4_conf, xref_conf in confidences:
        assert xref_conf == (m4_conf if multi else None)
        assert m4_conf is None or 0 < m4_conf <= 1
    # M4's pair evidence of a multi-source candidate is still on file, pair by pair, with its rule and features
    pairs = ops.rows("""
        SELECT p.rule, p.match_band, p.iou, p.match_confidence
          FROM identity_admission a JOIN m4_candidate_member ma ON ma.run_no = a.run_no AND ma.candidate_id = a.candidate_id
          JOIN m4_candidate_member mb ON mb.run_no = a.run_no AND mb.candidate_id = a.candidate_id AND mb.footprint_id > ma.footprint_id
          JOIN m4_match_pair p ON p.run_no = a.run_no AND least(p.a_footprint_id, p.b_footprint_id) = ma.footprint_id
                              AND greatest(p.a_footprint_id, p.b_footprint_id) = mb.footprint_id""")
    assert pairs and all(rule and band and iou is not None for rule, band, iou, _ in pairs)
    # the provisional candidates are still exactly what M4 wrote: conversion reads the evidence, it does not edit it
    assert evidence_digest(ops) == evidence_before
    # candidates the policy does not cover were NOT converted, and say why
    not_issued = {k: v for k, v in rep["outcomes"].items() if k not in ("created", "reconciled")}
    assert sum(not_issued.values()) + rep["identities_created"] + rep["outcomes"].get("reconciled", 0) == rep["candidates_examined"]
    assert not_issued and ops.scalar("""SELECT count(*) FROM m4_candidate c JOIN m4_run r USING (run_no)
                                         WHERE r.processing_run_id = :r AND twin_candidate_state(c.run_no, c.candidate_id) = 'candidate'
                                           AND NOT EXISTS (SELECT 1 FROM identity_admission a WHERE a.run_no = c.run_no
                                                             AND a.candidate_id = c.candidate_id)""", r=ops.rid) == sum(not_issued.values())
    # idempotency: converting again converts nothing and changes nothing
    snapshot = registry_digest(ops)
    again = register(ops)
    assert again["identities_created"] == 0 and registry_digest(ops) == snapshot
    # reconciliation: the SAME source records seen in another run resolve to the SAME identities — none is minted twice
    identities = {r[0] for r in rows}
    rid_b = ops.import_run("b")
    rep_b = register(ops, run=rid_b)
    assert rep_b["outcomes"].get("reconciled", 0) > 0
    resolved = ops.rows("""SELECT s.wsp_id, x.resolution_kind FROM identity_resolution x JOIN asset s USING (asset_uid)
                             JOIN m4_run r USING (run_no) WHERE r.processing_run_id = :r""", r=rid_b)
    assert resolved and {w for w, _ in resolved} <= identities and {k for _, k in resolved} == {"source_record_identity"}
    assert ops.scalar("SELECT count(*) FROM asset WHERE kind = 'building'") == len(identities) + rep_b["identities_created"]
    assert {r[0] for r in ops.rows("SELECT wsp_id FROM asset WHERE kind = 'building'")} >= identities             # none replaced
    assert integrity(ops)["status"] == "PASS"


# ---- idempotency: one key, one operation ----------------------------------------------------------------------------
def test_independent_operations_get_keys_of_their_own():
    keys = [fresh_key(label) for label in ("a-decision", "a-decision", "the-split-that-ends-it") for _ in range(200)]
    assert len(set(keys)) == len(keys) and all(8 <= len(k) <= 200 for k in keys)
    assert len(fresh_key("x" * 500)) <= 200                              # whatever the label, the key fits the column


def test_the_same_key_with_the_same_content_is_a_replay_and_with_other_content_is_refused(ops):
    """Application-level idempotency, for each of the three operations that take a key: a decision request, an
    admission, a unit registration. Same key + same content: the first result again, nothing new on file. Same key +
    other content: IdempotencyConflict, nothing changed."""
    # an admission (before anything else is registered: these two candidates have no identity yet)
    w = ops.worker()
    cand, far = ops.candidate("ADJACENT"), ops.candidate("MARGINAL")
    admit = lambda c=cand, key="replay-admission-request", **kw: A.admit(   # noqa: E731
        w, processing_run_id=ops.rid, candidate_id=c, idempotency_key=key,
        **{"policy_id": SYSTEM_POLICY[0], "policy_version": SYSTEM_POLICY[1], "actor": "test", "reason": "synthetic", **kw})
    a1 = admit()
    assets = ops.scalar("SELECT count(*) FROM asset")
    a2 = admit()
    assert a1.created and not a2.created and (a2.wsp_id, a2.asset_uid, a2.outcome) == (a1.wsp_id, a1.asset_uid, "idempotent_replay")
    with pytest.raises(A.IdempotencyConflict):
        admit(c=far)                                                     # the key names another candidate
    a3 = admit(key="another-key-for-the-same-candidate")                 # another key, the same candidate: the same identity
    assert (a3.wsp_id, a3.created, a3.outcome) == (a1.wsp_id, False, "candidate_already_admitted")
    assert ops.scalar("SELECT count(*) FROM asset") == assets
    # a decision request
    s = setup_scenarios(ops)
    p = ops.proposal(candidate_id=ops.candidate("SAME", "microsoft"), b_wsp=s["assets"]["SAME"].wsp_id)
    other = ops.proposal(a_wsp=s["assets"]["DUP"].wsp_id, b_wsp=s["assets"]["DUP_M"].wsp_id)
    re = reviewer_engine(ops.db)
    submit = lambda prop=p, key="replay-decision-request", **kw: J.submit(   # noqa: E731
        re, proposal_uid=prop["proposal_uid"], evidence_fingerprint=prop["evidence_fingerprint"],
        **{"outcome": "different", "reason": "two houses (synthetic)", "idempotency_key": key, **REVIEWER, **kw})
    first = submit()
    assert first["replay"] is False
    for _ in range(3):
        again = submit()
        assert again == {**first, "replay": True}
    assert ops.scalar("SELECT count(*) FROM adjudication_request") == 1
    # another reviewer under the same key. Twin 0021: the database hears a DESIGNATED reviewer only, so an account
    # that is not one is refused before the key is even looked at (nothing filed, the request on file untouched) …
    with pytest.raises(J.AdjudicationNotAuthorised, match="not designated for identity_review"):
        submit(reviewer_subject="weespas-user-0999")
    assert ops.scalar("SELECT count(*) FROM adjudication_request") == 1
    # … and once it is a reviewer (TEST FIXTURE designation), the key with ITS decision is other content: a conflict
    designate_reviewers(ops.db, "weespas-user-0999")
    for change in ({"outcome": "same"}, {"reason": "another reason (synthetic)"}, {"reviewer_subject": "weespas-user-0999"},
                   {"outcome": "not_a_building", "payload": {"applies_to": "candidate"}}, {"prop": other}):
        with pytest.raises(A.IdempotencyConflict):
            submit(**change)
    assert ops.scalar("SELECT count(*) FROM adjudication_request") == 1
    assert ops.rows("SELECT reviewer_subject, outcome, reason FROM adjudication_request") == [
        (REVIEWER["reviewer_subject"], "different", "two houses (synthetic)")]
    # the decision itself: applied once; applying the request again returns the decision on record
    one, two = J.apply(w, first["request_uid"]), J.apply(w, first["request_uid"])
    assert (one["status"], one["replay"], two["status"], two["replay"]) == ("applied", False, "applied", True)
    assert one["adjudication_uid"] == two["adjudication_uid"] and ops.scalar("SELECT count(*) FROM identity_adjudication") == 1
    assert submit() == {**first, "replay": True}                         # … and filing it again is still a replay
    re.dispose()
    # a unit registration
    prov = simulated_provenance(ops.db)
    reg = lambda key="replay-unit-registration", **kw: H.register_unit(   # noqa: E731
        w, **{"kind": "dwelling", "provenance_uid": prov, "basis": "synthetic", "actor_subject": "weespas-user-0042",
              "idempotency_key": key, "parent_wsp_id": a1.wsp_id, **kw})
    u1, u2 = reg(), reg()
    assert u1["created"] and not u2["created"] and u2["wsp_id"] == u1["wsp_id"]
    for change in ({"kind": "building_part"}, {"parent_wsp_id": s["assets"]["FAR"].wsp_id}, {"attributes": {"level": 3}}):
        with pytest.raises(A.IdempotencyConflict):
            reg(**change)
    assert ops.scalar("SELECT count(*) FROM asset WHERE kind IN ('dwelling', 'building_part')") == 1
    w.dispose()
    assert integrity(ops)["status"] == "PASS"


def test_racing_requests_with_one_key_file_one_request_and_make_one_decision(ops):
    """Eight sessions send the SAME decision with the SAME key at the same instant (a double click, a retry storm):
    one request is on file and every caller gets it. Eight more send DIFFERENT content under one key: one is filed,
    the others are refused. Then eight workers apply at once: one decision."""
    s = setup_scenarios(ops)
    p = ops.proposal(candidate_id=ops.candidate("SAME", "microsoft"), b_wsp=s["assets"]["SAME"].wsp_id)
    n = 8

    def race(make):
        gate, results, errors = threading.Barrier(n), [], []

        def run(i):
            eng = reviewer_engine(ops.db)
            try:
                gate.wait(timeout=20)
                results.append(make(eng, i))
            except Exception as exc:                                     # noqa: BLE001 — sorted out by the caller
                errors.append(exc)
            finally:
                eng.dispose()
        threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
        [t.start() for t in threads]
        [t.join(timeout=60) for t in threads]
        return results, errors
    same, errors = race(lambda eng, i: J.submit(eng, proposal_uid=p["proposal_uid"], evidence_fingerprint=p["evidence_fingerprint"],
                                                outcome="same", reason="one house (synthetic)", idempotency_key="racing-identical-request",
                                                **REVIEWER))
    assert not errors and len(same) == n
    assert len({r["request_uid"] for r in same}) == 1 and sorted(r["replay"] for r in same) == [False] + [True] * (n - 1)
    assert ops.scalar("SELECT count(*) FROM adjudication_request") == 1
    differing, errors = race(lambda eng, i: J.submit(eng, proposal_uid=p["proposal_uid"], evidence_fingerprint=p["evidence_fingerprint"],
                                                     outcome="different", reason=f"reason number {i} (synthetic)",
                                                     idempotency_key="racing-conflicting-request", **REVIEWER))
    assert len(differing) == 1 and len(errors) == n - 1 and all(isinstance(e, A.IdempotencyConflict) for e in errors), errors
    assert ops.scalar("SELECT count(*) FROM adjudication_request") == 2
    # the two requests conflict ('same' and 'different' about one evidence): applied by racing workers, one wins
    uids = [same[0]["request_uid"], differing[0]["request_uid"]]
    gate, applied, errors = threading.Barrier(n), [], []

    def work(uid):
        eng = ops.worker()
        try:
            gate.wait(timeout=20)
            applied.append(J.apply(eng, uid))
        except Exception as exc:                                         # noqa: BLE001
            errors.append(exc)
        finally:
            eng.dispose()
    threads = [threading.Thread(target=work, args=(uids[i % 2],)) for i in range(n)]
    [t.start() for t in threads]
    [t.join(timeout=120) for t in threads]
    assert not errors and len(applied) == n
    assert ops.rows("SELECT status, count(*) FROM identity_adjudication GROUP BY 1 ORDER BY 1") == [("applied", 1), ("refused", 1)]
    assert len({r["adjudication_uid"] for r in applied}) == 2 and sum(1 for r in applied if not r["replay"]) == 2
    assert integrity(ops)["status"] == "PASS"


# ---- migration 0010: hierarchy, units, lineage shapes, server-assigned columns --------------------------------------
PARCEL = "SRID=4326;POLYGON((36.8 -1.3, 36.801 -1.3, 36.801 -1.299, 36.8 -1.299, 36.8 -1.3))"


def unit(ops, kind, prov, key, **kw):
    eng = ops.worker()
    try:
        return H.register_unit(eng, kind=kind, provenance_uid=prov, basis="synthetic test unit", actor_subject="weespas-user-0042",
                               idempotency_key=fresh_key(key), **kw)
    finally:
        eng.dispose()


def test_a_building_is_on_one_parcel_on_any_date(ops):
    """WS1.a allowed two parcel relations to overlap in valid time once the first had an end date."""
    b = ops.admit(ops.candidate("FAR"))
    prov = simulated_provenance(ops.db)
    p1, p2, p3 = (unit(ops, "parcel", prov, f"overlap-parcel-{i}", geometry=PARCEL) for i in (1, 2, 3))
    w = ops.worker()
    link = lambda p, **kw: H.link(w, parent_wsp_id=p["wsp_id"], child_wsp_id=b.wsp_id, provenance_uid=prov, basis="synthetic",   # noqa: E731
                                  actor_subject="weespas-user-0042", **kw)
    rel = link(p1, valid_from=dt.date(2020, 1, 1))
    H.end_relation(w, rel, valid_to=dt.date(2024, 6, 30))
    with pytest.raises(H.HierarchyRefused, match="already has a parcel_contains_building relation in that period"):
        link(p2, valid_from=dt.date(2023, 1, 1))                         # overlaps 2023-01-01 … 2024-06-30
    with pytest.raises(H.HierarchyRefused, match="in that period"):
        link(p2)                                                         # no start date: holds for all time
    link(p2, valid_from=dt.date(2024, 6, 30))                            # the day the first ended: [from, to) do not overlap
    with pytest.raises(H.HierarchyRefused):
        link(p3, valid_from=dt.date(2025, 1, 1))                         # p2 is current
    w.dispose()
    read = ops.db.api()
    with read.connect() as c:
        for day, want in ((dt.date(2022, 5, 1), p1), (dt.date(2024, 6, 29), p1), (dt.date(2024, 6, 30), p2), (dt.date(2026, 1, 1), p2)):
            assert [r["parent_wsp_id"] for r in H.parents(c, b.wsp_id, valid_at=day)] == [want["wsp_id"]], day
    read.dispose()
    # a relation recorded in error is superseded (system time) and no longer blocks the correct one
    w = ops.worker()
    cur_rel = ops.scalar("SELECT relation_uid::text FROM asset_hierarchy WHERE valid_to IS NULL AND superseded_at IS NULL")
    H.supersede_relation(w, cur_rel)
    link(p3, valid_from=dt.date(2024, 6, 30))
    w.dispose()


def test_a_dwelling_is_in_one_building_and_no_asset_is_its_own_parent(ops):
    b1, b2 = ops.admit(ops.candidate("FAR")), ops.admit(ops.candidate("SAME"))
    prov = simulated_provenance(ops.db)
    part1 = unit(ops, "building_part", prov, "one-building-part-1", parent_wsp_id=b1.wsp_id)
    part2 = unit(ops, "building_part", prov, "one-building-part-2", parent_wsp_id=b2.wsp_id)
    d = unit(ops, "dwelling", prov, "one-building-dwell-1", parent_wsp_id=b1.wsp_id)
    w = ops.worker()
    with pytest.raises(H.HierarchyRefused, match="already in another building"):
        H.link(w, parent_wsp_id=part2["wsp_id"], child_wsp_id=d["wsp_id"], provenance_uid=prov, basis="x", actor_subject="s")
    rel = H.link(w, parent_wsp_id=part1["wsp_id"], child_wsp_id=d["wsp_id"], provenance_uid=prov, basis="synthetic: flat in the east wing",
                 actor_subject="weespas-user-0042")                     # the part of ITS building: accepted
    assert rel
    # the other direction: a dwelling of a part of b2 cannot also be registered directly under b1
    d2 = unit(ops, "dwelling", prov, "one-building-dwell-2", parent_wsp_id=part2["wsp_id"])
    with pytest.raises(H.HierarchyRefused, match="already in another building"):
        H.link(w, parent_wsp_id=b1.wsp_id, child_wsp_id=d2["wsp_id"], provenance_uid=prov, basis="x", actor_subject="s")
    # invalid pairs, by kind: nothing but parcel→building, building→part, building→dwelling, part→dwelling
    parcel = unit(ops, "parcel", prov, "one-building-parcel", geometry=PARCEL)
    for parent, child in ((d["wsp_id"], part1["wsp_id"]), (parcel["wsp_id"], part1["wsp_id"]), (parcel["wsp_id"], d["wsp_id"]),
                          (part1["wsp_id"], part2["wsp_id"]), (d["wsp_id"], d2["wsp_id"]), (b1.wsp_id, parcel["wsp_id"]),
                          (b1.wsp_id, b1.wsp_id)):
        with pytest.raises(H.HierarchyRefused):
            H.link(w, parent_wsp_id=parent, child_wsp_id=child, provenance_uid=prov, basis="x", actor_subject="s")
    # a self-parent and a cycle are refused by the table itself, whoever writes
    uid = lambda wsp: ops.scalar("SELECT asset_uid::text FROM asset WHERE wsp_id = :w", w=wsp)   # noqa: E731
    for parent, child, relation in ((b1.wsp_id, b1.wsp_id, "building_has_part"), (part1["wsp_id"], b1.wsp_id, "building_has_part"),
                                    (d["wsp_id"], part1["wsp_id"], "part_has_dwelling")):
        with pytest.raises(DBAPIError):
            with w.begin() as c:
                c.execute(text("""INSERT INTO asset_hierarchy (parent_uid, child_uid, relation, access_class, provenance_uid, basis, actor_subject)
                                  VALUES (CAST(:p AS uuid), CAST(:c AS uuid), :r, 'restricted', CAST(:prov AS uuid), 'x', 's')"""),
                          {"p": uid(parent), "c": uid(child), "r": relation, "prov": prov})
    w.dispose()


def test_units_end_with_their_building_and_stay_ended(ops):
    """Every way a building identity ends — and the units it had. WS1.a covered demolition only, and a unit that
    had been ended could be set active again by a plain UPDATE (the final-state rule covered admitted buildings)."""
    s = setup_scenarios(ops)
    prov = simulated_provenance(ops.db)
    units = {}
    for name in ("FAR", "SPLIT", "MERGE_A", "SAME"):
        b = s["assets"][name]
        units[name] = (unit(ops, "building_part", prov, f"ends-part-{name}", parent_wsp_id=b.wsp_id)["wsp_id"],
                       unit(ops, "dwelling", prov, f"ends-dwelling-{name}", parent_wsp_id=b.wsp_id)["wsp_id"])
    w = ops.worker()
    L.demolish(w, s["assets"]["FAR"].wsp_id, actor="county", reason="demolished (synthetic)", effective_date=dt.date(2026, 8, 1))
    w.dispose()
    p = ops.proposal(candidate_id=ops.candidate("SPLIT_1", "microsoft"), b_wsp=s["assets"]["SPLIT"].wsp_id)
    assert decide(ops, p, "split", key="units-end-split-1", payload={"children": [cand_ref(ops, "SPLIT_1"), cand_ref(ops, "SPLIT_2")]})[
        "status"] == "applied"
    p = ops.proposal(candidate_id=ops.candidate("MERGE", "microsoft"), b_wsp=s["assets"]["MERGE_A"].wsp_id)
    assert decide(ops, p, "merge", key="units-end-merge-1", merge_kind="physical_merge",
                  payload={"merged_wsp_ids": [s["assets"]["MERGE_A"].wsp_id, s["assets"]["MERGE_B"].wsp_id],
                           "effective_date": "2026-09-01"})["status"] == "applied"
    for name in ("FAR", "SPLIT", "MERGE_A"):
        assert [status(ops, u) for u in units[name]] == ["demolished", "demolished"], name
        assert ops.scalar("""SELECT count(*) FROM asset_hierarchy h JOIN asset c ON c.asset_uid = h.child_uid
                              WHERE c.wsp_id = ANY (:u) AND h.valid_to IS NULL AND h.superseded_at IS NULL""", u=list(units[name])) == 0
    assert [status(ops, u) for u in units["SAME"]] == ["active", "active"]                      # an untouched building keeps its units
    # ended units stay ended: the identifier is not put back into use, by anyone holding the worker credential
    w = ops.worker()
    for u in units["FAR"]:
        with pytest.raises(DBAPIError, match="a final state"):
            with w.begin() as c:
                c.execute(text("UPDATE asset SET status = 'active', valid_to = NULL WHERE wsp_id = :w"), {"w": u})
    # nothing new is attached to a building that is gone
    with pytest.raises(H.HierarchyRefused):
        unit(ops, "dwelling", prov, "ends-late-dwelling", parent_wsp_id=s["assets"]["FAR"].wsp_id)
    w.dispose()
    assert integrity(ops)["status"] == "PASS"


def test_lineage_events_name_each_asset_once_and_a_merge_never_succeeds_itself(ops):
    s = setup_scenarios(ops)
    a, b, c3 = (ops.scalar("SELECT asset_uid::text FROM asset WHERE wsp_id = :w", w=s["assets"][k].wsp_id) for k in ("MERGE_A", "MERGE_B", "FAR"))
    w = ops.worker()
    ins = text("INSERT INTO asset_lineage (event_type, from_assets, to_assets, evidence_ref) VALUES (:t, CAST(:f AS uuid[]), CAST(:o AS uuid[]), 'x')")
    for event, frm, to in (("merge", [a, b], [a]), ("merge", [a, a], [c3]), ("split", [a], [b, b]), ("split", [a], [b, a]),
                           ("merge", [a, b], [c3, c3])):
        with pytest.raises(DBAPIError):
            with w.begin() as c:
                c.execute(ins, {"t": event, "f": "{" + ",".join(frm) + "}", "o": "{" + ",".join(to) + "}"})
    w.dispose()
    assert ops.scalar("SELECT count(*) FROM asset_lineage") == 0


def test_when_and_by_whom_a_request_or_an_audit_record_was_written_is_assigned_by_the_server(ops):
    """WS1.a: the reviewer credential could write `submitted_at` (the queue is oldest-first) and `recorded_by`."""
    s = setup_scenarios(ops)
    p = ops.proposal(candidate_id=ops.candidate("SAME", "microsoft"), b_wsp=s["assets"]["SAME"].wsp_id)
    first = file(ops, p, "different", key="server-time-0001")
    re = reviewer_engine(ops.db)
    back_dated = text("""
        INSERT INTO adjudication_request (idempotency_key, request_sha256, proposal_uid, evidence_fingerprint, outcome, reason,
                                          reviewer_subject, reviewer_role, authorization_evidence, submitted_at, recorded_by)
        VALUES ('server-time-0002', :sha, CAST(:p AS uuid), :fp, 'same', 'back-dated (synthetic)', :sub, 'staff', '{}',
                '2001-01-01T00:00:00Z', 'somebody_else') RETURNING request_uid::text""")
    args = {"sha": "1" * 64, "p": p["proposal_uid"], "fp": p["evidence_fingerprint"]}
    session = lambda c: DBA.establish(c, twin_assertion(REVIEWER["reviewer_subject"], "staff"), DBA.AUD_TWIN)   # noqa: E731
    # by whom, since twin 0021: the reviewer of a request is the VERIFIED session's, never the row's — without a session,
    # or naming another account than the session's (WS1.a's forged row did), the back-dated row is not filed at all
    for sub, verified, why in ((REVIEWER["reviewer_subject"], False, "no verified session"),
                               ("weespas-user-0099", True, "names another account or role than the verified caller")):
        with pytest.raises(DBAPIError, match=why) as refused:
            with re.begin() as c:
                if verified:
                    session(c)
                c.execute(back_dated, {**args, "sub": sub})
        assert refused.value.orig.pgcode == "42501"
    assert ops.rows("SELECT request_uid::text FROM adjudication_request") == [(first,)]
    # when, and by which database role: the verified reviewer writes `submitted_at` and `recorded_by` — the server's stand
    with re.begin() as c:
        session(c)
        forged = c.execute(back_dated, {**args, "sub": REVIEWER["reviewer_subject"]}).scalar()
    rows = dict((r[0], r[1:]) for r in ops.rows("SELECT request_uid::text, submitted_at > now() - interval '5 minutes', recorded_by "
                                                 "FROM adjudication_request"))
    role = ops.rows("SELECT rolname FROM pg_roles WHERE rolname LIKE '%twin_reviewer'")[0][0]
    assert rows[forged] == (True, role) and rows[first] == (True, role)
    # the audit record. Twin 0021: the reviewer credential no longer INSERTs one at all (with or without a session) …
    audit_forged = text("INSERT INTO restricted_access_audit (subject, role, action, reason, request_id, at, recorded_by) "
                        "VALUES ('weespas-user-0099', 'staff', 'x.read', 'a reason', 'req-00000001', '2001-01-01T00:00:00Z', 'somebody_else')")
    for verified in (False, True):
        with pytest.raises(DBAPIError, match="permission denied for table restricted_access_audit") as refused:
            with re.begin() as c:
                if verified:
                    session(c)
                c.execute(audit_forged)
        assert refused.value.orig.pgcode == "42501"
    assert ops.scalar("SELECT count(*) FROM restricted_access_audit") == 0
    # … the audited functions write it (they take no time and no author), and both of a read's records carry the
    # server's time and the database role that asked
    d = dwelling(ops, s["assets"]["FAR"], idem="server-time-dwelling")
    doc = restricted_read(re, d["wsp_id"], "asset", "checking a unit report (synthetic)", "req-00000002",
                          REVIEWER["reviewer_subject"], "staff")
    assert doc["data"]["wsp_id"] == d["wsp_id"]
    audit = "SELECT action, subject, at > now() - interval '5 minutes', recorded_by FROM restricted_access_audit ORDER BY at"
    assert ops.rows(audit) == [("asset.read_requested", REVIEWER["reviewer_subject"], True, role),
                               ("asset.read_restricted", REVIEWER["reviewer_subject"], True, role)]
    re.dispose()
    # … and the rule of migration 0010 itself still stands for a writer that CAN insert the table (the migration
    # credential, a TEST FIXTURE row): a forged time and author are replaced by the server's
    mig = ops.db.migration_engine()
    with mig.begin() as c:
        migrator = c.execute(text("SELECT session_user")).scalar()
        c.execute(audit_forged)
    mig.dispose()
    assert migrator != "somebody_else" and ops.rows(audit)[2:] == [("x.read", "weespas-user-0099", True, migrator)]
    w = ops.worker()
    with w.connect() as c:
        assert J.pending(c) == [first, forged]                           # the queue order is the order of arrival
    w.dispose()


def test_a_duplicate_correction_carries_the_units_and_a_retirement_withdraws_them(ops):
    """WS1.a: parts and dwellings registered under the duplicate stayed 'active' with current relations to a retired
    identity, and nothing reached the surviving one; a retired building kept active units."""
    s = setup_scenarios(ops)
    dup, dup_m = s["assets"]["DUP"], s["assets"]["DUP_M"]
    loser = ops.scalar("SELECT wsp_id FROM asset WHERE wsp_id IN (:a, :b) ORDER BY created_at DESC, wsp_id DESC LIMIT 1", a=dup.wsp_id, b=dup_m.wsp_id)
    keeper = dup.wsp_id if loser == dup_m.wsp_id else dup_m.wsp_id
    prov = simulated_provenance(ops.db)
    part = unit(ops, "building_part", prov, "carry-part-00001", parent_wsp_id=loser)
    d_in_part = unit(ops, "dwelling", prov, "carry-dwelling-01", parent_wsp_id=part["wsp_id"])
    d_direct = unit(ops, "dwelling", prov, "carry-dwelling-02", parent_wsp_id=loser)
    parcel = unit(ops, "parcel", prov, "carry-parcel-0001", geometry=PARCEL)
    w = ops.worker()
    H.link(w, parent_wsp_id=parcel["wsp_id"], child_wsp_id=loser, provenance_uid=prov, basis="synthetic", actor_subject="s",
           valid_from=dt.date(2020, 1, 1))
    w.dispose()
    p = ops.proposal(a_wsp=dup.wsp_id, b_wsp=dup_m.wsp_id)
    assert decide(ops, p, "merge", key="carry-units-0001", merge_kind="duplicate_correction")["status"] == "applied"
    assert status(ops, loser) == "retired" and status(ops, keeper) == "active"
    assert [status(ops, u["wsp_id"]) for u in (part, d_in_part, d_direct, parcel)] == ["active"] * 4      # the units are the building's
    # restricted relations are read with a credential that may read them (twin 0018: row-level security — the API's
    # read credential sees the public relations only, checked at the end)
    api_read = ops.db.api()
    with api_read.connect() as c:
        assert {(r["relation"], r["child_wsp_id"]) for r in H.children(c, keeper, include_restricted=True)} == {
            ("building_has_part", part["wsp_id"])}
    api_read.dispose()
    read = ops.db.worker()
    with read.connect() as c:
        kids = {(r["relation"], r["child_wsp_id"]) for r in H.children(c, keeper, include_restricted=True)}
        assert kids == {("building_has_part", part["wsp_id"]), ("building_has_dwelling", d_direct["wsp_id"])}
        assert [r["child_wsp_id"] for r in H.children(c, part["wsp_id"], include_restricted=True)] == [d_in_part["wsp_id"]]
        assert [r["parent_wsp_id"] for r in H.parents(c, keeper)] == [parcel["wsp_id"]]
        assert H.children(c, loser, include_restricted=True) == [] and H.parents(c, loser) == []           # nothing current on the duplicate
        # system time: before the correction the registry believed the units were the duplicate's — that is still on record
        then = ops.scalar("SELECT min(superseded_at) - interval '1 millisecond' FROM asset_hierarchy WHERE superseded_at IS NOT NULL")
        assert {r["child_wsp_id"] for r in H.children(c, loser, include_restricted=True, known_at=then)} == {part["wsp_id"], d_direct["wsp_id"]}
    read.dispose()
    assert ops.scalar("SELECT count(*) FROM asset_hierarchy WHERE basis LIKE '%carried over by duplicate correction%'") == 3
    assert integrity(ops)["status"] == "PASS"
    # a retirement (the identity is withdrawn: it is not a building) withdraws its units with it
    far = s["assets"]["FAR"]
    u1 = unit(ops, "building_part", prov, "retire-part-0001", parent_wsp_id=far.wsp_id)
    u2 = unit(ops, "dwelling", prov, "retire-dwelling-1", parent_wsp_id=far.wsp_id)
    w = ops.worker()
    L.retire(w, far.wsp_id, actor="registrar", reason="not a building (synthetic)")
    w.dispose()
    assert [status(ops, x["wsp_id"]) for x in (u1, u2)] == ["retired", "retired"]
    report = integrity(ops)
    assert report["status"] == "PASS" and report["violations"]["current_units_of_ended_assets"] == 0
