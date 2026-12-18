"""M12 — the property owner's building-condition and BIM routes (routers/property_condition.py).

The twin is a FAKE transport here (the twin's own behaviour is proven in twin/tests/test_m12_*.py against PostgreSQL):
these tests prove what WEESPAS must guarantee — owner only, a linked building only, the ownership attestation it signs,
private storage of evidence and of the IFC original, nothing left behind by a refused request, the two-tap rule, and
that the raw BIM is not downloadable through any document route. Listings, owners and files are synthetic.

Criteria: M12-COND-7 (Weespas side), M12-ACC-1, M12-BIM-2, M12-BIM-4, M12-BIM-6."""
from __future__ import annotations

import base64
import hashlib
import json
import stat

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from PE.weespas.core.config import settings
from PE.weespas.models.property_document import PropertyDocument
from PE.weespas.routers import property_condition as pc
from PE.weespas.services import twin_condition_client as twin
from PE.weespas.services import twin_identity_client as tic
from PE.weespas.shopfloor import scanner

from tests.building_identity_helpers import make_listing, set_identity, wsp
from tests.property_document_helpers import API, PDF, act_as, close_env, document_rows, make_env, stored_files

IFC = b"ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION(('SYNTHETIC TEST FIXTURE - not a real building'),'2;1');\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n"
WSP = wsp(7)
_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PRIVATE_PEM = _KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
PUBLIC_PEM = _KEY.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()


class Answer:
    def __init__(self, status: int, body):
        self.status_code, self._body = status, body

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class FakeTwin:
    """Records every request Weespas makes to the twin and answers from a queue (default: an empty owner payload)."""

    def __init__(self):
        self.calls: list[dict] = []
        self.queue: list = []

    def request(self, method, url, headers=None, timeout=None, allow_redirects=None, **kw):
        self.calls.append({"method": method, "url": url, "headers": dict(headers or {}), **kw})
        if self.queue:
            nxt = self.queue.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            return nxt
        return Answer(200, envelope())


def envelope(**kw) -> dict:
    return {"contract": "pe-m12-condition/1", "wsp_id": WSP, "scope": "owner", "development_data": True,
            "development_label": "Development data", "building": {"eligible": True, "environment": "development", "development_data": True},
            "disclaimer": "not a professional certification", "attributes": [], "submissions": [], **kw}


@pytest.fixture
def env(monkeypatch, tmp_path):
    ctx = make_env(monkeypatch, tmp_path)
    fake = FakeTwin()
    monkeypatch.setattr(tic._http, "request", fake.request)
    monkeypatch.setattr(settings, "twin_api_url", "http://twin.test/")
    key_file = tmp_path / "m12-test-rs256-private.pem"
    key_file.write_text(PRIVATE_PEM)
    monkeypatch.setattr(settings, "insar_jwt_private_key_path", str(key_file))
    monkeypatch.setattr(settings, "insar_jwt_algorithm", "RS256")
    monkeypatch.setattr(settings, "app_env", "test")
    set_identity(ctx["db"], ctx["listing"].id, "linked", WSP)
    ctx["twin"] = fake
    scanner.use(scanner.LocalTestScanner())            # the development engine (EICAR only): the pipeline, not real detection
    yield ctx
    scanner.use(None)
    close_env(ctx)


def url(env, *parts, listing_id=None) -> str:
    return "/".join([f"{API}/properties/{listing_id or env['listing'].id}", *parts])


def post_assertions(env, payload: dict, files=None):
    return env["client"].post(url(env, "condition", "assertions"), data={"payload": json.dumps(payload)},
                              files=[("files", f) for f in (files or [])] or None)


def claims(token: str) -> dict:
    return jwt.decode(token, PUBLIC_PEM, algorithms=["RS256"], options={"verify_aud": False})


STATEMENT = {"basis": "owner_knowledge", "assertions": [{"attribute": "construction_year", "value": 1998, "unit": "year"}]}


