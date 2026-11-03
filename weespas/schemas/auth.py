from pydantic import BaseModel, Field, validator
from datetime import datetime
from typing import Optional, List
import re

ALLOWED_ROLES = {"user", "agent", "staff", "admin"}


# ─── Phone normalization ─────────────────────────────────────────────
# Every phone that crosses the API boundary is collapsed to canonical
# E.164-ish form: "+254XXXXXXXXX". One canonical value in the DB means
# the unique index and every lookup agree on what "the same phone" is.
# Without this, "0712345678" / "+254712345678" / "254712345678" become
# three different rows for the same human — register says "already
# registered" while login says "no account found." See bug-fix turn.
#
# Pure-string ops (no regex compile per call after the module-level
# bind), branch-light: handles the four formats Kenyan users actually
# type. Returns the raw value unchanged when it can't recognize the
# shape so callers can surface a clean "Invalid phone" error instead of
# silently storing garbage.
_PHONE_STRIP_RE = re.compile(r"[\s\-()]")


def normalize_phone(raw: str) -> str:
    """Canonicalize a Kenyan phone to '+254XXXXXXXXX'. Raise ValueError
    on shapes we can't recognize so the validator surfaces a 422 instead
    of writing an unindexable value."""
    if not raw:
        raise ValueError("Phone number is required")
    cleaned = _PHONE_STRIP_RE.sub("", raw)
    if cleaned.startswith("+"):
        cleaned = cleaned[1:]
    # Local 0-prefixed (10 digits, e.g. "0712345678") → swap leading 0 for "254".
    if cleaned.startswith("0") and len(cleaned) == 10 and cleaned.isdigit():
        return "+254" + cleaned[1:]
    # Already country-coded (12 digits, "254..."): straight prefix with +.
    if cleaned.startswith("254") and len(cleaned) == 12 and cleaned.isdigit():
        return "+" + cleaned
    # 9-digit subscriber number (e.g. "712345678") — also a common paste.
    if len(cleaned) == 9 and cleaned.isdigit():
        return "+254" + cleaned
    raise ValueError("Invalid phone number format")


def _clean_password(v):
    """Reject what the hasher cannot take. A NUL byte makes bcrypt raise, which used to
    surface as a 500 — and only for accounts that exist, i.e. an existence oracle."""
    if v is not None and "\x00" in v:
        raise ValueError("Password contains an invalid character")
    return v


class RegisterRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    email: str = Field(..., max_length=255)
    phone: str = Field(..., max_length=20)
    # 8 matches what the sign-up form has always enforced client-side; the API used
    # to accept 6, so the stricter rule only existed for people who used the form.
    password: str = Field(..., min_length=8, max_length=128)

    @validator("name")
    def _strip_name(cls, v):
        v = (v or "").strip()
        if not v:
            raise ValueError("Name is required")
        return v

    @validator("password")
    def _vpassword(cls, v):
        return _clean_password(v)

    @validator("email")
    def validate_email(cls, v):
        pattern = r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$"
        if not re.match(pattern, v):
            raise ValueError("Invalid email format")
        return v.lower()

    @validator("phone")
    def validate_phone(cls, v):
        return normalize_phone(v)


class LoginRequest(BaseModel):
    email: Optional[str] = Field(None, max_length=255)
    # Bounded like every other password field: an unbounded one reached the hasher,
    # which rejects oversized input with an exception (a 500, for existing accounts only).
    password: Optional[str] = Field(None, max_length=128)
    phone: Optional[str] = Field(None, max_length=20)

    @validator("email", pre=True)
    def normalize_email(cls, v):
        # `pre=True` runs before type validation: a non-string must fall through to the
        # type check (422), not blow up here on `.lower()` (500).
        return v.lower() if isinstance(v, str) and v else v

    @validator("password")
    def _vpassword(cls, v):
        return _clean_password(v)

    @validator("phone")
    def _normalize_phone(cls, v):
        return normalize_phone(v) if v else v


