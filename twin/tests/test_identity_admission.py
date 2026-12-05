"""M5.1 — permanent identity: issuance, controlled admission, idempotency and concurrency, the candidate states,
source cross-references, lifecycle and lineage safeguards. Real PostgreSQL + PostGIS.

Every candidate here comes from the ARTIFICIAL M4 fixture and every policy is an explicitly approved TEST policy
(scope `test_fixture`): no real candidate is admitted, and no owner policy, threshold or validation is invented."""
from __future__ import annotations

import datetime as dt
import json
import threading

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.twin.identity import admission as A
from PE.twin.identity import importer as I
from PE.twin.identity import keys as K
from PE.twin.identity import lifecycle as L
from PE.twin.identity import measure

from .identity_support import (CLEAN_SINGLE, IDENTITY_TABLES, add_operation_authority, add_policy, add_validation, idb,  # noqa: F401
                               m4runs, pick, rows, scalar,
                               table_counts, template)

POLICY = ("test.single-source", 1)


def _rid(m4runs, which="a"):
    return m4runs[f"manifest_{which}"]["processing_run_id"]


def _admit(db, rid, cid, *, key=None, policy=POLICY, **kw):
    eng = db.worker()
    try:
        return A.admit(eng, processing_run_id=rid, candidate_id=cid, policy_id=policy[0], policy_version=policy[1],
                       idempotency_key=key or f"test:{cid}", actor=kw.pop("actor", "test-suite"),
                       reason=kw.pop("reason", "approved test case"), **kw)
    finally:
        eng.dispose()


def _decide(db, rid, cid, decision, **kw):
    eng = db.worker()
    try:
        return A.decide(eng, processing_run_id=rid, candidate_id=cid, decision=decision, basis=kw.pop("basis", "test"),
                        reason=kw.pop("reason", "test"), actor=kw.pop("actor", "test-suite"), **kw)
    finally:
        eng.dispose()


def _state(db, rid, cid):
    with db.worker().connect() as c:
        return A.candidate(c, rid, cid)


# ---- issuance --------------------------------------------------------------------------------------------------
def test_minted_identifiers_have_the_exact_format_and_are_unique(twin):
    ids = [r[0] for r in rows(twin.worker(), "SELECT twin_mint_wsp_id('building') FROM generate_series(1, 2000)")]
    assert len(set(ids)) == 2000 and all(K.WSP_ID_RE.match(i) and i.startswith("wsp:building:") for i in ids)
    now_ms = scalar(twin.worker(), "SELECT (extract(epoch FROM clock_timestamp()) * 1000)::bigint")
    assert all(abs(K.ulid_timestamp_ms(i) - now_ms) < 60_000 for i in ids[:50])       # the ULID carries its minting time
    assert scalar(twin.worker(), "SELECT twin_mint_wsp_id('road_segment')").startswith("wsp:road_segment:")
    with twin.worker().connect() as c, pytest.raises(DBAPIError, match="invalid asset kind"):
        c.execute(text("SELECT twin_mint_wsp_id('Building; DROP')"))


def test_an_issued_identifier_is_never_available_again_even_after_physical_deletion(twin, cluster):
    wsp = "wsp:building:01ARZ3NDEKTSV4RRFFQ69G5FAV"
    with twin.worker().begin() as c:
        uid = c.execute(text("INSERT INTO asset (wsp_id, kind, origin_class) VALUES (:w, 'building', 'simulated') RETURNING asset_uid::text"),
                        {"w": wsp}).scalar()
    assert rows(twin.superuser(), "SELECT wsp_id, asset_uid::text, kind FROM wsp_identity_ledger") == [(wsp, uid, "building")]
    # nobody can delete or rewrite the asset through the guards …
    for sql, msg in (("DELETE FROM asset WHERE wsp_id = :w", "never deleted"),
                     ("UPDATE asset SET wsp_id = 'wsp:building:01ARZ3NDEKTSV4RRFFQ69G5FAW' WHERE wsp_id = :w", "only"),
                     ("UPDATE asset SET asset_uid = gen_random_uuid() WHERE wsp_id = :w", "only"),
                     ("UPDATE asset SET kind = 'parcel' WHERE wsp_id = :w", "only")):
        with twin.worker().connect() as c, pytest.raises(DBAPIError, match=msg):
            c.execute(text(sql), {"w": wsp})
    # … and even if a superuser removes the row by switching the guard off, the identifier stays issued
    cluster.admin("ALTER TABLE asset DISABLE TRIGGER trg_asset_guard", db=twin.name)
    cluster.admin(f"DELETE FROM asset WHERE wsp_id = '{wsp}'", db=twin.name)
    cluster.admin("ALTER TABLE asset ENABLE TRIGGER trg_asset_guard", db=twin.name)
    assert scalar(twin.superuser(), "SELECT count(*) FROM asset") == 0
    with twin.worker().connect() as c, pytest.raises(DBAPIError, match="wsp_identity_ledger_pkey"):
        c.execute(text("INSERT INTO asset (wsp_id, kind, origin_class) VALUES (:w, 'building', 'simulated')"), {"w": wsp})
    with twin.worker().connect() as c, pytest.raises(DBAPIError, match="wsp_identity_ledger_asset_uid_key"):
        c.execute(text("INSERT INTO asset (asset_uid, wsp_id, kind, origin_class) VALUES (CAST(:u AS uuid), "
                       "'wsp:building:01ARZ3NDEKTSV4RRFFQ69G5FAW', 'building', 'simulated')"), {"u": uid})
    assert scalar(twin.superuser(), "SELECT count(*) FROM asset") == 0
    # the ledger itself is written by issuance only and never edited
    for sql, msg in (("INSERT INTO wsp_identity_ledger (wsp_id, asset_uid, kind) VALUES ('wsp:building:01ARZ3NDEKTSV4RRFFQ69G5FAX', "
                      "gen_random_uuid(), 'building')", "written only when an asset is created"),
                     ("DELETE FROM wsp_identity_ledger", "permission denied"), ("UPDATE wsp_identity_ledger SET kind = 'x'", "permission denied")):
        with twin.worker().connect() as c, pytest.raises(DBAPIError, match=msg):
            c.execute(text(sql))