# ---- who, and which building ---------------------------------------------------------------------------------------------
def test_m12_acc_1_only_the_owning_agent_reaches_the_condition_routes_and_the_twin_is_not_asked(env):
    routes = [("get", url(env, "condition")), ("post", url(env, "condition", "owner-link")), ("get", url(env, "bim")),
              ("get", url(env, "bim", "profile")), ("post", url(env, "bim", "x", "withdrawal"))]
    for who, want in (("other_agent", 403), ("user", 403), ("staff", 403), ("admin", 403), ("anonymous", 401)):
        act_as(env[who])
        for method, path in routes:
            assert getattr(env["client"], method)(path).status_code == want, (who, path)
        assert post_assertions(env, STATEMENT).status_code == want, who
        assert env["client"].post(url(env, "bim"), files={"file": ("m.ifc", IFC, "application/x-step")}).status_code == want, who
    act_as(env["owner"])
    assert env["client"].get(url(env, "condition", listing_id="no-such-listing")).status_code == 404
    assert env["twin"].calls == [] and document_rows(env) == [] and stored_files(env) == []


def test_a_listing_that_is_not_linked_to_a_building_has_no_condition_records_and_nothing_is_guessed(env):
    other = make_listing(env["db"], agent=env["owner_agent"], title="Unlinked")
    for state in (None, "unresolved", "ambiguous", "conflict"):
        if state:
            set_identity(env["db"], other.id, state, None)
        act_as(env["owner"])
        r = env["client"].get(url(env, "condition", listing_id=other.id))
        assert r.status_code == 200 and r.json()["linked"] is False and r.json()["not_linked"]["code"] == "building_not_linked"
        assert env["client"].get(url(env, "bim", listing_id=other.id)).json()["linked"] is False
        for resp in (env["client"].post(url(env, "condition", "assertions", listing_id=other.id), data={"payload": json.dumps(STATEMENT)}),
                     env["client"].post(url(env, "bim", listing_id=other.id), files={"file": ("m.ifc", IFC, "application/x-step")}),
                     env["client"].post(url(env, "condition", "owner-link", listing_id=other.id))):
            assert resp.status_code == 409 and resp.json()["detail"]["code"] == "building_not_linked"
        if state:
            env["db"].query(pc.building_reference_service.ListingBuildingIdentity).filter_by(listing_id=other.id).delete()
            env["db"].commit()
    assert env["twin"].calls == []


def test_the_twin_is_asked_as_the_owner_with_a_short_lived_ownership_attestation(env):
    act_as(env["owner"])
    r = env["client"].get(url(env, "condition"))
    assert r.status_code == 200 and r.headers["Cache-Control"] == "no-store"
    body = r.json()
    assert body["linked"] is True and body["property_id"] == env["listing"].id and body["development_label"] == "Development data"
    (call,) = env["twin"].calls
    assert call["method"] == "GET" and call["url"] == f"http://twin.test/v1/assets/{WSP.replace(':', '%3A')}/condition" and call["params"] == {"scope": "owner"}
    session = claims(call["headers"]["Authorization"].removeprefix("Bearer "))
    att = claims(call["headers"]["X-Weespas-Ownership-Attestation"])
    # the session token is the ordinary telemetry-scoped one, role user; the attestation is a different, short-lived statement
    assert session["sub"] == env["owner"].id and session["role"] == "user" and session["scope"] != "twin:property_owner"
    assert (att["scope"], att["sub"], att["wsp"], att["prop"]) == ("twin:property_owner", env["owner"].id, WSP, env["listing"].id)
    assert 0 < att["exp"] - att["iat"] <= 120 and att["jti"]
    # neither token, nor the attestation header, reaches the browser
    assert "eyJ" not in r.text and "Attestation" not in "".join(r.headers.keys())
    # an unconfigured twin, an outage, a refusal: fail closed with a clear code
    for change, want in (({"twin_api_url": ""}, (503, "twin-not-configured")), ({"insar_jwt_private_key_path": ""}, (503, "twin-not-configured"))):
        with pytest.MonkeyPatch.context() as mp:
            for k, v in change.items():
                mp.setattr(settings, k, v)
            got = env["client"].get(url(env, "condition"))
            assert (got.status_code, got.json()["detail"]["code"]) == want
    for answer, want in ((Answer(503, {"error": {"code": "database_unavailable", "message": "x"}}), (503, "twin-unavailable")),
                         (Answer(401, {"error": {"code": "unauthenticated", "message": "x"}}), (503, "twin-unavailable")),
                         (Answer(403, {"error": {"code": "forbidden", "message": "no link"}}), (403, "forbidden")),
                         (Answer(200, ValueError("not json")), (502, "twin-malformed")),
                         (twin.requests.Timeout(), (504, "twin-timeout")), (twin.requests.ConnectionError(), (503, "twin-unreachable"))):
        env["twin"].queue.append(answer)
        got = env["client"].get(url(env, "condition"))
        assert (got.status_code, got.json()["detail"]["code"]) == want


