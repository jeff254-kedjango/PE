"""Readiness of one Weespas process: GET /health/ready (main app and authority process).

`/health` stays pure liveness (the process answers). `/health/ready` is 200 only when this process
can serve: the database PRIMARY answers on the authority pool (every authorization decision needs
it), Redis answers (one-time codes, sign-in rate limits and sign-up fail closed without it — the
authority process does not use it), and start-up verified the schema and the credential
(DATABASE_SCHEMA_STARTUP=verify) or built it (create). 503 otherwise, naming the failing check —
exception TYPES only, never a URL, host or credential. Bounded: the database check runs on the
authority pool (statement timeout 1.5 s, pool wait 1 s), the Redis ping has a 2 s socket timeout.
"""
from __future__ import annotations

import logging

from fastapi.responses import JSONResponse

from PE.weespas.core import metrics

logger = logging.getLogger(__name__)

# Set by the start-up hooks: "verified" (production) | "created" / "development" (local stacks) |
# "not checked" (start-up has not run: never ready).
STATE = {"schema": "not checked"}


def readiness(db, *, redis_required: bool = True):
    checks: dict[str, str] = {}
    try:
        from PE.weespas.services import session_authority
        out = session_authority.primary_reachable(db)
        checks["database"] = "ok" if out.get("primary") is not False else "standby (refused)"
    except Exception as exc:  # any failure is a not-ready answer, never a 500
        checks["database"] = f"unavailable ({type(exc).__name__})"
    if redis_required:
        try:
            from PE.weespas.services.otp_service import _redis
            _redis().ping()
            checks["redis"] = "ok"
        except Exception as exc:
            checks["redis"] = f"unavailable ({type(exc).__name__})"
    checks["schema"] = STATE["schema"]
    good = {"database": checks["database"] == "ok",
            "schema": STATE["schema"] in ("verified", "created", "development")}
    if redis_required:
        good["redis"] = checks["redis"] == "ok"
    for name, ok in good.items():
        metrics.READINESS.labels(name).set(1 if ok else 0)
    if all(good.values()):
        return {"status": "ready", "checks": checks}
    logger.warning("health.not_ready %s", ", ".join(f"{k}={v}" for k, v in checks.items()))
    return JSONResponse(status_code=503, content={"status": "not_ready", "checks": checks},
                        headers={"Retry-After": "5"})
