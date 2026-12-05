"""Authority for destructive identity operations (twin 0017) — Owner decisions OD-6 and OD-16 are OPEN.

D-1 and D-2 (approved 4 December 2026) authorise single-source admission, automatic unambiguous matching, review of
everything ambiguous, and the removal of an incorrect footprint from active use. They do NOT say who may record a
split or a physical merge of building identities, or whether a second person must confirm. Migration 0015 installed
the reviewer admission policy `owner.d-1.reviewer/1`, which — as a side effect — let ONE reviewer's request end
permanent identities. These tests pin the interim boundary:

    refused        split, physical merge — through the reviewer's request (worker), the API, the lifecycle functions,
                   the CLI and direct SQL as the worker credential — unless an authority is on record for the scope;
    not refused    same, different, not_a_building, duplicate correction, the D-1 withdrawal of an incorrect
                   footprint, registration, automatic matching.

`ops_unauthorised` is a fixture database with the reviewer admission policy and NO authority row — the state of every
real database. `dprod` is the production path (the artificial run labelled real_data; only migration rows decide).
`ops` carries a TEST authority, so the mechanism itself stays exercised (test_identity_adjudication.py).
EVERYTHING IS SYNTHETIC.
"""
from __future__ import annotations

import datetime as dt
import json
import logging

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.twin.identity import __main__ as CLI
from PE.twin.identity import adjudication as J
from PE.twin.identity import lifecycle as L

from .api_support import Api, keys  # noqa: F401
from .identity_support import add_operation_authority
from .operations_support import REVIEWER, ops, ops_unauthorised, reviewer_engine, ws1_runs, ws1_template  # noqa: F401
from .owner_decisions_support import d_production_template, d_runs, dprod  # noqa: F401
from .test_identity_adjudication import adjudication_row, cand_ref, status
from .test_identity_matching import setup_scenarios
from .test_identity_registry_ops import decide, integrity

OPEN = "OD-6, OD-16"


def _label(*parts: str) -> str:
    """An idempotency label of a test request (a label, not a secret — built here so that no line reads like one)."""
    return "-".join(parts) + "-0001"


def _split_case(ops):
    s = setup_scenarios(ops)
    parent = s["assets"]["SPLIT"]
    kids = [cand_ref(ops, "SPLIT_1"), cand_ref(ops, "SPLIT_2")]
    p = ops.proposal(candidate_id=kids[0]["candidate_id"], b_wsp=parent.wsp_id)
    return s, parent, p, {"children": kids, "effective_date": "2026-06-30"}


def _merge_case(ops, s=None):
    s = s or setup_scenarios(ops)
    a, b = s["assets"]["MERGE_A"], s["assets"]["MERGE_B"]
    big = cand_ref(ops, "MERGE")
    p = ops.proposal(candidate_id=big["candidate_id"], b_wsp=a.wsp_id)
    return s, (a, b), p, {"merged_wsp_ids": [a.wsp_id, b.wsp_id], "effective_date": "2026-09-01"}


def _snapshot(ops) -> tuple:
    return (ops.rows("SELECT wsp_id, status, valid_to FROM asset ORDER BY wsp_id"),
            ops.scalar("SELECT count(*) FROM asset_lineage"), ops.scalar("SELECT count(*) FROM identity_admission"),
            ops.scalar("SELECT count(*) FROM asset_xref"), ops.scalar("SELECT count(*) FROM wsp_identity_ledger"))


