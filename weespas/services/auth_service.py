from datetime import datetime, timedelta, timezone
from typing import Optional
import json
import logging
import secrets

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from jose import JWTError, jwt
from passlib.context import CryptContext
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy import or_

from PE.weespas.core.config import settings
from PE.weespas.core.database import get_db
from PE.weespas.models.user import User, UserRole
from PE.weespas.schemas.auth import RegisterRequest, LoginRequest, OtpVerifyRequest
from PE.weespas.services import otp_service
from PE.weespas.services.otp_service import OtpRateLimited, OtpUnavailable, VerifyOutcome
from PE.weespas.services.sms_service import mask_phone
from PE.weespas.services.celery_helpers import safe_delay, redis_setnx_lock

logger = logging.getLogger(__name__)

# Machine-readable error codes carried in `detail.code` so the frontend can branch
# without string-matching human copy.
ERR_INVALID_CODE = "invalid_code"
ERR_RATE_LIMITED = "rate_limited"
ERR_UNAVAILABLE = "verification_unavailable"
ERR_REGISTRATION_UNAVAILABLE = "registration_unavailable"
ERR_REGISTRATION_EXPIRED = "registration_expired"
ERR_PHONE_VERIFICATION_REQUIRED = "phone_verification_required"
ERR_ACCOUNT_DEACTIVATED = "account_deactivated"
ERR_INVALID_CREDENTIALS = "invalid_credentials"
ERR_SESSION_REVOKED = "session_revoked"
ERR_REAUTH_REQUIRED = "reauthentication_required"

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
security = HTTPBearer()
# Optional bearer — never raises on missing or malformed Authorization header.
optional_security = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    return pwd_context.hash(password)


# Stored in place of a hash when an account must not be reachable by password (see
# verify_otp). Not a valid hash of anything, so no password can ever match it.
UNUSABLE_PASSWORD = "!"


def verify_password(plain: str, hashed: str) -> bool:
    """True iff `plain` matches `hashed`. Never raises: input the hasher rejects (NUL
    byte, oversized) or a stored value that is not a hash (UNUSABLE_PASSWORD) is simply
    "no match" — an exception here used to become a 500 for existing accounts only."""
    if not plain or not hashed or hashed == UNUSABLE_PASSWORD:
        return False
    try:
        return bool(pwd_context.verify(plain, hashed))
    except (ValueError, TypeError):
        return False


def create_access_token(user_id: str, role: str = "user", epoch: int = 0,
                        sid: Optional[str] = None) -> str:
    """Mint an access token. `epoch` is the account's users.auth_epoch at mint time
    (claim `ae`): the token is honoured only while that is still the account's epoch,
    so `revoke_all_tokens` can end it before `exp` (see _token_epoch_current). `sid` is the
    device session (models/auth_session.py) — revoking that one session ends this token
    without touching the account's other devices. Server-chosen, never client-supplied."""
    expire = datetime.now(timezone.utc) + timedelta(minutes=settings.access_token_expire_minutes)
    payload = {"sub": user_id, "role": role, "ae": int(epoch), "exp": expire}
    if sid:
        payload["sid"] = sid
    return jwt.encode(payload, settings.secret_key, algorithm=settings.algorithm)


def _token_epoch_current(payload: dict, user: User) -> bool:
    """True iff the token was minted under the account's CURRENT credential epoch. A
    token without the claim (minted before epochs existed) counts as epoch 0, so the
    release signs nobody out; any bump ends it. A malformed claim is never honoured."""
    claim = payload.get("ae", 0)
    if isinstance(claim, bool) or not isinstance(claim, int):
        return False
    return claim == int(user.auth_epoch or 0)


def revoke_all_tokens(db: Session, user: User) -> None:
    """Revoke every access token issued so far for `user` (and ONLY this user) by
    advancing their credential epoch. Atomic in SQL (`auth_epoch = auth_epoch + 1`), so
    concurrent revocations can't collapse into one. Part of the CALLER's transaction:
    it takes effect when — and only if — the caller's commit succeeds, so a failed
    change leaves the old epoch (and the account) exactly as it was. The outbox event that
    tells commerce / InSAR is added to the SAME transaction, carrying the new epoch read back
    under this transaction's row lock. Call `issue_access_token` after the commit to hand
    the current device a fresh token, and `publish_revocation` to deliver the event."""
    from PE.weespas.services import revocation_outbox
    db.query(User).filter(User.id == user.id).update(
        {User.auth_epoch: User.auth_epoch + 1}, synchronize_session=False)
    new_epoch = db.query(User.auth_epoch).filter(User.id == user.id).scalar()
    revocation_outbox.record_epoch_raised(db, user.id, int(new_epoch or 0))


def publish_revocation(user: User) -> str:
    """After a revoking commit: deliver this account's pending revocation events (its epoch,
    and the sessions it ended) to commerce / InSAR now. Returns "complete" when the store has
    acknowledged all of them, "pending" when the worker still has to (the revocation itself is
    already durable). Never raises for a store failure."""
    from sqlalchemy.orm import object_session
    from PE.weespas.models.revocation_outbox import RevocationEvent
    from PE.weespas.services import revocation_outbox
    db = object_session(user)
    if db is None:
        return revocation_outbox.PENDING
    ids = [i for (i,) in db.query(RevocationEvent.id).filter(
        RevocationEvent.user_id == user.id, RevocationEvent.published_at.is_(None)).all()]
    return revocation_outbox.publish_now(db, ids)


