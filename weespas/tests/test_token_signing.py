"""RS256 minting of commerce and InSAR session tokens (services/auth_service._sign_rs256).

The private key is parsed ONCE per (PEM, algorithm) and reused: re-parsing it on every mint cost
~45 ms of CPU per token (cryptography validates the RSA key on each load), against ~1 ms to sign
(dev/bench/RESULTS.md). What must not change with that: the tokens verify with the public key, and
a rotated key is used from its first mint — a token is never signed with the previous key.
"""
from __future__ import annotations

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
import jwt
from jwt import PyJWTError as JWTError

from PE.weespas.core.config import settings
from PE.weespas.services import auth_service


def _keypair(tmp_path, name: str) -> tuple[str, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption()).decode()
    pub = key.public_key().public_bytes(serialization.Encoding.PEM,
                                        serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    path = tmp_path / f"{name}.pem"
    path.write_text(priv)
    return str(path), pub


@pytest.fixture
def rs256(tmp_path, monkeypatch):
    auth_service._rs256_signing_key.cache_clear()
    keys = {n: _keypair(tmp_path, n) for n in ("a", "b")}
    monkeypatch.setattr(settings, "insar_jwt_private_key_path", keys["a"][0])
    yield keys, monkeypatch
    auth_service._rs256_signing_key.cache_clear()


def test_minted_tokens_are_rs256_and_verify_with_the_public_key(rs256):
    keys, _ = rs256
    for tok in (auth_service.create_commerce_token("u1", sid="s1"),
                auth_service.create_insar_telemetry_token("u1", sid="s1")):
        assert jwt.get_unverified_header(tok)["alg"] == "RS256"
        claims = jwt.decode(tok, keys["a"][1], algorithms=["RS256"])
        assert claims["sub"] == "u1" and claims["sid"] == "s1"


def test_the_parsed_key_is_reused_not_rebuilt_per_token(rs256):
    for _ in range(5):
        auth_service.create_commerce_token("u1", sid="s1")
        auth_service.create_insar_telemetry_token("u1", sid="s1")
    info = auth_service._rs256_signing_key.cache_info()
    assert info.misses == 1 and info.hits == 9, info


def test_a_rotated_key_signs_from_its_first_token(rs256):
    keys, monkeypatch = rs256
    before = auth_service.create_commerce_token("u1", sid="s1")
    monkeypatch.setattr(settings, "insar_jwt_private_key_path", keys["b"][0])   # rotation
    after = auth_service.create_commerce_token("u1", sid="s1")
    assert jwt.decode(before, keys["a"][1], algorithms=["RS256"])["sub"] == "u1"
    assert jwt.decode(after, keys["b"][1], algorithms=["RS256"])["sub"] == "u1"
    with pytest.raises(JWTError):
        jwt.decode(after, keys["a"][1], algorithms=["RS256"])     # never the old key


# ---- algorithm confusion (GHSA-3qf3-8w2g-rqmx and its predecessor) --------------------------------
# The verifier holds an RSA PUBLIC key. A token signed HS256 with that public key as the HMAC secret
# — in PEM, or as the bare DER bytes the 2026 advisory is about — must never verify. Weespas picks
# exactly one (key, algorithm) pair from the token's header, so an HS256 token is only ever checked
# against SECRET_KEY; the JWT library (PyJWT since 2026-12-02) is the second line.

def _forged_hs256(secret: bytes, claims: dict | None = None) -> str:
    import base64
    import hashlib
    import hmac
    import json
    import time

    def b64(raw: bytes) -> bytes:
        return base64.urlsafe_b64encode(raw).rstrip(b"=")

    head = b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    body = b64(json.dumps(claims or {"sub": "attacker", "role": "admin",
                                     "exp": int(time.time()) + 600}).encode())
    return (head + b"." + body + b"." + b64(hmac.new(secret, head + b"." + body, hashlib.sha256).digest())).decode()


def _public_key_encodings(pem: str) -> dict[str, bytes]:
    key = serialization.load_pem_public_key(pem.encode())
    return {
        "PEM": pem.encode(),
        "PEM without the trailing newline": pem.strip().encode(),
        "DER (SubjectPublicKeyInfo)": key.public_bytes(serialization.Encoding.DER,
                                                       serialization.PublicFormat.SubjectPublicKeyInfo),
        "DER (PKCS#1)": key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.PKCS1),
        "OpenSSH": key.public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH),
    }


def test_a_token_signed_hs256_with_the_public_key_never_verifies(rs256, tmp_path):
    keys, monkeypatch = rs256
    public_path = tmp_path / "a.pub.pem"
    public_path.write_text(keys["a"][1])
    monkeypatch.setattr(settings, "insar_jwt_public_key_path", str(public_path))
    assert settings.insar_jwt_public_key == keys["a"][1]       # the verifier really holds the public key
    for name, secret in _public_key_encodings(keys["a"][1]).items():
        forged = _forged_hs256(secret)
        with pytest.raises(JWTError):
            auth_service._decode_token(forged)
        assert auth_service._is_access_token(forged, {"sub": "attacker"}) is True, name   # (it LOOKS like one)
    # What is accepted, unchanged: an access token under SECRET_KEY, a downstream token under the key pair.
    access = auth_service.create_access_token("u1", sid="s1")
    assert jwt.get_unverified_header(access)["alg"] == "HS256"
    assert auth_service._decode_token(access)["sub"] == "u1"
    assert auth_service._decode_token(auth_service.create_commerce_token("u1", sid="s1"))["sub"] == "u1"
    # … and an HS256 token under any other secret, or an unsigned one, is not.
    with pytest.raises(JWTError):
        auth_service._decode_token(_forged_hs256(b"not-the-secret"))
    unsigned = _forged_hs256(b"x").rsplit(".", 1)[0] + "."
    with pytest.raises(JWTError):
        auth_service._decode_token(unsigned.replace("eyJhbGciOiAiSFMyNTYi", "eyJhbGciOiAibm9uZSIs", 1))


def test_the_jwt_library_itself_refuses_a_public_key_as_an_hmac_secret(rs256):
    """Second line of defence, and the reason python-jose was replaced: python-jose 3.5.0 accepted
    the DER encoding when a verifier did not restrict `algorithms` (evidence: the probe recorded with
    the 2026-12-02 advisory triage). The token is rejected whichever algorithms are allowed."""
    keys, _ = rs256
    for name, secret in _public_key_encodings(keys["a"][1]).items():
        forged = _forged_hs256(secret)
        for algorithms in (["RS256"], ["HS256", "RS256"]):
            with pytest.raises(JWTError):
                jwt.decode(forged, keys["a"][1], algorithms=algorithms)


def test_python_jose_is_not_importable_in_this_environment():
    """The lock no longer carries python-jose (nor ecdsa / rsa / pyasn1, which only it required)."""
    import importlib.util
    for module in ("jose", "ecdsa", "rsa", "pyasn1"):
        assert importlib.util.find_spec(module) is None, module
