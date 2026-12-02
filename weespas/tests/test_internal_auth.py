"""POST /internal/auth/introspect — the session authority commerce and InSAR ask on every
protected request (routers/internal_auth.py, SECURITY.md §11.12).

The trust boundary: each caller authenticates with its own secret, may only introspect tokens
of its own audience, gets an answer only about a genuine Weespas-signed token, and is refused
(503 — it then fails closed) when nothing is configured. The answer itself is the authority's
read of the database; device / account revocation through it is covered end-to-end in
test_device_sessions.py and, across real processes, dev/e2e/downstream_revocation_e2e.py.
"""
from datetime import datetime, timedelta, timezone

import pytest
import jwt as pyjwt

from PE.weespas.core.config import Settings, settings
from PE.weespas.models.user import User
from PE.weespas.services import session_service
from tests.auth_helpers import device_token, make_user
from tests.test_auth_flows import ctx  # noqa: F401  (fixture)

C_SECRET = "commerce-introspection-secret-for-tests-0123456789"
I_SECRET = "insar-introspection-secret-for-tests-0123456789abc"
URL = "/internal/auth/introspect"


@pytest.fixture
def world(ctx, monkeypatch):
    monkeypatch.setattr(settings, "commerce_introspection_secret", C_SECRET)
    monkeypatch.setattr(settings, "insar_introspection_secret", I_SECRET)
    with ctx.SM() as db:
        uid = make_user(db).id
        commerce = device_token(uid, kind="commerce", db=db, scopes=["read:feed"])
        insar = device_token(uid, kind="insar", db=db)
        access = device_token(uid, kind="access", db=db)
    return dict(uid=uid, commerce=commerce, insar=insar, access=access)


def _ask(ctx, token, secret):
    headers = {"X-Service-Secret": secret} if secret is not None else {}
    return ctx.client.post(URL, json={"token": token}, headers=headers)


def test_each_caller_gets_an_active_answer_for_its_own_audience(ctx, world):
    c = _ask(ctx, world["commerce"], C_SECRET)
    assert c.status_code == 200
    body = c.json()
    claims = pyjwt.decode(world["commerce"], options={"verify_signature": False})
    assert body == {"active": True, "sub": world["uid"], "sid": claims["sid"], "ae": 0, "role": "user"}
    i = _ask(ctx, world["insar"], I_SECRET)
    assert i.status_code == 200 and i.json()["active"] is True
    assert i.json()["sid"] == pyjwt.decode(world["insar"], options={"verify_signature": False})["sid"]


def test_a_caller_cannot_introspect_another_services_tokens(ctx, world):
    """Audience binding: InSAR's secret learns nothing about a commerce token and vice versa,
    and an access token (Weespas' own) is nobody's to introspect."""
    assert _ask(ctx, world["commerce"], I_SECRET).json() == {"active": False}
    assert _ask(ctx, world["insar"], C_SECRET).json() == {"active": False}
    for secret in (C_SECRET, I_SECRET):
        assert _ask(ctx, world["access"], secret).json() == {"active": False}


@pytest.mark.parametrize("secret", [None, "", "wrong", C_SECRET + "x", C_SECRET[:-1]])
def test_an_unauthenticated_caller_is_refused(ctx, world, secret):
    r = _ask(ctx, world["commerce"], secret)
    assert r.status_code == 401
    assert "active" not in r.text


def test_nothing_configured_is_503_so_callers_fail_closed(ctx, world, monkeypatch):
    monkeypatch.setattr(settings, "commerce_introspection_secret", "")
    monkeypatch.setattr(settings, "insar_introspection_secret", "")
    assert _ask(ctx, world["commerce"], C_SECRET).status_code == 503
    assert ctx.client.get("/internal/auth/health", headers={"X-Service-Secret": C_SECRET}).status_code == 503


def test_only_genuine_weespas_tokens_are_ever_active(ctx, world):
    claims = pyjwt.decode(world["commerce"], options={"verify_signature": False})
    forged = pyjwt.encode(claims, "not-the-signing-key", algorithm="HS256")
    expired = pyjwt.encode({**claims, "exp": datetime.now(timezone.utc) - timedelta(seconds=1)},
                           settings.secret_key, algorithm="HS256")
    import base64, json
    seg = lambda d: base64.urlsafe_b64encode(json.dumps(d, default=str).encode()).rstrip(b"=").decode()
    none_alg = f"{seg({'alg': 'none', 'typ': 'JWT'})}.{seg(claims)}."          # unsigned
    for bad in (forged, expired, "not-a-jwt", none_alg, "a" * 4096):
        assert _ask(ctx, bad, C_SECRET).json() == {"active": False}
    assert _ask(ctx, "a" * 4097, C_SECRET).status_code == 422          # bounded input


def test_inactive_for_every_kind_of_dead_session(ctx, world):
    uid = world["uid"]
    sid = pyjwt.decode(world["commerce"], options={"verify_signature": False})["sid"]
    with ctx.SM() as db:
        assert session_service.revoke(db, uid, sid).outcome == session_service.REVOKED
    assert _ask(ctx, world["commerce"], C_SECRET).json() == {"active": False}
    assert _ask(ctx, world["insar"], I_SECRET).json()["active"] is True    # other device
    with ctx.SM() as db:
        db.get(User, uid).is_active = False
        db.commit()
    assert _ask(ctx, world["insar"], I_SECRET).json() == {"active": False}


def test_the_rs256_pin_applies_to_introspected_telemetry_tokens(ctx, world, monkeypatch):
    """With insar_telemetry_require_rs256 set, an HS256 telemetry token is inactive here too —
    the same pin as Weespas' own telemetry routes."""
    monkeypatch.setattr(settings, "insar_telemetry_require_rs256", True)
    assert pyjwt.get_unverified_header(world["insar"])["alg"] == "HS256"   # no key in unit tests
    assert _ask(ctx, world["insar"], I_SECRET).json() == {"active": False}