def issue_access_token(user: User, sid: Optional[str] = None) -> str:
    """A fresh access token for `user` under their current epoch (read after commit), for
    the SAME device session `sid` as the request that asked for it (an account-wide
    revocation keeps the calling device signed in)."""
    role_value = user.role.value if isinstance(user.role, UserRole) else user.role
    return create_access_token(user.id, role_value, user.auth_epoch or 0, sid)


# A telemetry-scoped token can do exactly ONE thing: append best-effort metering
# rows for its own ``sub`` via POST /insar-telemetry/event. It is handed to the
# stateless InSAR frontend on deep-link and replayed in the URL, so its blast
# radius is deliberately near-zero. The matching reject guards in
# get_current_user / get_current_user_optional ensure it can NEVER be replayed
# against a money (/reveal) or PII (/policy/me) endpoint.
INSAR_TELEMETRY_SCOPE = "insar_telemetry"


def create_insar_telemetry_token(user_id: str, role: str = "user", epoch: int = 0,
                                 sid: Optional[str] = None) -> str:
    # `ae`: the account's credential epoch — InSAR rejects the token once Weespas has
    # published a higher one (services/auth_epoch_store.py).
    expire = datetime.now(timezone.utc) + timedelta(minutes=settings.insar_telemetry_token_ttl_min)
    payload = {"sub": user_id, "role": role, "scope": INSAR_TELEMETRY_SCOPE,
               "ae": int(epoch), "exp": expire}
    if sid:
        payload["sid"] = sid   # the originating device session (services/session_service.py)
    # Sign RS256 with the private key once it's provisioned, so the InSAR read app can verify
    # with the PUBLIC key alone (and never mint). Until a key is configured, fall back to
    # HS256 so the rollout can land the dual-verify path before keys exist. _decode_token
    # accepts both, so in-flight HS256 tokens stay valid through the cutover.
    if settings.insar_jwt_rs256_enabled:
        return jwt.encode(payload, settings.insar_jwt_private_key, algorithm=settings.insar_jwt_algorithm)
    return jwt.encode(payload, settings.secret_key, algorithm=settings.algorithm)


# A commerce-scoped token authenticates a signed-in user against the separate commerce
# service (the trading layer's social marketplace, :8003). Commerce verifies it with the
# PUBLIC key only — it can check but never mint. The audience scope string is distinct
# from INSAR_TELEMETRY_SCOPE so neither token type can be replayed against the other
# service, and the reject guards in get_current_user / get_current_user_optional ensure a
# commerce token can NEVER authenticate a Weespas endpoint.
COMMERCE_TRADE_SCOPE = "commerce_trade"

# Scopes that belong to OTHER services and must never authenticate a Weespas endpoint.
# Centralized so adding a future service scope (e.g. mobility) updates both reject guards
# in get_current_user / get_current_user_optional at once.
_FOREIGN_SCOPES = frozenset({INSAR_TELEMETRY_SCOPE, COMMERCE_TRADE_SCOPE})


def create_commerce_token(
    user_id: str, role: str = "user", scopes: list[str] | None = None, name: str | None = None,
    epoch: int = 0, sid: str | None = None,
) -> str:
    expire = datetime.now(timezone.utc) + timedelta(minutes=settings.commerce_token_ttl_min)
    payload = {
        "sub": user_id,
        "role": role,
        "scope": COMMERCE_TRADE_SCOPE,
        "scopes": scopes or ["read:feed"],
        "ae": int(epoch),   # credential epoch — see services/auth_epoch_store.py
        "exp": expire,
    }
    if sid:
        payload["sid"] = sid   # the originating device session (services/session_service.py)
    # The caller's display name, carried as a claim so commerce can SNAPSHOT it onto comments/
    # inquiries at write time (commerce owns no identity and never queries the weespas DB). Optional
    # and self-asserted: it's a display convenience, never an authorization input.
    if name:
        payload["name"] = name
    # Reuse the existing RS256 keypair + rollout gate: signs RS256 once the private key is
    # provisioned, else HS256 dev fallback. So this minter ships INERT (HS256, commerce's
    # RS256-only verifier won't accept it) until keys land — exactly like the telemetry minter.
    if settings.insar_jwt_rs256_enabled:
        return jwt.encode(payload, settings.insar_jwt_private_key, algorithm=settings.insar_jwt_algorithm)
    return jwt.encode(payload, settings.secret_key, algorithm=settings.algorithm)


