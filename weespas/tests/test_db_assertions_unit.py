"""The Python side of the database identity assertions (ops/db/assertions.py), offline. The database side — the RS256
verifier in PL/pgSQL, the binding, every refusal — is tested on real PostgreSQL with the real roles
(weespas/tests/postgres/test_document_principal_authenticity.py, commerce/tests/test_principal_authenticity_postgres.py,
twin/tests/test_verified_reviewer_identity.py)."""
from __future__ import annotations

import base64
import hashlib
import json

import jwt
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding

from PE.ops.db import assertions as A


def test_the_verifier_sql_spells_the_constants():
    """No verifier SQL is built by formatting request data: the four definer functions spell the schema name and the
    assertion type literally — they must stay equal to the constants the Python side uses."""
    sql = "\n".join(A.ddl("verifier"))
    assert A.SCHEMA == "pe_auth" and A.ASSERTION_TYPE == "pe-dba+jwt" and A.VERSION == 1
    for fn in A.DEFINER_FUNCTIONS:
        assert f"CREATE OR REPLACE FUNCTION pe_auth.{fn.split('(')[0]}(" in sql, fn
    assert "'pe-dba+jwt'" in sql and "SELECT 1 $$" in sql
    assert "{SCHEMA}" not in sql and "{ASSERTION_TYPE}" not in sql and "{{" not in sql
    # every SECURITY DEFINER function pins its search_path and is one of the four
    for stmt in A.ddl("verifier"):
        if "SECURITY DEFINER" in stmt:
            assert "SET search_path = pg_catalog, pg_temp" in stmt
            assert any(f"pe_auth.{fn.split('(')[0]}(" in stmt for fn in A.DEFINER_FUNCTIONS)


def test_an_assertion_carries_exactly_what_the_database_checks():
    signer, public = A.generate_signer("kid-1", A.ISSUER_AUTHORITY)
    presenter = A.Presenter()
    token = signer.mint(audience=A.AUD_COMMERCE, purpose="tenant", subject="alice", cnf=presenter.jwk(), now=1_000_000)
    header = jwt.get_unverified_header(token)
    assert header == {"alg": "RS256", "typ": "pe-dba+jwt", "kid": "kid-1"}
    claims = jwt.decode(token, public, algorithms=["RS256"], options={"verify_exp": False, "verify_aud": False})
    assert claims["iss"] == "weespas-authority" and claims["aud"] == "pe-db:commerce" and claims["pur"] == "tenant"
    assert claims["sub"] == "alice" and claims["exp"] - claims["iat"] == 120 and 16 <= len(claims["jti"]) <= 64
    assert claims["cnf"] == {"jwk": presenter.jwk()}
    with pytest.raises(ValueError):
        signer.mint(audience=A.AUD_COMMERCE, purpose="tenant", subject="a", cnf=presenter.jwk(), extra={"sub": "b"})


def test_a_proof_signs_the_transaction_challenge_and_the_assertion_digest():
    presenter = A.Presenter()
    proof = presenter.proof("4242.991", "a.b.c")
    sig = base64.urlsafe_b64decode(proof + "=" * (-len(proof) % 4))
    msg = f"pe-dba-pop/1.4242.991.{hashlib.sha256(b'a.b.c').hexdigest()}".encode()
    presenter._key.public_key().verify(sig, msg, padding.PKCS1v15(), hashes.SHA256())      # raises if not
    with pytest.raises(Exception):
        presenter._key.public_key().verify(sig, msg.replace(b"991", b"992"), padding.PKCS1v15(), hashes.SHA256())


@pytest.mark.parametrize("jwk", [None, {}, {"kty": "EC", "e": "AQAB", "n": "x" * 342}, {"kty": "RSA", "e": "AwAB", "n": "x" * 342},
                                 {"kty": "RSA", "e": "AQAB", "n": "short"}, {"kty": "RSA", "e": "AQAB", "n": "@" * 342}])
def test_an_issuer_accepts_only_an_rsa_presenter_key(jwk):
    with pytest.raises(ValueError):
        A.valid_jwk(jwk)


def test_a_presenter_key_is_reduced_to_its_public_members():
    jwk = {**A.Presenter().jwk(), "d": "private-part", "x5u": "https://elsewhere"}
    assert set(A.valid_jwk(jwk)) == {"kty", "e", "n"}


def test_the_key_profiles_bind_issuers_to_purposes_and_presenters():
    p = A.PROFILES
    assert p["commerce-tenant"]["presenters"] == ("commerce_app",) and p["commerce-tenant"]["purposes"] == ("tenant",)
    assert p["weespas-api"]["presenters"] == ("weespas_app",) and "retention" not in p["weespas-api"]["purposes"]
    assert p["weespas-worker"]["presenters"] == ("weespas_worker",) and "user" not in p["weespas-worker"]["purposes"]
    assert p["twin-session"]["presenters"] == ("twin_reviewer", "twin_contributor")
    # OD-30: the building-review profile shares the authority's issuer and the commerce audience on purpose (same
    # private key, SECOND kid) — so the invariant is not one profile per (issuer, audience) but: within one
    # (issuer, audience), no purpose and no presenter belongs to two profiles. A tenant assertion can then never be
    # presented by commerce_references, nor a review assertion by commerce_app.
    assert p["commerce-review"]["presenters"] == ("commerce_references",) and \
        p["commerce-review"]["purposes"] == ("building_review",)
    by_target: dict = {}
    for name, v in p.items():
        by_target.setdefault((v["issuer"], v["audience"]), []).append(v)
    for target, profiles in by_target.items():
        for field in ("purposes", "presenters"):
            values = [x for v in profiles for x in v[field]]
            assert len(values) == len(set(values)), (target, field, values)


def test_a_configured_key_that_cannot_be_read_fails_closed(tmp_path):
    assert A.load_signer(key_path="", kid="k", issuer="x") is None
    with pytest.raises(FileNotFoundError):
        A.load_signer(key_path=str(tmp_path / "missing.pem"), kid="k", issuer="x")
    (tmp_path / "not-a-key.pem").write_text("hello")
    with pytest.raises(ValueError):
        A.load_signer(key_path=str(tmp_path / "not-a-key.pem"), kid="k", issuer="x")
    signer, _ = A.generate_signer("k", "x")
    (tmp_path / "k.pem").write_text(signer.private_pem)
    with pytest.raises(ValueError):
        A.load_signer(key_path=str(tmp_path / "k.pem"), kid="", issuer="x")


def test_the_key_generator_never_overwrites_and_writes_the_private_key_0600(tmp_path):
    from PE.ops.db import assertion_keys
    priv, pub = tmp_path / "k.pem", tmp_path / "k.pub.pem"
    assert assertion_keys.main(["generate", "--private", str(priv), "--public", str(pub), "--bits", "2048"]) == 0
    assert (priv.stat().st_mode & 0o777) == 0o600 and "PUBLIC KEY" in pub.read_text()
    before = priv.read_text()
    assert assertion_keys.main(["generate", "--private", str(priv), "--public", str(pub)]) == 2
    assert priv.read_text() == before
    n, e, fp = A.public_numbers(pub.read_text())
    assert e == 65537 and len(fp) == 64 and A.public_numbers(before)[0] == n


def test_describe_is_diagnostic_only():
    signer, _ = A.generate_signer("k", "x")
    token = signer.mint(audience=A.AUD_TWIN, purpose="session", subject="s", cnf=A.Presenter().jwk())
    d = A.describe(token)
    assert d["header"]["kid"] == "k" and d["claims"]["sub"] == "s"
    assert json.loads(json.dumps(d))           # nothing but plain data