# ---- nothing is authorised by the migration, and no runtime credential can authorise itself ------------------------
def test_the_migration_installs_no_authority_and_only_a_migration_can_record_one(ops_unauthorised):
    o = ops_unauthorised
    assert o.scalar("SELECT count(*) FROM identity_operation_authority") == 0
    assert o.rows("SELECT twin_identity_operation_authorised('split', s), twin_identity_operation_authorised('physical_merge', s) "
                  "FROM unnest(ARRAY['production', 'test_fixture']) s") == [(False, False), (False, False)]
    # the reviewer admission policy IS there (0015 for production; the test copy here): it is not what authorises
    assert o.scalar("SELECT count(*) FROM identity_policy WHERE 'reviewer' = ANY (actor_kinds)") >= 1
    grant = ("INSERT INTO identity_operation_authority (operation, scope, authority_version, conditions, approval_ref, approved_at, "
             "effective_from) VALUES ('split', 'production', 1, 'self-granted by a runtime credential', 'none', now(), now())")
    for role in (o.db.model.readwrite[0], o.db.model.readonly[0], *o.db.model.submitter_roles):
        eng = o.db.engine(role)
        try:
            with pytest.raises(DBAPIError, match="permission denied"), eng.begin() as c:
                c.execute(text(grant))
        finally:
            eng.dispose()
    assert o.scalar("SELECT count(*) FROM identity_operation_authority") == 0
    # an authority, once recorded, is not edited or removed in place
    add_operation_authority(o.db, ("split",))
    mig = o.db.migration_engine()
    try:
        for sql in ("UPDATE identity_operation_authority SET scope = 'production'", "DELETE FROM identity_operation_authority"):
            with pytest.raises(DBAPIError, match="append-only"), mig.begin() as c:
                c.execute(text(sql))
    finally:
        mig.dispose()


# ---- the reviewer's request (worker) --------------------------------------------------------------------------------
def test_one_reviewers_request_does_not_split_an_identity(ops_unauthorised):
    o = ops_unauthorised
    _, parent, p, payload = _split_case(o)
    before = _snapshot(o)
    res = decide(o, p, "split", key="split-unauthorised-1", reason="one outline over two separate houses", payload=payload)
    assert res["status"] == "refused" and OPEN in res["refusal"] and "split" in res["refusal"], res
    assert "test_fixture evidence" in res["refusal"] and "nothing was changed" in res["refusal"]
    assert _snapshot(o) == before and status(o, parent.wsp_id) == "active"
    d = adjudication_row(o, res["request_uid"])                       # the attempt and its refusal are on record
    assert (d["status"], d["outcome"], d["reviewer_subject"]) == ("refused", "split", REVIEWER["reviewer_subject"])
    assert d["after_state"]["changed"] is False and d["lineage_event_uids"] == []
    assert o.proposal(candidate_id=p["candidate_id"], b_wsp=parent.wsp_id)["state"] == "open"      # still decidable otherwise
    assert integrity(o)["status"] == "PASS"


def test_one_reviewers_request_does_not_merge_identities_physically(ops_unauthorised):
    o = ops_unauthorised
    _, (a, b), p, payload = _merge_case(o)
    before = _snapshot(o)
    res = decide(o, p, "merge", key="merge-unauthorised-1", merge_kind="physical_merge",
                 reason="the two houses were joined into one building", payload=payload)
    assert res["status"] == "refused" and OPEN in res["refusal"] and "physical merge" in res["refusal"], res
    assert _snapshot(o) == before and [status(o, w) for w in (a.wsp_id, b.wsp_id)] == ["active", "active"]
    assert o.scalar("SELECT count(*) FROM asset_lineage WHERE event_type IN ('split', 'merge')") == 0
    assert integrity(o)["status"] == "PASS"


def test_the_database_refuses_even_when_the_application_check_is_bypassed(ops_unauthorised, monkeypatch):
    """The Python check is the readable refusal; the rule is the database's. With the check disabled the worker still
    cannot apply either outcome — the lineage trigger refuses, the whole decision is rolled back and recorded."""
    o = ops_unauthorised
    s, parent, p, payload = _split_case(o)
    monkeypatch.setattr(L, "operation_authority", lambda cur, op, uids: {"operation": op, "scope": "bypassed", "authorised": True})
    before = _snapshot(o)
    res = decide(o, p, "split", key="split-bypass-0001", reason="application check disabled", payload=payload)
    assert res["status"] == "refused" and "is not authorised for test_fixture evidence" in res["refusal"] and OPEN in res["refusal"]
    _, (a, b), pm, mpayload = _merge_case(o, s)
    res = decide(o, pm, "merge", key="merge-bypass-0001", merge_kind="physical_merge", reason="application check disabled",
                 payload=mpayload)
    assert res["status"] == "refused" and "physical merge of building identities is not authorised" in res["refusal"]
    assert _snapshot(o) == before                                     # the successors admitted inside the savepoint are gone too


