import logging
import mimetypes
import os
from pathlib import Path

from fastapi import Depends, FastAPI, Header, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from PE.weespas.core.config import settings
from PE.weespas.core import health, media_storage, metrics
from PE.ops.observability import RequestContext, configure_logging
from PE.weespas.core.database import authority_engine, create_tables, engine, get_authority_db
from PE.weespas.core.schema_check import verify_database
from PE.weespas.routers.properties import router as properties_router
from PE.weespas.routers.auth import router as auth_router
from PE.weespas.routers.contact import router as contact_router
from PE.weespas.routers.agents import router as agents_router
from PE.weespas.routers.admin import router as admin_router
from PE.weespas.routers.staff import router as staff_router
from PE.weespas.routers.media import router as media_router
from PE.weespas.routers.property_documents import router as property_documents_router
from PE.weespas.routers.property_condition import router as property_condition_router
from PE.weespas.routers.analytics import router as analytics_router
from PE.weespas.routers.favorites import router as favorites_router
from PE.weespas.routers.dismissals import router as dismissals_router
from PE.weespas.routers.sessions import router as sessions_router
from PE.weespas.routers.me import router as me_router
from PE.weespas.routers.saved_searches import router as saved_searches_router
from PE.weespas.routers.role_applications import router as role_applications_router
from PE.weespas.routers.structural_flags import router as structural_flags_router
from PE.weespas.routers.reveal import router as reveal_router
from PE.weespas.routers.billing import router as billing_router
from PE.weespas.routers.metering import router as metering_router
from PE.weespas.routers.policy import router as policy_router
from PE.weespas.routers.insar import router as insar_router
from PE.weespas.routers.insar_telemetry import router as insar_telemetry_router
# M11 / WP-C11: the Twin client's door to Commerce's public discovery contract (pe-commerce-discovery/1)
from PE.weespas.routers.insar_discovery import router as insar_discovery_router
from PE.weespas.routers.insar_discovery import trade_router as trade_discovery_router
from PE.weespas.routers.notifications import router as notifications_router
from PE.weespas.routers.flag_reviews import router as flag_reviews_router
from PE.weespas.routers.memos import router as memos_router
from PE.weespas.routers.commerce import router as commerce_router
from PE.weespas.routers.internal_auth import router as internal_auth_router, health_body as authority_health_body
from PE.weespas.services import event_bus
from PE.weespas.middleware import SessionMiddleware
from PE.weespas.middleware.admission import AdmissionLimit

logger = logging.getLogger(__name__)

# Structured JSON logs with request ids and secret redaction (ops/observability.py) in production,
# or wherever LOG_FORMAT is set; development / test keep the default logging untouched.
if (settings.app_env or "").strip().lower() not in {"development", "test"} or os.environ.get("LOG_FORMAT"):
    configure_logging("weespas")

# Initialize FastAPI app
# The interactive docs and the OpenAPI schema (the full route and request map, /internal/* included) are a
# development aid: a production instance serves neither (as the twin API: twin/api/app.py).
_API_DOCS = (settings.app_env or "").strip().lower() in {"development", "test"}
app = FastAPI(
    title="Weespas API",
    description="Enterprise-scale property marketplace API for millions of concurrent users",
    version="2.0.0",
    docs_url="/docs" if _API_DOCS else None, redoc_url="/redoc" if _API_DOCS else None,
    openapi_url="/openapi.json" if _API_DOCS else None,
)


# The database unreachable / too slow — connection refused or dropped, statement or pool-wait
# timeout — on a route that queries it directly (sign-in, sign-up, profile writes…): 503 with
# Retry-After, like every authorization decision that cannot be taken, not a 500. Nothing is
# admitted either way; this makes the answer predictable for clients and monitoring (the
# measured case: password sign-in during an authority-database outage — dev/bench/RESULTS.md).
@app.exception_handler(OperationalError)
@app.exception_handler(InterfaceError)
@app.exception_handler(PoolTimeoutError)
async def database_unavailable(request: Request, exc: Exception):
    logger.error("database.unavailable path=%s err=%s", request.url.path, type(exc).__name__)
    return JSONResponse(status_code=503, headers={"Retry-After": "2"}, content={"detail": {
        "code": "service_unavailable",
        "message": "We couldn't complete that right now. Please try again in a moment."}})