def _clean_code(v: str) -> str:
    """Exactly six ASCII digits. Rejecting anything else at the edge keeps junk out of
    the verifier (a malformed code is a 422, not a guess)."""
    v = (v or "").strip()
    if len(v) != 6 or not v.isascii() or not v.isdigit():
        raise ValueError("Enter the 6-digit code")
    return v


class OtpVerifyRequest(BaseModel):
    phone: str = Field(..., max_length=20)
    otp: str = Field(..., min_length=6, max_length=6)
    # Optional. Only matters the FIRST time a pre-verification ("legacy") account proves
    # its phone: presenting the account's current password in the same request keeps
    # that password; otherwise it is cleared (see auth_service.verify_otp).
    password: Optional[str] = Field(None, max_length=128)

    @validator("phone")
    def _normalize_phone(cls, v):
        return normalize_phone(v)

    @validator("otp")
    def _vcode(cls, v):
        return _clean_code(v)

    @validator("password")
    def _vpassword(cls, v):
        return _clean_password(v)


class RegistrationVerifyRequest(BaseModel):
    registration_id: str = Field(..., min_length=16, max_length=128)
    otp: str = Field(..., min_length=6, max_length=6)

    @validator("otp")
    def _vcode(cls, v):
        return _clean_code(v)


class RegistrationResendRequest(BaseModel):
    registration_id: str = Field(..., min_length=16, max_length=128)


class CodeSentResponse(BaseModel):
    """Answer to "send me a code". Deliberately carries NO code (it used to, in debug
    mode) and is identical whether or not the phone belongs to an account."""
    otp_sent: bool = True
    message: str
    expires_in: int
    resend_after: int


class RegistrationPendingResponse(BaseModel):
    """Answer to POST /auth/register: nothing has been created yet. The client keeps
    `registration_id` and presents it with the code to /auth/register/verify."""
    verification_required: bool = True
    registration_id: str
    phone_hint: str
    message: str
    expires_in: int
    resend_after: int


class ResendOtpRequest(BaseModel):
    phone: str

    @validator("phone")
    def _normalize_phone(cls, v):
        return normalize_phone(v)


class UserResponse(BaseModel):
    id: str
    name: str
    email: str
    phone: str
    avatar: Optional[str] = None
    role: str = "user"
    roles: List[str] = []
    agent_id: Optional[str] = None
    is_public_profile: bool = False
    # True once the phone number has been proven with a one-time code. Any user who
    # can read this over an authenticated call is verified (the API refuses a session
    # otherwise); it is surfaced so the UI never has to infer it.
    phone_verified: bool = False
    # Phase 6 — notification prefs
    notify_inquiries_sms: bool = True
    notify_inquiries_email: bool = False
    notify_digest_email: bool = False
    notify_push: bool = False
    # Phase 8 — search defaults
    default_radius_km: Optional[int] = 10
    preferred_listing_type: Optional[str] = None  # 'rent' | 'sale'
    language: Optional[str] = 'en'  # 'en' | 'sw'
    # Bio is sourced from agents.bio (Text, nullable) when the user is
    # linked to an Agent profile; None otherwise. Populated by the GET
    # /auth/me handler in routers/auth.py — there is no users.bio column.
    bio: Optional[str] = None
    created_at: datetime

    class Config:
        from_attributes = True


