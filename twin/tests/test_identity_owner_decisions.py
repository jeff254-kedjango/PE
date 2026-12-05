"""Owner decisions D-1 and D-2 (APPROVED, 4 December 2026), as implemented by migration 0015 and twin/identity.

    D-1  a qualifying footprint in ANY ONE of Google, Microsoft or project-held documents is eligible for a permanent
         wsp_id — no second source, no D-3 confirmation; an incorrect footprint leaves active use through the identity
         lifecycle while its identity, history and evidence stay.
    D-2  automatic matching across eligible evidence: proposals with scores, evidence, source versions, matcher and
         configuration versions; an unambiguous match is applied automatically where the automatic mode operates;
         everything ambiguous or conflicting stays with the reviewers; nothing is merged or overwritten silently.

Two kinds of database are used, both disposable (twin/tests/owner_decisions_support.py):
    dprod   the PRODUCTION path — the artificial run is labelled real_data for the test, and only the rows migration
            0015 installed decide what happens (no test policy exists in that database);
    dfix    the same rules copied to the test scope, on runs imported as artificial fixtures.
EVERYTHING IS SYNTHETIC: no figure here is evidence of matching quality on real buildings (D-3 is deferred).
"""
from __future__ import annotations

import datetime as dt
import threading

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.twin import migrate as MG
from PE.twin.api import queries as Q
from PE.twin.identity import adjudication as J
from PE.twin.identity import admission as A
from PE.twin.identity import lifecycle as L
from PE.twin.identity import matching as M
from PE.twin.identity import references as XR
from PE.twin.identity import registration as R
from PE.twin.tiles3d import identity as T3

from . import inventory_fixture as F
from .operations_support import REVIEWER
from .owner_decisions_support import (ACTOR, BOXES, MB, PROJECT_RELEASE, d_fixture_template, d_production_template, d_runs,  # noqa: F401
                                      dfix, dprod)

D1 = "D-1 — APPROVED, 4 December 2026 — Project Owner"
D2 = "D-2 — APPROVED, 4 December 2026 — Project Owner"
SRC = {"google": "footprints.google_open_buildings", "microsoft": "footprints.microsoft_global_ml_buildings",
       "project": "footprints.project_held"}
SINGLE = (("G_ONLY", "google"), ("M_ONLY", "microsoft"), ("P_ONLY", "project"))


def integrity(d) -> dict:
    with d.db.worker().connect() as c:
        return R.registry_integrity(c)


def proposal(d, candidate_id: str) -> dict:
    got = d.rows("""SELECT to_jsonb(p) || jsonb_build_object('state', v.state, 'classification', c.classification,
                                                             'uncertainty', c.uncertainty, 'b_wsp_id', s.wsp_id)
                      FROM match_proposal p JOIN v_match_proposal_state v USING (proposal_uid)
                      JOIN v_match_proposal_classification c USING (proposal_uid) JOIN asset s ON s.asset_uid = p.b_asset_uid
                     WHERE p.candidate_id = :c ORDER BY p.proposal_seq DESC""", c=candidate_id)
    assert got, f"no proposal for {candidate_id}"
    return got[0][0]


def decide(d, p: dict, outcome: str, key: str, reason: str, **kw) -> dict:
    re, w = d.db.engine(d.db.model.submitter_roles[0]), d.db.worker()
    try:
        filed = J.submit(re, proposal_uid=p["proposal_uid"], evidence_fingerprint=p["evidence_fingerprint"], outcome=outcome,
                         reason=reason, idempotency_key=key, **REVIEWER, **kw)
        return J.apply(w, filed["request_uid"])
    finally:
        re.dispose()
        w.dispose()


def active_in_api(d, source: str, name: str) -> list[str]:
    """What the spatial API answers by default (status = active) at a scenario's box, as the read-only API role."""
    x, y, w, h = BOXES[source][name]
    ring = F.rect(MB, x, y, w, h)
    raw = d.db.api().raw_connection()
    try:
        out = Q.assets_in_bbox(raw.cursor(), (ring[0][0], ring[0][1], ring[2][0], ring[2][1]), status="active", cursor=None,
                               limit=50)
    finally:
        raw.close()
    return [f["wsp_id"] for f in out["features"]]


# ---- the decisions are on record, in the mechanism M5.1 defined for them -------------------------------------------
def test_migration_0015_records_the_owner_decisions_with_date_and_authority(twin):
    assert MG.latest_version() >= 15
    pol = dict((r[0], r[1:]) for r in rows_(twin, """
        SELECT policy_id, scope, actor_kinds, candidate_statuses, max_sources, source_ids, allow_review_required,
               min_detection_confidence, cross_source_validation_id, approval_ref, approved_at::date::text,
               effective_from <= now() AND withdrawn_at IS NULL
          FROM identity_policy ORDER BY 1"""))
    assert set(pol) == {"owner.d-1.google", "owner.d-1.microsoft", "owner.d-1.project-held", "owner.d-1-d-2.cross-source",
                        "owner.d-1.reviewer"}
    for pid, src in (("owner.d-1.google", "google"), ("owner.d-1.microsoft", "microsoft"), ("owner.d-1.project-held", "project")):
        # ONE source is sufficient; no confidence floor, no validation evidence, no second source
        assert pol[pid] == ("production", ["system"], ["single_source"], 1, [SRC[src]], True, None, None, D1, "2026-12-04", True)
    cross = pol["owner.d-1-d-2.cross-source"]
    assert cross[:4] == ("production", ["system"], ["multi_source_consistent"], 3) and sorted(cross[4]) == sorted(SRC.values())
    assert cross[5] is False and cross[7] == "owner.d-2.m4-rule-baseline" and "D-2" in cross[8] and cross[9] == "2026-12-04"
    assert pol["owner.d-1.reviewer"][1] == ["reviewer"] and pol["owner.d-1.reviewer"][8] == D1
    # OpenStreetMap is not one of the three source categories of D-1
    assert not any("footprints.osm" in (p[4] or []) for p in pol.values())
    # D-2 is recorded as what it is: an authorisation, not a measurement (D-3 is deferred)
    val = rows_(twin, """SELECT validation_id, scope, match_ruleset_id, basis, independent_reference, approval_ref,
                                approved_at::date::text, metrics ->> 'measured', metrics ->> 'precision'
                           FROM match_validation ORDER BY 1""")
    assert val == [("owner.d-2.identity-matcher", "production", "m5.2-identity-matcher/1", "owner_authorisation", False, D2,
                    "2026-12-04", "false", None),
                   ("owner.d-2.m4-rule-baseline", "production", "m4-rule-baseline/1", "owner_authorisation", False, D2,
                    "2026-12-04", "false", None)]
    # a MEASURED production validation still needs an independent reference; an authorisation cannot claim one
    for basis, independent in (("measured_validation", False), ("owner_authorisation", True)):
        eng = twin.migration_engine()
        with pytest.raises(DBAPIError, match="match_validation_check"), eng.begin() as c:
            c.execute(text("""INSERT INTO match_validation (validation_id, scope, match_ruleset_id, label_set_id, metrics, criteria,
                                                            independent_reference, approval_ref, approved_at, basis)
                              VALUES ('x.y', 'production', 'r', 'l', '{}', '{}', :i, 'x', now(), :b)"""), {"i": independent, "b": basis})
        eng.dispose()
    assert rows_(twin, "SELECT source_id, licence_verified, internal_use, distribution_clearance FROM data_source "
                       "WHERE source_id = 'footprints.project_held'") == [("footprints.project_held", False, "not_authorized",
                                                                           "pending_legal_review")]
    # no licence state of any source was changed by the decision (ADR-0008 stays open)
    assert rows_(twin, "SELECT count(*) FROM data_source WHERE source_id LIKE 'footprints.%' AND (licence_verified "
                       "OR internal_use <> 'not_authorized' OR distribution_clearance <> 'pending_legal_review')") == [(0,)]