# ---- direct paths: lifecycle functions and SQL as the worker credential ---------------------------------------------
def test_the_lifecycle_functions_and_direct_sql_cannot_end_identities_either(ops_unauthorised):
    o = ops_unauthorised
    s = setup_scenarios(o)
    a, b, far = s["assets"]["MERGE_A"], s["assets"]["MERGE_B"], s["assets"]["FAR"]
    before = _snapshot(o)
    eng = o.worker()
    try:
        with pytest.raises(L.LifecycleRefused, match="physical merge of building identities is not authorised"):
            L.merge_into(eng, merged_wsp_ids=[a.wsp_id], surviving_wsp_id=b.wsp_id, actor="county-officer",
                         reason="joined into one structure", effective_date=dt.date(2026, 9, 1))
        for event, ended, to, new_status in (("merge", [a.asset_uid], [b.asset_uid], "merged"),
                                             ("split", [far.asset_uid], [a.asset_uid, b.asset_uid], "split")):
            with pytest.raises(DBAPIError, match="is not authorised for test_fixture evidence") as exc, eng.begin() as c:
                c.execute(text("INSERT INTO asset_lineage (event_type, from_assets, to_assets, evidence_ref) VALUES "
                               "(:e, CAST(:f AS uuid[]), CAST(:t AS uuid[]), 'direct SQL as twin_worker')"),
                          {"e": event, "f": ended, "t": to})
                c.execute(text("UPDATE asset SET status = :s, valid_to = current_date WHERE asset_uid = CAST(:u AS uuid)"),
                          {"s": new_status, "u": ended[0]})
            assert exc.value.orig.pgcode == "42501"                   # insufficient_privilege
        # and the status alone, without its lineage event, was never possible (0007)
        with pytest.raises(DBAPIError, match="needs a lineage event"), eng.begin() as c:
            c.execute(text("UPDATE asset SET status = 'merged', valid_to = current_date WHERE wsp_id = :w"), {"w": a.wsp_id})
        # the trigger cannot be switched off by the credential that would profit from it
        with pytest.raises(DBAPIError, match="must be owner|permission denied"), eng.begin() as c:
            c.execute(text("ALTER TABLE asset_lineage DISABLE TRIGGER trg_asset_lineage_operation_authority"))
    finally:
        eng.dispose()
    assert _snapshot(o) == before


def test_the_cli_worker_records_the_refusal(ops_unauthorised, monkeypatch, capsys):
    o = ops_unauthorised
    _, parent, p, payload = _split_case(o)
    re = reviewer_engine(o.db)
    try:
        filed = J.submit(re, proposal_uid=p["proposal_uid"], evidence_fingerprint=p["evidence_fingerprint"], outcome="split",
                         reason="filed as the reviewer role, applied by the CLI worker", idempotency_key="split-by-cli-1", payload=payload,
                         **REVIEWER)
    finally:
        re.dispose()
    eng = o.worker()
    monkeypatch.setattr(CLI, "_engine", lambda app: eng)
    try:
        assert CLI.main(["adjudications"]) == 0                       # `python -m PE.twin.identity adjudications`
    finally:
        eng.dispose()
    (out,) = json.loads(capsys.readouterr().out)
    assert (out["request_uid"], out["status"]) == (filed["request_uid"], "refused") and OPEN in out["refusal"]
    assert status(o, parent.wsp_id) == "active"


