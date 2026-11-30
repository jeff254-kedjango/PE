"""Per-process request limits of the twin API, and who the client is.

WHAT THIS IS NOT. The counters live in the memory of one API process. Two workers, or two hosts, each allow the
full limit: this is a backstop against one runaway client, not the service's rate limit. The shared limit belongs
where every request passes exactly once — the gateway (`limit_req` in deploy/insar-gateway.conf, per client address)
— or in a store all workers share. No distributed limit is implemented or claimed here.

Two limits:

  * failed authentications per client address (TWIN_API_AUTH_FAILURES_PER_MINUTE): once a client has caused that
    many 401s in a minute, its next requests are answered 429 before a signature is verified or the session
    authority is asked. It is applied ONLY when clients can be told apart. Behind a gateway every request arrives
    from the gateway's address: limiting on that would let one client lock everybody out, so without
    TWIN_API_TRUSTED_PROXIES a loopback / proxy peer is never limited (the gateway's own limit applies there).
    Whether an attempt is a failure is known only after the token was verified and the session authority asked, so
    each attempt RESERVES one unit of the client's allowance before any of that work and ends the reservation
    afterwards (twin/api/auth.py): a failure keeps it, a success or an outage gives it back. Attempts in flight
    therefore count against the allowance: N simultaneous bad attempts cannot all slip under a limit smaller
    than N — and a client that has used most of its allowance on failures can have only the remainder in flight
    at once (the rest is answered 429) until the window moves on;
  * decision requests per reviewer (TWIN_API_DECISIONS_PER_MINUTE), keyed on the subject the session authority
    reported — independent of addresses.

The client address: the TCP peer, unless the peer is a trusted proxy (TWIN_API_TRUSTED_PROXIES); then the right-most
X-Forwarded-For entry that is not itself a trusted proxy. A forwarded header from an untrusted peer is ignored: a
client cannot choose its own address.
"""
from __future__ import annotations

import ipaddress
import threading
import time
from collections import deque
from typing import Optional, Sequence


def client_address(peer: Optional[str], forwarded_for: Optional[str], trusted: Sequence) -> tuple[str, bool]:
    """(address, distinguishable). `distinguishable` is False when the address is only the gateway's / loopback —
    many clients share it and it must not be used as a limiting key."""
    def parse(text):
        try:
            return ipaddress.ip_address((text or "").strip().strip("[]"))
        except ValueError:
            return None

    def is_trusted(ip) -> bool:
        return ip is not None and any(ip in net for net in trusted)

    ip = parse(peer)
    if ip is None:
        return (peer or "unknown")[:64], False
    if is_trusted(ip):
        for hop in reversed([h for h in (forwarded_for or "").split(",") if h.strip()][-20:]):
            hop_ip = parse(hop)
            if hop_ip is None:
                break                                   # a malformed chain: stop, use the proxy's own address
            if not is_trusted(hop_ip):
                return str(hop_ip), True
        return str(ip), False
    return str(ip), not ip.is_loopback


