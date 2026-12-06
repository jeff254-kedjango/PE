"""M7 — the CSV contribution path of the twin API (twin/contributions; twin 0016).

    POST /v1/contributions                    [contributor] submit a CSV file for a declared purpose
    GET  /v1/contributions                    [contributor] the caller's own submissions, newest first
    GET  /v1/contributions/contract           [contributor] the CSV contract: schema ids, columns, limits
    GET  /v1/contributions/{submission_uid}   [contributor] one of the caller's submissions: result, reasons, history
    GET  /v1/reference-label-sets             [reviewer]    label sets accepted contributions made available to the
                                                            matching evaluation / calibration path

Who may contribute (auth.py `contributor`): a signed-in Weespas session whose account was EXPLICITLY granted data
contribution — named in TWIN_CONTRIBUTOR_SUBJECTS, or carrying the capability `twin:data_contribution` in the session
authority's answer. No Weespas role grants it: the authority reports the account's primary role (user / agent / staff /
admin), and the `professional` role is admin-granted without credential evidence (06 §6). Deny by default.

Whose submissions: a contributor reads the submissions filed under their own subject, and no others. A platform role
is not ownership — staff and admin sessions get the same 404 as anyone else for a submission that is not theirs.
Nobody downloads a file through this API: the original bytes are readable by the worker and the backup only.

The request. The body is the file, byte for byte (Content-Type: text/csv). The declaration travels beside it, never
inside it:

    Contribution-Declaration   base64url of the declaration (a JSON object: purpose, schema_id, dataset_key, source, …)
    Content-SHA256             optional: the SHA-256 the client computed; a file that does not hash to it is rejected
    Contribution-Filename      optional: a display name; sanitised, never used as a path

What the API does with it: authenticate, authorise, bound (size, rate), FILE it with the twin_contributor credential
— and wait for the worker's result. It validates nothing itself and can accept nothing: 201 accepted (200 when the
same submission was already on file), 202 still pending, 422 rejected / quarantined with the reasons.
"""
from __future__ import annotations

import base64
import binascii
import json
import logging
import time
import uuid
from typing import Literal, Optional

from fastapi import Depends, Header, Query, Request
from starlette.concurrency import run_in_threadpool

from PE.ops.db import privileges as P
from PE.twin.contributions import contract as C
from PE.twin.contributions import service as S

from . import audit, config
from .auth import Principal, contributor, reviewer
from .errors import ApiError

logger = logging.getLogger("twin.api")
CONTRIBUTION_WRITE_TABLES = {"contribution_submission": ["INSERT"], "contribution_original": ["INSERT"]}
# twin 0022: ALL the contribution credential reads — the readiness records, and (rows of the database-verified session
# only: row-level security) what it filed and the designation that lets it file. app.verify_credentials refuses a
# credential that reads more, less, or without the row security.
CONTRIBUTION_READ_TABLES = P.TWIN_CONTRIBUTOR_READS
CONTRIBUTION_ROW_BOUND_TABLES = tuple(P.TWIN_CONTRIBUTION_ROW_SECURITY)
_DECLARATION_HEADER_MAX = 8_192


def _declaration(header: Optional[str]) -> dict:
    if not header:
        raise ApiError(400, "invalid_request", "A Contribution-Declaration header is required (base64url of a JSON object)")
    try:
        raw = base64.urlsafe_b64decode(header + "=" * (-len(header) % 4))
        doc = json.loads(raw.decode("utf-8"))
    except (binascii.Error, ValueError, UnicodeDecodeError):
        raise ApiError(400, "invalid_request", "Contribution-Declaration is not base64url of a JSON object") from None
    if not isinstance(doc, dict) or len(raw) > C.MAX_DECLARATION_CHARS:
        raise ApiError(400, "invalid_request", f"Contribution-Declaration is a JSON object of at most {C.MAX_DECLARATION_CHARS} bytes")
    return doc


