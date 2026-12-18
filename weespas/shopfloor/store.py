"""The volatile half of the shop floor, in Redis: everything that must NOT persist.

    sf:presence:{shop_id}          ZSET  member = customer user id, score = expiry (unix s)   — who is on the floor
    sf:presence:u:{user_id}        ZSET  member = shop id,          score = expiry            — where a customer is
    sf:presence:e:{shop_id}:{uid}  STRING (JSON)  the display snapshot of that entry, same expiry
    sf:prompt:{prompt_id}          STRING the BODY of an unopened prompt, PX 10000 — and nowhere else
    sf:limit:{name}:{subject}      STRING a fixed-window counter, expiring with its window
    sf:call:{call_id}:{side}       LIST   signalling blobs addressed to that side (SDP / ICE), expiring; deleted
                                           when the call ends
    sf:typing … none; nothing else.

No stream, no pub/sub channel, no queue: there is no place where a prompt body could wait or be replayed.

The body of an unopened prompt
------------------------------
Written with ``SET … PX 10000`` (the server's own clock) and removed by ``open`` (an atomic GETDEL — the body moves
into the conversation exactly once), by ``dismiss``, by the expiry timer of the process that created it (a DEL at
the 10 s mark, so the bytes are gone then and not at Redis's next expiry cycle) or, if that process died, by Redis's
own expiry. A read after the TTL returns nothing whichever of these has run. Because Redis is in-memory, an RDB
snapshot or an append-only file taken inside the 10 s would put the body on disk: ``volatile_findings`` reports a
Redis configured to persist, and with ``require_volatile_prompt_store`` (always in production) prompts are REFUSED on
such a server instead of being sent.

Every failure of Redis is an exception the caller turns into 503: no prompt, presence entry or limit decision is
ever assumed.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
from typing import Optional

from redis import Redis
from redis.exceptions import RedisError

from PE.weespas.shopfloor import config as cfg

_client: Optional[Redis] = None
_client_url: Optional[str] = None
_lock = threading.Lock()


class StoreUnavailable(RuntimeError):
    """Redis could not be used (fail closed)."""


def client() -> Redis:
    global _client, _client_url
    url = cfg.redis_url()
    with _lock:
        if _client is None or _client_url != url:
            _client = Redis.from_url(url, decode_responses=True, socket_connect_timeout=2, socket_timeout=2)
            _client_url = url
        return _client


def use_client(redis: Optional[Redis]) -> None:
    """Tests: use this client (None: back to the configured one)."""
    global _client, _client_url
    with _lock:
        _client, _client_url = redis, (cfg.redis_url() if redis is not None else None)


def _guard(fn):
    def wrapped(*a, **kw):
        try:
            return fn(*a, **kw)
        except RedisError as exc:
            raise StoreUnavailable(type(exc).__name__) from None
    wrapped.__name__ = fn.__name__
    wrapped.__doc__ = fn.__doc__
    return wrapped


# ----------------------------- presence -----------------------------

def pseudonym(shop_id: str, user_id: str) -> tuple[str, str]:
    """(presence_ref, label) of a customer IN ONE SHOP: an HMAC of (shop, user) under a server secret. The ref
    addresses the customer for a prompt without naming them; the label ("Visitor 4F2A") is what a member reads. A
    different shop gets a different ref and label for the same person — nothing to correlate across shops."""
    digest = hmac.new(cfg.pseudonym_secret(), f"sf-presence|{shop_id}|{user_id}".encode(), hashlib.sha256).hexdigest()
    return digest[:32], f"Visitor {digest[32:36].upper()}"


@_guard
def presence_touch(shop_id: str, user_id: str, snapshot: dict, now: Optional[float] = None) -> float:
    now = time.time() if now is None else now
    ttl = cfg.presence_ttl_s()
    expires = now + ttl
    pipe = client().pipeline(transaction=True)
    pipe.zadd(f"sf:presence:{shop_id}", {user_id: expires})
    pipe.expire(f"sf:presence:{shop_id}", ttl + 5)
    pipe.zadd(f"sf:presence:u:{user_id}", {shop_id: expires})
    pipe.expire(f"sf:presence:u:{user_id}", ttl + 5)
    pipe.set(f"sf:presence:e:{shop_id}:{user_id}", json.dumps(snapshot, separators=(",", ":")), ex=ttl)
    pipe.execute()
    return expires


@_guard
def presence_leave(shop_id: str, user_id: str) -> None:
    pipe = client().pipeline(transaction=True)
    pipe.zrem(f"sf:presence:{shop_id}", user_id)
    pipe.zrem(f"sf:presence:u:{user_id}", shop_id)
    pipe.delete(f"sf:presence:e:{shop_id}:{user_id}")
    pipe.execute()


@_guard
def presence_leave_all(user_id: str) -> None:
    """The customer hid themselves (or signed out): they leave every shop floor now."""
    r = client()
    for shop_id in r.zrange(f"sf:presence:u:{user_id}", 0, -1):
        presence_leave(shop_id, user_id)
    r.delete(f"sf:presence:u:{user_id}")


@_guard
def presence_of_shop(shop_id: str, now: Optional[float] = None) -> list[tuple[str, dict]]:
    """[(user_id, snapshot)] of the customers on this shop's floor now. Expired entries are removed, never returned."""
    now = time.time() if now is None else now
    r = client()
    r.zremrangebyscore(f"sf:presence:{shop_id}", "-inf", now)
    users = r.zrangebyscore(f"sf:presence:{shop_id}", f"({now}", "+inf")
    if not users:
        return []
    blobs = r.mget([f"sf:presence:e:{shop_id}:{u}" for u in users])
    out = []
    for user_id, blob in zip(users, blobs):
        if blob:
            try:
                out.append((user_id, json.loads(blob)))
            except ValueError:
                continue
    return out


