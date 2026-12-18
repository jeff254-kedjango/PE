"""Commerce service entrypoint.

The first service of the trading layer (PE/weespas_trade_architecture.md): a social,
proximity-native marketplace. Stands up alongside weespas (:8000) and InSAR (:8002) on
its own DB and port (:8003), verifying weespas-minted RS256 tokens with the public key
only.

Boot guard (fail-closed): in production the app REFUSES to start unless a JWT public key
is configured. Commerce carries trade identity, so a forgotten key must never silently run
the service unauthenticated (contrast the InSAR read app, which may run public). Uses the
modern lifespan context manager (InSAR style) to host the guard.
"""
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from PE.commerce.core import tenancy
from PE.commerce.core.admission import AdmissionLimit
from PE.commerce.core.config import settings
from PE.commerce.core.database import create_tables, engine
from PE.commerce.core.schema_check import verify_database
from PE.ops.observability import RequestContext, configure_logging
from PE.commerce.routers.feed import router as feed_router
from PE.commerce.routers.businesses import router as businesses_router
from PE.commerce.routers.sellers import router as sellers_router
from PE.commerce.routers.engagement import router as engagement_router
from PE.commerce.routers.orders import router as orders_router
from PE.commerce.routers.receipts import router as receipts_router
from PE.commerce.routers.reviews import router as reviews_router
from PE.commerce.routers.trending import router as trending_router
from PE.commerce.routers.quick_buys import router as quick_buys_router
from PE.commerce.routers.flash_sales import router as flash_sales_router
from PE.commerce.routers.search import router as search_router
# §8 Chunk B: seller-console Ranking Card data source. Sits under /sellers so it's colocated
# with the other seller-owner routes even though it lives in its own file to keep sellers.py
# from growing further.
from PE.commerce.routers.shop_ranking import router as shop_ranking_router
# §8 Chunk C: Viewing Card (heartbeat + live-count + view-history) and the Promote-All button.
# Sits under /shops/{shop_id}/... — the heartbeat is anon-callable, the rest are owner-only.
from PE.commerce.routers.shop_views import router as shop_views_router
# WeesStock F4: investor-facing market (consent-gated discovery/analytics — no transactions).
from PE.commerce.routers.weesstock import router as weesstock_router
from PE.commerce.routers.governance import router as governance_router
# M9 / WP-C9 core shop operations: branch profile / hours, catalogue / variants / offers, inventory, baskets and
# shop orders (docs/commerce/shop-operations.md).
from PE.commerce.routers.branches import router as branches_router
from PE.commerce.routers.catalogue import router as catalogue_router
from PE.commerce.routers.inventory import router as inventory_router
from PE.commerce.routers.baskets import router as baskets_router
from PE.commerce.core import permissions

logger = logging.getLogger(__name__)

VERSION = "0.1.0"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if settings.is_production() and not settings.auth_enabled:
        # Fail closed: never serve trade identity unauthenticated in production.
        raise RuntimeError(
            "COMMERCE_ENV=production but no JWT public key is configured "
            "(set COMMERCE_JWT_PUBLIC_KEY_PATH or COMMERCE_JWT_PUBLIC_KEY_INLINE). "
            "Refusing to start unauthenticated."
        )
    if settings.is_production() and settings.auth_enabled and (
            not settings.session_authority_required or not settings.weespas_introspection_secret):
        # Fail closed: without the session authority a weespas revocation could not end a
        # commerce token before its TTL (SECURITY.md §11.12).
        raise RuntimeError(
            "COMMERCE_ENV=production requires the weespas session authority "
            "(WEESPAS_INTROSPECTION_SECRET set, SESSION_AUTHORITY_MODE not 'disabled') — "
            "revoked weespas sessions would stay valid here. Refusing to start."
        )
    if not settings.session_authority_required:
        logger.warning("commerce starting with the session authority DISABLED — tokens are not "
                       "revocable here (isolated tests / local dev only; refused in production)")
    elif settings.auth_enabled and not settings.weespas_introspection_secret:
        logger.warning("WEESPAS_INTROSPECTION_SECRET is not set: every authenticated request "
                       "will be refused with 503 until it is")
    if settings.commerce_auth_epoch_redis_url or settings.commerce_legacy_sessionless_tokens_until:
        logger.warning("COMMERCE_AUTH_EPOCH_REDIS_URL / COMMERCE_LEGACY_SESSIONLESS_TOKENS_UNTIL "
                       "are retired and IGNORED (the weespas session authority decides). Remove them.")
    if not settings.auth_enabled:
        logger.warning(
            "commerce starting with auth DISABLED (no JWT public key) — dev only; "
            "every protected endpoint will return 503 until a key is provisioned."
        )
    # OD-29: an Owner-APPROVED permission grid, if one is configured — a proposal, an unapproved file or one that
    # touches a governance / approval / financial permission refuses the start (core/permissions.py validate_grid).
    if settings.commerce_permission_grid_file.strip():
        grid = permissions.load_grid_file(settings.commerce_permission_grid_file.strip())
        permissions.apply_grid(grid)
        logger.warning("commerce: permission grid in force: %s (%d permission(s) adjusted)",
                       grid.approval_reference, len(grid.outcomes))
    # M10 / WP-C10: the financial authority is an Owner decision recorded in the DATABASE and verified there
    # (core/financial_authority.py ``current``; models/owner_decisions.py) — never a file. The retired
    # COMMERCE_FINANCIAL_AUTHORITY_FILE refuses the start, so nobody believes a file is in force. Nothing recorded:
    # nobody holds a financial write (default deny). OD-34: there is no eTIMS adapter — ETIMS_ENABLED=true refuses
    # the start (services/etims.py).
    from PE.commerce.services import etims
    if settings.commerce_financial_authority_file.strip():
        raise RuntimeError(
            "COMMERCE_FINANCIAL_AUTHORITY_FILE is retired: a financial authority is an Owner decision recorded in the "
            "database under the Project Owner's verified signature (docs/commerce/financial-authority.md). "
            "Unset it.")
    etims.get_adapter()
    # Schema (DATABASE_SCHEMA_STARTUP, config.py): "create" builds / upgrades it (development);
    # "verify" (production) changes nothing and refuses to start unless it is complete and the
    # connection is a restricted runtime role (core/schema_check.py, ops/README.md).
    if settings.schema_startup_mode == "create":
        create_tables()
        _SCHEMA_STATE["schema"] = "created"
    else:
        verify_database(engine)
        _SCHEMA_STATE["schema"] = "verified"
    yield


