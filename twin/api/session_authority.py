"""Is this token's Weespas session still in force, and what is the account's role NOW? Asked of Weespas, on every
request — the same protocol the InSAR read API and Commerce use (InSAR-Final-main/backend/app/session_authority.py):

    POST {TWIN_WEESPAS_URL}/internal/auth/introspect      X-Service-Secret: TWIN_WEESPAS_INTROSPECTION_SECRET
         {"token": "<the bearer>"}  →  {"active": true, "sub", "sid", "ae", "role"} | {"active": false}
         (optionally "capabilities": ["twin:identity_review", …] — not sent by Weespas today; read when present)

Transport: the URL is https in production (config.py refuses plain http to anything but loopback). The server
certificate is always verified — against the system trust store, or TWIN_WEESPAS_CA_BUNDLE for a private CA; there
is no switch that turns verification off. The token travels in the request body and the secret in a header, never
in the URL; neither is logged (the reason of a failure is an exception name or a status code). Redirects are not
followed: an authority that answers 3xx is unavailable, and the token is not sent anywhere else.

The token is verified offline first (RS256 public key, twin/api/auth.py); that cannot see a revocation, a sign-out
or a role that was withdrawn after the token was minted. The authority answers from one read of the Weespas database
primary; nothing is cached here, positive or negative. The ROLE used for authorisation is the authority's answer,
never the token's claim.

Fail closed: no answer, an error status, a malformed body, or an answer about another sub / sid than the token's
→ AuthorityUnavailable → the API answers 503. Bounded: connect and read timeouts, one retry only for a connection
that was dead before the request reached Weespas.
"""
from __future__ import annotations

import logging
import threading
from typing import Optional

import httpx

logger = logging.getLogger(__name__)


class AuthorityUnavailable(Exception):
    """The decision could not be obtained — callers answer 503, never admit."""


class SessionAuthority:
    def __init__(self, base_url: str, secret: str, *, required: bool = True, timeout_s: float = 1.5,
                 transport: Optional[httpx.BaseTransport] = None, ca_bundle: str = ""):
        self.base_url, self._secret, self.required, self.timeout_s = base_url.rstrip("/"), secret, required, timeout_s
        self._transport = transport
        self._verify = ca_bundle or True              # never False: there is no unverified mode
        self._local = threading.local()
        self._lock = threading.Lock()
        self._stats = {"decisions": 0, "active": 0, "inactive": 0, "unavailable": 0}

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self._secret)

    def _http(self) -> httpx.Client:
        client = getattr(self._local, "client", None)      # one keep-alive connection per request thread
        if client is None:
            client = self._local.client = httpx.Client(
                timeout=httpx.Timeout(self.timeout_s, connect=0.5, pool=0.5), transport=self._transport,
                verify=self._verify, follow_redirects=False, trust_env=False,
                limits=httpx.Limits(max_connections=1, max_keepalive_connections=1))
        return client

    def _count(self, key: str) -> None:
        with self._lock:
            self._stats["decisions"] += 1
            self._stats[key] += 1

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)

    def _unavailable(self, reason: str) -> AuthorityUnavailable:
        self._count("unavailable")
        logger.warning("twin.session_authority.unavailable reason=%s", reason)
        return AuthorityUnavailable(reason)

    def introspect(self, token: str, payload: dict) -> Optional[dict]:
        """{'sub', 'sid', 'role'} when the session is in force, None when it is not. Raises AuthorityUnavailable
        when that cannot be established. With the authority disabled (development / isolated tests only) the
        token's own claims are returned — config.load() refuses that mode in production."""
        if not self.required:
            return {"sub": payload.get("sub"), "sid": payload.get("sid"), "role": payload.get("role") or "user",
                    "authority": "disabled"}
        if not self.configured:
            raise self._unavailable("not configured (TWIN_WEESPAS_URL / TWIN_WEESPAS_INTROSPECTION_SECRET)")
        resp = None
        for attempt in (1, 2):
            try:
                # cnf: this process's presenter key — the authority binds it into the database assertion
                from PE.ops.db import assertions
                resp = self._http().post(f"{self.base_url}/internal/auth/introspect",
                                         json={"token": token, "cnf": assertions.process_presenter().jwk()},
                                         headers={"X-Service-Secret": self._secret})
                break
            except (httpx.ConnectError, httpx.RemoteProtocolError) as exc:
                if attempt == 2:
                    raise self._unavailable(type(exc).__name__) from None
            except httpx.HTTPError as exc:
                raise self._unavailable(type(exc).__name__) from None
        if resp.status_code != 200:
            raise self._unavailable(f"status {resp.status_code}")
        try:
            body = resp.json()
        except ValueError:
            raise self._unavailable("malformed body") from None
        if not isinstance(body, dict) or not isinstance(body.get("active"), bool):
            raise self._unavailable("malformed body")
        if not body["active"]:
            self._count("inactive")
            return None
        if body.get("sub") != payload.get("sub") or body.get("sid") != payload.get("sid"):
            raise self._unavailable("answer does not match the token")
        role = body.get("role")
        if not isinstance(role, str) or not role:
            raise self._unavailable("answer carries no role")
        caps = body.get("capabilities")
        caps = tuple(c for c in caps if isinstance(c, str))[:50] if isinstance(caps, list) else ()
        # M7: the authority's database assertion (ops/db/assertions.py) — what the twin database itself verifies
        # before it records a reviewer's read or decision, or a contribution, in this account's name.
        assertion = body.get("db_assertion")
        if assertion is not None and (not isinstance(assertion, str) or not 16 <= len(assertion) <= 8192):
            raise self._unavailable("malformed database assertion")
        self._count("active")
        return {"sub": body["sub"], "sid": body.get("sid"), "role": role, "authority": "weespas", "capabilities": caps,
                "db_assertion": assertion}

    def health(self) -> tuple[bool, str]:
        if not self.required:
            return True, "disabled"
        if not self.configured:
            return False, "not configured"
        try:
            r = self._http().get(f"{self.base_url}/internal/auth/health", headers={"X-Service-Secret": self._secret})
        except httpx.HTTPError as exc:
            return False, f"unreachable ({type(exc).__name__})"
        return (True, "ok") if r.status_code == 200 else (False, f"unavailable (status {r.status_code})")
