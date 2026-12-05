"""M5.2 Workstream 1, deliverable A — the identity registry in operation: registration (create / reconcile / hold),
idempotency, uniqueness, concurrency, source-release updates, non-reuse, and the separation of issuing an identity
from adjudicating one. SYNTHETIC fixtures only (tests/operations_support.py)."""
from __future__ import annotations

import datetime as dt
import threading

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.twin.identity import adjudication as J
from PE.twin.identity import admission as A
from PE.twin.identity import keys as K
from PE.twin.identity import lifecycle as L
from PE.twin.identity import matching as M
from PE.twin.identity import registration as R

from .operations_support import (REVIEWER, STRICT_POLICY, SYSTEM_POLICY, ops, reviewer_engine,  # noqa: F401
                                 ws1_runs, ws1_template)


def register(ops, policy=SYSTEM_POLICY, run=None, **kw):
    eng = ops.worker()
    try:
        return R.register_run(eng, run or ops.rid, policy_id=policy[0], policy_version=policy[1], actor="registrar", **kw)
    finally:
        eng.dispose()


def match(ops, run=None, **kw):
    eng = ops.worker()
    try:
        return M.run_matching(eng, run or ops.rid, **kw)
    finally:
        eng.dispose()


def decide(ops, proposal: dict, outcome: str, *, key: str, reason: str = "synthetic decision", **kw) -> dict:
    """File a reviewer's decision through the reviewer credential and apply it as the worker."""
    re, w = reviewer_engine(ops.db), ops.worker()
    try:
        filed = J.submit(re, proposal_uid=proposal["proposal_uid"], evidence_fingerprint=proposal["evidence_fingerprint"],
                         outcome=outcome, reason=reason, idempotency_key=key, **REVIEWER, **kw)
        return {**J.apply(w, filed["request_uid"]), "request_uid": filed["request_uid"]}
    finally:
        re.dispose()
        w.dispose()


def integrity(ops) -> dict:
    eng = ops.worker()
    try:
        with eng.connect() as c:
            return R.registry_integrity(c)
    finally:
        eng.dispose()


# ---- registration: unique, idempotent, explained -------------------------------------------------------------------
def test_registration_issues_unique_permanent_identities_and_a_replay_issues_none(ops):
    first = register(ops)
    assert first["candidates_examined"] == ops.scalar("SELECT count(*) FROM m4_candidate")
    created = first["outcomes"]["created"]
    assert created > 30 and first["identities_created"] == created
    ids = [r[0] for r in ops.rows("SELECT wsp_id FROM asset")]
    assert len(ids) == created == len(set(ids))                                   # 100 % unique
    assert all(K.is_canonical_wsp_id(w) and w.startswith("wsp:building:") for w in ids)
    assert ops.scalar("SELECT count(*) FROM wsp_identity_ledger") == created      # every identifier is on the ledger
    # one admission, one first geometry version and one open reference per member record — nothing else
    assert ops.scalar("SELECT count(*) FROM identity_admission") == created
    assert ops.scalar("SELECT count(*) FROM asset_geometry_version WHERE version = 1") == created
    members = ops.scalar("SELECT count(*) FROM identity_admission_member")
    assert ops.scalar("SELECT count(*) FROM asset_xref WHERE valid_to IS NULL") == members
    before = ops.rows("SELECT wsp_id, asset_uid::text FROM asset ORDER BY 1")
    xrefs = ops.rows("SELECT asset_uid::text, source_id, external_id, source_version, valid_from FROM asset_xref ORDER BY 1, 2, 3")
    # replay: the same run, the same policy
    again = register(ops)
    assert again["identities_created"] == 0 and "created" not in again["outcomes"]
    assert again["outcomes"] == {k: v for k, v in first["outcomes"].items() if k != "created"}     # held stays held
    assert ops.rows("SELECT wsp_id, asset_uid::text FROM asset ORDER BY 1") == before
    assert ops.rows("SELECT asset_uid::text, source_id, external_id, source_version, valid_from FROM asset_xref ORDER BY 1, 2, 3") == xrefs
    assert integrity(ops)["status"] == "PASS"


def test_eligibility_comes_from_the_m4_contract_and_the_policy_not_from_this_code(ops):
    """The strict policy (the shape of owner decision D-1) admits unflagged single-source candidates only; what
    it leaves out is reported with the M4 fact that excludes it — and stays a candidate."""
    rep = register(ops, STRICT_POLICY)
    flagged = ops.scalar("SELECT count(*) FROM m4_candidate WHERE review_required AND candidate_status = 'single_source'")
    multi = ops.scalar("SELECT count(*) FROM m4_candidate WHERE candidate_status = 'multi_source_consistent'")
    assert rep["reasons"]["not_eligible:flagged_for_review_by_m4"] == flagged > 0
    assert rep["reasons"]["not_eligible:m4_status:multi_source_consistent"] == multi > 0
    assert rep["reasons"]["not_eligible:m4_status:ambiguous"] == 1
    assert rep["reasons"]["not_eligible:m4_status:within_source_duplicate"] == 1
    admitted = ops.rows("""SELECT DISTINCT c.candidate_status, c.review_required, c.n_sources
                             FROM identity_admission a JOIN m4_candidate c USING (run_no, candidate_id)""")
    assert admitted == [("single_source", False, 1)]
    # every candidate is accounted for, and the ones not registered are still candidates (no decision was invented)
    assert sum(rep["outcomes"].values()) == rep["candidates_examined"] == ops.scalar("SELECT count(*) FROM m4_candidate")
    assert ops.scalar("SELECT count(*) FROM identity_decision WHERE decision <> 'admit'") == 0
    by_county = rep["by_county"]
    assert set(by_county) == {"mombasa", "nairobi", "nakuru"} and "google" in rep["by_source_combination"]