def _decode_token(token: str) -> dict:
    """Decode + verify a Weespas-issued JWT, accepting BOTH HS256 (access tokens and
    legacy telemetry tokens) and RS256 (new telemetry tokens) during the RS256 rollout.

    Why branch on the token's own header ``alg`` instead of passing
    ``algorithms=["HS256","RS256"]`` with one key: that combo enables the classic JWT
    algorithm-confusion attack — an attacker signs an HS256 token using the RSA *public*
    key (which is, well, public) as the HMAC secret, and a verifier that accepts both with
    the public key on hand would treat it as valid. By reading the unverified header,
    picking exactly one (key, alg) pair, and verifying with only that, HS256 is always
    checked against the private HMAC secret and RS256 only against the RSA public key —
    the public key is never usable as an HMAC secret. Raises JWTError on any failure
    (callers translate that to 401/None as they already did)."""
    header = jwt.get_unverified_header(token)
    alg = header.get("alg")
    if alg == "RS256":
        pub = settings.insar_jwt_public_key
        if not pub:
            # An RS256 token arrived but no public key is configured to check it — refuse
            # rather than fall through to the HMAC secret (which would never verify anyway).
            raise JWTError("RS256 token received but no public key configured")
        return jwt.decode(token, pub, algorithms=["RS256"])
    if alg == "HS256":
        return jwt.decode(token, settings.secret_key, algorithms=["HS256"])
    raise JWTError(f"unsupported token algorithm: {alg!r}")


def _build_auth_response(user: User, db: Session, *, client_ip: Optional[str] = None,
                         user_agent: Optional[str] = None) -> dict:
    """The response of a SUCCESSFUL sign-in: a new device session, and a token bound to it."""
    from PE.weespas.services import session_service
    role_value = user.role.value if isinstance(user.role, UserRole) else user.role
    roles_value = list(user.roles) if user.roles else ([role_value] if role_value else [])
    device = session_service.create_session(db, user.id, user_agent=user_agent, ip_address=client_ip)
    return {
        "token": create_access_token(user.id, role_value, user.auth_epoch or 0, device.id),
        "user": {
            "id": user.id,
            "name": user.name,
            "email": user.email,
            "phone": user.phone,
            "avatar": user.avatar,
            "role": role_value,
            "roles": roles_value,
            "agent_id": user.agent_id,
            "is_public_profile": user.is_public_profile,
            "phone_verified": user.phone_verified_at is not None,
            # Phase 6 — notification prefs (surfaced so clients can render
            # the toggles without an extra round-trip after login).
            "notify_inquiries_sms": getattr(user, "notify_inquiries_sms", True),
            "notify_inquiries_email": getattr(user, "notify_inquiries_email", False),
            "notify_digest_email": getattr(user, "notify_digest_email", False),
            "notify_push": getattr(user, "notify_push", False),
            # Phase 8 — search defaults
            "default_radius_km": getattr(user, "default_radius_km", 10),
            "preferred_listing_type": getattr(user, "preferred_listing_type", None),
            "language": getattr(user, "language", "en"),
            "created_at": user.created_at,
        },
    }


# ===================== ERROR HELPERS =====================

def _auth_error(status_code: int, code: str, message: str, *, headers: dict | None = None,
                **extra) -> HTTPException:
    """An HTTPException whose detail is {code, message, ...}. `message` is the
    user-facing copy; it must never contain a code, a token, or account data the
    caller has not already proven they own."""
    return HTTPException(
        status_code=status_code,
        detail={"code": code, "message": message, **extra},
        headers=headers,
    )


