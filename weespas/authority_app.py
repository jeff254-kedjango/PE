"""The session authority as its own process: POST /internal/auth/introspect and nothing else.

    uvicorn PE.weespas.authority_app:app --host 10.x.x.x --port 8010 --workers 2

The SAME router, decision code and database as the main app (routers/internal_auth.py,
services/session_authority.py) — so the answer is identical — without the browser-facing stack
the main app wraps every request in (the analytics session middleware, the security-headers
middleware, CORS, the startup schema work). Commerce and InSAR point at it with
WEESPAS_AUTHORITY_URL / INSAR_WEESPAS_URL. Why a separate process (SECURITY.md §11.12):

  * cost — roughly a third of the per-decision latency on the main app is that middleware stack,
    which an internal service-to-service call does not need (measured: dev/bench/auth_bench.py);
  * isolation — downstream authorization load and browser load no longer share one event loop
    and threadpool: a burst of page traffic cannot delay every commerce / InSAR decision, and
    the reverse;
  * exposure — it listens on an internal address only and serves no public route at all.

The main app keeps serving /internal/auth/* too, so a small deployment can run one process.
"""
import os

from fastapi import Depends, FastAPI, Header

from PE.weespas.core.config import settings
from PE.weespas.core import health, metrics
from PE.ops.observability import RequestContext, configure_logging
from PE.weespas.core.database import authority_engine, get_authority_db
from PE.weespas.core.schema_check import verify_database
from PE.weespas.middleware.admission import AdmissionLimit
from PE.weespas.routers.internal_auth import health_body, router

app = FastAPI(title="Weespas session authority", docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(router)
# A decision that cannot start within the wait is a 503 (callers fail closed) rather than one
# that waits past the caller's read timeout (middleware/admission.py).
app.add_middleware(AdmissionLimit, max_inflight=settings.authority_admission_max_inflight,
                   max_wait_s=settings.admission_max_wait_ms / 1000.0)
app.add_middleware(RequestContext, on_complete=metrics.observe_request)
if (settings.app_env or "").strip().lower() not in {"development", "test"} or os.environ.get("LOG_FORMAT"):
    configure_logging("weespas-authority")


@app.on_event("startup")
def startup() -> None:
    """Production (DATABASE_SCHEMA_STARTUP=verify): refuse to serve unless the schema is at this
    release and the authority connects as a restricted runtime role (core/schema_check.py). This
    process never creates or alters anything."""
    if settings.schema_startup_mode == "verify":
        verify_database(authority_engine)
        health.STATE["schema"] = "verified"
    else:
        health.STATE["schema"] = "development"  # not verified (development / test); nothing to create here


@app.get("/health/ready")
def readiness(db=Depends(get_authority_db)):
    """The authority needs the primary only (no Redis): core/health.py."""
    return health.readiness(db, redis_required=False)


@app.get("/metrics")
def prometheus_metrics(authorization: str | None = Header(default=None)):
    return metrics.metrics_endpoint(authorization)


# Not named `health`: that name is the imported core.health module, which startup() and readiness() above use.
# A route function called `health` replaced it at import time, so this process failed at startup
# ("'function' object has no attribute 'STATE'") and /health/ready could never answer (found 2026-12-01 by
# dev/e2e/downstream_revocation_e2e.py, the first real start of this process since c3493b4).
@app.get("/health")
def health_endpoint(db=Depends(get_authority_db)):
    """Readiness of this authority process: 200 when the primary answers, 503 otherwise."""
    return health_body(db)