def test_the_two_tap_rule_production_weespas_refuses_a_development_answer(env, monkeypatch):
    act_as(env["owner"])
    monkeypatch.setattr(settings, "app_env", "production")
    for payload in (envelope(), envelope(development_data=False, building={"environment": "development"})):
        env["twin"].queue.append(Answer(200, payload))
        r = env["client"].get(url(env, "condition"))
        assert r.status_code == 409 and r.json()["detail"]["code"] == "development_data_refused"
    env["twin"].queue.append(Answer(200, envelope(development_data=False, development_label=None,
                                                  building={"eligible": True, "environment": "production", "development_data": False})))
    assert env["client"].get(url(env, "condition")).status_code == 200            # a production twin, a genuine identity


# ---- submissions and evidence ---------------------------------------------------------------------------------------------
def test_m12_cond_7_a_statement_with_evidence_is_stored_privately_and_referenced_by_hash(env):
    act_as(env["owner"])
    submitted = {"contract": "pe-m12-condition/1", "wsp_id": WSP, "submission": {"submission_uid": "s-1", "replay": False, "assertions": []},
                 "evidence_state": "submitted", "verified": False, "development_data": True}
    env["twin"].queue.append(Answer(201, submitted))
    statement = {"basis": "document", "statement": "from the file", "assertions": STATEMENT["assertions"]}
    r = post_assertions(env, statement, [("certificate.pdf", PDF, "application/pdf")])
    assert r.status_code == 201, r.text
    out = r.json()
    assert out["evidence_state"] == "submitted" and out["verified"] is False and out["property_id"] == env["listing"].id
    (doc,) = document_rows(env)
    assert (doc.kind, doc.visibility, doc.mime_type, doc.sha256) == ("other", "private", "application/pdf", hashlib.sha256(PDF).hexdigest())
    (path,) = stored_files(env)
    assert path.read_bytes() == PDF and stat.S_IMODE(path.stat().st_mode) == 0o600
    sent = json.loads(env["twin"].calls[-1]["data"])
    assert sent["evidence"] == [{"ref": f"weespas:property_document:{doc.id}", "sha256": doc.sha256, "bytes": len(PDF),
                                 "media_type": "application/pdf", "kind": "condition_evidence"}] == out["evidence"]
    assert sent["basis"] == "document" and sent["assertions"] == STATEMENT["assertions"] and sent["idempotency_key"].startswith("w-")
    assert env["twin"].calls[-1]["url"].endswith("/condition/submissions") and "X-Weespas-Ownership-Attestation" in env["twin"].calls[-1]["headers"]
    # the same statement with the same file again: the same document, the same key (the twin answers the recorded submission)
    env["twin"].queue.append(Answer(200, {**submitted, "submission": {"submission_uid": "s-1", "replay": True, "assertions": []}}))
    again = post_assertions(env, statement, [("certificate.pdf", PDF, "application/pdf")])
    assert again.status_code == 200 and len(document_rows(env)) == 1 and len(stored_files(env)) == 1
    assert json.loads(env["twin"].calls[-1]["data"]) == sent
    # the evidence file is the owner's private document: nobody else can fetch it
    for who in ("user", "other_agent", "staff", "anonymous"):
        act_as(env[who])
        assert env["client"].get(url(env, "documents", doc.id, "file")).status_code in (401, 404), who


def test_a_refused_submission_leaves_no_evidence_behind(env):
    act_as(env["owner"])
    env["twin"].queue.append(Answer(422, {"error": {"code": "invalid_input", "message": "construction_year is a year that has not happened yet"}}))
    r = post_assertions(env, {"basis": "photograph", "assertions": [{"attribute": "construction_year", "value": 2999, "unit": "year"}]},
                        [("crack.png", b"\x89PNG\r\n\x1a\n" + b"x" * 64, "image/png")])
    assert r.status_code == 422 and r.json()["detail"] == {"code": "invalid_input", "message": "construction_year is a year that has not happened yet"}
    assert document_rows(env) == [] and stored_files(env) == []
    calls = len(env["twin"].calls)
    for payload, files, want in (("{not json", None, 422), (json.dumps({"basis": "document", "assertions": []}), None, 422),
                                 (json.dumps(STATEMENT), [("a.exe", b"MZ", "application/octet-stream")], 415),
                                 (json.dumps(STATEMENT), [("a.pdf", b"not a pdf", "application/pdf")], 415),
                                 (json.dumps(STATEMENT), [(f"{i}.pdf", PDF + bytes([i]), "application/pdf") for i in range(6)], 422)):
        got = env["client"].post(url(env, "condition", "assertions"), data={"payload": payload},
                                 files=[("files", f) for f in files] if files else None)
        assert got.status_code == want, (payload, got.text)
    assert len(env["twin"].calls) == calls and document_rows(env) == [] and stored_files(env) == []     # refused before the twin was asked