def _humanize_wait(seconds: int) -> str:
    seconds = max(int(seconds), 1)
    if seconds < 60:
        return f"{seconds} second{'s' if seconds != 1 else ''}"
    minutes = -(-seconds // 60)  # ceil
    return f"{minutes} minute{'s' if minutes != 1 else ''}"


_RATE_LIMIT_COPY = {
    "locked": "Too many incorrect codes. For your security, please wait {wait} before trying again.",
    "cooldown": "Please wait {wait} before requesting another code.",
    "send_limit": "You have requested too many codes. Please wait {wait} and try again.",
    "ip_limit": "Too many requests from your network. Please wait {wait} and try again.",
    "password": "Too many failed sign-in attempts. Please wait {wait} and try again.",
}


def _rate_limited(reason: str, retry_after: int) -> HTTPException:
    retry_after = max(int(retry_after), 1)
    return _auth_error(
        status.HTTP_429_TOO_MANY_REQUESTS,
        ERR_RATE_LIMITED,
        _RATE_LIMIT_COPY.get(reason, _RATE_LIMIT_COPY["send_limit"]).format(
            wait=_humanize_wait(retry_after)
        ),
        headers={"Retry-After": str(retry_after)},
        reason=reason,
        retry_after=retry_after,
    )


def _unavailable() -> HTTPException:
    # Redis (which holds code + attempt state) is unreachable. Refuse rather than
    # authenticate without brute-force protection.
    return _auth_error(
        status.HTTP_503_SERVICE_UNAVAILABLE,
        ERR_UNAVAILABLE,
        "Verification is temporarily unavailable. Please try again in a moment.",
    )


def _invalid_code(remaining_attempts: int | None = None) -> HTTPException:
    # One message for wrong, expired, already-used and never-issued codes — which of
    # those it was is not something an unauthenticated caller needs to learn.
    extra = {}
    if remaining_attempts is not None:
        extra["remaining_attempts"] = remaining_attempts
    return _auth_error(
        status.HTTP_401_UNAUTHORIZED,
        ERR_INVALID_CODE,
        "That code is incorrect or has expired. Check the code, or request a new one.",
        **extra,
    )


def _send(defer, destination: str, code: str) -> None:
    """Deliver now, or hand the delivery to `defer` (FastAPI BackgroundTasks.add_task) so
    it runs AFTER the response has gone out. Deferring keeps the SMS provider's latency
    out of the response time — otherwise "a code was really texted" is measurably slower
    than "nothing was sent", which tells a caller whether the number has an account."""
    if defer is not None:
        defer(otp_service.deliver_code, destination, code)
    else:
        otp_service.deliver_code(destination, code)


def _spend_ip_attempt(client_ip: Optional[str], *, fail_open: bool = False) -> None:
    """Charge one verification / password attempt to the caller's address."""
    try:
        otp_service.spend_ip_attempt(client_ip)
    except OtpRateLimited as exc:
        raise _rate_limited(exc.reason, exc.retry_after)
    except OtpUnavailable:
        if fail_open:
            logger.warning("auth: per-client attempt limit unavailable — allowing")
            return
        raise _unavailable()


def issue_and_deliver_code(purpose: str, subject: str, destination: str, *,
                           client_ip: Optional[str] = None, deliver: bool = True,
                           binding: str = "", defer=None) -> None:
    """Issue a one-time code under the shared limits and send it. Translates the
    otp_service exceptions into the API's 429 / 503. `deliver=False` runs the SAME
    limits and stores a code nobody will ever receive — used so that a request for
    an unknown or deactivated phone is indistinguishable from a real one."""
    try:
        code = otp_service.issue_code(purpose, subject, destination,
                                      client_ip=client_ip, binding=binding)
    except OtpRateLimited as exc:
        raise _rate_limited(exc.reason, exc.retry_after)
    except OtpUnavailable:
        logger.error("auth: one-time code storage unavailable — refusing (purpose=%s)", purpose)
        raise _unavailable()
    if deliver:
        _send(defer, destination, code)


def check_code(purpose: str, subject: str, code: str, *, binding: str = "") -> None:
    """Verify a one-time code or raise the API error (401 invalid / 429 locked / 503)."""
    try:
        result = otp_service.verify_code(purpose, subject, code, binding=binding)
    except OtpUnavailable:
        logger.error("auth: one-time code storage unavailable — refusing (purpose=%s)", purpose)
        raise _unavailable()
    if result.outcome is VerifyOutcome.LOCKED:
        raise _rate_limited("locked", result.retry_after)
    if result.outcome is not VerifyOutcome.OK:
        raise _invalid_code(result.remaining_attempts)


def _code_sent_response(message: str) -> dict:
    return {
        "otp_sent": True,
        "message": message,
        "expires_in": int(settings.otp_ttl_s),
        "resend_after": int(settings.otp_send_cooldown_s),
    }


# ===================== REGISTRATION =====================
#
# Sign-up is two steps, and NO account exists until the phone is proven:
#
#   1. POST /auth/register          → details are parked in Redis under a random
#                                     registration id; a code goes to the phone.
#                                     No user row, no token.
#   2. POST /auth/register/verify   → registration id + code. Only now is the user
#                                     row created (phone_verified_at stamped) and a
#                                     session issued.
#
# Why park instead of inserting an "unverified" row: an unverified row would let
# anyone SQUAT someone else's phone/email (blocking the real owner), and would let
# an attacker pre-register a victim's phone with the attacker's own password and
# wait for the victim to verify it. With parking, the account is created from the
# details of whoever presents BOTH the registration id and the code sent to the
# phone — nobody else's password ever lands on it.
#
# A phone or email that already belongs to ANY account — active or deactivated —
# cannot be registered again. In particular a deactivated account is never
# reactivated here (it used to be: re-registering its email or phone flipped it
# back to active with its roles, agent profile and history intact, which made
# admin deactivation meaningless and handed staff/admin rights to anyone who knew a
# deactivated member's contact details). Reactivation is an explicit admin action:
# PATCH /admin/users/{id}/status.

_REGISTRATION_NS = "registration"

_REGISTRATION_UNAVAILABLE_MSG = (
    "We couldn't create an account with these details. If you already have an "
    "account, sign in instead; otherwise contact support."
)


def _identity_taken(db: Session, email: str, phone: str) -> bool:
    return (
        db.query(User.id)
        .filter(or_(User.email == email, User.phone == phone))
        .first()
        is not None
    )


def start_registration(db: Session, data: RegisterRequest, *,
                       client_ip: Optional[str] = None, defer=None) -> dict:
    # Spend the per-IP budget BEFORE the existence check, so the 409 below cannot be
    # used as an unthrottled "is this phone/email registered?" oracle.
    try:
        otp_service.spend_ip_budget(client_ip)
    except OtpRateLimited as exc:
        raise _rate_limited(exc.reason, exc.retry_after)
    except OtpUnavailable:
        raise _unavailable()

    if _identity_taken(db, data.email, data.phone):
        # Deliberately one message for "email taken", "phone taken" and "belongs to
        # a deactivated account". No code is issued on this path, so THIS endpoint
        # cannot be used to text an existing account's phone or spend its send budget.
        raise _auth_error(status.HTTP_409_CONFLICT, ERR_REGISTRATION_UNAVAILABLE,
                          _REGISTRATION_UNAVAILABLE_MSG)

    # bcrypt BEFORE the per-phone limits are spent: if hashing fails nothing has been
    # charged to the phone. (The per-IP budget above already bounds how often one
    # client can make the server hash.) The code is bound to this registration id, so
    # it completes exactly the sign-up that asked for it.
    registration_id = secrets.token_urlsafe(32)
    password_hash = hash_password(data.password)
    try:
        code = otp_service.issue_code(otp_service.PURPOSE_REGISTER, data.phone, data.phone,
                                      binding=registration_id)
        otp_service.put_blob(
            _REGISTRATION_NS,
            registration_id,
            json.dumps({
                "name": data.name,
                "email": data.email,
                "phone": data.phone,
                "password_hash": password_hash,
            }),
            ttl_seconds=int(settings.registration_pending_ttl_s),
        )
    except OtpRateLimited as exc:
        raise _rate_limited(exc.reason, exc.retry_after)
    except OtpUnavailable:
        logger.error("auth: registration storage unavailable — refusing")
        raise _unavailable()

    _send(defer, data.phone, code)
    logger.info("auth.register.started phone=%s", mask_phone(data.phone))
    return {
        "verification_required": True,
        "registration_id": registration_id,
        "phone_hint": mask_phone(data.phone),
        "message": "We sent a 6-digit code to your phone. Enter it to finish creating your account.",
        "expires_in": int(settings.otp_ttl_s),
        "resend_after": int(settings.otp_send_cooldown_s),
    }


def _load_pending_registration(registration_id: str) -> dict:
    try:
        raw = otp_service.get_blob(_REGISTRATION_NS, registration_id)
    except OtpUnavailable:
        raise _unavailable()
    if not raw:
        raise _auth_error(
            status.HTTP_410_GONE,
            ERR_REGISTRATION_EXPIRED,
            "Your sign-up session has expired. Please start again.",
        )
    return json.loads(raw)


def resend_registration_code(db: Session, registration_id: str, *,
                             client_ip: Optional[str] = None, defer=None) -> dict:
    pending = _load_pending_registration(registration_id)
    if _identity_taken(db, pending["email"], pending["phone"]):
        # The phone/email was registered (by its owner, or a competing sign-up) after
        # this one was parked. Stop texting it and drop the parked details.
        otp_service.delete_blob(_REGISTRATION_NS, registration_id)
        raise _auth_error(status.HTTP_409_CONFLICT, ERR_REGISTRATION_UNAVAILABLE,
                          _REGISTRATION_UNAVAILABLE_MSG)
    issue_and_deliver_code(otp_service.PURPOSE_REGISTER, pending["phone"], pending["phone"],
                           client_ip=client_ip, binding=registration_id, defer=defer)
    return _code_sent_response("We sent a new 6-digit code to your phone.")


def complete_registration(db: Session, registration_id: str, otp: str, *,
                          client_ip: Optional[str] = None, user_agent: Optional[str] = None) -> dict:
    _spend_ip_attempt(client_ip)
    pending = _load_pending_registration(registration_id)
    check_code(otp_service.PURPOSE_REGISTER, pending["phone"], otp, binding=registration_id)

    # The code was valid and is now consumed. Create the account from the parked
    # details. Re-check uniqueness: someone may have completed a competing sign-up
    # for the same email in the meantime (the DB unique indexes are the backstop).
    if _identity_taken(db, pending["email"], pending["phone"]):
        otp_service.delete_blob(_REGISTRATION_NS, registration_id)
        raise _auth_error(status.HTTP_409_CONFLICT, ERR_REGISTRATION_UNAVAILABLE,
                          _REGISTRATION_UNAVAILABLE_MSG)

    user = User(
        name=pending["name"],
        email=pending["email"],
        phone=pending["phone"],
        hashed_password=pending["password_hash"],
        phone_verified_at=datetime.now(timezone.utc),
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        otp_service.delete_blob(_REGISTRATION_NS, registration_id)
        raise _auth_error(status.HTTP_409_CONFLICT, ERR_REGISTRATION_UNAVAILABLE,
                          _REGISTRATION_UNAVAILABLE_MSG)
    db.refresh(user)
    otp_service.delete_blob(_REGISTRATION_NS, registration_id)
    logger.info("auth.register.completed user_id=%s", user.id)
    return _build_auth_response(user, db, client_ip=client_ip, user_agent=user_agent)


# ===================== PHONE-CODE LOGIN =====================

_CODE_REQUESTED_MSG = "If that number has a Weespas account, we've sent it a 6-digit code."


def request_login_code(db: Session, phone: str, *, client_ip: Optional[str] = None,
                       defer=None) -> dict:
    """Send a login code to `phone` — or appear to.

    The response (and the limits applied) are IDENTICAL whether the number belongs
    to an active account, a deactivated one, or nobody: this endpoint is not an
    account-existence oracle and cannot be used to learn that an account was
    deactivated. Only an active account's phone actually receives an SMS."""
    user = db.query(User.id).filter(User.phone == phone, User.is_active == True).first()  # noqa: E712
    issue_and_deliver_code(otp_service.PURPOSE_LOGIN, phone, phone,
                           client_ip=client_ip, deliver=user is not None, defer=defer)
    return _code_sent_response(_CODE_REQUESTED_MSG)


def verify_otp(db: Session, data: OtpVerifyRequest, *, client_ip: Optional[str] = None,
               user_agent: Optional[str] = None) -> dict:
    _spend_ip_attempt(client_ip)
    check_code(otp_service.PURPOSE_LOGIN, data.phone, data.otp)

    user = db.query(User).filter(User.phone == data.phone, User.is_active == True).first()  # noqa: E712
    if not user:
        # Unreachable for a real attacker (no code is ever delivered for a phone with
        # no active account), but never turn "valid code, no account" into a
        # distinguishable answer.
        raise _invalid_code()

    # Receiving and returning the code IS proof of control of the number: this is the
    # one place (besides sign-up and a confirmed phone change) verification is stamped.
    password_cleared = False
    if user.phone_verified_at is None:
        # First verification of a "legacy" account — one created before sign-up
        # required proof of the phone. Nothing says the person who set its password
        # is the person who owns the phone: the old sign-up let anyone register any
        # number with a password of their choosing (and the seed scripts created
        # accounts with published passwords). The phone's owner is the account's owner
        # from here on, so the password survives ONLY if this same request also proves
        # it. Otherwise it is cleared — the account stays reachable by phone code, and
        # whoever set that password can no longer walk in with it.
        if not (data.password and verify_password(data.password, user.hashed_password)):
            user.hashed_password = UNUSABLE_PASSWORD
            password_cleared = True
        user.phone_verified_at = datetime.now(timezone.utc)
        logger.info("auth.phone.verified user_id=%s via=login_code password_cleared=%s",
                    user.id, password_cleared)
    db.commit()
    db.refresh(user)
    response = _build_auth_response(user, db, client_ip=client_ip, user_agent=user_agent)
    response["password_cleared"] = password_cleared
    return response


# ===================== PASSWORD LOGIN =====================

_dummy_hash: Optional[str] = None


def _burn_password_check(password: str) -> None:
    """Run a bcrypt verify against a throwaway hash so "no such account" costs the
    same time as "wrong password" (no timing oracle on account existence)."""
    global _dummy_hash
    if _dummy_hash is None:
        _dummy_hash = hash_password(secrets.token_urlsafe(16))
    verify_password(password, _dummy_hash)


def _password_attempt(identifier: str) -> None:
    """Count this password attempt against `identifier` and refuse once the window's budget
    is spent. Counted BEFORE the password is checked (and cleared on success), so the limit
    is one atomic increment — a burst of parallel guesses cannot all slip under a
    check-then-increment gap, and a refused attempt never reaches bcrypt."""
    if settings.login_max_failures <= 0:
        return
    try:
        count, ttl = otp_service.hit_fixed_window(
            "pw-fail", identifier, window_seconds=int(settings.login_failure_window_s))
    except OtpUnavailable:
        # Secondary control: bcrypt is the primary one. A Redis outage must not
        # take password sign-in down with it.
        logger.warning("auth: password throttle unavailable — allowing")
        return
    if count > settings.login_max_failures:
        raise _rate_limited("password", ttl)


def _password_success(identifier: str) -> None:
    try:
        otp_service.reset_fixed_window("pw-fail", identifier)
    except OtpUnavailable:
        pass


def _password_login(db: Session, *, identifier: str, lookup, password: str,
                    client_ip: Optional[str] = None, user_agent: Optional[str] = None) -> dict:
    invalid = _auth_error(status.HTTP_401_UNAUTHORIZED, ERR_INVALID_CREDENTIALS,
                          "Invalid sign-in details. Check them and try again.")
    _spend_ip_attempt(client_ip, fail_open=True)
    _password_attempt(identifier)

    user: Optional[User] = db.query(User).filter(lookup).first()
    if user is None:
        _burn_password_check(password)
        raise invalid
    if not verify_password(password, user.hashed_password):
        raise invalid

    # From here the caller has PROVEN the password, so telling them about their own
    # account's state discloses nothing to a stranger.
    if not user.is_active:
        raise _auth_error(
            status.HTTP_403_FORBIDDEN,
            ERR_ACCOUNT_DEACTIVATED,
            "This account has been deactivated. Please contact support.",
        )
    if user.phone_verified_at is None:
        # No session for an unverified account, password or not. The user completes a
        # phone-code sign-in (which verifies the number) and is in.
        raise _auth_error(
            status.HTTP_403_FORBIDDEN,
            ERR_PHONE_VERIFICATION_REQUIRED,
            "Please verify your phone number to continue. Sign in with your phone "
            "number and we'll text you a code.",
            phone_hint=mask_phone(user.phone),
        )

    _password_success(identifier)
    return _build_auth_response(user, db, client_ip=client_ip, user_agent=user_agent)


def login_user(db: Session, data: LoginRequest, *, client_ip: Optional[str] = None,
               defer=None, user_agent: Optional[str] = None) -> dict:
    if data.email and data.password:
        email = data.email.lower()
        return _password_login(db, identifier=f"email:{email}", lookup=(User.email == email),
                               password=data.password, client_ip=client_ip, user_agent=user_agent)
    if data.phone and data.password:
        return _password_login(db, identifier=f"phone:{data.phone}",
                               lookup=(User.phone == data.phone),
                               password=data.password, client_ip=client_ip, user_agent=user_agent)
    if data.phone:
        return request_login_code(db, data.phone, client_ip=client_ip, defer=defer)
    raise HTTPException(status_code=400, detail="Provide email+password, phone+password, or phone for OTP")


def resend_otp(db: Session, phone: str, *, client_ip: Optional[str] = None, defer=None) -> dict:
    """Send a fresh login code (the previous one stops working). Same limits and the
    same uniform answer as the first request."""
    return request_login_code(db, phone, client_ip=client_ip, defer=defer)


def current_sid(user: User) -> Optional[str]:
    """The device session (`sid`) of the token that authenticated this request, or None for
    a legacy session-less token. Set by get_current_user on the request's User instance."""
    return getattr(user, "_auth_sid", None)


def _revoked() -> HTTPException:
    return _auth_error(status.HTTP_401_UNAUTHORIZED, ERR_SESSION_REVOKED,
                       "Your session has ended. Please sign in again.")


def _session_usable(db: Session, payload: dict, user: User):
    """The token's device session if usable (or True for an admitted legacy token), else
    False. Account-wide (epoch) and per-device (sid) revocation are checked independently."""
    from PE.weespas.services import session_service
    if not _token_epoch_current(payload, user):
        return False
    return session_service.active_session(db, payload, user.id)


def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db),
) -> User:
    token = credentials.credentials
    try:
        payload = _decode_token(token)
        user_id: str = payload.get("sub")
        if user_id is None:
            raise HTTPException(status_code=401, detail="Invalid token")
        # A cross-service-scoped token (telemetry or commerce) must never authenticate a
        # normal request. The telemetry token may only reach POST /insar-telemetry/event;
        # the commerce token belongs to the :8003 service only. Reject both everywhere
        # else so a token leaked in a deep-link URL can't spend money or read PII.
        if payload.get("scope") in _FOREIGN_SCOPES:
            raise HTTPException(status_code=401, detail="Invalid token scope")
    except JWTError:
        raise HTTPException(status_code=401, detail="Invalid or expired token")

    user = db.query(User).filter(User.id == user_id, User.is_active == True).first()
    if not user:
        raise HTTPException(status_code=401, detail="User not found")
    # Revoked: the account's credential epoch moved on (phone or password changed, or
    # the user signed out other devices), or THIS device's session was signed out on its
    # own. A 401 like any dead session, so every client drops it and asks for a fresh
    # sign-in.
    device = _session_usable(db, payload, user)
    if device is False:
        raise _revoked()
    # An account whose phone was never verified cannot hold a session. No endpoint
    # issues a token to one any more; this check is what makes that true for tokens
    # minted BEFORE verification existed (and for any future mint path that forgets).
    # Enforced here, on the server, for every protected route — not in the frontend.
    if user.phone_verified_at is None:
        raise _auth_error(
            status.HTTP_401_UNAUTHORIZED,
            ERR_PHONE_VERIFICATION_REQUIRED,
            "Please verify your phone number to continue.",
        )

    # Throttled presence touch: write last_seen_at at most once per 60s per user.
    # When the offload flag is on, dispatch to Celery instead of committing
    # inline — removes one DB write from every authed request. The Redis
    # SETNX is the source of truth for the throttle; the prev-timestamp
    # check stays as a belt-and-suspenders for when Redis is missing.
    try:
        if settings.celery_last_seen_enabled:
            if redis_setnx_lock(f"touch:{user.id}", 60):
                from PE.weespas.services import auth_tasks  # local import
                safe_delay(auth_tasks.touch_last_seen, user.id)
        else:
            now = datetime.now(timezone.utc)
            prev = user.last_seen_at
            if prev is None or (now - prev) > timedelta(seconds=60):
                user.last_seen_at = now
                db.commit()
    except Exception as e:
        logger.warning("last_seen_at touch failed for %s: %s", user.id, e)
        try:
            db.rollback()
        except Exception:
            pass

    if device is not True:
        user._auth_sid = device.id
        _touch_device(db, device)
    return user