class UserUpdateRequest(BaseModel):
    """Partial update for the authenticated user. All fields optional —
    only provided ones are applied. New phases extend this schema with
    additional fields (notification prefs, search defaults, etc.)."""
    name: Optional[str] = Field(None, min_length=1, max_length=255)
    avatar: Optional[str] = Field(None, max_length=500)
    is_public_profile: Optional[bool] = None
    # Phase 6 — notification preferences
    notify_inquiries_sms: Optional[bool] = None
    notify_inquiries_email: Optional[bool] = None
    notify_digest_email: Optional[bool] = None
    notify_push: Optional[bool] = None
    # Phase 8 — search defaults
    default_radius_km: Optional[int] = Field(None, ge=1, le=200)
    preferred_listing_type: Optional[str] = Field(None, max_length=16)
    language: Optional[str] = Field(None, max_length=8)

    @validator("avatar")
    def _vavatar(cls, v):
        # The avatar is loaded by every browser that sees this user (directory,
        # search, agent profile, a shop's live viewers), so a client may not
        # point it at an arbitrary host: only an /uploads/... path — what
        # POST /me/avatar returns and the frontend PATCHes back — or a URL on a
        # configured MEDIA_ORIGINS origin. See core/media_policy.py.
        # None / blank still clear the avatar.
        if v is None or v.strip() == "":
            return v
        from PE.weespas.core.config import settings
        from PE.weespas.core.media_policy import validated_media_url
        return validated_media_url(v, settings.media_origins_set)

    @validator("preferred_listing_type")
    def _vlt(cls, v):
        if v is None:
            return v
        if v not in {"rent", "sale"}:
            raise ValueError("preferred_listing_type must be 'rent' or 'sale'")
        return v

    @validator("language")
    def _vlang(cls, v):
        if v is None:
            return v
        if v not in {"en", "sw"}:
            raise ValueError("language must be 'en' or 'sw'")
        return v


class UserPublicResponse(BaseModel):
    """Privacy-aware response: hides email/phone unless user's profile is public."""
    id: str
    name: str
    email: Optional[str] = None
    phone: Optional[str] = None
    avatar: Optional[str] = None
    role: str = "user"
    roles: List[str] = []
    agent_id: Optional[str] = None
    is_public_profile: bool = False
    created_at: datetime

    class Config:
        from_attributes = True


class UserAdminResponse(BaseModel):
    """Full user details visible to admin/staff (everything except password)."""
    id: str
    name: str
    email: str
    phone: str
    avatar: Optional[str] = None
    role: str = "user"
    roles: List[str] = []
    agent_id: Optional[str] = None
    is_public_profile: bool = False
    is_active: bool = True
    phone_verified: bool = False
    created_at: datetime
    updated_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class RoleAssignRequest(BaseModel):
    role: str = Field(..., description="Role to assign: user, agent, staff, admin")

    @validator("role")
    def validate_role(cls, v):
        if v not in ALLOWED_ROLES:
            raise ValueError(f"Role must be one of: {', '.join(sorted(ALLOWED_ROLES))}")
        return v


class RolesAssignRequest(BaseModel):
    roles: List[str] = Field(..., description="Full list of roles to assign (replace semantics)")

    @validator("roles")
    def validate_roles(cls, v):
        if not v:
            raise ValueError("At least one role is required")
        unknown = [r for r in v if r not in ALLOWED_ROLES]
        if unknown:
            raise ValueError(
                f"Unknown role(s): {', '.join(unknown)}. Allowed: {', '.join(sorted(ALLOWED_ROLES))}"
            )
        # de-dupe while preserving order
        seen = set()
        deduped = []
        for r in v:
            if r not in seen:
                seen.add(r)
                deduped.append(r)
        return deduped


class DeletionRequestCreate(BaseModel):
    target_user_id: str = Field(..., description="ID of user/agent to delete")
    reason: str = Field(..., min_length=10, max_length=1000, description="Reason for deletion")


class DeletionRequestResponse(BaseModel):
    id: str
    target_user_id: Optional[str] = None
    target_user_name: Optional[str] = None
    requested_by_id: Optional[str] = None
    requested_by_name: Optional[str] = None
    reason: str
    status: str = "pending"
    reviewed_by_id: Optional[str] = None
    reviewed_by_name: Optional[str] = None
    review_note: Optional[str] = None
    created_at: datetime
    reviewed_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class DeletionReviewRequest(BaseModel):
    status: str = Field(..., description="approved or rejected")
    review_note: Optional[str] = Field(None, max_length=500)

    @validator("status")
    def validate_status(cls, v):
        if v not in {"approved", "rejected"}:
            raise ValueError("Status must be 'approved' or 'rejected'")
        return v


class PaginatedUserResponse(BaseModel):
    total: int
    skip: int
    limit: int
    items: list


class AuthResponse(BaseModel):
    token: str
    user: UserResponse
    # True when this sign-in cleared the account's password (first phone verification of
    # a legacy account without the password being proven). The client tells the user.
    password_cleared: bool = False