def test_a_real_building_identity_cannot_be_created_outside_an_admission(idb):
    w = idb.worker()
    for origin in ("external_reference", "satellite_derived", "field_observation"):
        with pytest.raises(DBAPIError, match="has no admission record"):
            with w.begin() as c:
                c.execute(text("INSERT INTO asset (wsp_id, kind, origin_class) VALUES (twin_mint_wsp_id('building'), 'building', "
                               "CAST(:o AS data_origin))"), {"o": origin})
    assert scalar(idb.superuser(), "SELECT count(*) FROM asset") == 0
    assert scalar(idb.superuser(), "SELECT count(*) FROM wsp_identity_ledger") == 0       # rolled back with the asset
    # no cross-reference or geometry can exist for a candidate that is not an asset
    cid = pick(idb, CLEAN_SINGLE)[0]
    with w.connect() as c, pytest.raises(DBAPIError, match="asset_xref_asset_uid_fkey|foreign key"):
        c.execute(text("INSERT INTO asset_xref (asset_uid, source_id, external_id, source_version, match_method) "
                       "VALUES (gen_random_uuid(), 'footprints.osm', :c, 'x', 'x')"), {"c": cid})


# ---- admission -------------------------------------------------------------------------------------------------
def test_nothing_can_be_admitted_without_an_approved_policy(idb, m4runs):
    # 2026-12-04: migration 0015 installs the Owner's D-1 policies and the D-2 authorisation — for PRODUCTION evidence.
    # No policy exists that could admit this fixture run, and no validation was measured.
    assert scalar(idb.superuser(), "SELECT count(*) FROM identity_policy WHERE scope <> 'production'") == 0
    assert scalar(idb.superuser(), "SELECT count(*) FROM match_validation WHERE basis = 'measured_validation' OR scope <> 'production'") == 0
    cid = pick(idb, CLEAN_SINGLE)[0]
    with pytest.raises(A.AdmissionRefused, match="no admission policy"):
        _admit(idb, _rid(m4runs), cid)
    assert table_counts(idb.superuser(), IDENTITY_TABLES) == {t: 0 for t in IDENTITY_TABLES}
    assert _state(idb, _rid(m4runs), cid)["identity_state"] == "candidate"


def test_single_source_candidate_is_admitted_under_an_approved_test_policy(idb, m4runs):
    add_policy(idb)
    rid = _rid(m4runs)
    cid = pick(idb, CLEAN_SINGLE + " AND c.representative_source_key = 'osm'")[0]
    res = _admit(idb, rid, cid, reason="single-source candidate, approved test case")
    assert res.created and res.outcome == "created" and K.WSP_ID_RE.match(res.wsp_id) and res.wsp_id.startswith("wsp:building:")
    sup = idb.superuser()
    # the asset: a UUID key, the permanent wsp: id, an ordinary lifecycle status — never a review state
    asset = rows(sup, "SELECT asset_uid::text, wsp_id, kind, status, origin_class::text FROM asset")
    assert asset == [(res.asset_uid, res.wsp_id, "building", "active", "simulated")]      # artificial evidence → simulated asset
    assert len(res.asset_uid) == 36 and res.asset_uid != res.wsp_id
    with idb.worker().connect() as c:
        rec = A.admission(c, wsp_id=res.wsp_id)
        members = A.candidate_members(c, rid, cid)
        refs = A.xrefs(c, wsp_id=res.wsp_id)
        cand = A.candidate(c, rid, cid)
    # the admission record: candidate and run, decision, basis, reason, policy and version, actor, time, evidence
    assert (rec["processing_run_id"], rec["candidate_id"], rec["policy_id"], rec["policy_version"]) == (rid, cid, "test.single-source", 1)
    assert (rec["actor"], rec["actor_kind"], rec["basis"], rec["reason"]) == ("test-suite", "system", "policy_rule",
                                                                              "single-source candidate, approved test case")
    assert rec["decided_at"] and rec["admitted_at"] and rec["asset_uid"] == res.asset_uid and rec["member_records"] == 1
    ev = rec["evidence"]
    assert ev["run"]["processing_run_id"] == rid and ev["candidate"]["candidate_status"] == "single_source"
    assert ev["candidate"]["n_sources"] == 1 and ev["policy"]["scope"] == "test_fixture" and ev["policy"]["max_sources"] == 1
    assert [m["source_record_key"] for m in ev["members"]] == [members[0]["source_record_key"]]
    assert "uncalibrated" in ev["note"] and ev["pairs_among_members"] == []
    # geometry: version 1 is the candidate's representative geometry, with the source layer's provenance and the basis
    geo = rows(sup, """SELECT v.version, ST_Equals(v.geom, c.geom), p.layer, p.source_id, v.valid_to IS NULL
                         FROM asset_geometry_version v JOIN identity_admission a USING (asset_uid)
                         JOIN m4_candidate c ON c.run_no = a.run_no AND c.candidate_id = a.candidate_id
                         JOIN provenance p ON p.provenance_uid = v.provenance_uid""")
    assert geo == [(1, True, "source_footprints:osm", "footprints.osm", True)]
    assert rec["geometry_basis"] == "m4_representative_member_geometry" and rec["geometry_sha256"] == ev["candidate"]["geometry_sha256"]
    assert rec["representative_footprint_id"] == members[0]["footprint_id"]
    # source cross-reference: the source record key and release, never a wsp: id; the native id is one join away
    assert len(refs) == 1
    x = refs[0]
    assert (x["wsp_id"], x["source_id"], x["external_id"]) == (res.wsp_id, "footprints.osm", members[0]["source_record_key"])
    assert x["source_version"].startswith("extract-") and x["match_method"] == "m4_candidate_member"
    assert x["review_state"] == "auto_accepted" and x["match_confidence"] is None and x["valid_to"] is None
    assert x["source_native_id"].startswith("way/") and not K.WSP_ID_RE.match(x["external_id"])
    with idb.worker().connect() as c:
        assert A.xrefs(c, source_id="footprints.osm", external_id=x["external_id"])[0]["wsp_id"] == res.wsp_id
    # the candidate now points at its asset; the others are untouched candidates
    assert (cand["identity_state"], cand["wsp_id"], cand["asset_status"]) == ("admitted", res.wsp_id, "active")
    with idb.worker().connect() as c:
        assert A.outcomes(c, rid) == [{"processing_run_id": rid, "evidence_class": "artificial_test_fixture", "candidates": 37,
                                       "admitted": 1, "rejected": 0, "unresolved": 0, "candidate_level_only": 36}]
    assert scalar(sup, "SELECT count(*) FROM v_candidate_identity WHERE wsp_id IS NULL AND identity_state = 'candidate'") == 36


