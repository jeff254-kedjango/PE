"""One-time codes: generation, storage, verification and send/attempt limiting.

Every one-time code Weespas issues (phone login, sign-up verification, phone /
email change) goes through this module, so the security properties live in ONE
place instead of being re-implemented per flow:

  * Generated with the OS CSPRNG (`secrets`), never `random`.
  * NEVER returned to a caller other than the delivery path, never logged.
  * Stored only as HMAC-SHA256(secret_key, purpose | subject | code). A Redis
    dump alone cannot recover a code (the 10^6 space makes a bare hash useless,
    hence the keyed MAC), and a code minted for one purpose/subject can't be
    replayed against another.
  * Short-lived (`otp_ttl_s`) and SINGLE-USE: a successful verify deletes it in
    the same atomic step that checks it, so two concurrent verifies can never
    both succeed.
  * Wrong guesses are counted per SUBJECT, not per code, in a fixed window.
    Requesting a new code does not reset the count (NIST SP 800-63B §3.2.2).
    At the limit the active code is destroyed and both verifying and requesting
    are refused until the window expires.
  * Sends are limited per destination phone (cooldown + max per window) and,
    best-effort, per client IP — bounding SMS cost, harassment of third parties
    and brute force by re-requesting.

All state is in Redis so it is shared by every worker and every app instance;
each decision is one Lua script, i.e. atomic (the same discipline as the reveal
quota in entitlement_service). Nothing here is process-local.

FAIL-CLOSED: if Redis is unreachable a code can be neither issued nor verified
(`OtpUnavailable` → the routers answer 503). Authentication must not silently
lose its brute-force protection during an outage. (Contrast the secondary
`hit_fixed_window` limiter used for password attempts, which the caller may
choose to fail open.)

Redis keys never contain a phone number or user id in the clear — the subject
is HMAC'd into the key name.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from dataclasses import dataclass
from enum import Enum
from typing import Optional

from redis import Redis
from redis.exceptions import RedisError

from PE.weespas.core.config import settings

logger = logging.getLogger(__name__)

CODE_LENGTH = 6

# Purposes — part of the MAC input, so a code is bound to the flow it was minted for.
PURPOSE_LOGIN = "login"
PURPOSE_REGISTER = "register"
PURPOSE_PHONE_CHANGE = "phone_change"
PURPOSE_EMAIL_CHANGE = "email_change"

# A successful sign-in or sign-up clears the subject's failure count: only the phone's
# owner can produce one. A successful CONTACT CHANGE does not — a signed-in user can
# always confirm a change to something they own, and must not be able to use that to
# wipe the count they ran up guessing a code for a number they don't.
_CLEAR_FAILURES_ON_SUCCESS = frozenset({PURPOSE_LOGIN, PURPOSE_REGISTER})


class OtpUnavailable(Exception):
    """Redis could not be reached — the caller must refuse (503), never bypass."""


class OtpRateLimited(Exception):
    """A send or verify was refused by a limit. `retry_after` is in seconds."""

    def __init__(self, reason: str, retry_after: int):
        super().__init__(reason)
        self.reason = reason            # "locked" | "cooldown" | "send_limit" | "ip_limit"
        self.retry_after = max(int(retry_after), 1)


class VerifyOutcome(str, Enum):
    OK = "ok"
    INVALID = "invalid"     # wrong, expired, already used, or never issued
    LOCKED = "locked"       # too many wrong guesses in the window


@dataclass(frozen=True)
class VerifyResult:
    outcome: VerifyOutcome
    remaining_attempts: int = 0
    retry_after: int = 0

    @property
    def ok(self) -> bool:
        return self.outcome is VerifyOutcome.OK


# ---- Redis client ----------------------------------------------------------
# A dedicated client with short socket timeouts: the shared `cache.redis_client`
# has none, and an auth request must fail fast (→ 503) rather than hang a worker
# thread when Redis is black-holed.
_client: Optional[Redis] = None


def _redis() -> Redis:
    global _client
    if _client is None:
        _client = Redis.from_url(
            settings.redis_url,
            decode_responses=True,
            socket_connect_timeout=2,
            socket_timeout=2,
        )
    return _client


# ---- Key derivation ---------------------------------------------------------

def _mac(*parts: str) -> str:
    key = settings.secret_key.encode("utf-8")
    msg = "\x1f".join(parts).encode("utf-8")
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def _ref(kind: str, value: str) -> str:
    """Opaque, stable reference for `value` — keeps phone numbers / user ids out of
    Redis key names (and so out of MONITOR output, slowlog and key dumps)."""
    return _mac("otp-key", kind, value)[:32]


def _code_key(purpose: str, subject: str) -> str:
    return f"otp:code:{purpose}:{_ref('subject', subject)}"


def _fail_key(subject: str) -> str:
    # NOT per purpose: one guess budget per subject, whichever flow is attacked.
    return f"otp:fail:{_ref('subject', subject)}"


def _cooldown_key(destination: str) -> str:
    return f"otp:cooldown:{_ref('dest', destination)}"


def _send_count_key(destination: str) -> str:
    return f"otp:sends:{_ref('dest', destination)}"


def _code_mac(purpose: str, subject: str, binding: str, code: str) -> str:
    return _mac("otp-code", purpose, subject, binding, code)


def generate_code() -> str:
    """A uniformly random 6-digit code from the OS CSPRNG."""
    return f"{secrets.randbelow(10 ** CODE_LENGTH):0{CODE_LENGTH}d}"


# ---- Lua --------------------------------------------------------------------
# Redis 6.0-compatible (the deployed version): no GETDEL, no EXPIRE NX.

# Atomic fixed-window counter. INCR + first-hit EXPIRE in one step, so a crash
# between the two can never leave a counter with no TTL (a permanent lock).
# KEYS[1] = counter   ARGV[1] = window seconds
# Returns { count_after_this_hit, seconds_until_window_ends }
_WINDOW_LUA = """
local n = redis.call('INCR', KEYS[1])
if n == 1 then
  redis.call('EXPIRE', KEYS[1], ARGV[1])
