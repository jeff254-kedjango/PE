"""M5.2 — the twin API: permanent identity, spatial asset lookup, match evidence and the reviewer's decisions.

    uvicorn PE.twin.api.app:app            # or: python -m PE.twin.api

One deployable (`twin-api`, 02 §3). What it is allowed to do is decided by three separate things:

    database, reading    TWIN_DATABASE_URL = the twin_api credential: SELECT only. Every GET uses it.
    database, writing    TWIN_REVIEW_DATABASE_URL = the twin_reviewer credential: INSERT on adjudication_request and
                         restricted_access_audit, nothing else. A reviewer's decision is FILED through it; the
                         worker (python -m PE.twin.identity adjudications) applies it under the database rules.
                         The API holds no credential that can change an identity.
    database, filing     TWIN_CONTRIBUTION_DATABASE_URL = the twin_contributor credential (M7): INSERT on
                         contribution_submission and contribution_original, nothing else — and no SELECT on the bytes.
                         A contributed CSV file is FILED through it; the worker (python -m PE.twin.contributions
                         process) validates it and registers what is accepted. The API cannot accept a dataset.
    who is asking        Weespas. A request carries the RS256 token Weespas minted for a signed-in user; it is
                         verified with the PUBLIC key (this service cannot mint one) and then, on every request,
                         the Weespas session authority is asked whether the session is still in force and what the
                         account's role is NOW (twin/api/session_authority.py). No answer → 503, never admission.

Nothing is served anonymously except liveness and readiness: the licences of the footprint sources are not
verified and no distribution clearance exists (owner decision D-4), so geometry and cross-references are only
shown to a signed-in Weespas user, and candidate / match evidence only to a reviewer (Weespas staff or admin).
"""

API_VERSION = "1.0.0"