# ---- the API ----------------------------------------------------------------------------------------------------------
def test_the_api_refuses_before_filing_and_tells_the_reviewer_which_outcomes_are_not_available(ops_unauthorised, keys, caplog):  # noqa: F811
    caplog.set_level(logging.INFO, logger="twin.api.audit")
    o = ops_unauthorised
    s, parent, p, payload = _split_case(o)
    api = Api(o, keys)
    api.start_worker()
    try:
        shown = api.get(f"/v1/match-proposals/{p['proposal_uid']}").json()
        avail = {(x["outcome"], x.get("merge_kind")): x for x in shown["allowed_outcomes"]}
        assert avail[("same", None)]["authorised"] and avail[("different", None)]["authorised"] and avail[("not_a_building", None)]["authorised"]
        for gated in (("split", None), ("merge", "physical_merge")):
            assert avail[gated]["authorised"] is False and OPEN in avail[gated]["not_authorised_reason"]
        body = {"evidence_fingerprint": p["evidence_fingerprint"], "outcome": "split", "reason": "one outline, two houses",
                "payload": payload, "confirm": True}
        r = api.post(f"/v1/match-proposals/{p['proposal_uid']}/adjudications", body, **{"Idempotency-Key": "api-split-000001"})
        assert r.status_code == 403 and r.json()["error"]["code"] == "operation_not_authorised", r.text
        assert OPEN in r.json()["error"]["message"]
        refused = [json.loads(rec.getMessage()) for rec in caplog.records if rec.name == "twin.api.audit"]
        refused = [e for e in refused if e.get("reason") == "destructive_operation_not_authorised"]
        assert refused and (refused[-1]["action"], refused[-1]["subject"], refused[-1]["status"]) == ("split", REVIEWER["reviewer_subject"], 403)
        _, (a, b), pm, mpayload = _merge_case(o, s)
        r = api.post(f"/v1/match-proposals/{pm['proposal_uid']}/adjudications",
                     {"evidence_fingerprint": pm["evidence_fingerprint"], "outcome": "merge", "merge_kind": "physical_merge",
                      "reason": "joined into one", "payload": mpayload, "confirm": True}, **{"Idempotency-Key": "api-merge-000001"})
        assert r.status_code == 403 and r.json()["error"]["code"] == "operation_not_authorised", r.text
        assert o.scalar("SELECT count(*) FROM adjudication_request") == 0          # nothing was filed
        assert [status(o, w) for w in (parent.wsp_id, a.wsp_id, b.wsp_id)] == ["active"] * 3
        # an ordinary decision through the same route still works
        same = o.proposal(candidate_id=o.candidate("SAME", "microsoft"))
        r = api.post(f"/v1/match-proposals/{same['proposal_uid']}/adjudications",
                     {"evidence_fingerprint": same["evidence_fingerprint"], "outcome": "same", "reason": "one house", "confirm": True},
                     **{"Idempotency-Key": "api-same-0000001"})
        assert r.status_code == 201 and r.json()["status"] == "applied", r.text
    finally:
        api.close()


# ---- what stays available ---------------------------------------------------------------------------------------------
def test_ordinary_review_correction_and_d1_retirement_are_not_obstructed(ops_unauthorised):
    o = ops_unauthorised
    s = setup_scenarios(o)
    same = o.proposal(candidate_id=o.candidate("SAME", "microsoft"), b_wsp=s["assets"]["SAME"].wsp_id)
    assert decide(o, same, "same", key=_label("ordinary", "same"), reason="one house")["status"] == "applied"
    # a candidate that is not a building is rejected (no identity ends)
    kid = o.candidate("SPLIT_1", "microsoft")
    nab = o.proposal(candidate_id=kid, b_wsp=s["assets"]["SPLIT"].wsp_id)
    assert decide(o, nab, "not_a_building", key="ordinary-nab-0001", reason="a container")["status"] == "applied"
    assert o.rows("SELECT candidate_state FROM v_candidate_resolution WHERE candidate_id = :c", c=kid) == [("rejected",)]
    # two distinct buildings: nothing changes
    other = o.proposal(candidate_id=o.candidate("SPLIT_2", "microsoft"), b_wsp=s["assets"]["SPLIT"].wsp_id)
    assert decide(o, other, "different", key="ordinary-diff-001", reason="a separate house")["status"] == "applied"
    # two identifiers of ONE unchanged building: the administrative correction (never recorded as a merge)
    dup = o.proposal(a_wsp=s["assets"]["DUP"].wsp_id, b_wsp=s["assets"]["DUP_M"].wsp_id)
    res = decide(o, dup, "merge", key="ordinary-dup-0001", merge_kind="duplicate_correction", reason="registered twice")
    assert res["status"] == "applied" and status(o, s["assets"]["DUP_M"].wsp_id) == "retired"
    # D-1: an incorrect footprint leaves active use through the lifecycle, and can come back when that was the mistake
    eng = o.worker()
    try:
        far = s["assets"]["FAR"].wsp_id
        out = L.withdraw_incorrect_footprint(eng, far, actor="registrar", reason="drawn over a car park", kind="not_a_building")
        assert out["status"] == "retired" and status(o, far) == "retired"
        L.reinstate(eng, far, actor="registrar", reason="the withdrawal was the mistake")
        assert status(o, far) == "active"
    finally:
        eng.dispose()
    assert o.scalar("SELECT count(*) FROM asset_lineage WHERE event_type IN ('split', 'merge')") == 0
    assert integrity(o)["status"] == "PASS"