def test_repeating_an_admission_returns_the_same_identity(idb, m4runs):
    add_policy(idb)
    rid = _rid(m4runs)
    a, b = pick(idb, CLEAN_SINGLE, 2)
    first = _admit(idb, rid, a, key="request-0001")
    again = _admit(idb, rid, a, key="request-0001")
    assert (again.wsp_id, again.asset_uid, again.decision_uid) == (first.wsp_id, first.asset_uid, first.decision_uid)
    assert first.created and not again.created and again.outcome == "idempotent_replay"
    other_key = _admit(idb, rid, a, key="request-0002")                    # another key, the same candidate: the same identity
    assert other_key.wsp_id == first.wsp_id and other_key.outcome == "candidate_already_admitted" and not other_key.created
    with pytest.raises(A.IdempotencyConflict, match="already names another admission request"):
        _admit(idb, rid, b, key="request-0001")                            # the key names another request
    assert table_counts(idb.superuser(), ("asset", "identity_admission", "identity_decision", "wsp_identity_ledger", "asset_xref")) == \
           {"asset": 1, "identity_admission": 1, "identity_decision": 1, "wsp_identity_ledger": 1, "asset_xref": 1}
    second = _admit(idb, rid, b, key="request-0003")                       # a genuinely different candidate: a different id
    assert second.created and second.wsp_id != first.wsp_id and second.asset_uid != first.asset_uid


def test_distinct_candidates_get_distinct_identifiers(idb, m4runs):
    add_policy(idb)
    cids = pick(idb, CLEAN_SINGLE, 6)
    got = [_admit(idb, _rid(m4runs), c) for c in cids]
    assert len({g.wsp_id for g in got}) == len({g.asset_uid for g in got}) == 6 and all(g.created for g in got)
    assert scalar(idb.superuser(), "SELECT count(DISTINCT wsp_id) FROM asset") == 6


