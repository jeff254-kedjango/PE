"""Configuration of the twin API, read from the environment once at start-up (deploy/twin.env.prod.example).

    TWIN_ENV                           production | development — REQUIRED for the API: an unset TWIN_ENV is a
                                       start-up error here (twin/db.py's default, development, would otherwise turn a
                                       deployment that forgot the variable into a development instance)
    TWIN_DATABASE_URL                  the READ credential (twin_api)
    TWIN_REVIEW_DATABASE_URL           the reviewer-request credential (twin_reviewer); without it every write and
                                       every restricted read answers 503 — the API never falls back to another role
    TWIN_JWT_PUBLIC_KEY_PATH           PEM public key of the Weespas token signer (RS256)
    TWIN_JWT_ALGORITHM                 RS256 (the only accepted value: no HMAC path exists here)
    TWIN_JWT_SCOPE                     the token scope this API accepts (the scope of the token the twin web client —
                                       the InSAR client, ADR-0007 — holds: insar_telemetry)
    TWIN_JWT_ISSUER / TWIN_JWT_AUDIENCE   the `iss` / `aud` this API expects. Weespas issues neither claim today, so
                                       both are unset by default; once set, a token that CARRIES the claim must match
                                       (a token addressed to someone else is refused even now: an `aud` with no
                                       TWIN_JWT_AUDIENCE configured is refused)
    TWIN_JWT_REQUIRE_ISS_AUD           false (default) | true — true refuses a token WITHOUT the configured claims;
                                       switched on only after every issuer mints them (the migration order is in
                                       docs/insar-city-digital-twin/m5-2/ws1-residual-hardening-report.md §4)
    TWIN_WEESPAS_URL                   base URL of the Weespas session authority (internal). In production: https,
                                       or http to a loopback address only — a bearer token and this service's secret
                                       travel on that link with every request
    TWIN_WEESPAS_CA_BUNDLE             PEM bundle that verifies the authority's certificate (a private CA); unset: the
                                       system trust store. Certificate verification cannot be switched off
    TWIN_WEESPAS_INTROSPECTION_SECRET  this service's credential at the authority
    TWIN_SESSION_AUTHORITY             required (default) | disabled — disabled is refused in production
    TWIN_SESSION_AUTHORITY_TIMEOUT_S   read timeout of an authority call (default 1.5)
    TWIN_REVIEWER_ROLES                Weespas roles that MAY be identity reviewers (default staff,admin; 06 §3)
    TWIN_IDENTITY_REVIEW_GRANT         explicit | role. explicit (the only value production accepts, and its default):
                                       a reviewer role is necessary, NOT sufficient — the account must also be named
                                       in TWIN_IDENTITY_REVIEWER_SUBJECTS or carry the capability
                                       `twin:identity_review` in the session authority's answer. role (development
                                       default): every account with a reviewer role reviews
    TWIN_IDENTITY_REVIEWER_SUBJECTS    comma-separated Weespas subjects granted identity review (default: none — in
                                       production nobody reviews until the owner names who does)
    TWIN_CONTRIBUTION_DATABASE_URL     the contribution credential (twin_contributor, M7): INSERT on the two submission
                                       tables only. Without it POST /v1/contributions answers 503 — the API never
                                       falls back to another role
    TWIN_CONTRIBUTOR_SUBJECTS          comma-separated Weespas subjects granted CSV data contribution (default: none —
                                       nobody contributes until the owner names who does). No Weespas role grants it;
                                       the only other grant is the capability `twin:data_contribution` in the session
                                       authority's answer (not sent by Weespas today)
    TWIN_API_CONTRIBUTIONS_PER_MINUTE  submissions one contributor may file per minute in this process (default 10)
    TWIN_API_MAX_BBOX_KM2              largest spatial query (default 1.0 — 05 P-01)
    TWIN_API_MAX_FEATURES              largest spatial response (default 1000 — 05 P-01)
    TWIN_API_DECISION_WAIT_S           how long a decision request waits for the worker before answering 202 (default 5)
    TWIN_API_CORS_ORIGINS              comma-separated origins allowed to call the API from a browser (default none:
                                       the web client reaches it same-origin through the gateway)
    TWIN_API_ALLOWED_HOSTS             comma-separated Host header values the API answers (default: any — it listens
                                       on loopback); '*' is refused in production
    TWIN_API_TRUSTED_PROXIES           comma-separated addresses / CIDR ranges of the gateway(s) whose X-Forwarded-For
                                       names the client (default none: the peer address is the client)
    TWIN_API_AUTH_FAILURES_PER_MINUTE  failed authentications one client address may cause per minute IN THIS PROCESS
                                       before it is answered 429 (default 60; 0 = off). Applied only when clients can
                                       be told apart (see twin/api/limits.py); the shared limit is the gateway's
    TWIN_API_DECISIONS_PER_MINUTE      decision requests one reviewer may file per minute in this process (default 30)
    TWIN_TILES3D_ROOT                  directory of a COMPLETE M6 tile output (twin/tiles3d; it holds
                                       tileset-manifest.json) served to authenticated sessions under /v1/3d/tiles.
                                       Unset: the 3D routes answer 404. In production an output whose manifest says
                                       its distribution is not cleared (D-4), or that carries TEST identities, is a
                                       start-up error. Every 3D building response is checked against the identity
                                       registry: an output that draws a footprint whose identity has since ended
                                       (a withdrawal, Owner decision D-1) is NOT served — 503 content_stale until
                                       an output built from the current registry is configured (14 §16)
    TWIN_TILES3D_SERVE_STALE           true | false (default false). true: such a stale output is served all the
                                       same and marked stale in /v1/3d — for a development or test stack whose
                                       fixture tiles are built once while its registry keeps changing. A start-up
                                       error in production: there a withdrawn footprint is never served
    TWIN_TERRAIN_ROOT                 directory of the M6 terrain output (terrain-manifest.json, terrain/z/x/y.png)
                                       served under /v1/3d/terrain. Unset: 404. Only ELLIPSOIDAL terrain
                                       (pe-m6-terrain/2) is served, and only when it was converted with the same
                                       geoid model as the tile output (14 §13); anything else is a start-up error

/docs, /redoc and /openapi.json exist in development only: a production instance serves none of them.

A missing or contradictory security setting is a start-up error in production, not a degraded mode.
"""
from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Optional
from urllib.parse import urlsplit