def test_with_an_authority_on_record_the_mechanism_works_for_its_operation_and_scope_only(ops_unauthorised):
    """What an Owner decision would switch on — exercised with a TEST authority on fixture evidence, split only."""
    o = ops_unauthorised
    s, parent, p, payload = _split_case(o)
    add_operation_authority(o.db, ("split",))
    _, (a, b), pm, mpayload = _merge_case(o, s)
    res = decide(o, pm, "merge", key="merge-still-closed", merge_kind="physical_merge", reason="no authority for a merge",
                 payload=mpayload)
    assert res["status"] == "refused" and "physical merge" in res["refusal"]          # an authority is per operation
    res = decide(o, p, "split", key="split-authorised-1", reason="one outline over two separate houses", payload=payload)
    assert res["status"] == "applied", res
    assert status(o, parent.wsp_id) == "split"
    # (withdrawal and its timing are tested directly below: test_an_authority_* / test_a_withdrawal_*)
    assert o.scalar("SELECT twin_identity_operation_authorised('split', 'test_fixture')") is True
    assert o.scalar("SELECT twin_identity_operation_authorised('split', 'production')") is False      # a scope is not another


# ---- the authority record itself: period, withdrawal, operation, scope, append-only (database time throughout) --------
def _authority(db, operation: str, version: int, *, effective: str, withdrawn: str = "NULL", scope: str = "test_fixture") -> None:
    """One authority row, written as the migration credential (the only one that can). `effective` / `withdrawn` are SQL
    expressions evaluated by the DATABASE (now() ± interval) — never the test process's clock. Test scope only."""
    assert scope == "test_fixture", "tests never write a production authority"
    mig = db.migration_engine()
    try:
        with mig.begin() as c:
            c.execute(text(f"""
                INSERT INTO identity_operation_authority (operation, scope, authority_version, conditions, approval_ref,
                                                          approved_at, effective_from, withdrawn_at)
                VALUES (:op, :scope, :v, 'ARTIFICIAL test authority: exercises the mechanism on fixture evidence only',
                        'TEST FIXTURE — approved for automated tests only; not an owner policy', now() - interval '2 hours',
                        {effective}, {withdrawn})"""), {"op": operation, "scope": scope, "v": version})   # nosec B608: test-local SQL constants
    finally:
        mig.dispose()


def _authorised(db) -> dict:
    eng = db.superuser()
    try:
        with eng.connect() as c:
            return {(op, sc): c.execute(text("SELECT twin_identity_operation_authorised(:o, :s)"), {"o": op, "s": sc}).scalar()
                    for op in ("split", "physical_merge") for sc in ("test_fixture", "production")}
    finally:
        eng.dispose()


