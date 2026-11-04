"""Credential-epoch check for telemetry tokens: is the token still current?

This app verifies tokens OFFLINE (RS256 public key, no DB), so on its own it cannot see a
revocation Weespas makes — a phone change, password change or "sign out other devices"
used to leave a telemetry token already issued valid for its whole TTL (120 min). Weespas
now stamps the token with the account's credential epoch (`ae`) and publishes the CURRENT
epoch to a Redis key shared with this app (weespas/services/auth_epoch_store.py):

    pe:auth_epoch:{sub}  →  int      (missing ⇒ never revoked ⇒ 0)

A token whose `ae` is below the published value is refused on every data request.

Per-device sessions: the token also names the Weespas device session it was minted for
(`sid`), and Weespas mirrors each session's state into the same store
(weespas/services/session_service.py):

    pe:auth_session:{sid}  →  "active" | "revoked"

A token is honoured only while its session reads "active", so signing ONE device out in
Weespas ends that device's InSAR token and nothing else (the epoch is untouched). A missing
key refuses too — fail-closed; the web app re-mints through Weespas, which re-marks a
still-signed-in session and refuses a revoked one. A token without `sid` predates sessions and
is accepted only inside INSAR_LEGACY_SESSIONLESS_TOKENS_UNTIL (ISO-8601; empty = refused).

Store checkpoint: none of this is trusted unless `pe:auth_store:checkpoint` = "ok" exists —
the short-lived key Weespas' propagation worker keeps alive only while it has verified that
the store holds every revocation the Weespas database acknowledged
(weespas/services/revocation_outbox.py). A flushed store, one restarted empty or one restored
from an older snapshot (whose checkpoint carries its original, already-past expiry) has none,
and every token is then refused with 503 until the store has been rebuilt.

Inert when INSAR_AUTH_EPOCH_REDIS_URL is unset (dev); production with auth enabled refuses
to start without it (main.py lifespan). When configured it fails CLOSED — unlike the rate
limiter, which fails open — because this IS an authentication decision.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

KEY_PREFIX = "pe:auth_epoch:"
SESSION_KEY_PREFIX = "pe:auth_session:"
SESSION_ACTIVE = "active"
CHECKPOINT_KEY = "pe:auth_store:checkpoint"
CHECKPOINT_VALUE = "ok"
_client = None


class EpochStoreUnavailable(Exception):
    pass


def store_url() -> str:
    return os.getenv("INSAR_AUTH_EPOCH_REDIS_URL", "").strip()


def enabled() -> bool:
    return bool(store_url())


def _get_client():
    global _client
    if _client is None:
        import redis
        _client = redis.Redis.from_url(store_url(), decode_responses=True,
                                       socket_connect_timeout=0.5, socket_timeout=0.5)
    return _client


def _legacy_window_open() -> bool:
    raw = os.getenv("INSAR_LEGACY_SESSIONLESS_TOKENS_UNTIL", "").strip()
    if not raw:
        return False
    try:
        until = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        logger.error("INSAR_LEGACY_SESSIONLESS_TOKENS_UNTIL=%r is not ISO-8601 — refused", raw)
        return False
    if until.tzinfo is None:
        until = until.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) < until


def is_current(sub: str, payload: dict) -> bool:
    """Current epoch AND the device session still signed in. Raises EpochStoreUnavailable
    when the store is configured but unreadable (→ 503, never reported as a revocation)."""
    claim = payload.get("ae", 0)
    if isinstance(claim, bool) or not isinstance(claim, int) or claim < 0:
        return False
    sid = payload.get("sid") if "sid" in payload else None
    if "sid" in payload and (not isinstance(sid, str) or not (1 <= len(sid) <= 36)):
        return False
    if not enabled():
        return True
    try:
        checkpoint, raw, session_state = _get_client().mget(
            CHECKPOINT_KEY, f"{KEY_PREFIX}{sub}", f"{SESSION_KEY_PREFIX}{sid or ''}")
        current = int(raw) if raw is not None else 0
    except Exception as exc:  # redis error or a corrupt value: refuse, never admit
        logger.warning("auth epoch store unavailable: %s", exc)
        raise EpochStoreUnavailable() from exc
    if checkpoint != CHECKPOINT_VALUE:
        logger.warning("auth store has no valid checkpoint — refusing until it is rebuilt")
        raise EpochStoreUnavailable()
    if claim < current:
        return False
    if sid is None:
        return _legacy_window_open()
    return session_state == SESSION_ACTIVE
