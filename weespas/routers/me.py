"""User-self endpoints under /me/*.

Houses everything the authenticated user can do *to their own account*
(avatar upload, saved searches, hidden listings, active sessions,
notification prefs, deletion request, etc.) — the partial-update
PATCH /auth/me lives in routers.auth because it belongs to the auth
schema/router pair. Anything that needs its own resource shape
(multipart, list endpoints, sub-collections) belongs here.

Performance posture:
- Every list endpoint here is a single indexed query — no JOINs that
  fan out beyond the page size, no N+1 risk.
- Writes that affect cacheable derived state (feed, agent directory)
  delegate to the existing invalidate_user_feed Celery chain so the
  request stays sub-50ms even when downstream caches need warming.
- No new Redis keys: per-user lists are small enough that an indexed
  scan beats the round-trip cost of a cache hop.
"""
from __future__ import annotations

import logging
import os
import shutil
import uuid
from pathlib import Path
from typing import List, Optional

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Body, Depends, File, HTTPException, Request, UploadFile, status
from pydantic import BaseModel, Field, validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from PE.weespas.core.config import settings
from PE.weespas.schemas.auth import UserResponse

from PE.weespas.core.database import get_db
from PE.weespas.models.analytics import PropertyDismissal, UserSession
from PE.weespas.models.property import Address, Agent, Property, PropertyImage
from PE.weespas.core import media_storage
from PE.weespas.models.user import User
from PE.weespas.services import otp_service, session_service
from PE.weespas.services.auth_service import (
    get_current_user, issue_and_deliver_code, check_code, _rate_limited,
    UNUSABLE_PASSWORD, ERR_REAUTH_REQUIRED, _auth_error, _password_attempt, _password_success,
    commit_account_revocation, current_sid, fence_current_session, issue_access_token,
    revocation_failed,
    revoke_all_tokens, verify_password,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/me", tags=["Me"])


# ─────────────────────────────────────────────────────────────────────
# Avatar storage (mirrors routers.media layout so /uploads/avatars/*
# is served by the existing StaticFiles mount in main.py)
# ─────────────────────────────────────────────────────────────────────
UPLOAD_DIR = media_storage.upload_root()             # absolute; resolved in core/media_storage.py
AVATAR_DIR = UPLOAD_DIR / "avatars"
AVATAR_DIR.mkdir(parents=True, exist_ok=True)

ALLOWED_AVATAR_TYPES = {"image/jpeg", "image/png", "image/webp", "image/avif"}
MAX_AVATAR_SIZE = 5 * 1024 * 1024  # 5 MB — avatars are smaller than property images


class AvatarUploadResponse(BaseModel):
    url: str
    thumbnail_url: str  # same as url for now; WebP transcode runs async and overwrites in place


@router.post(
    "/avatar",
    response_model=AvatarUploadResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Upload (or replace) the authenticated user's avatar",
)
def upload_avatar(
    file: UploadFile = File(..., description="Avatar image (JPEG, PNG, WebP, AVIF, ≤ 5 MB)"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if file.content_type not in ALLOWED_AVATAR_TYPES:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported type '{file.content_type}'. Allowed: JPEG, PNG, WebP, AVIF.",
        )

    # Stream into memory once — avatars are <5MB so the in-memory cost is
    # bounded and avoids a second read for size validation.
    content = file.file.read()
    if len(content) > MAX_AVATAR_SIZE:
        raise HTTPException(status_code=400, detail="Avatar exceeds 5 MB limit.")

    ext = (file.filename or "avatar.jpg").rsplit(".", 1)[-1].lower()
    if ext not in ("jpg", "jpeg", "png", "webp", "avif"):
        ext = "jpg"
    filename = f"{current_user.id}-{uuid.uuid4().hex[:8]}.{ext}"
    filepath = AVATAR_DIR / filename
    with open(filepath, "wb") as f:
        f.write(content)

    # Best-effort cleanup of ALL prior avatar files for this user — never
    # block on it. We sweep by prefix (`{user_id}-*`) rather than just the
    # URL currently on the row because the WebP worker (services/
    # image_processing.py) intentionally leaves the original-extension
    # source file on disk to keep cached client URLs serveable (see the
    # docstring there for the rationale). Without this prefix sweep, one
    # stale source would accumulate per upload. With it, disk usage is
    # bounded to a single file per user immediately after each upload,
    # and grows to two during the brief window the WebP worker is
    # running (source + webp), which is exactly the trade-off that
    # keeps the avatar from going 404 in the client.
    #
    # Using Path.glob (single readdir + fnmatch) — for a directory with
    # tens of thousands of avatars this is O(n) on the dir scan, but
    # we only scan once per upload and the filesystem caches the inode
    # block. No globbing on a hot read path.
    new_filename = filepath.name
    try:
        for stale in AVATAR_DIR.glob(f"{current_user.id}-*"):
            if stale.name == new_filename:
                continue
            # Defence-in-depth: never delete anything that isn't inside
            # AVATAR_DIR (defends against symlink shenanigans even though
            # the glob source is trusted).
            try:
                if stale.resolve().is_relative_to(AVATAR_DIR.resolve()):
                    stale.unlink(missing_ok=True)
            except Exception:
                continue
    except Exception as exc:
        logger.warning("avatar.sweep_failed user=%s err=%s", current_user.id, exc)

    url = f"/uploads/avatars/{filename}"
    current_user.avatar = url

    # Sync the denormalized Agent row in the SAME transaction. Agents are
    # listed from `agents.agent_profile_picture` (routers/agents.py), which
    # is otherwise only populated at promote-time (routers/admin.py:57) and
    # never touched after. Without this, an Agent's directory card stays on
    # the old image forever. Bulk UPDATE() avoids loading the Agent row —
    # one indexed UPDATE on the PK, piggybacking on the commit below.
    #
    # No Redis/HTTP cache sits in front of /agents/public (verified), and
    # the analytics:agent_rank:* keys carry rank scores, not avatar URLs —
    # so no cache bust is needed here. Frontend invalidates its React
    # Query keys (publicAgents, staffDirectory, unifiedSearch) after the
    # upload returns; that's the only client-side cache that needs nudging.
    if current_user.agent_id:
        db.query(Agent).filter(Agent.id == current_user.agent_id).update(
            {"agent_profile_picture": url}, synchronize_session=False
        )

    db.commit()

    # WebP transcode — offloaded to the `media` Celery queue (same queue
    # property images use). Keeps POST /me/avatar sub-50ms server-time
    # even on Nairobi/Kampala/Kigali links where every blocking ms in a
    # hot endpoint compounds with TLS RTT.
    #
    # The endpoint returns the original-extension URL; the worker rewrites
    # `users.avatar` (and the linked `agents.agent_profile_picture`) to the
    # WebP variant within ~100ms. The original source file stays on disk
    # (see services/image_processing.py docstring) so the URL the client
    # already cached keeps serving — no 404 window where the avatar
    # appears blank between upload-success and the next /auth/me refetch.
    # The client picks up the WebP URL when React Query refetches
    # `['auth','me']` (after EditProfilePanel's post-upload invalidation,
    # or on the next 5-min staleTime / window-focus boundary). Both URLs
    # serve the same image until the next upload sweeps the prior files.
    try:
        from PE.weespas.services.image_processing import process_avatar_image  # type: ignore

        process_avatar_image.delay(str(filepath), current_user.id)
    except Exception as exc:
        # Worker/broker unreachable is non-fatal — the original file is
        # already serving. Log so ops can spot a stuck Celery worker.
        logger.warning("avatar.transcode_enqueue_failed user=%s err=%s", current_user.id, exc)

    logger.info("user.avatar.uploaded user_id=%s bytes=%d", current_user.id, len(content))
    return AvatarUploadResponse(url=url, thumbnail_url=url)


# ─────────────────────────────────────────────────────────────────────
# Agent bio — PATCH /me/bio
# ─────────────────────────────────────────────────────────────────────
# Bio lives on agents.bio (Text, nullable). Co-located with the avatar
# endpoint above because both write to the agents row when the
# authenticated user is linked to an Agent. PATCH /auth/me deliberately
# does NOT carry this field — its schema (UserUpdateRequest) targets the
# users table; threading a cross-table write through it would couple two
# tables to one schema. One indexed UPDATE per save; no Agent row load.
class BioUpdateRequest(BaseModel):
    # Empty string is valid and means "clear my bio".
    bio: str = Field(..., max_length=500)


class BioUpdateResponse(BaseModel):
    bio: str


@router.patch(
    "/bio",
    response_model=BioUpdateResponse,
    summary="Update the authenticated agent's public bio",
)
def update_bio(
    body: BioUpdateRequest = Body(...),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not current_user.agent_id:
        raise HTTPException(status_code=403, detail="Only agents can set a bio.")
    cleaned = body.bio.strip()
    # NULL for empty so existing `WHERE bio IS NOT NULL` filters and the
    # frontend's `{agent.bio && ...}` guards work without the empty-string
    # edge case. Single PK-indexed UPDATE — no row load.
    db.query(Agent).filter(Agent.id == current_user.agent_id).update(
        {"bio": cleaned or None}, synchronize_session=False
    )
    db.commit()
    # No cache to bust: /agents/public is not Redis-cached, and the
    # analytics:agent_rank:* keys index by id/score, not bio content.
    # Frontend invalidates ['publicAgents'] + ['agentProfile'] after the
    # mutation lands so visitors see the new copy on next subscription.
    logger.info("user.agent.bio.updated user_id=%s len=%d", current_user.id, len(cleaned))
    return BioUpdateResponse(bio=cleaned)


# ─────────────────────────────────────────────────────────────────────
# Phase 4 — Hidden listings management
# ─────────────────────────────────────────────────────────────────────
class HiddenListingItem(BaseModel):
    property_id: str
    title: Optional[str] = None
    price: Optional[float] = None
    city: Optional[str] = None
    main_image_url: Optional[str] = None
    listing_type: Optional[str] = None
    dismissed_at: Optional[str] = None


@router.get(
    "/dismissals",
    response_model=List[HiddenListingItem],
    summary="List the user's hidden (dismissed) properties with display info",
)
def list_hidden_listings(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    # Single JOIN query — pulls dismissal + property + main image URL in
    # one round-trip. No N+1: the LEFT JOIN on PropertyImage uses the
    # is_main=True predicate and the (property_id, is_main) index.
    # Single round-trip: dismissal row + property row + address.city + main
    # image URL. The `is_main=True` filter on the LEFT JOIN means the row
    # never duplicates; an INNER JOIN on properties guarantees the dismissed
    # property still exists (cascade-deleted rows naturally drop out).
    rows = (
        db.query(
            PropertyDismissal.property_id,
            PropertyDismissal.created_at,
            Property.title,
            Property.price,
            Property.listing_type,
            Address.city,
            PropertyImage.url,
        )
        .join(Property, Property.id == PropertyDismissal.property_id)
        .outerjoin(Address, Address.property_id == Property.id)
        .outerjoin(
            PropertyImage,
            (PropertyImage.property_id == Property.id) & (PropertyImage.is_main == True),  # noqa: E712
        )
        .filter(PropertyDismissal.user_id == user.id)
        .order_by(PropertyDismissal.created_at.desc())
        .limit(100)
        .all()
    )
    return [
        HiddenListingItem(
            property_id=r[0],
            dismissed_at=r[1].isoformat() if r[1] else None,
            title=r[2],
            price=float(r[3]) if r[3] is not None else None,
            listing_type=(r[4].value if hasattr(r[4], "value") else (str(r[4]) if r[4] is not None else None)),
            city=r[5],
            main_image_url=r[6],
        )
        for r in rows
    ]


@router.delete(
    "/dismissals",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Unhide ALL of the user's dismissed listings",
)
def unhide_all(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    deleted = (
        db.query(PropertyDismissal).filter(PropertyDismissal.user_id == user.id).delete()
    )
    db.commit()
    if deleted:
        # Reuse the same chain the per-property delete uses so the feed
        # gets prewarmed exactly once instead of N times.
        try:
            from PE.weespas.routers.dismissals import _enqueue_feed_invalidation
            _enqueue_feed_invalidation(user.id)
        except Exception as exc:
            logger.warning("unhide_all.invalidate_failed user=%s err=%s", user.id, exc)
    return None


# ─────────────────────────────────────────────────────────────────────
# Phase 5 — Active sessions
# ─────────────────────────────────────────────────────────────────────
class ActiveSessionItem(BaseModel):
    id: str
    user_agent: Optional[str] = None
    ip_address: Optional[str] = None
    geo_city: Optional[str] = None
    geo_county: Optional[str] = None
    last_seen_at: Optional[str] = None
    created_at: Optional[str] = None
    is_current: bool = False
    # Always "active": a signed-out session is refused everywhere at once and leaves the list.
    # (The previous release also listed "revoking" sessions; there is no such state any more.)
    state: str = "active"


@router.get(
    "/sessions",
    response_model=List[ActiveSessionItem],
    summary="List the user's signed-in devices (most-recent first)",
)
def list_sessions(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Every device session of this account that is still signed in (models/auth_session.py),
    as of this read of the database. `is_current` marks the one this request's token belongs to."""
    this_device = current_sid(user)
    return [ActiveSessionItem(
        id=s.id,
        user_agent=s.user_agent,
        ip_address=s.ip_address,
        last_seen_at=s.last_seen_at.isoformat() if s.last_seen_at else None,
        created_at=s.created_at.isoformat() if s.created_at else None,
        is_current=(s.id == this_device),
    ) for s in session_service.list_active(db, user.id)[:20]]


class FreshTokenResponse(BaseModel):
    """A fresh access token for the calling device after an account-wide revocation, which is
    in force on every service from its commit. `propagation` is always "complete" — kept for
    clients of the previous release, which also knew "pending"."""
    ok: bool = True
    token: str
    propagation: str = "complete"


class SessionRevocationResponse(BaseModel):
    """Where a device sign-out stands, as of the database commit / read that answers it.

      status       "revoked" — committed: Weespas, commerce and InSAR all refuse the session on
                               their next decision, with nothing left to deliver
                   "active"  — (GET only) the session is signed in
      propagation  "complete" for a revoked session — kept for clients of the previous release
                   (there is no "pending" any more); null for an active one
    """
    status: str
    propagation: Optional[str] = None
    message: str


def _revocation_response(status_value: str) -> SessionRevocationResponse:
    if status_value == "revoked":
        return SessionRevocationResponse(status="revoked", propagation="complete",
                                         message="Signed out on every service.")
    return SessionRevocationResponse(status="active", propagation=None,
                                     message="This device is signed in.")


@router.delete(
    "/sessions/{session_id}",
    response_model=SessionRevocationResponse,
    responses={
        404: {"description": "Not one of the caller's sessions"},
        503: {"description": "Not known to be revoked: revocation_not_recorded (nothing changed) "
                             "or revocation_outcome_unknown (retry — it is safe)"},
    },
    summary="Sign out ONE device — its tokens (and the commerce / InSAR tokens minted from them) stop working",
)
def revoke_session(
    session_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Revokes exactly that device session of the CALLER's account; the account epoch is not
    touched, so every other device stays signed in (services/session_service.revoke):

      200 {"status":"revoked"}   — committed: refused by Weespas, commerce and InSAR from the
                                   commit on (they all decide from the database: nothing is
                                   propagated, nothing is pending)
      404                        — not one of the caller's sessions (someone else's or
                                   nonexistent: same answer)
      503 revocation_not_recorded     — the database says it is NOT revoked: nothing changed
      503 revocation_outcome_unknown  — the commit's outcome could not be established

    Idempotent: repeating it (e.g. after a lost response or a 503) never revokes twice and
    reports the current state. The caller may revoke its own session (this device is then
    signed out)."""
    result = session_service.revoke(db, user.id, session_id)
    if not result.found:
        raise HTTPException(status_code=404, detail="Session not found")
    if result.outcome != session_service.REVOKED:
        raise revocation_failed(result.outcome)
    return _revocation_response("revoked")


@router.get(
    "/sessions/{session_id}/revocation",
    response_model=SessionRevocationResponse,
    summary="Is this device signed out (on every service)?",
)
def session_revocation_status(
    session_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """200 revoked / active as of this read — the same state every service decides from; 404 for
    a session that is not the caller's. Read-only."""
    status_ = session_service.revocation_status(db, user.id, session_id)
    if status_ is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return _revocation_response(status_["status"])


@router.delete(
    "/sessions",
    response_model=FreshTokenResponse,
    responses={503: {"description": "Not known to be in force (see DELETE /me/sessions/{id})"}},
    summary="Sign out every other device — revokes all earlier tokens, returns a fresh one",
)
def revoke_all_other_sessions(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    this_device = current_sid(user)
    # Serialize against a revocation committing meanwhile: a device that was itself signed out
    # (or whose account epoch moved) while this request ran must not sign the others out.
    fence_current_session(db, user)
    # Analytics rows of other cookies: hidden from nothing any more, kept as before.
    cookie_sid = getattr(request.state, "session_id", None)
    q = db.query(UserSession).filter(UserSession.user_id == user.id)
    if cookie_sid:
        q = q.filter(UserSession.id != cookie_sid)
    q.delete(synchronize_session=False)
    # Account-wide: the epoch bump ends EVERY earlier token (this device's too, which gets a
    # fresh one for the same session below); the other device sessions are marked ended. All in
    # one transaction: in force everywhere from its commit, or not at all.
    epoch_before = int(user.auth_epoch or 0)
    ended = session_service.end_other_sessions(db, user.id, this_device)
    revoke_all_tokens(db, user)
    outcome, epoch = commit_account_revocation(db, user, epoch_before)
    if outcome != session_service.REVOKED:
        raise revocation_failed(outcome)
    logger.info("user.sessions.revoked_all user_id=%s ended_sessions=%s", user.id, len(ended))
    return FreshTokenResponse(token=issue_access_token(user, this_device, epoch))


# ─────────────────────────────────────────────────────────────────────
# Phase 7 — Self deletion request
# ─────────────────────────────────────────────────────────────────────
class SelfDeletionRequestBody(BaseModel):
    reason: str


class SelfDeletionRequestResponse(BaseModel):
    id: str
    status: str
    created_at: str


@router.post(
    "/deletion-request",
    response_model=SelfDeletionRequestResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Request deletion of the authenticated user's own account",
)
def request_self_deletion(
    body: SelfDeletionRequestBody,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    reason = (body.reason or "").strip()
    if len(reason) < 10:
        raise HTTPException(status_code=400, detail="Reason must be at least 10 characters")
    if len(reason) > 1000:
        raise HTTPException(status_code=400, detail="Reason must be ≤ 1000 characters")

    from PE.weespas.models.deletion_request import DeletionRequest

    # Prevent spam: refuse if there's already a pending request from this user
    # targeting themselves. Quick indexed lookup on (target_user_id, status).
    existing = (
        db.query(DeletionRequest)
        .filter(
            DeletionRequest.target_user_id == user.id,
            DeletionRequest.status == "pending",
        )
        .first()
    )
    if existing:
        return SelfDeletionRequestResponse(
            id=existing.id,
            status=existing.status,
            created_at=existing.created_at.isoformat() if existing.created_at else "",
        )

    row = DeletionRequest(
        id=str(uuid.uuid4()),
        target_user_id=user.id,
        target_user_name_snapshot=user.name,
        requested_by_id=user.id,
        reason=reason,
        status="pending",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    logger.info("user.self_deletion.requested user_id=%s req_id=%s", user.id, row.id)
    return SelfDeletionRequestResponse(
        id=row.id,
        status=row.status,
        created_at=row.created_at.isoformat() if row.created_at else "",
    )


# ─────────────────────────────────────────────────────────────────────
# Phase 9 — phone / email change with OTP confirmation
#
# Storage strategy:
# - pending_phone / pending_email / pending_contact_kind / _expires_at live on
#   the user row (avoids a JOIN on confirm — confirm must be fast).
# - The confirmation CODE is not on the row. It is issued and checked by
#   services/otp_service exactly like a login code: CSPRNG, keyed hash in
#   Redis, single-use, wrong guesses capped per user across codes, sends
#   capped per destination phone and per client. It is never logged.
# - The code is BOUND to the value being confirmed (the new phone / new
#   email). There is one in-flight change at a time and starting another
#   overwrites it, so without the binding a code texted for number A could
#   be replayed to confirm number B that the user never proved they own.
# - Starts are also capped per account (5 per window), which slows — it does
#   not eliminate — a signed-in user probing the "already registered" 409
#   below for other people's phones/emails.
# ─────────────────────────────────────────────────────────────────────
OTP_TTL = timedelta(seconds=int(settings.otp_ttl_s))
_CHANGE_STARTS_PER_WINDOW = 5


def _otp_subject(user: User) -> str:
    return f"user:{user.id}"


def _throttle_change_start(user: User) -> None:
    """At most _CHANGE_STARTS_PER_WINDOW start-change calls per account per send
    window. Fails closed with the rest of the code machinery (503 via issue)."""
    try:
        count, ttl = otp_service.hit_fixed_window(
            "contact-change-start", str(user.id),
            window_seconds=int(settings.otp_send_window_s),
        )
    except otp_service.OtpUnavailable:
        raise HTTPException(
            status_code=503,
            detail={"code": "verification_unavailable",
                    "message": "Verification is temporarily unavailable. Please try again in a moment."},
        )
    if count > _CHANGE_STARTS_PER_WINDOW:
        raise _rate_limited("send_limit", ttl)


class StartPhoneChangeRequest(BaseModel):
    new_phone: str = Field(..., max_length=20)
    # Step-up: a bearer token alone must not be able to move the account's phone (the
    # phone IS the login factor — moving it hands the account over for good). Required
    # when the account has a password; an account without one proves the CURRENT phone
    # with a code instead (see start_phone_change).
    current_password: Optional[str] = Field(None, max_length=128)

    @validator("new_phone")
    def _clean(cls, v):
        # Reuse the canonical normalizer so phone-change uniqueness and the
        # login lookup agree on the same value. Without this, a user could
        # change their phone to "+254..." while their login row stays as
        # "0...", and the next login would 404.
        from PE.weespas.schemas.auth import normalize_phone
        return normalize_phone(v)


class StartEmailChangeRequest(BaseModel):
    new_email: str = Field(..., max_length=255)

    @validator("new_email")
    def _vemail(cls, v):
        # Mirrors RegisterRequest.validate_email — keeps the contract uniform
        # across signup and change flows without pulling in email-validator
        # (which isn't on the existing requirements pin and shouldn't be
        # added casually — it ships ~150KB of TLD tables).
        import re
        pattern = r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$"
        if not re.match(pattern, v):
            raise ValueError("Invalid email format")
        return v.lower()


class ConfirmOtpRequest(BaseModel):
    otp: str = Field(..., min_length=6, max_length=6)


class ConfirmPhoneRequest(ConfirmOtpRequest):
    # The code texted to the CURRENT phone — required only when start_phone_change
    # said so (`current_phone_code_sent`), i.e. for an account with no password.
    current_otp: Optional[str] = Field(None, min_length=6, max_length=6)


class StartChangeResponse(BaseModel):
    ok: bool = True
    expires_in: int = int(OTP_TTL.total_seconds())


class StartPhoneChangeResponse(StartChangeResponse):
    current_phone_code_sent: bool = False


class UserWithTokenResponse(UserResponse):
    # A phone change revokes every token issued before it, this device's included; the
    # device that completed the change gets this fresh one in the same response.
    token: str
    propagation: str = "complete"   # see FreshTokenResponse


def _has_usable_password(user: User) -> bool:
    return bool(user.hashed_password) and user.hashed_password != UNUSABLE_PASSWORD


def _require_current_password(user: User, password: Optional[str]) -> None:
    """Step-up for a sensitive change: the account password, attempt-limited per
    account (the same fixed-window limiter as password sign-in, its own key). 403, not
    401 — the caller's session is fine; a 401 would make the web app sign them out."""
    key = f"stepup:{user.id}"
    _password_attempt(key)          # counted first; 429 once the budget is spent
    if not password or not verify_password(password, user.hashed_password):
        raise _auth_error(status.HTTP_403_FORBIDDEN, ERR_REAUTH_REQUIRED,
                          "Enter your current password to change your phone number.")
    _password_success(key)


# Purpose of the code that proves the CURRENT phone during a phone change (accounts
# without a password). Distinct from PURPOSE_PHONE_CHANGE, so the two codes of one
# change can never stand in for each other.
_PURPOSE_PHONE_CHANGE_CURRENT = "phone_change_current"


@router.post(
    "/phone/start-change",
    response_model=StartPhoneChangeResponse,
    summary="Start changing the user's phone — re-authenticate, then OTP to the NEW number",
)
def start_phone_change(
    request: Request,
    body: StartPhoneChangeRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    new_phone = body.new_phone
    if new_phone == user.phone:
        raise HTTPException(status_code=400, detail="Phone number is unchanged")

    _throttle_change_start(user)
    # Re-authenticate BEFORE anything else (and before the "number taken" answer below):
    # a stolen access token must not be enough to move the login factor.
    has_password = _has_usable_password(user)
    if has_password:
        _require_current_password(user, body.current_password)

    # Uniqueness check against EVERY account, active or not — `users.phone` is
    # unique at the DB level, and a deactivated account's number must not be
    # claimable this way either. Refusing here keeps the confirm path simple.
    taken = (
        db.query(User.id)
        .filter(User.phone == new_phone, User.id != user.id)
        .first()
    )
    if taken:
        raise HTTPException(status_code=409, detail="Phone number already registered to another account")

    # Limits + code first: if this raises (429 / 503) nothing about the pending
    # change is touched. The code goes to the NEW number and is bound to it.
    if not has_password:
        # No password to re-authenticate with: prove the CURRENT phone instead (the
        # same proof the email change uses). Bound to the new number, so it can only
        # confirm THIS change. Issued FIRST: if its limits refuse (429 / 503), nothing
        # has been texted to the new number and nothing is pending.
        issue_and_deliver_code(
            _PURPOSE_PHONE_CHANGE_CURRENT, _otp_subject(user), user.phone,
            client_ip=otp_service.client_ip(request), binding=new_phone,
        )
    issue_and_deliver_code(
        otp_service.PURPOSE_PHONE_CHANGE, _otp_subject(user), new_phone,
        client_ip=otp_service.client_ip(request), binding=new_phone,
    )
    user.pending_phone = new_phone
    user.pending_email = None  # mutually exclusive — only one in-flight
    user.pending_contact_kind = "phone"
    user.pending_contact_otp_hash = None
    user.pending_contact_expires_at = datetime.now(timezone.utc) + OTP_TTL
    db.commit()

    logger.info("user.phone_change.started user_id=%s", user.id)
    return StartPhoneChangeResponse(current_phone_code_sent=not has_password)


@router.post(
    "/phone/confirm",
    response_model=UserWithTokenResponse,
    summary="Confirm a phone change — revokes every earlier session, returns a fresh token",
)
def confirm_phone_change(
    body: ConfirmPhoneRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """On success the account's credential epoch advances in the SAME transaction as the
    phone update: every access token issued before this moment — on every device,
    including one an attacker copied — stops working at once. The caller gets a fresh
    token for this device in the response. If the change fails (wrong / expired code,
    number taken), nothing is revoked and nothing changes."""
    needs_current_phone = not _has_usable_password(user)
    this_device = current_sid(user)
    epoch = _confirm_pending(user, db, kind="phone", otp=body.otp, current_otp=body.current_otp,
                             require_current_otp=needs_current_phone)
    # The earlier tokens — InSAR / commerce ones included — are refused everywhere from the
    # commit inside _confirm_pending; `propagation` is always "complete" (previous-release field).
    return {**UserResponse.model_validate(user).model_dump(),
            "token": issue_access_token(user, this_device, epoch), "propagation": "complete"}


@router.post(
    "/email/start-change",
    response_model=StartChangeResponse,
    summary="Start changing the user's email — sends OTP via SMS to the current phone",
)
def start_email_change(
    request: Request,
    body: StartEmailChangeRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    new_email = str(body.new_email).lower()
    if new_email == (user.email or "").lower():
        raise HTTPException(status_code=400, detail="Email is unchanged")

    _throttle_change_start(user)

    taken = (
        db.query(User.id)
        .filter(User.email == new_email, User.id != user.id)
        .first()
    )
    if taken:
        raise HTTPException(status_code=409, detail="Email already in use")

    # Email channel isn't wired yet — until SMTP lands the confirmation code goes
    # to the account's (verified) phone. So this proves the request comes from the
    # account holder; it does NOT prove ownership of the new address, and nothing
    # treats a Weespas email as verified. The code is bound to the new email.
    issue_and_deliver_code(
        otp_service.PURPOSE_EMAIL_CHANGE, _otp_subject(user), user.phone,
        client_ip=otp_service.client_ip(request), binding=new_email,
    )
    user.pending_email = new_email
    user.pending_phone = None  # mutually exclusive
    user.pending_contact_kind = "email"
    user.pending_contact_otp_hash = None
    user.pending_contact_expires_at = datetime.now(timezone.utc) + OTP_TTL
    db.commit()

    logger.info("user.email_change.started user_id=%s", user.id)
    return StartChangeResponse()


@router.post(
    "/email/confirm",
    response_model=UserResponse,
    summary="Confirm an email change with the OTP",
)
def confirm_email_change(
    body: ConfirmOtpRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    _confirm_pending(user, db, kind="email", otp=body.otp)
    return user


def _as_utc(dt: datetime) -> datetime:
    # SQLite hands timezone-aware columns back naive; Postgres keeps them aware.
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _confirm_pending(user: User, db: Session, *, kind: str, otp: str,
                     current_otp: Optional[str] = None, require_current_otp: bool = False) -> int:
    """Shared confirm path — verifies the code(s), promotes pending → active, clears
    pending state. The code check is atomic, single-use and attempt-limited
    (otp_service); a wrong guess counts against the account whatever happens next.
    A phone change also revokes every earlier token, atomically with the update; it returns
    only once that commit is known to have happened (503 otherwise). Returns the epoch."""
    purpose = (otp_service.PURPOSE_PHONE_CHANGE if kind == "phone"
               else otp_service.PURPOSE_EMAIL_CHANGE)
    target = user.pending_phone if kind == "phone" else user.pending_email
    if user.pending_contact_kind != kind or not target or not user.pending_contact_expires_at:
        raise HTTPException(status_code=400, detail=f"No pending {kind} change")
    if _as_utc(user.pending_contact_expires_at) < datetime.now(timezone.utc):
        # Clear stale pending state so retries don't keep failing on the
        # same expired code.
        _clear_pending(user)
        otp_service.discard_code(purpose, _otp_subject(user))
        db.commit()
        raise HTTPException(status_code=410, detail="Code has expired — please start over")

    # Raises 429 (too many wrong codes) or 503 as-is. A wrong/expired/used code is a 400
    # HERE, not the 401 the login endpoints use: this caller IS authenticated, and a 401
    # tells every client "your session is dead" — the web app reacts by signing the user out,
    # which is what a mistyped code in the profile screen used to do.
    checks = [(purpose, otp)]
    if require_current_otp:
        if not current_otp:
            raise _auth_error(status.HTTP_400_BAD_REQUEST, ERR_REAUTH_REQUIRED,
                              "Enter the code we sent to your current phone number.")
        checks.insert(0, (_PURPOSE_PHONE_CHANGE_CURRENT, current_otp))
    for check_purpose, check_otp in checks:
        try:
            check_code(check_purpose, _otp_subject(user), check_otp, binding=target)
        except HTTPException as exc:
            if exc.status_code == status.HTTP_401_UNAUTHORIZED:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=exc.detail)
            raise

    # The change must not commit after a revocation of this session (see fence_current_session).
    fence_current_session(db, user)
    epoch_before = int(user.auth_epoch or 0)
    if kind == "phone":
        user.phone = target
        # The code was texted to the new number, so it is proven.
        user.phone_verified_at = datetime.now(timezone.utc)
        # The login factor moved: end every token issued before now. Same transaction
        # as the update — if the commit below fails, neither happens. The other device
        # sessions are marked ended with it; this device keeps its session.
        revoke_all_tokens(db, user)
        ended = session_service.end_other_sessions(db, user.id, current_sid(user))
    else:
        user.email = target
        ended = []

    _clear_pending(user)
    try:
        if kind == "phone":
            outcome, epoch = commit_account_revocation(db, user, epoch_before)
            if outcome != session_service.REVOKED:
                raise revocation_failed(outcome)
        else:
            db.commit()
            db.refresh(user)
            epoch = int(user.auth_epoch or 0)
    except IntegrityError:
        # Someone else took this phone/email between start and confirm.
        db.rollback()
        raise HTTPException(status_code=409, detail=f"That {kind} is no longer available")
    logger.info("user.%s_change.confirmed user_id=%s", kind, user.id)
    return epoch


def _clear_pending(user: User) -> None:
    user.pending_phone = None
    user.pending_email = None
    user.pending_contact_otp_hash = None
    user.pending_contact_expires_at = None
    user.pending_contact_kind = None
