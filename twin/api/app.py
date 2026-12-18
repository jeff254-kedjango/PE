"""The twin API application. See twin/api/__init__.py for the trust model, errors.py for the error shape.

Every path under /v1 requires a Weespas session. Reviewer-only paths are marked. OpenAPI (/openapi.json, /docs,
/redoc) is served in development only.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import re
import time
import threading
import uuid
from contextlib import contextmanager
from typing import Any, Literal, Optional

from fastapi import Depends, FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
import psycopg2
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from PE.ops.db import assertions
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from PE.ops.db import privileges as P
from PE.twin import db as twin_db
from PE.twin.identity import adjudication as J
from PE.twin.identity import hierarchy as H
from PE.twin.identity import keys as K
from PE.twin.identity import matching as M
from PE.twin.identity.admission import IdempotencyConflict

from . import API_VERSION, audit, config, contributions, flood, infrastructure, landslide, limits, queries as Q, tiles3d
from . import urban
from . import discovery_eligibility as discovery_rule
from . import condition
from .auth import Principal, authenticate, reviewer
from .errors import ApiError
from .session_authority import SessionAuthority

logger = logging.getLogger("twin.api")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
_SOURCE_ID = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+\Z")


# ---- request / response models (the OpenAPI contract) --------------------------------------------------------------
class ErrorBody(BaseModel):
    code: str
    message: str
    request_id: str
    details: Optional[Any] = None


class ErrorResponse(BaseModel):
    error: ErrorBody


class Me(BaseModel):
    subject: str
    role: str
    is_reviewer: bool
    permissions: list[str]
    reviewer_roles: list[str]
    review_grant: str = Field(default="none", description="Why this session may review: role | subject | capability | none")


class Feature(BaseModel):
    wsp_id: str = Field(description="Permanent identity wsp:<kind>:<ULID> — the key for map selection")
    kind: str
    status: str
    geometry_version: int
    geometry: dict = Field(description="GeoJSON, EPSG:4326, lon/lat")
    provenance: Any = Field(description="Provenance summary, or the text PROVENANCE MISSING")


class FeaturePage(BaseModel):
    features: list[Feature]
    count: int
    next_cursor: Optional[str] = None
    bounds: dict


class SpatialSearch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    geometry: dict = Field(description="GeoJSON Point, Polygon or MultiPolygon in EPSG:4326 (lon/lat)")
    radius_m: Optional[float] = Field(default=None, gt=0, le=config.MAX_POINT_RADIUS_M, description="For a Point")
    status: Optional[Literal["active", "retired", "demolished", "merged", "split", "any"]] = "active"
    limit: Optional[int] = Field(default=None, ge=1)
    cursor: Optional[str] = None


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    outcome: Literal["same", "different", "split", "merge", "not_a_building"]
    merge_kind: Optional[Literal["duplicate_correction", "physical_merge"]] = None
    reason: str = Field(min_length=3, max_length=2000, description="Why — recorded with the decision")
    evidence_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$",
                                      description="The fingerprint of the evidence the reviewer was shown (version binding)")
    payload: dict = Field(default_factory=dict, description="split: children; physical_merge: merged_wsp_ids, successor, "
                                                            "effective_date; not_a_building: applies_to")
    confirm: Literal[True] = Field(description="The reviewer confirmed the decision in the interface")


class DecisionResult(BaseModel):
    request_uid: str
    status: Literal["pending", "applied", "refused"]
    outcome: str
    merge_kind: Optional[str] = None
    refusal: Optional[str] = None
    replay: bool
    adjudication_uid: Optional[str] = None
    decided_at: Optional[dt.datetime] = None
    affected_wsp_ids: list[str] = []
    after_state: Optional[dict] = None
    links: dict


_ERRORS = {c: {"model": ErrorResponse} for c in (400, 401, 403, 404, 409, 413, 422, 429, 503)}


def _json_default(o):
    if isinstance(o, (dt.datetime, dt.date)):
        return o.isoformat()
    if isinstance(o, uuid.UUID):
        return str(o)
    raise TypeError(type(o).__name__)


class _Json(JSONResponse):
    def render(self, content) -> bytes:
        return json.dumps(content, default=_json_default, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


class _BodyLimit:
    """Refuses a request body larger than `max_bytes` BEFORE anything reads or parses it — and therefore before
    authentication, which FastAPI resolves after the body. A declared Content-Length is refused at once; a body
    without one (chunked) is cut off when it passes the limit. Pure ASGI: the body is never buffered here.
    `per_path` names the paths whose POST body has a limit of its own (M7: the contributed file)."""

    def __init__(self, app, max_bytes: int, per_path: Optional[dict] = None):
        self.app, self.default_max_bytes, self.per_path = app, max_bytes, dict(per_path or {})

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        return await _BodyLimited(self.app, self.per_path.get(scope.get("path"), self.default_max_bytes)
                                  if scope.get("method") == "POST" else self.default_max_bytes)(scope, receive, send)


class _BodyLimited:
    """One request under one limit (see _BodyLimit)."""

    def __init__(self, app, max_bytes: int):
        self.app, self.max_bytes = app, max_bytes

    async def __call__(self, scope, receive, send):
        declared = dict(scope.get("headers") or ()).get(b"content-length")
        state = {"seen": 0, "refused": False}

        async def refuse():
            state["refused"] = True
            rid = (scope.get("state") or {}).get("request_id") or uuid.uuid4().hex
            body = json.dumps(ApiError(413, "request_too_large", f"The request body is larger than {self.max_bytes} bytes")
                              .body(rid)).encode()
            await send({"type": "http.response.start", "status": 413,
                        "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                                    (b"connection", b"close")]})
            await send({"type": "http.response.body", "body": body})

        if declared is not None:
            try:
                too_large = int(declared) > self.max_bytes
            except ValueError:
                too_large = True
            if too_large:
                return await refuse()

        async def limited_receive():
            if state["refused"]:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                state["seen"] += len(message.get("body", b""))
                if state["seen"] > self.max_bytes:
                    await refuse()
                    return {"type": "http.disconnect"}
            return message

        async def guarded_send(message):
            if not state["refused"]:
                await send(message)

        await self.app(scope, limited_receive, guarded_send)


_WRITE_PRIVILEGES = """
    SELECT c.relname::text, array_remove(ARRAY[
               CASE WHEN has_table_privilege(c.oid, 'INSERT') THEN 'INSERT' END,
               CASE WHEN has_table_privilege(c.oid, 'UPDATE') THEN 'UPDATE' END,
               CASE WHEN has_table_privilege(c.oid, 'DELETE') THEN 'DELETE' END,
               CASE WHEN has_table_privilege(c.oid, 'TRUNCATE') THEN 'TRUNCATE' END], NULL)
      FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
       AND has_table_privilege(c.oid, 'INSERT, UPDATE, DELETE, TRUNCATE')
     ORDER BY 1"""
# pg_sequence holds sequences and nothing else: has_sequence_privilege() is only ever given a sequence, whatever
# order the planner evaluates the conditions in (asked of pg_class, it fails on the first index it is handed).
_SEQUENCE_PRIVILEGES = """
    SELECT s.seqrelid::regclass::text
      FROM pg_sequence s JOIN pg_class c ON c.oid = s.seqrelid JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE n.nspname = 'public' AND has_sequence_privilege(s.seqrelid, 'USAGE, UPDATE')
     ORDER BY 1"""
# Roles this credential can become with SET ROLE (membership, inherited or not) that could write, own or administer.
# has_table_privilege() above counts privileges inherited through INHERIT memberships only; a NOINHERIT membership in
# a writer role would pass it and still let the API process `SET ROLE` to write (M5.2 acceptance-gap closure).
_WRITER_MEMBERSHIPS = """
    SELECT r.rolname::text FROM pg_roles r
     WHERE r.rolname <> current_user AND pg_has_role(current_user, r.oid, 'MEMBER')
       AND (r.rolsuper OR r.rolcreaterole OR r.rolcreatedb OR r.rolbypassrls OR EXISTS (
            SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
             WHERE n.nspname = 'public' AND (c.relowner = r.oid
                   OR (c.relkind IN ('r', 'p') AND has_table_privilege(r.oid, c.oid, 'INSERT, UPDATE, DELETE, TRUNCATE')))))
     ORDER BY 1"""
# M7: the original bytes of contributed files (twin 0016) — false on a database that does not have the table yet.
_READS_CONTRIBUTED_FILES = """
    SELECT coalesce((SELECT has_table_privilege(c.oid, 'SELECT') FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                      WHERE n.nspname = 'public' AND c.relname = 'contribution_original'), false)"""
# twin 0022: what this credential may SELECT among the twin's own tables and views (a privilege on the relation or on
# one of its columns) and the sequences whose state it may read, and which of its readable tables have row security.
_READABLE_RELATIONS = """
    SELECT c.relname::text, c.relkind::text, c.relrowsecurity
      FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
       AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype = 'e' AND d.classid = 'pg_class'::regclass)
       AND (has_table_privilege(c.oid, 'SELECT') OR has_any_column_privilege(c.oid, 'SELECT'))
     ORDER BY 1"""
_READABLE_SEQUENCES = """
    SELECT count(*) FROM pg_sequence s JOIN pg_class c ON c.oid = s.seqrelid JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE n.nspname = 'public' AND has_sequence_privilege(s.seqrelid, 'SELECT')"""
# twin 0021: the reviewer files requests only; the audit trail is written by the audited-read functions.
REVIEW_WRITE_TABLES = {"adjudication_request": ["INSERT"]}
# twin 0021: the audited read of a restricted record — a committed request, then the read; the reviewer credential
# executes both, no other credential does.
_EXECUTES_RESTRICTED_READ = f"""
    SELECT coalesce(has_function_privilege(to_regprocedure('public.{P.TWIN_RESTRICTED_READ_FUNCTION}'), 'EXECUTE'), false)
       AND coalesce(has_function_privilege(to_regprocedure('public.{P.TWIN_RESTRICTED_READ_REQUEST_FUNCTION}'), 'EXECUTE'), false)"""


def stored_idempotency_key(subject: str, key: str) -> str:
    """The idempotency key as stored: namespaced by the reviewer, so one reviewer cannot collide with — or replay —
    another's. The column holds 200 characters.

      * `<subject>:<key>` when it fits, and its SHA-256 (`sha256:<hex>`) when it does not — exactly as before, so
        every key already stored, and every retry of a request filed before this change, still matches;
      * that form is unambiguous only while a subject contains no ':' (a key may: `a:b` + `c` and `a` + `b:c` would
        both read `a:b:c`). Weespas subjects are identifiers without ':' today. A subject that does contain one, or
        that spells the hashed form's prefix, is stored as `sha256v2:<hex>` of a length-prefixed encoding — a
        namespace of its own, which no plain or legacy-hashed key can enter."""
    if ":" in subject or subject in ("sha256", "sha256v2"):
        return "sha256v2:" + hashlib.sha256(f"{len(subject)}:{subject}:{key}".encode("utf-8")).hexdigest()
    full = f"{subject}:{key}"
    return full if len(full) <= 200 else "sha256:" + hashlib.sha256(full.encode("utf-8")).hexdigest()


def verify_credentials(read_engine, review_engine, contribution_engine=None) -> list[str]:
    """What is wrong with the two database credentials of the API, as the DATABASE reports it (empty: nothing).
    The read credential may write nothing at all; the review credential may INSERT into the two request tables and
    nothing else. 'The API is read-only' is a property of the role — this is where it is checked, not assumed."""
    problems = []
    for name, eng, allowed in (("TWIN_DATABASE_URL", read_engine, {}), ("TWIN_REVIEW_DATABASE_URL", review_engine, REVIEW_WRITE_TABLES),
                               # M7: the contribution credential files a submission and its bytes, and nothing else
                               ("TWIN_CONTRIBUTION_DATABASE_URL", contribution_engine, contributions.CONTRIBUTION_WRITE_TABLES)):
        if eng is None:
            continue
        with eng.connect() as conn:
            user, is_super = conn.exec_driver_sql(
                "SELECT current_user::text, (SELECT rolsuper OR rolcreaterole OR rolcreatedb OR rolbypassrls FROM pg_roles "
                "WHERE rolname = current_user)").one()
            have = {r[0]: list(r[1]) for r in conn.exec_driver_sql(_WRITE_PRIVILEGES)}
            sequences = [r[0] for r in conn.exec_driver_sql(_SEQUENCE_PRIVILEGES)]
            may_create = conn.exec_driver_sql("SELECT has_schema_privilege('public', 'CREATE') OR "
                                              "has_database_privilege(current_database(), 'CREATE')").scalar()
            may_temp = conn.exec_driver_sql("SELECT has_database_privilege(current_database(), 'TEMPORARY')").scalar()
            writers = [r[0] for r in conn.exec_driver_sql(_WRITER_MEMBERSHIPS)]
            reads_originals = conn.exec_driver_sql(_READS_CONTRIBUTED_FILES).scalar()
            restricted_read = conn.exec_driver_sql(_EXECUTES_RESTRICTED_READ).scalar()
            readable = [tuple(r) for r in conn.exec_driver_sql(_READABLE_RELATIONS)] \
                if allowed is contributions.CONTRIBUTION_WRITE_TABLES else []
            readable_sequences = conn.exec_driver_sql(_READABLE_SEQUENCES).scalar() \
                if allowed is contributions.CONTRIBUTION_WRITE_TABLES else 0
            conn.rollback()
        if is_super:
            problems.append(f"{name}: role {user} is a superuser or may create roles / databases / bypass row security")
        extra = {t: v for t, v in have.items() if v != allowed.get(t)}
        if extra:
            shown = ", ".join(f"{t} ({'/'.join(v)})" for t, v in sorted(extra.items())[:5])
            problems.append(f"{name}: role {user} holds write privileges it must not have — {shown}"
                            + (f" and {len(extra) - 5} more table(s)" if len(extra) > 5 else ""))
        if sequences:
            # neither credential advances a sequence: the API reads, and a request row takes its id from a function
            problems.append(f"{name}: role {user} may use or set {len(sequences)} sequence(s) — {', '.join(sequences[:3])}")
        if may_create:
            problems.append(f"{name}: role {user} may create objects in the schema or the database")
        if may_temp:
            problems.append(f"{name}: role {user} may create temporary tables (the role model grants no runtime role TEMPORARY)")
        if writers:
            problems.append(f"{name}: role {user} can SET ROLE to {', '.join(writers[:3])}, which may write, own or administer")
        if reads_originals:
            # M7: no credential of the API reads a contributed file back — the worker and the backup do
            problems.append(f"{name}: role {user} may read the original bytes of contributed files (contribution_original)")
        if restricted_read and allowed is not REVIEW_WRITE_TABLES:
            problems.append(f"{name}: role {user} may read restricted records (twin_restricted_read): only the review credential may")
        if not restricted_read and allowed is REVIEW_WRITE_TABLES:
            problems.append(f"{name}: role {user} cannot execute twin_restricted_read: a reviewer's restricted read would fail")
        missing = sorted(set(allowed) - set(have))
        if missing:
            problems.append(f"{name}: role {user} cannot INSERT into {', '.join(missing)}")
        if allowed is contributions.CONTRIBUTION_WRITE_TABLES:
            # twin 0022: the contribution credential FILES. It reads the readiness records and — under row security,
            # bound to the database-verified session — the submissions and the designation of the caller; it reads no
            # other table, no view and no sequence (it used to read like the read credential).
            names = {r[0] for r in readable}
            beyond = sorted(names - set(contributions.CONTRIBUTION_READ_TABLES))
            if beyond:
                problems.append(f"{name}: role {user} may read {len(beyond)} relation(s) it does not need to file a "
                                f"submission — {', '.join(beyond[:5])}" + (" …" if len(beyond) > 5 else ""))
            if readable_sequences:
                problems.append(f"{name}: role {user} may read the state of {readable_sequences} sequence(s)")
            lacking = sorted(set(contributions.CONTRIBUTION_READ_TABLES) - names)
            if lacking:
                problems.append(f"{name}: role {user} cannot read {', '.join(lacking)}: a submission could not be filed")
            unbound = sorted(r[0] for r in readable if r[0] in contributions.CONTRIBUTION_ROW_BOUND_TABLES and not r[2])
            if unbound:
                problems.append(f"{name}: {', '.join(unbound)} has no row-level security (twin 0022): role {user} would "
                                "read every contributor's rows")
    return problems


def create_app(env=None, *, read_engine=None, review_engine=None, authority=None, contribution_engine=None) -> FastAPI:
    """The application. `read_engine` / `review_engine` / `authority` are injected by tests; a deployment passes
    nothing and everything is built from the environment, with the readiness gate of twin/db.py."""
    env = os.environ if env is None else env
    settings = config.load(env)
    if read_engine is None:
        # 10 + 10 overflow: the request threads share this pool; a request that cannot get a connection within the
        # connect timeout answers 503 (database_unavailable) rather than queueing without bound
        read_engine = twin_db.runtime_engine(env, application_name="twin-api", pool_size=10)
    if review_engine is None and settings.review_database_configured:
        review_engine = twin_db.runtime_engine({**env, "TWIN_DATABASE_URL": env["TWIN_REVIEW_DATABASE_URL"]},
                                               application_name="twin-api-review", pool_size=2)
    if contribution_engine is None and settings.contribution_database_configured:
        contribution_engine = twin_db.runtime_engine({**env, "TWIN_DATABASE_URL": env["TWIN_CONTRIBUTION_DATABASE_URL"]},
                                                     application_name="twin-api-contribution", pool_size=2)
    if authority is None:
        authority = SessionAuthority(settings.authority_url, settings.authority_secret, required=settings.authority_required,
                                     timeout_s=settings.authority_timeout_s, ca_bundle=settings.authority_ca_bundle)

    # The role separation is verified against the database, for injected engines as for configured ones: an API
    # started with the worker's (or an owner's) credential would work — and would not be read-only.
    problems = verify_credentials(read_engine, review_engine, contribution_engine)
    if problems:
        raise twin_db.ConfigurationError("twin API database credentials: " + "; ".join(problems))

    app = FastAPI(title="Weespas twin API", version=API_VERSION, default_response_class=_Json,
                  # Development only — all three. The interactive pages load scripts from a public CDN, and the
                  # contract lists every reviewer route and model to anyone who can reach the port: a production
                  # instance serves none of them (the contract is read from a development instance).
                  docs_url=None if settings.production else "/docs", redoc_url=None if settings.production else "/redoc",
                  openapi_url=None if settings.production else "/openapi.json",
                  description=__doc__ + "\n\nIdentity is permanent (`wsp:<kind>:<ULID>`). A match PROPOSAL is never an "
                                        "identity decision; scores are an uncalibrated rule baseline.")
    app.state.settings, app.state.read_engine, app.state.review_engine, app.state.authority = (
        settings, read_engine, review_engine, authority)
    # per-process backstops (limits.py says what they are not) and the budgeted log of refusals (audit.py)
    app.state.auth_failures = limits.WindowLimit(settings.auth_failures_per_minute)
    app.state.decisions = limits.WindowLimit(settings.decisions_per_minute)
    app.state.contributions = limits.WindowLimit(settings.contributions_per_minute)
    app.state.contribution_engine = contribution_engine
    app.state.denials = audit.DenialLog()

    def client_of(request: Request) -> tuple[str, bool]:
        return limits.client_address(request.client.host if request.client else None,
                                     request.headers.get("x-forwarded-for"), settings.trusted_proxies)
    app.state.client_of = client_of
    app.add_middleware(_BodyLimit, max_bytes=config.MAX_BODY_BYTES,      # innermost: the request id exists by then
                       per_path={config.CONTRIBUTION_PATH: contributions.C.MAX_BYTES,
                                 condition.BIM_PATH: condition.bim_max_bytes()})      # M12: the IFC file
    if settings.allowed_hosts:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(settings.allowed_hosts))
    if settings.cors_origins:
        app.add_middleware(CORSMiddleware, allow_origins=list(settings.cors_origins), allow_methods=["GET", "POST"],
                           allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Access-Reason", "X-Request-ID",
                                          "Contribution-Declaration", "Contribution-Filename", "Content-SHA256"],
                           expose_headers=["X-Request-ID"], max_age=600)

    # ---- plumbing ---------------------------------------------------------------------------------------------------
    @app.middleware("http")
    async def _request_id(request: Request, call_next):
        rid = request.headers.get("x-request-id", "")
        request.state.request_id = rid if re.fullmatch(r"[A-Za-z0-9._-]{8,64}", rid) else uuid.uuid4().hex
        t0 = time.perf_counter()
        if b"%00" in request.scope.get("query_string", b""):
            # a NUL cannot be stored or compared by the database: refuse it here rather than fail somewhere inside
            response = _Json(ApiError(422, "invalid_input", "The request contains a character that is not accepted")
                             .body(request.state.request_id), status_code=422)
        else:
            try:
                response = await call_next(request)
            except Exception as exc:              # noqa: BLE001 — the error contract holds for faults too
                logger.error("twin.api.unhandled_error request_id=%s kind=%s", request.state.request_id, type(exc).__name__)
                response = _Json(ApiError(500, "internal_error", "The request could not be processed").body(request.state.request_id),
                                 status_code=500)
        response.headers["X-Request-ID"] = request.state.request_id
        response.headers["Server-Timing"] = f"app;dur={(time.perf_counter() - t0) * 1000:.1f}"
        response.headers["Cache-Control"] = "no-store"          # identity state and evidence are never cached by a browser
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def _rid(request: Request) -> str:
        return getattr(request.state, "request_id", "unknown")

    def _route(request: Request) -> str:
        """The route TEMPLATE (/v1/assets/{wsp_id}) — never the path a client typed."""
        return getattr(request.scope.get("route"), "path", None) or "(unmatched)"

    def _audit_fields(request: Request) -> dict:
        p = getattr(request.state, "principal", None)
        out = {"request_id": _rid(request), "method": request.method, "route": _route(request)}
        if p is not None:
            out.update(subject=p.subject, role=p.role, session_id=p.session_id, token_fp=p.token_sha256[:16])
        return out

    _DENIAL_EVENTS = {401: "auth.denied", 403: "authz.denied", 429: "ratelimit.denied", 503: "auth.unavailable"}

    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError):
        if exc.audit is not None or exc.status in (401, 403):
            fields = {**_audit_fields(request), **(exc.audit or {})}
            reason = fields.pop("reason", exc.code)
            app.state.denials.denied(_DENIAL_EVENTS.get(exc.status, "request.denied"), client=client_of(request)[0],
                                     reason=reason, status=exc.status, code=exc.code, **fields)
        return _Json(exc.body(_rid(request)), status_code=exc.status, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def _invalid(request: Request, exc: RequestValidationError):
        details = [{"where": ".".join(str(p) for p in e.get("loc", ())), "problem": e.get("msg")} for e in exc.errors()[:20]]
        return _Json(ApiError(422, "invalid_input", "The request is not valid", details={"fields": details}).body(_rid(request)),
                     status_code=422)

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException):
        code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "error")
        return _Json(ApiError(exc.status_code, code, str(exc.detail)).body(_rid(request)), status_code=exc.status_code)

    @app.exception_handler(SQLAlchemyError)
    async def _db(request: Request, exc: SQLAlchemyError):
        logger.error("twin.api.database_error request_id=%s kind=%s", _rid(request), type(exc).__name__)
        return _Json(ApiError(503, "database_unavailable", "The twin database is not available").body(_rid(request)),
                     status_code=503, headers={"Retry-After": "2"})

    @app.exception_handler(psycopg2.Error)
    async def _driver(request: Request, exc: psycopg2.Error):
        # the paths that use a DB-API cursor directly (decisions, hierarchy, history) raise the driver's errors
        if isinstance(exc, psycopg2.DataError):
            return _Json(ApiError(422, "invalid_input", "The request is not valid").body(_rid(request)), status_code=422)
        logger.error("twin.api.database_error request_id=%s kind=%s", _rid(request), type(exc).__name__)
        return _Json(ApiError(503, "database_unavailable", "The twin database is not available").body(_rid(request)),
                     status_code=503, headers={"Retry-After": "2"})

    @contextmanager
    def reading():
        """A cursor of the READ credential, in a read-only transaction that is always rolled back."""
        raw = read_engine.raw_connection()
        try:
            cur = raw.cursor()
            cur.execute("SET TRANSACTION READ ONLY")
            yield cur
        except Exception as exc:
            if isinstance(exc, psycopg2.DataError):
                # a value the database cannot read as what the query needs (a forged cursor, an id of another shape):
                # the caller's input, not an outage
                raise ApiError(422, "invalid_input", "The request is not valid") from None
            if isinstance(exc, psycopg2.Error):
                logger.error("twin.api.database_error kind=%s", type(exc).__name__)
                raise ApiError(503, "database_unavailable", "The twin database is not available",
                               headers={"Retry-After": "2"}) from None
            raise
        finally:
            try:
                raw.rollback()
            finally:
                raw.close()

    def _wsp(wsp_id: str) -> str:
        if not K.WSP_ID_RE.fullmatch(wsp_id):
            raise ApiError(422, "invalid_input", "wsp_id is not a permanent identifier (wsp:<kind>:<ULID>)")
        return wsp_id

    def _uuid(value: str, what: str) -> str:
        if not _UUID.fullmatch(value):
            raise ApiError(422, "invalid_input", f"{what} is not an identifier of this API")
        return value

    def _limit(limit: Optional[int], cap: int = config.PAGE_MAX, default: int = config.PAGE_DEFAULT) -> int:
        if limit is None:
            return min(default, cap)
        if limit < 1:
            raise ApiError(422, "invalid_input", "limit is at least 1")
        return min(limit, cap)                   # a larger request is clamped, never honoured

    def _status(status: Optional[str]) -> Optional[str]:
        return None if status in (None, "any") else status

    def _asset_or_404(cur, wsp_id: str) -> dict:
        a = Q.asset(cur, _wsp(wsp_id))
        if a is None:
            raise ApiError(404, "not_found", "No asset has this identifier")
        return a

    def _restricted_id(wsp_id: str) -> bool:
        """Whether an identifier names a restricted record (a dwelling, C3). The kind is part of the permanent
        identifier (wsp:<kind>:<ULID>, checked by the database), so the API decides WITHOUT reading the record —
        its read credential cannot read one any more (twin 0018: row-level security)."""
        return _wsp(wsp_id).split(":")[1] in H.RESTRICTED_KINDS

    def _restricted_read(p: Principal, request: Request, wsp_id: str, reason: Optional[str], section: str,
                         **window) -> dict:
        """A restricted record, read the only way the database allows (twin 0018 / 0021, PRIV-DWL-03): anyone but a
        reviewer learns nothing — the same 404 as an identifier that does not exist; a reviewer states why. Two
        transactions on the reviewer credential, each presenting the session authority's database assertion (the
        database takes WHO reads from it — never from an argument): twin_restricted_read_request() records the request
        and is COMMITTED; twin_restricted_read(request) then returns the record and writes the read's audit row. A
        rollback of the read cannot erase who asked and why. No row, no data; the API and the database decide the same."""
        action = f"{section}.read_restricted"
        if not p.is_reviewer:
            # answered as "not found" — and recorded as what it is: a refused read of a restricted record
            raise ApiError(404, "not_found", "No asset has this identifier",
                           audit={"reason": "restricted_record_not_disclosed", "action": action})
        if not reason or len(reason.strip()) < 3:
            raise ApiError(400, "invalid_request", "Reading a restricted record needs a reason (X-Access-Reason)")
        eng = _require_review_engine()
        if not p.db_assertion:
            raise ApiError(503, "authorization_unavailable", "Authentication is temporarily unavailable",
                           headers={"Retry-After": "2"}, audit={"reason": "no_database_assertion", "action": action})
        try:
            with eng.begin() as conn:
                assertions.establish(conn, p.db_assertion, assertions.AUD_TWIN)
                req = conn.exec_driver_sql("SELECT twin_restricted_read_request(%s, %s, %s, %s)",
                                           (wsp_id, section, reason.strip(), _rid(request))).scalar()
            if req is None:
                raise ApiError(404, "not_found", "No asset has this identifier")
            with eng.begin() as conn:
                assertions.establish(conn, p.db_assertion, assertions.AUD_TWIN)
                doc = conn.exec_driver_sql("SELECT twin_restricted_read(%s, %s, %s)",
                                           (req, window.get("valid_at"), window.get("known_at"))).scalar()
        except DBAPIError as exc:
            code = getattr(getattr(exc, "orig", None), "pgcode", None)
            if code in ("42501", "28000"):
                # the database refused the reviewer (not designated, no longer designated, no verified session)
                raise ApiError(403, "forbidden", "This account may not read restricted records",
                               audit={"reason": "restricted_read_refused_by_database", "action": action}) from None
            raise
        if doc is None:
            raise ApiError(404, "not_found", "No asset has this identifier")
        # the durable record is the database row; this line is for detection (the stated reason stays in the database)
        audit.emit("review.restricted_read", action=action, asset_uid=doc["asset"]["asset_uid"], **_audit_fields(request))
        return doc["data"]

    def _require_review_engine():
        if review_engine is None:
            raise ApiError(503, "review_writes_unavailable", "The reviewer write path is not configured on this instance")
        return review_engine

    # ---- service ----------------------------------------------------------------------------------------------------
    # /readyz is unauthenticated and touches the database and the session authority: its answer is reused for
    # READY_CACHE_S, so a flood of probes costs one check per interval, not one per request.
    ready_cache, ready_lock = {"at": None, "body": None, "status": 503}, threading.Lock()

    @app.get("/healthz", tags=["service"], summary="Liveness (no dependency is touched)")
    def healthz():
        return {"status": "ok", "version": API_VERSION}

    @app.get("/readyz", tags=["service"], summary="Readiness: the database answers and the session authority is reachable")
    def readyz():
        now = time.monotonic()
        with ready_lock:
            if ready_cache["at"] is not None and now - ready_cache["at"] < config.READY_CACHE_S:
                return _Json(ready_cache["body"], status_code=ready_cache["status"])
        checks = {}
        try:
            with reading() as cur:
                cur.execute("SELECT max(version) FROM twin_schema_migrations")
                checks["database"] = {"ok": True, "schema_version": cur.fetchone()[0]}
        except ApiError:
            checks["database"] = {"ok": False}
        ok, detail = authority.health()
        # production: reachable or not; the reason (a status code, an exception name) stays in the log
        if not ok and settings.production:
            logger.warning("twin.api.session_authority_not_ready state=%s", detail)
            detail = "unavailable"
        checks["session_authority"] = {"ok": ok, "state": detail}
        checks["reviewer_write_path"] = {"ok": review_engine is not None,
                                         "state": "configured" if review_engine is not None else "not configured"}
        checks["token_verification"] = {"ok": settings.auth_configured}
        ready = checks["database"]["ok"] and ok and settings.auth_configured
        body, status = {"status": "ready" if ready else "not_ready", "checks": checks}, 200 if ready else 503
        with ready_lock:
            ready_cache.update(at=now, body=body, status=status)
        return _Json(body, status_code=status)

    @app.get("/v1/me", tags=["session"], response_model=Me, responses=_ERRORS,
             summary="Who the session is and what it may do")
    def me(p: Principal = Depends(authenticate)):
        perms = ["assets:read"] + (["candidates:read", "proposals:read", "review-queue:read", "adjudications:write",
                                    "restricted:read"] if p.is_reviewer else []) + (
            ["contributions:write", "contributions:read-own"] if p.is_contributor else [])
        return {"subject": p.subject, "role": p.role, "is_reviewer": p.is_reviewer, "permissions": perms,
                "reviewer_roles": list(settings.reviewer_roles), "review_grant": p.review_grant}

    # ---- assets -----------------------------------------------------------------------------------------------------
    def _check_bbox(cur, bbox: str) -> list[float]:
        try:
            vals = [float(x) for x in bbox.split(",")]
        except ValueError:
            raise ApiError(422, "invalid_input", "bbox is west,south,east,north in EPSG:4326") from None
        if len(vals) != 4 or any(v != v or abs(v) == float("inf") for v in vals):
            raise ApiError(422, "invalid_input", "bbox is west,south,east,north in EPSG:4326")
        w, s, e, n = vals
        if not (-180 <= w < e <= 180 and -90 <= s < n <= 90):
            raise ApiError(422, "invalid_input", "bbox must satisfy -180 ≤ west < east ≤ 180 and -90 ≤ south < north ≤ 90")
        km2 = Q.bbox_km2(cur, vals)
        if km2 > settings.max_bbox_km2:
            raise ApiError(413, "query_too_large", f"bbox covers {km2:.2f} km²; the limit is {settings.max_bbox_km2:g} km²",
                           details={"area_km2": round(km2, 3), "max_km2": settings.max_bbox_km2})
        return vals

    def _bounds(limit: int) -> dict:
        return {"limit": limit, "max_features": settings.max_features, "max_bbox_km2": settings.max_bbox_km2,
                "max_point_radius_m": config.MAX_POINT_RADIUS_M, "crs": "EPSG:4326", "kinds": [Q.BUILDING]}

    @app.get("/v1/assets", tags=["assets"], response_model=FeaturePage, responses=_ERRORS,
             summary="Spatial lookup of building assets by bounding box or by point")
    def assets(p: Principal = Depends(authenticate),
               bbox: Optional[str] = Query(None, description="west,south,east,north (EPSG:4326)", max_length=120),
               lon: Optional[float] = Query(None, ge=-180, le=180), lat: Optional[float] = Query(None, ge=-90, le=90),
               radius_m: float = Query(25.0, gt=0, le=config.MAX_POINT_RADIUS_M),
               status: Literal["active", "retired", "demolished", "merged", "split", "any"] = "active",
               limit: Optional[int] = Query(None, ge=1), cursor: Optional[str] = Query(None, max_length=400)):
        if (bbox is None) == (lon is None and lat is None):
            raise ApiError(400, "invalid_request", "Give either bbox, or lon and lat")
        n = _limit(limit, cap=settings.max_features, default=min(500, settings.max_features))
        with reading() as cur:
            if bbox is not None:
                out = Q.assets_in_bbox(cur, _check_bbox(cur, bbox), status=_status(status), cursor=cursor, limit=n)
            else:
                if lon is None or lat is None:
                    raise ApiError(400, "invalid_request", "A point needs both lon and lat")
                out = Q.assets_near_point(cur, lon, lat, radius_m, status=_status(status), cursor=cursor, limit=n)
        return {**out, "bounds": _bounds(n)}

    @app.post("/v1/assets/search", tags=["assets"], response_model=FeaturePage, responses=_ERRORS,
              summary="Spatial lookup of building assets by a GeoJSON geometry")
    def assets_search(body: SpatialSearch, p: Principal = Depends(authenticate)):
        g = body.geometry
        if not isinstance(g, dict) or g.get("type") not in ("Point", "Polygon", "MultiPolygon") or "coordinates" not in g:
            raise ApiError(422, "invalid_input", "geometry is a GeoJSON Point, Polygon or MultiPolygon")
        if set(g) - {"type", "coordinates", "bbox"}:
            raise ApiError(422, "invalid_input", "geometry carries no CRS or foreign members: coordinates are EPSG:4326 lon/lat")
        text = json.dumps({"type": g["type"], "coordinates": g["coordinates"]})
        if len(text) > 200_000:
            raise ApiError(413, "query_too_large", "geometry is too large")
        n = _limit(body.limit, cap=settings.max_features, default=min(500, settings.max_features))
        with reading() as cur:
            try:
                cur.execute("SAVEPOINT g")
                facts = Q.geometry_facts(cur, text)
            except psycopg2.Error:
                cur.execute("ROLLBACK TO SAVEPOINT g")
                raise ApiError(422, "invalid_input", "geometry is not valid GeoJSON geometry") from None
            if facts["empty"] or not facts["valid"]:
                raise ApiError(422, "invalid_input", "geometry is empty or not valid (self-intersection, unclosed ring)")
            if facts["points"] > config.MAX_GEOMETRY_VERTICES:
                raise ApiError(413, "query_too_large", f"geometry has {facts['points']} vertices; the limit is "
                                                       f"{config.MAX_GEOMETRY_VERTICES}")
            if not (-180 <= facts["xmin"] <= facts["xmax"] <= 180 and -90 <= facts["ymin"] <= facts["ymax"] <= 90):
                raise ApiError(422, "invalid_input", "coordinates are lon/lat in EPSG:4326")
            if g["type"] == "Point":
                lon_, lat_ = g["coordinates"][0], g["coordinates"][1]
                out = Q.assets_near_point(cur, lon_, lat_, body.radius_m or 25.0, status=_status(body.status), cursor=body.cursor,
                                          limit=n)
            else:
                if body.radius_m is not None:
                    raise ApiError(422, "invalid_input", "radius_m applies to a Point")
                if facts["envelope_km2"] > settings.max_bbox_km2:
                    raise ApiError(413, "query_too_large",
                                   f"geometry extent covers {facts['envelope_km2']:.2f} km²; the limit is {settings.max_bbox_km2:g} km²")
                out = Q.assets_intersecting(cur, text, status=_status(body.status), cursor=body.cursor, limit=n)
        return {**out, "bounds": _bounds(n)}

    @app.get("/v1/assets/{wsp_id}", tags=["assets"], responses=_ERRORS,
             summary="An asset by permanent identity: status, validity, current geometry, where an ended identity leads")
    def asset(wsp_id: str, request: Request, p: Principal = Depends(authenticate),
                 x_access_reason: Optional[str] = Header(None, max_length=500)):
        if _restricted_id(wsp_id):
            a = Q.asset_record(_restricted_read(p, request, wsp_id, x_access_reason, "asset"))
            a.pop("asset_uid")
            succ = a.pop("successors")
        else:
            with reading() as cur:
                a = _asset_or_404(cur, wsp_id)
                uid = a.pop("asset_uid")
                succ = Q.successors(cur, uid)
        a["identity"] = {"wsp_id": a["wsp_id"], "status": a["status"], "created_at": a["created_at"], "issued_at": a["issued_at"],
                         "valid_from": a["valid_from"], "valid_to": a["valid_to"], "permanent": True,
                         "successors": succ,
                         "current": [a["wsp_id"]] if a["status"] == "active" else [s["wsp_id"] for s in succ if s["status"] == "active"]}
        # WP-C11 (2026-12-16, read-only, no migration): whether an ADMISSION RECORD exists for this identity, for every
        # reader — the Twin client confirms it before it draws a Commerce building marker. Only presence and time: the
        # evidence itself (candidates, policies) stays reviewers-only below.
        adm = a.get("admission")
        a["admission_record"] = {"present": isinstance(adm, dict),
                                 "admitted_at": adm.get("admitted_at") if isinstance(adm, dict) else None}
        # WP-C11 (2026-12-17, read-only, no migration): the server-side discovery verdict of THIS environment (TWIN_ENV)
        # — active + permanent + currently valid + exactly one current identity + admitted + origin on the explicit
        # allowlist (production: real data only; development: also development identities, flagged). See
        # twin/api/discovery_eligibility.py. Computed before the reviewers-only evidence is dropped; carries none of it.
        a["discovery_eligibility"] = discovery_rule.evaluate(a, succ, production=settings.production)
        if not p.is_reviewer:
            a.pop("admission", None)                # the admission evidence names candidates and policies: reviewers only
        a["links"] = {k: f"/v1/assets/{wsp_id}/{k}" for k in ("xrefs", "geometry-versions", "lineage", "hierarchy", "attributes")}
        return a

    @app.get("/v1/assets/{wsp_id}/xrefs", tags=["assets"], responses=_ERRORS,
             summary="Source references of an asset, open and closed, with their validity intervals")
    def asset_xrefs(wsp_id: str, request: Request, p: Principal = Depends(authenticate), limit: Optional[int] = Query(None, ge=1),
                    cursor: Optional[str] = Query(None, max_length=600),
                    x_access_reason: Optional[str] = Header(None, max_length=500)):
        if _restricted_id(wsp_id):
            rows = _restricted_read(p, request, wsp_id, x_access_reason, "xrefs")
            return {"wsp_id": wsp_id, **Q.xref_page(rows, cursor=cursor, limit=_limit(limit))}
        with reading() as cur:
            a = _asset_or_404(cur, wsp_id)
            # a reference that says where a LISTING is (weespas.property) is for identity reviewers only (PRIV-DEF-02)
            return {"wsp_id": wsp_id, **Q.xrefs(cur, a["asset_uid"], cursor=cursor, limit=_limit(limit), restricted=p.is_reviewer)}

    @app.get("/v1/assets/{wsp_id}/observations", tags=["assets"], responses=_ERRORS,
             summary="InSAR observations of the building records that currently refer to this building (M5.2 WS2): "
                     "values, units, times and provenance as stored; an observation is not an identity")
    def asset_observations(wsp_id: str, request: Request, p: Principal = Depends(authenticate),
                           limit: Optional[int] = Query(None, ge=1), x_access_reason: Optional[str] = Header(None, max_length=500)):
        note = ("observations reach a building only through an open insar.building_id reference of the same "
                "dataset generation; none is listed for a building no InSAR record refers to")
        if _restricted_id(wsp_id):
            rows, n = _restricted_read(p, request, wsp_id, x_access_reason, "observations"), _limit(limit)
            return {"wsp_id": wsp_id, "observations": rows[:n], "count": min(len(rows), n), "truncated": len(rows) > n, "note": note}
        with reading() as cur:
            a = _asset_or_404(cur, wsp_id)
            return {"wsp_id": wsp_id, **Q.insar_observations(cur, a["asset_uid"], limit=_limit(limit)),
                    "note": "observations reach a building only through an open insar.building_id reference of the same "
                            "dataset generation; none is listed for a building no InSAR record refers to"}

    @app.get("/v1/assets/{wsp_id}/geometry-versions", tags=["assets"], responses=_ERRORS,
             summary="Every geometry version of an asset (a refinement never overwrites one), with provenance")
    def asset_geometry_versions(wsp_id: str, request: Request, p: Principal = Depends(authenticate),
                                   x_access_reason: Optional[str] = Header(None, max_length=500)):
        if _restricted_id(wsp_id):
            rows = _restricted_read(p, request, wsp_id, x_access_reason, "geometry_versions")
            return {"wsp_id": wsp_id, "versions": Q.geometry_version_rows(rows)}
        with reading() as cur:
            a = _asset_or_404(cur, wsp_id)
            return {"wsp_id": wsp_id, "versions": Q.geometry_versions(cur, a["asset_uid"])}

    @app.get("/v1/assets/{wsp_id}/lineage", tags=["assets"], responses=_ERRORS,
             summary="Lifecycle and lineage events of an asset, oldest first")
    def asset_lineage(wsp_id: str, request: Request, p: Principal = Depends(authenticate),
                         x_access_reason: Optional[str] = Header(None, max_length=500)):
        if _restricted_id(wsp_id):
            got = _restricted_read(p, request, wsp_id, x_access_reason, "lineage")
            for e in got["events"]:
                e.pop("event_seq", None)
            a, events, succ = {"status": got["status"]}, Q.lineage_events(got["events"], restricted=True), got["successors"]
        else:
            with reading() as cur:
                a = _asset_or_404(cur, wsp_id)
                events = Q.lineage(cur, a["asset_uid"], restricted=p.is_reviewer)
                succ = Q.successors(cur, a["asset_uid"])
        if not p.is_reviewer:
            for e in events:                         # who decided is audit data: reviewers only
                e.pop("actor_subject", None)
                e.pop("actor", None)
        return {"wsp_id": wsp_id, "status": a["status"], "events": events, "successors": succ}

    @app.get("/v1/assets/{wsp_id}/attributes", tags=["assets"], responses=_ERRORS,
             summary="Current attribute values by the documented precedence, with provenance and conflicts made visible")
    def asset_attributes(wsp_id: str, request: Request, p: Principal = Depends(authenticate),
                            x_access_reason: Optional[str] = Header(None, max_length=500)):
        if _restricted_id(wsp_id):
            return {"wsp_id": wsp_id, "attributes": Q.attribute_rows(_restricted_read(p, request, wsp_id, x_access_reason, "attributes")),
                    "note": "an attribute that is absent was not observed; absence is never 'low' or 'safe'"}
        with reading() as cur:
            a = _asset_or_404(cur, wsp_id)
            return {"wsp_id": wsp_id, "attributes": Q.attributes(cur, a["asset_uid"]),
                    "note": "an attribute that is absent was not observed; absence is never 'low' or 'safe'"}

    @app.get("/v1/assets/{wsp_id}/hierarchy", tags=["hierarchy"], responses=_ERRORS,
             summary="Parents and children of an asset in the property hierarchy (restricted relations: reviewers, audited)")
    def asset_hierarchy(wsp_id: str, request: Request, p: Principal = Depends(authenticate),
                        valid_at: Optional[dt.date] = Query(None, description="relations that held on this date"),
                        known_at: Optional[dt.datetime] = Query(None, description="what the registry believed at this instant"),
                        include_restricted: bool = Query(False, description="dwellings — reviewers only, with X-Access-Reason"),
                        x_access_reason: Optional[str] = Header(None, max_length=500)):
        if include_restricted:
            if not p.is_reviewer:
                raise ApiError(403, "forbidden", "Restricted relations are limited to Weespas staff with a recorded reason",
                               audit={"reason": "not_identity_reviewer", "action": "hierarchy.read_restricted"})
            if not x_access_reason or len(x_access_reason.strip()) < 3:
                raise ApiError(400, "invalid_request", "Reading restricted relations needs a reason (X-Access-Reason)")
        kind = _wsp(wsp_id).split(":")[1]
        if include_restricted:
            # the relations, restricted ones included, through the audited read (twin 0018): the read credential
            # cannot see a restricted relation, and a reviewer reads one only with the audit row in the same transaction
            got = _restricted_read(p, request, wsp_id, x_access_reason, "hierarchy", valid_at=valid_at, known_at=known_at)
            parents, children = got["parents"], got["children"]
        else:
            if _restricted_id(wsp_id):
                raise ApiError(404, "not_found", "No asset has this identifier",
                               audit=None if p.is_reviewer else {"reason": "restricted_record_not_disclosed", "action": "hierarchy.read"})
            with reading() as cur:
                _asset_or_404(cur, wsp_id)
            with read_engine.connect() as conn:
                kw = {"valid_at": valid_at, "known_at": known_at}
                parents, children = H.parents(conn, wsp_id, **kw), H.children(conn, wsp_id, **kw)
                conn.rollback()
        return {"wsp_id": wsp_id, "kind": kind, "parents": parents, "children": children,
                # Whether a building HAS dwelling records is itself restricted (twin 0018: the database does not tell
                # the API's read credential either): every session gets the same answer for every building unless a
                # reviewer reads the restricted relations, with a reason, on record.
                "restricted_relations": "included" if include_restricted else "not_disclosed",
                "as_of": {"valid_at": valid_at, "known_at": known_at},
                "note": "relations state structure only: no ownership, title, tenure or occupant is recorded"}

    @app.get("/v1/xrefs/resolve", tags=["assets"], responses=_ERRORS,
             summary="The building asset(s) an external identifier refers to (source records today; native InSAR / "
                     "Weespas / Commerce identifiers once they are registered as sources)")
    def xref_resolve(p: Principal = Depends(authenticate), source_id: str = Query(..., max_length=120),
                     external_id: str = Query(..., min_length=1, max_length=300)):
        if not _SOURCE_ID.fullmatch(source_id):
            raise ApiError(422, "invalid_input", "source_id is a data-source identifier of the catalogue")
        with reading() as cur:
            return {"source_id": source_id, "external_id": external_id,
                    "assets": Q.resolve_xref(cur, source_id, external_id, restricted=p.is_reviewer),
                    "note": "an external identifier is a reference, never a permanent identity"}

    # ---- candidates, proposals, the review queue (reviewers) -------------------------------------------------------
    @app.get("/v1/candidates/{processing_run_id}/{candidate_id}", tags=["review"], responses=_ERRORS,
             summary="[reviewer] An M4 candidate with its member source records and the identity it resolves to, if any")
    def candidate(processing_run_id: str, candidate_id: str, p: Principal = Depends(reviewer)):
        if not K.PROCESSING_RUN_ID_RE.fullmatch(processing_run_id) or not K.CANDIDATE_ID_RE.fullmatch(candidate_id):
            raise ApiError(422, "invalid_input", "not a run / candidate identifier")
        with reading() as cur:
            c = Q.candidate(cur, processing_run_id, candidate_id)
        if c is None:
            raise ApiError(404, "not_found", "No such candidate")
        return c

    @app.get("/v1/match-proposals", tags=["review"], responses=_ERRORS,
             summary="[reviewer] Match proposals (non-authoritative), filterable; newest state derived")
    def match_proposals(p: Principal = Depends(reviewer),
                        state: Literal["open", "adjudicated", "superseded", "closed_asset_not_active", "closed_candidate_settled",
                                       "any"] = "open",
                        band: Optional[Literal["auto_match_band", "review_band", "distinct_band", "not_comparable"]] = None,
                        kind: Optional[Literal["candidate_asset", "asset_asset"]] = None,
                        county: Optional[str] = Query(None, max_length=60), review_required: Optional[bool] = None,
                        wsp_id: Optional[str] = Query(None, max_length=80), limit: Optional[int] = Query(None, ge=1),
                        cursor: Optional[str] = Query(None, max_length=200)):
        if wsp_id is not None:
            _wsp(wsp_id)
        with reading() as cur:
            return Q.proposals(cur, state=None if state == "any" else state, band=band, kind=kind, county=county,
                               review_required=review_required, wsp_id=wsp_id, cursor=cursor, limit=_limit(limit))

    @app.get("/v1/review-queue", tags=["review"], responses=_ERRORS,
             summary="[reviewer] Open proposals that need a decision, oldest first, with the queue's size")
    def review_queue(p: Principal = Depends(reviewer), county: Optional[str] = Query(None, max_length=60),
                     band: Optional[Literal["auto_match_band", "review_band", "not_comparable"]] = None,
                     limit: Optional[int] = Query(None, ge=1), cursor: Optional[str] = Query(None, max_length=200)):
        with reading() as cur:
            page = Q.proposals(cur, state="open", band=band, kind=None, county=county, review_required=True, wsp_id=None,
                               cursor=cursor, limit=_limit(limit))
            summary = Q.queue_summary(cur)
            # 2026-12-04 (Owner decision D-2): what operates is the configuration PROMOTED for the evidence this
            # database holds (migration 0015) — no longer a constant "automatic matching is disabled".
            cur.execute("SELECT EXISTS (SELECT 1 FROM m4_run WHERE evidence_class = 'real_data')")
            state = M.operating_state(cur, "production" if cur.fetchone()[0] else "test_fixture")
        return {**page, "summary": summary,
                "operating_mode": {k: state[k] for k in ("mode", "meaning", "policy_status", "scope", "config_sha256",
                                                         "config_version", "approval_ref")}}

    @app.get("/v1/review-queue/rate", tags=["review"], responses=_ERRORS,
             summary="[reviewer] The review-queue rate of a run, with numerator, denominator and breakdowns")
    def review_queue_rate(processing_run_id: str = Query(..., max_length=60), p: Principal = Depends(reviewer)):
        if not K.PROCESSING_RUN_ID_RE.fullmatch(processing_run_id):
            raise ApiError(422, "invalid_input", "not a run identifier")
        with read_engine.connect() as conn:
            out = M.review_queue_rate(conn, processing_run_id)
            conn.rollback()
        return out

    @app.get("/v1/match-proposals/{proposal_uid}", tags=["review"], responses=_ERRORS,
             summary="[reviewer] One proposal with all its evidence: both subjects, geometries, features, method, versions")
    def match_proposal(proposal_uid: str, p: Principal = Depends(reviewer)):
        _uuid(proposal_uid, "proposal_uid")
        with reading() as cur:
            out = Q.proposal(cur, proposal_uid)
        if out is None:
            raise ApiError(404, "not_found", "No such proposal")
        with read_engine.connect() as conn:
            out["decisions"] = J.history(conn, proposal_uid=proposal_uid)
            conn.rollback()
        return out

    @app.get("/v1/assets/{wsp_id}/adjudications", tags=["review"], responses=_ERRORS,
             summary="[reviewer] Every decision request about an asset with its outcome, including refused ones")
    def asset_adjudications(wsp_id: str, request: Request, p: Principal = Depends(reviewer),
                            x_access_reason: Optional[str] = Header(None, max_length=500)):
        if _restricted_id(wsp_id):
            return {"wsp_id": wsp_id, "decisions": _restricted_read(p, request, wsp_id, x_access_reason, "adjudications")}
        with reading() as cur:
            _asset_or_404(cur, wsp_id)
        with read_engine.connect() as conn:
            out = J.history(conn, wsp_id=wsp_id)
            conn.rollback()
        return {"wsp_id": wsp_id, "decisions": out}

    # ---- adjudication (reviewers; the only write) -------------------------------------------------------------------
    def _redact(d: dict) -> dict:
        """The token hash and session id of the deciding reviewer are audit data in the database, never echoed."""
        for holder in (d.get("authorization_evidence"), (d.get("evidence") or {}).get("authorization")):
            if isinstance(holder, dict):
                holder.pop("token_sha256", None)
                holder.pop("session_id", None)
        return d

    def _decision_view(request_uid: str, replay: bool) -> dict:
        with read_engine.connect() as conn:
            d = J.decision(conn, request_uid=request_uid)
            conn.rollback()
        return {"request_uid": request_uid, "status": d["status"], "outcome": d["outcome"], "merge_kind": d["merge_kind"],
                "refusal": d["refusal"], "replay": replay, "adjudication_uid": d["adjudication_uid"], "decided_at": d["decided_at"],
                "affected_wsp_ids": d["affected_wsp_ids"] or [], "after_state": d["after_state"],
                "links": {"decision": f"/v1/adjudications/{request_uid}", "proposal": f"/v1/match-proposals/{d['proposal_uid']}"}}

    @app.post("/v1/match-proposals/{proposal_uid}/adjudications", tags=["review"], response_model=DecisionResult,
              responses={**_ERRORS, 202: {"model": DecisionResult, "description": "Filed; the worker has not decided it yet"}},
              status_code=201,
              summary="[reviewer] File a decision about a proposal. Idempotent on Idempotency-Key; version-bound.")
    def adjudicate(proposal_uid: str, body: Decision, request: Request, p: Principal = Depends(reviewer),
                   idempotency_key: Optional[str] = Header(None, min_length=8, max_length=200)):
        _uuid(proposal_uid, "proposal_uid")
        if not idempotency_key or not re.fullmatch(r"[A-Za-z0-9._:\-]{8,200}", idempotency_key):
            raise ApiError(400, "invalid_request", "An Idempotency-Key header (8–200 characters: letters, digits, . _ : -) is required")
        eng = _require_review_engine()
        if not p.db_assertion:
            raise ApiError(503, "authorization_unavailable", "Authentication is temporarily unavailable",
                           headers={"Retry-After": "2"}, audit={"reason": "no_database_assertion", "proposal_uid": proposal_uid})
        if not app.state.decisions.allow(p.subject):
            raise ApiError(429, "rate_limited", "Too many decision requests; retry later", headers={"Retry-After": "60"},
                           audit={"reason": "decision_limit", "proposal_uid": proposal_uid})
        try:
            payload = J.validate(body.outcome, body.merge_kind, body.reason, body.payload)
        except (ValueError, TypeError) as exc:
            raise ApiError(422, "invalid_input", str(exc)) from None
        with reading() as cur:
            known = Q.proposal_fingerprint(cur, proposal_uid)
        if known is None:
            raise ApiError(404, "not_found", "No such proposal")
        if known[0] != body.evidence_fingerprint:
            raise ApiError(409, "stale_evidence", "The decision names other evidence than this proposal was computed from; "
                                                  "reload the proposal")
        # A split and a physical merge END identities; who may record one is an open Owner decision (OD-6 / OD-16).
        # Refused here before anything is filed — and again by the worker and by the database, whoever asks.
        gated = Q.gated_operation(body.outcome, body.merge_kind)
        if gated is not None:
            with reading() as cur:
                auth = Q.proposal_operation_authority(cur, proposal_uid, gated)
            if auth is not None and not auth["authorised"]:
                raise ApiError(403, "operation_not_authorised",
                               f"A {gated.replace('_', ' ')} of building identities is not authorised: who may record one and "
                               "whether a second person must confirm are open Owner decisions (OD-6, OD-16). Nothing was filed.",
                               audit={"reason": "destructive_operation_not_authorised", "proposal_uid": proposal_uid,
                                      "outcome": body.outcome, "merge_kind": body.merge_kind, "action": gated,
                                      "detail": f"scope={auth['scope']}"})
        try:
            filed = J.submit(eng, proposal_uid=proposal_uid, evidence_fingerprint=body.evidence_fingerprint, outcome=body.outcome,
                             merge_kind=body.merge_kind, reason=body.reason.strip(), payload=payload, reviewer_subject=p.subject,
                             reviewer_role=p.role, authorization_evidence=p.authorization_evidence(_rid(request)),
                             idempotency_key=stored_idempotency_key(p.subject, idempotency_key), db_assertion=p.db_assertion)
        except J.AdjudicationNotAuthorised:
            raise ApiError(403, "forbidden", "This account may not file identity decisions (it is not a designated reviewer)",
                           audit={"reason": "decision_refused_by_database", "proposal_uid": proposal_uid}) from None
        except IdempotencyConflict:
            raise ApiError(409, "idempotency_conflict", "This Idempotency-Key was already used for another decision") from None
        except J.AdjudicationRefused as exc:
            raise ApiError(409, "stale_evidence", str(exc)) from None
        logger.info("twin.api.adjudication_filed request_id=%s request_uid=%s subject=%s outcome=%s replay=%s", _rid(request),
                    filed["request_uid"], p.subject, body.outcome, filed["replay"])
        # who filed what about which proposal — the idempotency key and the reviewer's reason stay in the database
        audit.emit("review.decision_filed", proposal_uid=proposal_uid, request_uid=filed["request_uid"], outcome=body.outcome,
                   merge_kind=body.merge_kind, replay=filed["replay"], **_audit_fields(request))
        deadline = time.monotonic() + settings.decision_wait_s
        view = _decision_view(filed["request_uid"], filed["replay"])
        while view["status"] == "pending" and time.monotonic() < deadline:
            time.sleep(0.1)
            view = _decision_view(filed["request_uid"], filed["replay"])
        if view["status"] == "pending":
            return _Json(view, status_code=202, headers={"Location": view["links"]["decision"], "Retry-After": "1"})
        if view["status"] == "refused":
            raise ApiError(409, "decision_refused", view["refusal"], details={"decision": json.loads(json.dumps(view, default=_json_default))})
        return _Json(view, status_code=200 if filed["replay"] else 201, headers={"Location": view["links"]["decision"]})

    @app.get("/v1/adjudications/{request_uid}", tags=["review"], responses=_ERRORS,
             summary="[reviewer] A decision request with its outcome, the evidence it was bound to, and what it changed")
    def adjudication(request_uid: str, p: Principal = Depends(reviewer)):
        _uuid(request_uid, "request_uid")
        with read_engine.connect() as conn:
            d = J.decision(conn, request_uid=request_uid)
            conn.rollback()
        if d is None:
            raise ApiError(404, "not_found", "No such decision request")
        return _redact(d)

    # ---- M6: LoD1 building tiles and terrain (twin/api/tiles3d.py) --------------------------------------------------
    tiles3d.register(app, settings, responses=_ERRORS)

    # ---- M8: flood layers — coverage states and scenario metadata, never a hazard value (twin/api/flood.py) --------
    flood.register(app, settings, reading=reading, responses=_ERRORS)

    # ---- M9: landslide layers — coverage states and product metadata, never a susceptibility value (twin/api/landslide.py)
    landslide.register(app, settings, reading=reading, responses=_ERRORS)

    # ---- M10: critical infrastructure — coverage states, public (C0) assets, the audited read of sensitive (C4)
    # infrastructure under an Owner grant (twin/api/infrastructure.py; twin 0026)
    infrastructure.register(app, settings, reading=reading, review_engine=review_engine, rid=_rid,
                            audit_fields=_audit_fields, check_bbox=_check_bbox, responses=_ERRORS)

    # ---- M11 Core: geometric urban measurements — sunlight / shadow, separation, parcel-boundary distance, ward indicators,
    # the privacy evidence gate; every answer labelled geometric, never legal (twin/api/urban.py, twin/urban)
    urban.register(app, settings, reading=reading, check_bbox=_check_bbox, responses=_ERRORS)

    # ---- M12: building condition assertions and owner BIM (twin/api/condition.py; twin 0028). Owner-controlled records
    # are read and written only through the audited owner functions, on the review credential, under an ownership link
    condition.register(app, settings, env=env, reading=reading, review_engine=review_engine, rid=_rid,
                       audit_fields=_audit_fields, json_response=_Json, responses=_ERRORS)

    # ---- M7: CSV data contribution (twin/api/contributions.py) -----------------------------------------------------
    contributions.register(app, settings, engine=contribution_engine, reading=reading, rid=_rid, audit_fields=_audit_fields,
                           json_default=_json_default, json_response=_Json, responses=_ERRORS)
    return app


def _from_environment() -> FastAPI:
    return create_app()


class _Lazy:
    """`uvicorn PE.twin.api.app:app` — the application is built on first use, so importing this module (tests,
    OpenAPI tooling) needs no environment."""
    _app: Optional[FastAPI] = None

    async def __call__(self, scope, receive, send):
        if _Lazy._app is None:
            _Lazy._app = _from_environment()
        await _Lazy._app(scope, receive, send)


app = _Lazy()