def test_a_policy_that_does_not_exist_or_is_not_for_the_system_registers_nothing(ops):
    eng = ops.worker()
    with pytest.raises(A.NotFound):
        R.register_run(eng, ops.rid, policy_id="test.nothing", policy_version=1, actor="x")
    rep = R.register_run(eng, ops.rid, policy_id="test.ws1-reviewer", policy_version=1, actor="x")
    eng.dispose()
    assert set(rep["outcomes"]) == {"not_eligible"} and ops.scalar("SELECT count(*) FROM asset") == 0
    assert set(rep["reasons"]) == {"not_eligible:policy_does_not_allow_system_decisions"}


# ---- reconciliation: the same source records in another run --------------------------------------------------------
def test_the_same_source_records_in_another_run_resolve_to_the_same_identities(ops):
    register(ops)
    assets = ops.scalar("SELECT count(*) FROM asset")
    refs = ops.rows("SELECT asset_uid::text, source_id, external_id, valid_from, valid_to FROM asset_xref ORDER BY 1, 2, 3")
    run_b = ops.import_run("b")                      # the SAME acquisition, another matching parameter: other candidate ids
    assert run_b != ops.rid
    rep = register(ops, run=run_b)
    # No record that has an identity gets another one, and no reference is added, moved or closed …
    old = ops.rows("""SELECT asset_uid::text, source_id, external_id, valid_from, valid_to FROM asset_xref
                       WHERE asset_uid IN (SELECT asset_uid FROM identity_admission a JOIN m4_run r USING (run_no)
                                            WHERE r.processing_run_id = :a) ORDER BY 1, 2, 3""", a=ops.rid)
    assert old == refs
    assert ops.scalar("SELECT count(*) FROM (SELECT external_id FROM asset_xref GROUP BY 1 HAVING count(*) > 1) x") == 0
    assert rep["outcomes"]["reconciled"] > 30
    # … and an identity is created in B only for records that had NONE: B groups the footprints of A's one
    # 'ambiguous' group differently (another matching parameter), so a part of it is an eligible candidate now.
    created_b = ops.rows("""SELECT a.candidate_id FROM identity_admission a JOIN m4_run r USING (run_no)
                             WHERE r.processing_run_id = :b""", b=run_b)
    assert rep["identities_created"] == len(created_b) == ops.scalar("SELECT count(*) FROM asset") - assets
    for (cand_b,) in created_b:
        in_a = ops.rows("""
            SELECT DISTINCT ca.candidate_status, twin_candidate_state(ca.run_no, ca.candidate_id)
              FROM m4_candidate_member mb JOIN m4_source_footprint fb USING (run_no, footprint_id)
              JOIN m4_source_footprint fa ON fa.source_record_key = fb.source_record_key AND fa.run_no <> fb.run_no
              JOIN m4_candidate_member ma ON ma.run_no = fa.run_no AND ma.footprint_id = fa.footprint_id
              JOIN m4_candidate ca ON ca.run_no = ma.run_no AND ca.candidate_id = ma.candidate_id
             WHERE mb.candidate_id = :c""", c=cand_b)
        assert in_a and all(state == "candidate" for _status, state in in_a), in_a       # never admitted in A
    # every reconciled candidate of B stands for exactly the asset that holds its records; the relation is recorded
    bad = ops.scalar("""
        SELECT count(*) FROM identity_resolution r
          JOIN m4_candidate_member m ON m.run_no = r.run_no AND m.candidate_id = r.candidate_id
          JOIN m4_source_footprint f ON f.run_no = m.run_no AND f.footprint_id = m.footprint_id
         WHERE NOT EXISTS (SELECT 1 FROM asset_xref x WHERE x.asset_uid = r.asset_uid AND x.external_id = f.source_record_key
                                                        AND x.valid_to IS NULL)""")
    assert bad == 0
    assert ops.scalar("SELECT count(*) FROM identity_resolution WHERE resolution_kind <> 'source_record_identity'") == 0
    assert ops.scalar("SELECT count(*) FROM identity_resolution_member WHERE reference_state <> 'already_referenced'") == 0
    # a candidate of B whose records are split over SEVERAL assets of A is held, never guessed (B groups differently)
    held = [d for d in rep["details"] if d["outcome"] == "held_partial_reference"]
    for d in held:
        assert d["referenced_by"] and all(K.is_canonical_wsp_id(w) for w in d["referenced_by"])
    # the candidate → asset relation is queryable from either side
    eng = ops.worker()
    with eng.connect() as c:
        cand = ops.rows("SELECT candidate_id FROM identity_resolution ORDER BY 1 LIMIT 1")[0][0]
        res = R.resolve(c, run_b, cand)
        assert res["resolved_by"] == "source_record_identity" and K.is_canonical_wsp_id(res["wsp_id"])
        key = ops.rows("SELECT source_id, source_record_key FROM identity_resolution_member WHERE candidate_id = :c LIMIT 1", c=cand)[0]
        assert [r["wsp_id"] for r in R.resolve_source_record(c, *key)] == [res["wsp_id"]]
    eng.dispose()
    # replaying B changes nothing either
    replay = register(ops, run=run_b)
    assert replay["identities_created"] == 0 and replay["outcomes"].get("reconciled") is None
    assert integrity(ops)["status"] == "PASS"