_SCHEMA_STATE = {"schema": "not checked"}

# Structured JSON logs + request ids + secret redaction (ops/observability.py) in production, or
# wherever LOG_FORMAT is set; development keeps the default logging.
if settings.is_production() or os.environ.get("LOG_FORMAT"):
    configure_logging("commerce")


# The interactive docs and the OpenAPI schema (the full route and request map, /internal/* included) are a
# development aid: a production instance serves neither (as the twin API: twin/api/app.py).
_API_DOCS = not settings.is_production()
app = FastAPI(title="Commerce API", version=VERSION, lifespan=lifespan,
              docs_url="/docs" if _API_DOCS else None, redoc_url="/redoc" if _API_DOCS else None,
              openapi_url="/openapi.json" if _API_DOCS else None)


# Commerce's database unreachable / too slow — connection refused or dropped, statement or pool-wait
# timeout: 503 with Retry-After, not a 500. Nothing is served either way; the answer is predictable
# for clients and monitoring (dev/bench/RESULTS.md, failures under load).
@app.exception_handler(OperationalError)
@app.exception_handler(InterfaceError)
@app.exception_handler(PoolTimeoutError)
async def database_unavailable(request: Request, exc: Exception):
    logger.error("database.unavailable path=%s err=%s", request.url.path, type(exc).__name__)
    return JSONResponse(status_code=503, headers={"Retry-After": "2"},
                        content={"detail": "Service temporarily unavailable"})

# OD-28: a cross-shop operation whose own database credential is not configured is refused, never run as the
# runtime role (core/tenancy.py). OD-27: a verified subject outside the context grammar never becomes a database
# context — the request is refused (fail closed). A request session used without a bound principal is a
# programming error (ScopeMissing → 500): no data is served either way.
@app.exception_handler(tenancy.PurposeUnavailable)
async def purpose_unavailable(request: Request, exc: Exception):
    logger.error("tenancy.purpose_unavailable path=%s", request.url.path)
    return JSONResponse(status_code=503, headers={"Retry-After": "30"},
                        content={"detail": "Service temporarily unavailable"})


@app.exception_handler(tenancy.ScopeError)
async def scope_error(request: Request, exc: Exception):
    if isinstance(exc, tenancy.ScopeMissing):
        logger.error("tenancy.scope_missing path=%s", request.url.path)
        return JSONResponse(status_code=500, content={"detail": "Internal Server Error"})
    return JSONResponse(status_code=401, content={"detail": "Invalid token"})


# Admission control (core/admission.py), inside CORS so a refused request still carries CORS headers.
app.add_middleware(AdmissionLimit, max_inflight=settings.admission_max_inflight,
                   max_wait_s=settings.admission_max_wait_ms / 1000.0)

# Origin-locked CORS (mirrors weespas). allow_credentials so the weespas frontend may
# send the commerce bearer with a credentialed fetch.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
# Outermost: a request id (X-Request-ID) and one `http.request` record (route template, status,
# duration) for every request, refused ones included. Commerce has no metrics library in its lock:
# request rate, error rate and latency come from these records (ops/README.md, "Monitoring").
app.add_middleware(RequestContext)


