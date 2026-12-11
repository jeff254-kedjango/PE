"""A TEST stand-in for the InSAR read app in the twin end-to-end stack. It publishes NO study areas.

The web client is one workspace: the twin's 3D city with the InSAR study areas as layers on it, so on
start it asks the InSAR read app for the list of study areas (GET /aois, through the dev server's /api
proxy). The twin stack runs no InSAR app — its subject is the twin — and with nothing behind the proxy
that request fails (HTTP 500 from the proxy), which the browser logs as a console error on every page.

This stub answers that one question with the true answer for this stack — there are no study areas —
so the workspace shows its "no InSAR study area" state and the twin tests can keep asserting a clean
console. It serves no InSAR data and is not evidence about the InSAR read app (InSAR-Final-main/backend
has its own tests).

    GET /aois      -> []
    GET /healthz   -> {"status": "ok", "stub": "insar-absent"}
    anything else  -> 404
"""
from __future__ import annotations

from fastapi import FastAPI

app = FastAPI(title="twin-e2e: InSAR read app stand-in (no study areas)", docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/aois")
def aois() -> list:
    return []


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok", "stub": "insar-absent"}