from PE.twin.db import ConfigurationError, is_production

PAGE_DEFAULT, PAGE_MAX = 50, 200
MAX_GEOMETRY_VERTICES = 2000
MAX_POINT_RADIUS_M = 500.0
MAX_BODY_BYTES = 262_144        # a decision or a search geometry: never larger (the gateway's limit, enforced here too)
READY_CACHE_S = 2.0             # /readyz answers from its last check for this long
DETAIL_MAX = 500                # rows of a per-asset list that has no cursor (versions, lineage, attributes, relations)
REVIEWER_ROLES_ALLOWED = ("staff", "admin")
# The capability the Weespas session authority may attach to an account ("capabilities": [...] in its answer) to say
# that it may decide identity reviews. Weespas does not send it today — that is an upstream change the owner decides
# (owner-decision-register OD-3); it is read from the authority's answer only, never from a token.
IDENTITY_REVIEW_CAPABILITY = "twin:identity_review"
# M7: the capability that says an account may contribute data (twin/api/contributions.py). Like the one above it is
# read from the session authority's answer only, and Weespas does not send it today: until it does, a contributor is
# an account the owner named in TWIN_CONTRIBUTOR_SUBJECTS.
DATA_CONTRIBUTION_CAPABILITY = "twin:data_contribution"
CONTRIBUTION_PATH = "/v1/contributions"     # the one path whose body may be larger than MAX_BODY_BYTES (the file)
JWT_ALGORITHM = "RS256"


def _list(env: Mapping[str, str], key: str) -> tuple:
    return tuple(v.strip() for v in env.get(key, "").split(",") if v.strip())


def _is_loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def _float(env: Mapping[str, str], key: str, default: float, lo: float, hi: float) -> float:
    raw = env.get(key, "").strip()
    if not raw:
        return default
    try:
        v = float(raw)
    except ValueError:
        raise ConfigurationError(f"{key} must be a number") from None
    if not lo <= v <= hi:
        raise ConfigurationError(f"{key} must be between {lo} and {hi}")
    return v


@dataclass(frozen=True)
class Settings:
    production: bool
    jwt_public_key: Optional[str]
    jwt_algorithm: str
    jwt_scope: str
    authority_url: str
    authority_secret: str
    authority_required: bool
    authority_timeout_s: float
    reviewer_roles: tuple
    max_bbox_km2: float
    max_features: int
    decision_wait_s: float
    cors_origins: tuple
    review_database_configured: bool
    jwt_issuer: str = ""
    jwt_audience: str = ""
    jwt_require_iss_aud: bool = False
    authority_ca_bundle: str = ""
    review_grant: str = "role"
    reviewer_subjects: tuple = ()
    allowed_hosts: tuple = ()
    trusted_proxies: tuple = ()
    auth_failures_per_minute: int = 60
    decisions_per_minute: int = 30
    tiles3d_root: str = ""
    tiles3d_serve_stale: bool = False
    terrain_root: str = ""
    contributor_subjects: tuple = ()
    contributions_per_minute: int = 10
    contribution_database_configured: bool = False

    @property
    def auth_configured(self) -> bool:
        return bool(self.jwt_public_key)


