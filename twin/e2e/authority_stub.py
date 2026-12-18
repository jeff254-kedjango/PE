"""A TEST authority for the twin end-to-end suite. It STANDS IN FOR WEESPAS and is nothing else:

    GET  /api/v1/insar/verify        what the web client's access gate asks (Bearer token → 200 / 401)
    POST /internal/auth/introspect   what the twin API asks on every request (X-Service-Secret, {"token"}) —
                                     the contract of weespas/routers/internal_auth.py: {"active": true, "sub",
                                     "sid", "ae", "role"} | {"active": false}; 401 for a bad secret
    GET  /internal/auth/health

and, for the tests only (there is no such thing in Weespas):

    POST /__test/token     {"sub", "role"}            mint an RS256 token for a test account (creates it)
    POST /__test/account   {"sub", "role", "active"}  change an account's CURRENT role, or end its session

Tokens are RS256, signed with a key pair generated for this run; the twin API only gets the public key. The real
Weespas side of the introspection contract (the twin caller and its credential) is tested in
weespas/tests/test_internal_auth.py — this stub is not evidence about Weespas.

    TWIN_E2E_PRIVATE_KEY_PATH   PEM private key (signing)        TWIN_E2E_INTROSPECTION_SECRET   the twin API's secret
    TWIN_E2E_WEB_ORIGIN         origin of the web client (CORS)  TWIN_E2E_SCOPE                  token scope
"""
from __future__ import annotations

import datetime as dt
import hmac
import os
import uuid
from pathlib import Path

import jwt
from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

PRIVATE = Path(os.environ["TWIN_E2E_PRIVATE_KEY_PATH"]).read_text()
PUBLIC = Path(os.environ["TWIN_E2E_PUBLIC_KEY_PATH"]).read_text()
SECRET = os.environ["TWIN_E2E_INTROSPECTION_SECRET"]
SCOPE = os.environ.get("TWIN_E2E_SCOPE", "insar_telemetry")
# M7 security hardening: like Weespas, the stub returns a DATABASE assertion with a positive answer (ops/db/assertions.py),
# signed with a key whose public half the stack registered in the twin database (twin/e2e/stack.py).
_DBA_PATH = os.environ.get("TWIN_E2E_DB_ASSERTION_KEY_PATH", "")
_DBA_KID = os.environ.get("TWIN_E2E_DB_ASSERTION_KID", "")
ACCOUNTS: dict[str, dict] = {}            # sub → {"role", "active", "sid"}

app = FastAPI(title="TEST authority (stands in for Weespas) — twin e2e only")
app.add_middleware(CORSMiddleware, allow_origins=[os.environ["TWIN_E2E_WEB_ORIGIN"]], allow_methods=["GET"],
                   allow_headers=["Authorization"])


class Token(BaseModel):
    token: str
    cnf: dict | None = None          # the caller's presenter key (M7): bound into the database assertion


class Mint(BaseModel):
    sub: str
    role: str = "user"


class Account(BaseModel):
    sub: str
    role: str | None = None
    active: bool | None = None


def _claims(token: str) -> dict | None:
    try:
        claims = jwt.decode(token, PUBLIC, algorithms=["RS256"], options={"require": ["exp", "sub"]})
    except jwt.PyJWTError:
        return None
    return claims if claims.get("scope") == SCOPE else None


def _session(claims: dict | None) -> dict | None:
    if claims is None:
        return None
    acc = ACCOUNTS.get(claims["sub"])
    return acc if acc and acc["active"] and acc["sid"] == claims.get("sid") else None


@app.get("/api/v1/insar/verify")
def verify(authorization: str | None = Header(default=None)):
    token = (authorization or "").removeprefix("Bearer ").strip()
    if _session(_claims(token)) is None:
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    return {"valid": True}


def _caller(secret: str | None) -> None:
    if not secret or not hmac.compare_digest(secret.encode(), SECRET.encode()):
        raise HTTPException(status_code=401, detail="Invalid service credentials")


@app.post("/internal/auth/introspect")
def introspect(body: Token, x_service_secret: str | None = Header(default=None)):
    _caller(x_service_secret)
    claims = _claims(body.token)
    acc = _session(claims)
    if acc is None:
        return {"active": False}
    answer = {"active": True, "sub": claims["sub"], "sid": acc["sid"], "ae": 0, "role": acc["role"]}
    if _DBA_PATH and body.cnf is not None:
        from PE.ops.db import assertions as A
        signer = A.load_signer(key_path=_DBA_PATH, kid=_DBA_KID, issuer=A.ISSUER_AUTHORITY)
        answer["db_assertion"] = signer.mint(audience=A.AUD_TWIN, purpose="session", subject=claims["sub"],
                                             extra={"sid": acc["sid"], "rol": acc["role"]}, cnf=A.valid_jwk(body.cnf))
    return answer


@app.get("/internal/auth/health")
def health(x_service_secret: str | None = Header(default=None)):
    _caller(x_service_secret)
    return {"status": "ok"}


@app.post("/__test/token")
def mint(body: Mint):
    acc = ACCOUNTS.setdefault(body.sub, {"role": body.role, "active": True, "sid": "sess-" + uuid.uuid4().hex[:12]})
    acc.update(role=body.role, active=True)
    token = jwt.encode({"sub": body.sub, "role": body.role, "scope": SCOPE, "ae": 0, "sid": acc["sid"],
                        "exp": dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=30)}, PRIVATE, algorithm="RS256")
    return {"token": token, "sub": body.sub, "role": body.role}


class Attest(BaseModel):
    sub: str
    wsp: str
    prop: str = "e2e-property-0001"


@app.post("/__test/ownership-attestation")
def ownership_attestation(body: Attest):
    """TEST ONLY (M12): the ownership attestation the Weespas API signs AFTER its own ownership check, for the owner of a
    property linked to `wsp` (twin/condition/attestation.py). This stand-in signs it for whoever the spec names — it
    proves the twin's side of the journey, never Weespas's ownership rule (weespas/tests/test_property_condition.py)."""
    now = dt.datetime.now(dt.timezone.utc)
    token = jwt.encode({"scope": "twin:property_owner", "sub": body.sub, "wsp": body.wsp, "prop": body.prop, "iat": now,
                        "exp": now + dt.timedelta(seconds=120), "jti": uuid.uuid4().hex}, PRIVATE, algorithm="RS256")
    return {"attestation": token}


@app.post("/__test/account")
def account(body: Account):
    acc = ACCOUNTS.get(body.sub)
    if acc is None:
        raise HTTPException(status_code=404, detail="no such test account")
    if body.role is not None:
        acc["role"] = body.role
    if body.active is not None:
        acc["active"] = body.active
    return acc


@app.get("/login", response_class=HTMLResponse)
def login():
    return "<!doctype html><title>TEST login</title><h1 data-testid='test-login'>TEST login page (stands in for Weespas)</h1>"
