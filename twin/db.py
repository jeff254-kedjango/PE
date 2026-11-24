"""Connections to the twin database: dedicated credentials, bounded waits, verified TLS off-host,
and a fail-closed readiness gate before first use.

Environment (deploy/twin.env.prod.example documents every key; nothing has a usable default):

    TWIN_ENV                      production | development (default development)
    TWIN_DATABASE_URL             runtime credential (twin_worker, or twin_api for the read-only API)
    TWIN_MIGRATION_DATABASE_URL   migration credential (twin_migrator; SET ROLE twin_owner)
    TWIN_DATABASE_SSLMODE         libpq sslmode; production off-host requires verify-full
    TWIN_DATABASE_SSLROOTCERT     CA file for verify-full
    TWIN_CONNECT_TIMEOUT_S        connect timeout (default 5)
    TWIN_STATEMENT_TIMEOUT_MS     per-statement limit for runtime sessions (default 30000)
    TWIN_LOCK_TIMEOUT_MS          lock wait limit (default 5000)
    TWIN_IDLE_TX_TIMEOUT_MS       idle-in-transaction limit (default 60000)

The twin runtime NEVER falls back to DATABASE_URL (the Weespas / commerce variable): a missing
TWIN_DATABASE_URL is a configuration error, and a URL that reaches any database without the twin
identity marker fails readiness (schema_check.ready) before a statement of the caller runs.
"""
from __future__ import annotations

import os
from typing import Mapping, Optional

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine

from PE.ops.db import connection_security as CS
from PE.ops.db import privileges as P


class ConfigurationError(RuntimeError):
    pass


class NotReady(RuntimeError):
    def __init__(self, findings: list[str]):
        self.findings = findings
        super().__init__("twin database not ready: " + "; ".join(findings[:10]))


def _int(env: Mapping[str, str], key: str, default: int) -> int:
    raw = env.get(key, "").strip()
    if not raw:
        return default
    try:
        v = int(raw)
    except ValueError:
        raise ConfigurationError(f"{key} must be an integer") from None
    if v <= 0:
        raise ConfigurationError(f"{key} must be positive")
    return v


def is_production(env: Mapping[str, str]) -> bool:
    v = env.get("TWIN_ENV", "development").strip().lower()
    if v not in ("production", "development"):
        raise ConfigurationError("TWIN_ENV must be 'production' or 'development'")
    return v == "production"


def connect_args(env: Mapping[str, str], *, runtime: bool, application_name: str) -> dict:
    """libpq keyword arguments: TLS settings, timeouts and the server-side session limits."""
    opts = [f"-c lock_timeout={_int(env, 'TWIN_LOCK_TIMEOUT_MS', 5000)}ms"]
    if runtime:
        opts += [f"-c statement_timeout={_int(env, 'TWIN_STATEMENT_TIMEOUT_MS', 30000)}ms",
                 f"-c idle_in_transaction_session_timeout={_int(env, 'TWIN_IDLE_TX_TIMEOUT_MS', 60000)}ms"]
    out = {"connect_timeout": _int(env, "TWIN_CONNECT_TIMEOUT_S", 5), "options": " ".join(opts),
           "application_name": application_name}
    out.update(CS.connect_args_for(env.get("TWIN_DATABASE_SSLMODE", ""), env.get("TWIN_DATABASE_SSLROOTCERT", "")))
    return out


def _url(env: Mapping[str, str], var: str) -> str:
    url = env.get(var, "").strip()
    if not url:
        raise ConfigurationError(f"{var} is not set (the twin database has its own credentials; it never "
                                 "uses DATABASE_URL)")
    if not url.startswith("postgresql"):
        raise ConfigurationError(f"{var} must be a PostgreSQL URL")
    pol = CS.link_policy(url, sslmode=env.get("TWIN_DATABASE_SSLMODE", ""),
                         sslrootcert=env.get("TWIN_DATABASE_SSLROOTCERT", ""),
                         production=is_production(env), label=var)
    if pol.findings:
        raise ConfigurationError("; ".join(pol.findings))
    return url


def runtime_engine(env: Optional[Mapping[str, str]] = None, *, verify: bool = True,
                   model: P.RoleModel = P.TWIN, application_name: str = "twin-runtime",
                   pool_size: int = 5) -> Engine:
    """Engine for the runtime credential. verify=True runs the readiness gate once now and refuses
    (NotReady) on any finding; nothing of the caller runs against an unready or foreign database."""
    env = os.environ if env is None else env
    eng = create_engine(_url(env, "TWIN_DATABASE_URL"), pool_pre_ping=True, pool_size=pool_size,
                        max_overflow=pool_size, pool_timeout=_int(env, "TWIN_CONNECT_TIMEOUT_S", 5),
                        connect_args=connect_args(env, runtime=True, application_name=application_name))
    if verify:
        from PE.twin import schema_check
        with eng.connect() as conn:
            found = schema_check.ready(conn, model)
        if found:
            eng.dispose()
            raise NotReady(found)
    return eng


def migration_engine(model: P.RoleModel = P.TWIN, env: Optional[Mapping[str, str]] = None) -> Engine:
    """Engine for the migration credential; every connection acts as the owner role."""
    env = os.environ if env is None else env
    eng = create_engine(_url(env, "TWIN_MIGRATION_DATABASE_URL"), pool_pre_ping=True,
                        connect_args=connect_args(env, runtime=False, application_name="twin-migrate"))
    quoted = eng.dialect.identifier_preparer.quote(model.owner)

    @event.listens_for(eng, "connect")
    def _as_owner(dbapi_conn, _rec):
        cur = dbapi_conn.cursor()
        cur.execute(f"SET ROLE {quoted}")
        cur.close()
        dbapi_conn.commit()
    return eng
