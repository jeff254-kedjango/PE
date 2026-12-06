"""One error shape for every failure:

    {"error": {"code": "<stable machine code>", "message": "<for a person>", "request_id": "<X-Request-ID>",
               "details": …optional…}}

    400 invalid_request        malformed query / header        401 unauthenticated      no valid Weespas session
    403 forbidden              the role may not do this        404 not_found
    409 conflict | stale_evidence | idempotency_conflict | decision_refused
    413 query_too_large        a spatial query over the bound  422 invalid_input        a value that cannot be accepted
    413 request_too_large      a body over the limit of its path
    415 unsupported_media_type a contribution that is not text/csv
    422 contribution_rejected | contribution_quarantined       a contributed file that was not accepted (details.submission)
    429 rate_limited           a per-process limit was reached (twin/api/limits.py)
    503 authorization_unavailable | review_writes_unavailable | contribution_writes_unavailable | database_unavailable
        | authentication_not_configured
        | content_stale    3D building tiles built before a change of the identity registry (twin/api/tiles3d.py)
"""
from __future__ import annotations

from typing import Optional


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, *, details: Optional[dict] = None, headers: Optional[dict] = None,
                 audit: Optional[dict] = None):
        self.status, self.code, self.message, self.details, self.headers = status, code, message, details, headers or {}
        # fields for the audit event of a refusal (twin/api/audit.py): the reason and who was refused — never sent
        # to the client, never a credential
        self.audit = audit
        super().__init__(message)

    def body(self, request_id: str) -> dict:
        err = {"code": self.code, "message": self.message, "request_id": request_id}
        if self.details is not None:
            err["details"] = self.details
        return {"error": err}
