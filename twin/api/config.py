"""Configuration of the twin API, read from the environment once at start-up (deploy/twin.env.prod.example).

    TWIN_ENV                           production | development (twin/db.py)
    TWIN_DATABASE_URL                  the READ credential (twin_api)
    TWIN_REVIEW_DATABASE_URL           the reviewer-request credential (twin_reviewer); without it every write and
                                       every restricted read answers 503 — the API never falls back to another role
    TWIN_JWT_PUBLIC_KEY_PATH           PEM public key of the Weespas token signer (RS256)
    TWIN_JWT_ALGORITHM                 RS256 (the only accepted value: no HMAC path exists here)
    TWIN_JWT_SCOPE                     the token scope this API accepts (the scope of the token the twin web client —
                                       the InSAR client, ADR-0007 — holds: insar_telemetry)
    TWIN_WEESPAS_URL                   base URL of the Weespas session authority (internal)
    TWIN_WEESPAS_INTROSPECTION_SECRET  this service's credential at the authority
    TWIN_SESSION_AUTHORITY             required (default) | disabled — disabled is refused in production
    TWIN_SESSION_AUTHORITY_TIMEOUT_S   read timeout of an authority call (default 1.5)
    TWIN_REVIEWER_ROLES                Weespas roles that decide identity reviews (default staff,admin; 06 §3)
    TWIN_API_MAX_BBOX_KM2              largest spatial query (default 1.0 — 05 P-01)
    TWIN_API_MAX_FEATURES              largest spatial response (default 1000 — 05 P-01)
    TWIN_API_DECISION_WAIT_S           how long a decision request waits for the worker before answering 202 (default 5)
    TWIN_API_CORS_ORIGINS              comma-separated origins allowed to call the API from a browser (default none:
                                       the web client reaches it same-origin through the gateway)

A missing or contradictory security setting is a start-up error in production, not a degraded mode.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Optional

from PE.twin.db import ConfigurationError, is_production

PAGE_DEFAULT, PAGE_MAX = 50, 200
MAX_GEOMETRY_VERTICES = 2000
MAX_POINT_RADIUS_M = 500.0
MAX_BODY_BYTES = 262_144        # a decision or a search geometry: never larger (the gateway's limit, enforced here too)
READY_CACHE_S = 2.0             # /readyz answers from its last check for this long
DETAIL_MAX = 500                # rows of a per-asset list that has no cursor (versions, lineage, attributes, relations)
REVIEWER_ROLES_ALLOWED = ("staff", "admin")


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

    @property
    def auth_configured(self) -> bool:
        return bool(self.jwt_public_key)


def load(env: Optional[Mapping[str, str]] = None) -> Settings:
    env = os.environ if env is None else env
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
        review_database_configured=bool(env.get("TWIN_REVIEW_DATABASE_URL", "").strip()))
    problems = []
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
    if s.authority_url and not s.authority_url.lower().startswith(("http://", "https://")):
        problems.append("TWIN_WEESPAS_URL must be an http(s) URL")
    if prod:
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