end
local ttl = redis.call('TTL', KEYS[1])
if ttl < 0 then
  redis.call('EXPIRE', KEYS[1], ARGV[1])
  ttl = tonumber(ARGV[1])
end
return {n, ttl}
"""

# Issue: check the lock, the cooldown and the per-destination budget, then store
# the new code's MAC (replacing any previous code for this purpose+subject).
# KEYS[1] = code  KEYS[2] = fail counter  KEYS[3] = cooldown  KEYS[4] = send counter
# ARGV[1] = code MAC  ARGV[2] = code ttl  ARGV[3] = max failures
# ARGV[4] = cooldown seconds  ARGV[5] = max sends  ARGV[6] = send window seconds
# Returns { status, retry_after }  status: 1 stored, -1 locked, -2 cooldown, -3 send limit
_ISSUE_LUA = """
local fails = tonumber(redis.call('GET', KEYS[2]) or '0')
if fails >= tonumber(ARGV[3]) then
  redis.call('DEL', KEYS[1])
  return {-1, redis.call('TTL', KEYS[2])}
end
if redis.call('EXISTS', KEYS[3]) == 1 then
  return {-2, redis.call('TTL', KEYS[3])}
end
local sends = tonumber(redis.call('GET', KEYS[4]) or '0')
if sends >= tonumber(ARGV[5]) then
  return {-3, redis.call('TTL', KEYS[4])}
end
local n = redis.call('INCR', KEYS[4])
if n == 1 or redis.call('TTL', KEYS[4]) < 0 then
  redis.call('EXPIRE', KEYS[4], ARGV[6])
end
if tonumber(ARGV[4]) > 0 then
  redis.call('SET', KEYS[3], '1', 'EX', ARGV[4])
end
redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[2])
return {1, 0}
"""

# Verify: lock check → compare → (success: consume the code + clear the counter)
# or (failure: count it; at the limit destroy the code). One round-trip, atomic.
# A verify with NO active code also counts as a failure, so a missing/expired
# code is indistinguishable from a wrong one and cannot be probed for free.
# KEYS[1] = code  KEYS[2] = fail counter
# ARGV[1] = candidate MAC  ARGV[2] = max failures  ARGV[3] = failure window seconds
# ARGV[4] = '1' to clear the failure counter on success, '0' to leave it
# Returns { status, n }  status: 1 ok, 0 invalid (n = attempts left), -1 locked (n = retry_after)
_VERIFY_LUA = """
local max = tonumber(ARGV[2])
local fails = tonumber(redis.call('GET', KEYS[2]) or '0')
if fails >= max then
  redis.call('DEL', KEYS[1])
  return {-1, redis.call('TTL', KEYS[2])}
end
local stored = redis.call('GET', KEYS[1])
if stored and stored == ARGV[1] then
  redis.call('DEL', KEYS[1])
  if ARGV[4] == '1' then
    redis.call('DEL', KEYS[2])
  end
  return {1, 0}
end
fails = redis.call('INCR', KEYS[2])
if fails == 1 or redis.call('TTL', KEYS[2]) < 0 then
  redis.call('EXPIRE', KEYS[2], ARGV[3])
end
if fails >= max then
  redis.call('DEL', KEYS[1])
  return {-1, redis.call('TTL', KEYS[2])}