# Analytics session middleware (must run inside CORS so it can set cookies)
app.add_middleware(SessionMiddleware)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    """HSTS in production. Gated on `cookie_secure` — the existing prod/HTTPS signal
    (cookie_secure=True is set only when we're served over HTTPS, see config.py). HSTS is
    meaningless without TLS, so this stays off in local http dev and turns on with the same
    switch that hardens the session cookie. One header per response."""
    response = await call_next(request)
    if settings.cookie_secure:
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
        )
    return response

# Admission control (middleware/admission.py): inside CORS (a refused request still carries CORS
# headers, so the browser sees the 503) and outside everything else — the analytics middleware
# included — so a refused request costs nothing.
app.add_middleware(AdmissionLimit, max_inflight=settings.admission_max_inflight,
                   max_wait_s=settings.admission_max_wait_ms / 1000.0)

# CORS Middleware — origins are env-driven (settings.cors_origins, CSV in .env).
# Default = the local Vite dev ports, so dev is unchanged; in PROD set CORS_ORIGINS
# to the real frontend origin(s) only. Origin-locking is the meaningful control here
# (credentials are allowed for the session cookie + JWT); methods/headers stay open
# because the cookie+JWT flows send a variety of headers and same-origin in prod.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Outermost (added last): every request — including one refused by admission control or CORS — gets
# a request id (X-Request-ID, on its log records too), one `http.request` record and its metrics.
app.add_middleware(RequestContext, on_complete=metrics.observe_request)

# ===================== STARTUP EVENTS =====================
@app.on_event("startup")
async def startup_event():
    """Initialize database tables on startup.

    Startup grants NO privileges. It used to promote whichever account held one
    hard-coded email address to admin on every boot; since emails are not
    verified, anyone who registered that address on a fresh / staging / restored
    database became admin at the next restart. The first administrator is now
    created by an explicit operator action — scripts/bootstrap_admin.py — and every
    later one through the admin-only role endpoints.

    Schema: DATABASE_SCHEMA_STARTUP (config.py). "create" (development / test) builds missing
    tables; "verify" (production) changes nothing and refuses to start unless the schema is at this
    release, the guards are in force and both pools connect as restricted runtime roles
    (core/schema_check.py, ops/README.md)."""
    if settings.schema_startup_mode == "create":
        create_tables()
        health.STATE["schema"] = "created"
    else:
        from starlette.concurrency import run_in_threadpool
        await run_in_threadpool(verify_database, engine)
        if settings.authority_database_url:
            await run_in_threadpool(verify_database, authority_engine, schema=False)
        health.STATE["schema"] = "verified"
    # Commerce / InSAR authorize from the session authority (SECURITY.md §11.12). Retire the
    # pre-M3 Redis checkpoint so an un-upgraded commerce / InSAR instance refuses every token
    # instead of trusting markers that may be stale. Best-effort; nothing here depends on it.
    # Which media root this process serves and what it holds: an empty or misplaced root is said
    # here, in the log, instead of showing only as broken images (core/media_storage.py).
    media_storage.log_storage(logger)
    if settings.retired_settings_in_use:
        logger.warning("Retired settings are set and IGNORED (SECURITY.md §11.12 — there is no "
                       "revocation propagation any more): %s. Remove them.",
                       ", ".join(settings.retired_settings_in_use))
    if settings.legacy_store_fence_on_startup:
        from PE.weespas.services.revocation_outbox import fence_legacy_store
        from starlette.concurrency import run_in_threadpool
        await run_in_threadpool(fence_legacy_store)
    if settings.cookie_secure and int(settings.trusted_proxy_hops or 0) == 0:
        # A TLS deployment almost always sits behind a reverse proxy. With the proxy
        # undeclared, every client appears as the proxy's address, so the per-IP limit
        # on one-time-code requests is skipped (per-phone limits still apply).
        logger.warning(
            "TRUSTED_PROXY_HOPS is 0 on a COOKIE_SECURE deployment: per-IP limiting of "
            "code requests is inactive behind a proxy. Set TRUSTED_PROXY_HOPS=1 if the "
            "app is behind one reverse proxy."
        )