# ---- BIM ----------------------------------------------------------------------------------------------------------------
def upload_ifc(env, content=IFC, name="model.ifc"):
    return env["client"].post(url(env, "bim"), files={"file": (name, content, "application/x-step")})


def accepted(**kw) -> dict:
    return {"contract": "pe-m12-bim/1", "wsp_id": WSP, "product_uid": "11111111-1111-4111-8111-111111111111", "status": "accepted",
            "replay": False, "reasons": [], "published": True, "development_data": True, "development_label": "Development data", **kw}


def refused(status: str, code: str) -> Answer:
    return Answer(422, {"error": {"code": f"bim_{status}", "message": "not accepted", "details": {"bim": {
        "wsp_id": WSP, "status": status, "replay": False, "published": False,
        "reasons": [{"code": code, "message": "export the model as IFC4 with IfcMapConversion"}]}}}})


def test_m12_bim_4_an_accepted_ifc_original_is_kept_privately_and_is_not_downloadable_by_any_route(env):
    act_as(env["owner"])
    env["twin"].queue.append(Answer(201, accepted()))
    r = upload_ifc(env)
    assert r.status_code == 201 and r.json()["status"] == "accepted" and r.json()["published"] is True
    (doc,) = document_rows(env)
    assert (doc.kind, doc.visibility, doc.mime_type, doc.title) == ("building_plan", "private", "application/x-step", "BIM model (IFC)")
    assert doc.sha256 == hashlib.sha256(IFC).hexdigest() and doc.storage_key.endswith(".ifc")
    (path,) = stored_files(env)
    assert path.name == doc.storage_key and path.read_bytes() == IFC and stat.S_IMODE(path.stat().st_mode) == 0o600
    # what the twin was sent: the bytes, their hash, and where the original is kept (an opaque reference)
    call = env["twin"].calls[-1]
    assert call["url"] == "http://twin.test/v1/condition/bim" and call["data"] == IFC and call["headers"]["Content-SHA256"] == doc.sha256
    decl = json.loads(base64.urlsafe_b64decode(call["headers"]["BIM-Declaration"] + "=="))
    assert decl == {"wsp_id": WSP, "original_ref": f"weespas:property_document:{doc.id}", "filename": "model.ifc"}
    assert claims(call["headers"]["X-Weespas-Ownership-Attestation"])["wsp"] == WSP
    # M12-BIM-6: the raw BIM is not served by the document download — to anyone, the owner included, whatever its visibility
    for visibility in ("private", "interested", "public"):
        env["db"].query(PropertyDocument).filter_by(id=doc.id).update({"visibility": visibility})
        env["db"].commit()
        for who in ("owner", "saver", "revealer", "user", "staff", "admin", "anonymous"):
            act_as(env[who])
            got = env["client"].get(url(env, "documents", doc.id, "file"))
            assert got.status_code in (401, 403, 404) and IFC not in got.content, (visibility, who)
    # the same file again is the same model: no second document, no second file
    act_as(env["owner"])
    env["twin"].queue.append(Answer(200, accepted(replay=True)))
    assert upload_ifc(env).status_code == 200 and len(document_rows(env)) == 1 and len(stored_files(env)) == 1