def test_an_authority_is_effective_only_from_its_start_until_its_withdrawal_and_only_for_its_operation_and_scope(new_twin):
    db = new_twin()
    none = {k: False for k in _authorised(db)}
    assert _authorised(db) == none
    _authority(db, "split", 1, effective="now() + interval '1 hour'")                       # not yet in force
    assert _authorised(db) == none
    _authority(db, "physical_merge", 1, effective="now() - interval '1 hour'", withdrawn="now() - interval '1 minute'")
    assert _authorised(db) == none                                                          # withdrawn in the past
    _authority(db, "physical_merge", 2, effective="now() - interval '1 minute'", withdrawn="now() + interval '1 hour'")
    got = _authorised(db)                                                                   # in force until its withdrawal
    assert got[("physical_merge", "test_fixture")] is True
    # exactly its operation and scope: never the other operation, never production evidence
    assert got[("split", "test_fixture")] is False and got[("physical_merge", "production")] is False
    assert got[("split", "production")] is False
    # a withdrawal cannot precede the start of the period
    with pytest.raises(DBAPIError, match="check"):
        _authority(db, "split", 2, effective="now()", withdrawn="now() - interval '1 second'")


def test_a_withdrawal_is_a_new_version_and_ends_an_authority_that_had_no_end(new_twin):
    """The table is append-only (no UPDATE, no DELETE — not even for the migration credential), so an authority is
    withdrawn by recording a NEW version. The latest version in force decides: a withdrawal ends an earlier open-ended
    authority; a version dated in the future changes nothing until it starts; a later grant re-authorises."""
    db = new_twin()
    _authority(db, "split", 1, effective="now() - interval '1 hour'")                       # open-ended
    assert _authorised(db)[("split", "test_fixture")] is True
    _authority(db, "split", 2, effective="now() + interval '1 hour'", withdrawn="now() + interval '1 hour'")
    assert _authorised(db)[("split", "test_fixture")] is True                               # a future withdrawal: not yet
    _authority(db, "split", 3, effective="now() - interval '1 second'", withdrawn="now() - interval '1 second'")
    assert _authorised(db)[("split", "test_fixture")] is False                              # withdrawn now
    _authority(db, "split", 4, effective="now() - interval '1 second'")
    assert _authorised(db)[("split", "test_fixture")] is True                               # granted again, by a new version
    assert _authorised(db)[("physical_merge", "test_fixture")] is False                     # never the other operation
    # the record of all four versions is kept, and none of it can be rewritten — not even by the migration credential
    mig = db.migration_engine()
    try:
        for sql in ("UPDATE identity_operation_authority SET withdrawn_at = now() WHERE authority_version = 1",
                    "DELETE FROM identity_operation_authority WHERE authority_version = 3",
                    "TRUNCATE identity_operation_authority"):
            with pytest.raises(DBAPIError, match="append-only"), mig.begin() as c:
                c.execute(text(sql))
    finally:
        mig.dispose()
    eng = db.superuser()
    try:
        with eng.connect() as c:
            assert c.execute(text("SELECT count(*) FROM identity_operation_authority")).scalar() == 4
    finally:
        eng.dispose()


def test_no_runtime_or_backup_credential_can_record_or_change_an_authority(new_twin):
    db = new_twin()
    _authority(db, "split", 1, effective="now() - interval '1 hour'")
    roles = (*db.model.readwrite, *db.model.readonly, *db.model.submitter_roles, db.model.backup)
    stmts = ("INSERT INTO identity_operation_authority (operation, scope, authority_version, conditions, approval_ref, approved_at, "
             "effective_from) VALUES ('physical_merge', 'test_fixture', 1, 'self-granted by a runtime credential', 'none', now(), now())",
             "UPDATE identity_operation_authority SET withdrawn_at = NULL",
             "DELETE FROM identity_operation_authority",
             "SET ROLE twin_owner")
    for role in roles:
        eng = db.engine(role)
        try:
            for sql in stmts:
                with pytest.raises(DBAPIError, match="permission denied"), eng.begin() as c:
                    c.execute(text(sql))
        finally:
            eng.dispose()
    assert _authorised(db) == {("split", "test_fixture"): True, ("split", "production"): False,
                               ("physical_merge", "test_fixture"): False, ("physical_merge", "production"): False}


