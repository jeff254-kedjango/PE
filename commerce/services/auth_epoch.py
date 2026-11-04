"""Credential-epoch check: is a weespas-minted commerce token still current?

Commerce verifies tokens OFFLINE (RS256, public key only), so it cannot see a revocation
weespas makes — a phone change, password change or "sign out other devices" there used to
leave a commerce token already handed out valid for its full TTL. Weespas now stamps every
commerce token with the account's credential epoch (`ae`) and publishes the CURRENT epoch
to a shared Redis key (weespas/services/auth_epoch_store.py):

    pe:auth_epoch:{sub}  →  int      (missing ⇒ never revoked ⇒ 0)

A token whose `ae` is below that value was issued before the revocation and is refused on
every protected request. Tokens without the claim (pre-release) count as epoch 0.

Per-device sessions. A token also names the Weespas device session it was minted for
(`sid`). Weespas mirrors each session's state into the same store
(weespas/services/session_service.py):

    pe:auth_session:{sid}  →  "active" | "revoked"

and a token is honoured only while its session reads "active" — so signing ONE device out in
Weespas ends that device's commerce tokens without touching the account's other devices or
its epoch. A missing key refuses too (fail-closed): the web app then mints a fresh token from
Weespas, which re-marks a still-signed-in session active and refuses a revoked one. A token
without `sid` predates sessions and is accepted only inside the configured transition window
(COMMERCE_LEGACY_SESSIONLESS_TOKENS_UNTIL).

Store checkpoint. The store itself must be shown to be whole before any of this is trusted:
Weespas' propagation worker (weespas/services/revocation_outbox.py) keeps the short-lived key
`pe:auth_store:checkpoint` = "ok" alive only while it has verified that the store holds every
revocation the Weespas database acknowledged. A flushed store, one restarted empty, or one
restored from an older snapshot has no valid checkpoint (a restored one carries its original,
already-past expiry) — and then EVERY token is refused with 503 until the worker has rebuilt
the store from the database. Missing or unexpected data is never read as "still valid".

Inert when COMMERCE_AUTH_EPOCH_REDIS_URL is unset (dev); production refuses to start
without it (main.py). When configured it fails CLOSED: an unreachable store → 503, never
"assume still valid".
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

import redis

from PE.commerce.core.config import settings

logger = logging.getLogger(__name__)

KEY_PREFIX = "pe:auth_epoch:"
SESSION_KEY_PREFIX = "pe:auth_session:"
SESSION_ACTIVE = "active"
CHECKPOINT_KEY = "pe:auth_store:checkpoint"
CHECKPOINT_VALUE = "ok"
_client: redis.Redis | None = None


class EpochStoreUnavailable(Exception):
    """The epoch store is configured but could not be read — callers refuse (503)."""


def enabled() -> bool:
    return bool(settings.commerce_auth_epoch_redis_url.strip())


def _get_client() -> redis.Redis:
    global _client
    if _client is None:
        _client = redis.Redis.from_url(
            settings.commerce_auth_epoch_redis_url,
            decode_responses=True, socket_connect_timeout=1.0, socket_timeout=1.0,
        )
    return _client


def token_epoch(payload: dict) -> int | None:
    """The token's `ae` claim (0 if absent), or None if malformed — never honoured."""
    claim = payload.get("ae", 0)
    if isinstance(claim, bool) or not isinstance(claim, int) or claim < 0:
        return None
    return claim


def _legacy_window_open() -> bool:
    raw = (settings.commerce_legacy_sessionless_tokens_until or "").strip()
    if not raw:
        return False
    try:
        until = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        logger.error("COMMERCE_LEGACY_SESSIONLESS_TOKENS_UNTIL=%r is not ISO-8601 — refused", raw)
        return False
    if until.tzinfo is None:
        until = until.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) < until


def token_sid(payload: dict) -> str | None | bool:
    """The token's `sid`; None when absent; False when present but malformed."""
    if "sid" not in payload:
        return None
    sid = payload.get("sid")
    if not isinstance(sid, str) or not (1 <= len(sid) <= 36):
        return False
    return sid


def is_current(sub: str, payload: dict) -> bool:
    """True iff the token was minted under the account's current epoch (or later) AND its
    device session is still signed in. Raises EpochStoreUnavailable if the store is
    configured but unreachable — an infrastructure failure, never reported as a revocation."""
    claim = token_epoch(payload)
    if claim is None:
        return False
    sid = token_sid(payload)
    if sid is False:
        return False
    if not enabled():
        return True
    try:
        # One round trip, one consistent read of the three keys.
        checkpoint, raw, session_state = _get_client().mget(
            CHECKPOINT_KEY, f"{KEY_PREFIX}{sub}", f"{SESSION_KEY_PREFIX}{sid or ''}")
    except redis.RedisError as exc:
        logger.warning("auth epoch store unreachable: %s", exc)
        raise EpochStoreUnavailable() from exc
    if checkpoint != CHECKPOINT_VALUE:
        # Not proven whole (flushed / restored / worker down): refuse, as an outage — not as
        # a revocation (the web app keeps the user signed in and retries later).
        logger.warning("auth store has no valid checkpoint — refusing until it is rebuilt")
        raise EpochStoreUnavailable()
    try:
        current = int(raw) if raw is not None else 0
    except ValueError:
        logger.error("auth epoch store holds a non-integer for sub=%s — refusing", sub)
        raise EpochStoreUnavailable()
    if claim < current:
        return False
    if sid is None:
        return _legacy_window_open()
    return session_state == SESSION_ACTIVE   # "revoked", missing, or anything else: refused