def test_a_resolved_candidate_cannot_be_admitted_and_an_admitted_one_cannot_be_resolved(ops):
    register(ops)
    run_b = ops.import_run("b")
    register(ops, run=run_b)
    cand, asset_uid = ops.rows("SELECT candidate_id, asset_uid::text FROM identity_resolution ORDER BY 1 LIMIT 1")[0]
    # (refused by the M5.1 rule already: its records back an admission; a candidate resolved by a 'same' decision,
    # whose records back none, is refused by the 0009 rule — test_an_approved_same_… below)
    with pytest.raises(A.AdmissionRefused, match="already (resolved to|admitted as) wsp:building:"):
        ops.admit(cand, run=run_b)
    admitted = ops.rows("SELECT run_no, candidate_id FROM identity_admission ORDER BY 2 LIMIT 1")[0]
    w = ops.worker()
    with pytest.raises(DBAPIError, match="is admitted and cannot be resolved"):
        with w.begin() as c:
            c.execute(text("""INSERT INTO identity_resolution (run_no, candidate_id, asset_uid, resolution_kind, basis, actor, actor_kind)
                              VALUES (:r, :c, CAST(:a AS uuid), 'source_record_identity', '{}', 'x', 'system')"""),
                      {"r": admitted[0], "c": admitted[1], "a": asset_uid})
    # a resolution that claims records the asset does not hold is refused at COMMIT
    other = ops.rows("""SELECT c.run_no, c.candidate_id FROM m4_candidate c JOIN m4_run r USING (run_no)
                         WHERE r.processing_run_id = :b AND NOT EXISTS (SELECT 1 FROM identity_resolution x
                               WHERE x.run_no = c.run_no AND x.candidate_id = c.candidate_id) ORDER BY 2 LIMIT 1""", b=run_b)[0]
    with pytest.raises(DBAPIError, match="member records referenced on the asset"):
        with w.begin() as c:
            c.execute(text("""INSERT INTO identity_resolution (run_no, candidate_id, asset_uid, resolution_kind, basis, actor, actor_kind)
                              VALUES (:r, :c, CAST(:a AS uuid), 'source_record_identity', '{}', 'x', 'system')"""),
                      {"r": other[0], "c": other[1], "a": asset_uid})
    w.dispose()


