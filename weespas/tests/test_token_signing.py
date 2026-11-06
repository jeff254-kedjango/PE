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
from jose import JWTError, jwt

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