@app.on_event("shutdown")
async def shutdown_event():
    """Close the async Redis pool backing the SSE contact bus (§8.1b). Idempotent —
    a no-op when no SSE traffic ever opened the client this process."""
    await event_bus.aclose()


# ===================== API ROUTES =====================
app.include_router(properties_router, prefix="/api/v1", tags=["properties"])
app.include_router(auth_router, prefix="/api/v1", tags=["auth"])
app.include_router(contact_router, prefix="/api/v1", tags=["contact"])
app.include_router(agents_router, prefix="/api/v1", tags=["agents"])
app.include_router(admin_router, prefix="/api/v1", tags=["admin"])
app.include_router(staff_router, prefix="/api/v1", tags=["staff"])
app.include_router(media_router, prefix="/api/v1", tags=["media"])
app.include_router(property_documents_router, prefix="/api/v1", tags=["property-documents"])
# M12: building condition assertions and BIM (IFC) of a property, for its owner — proxied to the twin
app.include_router(property_condition_router, prefix="/api/v1", tags=["property-condition"])
app.include_router(analytics_router, prefix="/api/v1", tags=["analytics"])
app.include_router(favorites_router, prefix="/api/v1", tags=["favorites"])
app.include_router(dismissals_router, prefix="/api/v1", tags=["dismissals"])
app.include_router(sessions_router, prefix="/api/v1", tags=["sessions"])
app.include_router(me_router, prefix="/api/v1", tags=["me"])
app.include_router(saved_searches_router, prefix="/api/v1", tags=["saved-searches"])
app.include_router(role_applications_router, prefix="/api/v1", tags=["role-applications"])
app.include_router(structural_flags_router, prefix="/api/v1", tags=["structural-flags"])
app.include_router(reveal_router, prefix="/api/v1", tags=["reveal"])
app.include_router(billing_router, prefix="/api/v1", tags=["billing"])
app.include_router(metering_router, prefix="/api/v1", tags=["metering"])
app.include_router(policy_router, prefix="/api/v1", tags=["policy"])
app.include_router(insar_router, prefix="/api/v1", tags=["insar"])
app.include_router(insar_telemetry_router, prefix="/api/v1", tags=["insar-telemetry"])
app.include_router(insar_discovery_router, prefix="/api/v1", tags=["insar"])
app.include_router(trade_discovery_router, prefix="/api/v1", tags=["commerce"])
app.include_router(notifications_router, prefix="/api/v1", tags=["notifications"])
app.include_router(flag_reviews_router, prefix="/api/v1", tags=["flag-reviews"])
# Platform memos: staff notices shown as dismissible banners (routers/memos.py, models/memo.py).
app.include_router(memos_router, prefix="/api/v1", tags=["memos"])
app.include_router(commerce_router, prefix="/api/v1", tags=["commerce"])
# Service-to-service only (commerce / InSAR → the session authority). Deliberately outside
# /api/v1: the gateway does not route /internal/ from the internet (deploy/*.conf).
app.include_router(internal_auth_router)
# Commerce M10 / WP-C10: the consumer of Commerce's `commerce.receipt.issued` outbox event — one inbox notification
# per receipt, idempotent; external channels off (routers/internal_commerce.py). Service-to-service, Commerce's secret.
from PE.weespas.routers.internal_commerce import router as internal_commerce_router  # noqa: E402
app.include_router(internal_commerce_router)
# Commerce M12 / WP-C12: the digital shop floor — presence, quick prompts, conversations, attachments, voice notes and
# call signalling (routers/shopfloor.py, weespas/shopfloor/**). Identity: the Weespas session; permissions: Commerce.
from PE.weespas.routers.shopfloor import router as shopfloor_router  # noqa: E402
app.include_router(shopfloor_router, prefix="/api/v1")