def test_a_withdrawn_authority_refuses_the_operation_end_to_end(ops_unauthorised):
    """The worker and the database read the same function: once withdrawn, a split is refused again — and the database
    refuses it even when the application check is bypassed."""
    o = ops_unauthorised
    _, parent, p, payload = _split_case(o)
    _authority(o.db, "split", 1, effective="now() - interval '1 hour'")
    _authority(o.db, "split", 2, effective="now() - interval '1 second'", withdrawn="now() - interval '1 second'")
    res = decide(o, p, "split", key=_label("withdrawn", "split"), reason="after the authority was withdrawn", payload=payload)
    assert res["status"] == "refused" and OPEN in res["refusal"] and status(o, parent.wsp_id) == "active"
    eng = o.worker()
    try:
        with pytest.raises(DBAPIError, match="is not authorised for test_fixture evidence"), eng.begin() as c:
            c.execute(text("INSERT INTO asset_lineage (event_type, from_assets, to_assets, evidence_ref) "
                           "SELECT 'split', ARRAY[a.asset_uid], ARRAY[b.asset_uid, c2.asset_uid], 'direct SQL after withdrawal' "
                           "FROM asset a, asset b, asset c2 WHERE a.wsp_id = :p AND b.wsp_id <> :p AND c2.wsp_id NOT IN (:p, b.wsp_id) "
                           "LIMIT 1"), {"p": parent.wsp_id})
    finally:
        eng.dispose()


# ---- the production path: only what migrations installed decides ----------------------------------------------------
def _open_one_to_many(d) -> list[dict]:
    return [r[0] for r in d.rows("""
        SELECT to_jsonb(p) || jsonb_build_object('b_wsp_id', s.wsp_id, 'processing_run_id', r.processing_run_id)
          FROM match_proposal p JOIN v_match_proposal_state v USING (proposal_uid) JOIN asset s ON s.asset_uid = p.b_asset_uid
          JOIN m4_run r ON r.run_no = p.run_no
         WHERE v.state = 'open' AND p.proposal_kind = 'candidate_asset' AND p.relationship <> 'one_to_one'
         ORDER BY p.proposal_seq""")]


def test_production_evidence_one_reviewer_cannot_split_or_merge_under_the_d1_reviewer_policy(dprod):
    d = dprod
    d.register()
    d.match()
    assert d.scalar("SELECT count(*) FROM identity_policy WHERE policy_id = 'owner.d-1.reviewer' AND scope = 'production'") == 1
    assert d.scalar("SELECT count(*) FROM identity_operation_authority") == 0
    props = _open_one_to_many(d)
    assert props, "the ONE2MANY scenario leaves open one-to-many proposals"
    by_asset: dict = {}
    for p in props:
        by_asset.setdefault(p["b_wsp_id"], []).append(p)
    before = (d.rows("SELECT wsp_id, status FROM asset ORDER BY 1"), d.scalar("SELECT count(*) FROM asset_lineage"),
              d.scalar("SELECT count(*) FROM identity_admission"))
    re, w = d.db.engine(d.db.model.submitter_roles[0]), d.db.worker()
    tried = []
    try:
        for wsp, ps in by_asset.items():
            if len(ps) >= 2:          # one identity over several open candidates: the split a reviewer could have filed
                kids = [{"processing_run_id": p["processing_run_id"], "candidate_id": p["candidate_id"]} for p in ps[:2]]
                filed = J.submit(re, proposal_uid=ps[0]["proposal_uid"], evidence_fingerprint=ps[0]["evidence_fingerprint"],
                                 outcome="split", reason="one outline over two structures", idempotency_key="prod-split-000001",
                                 payload={"children": kids}, **REVIEWER)
                tried.append(("split", J.apply(w, filed["request_uid"])))
        cands: dict = {}
        for p in props:
            cands.setdefault(p["candidate_id"], []).append(p)
        for cid, ps in cands.items():
            if len(ps) >= 2:          # one candidate over several identities: the physical merge a reviewer could have filed
                filed = J.submit(re, proposal_uid=ps[0]["proposal_uid"], evidence_fingerprint=ps[0]["evidence_fingerprint"],
                                 outcome="merge", merge_kind="physical_merge", reason="two structures became one",
                                 idempotency_key="prod-merge-000001",
                                 payload={"merged_wsp_ids": sorted(p["b_wsp_id"] for p in ps[:2]), "effective_date": "2026-09-01"},
                                 **REVIEWER)
                tried.append(("physical merge", J.apply(w, filed["request_uid"])))
        assert tried, "neither a split nor a physical merge could be formed from the scenario"
        for what, res in tried:
            assert res["status"] == "refused", (what, res)
            assert f"a {what} of building identities is not authorised for production evidence" in res["refusal"] and OPEN in res["refusal"]
        # direct SQL as the worker, on production evidence
        uids = [r[0] for r in d.rows("SELECT asset_uid::text FROM asset WHERE status = 'active' ORDER BY wsp_id LIMIT 3")]
        with pytest.raises(DBAPIError, match="is not authorised for production evidence"), w.begin() as c:
            c.execute(text("INSERT INTO asset_lineage (event_type, from_assets, to_assets, evidence_ref) VALUES "
                           "('merge', CAST(:f AS uuid[]), CAST(:t AS uuid[]), 'direct SQL')"), {"f": uids[:2], "t": uids[2:3]})
        # a TEST authority is not a production authority
        add_operation_authority(d.db)
        assert d.scalar("SELECT twin_identity_operation_authorised('split', 'production') "
                        "OR twin_identity_operation_authorised('physical_merge', 'production')") is False
    finally:
        re.dispose()
        w.dispose()
    assert before == (d.rows("SELECT wsp_id, status FROM asset ORDER BY 1"), d.scalar("SELECT count(*) FROM asset_lineage"),
                      d.scalar("SELECT count(*) FROM identity_admission"))