def _touch_device(db: Session, device) -> None:
    """`last_seen_at` for the device list, at most one write per minute per device."""
    try:
        now = datetime.now(timezone.utc)
        prev = device.last_seen_at
        if prev is not None and prev.tzinfo is None:
            prev = prev.replace(tzinfo=timezone.utc)
        if prev is None or (now - prev) > timedelta(seconds=60):
            device.last_seen_at = now
            db.commit()
    except Exception as e:
        logger.warning("auth session touch failed: %s", e)
        try:
            db.rollback()
        except Exception:
            pass


def get_current_user_optional(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(optional_security),
    db: Session = Depends(get_db),
) -> Optional[User]:
    """Best-effort authentication for endpoints that personalize when signed in
    but stay reachable to anonymous callers. Never raises on bad or missing
    tokens — returns ``None``. Cheap path: no last_seen_at write, no extra
    queries beyond the user lookup.
    """
    if credentials is None:
        return None
    try:
        payload = _decode_token(credentials.credentials)
    except JWTError:
        return None
    # Same reject as get_current_user: a cross-service-scoped token (telemetry or
    # commerce) is not an identity here (it would otherwise quietly personalize
    # money/feed endpoints).
    if payload.get("scope") in _FOREIGN_SCOPES:
        return None
    user_id = payload.get("sub")
    if not user_id:
        return None
    user = db.query(User).filter(User.id == user_id, User.is_active == True).first()
    # Same rules as get_current_user: an unverified account, or a revoked token, is not
    # an identity. It degrades to anonymous rather than quietly personalising the response.
    if user is not None and (user.phone_verified_at is None
                             or _session_usable(db, payload, user) is False):
        return None
    return user


