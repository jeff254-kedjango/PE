"""Credential-epoch check for telemetry tokens: is the token still current?

This app verifies tokens OFFLINE (RS256 public key, no DB), so on its own it cannot see a
revocation Weespas makes — a phone change, password change or "sign out other devices"
used to leave a telemetry token already issued valid for its whole TTL (120 min). Weespas
now stamps the token with the account's credential epoch (`ae`) and publishes the CURRENT
epoch to a Redis key shared with this app (weespas/services/auth_epoch_store.py):

    pe:auth_epoch:{sub}  →  int      (missing ⇒ never revoked ⇒ 0)

A token whose `ae` is below the published value is refused on every data request.

Inert when INSAR_AUTH_EPOCH_REDIS_URL is unset (dev); production with auth enabled refuses
to start without it (main.py lifespan). When configured it fails CLOSED — unlike the rate
limiter, which fails open — because this IS an authentication decision.
"""
from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)

KEY_PREFIX = "pe:auth_epoch:"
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


def is_current(sub: str, payload: dict) -> bool:
    claim = payload.get("ae", 0)
    if isinstance(claim, bool) or not isinstance(claim, int) or claim < 0:
        return False
    if not enabled():
        return True
    try:
        raw = _get_client().get(f"{KEY_PREFIX}{sub}")
        current = int(raw) if raw is not None else 0
    except Exception as exc:  # redis error or a corrupt value: refuse, never admit
        logger.warning("auth epoch store unavailable: %s", exc)
        raise EpochStoreUnavailable() from exc
    return claim >= current