@_guard
def is_present(shop_id: str, user_id: str, now: Optional[float] = None) -> bool:
    now = time.time() if now is None else now
    score = client().zscore(f"sf:presence:{shop_id}", user_id)
    return score is not None and float(score) > now


def resolve_presence_ref(shop_id: str, presence_ref: str) -> Optional[str]:
    """The customer a member addressed by ``presence_ref`` — if they are on this shop's floor NOW; else None."""
    for user_id, _snapshot in presence_of_shop(shop_id):
        if hmac.compare_digest(pseudonym(shop_id, user_id)[0], presence_ref):
            return user_id
    return None


# ----------------------------- the body of an unopened prompt -----------------------------

_timers: dict[str, threading.Timer] = {}


def _key(prompt_id: str) -> str:
    return f"sf:prompt:{prompt_id}"


@_guard
def volatile_findings() -> list[str]:
    """Why this Redis could write a prompt body to disk (empty: it cannot). CONFIG may be disabled on a managed
    Redis: that is reported as a finding too — an unknown persistence is not a volatile store."""
    r = client()
    out = []
    try:
        save = r.config_get("save").get("save", "")
        aof = r.config_get("appendonly").get("appendonly", "")
    except RedisError as exc:
        return [f"persistence settings unreadable ({type(exc).__name__})"]
    if save.strip():
        out.append(f"RDB snapshots are enabled (save {save!r})")
    if aof.strip().lower() == "yes":
        out.append("the append-only file is enabled")
    return out


@_guard
def prompt_put(prompt_id: str, body: str) -> None:
    """Hold the body for exactly PROMPT_TTL_MS. NX: a prompt id is never written twice."""
    if not client().set(_key(prompt_id), body, px=cfg.PROMPT_TTL_MS, nx=True):
        raise StoreUnavailable("prompt-id-collision")
    timer = threading.Timer(cfg.PROMPT_TTL_MS / 1000.0, _expire, args=(prompt_id,))
    timer.daemon = True
    _timers[prompt_id] = timer
    timer.start()


