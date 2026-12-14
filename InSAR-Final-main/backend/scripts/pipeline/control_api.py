"""Tiny control-plane API to trigger + monitor pipeline refreshes.

DELIBERATELY SEPARATE from the read-serving app (`app/main.py`), which stays a
pure read-only process over the in-RAM bundle. This is the operator/automation
seam (the future Weespas "rebuild this AOI" call lands here too). It only
enqueues Celery tasks and reports their status — it never does heavy work in the
request, and it never touches the serving app's data path.

Auth: a single shared token via `INSAR_ADMIN_TOKEN` (sent as `X-Admin-Token`).
If the env var is unset the API refuses to start a mutating request — refresh is
a privileged, expensive action and must not be open. (Status reads are allowed
without a token; they expose no data, only task state.)

Run (separately from the read app, different port):
    uvicorn scripts.pipeline.control_api:app --port 8001
"""
from __future__ import annotations

import hmac
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

from scripts.pipeline.celery_app import app as celery_app
from scripts.pipeline import tasks
from scripts.pipeline import reconcile_flags

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """On startup, heal any structural-flag export that was written while this
    control stack was offline (its rebuild trigger would have been a no-op). This
    enqueues a debounced rebuild only for AOIs whose served scores actually differ
    from their export — idempotent, and a no-op when everything is already in sync.
    Never blocks or fails startup (reconcile_on_startup swallows its own errors)."""
    requested = reconcile_flags.reconcile_on_startup()
    if requested:
        logger.warning("startup flag reconciliation enqueued rebuilds: %s", requested)
    yield


# The interactive docs and the OpenAPI schema (the full route and request map, /internal/* included) are a
# development aid: a production instance serves neither (as the twin API: twin/api/app.py).
# Same production rule as the read API (app/config.py is_production: INSAR_ENV starting "prod").
_API_DOCS = not os.getenv("INSAR_ENV", "development").strip().lower().startswith("prod")
app = FastAPI(title="InSAR pipeline control", version="0.1.0", lifespan=lifespan,
              docs_url="/docs" if _API_DOCS else None, redoc_url="/redoc" if _API_DOCS else None,
              openapi_url="/openapi.json" if _API_DOCS else None)


def _admin_refusal(token: str | None) -> tuple[int, str] | None:
    """(status, detail) when the caller is NOT the administrator, None when it is."""
    expected = os.environ.get("INSAR_ADMIN_TOKEN")
    if not expected:
        return 503, "refresh disabled: INSAR_ADMIN_TOKEN not configured"
    # Constant-time: the comparison must not leak how much of a guessed token was right.
    if not token or not hmac.compare_digest(token.encode(), expected.encode()):
        return 401, "invalid or missing X-Admin-Token"
    return None


def _require_admin(token: str | None) -> None:
    refusal = _admin_refusal(token)
    if refusal:
        raise HTTPException(*refusal)


@app.middleware("http")
async def _authenticate_before_validation(request, call_next):
    """Every state-changing /admin/ request is authenticated BEFORE its body is parsed or validated. FastAPI
    validates a request body before the handler (and its _require_admin) runs, so without this an anonymous
    caller received the endpoint's field-level validation errors (HTTP 422: which fields exist, their types)
    instead of a refusal. The handlers keep their own check as a second line."""
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.url.path.startswith("/admin/"):
        refusal = _admin_refusal(request.headers.get("x-admin-token"))
        if refusal:
            from fastapi.responses import JSONResponse
            return JSONResponse(status_code=refusal[0], content={"detail": refusal[1]})
    return await call_next(request)


class RefreshRequest(BaseModel):
    aoi: str
    # None: the AOI's one configured ascending track (scripts/aois.resolve_track); a county tile must name it.
    track: str | None = None
    tracks: str = "both"
    # When True, skip HyP3/clip/reproject and resume at the MintPy gate → join.
    # Use after copying OpenSARLab SBAS outputs back to disk.
    from_sbas: bool = False


@app.get("/health")
async def health() -> dict:
    return {"ok": True, "broker": celery_app.conf.broker_url}


@app.post("/admin/refresh")
async def trigger_refresh(
    req: RefreshRequest,
    x_admin_token: str | None = Header(default=None),
) -> dict:
    """Enqueue a refresh for one AOI; returns a task id to poll. Does NOT block
    on the pipeline (which can run for hours)."""
    _require_admin(x_admin_token)
    if req.from_sbas:
        async_result = tasks.rebuild_from_sbas.delay(req.aoi, req.track)
    else:
        async_result = tasks.refresh_aoi.delay(req.aoi, req.track, tracks=req.tracks)
    return {"task_id": async_result.id, "aoi": req.aoi, "from_sbas": req.from_sbas}


class RebuildRequest(BaseModel):
    aoi: str
    # None: the track the ACTIVE generation recorded for the AOI (tasks.rebuild_aoi).
    track: str | None = None


@app.post("/admin/request-rebuild")
async def request_rebuild(
    req: RebuildRequest,
    x_admin_token: str | None = Header(default=None),
) -> dict:
    """Debounced, provenance-aware rebuild of one AOI's scored data. This is the
    seam Weespas calls after a structural flag is recorded — a burst of flags
    coalesces into a single rebuild (see tasks.request_rebuild). Returns the
    enqueue id; the rebuild itself fires after the debounce window."""
    _require_admin(x_admin_token)
    async_result = tasks.request_rebuild.delay(req.aoi, req.track)
    return {"task_id": async_result.id, "aoi": req.aoi, "debounced": True}


@app.get("/admin/refresh/{task_id}")
async def refresh_status(task_id: str) -> dict:
    """Report a refresh task's state. Read-only; no token required."""
    res = celery_app.AsyncResult(task_id)
    body: dict = {"task_id": task_id, "state": res.state}
    # `info` is the return value on success, or the exception repr on failure.
    if res.failed():
        body["error"] = repr(res.info)
    elif res.successful():
        body["result"] = res.info
    return body