def test_the_operating_matcher_configuration_is_the_promoted_one_with_unchanged_thresholds(twin):
    cfgs = rows_(twin, "SELECT config_sha256, config, origin, config_version FROM match_config ORDER BY config_version")
    assert [c[0] for c in cfgs] == [M.config_sha256(M.canonical_config()), M.config_sha256(M.canonical_config(M.D2_CONFIG))]
    for sha, cfg, origin, _ in cfgs:                       # the stored hash is the hash the matcher computes
        assert M.config_sha256(M.canonical_config(cfg)) == sha and origin == "baseline"
    thresholds = lambda c: {k: v for k, v in c.items() if k != "operating_mode"}      # noqa: E731
    assert thresholds(cfgs[0][1]) == thresholds(cfgs[1][1]) == thresholds(M.DEFAULT_CONFIG)   # D-2 changed no threshold
    prom = rows_(twin, "SELECT scope, action, config_sha256, previous_config_sha256, approval_ref, approved_at::date::text "
                       "FROM match_config_promotion ORDER BY promotion_seq")
    assert [p[:4] for p in prom] == [("production", "promote", cfgs[0][0], None), ("production", "promote", cfgs[1][0], cfgs[0][0])]
    assert prom[1][4:] == (D2, "2026-12-04")
    with twin.worker().connect() as c:
        cur = c.connection.cursor()
        op = M.operating_config(cur, "production")
        assert op["operating_mode"] == M.AUTOMATIC_MODE and op["approval_ref"] == D2 and op["config"] == M.canonical_config(M.D2_CONFIG)
        assert M.operating_config(cur, "test_fixture") is None and M.operating_config(cur, None) is None
        assert M.operating_state(cur, "test_fixture")["mode"] == M.REVIEW_MODE       # nothing operates automatically by default
    # a runtime credential can neither promote a configuration nor write a policy or an authorisation
    for sql in ("INSERT INTO match_config_promotion (scope, action, method_id, config_sha256, approval_ref, approved_at, reason) "
                f"VALUES ('production', 'rollback', 'm5.2-identity-matcher/1', '{cfgs[0][0]}', 'x', now(), 'no reason')",
                "UPDATE identity_policy SET withdrawn_at = now()", "DELETE FROM match_validation"):
        with twin.worker().connect() as c, pytest.raises(DBAPIError, match="permission denied"):
            c.execute(text(sql))
    with pytest.raises(ValueError, match="unknown operating mode"):
        M.canonical_config({"operating_mode": "automatic"})


def rows_(db, sql: str, **kw) -> list:
    eng = db.superuser()
    try:
        with eng.connect() as c:
            return [tuple(r) for r in c.execute(text(sql), kw)]
    finally:
        eng.dispose()


# ---- D-1: one qualifying source is sufficient ----------------------------------------------------------------------
def test_d1_single_source_footprints_of_each_category_get_a_permanent_identity_under_the_installed_policies(dprod):
    d = dprod
    # the state D-3 would change: no label, no measured validation — and it is not needed
    assert d.scalar("SELECT count(*) FROM match_label") == 0 == d.scalar("SELECT count(*) FROM match_validation WHERE basis = 'measured_validation'")
    assert d.scalar("SELECT count(*) FROM identity_policy WHERE scope = 'test_fixture'") == 0     # only the migration's rows decide
    assert d.scalar("SELECT evidence_class FROM m4_run") == "real_data"
    rep = d.register()
    det = d.details(rep)
    issued = {}
    for name, source in SINGLE:
        cid = d.candidate(name, source)
        assert det[cid]["outcome"] == "created", det[cid]
        assert det[cid]["policy"].startswith({"google": "owner.d-1.google", "microsoft": "owner.d-1.microsoft",
                                              "project": "owner.d-1.project-held"}[source])
        issued[name] = det[cid]["wsp_id"]
        adm = d.rows("""SELECT v.policy_id, v.actor_kind, v.member_records, v.origin_class::text, v.asset_status, v.candidate_id,
                               v.evidence -> 'policy' ->> 'approval_ref', v.evidence -> 'candidate' ->> 'n_sources'
                          FROM v_identity_admission v WHERE v.wsp_id = :w""", w=issued[name])
        assert adm == [(det[cid]["policy"].split("/")[0], "system", 1, "external_reference", "active", cid, D1, "1")]
    assert len(set(issued.values())) == 3
    # provenance: source, release, native id, the footprint as the source delivered it, the processing lineage
    for name, source in SINGLE:
        got = d.rows("""
            SELECT x.source_id, x.external_id, x.source_version, x.match_method, x.review_state, f.footprint_id,
                   f.geom_source_wkb IS NOT NULL, f.geometry_sha256 = a.geometry_sha256, f.geometry_ops, f.pipeline_version,
                   sf.file_path, pr.layer, pr.origin_class::text, ST_AsBinary(g.geom) = ST_AsBinary(f.geom)
              FROM asset s JOIN asset_xref x USING (asset_uid) JOIN identity_admission a USING (asset_uid)
              JOIN identity_admission_member m USING (asset_uid)
              JOIN m4_source_footprint f ON f.run_no = m.run_no AND f.footprint_id = m.footprint_id
              JOIN source_record r ON r.source_record_key = f.source_record_key JOIN source_file sf ON sf.file_no = r.file_no
              JOIN provenance pr ON pr.provenance_uid = a.geometry_provenance_uid
              JOIN asset_geometry_version g ON g.asset_uid = s.asset_uid AND g.version = 1
             WHERE s.wsp_id = :w""", w=issued[name])
        assert len(got) == 1
        (source_id, srk, release, method, review, footprint_id, has_source_geom, same_sha, ops_, pipeline_version, path, layer,
         origin, same_geom) = got[0]
        assert source_id == SRC[source] and srk.startswith("srk1:") and release not in ("", None)
        assert (method, review) == ("m4_candidate_member", "auto_accepted") and has_source_geom and same_sha and same_geom
        assert layer == f"source_footprints:{source}" and origin == "external_reference" and pipeline_version == "1.3.1"
        assert footprint_id.startswith({"google": "gob:", "microsoft": "msb:", "project": "prj:"}[source])
        # the four identifiers are four different things
        cid = d.candidate(name, source)
        assert len({cid, srk, footprint_id, issued[name]}) == 4 and issued[name].startswith("wsp:building:")
    assert d.rows("SELECT x.source_version FROM asset s JOIN asset_xref x USING (asset_uid) WHERE s.wsp_id = :w",
                  w=issued["P_ONLY"]) == [(PROJECT_RELEASE,)]
    # a building two D-1 sources agree on is ONE identity (D-2), not none and not two
    for name, sources in (("GM", ("google", "microsoft")), ("GP", ("google", "project"))):
        cid = d.candidate(name, "google", sources=sources)
        assert det[cid]["outcome"] == "created" and det[cid]["policy"] == "owner.d-1-d-2.cross-source/1", det[cid]
        refs = d.rows("SELECT x.source_id FROM asset s JOIN asset_xref x USING (asset_uid) WHERE s.wsp_id = :w ORDER BY 1",
                      w=det[cid]["wsp_id"])
        assert [r[0] for r in refs] == sorted(SRC[s] for s in sources)
        assert d.scalar("SELECT d.evidence -> 'policy' ->> 'cross_source_validation_id' FROM identity_decision d "
                        "WHERE d.candidate_id = :c", c=cid) == "owner.d-2.m4-rule-baseline"
    # what D-1 does not name is not admitted: OpenStreetMap-only candidates stay candidates
    osm_only = d.rows("SELECT c.candidate_id FROM m4_candidate c WHERE c.member_sources = ARRAY['osm']")
    assert osm_only and all(det[c]["outcome"] == "not_eligible" for (c,) in osm_only if c in det)
    assert d.scalar("SELECT count(*) FROM asset_xref WHERE source_id = 'footprints.osm'") == 0
    assert rep["identities_created"] == d.scalar("SELECT count(*) FROM asset") == d.scalar("SELECT count(*) FROM wsp_identity_ledger")
    assert integrity(d)["status"] == "PASS"
    # every identity is on the map the API serves by default
    for name, source in SINGLE:
        assert active_in_api(d, source, name) == [issued[name]]


