"""What authenticates a Weespas endpoint is a Weespas ACCESS token and nothing else (M5.2 WS1 residual hardening).

An access token is what create_access_token() mints: signed HS256 with SECRET_KEY, carrying NO service scope.
Before this change the two session dependencies refused a token only when its scope was on a list of known foreign
scopes (insar_telemetry, commerce_trade). Every other correctly signed token of a live session was an access token:

  * a token with a scope nobody had put on the list — the next service scope (mobility_dispatch has a verifier in
    this repository and no entry on the list), or one carrying only a `scopes` array;
  * an RS256 token without a scope — anything signed with the downstream signing key, which the commerce and
    mobility browser test harnesses read.

Each of those would have reached money-spending and PII endpoints. The rule is now an allow-list.
"""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.testclient import TestClient
import jwt

from PE.weespas.core.config import settings
from PE.weespas.core.database import get_db
from PE.weespas.main import app
from PE.weespas.services import auth_service
from tests.auth_helpers import device_token
from tests.test_insar_bridge import _ensure_user

ME = "/api/v1/policy/me"


@pytest.fixture(autouse=True)
def boundary_db():
    """A private database with the full schema: the session decision reads the account and the device session."""
    from tests.auth_helpers import memory_sessionmaker
    SM = memory_sessionmaker()

    def _override_db():
        db = SM()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    try:
        yield SM
    finally:
        app.dependency_overrides.pop(get_db, None)


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def session_claims():
    """The claims of a real access token of a real, verified account with a live device session."""
    user_id = f"boundary-{uuid.uuid4().hex[:12]}"
    _ensure_user(user_id)
    token = device_token(user_id)
    return token, jwt.decode(token, options={"verify_signature": False})


@pytest.fixture
def rs256(monkeypatch):
    """An RS256 key pair standing in for the downstream signing pair: Weespas verifies RS256 tokens with the public half."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    pub = key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    monkeypatch.setattr(type(settings), "insar_jwt_public_key", property(lambda self: pub))
    return priv


def _optional(token):
    gen = app.dependency_overrides[get_db]()
    db = next(gen)
    try:
        return auth_service.get_current_user_optional(
            credentials=HTTPAuthorizationCredentials(scheme="Bearer", credentials=token), db=db)
    finally:
        gen.close()


def test_an_access_token_of_a_live_session_authenticates(session_claims):
    token, claims = session_claims
    assert "scope" not in claims and "scopes" not in claims and jwt.get_unverified_header(token)["alg"] == "HS256"
    with TestClient(app) as c:
        assert c.get(ME, headers=_bearer(token)).status_code == 200
    assert _optional(token) is not None


@pytest.mark.parametrize("extra", [
    {"scope": "mobility_dispatch"},                       # a service scope that is not on the old deny-list
    {"scope": "some_future_service"},
    {"scope": ""},                                        # a scope claim at all means: not an access token
    {"scopes": ["read:feed"]},                            # the array form the commerce and mobility verifiers read
    {"scope": "mobility_dispatch", "scopes": ["dispatch:eligible"]},
])
def test_a_scoped_token_signed_with_the_weespas_secret_is_not_an_access_token(session_claims, extra):
    _, claims = session_claims
    forged = jwt.encode({**claims, **extra}, settings.secret_key, algorithm="HS256")     # same live session, same key
    with TestClient(app) as c:
        assert c.get(ME, headers=_bearer(forged)).status_code == 401
        assert c.post("/api/v1/reveal/some-listing", headers=_bearer(forged)).status_code == 401
    assert _optional(forged) is None


def test_an_rs256_token_is_not_an_access_token_even_without_a_scope(session_claims, rs256):
    """Signed with the downstream key pair, for a live session, with no scope at all: whoever can use that private
    key (Weespas itself, and the dev browser harnesses that read it) must not be able to mint access tokens."""
    _, claims = session_claims
    assert "scope" not in claims
    forged = jwt.encode(claims, rs256, algorithm="RS256")
    assert auth_service._decode_token(forged)["sub"] == claims["sub"]                    # the signature itself verifies
    with TestClient(app) as c:
        assert c.get(ME, headers=_bearer(forged)).status_code == 401
        assert c.post("/api/v1/reveal/some-listing", headers=_bearer(forged)).status_code == 401
    assert _optional(forged) is None
    scoped = jwt.encode({**claims, "scope": "mobility_dispatch"}, rs256, algorithm="RS256")
    with TestClient(app) as c:
        assert c.get(ME, headers=_bearer(scoped)).status_code == 401
    assert _optional(scoped) is None


def test_the_known_foreign_scopes_are_still_refused(session_claims):
    _, claims = session_claims
    for scope in (auth_service.INSAR_TELEMETRY_SCOPE, auth_service.COMMERCE_TRADE_SCOPE):
        tok = jwt.encode({**claims, "scope": scope}, settings.secret_key, algorithm="HS256")
        with TestClient(app) as c:
            r = c.get(ME, headers=_bearer(tok))
        assert r.status_code == 401 and r.json()["detail"] == "Invalid token scope"
        assert _optional(tok) is None


def test_an_expired_or_unsigned_access_token_is_refused(session_claims):
    _, claims = session_claims
    expired = jwt.encode({**claims, "exp": datetime.now(timezone.utc) - timedelta(minutes=1)}, settings.secret_key, algorithm="HS256")
    other_key = jwt.encode(claims, "x" * 48, algorithm="HS256")
    with TestClient(app) as c:
        assert c.get(ME, headers=_bearer(expired)).status_code == 401
        assert c.get(ME, headers=_bearer(other_key)).status_code == 401