def test_authority_health_for_callers(ctx, world):
    assert ctx.client.get("/internal/auth/health").status_code == 401
    r = ctx.client.get("/internal/auth/health", headers={"X-Service-Secret": I_SECRET})
    assert r.status_code == 200 and r.json()["status"] == "ok"


T_SECRET = "twin-introspection-secret-for-tests-0123456789abcd"


def test_the_twin_api_is_a_caller_of_its_own_for_the_telemetry_audience_only(ctx, world, monkeypatch):
    """M5.2: the twin API introspects the token its web client (the InSAR client) holds, with its own credential.
    It gets the account's current role — what its reviewer authorisation rests on — and nothing about a commerce
    or a Weespas access token; without its secret configured it is simply not a caller."""
    assert _ask(ctx, world["insar"], T_SECRET).status_code == 401            # not configured: unknown credential
    monkeypatch.setattr(settings, "twin_introspection_secret", T_SECRET)
    r = _ask(ctx, world["insar"], T_SECRET)
    claims = pyjwt.decode(world["insar"], options={"verify_signature": False})
    assert r.status_code == 200
    assert r.json() == {"active": True, "sub": world["uid"], "sid": claims["sid"], "ae": 0, "role": "user"}
    assert _ask(ctx, world["commerce"], T_SECRET).json() == {"active": False}
    assert _ask(ctx, world["access"], T_SECRET).json() == {"active": False}
    assert _ask(ctx, world["insar"], I_SECRET).json()["active"] is True      # the InSAR caller is unaffected
    with ctx.SM() as db:                                                     # a role change is seen at once
        from PE.weespas.models.user import UserRole
        db.get(User, world["uid"]).role = UserRole.STAFF
        db.commit()
    assert _ask(ctx, world["insar"], T_SECRET).json()["role"] == "staff"
    assert ctx.client.get("/internal/auth/health", headers={"X-Service-Secret": T_SECRET}).status_code == 200


def test_the_twin_secret_must_differ_from_the_other_callers():
    for other in ("commerce_introspection_secret", "insar_introspection_secret"):
        with pytest.raises(ValueError, match="TWIN_INTROSPECTION_SECRET must differ"):
            Settings(database_url="sqlite://", secret_key="k" * 40, app_env="test", twin_introspection_secret="same-secret",
                     **{other: "same-secret"})


def test_the_two_callers_must_not_share_a_secret():
    with pytest.raises(ValueError, match="must differ"):
        Settings(database_url="sqlite://", secret_key="k" * 40, app_env="test",
                 commerce_introspection_secret="same-secret", insar_introspection_secret="same-secret")


def test_production_refuses_a_short_introspection_secret():
    with pytest.raises(ValueError, match="INTROSPECTION_SECRET"):
        Settings(database_url="sqlite://", secret_key="k" * 40, app_env="production",
                 commerce_introspection_secret="short")


def test_unbounded_authority_waits_are_refused():
    with pytest.raises(ValueError, match="AUTHORITY_DB_POOL_TIMEOUT_S"):
        Settings(database_url="sqlite://", secret_key="k" * 40, app_env="test",
                 authority_db_pool_timeout_s=0)
    # The request pool decides Weespas' own routes: its connect must be bounded too.
    with pytest.raises(ValueError, match="DB_CONNECT_TIMEOUT_S"):
        Settings(database_url="sqlite://", secret_key="k" * 40, app_env="test",
                 db_connect_timeout_s=0)


def test_the_dedicated_authority_process_answers_identically_and_serves_nothing_else(ctx, world):
    """PE.weespas.authority_app: the same router and decision, without the browser stack —
    same answers, no public routes, no docs."""
    from fastapi.testclient import TestClient
    from PE.weespas.authority_app import app as authority_app
    from PE.weespas.core.database import get_authority_db
    from PE.weespas.main import app as main_app
    authority_app.dependency_overrides[get_authority_db] = main_app.dependency_overrides[get_authority_db]
    try:
        c = TestClient(authority_app)
        for tok, secret in ((world["commerce"], C_SECRET), (world["insar"], I_SECRET), (world["insar"], C_SECRET)):
            assert c.post(URL, json={"token": tok}, headers={"X-Service-Secret": secret}).json() == \
                _ask(ctx, tok, secret).json()
        assert c.get("/health").status_code == 200
        for path in ("/api/v1/auth/me", "/docs", "/openapi.json", "/api/v1/properties/categories"):
            assert c.get(path).status_code == 404, path
    finally:
        authority_app.dependency_overrides.clear()


def test_the_dedicated_authority_process_starts_and_reports_readiness(ctx, world):
    """The process must START: its startup hook and /health/ready use the core.health module. A route function named
    `health` once shadowed that module, so the real process died at startup while every test passed — the test above
    never ran the startup hook (a TestClient outside a `with` block does not)."""
    from fastapi.testclient import TestClient
    from PE.weespas import authority_app as module
    from PE.weespas.core import health as health_module
    from PE.weespas.core.database import get_authority_db
    from PE.weespas.main import app as main_app
    assert module.health is health_module                      # the name still means the module
    module.app.dependency_overrides[get_authority_db] = main_app.dependency_overrides[get_authority_db]
    try:
        with TestClient(module.app) as c:                      # runs the startup hook
            assert health_module.STATE["schema"] in ("development", "verified")
            assert c.get("/health").status_code == 200
            ready = c.get("/health/ready")
            assert ready.status_code in (200, 503) and ready.headers["content-type"].startswith("application/json"), ready.text
    finally:
        module.app.dependency_overrides.clear()