def test_d1_admission_is_idempotent_and_repeated_ingestion_never_issues_a_second_identity(dprod):
    d = dprod
    first = d.register()
    ids = d.rows("SELECT wsp_id, asset_uid::text FROM asset ORDER BY 1")
    again = d.register()                                           # the same run again: nothing is open, nothing is created
    assert again["identities_created"] == 0 and again["outcomes"].get("created") is None
    assert d.rows("SELECT wsp_id, asset_uid::text FROM asset ORDER BY 1") == ids
    # the same admission request again returns the identity that exists
    cid = d.candidate("P_ONLY", "project")
    w = d.db.worker()
    try:
        replay = A.admit(w, processing_run_id=d.rid, candidate_id=cid, policy_id="owner.d-1.project-held", policy_version=1,
                         idempotency_key=R.idempotency_key(d.rid, cid, "owner.d-1.project-held", 1), actor=ACTOR,
                         reason="replay")
        other_key = A.admit(w, processing_run_id=d.rid, candidate_id=cid, policy_id="owner.d-1.project-held", policy_version=1,
                            idempotency_key="another-request-0001", actor=ACTOR, reason="another request, the same candidate")
    finally:
        w.dispose()
    assert (replay.created, replay.outcome) == (False, "idempotent_replay") and replay.wsp_id == d.wsp(cid)
    assert (other_key.created, other_key.outcome, other_key.wsp_id) == (False, "candidate_already_admitted", replay.wsp_id)
    # the SAME buildings arrive again in a second release: Google and Microsoft records have new keys, the
    # project-held document is unchanged
    d.import_run("b")
    second = d.register(d.rid2)
    det = d.details(second)
    p2 = d.candidate("P_ONLY", "project", d.rid2)
    assert det[p2]["outcome"] == "reconciled" and det[p2]["wsp_id"] == d.wsp(cid)        # same records: the identity it already is
    for name, source in (("G_ONLY", "google"), ("M_ONLY", "microsoft")):
        c2 = d.candidate(name, source, d.rid2)
        assert det[c2]["outcome"] == "held_for_review" and det[c2]["assets"][0]["wsp_id"] == d.wsp(d.candidate(name, source))
    # the only identity release 2 created is the one building release 1 did not contain
    new = d.rows("""SELECT c.candidate_id FROM m4_candidate c JOIN m4_run r USING (run_no) JOIN identity_admission a
                      ON a.run_no = c.run_no AND a.candidate_id = c.candidate_id WHERE r.processing_run_id = :r""", r=d.rid2)
    assert len(new) == second["identities_created"] == 1
    assert d.scalar("SELECT count(*) FROM asset") == len(ids) + 1 and first["identities_created"] == len(ids)
    assert integrity(d)["status"] == "PASS"


@pytest.mark.parametrize("source,name", [("project", "P_ONLY"), ("google", "G_ONLY"), ("microsoft", "M_ONLY")])
def test_d1_25_concurrent_admissions_of_one_footprint_create_exactly_one_identity(dprod, source, name):
    d = dprod
    cid = d.candidate(name, source)
    policy = {"google": "owner.d-1.google", "microsoft": "owner.d-1.microsoft", "project": "owner.d-1.project-held"}[source]
    n = 25
    engines = [d.db.worker() for _ in range(n)]
    gate = threading.Barrier(n)
    results, errors = [None] * n, [None] * n

    def attempt(i):
        try:
            gate.wait(timeout=30)
            results[i] = A.admit(engines[i], processing_run_id=d.rid, candidate_id=cid, policy_id=policy, policy_version=1,
                                 idempotency_key=f"d1-concurrent-{i:04d}", actor=f"worker-{i}", reason="D-1 concurrency test")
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
    assert len({r.wsp_id for r in results}) == 1 and sum(r.created for r in results) == 1
    assert {r.outcome for r in results if not r.created} == {"candidate_already_admitted"}
    assert d.rows("SELECT count(*), count(DISTINCT wsp_id) FROM asset") == [(1, 1)]
    assert d.scalar("SELECT count(*) FROM wsp_identity_ledger") == 1 == d.scalar("SELECT count(*) FROM identity_admission")
    assert d.scalar("SELECT count(*) FROM asset_xref") == 1


