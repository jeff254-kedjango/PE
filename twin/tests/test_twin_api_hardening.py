"""M5.2 WS1.b — hardening of the twin API. Each test reproduces a defect or a gap found when WS1.a (commit 00525e1)
was reviewed and asserts the corrected behaviour: audited reads of restricted records by identifier, no existence
oracle for dwellings, a request-size limit that applies before authentication, one error contract for every
failure (including faults), typed cursors, strict identifiers, forged tokens, credentials that the database confirms
to be what the role model says, and an index-supported point lookup that returns exactly what the exact test returns.

A disposable database and a TEST authorization context (tests/api_support.py); SYNTHETIC fixtures.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json

import pytest

from PE.twin.api import app as api_app
from PE.twin.api import config as api_config
from PE.twin.api import queries as Q
from PE.twin.api.app import create_app
from PE.twin.db import ConfigurationError
from PE.twin.identity import hierarchy as H
from PE.twin.identity import lifecycle as L

from .api_support import Api, SCOPE, api, keys, mint  # noqa: F401
from .operations_support import SCENARIO, ops, point, reviewer_engine, simulated_provenance, ws1_runs, ws1_template  # noqa: F401
from .test_identity_matching import setup_scenarios
from .test_twin_api import decision_body, err

verify_credentials = getattr(api_app, "verify_credentials", None)      # absent in WS1.a: the test below then fails, as it should
GHOST = "wsp:building:01M8HR6FWM27TH6T93MWHCHKDC"            # well-formed, never issued
REASON = {"X-Access-Reason": "checking a unit report (synthetic)"}


def b64(obj) -> str:
    raw = obj if isinstance(obj, bytes) else json.dumps(obj, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def units(ops, building_wsp: str) -> dict:
    prov = simulated_provenance(ops.db)
    w = ops.worker()
    try:
        part = H.register_unit(w, kind="building_part", provenance_uid=prov, basis="synthetic", actor_subject="weespas-user-0042",
                               idempotency_key="hardening-part", parent_wsp_id=building_wsp, attributes={"levels": 2})
        dw = H.register_unit(w, kind="dwelling", provenance_uid=prov, basis="synthetic", actor_subject="weespas-user-0042",
                             idempotency_key="hardening-dwelling", parent_wsp_id=building_wsp, attributes={"level": 1, "unit_label": "1A"},
                             geometry="SRID=4326;POINT(%s %s)" % point(SCENARIO["FAR"]))
    finally:
        w.dispose()
    return {"part": part["wsp_id"], "dwelling": dw["wsp_id"]}


# ---- restricted records ---------------------------------------------------------------------------------------------
def test_a_dwelling_read_by_its_identifier_needs_a_reason_and_is_on_record(api):
    """WS1.a audited only /hierarchy?include_restricted: a reviewer could read a dwelling's record, geometry,
    attributes, references and lineage by identifier with no reason and no audit row."""
    ops = api.ops
    b = ops.admit(ops.candidate("FAR"))
    dw = units(ops, b.wsp_id)["dwelling"]
    routes = {"": "asset.read_restricted", "/xrefs": "xrefs.read_restricted", "/geometry-versions": "geometry_versions.read_restricted",
              "/lineage": "lineage.read_restricted", "/attributes": "attributes.read_restricted",
              "/adjudications": "adjudications.read_restricted"}
    count = lambda: ops.scalar("SELECT count(*) FROM restricted_access_audit")   # noqa: E731
    for path in routes:
        url = f"/v1/assets/{dw}{path}"
        # anyone but a reviewer: the same answer as for an identifier that was never issued
        for who, name in ((api.user(), "user"), ({"Authorization": "Bearer " + mint(api.keys, "weespas-pro-0003", role="professional")}, "pro")):
            got, ghost = api.get(url, headers=who), api.get(f"/v1/assets/{GHOST}{path}", headers=who)
            if path == "/adjudications":
                assert err(got) == err(ghost) == (403, "forbidden"), (path, name)
            else:
                assert err(got) == err(ghost) == (404, "not_found"), (path, name)
                assert got.json()["error"]["message"] == ghost.json()["error"]["message"]
        # a reviewer without a reason: refused, and nothing is recorded as read
        for hdr in ({}, {"X-Access-Reason": "  "}, {"X-Access-Reason": "x"}):
            assert err(api.client.get(url, headers={**api.staff(), **hdr})) == (400, "invalid_request"), path
    assert count() == 0
    for n, (path, action) in enumerate(routes.items(), start=1):
        r = api.client.get(f"/v1/assets/{dw}{path}", headers={**api.admin(), **REASON, "X-Request-ID": f"req-dwelling-{n:04d}"})
        assert r.status_code == 200, (path, r.text)
        # twin 0021: every read leaves TWO rows attributed to the verified reviewer — the committed request (who asked
        # for which section of which record and why) and the read itself
        assert count() == 2 * n
        assert ops.rows("SELECT subject, role, action, reason, request_id FROM restricted_access_audit ORDER BY at DESC LIMIT 2") == [
            ("weespas-admin-0001", "admin", action, REASON["X-Access-Reason"], f"req-dwelling-{n:04d}"),
            ("weespas-admin-0001", "admin", action.replace(".read_restricted", ".read_requested"),
             REASON["X-Access-Reason"], f"req-dwelling-{n:04d}")]
    assert ops.scalar("SELECT count(DISTINCT asset_uid) FROM restricted_access_audit") == 1
    # a building is not restricted: no reason, no record
    assert api.get(f"/v1/assets/{b.wsp_id}").status_code == 200 and api.get(f"/v1/assets/{b.wsp_id}/attributes").status_code == 200
    assert count() == 2 * len(routes)
    # without the audit path nothing restricted is served
    no_review = Api(ops, api.keys, review=False)
    try:
        assert err(no_review.client.get(f"/v1/assets/{dw}", headers={**no_review.staff(), **REASON})) == (503, "review_writes_unavailable")
        assert err(no_review.get(f"/v1/assets/{dw}", headers=no_review.user())) == (404, "not_found")
    finally:
        no_review.close()
    assert count() == 2 * len(routes)             # unchanged: nothing restricted was served without the audit path
    # nothing about a dwelling leaves through the reviewer's proposal filter either
    assert api.get("/v1/match-proposals", wsp_id=dw, state="any").json()["items"] == []


def test_whether_a_building_has_dwelling_records_is_not_disclosed_to_other_sessions(api):
    """WS1.a answered "withheld" or "none" to every signed-in user: a per-building bit that says whether dwelling
    records exist, enumerable over any area."""
    ops = api.ops
    with_units, without = ops.admit(ops.candidate("FAR")), ops.admit(ops.candidate("SAME"))
    u = units(ops, with_units.wsp_id)
    seen = {}
    for name, b in (("with", with_units), ("without", without)):
        h = api.get(f"/v1/assets/{b.wsp_id}/hierarchy", headers=api.user()).json()
        assert h["restricted_relations"] == "not_disclosed" and u["dwelling"] not in json.dumps(h)
        seen[name] = {k: v for k, v in h.items() if k not in ("wsp_id", "children")}
    assert seen["with"] == seen["without"]                               # the same answer but for the public part
    # twin 0018: a reviewer is not told either — the API's read credential cannot see a restricted relation, nor whether
    # one exists (until 2026-12-05 a reviewer got "withheld" / "none"). A reviewer reads them with a reason, on record.
    assert api.get(f"/v1/assets/{with_units.wsp_id}/hierarchy").json()["restricted_relations"] == "not_disclosed"
    assert api.get(f"/v1/assets/{without.wsp_id}/hierarchy").json()["restricted_relations"] == "not_disclosed"
    r = api.client.get(f"/v1/assets/{with_units.wsp_id}/hierarchy", params={"include_restricted": "true"},
                       headers={**api.staff(), **REASON})
    assert r.status_code == 200 and u["dwelling"] in [c["child_wsp_id"] for c in r.json()["children"]]


# ---- request size, before authentication ---------------------------------------------------------------------------
def test_an_oversized_body_is_refused_before_it_is_parsed_or_authenticated(api):
    """WS1.a had no limit of its own: the body was read and parsed before the 401."""
    big = b'{"geometry": {"type": "Point", "coordinates": [36.8, -1.29]}, "pad": "' + b"x" * (api_config.MAX_BODY_BYTES + 10) + b'"}'
    calls = api.authority.calls
    for headers in ({}, api.staff()):                                    # anonymous and signed in alike
        r = api.client.post("/v1/assets/search", content=big, headers={**headers, "Content-Type": "application/json"})
        assert err(r) == (413, "request_too_large")
        r = api.client.post("/v1/match-proposals/00000000-0000-0000-0000-000000000000/adjudications", content=big,
                            headers={**headers, "Content-Type": "application/json"})
        assert err(r) == (413, "request_too_large")

    def chunks():                                                        # no Content-Length: cut off when the limit is passed
        for _ in range(40):
            yield b"x" * 16384
    r = api.client.post("/v1/assets/search", content=chunks(), headers={"Content-Type": "application/json"})
    assert r.status_code == 413 and r.json()["error"]["code"] == "request_too_large"
    assert api.authority.calls == calls                                  # nothing got as far as authentication
    # a body within the limit is unaffected
    ok = api.post("/v1/assets/search", {"geometry": {"type": "Point", "coordinates": list(point(SCENARIO["FAR"]))}, "radius_m": 20})
    assert ok.status_code == 200
    assert api.ops.scalar("SELECT count(*) FROM adjudication_request") == 0


# ---- one error contract ---------------------------------------------------------------------------------------------
def test_input_the_database_cannot_use_is_a_client_error_never_an_outage_or_a_bare_500(api):
    s = setup_scenarios(api.ops)
    api.start_worker()
    asset = s["assets"]["SAME"]
    p = api.ops.proposal(candidate_id=api.ops.candidate("SAME", "microsoft"), b_wsp=asset.wsp_id)
    lon, lat = point(SCENARIO["SAME"])
    box = f"{lon - 0.0005},{lat - 0.0005},{lon + 0.0005},{lat + 0.0005}"
    # cursors: well-formed base64 JSON of another shape was passed to SQL and came back as 503 "database unavailable"
    for path, params in (("/v1/assets", {"bbox": box, "cursor": b64([5])}), ("/v1/assets", {"bbox": box, "cursor": b64([True])}),
                         ("/v1/assets", {"bbox": box, "cursor": b64(["a", "b"])}), ("/v1/assets", {"bbox": box, "cursor": b64({"a": 1})}),
                         ("/v1/assets", {"bbox": box, "cursor": b64(["\u0000"])}),
                         ("/v1/match-proposals", {"cursor": b64(["x"])}), ("/v1/match-proposals", {"cursor": b64([-1])}),
                         ("/v1/match-proposals", {"cursor": b64([10 ** 30])}), ("/v1/review-queue", {"cursor": b64([1.5])}),
                         (f"/v1/assets/{asset.wsp_id}/xrefs", {"cursor": b64(["a", "b", "not a timestamp"])}),
                         (f"/v1/assets/{asset.wsp_id}/xrefs", {"cursor": b64(["a", 2, "2026-01-01T00:00:00.000000"])})):
        assert err(api.get(path, **params)) == (422, "invalid_input"), (path, params)
    good = api.get(f"/v1/assets/{asset.wsp_id}/xrefs", limit=1)
    assert good.status_code == 200
    # identifiers: nothing after the identifier (a trailing line feed passed the `$` patterns), on every route
    for path in (f"/v1/assets/{asset.wsp_id}%0A", f"/v1/assets/{asset.wsp_id}%0A/lineage", f"/v1/assets/{asset.wsp_id}%20/xrefs",
                 f"/v1/assets/{asset.wsp_id.lower()}/attributes", f"/v1/assets/{asset.wsp_id}x/hierarchy",
                 f"/v1/assets/{asset.wsp_id}%0A/geometry-versions", f"/v1/assets/{asset.wsp_id}%0A/adjudications",
                 f"/v1/match-proposals/{p['proposal_uid']}%0A", f"/v1/adjudications/{p['proposal_uid']}%0A",
                 f"/v1/candidates/{api.ops.rid}%0A/{api.ops.candidate('SAME', 'microsoft')}"):
        assert err(api.get(path)) == (422, "invalid_input"), path
    assert err(api.get("/v1/match-proposals", wsp_id=asset.wsp_id + "\n")) == (422, "invalid_input")
    assert err(api.get("/v1/review-queue/rate", processing_run_id=api.ops.rid + "\n")) == (422, "invalid_input")
    # a NUL cannot be stored or compared: refused at the door, with the error contract
    for path in (f"/v1/xrefs/resolve?source_id=footprints.osm&external_id=way%00", "/v1/match-proposals?county=%00",
                 f"/v1/assets?bbox={box}&cursor=%00"):
        assert err(api.client.get(path, headers=api.staff())) == (422, "invalid_input"), path
    url = f"/v1/match-proposals/{p['proposal_uid']}/adjudications"
    key = {"Idempotency-Key": "hardening-decision"}
    for body in ({**decision_body(p), "reason": "bad\u0000reason"},
                 decision_body(p, outcome="split", payload={"children": [{"processing_run_id": [], "candidate_id": "x"},
                                                                         {"processing_run_id": 1, "candidate_id": 2}]}),
                 decision_body(p, outcome="merge", merge_kind="physical_merge", payload={"merged_wsp_ids": [{}, {}], "effective_date": "2026-01-01"}),
                 decision_body(p, outcome="merge", merge_kind="physical_merge",
                               payload={"merged_wsp_ids": [asset.wsp_id, asset.wsp_id + "\n"], "effective_date": "2026-01-01"}),
                 decision_body(p, outcome="not_a_building", payload={"applies_to": ["candidate"]}),
                 decision_body(p, outcome="not_a_building", payload={"applies_to": "\u0000"})):
        assert err(api.post(url, body, **key)) == (422, "invalid_input"), body
    assert api.ops.scalar("SELECT count(*) FROM adjudication_request") == 0
    # the longest key the header allows, for any subject: WS1.a answered a bare 500 (subject + key > 200 characters)
    long_key = "k" * 200
    r = api.post(url, decision_body(p), **{"Idempotency-Key": long_key})
    assert r.status_code == 201, r.text
    stored = api.ops.scalar("SELECT idempotency_key FROM adjudication_request")
    assert stored == "sha256:" + hashlib.sha256(f"weespas-user-0042:{long_key}".encode()).hexdigest()
    again = api.post(url, decision_body(p), **{"Idempotency-Key": long_key})
    assert again.status_code == 200 and again.json()["replay"] is True and again.json()["request_uid"] == r.json()["request_uid"]
    # another reviewer with the same key is another request (keys are per reviewer), refused by the registry: decided
    other = api.post(url, decision_body(p), headers=api.admin(), **{"Idempotency-Key": long_key})
    assert err(other) == (409, "decision_refused")


def test_a_fault_inside_the_service_answers_with_the_error_contract_and_no_internals(api, monkeypatch):
    b = api.ops.admit(api.ops.candidate("FAR"))

    def boom(cur, wsp_id):
        raise RuntimeError("SELECT secret FROM pg_authid -- postgresql://twin_api:hunter2@db/twin")
    monkeypatch.setattr(Q, "asset", boom)
    r = api.get(f"/v1/assets/{b.wsp_id}")
    assert err(r) == (500, "internal_error")
    assert r.headers["Cache-Control"] == "no-store"
    for leak in ("SELECT", "pg_authid", "hunter2", "postgresql://", "Traceback", "RuntimeError"):
        assert leak not in r.text
    # a database error on the paths that use the driver directly is 503 with the contract, not a bare 500
    import psycopg2

    def down(conn, **kw):
        raise psycopg2.OperationalError("could not connect to server: postgresql://twin_api:hunter2@db/twin")
    monkeypatch.setattr(api_app.J, "history", down)
    monkeypatch.undo()
    monkeypatch.setattr(api_app.J, "history", down)
    r = api.get(f"/v1/assets/{b.wsp_id}/adjudications")
    assert err(r) == (503, "database_unavailable") and r.headers["Retry-After"] == "2" and "hunter2" not in r.text


def test_decisions_are_echoed_without_the_reviewers_token_hash_or_session(api):
    s = setup_scenarios(api.ops)
    api.start_worker()
    p = api.ops.proposal(candidate_id=api.ops.candidate("SAME", "microsoft"), b_wsp=s["assets"]["SAME"].wsp_id)
    r = api.post(f"/v1/match-proposals/{p['proposal_uid']}/adjudications", decision_body(p), **{"Idempotency-Key": "redaction-key-01"})
    assert r.status_code == 201, r.text
    stored = api.ops.rows("SELECT q.authorization_evidence, d.evidence FROM adjudication_request q JOIN identity_adjudication d USING (request_uid)")[0]
    token_hash = stored[0]["token_sha256"]
    assert len(token_hash) == 64 and stored[1]["authorization"]["token_sha256"] == token_hash          # kept for audit …
    # … and never sent to another reviewer (WS1.a removed it from one of the two places it is stored in)
    for who in (api.staff(), api.admin()):
        for path in (f"/v1/adjudications/{r.json()['request_uid']}", f"/v1/match-proposals/{p['proposal_uid']}",
                     f"/v1/assets/{s['assets']['SAME'].wsp_id}/adjudications"):
            body = api.get(path, headers=who)
            assert body.status_code == 200 and token_hash not in body.text and "token_sha256" not in body.text, path
            assert "sess-1" not in body.text
    d = api.get(f"/v1/adjudications/{r.json()['request_uid']}").json()
    assert d["authorization_evidence"]["role_at_decision"] == "staff" and d["evidence"]["authorization"]["issuer"] == "weespas"


# ---- authentication -------------------------------------------------------------------------------------------------
def test_forged_tokens_are_refused_whatever_library_built_them(api, keys):
    """Built by hand, so that the case exists whatever the installed JWT library is willing to encode (WS1.a's
    algorithm-confusion case was dropped silently when the library refused to sign with a PEM key)."""
    claims = {"sub": "weespas-user-0042", "role": "admin", "scope": SCOPE, "sid": "sess-1", "exp": 4102444800}
    body = b64(claims)

    def hs(alg, digest, secret):
        head = b64({"alg": alg, "typ": "JWT"})
        return f"{head}.{body}." + b64(hmac.new(secret, f"{head}.{body}".encode(), digest).digest())
    pem = keys["public"].encode()
    forged = {
        "HS256 keyed with the PEM public key": hs("HS256", hashlib.sha256, pem),
        "HS256 keyed with the PEM, stripped": hs("HS256", hashlib.sha256, pem.strip()),
        "HS384 keyed with the PEM public key": hs("HS384", hashlib.sha384, pem),
        "HS512 keyed with the PEM public key": hs("HS512", hashlib.sha512, pem),
        "alg none": b64({"alg": "none", "typ": "JWT"}) + "." + body + ".",
        "alg None, a signature attached": b64({"alg": "None"}) + "." + body + "." + b64(b"x" * 32),
        "RS256 header, HMAC signature": b64({"alg": "RS256", "typ": "JWT"}) + "." + body + "." + b64(
            hmac.new(pem, (b64({"alg": "RS256", "typ": "JWT"}) + "." + body).encode(), hashlib.sha256).digest()),
        "RS256 header, no signature": b64({"alg": "RS256", "typ": "JWT"}) + "." + body + ".",
        "a real token with its claims replaced": mint(keys).split(".")[0] + "." + body + "." + mint(keys).split(".")[2],
        "two tokens glued": mint(keys) + "." + mint(keys),
    }
    calls = api.authority.calls
    for name, token in forged.items():
        for path in ("/v1/me", "/v1/review-queue", f"/v1/assets/{GHOST}"):
            r = api.client.get(path, headers={"Authorization": "Bearer " + token})
            assert err(r) == (401, "unauthenticated"), (name, path)
    assert api.authority.calls == calls                                  # none of them reached the session authority
    for path in ("/v1/assets/" + GHOST + "/geometry-versions", "/v1/assets/" + GHOST + "/attributes", "/v1/assets/" + GHOST + "/adjudications",
                 "/v1/candidates/m4run-0123456789abcdef/m4cand:0123456789ab:0123456789abcdef0123",
                 "/v1/review-queue/rate?processing_run_id=m4run-0123456789abcdef", "/v1/match-proposals/00000000-0000-0000-0000-000000000000"):
        r = api.client.get(path)
        assert err(r) == (401, "unauthenticated") and r.headers["WWW-Authenticate"] == "Bearer", path


def test_the_role_the_authority_reports_decides_and_nothing_is_filed_while_it_cannot_be_asked(api):
    s = setup_scenarios(api.ops)
    api.start_worker()
    p = api.ops.proposal(candidate_id=api.ops.candidate("SAME", "microsoft"), b_wsp=s["assets"]["SAME"].wsp_id)
    url = f"/v1/match-proposals/{p['proposal_uid']}/adjudications"
    # the AUTHORITY says professional (not only the token): still not a reviewer
    api.authority.account("weespas-pro-0009", "professional")
    pro = {"Authorization": "Bearer " + mint(api.keys, "weespas-pro-0009", role="admin")}      # the token even claims admin
    assert api.get("/v1/me", headers=pro).json() == {"subject": "weespas-pro-0009", "role": "professional", "is_reviewer": False,
                                                     "permissions": ["assets:read"], "reviewer_roles": ["staff", "admin"],
                                                     "review_grant": "none"}
    for path in ("/v1/review-queue", "/v1/match-proposals", f"/v1/match-proposals/{p['proposal_uid']}",
                 f"/v1/candidates/{api.ops.rid}/{api.ops.candidate('SAME', 'microsoft')}", f"/v1/review-queue/rate?processing_run_id={api.ops.rid}"):
        assert err(api.client.get(path, headers=pro)) == (403, "forbidden"), path
    assert err(api.post(url, decision_body(p), headers=pro, **{"Idempotency-Key": "pro-decision-0001"})) == (403, "forbidden")
    for role in ("agent", "user", "", "STAFF", "staff "):                 # exact role names only
        api.authority.account("weespas-user-0500", role) if role else api.authority.accounts.pop("weespas-user-0500", None)
        tok = {"Authorization": "Bearer " + mint(api.keys, "weespas-user-0500", role="staff")}
        r = api.post(url, decision_body(p), headers=tok, **{"Idempotency-Key": "role-decision-001"})
        assert r.status_code in (401, 403), (role, r.text)
    # the authority cannot be reached: the write is refused (503), not accepted on the token's word
    api.authority.down = True
    r = api.post(url, decision_body(p), **{"Idempotency-Key": "authority-down-01"})
    assert err(r) == (503, "authorization_unavailable")
    api.authority.down = False
    assert api.ops.scalar("SELECT count(*) FROM adjudication_request") == 0
    assert api.post(url, decision_body(p), **{"Idempotency-Key": "authority-back-01"}).status_code == 201


# ---- configuration and credentials ----------------------------------------------------------------------------------
def test_the_api_refuses_database_credentials_that_are_not_what_the_role_model_says(api, keys):
    """WS1.a accepted any credential: started with the worker's (as the deployment template showed), the API ran —
    and 'the API is read-only' was no longer true of anything."""
    db = api.ops.db
    env = {"TWIN_ENV": "development", "TWIN_JWT_PUBLIC_KEY_PATH": str(keys["public_path"]), "TWIN_JWT_SCOPE": SCOPE}
    read, review, worker, owner = db.api(), reviewer_engine(db), db.worker(), db.superuser()
    try:
        assert verify_credentials is not None
        assert verify_credentials(read, review) == [] and verify_credentials(read, None) == []
        for bad_read, bad_review, needle in ((worker, review, "TWIN_DATABASE_URL: role"), (owner, review, "TWIN_DATABASE_URL: role"),
                                             (review, review, "TWIN_DATABASE_URL: role"), (read, worker, "TWIN_REVIEW_DATABASE_URL: role"),
                                             (read, owner, "TWIN_REVIEW_DATABASE_URL: role"), (read, read, "cannot INSERT into")):
            problems = verify_credentials(bad_read, bad_review)
            assert problems and any(needle in x for x in problems), (needle, problems)
            with pytest.raises(ConfigurationError, match="twin API database credentials"):
                create_app(env, read_engine=bad_read, review_engine=bad_review, authority=api.authority)
        # what the read credential is refused, by the database: every write, on every table
        with read.connect() as c:
            assert c.exec_driver_sql("""SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                                         WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
                                           AND has_table_privilege(c.oid, 'INSERT, UPDATE, DELETE, TRUNCATE')""").scalar() == 0
            assert c.exec_driver_sql("SELECT has_database_privilege(current_database(), 'CREATE') OR has_schema_privilege('public', 'CREATE')"
                                     ).scalar() is False
        # sequences — the catalogue of SEQUENCES (pg_sequence), so that the privilege function is asked about sequences
        # only. (Asked of every relation of pg_class it fails on the first index: "provenance_pkey" is not a sequence.)
        for eng, usable in ((read, 0), (review, 0)):
            with eng.connect() as c:
                total, may_use = c.exec_driver_sql("""
                    SELECT count(*), count(*) FILTER (WHERE has_sequence_privilege(s.seqrelid, 'USAGE, UPDATE'))
                      FROM pg_sequence s JOIN pg_class k ON k.oid = s.seqrelid JOIN pg_namespace n ON n.oid = k.relnamespace
                     WHERE n.nspname = 'public'""").one()
                assert total >= 5 and may_use == usable                  # the sequences exist, and were all examined
        # … and the start-up check reports a credential that may advance one
        with owner.begin() as c:
            c.exec_driver_sql(f'GRANT USAGE ON SEQUENCE asset_lineage_event_seq_seq TO "{db.model.readonly[0]}"')
        try:
            problems = verify_credentials(read, review)
            assert len(problems) == 1 and "may use or set 1 sequence(s) — asset_lineage_event_seq_seq" in problems[0], problems
        finally:
            with owner.begin() as c:
                c.exec_driver_sql(f'REVOKE USAGE ON SEQUENCE asset_lineage_event_seq_seq FROM "{db.model.readonly[0]}"')
        assert verify_credentials(read, review) == []
        # a membership that lets the read role SET ROLE to the worker — NOINHERIT, so that no table privilege of its
        # own changes and has_table_privilege() alone would not see it (acceptance-gap closure) — is refused …
        with owner.begin() as c:
            c.exec_driver_sql(f'ALTER ROLE "{db.model.readonly[0]}" NOINHERIT')
            c.exec_driver_sql(f'GRANT "{db.model.readwrite[0]}" TO "{db.model.readonly[0]}"')
        try:
            with read.connect() as c:
                assert c.exec_driver_sql("""SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                                             WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
                                               AND has_table_privilege(c.oid, 'INSERT, UPDATE, DELETE, TRUNCATE')""").scalar() == 0
            problems = verify_credentials(read, review)
            assert len(problems) == 1 and f"can SET ROLE to {db.model.readwrite[0]}" in problems[0], problems
        finally:
            with owner.begin() as c:
                c.exec_driver_sql(f'REVOKE "{db.model.readwrite[0]}" FROM "{db.model.readonly[0]}"')
                c.exec_driver_sql(f'ALTER ROLE "{db.model.readonly[0]}" INHERIT')
        # … and so is the right to create temporary tables
        with owner.begin() as c:
            c.exec_driver_sql(f'GRANT TEMPORARY ON DATABASE "{db.name}" TO "{db.model.submitter_roles[0]}"')
        try:
            problems = verify_credentials(read, review)
            assert len(problems) == 1 and "TWIN_REVIEW_DATABASE_URL" in problems[0] and "temporary tables" in problems[0], problems
        finally:
            with owner.begin() as c:
                c.exec_driver_sql(f'REVOKE TEMPORARY ON DATABASE "{db.name}" FROM "{db.model.submitter_roles[0]}"')
        assert verify_credentials(read, review) == []
    finally:
        for e in (read, review, worker, owner):
            e.dispose()


def test_configuration_that_would_widen_who_decides_or_where_tokens_go_is_refused(keys):
    base = {"TWIN_ENV": "development", "TWIN_JWT_PUBLIC_KEY_PATH": str(keys["public_path"]), "TWIN_JWT_SCOPE": SCOPE}
    assert api_config.load(base).reviewer_roles == ("staff", "admin")
    assert api_config.load({**base, "TWIN_REVIEWER_ROLES": "admin"}).reviewer_roles == ("admin",)
    for change, msg in (({"TWIN_REVIEWER_ROLES": "staff,user"}, "may only name staff, admin"),
                        ({"TWIN_REVIEWER_ROLES": "agent"}, "may only name staff, admin"),
                        ({"TWIN_REVIEWER_ROLES": "staff,admin,superuser"}, "may only name staff, admin"),
                        ({"TWIN_REVIEWER_ROLES": "professional"}, "must not include 'professional'"),
                        ({"TWIN_WEESPAS_URL": "ftp://weespas.internal"}, "must be an http"),
                        ({"TWIN_WEESPAS_URL": "weespas.internal:8000"}, "must be an http"),
                        ({"TWIN_WEESPAS_URL": "file:///etc/passwd"}, "must be an http")):
        with pytest.raises(ConfigurationError, match=msg):
            api_config.load({**base, **change})


def test_readiness_is_checked_at_most_once_per_interval_and_production_serves_no_interactive_docs(api, keys):
    checks = {"n": 0}
    real = api.authority.health

    def counted():
        checks["n"] += 1
        return real()
    api.authority.health = counted
    for _ in range(25):                                                  # an anonymous flood of probes
        assert api.client.get("/readyz").status_code == 200
    assert checks["n"] == 1
    assert api.client.get("/docs").status_code == 200                    # development: the interactive documentation exists
    prod_env = {"TWIN_ENV": "production", "TWIN_JWT_PUBLIC_KEY_PATH": str(keys["public_path"]), "TWIN_JWT_SCOPE": SCOPE,
                "TWIN_WEESPAS_URL": "https://weespas.invalid", "TWIN_WEESPAS_INTROSPECTION_SECRET": "x" * 40}
    read, review = api.ops.db.api(), reviewer_engine(api.ops.db)
    try:
        from fastapi.testclient import TestClient
        api.authority.down = True
        with TestClient(create_app(prod_env, read_engine=read, review_engine=review, authority=api.authority)) as client:
            assert client.get("/docs").status_code == 404 and client.get("/redoc").status_code == 404
            # M5.2 residual hardening: the contract is a development facility too — it lists every reviewer route and
            # model to whoever reaches the port (twin/tests/test_twin_api_residual_hardening.py covers every method)
            assert client.get("/openapi.json").status_code == 404
            ready = client.get("/readyz")
            assert ready.status_code == 503 and ready.json()["checks"]["session_authority"] == {"ok": False, "state": "unavailable"}
    finally:
        api.authority.down = False
        read.dispose()
        review.dispose()


# ---- spatial lookup -------------------------------------------------------------------------------------------------
def test_point_lookup_uses_the_spatial_index_and_returns_exactly_what_the_exact_test_returns(api):
    """WS1.a's point lookup compared geography distances only: the GiST index on the geometry could not be used and
    every current footprint was read for one click. The index-supported box must never lose a building."""
    s = setup_scenarios(api.ops)
    ops = api.ops
    centres = [point(box) for box in SCENARIO.values()]
    for lon, lat in centres + [(centres[0][0] + 0.0004, centres[0][1] - 0.0003), (centres[3][0] - 0.001, centres[3][1])]:
        for radius in (0.5, 5, 25, 60, 150, 500):
            want = [r[0] for r in ops.rows("""
                SELECT s.wsp_id FROM asset_geometry_version v JOIN asset s USING (asset_uid)
                 WHERE v.superseded_at IS NULL AND s.kind = 'building' AND s.status = 'active'
                   AND ST_Distance(v.geom::geography, ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography) <= :r
                 ORDER BY 1""", lon=lon, lat=lat, r=radius)]
            got = api.get("/v1/assets", lon=lon, lat=lat, radius_m=radius, limit=1000).json()
            assert [f["wsp_id"] for f in got["features"]] == want, (lon, lat, radius)
    assert s["registration"]["identities_created"] >= 0
    # the plan: with sequential scans made unattractive, the spatial index on the geometry column is what is used
    seen = {}

    class Recorder:
        def __init__(self, cur):
            self.cur = cur

        def execute(self, sql, params=None):
            seen["sql"], seen["params"] = sql, params
            return self.cur.execute(sql, params)

        def __getattr__(self, name):
            return getattr(self.cur, name)
    read = ops.db.api()
    raw = read.raw_connection()
    try:
        cur = raw.cursor()
        Q.assets_near_point(Recorder(cur), centres[0][0], centres[0][1], 25.0, status="active", cursor=None, limit=10)
        cur.execute("SET LOCAL enable_seqscan = off")
        cur.execute("EXPLAIN " + seen["sql"], seen["params"])
        plan = "\n".join(r[0] for r in cur.fetchall())
        assert "ix_asset_geometry_geom" in plan, plan
    finally:
        raw.rollback()
        raw.close()
        read.dispose()


def test_lists_of_one_asset_are_bounded_and_keep_the_newest(api, monkeypatch):
    b = api.ops.admit(api.ops.candidate("FAR"))
    w = api.ops.worker()
    for i in range(3):
        L.retire(w, b.wsp_id, actor="registrar", reason=f"retired {i} (synthetic)")
        L.reinstate(w, b.wsp_id, actor="registrar", reason=f"reinstated {i} (synthetic)")
    w.dispose()
    events = api.get(f"/v1/assets/{b.wsp_id}/lineage").json()["events"]
    assert len(events) == 6 and [e["event_type"] for e in events[-2:]] == ["retirement", "reinstatement"]
    monkeypatch.setattr(api_config, "DETAIL_MAX", 2)
    bounded = api.get(f"/v1/assets/{b.wsp_id}/lineage").json()["events"]
    assert bounded == events[-2:]                                        # the newest two, still oldest first


# ---- database roles: the whole matrix, from the catalogue -----------------------------------------------------------
def test_every_database_role_holds_exactly_what_the_role_model_gives_it(api):
    """Least privilege, read from the catalogue with the privilege functions of PostgreSQL — for every table and
    every sequence of the schema and for each role: the API's read role, the reviewer-request role, the worker, the
    owner and the migrator. Tables come from pg_class restricted to tables, sequences from pg_sequence."""
    db = api.ops.db
    m = db.model
    api_role, reviewer_role, worker = m.readonly[0], m.submitter_roles[0], m.readwrite[0]
    sup = db.superuser()
    try:
        with sup.connect() as c:
            q = lambda sql, **kw: [tuple(r) for r in c.exec_driver_sql(sql, kw)]   # noqa: E731
            tables = [r[0] for r in q("""SELECT c.relname::text FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                                          WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND c.relname <> 'spatial_ref_sys' ORDER BY 1""")]
            sequences = [r[0] for r in q("""SELECT s.seqrelid::regclass::text FROM pg_sequence s JOIN pg_class k ON k.oid = s.seqrelid
                                              JOIN pg_namespace n ON n.oid = k.relnamespace WHERE n.nspname = 'public' ORDER BY 1""")]
            assert len(tables) > 40 and len(sequences) >= 5 and "asset_lineage_event_seq_seq" in sequences

            def table_privs(role):
                return {t: {p for p in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
                            if q("SELECT has_table_privilege(%(r)s, %(t)s, %(p)s)", r=role, t=f'public."{t}"', p=p)[0][0]} for t in tables}

            def sequence_privs(role):
                return {s_: {p for p in ("SELECT", "USAGE", "UPDATE")
                             if q("SELECT has_sequence_privilege(%(r)s, %(s)s, %(p)s)", r=role, s=s_, p=p)[0][0]} for s_ in sequences}
            # twin_api: SELECT, and nothing else, anywhere — and not even that on a restricted-read table (M7: the
            # original bytes of a contributed file; twin 0018: the audit of restricted reads — read by the worker and
            # the backup only)
            ap = table_privs(api_role)
            # (twin 0021: + the committed restricted-read requests)
            # (twin 0026, M10: + the Owner's grants to read C4 infrastructure and the committed requests of such reads)
            # (twin 0027, M10: + the verified Owner decisions and the dam-internal component links)
            assert m.restricted_read == ("contribution_original", "restricted_access_audit", "restricted_read_request",
                                         "infrastructure_access_grant", "infrastructure_read_request",
                                         "twin_owner_decision", "infrastructure_component") \
                and all(ap[t] == set() for t in m.restricted_read)
            assert {frozenset(v) for t, v in ap.items() if t not in m.restricted_read} == {frozenset({"SELECT"})}
            assert {frozenset(v) for v in sequence_privs(api_role).values()} <= {frozenset({"SELECT"}), frozenset()}
            # twin_reviewer: SELECT everywhere; INSERT on its two tables and on no other; no sequence it can advance
            rv = table_privs(reviewer_role)
            # twin 0021: the reviewer no longer INSERTs the audit trail itself — the audited-read functions write it,
            # with the reviewer of the database-verified assertion; it holds nothing on any restricted-read table
            assert all(rv[t] == set() for t in m.restricted_read)
            assert {t for t, v in rv.items() if v != {"SELECT"} and t not in m.restricted_read} == {"adjudication_request"}
            assert set(m.submitter_tables(reviewer_role)) == {"adjudication_request"}
            assert rv["adjudication_request"] == {"SELECT", "INSERT"} and rv["restricted_access_audit"] == set()
            assert {frozenset(v) for v in sequence_privs(reviewer_role).values()} <= {frozenset({"SELECT"}), frozenset()}
            # twin_worker: application writes only — never TRUNCATE / REFERENCES / TRIGGER, no UPDATE or DELETE on an
            # append-only table, nothing but SELECT on what only a migration writes
            wk = table_privs(worker)
            assert not [t for t, v in wk.items() if v & {"TRUNCATE", "REFERENCES", "TRIGGER"}]
            assert not [t for t in m.append_only if t in wk and wk[t] & {"UPDATE", "DELETE"}]
            assert all(wk[t] == {"SELECT"} for t in m.migration_only if t in wk)
            assert {"INSERT"} <= wk["asset"] and "INSERT" in wk["identity_adjudication"] and "INSERT" in wk["match_proposal"]
            assert {frozenset(v) for v in sequence_privs(worker).values()} <= {frozenset({"SELECT", "USAGE"})}       # nextval, never setval
            # nobody at run time owns, creates, administers or inherits the owner
            for role in m.runtime:
                assert q("""SELECT rolsuper OR rolcreaterole OR rolcreatedb OR rolbypassrls OR rolreplication, rolcanlogin
                              FROM pg_roles WHERE rolname = %(r)s""", r=role) == [(False, True)], role
                assert q("SELECT has_schema_privilege(%(r)s, 'public', 'CREATE'), has_database_privilege(%(r)s, current_database(), 'CREATE'), "
                         "has_database_privilege(%(r)s, current_database(), 'TEMPORARY')", r=role) == [(False, False, False)], role
                assert q("SELECT pg_has_role(%(r)s, %(o)s, 'MEMBER'), pg_has_role(%(r)s, %(g)s, 'MEMBER')", r=role, o=m.owner, g=m.migrator) == [
                    (False, False)], role
            # owner and migrator are separate: the owner owns everything and cannot log in; the migrator can log in,
            # owns nothing, holds no privilege of its own on any table, and reaches the owner only by SET ROLE
            assert q("SELECT rolcanlogin, rolsuper, rolcreaterole FROM pg_roles WHERE rolname = %(r)s", r=m.owner) == [(False, False, False)]
            assert q("SELECT rolcanlogin, rolsuper, rolcreaterole, rolinherit FROM pg_roles WHERE rolname = %(r)s", r=m.migrator) == [
                (True, False, False, False)]
            assert q("SELECT pg_has_role(%(g)s, %(o)s, 'MEMBER'), pg_has_role(%(g)s, %(o)s, 'USAGE')", g=m.migrator, o=m.owner) == [(True, False)]
            owners = {r[0] for r in q("""SELECT pg_get_userbyid(c.relowner) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                                          WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'S', 'v') AND c.relname NOT IN
                                                ('spatial_ref_sys', 'geometry_columns', 'geography_columns')""")}
            assert owners == {m.owner}
            assert not [t for t, v in table_privs(m.migrator).items() if v]
            # no function runs with its owner's rights — but the audited dwelling read of twin 0018, which only the
            # reviewer credential may call (test_dwelling_row_security.py)
            assert q("""SELECT array_agg(p.proname::text) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
                         WHERE n.nspname = 'public' AND p.prosecdef AND pg_get_userbyid(p.proowner) = %(o)s""", o=m.owner) == [
                (["twin_restricted_read", "twin_restricted_read"],)] or sorted(q("""SELECT p.proname::text FROM pg_proc p
                         JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'public' AND p.prosecdef
                          AND pg_get_userbyid(p.proowner) = %(o)s""", o=m.owner)) == [
                # 0021: the request, then the read; 0026 (M10): the same pair for C4 infrastructure
                ("twin_infrastructure_read",), ("twin_infrastructure_read_request",),
                ("twin_restricted_read",), ("twin_restricted_read_request",)]
    finally:
        sup.dispose()