end
return {0, max - fails}
"""


# ---- Public API -------------------------------------------------------------

def hit_fixed_window(name: str, identity: str, *, window_seconds: int) -> tuple[int, int]:
    """Count one hit against `name`/`identity`; return (count, seconds_left).

    Atomic and shared across workers. Raises OtpUnavailable on a Redis error —
    the CALLER decides whether that fails open or closed."""
    key = f"auth:win:{name}:{_ref(name, identity)}"
    try:
        count, ttl = _redis().eval(_WINDOW_LUA, 1, key, int(window_seconds))
    except RedisError as exc:
        raise OtpUnavailable(str(exc)) from exc
    return int(count), max(int(ttl), 1)


def reset_fixed_window(name: str, identity: str) -> None:
    key = f"auth:win:{name}:{_ref(name, identity)}"
    try:
        _redis().delete(key)
    except RedisError as exc:
        raise OtpUnavailable(str(exc)) from exc


def spend_ip_budget(client_ip: Optional[str]) -> None:
    """Count one code-requesting action against `client_ip`'s window; raise
    OtpRateLimited("ip_limit") once it is exhausted. No-op when the address is
    unknown/untrusted (see `client_ip()`) or the limit is disabled."""
    if not client_ip or settings.otp_ip_send_max <= 0:
        return
    count, ttl = hit_fixed_window("otp-ip", client_ip,
                                  window_seconds=int(settings.otp_ip_send_window_s))
    if count > settings.otp_ip_send_max:
        raise OtpRateLimited("ip_limit", ttl)


def spend_ip_attempt(client_ip: Optional[str]) -> None:
    """Count one code verification / password attempt against `client_ip`; raise
    OtpRateLimited("ip_limit") once the window's budget is spent. Each phone/account
    has its own small guess budget; this bounds a single client spreading guesses
    across many of them. No-op when the address is unknown or the limit is disabled."""
    if not client_ip or settings.auth_ip_attempt_max <= 0:
        return
    count, ttl = hit_fixed_window("auth-ip", client_ip,
                                  window_seconds=int(settings.auth_ip_attempt_window_s))
    if count > settings.auth_ip_attempt_max:
        raise OtpRateLimited("ip_limit", ttl)


def issue_code(purpose: str, subject: str, destination: str,
               *, client_ip: Optional[str] = None, binding: str = "") -> str:
    """Mint, store and return a fresh code for `purpose`/`subject`.

    `destination` is the phone that will receive the SMS; send limits are keyed on
    it. `subject` is who the code authenticates (a phone for login/sign-up, a user
    id for contact changes); the guess budget is keyed on it.

    `binding` ties the code to the specific thing it authorises (e.g. the NEW phone
    number of a pending change). It is part of the stored MAC, so a code issued for
    one target can never confirm another — even though there is only ever one
    active code per purpose+subject.

    The returned code must go ONLY to the delivery provider. Raises OtpRateLimited
    (locked / cooldown / send_limit / ip_limit) or OtpUnavailable.
    """
    # Per-IP budget first: cheap, and it must be spent even when the per-phone
    # check then refuses, so cycling through many phones from one address is bounded.
    spend_ip_budget(client_ip)

    code = generate_code()
    try:
        status, retry_after = _redis().eval(
            _ISSUE_LUA, 4,
            _code_key(purpose, subject), _fail_key(subject),
            _cooldown_key(destination), _send_count_key(destination),
            _code_mac(purpose, subject, binding, code), int(settings.otp_ttl_s),
            int(settings.otp_max_failures), int(settings.otp_send_cooldown_s),
            int(settings.otp_send_max), int(settings.otp_send_window_s),
        )
    except RedisError as exc:
        raise OtpUnavailable(str(exc)) from exc

    status = int(status)
    if status == 1:
        return code
    reason = {-1: "locked", -2: "cooldown", -3: "send_limit"}.get(status, "send_limit")
    raise OtpRateLimited(reason, int(retry_after))


def verify_code(purpose: str, subject: str, code: str, *, binding: str = "") -> VerifyResult:
    """Check `code` for `purpose`/`subject` (and `binding`, if the code was issued
    with one). Atomic, single-use, attempt-limited.

    Raises OtpUnavailable on a Redis error (never returns OK on error)."""
    candidate = (code or "").strip()
    # A malformed candidate still spends an attempt (via the script) — otherwise
    # junk input would be a free way to test whether a lock is in place.
    try:
        status, n = _redis().eval(
            _VERIFY_LUA, 2,
            _code_key(purpose, subject), _fail_key(subject),
            _code_mac(purpose, subject, binding, candidate),
            int(settings.otp_max_failures), int(settings.otp_failure_window_s),
            "1" if purpose in _CLEAR_FAILURES_ON_SUCCESS else "0",
        )
    except RedisError as exc:
        raise OtpUnavailable(str(exc)) from exc

    status, n = int(status), int(n)
    if status == 1:
        return VerifyResult(VerifyOutcome.OK)
    if status == -1:
        return VerifyResult(VerifyOutcome.LOCKED, retry_after=max(n, 1))
    return VerifyResult(VerifyOutcome.INVALID, remaining_attempts=max(n, 0))


def discard_code(purpose: str, subject: str) -> None:
    """Best-effort removal of an active code (e.g. a pending change was abandoned)."""
    try:
        _redis().delete(_code_key(purpose, subject))
    except RedisError:
        logger.warning("otp discard failed (purpose=%s)", purpose)


# ---- Delivery ---------------------------------------------------------------
# When the SMS send is offloaded to Celery the code would otherwise sit in the
# broker, the result backend and Flower as a plaintext task argument. It is
# sealed (Fernet, key derived from secret_key) before it leaves the request and
# opened only inside the worker, so nothing between the two ever holds it.

def _fernet():
    import base64
    from cryptography.fernet import Fernet

    digest = hashlib.sha256(b"weespas-otp-delivery\x1f" + settings.secret_key.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def seal_code(code: str) -> str:
    return _fernet().encrypt(code.encode("utf-8")).decode("ascii")


def unseal_code(sealed: str) -> Optional[str]:
    """Open a sealed code; None if it is not a valid seal or is older than the code's
    own lifetime (a task delayed past expiry must not text a dead code)."""
    from cryptography.fernet import InvalidToken

    try:
        return _fernet().decrypt(
            sealed.encode("ascii"), ttl=int(settings.otp_ttl_s) + 60
        ).decode("utf-8")
    except (InvalidToken, ValueError, UnicodeError):
        return None


def deliver_code(phone: str, code: str) -> None:
    """Hand `code` to the SMS provider for `phone` — inline, or via Celery when the
    offload flag is on. Never raises and never logs the code: the caller has already
    answered the user, and a failed send is recovered by requesting a new code."""
    try:
        if settings.celery_send_otp_enabled:
            from PE.weespas.services import auth_tasks  # local import — avoids a cycle at module load
            from PE.weespas.services.celery_helpers import safe_delay

            safe_delay(auth_tasks.send_otp, phone, seal_code(code))
        else:
            from PE.weespas.services import sms_service

            sms_service.send_otp(phone, code)
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("one-time code delivery failed: %s", type(exc).__name__)


# ---- Small opaque blobs (pending sign-ups) ----------------------------------

def put_blob(namespace: str, blob_id: str, value: str, *, ttl_seconds: int) -> None:
    try:
        _redis().set(f"auth:blob:{namespace}:{blob_id}", value, ex=int(ttl_seconds))
    except RedisError as exc:
        raise OtpUnavailable(str(exc)) from exc


def get_blob(namespace: str, blob_id: str) -> Optional[str]:
    try:
        return _redis().get(f"auth:blob:{namespace}:{blob_id}")
    except RedisError as exc:
        raise OtpUnavailable(str(exc)) from exc


def delete_blob(namespace: str, blob_id: str) -> None:
    try:
        _redis().delete(f"auth:blob:{namespace}:{blob_id}")
    except RedisError:
        logger.warning("auth blob delete failed (namespace=%s)", namespace)


# ---- Client address for limiting -------------------------------------------

def _usable_client_address(value: Optional[str]) -> Optional[str]:
    """`value` if it identifies a client on the public internet, else None.

    Loopback, private (RFC 1918 / unique-local), link-local and unparsable addresses
    are NOT clients: they are a reverse proxy, a container bridge or a test harness.
    Keying a limit on one of those would put every visitor in a single bucket — one
    abuser could then exhaust the budget for the whole site."""
    import ipaddress

    try:
        addr = ipaddress.ip_address((value or "").strip())
    except ValueError:
        return None
    if addr.is_loopback or addr.is_private or addr.is_link_local or addr.is_unspecified:
        return None
    return str(addr)


def client_ip(request) -> Optional[str]:
    """The client address to key IP limits on, or None when none can be trusted.

    X-Forwarded-For is attacker-controlled unless a proxy WE run appended to it, so it
    is ignored unless `trusted_proxy_hops` says how many of our proxies sit in front.
    With N trusted hops the client is the Nth entry from the RIGHT (each proxy appends
    the peer it saw); if the header is missing or too short (the app was reached
    without going through the proxies) we fall back to the socket peer rather than
    switching the limit off. With 0 hops we use the socket peer.

    Returns None — the per-IP limits are skipped, the per-phone / per-account limits
    still apply — only when the resulting address is not a real client address (see
    `_usable_client_address`), e.g. a proxied deployment that left the setting at 0.
    """
    if request is None:
        return None
    hops = int(settings.trusted_proxy_hops or 0)
    peer = request.client.host if getattr(request, "client", None) else None
    if hops > 0:
        raw = request.headers.get("x-forwarded-for") or ""
        chain = [p.strip() for p in raw.split(",") if p.strip()]
        if len(chain) >= hops:
            return _usable_client_address(chain[-hops])
    return _usable_client_address(peer)