def test_d1_policies_are_bound_to_their_source_and_to_real_evidence(dprod, dfix):
    cid = dprod.candidate("G_ONLY", "google")
    w = dprod.db.worker()
    try:
        with pytest.raises(A.AdmissionRefused, match="member from a source outside policy"):     # one provider's policy, another's record
            A.admit(w, processing_run_id=dprod.rid, candidate_id=cid, policy_id="owner.d-1.microsoft", policy_version=1,
                    idempotency_key="wrong-source-0001", actor=ACTOR, reason="x")
        osm = dprod.rows("SELECT candidate_id FROM m4_candidate WHERE member_sources = ARRAY['osm'] AND candidate_status = 'single_source' "
                         "ORDER BY 1 LIMIT 1")[0][0]
        for pid in ("owner.d-1.google", "owner.d-1.microsoft", "owner.d-1.project-held"):
            with pytest.raises(A.AdmissionRefused, match="member from a source outside policy"):
                A.admit(w, processing_run_id=dprod.rid, candidate_id=osm, policy_id=pid, policy_version=1,
                        idempotency_key=f"osm-{pid}", actor=ACTOR, reason="x")
    finally:
        w.dispose()
    assert dprod.scalar("SELECT count(*) FROM asset") == 0
    # the production policies never admit a fixture (or a sample): a test database needs its own, labelled copies
    w = dfix.db.worker()
    try:
        with pytest.raises(A.AdmissionRefused, match="a production policy cannot admit candidates of a artificial_test_fixture run"):
            A.admit(w, processing_run_id=dfix.rid, candidate_id=dfix.candidate("G_ONLY", "google"), policy_id="owner.d-1.google",
                    policy_version=1, idempotency_key="fixture-under-production-0001", actor=ACTOR, reason="x")
    finally:
        w.dispose()
    assert dfix.scalar("SELECT count(*) FROM asset") == 0


# ---- D-1 §5.1: an incorrect footprint leaves active use; nothing is erased; the identifier is never used again --------
def test_an_incorrect_footprint_is_withdrawn_from_every_active_surface_and_its_history_stays(dprod):
    d = dprod
    d.register()
    wrong_c, repl_c = d.candidate("WRONG", "google"), d.candidate("P_REPL", "project")
    wrong, repl = d.wsp(wrong_c), d.wsp(repl_c)
    assert wrong and repl and active_in_api(d, "google", "WRONG") == [wrong]
    before = {t: d.scalar(f"SELECT count(*) FROM {t}") for t in ("asset", "wsp_identity_ledger", "identity_admission", "identity_decision",
                                                                 "asset_geometry_version", "asset_xref", "source_record",
                                                                 "m4_source_footprint", "m4_candidate")}
    w = d.db.worker()
    try:
        with pytest.raises(ValueError, match="actor and a reason"):
            L.withdraw_incorrect_footprint(w, wrong, actor=" ", reason="x")
        with pytest.raises(ValueError, match="kind is one of"):
            L.withdraw_incorrect_footprint(w, wrong, actor="agent:42", reason="x", kind="deleted")
        out = L.withdraw_incorrect_footprint(w, wrong, actor="agent:weespas-user-0042", kind="not_a_building",
                                             reason="the outline is a parking shade, not a building; the building is next to it",
                                             replacement_wsp_id=repl, evidence_ref="site visit 2026-12-04 (ARTIFICIAL)")
    finally:
        w.dispose()
    assert out["status"] == "retired" and len(out["lineage_event_uids"]) == 2
    # gone from active operational use: the map / selection (API default), point resolution of references, the matcher
    assert active_in_api(d, "google", "WRONG") == []
    x, y, bw, bh = BOXES["google"]["WRONG"]
    lon, lat = F.rect(MB, x + bw / 2, y + bh / 2, 0, 0)[0]
    raw = d.db.worker().raw_connection()
    try:
        cur = raw.cursor()
        assert XR._target(cur, wsp_id=None, lon=lon, lat=lat)["status"] == "unresolved"
        assert XR._target(cur, wsp_id=wrong, lon=None, lat=None)["status"] == "invalid"
        assert XR._target(cur, wsp_id=repl, lon=None, lat=None)["wsp_id"] == repl
    finally:
        raw.rollback()
        raw.close()
    d.match()
    assert d.scalar("SELECT count(*) FROM match_proposal p JOIN asset s ON s.asset_uid IN (p.a_asset_uid, p.b_asset_uid) "
                    "WHERE s.wsp_id = :w", w=wrong) == 0
    # … and still on record, complete: identity, ledger, admission, decision with its evidence, geometry, source reference
    after = {t: d.scalar(f"SELECT count(*) FROM {t}") for t in before}
    assert after == before
    assert d.rows("SELECT status, valid_to IS NOT NULL FROM asset WHERE wsp_id = :w", w=wrong) == [("retired", True)]
    assert d.scalar("SELECT count(*) FROM wsp_identity_ledger WHERE wsp_id = :w", w=wrong) == 1
    assert d.scalar("SELECT count(*) FROM asset_geometry_version v JOIN asset s USING (asset_uid) WHERE s.wsp_id = :w "
                    "AND v.superseded_at IS NULL", w=wrong) == 1
    assert d.scalar("SELECT count(*) FROM asset_xref x JOIN asset s USING (asset_uid) WHERE s.wsp_id = :w AND x.valid_to IS NULL",
                    w=wrong) == 1
    assert d.scalar("SELECT v.evidence -> 'candidate' ->> 'candidate_id' FROM v_identity_admission v WHERE v.wsp_id = :w", w=wrong) == wrong_c
    with d.db.api().connect() as c:                       # the historical lookup still answers, and leads to the replacement
        hist, state = L.history(c, wrong), L.identity_state(c, wrong)
    assert [(e["event_type"], e["to"]) for e in hist] == [("retirement", []), ("replaced_by", [repl])]
    import json as _json
    ev = _json.loads(hist[0]["evidence_ref"])
    assert ev["actor"] == "agent:weespas-user-0042" and "parking shade" in ev["reason"] and hist[0]["recorded_at"] is not None
    assert _json.loads(ev["evidence_ref"])["kind"] == "not_a_building" and _json.loads(ev["evidence_ref"])["replacement_wsp_id"] == repl
    assert state["status"] == "retired" and state["current"] == [repl] and state["issued_at"] is not None
    raw = d.db.api().raw_connection()
    try:
        any_status = Q.assets_in_bbox(raw.cursor(), (lon - 1e-4, lat - 1e-4, lon + 1e-4, lat + 1e-4), status=None, cursor=None, limit=50)
    finally:
        raw.close()
    assert [(f["wsp_id"], f["status"]) for f in any_status["features"]] == [(wrong, "retired")]      # asked for explicitly: still there
    # the identifier is never issued again — not by the service, not by plain SQL, not even by a superuser
    for eng in (d.db.worker(), d.db.superuser()):
        with eng.connect() as c, pytest.raises(DBAPIError, match="asset_wsp_id_key|wsp_identity_ledger_pkey"):
            c.execute(text("INSERT INTO asset (wsp_id, kind, origin_class) VALUES (:w, 'building', 'simulated')"), {"w": wrong})
        eng.dispose()
    # the candidate does not get a second identity: it IS the withdrawn one
    w = d.db.worker()
    try:
        again = A.admit(w, processing_run_id=d.rid, candidate_id=wrong_c, policy_id="owner.d-1.google", policy_version=1,
                        idempotency_key="after-withdrawal-0001", actor=ACTOR, reason="x")
        assert (again.created, again.wsp_id) == (False, wrong)
        # nothing is physically erased, whoever asks
        for sql in ("DELETE FROM asset WHERE wsp_id = :w", "DELETE FROM wsp_identity_ledger WHERE wsp_id = :w",
                    "DELETE FROM asset_lineage", "UPDATE asset SET wsp_id = 'wsp:building:01ARZ3NDEKTSV4RRFFQ69G5FAV' WHERE wsp_id = :w",
                    "DELETE FROM identity_admission", "DELETE FROM asset_geometry_version"):
            with w.connect() as c, pytest.raises(DBAPIError):
                c.execute(text(sql), {"w": wrong})
        # a withdrawal that was itself a mistake is undone with the SAME identifier
        L.reinstate(w, wrong, actor="agent:weespas-user-0042", reason="the withdrawal was the mistake")
    finally:
        w.dispose()
    assert active_in_api(d, "google", "WRONG") == [wrong]
    assert d.scalar("SELECT count(DISTINCT wsp_id) FROM asset") == before["asset"] and integrity(d)["status"] == "PASS"


