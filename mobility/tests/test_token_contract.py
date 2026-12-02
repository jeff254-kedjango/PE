"""The offline verification contract for Weespas-issued RS256 tokens (mobility core.auth).

Mobility never asks Weespas about a token: everything it knows comes from ``jwt.decode`` with the PUBLIC key. These
tests pin what that call accepts and refuses, claim by claim, so that a change of PyJWT, of ``cryptography`` or of the
interpreter cannot move the contract unnoticed. They were written against PyJWT 2.9.0 / cryptography 46.0.7 on
Python 3.10 and kept, unchanged in what they assert, across the move to PyJWT 2.15.1 / cryptography 50.0.2 on
Python 3.12 (2026-12-02). The one behaviour that differs between those versions is named in its own test
(``test_a_subject_that_is_not_a_string_is_refused``).

Tokens are built here claim by claim (the ``mint`` fixture of conftest.py always produces a well-formed one). The
foreign key of the forgery tests is generated in memory for this module and never written anywhere.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from pathlib import Path

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

from PE.mobility.core.auth import MobilityPrincipal, get_current_principal
from PE.mobility.core.config import settings

_KEYS = Path(__file__).resolve().parents[2] / "dev" / "keys"


def _private_pem() -> str:
    return (_KEYS / "insar_jwt_private.pem").read_text()


def _claims(**overrides) -> dict:
    """A well-formed mobility token's claims, as Weespas mints them (no ``iss``, no ``aud``: the audience is the
    ``scope`` string). ``None`` removes a claim."""
    claims = {
        "sub": "driver-1",
        "role": "user",
        "scope": "mobility_dispatch",
        "scopes": ["mobility_dispatch", "dispatch:eligible"],
        "exp": int(time.time()) + 600,
    }
    claims.update(overrides)
    return {k: v for k, v in claims.items() if v is not None}


def _sign(claims: dict, *, key: str | None = None, headers: dict | None = None) -> str:
    return jwt.encode(claims, key or _private_pem(), algorithm="RS256", headers=headers)


def _verify(token: str) -> MobilityPrincipal:
    return get_current_principal(HTTPAuthorizationCredentials(scheme="Bearer", credentials=token))


def _refused(token: str) -> HTTPException:
    with pytest.raises(HTTPException) as caught:
        _verify(token)
    assert caught.value.status_code == 401
    return caught.value


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


@pytest.fixture(scope="module")
def foreign_private_pem() -> str:
    """An RSA key that is NOT the Weespas signing key."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()


# ---- what is accepted ----------------------------------------------------------------------------------------------

def test_a_well_formed_token_yields_the_principal_from_its_claims():
    principal = _verify(_sign(_claims(name="Asha")))
    assert principal == MobilityPrincipal(
        sub="driver-1", role="user", scopes=("mobility_dispatch", "dispatch:eligible"), name="Asha"
    )


def test_the_only_algorithm_is_rs256():
    assert settings.mobility_jwt_algorithm == "RS256"
    assert jwt.get_unverified_header(_sign(_claims()))["alg"] == "RS256"


def test_an_issuer_claim_is_not_part_of_the_contract_and_does_not_refuse_a_token():
    # Weespas mints no `iss`; mobility configures no expected issuer. A token that carries one is still verified
    # by signature, expiry and scope alone.
    assert _verify(_sign(_claims(iss="weespas"))).sub == "driver-1"


def test_expiry_is_honoured_to_the_second():
    assert _verify(_sign(_claims(exp=int(time.time()) + 30))).sub == "driver-1"      # still valid
    assert _refused(_sign(_claims(exp=int(time.time()) - 1))).detail == "Invalid or expired token"   # no leeway


# ---- what is refused -----------------------------------------------------------------------------------------------

def test_a_token_without_expiry_is_refused():
    assert _refused(_sign(_claims(exp=None))).detail == "Invalid or expired token"


def test_a_token_without_subject_is_refused():
    assert _refused(_sign(_claims(sub=None))).detail == "Invalid or expired token"


def test_an_empty_subject_is_refused():
    _refused(_sign(_claims(sub="")))


def test_a_token_that_is_not_valid_yet_is_refused():
    assert _refused(_sign(_claims(nbf=int(time.time()) + 300))).detail == "Invalid or expired token"


def test_an_audience_claim_is_refused_because_mobility_expects_none():
    # The audience guard of this system is the `scope` string. A token carrying a JWT `aud` was not minted for
    # this contract; PyJWT refuses it when no audience is expected.
    assert _refused(_sign(_claims(aud="mobility"))).detail == "Invalid or expired token"


def test_a_token_of_another_audience_scope_is_refused():
    for scope in ("commerce_trade", "insar_telemetry"):
        assert _refused(_sign(_claims(scope=scope, scopes=[scope]))).detail == "Token is not mobility-scoped"
    # a Weespas access token carries no scope at all
    assert _refused(_sign(_claims(scope=None, scopes=None))).detail == "Token is not mobility-scoped"


def test_a_token_signed_with_another_rsa_key_is_refused(foreign_private_pem):
    assert _refused(_sign(_claims(), key=foreign_private_pem)).detail == "Invalid or expired token"


def test_an_hs256_token_keyed_with_the_public_key_is_refused():
    # Algorithm confusion: the attacker knows the PUBLIC key and uses its PEM bytes as an HMAC secret. Built by
    # hand — PyJWT itself refuses to sign HS256 with a PEM.
    header = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    body = _b64(json.dumps(_claims(), separators=(",", ":")).encode())
    for secret in (settings.mobility_jwt_public_key.encode(), settings.mobility_jwt_public_key.strip().encode()):
        mac = hmac.new(secret, f"{header}.{body}".encode(), hashlib.sha256).digest()
        assert _refused(f"{header}.{body}.{_b64(mac)}").detail == "Invalid or expired token"


def test_an_unsigned_token_is_refused():
    header = _b64(json.dumps({"alg": "none", "typ": "JWT"}, separators=(",", ":")).encode())
    body = _b64(json.dumps(_claims(), separators=(",", ":")).encode())
    for token in (f"{header}.{body}.", f"{header}.{body}"):
        assert _refused(token).detail == "Invalid or expired token"


def test_a_valid_signature_over_a_changed_payload_is_refused():
    header, _body, signature = _sign(_claims()).split(".")
    forged = _b64(json.dumps(_claims(sub="driver-2"), separators=(",", ":")).encode())
    assert _refused(f"{header}.{forged}.{signature}").detail == "Invalid or expired token"


def test_garbage_is_refused():
    for token in ("not-a-token", "a.b.c", "..."):
        assert _refused(token).detail == "Invalid or expired token"


def test_a_subject_that_is_not_a_string_is_refused():
    # THE difference between the two PyJWT versions this contract was checked on. RFC 7519 §4.1.2 makes `sub` a
    # string. PyJWT 2.9.0 did not look at its type (mobility then used str(sub): 42 became the driver "42");
    # PyJWT >= 2.10 refuses the token. Weespas only ever mints a string subject (auth_service: `"sub": user_id`,
    # a str), so no token it issues is affected; a token it did not shape is now refused instead of coerced.
    assert _refused(_sign(_claims(sub=42))).detail == "Invalid or expired token"