def test_m12_bim_2_rejected_files_are_not_kept_and_quarantined_files_are_isolated(env):
    act_as(env["owner"])
    env["twin"].queue.append(refused("rejected", "bim.georeferencing_missing"))
    r = upload_ifc(env)
    assert r.status_code == 422 and r.json()["status"] == "rejected" and r.json()["published"] is False
    assert r.json()["reasons"] == [{"code": "bim.georeferencing_missing", "message": "export the model as IFC4 with IfcMapConversion"}]
    assert document_rows(env) == [] and stored_files(env) == []
    env["twin"].queue.append(refused("quarantined", "bim.not_step"))
    junk = b"PK\x03\x04 not an ifc file"
    r = upload_ifc(env, junk)
    assert r.status_code == 422 and r.json()["status"] == "quarantined"
    assert document_rows(env) == []                                             # no document row: nothing lists or serves it
    (qdir,) = stored_files(env)
    assert qdir.name == "quarantine" and stat.S_IMODE(qdir.stat().st_mode) == 0o700
    (held,) = list(qdir.iterdir())
    assert held.name == hashlib.sha256(junk).hexdigest() + ".bin" and held.read_bytes() == junk and stat.S_IMODE(held.stat().st_mode) == 0o600
    # refused before the twin is asked: not an .ifc name, too large; and a twin outage leaves nothing behind
    calls = len(env["twin"].calls)
    assert upload_ifc(env, IFC, "model.ifczip").status_code == 415 and upload_ifc(env, IFC, "model.pdf").status_code == 415
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(pc, "IFC_MAX_BYTES", 32)
        assert upload_ifc(env).status_code == 413
    assert len(env["twin"].calls) == calls
    env["twin"].queue.append(twin.requests.ConnectionError())
    assert upload_ifc(env).status_code == 503
    env["twin"].queue.append(Answer(403, {"error": {"code": "forbidden", "message": "no"}}))
    assert upload_ifc(env).status_code == 403
    assert document_rows(env) == [] and [p.name for p in stored_files(env)] == ["quarantine"]


def test_bim_listing_profile_and_withdrawal_are_proxied_for_the_owner(env):
    act_as(env["owner"])
    env["twin"].queue += [Answer(200, envelope(contract="pe-m12-bim/1", products=[], current=None)),
                          Answer(200, {"profile": {"profile": "pe-bim-ifc-profile/1"}, "max_bytes": 1}),
                          Answer(200, {"status": "withdrawn", "withdrawn_product_uid": "p-1"})]
    b = env["client"].get(url(env, "bim")).json()
    assert b["linked"] is True and b["products"] == [] and b["max_bytes"] == pc.IFC_MAX_BYTES
    assert env["client"].get(url(env, "bim", "profile")).json()["profile"]["profile"] == "pe-bim-ifc-profile/1"
    w = env["client"].post(url(env, "bim", "p-1", "withdrawal"), data={"reason": "sold"})
    assert w.status_code == 200 and w.json()["status"] == "withdrawn"
    last = env["twin"].calls[-1]
    assert last["url"].endswith("/bim/p-1/withdrawal") and last["headers"]["X-Access-Reason"] == "sold"
    assert "X-Weespas-Ownership-Attestation" not in env["twin"].calls[-2]["headers"]      # the profile is not an owner record


def test_uploads_are_malware_scanned_before_anything_is_recorded_or_sent_on(env):
    """Evidence files and IFC originals pass the platform's ONE scanning boundary (shopfloor/scanner.py). Proven with the
    development engine and the EICAR test string — it detects no real malware; production uses clamd."""
    act_as(env["owner"])
    statement = {"basis": "document", "assertions": STATEMENT["assertions"]}
    r = post_assertions(env, statement, [("report.pdf", PDF + scanner.EICAR, "application/pdf")])
    assert r.status_code == 422 and r.json()["detail"]["code"] == "malware_detected"
    assert document_rows(env) == [] and stored_files(env) == [] and env["twin"].calls == []
    # an infected IFC is quarantined (isolated, no row) and NEVER reaches the twin
    bad = IFC + scanner.EICAR
    r = upload_ifc(env, bad)
    assert r.status_code == 422 and r.json()["status"] == "quarantined" and r.json()["published"] is False
    assert [x["code"] for x in r.json()["reasons"]] == ["bim.malware_detected"]
    assert env["twin"].calls == [] and document_rows(env) == []
    (qdir,) = stored_files(env)
    assert [p.name for p in qdir.iterdir()] == [hashlib.sha256(bad).hexdigest() + ".bin"]
    # no engine (or an engine that cannot answer): nothing is accepted — there is no bypass
    for engine in (scanner.NoScanner(), type("Broken", (), {"name": "broken", "scan": lambda self, p: 1 / 0})()):
        scanner.use(engine)
        r = post_assertions(env, statement, [("report.pdf", PDF, "application/pdf")])
        assert r.status_code == 503 and r.json()["detail"]["code"] == "scan-unavailable"
        r = upload_ifc(env)
        assert r.status_code == 503 and r.json()["detail"]["code"] == "scan-unavailable"
    assert env["twin"].calls == [] and document_rows(env) == [] and [p.name for p in stored_files(env)] == ["quarantine"]