def test_a_wrong_outline_is_corrected_in_place_and_the_earlier_geometry_is_kept(dprod):
    d = dprod
    d.register()
    wsp = d.wsp(d.candidate("P_ONLY", "project"))
    prov = d.scalar("SELECT a.geometry_provenance_uid::text FROM identity_admission a JOIN asset s USING (asset_uid) WHERE s.wsp_id = :w", w=wsp)
    v1 = d.scalar("SELECT ST_AsText(v.geom) FROM asset_geometry_version v JOIN asset s USING (asset_uid) WHERE s.wsp_id = :w", w=wsp)
    corrected = "SRID=4326;" + F.wkt(F.rect(MB, 600, 200, 12, 10))
    w = d.db.worker()
    try:
        out = L.refine_geometry(w, wsp, geometry=corrected, provenance_uid=prov, actor="agent:weespas-user-0042",
                                reason="the outline missed the east wing")
    finally:
        w.dispose()
    assert out["geometry_version"] == 2 and out["wsp_id"] == wsp
    got = d.rows("""SELECT v.version, v.superseded_at IS NULL, ST_AsText(v.geom) FROM asset_geometry_version v JOIN asset s USING (asset_uid)
                     WHERE s.wsp_id = :w ORDER BY 1""", w=wsp)
    assert [(g[0], g[1]) for g in got] == [(1, False), (2, True)] and got[0][2] == v1 and got[1][2] != v1
    assert d.rows("SELECT status FROM asset WHERE wsp_id = :w", w=wsp) == [("active",)]
    with d.db.api().connect() as c:
        (event,) = L.history(c, wsp)
    assert (event["event_type"], event["change_class"], event["from"], event["to"]) == ("geometry_refined", "representation_change",
                                                                                         [wsp], [wsp])
    assert active_in_api(d, "project", "P_ONLY") == [wsp] and integrity(d)["status"] == "PASS"


# ---- D-2: automatic matching, end to end ---------------------------------------------------------------------------
def _second_release(d) -> dict:
    """Run A registered; run B (the same buildings, new provider records) imported, registered and matched."""
    reg1 = d.register()
    d.import_run("b")
    reg2 = d.register(d.rid2)
    run = d.match(d.rid2)
    return {"reg1": reg1, "reg2": reg2, "match": run}


def test_d2_matching_runs_end_to_end_and_persists_scores_evidence_and_versions(dprod):
    d = dprod
    s = _second_release(d)
    run = s["match"]
    # the matcher ran with the OPERATING configuration of production evidence, and says so
    assert run["method_id"] == "m5.2-identity-matcher/1" and run["config_sha256"] == M.config_sha256(M.canonical_config(M.D2_CONFIG))
    assert run["operating_mode"] == M.AUTOMATIC_MODE and run["evidence_scope"] == "production"
    assert run["configuration"] == {"is_the_operating_configuration": True, "config_version": 2, "approval_ref": D2,
                                    "automatic_outcomes": True}
    assert run["candidate_asset"]["proposals_stored"] >= 4 and run["score_kind"] == "rule_baseline_uncalibrated"
    stored = d.rows("SELECT method_id, config_sha256, config ->> 'operating_mode', completed_at IS NOT NULL, summary IS NOT NULL "
                    "FROM match_run WHERE match_run_uid = :u", u=run["match_run_uid"])
    assert stored == [("m5.2-identity-matcher/1", run["config_sha256"], M.AUTOMATIC_MODE, True, True)]
    # one proposal, inspected: discovery, geometry / overlap / location evidence, score, source pair with versions
    g2 = d.candidate("G_ONLY", "google", d.rid2)
    p = proposal(d, g2)
    assert p["b_wsp_id"] == d.wsp(d.candidate("G_ONLY", "google")) and p["match_run_uid"] == run["match_run_uid"]
    assert (p["proposal_kind"], p["rule"], p["band"], p["relationship"], p["proposed_relation"]) == (
        "candidate_asset", "R1_iou_and_centroid", "auto_match_band", "one_to_one", "match")
    assert p["score"] == 0.9 and p["score_kind"] == "rule_baseline_uncalibrated" and p["authority"] == "non_authoritative_proposal"
    f = p["features"]
    assert f["metric_crs"] == "EPSG:32737" and f["iou"] == pytest.approx(1.0) and f["centroid_distance_m"] == pytest.approx(0, abs=1e-6)
    assert {"overlap_of_smaller", "hausdorff_m", "area_ratio", "intersection_m2", "geometry_conflict"} <= set(f)
    (a_rec,), (b_rec,) = p["a_source_records"], p["b_source_records"]
    assert a_rec["source_id"] == b_rec["source_id"] == SRC["google"] and a_rec["source_record_key"] != b_rec["source_record_key"]
    assert a_rec["source_release"] and b_rec["source_release"] and len(a_rec["geometry_sha256"]) == 64 == len(p["a_geometry_sha256"])
    assert p["b_geometry_version"] == 1 and len(p["evidence_fingerprint"]) == 64
    assert (p["method_id"], p["config_sha256"]) == (run["method_id"], run["config_sha256"])
    assert (p["classification"], p["uncertainty"], p["state"]) == ("likely_same", [], "open")
    # the three classes of D-2, from the stored rule and bands
    classes = dict(d.rows("SELECT classification, count(*) FROM v_match_proposal_classification GROUP BY 1"))
    assert classes.get("likely_same", 0) >= 4 and classes.get("ambiguous_conflicting", 0) >= 1
    amb = d.rows("""SELECT p.review_required, cardinality(c.uncertainty) FROM v_match_proposal_classification c
                      JOIN match_proposal p USING (proposal_uid) WHERE c.classification = 'ambiguous_conflicting'""")
    assert amb and all(flagged and reasons >= 1 for flagged, reasons in amb)      # each says what makes it uncertain
    # reproducible: the same evidence and configuration again store nothing
    again = d.match(d.rid2)
    assert again["candidate_asset"]["proposals_stored"] == 0 and again["candidate_asset"]["already_on_record"] == run["candidate_asset"]["overlapping_pairs_evaluated"]
    # inspectable: the ranked list puts what is likely the same first and says what makes the rest uncertain
    with d.db.api().connect() as c:
        ranked = M.ranked(c, d.rid2, limit=500)
    order = [r["classification"] for r in ranked]
    assert order == sorted(order, key=["likely_same", "ambiguous_conflicting", "different"].index)
    assert all(r["score_kind"] == "rule_baseline_uncalibrated" and r["config_sha256"] and r["method_id"] for r in ranked)
    # a proposal is not a decision: no identity, reference or status changed by matching
    assert d.scalar("SELECT count(*) FROM identity_resolution WHERE resolution_kind <> 'source_record_identity'") == 0


