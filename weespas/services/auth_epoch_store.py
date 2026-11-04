"""Publish an account's credential epoch to the services that verify Weespas-minted tokens
OFFLINE (InSAR telemetry tokens, commerce tokens — RS256, public key only).

Those services can't read users.auth_epoch, so a revocation here (phone change, password
change, "sign out other devices" — auth_service.revoke_all_tokens) would leave tokens they
already hold alive until their TTL. Instead every downstream token carries the epoch it was
minted under (`ae`), and the CURRENT epoch is published to a Redis key all three services
share:

    pe:auth_epoch:{user_id}  →  int          (only ever raised; expires after the longest
                                               downstream token TTL — by then every token
                                               minted under an older epoch is dead anyway)

A downstream service rejects any token whose `ae` is below the published value. A missing
key means "never revoked" (epoch 0), so tokens minted before this release keep working.

Raising is a single Lua compare-and-set, so concurrent / out-of-order publishes can never
lower the value. Called AFTER the revoking transaction commits (never before: publishing an
epoch the database then rolls back would lock the user out of downstream services).
"""
from __future__ import annotations

import logging
from typing import Optional

from redis import Redis
from redis.exceptions import RedisError

from PE.weespas.core.config import settings

logger = logging.getLogger(__name__)

KEY_PREFIX = "pe:auth_epoch:"

# SET key to ARGV[1] only if that is higher than what is stored; (re)apply the TTL.
_RAISE = """
local cur = tonumber(redis.call('GET', KEYS[1]) or '-1')
local new = tonumber(ARGV[1])
if new > cur then
  redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[2])
  return new
end
redis.call('EXPIRE', KEYS[1], ARGV[2])
return cur
"""

_client: Optional[Redis] = None


def _redis() -> Redis:
    global _client
    if _client is None:
        _client = Redis.from_url(
            settings.auth_epoch_redis_url or settings.redis_url,
            decode_responses=True, socket_connect_timeout=2, socket_timeout=2,
        )
    return _client


def _ttl_seconds() -> int:
    """Long enough to outlive every downstream token minted before the bump."""
    longest_min = max(int(settings.commerce_token_ttl_min),
                      int(settings.insar_telemetry_token_ttl_min),
                      int(settings.access_token_expire_minutes))
    return longest_min * 60 + 3600


def publish(user_id: str, epoch: int) -> bool:
    """Raise the published epoch of `user_id` to `epoch`. Returns False (and logs) if the
    store is unreachable; never raises — the caller's change is already committed."""
    try:
        _redis().eval(_RAISE, 1, f"{KEY_PREFIX}{user_id}", int(epoch), _ttl_seconds())
        return True
    except RedisError:
        logger.error("auth epoch publish FAILED user_id=%s epoch=%s — downstream tokens "
                     "minted before it stay valid until re-published", user_id, epoch,
                     exc_info=True)
        return False
