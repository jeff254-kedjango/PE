"""Credential-epoch check: is a weespas-minted commerce token still current?

Commerce verifies tokens OFFLINE (RS256, public key only), so it cannot see a revocation
weespas makes — a phone change, password change or "sign out other devices" there used to
leave a commerce token already handed out valid for its full TTL. Weespas now stamps every
commerce token with the account's credential epoch (`ae`) and publishes the CURRENT epoch
to a shared Redis key (weespas/services/auth_epoch_store.py):

    pe:auth_epoch:{sub}  →  int      (missing ⇒ never revoked ⇒ 0)

A token whose `ae` is below that value was issued before the revocation and is refused on
every protected request. Tokens without the claim (pre-release) count as epoch 0.

Inert when COMMERCE_AUTH_EPOCH_REDIS_URL is unset (dev); production refuses to start
without it (main.py). When configured it fails CLOSED: an unreachable store → 503, never
"assume still valid".
"""
from __future__ import annotations

import logging

import redis

from PE.commerce.core.config import settings

logger = logging.getLogger(__name__)

KEY_PREFIX = "pe:auth_epoch:"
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


def is_current(sub: str, payload: dict) -> bool:
    """True iff the token was minted under the account's current epoch (or later).
    Raises EpochStoreUnavailable if the store is configured but unreachable."""
    claim = token_epoch(payload)
    if claim is None:
        return False
    if not enabled():
        return True
    try:
        raw = _get_client().get(f"{KEY_PREFIX}{sub}")
    except redis.RedisError as exc:
        logger.warning("auth epoch store unreachable: %s", exc)
        raise EpochStoreUnavailable() from exc
    try:
        current = int(raw) if raw is not None else 0
    except ValueError:
        logger.error("auth epoch store holds a non-integer for sub=%s — refusing", sub)
        raise EpochStoreUnavailable()
    return claim >= current