def test_d2_unambiguous_matches_are_applied_automatically_and_everything_else_stays_in_review(dprod):
    d = dprod
    s = _second_release(d)
    assets_before = d.rows("SELECT wsp_id, status FROM asset ORDER BY 1")
    geoms_before = d.rows("SELECT asset_uid::text, version, encode(sha256(ST_AsEWKB(geom)), 'hex') FROM asset_geometry_version ORDER BY 1, 2")
    xrefs_before = d.rows("SELECT asset_uid::text, source_id, external_id, valid_to FROM asset_xref ORDER BY 1, 2, 3")
    out = d.auto_match(d.rid2)
    assert out["status"] == "applied" and out["operating_mode"] == M.AUTOMATIC_MODE and out["approval_ref"] == D2
    assert out["authorisation"] == {"validation_id": "owner.d-2.identity-matcher", "approval_ref": D2, "basis": "owner_authorisation"}
    matched = {m["candidate_id"]: m for m in out["matched"]}
    expect = {d.candidate("G_ONLY", "google", d.rid2): d.wsp(d.candidate("G_ONLY", "google")),
              d.candidate("M_ONLY", "microsoft", d.rid2): d.wsp(d.candidate("M_ONLY", "microsoft")),
              d.candidate("GM", "google", d.rid2, sources=("google", "microsoft")): d.wsp(d.candidate("GM", "google", sources=("google", "microsoft"))),
              d.candidate("GP", "google", d.rid2, sources=("google", "project")): d.wsp(d.candidate("GP", "google", sources=("google", "project")))}
    for cid, wsp in expect.items():
        assert cid in matched and matched[cid]["wsp_id"] == wsp == d.wsp(cid, d.rid2), cid       # new evidence, the established identity
    assert out["refused"] == []
    # no identity was created, ended, merged or overwritten; no geometry changed; no earlier reference was touched
    assert d.rows("SELECT wsp_id, status FROM asset ORDER BY 1") == assets_before
    assert d.rows("SELECT asset_uid::text, version, encode(sha256(ST_AsEWKB(geom)), 'hex') FROM asset_geometry_version ORDER BY 1, 2") == geoms_before
    now = d.rows("SELECT asset_uid::text, source_id, external_id, valid_to FROM asset_xref ORDER BY 1, 2, 3")
    assert set(xrefs_before) <= set(now) and len(now) > len(xrefs_before)
    # what an automatic match leaves on record
    g2 = d.candidate("G_ONLY", "google", d.rid2)
    res = d.rows("""SELECT r.resolution_kind, r.actor, r.actor_kind, r.proposal_uid::text, r.match_validation_id, r.basis
                      FROM identity_resolution r WHERE r.candidate_id = :c""", c=g2)
    kind, actor, actor_kind, proposal_uid, validation_id, basis = res[0]
    assert (kind, actor, actor_kind, validation_id) == ("automatic_match", ACTOR, "system", "owner.d-2.identity-matcher")
    assert basis["config_sha256"] == s["match"]["config_sha256"] and basis["config_version"] == 2 and basis["score"] == 0.9
    assert basis["method_id"] == "m5.2-identity-matcher/1" and basis["match_run_uid"] == s["match"]["match_run_uid"]
    assert proposal_uid == matched[g2]["proposal_uid"] and proposal(d, g2)["state"] == "closed_candidate_settled"
    added = d.rows("""SELECT x.source_id, x.source_version, x.match_method, x.match_confidence, x.review_state
                        FROM asset_xref x JOIN identity_resolution_member m ON m.source_record_key = x.external_id
                       WHERE m.candidate_id = :c AND x.valid_to IS NULL""", c=g2)
    assert added == [(SRC["google"], added[0][1], "automatic_match:" + proposal_uid, 0.9, "auto_accepted")] and added[0][1]
    with d.db.api().connect() as c:
        hist = L.history(c, expect[g2])
    assert [e["event_type"] for e in hist] == ["source_reference_added"] and ACTOR in hist[0]["evidence_ref"]
    # GP: the project-held record was already this building's; only the new Google record was added
    gp2 = d.candidate("GP", "google", d.rid2, sources=("google", "project"))
    assert sorted(r[0] for r in d.rows("SELECT reference_state FROM identity_resolution_member WHERE candidate_id = :c", c=gp2)) == [
        "already_referenced", "reference_added"]
    # ambiguous and conflicting cases were NOT decided: they are open, flagged, and reviewable
    open_amb = d.rows("""SELECT c.proposal_uid::text, c.candidate_id FROM v_match_proposal_classification c
                           JOIN v_match_proposal_state v USING (proposal_uid)
                          WHERE c.classification = 'ambiguous_conflicting' AND v.state = 'open' AND c.proposal_kind = 'candidate_asset'""")
    assert open_amb and all(d.wsp(c, d.rid2) is None for _, c in open_amb)
    raw = d.db.api().raw_connection()
    try:
        queue = Q.proposals(raw.cursor(), state="open", band=None, kind=None, county=None, review_required=True, wsp_id=None,
                            cursor=None, limit=200)
    finally:
        raw.close()
    queued = {i["proposal_uid"] for i in queue["items"]}
    assert {u for u, _ in open_amb} <= queued and not ({m["proposal_uid"] for m in out["matched"]} & queued)
    # a second pass finds nothing left to do; the rate counts what no person had to look at separately
    assert d.auto_match(d.rid2)["applied"] == 0
    with d.db.api().connect() as c:
        rate = M.review_queue_rate(c, d.rid2)
    assert rate["operating_mode"] == M.AUTOMATIC_MODE and rate["total"]["matched_automatically"] == len(out["matched"])
    assert rate["total"]["requiring_review"] >= 1 and "NOT VERIFIED" in rate["status"]
    assert integrity(d)["status"] == "PASS"


