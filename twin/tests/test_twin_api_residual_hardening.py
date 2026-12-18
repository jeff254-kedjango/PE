"""M5.2 WS1 residual hardening — the twin API's security boundary.

  * production starts only when it is told it is production, and only over a link that protects the token;
  * the contract and its documentation pages are a development facility;
  * `iss` / `aud`: a token addressed to someone else is refused; the migration to required claims is staged;
  * identity review is a grant of its own — a staff role is necessary, not sufficient (deny by default);
  * every refusal is an audit event that names the reason and never the credential, and cannot be flooded;
  * the per-process limits do what twin/api/limits.py says, and nothing more;
  * the route inventory is what the application registers, and nothing answers without a session.

The authority and the tokens are the test stand-ins of api_support.py.
"""
from __future__ import annotations

import base64
import ipaddress
import json
import logging

import httpx
import pytest
from fastapi.testclient import TestClient

from PE.twin.api import audit as api_audit
from PE.twin.api import config as api_config
from PE.twin.api import limits as api_limits
from PE.twin.api.app import create_app, stored_idempotency_key
from PE.twin.api.session_authority import AuthorityUnavailable, SessionAuthority
from PE.twin.db import ConfigurationError
from PE.twin.identity import hierarchy as H

from .api_support import Api, SCOPE, api, keys, mint  # noqa: F401
from .operations_support import SCENARIO, ops, point, reviewer_engine, simulated_provenance, ws1_runs, ws1_template  # noqa: F401
from .test_identity_matching import setup_scenarios
from .test_twin_api import decision_body, err

AUDIT = "twin.api.audit"


def events(caplog) -> list[dict]:
    return [json.loads(r.getMessage()) for r in caplog.records if r.name == AUDIT]


def prod_env(keys, **change) -> dict:
    return {"TWIN_ENV": "production", "TWIN_JWT_PUBLIC_KEY_PATH": str(keys["public_path"]), "TWIN_JWT_SCOPE": SCOPE,
            "TWIN_WEESPAS_URL": "https://weespas-authority.internal:8010", "TWIN_WEESPAS_INTROSPECTION_SECRET": "x" * 40,
            **change}


# ---- configuration: production is explicit and fails closed ---------------------------------------------------------
def test_the_api_does_not_start_without_being_told_which_environment_it_is(keys):
    base = {"TWIN_JWT_PUBLIC_KEY_PATH": str(keys["public_path"]), "TWIN_JWT_SCOPE": SCOPE}
    for env in (base, {**base, "TWIN_ENV": ""}, {**base, "TWIN_ENV": "  "}):
        with pytest.raises(ConfigurationError, match="TWIN_ENV is not set"):
            api_config.load(env)
    with pytest.raises(ConfigurationError, match="must be 'production' or 'development'"):
        api_config.load({**base, "TWIN_ENV": "prod"})
    assert api_config.load({**base, "TWIN_ENV": "development"}).production is False
    assert api_config.load(prod_env(keys)).production is True


def test_production_sends_tokens_to_the_authority_over_a_verified_link_only(keys, tmp_path):
    for url in ("http://weespas-authority.internal:8000", "http://10.0.0.7:8010", "http://weespas.internal",
                "HTTP://authority.example", "http://127.0.0.1.evil.example:8010", "http://localhost.evil.example"):
        with pytest.raises(ConfigurationError, match="must be https in production"):
            api_config.load(prod_env(keys, TWIN_WEESPAS_URL=url))
    for url in ("https://weespas-authority.internal:8010", "http://127.0.0.1:8010", "http://localhost:8010", "http://[::1]:8010"):
        assert api_config.load(prod_env(keys, TWIN_WEESPAS_URL=url)).authority_url == url
    # a development instance may talk to a local stand-in over http — said explicitly, not by default
    assert api_config.load({**prod_env(keys, TWIN_WEESPAS_URL="http://stub.internal:9000"), "TWIN_ENV": "development"})
    for url, msg in (("https://user:pw@authority.internal", "carries no credentials"),
                     ("https://authority.internal/?token=abc", "carries no credentials"),
                     ("https://", "must be an http"), ("ldap://authority.internal", "must be an http")):
        with pytest.raises(ConfigurationError, match=msg):
            api_config.load(prod_env(keys, TWIN_WEESPAS_URL=url))
    with pytest.raises(ConfigurationError, match="TWIN_WEESPAS_CA_BUNDLE does not name a readable file"):
        api_config.load(prod_env(keys, TWIN_WEESPAS_CA_BUNDLE=str(tmp_path / "missing-ca.pem")))
    ca = tmp_path / "ca.pem"
    ca.write_text("-----BEGIN CERTIFICATE-----\n-----END CERTIFICATE-----\n")
    assert api_config.load(prod_env(keys, TWIN_WEESPAS_CA_BUNDLE=str(ca))).authority_ca_bundle == str(ca)