# Serve uploaded files (images, videos)
#
# WebP MUST be registered before the mount. StaticFiles derives Content-Type from
# `mimetypes.guess_type`, and CPython's table has no .webp entry on this interpreter
# (verified: 3.10 returns None), so every .webp fell back to `text/plain; charset=utf-8`.
# WebP is our PREFERRED stored format — routers/media.py transcodes to it and both upload
# paths accept image/webp — so this mislabels the bulk of served media, avatars included.
#
# It renders today only because no response sets `X-Content-Type-Options: nosniff`; browsers
# sniff the magic bytes and show the image anyway. That makes it a latent trap: adding nosniff
# (a routine hardening step) would instantly break every WebP image site-wide, with no code
# change anywhere near the images. Registering the real type removes the dependence on sniffing.
#
# `mimetypes.add_type` is idempotent and process-local — it cannot leak to other services.
mimetypes.add_type("image/webp", ".webp")
# The SAME root the upload endpoints write to (routers/media.py, routers/me.py: UPLOAD_DIR, default
# "uploads"). Serving a different directory than the one written to would make a recovered
# deployment (UPLOAD_DIR = the restored media root, ops/RUNBOOKS.md) serve the process directory's
# uploads/ instead — silently. Unset, the behaviour is unchanged.
#
# The root is resolved in ONE place (core/media_storage.py): UPLOAD_DIR, else <this package>/uploads —
# never the bare working-directory-relative "uploads" it used to be, which made the served directory
# depend on where the process was started and was silently created empty when it was the wrong one.
# MediaFiles is StaticFiles (content types, conditional and byte-range requests) that also logs a
# request for a file that is not there.
_uploads_dir = media_storage.upload_root()
_uploads_dir.mkdir(parents=True, exist_ok=True)
app.mount("/uploads", media_storage.MediaFiles(directory=str(_uploads_dir)), name="uploads")


# ===================== HEALTH CHECK =====================
@app.get("/health")
async def health_check():
    """Health check endpoint for monitoring"""
    return {"status": "ok", "version": "2.0.0"}


@app.get("/health/authority")
def authority_health(db=Depends(get_authority_db)):
    """Can the session authority decide right now? 200 when the database primary answers;
    503 otherwise — then every protected request on Weespas, commerce and InSAR is refused
    with 503 (fail closed). Runbook: SECURITY.md §11.12. No tokens, no session ids."""
    return authority_health_body(db)


@app.get("/health/ready", include_in_schema=False)
def readiness(db=Depends(get_authority_db)):
    """Can this process serve? Database primary, Redis, verified schema (core/health.py)."""
    return health.readiness(db)


@app.get("/metrics", include_in_schema=False)
def prometheus_metrics(authorization: str | None = Header(default=None)):
    """Prometheus exposition (core/metrics.py); 404 unless METRICS_TOKEN is set, then bearer-only."""
    return metrics.metrics_endpoint(authorization)


# The pre-M3 readiness route, kept for existing probes: same answer as /health/authority
# (there is no propagation left to be ready for).
app.add_api_route("/health/revocation", authority_health, methods=["GET"], include_in_schema=False)


@app.get("/")
async def root():
    """Root endpoint with API info"""
    return {
        "name": "Weespas API",
        "version": "2.0.0",
        "description": "Enterprise-scale property marketplace",
        "docs": "/docs",
        "redoc": "/redoc"
    }