def test_d2_two_existing_identities_are_never_merged_automatically(dprod):
    d = dprod
    # two identities for one building: admit G and P of the AMB pair separately (the registration would hold the second)
    w = d.db.worker()
    try:
        g = A.admit(w, processing_run_id=d.rid, candidate_id=d.candidate("AMB", "google"), policy_id="owner.d-1.google", policy_version=1,
                    idempotency_key="amb-google-0001", actor=ACTOR, reason="scenario")
        p = A.admit(w, processing_run_id=d.rid, candidate_id=d.candidate("AMB", "project"), policy_id="owner.d-1.project-held",
                    policy_version=1, idempotency_key="amb-project-0001", actor=ACTOR, reason="scenario")
    finally:
        w.dispose()
    run = d.match()
    assert run["asset_asset"]["proposals_stored"] == 1
    out = d.auto_match()
    assert out["status"] == "applied" and out["applied"] == 0
    assert d.rows("SELECT wsp_id, status FROM asset ORDER BY 1") == sorted([(g.wsp_id, "active"), (p.wsp_id, "active")])
    pr = d.rows("""SELECT c.proposal_uid::text, c.classification, c.automatic_outcome_possible, v.state, p.evidence_fingerprint,
                          p.review_required
                     FROM v_match_proposal_classification c JOIN v_match_proposal_state v USING (proposal_uid)
                     JOIN match_proposal p USING (proposal_uid) WHERE c.proposal_kind = 'asset_asset'""")
    assert [(r[1], r[2], r[3], r[5]) for r in pr] == [("ambiguous_conflicting", False, "open", True)]
    # the existing adjudication decides it — and records an administrative correction, never a silent merge
    res = decide(d, {"proposal_uid": pr[0][0], "evidence_fingerprint": pr[0][4]}, "merge", "amb-duplicate-0001",
                 "one building, two records", merge_kind="duplicate_correction")
    assert res["status"] == "applied"
    states = dict(d.rows("SELECT wsp_id, status FROM asset"))
    assert sorted(states.values()) == ["active", "retired"] and set(states) == {g.wsp_id, p.wsp_id}       # both identifiers stay on record
    assert d.rows("SELECT event_type, change_class FROM asset_lineage") == [("duplicate_correction", "administrative_correction")]
    assert integrity(d)["status"] == "PASS"


def test_d2_the_database_refuses_an_automatic_match_that_does_not_rest_on_the_operating_configuration(dfix):
    """The rules are the database's: whatever a caller does, an automatic match needs the promoted configuration in
    the automatic mode, a recorded authorisation, and an unambiguous, current proposal."""
    d = dfix
    assert d.policies() == [("test.owner.d-1-d-2.cross-source", 1), ("test.owner.d-1.google", 1), ("test.owner.d-1.microsoft", 1),
                            ("test.owner.d-1.project-held", 1)]
    d.register()
    d.import_run("b")
    d.register(d.rid2)
    # a CANDIDATE configuration (here: the review-only one, which is not what operates) decides nothing
    review_only = d.match(d.rid2, config=M.DEFAULT_CONFIG)
    assert review_only["configuration"]["is_the_operating_configuration"] is False and review_only["configuration"]["automatic_outcomes"] is False
    assert d.auto_match(d.rid2)["applied"] == 0                         # no proposal of the OPERATING configuration exists yet
    g2 = d.candidate("G_ONLY", "google", d.rid2)
    p = proposal(d, g2)
    asset_uid = d.scalar("SELECT asset_uid::text FROM asset WHERE wsp_id = :w", w=p["b_wsp_id"])
    run_no = d.scalar("SELECT run_no FROM m4_run WHERE processing_run_id = :r", r=d.rid2)

    def force(proposal_uid, validation="test.owner.d-2.identity-matcher", actor_kind="system", candidate=g2, asset=asset_uid):
        with d.db.worker().begin() as c:
            c.execute(text("""INSERT INTO identity_resolution (run_no, candidate_id, asset_uid, resolution_kind, proposal_uid,
                                                               match_validation_id, basis, actor, actor_kind)
                              VALUES (:r, :c, :a, 'automatic_match', :p, :v, '{}', 'forged', :k)"""),
                      {"r": run_no, "c": candidate, "a": asset, "p": proposal_uid, "v": validation, "k": actor_kind})
    with pytest.raises(DBAPIError, match="was not computed with the operating configuration"):
        force(p["proposal_uid"])
    d.match(d.rid2)                                                    # now with the operating configuration
    p = proposal(d, g2)
    with pytest.raises(DBAPIError, match="no authorisation of automatic matching"):
        force(p["proposal_uid"], validation="test.owner.d-2.m4-rule-baseline")          # an authorisation of another matcher
    with pytest.raises(DBAPIError, match="identity_resolution_check|system decision"):
        force(p["proposal_uid"], actor_kind="reviewer")
    amb = d.rows("""SELECT c.proposal_uid::text, c.candidate_id, c.b_asset_uid::text FROM v_match_proposal_classification c
                     WHERE c.classification = 'ambiguous_conflicting' AND c.proposal_kind = 'candidate_asset' AND c.run_no = :r
                       AND c.config_sha256 = :s LIMIT 1""", r=run_no, s=p["config_sha256"])[0]
    with pytest.raises(DBAPIError, match="is not an unambiguous match"):
        force(amb[0], candidate=amb[1], asset=amb[2])
    with pytest.raises(DBAPIError, match="rests on a proposal about this candidate and this asset"):
        force(amb[0])
    with pytest.raises(DBAPIError, match="has no source_reference_added lineage event|member records referenced"):
        force(p["proposal_uid"])                                       # the row alone, without what it must record, cannot commit
    # a reviewer who decided first is not overruled
    res = decide(d, p, "different", "reviewer-first-0001", "two different houses")
    assert res["status"] == "applied"

    def promotion(action, sha):
        eng = d.db.migration_engine()
        with eng.begin() as c:
            c.execute(text("""INSERT INTO match_config_promotion (scope, action, method_id, config_sha256, approval_ref, approved_at, reason)
                              VALUES ('test_fixture', :a, 'm5.2-identity-matcher/1', :s, 'TEST FIXTURE', now(), 'operating mode changed by the test')"""),
                      {"a": action, "s": sha})
        eng.dispose()
    # without a promoted configuration in the automatic mode nothing is applied at all (rollback to review-only)
    promotion("rollback", M.config_sha256(M.canonical_config()))
    m2 = d.candidate("M_ONLY", "microsoft", d.rid2)
    stopped = d.auto_match(d.rid2)
    assert stopped["status"] == "not_applied" and stopped["operating_mode"] == M.REVIEW_MODE and d.wsp(m2, d.rid2) is None
    with pytest.raises(DBAPIError, match="automatic matching is not the operating mode"):
        force(proposal(d, m2)["proposal_uid"], candidate=m2,
              asset=d.scalar("SELECT asset_uid::text FROM asset WHERE wsp_id = :w", w=proposal(d, m2)["b_wsp_id"]))
    assert d.scalar("SELECT count(*) FROM identity_resolution WHERE resolution_kind = 'automatic_match'") == 0
    # … and with it again, the unambiguous ones are applied — except the pair the reviewer decided
    promotion("promote", M.config_sha256(M.canonical_config(M.D2_CONFIG)))
    out = d.auto_match(d.rid2)
    assert out["status"] == "applied" and m2 in {m["candidate_id"] for m in out["matched"]} and d.wsp(m2, d.rid2)
    assert g2 not in {m["candidate_id"] for m in out["matched"]} and d.wsp(g2, d.rid2) is None
    assert d.scalar("SELECT count(*) FROM identity_resolution WHERE resolution_kind = 'automatic_match'") == out["applied"] >= 1
    assert integrity(d)["status"] == "PASS"