def test_production_evidence_d1_withdrawal_and_ordinary_review_still_work(dprod):
    d = dprod
    det = d.details(d.register())
    d.match()
    wrong = d.candidate("WRONG", "google")
    assert det[wrong]["outcome"] == "created"
    w = d.db.worker()
    try:
        out = L.withdraw_incorrect_footprint(w, det[wrong]["wsp_id"], actor="registrar", reason="the outline is a shadow",
                                             kind="not_a_building")
        assert out["status"] == "retired"
        events = d.rows("SELECT event_type FROM asset_lineage l JOIN asset s ON s.asset_uid = ANY (l.from_assets) WHERE s.wsp_id = :w",
                        w=det[wrong]["wsp_id"])
        assert events == [("retirement",)]
        # history is preserved: the identifier, its admission and its source reference are all still on record
        assert d.scalar("SELECT count(*) FROM wsp_identity_ledger WHERE wsp_id = :w", w=det[wrong]["wsp_id"]) == 1
        assert d.scalar("SELECT count(*) FROM identity_admission a JOIN asset s USING (asset_uid) WHERE s.wsp_id = :w",
                        w=det[wrong]["wsp_id"]) == 1
    finally:
        w.dispose()
    # an ambiguous pair is still decided by a reviewer
    props = [r[0] for r in d.rows("""
        SELECT to_jsonb(p) FROM match_proposal p JOIN v_match_proposal_state v USING (proposal_uid)
         WHERE v.state = 'open' AND p.proposal_kind = 'candidate_asset' AND p.band = 'review_band' AND p.relationship = 'one_to_one'
         ORDER BY p.proposal_seq LIMIT 1""")]
    assert props, "the AMB scenario leaves a review-band proposal"
    re, w = d.db.engine(d.db.model.submitter_roles[0]), d.db.worker()
    try:
        filed = J.submit(re, proposal_uid=props[0]["proposal_uid"], evidence_fingerprint=props[0]["evidence_fingerprint"],
                         outcome="same", reason="one building drawn twice", idempotency_key="prod-same-0000001", **REVIEWER)
        assert J.apply(w, filed["request_uid"])["status"] == "applied"
    finally:
        re.dispose()
        w.dispose()