def limit_key(address: str) -> str:
    """The key a client address is limited under. An IPv4 address is its own key. An IPv6 address is limited by its
    /64: one subscriber is routinely given a whole /64, and a key per address would hand that client 2**64
    allowances (and as many table entries). Anything that is not an address is its own key."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    if ip.version == 6:
        if ip.ipv4_mapped is not None:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network((int(ip) >> 64 << 64, 64)))
    return str(ip)


class Reservation:
    """One admitted, not yet decided attempt. Exactly one of settle() / release() takes effect — the first; both are
    idempotent. As a context manager it releases on exit unless it was settled, so an exception that is not a
    counted failure (an outage, a fault) never leaves a reservation behind and never counts as a failure."""
    __slots__ = ("_limit", "_bucket_key", "_token", "_done")

    def __init__(self, limit: Optional["WindowLimit"], bucket_key: Optional[str], token: int):
        self._limit, self._bucket_key, self._token, self._done = limit, bucket_key, token, False

    def settle(self) -> None:
        """The attempt counted: the reservation becomes one event of the window (stamped now)."""
        if not self._done:
            self._done = True
            if self._limit is not None:
                self._limit._finish(self._bucket_key, self._token, count=True)

    def release(self) -> None:
        """The attempt did not count: the capacity it held is given back."""
        if not self._done:
            self._done = True
            if self._limit is not None:
                self._limit._finish(self._bucket_key, self._token, count=False)

    def __enter__(self) -> "Reservation":
        return self

    def __exit__(self, *exc) -> None:
        self.release()


class _Bucket:
    __slots__ = ("events", "pending")

    def __init__(self):
        self.events: deque = deque()            # times of counted events, oldest first
        self.pending: dict[int, float] = {}     # reservation token -> time it was made


class WindowLimit:
    """At most `limit` events per key in any `window_s` seconds — a sliding window, exact under concurrency.

    INVARIANT. For every key, at every instant:  counted events in the window + reservations in flight <= limit.
    Both ways of taking capacity decide and take it in ONE critical section, so no number of simultaneous callers
    can pass a check that another caller is about to invalidate:

      * allow(key)     the event is known when it is asked for (a decision request): check and count together;
      * reserve(key)   the event is known only later (was the authentication a failure?): check and RESERVE
                       together. The caller then does its work WITHOUT the lock and ends the reservation —
                       settle() turns it into a counted event, release() gives the capacity back. While it is in
                       flight it occupies capacity, so `limit` simultaneous attempts are the most that can be
                       under way for one key, and at most `limit` of them can ever be counted.

    The lock guards a few dictionary operations and is never held while a token is verified, the session authority
    is asked or the database is used.

    BOUNDED MEMORY, NEVER FAIL-OPEN. At most `max_keys` keys are tracked individually (a key exists only while it
    has an event in the window or a reservation in flight; finished keys are dropped at once). When the table is
    full of live keys, a key that is not in it is not waved through: it is accounted in ONE shared overflow bucket
    with the same limit. Existing keys keep their own buckets. So memory is at most max_keys + 1 buckets of at most
    `limit` entries each (plus late settlements, below), and the worst case for clients that arrive during an
    exhaustion is a limit that is stricter (shared), never absent.

    EXPIRY. Events leave the window after `window_s`. A reservation that is neither settled nor released within
    `reservation_ttl_s` (a caller that died) is reclaimed, so a leak cannot lock a key for ever; if such a caller
    settles afterwards the event is still counted — accounting is never lost, the key is merely over its limit
    until the window moves on.

    limit <= 0 switches the limit off (allow() is True, reserve() returns a reservation that does nothing).
    """

    OVERFLOW = "(overflow)"

    def __init__(self, limit: int, window_s: float = 60.0, max_keys: int = 10000, clock=time.monotonic,
                 reservation_ttl_s: float = 120.0):
        self.limit, self.window_s, self.max_keys, self._clock = limit, window_s, max_keys, clock
        self.reservation_ttl_s = reservation_ttl_s
        self._lock = threading.Lock()
        self._events: dict[str, _Bucket] = {}       # individually tracked keys (never more than max_keys)
        self._overflow = _Bucket()                  # the one shared bucket for keys that did not fit
        self._tokens = 0
        self._overflow_admissions = 0

    # -- everything below this line that starts with _ is called with the lock held ---------------------------------
    def _trim(self, b: _Bucket, now: float) -> None:
        while b.events and now - b.events[0] >= self.window_s:
            b.events.popleft()
        if b.pending:
            for token in [t for t, made in b.pending.items() if now - made >= self.reservation_ttl_s]:
                del b.pending[token]

    def _sweep(self, now: float) -> None:
        for k in list(self._events):
            b = self._events[k]
            self._trim(b, now)
            if not b.events and not b.pending:
                del self._events[k]

    def _bucket(self, key: str, now: float, create: bool) -> tuple[Optional[_Bucket], Optional[str]]:
        """(bucket, the key it is stored under). A key that cannot be given a bucket of its own shares the overflow."""
        b = self._events.get(key)
        if b is not None:
            self._trim(b, now)
            return b, key
        if not create:
            if len(self._events) >= self.max_keys:
                self._trim(self._overflow, now)
                return self._overflow, self.OVERFLOW      # where this key WOULD be accounted now
            return None, None
        if len(self._events) >= self.max_keys:
            self._sweep(now)
        if len(self._events) >= self.max_keys:
            self._trim(self._overflow, now)
            self._overflow_admissions += 1
            return self._overflow, self.OVERFLOW
        b = self._events[key] = _Bucket()
        return b, key

    def _drop_if_idle(self, stored: Optional[str]) -> None:
        if stored is not None and stored != self.OVERFLOW:
            b = self._events.get(stored)
            if b is not None and not b.events and not b.pending:
                del self._events[stored]

    def _finish(self, stored: Optional[str], token: int, count: bool) -> None:
        now = self._clock()
        with self._lock:
            b = self._overflow if stored == self.OVERFLOW else self._events.get(stored)
            if b is None:                                   # the reservation was reclaimed and the key dropped
                if not count:
                    return
                b, stored = self._bucket(stored, now, create=True)
            b.pending.pop(token, None)
            if count:
                b.events.append(now)
            self._trim(b, now)
            self._drop_if_idle(stored)

    # -- the public operations ---------------------------------------------------------------------------------------
    def allow(self, key: str) -> bool:
        """Count one event for `key` unless that would exceed the limit — one atomic step. True: counted."""
        if self.limit <= 0:
            return True
        now = self._clock()
        with self._lock:
            b, stored = self._bucket(key, now, create=True)
            if len(b.events) + len(b.pending) >= self.limit:
                self._drop_if_idle(stored)
                return False
            b.events.append(now)
            return True

    def reserve(self, key: str) -> Optional[Reservation]:
        """Admit one attempt whose outcome is not known yet — one atomic step. None: not admitted (the key's counted
        events and attempts in flight already use the whole limit). Otherwise a Reservation the caller MUST end
        (`with` does it): settle() if the attempt is to be counted, release() if not."""
        if self.limit <= 0:
            return Reservation(None, None, 0)
        now = self._clock()
        with self._lock:
            b, stored = self._bucket(key, now, create=True)
            if len(b.events) + len(b.pending) >= self.limit:
                self._drop_if_idle(stored)
                return None
            self._tokens += 1
            b.pending[self._tokens] = now
            return Reservation(self, stored, self._tokens)

    def exceeded(self, key: str) -> bool:
        """Whether an attempt for `key` would be refused now (nothing is recorded). For display and tests: admission
        itself goes through allow() / reserve(), never through this followed by record()."""
        if self.limit <= 0:
            return False
        now = self._clock()
        with self._lock:
            b, _ = self._bucket(key, now, create=False)
            return b is not None and len(b.events) + len(b.pending) >= self.limit

    def record(self, key: str) -> None:
        """Count one event for `key` unconditionally (an event that has already happened)."""
        if self.limit <= 0:
            return
        now = self._clock()
        with self._lock:
            b, _ = self._bucket(key, now, create=True)
            b.events.append(now)

    def stats(self) -> dict:
        now = self._clock()
        with self._lock:
            self._sweep(now)
            self._trim(self._overflow, now)
            return {"keys": len(self._events), "max_keys": self.max_keys,
                    "events": sum(len(b.events) for b in self._events.values()),
                    "pending": sum(len(b.pending) for b in self._events.values()),
                    "overflow_events": len(self._overflow.events), "overflow_pending": len(self._overflow.pending),
                    "overflow_admissions": self._overflow_admissions}