def load(env: Optional[Mapping[str, str]] = None) -> Settings:
    env = os.environ if env is None else env
    if not env.get("TWIN_ENV", "").strip():
        # twin/db.py reads an unset TWIN_ENV as development. For a process that authenticates people that default is
        # the unsafe one: the session authority may then be disabled and the role read from the token.
        raise ConfigurationError("TWIN_ENV is not set: the twin API needs TWIN_ENV=production or TWIN_ENV=development "
                                 "stated explicitly")
    prod = is_production(env)
    alg = env.get("TWIN_JWT_ALGORITHM", "RS256").strip() or "RS256"
    if alg != "RS256":
        raise ConfigurationError("TWIN_JWT_ALGORITHM must be RS256 (tokens are verified with a public key only)")
    key = None
    key_path = env.get("TWIN_JWT_PUBLIC_KEY_PATH", "").strip()
    if key_path:
        try:
            key = Path(key_path).read_text()
        except OSError as exc:
            raise ConfigurationError(f"TWIN_JWT_PUBLIC_KEY_PATH cannot be read ({type(exc).__name__})") from None
        if "PUBLIC KEY" not in key:
            raise ConfigurationError("TWIN_JWT_PUBLIC_KEY_PATH must hold a PEM PUBLIC key (never the private key)")
    mode = env.get("TWIN_SESSION_AUTHORITY", "required").strip().lower() or "required"
    if mode not in ("required", "disabled"):
        raise ConfigurationError("TWIN_SESSION_AUTHORITY must be 'required' or 'disabled'")
    grant = env.get("TWIN_IDENTITY_REVIEW_GRANT", "").strip().lower() or ("explicit" if prod else "role")
    if grant not in ("explicit", "role"):
        raise ConfigurationError("TWIN_IDENTITY_REVIEW_GRANT must be 'explicit' or 'role'")
    strict = env.get("TWIN_JWT_REQUIRE_ISS_AUD", "false").strip().lower() or "false"
    if strict not in ("true", "false"):
        raise ConfigurationError("TWIN_JWT_REQUIRE_ISS_AUD must be 'true' or 'false'")
    proxies = []
    for raw in _list(env, "TWIN_API_TRUSTED_PROXIES"):
        try:
            proxies.append(ipaddress.ip_network(raw, strict=False))
        except ValueError:
            raise ConfigurationError("TWIN_API_TRUSTED_PROXIES must list IP addresses or CIDR ranges") from None
    serve_stale = env.get("TWIN_TILES3D_SERVE_STALE", "false").strip().lower() or "false"
    ca_bundle = env.get("TWIN_WEESPAS_CA_BUNDLE", "").strip()
    if ca_bundle and not Path(ca_bundle).is_file():
        raise ConfigurationError("TWIN_WEESPAS_CA_BUNDLE does not name a readable file")
    s = Settings(
        production=prod, jwt_public_key=key, jwt_algorithm=alg,
        jwt_scope=env.get("TWIN_JWT_SCOPE", "").strip(),
        authority_url=env.get("TWIN_WEESPAS_URL", "").strip().rstrip("/"),
        authority_secret=env.get("TWIN_WEESPAS_INTROSPECTION_SECRET", "").strip(),
        authority_required=mode == "required",
        authority_timeout_s=_float(env, "TWIN_SESSION_AUTHORITY_TIMEOUT_S", 1.5, 0.1, 30),
        reviewer_roles=tuple(r.strip() for r in env.get("TWIN_REVIEWER_ROLES", "staff,admin").split(",") if r.strip()),
        max_bbox_km2=_float(env, "TWIN_API_MAX_BBOX_KM2", 1.0, 0.0001, 100),
        max_features=int(_float(env, "TWIN_API_MAX_FEATURES", 1000, 1, 5000)),
        decision_wait_s=_float(env, "TWIN_API_DECISION_WAIT_S", 5.0, 0, 60),
        cors_origins=tuple(o.strip() for o in env.get("TWIN_API_CORS_ORIGINS", "").split(",") if o.strip()),
        review_database_configured=bool(env.get("TWIN_REVIEW_DATABASE_URL", "").strip()),
        jwt_issuer=env.get("TWIN_JWT_ISSUER", "").strip(), jwt_audience=env.get("TWIN_JWT_AUDIENCE", "").strip(),
        jwt_require_iss_aud=strict == "true", authority_ca_bundle=ca_bundle, review_grant=grant,
        reviewer_subjects=_list(env, "TWIN_IDENTITY_REVIEWER_SUBJECTS"), allowed_hosts=_list(env, "TWIN_API_ALLOWED_HOSTS"),
        trusted_proxies=tuple(proxies),
        auth_failures_per_minute=int(_float(env, "TWIN_API_AUTH_FAILURES_PER_MINUTE", 60, 0, 100000)),
        decisions_per_minute=int(_float(env, "TWIN_API_DECISIONS_PER_MINUTE", 30, 1, 100000)),
        tiles3d_root=env.get("TWIN_TILES3D_ROOT", "").strip(), terrain_root=env.get("TWIN_TERRAIN_ROOT", "").strip(),
        tiles3d_serve_stale=serve_stale == "true",
        contributor_subjects=_list(env, "TWIN_CONTRIBUTOR_SUBJECTS"),
        contributions_per_minute=int(_float(env, "TWIN_API_CONTRIBUTIONS_PER_MINUTE", 10, 1, 100000)),
        contribution_database_configured=bool(env.get("TWIN_CONTRIBUTION_DATABASE_URL", "").strip()))
    problems = []
    if serve_stale not in ("true", "false"):
        problems.append("TWIN_TILES3D_SERVE_STALE must be true or false")
    elif s.tiles3d_serve_stale and prod:
        # 14 §16: a footprint withdrawn from active use (Owner decision D-1) is not shown; no setting changes that
        problems.append("TWIN_TILES3D_SERVE_STALE=true is not allowed in production (an output that draws a withdrawn "
                        "footprint is never served there)")
    if s.tiles3d_root and not (Path(s.tiles3d_root) / "tileset-manifest.json").is_file():
        problems.append("TWIN_TILES3D_ROOT does not name a complete M6 tile output (no tileset-manifest.json)")
    if s.terrain_root and not (Path(s.terrain_root) / "terrain-manifest.json").is_file():
        problems.append("TWIN_TERRAIN_ROOT does not name an M6 terrain output (no terrain-manifest.json)")
    if s.jwt_require_iss_aud and not (s.jwt_issuer and s.jwt_audience):
        problems.append("TWIN_JWT_REQUIRE_ISS_AUD=true needs TWIN_JWT_ISSUER and TWIN_JWT_AUDIENCE")
    if not s.jwt_scope and (prod or s.auth_configured):
        problems.append("TWIN_JWT_SCOPE is not set")
    if not s.reviewer_roles:
        problems.append("TWIN_REVIEWER_ROLES is empty")
    if "professional" in s.reviewer_roles:
        # 06 §4: the professional role is admin-granted without credential evidence today (M13 adds it).
        problems.append("TWIN_REVIEWER_ROLES must not include 'professional' (no verified credential exists for it yet)")
    other = sorted(set(s.reviewer_roles) - set(REVIEWER_ROLES_ALLOWED) - {"professional"})
    if other:
        # 06 §3: review queues are decided by platform staff. Any other Weespas role (user, agent, …) deciding
        # identity is a policy change — an owner decision recorded in code, not an environment variable.
        problems.append(f"TWIN_REVIEWER_ROLES may only name {', '.join(REVIEWER_ROLES_ALLOWED)} (found: {', '.join(other)})")
    url = urlsplit(s.authority_url) if s.authority_url else None
    if url is not None and (url.scheme.lower() not in ("http", "https") or not url.hostname):
        problems.append("TWIN_WEESPAS_URL must be an http(s) URL")
        url = None
    if url is not None and (url.username or url.password or url.query or url.fragment):
        problems.append("TWIN_WEESPAS_URL carries no credentials, query or fragment (the secret is its own setting)")
    if prod:
        if url is not None and url.scheme.lower() != "https" and not _is_loopback(url.hostname):
            # every request sends a bearer token and this service's secret to the authority
            problems.append("TWIN_WEESPAS_URL must be https in production (plain http is accepted for a loopback "
                            "address only)")
        if s.review_grant != "explicit":
            problems.append("TWIN_IDENTITY_REVIEW_GRANT=role is not allowed in production (a reviewer role alone does "
                            "not grant identity review)")
        if "*" in s.allowed_hosts:
            problems.append("TWIN_API_ALLOWED_HOSTS must list host names, not '*'")
        if not s.auth_configured:
            problems.append("TWIN_JWT_PUBLIC_KEY_PATH is not set")
        if not s.authority_required:
            problems.append("TWIN_SESSION_AUTHORITY=disabled is not allowed in production")
        if not (s.authority_url and s.authority_secret):
            problems.append("TWIN_WEESPAS_URL / TWIN_WEESPAS_INTROSPECTION_SECRET are not set")
        if "*" in s.cors_origins:
            problems.append("TWIN_API_CORS_ORIGINS must list origins, not '*'")
    if problems:
        raise ConfigurationError("; ".join(problems))
    return s