def require_insar_telemetry_token(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db),
) -> str:
    """Dependency for every Weespas endpoint the InSAR SPA calls with its telemetry token
    (/insar/verify, /insar/shops/near, /insar/contact, /insar/contact/stream and the metering
    sink POST /insar-telemetry/event). Verifies a token minted by
    ``create_insar_telemetry_token`` and returns its ``sub`` (the user id).

    Signature, expiry and scope (the audience: only an insar_telemetry token, never an access
    or commerce token) are checked first; then the SAME account checks as get_current_user —
    active account, current credential epoch, and the token's device session not revoked —
    against the Weespas database, the authority. A revoked token must not pass the map's gate,
    reach contact / shops data, open a stream or create metering rows. Two primary-key reads;
    this used to be DB-free, which is exactly why a revoked token was still accepted here.
    """
    try:
        payload = _decode_token(credentials.credentials)
    except JWTError:
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    if payload.get("scope") != INSAR_TELEMETRY_SCOPE:
        raise HTTPException(status_code=401, detail="Token is not telemetry-scoped")
    # Post-cutover: optionally pin telemetry tokens to RS256. Access tokens (also HS256)
    # are unaffected — this guard is scoped to the telemetry path only, AFTER the scope
    # check above. Until the flag is set, legacy HS256 telemetry tokens still pass.
    if settings.insar_telemetry_require_rs256:
        alg = jwt.get_unverified_header(credentials.credentials).get("alg")
        if alg != "RS256":
            raise HTTPException(status_code=401, detail="Telemetry token must be RS256")
    user_id = payload.get("sub")
    if not user_id:
        raise HTTPException(status_code=401, detail="Invalid token")
    user = db.query(User).filter(User.id == user_id, User.is_active == True).first()  # noqa: E712
    if user is None or user.phone_verified_at is None:
        raise HTTPException(status_code=401, detail="Invalid token")
    if _session_usable(db, payload, user) is False:
        raise _revoked()
    return user_id


