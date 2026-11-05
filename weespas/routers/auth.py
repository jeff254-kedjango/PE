from fastapi import APIRouter, BackgroundTasks, Body, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from PE.weespas.core.database import get_db
import logging

from pydantic import BaseModel, Field

from PE.weespas.schemas.auth import (
    RegisterRequest, LoginRequest, OtpVerifyRequest, ResendOtpRequest, AuthResponse,
    UserResponse, UserUpdateRequest, CodeSentResponse, RegistrationPendingResponse,
    RegistrationVerifyRequest, RegistrationResendRequest,
)
from PE.weespas.services import otp_service, session_service
from PE.weespas.services.auth_service import (
    start_registration,
    complete_registration,
    resend_registration_code,
    login_user,
    verify_otp,
    resend_otp,
    get_current_user,
    hash_password,
    current_sid,
    issue_access_token,
    commit_account_revocation,
    fence_current_session,
    revocation_failed,
    revoke_all_tokens,
    verify_password,
)
from PE.weespas.models.user import User
from PE.weespas.models.analytics import UserSession

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["Authentication"])


@router.post(
    "/register",
    response_model=RegistrationPendingResponse,
    status_code=202,
    summary="Start sign-up: park the details and text a verification code",
)
def register(request: Request, background: BackgroundTasks,
             data: RegisterRequest = Body(...), db: Session = Depends(get_db)):
    """Step 1 of 2. Creates NO account and returns NO token — the account is created
    by /auth/register/verify once the phone number has been proven."""
    return start_registration(db, data, client_ip=otp_service.client_ip(request),
                              defer=background.add_task)


@router.post(
    "/register/verify",
    response_model=AuthResponse,
    status_code=201,
    summary="Finish sign-up: verify the code, create the account, sign in",
)
def register_verify(request: Request, data: RegistrationVerifyRequest = Body(...),
                    db: Session = Depends(get_db)):
    return complete_registration(db, data.registration_id, data.otp,
                                 client_ip=otp_service.client_ip(request),
                                 user_agent=request.headers.get("user-agent"))


@router.post(
    "/register/resend",
    response_model=CodeSentResponse,
    summary="Resend the sign-up verification code (rate-limited)",
)
def register_resend(request: Request, background: BackgroundTasks,
                    data: RegistrationResendRequest = Body(...), db: Session = Depends(get_db)):
    return resend_registration_code(db, data.registration_id,
                                    client_ip=otp_service.client_ip(request),
                                    defer=background.add_task)


@router.post(
    "/login",
    summary="Login with email/password, phone/password, or request a phone code",
)
def login(request: Request, background: BackgroundTasks,
          data: LoginRequest = Body(...), db: Session = Depends(get_db)):
    # The code SMS (if any) is sent after the response, so a real number and an unknown
    # one answer in the same time.
    return login_user(db, data, client_ip=otp_service.client_ip(request),
                      defer=background.add_task, user_agent=request.headers.get("user-agent"))


@router.post(
    "/verify-otp",
    response_model=AuthResponse,
    summary="Verify the code sent to a phone and sign in",
)
def otp_verify(request: Request, data: OtpVerifyRequest = Body(...), db: Session = Depends(get_db)):
    return verify_otp(db, data, client_ip=otp_service.client_ip(request),
                      user_agent=request.headers.get("user-agent"))


@router.post(
    "/resend-otp",
    response_model=CodeSentResponse,
    summary="Resend the login code (rate-limited per phone and per client)",
)
def resend(request: Request, background: BackgroundTasks,
           data: ResendOtpRequest = Body(...), db: Session = Depends(get_db)):
    return resend_otp(db, data.phone, client_ip=otp_service.client_ip(request),
                      defer=background.add_task)