def _expire(prompt_id: str) -> None:
    _timers.pop(prompt_id, None)
    try:
        client().delete(_key(prompt_id))
    except RedisError:
        pass                       # Redis's own PX expiry is the backstop: a read after the TTL returns nothing


def _cancel(prompt_id: str) -> None:
    timer = _timers.pop(prompt_id, None)
    if timer is not None:
        timer.cancel()


@_guard
def prompt_peek(prompt_id: str) -> tuple[Optional[str], int]:
    """(body, remaining ms) for DISPLAY to the customer; (None, 0) once it expired or was taken."""
    pipe = client().pipeline(transaction=True)
    pipe.get(_key(prompt_id))
    pipe.pttl(_key(prompt_id))
    body, remaining = pipe.execute()
    if body is None or remaining is None or int(remaining) <= 0:
        return None, 0
    return body, int(remaining)


_TAKE = "local v = redis.call('GET', KEYS[1]); if v then redis.call('DEL', KEYS[1]) end; return v"


@_guard
def prompt_take(prompt_id: str) -> Optional[str]:
    """Atomically remove and return the body (the customer OPENED the prompt). None: expired / already taken."""
    body = client().eval(_TAKE, 1, _key(prompt_id))
    _cancel(prompt_id)
    return body


@_guard
def prompt_drop(prompt_id: str) -> None:
    client().delete(_key(prompt_id))
    _cancel(prompt_id)


# ----------------------------- rate limits -----------------------------

_HIT = """
local n = redis.call('INCR', KEYS[1])
if n == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end
if n > tonumber(ARGV[2]) then return {0, redis.call('TTL', KEYS[1])} end
return {1, 0}
"""


class RateLimited(Exception):
    def __init__(self, name: str, retry_after: int):
        super().__init__(name)
        self.name = name
        self.retry_after = max(1, int(retry_after))


@_guard
def hit(name: str, subject: str) -> None:
    """Count one action against limit ``name`` for ``subject``; raises RateLimited when it is over. Fixed window,
    one atomic script: concurrent requests cannot both take the last slot."""
    lim = cfg.limit(name)
    ok, ttl = client().eval(_HIT, 1, f"sf:limit:{name}:{subject}", lim.window_s, lim.count)
    if not int(ok):
        raise RateLimited(name, int(ttl) if int(ttl) > 0 else lim.window_s)


def hit_all(pairs: list[tuple[str, str]]) -> None:
    """Every limit must admit the action. Checked in order; the first refusal stops (earlier counters keep their
    increment — a refused attempt still counts against the narrower limits, which is the conservative reading)."""
    for name, subject in pairs:
        hit(name, subject)


# ----------------------------- call signalling -----------------------------

SIGNAL_TTL_S = 180
SIGNAL_MAX_BYTES = 16_000
SIGNAL_MAX_ITEMS = 200


@_guard
def signal_push(call_id: str, to_side: str, blob: dict) -> int:
    data = json.dumps(blob, separators=(",", ":"))
    if len(data) > SIGNAL_MAX_BYTES:
        raise ValueError("signal-too-large")
    key = f"sf:call:{call_id}:{to_side}"
    r = client()
    if r.llen(key) >= SIGNAL_MAX_ITEMS:
        raise ValueError("signal-queue-full")
    pipe = r.pipeline(transaction=True)
    pipe.rpush(key, data)
    pipe.expire(key, SIGNAL_TTL_S)
    n, _ = pipe.execute()
    return int(n)


@_guard
def signal_read(call_id: str, side: str, after: int) -> list[dict]:
    out = []
    for raw in client().lrange(f"sf:call:{call_id}:{side}", max(0, int(after)), -1):
        try:
            out.append(json.loads(raw))
        except ValueError:
            out.append({})
    return out


@_guard
def signal_clear(call_id: str) -> None:
    client().delete(f"sf:call:{call_id}:customer", f"sf:call:{call_id}:shop")