def telemetry_token_still_valid(token: str) -> bool:
    """Re-run require_insar_telemetry_token's checks for an ALREADY-OPEN stream (own DB
    session), so a revocation ends a live /insar/contact/stream too — not only new ones."""
    from PE.weespas.core.database import SessionLocal
    db = SessionLocal()
    try:
        require_insar_telemetry_token(
            HTTPAuthorizationCredentials(scheme="Bearer", credentials=token), db)
        return True
    except HTTPException:
        return False
    except Exception:
        logger.warning("telemetry re-validation failed — ending the stream", exc_info=True)
        return False   # fail closed: an open stream is never kept on an unknown answer
    finally:
        db.close()


# ===================== PERMISSION DEPENDENCIES =====================

def require_role(*allowed_roles):
    """Factory that returns a FastAPI dependency requiring any of the given roles.

    Accepts either UserRole members or their string values. Checks the user's
    `roles` list (multi-role) and falls back to `user.role` for users not yet
    backfilled.
    """
    allowed = frozenset(
        r.value if isinstance(r, UserRole) else r for r in allowed_roles
    )

    def dependency(current_user: User = Depends(get_current_user)) -> User:
        user_roles = set(current_user.roles or [])
        if not user_roles and current_user.role:
            user_roles = {current_user.role.value}
        if user_roles.isdisjoint(allowed):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient permissions"
            )
        return current_user
    return dependency


require_agent = require_role(UserRole.AGENT, UserRole.STAFF, UserRole.ADMIN)
require_staff = require_role(UserRole.STAFF, UserRole.ADMIN)
require_admin = require_role(UserRole.ADMIN)
# P4a: who may record a structural flag (the second-sensor input). A professional
# (engineer) or an authority records the judgement; staff/admin may on their behalf.
require_certifier = require_role(
    UserRole.PROFESSIONAL, UserRole.AUTHORITY, UserRole.STAFF, UserRole.ADMIN
)


def verify_property_ownership(user: User, property_obj) -> None:
    """Raise 403 if the user is not the owning agent. Admins bypass."""
    if user.has_role(UserRole.ADMIN):
        return
    if not user.agent_id or property_obj.agent_id != user.agent_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only modify your own properties"
        )