@app.get("/health/ready", tags=["health"])
@permissions.declare(permissions.PUBLIC)
def readiness():
    """200 only when this instance can serve: its database answers, Redis answers (every money
    action checks the denylist there and fails closed without it), and start-up created or verified
    the schema. 503 names the failing check (exception types only). Bounded: 2 s connect timeout,
    1 s Redis timeouts."""
    from sqlalchemy import text

    from PE.commerce.services.denylist import _get_client
    checks: dict[str, str] = {}
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception as exc:
        checks["database"] = f"unavailable ({type(exc).__name__})"
    try:
        _get_client().ping()
        checks["redis"] = "ok"
    except Exception as exc:
        checks["redis"] = f"unavailable ({type(exc).__name__})"
    checks["schema"] = _SCHEMA_STATE["schema"]
    ok = checks["database"] == "ok" and checks["redis"] == "ok" and checks["schema"] in ("created", "verified")
    if not ok:
        logger.warning("health.not_ready %s", ", ".join(f"{k}={v}" for k, v in checks.items()))
    return JSONResponse(status_code=200 if ok else 503, content={"status": "ready" if ok else "not_ready",
                                                                 "checks": checks})


@app.get("/health", tags=["health"])
@permissions.declare(permissions.PUBLIC)
def health() -> dict:
    # `authorization` lets an operator confirm every instance runs the M3 enforcement path
    # (a pre-M3 instance does not report it) — SECURITY.md §11.12 rollout.
    return {"status": "ok", "version": VERSION, "auth_enabled": settings.auth_enabled,
            "authorization": "session_authority" if settings.session_authority_required else "disabled"}


@app.get("/health/authority", tags=["health"])
@permissions.declare(permissions.PUBLIC)
def authority_health():
    """Readiness: can this instance obtain session decisions right now? 503 → every
    authenticated request is being refused (fail closed). Counts only, no tokens."""
    from PE.commerce.services import session_authority
    ok, body = session_authority.health()
    body["decisions"] = session_authority.stats()
    return JSONResponse(status_code=200 if ok else 503, content=body)


app.include_router(feed_router, prefix="/api/v1", tags=["feed"])
app.include_router(sellers_router, prefix="/api/v1", tags=["sellers"])
app.include_router(businesses_router, prefix="/api/v1", tags=["businesses"])
app.include_router(engagement_router, prefix="/api/v1", tags=["engagement"])
app.include_router(orders_router, prefix="/api/v1", tags=["orders"])
app.include_router(receipts_router, prefix="/api/v1", tags=["receipts"])
app.include_router(reviews_router, prefix="/api/v1", tags=["reviews"])
app.include_router(trending_router, prefix="/api/v1", tags=["trending"])
app.include_router(quick_buys_router, prefix="/api/v1", tags=["quick-buys"])
app.include_router(flash_sales_router, prefix="/api/v1", tags=["flash-sales"])
app.include_router(search_router, prefix="/api/v1", tags=["search"])
app.include_router(shop_ranking_router, prefix="/api/v1", tags=["ranking"])
app.include_router(shop_views_router, prefix="/api/v1", tags=["shop-views"])
app.include_router(weesstock_router, prefix="/api/v1", tags=["weesstock"])
# M8 / WP-C8: memberships, invitations, approvals and permission introspection (routers/governance.py).
app.include_router(governance_router, prefix="/api/v1", tags=["governance"])
# M9 / WP-C9: core shop operations — every route declares its permission and the member routes are enforced by the
# WP-C8 engine (core/shop_context.py) and by row-level security (core/rls_operations.py).
app.include_router(branches_router, prefix="/api/v1")
app.include_router(catalogue_router, prefix="/api/v1")
app.include_router(inventory_router, prefix="/api/v1")
app.include_router(baskets_router, prefix="/api/v1")
# M10 / WP-C10: orders to money — payments, corrections, delegation, receipts (docs/commerce/financial-records.md).
# A financial write is FINANCIAL-bound: the general engine denies it to everybody; core/financial_context.py decides.
from PE.commerce.routers.finance import router as finance_router  # noqa: E402
app.include_router(finance_router, prefix="/api/v1")
# M11 / WP-C11: the public discovery contract pe-commerce-discovery/1 (docs/commerce/public-discovery-contract.md) —
# reads only, every route `discovery` (published fields, no shop context).
from PE.commerce.routers.discovery import router as discovery_router  # noqa: E402
app.include_router(discovery_router, prefix="/api/v1")

# M12 / WP-C12: the shop-floor authority door — the Weespas realtime service asks it, per action, whether the signed-in
# person may act for a shop (routers/shop_floor.py). No conversation content enters Commerce through it.
from PE.commerce.routers.shop_floor import router as shop_floor_router  # noqa: E402
app.include_router(shop_floor_router, prefix="/api/v1")

# AC-C8-6: every route declares its permission (core/permissions.py). An application with an undeclared route does
# not start — it is refused here, at import, not found later.
permissions.check_routes(app)