@pytest.mark.parametrize("same_key", [True, False])
def test_25_concurrent_attempts_create_exactly_one_identity(idb, m4runs, same_key):
    add_policy(idb)
    rid = _rid(m4runs)
    cid = pick(idb, CLEAN_SINGLE)[0]
    n = 25
    engines = [idb.worker() for _ in range(n)]                             # NullPool: one independent connection per attempt
    gate = threading.Barrier(n)
    results, errors = [None] * n, [None] * n

    def attempt(i):
        try:
            gate.wait(timeout=30)
            results[i] = A.admit(engines[i], processing_run_id=rid, candidate_id=cid, policy_id=POLICY[0], policy_version=POLICY[1],
                                 idempotency_key="concurrent-0001" if same_key else f"concurrent-{i:04d}", actor=f"worker-{i}",
                                 reason="concurrency test")
        except Exception as exc:                                           # noqa: BLE001 — collected and asserted below
            errors[i] = exc
    threads = [threading.Thread(target=attempt, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)
    for e in engines:
        e.dispose()
    assert errors == [None] * n, [repr(e) for e in errors if e]
    assert len({r.wsp_id for r in results}) == 1 and len({r.asset_uid for r in results}) == 1
    assert sum(r.created for r in results) == 1
    assert {r.outcome for r in results if not r.created} == {"idempotent_replay" if same_key else "candidate_already_admitted"}
    sup = idb.superuser()
    assert table_counts(sup, ("asset", "wsp_identity_ledger", "identity_admission", "identity_decision", "asset_geometry_version",
                              "asset_xref", "identity_admission_member")) == {
        "asset": 1, "wsp_identity_ledger": 1, "identity_admission": 1, "identity_decision": 1, "asset_geometry_version": 1,
        "asset_xref": 1, "identity_admission_member": 1}
    assert scalar(sup, "SELECT wsp_id FROM asset") == results[0].wsp_id


def test_one_key_raced_for_two_candidates_admits_one_and_reports_the_conflict(idb, m4runs):
    add_policy(idb)
    rid = _rid(m4runs)
    a, b = pick(idb, CLEAN_SINGLE, 2)
    gate = threading.Barrier(2)
    out = {}

    def attempt(cid):
        eng = idb.worker()
        try:
            gate.wait(timeout=30)
            out[cid] = A.admit(eng, processing_run_id=rid, candidate_id=cid, policy_id=POLICY[0], policy_version=POLICY[1],
                               idempotency_key="shared-key-0001", actor="test", reason="race")
        except Exception as exc:                                           # noqa: BLE001
            out[cid] = exc
        finally:
            eng.dispose()
    threads = [threading.Thread(target=attempt, args=(c,)) for c in (a, b)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    won = [v for v in out.values() if isinstance(v, A.AdmissionResult)]
    lost = [v for v in out.values() if isinstance(v, A.IdempotencyConflict)]
    assert len(won) == 1 and len(lost) == 1 and won[0].created
    assert scalar(idb.superuser(), "SELECT count(*) FROM asset") == 1 == scalar(idb.superuser(), "SELECT count(*) FROM identity_decision")


def test_rejected_and_unresolved_candidates_cannot_be_admitted_and_stay_addressable(idb, m4runs):
    add_policy(idb)
    rid = _rid(m4runs)
    rejected, held, reopened = pick(idb, CLEAN_SINGLE, 3)
    _decide(idb, rid, rejected, "reject", basis="not_a_building", reason="a shipping container, seen on imagery")
    _decide(idb, rid, held, "hold_unresolved", basis="possible_duplicate", reason="may be the same structure as its neighbour")
    with pytest.raises(A.AdmissionRefused, match="is rejected and cannot be admitted"):
        _admit(idb, rid, rejected)
    with pytest.raises(A.AdmissionRefused, match="is unresolved and cannot be admitted"):
        _admit(idb, rid, held)
    assert table_counts(idb.superuser(), ("asset", "wsp_identity_ledger", "identity_admission", "asset_xref")) == {
        "asset": 0, "wsp_identity_ledger": 0, "identity_admission": 0, "asset_xref": 0}
    # both are still there, at candidate level, with their decision on record — and no asset status was touched
    for cid, state, basis in ((rejected, "rejected", "not_a_building"), (held, "unresolved", "possible_duplicate")):
        s = _state(idb, rid, cid)
        assert (s["identity_state"], s["basis"], s["wsp_id"], s["asset_uid"], s["asset_status"]) == (state, basis, None, None, None)
    # the same decision twice, or an impossible one, is refused
    for cid, decision, kw, msg in ((rejected, "reject", {}, "already rejected"), (held, "hold_unresolved", {}, "already unresolved"),
                                   (rejected, "hold_unresolved", {}, "reopen it first"), (reopened, "reopen", {"actor_kind": "reviewer"},
                                                                                         "nothing to reopen"),
                                   (rejected, "reopen", {}, "only a reviewer reopens")):
        with pytest.raises(A.AdmissionRefused, match=msg):
            _decide(idb, rid, cid, decision, **kw)
    # a reviewer reopens the rejected one: the history stays, and it can then be admitted
    _decide(idb, rid, rejected, "reopen", actor_kind="reviewer", actor="reviewer-1", reason="re-checked on newer imagery")
    assert _state(idb, rid, rejected)["identity_state"] == "candidate"
    res = _admit(idb, rid, rejected)
    with idb.worker().connect() as c:
        history = [d["decision"] for d in A.decisions(c, rid, rejected)]
        assert A.outcomes(c, rid)[0] == {"processing_run_id": rid, "evidence_class": "artificial_test_fixture", "candidates": 37,
                                         "admitted": 1, "rejected": 0, "unresolved": 1, "candidate_level_only": 35}
    assert history == ["reject", "reopen", "admit"] and res.created
    # once admitted, the candidate takes no further decision: what follows is the asset's lifecycle
    with pytest.raises(A.AdmissionRefused, match="already admitted"):
        _decide(idb, rid, rejected, "reject")


def test_candidate_with_ambiguous_pair_evidence_stays_unresolved(idb, m4runs):
    rid = _rid(m4runs)
    amb = pick(idb, "c.candidate_status = 'ambiguous'")[0]
    dup = pick(idb, "c.candidate_status = 'within_source_duplicate'")[0]
    # no policy may admit such a group automatically — the policy table itself refuses the rule
    for statuses in (("ambiguous",), ("single_source", "within_source_duplicate")):
        with pytest.raises(DBAPIError, match="identity_policy_check"):
            add_policy(idb, "test.too-wide", statuses=statuses, max_sources=1)
    add_validation(idb)
    add_policy(idb, "test.cross-source", statuses=("single_source", "multi_source_consistent"), max_sources=3,
               validation_id="test.validation")
    for cid in (amb, dup):
        with pytest.raises(A.AdmissionRefused, match="outside policy"):
            _admit(idb, rid, cid, policy=("test.cross-source", 1))
    _decide(idb, rid, amb, "hold_unresolved", basis="ambiguous_pairwise_evidence",
            reason="A–B and B–C are likely_same, A–C is not: one building or two is not established")
    s = _state(idb, rid, amb)
    assert (s["identity_state"], s["wsp_id"], s["m4_candidate_status"], s["member_count"]) == ("unresolved", None, "ambiguous", 3)
    with pytest.raises(A.AdmissionRefused, match="is unresolved and cannot be admitted"):
        _admit(idb, rid, amb, policy=("test.cross-source", 1))
    assert scalar(idb.superuser(), "SELECT count(*) FROM asset") == 0
    # its members and all three pairs remain queryable evidence
    assert scalar(idb.superuser(), "SELECT count(*) FROM m4_candidate_member WHERE candidate_id = :c", c=amb) == 3


def test_automatic_cross_source_merging_is_disabled_without_approved_validation(idb, m4runs):
    rid = _rid(m4runs)
    multi = pick(idb, "c.candidate_status = 'multi_source_consistent' AND c.n_sources = 3")[0]
    add_policy(idb)                                                          # single-source only
    with pytest.raises(A.AdmissionRefused, match="outside policy"):
        _admit(idb, rid, multi)
    # a policy that would merge sources automatically cannot even be written without validation evidence
    with pytest.raises(DBAPIError, match="identity_policy_check"):
        add_policy(idb, "test.unvalidated", statuses=("multi_source_consistent",), max_sources=3)
    with pytest.raises(DBAPIError, match="identity_policy_cross_source_validation_id_scope_fkey"):
        add_policy(idb, "test.unvalidated", statuses=("multi_source_consistent",), max_sources=3, validation_id="does.not.exist")
    # production validation must rest on an independent reference; a test validation cannot back a production policy
    with pytest.raises(DBAPIError, match="match_validation_check"):
        eng = idb.migration_engine()
        with eng.begin() as c:
            c.execute(text("""INSERT INTO match_validation (validation_id, scope, match_ruleset_id, label_set_id, metrics, criteria,
                              independent_reference, approval_ref, approved_at) VALUES ('prod.bad', 'production', 'x', 'x', '{}', '{}',
                              false, 'x', now())"""))
    add_validation(idb)
    with pytest.raises(DBAPIError, match="identity_policy_cross_source_validation_id_scope_fkey"):
        add_policy(idb, "prod.cross", scope="production", statuses=("multi_source_consistent",), max_sources=3,
                   validation_id="test.validation")
    assert scalar(idb.superuser(), "SELECT count(*) FROM asset") == 0
    # a reviewer deciding ONE candidate is not an automatic merge: a reviewer-only policy needs no validation
    add_policy(idb, "test.reviewed", actor_kinds=("reviewer",), statuses=("multi_source_consistent",), max_sources=3)
    with pytest.raises(A.AdmissionRefused, match="does not allow system decisions"):
        _admit(idb, rid, multi, policy=("test.reviewed", 1))
    res = _admit(idb, rid, multi, policy=("test.reviewed", 1), actor_kind="reviewer", actor="reviewer-7",
                 basis="reviewer_decision", reason="the three footprints are one building (site visit)")
    with idb.worker().connect() as c:
        refs = A.xrefs(c, wsp_id=res.wsp_id)
        rec = A.admission(c, wsp_id=res.wsp_id)
    assert sorted(x["source_id"] for x in refs) == ["footprints.google_open_buildings", "footprints.microsoft_global_ml_buildings",
                                                    "footprints.osm"]
    assert all(x["review_state"] == "reviewed" and x["match_confidence"] is not None for x in refs)
    assert rec["actor_kind"] == "reviewer" and rec["member_records"] == 3 and len(rec["evidence"]["pairs_among_members"]) == 3
    assert {p["match_band"] for p in rec["evidence"]["pairs_among_members"]} == {"likely_same"}
    # the mechanism for LATER approved rules: with (test) validation evidence, a system policy can admit a group
    add_policy(idb, "test.validated", statuses=("multi_source_consistent",), max_sources=2, validation_id="test.validation")
    two = pick(idb, "c.candidate_status = 'multi_source_consistent' AND c.n_sources = 2")[0]
    assert _admit(idb, rid, two, policy=("test.validated", 1)).created
    three_left = scalar(idb.superuser(), """SELECT count(*) FROM v_candidate_identity WHERE n_sources = 3
                                            AND m4_candidate_status = 'multi_source_consistent' AND identity_state = 'candidate'""")
    assert three_left == 0                                                   # the only 3-source group was the reviewed one


def test_policy_rules_are_enforced_by_the_database(idb, m4runs):
    rid = _rid(m4runs)
    flagged = pick(idb, "c.candidate_status = 'single_source' AND c.review_required")[0]
    google_low = pick(idb, CLEAN_SINGLE + " AND c.representative_source_key = 'google' AND c.detection_confidence < 0.75")[0]
    google_high = pick(idb, CLEAN_SINGLE + " AND c.representative_source_key = 'google' AND c.detection_confidence >= 0.9")[0]
    ms = pick(idb, CLEAN_SINGLE + " AND c.representative_source_key = 'microsoft'")[0]
    add_policy(idb)
    with pytest.raises(A.AdmissionRefused, match="is flagged for review"):
        _admit(idb, rid, flagged)
    add_policy(idb, "test.confidence", min_detection_confidence=0.9)
    with pytest.raises(A.AdmissionRefused, match="detection confidence 0"):
        _admit(idb, rid, google_low, policy=("test.confidence", 1))
    with pytest.raises(A.AdmissionRefused, match="detection confidence UNKNOWN"):      # unknown is never treated as high
        _admit(idb, rid, ms, policy=("test.confidence", 1))
    add_policy(idb, "test.google-only", source_ids=("footprints.google_open_buildings",))
    with pytest.raises(A.AdmissionRefused, match="member from a source outside policy"):
        _admit(idb, rid, ms, policy=("test.google-only", 1))
    add_policy(idb, "test.withdrawn", withdrawn="now() - interval '1 second'")
    add_policy(idb, "test.future", effective="now() + interval '1 day'")
    for p in ("test.withdrawn", "test.future"):
        with pytest.raises(A.AdmissionRefused, match="is not in force"):
            _admit(idb, rid, google_high, policy=(p, 1))
    with pytest.raises(A.AdmissionRefused, match="no admission policy test.single-source/2"):
        _admit(idb, rid, google_high, policy=("test.single-source", 2))
    add_policy(idb, "prod.single-source", scope="production")
    with pytest.raises(A.AdmissionRefused, match="a production policy cannot admit candidates of a artificial_test_fixture run"):
        _admit(idb, rid, google_high, policy=("prod.single-source", 1))
    with pytest.raises(A.NotFound):
        _admit(idb, "m4run-0000000000000000", google_high)
    with pytest.raises(A.NotFound):
        _admit(idb, rid, "m4cand:000000000000:00000000000000000000")
    assert scalar(idb.superuser(), "SELECT count(*) FROM asset") == 0 == scalar(idb.superuser(), "SELECT count(*) FROM identity_decision")
    assert _admit(idb, rid, google_high, policy=("test.confidence", 1)).created          # and what the rules allow is admitted
    assert _admit(idb, rid, flagged, policy=add_policy(idb, "test.flagged", allow_review_required=True)).created


def test_real_evidence_is_refused_by_a_test_policy_and_admitted_as_an_external_reference(new_twin, m4runs):
    """The production path, exercised in a disposable database on the artificial run LABELLED real_data for this
    test only: a test policy cannot touch it, and a production-scope policy admits it as external_reference."""
    db = new_twin()
    eng = db.worker()
    I.import_run(eng, m4runs["a"], evidence_class="real_data", options=I.Options(log=lambda m: None))
    eng.dispose()
    rid = _rid(m4runs)
    cid = pick(db, CLEAN_SINGLE + " AND c.representative_source_key = 'google'")[0]
    add_policy(db)
    with pytest.raises(A.AdmissionRefused, match="a test_fixture policy cannot admit candidates of a real_data run"):
        _admit(db, rid, cid)
    add_policy(db, "prod.single-source", scope="production")
    res = _admit(db, rid, cid, policy=("prod.single-source", 1))
    assert rows(db.superuser(), "SELECT origin_class::text, status FROM asset") == [("external_reference", "active")]
    prov = rows(db.superuser(), """SELECT p.origin_class::text, p.rests_on_simulation FROM asset_geometry_version v
                                     JOIN provenance p USING (provenance_uid)""")
    assert prov == [("external_reference", False)] and res.created


def test_a_new_run_never_inherits_or_duplicates_an_admitted_identity(idb, m4runs):
    add_policy(idb)
    ra, rb = _rid(m4runs, "a"), _rid(m4runs, "b")
    cid_a = pick(idb, CLEAN_SINGLE + " AND c.representative_source_key = 'osm'")[0]
    admitted = _admit(idb, ra, cid_a)
    eng = idb.worker()
    I.import_run(eng, m4runs["b"], evidence_class="artificial_test_fixture", options=I.Options(log=lambda m: None))
    eng.dispose()
    # run B groups the very same footprint under ANOTHER candidate id …
    fp = scalar(idb.superuser(), "SELECT footprint_id FROM m4_candidate_member WHERE candidate_id = :c", c=cid_a)
    cid_b = scalar(idb.superuser(), """SELECT m.candidate_id FROM m4_candidate_member m JOIN m4_run r USING (run_no)
                                        WHERE r.processing_run_id = :r AND m.footprint_id = :f""", r=rb, f=fp)
    assert cid_b and cid_b != cid_a and cid_b.split(":")[2] == cid_a.split(":")[2]       # same members, other run scope
    # … and that candidate has no identity: it is a candidate, addressable by (run, candidate id)
    sb = _state(idb, rb, cid_b)
    assert (sb["identity_state"], sb["wsp_id"], sb["asset_uid"]) == ("candidate", None, None)
    with idb.worker().connect() as c:
        assert A.admission(c, processing_run_id=rb, candidate_id=cid_b) is None
        with pytest.raises(A.NotFound):
            A.candidate(c, rb, cid_a)                                        # A's id means nothing in run B
        cont = measure.run_continuity(c, ra, rb)
    assert cont["canonical_wsp_id_stability"] == {**cont["canonical_wsp_id_stability"], "admitted_assets_from_a": 1,
                                                  "whose_member_set_reappears_in_b": 1, "admitted_again_from_b": 0,
                                                  "status": "NOT_VERIFIED"}
    # admitting it would be a second identity for the same source record: refused, naming the existing asset
    with pytest.raises(A.AdmissionRefused, match="already admitted as " + admitted.wsp_id):
        _admit(idb, rb, cid_b)
    assert scalar(idb.superuser(), "SELECT count(*) FROM asset") == 1
    assert scalar(idb.superuser(), "SELECT count(*) FROM identity_decision") == 1        # the refused attempt left nothing
    # the database rule behind it holds without the service too
    assert scalar(idb.superuser(), "SELECT indisunique FROM pg_index WHERE indexrelid = 'ux_identity_admission_member_record'::regclass")


# ---- transactions ----------------------------------------------------------------------------------------------
def test_failed_admission_rolls_back_completely_and_a_retry_succeeds(idb, m4runs, monkeypatch):
    add_policy(idb)
    rid = _rid(m4runs)
    cid = pick(idb, CLEAN_SINGLE)[0]
    monkeypatch.setattr(A, "XREF_MATCH_METHOD", None)                        # the LAST statement of the transaction fails
    with pytest.raises(Exception, match="match_method"):
        _admit(idb, rid, cid)
    assert table_counts(idb.superuser(), IDENTITY_TABLES) == {t: 0 for t in IDENTITY_TABLES}   # no asset, no ledger row, no decision
    assert _state(idb, rid, cid)["identity_state"] == "candidate"
    monkeypatch.undo()
    res = _admit(idb, rid, cid)                                              # the same key, after the failure
    assert res.created and scalar(idb.superuser(), "SELECT count(*) FROM asset") == 1


def test_interrupted_admission_leaves_nothing_and_incomplete_admissions_cannot_commit(idb, m4runs):
    add_policy(idb)
    rid = _rid(m4runs)
    a, b = pick(idb, CLEAN_SINGLE, 2)
    run_no = scalar(idb.superuser(), "SELECT run_no FROM m4_run WHERE processing_run_id = :r", r=rid)
    decision = """INSERT INTO identity_decision (run_no, candidate_id, decision, basis, reason, policy_id, policy_version, actor,
                                                 actor_kind, evidence)
                  VALUES (:r, :c, 'admit', 'policy_rule', 'x', 'test.single-source', 1, 'test', 'system', '{}') RETURNING decision_uid"""
    asset = "INSERT INTO asset (wsp_id, kind, origin_class) VALUES (twin_mint_wsp_id('building'), 'building', 'simulated') RETURNING asset_uid"
    # 1. the session dies after the decision and the asset were written, before COMMIT
    eng = idb.worker()
    conn = eng.connect()
    tx = conn.begin()
    conn.execute(text(decision), {"r": run_no, "c": a})
    conn.execute(text(asset))
    pid = conn.execute(text("SELECT pg_backend_pid()")).scalar()
    idb.cluster.admin(f"SELECT pg_terminate_backend({pid})", db=idb.name)
    with pytest.raises(DBAPIError):
        conn.execute(text("SELECT 1"))
    try:
        tx.rollback()
    except DBAPIError:
        pass
    conn.close()
    eng.dispose()
    assert table_counts(idb.superuser(), IDENTITY_TABLES) == {t: 0 for t in IDENTITY_TABLES}
    assert _admit(idb, rid, a).created                                       # the interrupted request is simply repeated
    # 2. a decision to admit without its admission, 3. an admission without members / geometry / references: not committable
    w = idb.worker()
    with pytest.raises(DBAPIError, match="admit decision for .* has no admission record"):
        with w.begin() as c:
            c.execute(text(decision), {"r": run_no, "c": b})
    geom = scalar(idb.superuser(), "SELECT geometry_sha256 FROM m4_candidate WHERE candidate_id = :c", c=b)
    rep = scalar(idb.superuser(), "SELECT representative_footprint_id FROM m4_candidate WHERE candidate_id = :c", c=b)
    prov = scalar(idb.superuser(), "SELECT provenance_uid::text FROM provenance WHERE layer LIKE 'source_footprints:%' LIMIT 1")
    with pytest.raises(DBAPIError, match="records 0 of 1 member source records"):
        with w.begin() as c:
            d = c.execute(text(decision), {"r": run_no, "c": b}).scalar()
            u = c.execute(text(asset)).scalar()
            c.execute(text("""INSERT INTO identity_admission (asset_uid, decision_uid, run_no, candidate_id, idempotency_key,
                                  request_sha256, geometry_basis, geometry_sha256, representative_footprint_id, geometry_provenance_uid)
                              VALUES (:u, :d, :r, :c, 'manual-attempt-1', repeat('0', 64), 'm4_representative_member_geometry', :g, :f,
                                      CAST(:p AS uuid))"""), {"u": u, "d": d, "r": run_no, "c": b, "g": geom, "f": rep, "p": prov})
    # an admission that names another geometry than the candidate's is refused at once
    with pytest.raises(DBAPIError, match="not the candidate's representative geometry"):
        with w.begin() as c:
            d = c.execute(text(decision), {"r": run_no, "c": b}).scalar()
            u = c.execute(text(asset)).scalar()
            c.execute(text("""INSERT INTO identity_admission (asset_uid, decision_uid, run_no, candidate_id, idempotency_key,
                                  request_sha256, geometry_basis, geometry_sha256, representative_footprint_id, geometry_provenance_uid)
                              VALUES (:u, :d, :r, :c, 'manual-attempt-2', repeat('0', 64), 'chosen by hand', repeat('f', 64), :f,
                                      CAST(:p AS uuid))"""), {"u": u, "d": d, "r": run_no, "c": b, "f": rep, "p": prov})
    assert scalar(idb.superuser(), "SELECT count(*) FROM asset") == 1 == scalar(idb.superuser(), "SELECT count(*) FROM identity_decision")


# ---- lifecycle and lineage -------------------------------------------------------------------------------------
def test_the_identifier_is_unchanged_through_every_supported_lifecycle_operation(idb, m4runs):
    add_policy(idb)
    rid = _rid(m4runs)
    a, b = pick(idb, CLEAN_SINGLE, 2)
    one, two = _admit(idb, rid, a), _admit(idb, rid, b)
    eng = idb.worker()
    sup = idb.superuser()

    def ident(res):
        return rows(sup, "SELECT wsp_id, asset_uid::text, status FROM asset WHERE asset_uid = CAST(:u AS uuid)", u=res.asset_uid)[0]
    L.retire(eng, one.wsp_id, actor="registry-admin", reason="admitted in error: a tent")
    assert ident(one) == (one.wsp_id, one.asset_uid, "retired")
    L.reinstate(eng, one.wsp_id, actor="registry-admin", reason="the retirement was the error")
    assert ident(one) == (one.wsp_id, one.asset_uid, "active")
    L.demolish(eng, one.wsp_id, actor="county-officer", reason="demolition order executed", effective_date=dt.date(2026, 10, 1))
    assert ident(one) == (one.wsp_id, one.asset_uid, "demolished")
    assert scalar(sup, "SELECT valid_to FROM asset WHERE wsp_id = :w", w=one.wsp_id) == dt.date(2026, 10, 1)
    with idb.worker().connect() as c:
        hist = L.history(c, one.wsp_id)
        assert A.admission(c, wsp_id=one.wsp_id)["candidate_id"] == a          # the admission record is untouched
    assert [(h["event_type"], h["change_class"]) for h in hist] == [("retirement", "administrative_correction"),
                                                                     ("reinstatement", "administrative_correction"),
                                                                     ("demolished", "physical_change")]
    assert all(h["from"] == [one.wsp_id] and json.loads(h["evidence_ref"])["actor"] for h in hist)
    # a final state is final; the identifier is neither revived nor reissued
    for fn, kw in ((L.reinstate, {}), (L.retire, {}), (L.demolish, {"effective_date": dt.date(2026, 11, 1)})):
        with pytest.raises(L.LifecycleRefused, match="final state|only a retired asset"):
            fn(eng, one.wsp_id, actor="x", reason="x", **kw)
    # … and the database says the same to anyone who tries without the service (with a lineage event or not)
    for sql in ("UPDATE asset SET status = 'active' WHERE wsp_id = :w", "UPDATE asset SET status = 'retired' WHERE wsp_id = :w",
                "UPDATE asset SET valid_to = '2030-01-01' WHERE wsp_id = :w", "UPDATE asset SET valid_to = NULL WHERE wsp_id = :w"):
        with idb.worker().connect() as c, pytest.raises(DBAPIError, match="a final state"):
            c.execute(text(sql), {"w": one.wsp_id})
    assert scalar(sup, "SELECT count(*) FROM asset_lineage") == 3
    with idb.worker().connect() as c, pytest.raises(DBAPIError, match="wsp_identity_ledger_pkey|asset_wsp_id_key"):
        c.execute(text("INSERT INTO asset (wsp_id, kind, origin_class) VALUES (:w, 'building', 'simulated')"), {"w": one.wsp_id})
    assert scalar(sup, "SELECT count(*) FROM wsp_identity_ledger WHERE wsp_id = :w", w=one.wsp_id) == 1
    assert ident(two) == (two.wsp_id, two.asset_uid, "active")
    # the candidate of a demolished asset keeps its admitted state: candidate review and asset life are separate
    assert _state(idb, rid, a)["identity_state"] == "admitted" and _state(idb, rid, a)["asset_status"] == "demolished"
    eng.dispose()


def test_a_status_change_needs_its_lineage_event_and_lineage_is_append_only(idb, m4runs):
    add_policy(idb)
    res = _admit(idb, _rid(m4runs), pick(idb, CLEAN_SINGLE)[0])
    w = idb.worker()
    for status, needed in (("retired", "retirement"), ("demolished", "demolished"), ("merged", "merge"), ("split", "split")):
        with pytest.raises(DBAPIError, match=f"needs a lineage event \\({needed}"):
            with w.begin() as c:
                c.execute(text("UPDATE asset SET status = :s WHERE wsp_id = :w"), {"s": status, "w": res.wsp_id})
    # an event of the wrong kind does not explain the change either
    with pytest.raises(DBAPIError, match="needs a lineage event \\(merge\\)"):
        with w.begin() as c:
            c.execute(text("INSERT INTO asset_lineage (event_type, from_assets, to_assets, evidence_ref) "
                           "VALUES ('retirement', ARRAY[CAST(:u AS uuid)], '{}', 'x')"), {"u": res.asset_uid})
            c.execute(text("UPDATE asset SET status = 'merged' WHERE wsp_id = :w"), {"w": res.wsp_id})
    assert scalar(idb.superuser(), "SELECT status FROM asset") == "active"
    assert scalar(idb.superuser(), "SELECT count(*) FROM asset_lineage") == 0
    # lineage rows are checked on the way in and can never be changed or removed
    for sql, msg in (("INSERT INTO asset_lineage (event_type, from_assets, to_assets, evidence_ref) VALUES ('retirement', '{}', '{}', 'x')",
                      "at least one asset"),
                     ("INSERT INTO asset_lineage (event_type, from_assets, to_assets, evidence_ref) "
                      "VALUES ('retirement', ARRAY[gen_random_uuid()], '{}', 'x')", "do not exist"),
                     ("INSERT INTO asset_lineage (event_type, from_assets, to_assets, evidence_ref) "
                      "VALUES ('provisional', ARRAY[CAST(:u AS uuid)], '{}', 'x')", "asset_lineage_event_type_check")):
        with w.connect() as c, pytest.raises(DBAPIError, match=msg):
            c.execute(text(sql), {"u": res.asset_uid} if ":u" in sql else {})
    eng = idb.worker()
    L.retire(eng, res.wsp_id, actor="a", reason="r")
    eng.dispose()
    for sql in ("UPDATE asset_lineage SET event_type = 'merge'", "DELETE FROM asset_lineage"):
        with w.connect() as c, pytest.raises(DBAPIError, match="permission denied"):
            c.execute(text(sql))
    owner = idb.migration_engine()
    for sql in ("UPDATE asset_lineage SET event_type = 'merge'", "DELETE FROM asset_lineage", "TRUNCATE asset_lineage"):
        with owner.connect() as c, pytest.raises(DBAPIError, match="append-only"):
            c.execute(text(sql))
    owner.dispose()
    assert scalar(idb.superuser(), "SELECT count(*) FROM asset_lineage") == 1


def test_a_duplicate_correction_is_an_administrative_correction_never_a_merge(idb, m4runs):
    add_policy(idb)
    rid = _rid(m4runs)
    a, b, c3, d4 = pick(idb, CLEAN_SINGLE, 4)
    keep, dup, x, y = (_admit(idb, rid, cid) for cid in (a, b, c3, d4))
    eng = idb.worker()
    sup = idb.superuser()
    event = L.correct_duplicate(eng, duplicate_wsp_id=dup.wsp_id, surviving_wsp_id=keep.wsp_id, actor="registry-admin",
                                reason="two identities were issued for one structure")
    assert rows(sup, "SELECT event_type, change_class, cardinality(from_assets), cardinality(to_assets) FROM asset_lineage") == [
        ("duplicate_correction", "administrative_correction", 1, 1)]
    assert dict(rows(sup, "SELECT wsp_id, status FROM asset WHERE wsp_id = ANY(:w)", w=[keep.wsp_id, dup.wsp_id])) == {
        keep.wsp_id: "active", dup.wsp_id: "retired"}                          # retired — not 'merged'
    # both identifiers still exist and are still themselves; the duplicate's source record now refers to the survivor
    assert scalar(sup, "SELECT count(*) FROM wsp_identity_ledger WHERE wsp_id = ANY(:w)", w=[keep.wsp_id, dup.wsp_id]) == 2
    with idb.worker().connect() as c:
        dup_refs, keep_refs = A.xrefs(c, wsp_id=dup.wsp_id), A.xrefs(c, wsp_id=keep.wsp_id)
    assert len(dup_refs) == 1 and dup_refs[0]["valid_to"] is not None           # closed, kept as history
    carried = [r for r in keep_refs if r["match_method"] == "duplicate_correction:" + event]
    assert len(keep_refs) == 2 and len(carried) == 1 and carried[0]["external_id"] == dup_refs[0]["external_id"]
    assert carried[0]["valid_to"] is None and carried[0]["review_state"] == "reviewed"
    # a correction cannot be passed off as a physical merge, in either direction
    w = idb.worker()
    with pytest.raises(DBAPIError, match="needs a lineage event \\(merge\\)"):
        with w.begin() as c:
            c.execute(text("INSERT INTO asset_lineage (event_type, from_assets, to_assets, evidence_ref) VALUES "
                           "('duplicate_correction', ARRAY[CAST(:f AS uuid)], ARRAY[CAST(:t AS uuid)], 'x')"),
                      {"f": x.asset_uid, "t": keep.asset_uid})
            c.execute(text("UPDATE asset SET status = 'merged' WHERE wsp_id = :w"), {"w": x.wsp_id})
    with w.connect() as c, pytest.raises(DBAPIError, match="names the duplicate"):
        c.execute(text("INSERT INTO asset_lineage (event_type, from_assets, to_assets, evidence_ref) VALUES "
                       "('duplicate_correction', ARRAY[CAST(:f AS uuid)], '{}', 'x')"), {"f": x.asset_uid})
    # a real merge is a different event, of a different class, with a different status — and one that needs an
    # authority (twin 0017; OD-6 / OD-16 are open): without one it is refused, with the TEST authority it is recorded
    with pytest.raises(L.LifecycleRefused, match="physical merge of building identities is not authorised"):
        L.merge_into(eng, merged_wsp_ids=[x.wsp_id], surviving_wsp_id=y.wsp_id, actor="county-officer",
                     reason="the two houses were joined into one structure", effective_date=dt.date(2026, 9, 1))
    add_operation_authority(idb)
    L.merge_into(eng, merged_wsp_ids=[x.wsp_id], surviving_wsp_id=y.wsp_id, actor="county-officer",
                 reason="the two houses were joined into one structure", effective_date=dt.date(2026, 9, 1))
    assert scalar(sup, "SELECT status FROM asset WHERE wsp_id = :w", w=x.wsp_id) == "merged"
    assert rows(sup, "SELECT event_type, change_class FROM asset_lineage ORDER BY recorded_at") == [
        ("duplicate_correction", "administrative_correction"), ("merge", "physical_change")]
    assert scalar(sup, "SELECT count(DISTINCT wsp_id) FROM asset") == 4          # nothing was deleted or replaced
    with pytest.raises(L.LifecycleRefused, match="must be active"):
        L.correct_duplicate(eng, duplicate_wsp_id=y.wsp_id, surviving_wsp_id=dup.wsp_id, actor="a", reason="r")
    eng.dispose()


def test_lifecycle_services_refuse_assets_outside_the_registry(idb):
    with idb.worker().begin() as c:
        c.execute(text("INSERT INTO asset (wsp_id, kind, origin_class) VALUES ('wsp:building:01ARZ3NDEKTSV4RRFFQ69G5FAV', 'building', 'simulated')"))
    eng = idb.worker()
    with pytest.raises(L.LifecycleRefused, match="outside the identity registry"):
        L.retire(eng, "wsp:building:01ARZ3NDEKTSV4RRFFQ69G5FAV", actor="a", reason="r")
    with pytest.raises(A.NotFound):
        L.retire(eng, "wsp:building:01ARZ3NDEKTSV4RRFFQ69G5FAZ", actor="a", reason="r")
    eng.dispose()


# ---- referential integrity after everything --------------------------------------------------------------------
def test_no_orphans_after_admissions_decisions_and_corrections(idb, m4runs, tmp_path):
    add_policy(idb)
    rid = _rid(m4runs)
    cids = pick(idb, CLEAN_SINGLE, 8)
    res = [_admit(idb, rid, c) for c in cids[:5]]
    _decide(idb, rid, cids[5], "reject")
    _decide(idb, rid, cids[6], "hold_unresolved")
    eng = idb.worker()
    L.correct_duplicate(eng, duplicate_wsp_id=res[1].wsp_id, surviving_wsp_id=res[0].wsp_id, actor="a", reason="r")
    L.retire(eng, res[2].wsp_id, actor="a", reason="r")
    sup = idb.superuser()
    checks = {
        "assets without an admission": "SELECT count(*) FROM asset s WHERE NOT EXISTS (SELECT 1 FROM identity_admission a WHERE a.asset_uid = s.asset_uid)",
        "admissions without geometry": "SELECT count(*) FROM identity_admission a WHERE NOT EXISTS (SELECT 1 FROM asset_geometry_version v WHERE v.asset_uid = a.asset_uid)",
        "admission members without a cross-reference": """SELECT count(*) FROM identity_admission_member m WHERE NOT EXISTS (
            SELECT 1 FROM asset_xref x WHERE x.asset_uid = m.asset_uid AND x.source_id = m.source_id AND x.external_id = m.source_record_key)""",
        "cross-references that are not a source record": "SELECT count(*) FROM asset_xref x WHERE NOT EXISTS (SELECT 1 FROM source_record r WHERE r.source_record_key = x.external_id)",
        "cross-references that look like a wsp id": "SELECT count(*) FROM asset_xref WHERE external_id LIKE 'wsp:%'",
        "admit decisions without an admission": "SELECT count(*) FROM identity_decision d WHERE d.decision = 'admit' AND NOT EXISTS (SELECT 1 FROM identity_admission a WHERE a.decision_uid = d.decision_uid)",
        "identifiers missing from the ledger": "SELECT count(*) FROM asset s WHERE NOT EXISTS (SELECT 1 FROM wsp_identity_ledger l WHERE l.wsp_id = s.wsp_id AND l.asset_uid = s.asset_uid)",
        "rejected or unresolved candidates with an asset": """SELECT count(*) FROM v_candidate_identity WHERE identity_state IN ('rejected', 'unresolved') AND asset_uid IS NOT NULL""",
        "open cross-references of one source record on two assets": """SELECT count(*) FROM (SELECT 1 FROM asset_xref WHERE valid_to IS NULL GROUP BY source_id, external_id HAVING count(DISTINCT asset_uid) > 1) x""",
    }
    assert {k: scalar(sup, q) for k, q in checks.items()} == {k: 0 for k in checks}
    rep = I.verify(eng, rid, run_dir=m4runs["a"], deep=True, options=I.Options(log=lambda m: None), tmp_dir=tmp_path)
    eng.dispose()
    assert rep["status"] == "PASS" and rep["reconciliation"]["admitted_assets"] == 5       # the evidence is exactly as imported
    with idb.superuser().connect() as c:
        from PE.ops.db import privileges as P
        assert P.audit(c, idb.model) == []
