"""M7 — the initial Weespas professional CSV data contribution, end to end: the twin API, the two database
credentials, the worker and the registry (twin/contributions, twin/api/contributions.py, twin 0016).

EVERYTHING HERE IS SYNTHETIC (tests/contribution_support.py, tests/fixtures/contributions/README.md): a disposable
database, a synthetic M4 run, invented observations and a TEST authorization context. A measurement that a test
computes from a synthetic label set shows that the evaluation function can CONSUME an accepted contribution — it is
not matching accuracy, and D-3 (the real-world evaluation) is not run here.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.ops.db import privileges as P
from PE.twin.api.app import create_app
from PE.twin.contributions import contract as C
from PE.twin.contributions import service as S
from PE.twin.db import ConfigurationError
from PE.twin.identity import evaluation as E
from PE.twin.identity import measure

from .api_support import SCOPE, FakeAuthority, keys, mint  # noqa: F401
from .contribution_support import (ADMIN, ENGINEER, STAFF, SURVEYOR, USER, ContributionApi, capi, capi_no_worker,  # noqa: F401
                                   contributor_engine, encode_declaration, fixture, label_csv, label_declaration, labels_from,
                                   observation_declaration, pairs, sha)
from .operations_support import ops, reviewer_engine, ws1_runs, ws1_template  # noqa: F401

AUDIT = "twin.api.audit"


def events(caplog) -> list[dict]:
    return [json.loads(r.getMessage()) for r in caplog.records if r.name == AUDIT]


def reasons_of(resp) -> set:
    return {(r["row"], r["column"], r["code"]) for r in resp.json()["error"]["details"]["submission"]["reasons"]}


# ---- who may contribute ------------------------------------------------------------------------------------------------
def test_only_an_explicitly_granted_account_contributes_and_a_platform_role_is_not_a_grant(capi, caplog):
    caplog.set_level(logging.INFO, logger=AUDIT)
    content, decl = labels_from(pairs(capi.ops)[:3]), label_declaration(capi.ops.rid)
    before = capi.counts()
    anonymous = capi.submit(content, decl, who=None)
    assert anonymous.status_code == 401 and anonymous.json()["error"]["code"] == "unauthenticated"
    for who in (USER, STAFF, ADMIN):                       # signed in — an ordinary user, staff, an administrator
        for resp in (capi.submit(content, decl, who=who), capi.get("/v1/contributions", who), capi.get("/v1/contributions/contract", who),
                     capi.get("/v1/contributions/00000000-0000-4000-8000-000000000000", who)):
            assert resp.status_code == 403 and resp.json()["error"]["code"] == "forbidden", (who, resp.text)
        assert "contributions:write" not in capi.get("/v1/me", who).json()["permissions"]
    assert capi.counts() == before                         # nothing was filed, nothing was read
    seen = events(caplog)
    assert [e["reason"] for e in seen if e["event"] == "auth.denied"] == ["missing_token"]
    denied = [e for e in seen if e["event"] == "authz.denied"]
    assert len(denied) == 12 and {e["reason"] for e in denied} == {"not_data_contributor"}
    assert {e["subject"] for e in denied} == {USER, STAFF, ADMIN} and all("token" not in k or k == "token_fp" for e in denied for k in e)
    me = capi.get("/v1/me", ENGINEER).json()
    assert me["role"] == "user" and not me["is_reviewer"] and {"contributions:write", "contributions:read-own"} <= set(me["permissions"])
    # a contributor is nothing more than that: no reviewer route opens
    assert capi.get("/v1/reference-label-sets", ENGINEER).status_code == 403
    assert capi.get("/v1/review-queue", ENGINEER).status_code == 403


def test_the_capability_of_the_session_authority_is_the_only_other_grant(ops, keys):
    class WithCapabilities(FakeAuthority):
        def introspect(self, token, payload):
            out = super().introspect(token, payload)
            if out and payload["sub"] == USER:
                out["capabilities"] = ("twin:data_contribution",)
            return out
    a = ContributionApi(ops, keys, contributors=(), authority=WithCapabilities(), worker=False)
    try:
        assert a.get("/v1/contributions/contract", USER).status_code == 200
        assert a.get("/v1/contributions/contract", ENGINEER).status_code == 403           # named nowhere now
        assert a.get("/v1/contributions/contract", STAFF).status_code == 403
        # a claim in the TOKEN grants nothing: capabilities are read from the authority's answer only
        forged = {"Authorization": "Bearer " + mint(keys, ENGINEER, role="user", capabilities=["twin:data_contribution"])}
        assert a.client.get("/v1/contributions/contract", headers=forged).status_code == 403
    finally:
        a.close()


def test_the_api_refuses_to_start_with_a_contribution_credential_that_can_do_more(ops, keys):
    env = {"TWIN_ENV": "development", "TWIN_JWT_PUBLIC_KEY_PATH": str(keys["public_path"]), "TWIN_JWT_SCOPE": SCOPE}
    for wrong in (ops.db.worker(), reviewer_engine(ops.db), ops.db.api()):
        read = ops.db.api()
        try:
            with pytest.raises(ConfigurationError, match="TWIN_CONTRIBUTION_DATABASE_URL"):
                create_app(env, read_engine=read, authority=FakeAuthority(), contribution_engine=wrong)
        finally:
            read.dispose()
            wrong.dispose()
    # … and with ANY credential that could read a contributed file back (a hand-granted SELECT on the bytes)
    sup = ops.db.superuser()
    read, con = ops.db.api(), contributor_engine(ops.db)
    try:
        create_app(env, read_engine=read, authority=FakeAuthority(), contribution_engine=con)        # as provisioned: accepted
        for role, name in (("twin_api", "TWIN_DATABASE_URL"), ("twin_contributor", "TWIN_CONTRIBUTION_DATABASE_URL")):
            with sup.begin() as c:
                c.execute(text(f'GRANT SELECT ON contribution_original TO "{role}"'))
            with pytest.raises(ConfigurationError, match=f"{name}: role {role} may read the original bytes"):
                create_app(env, read_engine=read, authority=FakeAuthority(), contribution_engine=con)
            with sup.begin() as c:
                assert any(role in f and "contribution_original" in f for f in P.audit(c, ops.db.model))      # drift is reported …
                P.apply_grants(c, ops.db.model)                                                             # … and repaired
                assert P.audit(c, ops.db.model) == []
    finally:
        for e in (sup, read, con):
            e.dispose()


# ---- a valid submission: accepted, versioned, registered with its provenance, available downstream ---------------------
def test_a_valid_label_file_is_accepted_registered_with_its_provenance_and_available_to_the_evaluation(capi, caplog):
    caplog.set_level(logging.INFO, logger=AUDIT)
    ops_ = capi.ops
    ps = pairs(ops_)
    content, decl = labels_from(ps), label_declaration(ops_.rid, sampling_design={"note": "synthetic: every evaluated pair"})
    resp = capi.submit(content, decl, sha256=sha(content), filename="../../secret/holdout labels.csv")
    assert resp.status_code == 201, resp.text
    out = resp.json()
    assert out["status"] == "accepted" and out["replay"] is False and out["reasons"] == []
    assert out["original"] == {"filename": "holdout_labels.csv", "sha256": sha(content), "bytes": len(content)}
    v = out["dataset_version"]
    assert (v["version"], v["supersedes_version_uid"], v["is_current"], v["records"]) == (1, None, True, len(ps))
    assert v["schema_id"] == "weespas.contribution.match-labels.csv/1"
    label_set = v["available_to"]["label_set_id"]
    assert v["available_to"]["label_role"] == "evaluation" and label_set.startswith("contrib.synthetic-holdout.v1.")
    assert out["report"]["checksum"] == {"sha256": sha(content), "client_checksum": "verified"}
    assert resp.headers["location"] == f"/v1/contributions/{out['submission_uid']}"
    uid = out["submission_uid"]

    # the durable record: who, with which authorisation, which bytes — filed by one credential, judged by another
    sub = ops_.rows("""SELECT contributor_subject, contributor_role, authorization_evidence, purpose, dataset_key, declaration,
                              submitted_by, original_sha256 FROM contribution_submission WHERE submission_uid = :u""", u=uid)[0]
    assert sub[:2] == (ENGINEER, "user") and sub[3:5] == ("match_reference_labels", "synthetic-holdout") and sub[5] == decl
    assert sub[2]["contribution_grant"] == "subject" and sub[2]["authority"] == "weespas" and len(sub[2]["token_sha256"]) == 64
    assert sub[6].endswith("twin_contributor") and sub[7] == sha(content)
    res = ops_.rows("SELECT status, processed_by, validator_version FROM contribution_result WHERE submission_uid = :u", u=uid)[0]
    assert res[0] == "accepted" and res[1].endswith("twin_worker") and res[2] == C.VALIDATOR_VERSION

    # registered through the EXISTING generation / lineage / publication model
    gen = ops_.rows("""SELECT g.source_system, g.external_generation_id, g.origin_summary::text[], g.contains_simulated, g.manifest,
                              g.manifest_sha256, g.registered_by FROM dataset_generation g WHERE g.generation_uid = CAST(:g AS uuid)""",
                    g=v["generation_uid"])[0]
    assert gen[:4] == ("weespas_contribution", f"match_reference_labels:{uid}", ["simulated"], True)
    m = gen[4]
    assert m["original"]["sha256"] == sha(content) and m["declaration"] == decl and m["contributor"] == {"subject": ENGINEER, "role": "user"}
    assert m["evidence"].startswith("SYNTHETIC") and m["version"] == 1 and gen[6].endswith("twin_worker")
    assert ops_.rows("""SELECT i.input_path, i.sha256, i.bytes, i.role, r.run_kind, r.tool, r.tool_version, r.config_id
                          FROM processing_input i JOIN processing_run r USING (run_uid)
                         WHERE r.generation_uid = CAST(:g AS uuid)""", g=v["generation_uid"]) == [
        (f"contribution_original/{uid}", sha(content), len(content), "contributor_original", "ingest", "PE.twin.contributions",
         C.VALIDATOR_VERSION, "weespas.contribution.match-labels.csv/1")]
    acts = ops_.rows("SELECT action, scope FROM publication_event WHERE generation_uid = CAST(:g AS uuid) ORDER BY at", g=v["generation_uid"])
    assert [a[0] for a in acts] == ["registered", "activated"] and acts[1][1].startswith("contribution:match_reference_labels:")
    assert ops_.scalar("SELECT generation_uid::text FROM active_publication WHERE source_system = 'weespas_contribution'") == v["generation_uid"]

    # the labels, with their relations to the footprints and the pairs M4 evaluated
    ls = ops_.rows("SELECT reference_class, sampling_design, purpose FROM match_label_set WHERE label_set_id = :s", s=label_set)[0]
    assert ls[0] == "artificial_test_fixture" and ls[1]["label_role"] == "evaluation" and ls[1]["declared"] == decl["sampling_design"]
    assert ls[2] == "independent_evaluation"            # the purpose column the evaluation path reads (twin 0015)
    assert ls[1]["contribution"]["original_sha256"] == sha(content) and "not approved" in ls[1]["independence"]
    stored = ops_.rows("""SELECT a_footprint_id, b_footprint_id, pair_id, county_key, label, labelled_by FROM match_label
                           WHERE label_set_id = :s ORDER BY pair_id""", s=label_set)
    assert stored == [(p["a"], p["b"], p["pair_id"], p["county_key"], "same" if p["band"] == "likely_same" else "different", "labeller-01")
                      for p in ps]

    # the audit history, for the contributor
    got = capi.get(f"/v1/contributions/{uid}").json()
    assert [e["event"] for e in got["events"]] == ["submitted", "integrity_verified", "accepted", "registered", "made_available"]
    assert got["events"][-1]["detail"]["label_set_id"] == label_set and got["events"][3]["detail"]["original_sha256"] == sha(content)
    assert capi.get("/v1/contributions").json()["submissions"][0]["submission_uid"] == uid
    filed = [e for e in events(caplog) if e["event"] == "contribution.filed"]
    assert len(filed) == 1 and (filed[0]["subject"], filed[0]["submission_uid"], filed[0]["outcome"], filed[0]["replay"]) == (
        ENGINEER, uid, "accepted", False)
    assert "holdout" not in json.dumps(filed) and sha(content) not in json.dumps(filed)     # neither the name nor the content

    # DOWNSTREAM: the matching evaluation reads the accepted set — no manual SQL, no code change.
    # SYNTHETIC: this shows the function consumes an accepted contribution; it is NOT matching accuracy (D-3 is deferred).
    with ops_.db.api().connect() as conn:
        q = measure.match_quality(conn, label_set)
        cur = conn.connection.cursor()
        listed = S.label_sets(cur, role="evaluation")
        assert S.label_sets(cur, role="calibration") == []
    nai = next(c for c in q["counties"] if c["county_key"] == "nairobi")
    n_auto = sum(1 for p in ps if p["band"] == "likely_same")
    assert q["reference_class"] == "artificial_test_fixture" and nai["labelled_pairs"] == len(ps) and nai["auto_band_pairs"] == n_auto
    assert nai["auto_merge_precision"] == 1.0 and nai["match_recall"] == 1.0          # the fixture labels ARE the bands: circular by design
    assert q["status"] == "NOT_VERIFIED" and nai["status"] == "NOT_VERIFIED" and "not an independent reference" in nai["reason"]
    assert [(s["label_set_id"], s["label_role"], s["version"], s["is_current"], s["contributor_subject"], s["original_sha256"],
             s["processing_run_id"], s["contains_simulated"], s["records"]) for s in listed] == [
        (label_set, "evaluation", 1, True, ENGINEER, sha(content), ops_.rid, True, len(ps))]
    api_view = capi.get("/v1/reference-label-sets", STAFF, role="evaluation").json()
    assert [s["label_set_id"] for s in api_view["label_sets"]] == [label_set] and "nothing here is approved" in api_view["note"]
    assert api_view["label_sets"][0]["purpose"] == "independent_evaluation"
    # … and the D-3 PREPARATION path of the identity workstream (twin.identity.evaluation) takes it as an independent-
    # evaluation set, measures the default configuration on it and stores the record — as a SYNTHETIC FIXTURE, which is
    # what the labels are. Nothing here is an accuracy result; D-3 itself is deferred and was not run.
    with ops_.db.api().connect() as conn:
        known = E.label_set(conn, label_set)
    assert (known["purpose"], known["evidence_class"], known["label_count"]) == ("independent_evaluation", "synthetic_fixture", len(ps))
    ev = E.evaluate(capi.worker_engine, label_set, actor="test: contribution downstream")
    assert ev["evidence_class"] == "synthetic_fixture" and ev["status"].startswith("SYNTHETIC") and ev["phase"] == "pre_calibration"
    assert ev["label_set"]["label_count"] == len(ps) and ev["metrics"]["overall"] is not None
    assert ops_.rows("SELECT label_set_id, label_count, evidence_class FROM match_evaluation") == [(label_set, len(ps), "synthetic_fixture")]


def test_the_same_file_again_is_the_same_submission_and_changed_bytes_are_a_new_immutable_version(capi):
    ops_ = capi.ops
    ps = pairs(ops_)
    v1, decl = labels_from(ps[:6]), label_declaration(ops_.rid)
    first = capi.submit(v1, decl)
    assert first.status_code == 201
    after_first = capi.counts()
    again = capi.submit(v1, decl)                                  # the same bytes, the same declaration, the same person
    assert again.status_code == 200 and again.json()["replay"] is True
    assert again.json()["submission_uid"] == first.json()["submission_uid"]
    assert again.json()["dataset_version"] == first.json()["dataset_version"] and capi.counts() == after_first
    renamed = capi.submit(v1, decl, filename="another-name.csv", sha256=sha(v1))      # a name and a checksum header are not content
    assert renamed.status_code == 200 and renamed.json()["submission_uid"] == first.json()["submission_uid"]
    # another contributor sending the same bytes is another submission, of THEIR dataset
    other = capi.submit(v1, decl, who=SURVEYOR)
    assert other.status_code == 201 and other.json()["submission_uid"] != first.json()["submission_uid"]
    assert other.json()["dataset_version"]["version"] == 1

    v2 = labels_from(ps[:8])                                       # two more pairs: other bytes
    second = capi.submit(v2, decl)
    assert second.status_code == 201, second.text
    a, b = first.json()["dataset_version"], second.json()["dataset_version"]
    assert (b["version"], b["supersedes_version_uid"], b["is_current"]) == (2, a["version_uid"], True)
    assert b["available_to"]["label_set_id"] != a["available_to"]["label_set_id"]
    # version 1 is exactly what it was — and says it is no longer current
    was = capi.get(f"/v1/contributions/{first.json()['submission_uid']}").json()
    assert was["dataset_version"] == {**a, "is_current": False} and was["original"]["sha256"] == sha(v1)
    assert ops_.scalar("SELECT count(*) FROM match_label WHERE label_set_id = :s", s=a["available_to"]["label_set_id"]) == 6
    assert ops_.scalar("SELECT count(*) FROM match_label WHERE label_set_id = :s", s=b["available_to"]["label_set_id"]) == 8
    with ops_.db.api().connect() as conn:
        cur = conn.connection.cursor()
        mine = [s for s in S.label_sets(cur) if s["contributor_subject"] == ENGINEER]
        every = [s for s in S.label_sets(cur, current_only=False) if s["contributor_subject"] == ENGINEER]
    assert [(s["version"], s["is_current"]) for s in mine] == [(2, True)]
    assert [(s["version"], s["is_current"]) for s in every] == [(1, False), (2, True)]
    scope = ops_.scalar("SELECT scope FROM publication_event WHERE generation_uid = CAST(:g AS uuid) AND action = 'activated'", g=b["generation_uid"])
    assert ops_.scalar("SELECT generation_uid::text FROM active_publication WHERE scope = :s", s=scope) == b["generation_uid"]
    # v1 once more, after v2: still the submission on file — a replay never becomes version 3
    assert capi.submit(v1, decl).json()["dataset_version"]["version"] == 1
    assert ops_.scalar("SELECT count(*) FROM contribution_dataset_version WHERE contributor_subject = :s", s=ENGINEER) == 2


# ---- invalid submissions: rejected or quarantined, with reasons, and nothing registered -------------------------------
def test_an_invalid_label_file_is_quarantined_with_row_and_column_and_nothing_reaches_an_operational_table(capi):
    ops_ = capi.ops
    ps = pairs(ops_)
    t, e = "2026-10-10T09:15:00+03:00", "SYNTHETIC"
    rows = [(ps[0]["a"], ps[0]["b"], "same", "labeller-01", t, e),                        # 2 fine
            (ps[1]["a"], "m4fp-does-not-exist", "same", "labeller-01", t, e),             # 3 a footprint the run does not have
            (ps[2]["a"], ps[2]["b"], "probably", "labeller-01", t, e),                    # 4 not a label
            (ps[0]["b"], ps[0]["a"], "different", "labeller-01", t, e),                   # 5 the pair of line 2 again
            (ps[3]["a"], ps[3]["b"], "same", "labeller-01", t, "=1+1")]                   # 6 a formula
    before = capi.counts()
    resp = capi.submit(label_csv(rows), label_declaration(ops_.rid))
    assert resp.status_code == 422 and resp.json()["error"]["code"] == "contribution_quarantined", resp.text
    # contract-level reasons come first: the registry is asked only about a file whose records all read correctly
    assert reasons_of(resp) == {(4, "label", "invalid_label"), (5, "a_footprint_id", "duplicate_pair"), (6, "evidence_ref", "formula_like_value")}
    sub = resp.json()["error"]["details"]["submission"]
    assert sub["status"] == "quarantined" and sub["dataset_version"] is None and sub["report"]["reasons_total"] == 3
    # … then, with those repaired, the references
    rows = [rows[0], rows[1], (ps[2]["a"], ps[2]["b"], "same", "labeller-01", t, e),
            (ps[3]["a"], ps[3]["b"], "same", "labeller-01", t, e, "m4pair-wrong", "mombasa")]
    header = ["a_footprint_id", "b_footprint_id", "label", "labelled_by", "labelled_at", "evidence_ref", "pair_id", "county_key"]
    resp = capi.submit(label_csv([r if len(r) == 8 else (*r, "", "") for r in rows], header), label_declaration(ops_.rid))
    assert resp.status_code == 422 and reasons_of(resp) == {(3, "b_footprint_id", "unknown_footprint"), (5, "pair_id", "pair_mismatch"),
                                                            (5, "county_key", "county_mismatch")}
    after = capi.counts()
    assert {k: after[k] - before[k] for k in after} == {
        "contribution_submission": 2, "contribution_original": 2, "contribution_result": 2, "contribution_dataset_version": 0,
        "contribution_event": 4, "match_label_set": 0, "match_label": 0, "observation": 0, "field_observation_detail": 0,
        "observation_review": 0, "dataset_generation": 0, "provenance": 0, "publication_event": 0, "active_publication": 0}
    got = capi.get(f"/v1/contributions/{resp.json()['error']['details']['submission']['submission_uid']}").json()
    assert [ev["event"] for ev in got["events"]] == ["submitted", "integrity_verified", "quarantined"]
    assert got["events"][-1]["detail"]["consequence"].startswith("nothing was registered")
    with ops_.db.api().connect() as conn:
        assert S.label_sets(conn.connection.cursor(), current_only=False) == []           # not discoverable downstream


@pytest.mark.parametrize("name,code", [("match_labels_missing_column.csv", "missing_column"),
                                       ("match_labels_semicolon_separated.csv", "unknown_column"),
                                       ("match_labels_spreadsheet.xlsx.csv", "not_csv"), ("match_labels_latin1.csv", "not_utf8")])
def test_a_malformed_file_is_rejected_and_the_rejection_is_on_record(capi, name, code):
    before = capi.counts()
    resp = capi.submit(fixture(name), label_declaration(capi.ops.rid))
    assert resp.status_code == 422 and resp.json()["error"]["code"] == "contribution_rejected", resp.text
    sub = resp.json()["error"]["details"]["submission"]
    assert code in {r["code"] for r in sub["reasons"]} and sub["dataset_version"] is None
    after = capi.counts()
    assert (after["contribution_result"] - before["contribution_result"], after["contribution_event"] - before["contribution_event"]) == (1, 2)
    assert all(after[t] == before[t] for t in ("match_label_set", "match_label", "dataset_generation", "contribution_dataset_version"))
    assert capi.ops.rows("SELECT status FROM contribution_result WHERE submission_uid = :u", u=sub["submission_uid"]) == [("rejected",)]


def test_an_incomplete_or_wrong_declaration_is_rejected_and_references_the_registry_cannot_honour_are_quarantined(capi):
    ops_ = capi.ops
    content = labels_from(pairs(ops_)[:3])
    for change, status, code in (
            ({"source": {"name": "only a name"}}, "rejected", "missing_provenance"),
            ({"label_role": "training"}, "rejected", "invalid_label_role"),
            ({"schema_id": "weespas.contribution.match-labels.csv/9"}, "rejected", "schema_mismatch"),
            ({"purpose": "rainfall"}, "rejected", "unknown_purpose"),
            ({"processing_run_id": "m4run-0000000000000000"}, "quarantined", "unknown_processing_run"),
            # the run of this database is a synthetic fixture: real-world labels cannot be registered against it
            ({"evidence_class": "real_world", "reference_class": "independent_reference",
              "independence_statement": "synthetic statement"}, "quarantined", "reference_class_mismatch")):
        resp = capi.submit(content, label_declaration(ops_.rid, **change))
        assert resp.status_code == 422 and resp.json()["error"]["code"] == f"contribution_{status}", (change, resp.text)
        assert code in {r["code"] for r in resp.json()["error"]["details"]["submission"]["reasons"]}, (change, resp.text)
    assert ops_.scalar("SELECT count(*) FROM match_label_set") == 0 and ops_.scalar("SELECT count(*) FROM contribution_dataset_version") == 0


def test_the_declared_checksum_is_verified_and_a_file_that_does_not_match_it_is_never_read(capi):
    ops_ = capi.ops
    content, decl = labels_from(pairs(ops_)[:3]), label_declaration(ops_.rid)
    wrong = capi.submit(content, decl, sha256=sha(content + b"cut"))
    assert wrong.status_code == 422 and wrong.json()["error"]["code"] == "contribution_rejected"
    sub = wrong.json()["error"]["details"]["submission"]
    assert [(r["code"], r["column"]) for r in sub["reasons"]] == [("checksum_mismatch", "Content-SHA256")] and "file" not in sub["report"]
    malformed = capi.submit(content, label_declaration(ops_.rid, notes="second attempt"), sha256="not-a-checksum")
    assert {r["code"] for r in malformed.json()["error"]["details"]["submission"]["reasons"]} == {"declared_checksum_malformed"}
    assert ops_.scalar("SELECT count(*) FROM match_label") == 0
    # the stored checksum is the checksum of the bytes that arrived, whatever the client declared
    assert ops_.scalar("SELECT original_sha256 FROM contribution_submission WHERE submission_uid = :u", u=sub["submission_uid"]) == sha(content)
    ok = capi.submit(content, label_declaration(ops_.rid, notes="third attempt"), sha256=sha(content).upper())
    assert ok.status_code == 201 and ok.json()["report"]["checksum"]["client_checksum"] == "verified"
    plain = capi.submit(labels_from(pairs(ops_)[:4]), decl)
    assert plain.status_code == 201 and plain.json()["report"]["checksum"]["client_checksum"] == "not declared"


def test_requests_that_cannot_be_filed_are_refused_before_anything_is_stored(capi, caplog):
    caplog.set_level(logging.INFO, logger=AUDIT)
    ops_ = capi.ops
    content, decl = labels_from(pairs(ops_)[:3]), label_declaration(ops_.rid)
    before = capi.counts()
    too_large = capi.submit(b"x" * (C.MAX_BYTES + 1), decl)
    assert too_large.status_code == 413 and too_large.json()["error"]["code"] == "request_too_large"
    assert capi.submit(b"x" * (C.MAX_BYTES + 1), decl, who=None).status_code == 413       # before authentication, too
    for content_type in ("application/json", "application/vnd.ms-excel", "multipart/form-data; boundary=x", None):
        resp = capi.submit(content, decl, content_type=content_type)
        assert resp.status_code == 415 and resp.json()["error"]["code"] == "unsupported_media_type", content_type
    for bad in (None, "%%%not-base64%%%", encode_declaration(["a", "list"]), encode_declaration("text"),
                encode_declaration({"purpose": "x", "notes": "n" * C.MAX_DECLARATION_CHARS})):
        resp = capi.submit(content, bad)
        assert resp.status_code in (400, 422) and resp.json()["error"]["code"] in ("invalid_request", "invalid_input"), (bad, resp.text)
    assert capi.submit(content, decl, content_type="text/csv; charset=utf-8").status_code == 201      # a charset parameter is fine
    assert capi.get("/v1/contributions/not-a-uuid").status_code == 422
    after = capi.counts()
    assert after["contribution_submission"] - before["contribution_submission"] == 1
    assert "contribution_media_type" in {e.get("reason") for e in events(caplog)}
    # other bodies keep the small limit: the larger one belongs to this one path only
    big = b'{"geometry": {"type": "Point", "coordinates": [36.8, -1.29]}, "pad": "' + b"x" * 300_000 + b'"}'
    assert capi.client.post("/v1/assets/search", content=big, headers={**capi.auth(ENGINEER), "Content-Type": "application/json"}).status_code == 413


def test_submissions_are_limited_per_contributor(ops, keys):  # noqa: F811
    a = ContributionApi(ops, keys, env={"TWIN_API_CONTRIBUTIONS_PER_MINUTE": "2"})
    try:
        decl = label_declaration(ops.rid)
        codes = [a.submit(labels_from(pairs(ops)[:n]), decl).status_code for n in (2, 3, 4)]
        assert codes == [201, 201, 429]
        assert a.submit(labels_from(pairs(ops)[:5]), decl, who=SURVEYOR).status_code == 201        # another contributor's own allowance
        assert ops.scalar("SELECT count(*) FROM contribution_submission") == 3
    finally:
        a.close()


# ---- calibration and evaluation never leak into each other --------------------------------------------------------------
def test_a_pair_is_used_to_calibrate_or_to_evaluate_never_both(capi):
    ops_ = capi.ops
    ps = pairs(ops_)
    evaluation = capi.submit(labels_from(ps[:5]), label_declaration(ops_.rid, role="evaluation"))
    assert evaluation.status_code == 201
    # another contributor, another dataset — one pair in common with the evaluation set
    leak = capi.submit(labels_from(ps[4:8]), label_declaration(ops_.rid, role="calibration", dataset_key="synthetic-calibration"), who=SURVEYOR)
    assert leak.status_code == 422 and reasons_of(leak) == {(2, "a_footprint_id", "role_leak")}
    assert "evaluation" in leak.json()["error"]["details"]["submission"]["reasons"][0]["message"]
    clean = capi.submit(labels_from(ps[5:8]), label_declaration(ops_.rid, role="calibration", dataset_key="synthetic-calibration"), who=SURVEYOR)
    assert clean.status_code == 201 and clean.json()["dataset_version"]["available_to"]["label_role"] == "calibration"
    # … and the reverse, in a later version of the evaluation dataset
    back = capi.submit(labels_from(ps[:6]), label_declaration(ops_.rid, role="evaluation"))
    assert back.status_code == 422 and reasons_of(back) == {(7, "a_footprint_id", "role_leak")}
    with ops_.db.api().connect() as conn:
        cur = conn.connection.cursor()
        sets = {s["label_role"]: s for s in S.label_sets(cur)}
        cur.execute("""SELECT count(*) FROM match_label a JOIN match_label b USING (run_no, a_footprint_id, b_footprint_id)
                        WHERE a.label_set_id = %s AND b.label_set_id = %s""", (sets["evaluation"]["label_set_id"], sets["calibration"]["label_set_id"]))
        assert cur.fetchone()[0] == 0 and (sets["evaluation"]["records"], sets["calibration"]["records"]) == (5, 3)
    # each set is usable for its declared purpose only (twin.identity.evaluation; the rule of twin 0015)
    with pytest.raises(E.EvaluationRefused, match="declared for independent_evaluation"):
        E.evaluate(capi.worker_engine, sets["calibration"]["label_set_id"], actor="test")
    assert E.evaluate(capi.worker_engine, sets["evaluation"]["label_set_id"], actor="test")["evidence_class"] == "synthetic_fixture"
    # the database enforces the separation for every caller — also one that does not go through the validator
    w = ops_.worker()
    try:
        with w.begin() as c, pytest.raises(DBAPIError, match="calibration and independent evaluation data are kept apart"):
            c.execute(text("""INSERT INTO match_label (label_set_id, run_no, a_footprint_id, b_footprint_id, county_key, label, labelled_by, evidence_ref)
                              SELECT :cal, run_no, a_footprint_id, b_footprint_id, county_key, 'same', 'x', 'x' FROM match_label
                               WHERE label_set_id = :ev LIMIT 1"""), {"cal": sets["calibration"]["label_set_id"], "ev": sets["evaluation"]["label_set_id"]})
    finally:
        w.dispose()


# ---- ownership ---------------------------------------------------------------------------------------------------------
def test_a_contributor_sees_their_own_submissions_and_nobody_elses(ops, keys, caplog):  # noqa: F811
    caplog.set_level(logging.INFO, logger=AUDIT)
    a = ContributionApi(ops, keys, contributors=(ENGINEER, SURVEYOR, STAFF))       # here staff is ALSO a contributor
    try:
        ps = pairs(ops)
        mine = a.submit(labels_from(ps[:3]), label_declaration(ops.rid)).json()
        bad = a.submit(label_csv([(ps[5]["a"], "m4fp-unknown", "same")]), label_declaration(ops.rid, dataset_key="synthetic-other"),
                       who=SURVEYOR)
        theirs = bad.json()["error"]["details"]["submission"]
        assert [s["submission_uid"] for s in a.get("/v1/contributions", ENGINEER).json()["submissions"]] == [mine["submission_uid"]]
        assert [s["submission_uid"] for s in a.get("/v1/contributions", SURVEYOR).json()["submissions"]] == [theirs["submission_uid"]]
        assert a.get("/v1/contributions", STAFF).json()["submissions"] == []
        for who, uid in ((SURVEYOR, mine["submission_uid"]), (ENGINEER, theirs["submission_uid"]), (STAFF, mine["submission_uid"]),
                         (STAFF, theirs["submission_uid"])):
            resp = a.get(f"/v1/contributions/{uid}", who)
            assert resp.status_code == 404 and resp.json()["error"]["message"] == "No such submission"
        unknown = a.get("/v1/contributions/00000000-0000-4000-8000-000000000000", ENGINEER)
        assert unknown.status_code == 404 and unknown.json()["error"]["message"] == "No such submission"     # the same answer
        assert a.get(f"/v1/contributions/{theirs['submission_uid']}", SURVEYOR).json()["status"] == "quarantined"
        refused = [e for e in events(caplog) if e.get("reason") == "contribution_not_disclosed"]
        assert len(refused) == 5 and {e["subject"] for e in refused} == {SURVEYOR, ENGINEER, STAFF}
        # no route returns a file: the reasons of a quarantined submission never quote more than a bounded, defused value
        assert "m4fp-unknown" in json.dumps(theirs["reasons"]) and "content" not in theirs and "content" not in theirs["original"]
    finally:
        a.close()


# ---- field observations and reference measurements ---------------------------------------------------------------------
def test_a_synthetic_observation_file_is_registered_as_simulated_never_as_a_field_measurement(capi):
    ops_ = capi.ops
    content = fixture("field_observations_valid_v1.csv")
    resp = capi.submit(content, observation_declaration())
    assert resp.status_code == 201, resp.text
    v = resp.json()["dataset_version"]
    assert (v["version"], v["records"], v["transformations"]) == (1, 4, []) and v["available_to"]["workflow"].startswith("field observations")
    prov = v["available_to"]["provenance_uid"]
    p = ops_.rows("""SELECT origin_class::text, rests_on_simulation, source_id, run_kind, limitations, access_class, review_state, crs,
                            lower(observed_range)::text, upper(observed_range)::text, quality
                       FROM provenance WHERE provenance_uid = CAST(:p AS uuid)""", p=prov)[0]
    assert p[:4] == ("simulated", True, "field.weespas_personnel", "simulation") and p[4][0].startswith("SYNTHETIC")
    assert ops_.scalar("SELECT source_classification FROM provenance WHERE provenance_uid = CAST(:p AS uuid)", p=prov).startswith("SYNTHETIC")
    assert p[5:10] == ("professional", "unreviewed", "EPSG:4326", "2026-10-01", "2026-11-01") and p[10]["declared_crs"] == "EPSG:4326"
    obs = ops_.rows("""SELECT o.source_record_key, o.quantity, o.value, o.value_text, o.unit, o.uncertainty, o.uncertainty_kind,
                              round(ST_X(o.geom)::numeric, 4)::float, round(ST_Y(o.geom)::numeric, 4)::float, o.origin_class::text,
                              o.position_accuracy_basis, o.asset_uid
                         FROM observation o WHERE o.provenance_uid = CAST(:p AS uuid) ORDER BY 1""", p=prov)
    assert obs[0] == ("SYN-0001", "settlement_reference", -3.2, None, "mm", 0.5, "1sigma", 36.8219, -1.2921, "simulated",
                      "synthetic fixture value", None)
    assert obs[3][:5] == ("SYN-0004", "facade_condition", None, "synthetic: no visible cracking", "1") and obs[2][5:7] == (None, "unknown")
    assert ops_.scalar("SELECT count(*) FROM field_observation_detail") == 0          # a fixture has no observer
    assert ops_.rows("SELECT DISTINCT state, decided_by FROM observation_review") == [("submitted", "PE.twin.contributions")]
    ev = ops_.rows("""SELECT origin_class::text, rests_on_simulation, source_system, is_current FROM v_observation_evidence
                       WHERE subject_ref LIKE 'contribution:%'""")
    assert set(ev) == {("simulated", True, "weespas_contribution", True)} and len(ev) == 4
    # not an InSAR observation: the InSAR read path joins generations of source_system 'insar' only
    assert ops_.scalar("""SELECT count(*) FROM observation o JOIN provenance p USING (provenance_uid)
                            JOIN dataset_generation g USING (generation_uid) WHERE g.source_system = 'insar'""") == 0

    # a new version corrects records by record_id; the earlier rows stay exactly as they were
    second = capi.submit(fixture("field_observations_valid_v2.csv"), observation_declaration())
    assert second.status_code == 201 and second.json()["dataset_version"]["version"] == 2
    rows = ops_.rows("""SELECT o.source_record_key, o.value, (o.supersedes_observation_uid IS NOT NULL), e.is_current, v.version
                          FROM observation o JOIN v_observation_evidence e USING (observation_uid)
                          JOIN contribution_dataset_version v ON v.provenance_uid = o.provenance_uid
                         WHERE o.source_record_key IN ('SYN-0001', 'SYN-0005') ORDER BY 5, 1""")
    assert rows == [("SYN-0001", -3.2, False, False, 1), ("SYN-0001", -3.4, True, True, 2), ("SYN-0005", -0.4, False, True, 2)]
    assert ops_.scalar("SELECT count(*) FROM observation") == 9
    # a dataset keeps its evidence class: a "real" version cannot supersede a fixture
    mixed = capi.submit(fixture("field_observations_valid_v1.csv"), observation_declaration(evidence_class="real_world", notes="synthetic"))
    assert mixed.status_code == 422 and reasons_of(mixed) == {(None, "declaration.evidence_class", "evidence_class_changed")}


def test_a_field_measurement_file_feeds_the_field_observation_structures_with_its_observer_and_transformation(capi):
    """The declaration says `real_world` to exercise the field-observation path in a DISPOSABLE database; the file is
    the synthetic fixture and nothing here is a measurement."""
    ops_ = capi.ops
    building = ops_.admit(ops_.candidate("FAR"))
    content = fixture("field_observations_utm37s.csv").decode().replace(
        "calibration_date\n", "calibration_date,wsp_id\n").replace(",2026-09-01\n", f",2026-09-01,{building.wsp_id}\n").replace(
        ",,,,,,,\n", ",,,,,,,,\n").encode()
    decl = observation_declaration(crs="EPSG:32737", evidence_class="real_world", dataset_key="synthetic-utm", credential_ref="SYNTHETIC-REG-7")
    resp = capi.submit(content, decl, who=SURVEYOR)
    assert resp.status_code == 201, resp.text
    v = resp.json()["dataset_version"]
    t = v["transformations"]
    assert [(x["what"], x["from"], x["to"], x["records"], x["method"]) for x in t] == [
        ("coordinates_transformed", "EPSG:32737", "EPSG:4326", 2, "PostGIS ST_Transform")] and t[0]["proj"]
    prov = v["available_to"]["provenance_uid"]
    assert ops_.rows("SELECT origin_class::text, rests_on_simulation, source_id, run_kind, quality->'transformations'->0->>'from' "
                     "FROM provenance WHERE provenance_uid = CAST(:p AS uuid)", p=prov) == [
        ("field_observation", False, "field.weespas_personnel", "field_collection", "EPSG:32737")]
    rows = ops_.rows("""SELECT o.source_record_key, a.wsp_id, d.observer_subject, d.observer_role, d.credential_ref, d.equipment,
                              d.missing_metadata, d.measurement_method, d.evidence->0->>'original_sha256',
                              ST_X(o.geom) BETWEEN 36.66 AND 37.10 AND ST_Y(o.geom) BETWEEN -1.45 AND -1.16,
                              ST_Distance(ST_Transform(o.geom, 32737), ST_SetSRID(ST_MakePoint(257800.0, 9857100.0), 32737)) < 0.001
                         FROM observation o JOIN field_observation_detail d USING (observation_uid)
                         LEFT JOIN asset a ON a.asset_uid = o.asset_uid
                        WHERE o.provenance_uid = CAST(:p AS uuid) ORDER BY 1""", p=prov)
    assert rows[0] == ("SYN-U001", building.wsp_id, SURVEYOR, "user", "SYNTHETIC-REG-7", "SYNTHETIC level", [], "synthetic levelling fixture",
                       sha(content), True, True)
    assert rows[1][:2] == ("SYN-U002", None) and rows[1][6] == ["calibration_date", "calibration_ref", "equipment", "equipment_serial"]
    assert ops_.scalar("SELECT count(*) FROM observation_review WHERE state = 'submitted'") == 2      # collected, not authoritative
    # a reference that names no active building identity is quarantined — with one answer for every reason it may have
    for wsp in ("wsp:building:01H" + "Z" * 23, "wsp:dwelling:01H" + "Z" * 23):
        other = content.decode().replace(building.wsp_id, wsp).encode()
        resp = capi.submit(other, {**decl, "dataset_key": "synthetic-utm-b"}, who=SURVEYOR)
        assert resp.status_code == 422 and reasons_of(resp) == {(2, "wsp_id", "wsp_id_not_usable")}
        assert resp.json()["error"]["details"]["submission"]["reasons"][0]["message"] == "wsp_id does not name an active building identity"
    assert ops_.scalar("SELECT count(*) FROM observation") == 2


def test_invalid_crs_coordinates_and_values_are_not_admitted(capi):
    before = capi.counts()
    for crs in ("EPSG:3857", "EPSG:99999"):
        resp = capi.submit(fixture("field_observations_valid_v1.csv"), observation_declaration(crs=crs))
        assert resp.status_code == 422 and resp.json()["error"]["code"] == "contribution_rejected"
        assert reasons_of(resp) == {(None, "declaration.crs", "unsupported_crs")}
    outside = capi.submit(fixture("field_observations_outside_extent.csv"), observation_declaration())
    assert outside.status_code == 422 and reasons_of(outside) == {(3, "x", "coordinate_out_of_range")}
    # with the out-of-range row removed, the registry check finds the swapped and the far-away position
    lines = fixture("field_observations_outside_extent.csv").decode().splitlines(keepends=True)
    outside = capi.submit("".join(lines[:2] + lines[3:]).encode(), observation_declaration())
    assert outside.json()["error"]["code"] == "contribution_quarantined"
    assert reasons_of(outside) == {(2, "x", "outside_supported_extent"), (3, "x", "outside_supported_extent")}
    # metres declared as degrees, degrees declared as metres, Arc 1960 coordinates far from Kenya
    assert reasons_of(capi.submit(fixture("field_observations_utm37s.csv"), observation_declaration())) == {
        (2, "x", "coordinate_out_of_range"), (3, "x", "coordinate_out_of_range")}
    assert {c for _r, _c, c in reasons_of(capi.submit(fixture("field_observations_valid_v1.csv"), observation_declaration(crs="EPSG:32736")))} == {
        "coordinate_out_of_range"}
    far = fixture("field_observations_utm37s.csv").replace(b"9857100.0", b"5857100.0").replace(b"9857020.25", b"5857020.25")
    assert {c for _r, _c, c in reasons_of(capi.submit(far, observation_declaration(crs="EPSG:21037")))} == {"outside_supported_extent"}
    values = capi.submit(fixture("field_observations_invalid_values.csv"), observation_declaration())
    assert values.json()["error"]["code"] == "contribution_quarantined" and len(reasons_of(values)) == 9
    after = capi.counts()
    assert all(after[t] == before[t] for t in ("observation", "field_observation_detail", "observation_review", "provenance",
                                               "dataset_generation", "contribution_dataset_version", "publication_event"))
    assert after["contribution_result"] - before["contribution_result"] == 8


# ---- failures -----------------------------------------------------------------------------------------------------------
def test_a_fault_while_registering_leaves_nothing_behind_and_is_on_record(capi_no_worker):
    a, ops_ = capi_no_worker, capi_no_worker.ops
    ps = pairs(ops_)
    decl = label_declaration(ops_.rid)
    first = a.submit(labels_from(ps[:4]), decl)
    assert first.status_code == 202 and first.json()["status"] == "pending"         # filed; nobody has judged it yet
    assert a.process(first.json()["submission_uid"])["status"] == "accepted"
    accepted = a.counts()
    v1 = a.get(f"/v1/contributions/{first.json()['submission_uid']}").json()
    uid = a.submit(labels_from(ps[:7]), decl).json()["submission_uid"]

    def fault():
        raise S.Fault("the worker died just before the commit")
    for attempt in (1, 2):
        out = a.process(uid, fault=fault)
        assert (out["status"], out["error"], out["attempt"]) == ("error", "Fault", attempt)
        now = a.counts()
        assert {k: now[k] - accepted[k] for k in now if now[k] != accepted[k]} == {
            "contribution_submission": 1, "contribution_original": 1, "contribution_event": attempt}      # nothing else exists
        assert a.get(f"/v1/contributions/{uid}").json()["status"] == "pending"
        assert a.get(f"/v1/contributions/{first.json()['submission_uid']}").json() == v1                 # version 1 untouched
    # the fault is gone: the same submission is accepted as version 2
    done = a.process(uid)
    assert done["status"] == "accepted" and done["version"] == 2
    events_ = [e["event"] for e in a.get(f"/v1/contributions/{uid}").json()["events"]]
    assert events_ == ["submitted", "processing_failed", "processing_failed", "integrity_verified", "accepted", "registered", "made_available"]
    assert a.process(uid)["already_processed"] is True and a.counts()["contribution_dataset_version"] == 2
    # a submission that keeps failing is quarantined after MAX_ATTEMPTS — it does not block the queue for ever
    poison = a.submit(labels_from(ps[:9]), decl).json()["submission_uid"]
    before = a.counts()
    outs = [a.process(poison, fault=fault) for _ in range(S.MAX_ATTEMPTS)]
    assert [o["status"] for o in outs] == ["error", "error", "quarantined"]
    got = a.get(f"/v1/contributions/{poison}").json()
    assert got["status"] == "quarantined" and [r["code"] for r in got["reasons"]] == ["processing_failure"] and got["dataset_version"] is None
    after = a.counts()
    assert all(after[t] == before[t] for t in ("match_label_set", "match_label", "dataset_generation", "contribution_dataset_version"))
    with ops_.db.worker().connect() as conn:
        assert S.pending(conn) == []


def test_a_submission_nobody_validated_is_not_available_to_any_workflow(capi_no_worker):
    a, ops_ = capi_no_worker, capi_no_worker.ops
    resp = a.submit(labels_from(pairs(ops_)[:4]), label_declaration(ops_.rid))
    assert resp.status_code == 202 and resp.headers["retry-after"] == "1"
    uid = resp.json()["submission_uid"]
    assert resp.json()["dataset_version"] is None and [e["event"] for e in a.get(f"/v1/contributions/{uid}").json()["events"]] == ["submitted"]
    assert a.counts()["match_label"] == 0 and a.counts()["match_label_set"] == 0 and a.counts()["contribution_dataset_version"] == 0
    assert a.get("/v1/reference-label-sets", STAFF).json()["label_sets"] == []
    with ops_.db.worker().connect() as conn:
        assert S.pending(conn) == [uid]
        conn.rollback()
    assert [r["status"] for r in S.process_pending(a.worker_engine)] == ["accepted"]
    assert len(a.get("/v1/reference-label-sets", STAFF).json()["label_sets"]) == 1


# ---- database: least privilege, integrity, immutability -----------------------------------------------------------------
def test_each_credential_holds_only_what_the_contribution_path_needs(capi):
    ops_ = capi.ops
    db, m = ops_.db, ops_.db.model
    content, decl = labels_from(pairs(ops_)[:3]), label_declaration(ops_.rid)
    accepted = capi.submit(content, decl).json()
    quarantined = capi.submit(b"a_footprint_id,b_footprint_id,label,labelled_by,labelled_at,evidence_ref\nx,y,nope,l,2026-10-10T09:15:00+03:00,s\n",
                              decl).json()["error"]["details"]["submission"]
    # (twin 0018 adds the audit of restricted reads to the restricted-read tables, 0021 the committed read requests)
    assert m.submitter_roles == ("twin_reviewer", "twin_contributor") and m.restricted_read == (
        "contribution_original", "restricted_access_audit", "restricted_read_request")
    assert m.submitter_tables("twin_contributor") == ("contribution_submission", "contribution_original")
    # twin 0022: the contribution credential no longer reads like the read credential — its allow-list, nothing else
    assert m.narrow_submitters == ("twin_contributor",) and m.submitter_read_tables("twin_reviewer") is None
    assert m.submitter_read_tables("twin_contributor") == ("twin_database_identity", "twin_schema_migrations",
                                                           "contribution_submission", "twin_operator_designation")
    sup = db.superuser()
    try:
        with sup.connect() as c:
            assert P.audit(c, m) == []                                              # the role model, as the database reports it
            priv = lambda role, table: {p for p in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")   # noqa: E731
                                        if c.exec_driver_sql("SELECT has_table_privilege(%s, %s, %s)", (role, table, p)).scalar()}
            new = ("contribution_submission", "contribution_original", "contribution_result", "contribution_dataset_version",
                   "contribution_event")
            # twin 0022: it files — it does not read a result, a dataset version or the history (the API's read
            # credential does); what it reads of contribution_submission is decided per ROW (row security)
            assert {t: priv("twin_contributor", t) for t in new} == {
                "contribution_submission": {"SELECT", "INSERT"}, "contribution_original": {"INSERT"},
                "contribution_result": set(), "contribution_dataset_version": set(), "contribution_event": set()}
            for role in ("twin_api", "twin_reviewer"):                              # the read API and the reviewer path: nothing new to write
                assert {t: priv(role, t) for t in new} == {t: (set() if t == "contribution_original" else {"SELECT"}) for t in new}
            assert all(priv("twin_worker", t) == {"SELECT", "INSERT"} for t in new)           # append-only for the worker too
            assert priv("twin_backup", "contribution_original") == {"SELECT"}                 # a backup is complete
            for t in ("match_label", "match_label_set", "observation", "dataset_generation", "adjudication_request", "asset",
                      "provenance", "m4_run", "v_contribution_submission", "v_contribution_label_set"):
                assert priv("twin_contributor", t) == set(), t               # twin 0022: no registry table, no view
            assert c.exec_driver_sql("""SELECT count(*) FROM pg_sequence s WHERE has_sequence_privilege('twin_contributor', s.seqrelid,
                                        'USAGE, UPDATE, SELECT')""").scalar() == 0
    finally:
        sup.dispose()
    # the bytes: recoverable, byte for byte, by the worker — for the accepted AND the quarantined file — and by nobody else
    got = S.original(capi.worker_engine, accepted["submission_uid"])
    assert got["content"] == content and got["verified"] and got["sha256"] == sha(content)
    assert S.original(capi.worker_engine, quarantined["submission_uid"])["content"].endswith(b"x,y,nope,l,2026-10-10T09:15:00+03:00,s\n")
    for eng in (db.api(), reviewer_engine(db), contributor_engine(db)):
        try:
            with eng.connect() as c, pytest.raises(DBAPIError, match="permission denied"):
                c.execute(text("SELECT content FROM contribution_original"))
        finally:
            eng.dispose()
    # what the contribution credential cannot do, tried
    con = contributor_engine(db)
    try:
        for sql in ("INSERT INTO contribution_result (submission_uid, status, reasons, report, validator_version) "
                    f"VALUES ('{quarantined['submission_uid']}', 'accepted', '[]', '{{}}', 'forged')",
                    "INSERT INTO contribution_event (submission_uid, event) "
                    f"VALUES ('{quarantined['submission_uid']}', 'accepted')",
                    "INSERT INTO match_label_set (label_set_id, run_no, reference_class, description) VALUES ('forged', 1, 'independent_reference', 'x')",
                    "UPDATE contribution_submission SET contributor_subject = 'someone-else'", "DELETE FROM contribution_submission",
                    "INSERT INTO adjudication_request (idempotency_key) VALUES ('x')", "CREATE TABLE loot (x int)"):
            with con.connect() as c, pytest.raises(DBAPIError, match="permission denied"):
                c.execute(text(sql))
    finally:
        con.dispose()
    rev = reviewer_engine(db)
    try:
        with rev.connect() as c, pytest.raises(DBAPIError, match="permission denied"):
            c.execute(text("INSERT INTO contribution_original (submission_uid, content, sha256) VALUES (gen_random_uuid(), 'x', 'x')"))
    finally:
        rev.dispose()


def test_the_database_itself_keeps_a_submission_honest_and_a_dataset_immutable(capi):
    ops_ = capi.ops
    content, decl = labels_from(pairs(ops_)[:3]), label_declaration(ops_.rid)
    accepted = capi.submit(content, decl).json()
    bad = capi.submit(label_csv([("x", "y", "nope")]), decl).json()["error"]["details"]["submission"]
    key = lambda n: sha(str(n).encode())        # noqa: E731
    new = ("INSERT INTO contribution_submission (submission_uid, submission_key, contributor_subject, contributor_role, "
           "authorization_evidence, purpose, dataset_key, declaration, declaration_sha256, original_filename, declared_content_type, "
           "original_sha256, original_bytes, request_id, submitted_at, submitted_by) VALUES (:u, :k, 's', 'user', '{}', 'p', 'd', '{}', "
           ":k, 'f.csv', 'text/csv', :h, :n, 'r', '2001-01-01', 'somebody-else')")
    # twin 0021: a row is filed under the database-verified session of a DESIGNATED contributor — the synthetic account
    # of the suite, presented here exactly as the API presents it (the session authority's assertion); 0022: the
    # credential then reads back only that account's rows (0016's byte check reads the submission through it)
    new = new.replace("'s', 'user', '{}'", f"'{ENGINEER}', 'user', '{{}}'")
    from PE.ops.db import assertions as A
    from .conftest import twin_assertion

    def verified(c):
        A.establish(c, twin_assertion(ENGINEER, "user"), A.AUD_TWIN)
    con = contributor_engine(ops_.db)
    try:
        # without a verified session the credential files nothing at all (0021)
        with con.connect() as c, pytest.raises(DBAPIError, match="no verified session"):
            c.execute(text(new), {"u": "11111111-1111-4111-8111-111111111111", "k": key(1), "h": sha(b"abc"), "n": 3})
        # who filed it and when are the server's facts, not the client's
        with con.begin() as c:
            verified(c)
            c.execute(text(new), {"u": "11111111-1111-4111-8111-111111111111", "k": key(1), "h": sha(b"abc"), "n": 3})
            c.execute(text("INSERT INTO contribution_original (submission_uid, content, sha256) VALUES (:u, :c, :h)"),
                      {"u": "11111111-1111-4111-8111-111111111111", "c": b"abc", "h": sha(b"abc")})
        stamped = ops_.rows("SELECT submitted_by, submitted_at > now() - interval '1 minute' FROM contribution_submission "
                            "WHERE submission_uid = '11111111-1111-4111-8111-111111111111'")[0]
        assert stamped[0].endswith("twin_contributor") and stamped[1] is True
        # bytes that are not the recorded bytes are refused — by their own hash, and against the submission
        with con.begin() as c:
            verified(c)
            c.execute(text(new), {"u": "22222222-2222-4222-8222-222222222222", "k": key(2), "h": sha(b"abc"), "n": 3})
        for content_, h in ((b"abd", sha(b"abc")), (b"abd", sha(b"abd")), (b"abcd", sha(b"abcd"))):
            with con.connect() as c, pytest.raises(DBAPIError, match="contribution_original|not the ones submission"):
                verified(c)
                c.execute(text("INSERT INTO contribution_original (submission_uid, content, sha256) VALUES (:u, :c, :h)"),
                          {"u": "22222222-2222-4222-8222-222222222222", "c": content_, "h": h})
        with con.connect() as c, pytest.raises(DBAPIError, match="contribution_submission_original_bytes_check|check constraint"):
            verified(c)
            c.execute(text(new), {"u": "33333333-3333-4333-8333-333333333333", "k": key(3), "h": sha(b"abc"), "n": C.MAX_BYTES + 1})
    finally:
        con.dispose()
    w = ops_.worker()
    try:
        version = ("INSERT INTO contribution_dataset_version (submission_uid, contributor_subject, purpose, schema_id, dataset_key, version, "
                   "supersedes_version_uid, original_sha256, generation_uid, label_set_id, label_role, records) "
                   "SELECT s.submission_uid, s.contributor_subject, s.purpose, 'x', s.dataset_key, :v, CAST(:prev AS uuid), s.original_sha256, "
                   "(SELECT generation_uid FROM dataset_generation LIMIT 1), :ls, 'evaluation', 1 FROM contribution_submission s "
                   "WHERE s.submission_uid = CAST(:u AS uuid)")
        # an upload is not a dataset: no version without an accepted result …
        with w.connect() as c, pytest.raises(DBAPIError, match="no accepted validation result"):
            c.execute(text(version), {"u": bad["submission_uid"], "v": 2, "prev": accepted["dataset_version"]["version_uid"], "ls": None})
        # … none that skips a number or forgets its predecessor, none twice for one submission
        with w.connect() as c, pytest.raises(DBAPIError, match="does not follow version|duplicate key"):
            c.execute(text(version), {"u": accepted["submission_uid"], "v": 3, "prev": accepted["dataset_version"]["version_uid"], "ls": None})
        # a second result for a submission, and any change to what is on record, are refused
        with w.connect() as c, pytest.raises(DBAPIError, match="duplicate key"):
            c.execute(text("INSERT INTO contribution_result (submission_uid, status, reasons, report, validator_version) "
                           "VALUES (CAST(:u AS uuid), 'accepted', '[]', '{}', 'x')"), {"u": bad["submission_uid"]})
        with w.connect() as c, pytest.raises(DBAPIError, match="check constraint"):
            c.execute(text("INSERT INTO contribution_result (submission_uid, status, reasons, report, validator_version) VALUES "
                           "('11111111-1111-4111-8111-111111111111', 'accepted', '[{\"code\": \"x\"}]', '{}', 'x')"))
        for t in ("contribution_submission", "contribution_original", "contribution_result", "contribution_dataset_version",
                  "contribution_event", "match_label", "match_label_set"):
            for sql in (f"DELETE FROM {t}", f"UPDATE {t} SET {'label_set_id' if t.startswith('match') else 'submission_uid'} = "
                        f"{'label_set_id' if t.startswith('match') else 'submission_uid'}"):
                with w.connect() as c, pytest.raises(DBAPIError, match="permission denied"):
                    c.execute(text(sql))
    finally:
        w.dispose()
    sup = ops_.db.superuser()                       # even the owner's hand is stopped by the guard
    try:
        for t in ("contribution_submission", "contribution_original", "contribution_result", "contribution_dataset_version",
                  "contribution_event"):
            with sup.connect() as c, pytest.raises(DBAPIError, match="append-only"):
                c.execute(text(f"DELETE FROM {t}"))      # constant table names
    finally:
        sup.dispose()
    assert capi.get(f"/v1/contributions/{accepted['submission_uid']}").json()["dataset_version"] == accepted["dataset_version"]


# ---- the demonstration (also written as evidence when PE_CONTRIBUTION_DEMO_OUT names a file) ---------------------------
def test_demonstration_submit_valid_then_invalid_then_the_same_again(capi):
    ops_ = capi.ops
    ps = pairs(ops_)
    valid, decl = labels_from(ps[:10]), label_declaration(ops_.rid, dataset_key="demo-holdout")
    transcript = {"SYNTHETIC": "engineering fixtures in a disposable database; not D-3 ground truth, not InSAR measurements, "
                               "not accuracy evidence", "steps": []}

    def step(title: str, resp, **more) -> dict:
        body = resp.json()
        transcript["steps"].append({"step": title, "http_status": resp.status_code, "response": body, **more})
        return body

    a = step("1. submit a valid evaluation-label CSV", capi.submit(valid, decl, sha256=sha(valid), filename="demo-holdout.csv"))
    assert a["status"] == "accepted" and a["dataset_version"]["version"] == 1
    label_set = a["dataset_version"]["available_to"]["label_set_id"]
    with ops_.db.api().connect() as conn:
        q = measure.match_quality(conn, label_set, counties=("nairobi",))
    ev = E.evaluate(capi.worker_engine, label_set, actor="demonstration (synthetic)")
    listing = step("2. downstream: the evaluation path lists the label set and consumes it",
                   capi.get("/v1/reference-label-sets", STAFF, role="evaluation"),
                   evaluation_function_output={"SYNTHETIC — not accuracy evidence": {
                       "twin.identity.evaluation.evaluate": json.loads(json.dumps(ev, default=str)),
                       "twin.identity.measure.match_quality": q}})
    assert [s["label_set_id"] for s in listing["label_sets"]] == [label_set] and q["counties"][0]["labelled_pairs"] == 10
    assert ev["evidence_class"] == "synthetic_fixture" and ev["label_set"]["label_count"] == 10
    invalid = label_csv([(ps[10]["a"], ps[10]["b"], "same"), (ps[11]["a"], "m4fp-not-in-the-run", "same"),
                         (ps[12]["a"], ps[12]["b"], "different")])
    b = step("3. submit an invalid CSV (a footprint the run does not have)", capi.submit(invalid, decl))
    assert b["error"]["code"] == "contribution_quarantined" and b["error"]["details"]["submission"]["reasons"][0]["row"] == 3
    c = step("4. submit the valid CSV again (idempotent)", capi.submit(valid, decl, sha256=sha(valid)))
    assert c["replay"] is True and c["submission_uid"] == a["submission_uid"] and c["dataset_version"] == a["dataset_version"]
    d = step("5. the contributor's history of the accepted submission", capi.get(f"/v1/contributions/{a['submission_uid']}"))
    assert [e["event"] for e in d["events"]][-1] == "made_available"
    transcript["database_after"] = capi.counts()
    assert transcript["database_after"]["contribution_dataset_version"] == 1 and transcript["database_after"]["match_label"] == 10
    out = os.environ.get("PE_CONTRIBUTION_DEMO_OUT")
    if out:
        Path(out).write_text(json.dumps(transcript, indent=1, sort_keys=True) + "\n")