def test_d2_a_wrong_automatic_match_is_reversed_without_erasing_anything_and_the_candidate_gets_its_own_identity(dprod):
    d = dprod
    _second_release(d)
    out = d.auto_match(d.rid2)
    g2 = d.candidate("G_ONLY", "google", d.rid2)
    wsp = d.wsp(g2, d.rid2)
    assert wsp and g2 in {m["candidate_id"] for m in out["matched"]}
    n_assets = d.scalar("SELECT count(*) FROM asset")
    w = d.db.worker()
    try:
        with pytest.raises(ValueError, match="actor and a reason"):
            R.reverse_resolution(w, d.rid2, g2, actor="agent:42", reason=" ")
        rev = R.reverse_resolution(w, d.rid2, g2, actor="agent:weespas-user-0042",
                                   reason="release 2 shows the neighbour's new house, not this building")
        again = R.reverse_resolution(w, d.rid2, g2, actor="agent:weespas-user-0042", reason="the same again")
    finally:
        w.dispose()
    assert rev["outcome"] == "reversed" and rev["wsp_id"] == wsp and len(rev["references_closed"]) == 1 and again["outcome"] == "already_reversed"
    # everything that happened is still on record: the resolution, its proposal and score, the closed reference, both events
    assert d.scalar("SELECT count(*) FROM identity_resolution WHERE candidate_id = :c AND resolution_kind = 'automatic_match'", c=g2) == 1
    assert d.rows("SELECT actor, actor_kind, reason, cardinality(lineage_event_uids) FROM identity_resolution_reversal WHERE candidate_id = :c",
                  c=g2) == [("agent:weespas-user-0042", "reviewer", "release 2 shows the neighbour's new house, not this building", 1)]
    assert d.rows("""SELECT x.valid_to IS NOT NULL, x.match_method LIKE 'automatic_match:%' FROM asset_xref x
                       JOIN identity_resolution_member m ON m.source_record_key = x.external_id WHERE m.candidate_id = :c""", c=g2) == [(True, True)]
    with d.db.api().connect() as c:
        assert [e["event_type"] for e in L.history(c, wsp)] == ["source_reference_added", "source_reference_removed"]
    # the building's identity, geometry and its own reference are untouched
    assert d.rows("SELECT status FROM asset WHERE wsp_id = :w", w=wsp) == [("active",)]
    assert d.scalar("SELECT count(*) FROM asset_xref x JOIN asset s USING (asset_uid) WHERE s.wsp_id = :w AND x.valid_to IS NULL", w=wsp) == 1
    # the candidate is open again: not resolved, its proposal back in review, not matched automatically a second time
    assert d.wsp(g2, d.rid2) is None and proposal(d, g2)["state"] == "open"
    assert d.auto_match(d.rid2)["applied"] == 0 and d.wsp(g2, d.rid2) is None
    held = d.details(d.register(d.rid2))[g2]
    assert held["outcome"] == "held_for_review"                       # still no second identity without a decision
    res = decide(d, proposal(d, g2), "different", "after-reversal-0001", "a different house")
    assert res["status"] == "applied"
    made = d.details(d.register(d.rid2))[g2]
    assert made["outcome"] == "created" and made["wsp_id"] != wsp and made["policy"] == "owner.d-1.google/1"
    assert d.scalar("SELECT count(*) FROM asset") == n_assets + 1 and d.wsp(g2, d.rid2) == made["wsp_id"]
    assert integrity(d)["status"] == "PASS"


def test_d2_ambiguous_cases_are_decided_by_the_existing_adjudication_and_no_3d_identity_is_exported_for_them(dprod):
    d = dprod
    rep = d.register()
    det = d.details(rep)
    amb_g, amb_p = d.candidate("AMB", "google"), d.candidate("AMB", "project")
    outcomes = sorted((det[amb_g]["outcome"], det[amb_p]["outcome"]))
    assert outcomes == ["created", "held_for_review"]                 # ONE identity for the pair, and a review — never two
    held = amb_g if det[amb_g]["outcome"] == "held_for_review" else amb_p
    d.match()
    p = proposal(d, held)
    assert (p["band"], p["classification"], p["state"], p["review_required"]) == ("review_band", "ambiguous_conflicting", "open", True)
    assert "review_band" in p["uncertainty"] and d.auto_match()["applied"] == 0 and d.wsp(held) is None
    res = decide(d, p, "same", "amb-same-0001", "one building drawn twice")
    assert res["status"] == "applied" and d.wsp(held) == p["b_wsp_id"]
    kinds = dict(d.rows("SELECT candidate_id, resolution_kind FROM identity_resolution"))
    assert kinds[held] == "adjudicated_same"
    # one outline over two structures: nothing automatic; the split / merge paths of the adjudication are what decides
    o2m = [proposal(d, c) for (c,) in d.rows(
        "SELECT DISTINCT candidate_id FROM match_proposal WHERE relationship <> 'one_to_one' AND candidate_id IS NOT NULL")]
    assert all(o["classification"] != "likely_same" and o["state"] == "open" for o in o2m)
    with d.db.api().connect() as c:
        doc, stats = T3.export_from_registry(c, d.rid, "registry", "test")
    exported = dict(doc["entries"])
    assert exported[d.candidate("G_ONLY", "google")] == d.wsp(d.candidate("G_ONLY", "google"))
    assert held not in exported and stats["wsp_ids_with_several_candidates"] >= 1      # which outline is canonical is not guessed
    assert integrity(d)["status"] == "PASS"


def test_the_pipeline_keeps_project_held_footprints_as_their_own_source_and_is_unchanged_without_them(d_runs):
    man = d_runs["manifest_a"]
    assert man["pipeline_version"] == "1.3.1" and set(man["sources"]) == {"google", "microsoft", "osm", "project"}
    prj = man["sources"]["project"]
    assert (prj["source_id"], prj["source_release"], prj["licence_id"]) == ("footprints.project_held", PROJECT_RELEASE, "licence:project_held")
    files = [o["path"] for o in man["outputs"] if o.get("source_key") == "project"]
    assert files and all("project" in f for f in files)                # its footprints are exported as their own datasets
    assert d_runs["manifest_a"]["processing_run_id"] != d_runs["manifest_b"]["processing_run_id"]


def test_dates_are_the_owners(twin):
    """The decision date is 4 December 2026 everywhere it is recorded, and nothing claims an approval for D-3."""
    refs = [r[0] for r in rows_(twin, "SELECT approval_ref FROM identity_policy UNION ALL SELECT approval_ref FROM match_validation")]
    assert refs and all("APPROVED, 4 December 2026" in r and "Project Owner" in r for r in refs)
    assert not any("D-3" in r for r in refs)
    assert dt.date(2026, 12, 4) == rows_(twin, "SELECT DISTINCT approved_at::date FROM identity_policy")[0][0]