def register(app, settings, *, engine, reading, rid, audit_fields, json_default, json_response, responses=None) -> None:
    """`engine`: the twin_contributor credential (None: every submission answers 503). `reading`: the API's read-only
    cursor context. The rest are the application's own helpers (request id, audit context, JSON)."""

    def view(p: Principal, submission_uid: str) -> Optional[dict]:
        with reading() as cur:
            return S.submission(cur, submission_uid, subject=p.subject)

    def file_and_wait(p: Principal, declaration: dict, content: bytes, filename: Optional[str], content_type: str,
                      declared: Optional[str], request_id: str) -> tuple[dict, bool]:
        if not p.db_assertion:
            raise ApiError(503, "authorization_unavailable", "Authentication is temporarily unavailable",
                           headers={"Retry-After": "2"}, audit={"reason": "no_database_assertion"})
        try:
            filed = _submit(p, declaration, content, filename, content_type, declared, request_id)
        except S.SubmissionNotAuthorised:
            raise ApiError(403, "forbidden", "This account may not contribute data (it is not a designated contributor)",
                           audit={"reason": "contribution_refused_by_database"}) from None
        deadline = time.monotonic() + settings.decision_wait_s
        out = view(p, filed["submission_uid"])
        while out["status"] == "pending" and time.monotonic() < deadline:
            time.sleep(0.1)
            out = view(p, filed["submission_uid"])
        return out, filed["replay"]

    def _submit(p, declaration, content, filename, content_type, declared, request_id):
        return S.submit(engine, contributor_subject=p.subject, contributor_role=p.role,
                         authorization_evidence={**p.authorization_evidence(request_id), "contribution_grant": p.contribution_grant},
                         declaration=declaration, content=content, filename=filename, content_type=content_type,
                        declared_sha256=declared, request_id=request_id, db_assertion=p.db_assertion)

    @app.post("/v1/contributions", tags=["contributions"], responses={**(responses or {}), 202: {"description": "Filed; not processed yet"}},
              status_code=201, summary="[contributor] Submit a CSV file for a declared purpose. Idempotent on the content.")
    async def submit(request: Request, p: Principal = Depends(contributor),
                     contribution_declaration: Optional[str] = Header(None, max_length=_DECLARATION_HEADER_MAX),
                     content_sha256: Optional[str] = Header(None, max_length=128),
                     contribution_filename: Optional[str] = Header(None, max_length=255),
                     content_type: Optional[str] = Header(None, max_length=120)):
        if engine is None:
            raise ApiError(503, "contribution_writes_unavailable", "The contribution path is not configured on this instance")
        media = (content_type or "").split(";")[0].strip().lower()
        if media != "text/csv":
            raise ApiError(415, "unsupported_media_type", "The body is the CSV file itself: Content-Type: text/csv",
                           audit={"reason": "contribution_media_type"})
        declaration = _declaration(contribution_declaration)
        if not app.state.contributions.allow(p.subject):
            raise ApiError(429, "rate_limited", "Too many submissions; retry later", headers={"Retry-After": "60"},
                           audit={"reason": "contribution_limit"})
        content = await request.body()              # bounded by the body limit of this path (C.MAX_BYTES)
        out, replay = await run_in_threadpool(file_and_wait, p, declaration, content, contribution_filename, media,
                                              content_sha256, rid(request))
        out["replay"] = replay
        out["links"] = {"submission": f"/v1/contributions/{out['submission_uid']}"}
        # who filed what — the declaration, the file and its name stay in the database
        audit.emit("contribution.filed", submission_uid=out["submission_uid"], outcome=out["status"], replay=replay,
                   **audit_fields(request))
        logger.info("twin.api.contribution_filed request_id=%s submission_uid=%s subject=%s status=%s replay=%s", rid(request),
                    out["submission_uid"], p.subject, out["status"], replay)
        headers = {"Location": out["links"]["submission"]}
        if out["status"] == "pending":
            return json_response(out, status_code=202, headers={**headers, "Retry-After": "1"})
        if out["status"] != "accepted":
            raise ApiError(422, f"contribution_{out['status']}",
                           "The file was not accepted and nothing from it was registered; see details.submission.reasons",
                           details={"submission": json.loads(json.dumps(out, default=json_default))}, headers=headers)
        return json_response(out, status_code=200 if replay else 201, headers=headers)

    @app.get("/v1/contributions", tags=["contributions"], responses=responses,
             summary="[contributor] The caller's own submissions, newest first")
    def own_submissions(p: Principal = Depends(contributor), limit: int = Query(config.PAGE_DEFAULT, ge=1, le=config.PAGE_MAX)):
        with reading() as cur:
            return {"submissions": S.submissions(cur, subject=p.subject, limit=limit),
                    "note": "only submissions filed under this account are listed"}

    @app.get("/v1/contributions/contract", tags=["contributions"], responses=responses,
             summary="[contributor] The CSV contract: schema ids, columns, declaration fields, limits")
    def contract(p: Principal = Depends(contributor)):
        return C.describe()

    @app.get("/v1/contributions/{submission_uid}", tags=["contributions"], responses=responses,
             summary="[contributor] One of the caller's submissions: status, reasons, dataset version, history")
    def own_submission(submission_uid: str, p: Principal = Depends(contributor)):
        try:
            submission_uid = str(uuid.UUID(submission_uid))
        except ValueError:
            raise ApiError(422, "invalid_input", "submission_uid is not an identifier of this API") from None
        out = view(p, submission_uid)
        if out is None:
            # not theirs, or not there: one answer — and a record of the attempt
            raise ApiError(404, "not_found", "No such submission",
                           audit={"reason": "contribution_not_disclosed", "submission_uid": submission_uid})
        return out

    @app.get("/v1/reference-label-sets", tags=["review"], responses=responses,
             summary="[reviewer] Label sets that accepted contributions made available to matching evaluation / calibration")
    def reference_label_sets(p: Principal = Depends(reviewer), role: Optional[Literal["calibration", "evaluation"]] = None,
                             all_versions: bool = False):
        with reading() as cur:
            return {"label_sets": S.label_sets(cur, role=role, current_only=not all_versions, limit=config.PAGE_MAX),
                    "note": "declared_reference_class and independence are what the contributor declared; reference_authority "
                            "is what the set IS evidence of — a contributed set is contributor_declared_unverified (or a "
                            "synthetic_fixture), never an independent reference: nothing here is approved or verified "
                            "ground truth, and none of it can support the promotion of a matcher configuration; "
                            "calibration and evaluation sets never share a pair"}