@router.get(
    "/me",
    response_model=UserResponse,
    summary="Get current authenticated user",
)
def me(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    # Bio lives on agents.bio, not users.*. For agents we fetch just the
    # one column with a PK-indexed scalar query — sub-ms, single round-trip,
    # only paid for users who actually have an agent_id (small fraction of
    # the user base). Non-agents skip the query entirely. Attached to the
    # ORM instance so Pydantic's from_attributes serializer picks it up
    # via the new `bio` field on UserResponse.
    bio_value: str | None = None
    if current_user.agent_id:
        from PE.weespas.models.property import Agent  # local import — avoids module-load JOIN
        bio_value = (
            db.query(Agent.bio)
            .filter(Agent.id == current_user.agent_id)
            .scalar()
        )
    current_user.bio = bio_value  # type: ignore[attr-defined]
    return current_user


@router.patch(
    "/me",
    response_model=UserResponse,
    summary="Partial update of the authenticated user's profile",
)
def update_me(
    data: UserUpdateRequest = Body(...),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    payload = data.dict(exclude_unset=True)
    if not payload:
        return current_user

    for field, value in payload.items():
        setattr(current_user, field, value)

    db.commit()
    db.refresh(current_user)

    # Mirror the bio onto the response so this PATCH and GET /me return the
    # same shape. Same single-column scalar query used in `me()` above —
    # only runs for agents.
    bio_value: str | None = None
    if current_user.agent_id:
        from PE.weespas.models.property import Agent  # local import
        bio_value = (
            db.query(Agent.bio)
            .filter(Agent.id == current_user.agent_id)
            .scalar()
        )
    current_user.bio = bio_value  # type: ignore[attr-defined]

    # Note on cache invalidation: the agent_rank / agent-directory caches use
    # global per-window keys (analytics:agent_rank:{since}) with a 1h TTL, so
    # we don't bust on every name change — that would thrash the cache for
    # every user on the platform. Stale display names self-heal within an
    # hour, which is acceptable for a non-correctness-critical surface.

    logger.info(
        "user.profile.updated user_id=%s fields=%s",
        current_user.id,
        sorted(payload.keys()),
    )
    return current_user


# ────────────────────────────────────────────────────────────────────
# Phase 7 — change password
# ────────────────────────────────────────────────────────────────────
class ChangePasswordRequest(BaseModel):
    old_password: str = Field(..., min_length=1, max_length=128)
    new_password: str = Field(..., min_length=6, max_length=128)


@router.post(
    "/change-password",
    summary="Change the authenticated user's password and revoke other sessions",
)
def change_password(
    request: Request,
    body: ChangePasswordRequest = Body(...),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not verify_password(body.old_password, current_user.hashed_password):
        raise HTTPException(status_code=401, detail="Current password is incorrect")
    if body.old_password == body.new_password:
        raise HTTPException(status_code=400, detail="New password must differ from the old one")

    # Serialize against a revocation of THIS session (or of the account) that commits while
    # this request runs: a session signed out meanwhile must not change the password.
    fence_current_session(db, current_user)
    current_user.hashed_password = hash_password(body.new_password)

    # Revoke every other session — the assumption is that a password change
    # is either intentional (user wants other devices signed out) or
    # defensive (account is compromised). Keep the current session row so
    # the user isn't kicked out of the request that just mutated state.
    cookie_sid = getattr(request.state, "session_id", None)   # analytics row, not a device session
    q = db.query(UserSession).filter(UserSession.user_id == current_user.id)
    if cookie_sid:
        q = q.filter(UserSession.id != cookie_sid)
    q.delete(synchronize_session=False)
    # ...and end every token issued before now (the session rows are only the device
    # list — the tokens are what grant access). This device gets a fresh token below.
    epoch_before = int(current_user.auth_epoch or 0)
    revoke_all_tokens(db, current_user)
    this_device = current_sid(current_user)
    ended = session_service.end_other_sessions(db, current_user.id, this_device)

    # From this commit every service refuses the earlier tokens (services/session_authority).
    # Reported as done only when the commit is known to have happened.
    outcome, epoch = commit_account_revocation(db, current_user, epoch_before)
    if outcome != session_service.REVOKED:
        raise revocation_failed(outcome)
    logger.info("user.password.changed user_id=%s ended_sessions=%s", current_user.id, len(ended))
    # `propagation` is always "complete" (kept for clients of the previous release): the
    # revocation is enforced everywhere at its commit — there is nothing left to deliver.
    return {"ok": True, "token": issue_access_token(current_user, this_device, epoch),
            "propagation": "complete"}