# ---- concurrency ----------------------------------------------------------------------------------------------------
def test_concurrent_registration_of_one_logical_asset_gives_one_identity(ops):
    cand = ops.candidate("FAR")
    results, errors = [], []

    def one(i: int):
        eng = ops.worker()
        try:
            results.append(A.admit(eng, processing_run_id=ops.rid, candidate_id=cand, policy_id=SYSTEM_POLICY[0],
                                   policy_version=SYSTEM_POLICY[1], idempotency_key=f"race-{i:02d}-key", actor=f"t{i}",
                                   reason="concurrent"))
        except Exception as exc:                                    # noqa: BLE001 — reported below
            errors.append(exc)
        finally:
            eng.dispose()
    threads = [threading.Thread(target=one, args=(i,)) for i in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    assert len({r.wsp_id for r in results}) == 1 and sum(r.created for r in results) == 1
    assert ops.scalar("SELECT count(*) FROM asset") == 1 and ops.scalar("SELECT count(*) FROM wsp_identity_ledger") == 1
    # the same records arriving through another run at the same time: one identity, the others reconcile or are refused
    run_b = ops.import_run("b")
    cand_b = ops.candidate("FAR", run=run_b)
    outcomes = []

    def reconcile(i: int):
        eng = ops.worker()
        try:
            outcomes.append(R.register_run(eng, run_b, policy_id=SYSTEM_POLICY[0], policy_version=SYSTEM_POLICY[1], actor=f"r{i}",
                                           limit=None)["outcomes"])
        except RuntimeError as exc:
            outcomes.append(str(exc))                               # 'another registration is in progress'
        finally:
            eng.dispose()
    threads = [threading.Thread(target=reconcile, args=(i,)) for i in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert any(isinstance(o, dict) for o in outcomes)
    assert ops.scalar("SELECT count(*) FROM identity_resolution WHERE candidate_id = :c", c=cand_b) == 1
    assert ops.scalar("""SELECT count(*) FROM asset s JOIN asset_xref x USING (asset_uid) JOIN m4_source_footprint f
                           ON f.source_record_key = x.external_id JOIN m4_candidate_member m USING (run_no, footprint_id)
                          WHERE m.candidate_id = :c""", c=cand_b) == 1
    assert integrity(ops)["status"] == "PASS"


def test_only_one_registration_runs_at_a_time(ops):
    eng = ops.worker()
    raw = eng.raw_connection()
    cur = raw.cursor()
    cur.execute("SELECT pg_advisory_lock(hashtextextended('twin.identity.registration', 0))")
    try:
        with pytest.raises(RuntimeError, match="another registration is in progress"):
            register(ops)
    finally:
        cur.execute("SELECT pg_advisory_unlock(hashtextextended('twin.identity.registration', 0))")
        raw.close()
        eng.dispose()
    assert ops.scalar("SELECT count(*) FROM asset") == 0


# ---- issuance is not adjudication ----------------------------------------------------------------------------------
def test_issuing_an_identity_never_merges_and_never_duplicates_what_the_evidence_questions(ops):
    """SAME scenario: a Google and a Microsoft footprint that overlap in the review band (IoU 0.67, centroids 4 m
    apart). M4 did not group them. The first gets an identity; the second is NOT silently attached to it (no
    merge) and does NOT silently get a second identity (no duplicate): it is held for a reviewer."""
    g, m = ops.candidate("SAME"), ops.candidate("SAME", "microsoft")
    asset = ops.admit(g)
    rep = register(ops)
    held = {d["candidate_id"]: d for d in rep["details"] if d["outcome"] == "held_for_review"}
    assert m in held and held[m]["assets"] == [{"wsp_id": asset.wsp_id, "band": "review_band", "rule": "R2_iou_only"}]
    # nothing of the Microsoft candidate was attached to the Google asset, and it has no identity
    assert ops.scalar("SELECT count(*) FROM asset_xref x JOIN asset s USING (asset_uid) WHERE s.wsp_id = :w", w=asset.wsp_id) == 1
    assert ops.scalar("SELECT count(*) FROM v_candidate_resolution WHERE candidate_id = :c AND wsp_id IS NOT NULL", c=m) == 0
    # a marginal overlap (1 m strip) and a shared edge do not hold anything: both sides have identities of their own
    for name in ("MARGINAL", "ADJACENT"):
        for src in ("google", "microsoft"):
            assert ops.scalar("SELECT wsp_id FROM v_candidate_resolution WHERE candidate_id = :c", c=ops.candidate(name, src))
    # the matcher proposes the held pair — a proposal, not a decision: still two subjects, one identity
    match(ops)
    p = ops.proposal(candidate_id=m, b_wsp=asset.wsp_id)
    assert (p["state"], p["band"], p["proposed_relation"], p["review_required"], p["authority"]) == (
        "open", "review_band", "match", True, "non_authoritative_proposal")
    assert ops.scalar("SELECT count(*) FROM identity_resolution") == 0 and register(ops)["identities_created"] == 0
    # 'different' (a reviewer's decision) releases the candidate: now, and only now, it gets its own identity
    res = decide(ops, p, "different", key="issuance-different-1", reason="two separate houses, seen on site")
    assert res["status"] == "applied"
    rep = register(ops)
    assert rep["identities_created"] == 1
    own = ops.scalar("SELECT wsp_id FROM v_candidate_resolution WHERE candidate_id = :c", c=m)
    assert own and own != asset.wsp_id
    assert ops.scalar("SELECT count(*) FROM asset_xref x JOIN asset s USING (asset_uid) WHERE s.wsp_id = :w", w=asset.wsp_id) == 1
    assert integrity(ops)["status"] == "PASS"


def test_an_approved_same_attaches_the_records_to_the_existing_identity_and_issues_nothing(ops):
    g, m = ops.candidate("SAME"), ops.candidate("SAME", "microsoft")
    asset = ops.admit(g)
    register(ops)
    match(ops)
    n_assets = ops.scalar("SELECT count(*) FROM asset")
    res = decide(ops, ops.proposal(candidate_id=m, b_wsp=asset.wsp_id), "same", key="issuance-same-1")
    assert res["status"] == "applied"
    assert ops.scalar("SELECT count(*) FROM asset") == n_assets                     # no identity was created
    refs = ops.rows("""SELECT x.source_id, x.match_method, x.review_state, x.source_version FROM asset_xref x JOIN asset s USING (asset_uid)
                        WHERE s.wsp_id = :w AND x.valid_to IS NULL ORDER BY 1""", w=asset.wsp_id)
    assert [r[0] for r in refs] == ["footprints.google_open_buildings", "footprints.microsoft_global_ml_buildings"]
    assert refs[1][1] == "adjudicated_same:" + res["request_uid"] and refs[1][2] == "reviewed" and refs[1][3]
    eng = ops.worker()
    with eng.connect() as c:
        r = R.resolve(c, ops.rid, m)
    eng.dispose()
    assert (r["wsp_id"], r["resolved_by"]) == (asset.wsp_id, "adjudicated_same")
    assert register(ops)["identities_created"] == 0                                 # and registration leaves it alone
    with pytest.raises(A.AdmissionRefused, match="already resolved"):
        ops.admit(m)
    assert integrity(ops)["status"] == "PASS"


def test_a_source_reference_is_written_only_by_an_admission_a_correction_or_a_same_decision(ops):
    g, m = ops.candidate("SAME"), ops.candidate("SAME", "microsoft")
    asset = ops.admit(g)
    srk, src = ops.rows("""SELECT f.source_record_key, f.source_id FROM m4_candidate_member cm JOIN m4_source_footprint f
                             USING (run_no, footprint_id) WHERE cm.candidate_id = :c""", c=m)[0]
    w = ops.worker()
    with pytest.raises(DBAPIError, match="written only by the admission that rested on it, by a duplicate correction, by a 'same' adjudication or by an automatic match"):
        with w.begin() as c:
            c.execute(text("""INSERT INTO asset_xref (asset_uid, source_id, external_id, source_version, match_method)
                              VALUES (CAST(:a AS uuid), :s, :k, 'v', 'sneaked')"""), {"a": asset.asset_uid, "s": src, "k": srk})
    # … not even with a resolution row that claims a 'same' no reviewer filed
    with pytest.raises(DBAPIError, match="needs a reviewed 'same' request"):
        with w.begin() as c:
            c.execute(text("""INSERT INTO identity_resolution (run_no, candidate_id, asset_uid, resolution_kind,
                                                               adjudication_request_uid, basis, actor, actor_kind)
                              SELECT run_no, :c, CAST(:a AS uuid), 'adjudicated_same', gen_random_uuid(), '{}', 'x', 'reviewer'
                                FROM m4_candidate WHERE candidate_id = :c"""), {"c": m, "a": asset.asset_uid})
    w.dispose()


# ---- a new release of a source --------------------------------------------------------------------------------------
def test_a_new_source_release_keeps_every_identity_and_creates_one_only_for_what_is_new(ops):
    """Release 2: every Google and Microsoft record has another source-record key (the files were re-issued); one
    Google footprint (FAR) is refined; one building is new. Nothing of that may mint a second identity for a
    building that has one."""
    register(ops)
    before = dict(ops.rows("SELECT wsp_id, status FROM asset"))
    refs_sql = """SELECT s.wsp_id, x.source_id, x.external_id, x.source_version, x.valid_from, x.valid_to
                    FROM asset_xref x JOIN asset s USING (asset_uid) WHERE s.wsp_id = ANY (:ids) ORDER BY 1, 2, 3"""
    refs = ops.rows(refs_sql, ids=list(before))
    run_c = ops.import_run("c")
    shared = ops.scalar("""SELECT count(*) FROM m4_source_occurrence a JOIN m4_source_occurrence b USING (source_record_key)
                            JOIN m4_run ra ON ra.run_no = a.run_no JOIN m4_run rb ON rb.run_no = b.run_no
                            JOIN source_record r USING (source_record_key) JOIN source_file f USING (file_no)
                           WHERE ra.processing_run_id = :a AND rb.processing_run_id = :c AND f.file_path LIKE '%183_buildings%'""",
                        a=ops.rid, c=run_c)
    assert shared == 0                                                 # the premise: release 2 has other Google keys
    rep = register(ops, run=run_c)
    after = dict(ops.rows("SELECT wsp_id, status FROM asset"))
    new_ids = set(after) - set(before)
    # exactly one identity is created: the building that did not exist in release 1
    assert rep["identities_created"] == 1 and len(new_ids) == 1
    new_cand = ops.rows("""SELECT a.candidate_id FROM identity_admission a JOIN asset s USING (asset_uid) WHERE s.wsp_id = :w""",
                        w=next(iter(new_ids)))[0][0]
    assert new_cand == ops.rows("""SELECT c.candidate_id FROM m4_candidate c JOIN m4_run r USING (run_no)
                                    WHERE r.processing_run_id = :c AND ST_Intersects(c.geom, ST_SetSRID(ST_MakePoint(
                                          36.805 + 1305 / 111320.0, -1.295 + 1455 / 110574.0), 4326))""", c=run_c)[0][0]
    assert {k: after[k] for k in before} == before                    # no identity changed, ended or was replaced
    # the references of release 1 are all still there, under the release they came from
    assert ops.rows(refs_sql, ids=list(before)) == refs
    # records whose file is byte-identical (the OSM extract) reconcile by record identity; records of a re-issued
    # file (Google: new content; Microsoft: the same features in a re-written file) have other keys — their
    # candidates are held for a reviewer, never guessed and never given a second identity
    assert rep["by_source_combination"]["osm"]["reconciled"] == 5
    assert rep["outcomes"]["held_for_review"] > 30 and set(rep["by_source_combination"]["microsoft"]) == {"held_for_review"}
    assert rep["by_source_combination"]["google"] == {"created": 1, "held_for_review": rep["by_source_combination"]["google"]["held_for_review"]}
    held = [d for d in rep["details"] if d["outcome"] == "held_for_review"]
    assert all(a["band"] in ("auto_match_band", "review_band") for d in held for a in d["assets"])
    # matching proposes each of them against the asset it belongs to; the unchanged ones land in the automatic
    # band — which enables nothing: every one is in the queue
    s = match(ops, run=run_c)
    assert s["candidate_asset"]["proposals_stored"] >= len(held)
    far_c = ops.candidate("FAR", run=run_c)
    far_asset = ops.scalar("SELECT wsp_id FROM v_candidate_resolution WHERE candidate_id = :c", c=ops.candidate("FAR"))
    p = ops.proposal(candidate_id=far_c, b_wsp=far_asset)
    assert p["band"] == "auto_match_band" and p["review_required"] and p["state"] == "open"
    assert 0.8 < p["features"]["iou"] < 0.9                            # 10×10 → 12×10: the refinement is visible
    # the reviewer confirms: the release-2 record is attached to the SAME wsp_id — identity stable across the release
    res = decide(ops, p, "same", key="release-2-far-same")
    assert res["status"] == "applied"
    releases = ops.rows("""SELECT x.source_version, x.valid_to IS NULL FROM asset_xref x JOIN asset s USING (asset_uid)
                            WHERE s.wsp_id = :w ORDER BY x.valid_from""", w=far_asset)
    assert len(releases) == 2 and all(r[1] for r in releases)          # both releases' records refer to the one identity
    assert ops.scalar("SELECT count(*) FROM asset") == len(before) + 1
    assert integrity(ops)["status"] == "PASS"


# ---- non-reuse ------------------------------------------------------------------------------------------------------
def test_a_retired_identity_is_never_reused_reassigned_or_revived(ops):
    cand = ops.candidate("FAR")
    res = ops.admit(cand)
    w = ops.worker()
    L.demolish(w, res.wsp_id, actor="county-officer", reason="demolished (synthetic)", effective_date=dt.date(2026, 10, 1))
    for sql, msg in (("UPDATE asset SET status = 'active', valid_to = NULL WHERE wsp_id = :w", "a final state"),
                     ("UPDATE asset SET status = 'retired' WHERE wsp_id = :w", "a final state"),
                     ("UPDATE asset SET wsp_id = twin_mint_wsp_id('building') WHERE wsp_id = :w", "only \\(status, valid_to\\) may change"),
                     ("DELETE FROM asset WHERE wsp_id = :w", "never deleted")):
        with pytest.raises(DBAPIError, match=msg):
            with w.begin() as c:
                c.execute(text(sql), {"w": res.wsp_id})
    with pytest.raises(L.LifecycleRefused, match="only a retired asset can be reinstated"):
        L.reinstate(w, res.wsp_id, actor="x", reason="undo")
    # the identifier cannot be issued again — not for another asset, not for the same building
    with pytest.raises(DBAPIError, match="asset_wsp_id_key|wsp_identity_ledger_pkey"):
        with w.begin() as c:
            c.execute(text("INSERT INTO asset (wsp_id, kind, origin_class) VALUES (:w, 'building', 'simulated')"), {"w": res.wsp_id})
    # the candidate is 'admitted' for good: it cannot be admitted again, and a new run's candidate of the same
    # records is not given the dead identity (nor a new one behind the reviewer's back)
    again = ops.admit(cand)
    assert (again.wsp_id, again.created, again.outcome) == (res.wsp_id, False, "idempotent_replay")
    run_b = ops.import_run("b")
    rep = register(ops, run=run_b)
    far_b = ops.candidate("FAR", run=run_b)
    d = next(x for x in rep["details"] if x["candidate_id"] == far_b)
    assert d["outcome"] == "held_partial_reference" and d["referenced_by"] == [res.wsp_id]
    with pytest.raises(DBAPIError, match="resolved to an ACTIVE building asset"):
        with w.begin() as c:
            c.execute(text("""INSERT INTO identity_resolution (run_no, candidate_id, asset_uid, resolution_kind, basis, actor, actor_kind)
                              SELECT run_no, candidate_id, CAST(:a AS uuid), 'source_record_identity', '{}', 'x', 'system'
                                FROM m4_candidate WHERE candidate_id = :c"""), {"a": res.asset_uid, "c": far_b})
    # the dead identity stays fully queryable: status, validity, when it was issued, its history
    with w.connect() as c:
        st = L.identity_state(c, res.wsp_id)
        hist = L.history(c, res.wsp_id)
    w.dispose()
    assert (st["status"], st["valid_to"], st["current"]) == ("demolished", dt.date(2026, 10, 1), [])
    assert st["created_at"] and st["issued_at"] and K.ulid_timestamp_ms(res.wsp_id) > 0
    assert [h["event_type"] for h in hist] == ["demolished"]
    assert ops.scalar("SELECT count(*) FROM wsp_identity_ledger WHERE wsp_id = :w", w=res.wsp_id) == 1


# ---- provenance -----------------------------------------------------------------------------------------------------
def test_source_identifiers_releases_and_run_provenance_survive_registration_and_reprocessing(ops):
    register(ops)
    run_b = ops.import_run("b")
    register(ops, run=run_b)
    # every reference names its catalogue source, the release it came from and the record — and the record still
    # resolves to its file, locator and native identifier
    bad = ops.scalar("""
        SELECT count(*) FROM asset_xref x
          LEFT JOIN v_source_record r ON r.source_record_key = x.external_id
         WHERE r.source_record_key IS NULL OR r.source_id <> x.source_id OR r.source_release <> x.source_version
            OR r.file_sha256 IS NULL OR r.source_locator IS NULL""")
    assert bad == 0
    assert ops.scalar("SELECT count(DISTINCT source_version) FROM asset_xref") == 3          # one release per source
    assert ops.scalar("SELECT count(*) FROM asset_xref x JOIN source_record r ON r.source_record_key = x.external_id "
                      "WHERE x.source_id = 'footprints.osm' AND r.source_native_id IS NULL") == 0
    # the admission keeps the run, the candidate and the provenance record of the geometry it used
    bad = ops.scalar("""SELECT count(*) FROM identity_admission a JOIN asset_geometry_version v ON v.asset_uid = a.asset_uid AND v.version = 1
                          JOIN provenance p ON p.provenance_uid = v.provenance_uid
                         WHERE a.geometry_provenance_uid <> v.provenance_uid OR p.layer NOT LIKE 'source_footprints:%'""")
    assert bad == 0
    # run B re-processed the same records: they were resolved to A's identities, not admitted a second time
    assert ops.scalar("""SELECT count(*) FROM identity_admission_member b JOIN m4_run r USING (run_no)
                          WHERE r.processing_run_id = :b AND EXISTS (SELECT 1 FROM identity_admission_member a
                                WHERE a.source_record_key = b.source_record_key AND a.asset_uid <> b.asset_uid)""", b=run_b) == 0
    assert ops.scalar("SELECT count(DISTINCT run_no) FROM identity_resolution") == 1


def test_missing_and_conflicting_provenance_are_never_presented_as_verified(ops):
    res = ops.admit(ops.candidate("FAR"))
    w = ops.worker()
    # a geometry version, an attribute or a reference cannot be written without the record it rests on
    for sql, msg in (
            ("INSERT INTO asset_geometry_version (asset_uid, version, geom, provenance_uid) SELECT asset_uid, 9, "
             "ST_GeomFromText('POLYGON((0 0,0 1,1 1,0 0))', 4326), gen_random_uuid() FROM asset WHERE wsp_id = :w", "provenance"),
            ("INSERT INTO attribute_assertion (asset_uid, attribute, value, unit, provenance_uid, origin_class) SELECT asset_uid, "
             "'height_m', '9', 'm', gen_random_uuid(), 'external_reference' FROM asset WHERE wsp_id = :w", "provenance"),
            ("INSERT INTO asset_xref (asset_uid, source_id, external_id, source_version, match_method) SELECT asset_uid, "
             "'not.a_source', 'x', 'v', 'm' FROM asset WHERE wsp_id = :w", "data_source"),
            ("INSERT INTO asset_xref (asset_uid, source_id, external_id, source_version, match_method) SELECT asset_uid, "
             "'footprints.osm', 'way/1', '', 'm' FROM asset WHERE wsp_id = :w", "asset_xref_source_version_check")):
        with pytest.raises(DBAPIError, match=msg):
            with w.begin() as c:
                c.execute(text(sql), {"w": res.wsp_id})
    # conflicting assertions coexist; the current value follows the documented precedence and SAYS there is a conflict
    prov = ops.rows("SELECT provenance_uid::text, origin_class::text FROM provenance WHERE layer LIKE 'source_footprints:%' ORDER BY layer")
    with w.begin() as c:
        for (p, origin), value, conf in zip(prov[:2], (6.0, 9.5), (None, 0.4)):
            c.execute(text("""INSERT INTO attribute_assertion (asset_uid, attribute, value, unit, provenance_uid, origin_class, confidence)
                              SELECT asset_uid, 'height_m', CAST(:v AS jsonb), 'm', CAST(:p AS uuid), CAST(:o AS data_origin), :c
                                FROM asset WHERE wsp_id = :w"""), {"v": str(value), "p": p, "o": origin, "c": conf, "w": res.wsp_id})
    w.dispose()
    cur = ops.rows("""SELECT c.has_conflict, c.live_assertions, c.confidence, c.evidence_state FROM v_attribute_current c
                        JOIN asset s USING (asset_uid) WHERE s.wsp_id = :w AND c.attribute = 'height_m'""", w=res.wsp_id)
    assert cur[0][0] is True and cur[0][1] == 2 and cur[0][3] == "submitted"       # unreviewed: never 'verified' by default
    assert ops.scalar("SELECT count(*) FROM attribute_assertion WHERE superseded_at IS NULL") == 2    # both kept


def test_identity_status_validity_and_history_are_queryable(ops):
    g = ops.admit(ops.candidate("FAR"))
    w = ops.worker()
    prov = ops.scalar("SELECT provenance_uid::text FROM provenance WHERE layer = 'source_footprints:google'")
    ref = L.refine_geometry(w, g.wsp_id, provenance_uid=prov, actor="surveyor", reason="better outline (synthetic)",
                            geometry="SRID=4326;POLYGON((36.8148818 -1.2818868,36.8149896 -1.2818868,36.8149896 -1.2817964,"
                                     "36.8148818 -1.2817964,36.8148818 -1.2818868))")
    assert ref["geometry_version"] == 2
    L.retire(w, g.wsp_id, actor="registrar", reason="admitted in error (synthetic)")
    L.reinstate(w, g.wsp_id, actor="registrar", reason="the retirement was the error")
    with w.connect() as c:
        st, hist = L.identity_state(c, g.wsp_id), L.history(c, g.wsp_id)
        cand = A.candidate(c, ops.rid, ops.candidate("FAR"))
    w.dispose()
    assert st["wsp_id"] == g.wsp_id and st["status"] == "active" and st["current"] == [g.wsp_id] and st["valid_to"] is None
    assert [(h["event_type"], h["change_class"]) for h in hist] == [
        ("geometry_refined", "representation_change"), ("retirement", "administrative_correction"),
        ("reinstatement", "administrative_correction")]
    assert all(h["from"] == [g.wsp_id] for h in hist) and hist[0]["to"] == [g.wsp_id]
    assert cand["identity_state"] == "admitted" and cand["wsp_id"] == g.wsp_id


# ---- the command line (the real runtime path: readiness gate, runtime credential, child process) -------------------
def test_the_command_line_registers_matches_reports_and_applies_decisions(ops, tmp_path):
    import json
    import subprocess
    import sys

    from .identity_support import importer_env, package_alias

    def cli(alias, role, *args):
        p = subprocess.run([sys.executable, "-m", "PE.twin.identity", *args], env=importer_env(alias, ops.db.url(role)),
                           cwd=str(tmp_path), capture_output=True, text=True, timeout=600)
        return p.returncode, p.stdout, p.stderr

    with package_alias() as alias:
        worker, policy = ops.db.model.readwrite[0], f"{SYSTEM_POLICY[0]}/{SYSTEM_POLICY[1]}"
        rc, out, err = cli(alias, worker, "register", "--run", ops.rid, "--policy", policy, "--actor", "cli-registrar")
        assert rc == 0, err
        rep = json.loads(out)
        assert rep["identities_created"] > 30 and rep["outcomes"]["created"] == rep["identities_created"]
        rc, out, err = cli(alias, worker, "register", "--run", ops.rid, "--policy", policy, "--actor", "cli-registrar")
        assert rc == 0 and json.loads(out)["identities_created"] == 0                       # replay
        rc, out, err = cli(alias, worker, "match", "--run", ops.rid)
        assert rc == 0, err
        stored = json.loads(out)["candidate_asset"]["proposals_stored"]
        assert stored > 0
        rc, out, _ = cli(alias, worker, "match", "--run", ops.rid)
        assert rc == 0 and json.loads(out)["candidate_asset"]["proposals_stored"] == 0     # a repeated run stores nothing
        rc, out, _ = cli(alias, worker, "queue-rate", "--run", ops.rid)
        rate = json.loads(out)
        assert rc == 0 and rate["total"]["requiring_review"] > 0 and rate["status"].startswith("NOT VERIFIED")
        rc, out, _ = cli(alias, worker, "integrity")
        assert rc == 0 and json.loads(out)["status"] == "PASS"
        wsp = ops.scalar("SELECT wsp_id FROM asset ORDER BY wsp_id LIMIT 1")
        rc, out, _ = cli(alias, worker, "identity", "--wsp-id", wsp)
        doc = json.loads(out)
        assert rc == 0 and doc["identity"]["status"] == "active" and len(doc["xrefs"]) >= 1
        # a filed decision is applied by the one-shot worker command
        p = ops.rows("""SELECT to_jsonb(p) FROM match_proposal p JOIN v_match_proposal_state v USING (proposal_uid)
                         WHERE v.state = 'open' AND p.review_required ORDER BY p.proposal_seq LIMIT 1""")[0][0]
        re = reviewer_engine(ops.db)
        J.submit(re, proposal_uid=p["proposal_uid"], evidence_fingerprint=p["evidence_fingerprint"], outcome="different",
                 reason="cli: two buildings", idempotency_key="cli-decision-0001", **REVIEWER)
        re.dispose()
        rc, out, err = cli(alias, worker, "adjudications")
        assert rc == 0, err
        assert [(d["status"], d["outcome"]) for d in json.loads(out)] == [("applied", "different")]
        rc, out, _ = cli(alias, worker, "adjudications")
        assert rc == 0 and json.loads(out) == []
        # unknown run / policy: an error status and nothing written; the read-only and reviewer credentials cannot register
        rc, _, err = cli(alias, worker, "register", "--run", "m4run-0000000000000000", "--policy", policy, "--actor", "x")
        assert rc == 1 and "no imported M4 run" in err
        rc, _, err = cli(alias, worker, "register", "--run", ops.rid, "--policy", "nonsense", "--actor", "x")
        assert rc == 2 and "POLICY_ID/VERSION" in err
        run_b = ops.import_run("b")
        n = ops.scalar("SELECT count(*) FROM asset"), ops.scalar("SELECT count(*) FROM identity_resolution")
        for role in (ops.db.model.readonly[0], ops.db.model.submitter_roles[0]):
            rc, _, err = cli(alias, role, "register", "--run", run_b, "--policy", policy, "--actor", "x")
            assert rc != 0 and "permission denied" in err, (role, err)
        assert (ops.scalar("SELECT count(*) FROM asset"), ops.scalar("SELECT count(*) FROM identity_resolution")) == n