def test_the_authority_client_never_disables_verification_and_never_follows_a_redirect():
    a = SessionAuthority("https://authority.internal", "s", ca_bundle="/etc/ssl/private-ca.pem")
    assert a._verify == "/etc/ssl/private-ca.pem"
    assert SessionAuthority("https://authority.internal", "s")._verify is True
    seen = []

    def elsewhere(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(307, headers={"Location": "https://attacker.example/internal/auth/introspect"})
    auth = SessionAuthority("https://authority.internal", "s", transport=httpx.MockTransport(elsewhere))
    with pytest.raises(AuthorityUnavailable, match="status 307"):
        auth.introspect("the-token", {"sub": "u", "sid": "s"})
    assert seen == ["https://authority.internal/internal/auth/introspect"]            # the token went nowhere else

    def with_capabilities(request: httpx.Request) -> httpx.Response:
        assert "the-token" not in str(request.url) and request.headers["X-Service-Secret"] == "s"
        return httpx.Response(200, json={"active": True, "sub": "u", "sid": "s", "role": "staff",
                                         "capabilities": ["twin:identity_review", 7, None]})
    ans = SessionAuthority("https://authority.internal", "s", transport=httpx.MockTransport(with_capabilities)).introspect(
        "the-token", {"sub": "u", "sid": "s"})
    assert ans["capabilities"] == ("twin:identity_review",)


def test_production_refuses_settings_that_widen_who_reviews_or_which_host_is_answered(keys):
    s = api_config.load(prod_env(keys))
    assert (s.review_grant, s.reviewer_subjects) == ("explicit", ())                     # nobody reviews by default
    for change, msg in (({"TWIN_IDENTITY_REVIEW_GRANT": "role"}, "TWIN_IDENTITY_REVIEW_GRANT=role is not allowed in production"),
                        ({"TWIN_IDENTITY_REVIEW_GRANT": "everyone"}, "must be 'explicit' or 'role'"),
                        ({"TWIN_API_ALLOWED_HOSTS": "insar.example,*"}, "must list host names"),
                        ({"TWIN_API_TRUSTED_PROXIES": "the-gateway"}, "IP addresses or CIDR"),
                        ({"TWIN_JWT_REQUIRE_ISS_AUD": "true"}, "needs TWIN_JWT_ISSUER and TWIN_JWT_AUDIENCE"),
                        ({"TWIN_JWT_REQUIRE_ISS_AUD": "yes"}, "must be 'true' or 'false'"),
                        ({"TWIN_API_AUTH_FAILURES_PER_MINUTE": "-1"}, "must be between")):
        with pytest.raises(ConfigurationError, match=msg):
            api_config.load(prod_env(keys, **change))
    dev = api_config.load({**prod_env(keys), "TWIN_ENV": "development"})
    assert dev.review_grant == "role"                                                    # development: stated in config.py
    s = api_config.load(prod_env(keys, TWIN_API_TRUSTED_PROXIES="127.0.0.1, 10.0.0.0/8", TWIN_IDENTITY_REVIEWER_SUBJECTS="a, b"))
    assert s.trusted_proxies == (ipaddress.ip_network("127.0.0.1/32"), ipaddress.ip_network("10.0.0.0/8"))
    assert s.reviewer_subjects == ("a", "b")


def test_the_production_template_is_accepted_and_names_no_reviewer(keys, tmp_path):
    """deploy/twin.env.prod.example, as shipped, with only the key path pointed at a real file."""
    from .conftest import REPO
    env = {}
    for line in (REPO / "deploy" / "twin.env.prod.example").read_text().splitlines():
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env[k] = v
    env["TWIN_JWT_PUBLIC_KEY_PATH"] = str(keys["public_path"])
    assert env["TWIN_WEESPAS_INTROSPECTION_SECRET"] == ""                                # the template carries no secret …
    with pytest.raises(ConfigurationError, match="TWIN_WEESPAS_INTROSPECTION_SECRET are not set"):
        api_config.load(env)                                                             # … and is refused unfilled
    env["TWIN_WEESPAS_INTROSPECTION_SECRET"] = "x" * 48
    s = api_config.load(env)
    assert s.production and s.authority_required and s.authority_url.startswith("https://")
    assert s.review_grant == "explicit" and s.reviewer_subjects == () and not s.jwt_require_iss_aud
    assert "*" not in s.allowed_hosts and s.allowed_hosts and s.cors_origins == ()


# ---- documentation routes --------------------------------------------------------------------------------------------
def test_a_production_instance_serves_no_contract_and_no_documentation_page(api, keys):
    for path in ("/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"):
        assert api.client.get(path).status_code == 200, path                            # development: all of them
    read, review = api.ops.db.api(), reviewer_engine(api.ops.db)
    try:
        app = create_app(prod_env(keys), read_engine=read, review_engine=review, authority=api.authority)
        with TestClient(app) as client:
            for path in ("/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"):
                for method in ("GET", "HEAD"):
                    assert client.request(method, path).status_code == 404, (method, path)
                assert client.get(path, headers=api.staff()).status_code == 404, path    # not for a signed-in user either
            assert client.get("/healthz").status_code == 200
        assert sorted(r.path for r in app.routes if not r.path.startswith("/v1/")) == ["/healthz", "/readyz"]
    finally:
        read.dispose()
        review.dispose()


# ---- the route inventory -------------------------------------------------------------------------------------------
REVIEWER_ROUTES = {("GET", "/v1/candidates/{processing_run_id}/{candidate_id}"), ("GET", "/v1/match-proposals"),
                   ("GET", "/v1/review-queue"), ("GET", "/v1/review-queue/rate"), ("GET", "/v1/match-proposals/{proposal_uid}"),
                   ("GET", "/v1/assets/{wsp_id}/adjudications"), ("POST", "/v1/match-proposals/{proposal_uid}/adjudications"),
                   ("GET", "/v1/adjudications/{request_uid}"),
                   # M7: label sets that accepted contributions made available to the evaluation path
                   ("GET", "/v1/reference-label-sets"),
                   # M10: the quality report of the infrastructure register, over what the read credential sees (C0)
                   ("GET", "/v1/infrastructure/quality")}
# M7: the CSV contribution path (twin/api/contributions.py) — for an account that was granted data contribution
CONTRIBUTOR_ROUTES = {("POST", "/v1/contributions"), ("GET", "/v1/contributions"), ("GET", "/v1/contributions/contract"),
                      ("GET", "/v1/contributions/{submission_uid}")}
SESSION_ROUTES = {("GET", "/v1/me"), ("GET", "/v1/assets"), ("POST", "/v1/assets/search"), ("GET", "/v1/assets/{wsp_id}"),
                  ("GET", "/v1/assets/{wsp_id}/xrefs"), ("GET", "/v1/assets/{wsp_id}/geometry-versions"),
                  ("GET", "/v1/assets/{wsp_id}/lineage"), ("GET", "/v1/assets/{wsp_id}/attributes"),
                  ("GET", "/v1/assets/{wsp_id}/hierarchy"), ("GET", "/v1/xrefs/resolve"),
                  ("GET", "/v1/assets/{wsp_id}/observations"),                   # M5.2 WS2
                  # M6: 3D content (twin/api/tiles3d.py) — for any session, like the assets it is drawn from
                  ("GET", "/v1/3d"), ("GET", "/v1/3d/tiles/{path:path}"), ("GET", "/v1/3d/terrain/{z}/{x}/{y}.png"),
                  # M8: flood layers (twin/api/flood.py) — coverage states and scenario metadata, never a hazard value
                  ("GET", "/v1/flood/coverage"), ("GET", "/v1/flood/products"), ("GET", "/v1/flood/at"),
                  # M9: landslide layers (twin/api/landslide.py) — coverage states and product metadata, never a value
                  ("GET", "/v1/landslide/coverage"), ("GET", "/v1/landslide/products"), ("GET", "/v1/landslide/at"),
                  # M10: critical infrastructure (twin/api/infrastructure.py) — coverage states and public (class C0)
                  # assets for any session; sensitive (class C4) assets through the same routes only under an Owner
                  # grant that the DATABASE checks (twin 0026), with a reason, audited
                  ("GET", "/v1/infrastructure/coverage"), ("GET", "/v1/infrastructure/assets"),
                  ("GET", "/v1/infrastructure/assets/{wsp_id}"), ("GET", "/v1/infrastructure/restricted"),
                  ("GET", "/v1/infrastructure/export"),
                  # M11 Core: geometric urban measurements (twin/api/urban.py) — for any session; every answer labelled
                  # geometric and "not a statutory/legal determination"
                  ("GET", "/v1/urban/status"), ("GET", "/v1/urban/sun"), ("GET", "/v1/urban/shadow"),
                  ("GET", "/v1/urban/sunlight"), ("GET", "/v1/urban/separation"), ("GET", "/v1/urban/setbacks"),
                  ("GET", "/v1/urban/wards"), ("GET", "/v1/urban/privacy"),
                  # M12: building condition and BIM (twin/api/condition.py) — for any session: the public answer;
                  # owner records, the BIM record and its files only under an ownership link in force that the
                  # DATABASE checks (twin 0028), audited
                  ("GET", "/v1/condition/vocabulary"), ("GET", "/v1/condition/bim/profile"),
                  ("GET", "/v1/assets/{wsp_id}/condition"), ("POST", "/v1/assets/{wsp_id}/condition/owner-link"),
                  ("POST", "/v1/assets/{wsp_id}/condition/submissions"), ("GET", "/v1/assets/{wsp_id}/bim"),
                  ("POST", "/v1/condition/bim"), ("POST", "/v1/assets/{wsp_id}/bim/{product_uid}/withdrawal"),
                  ("GET", "/v1/assets/{wsp_id}/bim/tiles/{name}")}
OPEN_ROUTES = {("GET", "/healthz"), ("GET", "/readyz")}


def _dependencies(dependant, seen=None) -> set:
    seen = set() if seen is None else seen
    for d in dependant.dependencies:
        seen.add(getattr(d.call, "__name__", ""))
        _dependencies(d, seen)
    return seen


def test_the_route_inventory_is_exactly_this_and_every_data_route_requires_a_session(api):
    """35 application routes: 33 under /v1 (20 for any session — 3 of them the M6 3D content routes added on
    2026-12-03, 3 the M8 flood coverage / product-metadata routes added on 2026-12-06 and 3 the M9 landslide coverage /
    product-metadata routes added on 2026-12-07 —, 9 for an identity reviewer and, since M7 (2026-12-04), 4 for a data
    contributor; 3 of the 35 are POST) and 2 unauthenticated service probes.
    (24 before M7: the 4 contribution routes and the reviewer's reference-label-set listing were added; 29 before M8;
    32 before M9.)
    Since M10 (2026-12-15): 41 application routes — 39 under /v1: 25 for any session (the 5 infrastructure routes
    added) and 10 for an identity reviewer (the infrastructure quality report added); still 3 POST. (35 before M10.)
    Since M11 Core (2026-12-16): 49 application routes — 47 under /v1: 33 for any session (the 8 urban routes added);
    still 3 POST. (41 before M11.)
    Since M12 (2026-12-17): 58 application routes — 56 under /v1: 42 for any session (the 9 building-condition and
    BIM routes added); 7 POST. (49 before M12.)
    Development adds 4 framework routes (the contract and its pages). Nothing is mounted: the 3D tiles are served by
    routes with the session dependency, not by a static mount. A route added without a session dependency fails here."""
    from fastapi.routing import APIRoute
    from starlette.routing import Mount
    assert not [r for r in api.app.routes if isinstance(r, Mount)]
    found = {}
    for r in api.app.routes:
        if isinstance(r, APIRoute):
            for m in r.methods:
                found[(m, r.path)] = _dependencies(r.dependant)
    assert set(found) == REVIEWER_ROUTES | SESSION_ROUTES | CONTRIBUTOR_ROUTES | OPEN_ROUTES and len(found) == 58
    for key in REVIEWER_ROUTES:
        assert {"reviewer", "authenticate"} <= found[key], key
    for key in CONTRIBUTOR_ROUTES:
        assert {"contributor", "authenticate"} <= found[key] and "reviewer" not in found[key], key
    for key in SESSION_ROUTES:
        assert "authenticate" in found[key] and not found[key] & {"reviewer", "contributor"}, key
    for key in OPEN_ROUTES:
        assert not found[key] & {"reviewer", "authenticate"}
    framework = sorted(r.path for r in api.app.routes if not isinstance(r, APIRoute))
    assert framework == ["/docs", "/docs/oauth2-redirect", "/openapi.json", "/redoc"]


def test_no_method_reaches_a_data_route_without_a_session_and_no_other_method_exists(api):
    wsp, uid = "wsp:bld:01ARZ3NDEKTSV4RRFFQ69G5FAV", "00000000-0000-4000-8000-000000000000"
    fill = {"{wsp_id}": wsp, "{proposal_uid}": uid, "{request_uid}": uid, "{processing_run_id}": "m4run-0123456789abcdef",
            "{candidate_id}": "c-1", "{path:path}": "nairobi/tiles/r.glb", "{z}": "12", "{x}": "2466", "{y}": "2062",
            "{submission_uid}": uid}
    for method, template in sorted(REVIEWER_ROUTES | SESSION_ROUTES | CONTRIBUTOR_ROUTES):
        path = template
        for k, v in fill.items():
            path = path.replace(k, v)
        for m in ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
            r = api.client.request(m, path, json={} if m in ("POST", "PUT", "PATCH") else None)
            if m == method:
                assert r.status_code == 401, (m, path, r.status_code)
            else:
                # another method on the same path: either no such operation (405) or another registered operation,
                # which needs a session as well (401) — never an answer
                assert r.status_code in (401, 405), (m, path, r.status_code)
            assert "wsp_id" not in r.text and "features" not in r.text
        # a user's session on a reviewer route is refused whatever the method
        if (method, template) in REVIEWER_ROUTES:
            r = api.client.request(method, path, headers=api.user(), json={} if method == "POST" else None)
            assert r.status_code in (403, 422), (method, path, r.status_code)             # 422: the body is checked first
        # … and so is a session that was not granted data contribution on a contributor route — staff included
        if (method, template) in CONTRIBUTOR_ROUTES:
            for headers in (api.user(), api.staff(), api.admin()):
                r = api.client.request(method, path, headers=headers, json={} if method == "POST" else None)
                assert r.status_code == 403, (method, path, r.status_code)
    # no token, no question to the authority
    assert api.authority.calls <= len(REVIEWER_ROUTES) + 3 * len(CONTRIBUTOR_ROUTES)


# ---- iss / aud -----------------------------------------------------------------------------------------------------
def test_a_token_addressed_to_another_audience_or_from_another_issuer_is_refused(api, keys, caplog):
    me = lambda tok: api.client.get("/v1/me", headers={"Authorization": "Bearer " + tok})   # noqa: E731
    assert me(mint(keys)).status_code == 200                                              # today's token: no iss, no aud
    caplog.set_level(logging.INFO, logger=AUDIT)
    # this API was told no audience: a token that names one is for someone else
    for extra, reason in (({"aud": "commerce"}, "wrong_audience"), ({"aud": ["commerce", "mobility"]}, "wrong_audience"),
                          ({"iss": "https://evil.example"}, "wrong_issuer"), ({"aud": 7}, "wrong_audience")):
        caplog.clear()
        assert err(me(mint(keys, **extra))) == (401, "unauthenticated"), extra
        assert [e["reason"] for e in events(caplog)] == [reason]
    assert api.authority.calls == 1                                                       # refused before the authority is asked


def test_the_issuer_and_audience_migration_is_staged_and_then_strict(ops, keys):
    """Stage 1 — the verifier is told what to expect: tokens without the claims still work (Weespas does not mint
    them yet), tokens WITH them must match. Stage 2 — required: a token without them is refused."""
    expect = {"TWIN_JWT_ISSUER": "https://weespas.example", "TWIN_JWT_AUDIENCE": "twin-api"}
    good = {"iss": "https://weespas.example", "aud": "twin-api"}
    for strict in (False, True):
        a = Api(ops, keys, env={**expect, "TWIN_JWT_REQUIRE_ISS_AUD": "true" if strict else "false"})
        try:
            code = lambda **extra: a.client.get("/v1/me", headers={"Authorization": "Bearer " + mint(keys, **extra)}).status_code  # noqa: E731
            assert code(**good) == 200
            assert code(iss=good["iss"], aud=["insar-api", "twin-api"]) == 200            # one of several audiences
            assert code(iss=good["iss"], aud="insar-api") == 401
            assert code(iss=good["iss"], aud=["insar-api"]) == 401
            assert code(iss="https://weespas.example.evil.test", aud="twin-api") == 401
            assert code(iss=good["iss"] + "/", aud="twin-api") == 401                     # exact comparison
            assert code() == (401 if strict else 200)                                     # the token Weespas mints today
            assert code(iss=good["iss"]) == (401 if strict else 200)                      # one claim is not both
            assert code(aud="twin-api") == (401 if strict else 200)
        finally:
            a.close()


def test_a_token_is_valid_only_inside_its_own_interval(api, keys):
    import datetime as dt
    now = dt.datetime.now(dt.timezone.utc)
    me = lambda tok: api.client.get("/v1/me", headers={"Authorization": "Bearer " + tok}).status_code   # noqa: E731
    assert me(mint(keys, nbf=now - dt.timedelta(seconds=5), iat=now - dt.timedelta(seconds=5))) == 200
    assert me(mint(keys, nbf=now + dt.timedelta(minutes=5))) == 401                        # not yet valid
    assert me(mint(keys, iat=now + dt.timedelta(minutes=5))) == 401                        # issued in the future
    assert me(mint(keys, ttl_s=-1)) == 401                                                 # no leeway after expiry
    assert me(mint(keys, exp=None)) == 401                                                 # no expiry at all


# ---- identity review is a grant of its own ---------------------------------------------------------------------------
def test_under_the_explicit_grant_a_staff_role_alone_does_not_review(ops, keys, caplog):
    setup_scenarios(ops)
    a = Api(ops, keys, env={"TWIN_IDENTITY_REVIEW_GRANT": "explicit", "TWIN_IDENTITY_REVIEWER_SUBJECTS": "weespas-admin-0001"})
    try:
        caplog.set_level(logging.INFO, logger=AUDIT)
        # staff, not named: a signed-in user like any other
        me = a.client.get("/v1/me", headers=a.staff()).json()
        assert (me["role"], me["is_reviewer"], me["review_grant"], me["permissions"]) == ("staff", False, "none", ["assets:read"])
        assert err(a.client.get("/v1/review-queue", headers=a.staff())) == (403, "forbidden")
        assert err(a.client.get("/v1/match-proposals", headers=a.staff())) == (403, "forbidden")
        denied = [e for e in events(caplog) if e["event"] == "authz.denied"]
        assert len(denied) == 2 and {e["reason"] for e in denied} == {"not_identity_reviewer"}
        assert denied[0]["subject"] == "weespas-user-0042" and denied[0]["role"] == "staff" and denied[0]["route"] == "/v1/review-queue"
        # admin, named: reviews — and the grant is on record
        me = a.client.get("/v1/me", headers=a.admin()).json()
        assert (me["is_reviewer"], me["review_grant"]) == (True, "subject") and "adjudications:write" in me["permissions"]
        assert a.client.get("/v1/review-queue", headers=a.admin()).status_code == 200
        # a named account WITHOUT a reviewer role does not review: the role stays necessary
        a.app.state.settings = api_config.load({**a.env, "TWIN_IDENTITY_REVIEWER_SUBJECTS": "weespas-user-0007,weespas-admin-0001"})
        assert err(a.client.get("/v1/review-queue", headers=a.user())) == (403, "forbidden")
        # a capability claimed in the TOKEN is not a grant …
        forged = {"Authorization": "Bearer " + mint(keys, capabilities=["twin:identity_review"], role="staff")}
        assert err(a.client.get("/v1/review-queue", headers=forged)) == (403, "forbidden")
        # … the same capability in the session authority's answer is
        real = a.authority.introspect

        def with_capability(token, payload):
            ans = real(token, payload)
            return ans and {**ans, "capabilities": ("twin:identity_review",)}
        a.authority.introspect = with_capability
        me = a.client.get("/v1/me", headers=a.staff()).json()
        assert (me["is_reviewer"], me["review_grant"]) == (True, "capability")
        assert a.client.get("/v1/me", headers=a.user()).json()["is_reviewer"] is False     # capability without the role: no
    finally:
        a.close()


def test_a_decision_records_the_grant_its_reviewer_held(ops, keys):
    s = setup_scenarios(ops)
    a = Api(ops, keys, env={"TWIN_IDENTITY_REVIEW_GRANT": "explicit", "TWIN_IDENTITY_REVIEWER_SUBJECTS": "weespas-user-0042"})
    try:
        a.start_worker()
        p = ops.proposal(candidate_id=ops.candidate("SAME", "microsoft"), b_wsp=s["assets"]["SAME"].wsp_id)
        url = f"/v1/match-proposals/{p['proposal_uid']}/adjudications"
        assert err(a.post(url, decision_body(p), headers=a.admin(), **{"Idempotency-Key": "grant-key-0001"})) == (403, "forbidden")
        assert ops.scalar("SELECT count(*) FROM adjudication_request") == 0
        r = a.post(url, decision_body(p), **{"Idempotency-Key": "grant-key-0002"})
        assert r.status_code == 201, r.text
        ev = ops.scalar("SELECT authorization_evidence FROM adjudication_request")
        assert ev["review_grant"] == "subject" and ev["role_at_decision"] == "staff" and ev["token_alg"] == "RS256"
    finally:
        a.close()


# ---- audit events ----------------------------------------------------------------------------------------------------
def test_every_refusal_is_an_audit_event_that_names_the_reason_and_never_the_credential(api, keys, caplog):
    caplog.set_level(logging.DEBUG)
    rid = "audit-test-request-0001"
    tokens = {"expired": mint(keys, ttl_s=-5), "foreign": mint(keys, key=keys["foreign_private"]),
              "scope": mint(keys, scope="commerce_trade"), "revoked": mint(keys, sid="sess-revoked"), "user": mint(keys, "weespas-user-0007", role="user"),
              "staff": mint(keys)}
    hdr = lambda t: {"Authorization": "Bearer " + t, "X-Request-ID": rid}   # noqa: E731
    assert api.client.get("/v1/me", headers={"X-Request-ID": rid}).status_code == 401
    basic = base64.b64encode(b"some-user:some-passphrase").decode()                     # another scheme: not a Weespas session
    assert api.client.get("/v1/me", headers={"Authorization": "Basic " + basic, "X-Request-ID": rid}).status_code == 401
    assert api.client.get("/v1/me", headers=hdr("not.a.token")).status_code == 401
    for name in ("expired", "foreign", "scope", "revoked"):
        assert api.client.get("/v1/assets/wsp:bld:01ARZ3NDEKTSV4RRFFQ69G5FAV", headers=hdr(tokens[name])).status_code == 401, name
    assert api.client.get("/v1/review-queue", headers=hdr(tokens["user"])).status_code == 403
    api.authority.down = True
    assert api.client.get("/v1/me", headers=hdr(tokens["staff"])).status_code == 503
    api.authority.down = False
    got = events(caplog)
    assert [(e["event"], e["status"], e["reason"]) for e in got] == [
        ("auth.denied", 401, "missing_token"), ("auth.denied", 401, "missing_token"), ("auth.denied", 401, "invalid_token"),
        ("auth.denied", 401, "expired_token"), ("auth.denied", 401, "invalid_token"), ("auth.denied", 401, "wrong_scope"),
        ("auth.denied", 401, "session_inactive"), ("authz.denied", 403, "not_identity_reviewer"),
        ("auth.unavailable", 503, "authority_unavailable")]
    for e in got:
        assert e["request_id"] == rid and e["method"] == "GET" and e["client"] == "testclient" and e["at"] > 0
        assert e["route"] in ("/v1/me", "/v1/assets/{wsp_id}", "/v1/review-queue")        # the template, not the path
    # who: only once the signature was verified
    assert "subject" not in got[2] and "subject" not in got[3] and "subject" not in got[4]
    assert got[5]["subject"] == "weespas-user-0042" and len(got[5]["token_fp"]) == 16
    assert got[7]["subject"] == "weespas-user-0007" and got[7]["role"] == "user" and got[7]["session_id"] == "sess-1"
    # never the credential — in the audit events or in any other log line of the run
    everything = "\n".join(r.getMessage() for r in caplog.records)
    for secret in (*tokens.values(), "not.a.token", basic, "Bearer ", keys["private"][:60]):
        assert secret not in everything
    for t in tokens.values():
        assert t.split(".")[2] not in everything and t.split(".")[1] not in everything     # no part of a token either


def test_an_audit_event_is_one_line_whatever_a_client_sends(api, keys, caplog):
    caplog.set_level(logging.INFO, logger=AUDIT)
    forged = 'x"}\n{"event":"auth.granted","subject":"attacker"}'
    r = api.client.get("/v1/assets/wsp:bld:%0A%7B%22event%22%3A%22forged%22%7D", headers={"X-Request-ID": "bad\nid"})
    assert r.status_code == 401
    r = api.client.get("/v1/me", headers={"Authorization": "Bearer " + mint(keys, sub=forged)})
    assert r.status_code == 401                                                           # no such account at the authority
    lines = [rec.getMessage() for rec in caplog.records if rec.name == AUDIT]
    assert len(lines) == 2 and all("\n" not in line and "\r" not in line for line in lines)
    first, second = (json.loads(line) for line in lines)
    assert first["route"] == "/v1/assets/{wsp_id}" and "forged" not in lines[0]           # the path a client typed is not logged
    assert first["request_id"] != "bad\nid" and len(first["request_id"]) == 32            # a forged request id is replaced
    assert second["subject"] == forged[:200] and second["event"] == "auth.denied"         # data, inside one JSON string
    with pytest.raises(ValueError, match="not an audit field"):
        api_audit.record("x", authorization="Bearer abc")                                 # a field that is not on the list
    assert api_audit.record("x", detail="a" * 5000)["detail"] == "a" * 200


def test_a_flood_of_refusals_does_not_flood_the_log(api, caplog):
    caplog.set_level(logging.INFO, logger=AUDIT)
    for _ in range(300):
        assert api.client.get("/v1/me").status_code == 401
    got = events(caplog)
    assert len(got) == 20 and {e["reason"] for e in got} == {"missing_token"}             # the budget of one (client, reason)
    # another reason from the same client still gets its own lines
    assert api.client.get("/v1/me", headers={"Authorization": "Bearer nonsense"}).status_code == 401
    assert events(caplog)[-1]["reason"] == "invalid_token"
    api.app.state.denials.flush()
    summary = [e for e in events(caplog) if e["event"] == "audit.suppressed"]
    assert len(summary) == 1 and summary[0]["suppressed"] == 280 and summary[0]["reason"] == "missing_token"


def test_the_denial_log_is_bounded_and_reports_what_it_dropped(caplog):
    caplog.set_level(logging.INFO, logger=AUDIT)
    now = [0.0]
    log = api_audit.DenialLog(burst=2, window_s=60, max_keys=3, clock=lambda: now[0])
    for i in range(10):                                                                   # ten clients, three budgets
        for _ in range(3):
            log.denied("auth.denied", client=f"198.51.100.{i}", reason="invalid_token", status=401)
    assert len(log._state) <= 3 + 1                                                       # three clients and the overflow budget
    written = [e for e in events(caplog) if e["event"] == "auth.denied"]
    assert len(written) == 3 * 2 + 2                                                      # 2 per tracked client, 2 for all the others
    now[0] = 61.0
    caplog.clear()
    assert log.denied("auth.denied", client="198.51.100.0", reason="invalid_token", status=401) is True
    got = events(caplog)
    assert got[0]["event"] == "audit.suppressed" and got[0]["suppressed"] == 1 and got[1]["event"] == "auth.denied"


def test_reviewer_operations_are_audit_events_without_the_secrets_of_the_operation(api, caplog):
    s = setup_scenarios(api.ops)
    api.start_worker()
    caplog.set_level(logging.DEBUG)
    p = api.ops.proposal(candidate_id=api.ops.candidate("SAME", "microsoft"), b_wsp=s["assets"]["SAME"].wsp_id)
    url = f"/v1/match-proposals/{p['proposal_uid']}/adjudications"
    body = decision_body(p)
    body["reason"] = "the reviewer's private reasoning 7f3a"
    key = "idem-key-secret-0001"
    first = api.post(url, body, **{"Idempotency-Key": key})
    again = api.post(url, body, **{"Idempotency-Key": key})
    assert (first.status_code, again.status_code) == (201, 200)
    filed = [e for e in events(caplog) if e["event"] == "review.decision_filed"]
    assert [(e["proposal_uid"], e["outcome"], e["replay"], e["subject"], e["role"]) for e in filed] == [
        (p["proposal_uid"], "same", False, "weespas-user-0042", "staff"), (p["proposal_uid"], "same", True, "weespas-user-0042", "staff")]
    assert filed[0]["request_uid"] == first.json()["request_uid"] == filed[1]["request_uid"] and filed[0]["request_id"]
    everything = "\n".join(r.getMessage() for r in caplog.records)
    assert key not in everything and "private reasoning" not in everything and p["evidence_fingerprint"] not in everything
    # the durable record is the database row, with the stored (namespaced) key and the reason
    row = api.ops.scalar("SELECT jsonb_build_array(reviewer_subject, reason, idempotency_key) FROM adjudication_request")
    assert row == ["weespas-user-0042", body["reason"], f"weespas-user-0042:{key}"]

    # a restricted read: the durable audit row AND an event; a user's attempt is an event that says what was refused
    w = api.ops.worker()
    try:
        prov = simulated_provenance(api.ops.db)
        b = s["assets"]["FAR"]
        dw = H.register_unit(w, kind="dwelling", provenance_uid=prov, basis="synthetic", actor_subject="weespas-user-0042",
                             idempotency_key="audit-dwelling-001", parent_wsp_id=b.wsp_id)
    finally:
        w.dispose()
    caplog.clear()
    assert api.client.get(f"/v1/assets/{dw['wsp_id']}", headers=api.user()).status_code == 404
    r = api.client.get(f"/v1/assets/{dw['wsp_id']}", headers={**api.staff(), "X-Access-Reason": "synthetic check of the audit path"})
    assert r.status_code == 200
    got = events(caplog)
    assert [(e["event"], e.get("reason"), e.get("action")) for e in got] == [
        ("request.denied", "restricted_record_not_disclosed", "asset.read_restricted"),
        ("review.restricted_read", None, "asset.read_restricted")]
    assert got[0]["subject"] == "weespas-user-0007" and got[1]["subject"] == "weespas-user-0042"
    assert "synthetic check of the audit path" not in "\n".join(r.getMessage() for r in caplog.records)
    # twin 0021: the committed request and the read, both attributed to the verified reviewer
    assert api.ops.rows("SELECT subject, action FROM restricted_access_audit WHERE reason = 'synthetic check of the audit "
                        "path' ORDER BY at") == [("weespas-user-0042", "asset.read_requested"),
                                                 ("weespas-user-0042", "asset.read_restricted")]


# ---- limits ----------------------------------------------------------------------------------------------------------
def test_the_client_address_cannot_be_chosen_by_the_client():
    nets = (ipaddress.ip_network("127.0.0.1/32"), ipaddress.ip_network("10.0.0.0/8"))
    ca = api_limits.client_address
    assert ca("203.0.113.9", None, ()) == ("203.0.113.9", True)
    assert ca("203.0.113.9", "1.2.3.4", ()) == ("203.0.113.9", True)                      # an untrusted peer's header is ignored
    assert ca("203.0.113.9", "1.2.3.4", nets) == ("203.0.113.9", True)
    assert ca("127.0.0.1", None, ()) == ("127.0.0.1", False)                              # loopback: many clients, no limit key
    assert ca("127.0.0.1", "198.51.100.7", ()) == ("127.0.0.1", False)                    # … and the header is still ignored
    assert ca("127.0.0.1", "198.51.100.7", nets) == ("198.51.100.7", True)                # the gateway's word is taken
    assert ca("127.0.0.1", "6.6.6.6, 198.51.100.7, 10.1.2.3", nets) == ("198.51.100.7", True)   # right-most untrusted hop
    assert ca("127.0.0.1", "198.51.100.7, garbage", nets) == ("127.0.0.1", False)         # a malformed chain is not trusted
    assert ca("127.0.0.1", "10.0.0.1, 10.0.0.2", nets) == ("127.0.0.1", False)            # only proxies in the chain
    assert ca("testclient", "1.2.3.4", nets) == ("testclient", False) and ca(None, None, nets) == ("unknown", False)
    assert ca("::1", "2001:db8::7", (ipaddress.ip_network("::1/128"),)) == ("2001:db8::7", True)


def test_the_window_limit_counts_per_key_and_forgets_after_the_window():
    now = [0.0]
    w = api_limits.WindowLimit(3, window_s=60, max_keys=2, clock=lambda: now[0])
    assert [w.allow("a") for _ in range(5)] == [True, True, True, False, False]
    assert w.allow("b") is True and w.exceeded("b") is False
    now[0] = 59.9
    assert w.exceeded("a") is True
    now[0] = 60.0
    assert w.exceeded("a") is False and w.allow("a") is True
    for k in ("c", "d", "e"):
        w.record(k)
    assert len(w._events) <= 2                                                            # bounded
    off = api_limits.WindowLimit(0)
    assert all(off.allow("a") for _ in range(100))


def _client_app(ops, keys, peer, **env):
    a = Api(ops, keys, env=env)
    a.client.close()
    a.client = TestClient(a.app, client=(peer, 50000))
    return a


def test_repeated_authentication_failures_from_one_address_are_cut_off_before_any_work(ops, keys, caplog):
    a = _client_app(ops, keys, "203.0.113.9", TWIN_API_AUTH_FAILURES_PER_MINUTE="3")
    try:
        caplog.set_level(logging.INFO, logger=AUDIT)
        bad = {"Authorization": "Bearer " + mint(keys, key=keys["foreign_private"])}
        assert a.client.get("/v1/me", headers=a.staff()).status_code == 200               # successes are never counted
        for _ in range(3):
            assert a.client.get("/v1/me", headers=bad).status_code == 401
        calls = a.authority.calls
        r = a.client.get("/v1/me", headers=a.staff())                                     # even a valid token, from that address
        assert err(r) == (429, "rate_limited") and r.headers["Retry-After"] == "60"
        assert a.authority.calls == calls                                                 # the authority was not asked
        assert events(caplog)[-1]["event"] == "ratelimit.denied" and events(caplog)[-1]["reason"] == "auth_failure_limit"
        assert a.client.get("/healthz").status_code == 200
        # another address is not affected
        other = TestClient(a.app, client=("198.51.100.20", 50000))
        assert other.get("/v1/me", headers=a.staff()).status_code == 200
        other.close()
    finally:
        a.close()


def test_the_gateway_address_is_never_a_limit_key_unless_it_is_a_trusted_proxy(ops, keys):
    """Behind the gateway every request comes from 127.0.0.1: limiting on it would let one client lock everyone out."""
    a = _client_app(ops, keys, "127.0.0.1", TWIN_API_AUTH_FAILURES_PER_MINUTE="2")
    try:
        for _ in range(10):
            assert a.client.get("/v1/me").status_code == 401                              # never 429
        assert a.client.get("/v1/me", headers=a.staff()).status_code == 200
        # a forwarded header from a peer that is not a trusted proxy changes nothing
        for _ in range(5):
            assert a.client.get("/v1/me", headers={"X-Forwarded-For": "198.51.100.7"}).status_code == 401
    finally:
        a.close()
    a = _client_app(ops, keys, "127.0.0.1", TWIN_API_AUTH_FAILURES_PER_MINUTE="2", TWIN_API_TRUSTED_PROXIES="127.0.0.1")
    try:
        attacker, honest = {"X-Forwarded-For": "198.51.100.7"}, {"X-Forwarded-For": "198.51.100.8"}
        assert [a.client.get("/v1/me", headers=attacker).status_code for _ in range(4)] == [401, 401, 429, 429]
        assert a.client.get("/v1/me", headers={**a.staff(), **honest}).status_code == 200  # the client next door is served
        # the attacker cannot hide behind a header it controls: its own address is the right-most untrusted hop
        assert a.client.get("/v1/me", headers={"X-Forwarded-For": "8.8.8.8, 198.51.100.7"}).status_code == 429
    finally:
        a.close()


def test_one_reviewer_cannot_file_decisions_without_bound(ops, keys):
    s = setup_scenarios(ops)
    a = Api(ops, keys, env={"TWIN_API_DECISIONS_PER_MINUTE": "2"})
    try:
        a.start_worker()
        p = ops.proposal(candidate_id=ops.candidate("SAME", "microsoft"), b_wsp=s["assets"]["SAME"].wsp_id)
        url = f"/v1/match-proposals/{p['proposal_uid']}/adjudications"
        codes = [a.post(url, decision_body(p), **{"Idempotency-Key": "limit-key-0001"}).status_code for _ in range(4)]
        assert codes == [201, 200, 429, 429]                                              # a replay counts: it is a request
        assert ops.scalar("SELECT count(*) FROM adjudication_request") == 1
        # another reviewer has their own budget
        assert a.post(url, decision_body(p), headers=a.admin(), **{"Idempotency-Key": "limit-key-0002"}).status_code in (201, 409)
        # reads are not affected
        assert a.client.get("/v1/review-queue", headers=a.staff()).status_code == 200
    finally:
        a.close()


def test_only_the_configured_host_names_are_answered(ops, keys):
    a = Api(ops, keys, env={"TWIN_API_ALLOWED_HOSTS": "insar.weespas.example,testserver"})
    try:
        assert a.client.get("/healthz").status_code == 200
        assert a.client.get("/healthz", headers={"Host": "insar.weespas.example"}).status_code == 200
        assert a.client.get("/healthz", headers={"Host": "evil.example"}).status_code == 400
        assert a.client.get("/v1/me", headers={**a.staff(), "Host": "evil.example"}).status_code == 400
    finally:
        a.close()


# ---- idempotency -----------------------------------------------------------------------------------------------------
def test_stored_idempotency_keys_cannot_collide_between_reviewers():
    import hashlib
    k = stored_idempotency_key
    assert k("42", "decision-key-0001") == "42:decision-key-0001"                        # the form existing rows have
    # a long combination keeps the hash existing rows have (a retry filed before this change still matches)
    long_key = "k" * 200
    assert k("42", long_key) == "sha256:" + hashlib.sha256(f"42:{long_key}".encode()).hexdigest()
    assert k("42", long_key) != k("43", long_key) and len(k("42", long_key)) == 71
    # the ambiguity a ':' in a subject would create: a:b + c  vs  a + b:c
    assert k("a", "b:cccccccc") == "a:b:cccccccc"
    assert k("a:b", "cccccccc").startswith("sha256v2:") and k("a:b", "cccccccc") != k("a", "b:cccccccc")
    # length-prefixed: no two (subject, key) pairs with ':' in the subject hash the same text
    assert len({k("a:", "b:cccccccc"), k("a:b", ":cccccccc"), k("a:b:", "cccccccc"), k("a:b", "cccccccc")}) == 4
    # a subject that spells a hashed prefix cannot produce another reviewer's stored key
    victim = k("42", long_key)
    assert k("sha256", victim[len("sha256:"):]) != victim and k("sha256", "0" * 64).startswith("sha256v2:")
    assert k("sha256v2", "0" * 64).startswith("sha256v2:") and k("sha256v2", "0" * 64) != "sha256v2:" + "0" * 64
    # the three namespaces never meet: plain keys start with a subject that is neither prefix
    seen = {k(s, key) for s in ("1", "11", "1:1", "sha256", "sha256v2", "a" * 190) for key in ("11111111", "1:111111", "1" * 64, "k" * 150)}
    assert len(seen) == 24
    assert all(len(v) <= 200 for v in seen)


def test_one_key_is_one_request_per_reviewer_however_often_and_however_concurrently_it_is_sent(ops, keys):
    import threading
    s = setup_scenarios(ops)
    a = Api(ops, keys, env={"TWIN_API_DECISION_WAIT_S": "0", "TWIN_API_DECISIONS_PER_MINUTE": "1000"})     # no worker: answers 202
    try:
        p = ops.proposal(candidate_id=ops.candidate("SAME", "microsoft"), b_wsp=s["assets"]["SAME"].wsp_id)
        url = f"/v1/match-proposals/{p['proposal_uid']}/adjudications"
        out, gate = [], threading.Barrier(8)

        def send(headers, body):
            gate.wait()
            r = a.client.post(url, json=body, headers={**headers, "Idempotency-Key": "racing-key-0001"})
            out.append((r.status_code, r.json().get("request_uid"), r.json().get("replay")))
        staff, admin = a.staff(), a.admin()
        threads = [threading.Thread(target=send, args=(staff if i < 6 else admin, decision_body(p))) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
        assert len(out) == 8 and {c for c, _, _ in out} == {202}, out                      # filed, not yet decided
        # ONE request per reviewer: the staff's six sends are one row, the admin's two another — the same key text
        rows = ops.rows("SELECT reviewer_subject, idempotency_key, count(*) OVER () FROM adjudication_request ORDER BY 1")
        assert [(r[0], r[1], r[2]) for r in rows] == [("weespas-admin-0001", "weespas-admin-0001:racing-key-0001", 2),
                                                      ("weespas-user-0042", "weespas-user-0042:racing-key-0001", 2)]
        assert len({uid for _, uid, _ in out}) == 2 and sum(1 for _, _, replay in out if replay is False) == 2
        # the same key with another decision is a conflict, for that reviewer only; nothing is filed
        r = a.post(url, decision_body(p, outcome="different"), **{"Idempotency-Key": "racing-key-0001"})
        assert err(r) == (409, "idempotency_conflict")
        assert ops.scalar("SELECT count(*) FROM adjudication_request") == 2
        # a retry after an answer that never arrived (the client cannot know): the worker has decided meanwhile —
        # the retry returns THAT decision and files nothing; of the two reviewers' requests one is applied, one refused
        import time
        a.start_worker()
        deadline = time.monotonic() + 30
        while ops.scalar("SELECT count(*) FROM identity_adjudication") < 2 and time.monotonic() < deadline:
            time.sleep(0.1)
        retry = a.post(url, decision_body(p), **{"Idempotency-Key": "racing-key-0001"})
        other = a.post(url, decision_body(p), headers=admin, **{"Idempotency-Key": "racing-key-0001"})
        assert sorted((retry.status_code, other.status_code)) == [200, 409], (retry.text, other.text)
        assert ops.scalar("SELECT count(*) FROM adjudication_request") == 2
        assert ops.rows("SELECT status, count(*) FROM identity_adjudication GROUP BY 1 ORDER BY 1") == [("applied", 1), ("refused", 1)]
        assert ops.scalar("SELECT count(*) FROM identity_resolution") == 1                 # the candidate was resolved once
    finally:
        a.close()
