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
    TWIN_API_TRUSTED_PROXIES a loopback / proxy peer is never limited (the gateway's own limit applies there);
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


class WindowLimit:
    """At most `limit` events per key in any `window_s` seconds (sliding window; thread-safe; bounded memory)."""

    def __init__(self, limit: int, window_s: float = 60.0, max_keys: int = 10000, clock=time.monotonic):
        self.limit, self.window_s, self.max_keys, self._clock = limit, window_s, max_keys, clock
        self._lock = threading.Lock()
        self._events: dict[str, deque] = {}

    def _trim(self, q: deque, now: float) -> None:
        while q and now - q[0] >= self.window_s:
            q.popleft()

    def exceeded(self, key: str) -> bool:
        """Whether `key` is at its limit now (nothing is recorded)."""
        if self.limit <= 0:
            return False
        now = self._clock()
        with self._lock:
            q = self._events.get(key)
            if q is None:
                return False
            self._trim(q, now)
            return len(q) >= self.limit

    def record(self, key: str) -> None:
        if self.limit <= 0:
            return
        now = self._clock()
        with self._lock:
            if key not in self._events and len(self._events) >= self.max_keys:
                for k in [k for k, q in self._events.items() if not q or now - q[-1] >= self.window_s]:
                    del self._events[k]
                if len(self._events) >= self.max_keys:
                    return                              # full of live keys: this one is not tracked (fail open — a backstop)
            q = self._events.setdefault(key, deque(maxlen=max(self.limit, 1)))
            self._trim(q, now)
            q.append(now)

    def allow(self, key: str) -> bool:
        """Record one event for `key` unless it is at its limit. True when the event is allowed."""
        if self.exceeded(key):
            return False
        self.record(key)
        return True
